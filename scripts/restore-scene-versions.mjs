/**
 * Restore missing historical publications for ONE scene from a pre-delete snapshot.
 *
 * Scope: append immutable version snapshots that are absent from the live catalog.
 * Never rewrites an existing version, never changes publishedVersionId, never
 * touches scenes/workflows/presets/drafts or any other scene's version record.
 * Dry-run by default; --apply performs one revision-checked /api/workspace/merge.
 */
import assert from "node:assert/strict";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import { parseArgs } from "node:util";
import { pathToFileURL } from "node:url";
import { sceneContent, sceneContentHash } from "../server/domain/sceneContent.ts";

export const MAX_SCENE_VERSIONS = 10;

export function versionContentHash(version) {
  const scene = version?.scene, workflow = version?.workflow;
  assert.ok(scene && typeof scene === "object", "Version snapshot has no scene");
  assert.ok(workflow && typeof workflow === "object", "Version snapshot has no workflow");
  return sceneContentHash(sceneContent(scene, workflow, Array.isArray(version.optionPresets) ? version.optionPresets : []));
}

function byPublishedAt(left, right) {
  const order = String(left.publishedAt).localeCompare(String(right.publishedAt));
  return order !== 0 ? order : String(left.id).localeCompare(String(right.id));
}

/** Every collection other than sceneVersions[sceneId] must be byte-identical. */
export function assertUntargetedWorkspacePreserved(before, after, sceneId) {
  for (const key of ["format", "scenes", "workflows", "optionPresets", "drafts"]) {
    assert.deepEqual(after[key], before[key], `Unexpected change to workspace.${key}`);
  }
  assert.deepEqual(Object.keys(after.sceneVersions ?? {}).sort(), Object.keys(before.sceneVersions ?? {}).sort(), "Unexpected sceneVersions key set change");
  for (const id of Object.keys(before.sceneVersions ?? {})) {
    if (id !== sceneId) assert.deepEqual(after.sceneVersions[id], before.sceneVersions[id], `Unexpected change to sceneVersions.${id}`);
  }
  assert.equal(after.sceneVersions[sceneId].publishedVersionId, before.sceneVersions[sceneId].publishedVersionId, "publishedVersionId must not change");
  const afterIds = new Set(after.sceneVersions[sceneId].versions.map(version => version.id));
  for (const version of before.sceneVersions[sceneId].versions) {
    assert.ok(afterIds.has(version.id), `Existing version ${version.id} disappeared`);
    assert.deepEqual(after.sceneVersions[sceneId].versions.find(item => item.id === version.id), version, `Existing version ${version.id} was rewritten`);
  }
}

/**
 * Pure planning step. Fails closed on any inconsistency instead of guessing:
 * an unverifiable snapshot, a same-ID version with different content, or a
 * result that would exceed the 10-version catalog is reported, never truncated.
 */
export function planSceneVersionRestore({ workspace, backup, sceneId }) {
  assert.equal(workspace?.format, "zane-studio.workspace/v1", "Live workspace format is unexpected");
  assert.equal(backup?.format, "zane-studio.workspace/v1", "Backup snapshot format is unexpected");
  assert.ok(Number.isSafeInteger(workspace.revision) && workspace.revision > 0, "Live workspace revision is missing");
  const liveScene = (workspace.scenes ?? []).find(scene => scene.id === sceneId);
  assert.ok(liveScene, `Scene ${sceneId} is not present in the live workspace`);
  assert.ok((backup.scenes ?? []).some(scene => scene.id === sceneId), `Backup has no scene ${sceneId}`);
  const liveRecord = workspace.sceneVersions?.[sceneId];
  const backupRecord = backup.sceneVersions?.[sceneId];
  assert.ok(liveRecord && Array.isArray(liveRecord.versions), `Live catalog for ${sceneId} is missing`);
  assert.ok(backupRecord && Array.isArray(backupRecord.versions), `Backup catalog for ${sceneId} is missing`);

  const liveById = new Map();
  for (const version of liveRecord.versions) {
    assert.equal(version.id, String(version.id), "Live version id is invalid");
    assert.ok(!liveById.has(version.id), `Duplicate live version ${version.id}`);
    assert.equal(versionContentHash(version), version.version, `Live version ${version.id} content does not match its hash`);
    liveById.set(version.id, version);
  }
  const missing = [];
  for (const version of backupRecord.versions) {
    assert.equal(versionContentHash(version), version.version, `Backup version ${version.id} content does not match its hash`);
    const existing = liveById.get(version.id);
    if (existing) {
      // Same publication id may be re-created by a later publish with identical content.
      assert.equal(versionContentHash(existing), version.version, `Version ${version.id} exists live with different content`);
      continue;
    }
    missing.push(structuredClone(version));
  }

  const versions = [...liveRecord.versions.map(version => structuredClone(version)), ...missing].sort(byPublishedAt);
  if (versions.length > MAX_SCENE_VERSIONS) {
    throw new Error(`Restore would keep ${versions.length} versions; refusing to drop any of the existing ${liveRecord.versions.length} or the ${missing.length} restored ones`);
  }
  const publishedVersionId = liveRecord.publishedVersionId;
  assert.ok(publishedVersionId && versions.some(version => version.id === publishedVersionId), "Current published version is absent from the resulting catalog");

  const desired = structuredClone(workspace);
  desired.sceneVersions[sceneId] = { ...structuredClone(liveRecord), versions };
  assertUntargetedWorkspacePreserved(workspace, desired, sceneId);

  return {
    desired,
    sceneId,
    restoredVersions: missing.map(version => ({ versionId: version.id, version: version.version, publishedAt: version.publishedAt })),
    preservedVersions: liveRecord.versions.map(version => ({ versionId: version.id, version: version.version, publishedAt: version.publishedAt })),
    publishedVersionId,
    versionCountBefore: liveRecord.versions.length,
    versionCountAfter: versions.length,
  };
}

async function main(argv = process.argv.slice(2)) {
  const { values } = parseArgs({
    args: argv,
    options: {
      "scene-id": { type: "string" },
      "backup": { type: "string" },
      "base-url": { type: "string", default: "http://127.0.0.1:8799" },
      "output-dir": { type: "string", default: ".local/scene-version-restore" },
      "apply": { type: "boolean", default: false },
    },
  });
  assert.ok(values["scene-id"], "Provide --scene-id");
  assert.ok(values.backup, "Provide --backup (pre-delete workspace snapshot)");
  const base = new URL(values["base-url"]);
  assert.ok(["127.0.0.1", "localhost", "[::1]"].includes(base.hostname) && !base.username && !base.password, "Restore must target the local service");
  const token = process.env.ZANE_API_TOKEN;
  assert.ok(token, "ZANE_API_TOKEN is required for the local admin API");
  const output = path.resolve(values["output-dir"]);
  await mkdir(output, { recursive: true });

  const request = async (route, init = {}) => {
    const response = await fetch(new URL(route, base), {
      ...init,
      headers: { "Content-Type": "application/json", Authorization: "Bearer " + token, ...(init.headers ?? {}) },
      signal: AbortSignal.timeout(120_000),
    });
    const text = await response.text();
    if (!response.ok) throw new Error(`${route}: HTTP ${response.status} ${text.slice(0, 1000)}`);
    return text ? JSON.parse(text) : undefined;
  };

  const health = await request("/api/health");
  assert.equal(health.status, "ok", "Workbench is not healthy");
  const worker = health.worker ?? {};
  assert.equal(worker.active ?? 0, 0, "Refusing while runs are active");
  assert.equal(worker.queued ?? 0, 0, "Refusing while runs are queued");
  assert.equal(worker.preparing ?? 0, 0, "Refusing while runs are being prepared");

  const { workspace } = await request("/api/workspace");
  assert.ok(workspace, "No initialized workspace");
  const backup = JSON.parse(await readFile(path.resolve(values.backup), "utf8"));
  await writeFile(path.join(output, "workspace-before-restore.json"), JSON.stringify(workspace, null, 2));

  const plan = planSceneVersionRestore({ workspace, backup, sceneId: values["scene-id"] });
  const report = {
    checkedAt: new Date().toISOString(),
    baseUrl: base.origin,
    apply: values.apply,
    sceneId: plan.sceneId,
    workspaceRevisionBefore: workspace.revision,
    publishedVersionId: plan.publishedVersionId,
    versionCountBefore: plan.versionCountBefore,
    versionCountAfter: plan.versionCountAfter,
    restoredVersions: plan.restoredVersions,
    preservedVersions: plan.preservedVersions,
    snapshotVerifiedByContentHash: true,
    otherScenesUntouched: true,
  };
  await writeFile(path.join(output, "restore-plan.json"), JSON.stringify(report, null, 2));
  console.log(JSON.stringify(report, null, 2));
  if (!values.apply || !plan.restoredVersions.length) return report;

  const merged = (await request("/api/workspace/merge", { method: "POST", body: JSON.stringify({ base: workspace, workspace: plan.desired }) })).workspace;
  assert.deepEqual(merged.sceneVersions[plan.sceneId], plan.desired.sceneVersions[plan.sceneId], "Service did not confirm the restored catalog");
  assertUntargetedWorkspacePreserved(workspace, merged, plan.sceneId);
  assert.ok(merged.revision > workspace.revision, "Workspace revision did not advance");

  const after = (await request("/api/workspace")).workspace;
  assert.deepEqual(after.sceneVersions[plan.sceneId], plan.desired.sceneVersions[plan.sceneId], "Restored catalog was not persisted");
  assertUntargetedWorkspacePreserved(workspace, after, plan.sceneId);
  const published = await request("/api/v1/scenes/" + encodeURIComponent(plan.sceneId));
  assert.equal(published.versionId, plan.publishedVersionId, "Published version changed after restore");
  const publishedVersion = after.sceneVersions[plan.sceneId].versions.find(version => version.id === plan.publishedVersionId);
  assert.equal(published.version, publishedVersion.version, "Published content hash changed after restore");

  const applied = {
    ...report,
    appliedAt: new Date().toISOString(),
    workspaceRevisionAfter: after.revision,
    publishedVersionStillCurrent: true,
    verifiedVersionIds: after.sceneVersions[plan.sceneId].versions.map(version => version.id),
  };
  await writeFile(path.join(output, "restore-applied.json"), JSON.stringify(applied, null, 2));
  await writeFile(path.join(output, "workspace-after-restore.json"), JSON.stringify(after, null, 2));
  console.log(JSON.stringify(applied, null, 2));
  return applied;
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) await main();
