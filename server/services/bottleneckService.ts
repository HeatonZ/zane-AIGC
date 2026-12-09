import type { LogBufferSnapshot } from "../observability/logger.js";
import { classifyRunPool, isComfyUiStep, type RunPool } from "../domain/runPool.js";
import type { RunEvent, RunRecord } from "../domain/types.js";
import type { SqliteStore } from "../storage/sqliteStore.js";
import { BOTTLENECK_CONTRACT, type BottleneckReport, type BottleneckReportQuery } from "../domain/bottleneckContracts.js";

import { StepTimingProjection } from "./bottleneckStepMetrics.js";
import { STEP_EVENT_SCAN_LIMIT } from "../domain/bottleneckStepContracts.js";

const MAX_RUNS_SCANNED = 1000;
const MAX_EVENTS_PER_RUN = 1000;
const UNATTRIBUTED = "unattributed";

interface DurationInput { value: number; source: "event" | "snapshot" }
interface MutableGroup {
  pool: RunPool;
  provider: string;
  samples: number;
  queue: DurationInput[];
  execution: DurationInput[];
  counts: { completed: number; failed: number; cancelled: number; stale: number; uncertain: number; retries: number; active: number; notificationDeliveryFailures: number };
  coverage: { providerAttributed: number; missingProviderAttribution: number; missingQueueTimestamp: number; missingExecutionTimestamp: number; invalidTimestamp: number };
}
interface ServiceDeps {
  store: SqliteStore;
  loadProject: () => Promise<string>;
  metrics: () => Record<string, unknown>;
  now?: () => Date;
  logSnapshot?: () => LogBufferSnapshot;
}

function finiteTime(value: unknown): number | undefined {
  if (typeof value !== "string" || !value.trim()) return undefined;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : undefined;
}

function firstEventAt(events: readonly RunEvent[], types: readonly string[]): string | undefined {
  const wanted = new Set(types);
  return events.find(event => wanted.has(event.type))?.at;
}

/** Provider attribution comes only from recorded step settings. Missing attribution is kept as a
 * visible label; the gateway's current default Provider is never guessed from a later config. */
function providerLabels(run: RunRecord): string[] {
  const labels = new Set<string>();
  for (const step of run.workflow.steps ?? []) {
    const config = step.capabilityConfig && typeof step.capabilityConfig === "object" ? step.capabilityConfig as Record<string, unknown> : undefined;
    const direct = config?.providerId;
    if (typeof direct === "string" && direct.trim()) labels.add("direct:" + direct.trim());
    if (step.capabilityId === "core.llm" && typeof step.capabilityConfig?.providerId === "string" && step.capabilityConfig.providerId.trim()) labels.add("direct:" + step.capabilityConfig.providerId.trim());
    if (step.capabilityId === "core.mcp_tool" && typeof config?.connectionId === "string" && config.connectionId.trim()) labels.add("mcp:" + config.connectionId.trim());
    if (isComfyUiStep(step)) labels.add("comfyui");
    if (step.capabilityId === "core.tela") labels.add("tela");
  }
  return labels.size ? [...labels].sort() : [UNATTRIBUTED];
}

function uncertainOutcome(run: RunRecord): boolean {
  const marker = /MODEL_SUBMIT_UNCERTAIN|结果未知|无法确认|无法对账|不确定/i;
  const messages = [run.error, ...run.steps.flatMap(step => [step.message, ...(step.items ?? []).flatMap(item => [item.error, ...(item.warnings ?? [])])])];
  return run.status === "failed" && messages.some(message => typeof message === "string" && marker.test(message));
}

function retryWarnings(run: RunRecord): number {
  let count = 0;
  for (const step of run.steps) {
    for (const item of step.items ?? []) count += (item.warnings ?? []).filter(message => /重试第|次尝试遇到瞬时失败/.test(message)).length;
  }
  return count;
}

function percentile(sorted: readonly number[], fraction: number): number {
  return sorted[Math.max(0, Math.min(sorted.length - 1, Math.ceil(fraction * sorted.length) - 1))]!;
}

function durationStat(values: readonly DurationInput[]) {
  const eventCount = values.filter(value => value.source === "event").length;
  const sourceCounts = { event: eventCount, snapshot: values.length - eventCount };
  if (values.length < BOTTLENECK_CONTRACT.minimumPercentileSamples) return {
    samples: values.length,
    status: "insufficient_data" as const,
    minimumSamples: BOTTLENECK_CONTRACT.minimumPercentileSamples,
    p50Ms: null,
    p95Ms: null,
    maxMs: null,
    sourceCounts,
  };
  const sorted = values.map(value => value.value).sort((left, right) => left - right);
  const enough = sorted.length >= BOTTLENECK_CONTRACT.minimumPercentileSamples;
  return {
    samples: sorted.length,
    status: enough ? "ok" as const : "insufficient_data" as const,
    minimumSamples: BOTTLENECK_CONTRACT.minimumPercentileSamples,
    p50Ms: percentile(sorted, 0.5),
    p95Ms: percentile(sorted, 0.95),
    maxMs: sorted[sorted.length - 1]!,
    sourceCounts,
  };
}

function newGroup(pool: RunPool, provider: string): MutableGroup {
  return {
    pool, provider, samples: 0, queue: [], execution: [],
    counts: { completed: 0, failed: 0, cancelled: 0, stale: 0, uncertain: 0, retries: 0, active: 0, notificationDeliveryFailures: 0 },
    coverage: { providerAttributed: 0, missingProviderAttribution: 0, missingQueueTimestamp: 0, missingExecutionTimestamp: 0, invalidTimestamp: 0 },
  };
}

/** Bounded, read-only projection. All durations are local observations; unknown timestamps are
 * excluded and counted instead of being coerced to zero. */
export class BottleneckService {
  private readonly now: () => Date;
  private readonly logSnapshot: () => LogBufferSnapshot;
  constructor(private readonly deps: ServiceDeps) {
    this.now = deps.now ?? (() => new Date());
    this.logSnapshot = deps.logSnapshot ?? (() => ({ capacity: 0, size: 0, dropped: 0, entries: [] }));
  }

  async report(query: BottleneckReportQuery): Promise<BottleneckReport> {
    const projectDirectory = await this.deps.loadProject();
    const nowMs = this.now().getTime();
    const fromMs = nowMs - query.windowHours * 3600_000;
    const stepProjection = query.view === "steps" ? new StepTimingProjection() : undefined;
    const groups = new Map<string, MutableGroup>();
    const runGroups = new Map<string, MutableGroup[]>();
    const counters = {
      runsScanned: 0, runsIncluded: 0, runsOutsideWindow: 0, scanCapReached: false,
      completed: 0, failed: 0, cancelled: 0, stale: 0, uncertain: 0, retries: 0, active: 0,
      missingProviderAttribution: 0, missingQueueTimestamp: 0, missingExecutionTimestamp: 0, invalidTimestamp: 0,
    };
    let cursor: { createdAt: string; runId: string } | undefined;

    while (counters.runsScanned < MAX_RUNS_SCANNED) {
      const page = this.deps.store.listRuns(projectDirectory, { limit: Math.min(200, MAX_RUNS_SCANNED - counters.runsScanned), ...(cursor ? { before: cursor } : {}) });
      if (!page.runs.length) break;
      for (const run of page.runs) {
        counters.runsScanned += 1;
        const created = finiteTime(run.createdAt);
        const finished = finiteTime(run.finishedAt);
        if (created === undefined || (run.finishedAt !== undefined && finished === undefined)) { counters.invalidTimestamp += 1; continue; }
        if (created > nowMs || Math.max(created, finished ?? created) < fromMs) { counters.runsOutsideWindow += 1; continue; }
        counters.runsIncluded += 1;

        const pool = classifyRunPool(run.workflow);
        const labels = providerLabels(run);
        const assigned: MutableGroup[] = [];
        for (const provider of labels) {
          const key = pool + "\u0000" + provider;
          let group = groups.get(key);
          if (!group) { group = newGroup(pool, provider); groups.set(key, group); }
          group.samples += 1;
          assigned.push(group);
        }
        runGroups.set(run.runId, assigned);

        const scanned = this.deps.store.events(projectDirectory, run.runId, 0, stepProjection ? STEP_EVENT_SCAN_LIMIT + 1 : MAX_EVENTS_PER_RUN);
        const events = scanned.length > MAX_EVENTS_PER_RUN ? scanned.slice(0, MAX_EVENTS_PER_RUN) : scanned;
        if (stepProjection) stepProjection.addRun(run, scanned.length > STEP_EVENT_SCAN_LIMIT ? scanned.slice(0, STEP_EVENT_SCAN_LIMIT) : scanned, scanned.length > STEP_EVENT_SCAN_LIMIT);
        const queueFrom = firstEventAt(events, ["run.queued", "run.recovered_queued"]);
        const startedFrom = firstEventAt(events, ["run.started"]);
        const finishedFrom = firstEventAt(events, ["run.completed", "run.failed", "run.cancelled", "run.stale"]);
        const queueStart = finiteTime(queueFrom);
        const queueEnd = finiteTime(startedFrom);
        const executionStart = finiteTime(startedFrom);
        const executionEnd = finiteTime(finishedFrom);
        const rawTimes = [queueFrom, startedFrom, finishedFrom].filter((v): v is string => v !== undefined);
        const invalidEventTime = rawTimes.some(v => finiteTime(v) === undefined)
          || (queueStart !== undefined && queueEnd !== undefined && queueEnd < queueStart)
          || (executionStart !== undefined && executionEnd !== undefined && executionEnd < executionStart);
        const queueDuration = !invalidEventTime && queueStart !== undefined && queueEnd !== undefined && queueEnd >= queueStart ? queueEnd - queueStart : undefined;
        let executionDuration: DurationInput | undefined;
        if (!invalidEventTime && executionStart !== undefined && executionEnd !== undefined && executionEnd >= executionStart) executionDuration = { value: executionEnd - executionStart, source: "event" };
        else if (!invalidEventTime) {
          const snapshotStart = finiteTime(run.startedAt);
          const snapshotEnd = finiteTime(run.finishedAt);
          if (snapshotStart !== undefined && snapshotEnd !== undefined && snapshotEnd >= snapshotStart) executionDuration = { value: snapshotEnd - snapshotStart, source: "snapshot" };
        }

        const uncertain = uncertainOutcome(run);
        const retries = retryWarnings(run);
        const active = ["queued", "running", "cancelling", "waiting"].includes(run.status);
        for (const group of assigned) {
          if (labels.includes(UNATTRIBUTED)) group.coverage.missingProviderAttribution += 1; else group.coverage.providerAttributed += 1;
          if (queueDuration === undefined) group.coverage.missingQueueTimestamp += 1; else group.queue.push({ value: queueDuration, source: "event" });
          if (executionDuration === undefined) group.coverage.missingExecutionTimestamp += 1; else group.execution.push(executionDuration);
          if (invalidEventTime) group.coverage.invalidTimestamp += 1;
          if (run.status === "completed") group.counts.completed += 1;
          if (run.status === "failed") group.counts.failed += 1;
          if (run.status === "cancelled") group.counts.cancelled += 1;
          if (run.status === "stale") group.counts.stale += 1;
          if (uncertain) group.counts.uncertain += 1;
          group.counts.retries += retries;
          if (active) group.counts.active += 1;
        }
        counters.completed += run.status === "completed" ? 1 : 0;
        counters.failed += run.status === "failed" ? 1 : 0;
        counters.cancelled += run.status === "cancelled" ? 1 : 0;
        counters.stale += run.status === "stale" ? 1 : 0;
        counters.uncertain += uncertain ? 1 : 0;
        counters.retries += retries;
        counters.active += active ? 1 : 0;
        counters.missingProviderAttribution += labels.includes(UNATTRIBUTED) ? 1 : 0;
        counters.missingQueueTimestamp += queueDuration === undefined ? 1 : 0;
        counters.missingExecutionTimestamp += executionDuration === undefined ? 1 : 0;
        counters.invalidTimestamp += invalidEventTime ? 1 : 0;
      }
      cursor = page.nextCursor;
      if (!cursor) break;
    }
    // listRuns looks one row ahead: a full final page alone does not imply truncation.
    counters.scanCapReached = counters.runsScanned === MAX_RUNS_SCANNED && cursor !== undefined;

    const logs = this.logSnapshot();
    const notification = { failedMessages: 0, failedEvents: 0, unattributedMessages: 0 };
    for (const entry of logs.entries) {
      if (entry.event !== "notification.webhook_failed" && entry.event !== "notification.relay_failed") continue;
      const at = finiteTime(entry.time);
      if (at === undefined || at < fromMs || at > nowMs) continue;
      notification.failedMessages += 1;
      const fields = (entry.fields && typeof entry.fields === "object" ? entry.fields : {}) as Record<string, unknown>;
      const fieldEvents = fields.events;
      if (typeof fieldEvents === "number" && Number.isFinite(fieldEvents) && fieldEvents >= 0) notification.failedEvents += Math.floor(fieldEvents);
      const runIds = Array.isArray(fields.runIds) ? fields.runIds.filter((id): id is string => typeof id === "string") : [];
      if (!runIds.length) { notification.unattributedMessages += 1; continue; }
      for (const runId of runIds) for (const group of runGroups.get(runId) ?? []) group.counts.notificationDeliveryFailures += 1;
    }

    let filtered = [...groups.values()].filter(group => (!query.pool || group.pool === query.pool) && (!query.provider || group.provider === query.provider));
    const totalRuns = counters;
    filtered.sort((left, right) => right.samples - left.samples || left.pool.localeCompare(right.pool) || left.provider.localeCompare(right.provider));
    const totalGroups = filtered.length;
    if (filtered.length > query.limit) filtered = filtered.slice(0, query.limit);
    const metrics = Object.fromEntries(Object.entries(BOTTLENECK_CONTRACT.metricDefinitions).map(([key, value]) => [key, value])) as BottleneckReport["metrics"];
    const currentMetrics = this.deps.metrics();
    // Canonical step counters first; legacy pool aliases remain for injected read-only snapshots.
    const counter = (canonical: unknown, legacy: unknown) => Math.max(0, Number(canonical ?? legacy) || 0);

    const stepReport = stepProjection?.finish(query);
    let stepGroups = stepReport?.groups.length ?? 0;
    const omittedSteps = () => stepReport ? stepReport.omittedGroups + stepReport.groups.length - stepGroups : 0;
    const build = (groupsToRender: readonly MutableGroup[], omittedGroups: number, bytes: number): BottleneckReport => ({
      schemaVersion: 1,
      generatedAt: new Date(nowMs).toISOString(),
      window: { hours: query.windowHours, from: new Date(fromMs).toISOString(), to: new Date(nowMs).toISOString() },
      filters: { pool: query.pool ?? null, provider: query.provider ?? null, limit: query.limit },
      totals: { runsObserved: totalRuns.runsIncluded, completed: totalRuns.completed, failed: totalRuns.failed, cancelled: totalRuns.cancelled, stale: totalRuns.stale, uncertain: totalRuns.uncertain, retries: totalRuns.retries, active: totalRuns.active },
      currentQueue: {
        comfyuiActive: counter(currentMetrics.gpuActiveSteps, currentMetrics.comfyuiActive),
        comfyuiQueued: counter(currentMetrics.gpuQueuedSteps, currentMetrics.comfyuiQueued),
        generalActive: counter(currentMetrics.generalActiveSteps, currentMetrics.generalActive),
        generalQueued: counter(currentMetrics.generalQueuedSteps, currentMetrics.generalQueued),
      },
      notificationDelivery: { ...notification, processBufferDropped: logs.dropped },
      coverage: {
        runsScanned: counters.runsScanned,
        runsIncluded: counters.runsIncluded,
        runsOutsideWindow: counters.runsOutsideWindow,
        scanCapReached: counters.scanCapReached,
        excluded: {
          missingProviderAttribution: counters.missingProviderAttribution,
          missingQueueTimestamp: counters.missingQueueTimestamp,
          missingExecutionTimestamp: counters.missingExecutionTimestamp,
          invalidTimestamp: counters.invalidTimestamp,
        },
      },
      limits: {
        maximumWindowHours: BOTTLENECK_CONTRACT.maximumWindowHours,
        maximumGroups: BOTTLENECK_CONTRACT.maximumGroups,
        maximumBytes: BOTTLENECK_CONTRACT.maximumBytes,
        minimumPercentileSamples: BOTTLENECK_CONTRACT.minimumPercentileSamples,
        maximumRunsScanned: MAX_RUNS_SCANNED,
      },
      metrics,
      groups: groupsToRender.map(group => ({
        pool: group.pool,
        provider: group.provider,
        samples: group.samples,
        queue: durationStat(group.queue),
        execution: durationStat(group.execution),
        counts: group.counts,
        coverage: group.coverage,
      })),
      ...(stepReport ? { stepTimings: { ...stepReport, groups: stepReport.groups.slice(0, stepGroups), omittedGroups: omittedSteps() } } : {}),
      omission: {
        omitted: omittedGroups + omittedSteps() > 0,
        omittedGroups: omittedGroups + omittedSteps(),
        reason: omittedGroups + omittedSteps() > 0 ? "Groups exceeded the explicit limit or byte budget; no group was silently truncated." : "none",
        bytes,
      },
      nextAction: "read_only",
    });

    // `omission.bytes` is itself part of the serialized document. Measure with a fixed point so the
    // returned body never exceeds the byte budget simply because the byte counter grew a digit.
    const measure = (groupsToRender: readonly MutableGroup[], omittedGroups: number): number => {
      let candidate = 0;
      for (let attempt = 0; attempt < 8; attempt += 1) {
        const actual = Buffer.byteLength(JSON.stringify(build(groupsToRender, omittedGroups, candidate)), "utf8");
        if (actual === candidate) return actual;
        candidate = actual;
      }
      return candidate;
    };
    let rendered = filtered;
    let omitted = totalGroups - rendered.length;
    let bytes = measure(rendered, omitted);
    while (bytes > BOTTLENECK_CONTRACT.maximumBytes && (rendered.length || stepGroups)) {
      if (stepGroups > 0 && stepGroups >= rendered.length) stepGroups--;
      else { rendered = rendered.slice(0, -1); omitted++; }
      bytes = measure(rendered, omitted);
    }
    return build(rendered, omitted, bytes);
  }
}
