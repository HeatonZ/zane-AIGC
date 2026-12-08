import { SqliteStore } from "../storage/sqliteStore.js";
import { prepareRunArtifacts } from "../artifacts/runArtifacts.js";
import { writeJsonFile } from "../storage/jsonFileStore.js";
import assert from "node:assert/strict";
import test from "node:test";
import { readFile, writeFile, mkdir, unlink } from "node:fs/promises";
import path from "node:path";
import { harness, workflow, submission, until, deferred, id, temporaryDirectory } from "../testing/testSupport.js";
import { waitForAbortable } from "../execution/cancellation.js";
import { ResourceQueues } from "../execution/resourceQueue.js";
import { externalizeRuntimeValue, resolveWorkflowReference } from "../domain/workflowValues.js";
import { RunService } from "./runService.js";
import { ExecutorRegistry } from "../execution/executorRegistry.js";
import { HttpError } from "../errors.js";
import { systemLogBuffer } from "../observability/logger.js";
import { LlmOutputParseError } from "../execution/llmOutput.js";

function assertStepTiming(step: { status: string; startedAt?: string; finishedAt?: string; durationMs?: number }, status: string) {
  assert.equal(step.status, status);
  assert.ok(step.startedAt && Number.isFinite(Date.parse(step.startedAt)), "应保存实际开始时间");
  assert.ok(step.finishedAt && Number.isFinite(Date.parse(step.finishedAt)), "结束步骤应保存实际结束时间");
  assert.ok(Number.isFinite(step.durationMs) && step.durationMs! >= 0, "结束步骤应保存非负用时");
}

test("后台执行成功：事件与 JSON 归档在 wait 返回前完成", async (t) => {
  const { service, settings, store } = await harness(t);
  await service.start();
  const run = await service.submit(submission(id("success")));
  assert.equal(run.status, "queued");
  const result = await service.wait(settings.projectDirectory, run.runId);
  assert.equal(result.status, "completed");
  assert.equal(result.outputs[0].value, "ok");
  assert.equal(JSON.parse(await readFile(result.artifacts.runtime, "utf8")).status, "completed");
  assert.equal(JSON.parse(await readFile(result.artifacts.output, "utf8")).status, "completed");
  assertStepTiming(result.steps[0]!, "completed");
  const persisted = store.getRun(settings.projectDirectory, run.runId)!;
  assert.equal(persisted.steps[0]?.startedAt, result.steps[0]?.startedAt);
  assert.equal(persisted.steps[0]?.finishedAt, result.steps[0]?.finishedAt);
  assert.equal(persisted.steps[0]?.durationMs, result.steps[0]?.durationMs);
  const events = store.events(settings.projectDirectory, run.runId);
  assert.deepEqual(events.map((event) => event.sequence), events.map((_, index) => index + 1));
  assert.ok(events.some((event) => event.type === "step.completed"));
  assert.equal(events.at(-1)?.type, "run.completed");
});

test("步骤生命周期同时写入进程内日志，按 runId 过滤能看到每一步", async (t) => {
  // 管理端日志页按 runId 过滤时，只有 run.queued/run.completed 无法看出执行过程；
  // 步骤事件是观察面（不参与状态机），但缺少它日志页对一次运行几乎没有信息量。
  const { service, settings } = await harness(t);
  await service.start();
  const run = await service.submit(submission(id("step-logs")));
  await service.wait(settings.projectDirectory, run.runId);
  const entries = systemLogBuffer.snapshot().entries.filter((entry) => (entry.fields as { runId?: string }).runId === run.runId);
  const stepEvents = entries.filter((entry) => entry.event.startsWith("step.")).map((entry) => entry.event);
  assert.ok(stepEvents.includes("step.started"), "应记录步骤开始：" + stepEvents.join(","));
  assert.ok(stepEvents.includes("step.completed"), "应记录步骤结束：" + stepEvents.join(","));
  const started = entries.find((entry) => entry.event === "step.started")!;
  assert.equal(started.fields.stepName, "第一步");
  // 日志按 runId 聚合时也必须带上场景，页面才能同时显示运行与场景。
  assert.ok(entries.some((entry) => entry.event === "run.queued" && entry.fields.sceneId === "test-scene"));
});

test("失败后断点续跑只调用未完成步骤", async (t) => {
  const calls: string[] = [];
  let fail = true;
  const { service, settings } = await harness(t, { executor: { kind: "fake", async execute({ step, stepValues }) {
    calls.push(step.id);
    if (step.id === "second" && fail) throw new Error("模拟上游失败");
    return { value: step.id === "first" ? "first-output" : stepValues.get("first")!.value };
  } } });
  await service.start();
  const definition = workflow([{ id: "first", name: "一", kind: "fake", outputs: [{ key: "value", type: "text" }] }, { id: "second", name: "二", kind: "fake", outputs: [{ key: "value", type: "text" }] }]);
  await service.submit(submission(id("failure"), definition));
  const failed = await service.wait(settings.projectDirectory, id("failure"));
  assert.equal(failed.status, "failed");
  assert.match(failed.error!, /模拟上游失败/);
  assertStepTiming(failed.steps[0]!, "completed");
  assertStepTiming(failed.steps[1]!, "failed");
  fail = false;
  await service.submit({ ...submission(id("continued"), definition), resumeFromRunId: id("failure") });
  const continued = await service.wait(settings.projectDirectory, id("continued"));
  assert.equal(continued.status, "completed");
  assert.equal(continued.outputs[0].value, "first-output");
  assert.deepEqual(calls, ["first", "second", "second"]);
  await assert.rejects(service.submit({ ...submission(id("invalid-resume"), definition), resumeFromRunId: id("continued") }), (error) => error instanceof HttpError && error.status === 409);
});

test("取消排队和执行中任务，不突破 worker 并发上限", async (t) => {
  const gate = deferred<void>();
  let entered = false;
  let calls = 0;
  const { service, settings } = await harness(t, { executor: { kind: "fake", async execute({ signal }) {
    ++calls; entered = true; await waitForAbortable(gate.promise, signal); return { value: "never" };
  } } });
  await service.start();
  await service.submit(submission(id("active")));
  await until(() => entered);
  await service.submit(submission(id("pending")));
  assert.equal(service.metrics().active, 1);
  assert.equal((await service.cancel(settings.projectDirectory, id("pending"))).status, "cancelled");
  await service.cancel(settings.projectDirectory, id("active"));
  const cancelled = await service.wait(settings.projectDirectory, id("active"));
  assert.equal(cancelled.status, "cancelled");
  assertStepTiming(cancelled.steps[0]!, "cancelled");
  assert.equal((await service.getRun(settings.projectDirectory, id("pending")))?.status, "cancelled");
  assert.equal(calls, 1);
});

test("取消 getRun 与 worker 认领之间的竞争不会遗留执行中的任务", async (t) => {
  const { service, settings } = await harness(t, { executor: { kind: "fake", async execute({ signal }) { await waitForAbortable(new Promise(() => {}), signal); return {}; } } });
  await service.submit(submission(id("cancel-race")));
  const original = service.getRun.bind(service);
  let intercept = true;
  service.getRun = async (...args) => {
    const old = await original(...args);
    if (intercept) { intercept = false; await service.start(); }
    return old;
  };
  await service.cancel(settings.projectDirectory, id("cancel-race"));
  assert.equal((await service.wait(settings.projectDirectory, id("cancel-race"))).status, "cancelled");
  await until(() => service.metrics().active === 0);
});

test("客户端停止等待不会取消后台任务", async (t) => {
  const gate = deferred<void>();
  const { service, settings } = await harness(t, { executor: { kind: "fake", async execute() { await gate.promise; return { value: "done" }; } } });
  await service.start();
  await service.submit(submission(id("detached")));
  const waiter = new AbortController();
  const waiting = service.wait(settings.projectDirectory, id("detached"), waiter.signal);
  waiter.abort(new Error("页面已关闭"));
  await assert.rejects(waiting, /页面已关闭/);
  gate.resolve();
  assert.equal((await service.wait(settings.projectDirectory, id("detached"))).status, "completed");
});

test("相同运行 ID 并发提交只有一次成功", async (t) => {
  const { service, store, settings } = await harness(t);
  const results = await Promise.allSettled([service.submit(submission(id("duplicate"))), service.submit(submission(id("duplicate")))]);
  assert.equal(results.filter((result) => result.status === "fulfilled").length, 1);
  assert.ok(results.some((result) => result.status === "rejected" && result.reason.status === 409));
  assert.equal(store.listRuns(settings.projectDirectory).runs.length, 1);
});

test("重启按 FIFO 恢复排队任务，执行中的旧任务只标记 stale", async (t) => {
  const { service, store, settings, executors } = await harness(t);
  const running = await service.submit(submission(id("interrupted")));
  const queued = await service.submit(submission(id("recoverable")));
  store.saveRun(settings.projectDirectory, { ...running, status: "running" }, [{ type: "run.started" }]);
  await service.shutdown(0);
  const recovered = new RunService({ store, executors, loadSettings: async () => settings });
  t.after(() => recovered.shutdown(100));
  await recovered.start();
  assert.equal((await recovered.getRun(settings.projectDirectory, running.runId))?.status, "stale");
  assert.equal((await recovered.wait(settings.projectDirectory, queued.runId)).status, "completed");
});

test("逐项执行保留失败项并按 continue 聚合结果", async (t) => {
  let failSecond = true;
  const calls: number[] = [];
  const { service, settings } = await harness(t, { executor: { kind: "fake", async execute({ inputValues }) {
    const item = inputValues["iteration.item"];
    calls.push(item as number);
    if (item === 2 && failSecond) throw new Error("第二项失败");
    return { value: item };
  } } });
  await service.start();
  const definition = workflow([{ id: "loop", name: "逐项", kind: "fake", execution: { mode: "for_each", sourceRef: "input.items", onError: "continue" }, outputs: [{ key: "value", type: "json" }] }]);
  definition.inputs = [{ key: "items", type: "json", required: true }];
  definition.outputs[0].type = "json";
  await service.submit(submission(id("iteration"), definition, { items: [1, 2, 3] }));
  const result = await service.wait(settings.projectDirectory, id("iteration"));
  assert.equal(result.status, "completed");
  assert.deepEqual(result.steps[0].items?.map((item) => item.status), ["completed", "failed", "completed"]);
  assertStepTiming(result.steps[0]!, "completed_with_errors");
  for (const item of result.steps[0]!.items!) assertStepTiming(item, item.status);
  assert.deepEqual(result.steps[0].outputs?.value, [1, null, 3]);

  failSecond = false;
  await service.submit({ ...submission(id("iteration-rerun"), definition, { items: [1, 2, 3] }), rerunFromRunId: id("iteration"), rerunRequest: { rerunSteps: [{ stepId: "loop", itemIndexes: [1] }] } });
  const rerun = await service.wait(settings.projectDirectory, id("iteration-rerun"));
  assert.equal(rerun.status, "completed");
  assert.deepEqual(rerun.steps[0].items?.map((item) => item.status), ["completed", "completed", "completed"]);
  assert.deepEqual(rerun.steps[0].outputs?.value, [1, 2, 3]);
  assert.deepEqual(rerun.outputs[0]?.value, [1, 2, 3]);
  assert.deepEqual(calls, [1, 2, 3, 2]);
  assert.ok(rerun.steps[0].items?.filter((item) => item.index !== 1).every((item) => item.reusedFromRunId === id("iteration")));
});

test("onError continue 部分成功：运行完成且下游可消费成功项", async (t) => {
  const calls: string[] = [];
  const { service, settings } = await harness(t, { executor: { kind: "fake", async execute({ step, inputValues, stepValues }) {
    calls.push(step.id);
    if (step.id === "loop") {
      const item = inputValues["iteration.item"] as number;
      if (item === 2) throw new Error("第二项失败");
      return { value: item };
    }
    return { value: (stepValues.get("loop")!.value as Array<number | null>).filter((value) => value !== null).join(",") };
  } } });
  await service.start();
  const definition = workflow([
    { id: "loop", name: "逐项", kind: "fake", execution: { mode: "for_each", sourceRef: "input.items", onError: "continue" }, outputs: [{ key: "value", type: "json" }] },
    { id: "after", name: "下游", kind: "fake", inputs: [{ key: "values", sourceRef: "step.loop.outputs.value" }], outputs: [{ key: "value", type: "text" }] },
  ]);
  definition.inputs = [{ key: "items", type: "json", required: true }];
  definition.outputs = [{ key: "result", type: "json", sourceRef: "step.after.outputs.value" }];
  await service.submit(submission(id("partial-success"), definition, { items: [1, 2, 3] }));
  const result = await service.wait(settings.projectDirectory, id("partial-success"));
  assert.equal(result.status, "completed");
  assert.equal(result.steps[0].status, "completed_with_errors");
  assert.match(result.steps[0].message!, /第二项失败/);
  assert.deepEqual(result.steps[0].items?.map((item) => item.status), ["completed", "failed", "completed"]);
  assert.equal(result.steps[1].status, "completed");
  assert.equal(result.outputs[0].value, "1,3");
  assert.deepEqual(calls, ["loop", "loop", "loop", "after"]);
});

test("onError continue 全部失败仍判整步失败", async (t) => {
  const { service, settings } = await harness(t, { executor: { kind: "fake", async execute() { throw new Error("全部失败"); } } });
  await service.start();
  const definition = workflow([{ id: "loop", name: "逐项", kind: "fake", execution: { mode: "for_each", sourceRef: "input.items", onError: "continue" }, outputs: [{ key: "value", type: "json" }] }]);
  definition.inputs = [{ key: "items", type: "json", required: true }];
  await service.submit(submission(id("all-items-failed"), definition, { items: [1, 2] }));
  const result = await service.wait(settings.projectDirectory, id("all-items-failed"));
  assert.equal(result.status, "failed");
  assert.equal(result.steps[0].status, "failed");
  assert.deepEqual(result.steps[0].items?.map((item) => item.status), ["failed", "failed"]);
});

test("增量 checkpoint 只重写变化步骤的 run_steps 行", (t) => {
  const store = new SqliteStore(":memory:");
  t.after(() => store.close());
  const project = "project";
  const run = {
    runId: id("incremental"), sceneId: "test-scene", workflowName: "基础测试", status: "running",
    createdAt: "2026-01-01T00:00:00.000Z", startedAt: "2026-01-01T00:00:00.000Z",
    steps: [
      { stepId: "a", name: "A", status: "completed" },
      { stepId: "b", name: "B", status: "running" },
    ],
    outputs: [], inputValues: {},
    workflow: { sceneId: "test-scene", name: "基础测试", inputs: [], steps: [], outputs: [] },
  } as unknown as import("../domain/types.js").RunRecord;
  store.createRun(project, run, { runId: run.runId });
  const rows = () => (store as unknown as { database: import("node:sqlite").DatabaseSync }).database
    .prepare("SELECT step_id, status, snapshot_json FROM run_steps WHERE project_directory=? AND run_id=? ORDER BY step_id").all(project, run.runId) as Array<{ step_id: string; status: string; snapshot_json: string }>;
  assert.deepEqual(rows().map((row) => [row.step_id, row.status]), [["a", "completed"], ["b", "running"]]);
  const next = { ...run, steps: [
    { stepId: "a", name: "A", status: "completed" },
    { stepId: "b", name: "B", status: "completed", outputs: { value: "done" } },
  ] } as unknown as import("../domain/types.js").RunRecord;
  store.saveRun(project, next, [{ type: "step.completed", stepId: "b" }], { changedStepIds: new Set(["b"]) });
  const updated = rows();
  assert.deepEqual(updated.map((row) => [row.step_id, row.status]), [["a", "completed"], ["b", "completed"]]);
  // 未变化的步骤保留原行内容；权威快照始终完整。
  assert.equal(JSON.parse(updated.find((row) => row.step_id === "a")!.snapshot_json).name, "A");
  assert.equal(store.getRun(project, run.runId)?.steps[1]?.outputs?.value, "done");
});

test("逐项执行按最大并行数运行并保持结果顺序", async (t) => {
  // 用屏障探测真实并发，不用短定时：Windows CI 的运行时落盘可能比 20ms 更慢，
  // 会让两个执行器先后进入，把并发断言变成对机器速度的赌博。
  let active = 0;
  let peak = 0;
  let release!: () => void;
  const bothInFlight = new Promise<void>((resolve) => { release = resolve; });
  const { service, settings } = await harness(t, { executor: { kind: "fake", async execute({ inputValues }) {
    const item = inputValues["iteration.item"] as number;
    active += 1;
    peak = Math.max(peak, active);
    if (active >= 2) release();
    let timeout: NodeJS.Timeout | undefined;
    try {
      await Promise.race([
        bothInFlight,
        new Promise((_resolve, reject) => { timeout = setTimeout(() => reject(new Error(`并发未达到 2：实际最多 ${peak}`)), 4000); }),
      ]);
      return { value: item };
    } finally {
      // 屏障先满足时也要清掉失败分支的定时器，否则 4s 句柄会把测试进程拖住。
      if (timeout) clearTimeout(timeout);
      active -= 1;
    }
  } } });
  await service.start();
  const definition = workflow([{ id: "loop", name: "并行逐项", kind: "fake", execution: { mode: "for_each", sourceRef: "input.items", onError: "continue", maxConcurrency: 2 }, outputs: [{ key: "value", type: "json" }] }]);
  definition.inputs = [{ key: "items", type: "json", required: true }];
  definition.outputs[0].type = "json";
  const timeoutBaseline = process.getActiveResourcesInfo().filter((resource) => resource === "Timeout").length;
  await service.submit(submission(id("iteration-parallel"), definition, { items: [1, 2, 3, 4] }));
  const result = await service.wait(settings.projectDirectory, id("iteration-parallel"));
  assert.equal(result.status, "completed");
  assert.equal(peak, 2);
  assert.deepEqual(result.steps[0].items?.map((item) => item.index), [0, 1, 2, 3]);
  assert.deepEqual(result.steps[0].outputs?.value, [1, 2, 3, 4]);
  assert.equal(
    process.getActiveResourcesInfo().filter((resource) => resource === "Timeout").length,
    timeoutBaseline,
    "并发屏障的失败超时必须随执行结束清理，不能留下 4s 定时器",
  );
});

test("服务重启后逐项执行从断点继续，复用已完成项并重试中断项", async (t) => {
  let holdSecond = true;
  const enteredSecond = deferred<void>();
  const release = deferred<void>();
  const calls: number[] = [];
  const { service, settings, store, executors } = await harness(t, { executor: { kind: "fake", async execute({ inputValues, signal }) {
    const item = inputValues["iteration.item"] as number;
    calls.push(item);
    if (item === 2 && holdSecond) {
      holdSecond = false;
      enteredSecond.resolve();
      await waitForAbortable(release.promise, signal);
    }
    return { value: item };
  } } });
  await service.start();
  const definition = workflow([{ id: "loop", name: "逐项", kind: "fake", execution: { mode: "for_each", sourceRef: "input.items", onError: "continue" }, outputs: [{ key: "value", type: "json" }] }]);
  definition.inputs = [{ key: "items", type: "json", required: true }];
  definition.outputs[0].type = "json";
  await service.submit(submission(id("interrupted-iteration"), definition, { items: [1, 2, 3] }));
  await enteredSecond.promise;
  await service.shutdown(0);

  const stale = store.getRun(settings.projectDirectory, id("interrupted-iteration"));
  assert.equal(stale?.status, "stale");
  assert.deepEqual(stale?.steps[0]?.items?.map((item) => item.status), ["completed", "cancelled"]);

  const recovered = new RunService({ store, executors, loadSettings: async () => settings });
  t.after(() => recovered.shutdown(100));
  await recovered.start();
  await recovered.submit({ ...submission(id("continued-iteration"), definition), resumeFromRunId: id("interrupted-iteration") });
  const resumed = await recovered.wait(settings.projectDirectory, id("continued-iteration"));
  assert.equal(resumed.status, "completed");
  assert.deepEqual(resumed.steps[0]?.items?.map((item) => item.status), ["completed", "completed", "completed"]);
  assert.deepEqual(resumed.outputs[0]?.value, [1, 2, 3]);
  assert.deepEqual(calls, [1, 2, 2, 3]);
  await recovered.shutdown(100);
});

test("条件不满足时跳过步骤，旧单媒体输入归一化为列表", async (t) => {
  let calls = 0;
  const { service, settings } = await harness(t, { executor: { kind: "fake", async execute({ inputValues }) {
    ++calls;
    assert.deepEqual(externalizeRuntimeValue(inputValues.picture), ["data:image/png;base64,AQ=="]);
    return { result: false, value: "first" };
  } } });
  await service.start();
  const definition = workflow([{ id: "condition", name: "条件", kind: "fake", outputs: [{ key: "result", type: "boolean" }] }, { id: "branch", name: "分支", kind: "fake", runCondition: { conditionStepId: "condition", expectedResult: true }, outputs: [{ key: "value", type: "text" }] }]);
  definition.inputs = [{ key: "picture", type: "image", required: true }];
  await service.submit(submission(id("conditional"), definition, { picture: "data:image/png;base64,AQ==" }));
  const result = await service.wait(settings.projectDirectory, id("conditional"));
  assert.equal(result.status, "completed");
  assert.equal(result.steps[1].status, "skipped");
  assert.equal(calls, 1);
});

test("畸形嵌套请求返回 400，不创建运行目录", async (t) => {
  const { service } = await harness(t);
  for (const patch of [{ inputs: [null] }, { comfyui: { workflowFile: "file", bindings: {} } }, { outputs: [null] }, { control: { type: "condition", match: "all", rules: null } }]) {
    const definition = workflow([{ id: "bad", name: "坏步骤", kind: "fake", ...patch } as never]);
    await assert.rejects(service.submit(submission(id("malformed"), definition)), (error) => error instanceof HttpError && error.status === 400);
  }
});

test("损坏的旧运行不会阻止正常记录迁移和分页", async (t) => {
  const { service, settings } = await harness(t);
  const run = await service.submit(submission(id("legacy-good")));
  const folder = path.join(settings.projectDirectory, ".zane", "runs", id("legacy-bad"));
  await mkdir(folder); await writeFile(path.join(folder, "runtime.json"), "{broken");
  const paths = await prepareRunArtifacts(settings, id("legacy-imported"), workflow(), {}, "2026-09-29T00:00:00.000Z");
  await writeJsonFile(paths.runtime, { status: "completed", sceneId: "test-scene", startedAt: "2026-09-29T00:00:00.000Z", steps: [] });
  await writeJsonFile(paths.output, { status: "completed", steps: [], outputs: [] });
  const page = await service.listRuns(settings.projectDirectory, { limit: 10 });
  assert.ok(page.runs.some((item) => item.runId === run.runId));
  assert.equal(page.runs.find((item) => item.runId === id("legacy-imported"))?.status, "completed");
});

test("按资源隔离队列：同地址串行，不同地址可并发，取消等待不会阻塞后续", async () => {
  const queues = new ResourceQueues(); const gate = deferred<void>(); const order: string[] = [];
  const first = queues.run("http://gpu-one/", async () => { order.push("one"); await gate.promise; });
  const controller = new AbortController();
  const cancelled = queues.run("http://gpu-one", async () => { order.push("should-not-run"); }, controller.signal);
  const last = queues.run("http://gpu-one", async () => { order.push("last"); });
  controller.abort(); await assert.rejects(cancelled);
  await queues.run("http://gpu-two", async () => { order.push("two"); });
  assert.deepEqual(order, ["one", "two"]);
  gate.resolve(); await Promise.all([first, last]);
  assert.deepEqual(order, ["one", "two", "last"]);
});

test("资源队列按请求的最大并行数放行同地址任务", async () => {
  const queues = new ResourceQueues();
  let active = 0;
  let peak = 0;
  await Promise.all(Array.from({ length: 4 }, () => queues.run("http://gpu-parallel/", async () => {
    active += 1;
    peak = Math.max(peak, active);
    await new Promise((resolve) => setTimeout(resolve, 5));
    active -= 1;
  }, undefined, 2)));
  assert.equal(peak, 2);
});

test("引用与 JSON 路径解析维持原有执行语义", () => {
  assert.deepEqual(resolveWorkflowReference("input.plan.rows[0].name", { plan: { rows: [{ name: "镜头" }] } }, new Map()), "镜头");
});

test("关闭服务中断活动任务为 stale，不丢弃未开始的持久化队列", async (t) => {
  let entered = false;
  const { service, settings, store } = await harness(t, { executor: { kind: "fake", async execute({ signal }) {
    entered = true; await waitForAbortable(new Promise(() => {}), signal); return {};
  } } });
  await service.start();
  await service.submit(submission(id("shutdown-active")));
  await until(() => entered);
  await service.submit(submission(id("shutdown-queued")));
  await service.shutdown(0);
  assert.equal(store.getRun(settings.projectDirectory, id("shutdown-active"))?.status, "stale");
  assert.equal(store.getRun(settings.projectDirectory, id("shutdown-queued"))?.status, "queued");
  await assert.rejects(service.submit(submission(id("after-shutdown"))), (error) => error instanceof HttpError && error.status === 503);
});

test("坏的进度订阅者不会使任务失败", async (t) => {
  const { service, settings } = await harness(t);
  await service.start();
  await service.submit(submission(id("bad-listener")));
  const off = service.subscribe(settings.projectDirectory, id("bad-listener"), () => { throw new Error("bad subscriber"); });
  assert.equal((await service.wait(settings.projectDirectory, id("bad-listener"))).status, "completed");
  off(); assert.equal(service.metrics().subscribers, 0);
});


test("关闭之后才返回的提交准备，不访问已关闭的 SQLite", async () => {
  const store = new SqliteStore(":memory:");
  const settings = deferred<import("../domain/types.js").SavedSettings>();
  const service = new RunService({ store, executors: new (await import("../execution/executorRegistry.js")).ExecutorRegistry(), loadSettings: () => settings.promise });
  const submitting = service.submit(submission(id("late-preparation")));
  await service.shutdown(0);
  store.close();
  settings.resolve({ projectDirectory: "", comfyuiBaseUrl: "", workflowTimeoutMinutes: 1 });
  await assert.rejects(submitting, (error) => error instanceof HttpError && error.status === 503);
});


test("排队的单项修订跨 SQLite 重开恢复，保留参数和复用范围且不修改源版本", async (t) => {
  let service: RunService | undefined;
  let store: SqliteStore | undefined;
  const root = await temporaryDirectory(t, async () => { await service?.shutdown(100); store?.close(); });
  const projectDirectory = path.join(root, "project"); await mkdir(projectDirectory);
  const settings = { projectDirectory, comfyuiBaseUrl: "http://127.0.0.1:1", workflowTimeoutMinutes: 1 };
  const calls: { step: string; value?: string; prompt?: string }[] = [];
  let blocking = false;
  const executors = new ExecutorRegistry().register({ kind: "fake", async execute(context) {
    if (context.step.id === "blocker") {
      blocking = true;
      await waitForAbortable(new Promise(() => {}), context.signal);
    }
    calls.push({ step: context.step.id, value: context.inputValues["iteration.item"] as string | undefined, prompt: context.step.promptTemplate });
    return { value: context.step.id === "loop" ? String(context.inputValues["iteration.item"]) + (context.step.promptTemplate ?? "") : "independent" };
  } });
  const database = path.join(root, "metadata.db");
  store = new SqliteStore(database);
  service = new RunService({ store, executors, loadSettings: async () => settings });
  await service.start();
  const definition = workflow([
    { id: "loop", name: "逐项", kind: "fake", outputs: [{ key: "value", type: "text" }], execution: { mode: "for_each", sourceRef: "input.items" } },
    { id: "independent", name: "独立", kind: "fake", outputs: [{ key: "value", type: "text" }] },
  ]);
  definition.inputs = [{ key: "items", type: "json", required: true }];
  definition.outputs = [{ key: "result", type: "json", sourceRef: "step.loop.outputs.value" }];
  const initial = await service.submit(submission(id("queued-rerun-source"), definition, { items: ["a", "b", "c"] }));
  const original = await service.wait(projectDirectory, initial.runId);
  const originalSnapshot = structuredClone(original);
  await service.submit(submission(id("queued-rerun-blocker"), workflow([{ id: "blocker", name: "占用 worker", kind: "fake", outputs: [{ key: "value", type: "text" }] }])));
  await until(() => blocking);
  const revision = await service.submit({ ...submission(id("queued-rerun-revision"), original.workflow, original.inputValues), rerunFromRunId: original.runId, rerunRequest: { stepOverrides: [{ stepId: "loop", itemIndex: 1, promptTemplate: "-v2" }] } });
  assert.equal(store.getRun(projectDirectory, revision.runId)?.status, "queued");
  await service.shutdown(0); store.close();
  calls.length = 0;
  store = new SqliteStore(database);
  service = new RunService({ store, executors, loadSettings: async () => settings });
  await service.start();
  const result = await service.wait(projectDirectory, revision.runId);
  assert.equal(result.status, "completed");
  assert.equal(result.rerunFromRunId, original.runId);
  assert.deepEqual(result.outputs[0].value, ["a", "b-v2", "c"]);
  assert.deepEqual(calls, [{ step: "loop", value: "b", prompt: "-v2" }]);
  assert.equal(result.steps[0].items?.[1].stepSnapshot?.promptTemplate, "-v2");
  assert.equal(result.steps[0].items?.[0].reusedFromRunId, original.runId);
  assert.equal(result.steps[1].reusedFromRunId, original.runId);
  assert.deepEqual(store.getRun(projectDirectory, original.runId), originalSnapshot);
});


test("替换单项本地图片会归档到新版本并重建聚合，源文件移除后下游仍可读取", async (t) => {
  const calls: string[] = [];
  const h = await harness(t, { executor: { kind: "fake", async execute(context): Promise<Record<string, import("../domain/types.js").JsonValue>> {
    calls.push(context.step.id);
    if (context.step.id === "images") return { images: [context.inputValues["iteration.item"]] };
    const images = externalizeRuntimeValue(context.stepValues.get("images")!.images) as string[];
    return { value: (await Promise.all(images.map((filename) => readFile(filename, "utf8")))).join("|") };
  } } });
  const first = path.join(h.root, "first.png"), second = path.join(h.root, "second.png"), replacement = path.join(h.root, "replacement.png");
  await writeFile(first, "OLD_A"); await writeFile(second, "OLD_B"); await writeFile(replacement, "NEW_B");
  const definition = workflow([
    { id: "images", name: "生成图", kind: "fake", inputs: [], outputs: [{ key: "images", type: "image_list" }], execution: { mode: "for_each", sourceRef: "input.items" } },
    { id: "read", name: "下游", kind: "fake", inputs: [{ key: "images", sourceRef: "step.images.outputs.images" }], outputs: [{ key: "value", type: "text" }] },
  ]);
  definition.inputs = [{ key: "items", type: "json", required: true }];
  await h.service.start();
  const queued = await h.service.submit({ workflow: definition, inputValues: { items: [first, second] } });
  const original = await h.service.wait(h.settings.projectDirectory, queued.runId);
  assert.equal(original.outputs[0].value, "OLD_A|OLD_B"); calls.length = 0;
  const revised = await h.service.submit({ workflow: original.workflow, inputValues: original.inputValues, rerunFromRunId: original.runId, rerunRequest: { outputOverrides: [{ stepId: "images", itemIndex: 1, outputs: { images: [{ path: replacement }] } }] } });
  await unlink(replacement);
  const result = await h.service.wait(h.settings.projectDirectory, revised.runId);
  assert.equal(result.status, "completed"); assert.equal(result.outputs[0].value, "OLD_A|NEW_B");
  assert.deepEqual(calls, ["read"]);
  const stored = result.steps[0].items?.[1].outputs?.images as string[];
  assert.ok(stored[0].startsWith(result.artifacts.directory)); assert.equal(await readFile(stored[0], "utf8"), "NEW_B");
  assert.deepEqual(h.store.getRun(h.settings.projectDirectory, original.runId), original);
});

test("非阻断警告先持久化并去重；单步成功复用及上游失败均保留警告", async t => {
  const gate = deferred<void>();
  let warned = false;
  let firstCalls = 0;
  let fail = true;
  const { service, settings, store } = await harness(t, { executor: { kind: "fake", async execute({ step, warn }) {
    await warn?.(`${step.id} 格式建议`);
    await warn?.(`${step.id} 格式建议`);
    if (step.id === "first") { firstCalls++; warned = true; await gate.promise; }
    if (step.id === "second" && fail) throw new Error("上游不可用，与提示词格式无关");
    return { value: "ok" };
  } } });
  await service.start();
  const definition = workflow([
    { id: "first", name: "第一步", kind: "fake", outputs: [{ key: "value", type: "text" }] },
    { id: "second", name: "第二步", kind: "fake", outputs: [{ key: "value", type: "text" }] },
  ]);
  const initial = await service.submit(submission(id("warning-failed"), definition));
  t.after(() => gate.resolve());
  await until(() => warned);
  const checkpoint = await service.getRun(settings.projectDirectory, initial.runId);
  assert.equal(checkpoint?.status, "running");
  assert.deepEqual(checkpoint?.steps[0].warnings, ["first 格式建议"]);
  gate.resolve();
  const failed = await service.wait(settings.projectDirectory, initial.runId);
  assert.equal(failed.status, "failed");
  assert.deepEqual(failed.steps.map(step => step.warnings), [["first 格式建议"], ["second 格式建议"]]);
  assert.match(failed.error!, /上游不可用/);
  assert.doesNotMatch(failed.error!, /格式建议/);
  assert.deepEqual(JSON.parse(await readFile(failed.artifacts.runtime, "utf8")).steps[1].warnings, ["second 格式建议"]);
  fail = false;
  const resumed = await service.submit({ ...submission(id("warning-resumed"), definition), resumeFromRunId: initial.runId });
  const done = await service.wait(settings.projectDirectory, resumed.runId);
  assert.equal(done.status, "completed");
  assert.equal(firstCalls, 1);
  assert.deepEqual(done.steps.map(step => step.warnings), [["first 格式建议"], ["second 格式建议"]]);
  assert.deepEqual(store.getRun(settings.projectDirectory, done.runId)?.steps[0].warnings, ["first 格式建议"]);
});

test("运行事件旁路：接收事件与运行快照、抛错不影响执行、未接线时行为不变", async (t) => {
  const observed: Array<{ type: string; status: string; runId: string }> = [];
  let fail = false;
  const store = new SqliteStore(":memory:");
  const root = await temporaryDirectory(t, () => store.close());
  const projectDirectory = path.join(root, "project"); await mkdir(projectDirectory);
  const settings = { projectDirectory, comfyuiBaseUrl: "http://127.0.0.1:1", workflowTimeoutMinutes: 1 };
  const executors = new ExecutorRegistry().register({ kind: "fake", async execute() { return { value: "ok" }; } });
  const service = new RunService({
    store, executors, loadSettings: async () => settings, maxActiveRuns: 1,
    observeEvents: (run, events) => {
      if (fail) throw new Error("observer failure");
      for (const event of events) observed.push({ type: event.type, status: run.status, runId: run.runId });
    },
  });
  t.after(() => service.shutdown(100));
  await service.start();
  const run = await service.submit(submission(id("observed")));
  assert.equal((await service.wait(settings.projectDirectory, run.runId)).status, "completed");
  // 排队、开始、完成都在旁路里出现，且状态取当次持久化的运行快照。
  const types = observed.map(item => item.type);
  for (const type of ["run.queued", "run.started", "run.completed"]) assert.ok(types.includes(type), type + " 未进入旁路");
  assert.equal(observed.find(item => item.type === "run.completed")?.status, "completed");
  assert.ok(observed.every(item => item.runId === run.runId));

  // 旁路抛错只记日志，运行照常完成。
  fail = true;
  const failing = await service.submit(submission(id("observer-fails")));
  assert.equal((await service.wait(settings.projectDirectory, failing.runId)).status, "completed");
});

test("步骤级调度：两条混合运行同时进入通用步骤，第二条只在 GPU 步骤处等待", async t => {
  const promptStarted: string[] = [];
  const gpuEntered: string[] = [];
  const gpuRelease = deferred<void>();
  const definition = workflow([
    { id: "prompt", name: "提示词", kind: "fake", outputs: [{ key: "value", type: "text" }] },
    { id: "generate", name: "生图", kind: "fake", comfyui: { workflowFile: "generate.json" }, outputs: [{ key: "value", type: "text" }], inputs: [{ key: "prompt", sourceRef: "step.prompt.outputs.value" }] },
  ]);
  const h = await harness(t, {
    maxActiveRuns: 1,
    getConcurrencyLimits: () => ({ maxActiveRuns: 1, generalMaxActiveRuns: 4 }),
    executor: { kind: "fake", async execute({ step, runId, signal }) {
      if (step.id === "prompt") { promptStarted.push(runId); return { value: "prepared" }; }
      gpuEntered.push(runId);
      await waitForAbortable(gpuRelease.promise, signal);
      return { value: "image" };
    } },
  });
  await h.service.start();
  const first = await h.service.submit(submission(id("step-level-first"), definition));
  const second = await h.service.submit(submission(id("step-level-second"), definition));
  await until(() => promptStarted.length === 2 && gpuEntered.length === 1);
  const secondRunning = await h.service.getRun(h.settings.projectDirectory, second.runId);
  assert.equal(secondRunning?.status, "running");
  assert.equal(secondRunning?.steps.at(-1)?.stepId, "prompt");
  assert.deepEqual(promptStarted, [first.runId, second.runId]);
  assert.deepEqual(gpuEntered, [first.runId]);
  gpuRelease.resolve();
  await Promise.all([h.service.wait(h.settings.projectDirectory, first.runId), h.service.wait(h.settings.projectDirectory, second.runId)]);
});

test("逐项瞬时重试：首次尝试释放名额，下一次执行前重新取得并开始计时", async t => {
  const calls: number[] = [];
  const h = await harness(t, {
    getConcurrencyLimits: () => ({ maxActiveGpuSteps: 1, maxActiveGeneralSteps: 1 }),
    executor: { kind: "fake", async execute({ inputValues }) {
      const item = inputValues["iteration.item"] as number;
      calls.push(item);
      if (item === 1 && calls.length === 1) throw new LlmOutputParseError("stream truncated", true);
      return { value: item };
    } },
  });
  await h.service.start();
  const definition = workflow([{ id: "loop", name: "逐项", kind: "fake", execution: { mode: "for_each", sourceRef: "input.items", itemRetries: 1, itemRetryDelaySeconds: 0, onError: "stop" }, outputs: [{ key: "value", type: "json" }] }]);
  definition.inputs = [{ key: "items", type: "json", required: true }];
  const result = await h.service.wait(h.settings.projectDirectory, (await h.service.submit(submission(id("item-retry-permit"), definition, { items: [1, 2] }))).runId);
  assert.equal(result.status, "completed");
  assert.deepEqual(calls, [1, 1, 2]);
  assert.equal(result.steps[0].items?.length, 2);
  assert.ok(result.steps[0].items?.every(item => item.startedAt && item.finishedAt));
});
