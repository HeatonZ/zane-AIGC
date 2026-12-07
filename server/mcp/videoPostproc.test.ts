import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import path from "node:path";
import { test } from "node:test";
import express from "express";
import { Client } from "@modelcontextprotocol/client";
import { StdioClientTransport } from "@modelcontextprotocol/client/stdio";
import { createAiRouter } from "../api/aiRoutes.js";
import { createVideoPostprocRouter } from "../api/videoPostprocRoutes.js";
import { loadCapabilityPackages } from "../capabilities/loadPackages.js";
import type { RunWorkflowDefinition } from "../domain/types.js";
import { videoPostprocReadinessSchema, videoPostprocSettingsSchema } from "../domain/videoPostprocContracts.js";
import { HttpError } from "../errors.js";
import { AiSceneService } from "../services/aiSceneService.js";
import { AssetService } from "../services/assetService.js";
import { VideoPostprocService } from "../services/videoPostprocService.js";
import { WorkspaceService } from "../services/workspaceService.js";
import { taskConcurrencyHarness } from "../testing/taskConcurrencySupport.js";
import type { ApiResult } from "./httpClient.js";

test("stdio MCP reconciles video settings and publishes the declared core.code operation on an isolated project", async (t) => {
  const h = await taskConcurrencyHarness(t);
  let executions = 0;
  const service = new VideoPostprocService(h.store, async () => { executions++; throw new Error("Unexpected runner execution"); });
  const workspace = new WorkspaceService(h.store, path.join(h.root, "workspace.json"));
  await workspace.initialize({ format: "zane-studio.workspace/v1", scenes: [], workflows: {}, optionPresets: [], drafts: [] });
  t.after(() => workspace.shutdown());
  const assets = new AssetService(h.store, async () => h.settings, (project, runId) => h.service.getRun(project, runId));
  const executors = await loadCapabilityPackages({ llm: async () => ({}), comfyui: async () => ({}), condition: async () => ({}) });
  const scenes = new AiSceneService(workspace, executors, assets, async () => h.settings);
  const app = express();
  app.use(express.json());
  app.use(h.access.middleware(async () => h.settings.projectDirectory));
  let dropReceipt = false;
  app.patch("/api/v1/settings/video-postproc", (_req, res, next) => {
    if (dropReceipt) {
      dropReceipt = false;
      res.json = () => { res.destroy(); return res; };
    }
    next();
  });
  app.use(createVideoPostprocRouter(service));
  app.use(createAiRouter(scenes, h.service, async () => h.settings));
  app.use((error: unknown, _req: express.Request, res: express.Response, _next: express.NextFunction) => {
    res.status(error instanceof HttpError ? error.status : 500).json({ code: error instanceof HttpError ? error.code : "INTERNAL_ERROR", error: String(error) });
  });
  const server = app.listen(0, "127.0.0.1");
  await new Promise<void>(resolve => server.once("listening", resolve));
  t.after(() => new Promise<void>(resolve => { server.close(() => resolve()); server.closeAllConnections(); }));
  const base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
  const client = new Client({ name: "isolated-video-postprocess", version: "1.0.0" });
  const transport = new StdioClientTransport({ command: process.execPath, args: ["--import", "tsx", path.resolve("server/mcp/index.ts")], cwd: process.cwd(), env: { ZANE_BASE_URL: base, ZANE_API_TOKEN: h.admin.token }, stderr: "pipe" });
  t.after(() => client.close());
  await client.connect(transport);
  const call = async (name: string, args: Record<string, unknown> = {}) => (await client.callTool({ name, arguments: args })).structuredContent as ApiResult;
  const invoke = async <Result>(name: string, args?: Record<string, unknown>) => {
    const result = await call(name, args);
    assert.equal(result?.ok, true, JSON.stringify(result));
    return result.data as Result;
  };
  const initial = videoPostprocSettingsSchema.parse(await invoke("get_video_postproc_settings"));
  const update = {
    revision: initial.revision, enabled: true, pythonPath: path.join(h.root, "python"), runnerPath: path.join(h.root, "runner.py"),
    seedvr2CliPath: path.join(h.root, "seedvr2", "inference_cli.py"),
    modelPath: path.join(h.root, "models"), rifeRoot: path.join(h.root, "rife"), rifeModelPath: path.join(h.root, "rife", "flownet.pkl"), ffprobePath: path.join(h.root, "ffprobe"),
    seedvr2BatchSize: 1,
  };
  dropReceipt = true;
  const lost = await call("update_video_postproc_settings", update);
  assert.equal(lost.error?.outcome, "unknown");
  assert.match(lost.error?.recovery ?? "", /get_video_postproc_settings/);
  const saved = videoPostprocSettingsSchema.parse(await invoke("get_video_postproc_settings"));
  assert.equal(saved.id, initial.id);
  assert.equal(saved.revision, initial.revision + 1);
  assert.equal(saved.rifeModelPath, update.rifeModelPath);
  const stale = await call("update_video_postproc_settings", update);
  assert.equal(stale.error?.status, 409);
  assert.equal(stale.error?.code, "RESOURCE_REVISION_CONFLICT");
  const checked = videoPostprocReadinessSchema.parse(await invoke("check_video_postproc_readiness"));
  assert.equal(checked.revision, saved.revision);
  assert.equal(checked.ready, false);
  assert.ok(checked.checks.some(check => check.code === "VIDEO_POSTPROC_MODEL_MISSING"));

  const declaration = { type: "video_postprocess", version: 2 } as const;
  const scene = { id: "video-postproc-isolated", title: "视频后处理隔离测试" };
  const workflow: RunWorkflowDefinition = {
    name: scene.title,
    inputs: [{ key: "source", type: "video_list", required: true }],
    steps: [{
      id: "postproc", name: "生成处理计划", kind: "capability", capabilityId: "core.code",
      capabilityConfig: { videoPostprocess: declaration, code: 'return {plan:{schemaVersion:2,operation:"video_postprocess",source:"video",targetFps:30}};' },
      inputs: [{ key: "video", sourceRef: "input.source", referenceType: "video_list" }],
      outputs: [{ key: "plan", type: "json" }, { key: "interpolated", type: "video_list" }, { key: "upscaled", type: "video_list" }],
    }],
    outputs: [{ key: "result", type: "video_list", sourceRef: "step.postproc.outputs.upscaled" }],
  };
  const draft = await invoke<{ revision: string }>("create_scene", { scene, workflow });
  const validated = await invoke<{ valid: boolean }>("validate_scene_draft", { sceneId: scene.id, revision: draft.revision });
  assert.equal(validated.valid, true);
  const publicationId = randomUUID();
  await invoke("publish_scene", { sceneId: scene.id, revision: draft.revision, publicationId });
  const published = await invoke<{ versionId: string; workflow: RunWorkflowDefinition }>("get_scene", { sceneId: scene.id, versionId: publicationId });
  assert.equal(published.versionId, publicationId);
  assert.deepEqual(published.workflow.steps[0]?.capabilityConfig?.videoPostprocess, declaration);
  assert.equal(executions, 0);
});
