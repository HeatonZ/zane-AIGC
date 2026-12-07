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

test("Qwen3-TTS and other exclusive GPU steps share one exclusion queue", async () => {
  const queue = new TelaGpuQueue();
  const timeline: string[] = [];
  const qwenDone = deferred<void>();
  const qwenEntered = deferred<void>();
  const qwen = queue.exclusive(async () => { timeline.push("qwen-start"); qwenEntered.resolve(); await qwenDone.promise; });
  const tela = queue.exclusive(async () => { timeline.push("tela-start"); });
  const video = queue.exclusive(async () => { timeline.push("video-start"); });
  const comfy = queue.shared(async () => { timeline.push("comfy-start"); });
  await qwenEntered.promise;
  assert.deepEqual(timeline, ["qwen-start"]);
  qwenDone.resolve();
  await Promise.all([qwen, tela, video, comfy]);
  assert.deepEqual(timeline, ["qwen-start", "tela-start", "video-start", "comfy-start"]);
});
