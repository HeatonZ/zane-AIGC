import assert from "node:assert/strict";
import test from "node:test";
import type { TestContext } from "node:test";
import { harness, deferred, until, submission, workflow, id } from "../testing/testSupport.js";
import { TaskConcurrencyService } from "./taskConcurrencyService.js";
import { waitForAbortable } from "../execution/cancellation.js";
import { LlmOutputParseError } from "../execution/llmOutput.js";
import { classifyStepPool } from "../domain/runPool.js";
import { TelaGpuQueue } from "../execution/telaGpuQueue.js";
import type { JsonValue } from "../domain/types.js";
import type { RunStep } from "../domain/types.js";
import type { StepConcurrencyLimits } from "../execution/stepConcurrencyScheduler.js";

const authorize = () => {};
const step = (patch: Partial<RunStep> = {}): RunStep => ({ id: "step", name: "步骤", kind: "capability", ...patch });
const mixedDefinition = () => workflow([
  { id: "prompt", name: "提示词", kind: "fake", outputs: [{ key: "value", type: "text" }] },
  { id: "generate", name: "生图", kind: "fake", comfyui: { workflowFile: "comfy.json" }, inputs: [{ key: "prompt", sourceRef: "step.prompt.outputs.value" }], outputs: [{ key: "value", type: "text" }] },
]);
const gpuDefinition = () => workflow([
  { id: "generate", name: "生图", kind: "fake", comfyui: { workflowFile: "comfy.json" }, outputs: [{ key: "value", type: "text" }] },
]);
const generalDefinition = () => workflow([
  { id: "postprocess", name: "后处理", kind: "fake", outputs: [{ key: "value", type: "text" }] },
]);

async function acceptanceHarness(t: TestContext, limits: StepConcurrencyLimits) {
  let config: TaskConcurrencyService | undefined;
  const entered: string[] = [];
  const gates = new Map<string, ReturnType<typeof deferred<void>>>();
  const gate = (key: string) => { let pending = gates.get(key); if (!pending) { pending = deferred<void>(); gates.set(key, pending); } return pending; };
  const h = await harness(t, {
    getConcurrencyLimits: () => config?.getLimits() ?? limits,
    executor: { kind: "fake", async execute({ runId, step: current, signal }) {
      const entry = runId + ":" + current.id;
      entered.push(entry);
      await waitForAbortable(gate(entry).promise, signal);
      return { value: entry };
    } },
  });
  config = new TaskConcurrencyService(h.store, limits.maxActiveGpuSteps, limits.maxActiveGeneralSteps, () => h.service.metrics(), () => h.service.refreshConcurrency());
  await h.service.start();
  const submit = (name: string, definition = workflow(), inputValues: Record<string, JsonValue> = {}) => h.service.submit(submission(id(name), definition, inputValues));
  return { h, config, entered, gate, submit };
}

test("验收：两条生图任务同时推进，只有实际 GPU 步骤按 v2 上限串行，放开后都完成", async t => {
  const { h, config, entered, gate, submit } = await acceptanceHarness(t, { maxActiveGpuSteps: 2, maxActiveGeneralSteps: 4 });
  // 用 v2 canonical 字段保存步骤上限；读回执同时提供旧别名，但语义均为步骤数。
  const saved = config.update({ revision: 0, maxActiveGpuSteps: 1, maxActiveGeneralSteps: 4 }, authorize);
  assert.equal(saved.maxActiveGpuSteps, 1); assert.equal(saved.maxActiveGeneralSteps, 4);
  assert.equal(saved.maxActiveRuns, 1); assert.equal(saved.generalMaxActiveRuns, 4);
  const first = await submit("acceptance-first", mixedDefinition());
  const second = await submit("acceptance-second", mixedDefinition());
  await until(() => entered.includes(first.runId + ":prompt") && entered.includes(second.runId + ":prompt"));
  let metrics = h.service.metrics();
  assert.equal(metrics.activeRuns, 2); assert.equal(metrics.queuedRuns, 0);
  assert.equal(metrics.generalActiveSteps, 2); assert.equal(metrics.gpuActiveSteps, 0);
  assert.equal(metrics.maxActiveGpuSteps, 1); assert.equal(metrics.maxActiveGeneralSteps, 4);
  gate(first.runId + ":prompt").resolve(); gate(second.runId + ":prompt").resolve();
  await until(() => entered.filter(entry => entry.endsWith(":generate")).length === 1);
  const holder = entered.find(entry => entry.endsWith(":generate"))!.slice(0, -":generate".length);
  const waiter = holder === first.runId ? second.runId : first.runId;
  metrics = h.service.metrics();
  assert.equal(metrics.gpuActiveSteps, 1); assert.equal(metrics.gpuQueuedSteps, 1);
  assert.equal((await h.service.getRun(h.settings.projectDirectory, waiter))?.steps.some(record => record.stepId === "generate"), false);
  gate(holder + ":generate").resolve();
  await until(() => entered.includes(waiter + ":generate"));
  gate(waiter + ":generate").resolve();
  assert.equal((await h.service.wait(h.settings.projectDirectory, first.runId)).status, "completed");
  assert.equal((await h.service.wait(h.settings.projectDirectory, second.runId)).status, "completed");
  await until(() => h.service.metrics().activeRuns === 0 && h.service.metrics().gpuActiveSteps === 0);
  assert.deepEqual(config.getLimits(), { maxActiveGpuSteps: 1, maxActiveGeneralSteps: 4 });
});

test("验收：一个运行的通用后处理与另一个运行的 GPU 生图可以同时执行", async t => {
  const { h, config, entered, gate, submit } = await acceptanceHarness(t, { maxActiveGpuSteps: 1, maxActiveGeneralSteps: 1 });
  config.update({ revision: 0, maxActiveGpuSteps: 1, maxActiveGeneralSteps: 1 }, authorize);
  const generating = await submit("acceptance-gpu", gpuDefinition());
  await until(() => entered.includes(generating.runId + ":generate"));
  const postprocessing = await submit("acceptance-general", generalDefinition());
  await until(() => entered.includes(postprocessing.runId + ":postprocess"));
  const metrics = h.service.metrics();
  assert.equal(metrics.activeRuns, 2);
  assert.equal(metrics.gpuActiveSteps, 1); assert.equal(metrics.gpuQueuedSteps, 0);
  assert.equal(metrics.generalActiveSteps, 1); assert.equal(metrics.generalQueuedSteps, 0);
  gate(generating.runId + ":generate").resolve(); gate(postprocessing.runId + ":postprocess").resolve();
  assert.equal((await h.service.wait(h.settings.projectDirectory, generating.runId)).status, "completed");
  assert.equal((await h.service.wait(h.settings.projectDirectory, postprocessing.runId)).status, "completed");
});

test("验收：Qwen3-TTS 进入 GPU 步骤池并与 Tela/ComfyUI/视频互斥；远程 Qwen3 core.llm 保持通用", async () => {
  assert.equal(classifyStepPool(step({ capabilityId: "core.qwen_tts" })), "gpu");
  assert.equal(classifyStepPool(step({ capabilityId: "core.tela" })), "gpu");
  assert.equal(classifyStepPool(step({ capabilityId: "core.comfyui" })), "gpu");
  assert.equal(classifyStepPool(step({ capabilityId: "core.code", capabilityConfig: { videoPostprocess: { type: "video_postprocess", version: 1 } } })), "gpu");
  assert.equal(classifyStepPool(step({ capabilityId: "core.llm", capabilityConfig: { providerId: "qwen3-provider", model: "Qwen3-235B" } })), "general");
  const queue = new TelaGpuQueue();
  const timeline: string[] = [];
  const qwenEntered = deferred<void>();
  const qwenRelease = deferred<void>();
  const qwen = queue.exclusive(async () => { timeline.push("qwen-tts"); qwenEntered.resolve(); await qwenRelease.promise; });
  const tela = queue.exclusive(async () => { timeline.push("tela"); });
  const video = queue.exclusive(async () => { timeline.push("video-postprocess"); });
  const comfyui = queue.shared(async () => { timeline.push("comfyui"); });
  await qwenEntered.promise;
  assert.deepEqual(timeline, ["qwen-tts"]);
  qwenRelease.resolve();
  await Promise.all([qwen, tela, video, comfyui]);
  assert.deepEqual(timeline, ["qwen-tts", "tela", "video-postprocess", "comfyui"]);
});

test("验收：步骤开始时间在取得许可之后记录，排队等待不计入步骤用时", async t => {
  const { h, entered, gate, submit } = await acceptanceHarness(t, { maxActiveGpuSteps: 1, maxActiveGeneralSteps: 1 });
  const first = await submit("start-time-first", gpuDefinition());
  await until(() => entered.includes(first.runId + ":generate"));
  const second = await submit("start-time-second", gpuDefinition());
  await until(() => h.service.metrics().gpuQueuedSteps === 1);
  const queued = await h.service.getRun(h.settings.projectDirectory, second.runId);
  assert.equal(queued?.steps.some(record => record.stepId === "generate"), false);
  const releasedAt = new Date().toISOString();
  gate(first.runId + ":generate").resolve();
  await until(() => entered.includes(second.runId + ":generate"));
  const started = (await h.service.getRun(h.settings.projectDirectory, second.runId))?.steps.find(record => record.stepId === "generate");
  assert.ok(started?.startedAt, "取得许可后应写入 startedAt");
  assert.ok(Date.parse(started!.startedAt!) >= Date.parse(releasedAt), "步骤开始时间不得早于许可释放时间");
  gate(second.runId + ":generate").resolve();
  assert.equal((await h.service.wait(h.settings.projectDirectory, first.runId)).status, "completed");
  assert.equal((await h.service.wait(h.settings.projectDirectory, second.runId)).status, "completed");
});

test("验收：服务关闭时排队的 GPU 步骤离开队列且不再调用执行器", async t => {
  const { h, entered, gate, submit } = await acceptanceHarness(t, { maxActiveGpuSteps: 1, maxActiveGeneralSteps: 1 });
  const holder = await submit("shutdown-holder", gpuDefinition());
  await until(() => entered.includes(holder.runId + ":generate"));
  const waiter = await submit("shutdown-waiter", gpuDefinition());
  await until(() => h.service.metrics().gpuQueuedSteps === 1);
  const closing = h.service.shutdown(1000);
  gate(holder.runId + ":generate").resolve();
  await closing;
  assert.equal(entered.includes(waiter.runId + ":generate"), false);
  assert.equal(h.store.getRun(h.settings.projectDirectory, waiter.runId)?.status, "stale");
  assert.equal(h.service.metrics().gpuActiveSteps, 0);
  assert.equal(h.service.metrics().gpuQueuedSteps, 0);
});

test("验收：排队的逐项步骤在取得许可前不写开始记录，取消不产生逐项 started 事件", async t => {
  const { h, entered, gate, submit } = await acceptanceHarness(t, { maxActiveGpuSteps: 1, maxActiveGeneralSteps: 1 });
  const holder = await submit("item-holder", gpuDefinition());
  await until(() => entered.includes(holder.runId + ":generate"));
  const loopDefinition = workflow([{ id: "loop", name: "逐项生图", kind: "fake", comfyui: { workflowFile: "comfy.json" }, execution: { mode: "for_each", sourceRef: "input.items", onError: "continue" }, outputs: [{ key: "value", type: "json" }] }]);
  loopDefinition.inputs = [{ key: "items", type: "json", required: true }];
  const looping = await submit("item-waiter", loopDefinition, { items: [1, 2] });
  await until(() => h.service.metrics().gpuQueuedSteps === 1);
  const queued = await h.service.getRun(h.settings.projectDirectory, looping.runId);
  assert.equal(queued?.steps.some(record => record.stepId === "loop"), false, "排队中的逐项步骤不应写成已开始");
  const queuedEvents = h.store.events(h.settings.projectDirectory, looping.runId);
  assert.equal(queuedEvents.some(event => event.type === "step.started" && event.stepId === "loop"), false);
  const cancelled = await h.service.cancel(h.settings.projectDirectory, looping.runId);
  assert.equal(cancelled.status, "cancelling");
  assert.equal((await h.service.wait(h.settings.projectDirectory, looping.runId)).status, "cancelled");
  assert.equal(h.store.events(h.settings.projectDirectory, looping.runId).some(event => event.type === "step.item.started" && event.stepId === "loop"), false);
  gate(holder.runId + ":generate").resolve();
  assert.equal((await h.service.wait(h.settings.projectDirectory, holder.runId)).status, "completed");
});

test("验收：逐项瞬时重试释放 GPU 许可，另一运行可先执行其 GPU 步骤", { timeout: 45_000 }, async t => {
  const calls: string[] = [];
  const firstEntered = deferred<void>(), failFirstAttempt = deferred<void>();
  const generateEntered = deferred<void>(), gateB = deferred<void>();
  const h = await harness(t, { getConcurrencyLimits: () => ({ maxActiveGpuSteps: 1, maxActiveGeneralSteps: 1 }), executor: { kind: "fake", async execute({ step, inputValues, signal }) {
    if (step.id === "loop") {
      const item = inputValues["iteration.item"] as number;
      if (item === 1 && !calls.includes("loop-1")) {
        calls.push("loop-1"); firstEntered.resolve();
        await waitForAbortable(failFirstAttempt.promise, signal);
        throw new LlmOutputParseError("stream truncated", true);
      }
      calls.push("loop-2"); return { value: item };
    }
    calls.push("generate"); generateEntered.resolve();
    await waitForAbortable(gateB.promise, signal);
    return { value: 1 };
  } } });
  await h.service.start();
  const definition = workflow([{ id: "loop", name: "逐项", kind: "fake", comfyui: { workflowFile: "comfy.json" }, execution: { mode: "for_each", sourceRef: "input.items", itemRetries: 1, itemRetryDelaySeconds: 0, onError: "stop" }, outputs: [{ key: "value", type: "json" }] }]);
  definition.inputs = [{ key: "items", type: "json", required: true }];
  const loopId = (await h.service.submit(submission(id("retry-loop"), definition, { items: [1] }))).runId;
  await firstEntered.promise;
  const generating = await h.service.submit(submission(id("retry-generate"), gpuDefinition()));
  // Both operations must contend for the same GPU permit before the retry.
  // The second run is already queued when the first yields, even with zero backoff.
  await until(() => h.service.metrics().gpuQueuedSteps === 1, 15_000);
  assert.deepEqual(calls, ["loop-1"]);
  failFirstAttempt.resolve();
  await generateEntered.promise;
  assert.deepEqual(calls, ["loop-1", "generate"]);
  gateB.resolve();
  assert.equal((await h.service.wait(h.settings.projectDirectory, generating.runId)).status, "completed");
  assert.equal((await h.service.wait(h.settings.projectDirectory, loopId)).status, "completed");
  assert.deepEqual(calls, ["loop-1", "generate", "loop-2"]);
});

test("验收：能力内部重试保持同一 GPU 许可，另一运行在此间不能进入", async t => {
  const internalGate = deferred<void>();
  const calls: string[] = [];
  let firstRunId = "";
  const h = await harness(t, { getConcurrencyLimits: () => ({ maxActiveGpuSteps: 1, maxActiveGeneralSteps: 1 }), executor: { kind: "fake", async execute({ runId, step }) {
    if (step.id === "generate" && runId === firstRunId) {
      calls.push("internal-1");
      await internalGate.promise;
      calls.push("internal-2");
      return { value: 1 };
    }
    calls.push("waiter");
    return { value: 2 };
  } } });
  await h.service.start();
  firstRunId = (await h.service.submit(submission(id("internal-retry-first"), gpuDefinition()))).runId;
  await until(() => calls.includes("internal-1"));
  const second = await h.service.submit(submission(id("internal-retry-second"), gpuDefinition()));
  await until(() => h.service.metrics().gpuQueuedSteps === 1);
  assert.deepEqual(calls, ["internal-1"]);
  internalGate.resolve();
  assert.equal((await h.service.wait(h.settings.projectDirectory, firstRunId)).status, "completed");
  assert.equal((await h.service.wait(h.settings.projectDirectory, second.runId)).status, "completed");
  assert.deepEqual(calls, ["internal-1", "internal-2", "waiter"]);
});