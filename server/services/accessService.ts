import { createHash, randomBytes, scrypt as scryptCallback, timingSafeEqual } from "node:crypto";
import { promisify } from "node:util";
import type { RequestHandler } from "express";
import type { SqliteStore } from "../storage/sqliteStore.js";
import { HttpError } from "../errors.js";
import { log } from "../observability/logger.js";
import type { WorkspaceService } from "./workspaceService.js";
import type { RunSubmitter } from "../domain/types.js";
import { asRecord } from "../domain/workflowValues.js";

import { LoginLimiter } from "../security/loginLimiter.js";
import { PUBLIC_ENTRY_CONTRACT } from "../security/contracts.js";
import { assertRequestOrigin } from "../security/requestOrigin.js";
import { allowLanIngress, host as configuredHost, managementAuthMode } from "../config.js";

/** 管理面免鉴权身份：与 ZANE_ADMIN_TOKEN 的运维身份同形，refresh() 对其原样返回。 */
const MANAGEMENT_OPERATOR_IDENTITY: Identity = { id: "@operator", username: "operator", displayName: "本机运维", role: "admin", enabled: true, revision: 1, sceneIds: [], createdAt: "", updatedAt: "" };

/** 回环来源判定：只认 TCP 对端地址；trust proxy 未开启时转发头不可信，此处也不读取。 */
export function isLoopbackPeer(address: string | undefined) {
  if (!address) return false;
  const value = address.trim().toLowerCase();
  return value === "127.0.0.1" || value === "::1" || value === "::ffff:127.0.0.1" || value.startsWith("127.");
}

/** Read-only discovery of the configured management listener; never reveals a LAN address or path. */
export function managementListenerKind(host = configuredHost): "loopback" | "lan" | "all-interfaces" {
  const value = host.trim().toLowerCase();
  if (value === "0.0.0.0" || value === "::") return "all-interfaces";
  return ["127.0.0.1", "::1", "localhost"].includes(value) ? "loopback" : "lan";
}

const scrypt = promisify(scryptCallback);
const SYSTEM = "@zane-system";
export interface UserAccount { id: string; revision: number; username: string; displayName: string; role: "admin" | "user"; enabled: boolean; sceneIds: string[]; /** 场景包授权：用户面以包为单位；组件场景不需要单独授权。旧账号可能没有该字段。 */ packageIds?: string[]; createdAt: string; updatedAt: string }
interface StoredUser extends UserAccount { passwordHash: string; authVersion: number }
export interface Identity extends UserAccount { authVersion?: number; credentialId?: string }
interface Credential { id: string; revision: number; userId: string; authVersion: number; hash: string; name: string; kind: "session" | "api"; revoked: boolean; createdAt: string; expiresAt: string }
export function publicUser(user: StoredUser | Identity): UserAccount {
  const { id, revision, username, displayName, role, enabled, sceneIds, packageIds, createdAt, updatedAt } = user;
  return { id, revision, username, displayName, role, enabled, sceneIds, packageIds: packageIds ?? [], createdAt, updatedAt };
}
export function runSubmitter(user: Pick<UserAccount, "id" | "username" | "displayName">): RunSubmitter {
  return { userId: user.id, username: user.username, displayName: user.displayName };
}
const hash = (text: string) => createHash("sha256").update(text).digest("hex");
async function passwordHash(password: string) { const salt = randomBytes(16).toString("hex"); return salt + ":" + (await scrypt(password, salt, 64) as Buffer).toString("hex"); }
async function passwordMatches(password: string, stored: string) { const [salt, encoded] = stored.split(":"); const value = await scrypt(password, salt, 64) as Buffer; const expected = Buffer.from(encoded, "hex"); return expected.length === value.length && timingSafeEqual(expected, value); }

/** 普通用户可读的媒体类 GET 端点清单（单一派生点）。
 *  新增媒体端点必须同时登记在这里，否则会被下面的兜底 ADMIN_REQUIRED 拒绝——
 *  宁可拒绝也不要漏放行：这就是把路由知识集中到一处的原因。
 *  kind=run：按运行归属校验（归档导出/媒体读取）；missingIsNotFound 决定未归属时是否伪装 404。 */
export type MediaAuthorizationTarget =
  | { kind: "run"; runId: string; missingIsNotFound: boolean }
  | { kind: "asset"; assetId: string };
export function mediaAuthorizationTarget(path: string): MediaAuthorizationTarget | undefined {
  const runMedia = /^\/api\/v1\/runs\/([^/]+)\/output-media$/.exec(path);
  if (runMedia) return { kind: "run", runId: decodeURIComponent(runMedia[1]), missingIsNotFound: true };
  const runMediaByName = /^\/api\/v1\/runs\/([^/]+)\/media\/[^/]+(?:\/preview)?$/.exec(path);
  if (runMediaByName) return { kind: "run", runId: decodeURIComponent(runMediaByName[1]), missingIsNotFound: true };
  const runArchive = /^\/api\/v1\/runs\/([^/]+)\/(?:media-export|media\.zip)$/.exec(path);
  if (runArchive) return { kind: "run", runId: decodeURIComponent(runArchive[1]), missingIsNotFound: false };
  const assetMedia = /^\/api\/v1\/assets\/([^/]+)\/versions\/\d+\/(?:media|preview)$/.exec(path);
  if (assetMedia) return { kind: "asset", assetId: decodeURIComponent(assetMedia[1]) };
  return undefined;
}
export function accessPagination<T extends { id: string; revision: number }>(all: T[], query: { limit?: number; cursor?: string }, scope: string, context: unknown = null) {
  const limit = query.limit ?? 50;
  if (!Number.isSafeInteger(limit) || limit < 1 || limit > 200) throw new HttpError(400, "分页条数无效", "INVALID_ACCESS_REQUEST");
  // 游标只需“同一快照”的等价判据：用 id+revision 摘要而非整数组序列化。
  const revision = hash(JSON.stringify([context, all.map((item) => [item.id, item.revision])])); let offset = 0;
  if (query.cursor) {
    let page: Record<string, unknown> | undefined;
    try { page = asRecord(JSON.parse(Buffer.from(query.cursor, "base64url").toString())); } catch { /* validated below */ }
    if (!page || page.scope !== scope || !Number.isSafeInteger(page.offset) || Number(page.offset) <= 0) throw new HttpError(400, "分页游标无效", "INVALID_ACCESS_CURSOR");
    if (page.revision !== revision) throw new HttpError(409, "列表已变化，请重新读取第一页", "ACCESS_PAGE_CHANGED");
    offset = Number(page.offset);
    if (offset >= all.length) throw new HttpError(400, "分页游标超出范围", "INVALID_ACCESS_CURSOR");
  }
  const items = all.slice(offset, offset + limit); const hasMore = offset + items.length < all.length;
  return { revision, total: all.length, items, hasMore, ...(hasMore ? { nextCursor: Buffer.from(JSON.stringify({ scope, revision, offset: offset + items.length })).toString("base64url") } : {}) };
}
export class AccessService {
  constructor(readonly store: SqliteStore, readonly workspace: WorkspaceService, readonly operatorToken = process.env.ZANE_ADMIN_TOKEN ?? "", readonly loginLimiter = new LoginLimiter(), readonly managementAuth: "required" | "open" = managementAuthMode) {
    if (operatorToken && operatorToken.length < 32) throw new Error("ZANE_ADMIN_TOKEN 至少32个字符，不能使用默认或短凭证");
  }
  private users() { return this.store.listDocuments<StoredUser>(SYSTEM, "users"); }
  /** 管理操作审计：记录操作人、目标与动作。审计失败不影响主流程（只记日志）。
   *  复用 credentials 集合的固定文档，避免为审计新建表。 */
  private audit(action: string, actorId: string | undefined, target: string, details: Record<string, unknown> = {}) {
    try {
      const id = "audit-log";
      const current = this.store.getDocument<{ id: string; revision: number; entries: Array<Record<string, unknown>> }>(SYSTEM, "credentials", id);
      const entries = [...(current?.entries ?? []), { at: new Date().toISOString(), action, actor: actorId ?? "unknown", target, ...details }].slice(-500);
      this.store.putDocument(SYSTEM, "credentials", { id, revision: current?.revision ?? 0, entries }, current?.revision ?? 0);
    } catch (error) {
      log("warn", "access.audit_failed", { action, target, error: String(error) });
    }
  }
  initialized() { return this.users().some(user => user.role === "admin" && user.enabled); }
  private raw(id: string) { const user = this.store.getDocument<StoredUser>(SYSTEM, "users", id); if (!user) throw new HttpError(404, "用户不存在", "USER_NOT_FOUND"); return user; }
  get(id: string) { return publicUser(this.raw(id)); }
  /** Resolve a historical run owner without turning a missing account into a list failure. */
  find(id: string) { const user = this.store.getDocument<StoredUser>(SYSTEM, "users", id); return user ? publicUser(user) : undefined; }
  list(query: { limit?: number; cursor?: string }) { return accessPagination(this.users().map(publicUser).sort((a,b) => a.username.localeCompare(b.username)), query, "users"); }
  async create(input: { userId: string; username: string; displayName: string; password: string; role: "admin" | "user" }, setup = false, authorize?: () => void) {
    const encoded = await passwordHash(input.password); const now = new Date().toISOString();
    const saved = this.store.putDocumentChecked<StoredUser>(SYSTEM, "users", { id: input.userId, revision: 0, username: input.username.toLowerCase(), displayName: input.displayName, passwordHash: encoded, authVersion: 1, role: setup ? "admin" : input.role, enabled: true, sceneIds: [], createdAt: now, updatedAt: now }, 0, () => {
      authorize?.();
      if (setup && this.initialized()) throw new HttpError(409, "管理员已经初始化，请登录", "ADMIN_ALREADY_INITIALIZED");
      if (this.users().some(user => user.id === input.userId || user.username === input.username.toLowerCase())) throw new HttpError(409, "用户ID或登录名已存在；请读取原ID对账", "USER_ALREADY_EXISTS");
    });
    return { user: publicUser(saved), nextAction: "set_user_scene_access" };
  }
  /** 自助注册：始终建普通用户、空场景授权；积分由调用方按配置发放，不在这里写账本。
   *  限流与防批量注册复用登录窗口（独立 signup 作用域）。 */
  async register(input: { userId: string; username: string; displayName: string; password: string }, context: { clientAddress?: string } = {}) {
    const release = this.loginLimiter.enter(input.username, context.clientAddress, "signup");
    try {
      const result = await this.create({ ...input, role: "user" });
      return result.user;
    } finally { release(); }
  }
  private replace(id: string, revision: number, transform: (current: StoredUser) => StoredUser) {
    try {
      const current = this.raw(id); const next = transform(current);
      return publicUser(this.store.putDocumentChecked(SYSTEM, "users", next, revision, () => {
        if (current.role === "admin" && current.enabled && (next.role !== "admin" || !next.enabled) && this.users().filter(user => user.role === "admin" && user.enabled).length <= 1) throw new HttpError(409, "不能停用或降级最后一个管理员", "LAST_ADMIN_REQUIRED");
      }));
    } catch (error) { if ((error as Error).message === "DOCUMENT_CONFLICT") throw new HttpError(409, "用户或授权已变化，请重新读取", "USER_REVISION_CONFLICT"); throw error; }
  }
  update(input: { userId: string; revision: number; displayName?: string; role?: "admin" | "user"; enabled?: boolean }, actorId?: string) {
    const result = { user: this.replace(input.userId, input.revision, current => ({ ...current, ...(input.displayName === undefined ? {} : { displayName: input.displayName }), ...(input.role === undefined ? {} : { role: input.role }), ...(input.enabled === undefined ? {} : { enabled: input.enabled }), authVersion: current.authVersion + ((input.role !== undefined && input.role !== current.role) || (input.enabled !== undefined && input.enabled !== current.enabled) ? 1 : 0), updatedAt: new Date().toISOString() })), nextAction: "get_user" };
    this.audit("user.update", actorId, input.userId, { ...(input.role !== undefined ? { role: input.role } : {}), ...(input.enabled !== undefined ? { enabled: input.enabled } : {}), ...(input.displayName !== undefined ? { rename: true } : {}) });
    return result;
  }
  /**
   * 卡密作废后的身份收敛：卡即身份，用户最后一枚有效卡作废后不再有登录依据。
   *
   * - 只处理普通用户；管理员不受卡约束（仍由 update_user 管理）。
   * - 仅在「没有任何未作废的已兑换卡」时停用，避免多卡用户被一张卡的退款误伤。
   * - 停用通过 authVersion+1 让所有既有会话与 AI 凭证立即失效，不需要等 24 小时过期。
   * - 用户之后再兑换一张新卡即可恢复（redeemCode 会重新启用），不删除任何历史与数据。
   */
  suspendWithoutActiveCard(userId: string, actorId?: string) {
    const user = this.store.getDocument<StoredUser>(SYSTEM, "users", userId);
    if (!user || user.role !== "user" || !user.enabled) return { suspended: false as const };
    if (this.store.activeRedeemCodeForUser(userId)) return { suspended: false as const };
    try {
      this.replace(userId, user.revision, current => ({ ...current, enabled: false, authVersion: current.authVersion + 1, updatedAt: new Date().toISOString() }));
      this.audit("user.suspend_no_active_card", actorId, userId);
      return { suspended: true as const };
    } catch (error) {
      // 并发下用户被改动（例如刚兑换了新卡）：本次不停用，交给下一次作废或人工处理。
      log("warn", "access.suspend_no_active_card_failed", { userId, error: String(error) });
      return { suspended: false as const };
    }
  }
  /** 兑换成功后恢复因卡作废而停用的账户；管理员停用（authVersion 变化）不受影响，需人工启用。 */
  reactivateForCard(userId: string) {
    const user = this.store.getDocument<StoredUser>(SYSTEM, "users", userId);
    if (!user || user.enabled || user.role !== "user") return { reactivated: false as const };
    this.replace(userId, user.revision, current => ({ ...current, enabled: true, authVersion: current.authVersion + 1, updatedAt: new Date().toISOString() }));
    this.audit("user.reactivate_with_card", "@cdk", userId);
    return { reactivated: true as const };
  }
  /** 包授权：完整替换；空数组表示不能使用任何包。组件场景不必逐个授权。 */
  async setPackages(input: { userId: string; revision: number; packageIds: string[] }, knownPackageIds: ReadonlySet<string>, authorize?: () => void, actorId?: string) {
    if (new Set(input.packageIds).size !== input.packageIds.length || input.packageIds.some(id => !knownPackageIds.has(id))) throw new HttpError(400, "授权包重复或不存在", "INVALID_PACKAGE_ACCESS");
    authorize?.();
    const result = { user: this.replace(input.userId, input.revision, current => ({ ...current, packageIds: [...input.packageIds], updatedAt: new Date().toISOString() })), nextAction: "get_user" };
    this.audit("user.package_access", actorId, input.userId, { packageCount: input.packageIds.length });
    return result;
  }
  async setScenes(input: { userId: string; revision: number; sceneIds: string[] }, authorize?: () => void, actorId?: string) {
    const snapshot = await this.workspace.get(); const known = new Set((Array.isArray(snapshot?.scenes) ? snapshot.scenes : []).map(scene => asRecord(scene)?.id));
    if (new Set(input.sceneIds).size !== input.sceneIds.length || input.sceneIds.some(id => !known.has(id))) throw new HttpError(400, "授权场景重复或不存在", "INVALID_SCENE_ACCESS");
    authorize?.();
    const result = { user: this.replace(input.userId, input.revision, current => ({ ...current, sceneIds: [...input.sceneIds], updatedAt: new Date().toISOString() })), nextAction: "get_user" };
    this.audit("user.scene_access", actorId, input.userId, { sceneCount: input.sceneIds.length });
    return result;
  }
  async resetPassword(input: { userId: string; revision: number; password: string }, authorize?: () => void, actorId?: string) {
    const encoded = await passwordHash(input.password);
    authorize?.();
    const result = { user: this.replace(input.userId, input.revision, current => ({ ...current, passwordHash: encoded, authVersion: current.authVersion + 1, updatedAt: new Date().toISOString() })), sessionsRevoked: true, nextAction: "login" };
    this.audit("user.password_reset", actorId, input.userId);
    return result;
  }
  securityPolicy(userOnly = false) { return { contractVersion: PUBLIC_ENTRY_CONTRACT.version, entryMode: userOnly ? "user-only" : "full", setupAvailable: !userOnly, administratorCredentials: userOnly ? "rejected" : "allowed", errors: "redacted_on_public_or_production", loginRateLimit: this.loginLimiter.policy(), managementIngress: { listener: managementListenerKind(), lanOptIn: allowLanIngress, setupScope: "loopback" as const } }; }
  async login(username: string, password: string, context: { clientAddress?: string; userOnly?: boolean } = {}) {
    const release = this.loginLimiter.enter(username, context.clientAddress, context.userOnly ? "public-user" : "private");
    try {
      const user = this.users().find(item => item.username === username.toLowerCase());
      const matched = await passwordMatches(password, user?.passwordHash ?? "0".repeat(32) + ":" + "0".repeat(128));
      if (!user || !matched || !user.enabled) throw new HttpError(401, "账号、密码无效或账户已停用", "LOGIN_FAILED");
      // Password verification was asynchronous; check the same account version before issuing credentials.
      const current = this.raw(user.id);
      if (current.authVersion !== user.authVersion || !current.enabled) throw new HttpError(401, "账号状态已变化，请重新登录", "LOGIN_FAILED");
      if (context.userOnly && current.role !== "user") throw new HttpError(403, "此入口仅供普通用户登录，请使用私有管理入口", "PUBLIC_USER_ONLY");
      return this.issue(current, "session", randomBytes(16).toString("hex"), "浏览器会话");
    } finally { release(); }
  }
  /** CDK 登录：按 userId 签发与密码登录完全相同的 24h 会话凭证。 */
  issueSession(userId: string) {
    const user = this.raw(userId);
    if (!user.enabled) throw new HttpError(401, "账户已停用", "ACCOUNT_DISABLED");
    return this.issue(user, "session", randomBytes(16).toString("hex"), "浏览器会话");
  }
  private issue(user: StoredUser, kind: Credential["kind"], id: string, name: string) {
    const token = randomBytes(32).toString("base64url"); const now = new Date();
    const credential = this.store.putDocument<Credential>(SYSTEM, "credentials", { id, revision: 0, userId: user.id, authVersion: user.authVersion, hash: hash(token), name, kind, revoked: false, createdAt: now.toISOString(), expiresAt: new Date(now.getTime() + (kind === "session" ? 24 * 3600 : 90 * 86400) * 1000).toISOString() }, 0);
    return { user: publicUser(user), token, credential: this.publicCredential(credential), nextAction: kind === "api" ? "save_token_now" : "get_current_user" };
  }
  private publicCredential(value: Credential) { const { id, revision, name, createdAt, expiresAt, revoked } = value; return { id, revision, name, createdAt, expiresAt, revoked }; }
  /** 惰性清理：过期或已吊销超过保留期的凭证按需删除，避免集合只增不减。
   *  限频（10 分钟一次）且失败不影响请求；审计日志文档不参与清理。 */
  private lastCredentialSweep = 0;
  private sweepCredentials() {
    const now = Date.now();
    if (now - this.lastCredentialSweep < 10 * 60_000) return;
    this.lastCredentialSweep = now;
    try {
      const cutoff = new Date(now - 7 * 24 * 3600_000).toISOString();
      for (const value of this.store.listDocuments<Credential>(SYSTEM, "credentials")) {
        if (value.id === "audit-log") continue;
        if ((value.revoked || value.expiresAt <= new Date().toISOString()) && value.expiresAt < cutoff) this.store.deleteDocument(SYSTEM, "credentials", value.id);
      }
    } catch (error) { log("warn", "access.credential_sweep_failed", { error: String(error) }); }
  }
  credentials(identity: Identity, query: { limit?: number; cursor?: string }) { this.sweepCredentials(); return accessPagination(this.store.listDocuments<Credential>(SYSTEM, "credentials").filter(value => value.userId === identity.id && value.kind === "api").map(value => this.publicCredential(value)), query, "tokens:" + identity.id); }
  createCredential(identity: Identity, input: { tokenId: string; name: string }) {
    const user = this.current(identity);
    try { return this.issue(user, "api", input.tokenId, input.name); } catch (error) { if ((error as Error).message === "DOCUMENT_CONFLICT") throw new HttpError(409, "凭证ID已存在；密钥只返回一次，先读取元数据对账，再显式吊销", "TOKEN_ALREADY_EXISTS"); throw error; }
  }
  revokeCredential(identity: Identity, id: string, revision: number) {
    const credential = this.store.getDocument<Credential>(SYSTEM, "credentials", id);
    if (!credential || credential.userId !== identity.id || credential.kind !== "api") throw new HttpError(404, "凭证不存在", "TOKEN_NOT_FOUND");
    try { return { credential: this.publicCredential(this.store.putDocument(SYSTEM, "credentials", { ...credential, revoked: true }, revision)), nextAction: "list_own_tokens" }; } catch (error) { if ((error as Error).message === "DOCUMENT_CONFLICT") throw new HttpError(409, "凭证版本已变化", "TOKEN_REVISION_CONFLICT"); throw error; }
  }
  private current(identity: Identity) {
    const user = this.raw(identity.id);
    const credential = identity.credentialId ? this.store.getDocument<Credential>(SYSTEM, "credentials", identity.credentialId) : undefined;
    if (!user.enabled || user.authVersion !== identity.authVersion || !credential
      || credential.userId !== user.id || credential.authVersion !== user.authVersion
      || credential.revoked || credential.expiresAt <= new Date().toISOString()) {
      throw new HttpError(401, "会话或AI凭证已失效，请重新登录", "AUTH_REQUIRED");
    }
    return user;
  }
  refresh(identity: Identity): Identity { return identity.id === "@operator" ? identity : { ...this.current(identity), credentialId: identity.credentialId }; }
  authorizeScene(identity: Identity, sceneId: string) { const current = this.refresh(identity); if (current.role !== "admin" && !current.sceneIds.includes(sceneId)) throw new HttpError(403, "没有此场景的使用权限", "SCENE_ACCESS_DENIED"); return current; }
  /**
   * 该运行是否属于此人自己的某个服务（包）运行。服务授权以 packageIds 为单位，
   * 用户没有内部场景的 sceneIds；存量服务运行没有 packageRunId 标记，只能按引用反查。
   */
  ownedByPackageRun(run: { runId: string }, ownerUserId: string) {
    // 配置型包把子运行记在 items[].runId；代码包记在 runIds[]。两种都要查，
    // 否则代码包的历史产出（尤其早期 owner 落成 @operator 的记录）对用户永久 401。
    const configured = this.store.listDocumentsAcrossProjects<{ ownerUserId?: string; items?: Array<{ runId?: string }> }>("packageRuns");
    if (configured.some(record => record.ownerUserId === ownerUserId && (record.items ?? []).some(item => item.runId === run.runId))) return true;
    const code = this.store.listDocumentsAcrossProjects<{ ownerUserId?: string; runIds?: string[] }>("codeScenePackageRuns");
    return code.some(record => record.ownerUserId === ownerUserId && (record.runIds ?? []).includes(run.runId));
  }
  /** 包授权是用户面的唯一单元：管理员不受限；普通用户只看 packageIds。 */
  authorizePackage(identity: Identity, packageId: string) {
    const current = this.refresh(identity);
    if (current.role !== "admin" && !(current.packageIds ?? []).includes(packageId)) throw new HttpError(403, "没有此场景包的使用权限", "PACKAGE_ACCESS_DENIED");
    return current;
  }
  authenticate(token: string): Identity {
    if (!token || token.length > 512) throw new HttpError(401, "请登录或配置AI凭证", "AUTH_REQUIRED");
    if (this.operatorToken && timingSafeEqual(Buffer.from(hash(token)), Buffer.from(hash(this.operatorToken)))) return { id: "@operator", username: "operator", displayName: "运维管理员", role: "admin", enabled: true, revision: 1, sceneIds: [], createdAt: "", updatedAt: "" };
    const digest = hash(token);
    const credential = this.store.findCredentialByHash<Credential>(SYSTEM,digest);
    if (!credential || credential.revoked || credential.expiresAt <= new Date().toISOString()) throw new HttpError(401, "登录或AI凭证已失效", "AUTH_REQUIRED");
    const user = this.raw(credential.userId);
    if (!user.enabled || user.authVersion !== credential.authVersion) throw new HttpError(401, "账户已停用或会话已失效", "ACCOUNT_DISABLED");
    return { ...user, credentialId: credential.id };
  }
  logout(identity: Identity) { if (!identity.credentialId) return; const item = this.store.getDocument<Credential>(SYSTEM, "credentials", identity.credentialId); if (item) this.store.putDocument(SYSTEM, "credentials", { ...item, revoked: true }, item.revision); }
  middleware(loadProject: () => Promise<string>): RequestHandler {
    return async (req, res, next) => {
      try {
        if (!req.path.startsWith("/api/") || ["/api/health", "/api/ready"].includes(req.path)) { next(); return; }
        res.set("Cache-Control", "no-store");
        const bearer = req.get("Authorization"); const cookie = (req.get("Cookie") ?? "").split(";").map(value => value.trim()).find(value => value.startsWith("zane_session="))?.slice(13);
        const token = bearer?.startsWith("Bearer ") ? bearer.slice(7) : cookie ?? "";
        // 管理/内部面免鉴权：只在「非用户入口 + 回环来源 + 显式开启」同时成立时生效。
        // 带了有效凭证仍按真实身份执行（便于本机管理员保留自己的身份与 X-Zane-Actor 校验）；
        // 无凭证或凭证已失效（过期 Cookie、旧 token）时降为固定本机运维身份，不返回 401。
        // 用户入口 publicUserOnly 永远不走这条分支，其原有鉴权链不变。
        const managementOpen = this.managementAuth === "open" && !res.locals.publicUserOnly && isLoopbackPeer(req.socket?.remoteAddress);
        let identity: Identity; let fallback = false;
        if (managementOpen) {
          try { identity = this.authenticate(token); }
          catch { identity = MANAGEMENT_OPERATOR_IDENTITY; fallback = true; }
        } else {
          identity = this.authenticate(token);
        }
        if (res.locals.publicUserOnly && identity.role !== "user") throw new HttpError(403, "此入口不接受管理员凭证，请使用私有管理入口", "PUBLIC_USER_ONLY");
        if (!bearer && !["GET", "HEAD", "OPTIONS"].includes(req.method)) {
          assertRequestOrigin(req);
        }
        // 降级身份下不把页面残留的旧 X-Zane-Actor 当成身份变化：那只是本地管理面的免登录退化，
        // 不是登录身份真的换了；真实凭证认证时仍严格校验。
        if (!fallback && req.get("X-Zane-Actor") && req.get("X-Zane-Actor") !== identity.id) throw new HttpError(409, "登录身份已变化，请重新加载页面", "IDENTITY_CHANGED");
        res.locals.identity = identity;
        res.locals.authorizeRunMedia = (run: import("../domain/types.js").RunRecord) => {
          const current = this.refresh(identity);
          if (current.role === "admin") return;
          if (run.ownerUserId !== current.id) throw new HttpError(404, "运行不存在", "OBJECT_NOT_FOUND");
          // 服务（包）运行会为已授权的包创建子运行，此时用户没有、也不需要内部场景的 sceneIds
          // 授权；再叠加场景授权会让用户看得到自己的运行、却打不开它的产出。
          // 直接跑场景的运行仍要求场景授权：撤权后媒体必须立刻不可读。
          if (run.packageRunId) return;
          try { this.authorizeScene(current, run.sceneId ?? ""); return; }
          catch (error) {
            // 旧服务运行没有 packageRunId 标记：按「本人某个包运行引用了它」反查，避免历史产出全部失效。
            if (this.ownedByPackageRun(run, current.id)) return;
            throw error;
          }
        };
        res.locals.authorizeAdmin = () => { const current = this.refresh(identity); if (current.role !== "admin") throw new HttpError(403,"需要管理员权限","ADMIN_REQUIRED"); };
        res.locals.authorizeAssetMedia = (project: string, id: string) => {
          const current = this.refresh(identity);
          if (current.role === "admin") return;
          const asset = this.store.getDocument<{ ownerUserId?: string }>(project, "assets", id);
          if (asset?.ownerUserId !== current.id) throw new HttpError(404, "素材不存在", "OBJECT_NOT_FOUND");
        };
        // AI discovery navigation is user filtered by the route; allow it through the shared gate.
        if (identity.role === "admin" || req.path.startsWith("/api/v1/self/") || ["/api/v1/ai", "/api/v1/ai/guide", "/api/v1/ai/openapi.json", "/api/v1/ai/navigation"].includes(req.path)) { next(); return; }
        if (["GET", "HEAD"].includes(req.method)) {
          const target = mediaAuthorizationTarget(req.path);
          if (target?.kind === "run") {
            const run = this.store.getRun(await loadProject(), target.runId);
            // 归档导出与媒体读取都走运行级授权；缺失运行对普通用户一律 404，避免探测。
            if (target.missingIsNotFound && run?.ownerUserId !== identity.id) throw new HttpError(404, "媒体不存在", "OBJECT_NOT_FOUND");
            if (!run) throw new HttpError(404, "运行不存在", "OBJECT_NOT_FOUND");
            res.locals.authorizeRunMedia(run); next(); return;
          }
          if (target?.kind === "asset") { res.locals.authorizeAssetMedia(await loadProject(), target.assetId); next(); return; }
        }
        throw new HttpError(403, "需要管理员权限", "ADMIN_REQUIRED");
      } catch (error) { next(error); }
    };
  }
}
