import assert from "node:assert/strict";
import { readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";
import type { CapabilityPackage, CapabilityRuntime } from "../capabilities/package.js";
import codeStepFactory from "../capabilities/packages/codeStep.js";
import type { RunWorkflowDefinition } from "../domain/types.js";
import { createRuntimeMediaValue } from "../runtimeValue.js";
import { harness, id, temporaryDirectory } from "../testing/testSupport.js";
import {
  mergeVideoScenes,
  MERGED_VIDEO_COMFY_STEP_ID,
  MERGED_VIDEO_FL2VA_STEP_ID,
  MERGED_VIDEO_REF2VA_STEP_ID,
} from "../domain/videoSceneMerge.js";

const source = JSON.parse(readFileSync(new URL("../../examples/scenes/video-scene-merge-source.json", import.meta.url), "utf8")).workflow as RunWorkflowDefinition;
const codePackage = await codeStepFactory({
  async llm() { throw new Error("不应调用大模型"); },
  async comfyui() { throw new Error("不应调用 ComfyUI"); },
  async condition() { throw new Error("不应调用条件适配器"); },
} as CapabilityRuntime) as CapabilityPackage;

test("merged video workflow selects FL2VA, Ref2VA and ComfyUI branches without mixing media", async t => {
  const workflow = mergeVideoScenes(source);
  const called: string[] = [];
  for (const stepId of [MERGED_VIDEO_FL2VA_STEP_ID, MERGED_VIDEO_REF2VA_STEP_ID, MERGED_VIDEO_COMFY_STEP_ID]) {
    const step = workflow.steps.find(item => item.id === stepId)!;
    step.kind = "video_fixture";
    step.capabilityId = undefined;
    step.capabilityConfig = undefined;
    step.outputs = [{ key: "result", type: "video_list" }];
  }
  const h = await harness(t, {
    executor: {
      kind: "video_fixture",
      async execute({ step }) {
        called.push(step.id);
        return { result: ["output.mp4"] };
      },
    },
  });
  h.executors.registerCapability(codePackage);
  await h.service.start();
  const mediaRoot = await temporaryDirectory(t);
  const mediaPath = (name: string) => {
    const file = path.join(mediaRoot, name);
    writeFileSync(file, Buffer.from("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000a49444154789c6300010000050001", "hex"));
    return file;
  };
  const media = (kind: "image" | "audio", name: string) => createRuntimeMediaValue(kind, [mediaPath(name)]);
  const base = { prompt: "测试", time: 5, mp: "0.98", ratio: "16:9 (Widescreen)" };
  const submit = async (name: string, values: Record<string, unknown>) => {
    called.length = 0;
    await h.service.submit({ runId: id(name), workflow: structuredClone(workflow), inputValues: values });
    const done = await h.service.wait(h.settings.projectDirectory, id(name));
    assert.equal(done.status, "completed", done.error);
    assert.deepEqual(done.outputs.find(item => item.key === "result")?.value, ["output.mp4"]);
    return { called: [...called] };
  };
  assert.deepEqual((await submit("video-text", base)).called, [MERGED_VIDEO_FL2VA_STEP_ID]);
  assert.deepEqual((await submit("video-frame", { ...base, first_frame: media("image", "frame.png") })).called, [MERGED_VIDEO_FL2VA_STEP_ID]);
  assert.deepEqual((await submit("video-reference", { ...base, references: media("image", "ref.png") })).called, [MERGED_VIDEO_REF2VA_STEP_ID]);
  const multiAudio = createRuntimeMediaValue("audio", [mediaPath("a1.wav"), mediaPath("a2.wav")]);
  assert.deepEqual((await submit("video-multiaudio", { ...base, references: media("image", "multi-ref.png"), audio_references: multiAudio })).called, [MERGED_VIDEO_COMFY_STEP_ID]);
});
