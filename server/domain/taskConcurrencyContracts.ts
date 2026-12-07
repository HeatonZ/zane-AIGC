import * as z from "zod/v4";

export const minimumTaskConcurrency = 1;
export const maximumTaskConcurrency = 32;
export const taskConcurrencyLimit = z.int().min(minimumTaskConcurrency).max(maximumTaskConcurrency);
export const taskConcurrencyQuery = z.object({}).strict();

/** 步骤调度的两个资源池。与历史上按运行分池的 RunPool 分开：任务可以同时推进，只有步骤占用名额。 */
export type StepConcurrencyPool = "gpu" | "general";
/** 调度器读取的步骤级上限：GPU 步骤池与通用步骤池各自独立。 */
export type StepConcurrencyLimits = { maxActiveGpuSteps: number; maxActiveGeneralSteps: number };
/** @deprecated 旧命名；语义已改为步骤上限，新代码使用 StepConcurrencyLimits。 */
export type TaskConcurrencyLimits = StepConcurrencyLimits;

export const updateTaskConcurrency = z.object({
  revision: z.int().nonnegative().describe("读取配置的当前 revision，未保存时为 0；409 或响应丢失后先重新读取，不自动重放"),
  maxActiveGpuSteps: taskConcurrencyLimit.optional().describe("GPU 步骤池同时执行上限（1–32）：ComfyUI、Tela、Qwen3-TTS、视频后处理等 GPU 步骤；任务本身仍可同时推进。省略=保持当前值"),
  maxActiveGeneralSteps: taskConcurrencyLimit.optional().describe("通用步骤池同时执行上限（1–32）：提示词、远程 LLM、HTTP、代码等非 GPU 步骤；省略=保持当前值"),
  maxActiveRuns: taskConcurrencyLimit.optional().describe("已弃用兼容别名，等同 maxActiveGpuSteps；旧客户端可继续写入，但不可与新字段同时给出不同值"),
  generalMaxActiveRuns: taskConcurrencyLimit.optional().describe("已弃用兼容别名，等同 maxActiveGeneralSteps；旧客户端可继续写入，但不可与新字段同时给出不同值"),
}).strict().refine(
  value => value.maxActiveGpuSteps !== undefined || value.maxActiveGeneralSteps !== undefined || value.maxActiveRuns !== undefined || value.generalMaxActiveRuns !== undefined,
  "至少需要一项步骤并发上限",
).refine(
  value => (value.maxActiveGpuSteps === undefined || value.maxActiveRuns === undefined || value.maxActiveGpuSteps === value.maxActiveRuns)
    && (value.maxActiveGeneralSteps === undefined || value.generalMaxActiveRuns === undefined || value.maxActiveGeneralSteps === value.generalMaxActiveRuns),
  "canonical 步骤字段与已弃用别名不可同时给出不同值",
);

export const taskConcurrencySettingsSchema = z.object({
  format: z.literal("zane-studio.task-concurrency/v2"),
  id: z.literal("task-concurrency"),
  revision: z.int().nonnegative(),
  maxActiveGpuSteps: taskConcurrencyLimit.describe("GPU 步骤池同时执行上限：只限制实际 GPU 步骤，不阻止任务同时推进"),
  defaultMaxActiveGpuSteps: taskConcurrencyLimit.describe("环境默认 GPU 步骤上限（未保存配置时生效）"),
  maxActiveGeneralSteps: taskConcurrencyLimit.describe("通用步骤池同时执行上限：提示词、远程 LLM、HTTP、代码等非 GPU 步骤"),
  defaultMaxActiveGeneralSteps: taskConcurrencyLimit.describe("环境默认通用步骤上限（未保存配置时生效）"),
  maxActiveRuns: taskConcurrencyLimit.describe("已弃用兼容别名：等同 maxActiveGpuSteps，现在表示 GPU 步骤数而非运行数"),
  generalMaxActiveRuns: taskConcurrencyLimit.describe("已弃用兼容别名：等同 maxActiveGeneralSteps，现在表示通用步骤数而非运行数"),
  source: z.enum(["environment", "saved"]),
  scope: z.literal("system"),
  applyPolicy: z.literal("immediate_without_interrupting_active_steps"),
  worker: z.object({
    activeRuns: z.int().nonnegative().describe("运行生命周期：执行中运行数，不等于 GPU 步骤并发"),
    queuedRuns: z.int().nonnegative().describe("运行生命周期：排队运行数"),
    preparingRuns: z.int().nonnegative().describe("运行生命周期：准备中运行数"),
    gpuActiveSteps: z.int().nonnegative().describe("GPU 步骤池：已取得 permit 并执行中的步骤数（含 ComfyUI、Tela、Qwen3-TTS、视频后处理）"),
    gpuQueuedSteps: z.int().nonnegative().describe("GPU 步骤池：等待 permit 的步骤数"),
    generalActiveSteps: z.int().nonnegative().describe("通用步骤池：已取得 permit 并执行中的步骤数"),
    generalQueuedSteps: z.int().nonnegative().describe("通用步骤池：等待 permit 的步骤数"),
    active: z.int().nonnegative().describe("已弃用兼容别名：等同 activeRuns"),
    queued: z.int().nonnegative().describe("已弃用兼容别名：等同 queuedRuns"),
    preparing: z.int().nonnegative().describe("已弃用兼容别名：等同 preparingRuns"),
    comfyuiActive: z.int().nonnegative().describe("已弃用兼容别名：等同 gpuActiveSteps（步骤数，不是运行数）"),
    comfyuiQueued: z.int().nonnegative().describe("已弃用兼容别名：等同 gpuQueuedSteps（步骤数，不是运行数）"),
    generalActive: z.int().nonnegative().describe("已弃用兼容别名：等同 generalActiveSteps（步骤数，不是运行数）"),
    generalQueued: z.int().nonnegative().describe("已弃用兼容别名：等同 generalQueuedSteps（步骤数，不是运行数）"),
  }).strict(),
  nextAction: z.literal("update_with_revision"),
}).strict();
export type TaskConcurrencySettings = z.infer<typeof taskConcurrencySettingsSchema>;