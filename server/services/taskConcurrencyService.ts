import { updateTaskConcurrency, taskConcurrencyLimit, type TaskConcurrencyLimits, type TaskConcurrencySettings } from "../domain/taskConcurrencyContracts.js";
import { HttpError } from "../errors.js";
import type { SqliteStore } from "../storage/sqliteStore.js";

const SYSTEM = "@zane-system";
const COLLECTION = "settings";
const ID = "task-concurrency";
/** generalMaxActiveRuns 是后加字段：旧文档没有它时回落到环境默认值，不迁移、不改写历史行。 */
interface SavedConcurrency { id: string; revision: number; maxActiveRuns: number; generalMaxActiveRuns?: number }

/** The scheduler, HTTP, MCP and UI all use this one SQLite-backed system setting. */
export class TaskConcurrencyService {
  constructor(
    private readonly store: SqliteStore,
    private readonly defaultLimit: number,
    private readonly defaultGeneralLimit: number,
    private readonly worker: () => TaskConcurrencySettings["worker"],
    private readonly onChanged: () => void,
  ) { taskConcurrencyLimit.parse(defaultLimit); taskConcurrencyLimit.parse(defaultGeneralLimit); }

  private saved() { return this.store.getDocument<SavedConcurrency>(SYSTEM, COLLECTION, ID); }
  /** 调度器读取的两池上限：maxActiveRuns 约束含 ComfyUI 或 Tela GPU 步骤的运行。 */
  getLimits(): TaskConcurrencyLimits {
    const saved = this.saved();
    return {
      maxActiveRuns: saved?.maxActiveRuns ?? this.defaultLimit,
      generalMaxActiveRuns: saved?.generalMaxActiveRuns ?? this.defaultGeneralLimit,
    };
  }
  /** 兼容调用方：语义等同 ComfyUI 池上限，不再代表全系统流程并发。 */
  getLimit() { return this.getLimits().maxActiveRuns; }
  read(): TaskConcurrencySettings {
    const saved = this.saved();
    const limits = this.getLimits();
    const { active, queued, preparing, comfyuiActive, comfyuiQueued, generalActive, generalQueued } = this.worker();
    return {
      format: "zane-studio.task-concurrency/v1", id: ID, revision: saved?.revision ?? 0,
      maxActiveRuns: limits.maxActiveRuns, defaultMaxActiveRuns: this.defaultLimit,
      generalMaxActiveRuns: limits.generalMaxActiveRuns, defaultGeneralMaxActiveRuns: this.defaultGeneralLimit,
      source: saved ? "saved" : "environment", scope: "system",
      applyPolicy: "immediate_without_interrupting_active_runs",
      worker: { active, queued, preparing, comfyuiActive, comfyuiQueued, generalActive, generalQueued },
      nextAction: "update_with_revision",
    };
  }
  update(input: unknown, authorize: () => void): TaskConcurrencySettings {
    const parsed = updateTaskConcurrency.safeParse(input);
    if (!parsed.success) throw new HttpError(400, "任务并发必须是 1–32 的整数，且需要当前 revision；不接受未知字段", "INVALID_TASK_CONCURRENCY_REQUEST");
    const { revision, maxActiveRuns } = parsed.data;
    // 省略 generalMaxActiveRuns 时保持当前生效值（含环境默认值），不会被一次无关的 maxActiveRuns 写入重置。
    const generalMaxActiveRuns = parsed.data.generalMaxActiveRuns ?? this.getLimits().generalMaxActiveRuns;
    try {
      this.store.putDocumentChecked(SYSTEM, COLLECTION, { id: ID, revision, maxActiveRuns, generalMaxActiveRuns }, revision, authorize);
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
