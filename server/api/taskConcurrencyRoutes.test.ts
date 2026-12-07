import assert from "node:assert/strict";
import test from "node:test";
import { taskConcurrencyHarness } from "../testing/taskConcurrencySupport.js";
import { taskConcurrencySettingsSchema } from "../domain/taskConcurrencyContracts.js";

test("并发HTTP v2：管理员共享读写、旧别名兼容、冲突别名拒绝、同时旧revision仅一次成功、不生成", async t => {
  const h = await taskConcurrencyHarness(t);
  const read = await h.request(); assert.equal(read.status, 200); assert.equal(read.headers.get("cache-control"), "no-store");
  const initial = taskConcurrencySettingsSchema.parse(await read.json());
  assert.equal(initial.format, "zane-studio.task-concurrency/v2");
  assert.equal(initial.revision, 0); assert.equal(initial.maxActiveGpuSteps, 2); assert.equal(initial.maxActiveGeneralSteps, 2);
  assert.equal(initial.maxActiveRuns, 2); assert.equal(initial.generalMaxActiveRuns, 2);
  assert.equal(initial.source, "environment"); assert.equal(initial.applyPolicy, "immediate_without_interrupting_active_steps");
  for (const token of ["", h.user.token]) {
    assert.equal((await h.request(token)).status, token ? 403 : 401);
    assert.equal((await h.request(token, { revision: 0, maxActiveGpuSteps: 4 })).status, token ? 403 : 401);
  }
  for (const suffix of ["?limit=1", "?cursor=old", "?projectDirectory=other", "?userId=admin"]) assert.equal((await h.request(h.admin.token, undefined, suffix)).status, 400);
  for (const maxActiveGpuSteps of [0, 33, 1.5, "2", null]) assert.equal((await h.request(h.admin.token, { revision: 0, maxActiveGpuSteps })).status, 400);
  for (const maxActiveGeneralSteps of [0, 33, 1.5, "2", null]) assert.equal((await h.request(h.admin.token, { revision: 0, maxActiveGpuSteps: 2, maxActiveGeneralSteps })).status, 400);
  assert.equal((await h.request(h.admin.token, { revision: 0, maxActiveGpuSteps: 3, ownerUserId: "spoof" })).status, 400);
  assert.equal((await h.request(h.admin.token, { revision: 0, maxActiveGpuSteps: 3, maxActiveRuns: 4 })).status, 400);
  const writes = await Promise.all([3, 4].map(maxActiveGpuSteps => h.request(h.admin.token, { revision: 0, maxActiveGpuSteps })));
  assert.deepEqual(writes.map(response => response.status).sort(), [200, 409]);
  // Simulate a discarded successful receipt. Read back instead of replaying it.
  const current = taskConcurrencySettingsSchema.parse(await (await h.request()).json());
  assert.equal(current.id, initial.id); assert.equal(current.revision, 1); assert.ok([3, 4].includes(current.maxActiveGpuSteps));
  assert.equal(h.service.metrics().maxActiveGpuSteps, current.maxActiveGpuSteps);
  // 旧客户端只写别名：接受，并读回 canonical v2 字段。
  const legacy = await h.request(h.admin.token, { revision: current.revision, maxActiveRuns: 5 });
  const legacySaved = taskConcurrencySettingsSchema.parse(await legacy.json());
  assert.equal(legacySaved.revision, 2); assert.equal(legacySaved.maxActiveGpuSteps, 5); assert.equal(legacySaved.maxActiveGeneralSteps, 2);
  assert.equal(legacySaved.maxActiveRuns, 5); assert.equal(legacySaved.generalMaxActiveRuns, 2);
  const both = await h.request(h.admin.token, { revision: legacySaved.revision, maxActiveGpuSteps: 5, maxActiveGeneralSteps: 4 });
  const bothSaved = taskConcurrencySettingsSchema.parse(await both.json());
  assert.equal(bothSaved.revision, 3); assert.equal(bothSaved.maxActiveGpuSteps, 5); assert.equal(bothSaved.maxActiveGeneralSteps, 4);
  const preserveGeneral = await h.request(h.admin.token, { revision: bothSaved.revision, maxActiveGeneralSteps: 6 });
  const preserved = taskConcurrencySettingsSchema.parse(await preserveGeneral.json());
  assert.equal(preserved.revision, 4); assert.equal(preserved.maxActiveGpuSteps, 5); assert.equal(preserved.maxActiveGeneralSteps, 6);
  assert.equal(h.service.metrics().maxActiveGpuSteps, 5); assert.equal(h.service.metrics().maxActiveGeneralSteps, 6);
  assert.equal((await h.request(h.admin.token, { revision: preserved.revision, maxActiveGpuSteps: 5, maxActiveRuns: 6 })).status, 400);
  assert.equal(h.config.read().revision, 4);
  assert.equal(h.store.listRuns(h.settings.projectDirectory).runs.length, 0); assert.equal(h.executions, 0);
});

test("并发权限：管理员凭证失效后不可继续写入配置", async t => {
  const h = await taskConcurrencyHarness(t);
  await h.access.create({ userId: "backup-admin", username: "backupadmin", displayName: "backup", password: "isolated-concurrency-password", role: "admin" });
  h.access.update({ userId: h.admin.user.id, revision: h.admin.user.revision, role: "user" });
  assert.equal((await h.request(h.admin.token, { revision: 0, maxActiveGpuSteps: 6 })).status, 401);
  assert.equal(h.config.read().revision, 0);
});