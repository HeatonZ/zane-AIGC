import "./smoke-auth.mjs";
/** Real stdio MCP merge proof against a temporary compiled backend. No generation, no production writes. */
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { mkdtemp, mkdir, readFile, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { Client } from "@modelcontextprotocol/client";
import { StdioClientTransport } from "@modelcontextprotocol/client/stdio";
import { mergeVideoScenes, MERGED_VIDEO_SCENE_ID, MERGED_VIDEO_SCENE_TITLE } from "../server/domain/videoSceneMerge.ts";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
assert.ok(!process.env.ZANE_BASE_URL?.includes("8799"), "This smoke must not target the production workbench");
const temporary = await mkdtemp(path.join(os.tmpdir(), "zane-video-merge-smoke-"));
const project = path.join(temporary, "project");
await mkdir(project);
const client = new Client({ name: "video-merge-smoke", version: "1.0.0" });
let child;
let exited;
let logs = "";
const bounded = async promise => {
  let timer;
  try { return await Promise.race([promise, new Promise((_, reject) => { timer = setTimeout(() => reject(Error("Video merge smoke timeout\n" + logs.slice(-4000))), 30000); })]); }
  finally { clearTimeout(timer); }
};
try {
  child = spawn(process.execPath, [path.join(root, "dist-server/index.js"), "--production"], {
    cwd: root,
    windowsHide: true,
    stdio: ["ignore", "pipe", "pipe"],
    env: {
      ...process.env,
      API_HOST: "127.0.0.1",
      API_PORT: "0",
      APP_DATA_DIR: path.join(temporary, "data"),
      ZANE_PROJECT_DIR: project,
      COMFYUI_BASE_URL: "http://127.0.0.1:1",
      ZANE_SHUTDOWN_TIMEOUT_MS: "1000",
    },
  });
  exited = new Promise(resolve => child.once("exit", resolve));
  const base = await bounded(new Promise((resolve, reject) => {
    child.once("error", reject);
    child.once("exit", code => reject(Error("Temporary backend exited " + code)));
    child.stderr.on("data", chunk => { logs += chunk; });
    child.stdout.on("data", chunk => {
      logs += chunk;
      const match = /server listening on (http:\/\/127\.0\.0\.1:\d+)/.exec(logs);
      if (match) resolve(match[1]);
    });
  }));
  assert.notEqual(base, "http://127.0.0.1:8799");
  for (let i = 0; ; i++) { if ((await fetch(base + "/api/ready")).ok) break; assert.ok(i < 50); await new Promise(resolve => setTimeout(resolve, 50)); }
  await bounded(client.connect(new StdioClientTransport({ command: process.execPath, args: [path.join(root, "dist-server/mcp/index.js")], cwd: root, env: { ...process.env, ZANE_BASE_URL: base }, stderr: "pipe" })));
  const call = async (name, args = {}) => {
    const result = await bounded(client.callTool({ name, arguments: args }));
    assert.ok(!result.isError && result.structuredContent?.ok, name + ": " + JSON.stringify(result));
    return result.structuredContent.data;
  };
  const reject = async (name, args, code) => {
    const result = await client.callTool({ name, arguments: args });
    assert.equal(result.isError, true, name + ": " + JSON.stringify(result));
    if (code) {
      const detail = result.structuredContent?.error ?? JSON.parse(result.content.find(item => item.type === "text")?.text ?? "{}").error ?? {};
      assert.equal(detail.code, code, name + ": " + JSON.stringify(result));
    }
  };

  const fixture = JSON.parse(await readFile(path.join(root, "examples/scenes/video-scene-merge-source.json"), "utf8"));
  const legacySceneId = "scene_8ea4173e-d278-4703-9bec-418498ace6ee";
  const legacyInitial = await call("create_scene", {
    scene: { id: legacySceneId, title: "AI文生视频", shortTitle: "AI文生视频" },
    workflow: {
      sceneId: legacySceneId,
      name: "AI文生视频流程",
      inputs: [{ key: "prompt", label: "提示词", type: "textarea", required: true }],
      steps: [{ id: "manual", name: "历史场景", kind: "manual", inputs: [], outputs: [] }],
      outputs: [],
    },
  });
  await call("publish_scene", { sceneId: legacySceneId, revision: legacyInitial.revision, publicationId: randomUUID() });
  const initial = await call("create_scene", {
    scene: { ...fixture.scene, id: MERGED_VIDEO_SCENE_ID, title: "AI参考生视频", shortTitle: "AI参考生视频" },
    workflow: fixture.workflow,
    optionPresets: fixture.optionPresets,
  });
  assert.equal((await call("get_scene_draft", { sceneId: MERGED_VIDEO_SCENE_ID })).scene.title, "AI参考生视频");
  const previousId = randomUUID();
  await call("publish_scene", { sceneId: MERGED_VIDEO_SCENE_ID, revision: initial.revision, publicationId: previousId });

  const draft = await call("get_scene_draft", { sceneId: MERGED_VIDEO_SCENE_ID });
  const merged = mergeVideoScenes(draft.workflow);
  await call("update_scene_draft", {
    sceneId: MERGED_VIDEO_SCENE_ID,
    revision: draft.revision,
    scene: { ...draft.scene, title: MERGED_VIDEO_SCENE_TITLE, shortTitle: MERGED_VIDEO_SCENE_TITLE },
    workflow: merged,
  });
  const next = await call("get_scene_draft", { sceneId: MERGED_VIDEO_SCENE_ID });
  await reject("update_scene_draft", { sceneId: MERGED_VIDEO_SCENE_ID, revision: draft.revision, workflow: draft.workflow }, "RESOURCE_REVISION_CONFLICT");
  assert.equal(next.scene.title, MERGED_VIDEO_SCENE_TITLE);
  assert.equal(next.workflow.name, merged.name);
  assert.deepEqual(next.workflow.inputs.slice(-2).map(field => field.key), ["first_frame", "last_frame"]);
  for (const stepId of ["tela_video_parameters", "tela_first_last_video", "tela_reference_video", "step_mul09e0j_3", "select_video_output"]) {
    assert.ok(next.workflow.steps.some(step => step.id === stepId), "missing " + stepId);
  }
  assert.equal(next.workflow.outputs[0].sourceRef, "step.select_video_output.outputs.result");
  assert.equal((await call("validate_scene_draft", { sceneId: MERGED_VIDEO_SCENE_ID, revision: next.revision })).valid, true);
  assert.equal((await call("get_scene", { sceneId: MERGED_VIDEO_SCENE_ID })).versionId, previousId, "Saving/validating must not publish");

  const publicationId = randomUUID();
  await call("publish_scene", { sceneId: MERGED_VIDEO_SCENE_ID, revision: next.revision, publicationId });
  const current = await call("get_scene", { sceneId: MERGED_VIDEO_SCENE_ID, versionId: publicationId });
  assert.equal(current.scene.title, MERGED_VIDEO_SCENE_TITLE);
  assert.deepEqual(current.workflow.inputs.slice(-2).map(field => field.key), ["first_frame", "last_frame"]);
  const stepIds = current.workflow.steps.map(step => step.id);
  assert.ok(stepIds.includes("tela_first_last_video"));
  assert.ok(stepIds.includes("tela_reference_video"));
  assert.ok(stepIds.includes("step_mul09e0j_3"));
  assert.equal(current.workflow.outputs[0].sourceRef, "step.select_video_output.outputs.result");
  const catalogue = await call("list_scenes", { limit: 200 });
  const mergedEntry = catalogue.scenes.find(item => item.sceneId === MERGED_VIDEO_SCENE_ID);
  const legacyEntry = catalogue.scenes.find(item => item.sceneId === legacySceneId);
  assert.equal(mergedEntry.title, MERGED_VIDEO_SCENE_TITLE);
  assert.equal(mergedEntry.publishedTitle, MERGED_VIDEO_SCENE_TITLE);
  assert.equal(legacyEntry.publishedTitle, "AI文生视频");

  assert.equal((await call("publish_scene", { sceneId: MERGED_VIDEO_SCENE_ID, revision: next.revision, publicationId })).created, false);
  await reject("publish_scene", { sceneId: MERGED_VIDEO_SCENE_ID, revision: next.revision, publicationId: randomUUID() }, "RESOURCE_REVISION_CONFLICT");
  const old = await call("get_scene", { sceneId: MERGED_VIDEO_SCENE_ID, versionId: previousId });
  assert.equal(old.scene.title, "AI参考生视频");
  assert.equal((await call("get_scene_draft", { sceneId: MERGED_VIDEO_SCENE_ID })).versions.length, 2);
  const runs = await call("list_runs", { limit: 1 });
  assert.equal(runs.runs.length, 0);
  const health = await (await fetch(base + "/api/health")).json();
  for (const key of ["active", "queued", "preparing"]) assert.equal(health.worker[key], 0);
  console.log("PASS: merged video scene / real stdio MCP -> shared scene service -> SQLite / revision conflicts / publish reconciliation / catalogue discovery / no generation");
} catch (error) {
  console.error(error);
  if (logs) console.error(logs.slice(-4000));
  process.exitCode = 1;
} finally {
  await client.close().catch(() => undefined);
  if (child && child.exitCode === null && child.signalCode === null) {
    child.kill("SIGTERM");
    try { await bounded(exited); } catch { child.kill("SIGKILL"); await exited; }
  }
  const resolved = path.resolve(temporary);
  assert.equal(path.dirname(resolved), path.resolve(os.tmpdir()));
  assert.ok(path.basename(resolved).startsWith("zane-video-merge-smoke-"));
  await rm(resolved, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
}
