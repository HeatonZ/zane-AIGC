import assert from "node:assert/strict";
import test from "node:test";
import { bindingAvailability, mediaReferences, publishedSnapshot, referenceMediaWiring } from "./audit-production.mjs";

test("uses the explicitly published version, not the last draft", () => {
  const workspace = { sceneVersions: { a: { publishedVersionId: "v1", versions: [{ id: "v1", workflow: { name: "published" } }, { id: "v2", workflow: { name: "draft" } }] } } };
  assert.equal(publishedSnapshot(workspace, "a").workflow.name, "published");
  assert.equal(publishedSnapshot(workspace, "missing"), undefined);
});
test("unconnected autogrow image/audio ports are valid via node schema", () => {
  const nodes = [{ id: "192", type: "MiniMaxH3ReferenceToVideo", inputProperties: ["prompt"] }];
  const schemas = new Map([["MiniMaxH3ReferenceToVideo", { inputs: [{ name: "ref_images" }, { name: "ref_audios" }] }]]);
  for (const property of ["ref_images", "ref_audios"]) assert.equal(bindingAvailability({ direction: "input", nodeId: "192", property }, nodes, schemas).status, "pass");
});
test("missing media output node is a fallback warning, not proof of failure", () => {
  assert.equal(bindingAvailability({ direction: "output", nodeId: "1092", property: "video" }, [{ id: "92", outputProperties: ["video"] }]).status, "warn");
});
test("unresolvable or ambiguous input targets fail", () => {
  assert.equal(bindingAvailability({ direction: "input", nodeId: "1", property: "bad" }, [{ id: "1", inputProperties: [] }]).status, "fail");
  const nodes = [{ id: "2", inputProperties: ["prompt"] }, { id: "3", inputProperties: ["prompt"] }];
  assert.equal(bindingAvailability({ direction: "input", nodeId: "1", property: "prompt" }, nodes).status, "fail");
});
test("media probes exclude remote URLs, non-media outputs, and unrelated APIs", () => {
  const base = "http://127.0.0.1:8799";
  const url = "/api/v1/runs/abc/media/clip.mp4";
  const outputs = [{ type: "video_list", value: [{ url }, { url }, { url: "https://example.com/video.mp4" }, { url: "/api/settings" }] }, { type: "text", value: "/api/v1/runs/other/media/private.png" }];
  assert.deepEqual(mediaReferences(outputs, base), [{ url: base + url, type: "video_list" }]);
});
test("merged video reference images are audited on the Tela Ref2VA and ComfyUI audio branches", () => {
  const workflow = { steps: [
    { id: "tela_reference_video", kind: "capability", capabilityId: "core.tela", inputs: [{ key: "references", sourceRef: "input.references", referenceType: "image_list" }] },
    { id: "step_mul09e0j_3", kind: "comfyui", comfyui: { workflowFile: "Zane/video_双采.json", bindings: [{ key: "references", direction: "input", property: "ref_images", type: "image_list", sourceRef: "input.references" }] } },
  ] };
  assert.equal(referenceMediaWiring(workflow).status, "pass");
  const missingTela = structuredClone(workflow); missingTela.steps[0].inputs = [];
  assert.equal(referenceMediaWiring(missingTela).status, "fail");
  const missingComfy = structuredClone(workflow); missingComfy.steps[1].comfyui.bindings = [];
  assert.equal(referenceMediaWiring(missingComfy).status, "fail");
});
test("historical video reference images keep the ComfyUI binding check", () => {
  const workflow = { steps: [{ id: "video", kind: "comfyui", comfyui: { bindings: [{ key: "references", direction: "input", property: "ref_images", type: "image_list" }] } }] };
  assert.equal(referenceMediaWiring(workflow).status, "pass");
  workflow.steps[0].comfyui.bindings = [];
  assert.equal(referenceMediaWiring(workflow).status, "fail");
});
