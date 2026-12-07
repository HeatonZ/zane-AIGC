import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { updateSceneDraft } from "../ai/sceneSchemas.js";
import type { RunWorkflowDefinition } from "./types.js";
import { mergeVideoScenes, MERGED_VIDEO_SCENE_ID, MERGED_VIDEO_SCENE_TITLE } from "./videoSceneMerge.js";

const source = JSON.parse(readFileSync(new URL("../../examples/scenes/video-scene-merge-source.json", import.meta.url), "utf8")).workflow as RunWorkflowDefinition;

test("merge keeps the reference scene identity and adds first/last frame inputs", () => {
  const merged = mergeVideoScenes(source);
  assert.equal(merged.sceneId, MERGED_VIDEO_SCENE_ID);
  assert.equal(MERGED_VIDEO_SCENE_TITLE, "AI视频生成");
  const keys = merged.inputs.map(field => field.key);
  assert.deepEqual(keys.slice(-2), ["first_frame", "last_frame"]);
  for (const key of ["first_frame", "last_frame"]) {
    const field = merged.inputs.find(item => item.key === key)!;
    assert.equal(field.type, "image_list");
    assert.equal(field.required, false);
    assert.equal(field.maximum, 1);
  }
  assert.equal(merged.inputs.find(field => field.key === "references")!.required, false);
  assert.ok(updateSceneDraft.safeParse({ revision: "a".repeat(64), workflow: merged }).success);
});

test("route guards reject mixed Tela roles and keep existing media guards", () => {
  const merged = mergeVideoScenes(source);
  const code = merged.steps.find(step => step.id === "tela_video_parameters")!.capabilityConfig!.code as string;
  const run = new Function("inputs", code) as (inputs: Record<string, unknown>) => Record<string, number>;
  const compute = (extra: Record<string, unknown> = {}) => run({ mp: "0.98", ratio: "16:9 (Widescreen)", time: 5, references: [], video_references: [], audio_references: [], first_frame: [], last_frame: [], ...extra });
  assert.equal(compute().reference_count, 0);
  assert.equal(compute({ first_frame: ["a.png"] }).frame_count, 1);
  assert.equal(compute({ references: ["r.png"] }).reference_count, 1);
  assert.throws(() => compute({ first_frame: ["a.png"], references: ["r.png"] }), /不能与参考图/);
  assert.throws(() => compute({ video_references: ["v1", "v2"] }), /参考视频最多 1 段/);
  assert.throws(() => compute({ audio_references: ["a1", "a2"], video_references: ["v1"] }), /不能同时带参考视频/);
  assert.deepEqual(mergeVideoScenes(merged), merged);
});
