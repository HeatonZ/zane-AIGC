import * as z from "zod/v4";

export const STEP_EVENT_SCAN_LIMIT = 1000;
export const STEP_ATTEMPT_SCAN_LIMIT = 50_000;
const count = z.int().nonnegative();
const stat = z.object({
  samples: count, status: z.enum(["ok","insufficient_data"]), minimumSamples: z.literal(2),
  p50Ms: count.nullable(), p95Ms: count.nullable(), maxMs: count.nullable(),
}).strict();

export const stepTimingReportSchema = z.object({
  maximumEventsPerRun: z.literal(STEP_EVENT_SCAN_LIMIT), maximumAttemptsScanned: z.literal(STEP_ATTEMPT_SCAN_LIMIT),
  coverage: z.object({
    runsWithTruncatedEvents: count, attemptsOmittedByScanLimit: count, invalidMeasurements: count,
    unmeasuredRecords: count, runsWithoutMeasurements: count,
  }).strict().describe("覆盖范围基于已扫描的窗口内运行；没有观测的旧步骤/逐项只统计缺失；事件受限时不把未知推断为缺失"),
  groups: z.array(z.object({
    pool: z.enum(["gpu","general","unattributed"]), provider: z.string().max(120),
    attempts: count, notAdmitted: count, notExecuted: count, unmeasuredRecords: count,
    missingQueueMeasurements: count, missingExecutionMeasurements: count,
    queue: stat.describe("进入步骤池至取得名额的本地等待；包括立即取得名额的实测零值"),
    execution: stat.describe("每次实际调用执行器至其返回/抛错的本地时长，不含排队、写入开始检查点、两次重试之间的退避"),
    abandonedWait: stat.describe("未取得名额的调度尝试至其被拒绝的等待；不计作已准入等待或执行"),
  }).strict()),
  omittedGroups: count,
}).strict();

export type StepTimingReport = z.infer<typeof stepTimingReportSchema>;
