import assert from "node:assert/strict";
import test from "node:test";
import type { TestContext } from "node:test";
import { harness, deferred, until, submission, workflow, id } from "../testing/testSupport.js";
import { TaskConcurrencyService } from "./taskConcurrencyService.js";
import { RunService } from "./runService.js";
import { SqliteStore } from "../storage/sqliteStore.js";
import { HttpError } from "../errors.js";
import { waitForAbortable } from "../execution/cancellation.js";
import { taskConcurrencySettingsSchema } from "../domain/taskConcurrencyContracts.js";
import { resolveStepConcurrencyEnvironment } from "../config.js";
import type { StepConcurrencyLimits } from "../execution/stepConcurrencyScheduler.js";

const authorize = () => {};
/** 混合流程：普通提示词在前，GPU 生图在后；只有生图步骤进入 GPU 步骤池。 */
const mixedDefinition = () => workflow([
  { id: "prompt", name: "提示词", kind: "fake", outputs: [{ key: "value", type: "text" }] },
  { id: "generate", name: "生图", kind: "fake", comfyui: { workflowFile: "comfy.json" }, inputs: [{ key: "prompt", sourceRef: "step.prompt.outputs.value" }], outputs: [{ key: "value", type: "text" }] },
]);
/** 只含一个 GPU 步骤的流程。 */
const gpuDefinition = () => workflow([
  { id: "generate", name: "生图", kind: "fake", comfyui: { workflowFile: "comfy.json" }, outputs: [{ key: "value", type: "text" }] },
]);
/** 步骤级测试台：执行器按 `runId:stepId` 在闸门上阻塞，便于观察步骤池计数。 */
async function stepHarness(t: TestContext, limits: StepConcurrencyLimits, executor?: NonNullable<Parameters<typeof harness>[1]>["executor"]) {
  let config: TaskConcurrencyService | undefined;
  const entered: string[] = [];
  const gates = new Map<string, ReturnType<typeof deferred<void>>>();
  const gate = (key: string) => { let pending = gates.get(key); if (!pending) { pending = deferred<void>(); gates.set(key, pending); } return pending; };
  const h = await harness(t, {
    getConcurrencyLimits: () => config?.getLimits() ?? limits,
    executor: executor ?? { kind: "fake", async execute({ runId, step, signal }) {
      const entry = runId + ":" + step.id;
      entered.push(entry);
      await waitForAbortable(gate(entry).promise, signal);
      return { value: entry };
    } },
  });
  config = new TaskConcurrencyService(h.store, limits.maxActiveGpuSteps, limits.maxActiveGeneralSteps, () => h.service.metrics(), () => h.service.refreshConcurrency());
  await h.service.start();
  const submit = (name: string, definition = workflow()) => h.service.submit(submission(id(name), definition));
  return { h, config, entered, gate, submit };
}

test("步骤并发配置：v2 只读不初始化、严格参数、旧 revision 冲突、回执丢失同 ID 对账、跨连接持久化", async t => {
  const h = await harness(t);
  let notifications = 0;
  const config = new TaskConcurrencyService(h.store, 2, 8, () => h.service.metrics(), () => notifications++);
  const initial = config.read();
  assert.ok(taskConcurrencySettingsSchema.safeParse(initial).success);
  assert.equal(initial.format, "zane-studio.task-concurrency/v2");
  assert.equal(initial.revision, 0); assert.equal(initial.maxActiveGpuSteps, 2); assert.equal(initial.source, "environment");
  assert.equal(initial.maxActiveGeneralSteps, 8); assert.equal(initial.defaultMaxActiveGpuSteps, 2); assert.equal(initial.defaultMaxActiveGeneralSteps, 8);
  assert.equal(initial.maxActiveRuns, 2); assert.equal(initial.generalMaxActiveRuns, 8);
  assert.equal(initial.applyPolicy, "immediate_without_interrupting_active_steps");
  assert.deepEqual(h.store.listDocuments("@zane-system", "settings"), []);
  for (const invalid of [
    {}, { revision: 0 }, { revision: 0, maxActiveGpuSteps: 0 }, { revision: 0, maxActiveGpuSteps: 33 }, { revision: 0, maxActiveGpuSteps: 1.5 }, { revision: 0, maxActiveGpuSteps: "2" },
    { revision: -1, maxActiveGpuSteps: 2 }, { revision: "0", maxActiveGpuSteps: 2 }, { revision: 0, maxActiveGpuSteps: 2, ownerUserId: "other" },
    { revision: 0, maxActiveGpuSteps: 2, maxActiveRuns: 3 }, { revision: 0, maxActiveGeneralSteps: 2, generalMaxActiveRuns: 3 },
    { revision: 0, maxActiveRuns: 0 }, { revision: 0, generalMaxActiveRuns: 33 },
  ]) {
    assert.throws(() => config.update(invalid, authorize), error => error instanceof HttpError && error.status === 400);
  }
  assert.equal(config.read().revision, 0); assert.equal(notifications, 0);
  // Discard the write receipt; query the same singleton instead of repeating the write.
  config.update({ revision: 0, maxActiveGpuSteps: 32 }, authorize);
  const current = config.read(); assert.equal(current.id, initial.id); assert.equal(current.revision, 1);
  assert.equal(current.maxActiveGpuSteps, 32); assert.equal(current.maxActiveRuns, 32);
  assert.throws(() => config.update({ revision: 0, maxActiveGpuSteps: 1 }, authorize), error => error instanceof HttpError && error.code === "RESOURCE_REVISION_CONFLICT");
  assert.deepEqual(config.read(), current); assert.equal(notifications, 1);
  const otherStore = new SqliteStore(h.store.filename);
  try {
    const afterRestart = new TaskConcurrencyService(otherStore, 5, 9, () => h.service.metrics(), authorize);
    assert.equal(afterRestart.getLimit(), 32); assert.equal(afterRestart.read().source, "saved");
    assert.deepEqual(afterRestart.getLimits(), { maxActiveGpuSteps: 32, maxActiveGeneralSteps: 8 });
    assert.equal(afterRestart.read().defaultMaxActiveGpuSteps, 5); assert.equal(afterRestart.read().defaultMaxActiveGeneralSteps, 9);
    afterRestart.update({ revision: 1, maxActiveGpuSteps: 1 }, authorize);
    assert.throws(() => config.update({ revision: 1, maxActiveGpuSteps: 2 }, authorize), error => error instanceof HttpError && error.status === 409);
    assert.equal(config.getLimit(), 1); assert.equal(config.read().revision, 2);
  } finally { otherStore.close(); }
  assert.throws(() => config.update({ revision: 2, maxActiveGpuSteps: 3 }, () => { throw new HttpError(403, "revoked", "ADMIN_REQUIRED"); }), error => error instanceof HttpError && error.status === 403);
  assert.equal(config.read().revision, 2);
});

test("v2 迁移：旧 SQLite 文档、legacy-only 写入、canonical 写入、省略保持与冲突别名", async t => {
  const h = await harness(t);
  const config = new TaskConcurrencyService(h.store, 3, 8, () => h.service.metrics(), () => {});
  assert.deepEqual(config.getLimits(), { maxActiveGpuSteps: 3, maxActiveGeneralSteps: 8 });
  // 旧持久化文档只有 maxActiveRuns：按 GPU 步骤上限读取，缺失的通用值用环境默认值，不改写历史行。
  h.store.putDocumentChecked("@zane-system", "settings", { id: "task-concurrency", revision: 0, maxActiveRuns: 3 }, 0, authorize);
  assert.deepEqual(config.getLimits(), { maxActiveGpuSteps: 3, maxActiveGeneralSteps: 8 });
  assert.equal(config.read().maxActiveGpuSteps, 3); assert.equal(config.read().maxActiveGeneralSteps, 8);
  // 旧客户端只写 maxActiveRuns：接受并落成 canonical v2 字段，同时保留同步别名。
  config.update({ revision: 1, maxActiveRuns: 5 }, authorize);
  assert.deepEqual(config.getLimits(), { maxActiveGpuSteps: 5, maxActiveGeneralSteps: 8 });
  const afterLegacy = h.store.getDocument<{ maxActiveGpuSteps?: number; maxActiveGeneralSteps?: number; maxActiveRuns?: number; generalMaxActiveRuns?: number }>("@zane-system", "settings", "task-concurrency");
  assert.deepEqual(afterLegacy, { id: "task-concurrency", revision: 2, maxActiveGpuSteps: 5, maxActiveGeneralSteps: 8, maxActiveRuns: 5, generalMaxActiveRuns: 8 });
  // canonical 写入；同值别名可共存，不产生冲突。
  config.update({ revision: 2, maxActiveGpuSteps: 5, maxActiveRuns: 5, maxActiveGeneralSteps: 4 }, authorize);
  assert.deepEqual(config.getLimits(), { maxActiveGpuSteps: 5, maxActiveGeneralSteps: 4 });
  // 省略一项时保持当前生效值。
  config.update({ revision: 3, maxActiveGeneralSteps: 6 }, authorize);
  assert.deepEqual(config.getLimits(), { maxActiveGpuSteps: 5, maxActiveGeneralSteps: 6 });
  assert.equal(config.read().maxActiveRuns, 5); assert.equal(config.read().generalMaxActiveRuns, 6);
  // 冲突别名拒绝，revision 不变。
  for (const invalid of [{ revision: 4, maxActiveGpuSteps: 6, maxActiveRuns: 7 }, { revision: 4, maxActiveGeneralSteps: 6, generalMaxActiveRuns: 7 }]) {
    assert.throws(() => config.update(invalid, authorize), error => error instanceof HttpError && error.status === 400);
  }
  assert.equal(config.read().revision, 4);
  for (const invalid of [{ revision: 4, maxActiveGpuSteps: 2, maxActiveGeneralSteps: 0 }, { revision: 4, maxActiveGpuSteps: 2, maxActiveGeneralSteps: 33 }, { revision: 4, maxActiveGpuSteps: 2, maxActiveGeneralSteps: 1.5 }, { revision: 4, maxActiveGpuSteps: 2, maxActiveGeneralSteps: "2" }]) {
    assert.throws(() => config.update(invalid, authorize), error => error instanceof HttpError && error.status === 400);
  }
  assert.equal(config.read().revision, 4);
});

test("环境变量：旧运行名回退、新步骤名优先、非法值回落默认", () => {
  assert.deepEqual(resolveStepConcurrencyEnvironment({}), { maxActiveGpuSteps: 2, maxActiveGeneralSteps: 8 });
  assert.deepEqual(resolveStepConcurrencyEnvironment({ ZANE_MAX_ACTIVE_RUNS: "3", ZANE_MAX_ACTIVE_GENERAL_RUNS: "5" }), { maxActiveGpuSteps: 3, maxActiveGeneralSteps: 5 });
  assert.deepEqual(resolveStepConcurrencyEnvironment({ ZANE_MAX_ACTIVE_GPU_STEPS: "4", ZANE_MAX_ACTIVE_RUNS: "3", ZANE_MAX_ACTIVE_GENERAL_STEPS: "6", ZANE_MAX_ACTIVE_GENERAL_RUNS: "5" }), { maxActiveGpuSteps: 4, maxActiveGeneralSteps: 6 });
  assert.deepEqual(resolveStepConcurrencyEnvironment({ ZANE_MAX_ACTIVE_GPU_STEPS: "0" }), { maxActiveGpuSteps: 2, maxActiveGeneralSteps: 8 });
});

test("步骤级并发：两个任务同时推进，第二条只在 GPU 步骤等待，调高即时放行、调低不打断", async t => {
  const { h, config, entered, gate, submit } = await stepHarness(t, { maxActiveGpuSteps: 1, maxActiveGeneralSteps: 4 });
  const first = await submit("step-first", mixedDefinition());
  const second = await submit("step-second", mixedDefinition());
  // 两条运行都进入运行态，先执行各自的通用提示词步骤。
  await until(() => entered.includes(first.runId + ":prompt") && entered.includes(second.runId + ":prompt"));
  let metrics = h.service.metrics();
  assert.equal(metrics.activeRuns, 2); assert.equal(metrics.queuedRuns, 0);
  assert.equal(metrics.generalActiveSteps, 2); assert.equal(metrics.gpuActiveSteps, 0);
  assert.equal(metrics.maxActiveGpuSteps, 1); assert.equal(metrics.maxActiveGeneralSteps, 4);
  assert.equal(metrics.comfyuiActive, 0); assert.equal(metrics.comfyuiQueued, 0);
  gate(first.runId + ":prompt").resolve(); gate(second.runId + ":prompt").resolve();
  await until(() => entered.filter(entry => entry.endsWith(":generate")).length === 1);
  const gpuHolder = entered.find(entry => entry.endsWith(":generate"))!.slice(0, -":generate".length);
  const gpuWaiter = gpuHolder === first.runId ? second.runId : first.runId;
  metrics = h.service.metrics();
  assert.equal(metrics.gpuActiveSteps, 1); assert.equal(metrics.gpuQueuedSteps, 1);
  assert.equal(metrics.comfyuiActive, 1); assert.equal(metrics.comfyuiQueued, 1);
  // 等待中的步骤没有写入 started 记录。
  const secondWaiting = await h.service.getRun(h.settings.projectDirectory, gpuWaiter);
  assert.equal(secondWaiting?.status, "running");
  assert.equal(secondWaiting?.steps.some(step => step.stepId === "generate"), false);
  // 调高 GPU 上限立即放行等待步骤，无需重新提交。
  config.update({ revision: 0, maxActiveGpuSteps: 2 }, authorize);
  await until(() => entered.filter(entry => entry.endsWith(":generate")).length === 2);
  metrics = h.service.metrics();
  assert.equal(metrics.gpuActiveSteps, 2); assert.equal(metrics.gpuQueuedSteps, 0);
  // 调低不打断已取得 permit 的步骤，只约束后续放行。
  config.update({ revision: 1, maxActiveGpuSteps: 1 }, authorize);
  metrics = h.service.metrics();
  assert.equal(metrics.maxActiveGpuSteps, 1); assert.equal(metrics.gpuActiveSteps, 2);
  gate(gpuHolder + ":generate").resolve(); gate(gpuWaiter + ":generate").resolve();
  assert.equal((await h.service.wait(h.settings.projectDirectory, first.runId)).status, "completed");
  assert.equal((await h.service.wait(h.settings.projectDirectory, second.runId)).status, "completed");
  await until(() => h.service.metrics().gpuActiveSteps === 0 && h.service.metrics().activeRuns === 0);
});

test("调低 GPU 上限后空出的名额不再越过新上限补位", async t => {
  const { h, config, entered, gate, submit } = await stepHarness(t, { maxActiveGpuSteps: 1, maxActiveGeneralSteps: 1 });
  const first = await submit("lower-first", gpuDefinition());
  const second = await submit("lower-second", gpuDefinition());
  const third = await submit("lower-third", gpuDefinition());
  await until(() => entered.length === 1);
  config.update({ revision: 0, maxActiveGpuSteps: 2 }, authorize);
  await until(() => entered.length === 2);
  const [holder, secondHolder] = entered.map(entry => entry.slice(0, -":generate".length));
  const pending = [first.runId, second.runId, third.runId].find(runId => runId !== holder && runId !== secondHolder)!;
  config.update({ revision: 1, maxActiveGpuSteps: 1 }, authorize);
  assert.equal(h.service.metrics().gpuActiveSteps, 2);
  gate(holder + ":generate").resolve();
  assert.equal((await h.service.wait(h.settings.projectDirectory, holder)).status, "completed");
  await until(() => h.service.metrics().gpuActiveSteps === 1);
  assert.equal(entered.includes(pending + ":generate"), false);
  assert.equal(h.service.metrics().gpuQueuedSteps, 1);
  config.update({ revision: 2, maxActiveGpuSteps: 2 }, authorize);
  await until(() => entered.includes(pending + ":generate"));
  gate(secondHolder + ":generate").resolve(); gate(pending + ":generate").resolve();
  assert.equal((await h.service.wait(h.settings.projectDirectory, secondHolder)).status, "completed");
  assert.equal((await h.service.wait(h.settings.projectDirectory, pending)).status, "completed");
});

test("取消排队步骤可中断等待且不写 started；取消执行中的步骤释放 GPU 计数", async t => {
  const { h, entered, gate, submit } = await stepHarness(t, { maxActiveGpuSteps: 1, maxActiveGeneralSteps: 1 });
  const first = await submit("cancel-first", gpuDefinition());
  await until(() => entered.includes(first.runId + ":generate"));
  const waiting = await submit("cancel-waiting", gpuDefinition());
  await until(() => h.service.metrics().gpuQueuedSteps === 1);
  // 等待步骤的运行已经是 active，取消先进入 cancelling，等待挂起调用被中断后落成 cancelled。
  assert.equal((await h.service.cancel(h.settings.projectDirectory, waiting.runId)).status, "cancelling");
  assert.equal((await h.service.wait(h.settings.projectDirectory, waiting.runId)).status, "cancelled");
  assert.equal(h.service.metrics().gpuQueuedSteps, 0);
  assert.equal((await h.service.getRun(h.settings.projectDirectory, waiting.runId))?.steps.length, 0);
  assert.equal(entered.includes(waiting.runId + ":generate"), false);
  assert.equal((await h.service.cancel(h.settings.projectDirectory, first.runId)).status, "cancelling");
  assert.equal((await h.service.wait(h.settings.projectDirectory, first.runId)).status, "cancelled");
  await until(() => h.service.metrics().gpuActiveSteps === 0 && h.service.metrics().activeRuns === 0);
  gate(first.runId + ":generate").resolve();
});

test("重启恢复排队任务：运行随步骤调度器重新排队，步骤计数从零开始", { timeout: 45_000 }, async t => {
  const limits: StepConcurrencyLimits = { maxActiveGpuSteps: 1, maxActiveGeneralSteps: 1 };
  const entered: string[] = [];
  const firstEntered = deferred<string>(), nextEntered = deferred<string>();
  const gates = new Map<string, ReturnType<typeof deferred<void>>>();
  const gate = (runId: string) => { let pending = gates.get(runId); if (!pending) { pending = deferred<void>(); gates.set(runId, pending); } return pending; };
  const h = await harness(t, { getConcurrencyLimits: () => limits, executor: { kind: "fake", async execute({ runId, signal }) {
    entered.push(runId); (entered.length === 1 ? firstEntered : nextEntered).resolve(runId);
    await waitForAbortable(gate(runId).promise, signal);
    return { value: runId };
  } } });
  const firstId = id("recover-first"), secondId = id("recover-second");
  await h.service.submit(submission(firstId, gpuDefinition()));
  await h.service.submit(submission(secondId, gpuDefinition()));
  const recovered = new RunService({ store: h.store, executors: h.executors, loadSettings: async () => h.settings, maxActiveRuns: 1, getStepConcurrencyLimits: () => limits });
  let closed = false;
  const close = async () => { if (closed) return; closed = true; await recovered.shutdown(100); };
  t.after(close);
  try {
    await recovered.start();
    const activeId = await firstEntered.promise, waitingId = activeId === firstId ? secondId : firstId;
    await until(() => recovered.metrics().gpuQueuedSteps === 1, 15_000);
    assert.equal(recovered.metrics().activeRuns, 2); assert.equal(recovered.metrics().queuedRuns, 0);
    assert.equal(recovered.metrics().gpuActiveSteps, 1); assert.equal(recovered.metrics().gpuQueuedSteps, 1);
    assert.deepEqual(entered, [activeId]);
    gate(activeId).resolve();
    assert.equal((await recovered.wait(h.settings.projectDirectory, activeId)).status, "completed");
    assert.equal(await nextEntered.promise, waitingId);
    assert.equal(recovered.metrics().gpuActiveSteps, 1); assert.equal(recovered.metrics().gpuQueuedSteps, 0);
    gate(waitingId).resolve();
    assert.equal((await recovered.wait(h.settings.projectDirectory, waitingId)).status, "completed");
  } finally { await close(); }
});