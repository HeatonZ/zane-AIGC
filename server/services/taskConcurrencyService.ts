import { updateTaskConcurrency, taskConcurrencyLimit, type StepConcurrencyLimits, type TaskConcurrencySettings } from "../domain/taskConcurrencyContracts.js";
import { HttpError } from "../errors.js";
import type { SqliteStore } from "../storage/sqliteStore.js";

const SYSTEM = "@zane-system";
const COLLECTION = "settings";
const ID = "task-concurrency";
/** v1 文档只有 maxActiveRuns/generalMaxActiveRuns；v2 增写 canonical 步骤字段，读取时 canonical 优先、旧字段回退。 */
interface SavedConcurrency {
  id: string;
  revision: number;
  maxActiveGpuSteps?: number;
  maxActiveGeneralSteps?: number;
  maxActiveRuns?: number;
  generalMaxActiveRuns?: number;
}

/** The scheduler, HTTP, MCP and UI all use this one SQLite-backed system setting. */
export class TaskConcurrencyService {
  constructor(
    private readonly store: SqliteStore,
    private readonly defaultGpuLimit: number,
    private readonly defaultGeneralLimit: number,
    private readonly worker: () => TaskConcurrencySettings["worker"],
    private readonly onChanged: () => void,
  ) { taskConcurrencyLimit.parse(defaultGpuLimit); taskConcurrencyLimit.parse(defaultGeneralLimit); }

  private saved() { return this.store.getDocument<SavedConcurrency>(SYSTEM, COLLECTION, ID); }
  /** 调度器读取的两池步骤上限；旧保存值按原数值迁移，不重新解释数量。 */
  getLimits(): StepConcurrencyLimits {
    const saved = this.saved();
    return {
      maxActiveGpuSteps: saved?.maxActiveGpuSteps ?? saved?.maxActiveRuns ?? this.defaultGpuLimit,
      maxActiveGeneralSteps: saved?.maxActiveGeneralSteps ?? saved?.generalMaxActiveRuns ?? this.defaultGeneralLimit,
    };
  }
  /** 兼容调用方：语义等同 GPU 步骤池上限，不再代表全系统流程并发。 */
  getLimit() { return this.getLimits().maxActiveGpuSteps; }
  read(): TaskConcurrencySettings {
    const saved = this.saved();
    const limits = this.getLimits();
    const { activeRuns, queuedRuns, preparingRuns, gpuActiveSteps, gpuQueuedSteps, generalActiveSteps, generalQueuedSteps, active, queued, preparing, comfyuiActive, comfyuiQueued, generalActive, generalQueued } = this.worker();
    return {
      format: "zane-studio.task-concurrency/v2", id: ID, revision: saved?.revision ?? 0,
      maxActiveGpuSteps: limits.maxActiveGpuSteps, defaultMaxActiveGpuSteps: this.defaultGpuLimit,
      maxActiveGeneralSteps: limits.maxActiveGeneralSteps, defaultMaxActiveGeneralSteps: this.defaultGeneralLimit,
      maxActiveRuns: limits.maxActiveGpuSteps, generalMaxActiveRuns: limits.maxActiveGeneralSteps,
      source: saved ? "saved" : "environment", scope: "system",
      applyPolicy: "immediate_without_interrupting_active_steps",
      worker: { activeRuns, queuedRuns, preparingRuns, gpuActiveSteps, gpuQueuedSteps, generalActiveSteps, generalQueuedSteps, active, queued, preparing, comfyuiActive, comfyuiQueued, generalActive, generalQueued },
      nextAction: "update_with_revision",
    };
  }
  update(input: unknown, authorize: () => void): TaskConcurrencySettings {
    const parsed = updateTaskConcurrency.safeParse(input);
    if (!parsed.success) throw new HttpError(400, "任务并发必须是 1–32 的整数，需提供 maxActiveGpuSteps / maxActiveGeneralSteps（旧别名 maxActiveRuns / generalMaxActiveRuns 不可与新字段冲突），且需要当前 revision；不接受未知字段", "INVALID_TASK_CONCURRENCY_REQUEST");
    const { revision } = parsed.data;
    const current = this.getLimits();
    // 省略一项时保持当前生效值（含环境默认值），不会被一次无关写入重置。
    const maxActiveGpuSteps = parsed.data.maxActiveGpuSteps ?? parsed.data.maxActiveRuns ?? current.maxActiveGpuSteps;
    const maxActiveGeneralSteps = parsed.data.maxActiveGeneralSteps ?? parsed.data.generalMaxActiveRuns ?? current.maxActiveGeneralSteps;
    try {
      // 同时写入 canonical v2 字段与同步旧字段：旧版本回滚时仍能读到同一数值，revision 语义不变。
      this.store.putDocumentChecked(SYSTEM, COLLECTION, { id: ID, revision, maxActiveGpuSteps, maxActiveGeneralSteps, maxActiveRuns: maxActiveGpuSteps, generalMaxActiveRuns: maxActiveGeneralSteps }, revision, authorize);
    } catch (error) {
      if (error instanceof Error && error.message === "DOCUMENT_CONFLICT") {
        throw new HttpError(409, "任务并发配置已变化，请重新读取并核对后保存；不要重放旧请求", "RESOURCE_REVISION_CONFLICT");
      }
      throw error;
    }
    this.onChanged();
    return this.read();
  }
}