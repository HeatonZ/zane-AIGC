import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import test from "node:test";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { caseLimits, hasMergedReferenceBinding, realCases, prepareFrontendMedia } from "./e2e-production-real.mjs";
const fixtureRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../.local/production-real-e2e-20261001/fixtures");
// Real-environment e2e fixtures live only where the harness captured them; on
// machines without them the suite must skip, not fail.
const skipReason = existsSync(fixtureRoot) ? false : "e2e fixtures not present on this machine";

test("exactly one bounded fixture definition for each of nine distinct production scenes", { skip: skipReason }, () => {
  const cases = realCases(fixtureRoot);
  assert.equal(cases.length, 9);
  assert.equal(new Set(cases.map(item => item.sceneId)).size, 9);
  assert.equal(new Set(cases.map(item => item.slug)).size, 9);
  assert.deepEqual(cases.map(item => item.slug), ["01-text-to-image", "02-image-to-image", "03-merged-video", "04-yanyu", "06-comfy-test", "07-video-no-design", "08-h3-digital-human", "09-long-text-video", "10-commerce-ai"]);
  const merged = cases.find(item => item.slug === "03-merged-video");
  assert.match(merged.inputs.prompt, /参考图/);
  assert.equal("thought" in merged.inputs, false);
  assert.ok(cases.every(item => ["image", "video"].includes(item.expected)));
});
test("merged video reference case requires the executed Tela ref2va step", { skip: skipReason }, () => {
  const run = {
    workflow: { steps: [{ id: "tela_reference_video", inputs: [{ key: "references", sourceRef: "input.references" }] }] },
    steps: [{ stepId: "tela_reference_video", status: "completed" }],
  };
  assert.equal(hasMergedReferenceBinding(run), true);
  assert.equal(hasMergedReferenceBinding({ ...run, steps: [{ stepId: "tela_reference_video", status: "skipped" }] }), false);
  assert.equal(hasMergedReferenceBinding({ ...run, workflow: { steps: [{ id: "tela_reference_video", inputs: [{ key: "references", sourceRef: "input.other" }] }] } }), false);
  assert.equal(hasMergedReferenceBinding({ ...run, workflow: { steps: [{ id: "step_mul09e0j_3", comfyui: { bindings: [{ direction: "input", type: "image", sourceRef: "input.references" }] } }] } }), false);
});
test("real commerce and long video stay within a one-shot minimum", { skip: skipReason }, () => {
  const cases = realCases(fixtureRoot);
  assert.deepEqual(cases.find(item => item.sceneId === "commerce_pack").inputs.shot_types, ["hero"]);
  assert.equal(cases.find(item => item.sceneId === "scene_long_text_to_video").inputs.target_seconds, 5);
  assert.ok(cases.filter(item => item.inputs.time).every(item => item.inputs.time === 5));
});
test("references are original local test fixtures, not user media or remote URLs", { skip: skipReason }, () => {
  for (const item of realCases(fixtureRoot)) {
    for (const key of ["reference_images", "references", "images", "character_assets", "audio"]) {
      for (const file of item.inputs[key] ?? []) {
        assert.ok(path.isAbsolute(file));
        assert.ok(file.startsWith(fixtureRoot + path.sep));
        assert.match(path.basename(file), /^synthetic-/);
      }
    }
  }
});
test("a changed published schema fails before a paid submission", { skip: skipReason }, () => {
  const definition = realCases(fixtureRoot)[0];
  assert.throws(() => caseLimits(definition, { inputs: [{ key: "new_required", required: true }], steps: [] }), /Missing required input/);
  assert.doesNotThrow(() => caseLimits(definition, { inputs: [{ key: "thought", required: true }], steps: [] }));
});
test("approval gates are not automatically approved by the generator harness", { skip: skipReason }, () => {
  assert.throws(() => caseLimits(realCases(fixtureRoot)[0], { inputs: [], steps: [{ review: { enabled: true } }] }), /manual testing/);
});

test("special native workflows include a scene fixture and frontend-uploaded audio metadata", { skip: skipReason }, async () => {
  const cases = realCases(fixtureRoot);
  const long = cases.find(item => item.sceneId === "scene_long_text_to_video");
  assert.equal(long.inputs.scene_assets.length, 1);
  assert.match(long.inputs.production_notes, /scenes=\[1\]/);
  const h3 = cases.find(item => item.sceneId === "scene_h3_long_video");
  const calls = [];
  const input = await prepareFrontendMedia(h3.inputs, [{ key: "audio", type: "audio_list" }, { key: "reference_images", type: "image_list" }], async (kind, file) => {
    calls.push({ kind, file });
    return { kind, filename: path.basename(file), subfolder: "e2e", type: "input" };
  });
  assert.deepEqual(calls.map(item => item.kind), ["audio", "image"]);
  assert.equal(input.audio[0].type, "input");
  assert.equal(input.audio[0].kind, "audio");
  assert.equal(typeof h3.inputs.audio[0], "string", "original fixture definition remains immutable");
});

test("already uploaded attachments and non-media arrays are not uploaded again", { skip: skipReason }, async () => {
  const attachment = { filename: "synthetic.png", subfolder: "e2e", type: "input" };
  const inputs = { reference_images: [attachment], shot_types: ["hero"] };
  const prepared = await prepareFrontendMedia(inputs, [{ key: "reference_images", type: "image_list" }, { key: "shot_types", type: "json" }], async () => { throw Error("unexpected duplicate upload"); });
  assert.deepEqual(prepared, inputs);
});
