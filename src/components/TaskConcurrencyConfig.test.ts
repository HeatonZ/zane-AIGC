import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { loadTaskConcurrency, saveTaskConcurrency } from "../lib/api";
import { validTaskConcurrency, workerCounts } from "./TaskConcurrencyConfig";

const originalFetch = globalThis.fetch;
afterEach(() => { globalThis.fetch = originalFetch; });

test("并发UI校验：空值、非整数、超范围禁用保存", () => {
  for (const value of ["", " ", "0", "33", "1.5", "NaN", "oops"]) assert.equal(validTaskConcurrency(value), false, value);
  for (const value of ["1", "2", "32"]) assert.equal(validTaskConcurrency(value), true, value);
});
test("并发UI客户端 v2：读取步骤上限快照，写入 canonical 字段与 revision，运行/步骤计数分开", async () => {
  const calls: Array<{ path: string; init?: RequestInit }> = [];
  const snapshot = {
    format: "zane-studio.task-concurrency/v2" as const, id: "task-concurrency" as const, revision: 4,
    maxActiveGpuSteps: 3, defaultMaxActiveGpuSteps: 2, maxActiveGeneralSteps: 8, defaultMaxActiveGeneralSteps: 8,
    maxActiveRuns: 3, generalMaxActiveRuns: 8, source: "saved" as const, scope: "system" as const,
    applyPolicy: "immediate_without_interrupting_active_steps" as const,
    worker: {
      activeRuns: 2, queuedRuns: 3, preparingRuns: 0, gpuActiveSteps: 1, gpuQueuedSteps: 2, generalActiveSteps: 4, generalQueuedSteps: 5,
      active: 2, queued: 3, preparing: 0, comfyuiActive: 1, comfyuiQueued: 2, generalActive: 4, generalQueued: 5,
    },
    nextAction: "update_with_revision" as const,
  };
  globalThis.fetch = async (input, init) => {
    calls.push({ path: String(input), init });
    return new Response(JSON.stringify(snapshot), { headers: { "Content-Type": "application/json" } });
  };
  assert.deepEqual(await loadTaskConcurrency(), snapshot);
  assert.equal(calls[0].path, "/api/v1/settings/task-concurrency");
  // 运行生命周期计数与步骤资源计数分开取，不能拿旧 active/comfyuiActive 冒充步骤数。
  assert.deepEqual(workerCounts(snapshot), {
    activeRuns: 2, queuedRuns: 3, preparingRuns: 0,
    gpuActiveSteps: 1, gpuQueuedSteps: 2, generalActiveSteps: 4, generalQueuedSteps: 5,
  });
  await saveTaskConcurrency({ revision: 4, maxActiveGpuSteps: 2, maxActiveGeneralSteps: 7 });
  assert.equal(calls[1].init?.method, "PATCH"); assert.deepEqual(JSON.parse(calls[1].init?.body as string), { revision: 4, maxActiveGpuSteps: 2, maxActiveGeneralSteps: 7 });
  for (const mode of ["conflict", "lost"] as const) {
    let writes = 0;
    globalThis.fetch = async () => {
      writes++;
      if (mode === "lost") throw new TypeError("receipt lost");
      return new Response(JSON.stringify({ error: "changed", code: "RESOURCE_REVISION_CONFLICT" }), { status: 409, headers: { "Content-Type": "application/json" } });
    };
    await assert.rejects(saveTaskConcurrency({ revision: 4, maxActiveGpuSteps: 2 }));
    assert.equal(writes, 1);
  }
});