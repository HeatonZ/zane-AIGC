import assert from "node:assert/strict";
import test from "node:test";
import { harness, id } from "../testing/testSupport.js";
import { BottleneckService } from "./bottleneckService.js";
import { SqliteStore } from "../storage/sqliteStore.js";
import { atOffset, comfyStep, directStep, lifecycle, logSnapshot, makeRun, mcpStep, seedRun, telaStep } from "../testing/bottleneckFixtures.js";
import { BOTTLENECK_CONTRACT, bottleneckReportQuery, bottleneckReportSchema } from "../domain/bottleneckContracts.js";

test("瓶颈报告固定窗口、p50/p95、分组、缺失计数与只读查询", async t => {
  const h = await harness(t);
  seedRun(h.store, h.settings.projectDirectory, makeRun(id("bottleneck-1"), { workflowSteps: [directStep("alpha")], createdAt: atOffset(-70), startedAt: atOffset(-60), finishedAt: atOffset(-50) }), lifecycle(-60, -50, -70));
  seedRun(h.store, h.settings.projectDirectory, makeRun(id("bottleneck-2"), { workflowSteps: [directStep("alpha")], createdAt: atOffset(-30), startedAt: atOffset(-20), finishedAt: atOffset(0) }), lifecycle(-20, 0, -30));
  seedRun(h.store, h.settings.projectDirectory, makeRun(id("bottleneck-old"), { workflowSteps: [directStep("alpha")], createdAt: atOffset(-2000), startedAt: atOffset(-1990), finishedAt: atOffset(-1980) }));
  seedRun(h.store, h.settings.projectDirectory, makeRun(id("bottleneck-missing"), { workflowSteps: [directStep("beta")], createdAt: atOffset(-5), startedAt: atOffset(-5) }));
  seedRun(h.store, h.settings.projectDirectory, makeRun(id("bottleneck-comfy"), { workflowSteps: [comfyStep()], createdAt: atOffset(-2), status: "running" }));
  seedRun(h.store, h.settings.projectDirectory, makeRun(id("bottleneck-tela"), { workflowSteps: [telaStep()], createdAt: atOffset(-2), status: "running" }));
  seedRun(h.store, h.settings.projectDirectory, makeRun(id("bottleneck-mcp"), { workflowSteps: [mcpStep("images")], createdAt: atOffset(-3) }));
  const before = h.store.listRuns(h.settings.projectDirectory).runs.length;
  const service = new BottleneckService({ store: h.store, loadProject: async () => h.settings.projectDirectory, now: () => new Date(atOffset(0)), metrics: () => ({ comfyuiActive: 3, comfyuiQueued: 4, generalActive: 1, generalQueued: 2 }), logSnapshot: () => logSnapshot() });
  const originalFetch = globalThis.fetch;
  let fetchCalls = 0;
  globalThis.fetch = (async () => { fetchCalls += 1; throw new Error("external call"); }) as typeof fetch;
  let report;
  try {
    report = await service.report(bottleneckReportQuery.parse({ windowHours: 24 }));
  } finally {
    globalThis.fetch = originalFetch;
  }
  assert.equal(fetchCalls, 0);
  bottleneckReportSchema.parse(report);
  const alpha = report.groups.find(group => group.provider === "direct:alpha")!;
  assert.equal(alpha.samples, 2);
  assert.equal(alpha.queue.p50Ms, 10 * 60_000);
  assert.equal(alpha.queue.p95Ms, 10 * 60_000);
  assert.equal(alpha.execution.p50Ms, 10 * 60_000);
  assert.equal(alpha.execution.p95Ms, 20 * 60_000);
  assert.equal(alpha.execution.maxMs, 20 * 60_000);
  assert.equal(report.groups.find(group => group.provider === "comfyui")?.pool, "comfyui");
  assert.equal(report.groups.find(group => group.provider === "tela")?.pool, "comfyui");
  assert.equal(report.groups.find(group => group.provider === "mcp:images")?.pool, "general");
  assert.equal(report.coverage.runsOutsideWindow, 1);
  assert.equal(report.coverage.excluded.missingQueueTimestamp, 4);
  assert.equal(report.coverage.excluded.missingExecutionTimestamp, 4);
  assert.deepEqual(report.currentQueue, { comfyuiActive: 3, comfyuiQueued: 4, generalActive: 1, generalQueued: 2 });
  assert.equal(h.store.listRuns(h.settings.projectDirectory).runs.length, before);
  assert.doesNotMatch(JSON.stringify(report), /SECRET_PROMPT_VALUE|SECRET_API_KEY_VALUE|SECRET\/PROJECT\/PATH|workflow\.json/);
});

test("单样本明确不足、limit省略与UTF-8字节budget严格收敛", async t => {
  const h = await harness(t);
  for (let n = 0; n < 45; n++) seedRun(h.store, h.settings.projectDirectory, makeRun(id("bottleneck-many-" + n), { workflowSteps: [directStep("provider-" + n)], createdAt: atOffset(-1) }));
  seedRun(h.store, h.settings.projectDirectory, makeRun(id("bottleneck-one"), { workflowSteps: [directStep("single")], createdAt: atOffset(-1) }), lifecycle(-1, 0, -2));
  const service = new BottleneckService({ store: h.store, loadProject: async () => h.settings.projectDirectory, now: () => new Date(atOffset(0)), metrics: () => ({}), logSnapshot: () => logSnapshot() });
  const limited = await service.report(bottleneckReportQuery.parse({ limit: 2 }));
  assert.equal(limited.groups.length, 2);
  assert.equal(limited.omission.omitted, true);
  assert.equal(limited.omission.omittedGroups, 44);
  assert.ok(limited.groups.some(group => group.provider === "direct:provider-0"));
  const singleReport = await service.report(bottleneckReportQuery.parse({ provider: "direct:single" }));
  assert.equal(singleReport.groups[0]?.queue.status, "insufficient_data");
  assert.equal(singleReport.groups[0]?.queue.p50Ms, null);
  assert.equal(singleReport.groups[0]?.queue.p95Ms, null);
  assert.equal(singleReport.groups[0]?.queue.maxMs, null);
  assert.equal(singleReport.groups[0]?.queue.samples, 1);
  assert.equal(limited.omission.bytes, Buffer.byteLength(JSON.stringify(limited), "utf8"));
  assert.ok(limited.omission.bytes <= BOTTLENECK_CONTRACT.maximumBytes);
  const contract = BOTTLENECK_CONTRACT as { maximumBytes: number };
  const originalBudget = Object.getOwnPropertyDescriptor(contract, "maximumBytes")!;
  Object.defineProperty(contract, "maximumBytes", { ...originalBudget, value: 12_000 });
  try {
    const budgeted = await service.report(bottleneckReportQuery.parse({ limit: 50 }));
    assert.equal(budgeted.limits.maximumBytes, 12_000);
    assert.ok(Buffer.byteLength(JSON.stringify(budgeted), "utf8") <= 12_000);
    assert.equal(budgeted.omission.omitted, true);
    assert.ok(budgeted.omission.omittedGroups > 0);
    assert.equal(budgeted.omission.bytes, Buffer.byteLength(JSON.stringify(budgeted), "utf8"));
  } finally {
    Object.defineProperty(contract, "maximumBytes", originalBudget);
  }
});

test("未归属provider、无效时间、stale/uncertain/retry/notification失败显式计数", async t => {
  const h = await harness(t);
  const retry = { ...makeRun(id("bottleneck-retry"), { workflowSteps: [directStep("alpha")], status: "failed", error: "MODEL_SUBMIT_UNCERTAIN" }), steps: [{ stepId: "each", name: "遍历", status: "failed" as const, items: [{ index: 0, value: null, status: "failed" as const, warnings: ["第 1 项第 1 次尝试遇到瞬时失败"] }] }] };
  seedRun(h.store, h.settings.projectDirectory, retry, [{ type: "run.queued", at: atOffset(-4) }, { type: "run.started", at: "bad-time" }, { type: "run.stale", at: atOffset(-1) }]);
  seedRun(h.store, h.settings.projectDirectory, makeRun(id("bottleneck-unattributed"), { createdAt: atOffset(-2), status: "stale" }));
  const logs = logSnapshot([
    { event: "notification.webhook_failed", fields: { events: 3, runIds: [retry.runId] } },
    { event: "notification.relay_failed", fields: { events: 1 } },
  ], 4);
  const service = new BottleneckService({ store: h.store, loadProject: async () => h.settings.projectDirectory, now: () => new Date(atOffset(0)), metrics: () => ({}), logSnapshot: () => logs });
  const report = await service.report(bottleneckReportQuery.parse({}));
  const alpha = report.groups.find(group => group.provider === "direct:alpha")!;
  const unattributed = report.groups.find(group => group.provider === "unattributed")!;
  assert.equal(alpha.counts.failed, 1);
  assert.equal(alpha.counts.stale, 0);
  assert.equal(alpha.counts.uncertain, 1);
  assert.equal(alpha.counts.retries, 1);
  assert.equal(alpha.counts.notificationDeliveryFailures, 1);
  assert.equal(alpha.coverage.invalidTimestamp, 1);
  assert.equal(unattributed.counts.stale, 1);
  assert.equal(report.coverage.excluded.missingProviderAttribution, 1);
  assert.deepEqual(report.notificationDelivery, { failedMessages: 2, failedEvents: 4, unattributedMessages: 1, processBufferDropped: 4 });
});

test("只有扫描到上限且还有下一页才标记截断（999/1000/1001）", async t => {
  const store = new SqliteStore(":memory:");
  t.after(() => store.close());
  const project = "scan-cap-fixture";
  const service = new BottleneckService({ store, loadProject: async () => project, now: () => new Date(atOffset(0)), metrics: () => ({}) });
  const query = bottleneckReportQuery.parse({ windowHours: 24 });
  const observations = [];
  let inserted = 0;
  for (const total of [999, 1000, 1001]) {
    while (inserted < total) {
      store.importRun(project, makeRun(id("scan-cap-" + ++inserted), { createdAt: atOffset(-1) }));
    }
    const { coverage, totals } = await service.report(query);
    observations.push([total, coverage.runsScanned, totals.runsObserved, coverage.scanCapReached]);
  }
  assert.deepEqual(observations, [
    [999, 999, 999, false],
    [1000, 1000, 1000, false],
    [1001, 1000, 1000, true],
  ]);
});
