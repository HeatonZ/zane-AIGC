import { AccessApiError, accessApi, jsonBody } from "./accessApi";

export const operationLabels = {
  submit: "提交服务", create_episode: "创建剧集", run_segment: "生成分段", select_take: "切换版本", run_stage: "执行阶段",
} as const;
export type PackageOperation = keyof typeof operationLabels;
export interface PackageIntent { packageId: string; operation: PackageOperation; runId: string }
export interface PackageReceipt { packageRunId: string; packageId?: string; status: string; title: string; createdAt: string }
type Scope = Pick<PackageIntent, "packageId" | "operation">;
const prefix = (actor: string) => "zane-studio:package-intent:v1:" + encodeURIComponent(actor) + ":";
const key = (actor: string, scope: Scope) => prefix(actor) + encodeURIComponent(scope.packageId) + ":" + scope.operation;
const uuid = /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i;

// One slot per account, product and operation. The value is only an opaque run ID:
// no input, price, media, credentials or server response ever enters persistence.
export function pendingPackages(storage: Storage, actor: string): PackageIntent[] {
  const items: PackageIntent[] = [];
  for (let i = 0; i < storage.length; i++) {
    const k = storage.key(i);
    if (!k?.startsWith(prefix(actor))) continue;
    const [encoded, op, extra] = k.slice(prefix(actor).length).split(":");
    const runId = storage.getItem(k);
    if (!encoded || extra !== undefined || !Object.hasOwn(operationLabels, op) || !runId || !uuid.test(runId)) continue;
    try { items.push({ packageId: decodeURIComponent(encoded), operation: op as PackageOperation, runId }); }
    catch { /* Not a slot written by this version. */ }
  }
  return items;
}

export function checkPackageSlot(storage: Storage, actor: string, scope: Scope): void {
  if (storage.getItem(key(actor, scope)) !== null) {
    throw new Error("上一次「" + operationLabels[scope.operation] + "」还没有确认。请先查询原编号；当前输入没有提交。");
  }
}

// localStorage has no compare-and-set. Web Locks serialize the short reservation
// AND conditional release across same-origin tabs. No HTTP call runs inside a lock.
type SlotLocks = Pick<LockManager, "request">;
function withSlotLock<T>(actor: string, scope: Scope, work: () => T, locks: SlotLocks | undefined) {
  if (!locks?.request) throw new Error("此浏览器无法安全协调多个页面的提交，本次没有发送。请使用支持 Web Locks 的浏览器，通过 HTTPS 或本机地址打开。");
  return locks.request(key(actor, scope), work);
}

export async function reservePackageSlot(storage: Storage, actor: string, scope: Scope,
  session: AbortSignal, locks: SlotLocks | undefined = navigator.locks): Promise<PackageIntent> {
  return withSlotLock(actor, scope, () => {
    session.throwIfAborted();
    checkPackageSlot(storage, actor, scope);
    const intent = { ...scope, runId: crypto.randomUUID() };
    storage.setItem(key(actor, scope), intent.runId);
    if (storage.getItem(key(actor, scope)) !== intent.runId) throw new Error("提交编号未能保存，本次没有发送。");
    return intent;
  }, locks);
}

export function ownsPackageSlot(storage: Storage, actor: string, intent: PackageIntent): boolean {
  return storage.getItem(key(actor, intent)) === intent.runId;
}

export async function releasePackageSlot(storage: Storage, actor: string, intent: PackageIntent,
  session: AbortSignal, locks: SlotLocks | undefined = navigator.locks): Promise<boolean> {
  return withSlotLock(actor, intent, () => {
    if (session.aborted || !ownsPackageSlot(storage, actor, intent)) return false;
    storage.removeItem(key(actor, intent));
    return true;
  }, locks);
}

/** The workbench supplies its approved browser storage boundary; UI hooks only see these scoped operations. */
export function packageReceiptStore(actor: string, storage: () => Storage) {
  return { actor,
    list: () => pendingPackages(storage(), actor),
    owns: (intent: PackageIntent) => ownsPackageSlot(storage(), actor, intent),
    check: (scope: Scope) => checkPackageSlot(storage(), actor, scope),
    reserve: (scope: Scope, signal: AbortSignal) => reservePackageSlot(storage(), actor, scope, signal),
    release: (intent: PackageIntent, signal: AbortSignal) => releasePackageSlot(storage(), actor, intent, signal),
    includesKey: (k: string | null) => k === null || k.startsWith(prefix(actor)),
  };
}
export type PackageReceiptStore = ReturnType<typeof packageReceiptStore>;

// Only explicit pre-admission errors from the original POST release a slot.
// In particular a busy response, an unknown 4xx and every GET failure are inconclusive.
export function rejectedPackagePost(error: unknown): boolean {
  return error instanceof AccessApiError && (
    (error.status === 402 && error.code === "CREDIT_INSUFFICIENT") ||
    (error.status === 403 && error.code === "PACKAGE_ACCESS_DENIED") ||
    // PACKAGE_INPUT_INVALID is the manifest input contract's structured pre-admission rejection
    // (required / type / enum / bounds); it never starts a run, so the slot must be released.
    (error.status === 400 && ["PACKAGE_INPUT_INVALID", "REQUIRED_INPUT_MISSING", "INPUT_TYPE_MISMATCH", "INPUT_TOO_LARGE",
      "INPUT_OUT_OF_RANGE", "INVALID_INPUT_OPTION", "INVALID_TAKE_ID", "INVALID_PACKAGE_RUN_ID"].includes(error.code))
  );
}

function checkedRun<T extends PackageReceipt>(candidate: T | undefined, intent: Pick<PackageIntent, "runId" | "packageId">): T {
  if (!candidate || candidate.packageRunId !== intent.runId || candidate.packageId !== intent.packageId
    || typeof candidate.status !== "string" || !candidate.status || typeof candidate.title !== "string"
    || typeof candidate.createdAt !== "string") throw new Error("回执与原编号或服务不符。");
  return candidate;
}

export async function postPackage<T extends PackageReceipt>(actor: string, intent: PackageIntent, data: object, session: AbortSignal): Promise<T> {
  const response = await accessApi<{ packageRun?: T; created?: boolean }>(
    "/api/v1/self/packages/" + encodeURIComponent(intent.packageId) + "/runs",
    { ...jsonBody({ ...data, packageRunId: intent.runId }), signal: AbortSignal.any([session, AbortSignal.timeout(30_000)]) }, actor,
  );
  if (typeof response?.created !== "boolean") throw new Error("提交回执不完整。");
  return checkedRun(response.packageRun, intent);
}

export async function readPackageReceipt<T extends PackageReceipt>(actor: string, intent: Pick<PackageIntent, "runId" | "packageId">, session: AbortSignal): Promise<T> {
  const run = await accessApi<T>("/api/v1/self/package-runs/" + encodeURIComponent(intent.runId),
    { signal: AbortSignal.any([session, AbortSignal.timeout(10_000)]), cache: "no-store" }, actor);
  return checkedRun(run, intent);
}

/**
 * 失败时把「原因码 + 子运行 ID」带给用户。
 *
 * 事故复盘：v0.19.7 让所有 native 口播单镜挂在 CODE_EXECUTION_FAILED，但回执只有
 * 「运行未成功（失败不扣费）」——除非用户把后台日志贴过来，否则无从定位。这里只展示
 * 平台已经下发的结构化诊断，不回显内部堆栈、组件名或原始输入。
 */
export type FailureAwareReceipt = PackageReceipt & {
  stage?: string;
  error?: string | null;
  errorCode?: string | null;
  errorRunId?: string | null;
};

/** 结构化失败诊断：「失败原因: <code> · 子运行 <id>」；没有诊断字段时返回空串。 */
export function failureReason(run: FailureAwareReceipt): string {
  const code = typeof run.errorCode === "string" ? run.errorCode.trim() : "";
  const runId = typeof run.errorRunId === "string" ? run.errorRunId.trim() : "";
  if (!code && !runId) return "";
  return `失败原因: ${code || "未知"}${runId ? ` · 子运行 ${runId}` : ""}`;
}

export function receiptStatus(run: FailureAwareReceipt): string {
  if (run.status === "completed_with_errors") return "部分完成";
  const status = run.stage ?? run.status;
  const base = ({ queued: "排队中", running: "进行中", waiting_confirm: "等你确认", completed: "已完成",
    failed: "运行未成功", cancelled: "已取消" } as Record<string, string>)[status] ?? "已受理";
  if (base !== "运行未成功") return base;
  const reason = failureReason(run);
  return reason ? `${base}（${reason}）` : base;
}

/**
 * 失败 banner 文案：优先展示「失败原因: <code> · 子运行 <id>」，再附上已脱敏的可读文案。
 * 没有结构化诊断时退回原来的 error 文案 / receiptStatus。
 */
export function failureBanner(run: FailureAwareReceipt): string {
  const reason = failureReason(run);
  const message = typeof run.error === "string" ? run.error.trim() : "";
  if (reason) return message ? `${reason}：${message}` : reason;
  if (message) return message;
  return receiptStatus(run);
}
