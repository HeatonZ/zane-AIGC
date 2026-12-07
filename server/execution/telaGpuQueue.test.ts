import assert from "node:assert/strict";
import { test } from "node:test";
import { TelaGpuQueue } from "./telaGpuQueue.js";
import { deferred } from "../testing/testSupport.js";

test("Tela waits for concurrent ComfyUI work and holds the GPU until its child exits", async () => {
  const queue = new TelaGpuQueue();
  const timeline: string[] = [];
  const comfyDone = deferred<void>();
  const telaDone = deferred<void>();
  const entered = deferred<void>();
  const comfy = queue.shared(async () => { timeline.push("comfy-start"); await comfyDone.promise; });
  const secondComfy = queue.shared(async () => { timeline.push("comfy-parallel"); });
  const tela = queue.exclusive(async () => { timeline.push("tela-start"); entered.resolve(); await telaDone.promise; });
  const laterComfy = queue.shared(async () => { timeline.push("comfy-after"); });
  await secondComfy;
  assert.deepEqual(timeline, ["comfy-start", "comfy-parallel"]);
  comfyDone.resolve();
  await entered.promise;
  assert.deepEqual(timeline, ["comfy-start", "comfy-parallel", "tela-start"]);
  telaDone.resolve();
  await Promise.all([comfy, tela, laterComfy]);
  assert.deepEqual(timeline, ["comfy-start", "comfy-parallel", "tela-start", "comfy-after"]);
});
