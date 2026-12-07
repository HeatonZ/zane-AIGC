import type { LogBufferSnapshot, LogEntry } from "../observability/logger.js";
import type { RunEvent, RunRecord, RunStatus, RunStep, RunStepRecord, RunWorkflowDefinition } from "../domain/types.js";
import type { SqliteStore } from "../storage/sqliteStore.js";

export const BOTTLENECK_FIXED_NOW = new Date("2026-11-24T02:00:00.000Z");

export function atOffset(minutes: number): string {
  return new Date(BOTTLENECK_FIXED_NOW.getTime() + minutes * 60_000).toISOString();
}

export function workflow(steps: RunStep[] = []): RunWorkflowDefinition {
  return { sceneId: "bottleneck-scene", name: "瓶颈测试流程", inputs: [], steps, outputs: [] };
}

export function directStep(providerId: string, id = "direct"): RunStep {
  return { id, name: "模型步骤", kind: "capability", capabilityId: "core.llm", capabilityConfig: { providerId }, inputs: [], outputs: [] };
}

export function mcpStep(connectionId: string, id = "mcp"): RunStep {
  return { id, name: "MCP步骤", kind: "capability", capabilityId: "core.mcp_tool", capabilityConfig: { connectionId, toolName: "generate_image" }, inputs: [], outputs: [] };
}

export function comfyStep(id = "comfy"): RunStep {
  return { id, name: "生成步骤", kind: "comfyui", comfyui: { workflowFile: "workflow.json" }, inputs: [], outputs: [] };
}

export function telaStep(id = "tela"): RunStep {
  return { id, name: "Tela 生成步骤", kind: "capability", capabilityId: "core.tela", capabilityConfig: { role: "fl2va" }, inputs: [], outputs: [] };
}

export interface MakeRunOptions {
  createdAt?: string;
  startedAt?: string;
  finishedAt?: string;
  status?: RunStatus;
  workflowSteps?: RunStep[];
  stepRecords?: RunStepRecord[];
  error?: string;
}

export function makeRun(runId: string, options: MakeRunOptions = {}): RunRecord {
  const createdAt = options.createdAt ?? atOffset(-60);
  return {
    runId,
    sceneId: "bottleneck-scene",
    workflowName: "瓶颈测试流程",
    status: options.status ?? "completed",
    createdAt,
    startedAt: options.startedAt ?? createdAt,
    ...(options.finishedAt !== undefined ? { finishedAt: options.finishedAt } : {}),
    steps: options.stepRecords ?? [],
    outputs: [],
    ...(options.error !== undefined ? { error: options.error } : {}),
    // Deliberately seed content that must never appear in the admin report.
    inputValues: { prompt: "SECRET_PROMPT_VALUE", apiKey: "SECRET_API_KEY_VALUE" },
    artifacts: { directory: "/SECRET/PROJECT/PATH", inputs: "in.json", workflow: "workflow.json", runtime: "runtime.json", output: "out.json" },
    workflow: workflow(options.workflowSteps ?? []),
  };
}

export interface SeedEvent {
  type: string;
  at: string;
  payload?: Record<string, unknown>;
}

/** Import a run without generating wall-clock lifecycle events, then insert events with stable times. */
export function seedRun(store: SqliteStore, project: string, run: RunRecord, events: SeedEvent[] = []): void {
  store.importRun(project, run);
  const database = (store as unknown as { database: { prepare(sql: string): { run(...values: unknown[]): unknown } } }).database;
  const insert = database.prepare("INSERT INTO run_events VALUES (?, ?, ?, ?, ?, ?)");
  events.forEach((event, index) => {
    const sequence = index + 1;
    const stored: RunEvent = { runId: run.runId, sequence, type: event.type, at: event.at, ...(event.payload ? { payload: event.payload } : {}) };
    insert.run(project, run.runId, sequence, event.type, event.at, JSON.stringify(stored));
  });
}

export function lifecycle(startOffset: number, finishOffset: number, queuedOffset = startOffset - 10): SeedEvent[] {
  return [
    { type: "run.queued", at: atOffset(queuedOffset) },
    { type: "run.started", at: atOffset(startOffset) },
    { type: "run.completed", at: atOffset(finishOffset) },
  ];
}

export interface LogEntrySeed extends Partial<LogEntry> {
  event: string;
  time?: string;
  fields?: Record<string, unknown>;
}

export function logSnapshot(entries: LogEntrySeed[] = [], dropped = 0): LogBufferSnapshot {
  return {
    capacity: 2000,
    size: entries.length,
    dropped,
    entries: entries.map((entry, index) => ({
      sequence: entry.sequence ?? index + 1,
      time: entry.time ?? atOffset(-1),
      level: entry.level ?? "warn",
      event: entry.event,
      fields: entry.fields ?? {},
      ...(entry.truncated ? { truncated: true } : {}),
    })),
  };
}
