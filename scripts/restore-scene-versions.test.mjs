import assert from "node:assert/strict";
import test from "node:test";
import { planSceneVersionRestore, assertUntargetedWorkspacePreserved, versionContentHash } from "./restore-scene-versions.mjs";

const SCENE = "scene_audio";
const OTHER = "scene_other";
const scene = { id: SCENE, title: "AI参考生视频" };
const workflow = { sceneId: SCENE, name: SCENE, inputs: [{ key: "prompt", type: "text" }], steps: [{ id: "s1", name: "生成", kind: "manual", inputs: [], outputs: [{ key: "video", type: "video_list" }] }], outputs: [{ key: "result", type: "video_list", sourceRef: "step.s1.outputs.video" }] };

function version(id, publishedAt, title = "AI参考生视频") {
  const snapshotScene = { ...scene, title };
  const snapshotWorkflow = structuredClone(workflow);
  const base = { id, publishedAt, scene: snapshotScene, workflow: snapshotWorkflow, optionPresets: [] };
  return { ...base, version: versionContentHash(base) };
}

function makeWorkspace(versions, publishedVersionId) {
  return {
    format: "zane-studio.workspace/v1",
    revision: 42,
    scenes: [scene, { id: OTHER, title: "其他场景" }],
    workflows: { [SCENE]: workflow, [OTHER]: { sceneId: OTHER, name: OTHER } },
    optionPresets: [],
    drafts: [{ id: "draft-1", title: "保留草稿" }],
    sceneVersions: {
      [SCENE]: { publishedVersionId, versions },
      [OTHER]: { publishedVersionId: "other-v", versions: [version("other-v", "2026-10-01T00:00:00.000Z")] },
    },
  };
}

test("restores only the missing historical versions and keeps the current publication", () => {
  const older = [version("v1", "2026-10-01T00:00:00.000Z"), version("v2", "2026-10-02T00:00:00.000Z"), version("v3", "2026-10-03T00:00:00.000Z")];
  const current = version("v3", "2026-11-20T10:13:00.180Z"); // re-published same id after recovery
  const workspace = makeWorkspace([current], "v3");
  const backup = makeWorkspace(older, "v3");
  const plan = planSceneVersionRestore({ workspace, backup, sceneId: SCENE });
  assert.deepEqual(plan.restoredVersions.map(item => item.versionId), ["v1", "v2"]);
  assert.equal(plan.versionCountBefore, 1);
  assert.equal(plan.versionCountAfter, 3);
  assert.equal(plan.publishedVersionId, "v3");
  assert.deepEqual(plan.desired.sceneVersions[SCENE].versions.map(item => item.id), ["v1", "v2", "v3"]);
  assert.deepEqual(plan.desired.sceneVersions[SCENE].versions.find(item => item.id === "v3"), current);
  assertUntargetedWorkspacePreserved(workspace, plan.desired, SCENE);
});

test("an unchanged catalog is a no-op plan", () => {
  const versions = [version("v1", "2026-10-01T00:00:00.000Z")];
  const plan = planSceneVersionRestore({ workspace: makeWorkspace(versions, "v1"), backup: makeWorkspace(versions, "v1"), sceneId: SCENE });
  assert.deepEqual(plan.restoredVersions, []);
  assert.equal(plan.versionCountAfter, 1);
});

test("a tampered snapshot is rejected instead of being written", () => {
  const backup = makeWorkspace([version("v1", "2026-10-01T00:00:00.000Z")], "v1");
  backup.sceneVersions[SCENE].versions[0].workflow.name = "被篡改";
  assert.throws(() => planSceneVersionRestore({ workspace: makeWorkspace([], null), backup, sceneId: SCENE }), /does not match its hash/);
});

test("a live version with the same id but different content is a hard conflict", () => {
  const workspace = makeWorkspace([version("v1", "2026-11-20T00:00:00.000Z", "恢复后的标题")], "v1");
  const backup = makeWorkspace([version("v1", "2026-10-01T00:00:00.000Z")], "v1");
  assert.throws(() => planSceneVersionRestore({ workspace, backup, sceneId: SCENE }), /different content/);
});

test("restore refuses to silently drop versions beyond the ten-entry catalog", () => {
  const versions = Array.from({ length: 10 }, (_, index) => version("b" + index, `2026-09-${String(index + 1).padStart(2, "0")}T00:00:00.000Z`));
  const workspace = makeWorkspace([version("live", "2026-11-20T10:13:00.180Z")], "live");
  assert.throws(() => planSceneVersionRestore({ workspace, backup: makeWorkspace(versions, "b9"), sceneId: SCENE }), /refusing to drop/);
});

test("an unknown scene fails closed", () => {
  const workspace = makeWorkspace([version("v1", "2026-10-01T00:00:00.000Z")], "v1");
  assert.throws(() => planSceneVersionRestore({ workspace, backup: workspace, sceneId: "scene_missing" }), /not present/);
});

test("the preservation guard detects edits outside the target catalog", () => {
  const versions = [version("v1", "2026-10-01T00:00:00.000Z")];
  const workspace = makeWorkspace(versions, "v1");
  const changedDraft = structuredClone(workspace); changedDraft.drafts = [];
  assert.throws(() => assertUntargetedWorkspacePreserved(workspace, changedDraft, SCENE), /drafts/);
  const changedOther = structuredClone(workspace); changedOther.sceneVersions[OTHER].versions.push(version("other-2", "2026-10-05T00:00:00.000Z"));
  assert.throws(() => assertUntargetedWorkspacePreserved(workspace, changedOther, SCENE), /sceneVersions\.scene_other/);
  const changedPublished = structuredClone(workspace); changedPublished.sceneVersions[SCENE].publishedVersionId = null;
  assert.throws(() => assertUntargetedWorkspacePreserved(workspace, changedPublished, SCENE), /publishedVersionId/);
  const rewritten = structuredClone(workspace);
  rewritten.sceneVersions[SCENE].versions[0] = { ...rewritten.sceneVersions[SCENE].versions[0], publishedAt: "2026-12-01T00:00:00.000Z" };
  assert.throws(() => assertUntargetedWorkspacePreserved(workspace, rewritten, SCENE), /was rewritten/);
});
