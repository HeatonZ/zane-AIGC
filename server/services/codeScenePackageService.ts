import { createHash, randomUUID } from "node:crypto";
import { readdir, readFile } from "node:fs/promises";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { AsyncLocalStorage } from "node:async_hooks";

import { z } from "zod";

import type { JsonValue, RunInputField, RunRecord, RunSubmitter, SavedSettings } from "../domain/types.js";
import { asRecord, isMediaWorkflowType } from "../domain/workflowValues.js";
import { HttpError } from "../errors.js";
import { log as writeLog } from "../observability/logger.js";
import { redactErrorText } from "../security/errorHandler.js";
import type { AiSceneService } from "./aiSceneService.js";
import type { AccessService, Identity } from "./accessService.js";
import type { AssetService } from "./assetService.js";
import type { CreditService } from "./creditService.js";
import type { RunInputQuery } from "../ai/accessSchemas.js";
import { fromUnits, hasAtMostTwoDecimals, normalizePoints, toUnits } from "../domain/creditUnits.js";
import { workflowInputIssue } from "../domain/inputValidation.js";
import { packageRunInputs } from "./runDetailService.js";
import { validatePresentation, type PackagePresentation } from "../domain/packageContracts.js";
import type { RunCreditPlan } from "../domain/scenePricing.js";
import type { RunService } from "./runService.js";
import type { SqliteStore } from "../storage/sqliteStore.js";

export const PACKAGE_ID_PATTERN = /^[a-zA-Z0-9][a-zA-Z0-9_.-]*$/;
/** 场景包唯一计费判定：只认服务端会话角色，客户端传入的 admin/isAdmin 字段不参与。 */
export function isScenePackageBillableIdentity(identity?: Identity): boolean {
  return Boolean(identity && identity.role !== "admin");
}
const STORE_KEY_PATTERN = /^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,200}$/;
// 必须与配置型场景包的 `packageRuns` 集合分开：两者记录形状不同，共用会让读取方互相污染。
const PACKAGE_RUNS_COLLECTION = "codeScenePackageRuns";
const PACKAGE_STORE_COLLECTION = "codeScenePackageStore";
const PACKAGE_CONFIG_COLLECTION = "codePackageConfigs";
const executorSchema = z.object({
  sceneId: z.string().min(1),
  versionId: z.string().min(1),
});
/** 无执行器的本地包只能 opt-in 这些非模型动作；生成模型动作仍必须走固定版本执行器。 */
const LOCAL_PACKAGE_ACTIONS = ["bootstrap", "import", "rules", "review", "task.tick"] as const;
const localExecutionPolicySchema = z.object({
  mode: z.literal("local"),
  actions: z.array(z.enum(LOCAL_PACKAGE_ACTIONS)).min(1).max(LOCAL_PACKAGE_ACTIONS.length),
}).strict();
/**
 * 多场景执行清单的一项：`key` 是包代码里用来选场景的名字，sceneId/versionId 是固定发布版。
 * 一个包可以声明多条（如短剧的「四视图 / 场景图 / 分镜 / 出片」），代码用 framework.scenes.run({ scene: key }) 选。
 */
const executorEntrySchema = z.object({
  key: z.string().min(1).max(64).regex(/^[A-Za-z0-9_.-]+$/, "场景键只允许字母、数字、下划线、点与短横线"),
  sceneId: z.string().min(1),
  versionId: z.string().min(1),
});
const executorsSchema = z.array(executorEntrySchema).max(32);

const configDocumentSchema = z.object({
  id: z.string().min(1),
  revision: z.int().min(0),
  enabled: z.boolean(),
  executor: executorSchema.nullable().optional(),
  /** 多场景清单：与 executor 并存，两者都声明时以清单为准（executor 视作清单第一项）。 */
  executors: executorsSchema.optional(),
  inputs: z.array(z.object({
    key: z.string().min(1).max(200),
    label: z.string().max(200).optional(),
    required: z.boolean().optional(),
    defaultValue: z.unknown().optional(),
  }).strict()).max(200).optional(),
  presentation: z.record(z.string(), z.unknown()).optional(),
  pricing: z.record(z.string(), z.unknown()).optional(),
  updatedAt: z.string().optional(),
}).strict();

export type CodeScenePackageConfigDocument = z.output<typeof configDocumentSchema>;
const DEFAULT_ENTRY = "index.mjs";
const MAX_STORE_VALUE_BYTES = 1_000_000;
const MAX_ERROR_LENGTH = 500;

const packageJsonSchema = z.object({
  zaneScenePackage: z.object({
    title: z.string().min(1),
    version: z.string().min(1),
    // 规格 §2：executor 可省略，省略时取管理端配置（管理端为准）。
    executor: executorSchema.optional(),
    executionPolicy: localExecutionPolicySchema.optional(),
    /** 多场景清单：短剧这类一条流水线要用多个场景的包，用清单声明，代码按 key 选。 */
    executors: executorsSchema.optional(),
    inputs: z.array(z.record(z.string(), z.unknown())).optional(),
    entry: z.string().min(1).optional(),
    // 服务页面与定价属于包自身：代码工程要能自描述「用户打开看到什么、跑一次多少钱」，
    // 否则每上一个包都要人工到管理端补配置。管理端配置仍可覆盖（见 decorateStatus）。
    summary: z.string().max(200).optional(),
    description: z.string().max(4000).optional(),
    presentation: z.record(z.string(), z.unknown()).optional(),
    pricing: z.record(z.string(), z.unknown()).optional(),
  }),
});

export interface CodeScenePackageExecutor {
  sceneId: string;
  versionId: string;
}

/** 多场景清单的一项：key 是包代码里的选择名，sceneId/versionId 固定发布版。 */
export interface CodeScenePackageExecutorEntry extends CodeScenePackageExecutor {
  key: string;
}

/**
 * 包自带的定价声明：与配置型包的 `packagePricing` 同构，单位是积分（最多两位小数）。
 * 代码包的调用次数由包代码决定，提交时无法预知，所以这里只声明「每个计价项一次多少钱」。
 */
const packagePricingSchema = z.object({
  version: z.literal(1),
  base: z.number().min(0).max(1_000_000).refine(hasAtMostTwoDecimals, "基础分最多两位小数").default(0),
  items: z.record(z.string(), z.object({
    unit: z.enum(["per_call", "per_item"]),
    credits: z.number().min(0).max(1_000_000).refine(hasAtMostTwoDecimals, "单价最多两位小数"),
  })).default({}),
}).strict();

/** package.json 里声明的元数据：executor 可省略（省略时取管理端配置）。 */
export interface DeclaredScenePackageManifest {
  title: string;
  version: string;
  executor?: CodeScenePackageExecutor;
  /** 本地受限包策略；声明后可不配 executor，但只接受这里列举的动作。 */
  executionPolicy?: { mode: "local"; actions: ReadonlyArray<(typeof LOCAL_PACKAGE_ACTIONS)[number]> };
  /** 多场景清单（可选）：一条流水线要用多个场景时声明，代码按 key 选。 */
  executors?: CodeScenePackageExecutorEntry[];
  inputs: Array<Record<string, unknown>>;
  entry: string;
  /** 一句话说明与详情，用户面目录/详情直接读包自己的声明。 */
  summary?: string;
  description?: string;
  /** 服务页面（PackagePresentation）与定价（PackagePricing），随包自描述。 */
  presentation?: Record<string, unknown>;
  pricing?: Record<string, unknown>;
}

/** 已解析的执行契约：单场景包一定有 executor；多场景包用 executors，此时 executor 可省略。 */
export interface CodeScenePackageManifest extends DeclaredScenePackageManifest {
  executor?: CodeScenePackageExecutor;
}

export type CodeScenePackageStatus = "ok" | "error" | "disabled";

export interface CodeScenePackageConfig {
  id: string;
  revision: number;
  enabled: boolean;
  /** null = 显式清空管理端覆盖，回退 package.json 默认值。 */
  executor?: { sceneId: string; versionId: string } | null;
  inputs?: Array<{ key: string; label?: string; required?: boolean; defaultValue?: unknown }>;
  presentation?: Record<string, unknown>;
  pricing?: Record<string, unknown>;
  updatedAt?: string;
}

export interface CodeScenePackageRegistryEntry {
  packageId: string;
  status: CodeScenePackageStatus;
  directory: string;
  error?: string;
  manifest?: DeclaredScenePackageManifest;
  entryPath?: string;
  loadedAt?: string;
  enabled: boolean;
  executor?: { sceneId: string; versionId: string };
  config?: CodeScenePackageConfig;
  revision?: number;
}

export interface CodeScenePackageRun {
  id: string;
  revision: number;
  kind: "code-scene-package";
  packageId: string;
  packageTitle: string;
  executorSceneId: string;
  executorVersionId: string;
  packageRunId: string;
  ownerUserId: string;
  submitter?: RunSubmitter;
  status: "running" | "completed" | "failed" | "cancelled";
  createdAt: string;
  updatedAt: string;
  finishedAt?: string;
  runIds: string[];
  error?: string;
  errorCode?: string;
  result?: JsonValue;
  /** 提交时的输入快照：用户面「再做一次」与原始输入读取都以它为准，改版不影响历史。 */
  inputValues?: Record<string, JsonValue>;
  /** 该次运行固化的输入契约（字段来自提交时的包声明），历史读取不跟随磁盘改动。 */
  inputFields?: Array<Record<string, unknown>>;
  /** 本次运行的上限价与实际结算；未配置定价时不写。 */
  credit?: { total: number; settlement?: { settledAt: string; charged: number; refunded: number } };
  /** 用户取消的时间；有值时 status 一定是 cancelled。 */
  cancelledAt?: string;
}

export interface CodeScenePackageFramework {
  env: {
    projectDirectory: string;
    workbenchBaseUrl: string;
    packageId: string;
    packageRunId: string;
    /** 由 host 从已认证身份派生；本地私有包的状态与调试日志都应带这个值。 */
    ownerUserId: string;
    ownerScope: string;
  };
  package: { packageId: string; title: string; version: string };
  scenes: {
    /** 本包声明过的场景清单：key 用于 run({ scene: key }) 选场景。 */
    list(): Array<{ key: string; sceneId: string; versionId: string }>;
    run(input?: unknown): Promise<{
      runId: string;
      status: string;
      sceneId: string;
      versionId: string;
      runTitle: string;
      packageRunId: string;
    }>;
    wait(runId: string, options?: { timeoutMs?: number; signal?: AbortSignal }): Promise<RunRecord>;
    cancel(runId: string): Promise<{ runId: string; status: string }>;
    outputs(runId: string): Promise<{ runId: string; status: string; outputs: RunRecord["outputs"] }>;
  };
  assets: {
    save(nameOrInput: unknown, mediaValue?: unknown): Promise<unknown>;
  };
  store: {
    get(key: string): Promise<{ value: JsonValue; revision: number } | undefined>;
    set(key: string, value: unknown, options?: { expectedRevision?: number }): Promise<{ revision: number }>;
  };
  log(level: "info" | "warn" | "error", message: string, fields?: Record<string, unknown>): void;
}

export interface CodeScenePackageDependencies {
  store: SqliteStore;
  scenes: Pick<AiSceneService, "prepare">;
  runs: Pick<RunService, "submit" | "wait" | "cancel" | "getRun">;
  assets?: Pick<AssetService, "save">;
  /** 积分账本：用户面路径的预扣/结算唯一入口；未接线时只按操作员身份跑、不计费。 */
  credits?: Pick<CreditService, "balance" | "reserve" | "release" | "settlePackage">;
  /** 包授权（packageIds）与身份刷新：用户面路径必须用它判定，管理员不受限。 */
  access?: Pick<AccessService, "authorizePackage" | "refresh">;
  /** 周期任务每轮复核权限、余额与已固定场景；不传则不会启动任何自动任务。 */
  authorizeTaskRound?(identity: Identity, packageId: string, manifest: CodeScenePackageManifest): Promise<void> | void;
  loadSettings(): Promise<SavedSettings>;
  workbenchBaseUrl?(): string;
  packagesRoot?(projectDirectory: string): string;
  resolveOwner?(): { ownerUserId: string; submitter?: RunSubmitter } | undefined;
  importEntry?(url: string): Promise<unknown>;
  now?(): Date;
}

/** 由已认证身份派生，不接受包输入或请求体里的 userId；只用于隔离键，不暴露身份原文。 */
export function ownerScopeOf(ownerUserId: string): string {
  return "u_" + createHash("sha256").update(ownerUserId).digest("hex").slice(0, 32);
}

/** 一次运行的身份与计费上下文：用户面路径由路由传入，管理端路径回退操作员。 */
export interface CodeScenePackageInvocation {
  identity?: Identity;
  /** 用户面提交时的包运行ID（幂等键）：同ID重放返回同一条记录，不重复执行。 */
  packageRunId?: string;
  inputValues?: Record<string, JsonValue>;
  runTitle?: string;
  /** host 内部复核用：包写入这个状态键时，必须在提交瞬间仍等于该 revision。 */
  expectedStore?: { key: string; revision: number };
}

interface InvocationContext {
  packageRunId: string;
  projectDirectory: string;
  ownerUserId: string;
  ownerScope: string;
  submitter?: RunSubmitter;
  runIds: string[];
  signal?: AbortSignal;
  expectedStore?: { key: string; revision: number };
}

export interface TaskHookContext {
  action: string;
  inputs: Record<string, JsonValue>;
  runId: string;
  signal: AbortSignal;
  log: (level: "info" | "warn" | "error", message: string, fields?: Record<string, unknown>) => void;
}

export type PackageTaskHookName = "start" | "pause" | "tick" | "dispose";

interface PackageTaskState {
  identity: Identity;
  packageId: string;
  controller: AbortController;
  timer?: NodeJS.Timeout;
  inFlight?: Promise<void>;
  inFlightPackageRunId?: string;
  /** 暂停后重启时等待上一轮真正结算，避免旧轮次与新轮次并发写同一份状态。 */
  barrier?: Promise<void>;
  rounds: number;
  stopped: boolean;
  error?: string;
}

interface LoadedPackage {
  packageId: string;
  directory: string;
  projectDirectory: string;
  manifest: CodeScenePackageManifest;
  /** 生效的执行场景：管理端配置优先，package.json 只作默认值（规格 §2/§6）。多场景包可省略。 */
  executor?: CodeScenePackageExecutor;
  entryPath: string;
  framework: CodeScenePackageFramework;
  run: (input: unknown) => unknown;
  taskHooks?: Partial<Record<PackageTaskHookName, (input: TaskHookContext) => unknown>>;
  loadedAt: string;
}

function validPackageFieldValue(field: { type: string; options?: string[]; maximum?: number; minimum?: number }, value: unknown): boolean {
  if (field.type === "text" || field.type === "textarea") return typeof value === "string" && (!field.maximum || value.length <= field.maximum);
  if (field.type === "number") return typeof value === "number" && Number.isFinite(value) && (field.minimum === undefined || value >= field.minimum) && (field.maximum === undefined || value <= field.maximum);
  if (field.type === "select") return typeof value === "string" && (!field.options || field.options.includes(value));
  if (field.type === "json") return value !== undefined;
  if (field.type === "image_list" || field.type === "audio_list") return Array.isArray(value) && (!field.maximum || value.length <= field.maximum);
  return false;
}

const OPERATOR_IDENTITY = {
  ownerUserId: "@operator",
  submitter: { userId: "@operator", username: "operator", displayName: "运维管理员" },
};

export class CodeScenePackageService {
  private readonly entries = new Map<string, LoadedPackage>();
  private readonly statuses = new Map<string, CodeScenePackageRegistryEntry>();
  private readonly active = new AsyncLocalStorage<InvocationContext>();
  private readonly busy = new Set<string>();
  private importCounter = 0;
  private readonly tasks = new Map<string, PackageTaskState>();
  private disposed = false;

  constructor(private readonly deps: CodeScenePackageDependencies) {}

  private now(): Date {
    return this.deps.now ? this.deps.now() : new Date();
  }

  private rootFor(projectDirectory: string): string {
    return this.deps.packagesRoot ? this.deps.packagesRoot(projectDirectory) : path.join(projectDirectory, "scene-packages");
  }

  private async projectDirectory(): Promise<string> {
    const settings = await this.deps.loadSettings();
    return settings.projectDirectory;
  }

  private safeError(error: unknown): string {
    const text = error instanceof Error ? error.message : String(error);
    return redactErrorText(text).replace(/\s+/g, " ").trim().slice(0, MAX_ERROR_LENGTH);
  }

  list(): CodeScenePackageRegistryEntry[] {
    return [...this.statuses.values()].sort((left, right) => left.packageId.localeCompare(right.packageId));
  }

  get(packageId: string): CodeScenePackageRegistryEntry | undefined {
    return this.statuses.get(packageId);
  }

  /**
   * 这个 packageId 是否由代码子工程提供（已加载成功、已启用）。
   * 用户面目录靠它裁决「同 ID 时谁上场」：代码包在就是代码包，配置型同 ID 包不再出现。
   */
  offers(packageId: string): boolean {
    const entry = this.statuses.get(packageId);
    return Boolean(entry && entry.status === "ok" && entry.enabled && entry.manifest);
  }

  /**
   * 这条运行是否属于代码包（按集合存在性判断，与调用者身份无关）。
   * 用户面的 `package-runs*` 用它分流：代码包记录在 codeScenePackageRuns，
   * 历史配置型记录在 packageRuns，两个集合的 ID 空间不重叠。
   */
  async ownsRun(packageRunId: string): Promise<boolean> {
    if (!packageRunId) return false;
    return Boolean(await this.getPackageRun(packageRunId));
  }

  async loadAll(): Promise<{ loaded: number; failed: number; disabled: number; packages: CodeScenePackageRegistryEntry[] }> {
    this.disposed = false;
    const project = await this.projectDirectory();
    this.statuses.clear();
    this.entries.clear();
    if (!project) return { loaded: 0, failed: 0, disabled: 0, packages: [] };

    const root = this.rootFor(project);
    let dirents: Array<{ name: string; isDirectory(): boolean }>;
    try {
      dirents = await readdir(root, { withFileTypes: true });
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT") return { loaded: 0, failed: 0, disabled: 0, packages: [] };
      const failure: CodeScenePackageRegistryEntry = { packageId: root, status: "error", directory: root, error: this.safeError(error), loadedAt: this.now().toISOString(), enabled: true };
      this.statuses.set(root, failure);
      return { loaded: 0, failed: 1, disabled: 0, packages: [failure] };
    }

    const ids = dirents.filter((entry) => entry.isDirectory()).map((entry) => entry.name).sort();
    for (const id of ids) await this.loadOne(project, id, root);

    const packages = this.list();
    const loaded = packages.filter((entry) => entry.status === "ok").length;
    const failed = packages.filter((entry) => entry.status === "error").length;
    const disabled = packages.filter((entry) => entry.status === "disabled").length;
    // 启动日志按业务口径给一行可读汇总（验收依赖这一行），明细另走 scene_package.* 事件。
    writeLog(failed ? "warn" : "info", `已加载 ${loaded} 个场景包：${packages.filter((entry) => entry.status === "ok").map((entry) => entry.packageId).join(", ") || "无"}`, { loaded, failed, disabled, packages: packages.map((entry) => ({ packageId: entry.packageId, status: entry.status })) });
    return { loaded, failed, disabled, packages };
  }

  private configFor(project: string, packageId: string): CodeScenePackageConfigDocument | undefined {
    const raw = this.deps.store.getDocument<unknown>(project, PACKAGE_CONFIG_COLLECTION, packageId);
    if (raw === undefined) return undefined;
    const parsed = configDocumentSchema.safeParse(raw);
    return parsed.success ? parsed.data : undefined;
  }

  private effectiveExecutor(config: CodeScenePackageConfigDocument | undefined, manifest: DeclaredScenePackageManifest): CodeScenePackageExecutor | undefined {
    return config?.executor ?? manifest.executor;
  }

  /**
   * 生效的场景清单：管理端配置优先，其次 package.json；两者都没写 executors 时，
   * 把旧的单 executor 包成一项（key = "default"），旧包因此不需要改一行代码。
   * 清单非空即视为「多场景包」，sceneRun 允许按 key 选；单场景包仍只认配置的那一个场景。
   */
  private effectiveExecutors(
    config: CodeScenePackageConfigDocument | undefined,
    manifest: DeclaredScenePackageManifest,
  ): CodeScenePackageExecutorEntry[] {
    const declared = config?.executors ?? manifest.executors;
    if (declared?.length) return declared;
    const single = this.effectiveExecutor(config, manifest);
    return single ? [{ key: "default", ...single }] : [];
  }

  /** 清单里按 key 找场景；key 省略时取第一项（单场景包等价于原来的唯一执行场景）。 */
  private pickExecutor(
    executors: CodeScenePackageExecutorEntry[],
    key: unknown,
  ): CodeScenePackageExecutorEntry | undefined {
    if (!executors.length) return undefined;
    if (key === undefined || key === null || key === "") return executors[0];
    if (typeof key !== "string") return undefined;
    return executors.find((entry) => entry.key === key);
  }

  /**
   * 运行记录/日志上的「执行场景」字段。多场景包没有唯一执行场景，
   * 用第一项占位（保持字段非空、可读），真实用哪个场景看该次子运行。
   */
  private primaryExecutor(manifest: CodeScenePackageManifest): CodeScenePackageExecutor {
    const declared = manifest.executors?.length ? manifest.executors : manifest.executor ? [{ key: "default", ...manifest.executor }] : [];
    return declared[0] ?? { sceneId: "", versionId: "" };
  }

  private decorateStatus(project: string, entry: CodeScenePackageRegistryEntry): CodeScenePackageRegistryEntry {
    const config = this.configFor(project, entry.packageId);
    const manifest = entry.manifest;
    const enabled = config?.enabled ?? true;
    const executor = manifest ? this.effectiveExecutor(config, manifest) : config?.executor ?? undefined;
    return {
      ...entry,
      enabled,
      ...(config ? { config, revision: config.revision } : { revision: 0 }),
      ...(executor ? { executor } : {}),
      ...(enabled ? {} : { status: "disabled" as const }),
    };
  }

  async getAdminList(): Promise<{ packages: CodeScenePackageRegistryEntry[]; nextAction: "configure_code_package" }> {
    const project = await this.projectDirectory();
    if (!project) throw new HttpError(409, "请先配置项目目录", "PROJECT_NOT_CONFIGURED");
    const root = this.rootFor(project);
    let names: string[] = [];
    try {
      names = (await readdir(root, { withFileTypes: true })).filter((entry) => entry.isDirectory()).map((entry) => entry.name).sort();
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
    }
    // 保留 registry 中启动时失败的目录状态；同时也能呈现启动后新增的磁盘目录。
    const ids = new Set([...names, ...this.statuses.keys()].filter((id) => id && id !== root));
    const packages: CodeScenePackageRegistryEntry[] = [];
    for (const packageId of [...ids].sort()) {
      let entry = this.statuses.get(packageId);
      if (!entry && names.includes(packageId)) {
        entry = await this.loadOne(project, packageId, root);
      }
      if (!entry) continue;
      packages.push(this.decorateStatus(project, entry));
    }
    return { packages, nextAction: "configure_code_package" };
  }

  async updateConfig(packageId: string, raw: unknown): Promise<{ package: CodeScenePackageRegistryEntry; nextAction: "reload_code_package" }> {
    if (!PACKAGE_ID_PATTERN.test(packageId)) throw new HttpError(400, "场景包ID无效", "INVALID_PACKAGE_ID", { packageId });
    const project = await this.projectDirectory();
    if (!project) throw new HttpError(409, "请先配置项目目录", "PROJECT_NOT_CONFIGURED");
    const body = asRecord(raw) ?? {};
    const current = this.configFor(project, packageId);
    const expectedRevision = body.revision;
    if (!Number.isSafeInteger(expectedRevision) || (expectedRevision as number) < 0) throw new HttpError(400, "revision 无效", "INVALID_CODE_PACKAGE_REVISION");
    if ((current?.revision ?? 0) !== expectedRevision) throw new HttpError(409, "场景包配置已变化，请重新读取", "CODE_PACKAGE_REVISION_CONFLICT", { currentRevision: current?.revision ?? 0 });
    const manifestEntry = this.statuses.get(packageId);
    const manifest = manifestEntry?.manifest;
    const next = {
      id: packageId,
      revision: expectedRevision as number,
      enabled: typeof body.enabled === "boolean" ? body.enabled : current?.enabled ?? true,
      executor: body.executor === null ? null : body.executor === undefined ? current?.executor ?? null : body.executor,
      executors: body.executors === undefined ? current?.executors : body.executors,
      inputs: Array.isArray(body.inputs) ? body.inputs : current?.inputs ?? [],
      ...(body.presentation !== undefined ? { presentation: body.presentation } : current?.presentation ? { presentation: current.presentation } : {}),
      ...(body.pricing !== undefined ? { pricing: body.pricing } : current?.pricing ? { pricing: current.pricing } : {}),
      updatedAt: this.now().toISOString(),
    };
    const parsed = configDocumentSchema.safeParse(next);
    if (!parsed.success) throw new HttpError(400, "场景包配置格式无效", "INVALID_CODE_PACKAGE_CONFIG", { issues: parsed.error.issues.map((issue) => ({ path: issue.path.join("."), message: issue.message })) });
    const effective = parsed.data.executor ?? manifest?.executor;
    const effectiveList = this.effectiveExecutors(parsed.data, manifest ?? { title: "", version: "", inputs: [], entry: "" });
    if (parsed.data.enabled && !effectiveList.length && (!effective?.sceneId || !effective.versionId)) throw new HttpError(400, "必须选择执行场景和已发布版本", "CODE_PACKAGE_EXECUTOR_REQUIRED");
    try {
      const saved = this.deps.store.putDocumentChecked(project, PACKAGE_CONFIG_COLLECTION, parsed.data, expectedRevision as number);
      if (!saved.enabled) {
        this.entries.delete(packageId);
        const old = this.statuses.get(packageId);
        if (old) this.statuses.set(packageId, { ...old, enabled: false, status: "disabled", config: saved, revision: saved.revision });
      } else {
        const old = this.statuses.get(packageId);
        if (old) this.statuses.set(packageId, this.decorateStatus(project, { ...old, enabled: true, config: saved, revision: saved.revision }));
      }
      const entry = this.statuses.get(packageId);
      if (!entry) throw new HttpError(404, "磁盘上没有此场景包", "CODE_PACKAGE_NOT_FOUND", { packageId });
      return { package: this.decorateStatus(project, entry), nextAction: "reload_code_package" };
    } catch (error) {
      if ((error as Error).message === "DOCUMENT_CONFLICT") {
        const latest = this.configFor(project, packageId);
        throw new HttpError(409, "场景包配置已变化，请重新读取", "CODE_PACKAGE_REVISION_CONFLICT", { currentRevision: latest?.revision ?? 0 });
      }
      throw error;
    }
  }

  async reload(packageId: string): Promise<CodeScenePackageRegistryEntry> {
    if (!PACKAGE_ID_PATTERN.test(packageId)) {
      const error = new HttpError(400, "场景包ID无效", "INVALID_PACKAGE_ID", { packageId });
      const status: CodeScenePackageRegistryEntry = { packageId, status: "error", directory: "", enabled: true, revision: 0, error: this.safeError(error), loadedAt: this.now().toISOString() };
      this.statuses.set(packageId, status);
      this.entries.delete(packageId);
      throw error;
    }
    const project = await this.projectDirectory();
    if (!project) throw new HttpError(409, "请先配置项目目录", "PROJECT_NOT_CONFIGURED");
    return this.loadOne(project, packageId, this.rootFor(project));
  }

  private async loadOne(project: string, packageId: string, root: string): Promise<CodeScenePackageRegistryEntry> {
    this.stopPackageTasks(packageId, "package reload");
    const directory = path.join(root, packageId);
    const loadedAt = this.now().toISOString();

    if (!PACKAGE_ID_PATTERN.test(packageId)) {
      const entry: CodeScenePackageRegistryEntry = { packageId, status: "error", directory, enabled: true, revision: 0, error: "场景包目录名无效：只允许字母、数字、下划线、点与短横线，且必须以字母或数字开头", loadedAt };
      this.statuses.set(packageId, entry);
      this.entries.delete(packageId);
      return entry;
    }

    try {
      const declared = await this.readManifest(packageId, directory);
      const config = this.configFor(project, packageId);
      const enabled = config?.enabled ?? true;
      const executor = this.effectiveExecutor(config, declared);
      // 多场景包没有单一 executor，但清单非空同样算「已配置执行场景」。
      const executors = this.effectiveExecutors(config, declared);
      const localPolicy = declared.executionPolicy?.mode === "local" ? declared.executionPolicy : undefined;
      // 管理端配置为准（规格 §2/§6）：package.json 只作默认值。缺执行场景时该包不可运行，
      // 但磁盘代码仍要能列出来，让管理员在配置面板里补选。
      const manifest: DeclaredScenePackageManifest = declared;
      if (!enabled) {
        const status: CodeScenePackageRegistryEntry = {
          packageId, status: "disabled", directory, manifest, enabled: false,
          ...(executor ? { executor } : {}),
          ...(config ? { config, revision: config.revision } : { revision: 0 }),
          loadedAt,
        };
        this.statuses.set(packageId, status);
        this.entries.delete(packageId);
        writeLog("info", "scene_package.disabled", { packageId, directory });
        return status;
      }
      if (!executor && !executors.length && !localPolicy) {
        throw new HttpError(400, "未配置执行场景：请在此场景包的配置面板选择执行场景与已发布版本", "CODE_PACKAGE_EXECUTOR_REQUIRED", { packageId });
      }
      const resolved: CodeScenePackageManifest = {
        ...manifest,
        ...(executor ? { executor } : {}),
        ...(executors.length > 1 ? { executors } : {}),
        ...(localPolicy ? { executionPolicy: localPolicy } : {}),
      };
      const entryPath = path.resolve(directory, resolved.entry);
      const relative = path.relative(directory, entryPath);
      if (!relative || relative.startsWith("..") || path.isAbsolute(relative)) {
        throw new HttpError(400, "场景包入口不能指向包目录之外", "PACKAGE_ENTRY_INVALID", { packageId, entry: manifest.entry });
      }

      const extension = path.extname(entryPath).toLowerCase();
      if (extension !== ".mjs" && extension !== ".js" && extension !== ".ts" && extension !== ".mts" && extension !== ".cts") {
        throw new HttpError(400, "场景包入口扩展名不支持：" + manifest.entry, "PACKAGE_ENTRY_UNSUPPORTED", { packageId, entry: manifest.entry });
      }

      const importer = this.deps.importEntry ?? ((url: string) => import(url));
      const imported = await importer(pathToFileURL(entryPath).href + "?v=" + ++this.importCounter);
      const moduleRecord = asRecord(imported);
      const factory = moduleRecord?.default;
      if (typeof factory !== "function") {
        throw new HttpError(400, "场景包入口缺少 default 工厂函数", "PACKAGE_ENTRY_INVALID", { packageId });
      }

      const framework = this.createFramework(packageId, resolved);
      let created: unknown;
      try {
        created = await (factory as (framework: CodeScenePackageFramework) => unknown)(framework);
      } catch (error) {
        throw new HttpError(500, "场景包工厂执行失败：" + this.safeError(error), "PACKAGE_FACTORY_FAILED", { packageId });
      }
      const run = asRecord(created)?.run;
      if (typeof run !== "function") {
        throw new HttpError(400, "场景包工厂必须返回 { run }", "PACKAGE_ENTRY_INVALID", { packageId });
      }
      const taskRaw = asRecord(created)?.task as Record<string, unknown> | undefined;
      const taskHooks: NonNullable<LoadedPackage["taskHooks"]> = {};
      for (const name of ["start", "pause", "tick", "dispose"] as const) {
        const hook = taskRaw?.[name];
        if (typeof hook === "function") taskHooks[name] = hook as (input: TaskHookContext) => unknown;
      }

      const loaded: LoadedPackage = {
        packageId,
        directory,
        projectDirectory: project,
        manifest: resolved,
        executor,
        entryPath,
        framework,
        run: run as (input: unknown) => unknown,
        ...(Object.keys(taskHooks).length ? { taskHooks } : {}),
        loadedAt,
      };
      this.entries.set(packageId, loaded);

      const status: CodeScenePackageRegistryEntry = {
        packageId,
        status: "ok",
        directory,
        manifest,
        enabled: true,
        executor,
        ...(config ? { config, revision: config.revision } : { revision: 0 }),
        entryPath,
        loadedAt,
      };
      this.statuses.set(packageId, status);
      writeLog("info", "scene_package.loaded", { packageId, directory, title: manifest.title, version: manifest.version });
      return status;
    } catch (error) {
      const message = this.safeError(error);
      const config = this.configFor(project, packageId);
      const status: CodeScenePackageRegistryEntry = {
        packageId, status: "error", directory, error: message, loadedAt,
        enabled: config?.enabled ?? true,
        ...(config?.executor ? { executor: config.executor } : {}),
        ...(config ? { config, revision: config.revision } : { revision: 0 }),
      };
      this.statuses.set(packageId, status);
      this.entries.delete(packageId);
      writeLog("warn", "scene_package.load_failed", { packageId, directory, error: message });
      return status;
    }
  }

  private async readManifest(packageId: string, directory: string): Promise<DeclaredScenePackageManifest> {
    let text: string;
    try {
      text = await readFile(path.join(directory, "package.json"), "utf8");
    } catch {
      throw new HttpError(404, "场景包缺少 package.json", "PACKAGE_MANIFEST_MISSING", { packageId });
    }
    let parsed: unknown;
    try {
      parsed = JSON.parse(text);
    } catch (error) {
      throw new HttpError(400, "package.json 不是有效 JSON：" + this.safeError(error), "PACKAGE_MANIFEST_INVALID", { packageId });
    }
    const result = packageJsonSchema.safeParse(parsed);
    if (!result.success) {
      throw new HttpError(400, "场景包元数据无效：" + result.error.issues.map((issue) => issue.path.join(".") + ": " + issue.message).join("; "), "PACKAGE_MANIFEST_INVALID", { packageId });
    }
    const meta = result.data.zaneScenePackage;
    return {
      title: meta.title,
      version: meta.version,
      executor: meta.executor,
      ...(meta.executionPolicy ? { executionPolicy: meta.executionPolicy } : {}),
      ...(meta.executors?.length ? { executors: meta.executors } : {}),
      inputs: meta.inputs ?? [],
      entry: meta.entry ?? DEFAULT_ENTRY,
      ...(meta.summary ? { summary: meta.summary } : {}),
      ...(meta.description ? { description: meta.description } : {}),
      ...(meta.presentation ? { presentation: meta.presentation } : {}),
      ...(meta.pricing ? { pricing: meta.pricing } : {}),
    };
  }

  private createFramework(packageId: string, manifest: CodeScenePackageManifest): CodeScenePackageFramework {
    const service = this;
    const userScoped = () => service.isPrivateWorkbench(service.active.getStore()?.projectDirectory ?? "", packageId, manifest);
    return {
      env: {
        get projectDirectory() {
          return service.active.getStore()?.projectDirectory ?? "";
        },
        get workbenchBaseUrl() {
          return service.deps.workbenchBaseUrl ? service.deps.workbenchBaseUrl() : "";
        },
        packageId,
        get packageRunId() {
          return service.active.getStore()?.packageRunId ?? "";
        },
        get ownerUserId() {
          return service.active.getStore()?.ownerUserId ?? "";
        },
        get ownerScope() {
          return service.active.getStore()?.ownerScope ?? "";
        },
      },
      package: { packageId, title: manifest.title, version: manifest.version },
      scenes: {
        list: () => {
          const config = service.configFor(service.active.getStore()?.projectDirectory ?? "", packageId);
          return service.effectiveExecutors(config, manifest).map((entry) => ({ key: entry.key, sceneId: entry.sceneId, versionId: entry.versionId }));
        },
        run: (input) => service.sceneRun(packageId, manifest, input),
        wait: (runId, options) => service.sceneWait(runId, options),
        cancel: (runId) => service.sceneCancel(runId),
        outputs: (runId) => service.sceneOutputs(runId),
      },
      assets: {
        save: (nameOrInput, mediaValue) => service.assetSave(nameOrInput, mediaValue),
      },
      store: {
        get: (key) => service.storeGet(packageId, key, userScoped()),
        set: (key, value, options) => service.storeSet(packageId, key, value, options, userScoped()),
      },
      log: (level, message, fields) => service.packageLog(packageId, manifest, level, message, fields),
    };
  }

  private requireContext(): InvocationContext {
    const context = this.active.getStore();
    if (!context) throw new HttpError(409, "场景包框架方法只能在 run() 执行期间调用", "PACKAGE_CONTEXT_MISSING");
    return context;
  }

  private async sceneRun(packageId: string, manifest: CodeScenePackageManifest, raw: unknown): Promise<{
    runId: string;
    status: string;
    sceneId: string;
    versionId: string;
    runTitle: string;
    packageRunId: string;
  }> {
    const context = this.requireContext();
    const body = asRecord(raw) ?? {};
    const suppliedSceneId = body.sceneId;
    const suppliedVersionId = body.versionId;
    const inputsBody = asRecord(body.inputs);

    // 选场景：清单里按 key 选（多场景包），或用旧的单 executor（单场景包）。
    // 两种形态都必须落在包声明过的场景上——执行归属仍归父工程，不能临时指定任意场景。
    const executors = this.effectiveExecutors(this.configFor(context.projectDirectory, packageId), manifest);
    const requestedKey = body.scene ?? body.sceneKey;
    const chosen = this.pickExecutor(executors, requestedKey);
    if (!chosen) {
      if (!executors.length && manifest.executionPolicy?.mode === "local") {
        throw new HttpError(409, "本地受限包不能直接调用模型执行器；生成模型动作必须由 host 声明固定场景与版本", "PACKAGE_LOCAL_MODEL_ACTION_DENIED", { packageId });
      }
      throw new HttpError(400, requestedKey === undefined || requestedKey === null || requestedKey === ""
        ? "场景包未配置执行场景"
        : "场景包没有声明这个场景键：" + String(requestedKey) + "；可用：" + executors.map((entry) => entry.key).join("、"),
      "PACKAGE_SCENE_NOT_DECLARED", { packageId, requested: String(requestedKey ?? ""), declared: executors.map((entry) => entry.key) });
    }
    // Only the executor fields at the call's top level can change attribution. A scene may
    // legitimately declare an input literally named "sceneId"; that is payload, not executor.
    if (suppliedSceneId !== undefined && suppliedSceneId !== chosen.sceneId) throw executorMismatch(packageId, "sceneId", suppliedSceneId, chosen.sceneId);
    if (suppliedVersionId !== undefined && suppliedVersionId !== chosen.versionId) throw executorMismatch(packageId, "versionId", suppliedVersionId, chosen.versionId);

    const reserved = new Set(["sceneId", "versionId", "scene", "sceneKey", "title", "runTitle", "inputs", "inputValues"]);
    const flatInputs = Object.fromEntries(Object.entries(body).filter(([key]) => !reserved.has(key)));
    const inputValues = asRecord(body.inputValues) ?? inputsBody ?? (Object.keys(flatInputs).length ? flatInputs : {});

    const titleSource = body.title ?? body.runTitle;
    const title = typeof titleSource === "string" && titleSource.trim() ? titleSource.trim().slice(0, 80) : manifest.title;
    const runTitle = `${manifest.title} · ${title}`.slice(0, 120);

    const prepared = await this.deps.scenes.prepare(chosen.sceneId, chosen.versionId, inputValues as Record<string, JsonValue>);
    const runId = randomUUID();
    const run = await this.deps.runs.submit(
      { runId, runTitle, workflow: prepared.workflow, inputValues: prepared.inputValues, packageRunId: context.packageRunId },
      { ownerUserId: context.ownerUserId, ...(context.submitter ? { submitter: context.submitter } : {}), authorize: () => undefined },
    );
    context.runIds.push(run.runId);
    return {
      runId: run.runId,
      status: run.status,
      sceneId: chosen.sceneId,
      versionId: chosen.versionId,
      runTitle: run.runTitle ?? runTitle,
      packageRunId: context.packageRunId,
    };
  }

  private async sceneWait(runId: unknown, options?: { timeoutMs?: number; signal?: AbortSignal }): Promise<RunRecord> {
    const context = this.requireContext();
    if (typeof runId !== "string" || !runId) throw new HttpError(400, "运行ID无效", "INVALID_PACKAGE_RUN_ID");
    const project = context.projectDirectory;
    const timeoutMs = options?.timeoutMs && options.timeoutMs > 0 ? Math.min(options.timeoutMs, 10 * 60 * 1000) : 0;
    if (!timeoutMs) return this.deps.runs.wait(project, runId, options?.signal);
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(new HttpError(504, "等待运行超时", "PACKAGE_WAIT_TIMEOUT")), timeoutMs);
    try {
      return await this.deps.runs.wait(project, runId, controller.signal);
    } finally {
      clearTimeout(timer);
    }
  }

  private async sceneCancel(runId: unknown): Promise<{ runId: string; status: string }> {
    const context = this.requireContext();
    if (typeof runId !== "string" || !runId) throw new HttpError(400, "运行ID无效", "INVALID_PACKAGE_RUN_ID");
    const result = await this.deps.runs.cancel(context.projectDirectory, runId);
    const record = asRecord(result);
    return { runId: typeof record?.runId === "string" ? record.runId : runId, status: typeof record?.status === "string" ? record.status : "cancelled" };
  }

  private async sceneOutputs(runId: unknown): Promise<{ runId: string; status: string; outputs: RunRecord["outputs"] }> {
    const context = this.requireContext();
    if (typeof runId !== "string" || !runId) throw new HttpError(400, "运行ID无效", "INVALID_PACKAGE_RUN_ID");
    const run = await this.deps.runs.getRun(context.projectDirectory, runId);
    if (!run) throw new HttpError(404, "运行不存在", "RUN_NOT_FOUND", { runId });
    return { runId: run.runId, status: run.status, outputs: run.outputs };
  }

  private async assetSave(raw: unknown, mediaValue?: unknown): Promise<unknown> {
    if (!this.deps.assets) throw new HttpError(501, "当前环境未接入素材服务", "PACKAGE_ASSETS_UNAVAILABLE");
    const context = this.requireContext();
    // 两种调用形状都接受：save({name, source}) 或规格 §4 的 save(name, mediaValue)。
    const body = mediaValue !== undefined ? { name: String(raw ?? ""), source: mediaValue } : raw;
    return this.deps.assets.save(body, undefined, { ownerUserId: context.ownerUserId, authorize: () => undefined });
  }

  private async storeGet(packageId: string, key: string, userScoped = false): Promise<{ value: JsonValue; revision: number } | undefined> {
    if (!STORE_KEY_PATTERN.test(key)) throw new HttpError(400, "存储键无效", "INVALID_PACKAGE_STORE_KEY", { key });
    const context = this.requireContext();
    if (context.signal?.aborted) throw new HttpError(409, "运行已取消，不能继续读取包状态", "PACKAGE_RUN_CANCELLED");
    const document = this.deps.store.getDocument<{ id: string; revision: number; value: JsonValue }>(context.projectDirectory, PACKAGE_STORE_COLLECTION, storeDocumentId(packageId, key, userScoped ? context.ownerScope : undefined));
    if (!document) return undefined;
    return { value: document.value, revision: document.revision };
  }

  private async storeSet(packageId: string, key: string, value: unknown, options?: { expectedRevision?: number }, userScoped = false): Promise<{ revision: number }> {
    if (!STORE_KEY_PATTERN.test(key)) throw new HttpError(400, "存储键无效", "INVALID_PACKAGE_STORE_KEY", { key });
    const context = this.requireContext();
    if (context.signal?.aborted) throw new HttpError(409, "运行已取消，不能继续写入包状态", "PACKAGE_RUN_CANCELLED");
    const serialized = jsonValue(value);
    const scope = userScoped ? context.ownerScope : undefined;
    const id = storeDocumentId(packageId, key, scope);
    const current = this.deps.store.getDocument<{ revision: number }>(context.projectDirectory, PACKAGE_STORE_COLLECTION, id);
    // host 在工作台动作受理时读取的 revision 必须在真正提交时仍然成立；
    // 不接受「受理时检查、异步写回时覆盖」的 TOCTOU。
    const expected = context.expectedStore?.key === key ? context.expectedStore.revision : options?.expectedRevision ?? 0;
    if (!Number.isSafeInteger(expected) || expected < 0) throw new HttpError(400, "revision 无效", "INVALID_PACKAGE_STORE_REVISION", { key });
    try {
      const saved = this.deps.store.putDocumentChecked(context.projectDirectory, PACKAGE_STORE_COLLECTION, { id, revision: expected, packageId, key, ...(scope ? { scope } : {}), value: serialized, updatedAt: this.now().toISOString() }, expected);
      return { revision: saved.revision };
    } catch (error) {
      if ((error as Error).message === "DOCUMENT_CONFLICT") {
        throw new HttpError(409, "场景包存储已被修改，请重新读取", "PACKAGE_STORE_CONFLICT", { key, currentRevision: current?.revision ?? 0 });
      }
      throw error;
    }
  }

  private packageLog(packageId: string, manifest: CodeScenePackageManifest, level: "info" | "warn" | "error", message: string, fields?: Record<string, unknown>): void {
    const context = this.active.getStore();
    const safeLevel = level === "warn" || level === "error" ? level : "info";
    writeLog(safeLevel, "scene_package.log", {
      packageId,
      packageRunId: context?.packageRunId ?? "",
      executorSceneId: this.primaryExecutor(manifest).sceneId,
      message: message.slice(0, 500),
      ...(fields ?? {}),
    });
  }

  async invoke(packageId: string, raw?: unknown): Promise<{
    packageRunId: string;
    packageId: string;
    status: "completed" | "failed";
    result?: JsonValue;
    error?: string;
    errorCode?: string;
    runIds: string[];
  }> {
    const loaded = this.requireRunnable(packageId);
    const reserved = await this.reserveRun(packageId, loaded, {});
    const outcome = await this.executeRun(packageId, loaded, reserved.packageRunId, raw);
    return outcome;
  }

  /** 可取运行的包：已加载且状态 ok。 */
  private requireRunnable(packageId: string): LoadedPackage {
    const loaded = this.entries.get(packageId);
    const status = this.statuses.get(packageId);
    if (!loaded || !status || status.status !== "ok") {
      throw new HttpError(status ? 409 : 404, "场景包不存在或加载失败", "PACKAGE_NOT_LOADED", { packageId, error: status?.error });
    }
    // 这里不再按 packageId 拦并发：包是可重复使用的服务，同一用户连续下两单是正常用法。
    // 需要防的只是「同一个包运行被占两次」，那由 reserveRun 按 packageRunId 加锁。
    return loaded;
  }

  /** 生效定价：管理端配置覆盖优先，否则取 package.json 的 pricing。 */
  private effectivePricing(project: string, packageId: string, manifest: DeclaredScenePackageManifest): Record<string, unknown> | undefined {
    const config = this.configFor(project, packageId);
    return config?.pricing ?? manifest.pricing;
  }

  /** 生效输入契约：package.json 声明 + 管理端逐字段覆盖（键不可改，代码按 key 读）。 */
  private effectiveInputs(project: string, packageId: string, manifest: DeclaredScenePackageManifest): Array<Record<string, unknown>> {
    const overrides = this.configFor(project, packageId)?.inputs ?? [];
    const byKey = new Map(overrides.map((item) => [item.key, item]));
    return manifest.inputs.map((field) => {
      const key = String(field.key ?? "");
      const override = byKey.get(key);
      if (!override) return field;
      return {
        ...field,
        ...(override.label !== undefined ? { label: override.label } : {}),
        ...(override.required !== undefined ? { required: override.required } : {}),
        ...(override.defaultValue !== undefined ? { defaultValue: override.defaultValue } : {}),
      };
    });
  }

  /** 生效服务页面：管理端配置覆盖优先，否则取 package.json 的 presentation。 */
  private effectivePresentation(project: string, packageId: string, manifest: DeclaredScenePackageManifest): PackagePresentation | undefined {
    const raw = this.configFor(project, packageId)?.presentation ?? manifest.presentation;
    if (!raw) return undefined;
    // 磁盘上的页面配置同样要过发布期校验：坏配置不能让用户页崩掉，也不能静默少一块。
    return validatePresentation(raw);
  }

  /** 与用户面 reviewWorkbench 契约同源：管理端覆盖生效后仍保持同一个隔离判断。 */
  private isPrivateWorkbench(project: string, packageId: string, manifest: CodeScenePackageManifest): boolean {
    try {
      return this.effectivePresentation(project, packageId, manifest)?.workspace?.reviewWorkbench?.private === true;
    } catch {
      return isPrivateReviewWorkbench(manifest);
    }
  }

  /**
   * 上限价：代码包的调用次数由包代码决定，提交时无法预知，因此每个声明的计价项按 1 次计。
   * 这是**上限**——结算只退不补扣，多跑的不会额外收费，少跑的按实际退还。
   */
  private planCost(pricing: Record<string, unknown> | undefined): RunCreditPlan | undefined {
    if (!pricing) return undefined;
    const parsed = packagePricingSchema.safeParse(pricing);
    if (!parsed.success) {
      throw new HttpError(400, "场景包定价格式无效：" + parsed.error.issues.map((issue) => issue.path.join(".") + ": " + issue.message).join("; "), "INVALID_CODE_PACKAGE_PRICING");
    }
    const baseUnits = toUnits(parsed.data.base);
    const plan: RunCreditPlan = { pricingVersion: 1, base: fromUnits(baseUnits), total: fromUnits(baseUnits), steps: {} };
    let totalUnits = baseUnits;
    for (const [itemId, entry] of Object.entries(parsed.data.items)) {
      const units = 1;
      plan.steps[itemId] = { unit: entry.unit, credits: fromUnits(toUnits(entry.credits)), units };
      totalUnits += units * toUnits(entry.credits);
    }
    plan.total = fromUnits(totalUnits);
    return plan.total > 0 ? plan : undefined;
  }

  /** 建一条 running 记录并占住这次包运行；返回 packageRunId 与是否新建。 */
  private async reserveRun(packageId: string, loaded: LoadedPackage, invocation: CodeScenePackageInvocation): Promise<{ packageRunId: string; created: boolean }> {
    // 锁的粒度是「一次包运行」，不是「一个包」：包可以同时被多次调用（用户连续下单），
    // 但同一个 packageRunId 不能被两个请求同时占位——否则一次重放就会重复执行、重复扣费。
    const packageRunId = invocation.packageRunId ?? randomUUID();
    const lockKey = packageId + ":" + packageRunId;
    // 占位必须同步完成：中间有 await，两个并发请求都能通过检查，同一个运行就会被跑两次。
    if (this.busy.has(lockKey)) throw new HttpError(409, "这次包运行正在处理中", "PACKAGE_BUSY", { packageId, packageRunId });
    this.busy.add(lockKey);
    let handedOff = false;
    let reserved = false;
    let reservedUserId = "";
    try {
      const project = await this.projectDirectory();
      if (!project) throw new HttpError(409, "请先配置项目目录", "PROJECT_NOT_CONFIGURED");

      const owner = this.ownerOf(invocation);
      const submittedAction = invocation.inputValues?.action;
      if (!loaded.executor && !loaded.manifest.executors?.length) {
        const allowed = loaded.manifest.executionPolicy?.actions ?? [];
        if (typeof submittedAction !== "string" || !allowed.includes(submittedAction as (typeof LOCAL_PACKAGE_ACTIONS)[number])) {
          throw new HttpError(409, "本地场景包只允许执行声明的本地动作；生成模型动作需要固定场景与版本", "PACKAGE_LOCAL_ACTION_DENIED", {
            packageId, action: typeof submittedAction === "string" ? submittedAction : "(missing)", allowed,
          });
        }
      }
      const createdAt = this.now().toISOString();
      // 同 ID 重放：响应丢失后客户端只查这个 ID，不换 ID 重提；不重复执行、不重复扣费。
      const existing = this.deps.store.getDocument<CodeScenePackageRun>(project, PACKAGE_RUNS_COLLECTION, packageRunId);
      if (existing) {
        if (existing.ownerUserId !== owner.ownerUserId && invocation.identity?.role !== "admin") {
          throw new HttpError(404, "没有找到这条场景包运行记录", "PACKAGE_RUN_NOT_FOUND", { packageRunId });
        }
        return { packageRunId, created: false };
      }

      const plan = this.planCost(this.effectivePricing(project, packageId, loaded.manifest));
      // 计费只发生在用户自助路径：管理员入口没有积分账户，不该被扣费。
      const billable = Boolean(isScenePackageBillableIdentity(invocation.identity) && invocation.inputValues?.action !== "select_take" && plan && this.deps.credits);
      const inputValues = (invocation.inputValues ?? {}) as Record<string, JsonValue>;
      const record: CodeScenePackageRun = {
        id: packageRunId,
        revision: 0,
        kind: "code-scene-package",
        packageId,
        packageTitle: loaded.manifest.title,
        executorSceneId: this.primaryExecutor(loaded.manifest).sceneId,
        executorVersionId: this.primaryExecutor(loaded.manifest).versionId,
        packageRunId,
        ownerUserId: owner.ownerUserId,
        ...(owner.submitter ? { submitter: owner.submitter } : {}),
        status: "running",
        createdAt,
        updatedAt: createdAt,
        runIds: [],
        ...(Object.keys(inputValues).length ? { inputValues } : {}),
        ...(invocation.inputValues !== undefined ? { inputFields: this.effectiveInputs(project, packageId, loaded.manifest) } : {}),
        ...(billable && plan ? { credit: { total: plan.total } } : {}),
      };
      if (billable && plan && this.deps.credits) {
        // 预扣上限价：与配置型包同一本账、同一幂等键（包运行ID作为 ref）。
        this.deps.credits.reserve(owner.ownerUserId, packageRunId, plan);
        reserved = true;
        reservedUserId = owner.ownerUserId;
      }
      try {
        this.putRun(project, record, 0);
      } catch (error) {
        if (reserved && this.deps.credits) this.deps.credits.release(reservedUserId, packageRunId, "包运行写入失败");
        reserved = false;
        throw error;
      }
      handedOff = true;
      return { packageRunId, created: true };
    } catch (error) {
      // 预扣成功但后续抛错同样要退回，不留悬空预扣。
      if (reserved && this.deps.credits) this.deps.credits.release(reservedUserId, packageRunId, error instanceof Error ? error.message : String(error));
      throw error;
    } finally {
      // 只有真正把包交给 executeRun 时才继续占位；重放与异常路径必须立刻释放，
      // 否则一次失败的提交会让这个运行永久 409。
      if (!handedOff) this.busy.delete(lockKey);
    }
  }

  /** 运行归属：用户面取登录身份，管理端回退操作员；不接受客户端传入的 owner。 */
  private ownerOf(invocation: CodeScenePackageInvocation): { ownerUserId: string; submitter?: RunSubmitter } {
    if (invocation.identity) {
      return { ownerUserId: invocation.identity.id, submitter: { userId: invocation.identity.id, username: invocation.identity.username, displayName: invocation.identity.displayName } };
    }
    return this.deps.resolveOwner?.() ?? OPERATOR_IDENTITY;
  }

  /** 执行一次已占位的包运行，并落终态。start() 与 invoke() 共用这一条路径。 */
  private async executeRun(packageId: string, loaded: LoadedPackage, packageRunId: string, raw?: unknown, actor?: { ownerUserId: string; submitter?: RunSubmitter }, internal?: { expectedStore?: { key: string; revision: number }; signal?: AbortSignal }): Promise<{
    packageRunId: string;
    packageId: string;
    status: "completed" | "failed";
    result?: JsonValue;
    error?: string;
    errorCode?: string;
    runIds: string[];
  }> {
    const project = await this.projectDirectory();
    // 归属必须跟着「这次包运行是谁发起的」走：用户面提交的子运行要挂在提交人身上，
    // 否则用户拿自己的登录态读不到自己刚出的图（ownerUserId 是 @operator，媒体一律 401）。
    // 只有管理端/运维调用没有发起人时才回退操作员身份。
    const owner = actor ?? this.deps.resolveOwner?.() ?? OPERATOR_IDENTITY;
    const context: InvocationContext = {
      packageRunId,
      projectDirectory: project,
      ownerUserId: owner.ownerUserId,
      ownerScope: ownerScopeOf(owner.ownerUserId),
      submitter: owner.submitter,
      runIds: [],
      ...(internal?.expectedStore ? { expectedStore: internal.expectedStore } : {}),
      ...(internal?.signal ? { signal: internal.signal } : {}),
    };

    const abort = new AbortController();
    // 入口契约（规格 §3）：run({ inputs, runId, signal, log })。log 必须是可直接调用的函数，
    // 不能只挂在 framework 上，否则照规格写的包会在第一行日志处失败。
    const runInput = {
      ...(asRecord(raw) ?? {}),
      runId: packageRunId,
      signal: abort.signal,
      log: (level: "info" | "warn" | "error", message: string, fields?: Record<string, unknown>) => this.packageLog(packageId, loaded.manifest, level, message, fields),
    };
    try {
      const result = await this.active.run(context, async () => loaded.run(runInput));
      const finishedAt = this.now().toISOString();
      this.updateRun(project, packageRunId, (current) => ({
        ...current,
        status: "completed",
        finishedAt,
        updatedAt: finishedAt,
        runIds: [...context.runIds],
        result: jsonValue(result),
      }));
      // 成功即结算：只退不补扣，上限就是预扣价。
      this.settle(project, packageRunId);
      return { packageRunId, packageId, status: "completed", result: jsonValue(result), runIds: [...context.runIds] };
    } catch (error) {
      const message = this.safeError(error);
      const finishedAt = this.now().toISOString();
      this.updateRun(project, packageRunId, (current) => ({
        ...current,
        status: "failed",
        finishedAt,
        updatedAt: finishedAt,
        runIds: [...context.runIds],
        error: message,
        ...(error instanceof HttpError ? { errorCode: error.code } : {}),
      }));
      // 失败全额退还预扣：不依赖包作者写对，宿主负责。
      this.settle(project, packageRunId, 0);
      const currentStatus = this.statuses.get(packageId);
      if (currentStatus) {
        this.statuses.set(packageId, { ...currentStatus, status: "error", error: message, loadedAt: currentStatus.loadedAt });
      }
      writeLog("error", "scene_package.run_failed", {
        packageId,
        packageRunId,
        executorSceneId: this.primaryExecutor(loaded.manifest).sceneId,
        error: message,
      });
      return {
        packageRunId,
        packageId,
        status: "failed",
        error: message,
        errorCode: error instanceof HttpError ? error.code : "PACKAGE_RUN_FAILED",
        runIds: [...context.runIds],
      };
    } finally {
      // 与 reserveRun 同一把键：锁是按「这次包运行」加的，按包 ID 释放会漏掉占位。
      this.busy.delete(packageId + ":" + packageRunId);
    }
  }

  /**
   * 包级结算：charged 省略表示「按预扣上限全额收取」（成功路径），传 0 表示全额退还（失败/取消）。
   * 走 CreditService.settlePackage，与配置型包同一本账、同一幂等键；重复调用只结一次。
   */
  private settle(project: string, packageRunId: string, charged?: number) {
    if (!this.deps.credits) return;
    const record = this.deps.store.getDocument<CodeScenePackageRun>(project, PACKAGE_RUNS_COLLECTION, packageRunId);
    if (!record?.credit || record.credit.settlement) return;
    const total = record.credit.total;
    if (!(total > 0)) return;
    const amount = charged === undefined ? total : Math.max(0, normalizePoints(charged));
    try {
      const result = this.deps.credits.settlePackage(record.ownerUserId, packageRunId, amount, total);
      this.updateRun(project, packageRunId, (current) => ({
        ...current,
        credit: { total, settlement: { settledAt: this.now().toISOString(), charged: result.charged, refunded: result.refunded } },
      }));
    } catch (error) {
      writeLog("error", "scene_package.settle_failed", { packageRunId, error: String(error) });
    }
  }

  /**
   * 用户面提交：授权、计费、归属全部在这一条路径上收口。
   * 与配置型包同一套语义——`packageIds` 是唯一授权单元，执行用包配置的场景，
   * 运行记录复用 RunService 队列与 codeScenePackageRuns 集合，不自建状态机。
   */
  async startForUser(identity: Identity, packageId: string, raw: unknown, internal?: { expectedStore?: { key: string; revision: number }; signal?: AbortSignal }): Promise<{
    packageRun: ReturnType<CodeScenePackageService["viewUserRun"]>;
    created: boolean;
    nextAction: "poll_own_package_run";
  }> {
    if (!this.deps.access) throw new HttpError(503, "场景包授权服务未启用", "PACKAGES_DISABLED");
    const current = this.deps.access.authorizePackage(identity, packageId);
    const loaded = this.requireRunnable(packageId);
    const body = asRecord(raw) ?? {};
    const project = await this.projectDirectory();
    if (!project) throw new HttpError(409, "请先配置项目目录", "PROJECT_NOT_CONFIGURED");
    const inputs = this.resolveUserInputs(project, packageId, loaded.manifest, { ...asRecord(body.inputValues), ...(typeof body.action === "string" ? { action: body.action } : {}) });
    const requestedId = typeof body.packageRunId === "string" && body.packageRunId ? body.packageRunId : undefined;
    if (requestedId && !/^[a-f0-9-]{36}$/i.test(requestedId)) throw new HttpError(400, "包运行ID无效", "INVALID_PACKAGE_RUN_ID");

    const reserved = await this.reserveRun(packageId, loaded, { identity: current, inputValues: inputs, ...(requestedId ? { packageRunId: requestedId } : {}) });
    const saved = this.deps.store.getDocument<CodeScenePackageRun>(project, PACKAGE_RUNS_COLLECTION, reserved.packageRunId)!;
    if (reserved.created) {
      // 已受理即返回；执行在后台推进，HTTP 请求不等分钟级子运行。
      // 发起人身份必须显式传下去：子运行与产出的归属靠它，缺了就会落到 @operator 上。
      void this.executeRun(packageId, loaded, reserved.packageRunId, {
        inputs,
        ...(typeof body.action === "string" ? { action: body.action } : {}),
        ...(typeof body.runTitle === "string" && body.runTitle.trim() ? { title: body.runTitle.trim().slice(0, 120) } : {}),
      }, this.ownerOf({ identity: current }), internal);
    }
    return { packageRun: this.viewUserRun(saved), created: reserved.created, nextAction: "poll_own_package_run" };
  }

  /**
   * 用户输入：以包声明为准（含管理端覆盖），媒体保持素材引用原样（归属由素材解析校验）。
   * 未声明的键一律丢弃——代码只按声明的 key 读，多传的字段会让包作者以为有值。
   */
  private resolveUserInputs(project: string, packageId: string, manifest: DeclaredScenePackageManifest, supplied: Record<string, unknown>): Record<string, JsonValue> {
    const declared = this.effectiveInputs(project, packageId, manifest);
    const presentation = this.effectivePresentation(project, packageId, manifest);
    const multiTurn = presentation?.workspace?.multiTurn;
    const fields = declared.map((field) => normalizeInputField(field)).filter((field): field is NonNullable<typeof field> => Boolean(field));
    const values: Record<string, JsonValue> = {};
    for (const field of fields) {
      const value = supplied[field.key];
      if (value !== undefined && value !== null && value !== "") values[field.key] = value as JsonValue;
      else if (field.defaultValue !== undefined) values[field.key] = field.defaultValue;
    }
    for (const field of fields) {
      if (multiTurn && supplied.action === "run_segment" && multiTurn.createFields.includes(field.key)) continue;
      if (multiTurn && supplied.action === "select_take" && multiTurn.createFields.includes(field.key)) continue;
      if (multiTurn && supplied.action === "select_take" && multiTurn.segmentFields.includes(field.key) && !["segment"].includes(field.key)) continue;
      if (multiTurn && supplied.action === "create_episode" && multiTurn.segmentFields.includes(field.key)) continue;
      const issue = workflowInputIssue(field, values[field.key]);
      if (issue) throw new HttpError(400, issue.message, issue.code, { inputKey: field.key, expectedType: field.type, nextAction: "correct_input_values" });
    }
    if (multiTurn && supplied.action === "run_segment") values.action = "run_segment";
    if (multiTurn && supplied.action === "select_take") {
      if (typeof supplied.take_id !== "string" || !supplied.take_id.trim()) throw new HttpError(400, "历史版本ID不能为空", "INVALID_TAKE_ID");
      values.take_id = supplied.take_id;
      values.action = "select_take";
    }
    if (multiTurn && supplied.action === "create_episode") values.action = "create_episode";
    return values;
  }

  /** 用户面预检：只算上限价与余额，不创建运行、不扣费。 */
  async prepareForUser(identity: Identity, packageId: string, raw: unknown) {
    if (!this.deps.access) throw new HttpError(503, "场景包授权服务未启用", "PACKAGES_DISABLED");
    const current = this.deps.access.authorizePackage(identity, packageId);
    const loaded = this.requireRunnable(packageId);
    const project = await this.projectDirectory();
    if (!project) throw new HttpError(409, "请先配置项目目录", "PROJECT_NOT_CONFIGURED");
    const body = asRecord(raw) ?? {};
    const inputs = this.resolveUserInputs(project, packageId, loaded.manifest, asRecord(body.inputValues) ?? {});
    const plan = this.planCost(this.effectivePricing(project, packageId, loaded.manifest));
    return {
      valid: true as const,
      packageId,
      version: loaded.manifest.version,
      costPlan: plan ?? { pricingVersion: 1, base: 0, total: 0, steps: {} },
      credits: this.deps.credits?.balance(current.id) ?? null,
      externalServicesChecked: false as const,
      nextAction: "submit_own_package" as const,
      ...(Object.keys(inputs).length ? { inputValues: inputs } : {}),
    };
  }

  /**
   * 受理一次包运行并立即返回 packageRunId：包内通常会 `scenes.wait` 到子运行终态（分钟级），
   * 挂在 HTTP 请求上等它结束会撑爆请求超时，也会让「已受理」与「已跑完」两件事混在一个响应里。
   * 执行语义与 `invoke` 完全一致（同一条 `invoke` 代码路径），只是不 await。
   */
  async start(packageId: string, raw?: unknown): Promise<{ packageRunId: string; packageId: string; status: "running"; executorSceneId: string; executorVersionId: string; nextAction: "poll_package_run" }> {
    const loaded = this.requireRunnable(packageId);
    // 先同步占位再返回：调用方拿到 packageRunId 后立刻查详情时必须能查到，不能出现「已返回但记录还没有」的窗口。
    const reserved = await this.reserveRun(packageId, loaded, {});
    void this.executeRun(packageId, loaded, reserved.packageRunId, raw);
    return {
      packageRunId: reserved.packageRunId,
      packageId,
      status: "running" as const,
      executorSceneId: this.primaryExecutor(loaded.manifest).sceneId,
      executorVersionId: this.primaryExecutor(loaded.manifest).versionId,
      nextAction: "poll_package_run" as const,
    };
  }

  /** 按包列出运行记录（新的在前）；cursor 为上一页最后一条的 id。 */
  async listRuns(packageId: string, query: { limit?: number; cursor?: string; status?: CodeScenePackageRun["status"] } = {}): Promise<{
    packageId: string;
    runs: Array<Omit<CodeScenePackageRun, "result">>;
    hasMore: boolean;
    nextCursor?: string;
  }> {
    if (!PACKAGE_ID_PATTERN.test(packageId)) throw new HttpError(400, "场景包ID无效", "INVALID_PACKAGE_ID", { packageId });
    const limit = query.limit === undefined ? 50 : query.limit;
    if (!Number.isSafeInteger(limit) || limit < 1 || limit > 200) throw new HttpError(400, "分页条数需要是 1–200 的整数", "INVALID_RUN_LIMIT");
    const project = await this.projectDirectory();
    if (!project) throw new HttpError(409, "请先配置项目目录", "PROJECT_NOT_CONFIGURED");
    const all = this.deps.store.listDocuments<CodeScenePackageRun>(project, PACKAGE_RUNS_COLLECTION)
      .filter((run) => run.packageId === packageId)
      .filter((run) => !query.status || run.status === query.status)
      // listDocuments 已按 updated_at DESC 排；这里再按 createdAt 稳定一次，避免同毫秒写入的顺序抖动。
      .sort((left, right) => right.createdAt.localeCompare(left.createdAt) || right.id.localeCompare(left.id));
    const start = query.cursor ? all.findIndex((run) => run.id === query.cursor) + 1 : 0;
    if (query.cursor && start === 0) throw new HttpError(400, "运行记录分页游标无效", "INVALID_RUN_CURSOR", { packageRunId: query.cursor });
    const page = all.slice(start, start + limit);
    const hasMore = start + limit < all.length;
    return {
      packageId,
      // 列表不带 result：包的产出可能很大，详情接口才给。
      runs: page.map(({ result: _result, ...rest }) => rest),
      hasMore,
      ...(hasMore && page.length ? { nextCursor: page[page.length - 1]!.id } : {}),
    };
  }

  /** 单条包运行详情：带 result 与本次产出的子运行。 */
  async getRunDetail(packageId: string, packageRunId: string): Promise<CodeScenePackageRun & { runs: RunRecord[] }> {
    if (!PACKAGE_ID_PATTERN.test(packageId)) throw new HttpError(400, "场景包ID无效", "INVALID_PACKAGE_ID", { packageId });
    const project = await this.projectDirectory();
    if (!project) throw new HttpError(409, "请先配置项目目录", "PROJECT_NOT_CONFIGURED");
    const record = this.deps.store.getDocument<CodeScenePackageRun>(project, PACKAGE_RUNS_COLLECTION, packageRunId);
    // 归属校验：包详情只能看这个包自己的运行，不能拿别的包的 packageRunId 读别人记录。
    if (!record || record.packageId !== packageId) throw new HttpError(404, "没有找到这条场景包运行记录", "PACKAGE_RUN_NOT_FOUND", { packageId, packageRunId });
    const runs = record.runIds
      .map((runId) => this.deps.store.getRun(project, runId))
      .filter((run): run is RunRecord => Boolean(run));
    return { ...record, runs };
  }

  async getPackageRun(packageRunId: string): Promise<CodeScenePackageRun | undefined> {
    const project = await this.projectDirectory();
    if (!project) return undefined;
    return this.deps.store.getDocument<CodeScenePackageRun>(project, PACKAGE_RUNS_COLLECTION, packageRunId);
  }

  // ---------------------------------------------------------------------------
  // Host 任务生命周期：只在内存里按 owner+package 持有 timer，不写全局 cron；
  // 每轮都通过宿主自身的权限/计费/固定执行器路径，start/pause 只能是显式用户动作。
  // ---------------------------------------------------------------------------

  private taskKey(ownerId: string, packageId: string): string {
    return ownerScopeOf(ownerId) + ":" + packageId;
  }

  taskLifecycle(packageId: string) {
    const loaded = this.entries.get(packageId);
    if (!loaded?.taskHooks?.tick) return undefined;
    const presentation = this.effectivePresentation(loaded.projectDirectory, packageId, loaded.manifest);
    return presentation?.workspace?.reviewWorkbench?.task?.lifecycle;
  }

  taskStatus(identity: Identity, packageId: string) {
    const state = this.tasks.get(this.taskKey(identity.id, packageId));
    return { active: Boolean(state && !state.stopped), rounds: state?.rounds ?? 0, error: state?.error };
  }

  /** 显式启动或恢复：已有进行中的任务不重复建 timer；单进程内每个 owner+package 唯一。 */
  async startTask(identity: Identity, packageId: string, lifecycle: { intervalMs: number; maxRounds?: number; fixedInputs?: Record<string, string | number | boolean> }) {
    if (this.disposed) throw new HttpError(503, "服务正在关闭，不能启动自动任务", "PACKAGE_TASK_SHUTTING_DOWN");
    if (!this.deps.access) throw new HttpError(503, "场景包授权服务未启用", "PACKAGES_DISABLED");
    const current = this.deps.access.refresh(identity);
    this.deps.access.authorizePackage(current, packageId);
    const loaded = this.requireRunnable(packageId);
    const declaredLifecycle = this.taskLifecycle(packageId);
    if (!loaded.taskHooks?.tick || !declaredLifecycle) throw new HttpError(409, "这个场景包没有完整声明可由宿主驱动的周期任务", "PACKAGE_TASK_NOT_DECLARED", { packageId });
    lifecycle = { ...declaredLifecycle, ...lifecycle };
    const key = this.taskKey(current.id, packageId);
    const existing = this.tasks.get(key);
    if (existing && !existing.stopped) return { ...this.taskStatus(current, packageId), nextAction: "poll_package_review_workbench" as const };
    const controller = new AbortController();
    const state: PackageTaskState = {
      identity: current,
      packageId,
      controller,
      rounds: existing?.rounds ?? 0,
      stopped: false,
      ...(existing?.inFlight ? { barrier: existing.inFlight } : {}),
    };
    this.tasks.set(key, state);
    state.timer = setTimeout(() => { void this.runTaskRound(key, loaded, lifecycle); }, 0);
    return { ...this.taskStatus(current, packageId), nextAction: "poll_package_review_workbench" as const };
  }

  /** 显式暂停：取消在途写入并阻止后续轮次；已完成的轮次不回滚。 */
  pauseTask(identity: Identity, packageId: string) {
    if (!this.deps.access) throw new HttpError(503, "场景包授权服务未启用", "PACKAGES_DISABLED");
    const current = this.deps.access.authorizePackage(identity, packageId);
    const key = this.taskKey(current.id, packageId);
    const state = this.tasks.get(key);
    if (!state || state.stopped) return { active: false, rounds: state?.rounds ?? 0, nextAction: "poll_package_review_workbench" as const };
    state.stopped = true;
    state.controller.abort(new HttpError(409, "用户暂停了周期任务", "PACKAGE_TASK_PAUSED"));
    if (state.timer) clearTimeout(state.timer);
    return { active: false, rounds: state.rounds, nextAction: "poll_package_review_workbench" as const };
  }

  private async runTaskRound(key: string, loaded: LoadedPackage, lifecycle: { intervalMs: number; maxRounds?: number; fixedInputs?: Record<string, string | number | boolean> }) {
    const state = this.tasks.get(key);
    if (!state || state.stopped) return;
    if (state.inFlight) return;
    if (lifecycle.maxRounds !== undefined && state.rounds >= lifecycle.maxRounds) {
      state.stopped = true;
      return;
    }
    let ownPackageRunId: string | undefined;
    state.inFlight = (async () => {
      try {
        // 恢复的任务必须等上一轮在途写入结算完，否则「暂停→重启」会并发写同一份 owner scope。
        if (state.barrier) await state.barrier.catch(() => undefined);
        if (this.disposed || state.controller.signal.aborted) return;
        // 每轮都重新授权/核账/确认固定执行器；撤销授权或余额耗尽在下一轮立刻停。
        await this.deps.authorizeTaskRound?.(state.identity, state.packageId, loaded.manifest);
        const hook = loaded.taskHooks?.tick!;
        const project = await this.projectDirectory();
        const packageRunId = randomUUID();
        ownPackageRunId = packageRunId;
        const reserved = await this.reserveRun(state.packageId, loaded, {
          identity: state.identity,
          inputValues: { action: "task.tick" },
          packageRunId,
        });
        if (!reserved.created) return;
        state.inFlightPackageRunId = packageRunId;
        const context: InvocationContext = {
          packageRunId,
          projectDirectory: project,
          ownerUserId: state.identity.id,
          ownerScope: ownerScopeOf(state.identity.id),
          submitter: { userId: state.identity.id, username: state.identity.username, displayName: state.identity.displayName },
          runIds: [],
          signal: state.controller.signal,
        };
        const input: TaskHookContext = {
          action: "task.tick",
          inputs: { action: "task.tick", ...(lifecycle.fixedInputs ?? {}) as Record<string, JsonValue> },
          runId: packageRunId,
          signal: state.controller.signal,
          log: (level, message, fields) => this.packageLog(state.packageId, loaded.manifest, level, message, fields),
        };
        const result = await this.active.run(context, async () => hook(input));
        // 包代码可能忽略 signal；宿主仍以取消时的边界为准，abort 后不写成功态、不按成功结算。
        if (this.disposed || state.controller.signal.aborted) {
          throw new HttpError(409, "周期任务已取消，不能写回运行结果", "PACKAGE_TASK_CANCELLED");
        }
        const finishedAt = this.now().toISOString();
        this.updateRun(project, packageRunId, current => ({ ...current, status: "completed", finishedAt, updatedAt: finishedAt, result: jsonValue(result) }));
        this.settle(project, packageRunId);
        state.rounds += 1;
        state.inFlightPackageRunId = undefined;
        if (lifecycle.maxRounds !== undefined && state.rounds >= lifecycle.maxRounds) state.stopped = true;
      } catch (error) {
        const project = await this.projectDirectory();
        const message = this.safeError(error);
        writeLog("warn", "scene_package.task_round_failed", { packageId: state.packageId, error: message, code: error instanceof HttpError ? error.code : "INTERNAL" });
        // 不再排下一轮：授权/余额撤销后必须停下来，不私建重试。
        if (this.tasks.get(key) === state) {
          state.stopped = true;
          state.error = message;
        }
        if (ownPackageRunId) {
          this.updateRun(project, ownPackageRunId, current => ({ ...current, status: "failed", finishedAt: this.now().toISOString(), error: message, errorCode: error instanceof HttpError ? error.code : "PACKAGE_TASK_ROUND_FAILED" }));
          // 授权撤销、hook 抛错或取消都不能把预扣永久挂在账上。
          this.settle(project, ownPackageRunId, 0);
        }
      } finally {
        state.inFlight = undefined;
        state.inFlightPackageRunId = undefined;
        if (this.tasks.get(key) === state && !state.stopped && !this.disposed) {
          state.timer = setTimeout(() => { void this.runTaskRound(key, loaded, lifecycle); }, Math.max(lifecycle.intervalMs, 1000));
        }
      }
    })();
    await state.inFlight;
  }

  private stopPackageTasks(packageId: string, reason: string) {
    for (const [key, state] of this.tasks) {
      if (state.packageId !== packageId) continue;
      state.stopped = true;
      state.controller.abort(new HttpError(503, "场景包任务已停止：" + reason, "PACKAGE_TASK_STOPPED"));
      if (state.timer) clearTimeout(state.timer);
      this.tasks.delete(key);
    }
  }

  /** 服务 shutdown 的 safe wrapper：停止新轮次、取消在途写入、等待它们结算。 */
  async dispose(timeoutMs = 5000): Promise<void> {
    this.disposed = true;
    const pending: Array<Promise<void>> = [];
    for (const [key, state] of this.tasks) {
      state.stopped = true;
      state.controller.abort(new HttpError(503, "服务正在关闭", "PACKAGE_TASK_SHUTTING_DOWN"));
      if (state.timer) clearTimeout(state.timer);
      if (state.inFlight) pending.push(state.inFlight);
      this.tasks.delete(key);
    }
    for (const loaded of this.entries.values()) {
      const dispose = loaded.taskHooks?.dispose;
      if (dispose) {
        try {
          await dispose({ action: "dispose", inputs: {}, runId: "", signal: new AbortController().signal, log: () => undefined });
        } catch (error) { writeLog("warn", "scene_package.task_dispose_failed", { packageId: loaded.packageId, error: this.safeError(error) }); }
      }
    }
    await Promise.race([Promise.allSettled(pending), new Promise(resolve => setTimeout(resolve, Math.min(Math.max(timeoutMs, 0), 30000)))]);
  }

  // ---------------------------------------------------------------------------
  // 用户面（self/*）：授权单元是 packageIds，视图只给「服务」不该看到实现细节。
  // 这一组方法是 `/api/v1/self/packages*` 的唯一数据源，路由不再自己拼投影。
  // ---------------------------------------------------------------------------

  /** 用户可见的包目录：只列已加载成功、已启用且已授权的包。 */
  async listAvailable(identity: Identity, query: { limit?: number; cursor?: string }) {
    if (!this.deps.access) throw new HttpError(503, "场景包授权服务未启用", "PACKAGES_DISABLED");
    const current = this.deps.access.refresh(identity);
    const project = await this.projectDirectory();
    if (!project) throw new HttpError(409, "请先配置项目目录", "PROJECT_NOT_CONFIGURED");
    const visible = [...this.statuses.values()]
      .filter((entry) => entry.status === "ok" && entry.enabled && entry.manifest)
      .filter((entry) => current.role === "admin" || (current.packageIds ?? []).includes(entry.packageId))
      .sort((left, right) => (left.manifest!.title).localeCompare(right.manifest!.title) || left.packageId.localeCompare(right.packageId));
    const limit = Math.min(200, Math.max(1, query.limit ?? 50));
    const offset = query.cursor ? Number(Buffer.from(query.cursor, "base64url").toString("utf8")) : 0;
    if (!Number.isSafeInteger(offset) || offset < 0) throw new HttpError(400, "分页游标无效", "INVALID_PACKAGE_CURSOR");
    const page = visible.slice(offset, offset + limit);
    return {
      packages: page.map((entry) => {
        const presentation = this.safePresentation(project, entry.packageId, entry.manifest!);
        return {
          packageId: entry.packageId,
          source: "code" as const,
          version: entry.manifest!.version,
          title: entry.manifest!.title,
          ...(entry.manifest!.summary ? { summary: entry.manifest!.summary } : {}),
          itemCount: 1,
          ...(presentation?.hero?.headline ? { headline: presentation.hero.headline } : {}),
          ...(presentation?.hero?.showcase?.length ? { showcase: presentation.hero.showcase.slice(0, 1) } : {}),
          ...(presentation?.theme?.accent ? { accent: presentation.theme.accent } : {}),
        };
      }),
      total: visible.length,
      hasMore: offset + page.length < visible.length,
      ...(offset + page.length < visible.length ? { nextCursor: Buffer.from(String(offset + page.length)).toString("base64url") } : {}),
      nextAction: "get_available_package" as const,
    };
  }

  /**
   * 用户可见的包详情：输入契约 + 服务页面 + 预计消耗。
   * 不返回磁盘路径、入口文件、执行场景 ID——那些是实现细节，用户不需要也不能据此绕过。
   */
  async getAvailable(identity: Identity, packageId: string, _versionId?: string) {
    if (!this.deps.access) throw new HttpError(503, "场景包授权服务未启用", "PACKAGES_DISABLED");
    const current = this.deps.access.authorizePackage(identity, packageId);
    const loaded = this.requireRunnable(packageId);
    const project = await this.projectDirectory();
    if (!project) throw new HttpError(409, "请先配置项目目录", "PROJECT_NOT_CONFIGURED");
    const fields = this.effectiveInputs(project, packageId, loaded.manifest)
      .map((field) => normalizeInputField(field))
      .filter((field): field is NonNullable<typeof field> => Boolean(field))
      .map((field) => ({
        key: field.key,
        label: String(asRecord(field)?.label ?? field.key),
        type: field.type,
        required: Boolean(field.required),
        hidden: Boolean(field.hidden),
        ...(field.type === "number" && field.minimum !== undefined ? { minimum: field.minimum } : {}),
        ...(field.maximum !== undefined && (field.type === "number" || isMediaWorkflowType(field.type)) ? { maximum: field.maximum } : {}),
        ...(field.options ? { options: field.options } : {}),
        ...(field.defaultValue !== undefined ? { defaultValue: field.defaultValue } : {}),
        // 行表单契约（与场景输入同源）：不带这两个字段，用户端只能把对象数组退化成 JSON 文本域。
        ...(field.inputMode ? { inputMode: field.inputMode, itemFields: field.itemFields ?? [] } : {}),
      }));
    const defaults = Object.fromEntries(fields.filter((field) => field.defaultValue !== undefined).map((field) => [field.key, field.defaultValue]));
    const presentation = this.safePresentation(project, packageId, loaded.manifest);
    const plan = this.planCost(this.effectivePricing(project, packageId, loaded.manifest));
    return {
      packageId,
      source: "code" as const,
      version: loaded.manifest.version,
      title: loaded.manifest.title,
      ...(loaded.manifest.summary ? { summary: loaded.manifest.summary } : {}),
      ...(loaded.manifest.description ? { description: loaded.manifest.description } : {}),
      fields,
      inputDefaults: defaults,
      steps: [{ itemId: "run", name: loaded.manifest.title }],
      ...(presentation ? { presentation } : {}),
      costPlan: plan ?? { pricingVersion: 1, base: 0, total: 0, steps: {} },
      credits: this.deps.credits?.balance(current.id) ?? null,
      nextAction: "prepare_own_package" as const,
    };
  }

  /** 服务页面读不到或校验不过时降级为「无页面」，让用户面按默认页渲染，而不是整个服务打不开。 */
  private safePresentation(project: string, packageId: string, manifest: DeclaredScenePackageManifest): PackagePresentation | undefined {
    try {
      return this.effectivePresentation(project, packageId, manifest);
    } catch (error) {
      writeLog("warn", "scene_package.presentation_invalid", { packageId, error: this.safeError(error) });
      return undefined;
    }
  }

  /**
   * 用户面只读工程状态：把包自己写进 framework.store 的那条账原样交给页面。
   *
   * 三条硬边界：
   * - **按身份隔离**：授权单元是 packageIds，未授权直接 403。不能像内部 `storeGet` 那样以
   *   @operator 身份代读——那条路径是包在自己的 run() 里读自己的账，对外暴露就成了越权读他人账。
   * - **只读**：这里没有任何写入路径。写入口只有包在 run() 期间的 `framework.store.set`；
   *   本接口连 expectedRevision 都不接受，不存在「顺手写一下」的入口。
   * - **体积上限**：超 `MAX_STORE_VALUE_BYTES` 报 400 而不是截断——被截断的 JSON 在页面上
   *   会显示成半截数据，比不显示更误导。
   */
  async mutateMultiTurnState(identity: Identity, packageId: string, raw: unknown) {
    const loaded = this.requireRunnable(packageId);
    const workspace = asRecord(loaded.manifest.presentation?.workspace);
    const contract = asRecord(workspace?.multiTurn) as { stateKey: string; identityFields: string[]; createFields: string[]; segmentFields: string[]; results?: { keyField: string; statusField: string; runIdField: string; outputsField: string } } | undefined;
    if (!contract) throw new HttpError(404, "服务未声明多轮工作区", "PACKAGE_MULTITURN_NOT_DECLARED");
    if (!this.deps.access) throw new HttpError(503, "场景包授权服务未启用", "PACKAGES_DISABLED");
    this.deps.access.authorizePackage(identity, packageId);
    const body = asRecord(raw) ?? {};
    if (body.operation !== "create_episode") throw new HttpError(400, "仅允许 create_episode 操作", "INVALID_MULTITURN_OPERATION");
    if (body.key !== undefined && body.key !== contract.stateKey) throw new HttpError(400, "状态键与声明不符", "INVALID_PACKAGE_STORE_KEY");
    if (body.value !== undefined) throw new HttpError(400, "不接受 value；请直接提交声明字段", "INVALID_MULTITURN_FIELDS");
    const fields = [...new Set([...contract.createFields, ...contract.identityFields])];
    const rawInputs = asRecord(body.inputs);
    if (!rawInputs || Object.keys(body).some(field => !["operation", "key", "revision", "inputs"].includes(field)) || Object.keys(rawInputs).some(field => !fields.includes(field))) throw new HttpError(400, "建集字段与声明不符", "INVALID_MULTITURN_FIELDS");
    const input = Object.fromEntries(fields.filter(field => rawInputs[field] !== undefined).map(field => [field, rawInputs[field]]));
    if (fields.some(field => !(field in input))) throw new HttpError(400, "建集字段与声明不符", "INVALID_MULTITURN_FIELDS");
    const definitions = new Map(loaded.manifest.inputs.map(field => [String(field.key), field]));
    for (const field of contract.identityFields) if (typeof input[field] !== "string" || !(input[field] as string).trim()) throw new HttpError(400, `字段 ${field} 不能为空`, "INVALID_MULTITURN_FIELDS");
    for (const [field, value] of Object.entries(input)) {
      const definition = definitions.get(field) as { type: string; options?: string[]; maximum?: number; minimum?: number } | undefined;
      if (!definition || !validPackageFieldValue(definition, value)) throw new HttpError(400, `字段 ${field} 类型或取值无效`, "INVALID_MULTITURN_FIELDS");
    }
    const identityFields = Object.fromEntries(contract.identityFields.map(field => [field, input[field]]));
    const episodeKey = `${String(identityFields.series).trim()} #${String(identityFields.episode_no).trim()}`;
    const current = await this.readStoreDocument(identity, packageId, contract.stateKey);
    const expected = body.revision;
    if (!Number.isSafeInteger(expected) || expected !== (current?.revision ?? 0)) throw new HttpError(409, "工程状态已更新，请重新读取", "PACKAGE_STORE_CONFLICT", { currentRevision: current?.revision ?? 0 });
    const episodes = asRecord(current?.value)?.episodes;
    const record = asRecord(episodes)?.[episodeKey];
    if (record) throw new HttpError(409, "该集已存在，请重新读取后选择", "PACKAGE_EPISODE_EXISTS");
    return this.startForUser(identity, packageId, { action: "create_episode", inputValues: { ...input, action: "create_episode" } });
  }

  private async readStoreDocument(_identity: Identity, packageId: string, key: string) {
    const project = await this.projectDirectory();
    const document = this.deps.store.getDocument<{ packageId: string; key: string; revision: number; value: JsonValue }>(project, PACKAGE_STORE_COLLECTION, storeDocumentId(packageId, key));
    return document;
  }

  async readState(identity: Identity, packageId: string, key?: string) {
    if (!this.deps.access) throw new HttpError(503, "场景包授权服务未启用", "PACKAGES_DISABLED");
    this.deps.access.authorizePackage(identity, packageId);
    const loaded = this.requireRunnable(packageId);
    if (key !== undefined && !STORE_KEY_PATTERN.test(key)) throw new HttpError(400, "存储键无效", "INVALID_PACKAGE_STORE_KEY", { key });
    const project = await this.projectDirectory();
    if (!project) throw new HttpError(409, "请先配置项目目录", "PROJECT_NOT_CONFIGURED");
    const userScoped = this.isPrivateWorkbench(project, packageId, loaded.manifest);
    const scope = userScoped ? ownerScopeOf(identity.id) : undefined;
    // listDocuments 已按 updated_at DESC 排：不带 key 时取到的第一条就是该包最近更新的那条账。
    const documents = this.deps.store.listDocuments<{ packageId: string; key: string; revision: number; value: JsonValue }>(project, PACKAGE_STORE_COLLECTION)
      .filter((document) => document.packageId === packageId && (userScoped ? (document as { scope?: string }).scope === scope : !(document as { scope?: string }).scope));
    const chosen = key === undefined ? documents[0] : documents.find((document) => document.key === key && (userScoped ? (document as { scope?: string }).scope === scope : !(document as { scope?: string }).scope));
    if (!chosen) throw new HttpError(404, "这个服务还没有可显示的工程状态", "PACKAGE_STATE_NOT_FOUND", { packageId, ...(key === undefined ? {} : { key }) });
    const value = chosen.value ?? null;
    const bytes = Buffer.byteLength(JSON.stringify(value), "utf8");
    if (bytes > MAX_STORE_VALUE_BYTES) {
      throw new HttpError(400, "工程状态超过可读取的大小上限", "PACKAGE_STATE_TOO_LARGE", { packageId, key: chosen.key, bytes, limit: MAX_STORE_VALUE_BYTES });
    }
    return { packageId, key: chosen.key, revision: chosen.revision, value, nextAction: "render_package_state" as const };
  }

  /** 本人的服务运行列表（新的在前）。 */
  async listOwnRuns(identity: Identity, query: { limit?: number; cursor?: string }) {
    const project = await this.projectDirectory();
    if (!project) throw new HttpError(409, "请先配置项目目录", "PROJECT_NOT_CONFIGURED");
    const all = this.deps.store.listDocuments<CodeScenePackageRun>(project, PACKAGE_RUNS_COLLECTION)
      .filter((run) => run.ownerUserId === identity.id || identity.role === "admin")
      .sort((left, right) => right.createdAt.localeCompare(left.createdAt) || right.id.localeCompare(left.id));
    const limit = Math.min(200, Math.max(1, query.limit ?? 50));
    const offset = query.cursor ? Number(Buffer.from(query.cursor, "base64url").toString("utf8")) : 0;
    if (!Number.isSafeInteger(offset) || offset < 0) throw new HttpError(400, "分页游标无效", "INVALID_PACKAGE_CURSOR");
    const page = all.slice(offset, offset + limit);
    return {
      items: page.map((run) => this.viewUserRun(run)),
      total: all.length,
      hasMore: offset + page.length < all.length,
      ...(offset + page.length < all.length ? { nextCursor: Buffer.from(String(offset + page.length)).toString("base64url") } : {}),
      nextAction: "get_own_package_run" as const,
    };
  }

  /** 本人的单条服务运行；他人一律 404（不区分「不存在」与「不是你的」）。 */
  async getOwnRun(identity: Identity, packageRunId: string) {
    const record = await this.requireOwnRun(identity, packageRunId);
    return this.viewUserRun(record);
  }

  /** 服务级产出：按子运行聚合媒体，用户不需要知道来自哪次子运行。 */
  async ownOutputs(identity: Identity, packageRunId: string) {
    const record = await this.requireOwnRun(identity, packageRunId);
    const project = await this.projectDirectory();
    if (!project) throw new HttpError(409, "请先配置项目目录", "PROJECT_NOT_CONFIGURED");
    const items: Array<{ index: number; name: string; media: Array<{ url: string; kind: "image" | "video" | "audio" }> }> = [];
    record.runIds.forEach((runId, index) => {
      const run = this.deps.store.getRun(project, runId);
      if (!run) return;
      const seen = new Set<string>();
      const media = run.outputs.flatMap((output) => {
        if (!/^(image|video|audio)(_list)?$/.test(output.type)) return [];
        const values = Array.isArray(output.value) ? output.value : [output.value];
        return values.flatMap((value, mediaIndex) => {
          const identityKey = typeof value === "string" ? value : JSON.stringify(value ?? null);
          if (seen.has(identityKey)) return [];
          seen.add(identityKey);
          const parameters = new URLSearchParams({ outputKey: output.key, mediaIndex: String(mediaIndex) });
          return [{ url: "/api/v1/runs/" + run.runId + "/output-media?" + parameters, kind: (output.type.startsWith("video") ? "video" : output.type.startsWith("audio") ? "audio" : "image") as "image" | "video" | "audio" }];
        });
      });
      if (media.length) items.push({ index: index + 1, name: record.packageTitle, media });
    });
    return { packageRunId, items, total: items.reduce((sum, item) => sum + item.media.length, 0), nextAction: "get_own_package_run" as const };
  }

  /** 本次运行的原始输入：字段取提交时固化的契约，值取提交快照，之后改包不影响。 */
  async ownInputs(identity: Identity, packageRunId: string, query: RunInputQuery) {
    const record = await this.requireOwnRun(identity, packageRunId);
    const fields = (record.inputFields ?? []).map((field) => normalizeInputField(field)).filter((field): field is NonNullable<typeof field> => Boolean(field));
    const fallback = fields.length ? fields : Object.keys(record.inputValues ?? {}).map((key) => ({ key, type: "text" }));
    return {
      ...packageRunInputs({ id: record.id, versionId: record.packageId, inputValues: (record.inputValues ?? {}) as Record<string, JsonValue>, fields: fallback }, query),
      packageRunId: record.id,
      packageId: record.packageId,
      versionId: record.packageId,
      nextAction: "prepare_own_package" as const,
    };
  }

  /** 取消：标记终态、尽力取消在途子运行、按未完成全额退还预扣。 */
  async cancelOwnRun(identity: Identity, packageRunId: string) {
    const record = await this.requireOwnRun(identity, packageRunId);
    const project = await this.projectDirectory();
    if (!project) throw new HttpError(409, "请先配置项目目录", "PROJECT_NOT_CONFIGURED");
    if (record.cancelledAt || record.status === "cancelled") return this.viewUserRun(record);
    if (record.status !== "running") throw new HttpError(409, "这条服务运行已经结束，不能取消", "PACKAGE_RUN_NOT_CANCELLABLE", { status: record.status });
    const cancelledAt = this.now().toISOString();
    this.updateRun(project, packageRunId, (current) => ({ ...current, status: "cancelled", cancelledAt, finishedAt: cancelledAt }));
    for (const runId of record.runIds) {
      try { await this.deps.runs.cancel(project, runId); } catch { /* 子运行取消失败由它自己的真实状态反映 */ }
    }
    this.settle(project, packageRunId, 0);
    const latest = this.deps.store.getDocument<CodeScenePackageRun>(project, PACKAGE_RUNS_COLLECTION, packageRunId)!;
    return this.viewUserRun(latest);
  }

  private async requireOwnRun(identity: Identity, packageRunId: string): Promise<CodeScenePackageRun> {
    const project = await this.projectDirectory();
    if (!project) throw new HttpError(409, "请先配置项目目录", "PROJECT_NOT_CONFIGURED");
    const record = this.deps.store.getDocument<CodeScenePackageRun>(project, PACKAGE_RUNS_COLLECTION, packageRunId);
    if (!record || (record.ownerUserId !== identity.id && identity.role !== "admin")) {
      throw new HttpError(404, "没有找到这条服务运行", "PACKAGE_RUN_NOT_FOUND", { packageRunId });
    }
    return record;
  }

  /**
   * 用户面运行视图：只说「做到哪一步、出没出结果、扣了多少」。
   * 执行场景 ID、子运行 ID、磁盘路径与内部错误原文都是实现细节，一律不下发。
   */
  viewUserRun(record: CodeScenePackageRun) {
    const stage = record.cancelledAt ? "cancelled" : record.status === "completed" ? "completed" : record.status === "failed" ? "failed" : "running";
    // 代码包对用户是「一个服务、一步完成」：进度按单步投影，与配置型包的 progress 形状对齐，
    // 用户页才能用同一套渲染（结果画廊按 completed>0 判断是否出图）。
    const total = 1;
    const completed = record.status === "completed" ? 1 : 0;
    return {
      packageRunId: record.packageRunId,
      packageId: record.packageId,
      title: record.packageTitle,
      status: record.status,
      stage,
      createdAt: record.createdAt,
      updatedAt: record.updatedAt,
      ...(record.finishedAt ? { finishedAt: record.finishedAt } : {}),
      progress: { total, completed, current: Math.min(total, completed + 1) },
      inputCount: Object.keys(record.inputValues ?? {}).length,
      ...(record.credit ? { credit: { total: record.credit.total, ...(record.credit.settlement ? { settlement: record.credit.settlement } : {}) } } : {}),
      nextAction: stage === "running" ? "wait" : "get_own_package_run",
    };
  }

  private putRun(project: string, record: CodeScenePackageRun, expectedRevision: number): CodeScenePackageRun {
    try {
      return this.deps.store.putDocumentChecked(project, PACKAGE_RUNS_COLLECTION, record, expectedRevision);
    } catch (error) {
      if ((error as Error).message === "DOCUMENT_CONFLICT") {
        throw new HttpError(409, "场景包运行已被修改", "PACKAGE_RUN_CONFLICT", { packageRunId: record.id });
      }
      throw error;
    }
  }

  private updateRun(project: string, packageRunId: string, transform: (current: CodeScenePackageRun) => CodeScenePackageRun): void {
    for (let attempt = 0; attempt < 5; attempt += 1) {
      const current = this.deps.store.getDocument<CodeScenePackageRun>(project, PACKAGE_RUNS_COLLECTION, packageRunId);
      if (!current) return;
      try {
        this.deps.store.putDocumentChecked(project, PACKAGE_RUNS_COLLECTION, { ...transform(current), updatedAt: this.now().toISOString() }, current.revision);
        return;
      } catch (error) {
        if ((error as Error).message !== "DOCUMENT_CONFLICT") throw error;
      }
    }
  }
}

function storeDocumentId(packageId: string, key: string, scope?: string) {
  return scope ? packageId + "/" + scope + "/" + key : packageId + "/" + key;
}

/** 私有工作台是包级声明；管理端覆盖也要经过 presentation 校验，因此这里读的是生效后的 manifest。 */
function isPrivateReviewWorkbench(manifest: CodeScenePackageManifest): boolean {
  const presentation = asRecord(manifest.presentation);
  const workspace = presentation ? asRecord(presentation.workspace) : undefined;
  const contract = workspace ? asRecord(workspace.reviewWorkbench) : undefined;
  return contract?.private === true;
}

/**
 * 包声明的输入字段（package.json 里是自由形状的 record）收敛成运行期契约。
 * 代码只按 key 读，所以 type 缺省按 text 处理、label 缺省取 key，其余非法值直接丢弃。
 */
function normalizeInputField(raw: unknown): RunInputField | undefined {
  const record = asRecord(raw);
  if (!record || typeof record.key !== "string" || !record.key) return undefined;
  const type = typeof record.type === "string" && record.type ? record.type : "text";
  return {
    key: record.key,
    type,
    ...(typeof record.label === "string" ? { label: record.label } : {}),
    ...(typeof record.required === "boolean" ? { required: record.required } : {}),
    ...(typeof record.hidden === "boolean" ? { hidden: record.hidden } : {}),
    ...(typeof record.minimum === "number" ? { minimum: record.minimum } : {}),
    ...(typeof record.maximum === "number" ? { maximum: record.maximum } : {}),
    ...(Array.isArray(record.options) && record.options.every((option) => typeof option === "string") ? { options: record.options as string[] } : {}),
    ...(record.defaultValue !== undefined ? { defaultValue: record.defaultValue as JsonValue } : {}),
    ...(record.inputMode === "object_array" ? { inputMode: "object_array" as const } : {}),
    ...(Array.isArray(record.itemFields) ? { itemFields: record.itemFields as RunInputField["itemFields"] } : {}),
  };
}

function executorMismatch(packageId: string, field: "sceneId" | "versionId", supplied: unknown, expected: string): HttpError {
  return new HttpError(400, "场景包只能执行配置的执行器：" + expected + "；不能改为 " + String(supplied), "PACKAGE_EXECUTOR_MISMATCH", {
    packageId,
    field,
    expected,
    supplied: typeof supplied === "string" ? supplied : typeof supplied,
  });
}

function jsonValue(value: unknown): JsonValue {
  if (value === undefined || value === null) return null;
  try {
    const text = JSON.stringify(value);
    if (typeof text !== "string" || text.length > MAX_STORE_VALUE_BYTES) throw new Error("too large");
    return JSON.parse(text) as JsonValue;
  } catch {
    throw new HttpError(400, "值不是可序列化的 JSON", "INVALID_PACKAGE_STORE_VALUE");
  }
}
