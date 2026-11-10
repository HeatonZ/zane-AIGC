import { execFile } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { promisify } from "node:util";
import os from "node:os";
import path from "node:path";
import type { SavedSettings } from "./domain/types.js";

export const defaultWorkflowTimeoutMinutes = 10;
export const minimumWorkflowTimeoutMinutes = 1;
export const maximumWorkflowTimeoutMinutes = 24 * 60;

export function parseWorkflowTimeoutMinutes(value: unknown) {
  const numeric = typeof value === "number" ? value : typeof value === "string" && value.trim() ? Number(value) : NaN;
  return Number.isInteger(numeric) && numeric >= minimumWorkflowTimeoutMinutes && numeric <= maximumWorkflowTimeoutMinutes
    ? numeric
    : undefined;
}

export function normalizeWorkflowTimeoutMinutes(value: unknown, fallback = defaultWorkflowTimeoutMinutes) {
  return parseWorkflowTimeoutMinutes(value) ?? fallback;
}

export function workflowTimeoutMs(minutes: number) {
  return minutes * 60 * 1000;
}

export function workflowTimeoutLabel(minutes: number) {
  return `${minutes} 分钟`;
}

function boundedInteger(value: string | undefined, fallback: number, minimum: number, maximum: number) {
  const numeric = value === undefined || value.trim() === "" ? NaN : Number(value);
  return Number.isInteger(numeric) && numeric >= minimum && numeric <= maximum ? numeric : fallback;
}

export function parseEnvFile(text: string) {
  const values: Record<string, string> = {};
  for (const line of text.split(/\r?\n/)) {
    const match = /^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$/.exec(line);
    if (!match) continue;
    let value = match[2];
    if ((value.startsWith("\"") && value.endsWith("\"")) || (value.startsWith("'") && value.endsWith("'"))) {
      value = value.slice(1, -1);
    }
    values[match[1]] = value;
  }
  return values;
}

export function loadEnvironmentFiles(environment: string) {
  const values: Record<string, string> = {};
  const filenames = [
    ".env",
    ".env.local",
    `.env.${environment}`,
    `.env.${environment}.local`,
  ];
  for (const filename of filenames) {
    try {
      Object.assign(values, parseEnvFile(readFileSync(path.resolve(process.cwd(), filename), "utf8")));
    } catch {
      // Environment files are optional; deployment variables still work.
    }
  }
  for (const [key, value] of Object.entries(values)) {
    if (process.env[key] === undefined) process.env[key] = value;
  }
}

export function nonEmpty(value: string | undefined) {
  const trimmed = value?.trim();
  return trimmed ? trimmed : undefined;
}

export const productionFlag = process.argv.includes("--production");
export const runtimeEnvironment = productionFlag ? "production" : (process.env.NODE_ENV ?? "development");
if (productionFlag) process.env.NODE_ENV = "production";
loadEnvironmentFiles(runtimeEnvironment);

export const isProduction = runtimeEnvironment === "production";
export const port = Number(process.env.API_PORT ?? (isProduction ? 8799 : 8798));
export const host = nonEmpty(process.env.API_HOST) ?? (isProduction ? "0.0.0.0" : "127.0.0.1");
export const localDirectory = path.resolve(nonEmpty(process.env.APP_DATA_DIR) ?? (isProduction ? path.join("data", "production") : ".local"));
export const settingsFile = path.join(localDirectory, "connections.json");
export const workspaceFile = path.join(localDirectory, "workspace.json");
export const distDirectory = path.resolve(nonEmpty(process.env.DIST_DIR) ?? "dist");
/**
 * Hermes install root for the workbench. Resolution order is deliberately explicit:
 *   ZANE_HERMES_HOME ?? HERMES_HOME ?? HERMES_INSTALL_ROOT ?? %USERPROFILE%\.hermes
 *
 * HERMES_HOME alone is unsafe here: a Hermes profile session exports it pointing at
 * <root>/profiles/<name>, so a launcher-started server resolves that profile directory and
 * discovers "default" only — every real profile silently vanishes because the missing
 * `profiles/` directory is swallowed by a silent catch. ZANE_HERMES_HOME belongs to this
 * workbench and is never shadowed by a launcher's profile environment. A configured value
 * that points at a single profile directory is corrected to its install root when the sibling
 * layout is unambiguous, so a mis-set value degrades loudly instead of silently.
 */
function resolveHermesHome() {
  const configured = nonEmpty(process.env.ZANE_HERMES_HOME) ?? nonEmpty(process.env.HERMES_HOME) ?? nonEmpty(process.env.HERMES_INSTALL_ROOT);
  if (!configured) return path.join(os.homedir(), ".hermes");
  const home = path.resolve(configured);
  // A Hermes profile session pins HERMES_HOME to <root>/profiles/<name>. Discover siblings from
  // the shared root when the layout is unambiguous; leave genuine single-profile homes alone.
  const profileName = path.basename(home), profilesDirectory = path.dirname(home);
  if (path.basename(profilesDirectory).toLowerCase() === "profiles" && /^[a-zA-Z0-9][a-zA-Z0-9_-]*$/.test(profileName)
    && existsSync(path.join(path.dirname(profilesDirectory), "config.yaml")) && existsSync(path.join(home, "config.yaml"))) {
    return path.dirname(profilesDirectory);
  }
  return home;
}
export const hermesHome = resolveHermesHome();
export const hermesHomeSource = nonEmpty(process.env.ZANE_HERMES_HOME) ? "ZANE_HERMES_HOME"
  : nonEmpty(process.env.HERMES_HOME) ? "HERMES_HOME"
    : nonEmpty(process.env.HERMES_INSTALL_ROOT) ? "HERMES_INSTALL_ROOT" : "default";
/** False when the resolved directory has no `profiles/` subdirectory, i.e. discovery will be partial. */
export const hermesHomeIsInstallRoot = existsSync(path.join(hermesHome, "profiles"));
export const configuredComfyuiBaseUrl = nonEmpty(process.env.COMFYUI_BASE_URL)?.replace(/\/+$/, "");
export const configuredWorkflowTimeoutMinutes = normalizeWorkflowTimeoutMinutes(process.env.ZANE_WORKFLOW_TIMEOUT_MINUTES);
// Network retries are deliberately bounded: enough time for a local Hermes Gateway
// reload to finish, without making a genuinely offline service look hung forever.
export const hermesRetryAttempts = boundedInteger(process.env.HERMES_RETRY_ATTEMPTS, 6, 0, 20);
export const hermesRetryInitialDelayMs = boundedInteger(process.env.HERMES_RETRY_INITIAL_DELAY_MS, 250, 0, 10_000);
export const hermesRetryMaxDelayMs = boundedInteger(process.env.HERMES_RETRY_MAX_DELAY_MS, 4_000, 0, 60_000);
export const ffmpegBinary = nonEmpty(process.env.FFMPEG_BIN) ?? "ffmpeg";
export const ffprobeBinary = nonEmpty(process.env.FFPROBE_BIN) ?? "ffprobe";
export const execFileAsync = promisify(execFile);
export const defaults: SavedSettings = {
  enabledHermesProfiles: ["default"],
  comfyuiBaseUrl: configuredComfyuiBaseUrl ?? "http://127.0.0.1:8188",
  projectDirectory: nonEmpty(process.env.ZANE_PROJECT_DIR) ? path.resolve(process.env.ZANE_PROJECT_DIR as string) : "",
  workflowTimeoutMinutes: configuredWorkflowTimeoutMinutes,
};


export const databaseFile = path.join(localDirectory, "zane.db");
/** 含 ComfyUI 生成步骤的流程运行上限；纯非 ComfyUI 流程由 generalMaxActiveRuns 单独约束。 */
export const maxActiveRuns = boundedInteger(process.env.ZANE_MAX_ACTIVE_RUNS, 2, 1, 32);
/** 不含 ComfyUI 生成步骤的流程运行上限；默认 8，与 maxActiveRuns 同一次 revision 保存。 */
export const generalMaxActiveRuns = boundedInteger(process.env.ZANE_MAX_ACTIVE_GENERAL_RUNS, 8, 1, 32);
/** 单账户在跑上限（排队+执行+等待审核）；0 表示不限制，只保留全局并发。 */
export const maxActiveRunsPerUser = boundedInteger(process.env.ZANE_MAX_ACTIVE_RUNS_PER_USER, 0, 0, 32);
/** 自助注册：默认关闭；开启后用户入口可自行建号（仍需管理员授权场景与兑换积分）。 */
const selfSignupValue = nonEmpty(process.env.ZANE_SELF_SIGNUP);
if (selfSignupValue !== undefined && selfSignupValue !== "true" && selfSignupValue !== "false") throw new Error("ZANE_SELF_SIGNUP 只接受 true/false");
export const selfSignupEnabled = selfSignupValue === "true";
/** 新注册账户的初始赠送积分；0 表示不赠送（默认）。 */
export const signupGrantCredits = boundedInteger(process.env.ZANE_SIGNUP_GRANT_CREDITS, 0, 0, 1_000_000);
/** 可选的本地导出根目录环境默认值；空表示该能力默认关闭，需管理员显式配置 SQLite 设置。 */
export const localExportRoot = nonEmpty(process.env.ZANE_LOCAL_EXPORT_ROOT) ?? "";
/** 直连模型提供商的环境默认值：只在从未保存过时生效；apiKeyEnv 也只是变量名，不是密钥。 */
export const directLlmEnvironment = {
  baseUrl: nonEmpty(process.env.ZANE_DIRECT_LLM_BASE_URL) ?? "",
  apiKeyEnv: nonEmpty(process.env.ZANE_DIRECT_LLM_API_KEY_ENV) ?? "",
  model: nonEmpty(process.env.ZANE_DIRECT_LLM_MODEL) ?? "",
};
/** 运行订阅投递路由：仅服务端环境变量提供的按用户映射，客户端请求里的 url/secret 一律不采纳。
 *  这里只在启动期做形状校验并快速失败（写错就拒绝启动，不静默丢弃）；https/loopback 等投递策略
 *  仍由 RunSubscriptionService.routeFor 在每次使用时把关。 */
export interface RunSubscriptionRouteSetting { url: string; secret: string; timeoutMs: number; durableAgentDuplicate?: boolean }
const runSubscriptionReservedKeys = new Set(["__proto__", "constructor", "prototype"]);
export function parseRunSubscriptionRoutes(raw: string | undefined): Record<string, RunSubscriptionRouteSetting> {
  if (!raw || !raw.trim()) return {};
  let parsed: unknown;
  try { parsed = JSON.parse(raw); } catch { throw new Error("ZANE_RUN_SUBSCRIPTION_ROUTES 必须是 JSON 对象文本"); }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error("ZANE_RUN_SUBSCRIPTION_ROUTES 必须是 JSON 对象：键为认证用户ID，值为 { url, secret, timeoutMs, durableAgentDuplicate? }");
  const routes: Record<string, RunSubscriptionRouteSetting> = {};
  for (const [userId, entry] of Object.entries(parsed as Record<string, unknown>)) {
    const invalid = (reason: string) => new Error(`ZANE_RUN_SUBSCRIPTION_ROUTES[${userId || "<空>"}] ${reason}`);
    if (runSubscriptionReservedKeys.has(userId)) throw invalid("不接受保留键");
    if (!userId.trim()) throw invalid("用户ID不能为空");
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) throw invalid("必须是对象");
    const row = entry as Record<string, unknown>;
    const allowedKeys = ["url", "secret", "timeoutMs", "durableAgentDuplicate"];
    const unknownKeys = Object.keys(row).filter(key => !allowedKeys.includes(key));
    if (unknownKeys.length) throw invalid(`不接受字段 ${unknownKeys.join(",")}`);
    if (typeof row.url !== "string" || !row.url.trim()) throw invalid("url 必须是非空字符串");
    try { new URL(row.url); } catch { throw invalid("url 必须是可解析的完整 URL"); }
    if (typeof row.secret !== "string" || row.secret.length < 16) throw invalid("secret 必须是至少16字符的字符串");
    if (typeof row.timeoutMs !== "number" || !Number.isFinite(row.timeoutMs) || row.timeoutMs <= 0) throw invalid("timeoutMs 必须是正数");
    if (row.durableAgentDuplicate !== undefined && typeof row.durableAgentDuplicate !== "boolean") throw invalid("durableAgentDuplicate 只接受 boolean");
    routes[userId] = Object.freeze({ url: row.url, secret: row.secret, timeoutMs: row.timeoutMs, ...(row.durableAgentDuplicate === true ? { durableAgentDuplicate: true } : {}) });
  }
  return Object.freeze(routes);
}
export const runSubscriptionRouteConfig = parseRunSubscriptionRoutes(process.env.ZANE_RUN_SUBSCRIPTION_ROUTES);
// 同一 ComfyUI 上游地址的全局请求并发预算；步骤 for_each 的 maxConcurrency 在此之内生效，防止多任务同时压垮单 GPU。
export const comfyuiMaxConcurrency = boundedInteger(process.env.ZANE_COMFYUI_MAX_CONCURRENCY, 2, 1, 32);
export const shutdownTimeoutMs = Math.max(1000, Number.parseInt(process.env.ZANE_SHUTDOWN_TIMEOUT_MS ?? "15000", 10) || 15000);

// Optional second ingress: same process/services/SQLite, ordinary users only. Not enabled by default.
export const publicUserPort = nonEmpty(process.env.ZANE_PUBLIC_USER_PORT) === undefined ? undefined : Number(process.env.ZANE_PUBLIC_USER_PORT);
export const publicUserHost = nonEmpty(process.env.ZANE_PUBLIC_USER_HOST) ?? "127.0.0.1";
// Explicit opt-in for a non-loopback management ingress (e.g. LAN). Default false keeps the
// fail-closed rule that the user-only entry may not coexist with a published management port.
const allowLanIngressValue = nonEmpty(process.env.ZANE_ALLOW_LAN_INGRESS);
if (allowLanIngressValue !== undefined && allowLanIngressValue !== "true" && allowLanIngressValue !== "false") {
  throw new Error("ZANE_ALLOW_LAN_INGRESS 只接受 true/false");
}
export const allowLanIngress = allowLanIngressValue === "true";
const loginNumber = (key: string) => nonEmpty(process.env[key]) === undefined ? undefined : Number(process.env[key]);
const loginWindowSeconds = loginNumber("ZANE_LOGIN_WINDOW_SECONDS");
if (loginWindowSeconds !== undefined && !Number.isInteger(loginWindowSeconds)) throw new Error("ZANE_LOGIN_WINDOW_SECONDS 必须为整数秒");
// Optional: trust a known reverse proxy (same-host tunnel/nginx) so protocol/IP survive TLS termination.
// Never "true" here — a client-supplied X-Forwarded-Proto must not be able to forge scheme, origin or limiter identity.
const trustProxyValue = nonEmpty(process.env.ZANE_TRUST_PROXY);
if (trustProxyValue && trustProxyValue !== "true" && trustProxyValue !== "false" && !/^\d+$/.test(trustProxyValue) && !["loopback", "uniquelocal", "linklocal", "uniquelocal:0:0:0:0:0:0:0", "linklocal:0:0:0:0:0:0:0"].includes(trustProxyValue)) {
  throw new Error("ZANE_TRUST_PROXY 只接受 loopback / linklocal / uniquelocal、跳数或 true/false");
}
export const trustProxySetting: boolean | number | string | undefined =
  trustProxyValue === undefined ? undefined
    : trustProxyValue === "true" ? true
      : trustProxyValue === "false" ? false
        : /^\d+$/.test(trustProxyValue) ? Number(trustProxyValue)
          : trustProxyValue;

/** Exact public origins accepted on cookie-authenticated writes, e.g. "https://studio.example". */
export const publicOrigins: readonly string[] = (nonEmpty(process.env.ZANE_PUBLIC_ORIGIN) ?? "")
  .split(",")
  .map(value => value.trim())
  .filter(Boolean)
  .map(value => {
    try {
      const parsed = new URL(value);
      if (parsed.protocol !== "http:" && parsed.protocol !== "https:") throw new Error("protocol");
      if (parsed.pathname !== "/" || parsed.search || parsed.hash) throw new Error("path");
      return parsed.protocol + "//" + parsed.host.toLowerCase();
    } catch {
      throw new Error("ZANE_PUBLIC_ORIGIN 必须是无路径的完整来源，如 https://studio.example");
    }
  });
if (publicOrigins.length > 0 && trustProxySetting === undefined) {
  throw new Error("配置 ZANE_PUBLIC_ORIGIN 时必须同时配置 ZANE_TRUST_PROXY");
}

export const loginLimitOptions = {
  windowMs: loginWindowSeconds === undefined ? undefined : loginWindowSeconds * 1000,
  accountAttempts: loginNumber("ZANE_LOGIN_ACCOUNT_ATTEMPTS"),
  sourceAttempts: loginNumber("ZANE_LOGIN_SOURCE_ATTEMPTS"),
  maxConcurrent: loginNumber("ZANE_LOGIN_MAX_CONCURRENT"),
};
