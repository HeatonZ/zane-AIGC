import type { RunEvent, RunRecord, RunStep, RunStepRecord, RunStepItemRecord } from "../domain/types.js";
import { classifyStepPool, isComfyUiStep, type StepConcurrencyPool } from "../domain/runPool.js";
import { STEP_ATTEMPT_SCAN_LIMIT, STEP_EVENT_SCAN_LIMIT, type StepTimingReport } from "../domain/bottleneckStepContracts.js";
const minimumSamples = 2 as const;
const safeId = /^[A-Za-z0-9][A-Za-z0-9_.:@/-]*$/;

function providerOf(step?: RunStep): string {
  if (!step) return "unattributed";
  if (step.capabilityId === "core.tela") return "tela";
  if (isComfyUiStep(step)) return "comfyui";
  if (step.capabilityId === "core.qwen_tts") return "qwen_tts";
  const mcp = step.capabilityId === "core.mcp_tool";
  const id = mcp ? step.capabilityConfig?.connectionId : step.capabilityConfig?.providerId;
  const prefix = mcp ? "mcp:" : "direct:";
  return typeof id === "string" && id.trim().length <= 120 - prefix.length && safeId.test(id.trim()) ? prefix + id.trim() : "unattributed";
}

/** One local scheduler invocation only; a for_each parent, reused result, or retry delay never invokes this. */
export interface StepAttemptTiming {
  stepId: string;
  itemIndex?: number;
  attempt: number;
  pool: StepConcurrencyPool;
  provider: string;
  phase: "not_admitted" | "not_executed" | "returned" | "threw";
  queueMs: number | null;
  executionMs: number | null;
  abandonedWaitMs: number | null;
}

function elapsed(start: number | undefined, end: number | undefined): number | null {
  if (start === undefined || end === undefined || !Number.isFinite(start) || !Number.isFinite(end) || end < start) return null;
  const ms = Math.round(end - start);
  return Number.isSafeInteger(ms) ? ms : null;
}

/** Queue ends at permit acquisition. Execution brackets the executor itself, not checkpoint I/O.
 * Interrupted permit wait is recorded separately: it never becomes a successful queue or execution sample. */
export async function measureStepAttempt<T>(opts: {
  step: RunStep; itemIndex?: number; attempt?: number;
  schedule: (pool: StepConcurrencyPool, task: () => Promise<T>) => Promise<T>;
  onPermitAcquired?: () => Promise<void>;
  execute: () => Promise<T>;
  record: (timing: StepAttemptTiming) => void;
  now?: () => number;
}): Promise<T> {
  const now = opts.now ?? (() => performance.now());
  const pool = classifyStepPool(opts.step), provider = providerOf(opts.step);
  const queued = now();
  let acquired: number | undefined, started: number | undefined, ended: number | undefined;
  let phase: StepAttemptTiming["phase"] = "not_admitted";
  try {
    return await opts.schedule(pool, async () => {
      acquired = now();
      phase = "not_executed";
      await opts.onPermitAcquired?.();
      started = now();
      phase = "threw";
      try {
        const result = await opts.execute();
        phase = "returned";
        return result;
      } finally {
        ended = now();
      }
    });
  } finally {
    opts.record({ stepId: opts.step.id, ...(opts.itemIndex === undefined ? {} : { itemIndex: opts.itemIndex }),
      attempt: opts.attempt ?? 1, pool, provider, phase,
      queueMs: elapsed(queued, acquired), executionMs: elapsed(started, ended),
      abandonedWaitMs: acquired === undefined ? elapsed(queued, now()) : null });
  }
}

type Samples = { queue: number[]; execution: number[]; abandonedWait: number[] };
type Group = Samples & {
  pool: StepConcurrencyPool | "unattributed"; provider: string; attempts: number; unmeasuredRecords: number;
  notAdmitted: number; notExecuted: number; missingQueueMeasurements: number; missingExecutionMeasurements: number;
};

const validMs = (x: unknown): x is number => typeof x === "number" && Number.isSafeInteger(x) && x >= 0;
function validTiming(value: unknown): value is StepAttemptTiming {
  if (!value || typeof value !== "object") return false;
  const t = value as Partial<StepAttemptTiming>;
  if (typeof t.stepId !== "string" || !t.stepId || !(validMs(t.attempt) && t.attempt > 0)
    || (t.itemIndex !== undefined && !validMs(t.itemIndex))
    || (t.pool !== "gpu" && t.pool !== "general")
    || typeof t.provider !== "string" || t.provider.length > 120 || !safeId.test(t.provider)
    || (t.queueMs !== null && !validMs(t.queueMs)) || (t.executionMs !== null && !validMs(t.executionMs))
    || (t.abandonedWaitMs !== null && !validMs(t.abandonedWaitMs))) return false;
  if (t.phase === "not_admitted") return t.queueMs === null && t.executionMs === null;
  if (t.abandonedWaitMs !== null || (t.phase === "not_executed" && t.executionMs !== null)) return false;
  return t.phase === "not_executed" || t.phase === "returned" || t.phase === "threw";
}

function duration(values: number[]): StepTimingReport["groups"][number]["execution"] {
  const samples = values.length;
  if (samples < minimumSamples) return { samples, status: "insufficient_data" as const, minimumSamples, p50Ms: null, p95Ms: null, maxMs: null };
  values.sort((a, b) => a - b);
  return { samples, status: "ok" as const, minimumSamples,
    p50Ms: values[Math.ceil(samples * 0.5) - 1]!, p95Ms: values[Math.ceil(samples * 0.95) - 1]!, maxMs: values[samples - 1]! };
}
const leafKey = (id: string, idx?: number) => JSON.stringify([id, idx ?? null]);
const textOrder = (a: string, b: string) => a < b ? -1 : a > b ? 1 : 0;
const notRun = (rec: RunStepRecord | RunStepItemRecord) => rec.status === "skipped" || rec.reusedFromRunId !== undefined || rec.replaced === true;

/** Consumes measured events once, in run order. Snapshots only identify gaps, never elapsed time.
 * Missing legacy child records are counted rather than expanded into guessed retry attempts. */
export class StepTimingProjection {
  private readonly groups = new Map<string, Group>();
  private scanned = 0;
  readonly coverage = { runsWithTruncatedEvents: 0, attemptsOmittedByScanLimit: 0, invalidMeasurements: 0,
    unmeasuredRecords: 0, runsWithoutMeasurements: 0 };
  private group(pool: Group["pool"], provider: string) {
    const key = pool + ":" + provider;
    let g = this.groups.get(key);
    if (!g) {
      g = { pool, provider, attempts: 0, notAdmitted: 0, notExecuted: 0,
        unmeasuredRecords: 0, missingQueueMeasurements: 0, missingExecutionMeasurements: 0, queue: [], execution: [], abandonedWait: [] };
      this.groups.set(key, g);
    }
    return g;
  }
  addRun(run: Pick<RunRecord, "steps" | "workflow">, events: readonly RunEvent[], truncated = false) {
    const seen = new Set<string>();
    let clipped = truncated, recorded = false;
    if (truncated) this.coverage.runsWithTruncatedEvents++;
    for (const event of events) {
      const timings = event.payload?.stepAttemptTimings;
      if (!Array.isArray(timings)) continue;
      const count = Math.min(timings.length, STEP_ATTEMPT_SCAN_LIMIT - this.scanned);
      if (timings.length > count) {
        this.coverage.attemptsOmittedByScanLimit += timings.length - count;
        clipped = true;
      }
      for (let i = 0; i < count; i++) {
        const timing: unknown = timings[i];
        this.scanned++;
        if (!validTiming(timing)) { this.coverage.invalidMeasurements++; continue; }
        recorded = true;
        seen.add(leafKey(timing.stepId, timing.itemIndex));
        const g = this.group(timing.pool, timing.provider);
        g.attempts++;
        if (timing.phase === "not_admitted") g.notAdmitted++;
        if (timing.phase === "not_executed") g.notExecuted++;
        if (timing.queueMs === null) g.missingQueueMeasurements++; else g.queue.push(timing.queueMs);
        if (timing.executionMs === null) g.missingExecutionMeasurements++; else g.execution.push(timing.executionMs);
        if (timing.abandonedWaitMs !== null) g.abandonedWait.push(timing.abandonedWaitMs);
      }
    }
    // With a clipped event stream absence is unknown, not an observed legacy data gap.
    if (clipped) return;
    if (!recorded) this.coverage.runsWithoutMeasurements++;
    const definitions = new Map(run.workflow.steps.map(s => [s.id, s]));
    const gap = (id: string, def: RunStep | undefined, itemIndex?: number) => {
      if (seen.has(leafKey(id, itemIndex))) return;
      const g = this.group(def ? classifyStepPool(def) : "unattributed", providerOf(def));
      g.unmeasuredRecords++; g.missingQueueMeasurements++; g.missingExecutionMeasurements++; this.coverage.unmeasuredRecords++;
    };
    for (const step of run.steps) {
      if (notRun(step)) continue;
      const def = definitions.get(step.stepId);
      if (Array.isArray(step.items) || def?.execution?.mode === "for_each") {
        for (const item of step.items ?? []) if (!notRun(item)) gap(step.stepId, item.stepSnapshot ?? def, item.index);
      } else gap(step.stepId, def);
    }
  }
  finish(filters: { pool?: "comfyui" | "general"; provider?: string; limit: number }): StepTimingReport {
    const pool = filters.pool === "comfyui" ? "gpu" : filters.pool;
    const rows = [...this.groups.values()].filter(g => (!pool || pool === g.pool) && (!filters.provider || filters.provider === g.provider))
      .sort((a, b) => (b.attempts + b.unmeasuredRecords) - (a.attempts + a.unmeasuredRecords) || textOrder(a.pool, b.pool) || textOrder(a.provider, b.provider));
    return { coverage: { ...this.coverage }, maximumEventsPerRun: STEP_EVENT_SCAN_LIMIT, maximumAttemptsScanned: STEP_ATTEMPT_SCAN_LIMIT,
      omittedGroups: Math.max(0, rows.length - filters.limit), groups: rows.slice(0, filters.limit).map(({queue,execution,abandonedWait,...g}) =>
      ({ ...g, queue: duration(queue), execution: duration(execution), abandonedWait: duration(abandonedWait) })) };
  }
}
