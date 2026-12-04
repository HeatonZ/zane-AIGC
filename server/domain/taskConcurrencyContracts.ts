import * as z from "zod/v4";

export const minimumTaskConcurrency = 1;
export const maximumTaskConcurrency = 32;
export const taskConcurrencyLimit = z.int().min(minimumTaskConcurrency).max(maximumTaskConcurrency);
export const taskConcurrencyQuery = z.object({}).strict();
export const updateTaskConcurrency = z.object({
  revision: z.int().nonnegative().describe("读取配置的当前 revision，未保存时为 0；409 或响应丢失后先重新读取，不自动重放"),
  maxActiveRuns: taskConcurrencyLimit.describe("含 ComfyUI 或 Tela GPU 生成步骤的流程运行上限（1–32）：执行工作流只要有一个 GPU 生成步骤，该运行就计入此池；不控制 for_each 或 ComfyUI 的内部并发"),
  generalMaxActiveRuns: taskConcurrencyLimit.optional().describe("不含 ComfyUI 或 Tela GPU 生成步骤的流程运行上限（1–32）；省略=保持当前值。与 maxActiveRuns 同一次 revision 保存"),
}).strict();
export const taskConcurrencySettingsSchema = z.object({
  format: z.literal("zane-studio.task-concurrency/v1"),
  id: z.literal("task-concurrency"),
  revision: z.int().nonnegative(),
  maxActiveRuns: taskConcurrencyLimit,
  defaultMaxActiveRuns: taskConcurrencyLimit,
  generalMaxActiveRuns: taskConcurrencyLimit,
  defaultGeneralMaxActiveRuns: taskConcurrencyLimit,
  source: z.enum(["environment", "saved"]),
  scope: z.literal("system"),
  applyPolicy: z.literal("immediate_without_interrupting_active_runs"),
  worker: z.object({
    /** 两池合计，兼容既有面板与监控。 */
    active: z.int().nonnegative(), queued: z.int().nonnegative(), preparing: z.int().nonnegative(),
    comfyuiActive: z.int().nonnegative().describe("GPU 池执行中运行数，包含 ComfyUI 与 Tela"), comfyuiQueued: z.int().nonnegative().describe("GPU 池排队运行数，包含 ComfyUI 与 Tela"),
    generalActive: z.int().nonnegative(), generalQueued: z.int().nonnegative(),
  }).strict(),
  nextAction: z.literal("update_with_revision"),
}).strict();
export type TaskConcurrencySettings = z.infer<typeof taskConcurrencySettingsSchema>;
/** 调度器读取的两池运行级上限；maxActiveRuns 约束含 ComfyUI 或 Tela GPU 步骤的运行。 */
export type TaskConcurrencyLimits = { maxActiveRuns: number; generalMaxActiveRuns: number };
