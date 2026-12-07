import assert from "node:assert/strict";
import test from "node:test";
import { VIDEO_SAMPLING_TARGETS } from "./migrate-video-dual-sampling.mjs";

// The merged AI video scene already carries the dual-sampling ComfyUI step and
// merged reference bindings; running the legacy migration there must not be a
// migration target.
test("dual-sampling migration excludes the merged AI video scene", () => {
  const mergedSceneId = "scene_3a95a9cb-ed5e-468f-aac9-59b670b1f979";
  const ids = VIDEO_SAMPLING_TARGETS.map((target) => target.sceneId);
  assert.equal(ids.includes(mergedSceneId), false);
  assert.deepEqual(
    [...ids].sort(),
    ["scene_e3ef7b38-2c2c-4f0a-9ab4-ddc729ba67af", "scene_long_text_to_video"].sort(),
  );
});