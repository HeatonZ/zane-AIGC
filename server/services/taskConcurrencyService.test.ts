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

const authorize = () => {};
/** 含一个 ComfyUI 生成步骤的流程（执行仍走 fake 执行器，只用于分池判据）。 */
const comfyDefinition = () => workflow([
  { id: "generate", name: "生成", kind: "fake", comfyui: { workflowFile: "comfy.json" }, outputs: [{ key: "value", type: "text" }] },
]);
/** 混合流程：普通步骤在前，ComfyUI 步骤在后；整条运行应计入 ComfyUI 池。 */
const mixedDefinition = () => workflow([
  { id: "script", name: "脚本", kind: "fake", outputs: [{ key: "value", type: "text" }] },
  { id: "generate", name: "生成", kind: "fake", comfyui: { workflowFile: "comfy.json" }, inputs: [{ key: "prompt", sourceRef: "step.script.outputs.value" }], outputs: [{ key: "value", type: "text" }] },
]);
function gateMap() {
  const gates = new Map<string, ReturnType<typeof deferred<void>>>();
  const gate = (runId: string) => { let pending = gates.get(runId); if (!pending) { pending = deferred<void>(); gates.set(runId, pending); } return pending; };
  return { gates, gate };
}
/** 两池调度的测试台：执行器全部阻塞在闸门上，便于观察 active/queued 的真实分池计数。 */
async function poolHarness(t: TestContext, limits: { maxActiveRuns: number; generalMaxActiveRuns: number }) {
  let config: TaskConcurrencyService | undefined;
  const entered: string[] = [];
  const { gate } = gateMap();
  const h = await harness(t, {
    getConcurrencyLimits: () => config?.getLimits() ?? limits,
    executor: { kind: "fake", async execute({ runId, signal }) { entered.push(runId); await waitForAbortable(gate(runId).promise, signal); return { value: runId }; } },
  });
  config = new TaskConcurrencyService(h.store, limits.maxActiveRuns, limits.generalMaxActiveRuns, () => h.service.metrics(), () => h.service.refreshConcurrency());
  await h.service.start();
  const submit = (name: string, definition = workflow()) => h.service.submit(submission(id(name), definition));
  return { h, config, entered, gate, submit };
}
test("并发配置：只读不初始化、严格参数、旧revision冲突、回执丢失同ID对账、跨连接持久化", async t => {
  const h = await harness(t);
  let notifications = 0;
  const config = new TaskConcurrencyService(h.store, 2, 8, () => h.service.metrics(), () => notifications++);
  const initial = config.read();
  assert.ok(taskConcurrencySettingsSchema.safeParse(initial).success);
  assert.equal(initial.revision, 0); assert.equal(initial.maxActiveRuns, 2); assert.equal(initial.source, "environment");
  assert.equal(initial.generalMaxActiveRuns, 8); assert.equal(initial.defaultGeneralMaxActiveRuns, 8);
  assert.deepEqual(h.store.listDocuments("@zane-system", "settings"), []);
  for (const invalid of [{}, { revision: 0 }, { revision: 0, maxActiveRuns: 0 }, { revision: 0, maxActiveRuns: 33 }, { revision: 0, maxActiveRuns: 1.5 }, { revision: 0, maxActiveRuns: "2" }, { revision: -1, maxActiveRuns: 2 }, { revision: "0", maxActiveRuns: 2 }, { revision: 0, maxActiveRuns: 2, ownerUserId: "other" }]) {
    assert.throws(() => config.update(invalid, authorize), error => error instanceof HttpError && error.status === 400);
  }
  assert.equal(config.read().revision, 0); assert.equal(notifications, 0);
  // Discard the write receipt; query the same singleton instead of repeating the write.
  config.update({ revision: 0, maxActiveRuns: 32 }, authorize);
  const current = config.read(); assert.equal(current.id, initial.id); assert.equal(current.revision, 1); assert.equal(current.maxActiveRuns, 32);
  assert.throws(() => config.update({ revision: 0, maxActiveRuns: 1 }, authorize), error => error instanceof HttpError && error.code === "RESOURCE_REVISION_CONFLICT");
  assert.deepEqual(config.read(), current); assert.equal(notifications, 1);
  const otherStore = new SqliteStore(h.store.filename);
  try {
    const afterRestart = new TaskConcurrencyService(otherStore, 5, 9, () => h.service.metrics(), authorize);
    assert.equal(afterRestart.getLimit(), 32); assert.equal(afterRestart.read().source, "saved"); assert.equal(afterRestart.read().defaultMaxActiveRuns, 5); assert.equal(afterRestart.read().defaultGeneralMaxActiveRuns, 9);
    afterRestart.update({ revision: 1, maxActiveRuns: 1 }, authorize);
    assert.throws(() => config.update({ revision: 1, maxActiveRuns: 2 }, authorize), error => error instanceof HttpError && error.status === 409);
    assert.equal(config.getLimit(), 1); assert.equal(config.read().revision, 2);
  } finally { otherStore.close(); }
  assert.throws(() => config.update({ revision: 2, maxActiveRuns: 3 }, () => { throw new HttpError(403, "revoked", "ADMIN_REQUIRED"); }), error => error instanceof HttpError && error.status === 403);
  assert.equal(config.read().revision, 2);
});

test("调高即时放行、调低不取消在途任务；全部提交入口复用同一全局队列", async t => {
  let config: TaskConcurrencyService | undefined;
  const entered: string[] = [];
  const gates = new Map<string, ReturnType<typeof deferred<void>>>();
  const h = await harness(t, { getConcurrencyLimits: () => config?.getLimits() ?? { maxActiveRuns: 1, generalMaxActiveRuns: 1 }, executor: { kind: "fake", async execute({ runId, signal }) {
    entered.push(runId);
    await waitForAbortable(gates.get(runId)!.promise, signal);
    return { value: runId };
  } } });
  config = new TaskConcurrencyService(h.store, 1, 1, () => h.service.metrics(), () => h.service.refreshConcurrency());
  await h.service.start();
  const ids = ["one", "two", "three", "four"].map(name => id("concurrency-" + name));
  for (const runId of ids) { gates.set(runId, deferred<void>()); await h.service.submit(submission(runId)); }
  await until(() => entered.length === 1);
  assert.equal(h.service.metrics().queued, 3);
  config.update({ revision: 0, maxActiveRuns: 3, generalMaxActiveRuns: 3 }, authorize);
  await until(() => entered.length === 3);
  assert.equal(h.service.metrics().active, 3); assert.equal(h.service.metrics().queued, 1);
  config.update({ revision: 1, maxActiveRuns: 1, generalMaxActiveRuns: 1 }, authorize);
  assert.equal(h.service.metrics().active, 3); assert.equal(h.service.metrics().maxActiveRuns, 1);
  gates.get(ids[0])!.resolve();
  await h.service.wait(h.settings.projectDirectory, ids[0]); await until(() => h.service.metrics().active === 2);
  assert.equal(entered.length, 3); assert.equal(h.service.metrics().queued, 1);
  gates.get(ids[1])!.resolve();
  await h.service.wait(h.settings.projectDirectory, ids[1]); await until(() => h.service.metrics().active === 1);
  assert.equal(entered.length, 3);
  gates.get(ids[2])!.resolve();
  await until(() => entered.length === 4);
  assert.equal(h.service.metrics().active, 1); assert.equal(h.service.metrics().queued, 0);
  gates.get(ids[3])!.resolve();
  for (const runId of ids) assert.equal((await h.service.wait(h.settings.projectDirectory, runId)).status, "completed");
});

test("并发配置两池：同一文档同一 revision、旧文档缺 general 时用环境默认、省略写入保持生效值", async t => {
  const h = await harness(t);
  const config = new TaskConcurrencyService(h.store, 3, 8, () => h.service.metrics(), () => {});
  assert.deepEqual(config.getLimits(), { maxActiveRuns: 3, generalMaxActiveRuns: 8 });
  // 旧持久化文档只有 maxActiveRuns：缺失的 generalMaxActiveRuns 用环境默认值，不改写历史行。
  h.store.putDocumentChecked("@zane-system", "settings", { id: "task-concurrency", revision: 0, maxActiveRuns: 3 }, 0, authorize);
  assert.deepEqual(config.getLimits(), { maxActiveRuns: 3, generalMaxActiveRuns: 8 });
  config.update({ revision: 1, maxActiveRuns: 5 }, authorize);
  assert.deepEqual(config.getLimits(), { maxActiveRuns: 5, generalMaxActiveRuns: 8 });
  // 省略 generalMaxActiveRuns 的写入把当时的生效值固化进同一条文档，不会被重置回环境默认。
  assert.equal(h.store.getDocument<{ generalMaxActiveRuns?: number }>("@zane-system", "settings", "task-concurrency")?.generalMaxActiveRuns, 8);
  config.update({ revision: 2, maxActiveRuns: 5, generalMaxActiveRuns: 4 }, authorize);
  assert.deepEqual(config.getLimits(), { maxActiveRuns: 5, generalMaxActiveRuns: 4 });
  config.update({ revision: 3, maxActiveRuns: 6 }, authorize);
  assert.deepEqual(config.getLimits(), { maxActiveRuns: 6, generalMaxActiveRuns: 4 });
  assert.equal(config.read().revision, 4);
  for (const invalid of [{ revision: 4, maxActiveRuns: 2, generalMaxActiveRuns: 0 }, { revision: 4, maxActiveRuns: 2, generalMaxActiveRuns: 33 }, { revision: 4, maxActiveRuns: 2, generalMaxActiveRuns: 1.5 }, { revision: 4, maxActiveRuns: 2, generalMaxActiveRuns: "2" }]) {
    assert.throws(() => config.update(invalid, authorize), error => error instanceof HttpError && error.status === 400);
  }
  assert.equal(config.read().revision, 4);
});

test("池隔离方向一：ComfyUI 池满时非 ComfyUI 运行仍立即开始", async t => {
  const { h, entered, gate, submit } = await poolHarness(t, { maxActiveRuns: 1, generalMaxActiveRuns: 1 });
  await submit("pool-comfy-a", comfyDefinition());
  await until(() => entered.includes(id("pool-comfy-a")));
  await submit("pool-comfy-b", comfyDefinition());
  await submit("pool-general-a");
  await until(() => entered.includes(id("pool-general-a")));
  const metrics = h.service.metrics();
  assert.equal(metrics.maxActiveRuns, 1); assert.equal(metrics.generalMaxActiveRuns, 1);
  // 聚合值仍是两池合计，池内值从真实 active/queue 状态推导。
  assert.equal(metrics.active, 2); assert.equal(metrics.queued, 1);
  assert.equal(metrics.comfyuiActive, 1); assert.equal(metrics.comfyuiQueued, 1);
  assert.equal(metrics.generalActive, 1); assert.equal(metrics.generalQueued, 0);
  assert.deepEqual(entered, [id("pool-comfy-a"), id("pool-general-a")]);
  gate(id("pool-comfy-a")).resolve(); gate(id("pool-general-a")).resolve();
  assert.equal((await h.service.wait(h.settings.projectDirectory, id("pool-comfy-a"))).status, "completed");
  assert.equal((await h.service.wait(h.settings.projectDirectory, id("pool-general-a"))).status, "completed");
  await until(() => entered.includes(id("pool-comfy-b")));
  gate(id("pool-comfy-b")).resolve();
  assert.equal((await h.service.wait(h.settings.projectDirectory, id("pool-comfy-b"))).status, "completed");
});

test("池隔离方向二：非 ComfyUI 池满时含 ComfyUI 步骤的运行仍立即开始", async t => {
  const { h, entered, gate, submit } = await poolHarness(t, { maxActiveRuns: 1, generalMaxActiveRuns: 1 });
  await submit("inverse-general-a");
  await until(() => entered.includes(id("inverse-general-a")));
  await submit("inverse-general-b");
  await submit("inverse-comfy-a", comfyDefinition());
  await until(() => entered.includes(id("inverse-comfy-a")));
  const metrics = h.service.metrics();
  assert.equal(metrics.active, 2); assert.equal(metrics.queued, 1);
  assert.equal(metrics.generalActive, 1); assert.equal(metrics.generalQueued, 1);
  assert.equal(metrics.comfyuiActive, 1); assert.equal(metrics.comfyuiQueued, 0);
  gate(id("inverse-general-a")).resolve(); gate(id("inverse-comfy-a")).resolve();
  assert.equal((await h.service.wait(h.settings.projectDirectory, id("inverse-general-a"))).status, "completed");
  assert.equal((await h.service.wait(h.settings.projectDirectory, id("inverse-comfy-a"))).status, "completed");
  await until(() => entered.includes(id("inverse-general-b")));
  gate(id("inverse-general-b")).resolve();
  assert.equal((await h.service.wait(h.settings.projectDirectory, id("inverse-general-b"))).status, "completed");
});

test("混合工作流只要含 ComfyUI 步骤就计入 ComfyUI 池，不占用普通池名额", async t => {
  const { h, entered, gate, submit } = await poolHarness(t, { maxActiveRuns: 1, generalMaxActiveRuns: 1 });
  await submit("mixed-a", mixedDefinition());
  await until(() => entered.includes(id("mixed-a")));
  await submit("mixed-b", mixedDefinition());
  await submit("mixed-general");
  await until(() => entered.includes(id("mixed-general")));
  const metrics = h.service.metrics();
  assert.equal(metrics.comfyuiActive, 1); assert.equal(metrics.comfyuiQueued, 1);
  assert.equal(metrics.generalActive, 1); assert.equal(metrics.generalQueued, 0);
  gate(id("mixed-a")).resolve(); gate(id("mixed-general")).resolve();
  assert.equal((await h.service.wait(h.settings.projectDirectory, id("mixed-a"))).status, "completed");
  assert.equal((await h.service.wait(h.settings.projectDirectory, id("mixed-general"))).status, "completed");
  await until(() => entered.includes(id("mixed-b")));
  gate(id("mixed-b")).resolve();
  assert.equal((await h.service.wait(h.settings.projectDirectory, id("mixed-b"))).status, "completed");
});

test("取消只回收所属池名额：排队取消即时出队，执行中取消释放 ComfyUI 计数", async t => {
  const { h, entered, gate, submit } = await poolHarness(t, { maxActiveRuns: 1, generalMaxActiveRuns: 1 });
  await submit("cancel-comfy-active", comfyDefinition());
  await until(() => entered.includes(id("cancel-comfy-active")));
  await submit("cancel-comfy-queued", comfyDefinition());
  await submit("cancel-general-active");
  await until(() => entered.includes(id("cancel-general-active")));
  assert.equal(h.service.metrics().comfyuiQueued, 1); assert.equal(h.service.metrics().queued, 1);
  assert.equal((await h.service.cancel(h.settings.projectDirectory, id("cancel-comfy-queued"))).status, "cancelled");
  let metrics = h.service.metrics();
  assert.equal(metrics.comfyuiQueued, 0); assert.equal(metrics.generalQueued, 0); assert.equal(metrics.queued, 0);
  assert.equal(metrics.comfyuiActive, 1); assert.equal(metrics.generalActive, 1);
  assert.equal((await h.service.cancel(h.settings.projectDirectory, id("cancel-comfy-active"))).status, "cancelling");
  assert.equal((await h.service.wait(h.settings.projectDirectory, id("cancel-comfy-active"))).status, "cancelled");
  await until(() => h.service.metrics().active === 1);
  metrics = h.service.metrics();
  assert.equal(metrics.comfyuiActive, 0); assert.equal(metrics.comfyuiQueued, 0);
  assert.equal(metrics.generalActive, 1); assert.equal(metrics.generalQueued, 0);
  assert.equal((await h.service.getRun(h.settings.projectDirectory, id("cancel-comfy-queued")))?.status, "cancelled");
  gate(id("cancel-general-active")).resolve();
  assert.equal((await h.service.wait(h.settings.projectDirectory, id("cancel-general-active"))).status, "completed");
  assert.equal(entered.filter(runId => runId === id("cancel-comfy-queued")).length, 0);
  await until(() => h.service.metrics().active === 0);
  assert.equal(h.service.metrics().queued, 0);
});

test("重启恢复排队任务时按持久化工作流重新分池，池计数与放行互不干扰", async t => {
  const { gate } = gateMap();
  const entered: string[] = [];
  const h = await harness(t, { executor: { kind: "fake", async execute({ runId, signal }) { entered.push(runId); await waitForAbortable(gate(runId).promise, signal); return { value: runId }; } } });
  const comfyA = id("recover-comfy-a"), comfyB = id("recover-comfy-b"), generalA = id("recover-general-a"), generalB = id("recover-general-b");
  for (const [runId, definition] of [[comfyA, comfyDefinition()], [generalA, workflow()], [comfyB, comfyDefinition()], [generalB, workflow()]] as const) await h.service.submit(submission(runId, definition));
  const recovered = new RunService({ store: h.store, executors: h.executors, loadSettings: async () => h.settings, maxActiveRuns: 1, getConcurrencyLimits: () => ({ maxActiveRuns: 1, generalMaxActiveRuns: 1 }) });
  let closed = false;
  const close = async () => { if (closed) return; closed = true; await recovered.shutdown(100); };
  t.after(close);
  try {
    await recovered.start();
    await until(() => entered.includes(comfyA) && entered.includes(generalA));
    let metrics = recovered.metrics();
    assert.equal(metrics.active, 2); assert.equal(metrics.queued, 2);
    assert.equal(metrics.comfyuiActive, 1); assert.equal(metrics.comfyuiQueued, 1);
    assert.equal(metrics.generalActive, 1); assert.equal(metrics.generalQueued, 1);
    assert.equal(h.store.getRun(h.settings.projectDirectory, comfyB)?.status, "queued");
    assert.equal(h.store.getRun(h.settings.projectDirectory, generalB)?.status, "queued");
    gate(comfyA).resolve(); gate(generalA).resolve();
    assert.equal((await recovered.wait(h.settings.projectDirectory, comfyA)).status, "completed");
    assert.equal((await recovered.wait(h.settings.projectDirectory, generalA)).status, "completed");
    await until(() => entered.includes(comfyB) && entered.includes(generalB));
    metrics = recovered.metrics();
    assert.equal(metrics.comfyuiActive, 1); assert.equal(metrics.generalActive, 1); assert.equal(metrics.queued, 0);
    gate(comfyB).resolve(); gate(generalB).resolve();
    assert.equal((await recovered.wait(h.settings.projectDirectory, comfyB)).status, "completed");
    assert.equal((await recovered.wait(h.settings.projectDirectory, generalB)).status, "completed");
  } finally { await close(); }
});

test("调高只放行对应池、调低不取消在途任务；两值同一 revision 保存", async t => {
  const { h, config, entered, gate, submit } = await poolHarness(t, { maxActiveRuns: 1, generalMaxActiveRuns: 1 });
  await submit("limit-comfy-a", comfyDefinition());
  await submit("limit-general-a");
  await submit("limit-comfy-b", comfyDefinition());
  await submit("limit-comfy-c", comfyDefinition());
  await submit("limit-general-b");
  await until(() => entered.length === 2);
  let metrics = h.service.metrics();
  assert.equal(metrics.comfyuiActive, 1); assert.equal(metrics.comfyuiQueued, 2);
  assert.equal(metrics.generalActive, 1); assert.equal(metrics.generalQueued, 1);
  // 只调高 ComfyUI 池：只放行排队中的 ComfyUI 运行，普通池仍按 1 约束；省略的 general 保持生效值。
  config.update({ revision: 0, maxActiveRuns: 2 }, authorize);
  assert.deepEqual(config.getLimits(), { maxActiveRuns: 2, generalMaxActiveRuns: 1 });
  await until(() => entered.includes(id("limit-comfy-b")));
  metrics = h.service.metrics();
  assert.equal(metrics.comfyuiActive, 2); assert.equal(metrics.comfyuiQueued, 1);
  assert.equal(metrics.generalActive, 1); assert.equal(metrics.generalQueued, 1);
  assert.equal(entered.includes(id("limit-general-b")), false);
  // 一次 revision 同时调低 ComfyUI、调高普通池：在途运行不被打断，普通池立即补位。
  config.update({ revision: 1, maxActiveRuns: 1, generalMaxActiveRuns: 2 }, authorize);
  assert.deepEqual(config.getLimits(), { maxActiveRuns: 1, generalMaxActiveRuns: 2 });
  await until(() => entered.includes(id("limit-general-b")));
  metrics = h.service.metrics();
  assert.equal(metrics.active, 4); assert.equal(metrics.queued, 1);
  assert.equal(metrics.comfyuiActive, 2); assert.equal(metrics.comfyuiQueued, 1);
  assert.equal(metrics.generalActive, 2); assert.equal(metrics.generalQueued, 0);
  // 调低只影响后续放行：空出的 ComfyUI 名额不越过新上限补位。
  gate(id("limit-comfy-a")).resolve();
  assert.equal((await h.service.wait(h.settings.projectDirectory, id("limit-comfy-a"))).status, "completed");
  await until(() => h.service.metrics().active === 3);
  assert.equal(entered.includes(id("limit-comfy-c")), false);
  assert.equal(h.service.metrics().comfyuiActive, 1); assert.equal(h.service.metrics().comfyuiQueued, 1);
  // 再调高立即放行剩余排队运行。
  config.update({ revision: 2, maxActiveRuns: 2 }, authorize);
  await until(() => entered.includes(id("limit-comfy-c")));
  assert.equal(h.service.metrics().comfyuiActive, 2); assert.equal(h.service.metrics().queued, 0);
  for (const name of ["limit-general-a", "limit-comfy-b", "limit-general-b", "limit-comfy-c"]) gate(id(name)).resolve();
  for (const name of ["limit-general-a", "limit-comfy-b", "limit-general-b", "limit-comfy-c"]) assert.equal((await h.service.wait(h.settings.projectDirectory, id(name))).status, "completed");
  await until(() => h.service.metrics().active === 0);
  assert.equal(h.service.metrics().comfyuiActive, 0); assert.equal(h.service.metrics().generalActive, 0);
});
