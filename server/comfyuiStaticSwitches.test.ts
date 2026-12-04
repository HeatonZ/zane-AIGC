import assert from "node:assert/strict";
import { test } from "node:test";
import { specializeComfyStaticSwitches, COMFY_STATIC_SWITCH_CONTRACT } from "./comfyuiStaticSwitches.js";
const graph = (value: unknown = false) => ({
  flag: { class_type: "PrimitiveBoolean", inputs: { value } },
  switch: { class_type: "ComfySwitchNode", inputs: { switch: ["flag", 0], on_false: ["first", 0], on_true: ["guide", 0] } },
  first: { class_type: "TestSource", inputs: {} }, guide: { class_type: "TestGuide", inputs: { video: ["load", 0] } },
  load: { class_type: "LoadVideo", inputs: { file: "missing-sample.mp4" } },
  output: { class_type: "SaveVideo", inputs: { video: ["switch", 0] } },
});
test("static false keeps IDs/source graph but disconnects guide and missing loader from output", () => {
  const source = graph(), before = structuredClone(source), result = specializeComfyStaticSwitches(source);
  assert.deepEqual(source, before); assert.deepEqual(Object.keys(result), Object.keys(source));
  assert.deepEqual(result.switch.inputs, { switch: ["flag", 0], on_false: ["first", 0] });
  assert.deepEqual(result.load, source.load); assert.deepEqual(result.output, source.output);
});
test("static true keeps the file-free false branch connected; the selected loader stays untouched", () => {
  const source = graph(true), result = specializeComfyStaticSwitches(source);
  assert.deepEqual(result.switch.inputs, { switch: ["flag", 0], on_false: ["first", 0], on_true: ["guide", 0] });
  assert.equal((result.load.inputs as Record<string, unknown>).file, "missing-sample.mp4");
});
test("literal selectors keep the inactive branch unless it resolves files", () => {
  const source = graph(); (source.switch.inputs as Record<string, unknown>).switch = true;
  const inputs = specializeComfyStaticSwitches(source).switch.inputs as Record<string, unknown>;
  assert.deepEqual(inputs, { switch: true, on_false: ["first", 0], on_true: ["guide", 0] });
});
test("real #479 topology keeps both latent branches when the binding selects false", () => {
  for (const selector of [false, true]) {
    const source: Record<string, Record<string, unknown>> = {
      "471": { class_type: "TextEncodeQwenImage21", inputs: { clip: ["472", 0], vae: ["473", 0], prompt: "", resolution: 1536 } },
      "472": { class_type: "CLIPLoader", inputs: { clip_name: "qwen3vl_8b_int8_convrot.safetensors", type: "qwen_image" } },
      "473": { class_type: "VAELoader", inputs: { vae_name: "qwen_image_2.1_vae_bf16.safetensors" } },
      "480": { class_type: "EmptyLatentImage", inputs: { width: ["481", 0], height: ["481", 1], batch_size: 1 } },
      "481": { class_type: "ResolutionSelector", inputs: { aspect_ratio: "16:9 (Widescreen)", megapixels: 2, multiple: 32 } },
      "479": { class_type: "ComfySwitchNode", inputs: { on_false: ["471", 2], on_true: ["480", 0], switch: selector } },
      "487": { class_type: "SamplerCustomAdvanced", inputs: { latent_image: ["479", 0] } },
    };
    const result = specializeComfyStaticSwitches(source);
    // Both links are plain in-graph latents: nothing needs a sample/model file, so the
    // submitted prompt keeps the connection and the switch can still be flipped later.
    assert.deepEqual(result["479"].inputs, { on_false: ["471", 2], on_true: ["480", 0], switch: selector });
    assert.deepEqual(result["480"], source["480"]); assert.deepEqual(result["487"], source["487"]);
  }
});
test("an inactive true branch that reads a sample file is still disconnected", () => {
  const source = graph(); (source.switch.inputs as Record<string, unknown>).switch = false;
  const result = specializeComfyStaticSwitches(source);
  assert.equal(Object.hasOwn(result.switch.inputs as object, "on_true"), false);
});
test("runtime-uploaded media on the inactive branch stays connected", () => {
  const baseline = graph(true);
  const source: ReturnType<typeof graph> & Record<string, { class_type: string; inputs: Record<string, unknown> }> = structuredClone(baseline);
  source.branch = { class_type: "Encode", inputs: { prompt: "" } };
  source.switch.inputs.on_false = ["branch", 0];
  source.upload = { class_type: "LoadImage", inputs: { image: "zane-studio/reference.png" } };
  source.branch.inputs.image = ["upload", 0];
  const events: unknown[] = [];
  const result = specializeComfyStaticSwitches(source, { baseline, onDisconnect: (event) => events.push(event) });
  // The uploaded file exists; dropping link 695 would silently remove a valid UI connection.
  assert.deepEqual(result.switch.inputs, { switch: ["flag", 0], on_false: ["branch", 0], on_true: ["guide", 0] });
  assert.deepEqual(events, []);
});
test("a saved sample cleared by an empty optional binding disconnects the inactive branch", () => {
  const baseline = graph();
  const source = structuredClone(baseline);
  delete (source.load.inputs as Record<string, unknown>).file;
  const events: Array<{ nodeId: string; input: string; reason: string }> = [];
  const result = specializeComfyStaticSwitches(source, { baseline, onDisconnect: (event) => events.push(event) });
  // ComfyUI would otherwise recurse into LoadVideo and reject the missing required file.
  assert.deepEqual(result.switch.inputs, { switch: ["flag", 0], on_false: ["first", 0] });
  assert.deepEqual(events, [{ nodeId: "switch", input: "on_true", reason: "cleared-input" }]);
});
test("an unchanged author sample is reported while runtime replacements stay connected", () => {
  const baseline = graph(true);
  const events: Array<{ nodeId: string; input: string; reason: string }> = [];
  const kept = specializeComfyStaticSwitches(baseline, { baseline, onDisconnect: (event) => events.push(event) });
  assert.deepEqual(kept.switch.inputs, { switch: ["flag", 0], on_false: ["first", 0], on_true: ["guide", 0] });
  assert.deepEqual(events, []);

  const saved = graph(); // switch false: the guide/LoadVideo branch is inactive
  const report: Array<{ nodeId: string; input: string; reason: string }> = [];
  specializeComfyStaticSwitches(saved, { baseline: saved, onDisconnect: (event) => report.push(event) });
  assert.deepEqual(report, [{ nodeId: "switch", input: "on_true", reason: "author-sample" }]);

  const replaced = graph();
  (replaced.load.inputs as Record<string, unknown>).file = "zane-studio/uploaded.mp4";
  const replacedResult = specializeComfyStaticSwitches(replaced, { baseline: saved });
  assert.deepEqual(replacedResult.switch.inputs, { switch: ["flag", 0], on_false: ["first", 0], on_true: ["guide", 0] });
});
test("unknown boolean sources and strings/numbers/null are never coerced", () => {
  for (const value of ["false", "true", 0, 1, null, undefined]) { const source = graph(); source.flag.inputs.value = value; assert.deepEqual(specializeComfyStaticSwitches(source), source); }
  const source = graph(); source.flag.class_type = "CustomBoolean"; assert.deepEqual(specializeComfyStaticSwitches(source), source);
});
test("cyclic selectors and nonzero output slots stay unchanged", () => {
  const source = graph(); source.flag = { class_type: "ComfyNotNode", inputs: { value: ["flag", 0] } } as typeof source.flag;
  assert.deepEqual(specializeComfyStaticSwitches(source), source);
  const other = graph(); other.switch.inputs.switch = ["flag", 1]; assert.deepEqual(specializeComfyStaticSwitches(other), other);
});
test("Boolean not and selected nested switch output resolve without executing nodes", () => {
  const source: Record<string, Record<string, unknown>> = graph();
  source.not = { class_type: "ComfyNotNode", inputs: { value: ["flag", 0] } };
  source.outer = { class_type: "ComfySwitchNode", inputs: { switch: ["inner", 0], on_true: 3, on_false: 4 } };
  source.inner = { class_type: "ComfySwitchNode", inputs: { switch: ["not", 0], on_true: true, on_false: ["unknown", 0] } };
  const result = specializeComfyStaticSwitches(source);
  assert.deepEqual(result.outer.inputs, { switch: ["inner", 0], on_true: 3, on_false: 4 }, "literal inactive values are self-contained and stay");
});
test("other consumers, output nodes and inactive node objects remain untouched", () => {
  const source: Record<string, Record<string, unknown>> = graph(); source.other = { class_type: "SaveVideo", inputs: { video: ["guide", 0] } };
  const result = specializeComfyStaticSwitches(source); assert.deepEqual(result.other, source.other); assert.deepEqual(result.guide, source.guide);
});
test("dynamic branch evaluation remains provider responsibility, selected invalid branch is never hidden", () => {
  const source = graph(); source.flag.class_type = "RandomBoolean";
  assert.deepEqual(specializeComfyStaticSwitches(source), source);
  const selected = graph(true); delete (selected.load.inputs as Record<string, unknown>).file;
  assert.deepEqual(specializeComfyStaticSwitches(selected).load, selected.load);
});
test("unknown custom switches and unrelated nodes remain unchanged; transformation idempotent", () => {
  const source = graph(); source.switch.class_type = "CustomSwitch"; assert.deepEqual(specializeComfyStaticSwitches(source), source);
  const result = specializeComfyStaticSwitches(graph()); assert.deepEqual(specializeComfyStaticSwitches(result), result);
  assert.equal(COMFY_STATIC_SWITCH_CONTRACT.version, 1);
});
