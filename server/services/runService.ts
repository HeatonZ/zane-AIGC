import { EventEmitter } from "node:events";
import { randomUUID } from "node:crypto";
import { copyFile, mkdir, readdir, stat } from "node:fs/promises";
import path from "node:path";
import { discardRunArtifacts, isRunId, readRunRecord, restoreArchivedRunInputs } from "../artifacts/runArtifacts.js";
import { isActiveRunStatus } from "../domain/types.js";
import type { RunEvent, RunRecord, RunSubmitter, SavedSettings } from "../domain/types.js";
import { asRecord, normalizeMediaList } from "../domain/workflowValues.js";
import { mediaKindFromWorkflowType } from "../runtimeValue.js";
import { externalizeRuntimeValue } from "../domain/workflowValues.js";
import { ExecutorRegistry } from "../execution/executorRegistry.js";
import { executeWorkflow, type ExecutionContext, type ExecutionResult, type PreparedRun } from "../execution/workflowExecutor.js";
import { HttpError } from "../errors.js";
import { log } from "../observability/logger.js";
import { writeJsonFile } from "../storage/jsonFileStore.js";
import { SqliteStore, finalizationCollection, type PaidFinalizationReceipt, type RunListQuery } from "../storage/sqliteStore.js";
import { planRerun } from "./rerunPlanner.js";
import { validateWorkflowShape, validateCarryReferences, validateStartConditionReferences } from "../domain/workflowValidation.js";
import { validateWorkflowInputs } from "../domain/inputValidation.js";
import { normalizeRunWorkflow } from "../domain/workflowValues.js";
import { prepareRun } from "./runPreparation.js";
import { StepConcurrencyScheduler, StepSchedulerShutdownError } from "../execution/stepConcurrencyScheduler.js";
import { measureStepAttempt, type StepAttemptTiming } from "./bottleneckStepMetrics.js";

interface ServiceOptions {
  store: SqliteStore;
  executors: ExecutorRegistry;
  loadSettings(): Promise<SavedSettings>;
  maxActiveRuns?: number;
  getMaxActiveRuns?(): number;
  /** Two-pool step-level limits; callers may omit this and use a single shared legacy limit. */
  getStepConcurrencyLimits?(): import("../execution/stepConcurrencyScheduler.js").StepConcurrencyLimits;
  /** 单账户在跑上限；0 或省略表示只受全局并发限制。 */
  getMaxActiveRunsPerUser?(): number;
  /** 可选：core.code 本地导出的受控根目录；返回空串表示关闭。运行开始时读取一次。 */
  getLocalExportRoot?(): string;
  resolveAssets?: import("./runPreparation.js").PreparationDependencies["resolveAssets"];
  execute?(prepared: PreparedRun, context: ExecutionContext): Promise<ExecutionResult>;
  /** 可选：记录终态样本供只读指标展示；不参与执行语义。 */
  metricsTracker?: import("./runMetricsTracker.js").RunMetricsTracker;
  /** 可选：积分闸门。只有调用方显式传入 pricing 的运行才会预扣（用户自助路径）。 */
  credits?: RunCreditHooks;
  /** 可选：运行事件旁路（通知 Webhook 等）。必须同步、无 I/O，抛错也不影响运行。 */
  observeEvents?(run: RunRecord, events: RunEvent[]): void;
}
/** Both hooks are synchronous and must write through the run store's own connection. */
export interface RunCreditHooks {
  readonly store: SqliteStore;
  reserve(userId: string, runId: string, plan: import("../domain/scenePricing.js").RunCreditPlan): unknown;
  settle(run: RunRecord, onNewEntry?: (entryId: string) => void): import("../domain/scenePricing.js").RunCreditSettlement | undefined;
}
type RunChanges = Array<{ type: string; stepId?: string; payload?: Record<string, unknown> }>;
interface CreditFinalization { id: string; revision: number; project: string; run: RunRecord; changes: RunChanges }
class CreditFinalizationError extends HttpError {
  constructor() { super(503, "运行结果等待积分结算恢复，请勿重新提交生成任务", "RUN_CREDIT_FINALIZATION_PENDING"); }
}
interface ActiveJob { prepared: PreparedRun; controller: AbortController; done: Promise<void>; shutdown: boolean; stepTimings?: StepAttemptTiming[] }
function key(projectDirectory: string, runId: string) { return `${projectDirectory}\n${runId}`; }

export class RunService {
  private readonly events = new EventEmitter();
  private readonly active = new Map<string, ActiveJob>();
  private readonly preparing = new Set<string>();
  private readonly pendingCredit = new Set<string>();
  // Only intents that could not yet be written to SQLite need a full in-memory copy.
  private readonly unstagedCredit = new Map<string, CreditFinalization>();
  private readonly creditFailures = new EventEmitter().setMaxListeners(0);
  private readonly preparingOwners = new Map<string,string>();
  private readonly importing = new Map<string, Promise<void>>();
  private readonly queue: PreparedRun[] = [];
  private readonly mirrors = new Map<string, Promise<void>>();
  private readonly mirrorPending = new Map<string, { run: RunRecord; events: RunEvent[]; resolve: () => void; done: Promise<void> }>();
  private readonly options: ServiceOptions;
  private readonly stepScheduler: StepConcurrencyScheduler;
  private accepting = true;
  private started = false;
  private starting?: Promise<void>;
  private closed = false;
  constructor(options: ServiceOptions) {
    this.options = options;
    this.events.setMaxListeners(0);
    this.stepScheduler = new StepConcurrencyScheduler(() => this.options.getStepConcurrencyLimits?.() ?? this.legacyStepLimits());
  }
  private legacyStepLimits() {
    const legacy = this.options.getMaxActiveRuns?.() ?? this.options.maxActiveRuns ?? 2;
    return { maxActiveGpuSteps: legacy, maxActiveGeneralSteps: legacy };
  }
  get store() { return this.options.store; }
  private creditHooks() {
    const hooks = this.options.credits;
    if (!hooks || hooks.store !== this.store) throw new Error("积分服务必须与运行共用同一个 SQLite 连接");
    return hooks;
  }
  private get metricsTracker() { return this.options.metricsTracker; }
  isPreparing(projectDirectory: string, runId: string) { return this.preparing.has(key(projectDirectory, runId)); }
  isPreparingFor(project: string, runId: string, userId: string) { return this.preparingOwners.get(key(project,runId)) === userId; }
  /** Re-evaluate step admission after a committed configuration change. Existing permits are not interrupted. */
  refreshConcurrency() { this.stepScheduler.refresh(); this.pump(); }
  stepConcurrencyMetrics() { return this.stepScheduler.metrics(); }
  private stepLimits() {
    const limits = this.options.getStepConcurrencyLimits?.() ?? this.legacyStepLimits();
    return { maxActiveGpuSteps: Math.max(1, Math.floor(limits.maxActiveGpuSteps)), maxActiveGeneralSteps: Math.max(1, Math.floor(limits.maxActiveGeneralSteps)) };
  }
  /**
   * 运行生命周期计数（active/queued/preparing）与步骤资源计数量纲不同。
   * canonical 字段是 *Runs / *Steps；旧运行字段保留为已弃用别名，不再用于任何运行准入。
   */
  metrics() {
    const steps = this.stepScheduler.metrics();
    const limits = this.stepLimits();
    return {
      maxActiveGpuSteps: limits.maxActiveGpuSteps, maxActiveGeneralSteps: limits.maxActiveGeneralSteps,
      maxActiveRuns: limits.maxActiveGpuSteps, generalMaxActiveRuns: limits.maxActiveGeneralSteps,
      activeRuns: this.active.size, queuedRuns: this.queue.length, preparingRuns: this.preparing.size,
      active: this.active.size, queued: this.queue.length, preparing: this.preparing.size,
      gpuActiveSteps: steps.gpuActiveSteps, gpuQueuedSteps: steps.gpuQueuedSteps,
      generalActiveSteps: steps.generalActiveSteps, generalQueuedSteps: steps.generalQueuedSteps,
      comfyuiActive: steps.gpuActiveSteps, comfyuiQueued: steps.gpuQueuedSteps,
      generalActive: steps.generalActiveSteps, generalQueued: steps.generalQueuedSteps,
      accepting: this.accepting, ready: this.started && !this.closed,
      subscribers: this.events.eventNames().filter((name) => name !== "shutdown").reduce((sum, name) => sum + this.events.listenerCount(name), 0),
    };
  }

  async start() {
    if (this.started) return;
    this.ensureOpen();
    this.starting ??= this.recover();
    await this.starting;
  }

  private async recover() {
    // An interrupted accounting commit has the executor's exact result. Replay only SQLite
    // writes, before the ordinary queued/stale recovery can start work or recalculate charges.
    for (const intent of this.store.listDocumentsAcrossProjects<CreditFinalization>(finalizationCollection)) {
      if (this.closed) return;
      try { await this.persist(intent.project, intent.run, intent.changes); }
      catch (error) { log("error", "run.credit_recovery_failed", { runId: intent.id, error: String(error) }); }
    }
    for (const entry of this.store.unfinishedRuns()) {
      if (this.closed) return;
      if (this.pendingCredit.has(key(entry.projectDirectory, entry.run.runId))) continue;
      const submission = entry.submission as PreparedRun | undefined;
      if (entry.run.status === "queued" && submission?.runId === entry.run.runId && submission?.settings?.projectDirectory === entry.projectDirectory) {
        try {
          const inputValues = await restoreArchivedRunInputs(entry.projectDirectory, entry.run.runId, submission.executionWorkflow, submission.inputValues);
          if (this.closed) return;
          // Cancellation may have happened while restoring the archive; never resurrect it.
          if (this.store.getRun(entry.projectDirectory, entry.run.runId)?.status !== "queued") continue;
          const restored = { ...submission, inputValues };
          await this.persist(entry.projectDirectory, { ...entry.run, inputValues: externalizeRuntimeValue(inputValues) as RunRecord["inputValues"] }, [{ type: "run.recovered_queued" }], restored);
          if (this.closed) return;
          if (this.store.getRun(entry.projectDirectory, entry.run.runId)?.status !== "queued") continue;
          if (!this.queue.some(job => key(job.settings.projectDirectory, job.runId) === key(entry.projectDirectory, entry.run.runId))) this.queue.push(restored);
          log("info", "run.recovered_queued", { runId: entry.run.runId });
        } catch (error) {
          if (this.closed) return;
          if (this.store.getRun(entry.projectDirectory, entry.run.runId)?.status !== "queued") continue;
          const message = "恢复输入归档失败，请检查素材或从备份恢复：" + (error instanceof Error ? error.message : String(error));
          await this.recoverInterrupted(entry.projectDirectory, { ...entry.run, status: "stale", finishedAt: new Date().toISOString(), error: message }, [{ type: "run.stale", payload: { error: message } }]);
          log("warn", "run.queued_recovery_failed", { runId: entry.run.runId, error: message });
        }
      } else {
        const cancelled = entry.run.status === "cancelling";
        const updated: RunRecord = { ...entry.run, status: cancelled ? "cancelled" : "stale", finishedAt: new Date().toISOString(), error: cancelled ? "服务重启前已请求取消" : "服务已重启；已执行任务不会自动重复提交，请从断点继续" };
        await this.recoverInterrupted(entry.projectDirectory, updated, [{ type: cancelled ? "run.cancelled" : "run.stale" }]);
      }
    }
    if (this.closed) return;
    this.started = true;
    this.pump();
  }

  private ensureOpen() {
    if (this.closed) throw new HttpError(503, "运行服务已关闭");
  }

  private async recoverInterrupted(project: string, run: RunRecord, changes: RunChanges) {
    try { await this.persist(project, run, changes); }
    catch (error) {
      // A fenced paid run remains recoverable; do not stop unrelated queued runs from starting.
      if (!(error instanceof CreditFinalizationError)) throw error;
    }
  }

  async submit(body: unknown, access?: { ownerUserId: string; submitter?: RunSubmitter; authorize(): void; credit?: { userId: string; plan: import("../domain/scenePricing.js").RunCreditPlan; pricing?: import("../domain/scenePricing.js").ScenePricing } }): Promise<RunRecord> {
    if (!this.accepting) throw new HttpError(503, "服务正在关闭，暂不接受新运行");
    const value = body && typeof body === "object" ? body as Record<string, unknown> : {};
    const runId = value.runId === undefined ? randomUUID() : value.runId;
    if (typeof runId !== "string" || !isRunId(runId)) throw new HttpError(400, "运行记录编号无效");
    const source = value.resumeFromRunId ?? value.rerunFromRunId;
    if (source !== undefined && (typeof source !== "string" || !isRunId(source))) throw new HttpError(400, "断点来源运行记录编号无效");
    const settings = await this.options.loadSettings();
    if (!this.accepting) throw new HttpError(503, "服务正在关闭，暂不接受新运行");
    const runKey = key(settings.projectDirectory, runId);
    const sourceKey = typeof source === "string" ? key(settings.projectDirectory, source) : undefined;
    if (this.preparing.has(runKey) || this.store.getRun(settings.projectDirectory, runId)) throw new HttpError(409, "运行记录编号已存在", "RUN_ALREADY_EXISTS");
    // 租户公平配额：单个账户不得占满全局队列（含排队、执行与等待审核）。
    const perUserLimit = this.options.getMaxActiveRunsPerUser?.() ?? 0;
    if (access?.ownerUserId && perUserLimit > 0) {
      const active = this.store.activeRunsForOwner(settings.projectDirectory, access.ownerUserId);
      if (active >= perUserLimit) throw new HttpError(429, `同时进行的任务已达上限（${perUserLimit} 个），请等待已有任务结束后再提交`, "USER_RUN_LIMIT_REACHED", { active, limit: perUserLimit, nextAction: "wait_for_existing_runs" });
    }
    if (sourceKey && (this.preparing.has(sourceKey) || [...this.active.values()].some((job) => (job.prepared.resumedFromRunId ?? job.prepared.rerunFromRunId) === source && job.prepared.settings.projectDirectory === settings.projectDirectory) || this.queue.some((job) => (job.resumedFromRunId ?? job.rerunFromRunId) === source && job.settings.projectDirectory === settings.projectDirectory))) throw new HttpError(409, "这条运行记录已有续跑任务");
    this.preparing.add(runKey);
    if (access) this.preparingOwners.set(runKey,access.ownerUserId);
    if (sourceKey) this.preparing.add(sourceKey);
    let prepared: PreparedRun | undefined;
    let accepted = false;
    try {
      prepared = await prepareRun(body, runId, settings, { getRun: (project, id) => this.getRun(project, id, true), supportsStep: (kind) => this.options.executors.supports(kind), prepareStep: (step) => this.options.executors.prepareStep(step), capabilities: this.options.executors.definitions(), resolveAssets: this.options.resolveAssets });
      if (!this.accepting) throw new HttpError(503, "服务正在关闭；本次提交未进入队列");
      const workflow = prepared.executionWorkflow;
      access?.authorize();
      const charge = access?.credit && access.credit.plan.total > 0 ? access.credit : undefined;
      const record: RunRecord = {
        ...(access ? { ownerUserId: access.ownerUserId, ...(access.submitter ? { submitter: access.submitter } : {}) } : {}),
        ...(charge ? { credit: { plan: charge.plan, ...(charge.pricing ? { pricing: charge.pricing } : {}) } } : {}),
        runId, sceneId: workflow.sceneId ?? "comic", workflowName: workflow.name ?? "未命名工作流", status: "queued",
        createdAt: prepared.createdAt, startedAt: prepared.createdAt, steps: [], outputs: [],
        inputValues: externalizeRuntimeValue(prepared.inputValues) as RunRecord["inputValues"], workflow,
        artifacts: prepared.artifacts, ...(prepared.feedbackHistory?.length ? { feedbackHistory: prepared.feedbackHistory } : {}), ...(prepared.runTitle ? { runTitle: prepared.runTitle } : {}),
        ...(prepared.packageRunId ? { packageRunId: prepared.packageRunId } : {}),
        ...(prepared.resumedFromRunId ? { resumedFromRunId: prepared.resumedFromRunId } : {}),
        ...(prepared.rerunFromRunId ? { rerunFromRunId: prepared.rerunFromRunId, rerunPlan: prepared.rerun!.plan, rerunRequest: prepared.rerun!.request } : {}),
      };
      const events = charge ? this.store.transaction(() => {
        if (charge.userId !== record.ownerUserId) throw new Error("积分账户与运行归属不一致");
        if (this.store.creditEntryByKey("run_reserve:" + runId)) throw new HttpError(409, "运行编号已有预扣记录，请先核对原任务", "RUN_ALREADY_EXISTS");
        this.creditHooks().reserve(charge.userId, runId, charge.plan);
        return this.store.createRun(settings.projectDirectory, record, prepared);
      }) : this.store.createRun(settings.projectDirectory, record, prepared);
      accepted = true;
      this.publish(settings.projectDirectory, record, events);
      this.queue.push(prepared);
      log("info", "run.queued", { runId, sceneId: record.sceneId, ...(record.packageRunId ? { packageRunId: record.packageRunId } : {}) });
      setImmediate(() => this.pump());
      return record;
    } catch (error) {
      // Only remove the directory owned by this uncommitted preparation, never an accepted run.
      if (prepared && !accepted) await discardRunArtifacts(settings.projectDirectory, runId).catch(failure => log("warn", "run.preparation_cleanup_failed", { runId, error: String(failure) }));
      throw error;
    } finally { this.preparing.delete(runKey); this.preparingOwners.delete(runKey); if (sourceKey) this.preparing.delete(sourceKey); }
  }

  async review(project: string, runId: string, raw: unknown, authorize?: () => void, actorId?: string): Promise<RunRecord> {
    if (!this.accepting) throw new HttpError(503, "服务正在关闭");
    const runKey = key(project, runId);
    if (this.pendingCredit.has(runKey)) throw new CreditFinalizationError();
    if (this.preparing.has(runKey)) throw new HttpError(409, "此运行的确认正在提交中");
    this.preparing.add(runKey);
    try {
      await this.getRun(project, runId, true);
      const job = this.active.get(runKey);
      if (this.store.getRun(project, runId)?.status === "waiting" && job) await job.done;
      const run = this.store.getRun(project, runId);
      const body = asRecord(raw);
      if (!run) throw new HttpError(404, "运行不存在");
      if (run.status !== "waiting" || !run.pendingReview || body?.reviewId !== run.pendingReview.id) throw new HttpError(409, "确认状态已变化，请刷新后重试", "REVIEW_CONFLICT");
      if (body.action !== "approve" && body.action !== "redo") throw new HttpError(400, "确认操作无效");
      const submission = this.store.getSubmission(project, runId) as PreparedRun | undefined;
      if (!submission) throw new HttpError(409, "此记录缺少可恢复的执行快照");
      const workflow = structuredClone(submission.executionWorkflow);
      const position = workflow.steps.findIndex(step => step.id === run.pendingReview!.stepId);
      const definition = workflow.steps[position];
      const result = run.steps.find(step => step.stepId === definition?.id);
      // A "batch_items" checkpoint suspends the for_each step mid-batch, so its record is still
      // running: require the settled prefix it promises instead of a finished step. A failed item in
      // that prefix still counts as processed — the operator must be able to approve the visible
      // result or redo the segment instead of being locked out of the run.
      const checkpointAfterItems = run.pendingReview.scope === "batch_items"
        && typeof run.pendingReview.afterItems === "number" && Number.isSafeInteger(run.pendingReview.afterItems) && run.pendingReview.afterItems >= 1
        ? run.pendingReview.afterItems
        : undefined;
      const settledPrefix = checkpointAfterItems === undefined ? false
        : (result?.items ?? []).filter(item => Number.isSafeInteger(item.index) && item.index >= 0 && item.index < checkpointAfterItems && item.status !== "running").length >= checkpointAfterItems;
      const stepResultAvailable = checkpointAfterItems !== undefined
        ? result?.status === "running" && settledPrefix
        : Boolean(result && ["completed", "completed_with_errors"].includes(result.status));
      if (!definition || !result || !stepResultAvailable) throw new HttpError(409, "待确认步骤结果不可用");
      const originalOutputs = structuredClone(result.outputs ?? {});
      if (body.feedback !== undefined) throw new HttpError(400, "退回重做不接受反馈参数", "INVALID_FEEDBACK");
      const edited = body.outputs === undefined ? undefined : asRecord(body.outputs);
      if (body.outputs !== undefined && (!edited || body.action !== "approve" || definition.execution?.mode === "for_each")) throw new HttpError(400, "只能在确认单次步骤时修改输出；逐项步骤请退回重做");
      if (edited) {
        for (const field of Object.keys(edited)) if (!definition.outputs?.some(output => output.key === field)) throw new HttpError(400, "未知步骤输出：" + field);
        const contract = { inputs: (definition.outputs ?? []).filter(output => Object.hasOwn(edited, output.key)).map(output => ({ key: output.key, type: output.type, required: true })), steps: [], outputs: [] };
        let values = edited as Record<string, import("../domain/types.js").JsonValue>;
        if (this.options.resolveAssets) values = await this.options.resolveAssets(project, contract, values);
        validateWorkflowInputs(contract, values);
        for (const field of contract.inputs) if (mediaKindFromWorkflowType(field.type)) {
          const archived = [];
          for (const [index, value] of normalizeMediaList(values[field.key]).entries()) {
            const record = asRecord(value); const source = typeof value === "string" ? value : typeof record?.path === "string" ? record.path : undefined;
            if (!source || /^(?:https?:|data:|\/api\/)/i.test(source)) { archived.push(value); continue; }
            if (!(await stat(source).catch(() => undefined))?.isFile()) throw new HttpError(400, "无法读取修改后的媒体文件");
            const destination = path.join(submission.artifacts.directory, "outputs", "media", "review-" + run.pendingReview.id + "-" + field.key.replace(/[^a-z0-9_-]/gi, "_") + "-" + index + path.extname(source).replace(/[^.a-z0-9]/gi, ""));
            await mkdir(path.dirname(destination), { recursive: true }); await copyFile(source, destination); archived.push(destination);
          }
          values[field.key] = archived;
        }
        result.outputs = { ...result.outputs, ...values };
      }
      if (body.stepChanges !== undefined) {
        const changes = asRecord(body.stepChanges);
        if (body.action !== "redo" || !changes || Object.keys(changes).some(field => !["promptTemplate", "capabilityConfig", "inputs"].includes(field))) throw new HttpError(400, "退回重做参数无效");
        workflow.steps[position] = this.options.executors.prepareStep({ ...definition, ...changes });
        validateWorkflowShape(workflow as unknown as Record<string, unknown>);
      }
      if (body.action === "approve") result.review = { status: "approved", id: run.pendingReview.id, decidedAt: new Date().toISOString() };
      const history: NonNullable<RunRecord["reviewHistory"]> = [...(run.reviewHistory ?? []), { reviewId: run.pendingReview.id, stepId: definition.id, action: body.action, at: new Date().toISOString(), ...(actorId ? { actorId } : {}), originalOutputs, ...(edited ? { editedOutputs: structuredClone(result.outputs) } : {}) }];
      const steps = body.action === "redo" ? run.steps.filter(step => workflow.steps.findIndex(item => item.id === step.stepId) < position) : run.steps;
      const source: RunRecord = { ...run, steps, workflow, pendingReview: undefined, reviewHistory: history };
      const prepared: PreparedRun = { ...submission, executionWorkflow: workflow, resumeSource: source, rerun: undefined };
      if (!this.accepting) throw new HttpError(503, "服务正在关闭，本次确认未提交");
      authorize?.();
      const next: RunRecord = { ...source, status: "queued", outputs: [], error: undefined, finishedAt: undefined, durationMs: undefined };
      await this.persist(project, next, [{ type: "review." + body.action, stepId: definition.id, payload: { reviewId: run.pendingReview.id, edited: Boolean(edited), ...(actorId ? { actorId } : {}) } }, { type: "run.queued" }], prepared);
      this.queue.push(prepared); setImmediate(() => this.pump()); return next;
    } finally { this.preparing.delete(runKey); }
  }

  async previewRerun(projectDirectory: string, runId: string, changes: unknown) {
    const source = await this.getRun(projectDirectory, runId);
    if (!source) throw new HttpError(404, "没有找到局部重做来源运行记录");
    const planned = planRerun(source, changes, this.options.executors.definitions());
    validateWorkflowShape(planned.workflow as unknown as Record<string, unknown>);
    planned.workflow = normalizeRunWorkflow(planned.workflow);
    validateCarryReferences(planned.workflow);
    validateStartConditionReferences(planned.workflow);
    validateWorkflowInputs(planned.workflow, planned.inputValues);
    for (const step of planned.workflow.steps) this.options.executors.prepareStep(step);
    for (const item of planned.itemStepOverrides) {
      validateWorkflowShape({ ...planned.workflow, steps: [item.step] });
      this.options.executors.prepareStep(item.step);
    }
    return planned.plan;
  }

  /** 本运行及其授权祖先运行：局部重做/续跑会复用祖先运行的归档媒体引用，
   *  这些引用的字节仍留在祖先归档里，因此本地导出必须能定位它们。
   *  链在提交时已按来源运行做过权限校验，这里只做有界的确定性遍历。 */
  private lineageRunIds(projectDirectory: string, runId: string): string[] {
    const allowed = [runId, ...(() => { const run = this.store.getRun(projectDirectory, runId); const source = run?.resumedFromRunId ?? run?.rerunFromRunId; return source ? [source] : []; })()];
    const seen = new Set(allowed);
    let ancestor = this.store.getRun(projectDirectory, runId)?.resumedFromRunId ?? this.store.getRun(projectDirectory, runId)?.rerunFromRunId;
    for (let depth = 0; ancestor && depth < 50; depth++) {
      if (!isRunId(ancestor) || seen.has(ancestor)) break;
      seen.add(ancestor); allowed.push(ancestor);
      const source = this.store.getRun(projectDirectory, ancestor);
      ancestor = source?.resumedFromRunId ?? source?.rerunFromRunId;
    }
    return allowed;
  }

  async getRun(projectDirectory: string, runId: string, allowPreparing = false): Promise<RunRecord | undefined> {
    this.ensureOpen();
    const saved = this.store.getRun(projectDirectory, runId);
    if (saved) return saved;
    if (!allowPreparing && this.preparing.has(key(projectDirectory, runId))) return undefined;
    const legacy = await readRunRecord(projectDirectory, runId);
    this.ensureOpen();
    const current = this.store.getRun(projectDirectory, runId);
    if (current) return current;
    if (!allowPreparing && this.preparing.has(key(projectDirectory, runId))) return undefined;
    if (!legacy) return undefined;
    const status = isActiveRunStatus(legacy.status) ? "stale" : legacy.status;
    const record = { ...legacy, status, createdAt: legacy.startedAt, workflow: legacy.workflow ?? { sceneId: legacy.sceneId, name: legacy.workflowName, inputs: [], steps: [], outputs: [] }, ...(status === "stale" ? { error: "旧版服务留下了未结束任务，请从断点继续" } : {}) } as unknown as RunRecord;
    this.store.importRun(projectDirectory, record);
    return this.store.getRun(projectDirectory, runId);
  }

  async importLegacyProject(projectDirectory: string) {
    this.ensureOpen();
    if (!projectDirectory || this.store.hasImported(projectDirectory)) return;
    const current = this.importing.get(projectDirectory);
    if (current) return current;
    const operation = (async () => {
      let entries;
      try { entries = await readdir(path.join(projectDirectory, ".zane", "runs"), { withFileTypes: true }); }
      catch (error) { if ((error as NodeJS.ErrnoException).code === "ENOENT") { if (!this.closed) this.store.markImported(projectDirectory); return; } throw error; }
      if (this.closed) return;
      const ids = entries.filter((entry) => entry.isDirectory() && isRunId(entry.name)).map((entry) => entry.name);
      for (let index = 0; index < ids.length; index += 8) {
        if (this.closed) return;
        await Promise.all(ids.slice(index, index + 8).map(async (id) => {
          if (this.preparing.has(key(projectDirectory, id)) || this.store.getRun(projectDirectory, id)) return;
          try { await this.getRun(projectDirectory, id); }
          catch (error) { log("warn", "run.legacy_import_failed", { runId: id, error: error instanceof Error ? error.message : String(error) }); }
        }));
      }
      if (this.closed) return;
      this.store.markImported(projectDirectory);
      log("info", "run.legacy_indexed", { projectDirectory, discovered: ids.length });
    })();
    this.importing.set(projectDirectory, operation);
    try { await operation; } finally { this.importing.delete(projectDirectory); }
  }

  async listRuns(projectDirectory: string, query: RunListQuery = {}) {
    await this.importLegacyProject(projectDirectory);
    this.ensureOpen();
    return this.store.listRuns(projectDirectory, query);
  }
  /** 管理端列表使用摘要投影：不解析完整运行快照。 */
  async listRunSummaries(projectDirectory: string, query: RunListQuery = {}) {
    await this.importLegacyProject(projectDirectory);
    this.ensureOpen();
    return this.store.listRunSummaries(projectDirectory, query);
  }

  async cancel(projectDirectory: string, runId: string) {
    await this.getRun(projectDirectory, runId);
    this.ensureOpen();
    if (this.pendingCredit.has(key(projectDirectory, runId))) throw new CreditFinalizationError();
    // getRun may yield while a queued job is claimed; transition the latest state, not the old snapshot.
    const run = this.store.getRun(projectDirectory, runId);
    if (!run) throw new HttpError(404, "没有找到这条运行记录");
    if (this.preparing.has(key(projectDirectory, runId))) throw new HttpError(409, "正在提交此运行的修改，请稍后再取消");
    if (run.status === "waiting") { await this.persist(projectDirectory, { ...run, status: "cancelled", pendingReview: undefined, finishedAt: new Date().toISOString(), cancellationReason: "用户取消待确认运行" }, [{ type: "run.cancelled" }]); return { runId, status: "cancelled" as const }; }
    if (!isActiveRunStatus(run.status)) throw new HttpError(409, "这条运行记录已结束，或当前服务无法停止它");
    if (run.status === "cancelling") return { runId, status: run.status };
    const reason = "用户主动点击了取消运行";
    if (run.status === "queued") {
      const index = this.queue.findIndex((item) => item.runId === runId && item.settings.projectDirectory === projectDirectory);
      if (index >= 0) this.queue.splice(index, 1);
      await this.persist(projectDirectory, { ...run, status: "cancelled", finishedAt: new Date().toISOString(), cancellationReason: reason, error: reason }, [{ type: "run.cancelled" }]);
      return { runId, status: "cancelled" as const };
    }
    const active = this.active.get(key(projectDirectory, runId));
    if (!active) throw new HttpError(409, "当前服务未持有此任务，请重新读取运行状态");
    const saving = this.persist(projectDirectory, { ...run, status: "cancelling", cancellationReason: reason }, [{ type: "run.cancelling" }]);
    // Abort immediately after the synchronous transaction, before waiting for the disk mirror.
    active.controller.abort(reason);
    await saving;
    return { runId, status: "cancelling" as const };
  }

  subscribe(projectDirectory: string, runId: string, listener: (run: RunRecord, event: RunEvent) => void) {
    const eventKey = key(projectDirectory, runId);
    this.events.on(eventKey, listener);
    return () => { this.events.off(eventKey, listener); };
  }
  onShutdown(listener: () => void) { this.events.on("shutdown", listener); return () => { this.events.off("shutdown", listener); }; }

  async wait(projectDirectory: string, runId: string, signal?: AbortSignal): Promise<RunRecord> {
    if (signal?.aborted) throw signal.reason;
    const run = await this.getRun(projectDirectory, runId);
    if (!run) throw new HttpError(404, "没有找到这条运行记录");
    const runKey = key(projectDirectory, runId);
    if (this.pendingCredit.has(runKey)) throw new CreditFinalizationError();
    if (!isActiveRunStatus(run.status)) { await this.mirrors.get(key(projectDirectory, runId)); return run; }
    if (!this.accepting) throw new HttpError(503, "服务正在关闭；后台任务状态已保存");
    return new Promise((resolve, reject) => {
      let settled = false;
      const cleanup = () => { unsubscribe(); unsubscribeShutdown(); this.creditFailures.off(runKey, creditFailed); signal?.removeEventListener("abort", abort); };
      const finish = (record: RunRecord) => { if (settled) return; settled = true; cleanup(); resolve(record); };
      const fail = (reason: unknown) => { if (settled) return; settled = true; cleanup(); reject(reason); };
      const unsubscribe = this.subscribe(projectDirectory, runId, (record) => { if (!isActiveRunStatus(record.status)) finish(record); });
      const unsubscribeShutdown = this.onShutdown(() => fail(new HttpError(503, "服务正在关闭；请重新连接读取运行结果")));
      const creditFailed = () => fail(new CreditFinalizationError());
      if (run.credit?.plan) this.creditFailures.once(runKey, creditFailed);
      const abort = () => fail(signal?.reason);
      signal?.addEventListener("abort", abort, { once: true });
      const latest = this.store.getRun(projectDirectory, runId);
      if (latest && !isActiveRunStatus(latest.status)) void Promise.resolve(this.mirrors.get(key(projectDirectory, runId))).then(() => finish(latest), fail);
      if (signal?.aborted) abort();
    });
  }

  private pump() {
    if (!this.started || !this.accepting || this.closed) return;
    while (this.queue.length) {
      const prepared = this.queue.shift()!;
      const project = prepared.settings.projectDirectory;
      if (this.pendingCredit.has(key(project, prepared.runId))) continue;
      if (this.store.getRun(project, prepared.runId)?.status !== "queued") continue;
      const controller = new AbortController();
      const job: ActiveJob = { prepared, controller, done: Promise.resolve(), shutdown: false };
      this.active.set(key(project, prepared.runId), job);
      job.done = this.execute(job).finally(() => { this.active.delete(key(project, prepared.runId)); this.pump(); });
    }
  }

  private async execute(job: ActiveJob) {
    const { prepared, controller } = job;
    const project = prepared.settings.projectDirectory;
    let record = this.store.getRun(project, prepared.runId)!;
    try {
      await this.persist(project, { ...record, status: "running", startedAt: new Date().toISOString() }, [{ type: "run.started" }]);
      const result = await (this.options.execute ?? executeWorkflow)({ ...prepared, localExportRoot: this.options.getLocalExportRoot?.(), localExportRunIds: this.lineageRunIds(project, prepared.runId) }, {
        controller,
        executeStep: (context, onPermitAcquired) => measureStepAttempt({
          step: context.step, itemIndex: context.itemIndex, attempt: context.attempt, onPermitAcquired,
          schedule: (pool, task) => this.stepScheduler.run(pool, task, context.signal),
          execute: () => this.options.executors.execute(context),
          record: timing => { (job.stepTimings ??= []).push(timing); },
        }).catch((error: unknown) => {
          // Shutdown stops admitting steps: the waiting run leaves the pool and is marked stale
          // (resumable) instead of starting new external work during the grace window.
          if (error instanceof StepSchedulerShutdownError && !controller.signal.aborted) {
            job.shutdown = true;
            controller.abort("服务正在关闭");
          }
          throw error;
        }),
        checkpoint: async (patch) => {
          if (this.closed || this.active.get(key(project, prepared.runId)) !== job) return;
          const previous = this.store.getRun(project, prepared.runId);
          // Fence progress after completion/review, including callbacks from an older execution.
          if (!previous || !["running", "cancelling"].includes(previous.status)) return;
          const next = { ...previous, ...patch, status: previous.status === "cancelling" ? "cancelling" as const : "running" as const };
          const changed: Array<{ type: string; stepId?: string; payload?: Record<string, unknown> }> = [];
          const changedSteps = new Set<string>();
          const previousSteps = new Map(previous.steps.map((step) => [step.stepId, step]));
          for (const step of next.steps) {
            const old = previousSteps.get(step.stepId);
            const touch = () => changedSteps.add(step.stepId);
            if (old?.status !== step.status) {
              changed.push({ type: `step.${step.status === "running" ? "started" : step.status}`, stepId: step.stepId });
              touch();
              // 步骤生命周期同时写进进程内日志：管理员按 runId 过滤时能直接看到每一步的开始、
              // 结束与耗时，而不是只有 run.queued / run.completed 两条。纯观察面，不参与状态机。
              log(step.status === "failed" ? "error" : step.status === "completed_with_errors" ? "warn" : "info", `step.${step.status === "running" ? "started" : step.status}`, {
                runId: prepared.runId, stepId: step.stepId, stepName: step.name,
                ...(step.capabilityId ? { capabilityId: step.capabilityId } : {}),
                ...(step.message ? { message: step.message } : {}),
                ...(step.durationMs !== undefined ? { durationMs: step.durationMs } : {}),
                ...(step.warnings?.length ? { warningCount: step.warnings.length } : {}),
              });
            } else if (old?.agentPrompt !== step.agentPrompt || old?.agentResponse !== step.agentResponse || (old?.warnings?.length ?? 0) !== (step.warnings?.length ?? 0)) touch();
            if (step.items?.length || old?.items?.length) {
              const previousItems = old?.items?.length ? new Map(old.items.map((item) => [item.index, item])) : undefined;
              for (const item of step.items ?? []) {
                const oldItem = previousItems?.get(item.index);
                if (oldItem?.status !== item.status) {
                  changed.push({ type: `step.item.${item.status === "running" ? "started" : item.status}`, stepId: step.stepId, payload: { index: item.index } });
                  touch();
                  log(item.status === "failed" ? "error" : "info", `step.item.${item.status === "running" ? "started" : item.status}`, {
                    runId: prepared.runId, stepId: step.stepId, stepName: step.name, itemIndex: item.index,
                    ...(item.error ? { error: item.error } : {}),
                    ...(item.durationMs !== undefined ? { durationMs: item.durationMs } : {}),
                  });
                } else if (oldItem?.agentPrompt !== item.agentPrompt || oldItem?.agentResponse !== item.agentResponse || (oldItem?.warnings?.length ?? 0) !== (item.warnings?.length ?? 0)) touch();
              }
            }
          }
          await this.persist(project, next, changed.length ? changed : [{ type: "run.checkpoint" }], undefined, changedSteps.size ? changedSteps : undefined);
        },
      });
      if (this.closed) return;
      record = this.store.getRun(project, prepared.runId)!;
      // A cancellation committed while the executor was finalizing wins over its late result.
      const interrupted = job.shutdown || controller.signal.aborted;
      const status = job.shutdown ? "stale" as const : controller.signal.aborted ? "cancelled" as const : result.status;
      const finishedAt = result.finishedAt ?? new Date().toISOString();
      const reason = record.cancellationReason ?? String(controller.signal.reason ?? "运行已取消");
      await this.persist(project, { ...record, ...result, status, ...(interrupted ? {
        pendingReview: undefined, finishedAt, durationMs: result.durationMs ?? Math.max(0, Date.parse(finishedAt) - Date.parse(record.startedAt)),
        error: job.shutdown ? "服务关闭时中断，请从断点继续" : reason,
        ...(!job.shutdown ? { cancellationReason: reason } : {}),
      } : {}) }, [{ type: `run.${status}` }]);
      log("info", `run.${status}`, { runId: prepared.runId, ...(record.packageRunId ? { packageRunId: record.packageRunId } : {}), durationMs: result.durationMs });
      // waiting（等待人工审核）不是终态样本，不计入时长统计。
      if (status !== "waiting") this.metricsTracker?.record({ at: finishedAt, status: status as "completed" | "failed" | "cancelled" | "stale", durationMs: result.durationMs, sceneId: record.sceneId });
    } catch (error) {
      if (this.closed) return;
      // A billing/storage error is not a failed execution. Keep its intended result
      // for recovery instead of replacing a successful paid step with a refund.
      if (error instanceof CreditFinalizationError) return;
      const current = this.store.getRun(project, prepared.runId)!;
      const status = job.shutdown ? "stale" as const : controller.signal.aborted ? "cancelled" as const : "failed" as const;
      const message = error instanceof Error ? error.message : String(error);
      try { await this.persist(project, { ...current, status, finishedAt: new Date().toISOString(), error: message }, [{ type: `run.${status}`, payload: { error: message } }]); }
      catch (failure) { log("error", "run.persistence_failed", { runId: prepared.runId, error: String(failure) }); }
      log("error", "run.execution_failed", { runId: prepared.runId, error: message });
    }
  }

  private finalizePaidRun(project: string, run: RunRecord, changes: RunChanges) {
    const runKey = key(project, run.runId);
    this.pendingCredit.add(runKey);
    let attempted: PaidFinalizationReceipt | undefined;
    try {
      // The first durable intent wins. It is not a public terminal state: no
      // terminal event, notification or refund is visible until the second commit.
      const original = this.unstagedCredit.get(runKey) ?? structuredClone({ id: run.runId, revision: 0, project, run, changes });
      this.unstagedCredit.set(runKey, original);
      const stage = () => this.store.getDocument<CreditFinalization>(project, finalizationCollection, run.runId)
        ?? this.store.putDocument(project, finalizationCollection, original, 0);
      let intent: CreditFinalization;
      try { intent = stage(); } catch { intent = stage(); } // One DB-only retry, also handles lost write acknowledgement.
      this.unstagedCredit.delete(runKey);
      const result = this.store.transaction(() => {
        const final = intent.run;
        if (!final.ownerUserId || !final.credit || this.store.reservedForRef(final.ownerUserId, final.runId) !== final.credit.plan.total) {
          throw new Error("运行预扣与固化的积分计划不符，请核对账本");
        }
        let settlementEntryId: string | undefined;
        const settlement = this.creditHooks().settle(final, id => { settlementEntryId = id; });
        if (!settlement) throw new Error("未写入运行结算");
        const snapshot = structuredClone({ ...final, credit: { ...final.credit, settlement } });
        const events = this.store.saveRun(project, snapshot, intent.changes);
        if (!this.store.deleteDocument(project, finalizationCollection, final.runId)) throw new Error("待结算记录已变化");
        const receipt = { snapshot, events };
        if (settlementEntryId && intent.project === project && intent.id === run.runId && final.runId === run.runId && final.ownerUserId === run.ownerUserId &&
            final.artifacts.runtime === run.artifacts.runtime && final.artifacts.output === run.artifacts.output) attempted = { ...receipt, settlementEntryId };
        return receipt;
      });
      this.pendingCredit.delete(runKey);
      return result;
    } catch (error) {
      // A failed return is not proof of rollback. Never run the transaction or settlement a second time.
      if (attempted && this.store.committedPaidReceipt(project, attempted)) {
        this.pendingCredit.delete(runKey);
        return { snapshot: attempted.snapshot, events: attempted.events }; // The entry ID is private to this call.
      }
      log("error", "run.credit_finalization_pending", { runId: run.runId, error: String(error) });
      this.creditFailures.emit(runKey);
      throw new CreditFinalizationError();
    }
  }

  private persist(projectDirectory: string, run: RunRecord, changes: RunChanges, submission?: PreparedRun, changedStepIds?: ReadonlySet<string>) {
    const runKey = key(projectDirectory, run.runId);
    // Piggyback compact completed-attempt measurements on an existing checkpoint. This adds no
    // events/sequences/SSE frames or extra DB writes, and never copies telemetry from source runs.
    const pending = this.active.get(runKey)?.stepTimings;
    const n = changes.length ? pending?.length ?? 0 : 0;
    if (pending && n) {
      const [first, ...rest] = changes;
      changes = [{ ...first!, payload: { ...first!.payload, stepAttemptTimings: pending.slice(0, n) } }, ...rest];
    }
    let snapshot: RunRecord, events: RunEvent[];
    if (run.credit?.plan && !run.credit.settlement && !isActiveRunStatus(run.status) && run.status !== "waiting") {
      ({ snapshot, events } = this.finalizePaidRun(projectDirectory, run, changes));
    } else {
      if (this.pendingCredit.has(runKey)) throw new CreditFinalizationError();
      snapshot = structuredClone(run);
      events = submission
        ? this.store.saveRunSubmission(projectDirectory, snapshot, submission, changes)
        : this.store.saveRun(projectDirectory, snapshot, changes, changedStepIds ? { changedStepIds } : undefined);
    }
    // Only discard the buffer after SQLite (including the paid-run finalization intent) succeeds.
    if (pending && n) pending.splice(0, n);
    // SQLite commits immediately. Runtime mirrors are serialized per run; intermediate
    // checkpoints coalesce so a long for_each persists the newest state instead of every delta.
    // Terminal states are never coalesced, so wait()/SSE completion still sees the final mirror.
    const queued = this.mirrorPending.get(runKey);
    if (queued && isActiveRunStatus(snapshot.status)) {
      queued.run = snapshot;
      queued.events.push(...events);
      return queued.done;
    }
    let resolve!: () => void;
    const done = new Promise<void>((settled) => { resolve = settled; });
    const batch = { run: snapshot, events, resolve, done };
    this.mirrorPending.set(runKey, batch);
    const previous = this.mirrors.get(runKey) ?? Promise.resolve();
    const operation = previous.then(async () => {
      const current = this.mirrorPending.get(runKey);
      if (current !== batch) return;
      this.mirrorPending.delete(runKey);
      try {
        await writeJsonFile(batch.run.artifacts.runtime, { format: "zane-studio.runtime/v1", ...batch.run }, 0);
        if (!isActiveRunStatus(batch.run.status)) await writeJsonFile(batch.run.artifacts.output, { format: "zane-studio.output/v1", ...batch.run });
      } catch (error) { log("warn", "run.archive_snapshot_failed", { runId: batch.run.runId, error: String(error) }); }
      this.publish(projectDirectory, batch.run, batch.events);
      batch.resolve();
    });
    this.mirrors.set(runKey, operation);
    void operation.finally(() => { if (this.mirrors.get(runKey) === operation && !this.mirrorPending.has(runKey)) this.mirrors.delete(runKey); }).catch(() => undefined);
    return done;
  }
  private publish(project: string, run: RunRecord, events: RunEvent[]) {
    // 通知旁路先于订阅者：它只做内存入队，且自身异常绝不影响运行或 SSE 订阅者。
    if (this.options.observeEvents && events.length) {
      try { this.options.observeEvents(run, events); }
      catch (error) { log("warn", "run.event_observer_failed", { runId: run.runId, error: String(error) }); }
    }
    for (const event of events) for (const listener of this.events.listeners(key(project, run.runId))) {
      try { listener(structuredClone(run), event); }
      catch (error) { log("warn", "run.listener_failed", { runId: run.runId, error: String(error) }); }
    }
  }

  async shutdown(timeoutMs = 15000) {
    this.accepting = false;
    this.stepScheduler.close();
    this.events.emit("shutdown");
    const wait = async (ms: number) => {
      const until = Date.now() + ms;
      while ((this.active.size || this.preparing.size || this.importing.size) && Date.now() < until) await new Promise((resolve) => setTimeout(resolve, 25));
    };
    await wait(timeoutMs);
    for (const job of this.active.values()) {
      if (!isActiveRunStatus(this.store.getRun(job.prepared.settings.projectDirectory, job.prepared.runId)!.status)) continue;
      if (!job.controller.signal.aborted) {
        job.shutdown = true;
        job.controller.abort("服务正在关闭");
      }
    }
    await wait(5000);
    // Fence late executors/imports/preparations before closing the database.
    this.closed = true;
    for (const job of this.active.values()) {
      const project = job.prepared.settings.projectDirectory;
      const run = this.store.getRun(project, job.prepared.runId)!;
      if (!isActiveRunStatus(run.status)) continue;
      const status = job.shutdown ? "stale" as const : "cancelled" as const;
      await this.persist(project, { ...run, status, finishedAt: new Date().toISOString(), error: "服务关闭等待超时，请从断点继续" }, [{ type: `run.${status}` }]);
    }
    // If the first durable intent could not be written, give the exact in-memory
    // outcome one last chance on graceful shutdown. Never invoke the executor here.
    for (const intent of [...this.unstagedCredit.values()]) {
      try { await this.persist(intent.project, intent.run, intent.changes); }
      catch (error) { log("error", "run.credit_shutdown_pending", { runId: intent.id, error: String(error) }); }
    }
    await Promise.allSettled(this.mirrors.values());
    this.events.removeAllListeners();
  }
}
