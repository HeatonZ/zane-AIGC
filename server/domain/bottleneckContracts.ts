import * as z from "zod/v4";
import { stepTimingReportSchema } from "./bottleneckStepContracts.js";

/**
 * Admin-only read-only projection over already-recorded runs, their lifecycle events,
 * process log buffer and notification delivery records. It never writes business state,
 * starts work, calls an upstream provider, or invents timestamps.
 */
export const BOTTLENECK_CONTRACT = {
  schemaVersion: 1,
  maximumWindowHours: 168,
  defaultWindowHours: 24,
  maximumGroups: 50,
  maximumBytes: 64 * 1024,
  minimumPercentileSamples: 2,
  metricDefinitions: {
    queueMs: "queued -> started from run.queued/run.recovered_queued to run.started; no fallback, missing or invalid timestamps are excluded and counted",
    executionMs: "started -> finished from run.started to run.completed/failed/cancelled/stale; when an event endpoint is absent, run.startedAt/run.finishedAt is used and counted separately as source=snapshot",
    stale: "RunRecord.status === stale or a run.stale lifecycle event exists",
    uncertain: "failed run whose recorded step/item message contains an explicit 模型 submit-outcome-unknown marker; local observation only",
    retries: "Recorded for_each item retry-warning entries; one warning is one observed retry, not an upstream retry count",
    notificationFailures: "notification.webhook_failed/notification.relay_failed process-log entries in the window; runIds are used when the existing log entry recorded them, otherwise counted as unattributed",
    attribution: "Pool uses the existing workflow classifier. Provider labels are derived from recorded step settings; a run with several providers contributes once to each provider group, so group counts must not be summed. Missing provider attribution is kept as label unattributed and counted explicitly",
    localObservation: "All durations are local elapsed time between recorded transitions, not real upstream Provider latency",
  },
} as const;

const providerLabel = z.string().trim().min(1).max(120).regex(/^[A-Za-z0-9][A-Za-z0-9_.:@/-]*$/);

export const bottleneckReportQuery = z.object({
  view: z.enum(["runs", "steps"]).optional().describe("省略或 runs 保持原运行级 v1。steps 额外返回按真实步骤调度的尝试等待/执行分位值；同一 pool 过滤在步骤视图映射 comfyui=GPU；旧数据不推算"),
  windowHours: z.coerce.number().int().min(1).max(BOTTLENECK_CONTRACT.maximumWindowHours).default(BOTTLENECK_CONTRACT.defaultWindowHours)
    .describe("时间窗小时数，默认24，最大168（7天）；越界必须返回明确的 INVALID_BOTTLENECK_QUERY，不能静默收紧"),
  pool: z.enum(["comfyui", "general"]).optional().describe("可选资源池过滤；与现有流程运行分池判据一致"),
  provider: providerLabel.optional().describe("可选 provider 标签过滤；unattributed 表示记录中没有可归属的 provider"),
  limit: z.coerce.number().int().min(1).max(BOTTLENECK_CONTRACT.maximumGroups).default(20)
    .describe("每个视图最多返回的 pool/provider 分组数，默认20，最大50；两者共用同一响应字节上限，省略分组通过 omission 明确声明"),
}).strict();
export type BottleneckReportQuery = z.infer<typeof bottleneckReportQuery>;

const durationSourceCounts = z.object({
  event: z.int().nonnegative(),
  snapshot: z.int().nonnegative(),
}).strict();

export const bottleneckDurationSchema = z.object({
  samples: z.int().nonnegative(),
  status: z.enum(["ok", "insufficient_data"]),
  minimumSamples: z.literal(BOTTLENECK_CONTRACT.minimumPercentileSamples),
  p50Ms: z.int().nonnegative().nullable(),
  p95Ms: z.int().nonnegative().nullable(),
  maxMs: z.int().nonnegative().nullable(),
  sourceCounts: durationSourceCounts.describe("event=由生命周期事件端点计算；snapshot=事件端点缺失时由 run.startedAt/finishedAt 计算"),
}).strict();

export const bottleneckGroupSchema = z.object({
  pool: z.enum(["comfyui", "general"]),
  provider: providerLabel,
  samples: z.int().nonnegative().describe("窗口内与该分组匹配的运行数；多 provider 运行会在每个 provider 分组各计一次"),
  queue: bottleneckDurationSchema,
  execution: bottleneckDurationSchema,
  counts: z.object({
    completed: z.int().nonnegative(),
    failed: z.int().nonnegative(),
    cancelled: z.int().nonnegative(),
    stale: z.int().nonnegative(),
    uncertain: z.int().nonnegative(),
    retries: z.int().nonnegative(),
    active: z.int().nonnegative(),
    notificationDeliveryFailures: z.int().nonnegative(),
  }).strict(),
  coverage: z.object({
    providerAttributed: z.int().nonnegative(),
    missingProviderAttribution: z.int().nonnegative(),
    missingQueueTimestamp: z.int().nonnegative(),
    missingExecutionTimestamp: z.int().nonnegative(),
    invalidTimestamp: z.int().nonnegative(),
  }).strict(),
}).strict();

export const bottleneckReportSchema = z.object({
  schemaVersion: z.literal(1),
  generatedAt: z.string(),
  window: z.object({
    hours: z.int().positive(),
    from: z.string(),
    to: z.string(),
  }).strict(),
  filters: z.object({
    pool: z.enum(["comfyui", "general"]).nullable(),
    provider: providerLabel.nullable(),
    limit: z.int().positive(),
  }).strict(),
  totals: z.object({
    runsObserved: z.int().nonnegative(),
    completed: z.int().nonnegative(),
    failed: z.int().nonnegative(),
    cancelled: z.int().nonnegative(),
    stale: z.int().nonnegative(),
    uncertain: z.int().nonnegative(),
    retries: z.int().nonnegative(),
    active: z.int().nonnegative(),
  }).strict(),
  currentQueue: z.object({
    comfyuiActive: z.int().nonnegative(),
    comfyuiQueued: z.int().nonnegative(),
    generalActive: z.int().nonnegative(),
    generalQueued: z.int().nonnegative(),
  }).strict(),
  notificationDelivery: z.object({
    failedMessages: z.int().nonnegative(),
    failedEvents: z.int().nonnegative(),
    unattributedMessages: z.int().nonnegative(),
    processBufferDropped: z.int().nonnegative(),
  }).strict(),
  coverage: z.object({
    runsScanned: z.int().nonnegative(),
    runsIncluded: z.int().nonnegative(),
    runsOutsideWindow: z.int().nonnegative(),
    scanCapReached: z.boolean().describe("true 表示达到 1000 条扫描上限，仍有未扫描运行；此时不是完整历史"),
    excluded: z.object({
      missingProviderAttribution: z.int().nonnegative(),
      missingQueueTimestamp: z.int().nonnegative(),
      missingExecutionTimestamp: z.int().nonnegative(),
      invalidTimestamp: z.int().nonnegative(),
    }).strict(),
  }).strict(),
  limits: z.object({
    maximumWindowHours: z.literal(BOTTLENECK_CONTRACT.maximumWindowHours),
    maximumGroups: z.literal(BOTTLENECK_CONTRACT.maximumGroups),
    maximumBytes: z.literal(BOTTLENECK_CONTRACT.maximumBytes),
    minimumPercentileSamples: z.literal(BOTTLENECK_CONTRACT.minimumPercentileSamples),
    maximumRunsScanned: z.int().positive(),
  }).strict(),
  metrics: z.object({
    queueMs: z.literal(BOTTLENECK_CONTRACT.metricDefinitions.queueMs),
    executionMs: z.literal(BOTTLENECK_CONTRACT.metricDefinitions.executionMs),
    stale: z.literal(BOTTLENECK_CONTRACT.metricDefinitions.stale),
    uncertain: z.literal(BOTTLENECK_CONTRACT.metricDefinitions.uncertain),
    retries: z.literal(BOTTLENECK_CONTRACT.metricDefinitions.retries),
    notificationFailures: z.literal(BOTTLENECK_CONTRACT.metricDefinitions.notificationFailures),
    attribution: z.literal(BOTTLENECK_CONTRACT.metricDefinitions.attribution),
    localObservation: z.literal(BOTTLENECK_CONTRACT.metricDefinitions.localObservation),
  }).strict(),
  groups: z.array(bottleneckGroupSchema),
  stepTimings: stepTimingReportSchema.optional().describe("仅 view=steps。按每次调度实际执行的步骤或逐项尝试和 gpu/general 资源池归属；不是上游延迟。"),
  omission: z.object({
    omitted: z.boolean(),
    omittedGroups: z.int().nonnegative(),
    reason: z.string(),
    bytes: z.int().nonnegative(),
  }).strict(),
  nextAction: z.literal("read_only"),
}).strict();
export type BottleneckReport = z.infer<typeof bottleneckReportSchema>;

export const INVALID_BOTTLENECK_QUERY = "INVALID_BOTTLENECK_QUERY";
