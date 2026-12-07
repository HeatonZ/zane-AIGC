import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { test } from "node:test";
import path from "node:path";
import express from "express";
import { Client } from "@modelcontextprotocol/client";
import { StdioClientTransport } from "@modelcontextprotocol/client/stdio";
import { createTelaRouter } from "../api/telaRoutes.js";
import { createCapabilityRouter } from "../api/capabilityRoutes.js";
import { createAiRouter } from "../api/aiRoutes.js";
import { AiSceneService } from "../services/aiSceneService.js";
import { AssetService } from "../services/assetService.js";
import { WorkspaceService } from "../services/workspaceService.js";
import type { RunWorkflowDefinition } from "../domain/types.js";
import { loadCapabilityPackages } from "../capabilities/loadPackages.js";
import { telaSettingsSchema } from "../domain/telaContracts.js";
import { HttpError } from "../errors.js";
import { TelaService } from "../services/telaService.js";
import { taskConcurrencyHarness } from "../testing/taskConcurrencySupport.js";
import type { ApiResult } from "./httpClient.js";

test("Tela 的 stdio MCP 配置写入使用同一 revision 并可通过 HTTP 对账", async t => {
  const h = await taskConcurrencyHarness(t);
  const service = new TelaService(h.store, async () => { throw new Error("unexpected CLI invocation"); });
  const app = express();
  app.use(express.json());
  app.use(h.access.middleware(async () => h.settings.projectDirectory));
  app.use(createTelaRouter(service));
  const prohibited = async () => { throw new Error("unexpected model call"); };
  app.use(createCapabilityRouter(await loadCapabilityPackages({ comfyui: prohibited, llm: prohibited, condition: prohibited })));
  app.use((error: HttpError, _req: express.Request, res: express.Response, _next: express.NextFunction) => {
    res.status(error.status ?? 500).json({ code: error.code, error: error.message });
  });
  const server = app.listen(0, "127.0.0.1");
  await new Promise<void>(resolve => server.once("listening", resolve));
  t.after(() => new Promise<void>(resolve => { server.close(() => resolve()); server.closeAllConnections(); }));
  const base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
  const client = new Client({ name: "isolated-tela", version: "1.0.0" });
  const transport = new StdioClientTransport({ command: process.execPath, args: ["--import", "tsx", path.resolve("server/mcp/index.ts")], cwd: process.cwd(), env: { ZANE_BASE_URL: base, ZANE_API_TOKEN: h.admin.token }, stderr: "pipe" });
  try {
    await client.connect(transport);
    const get = async () => {
      const result = await client.callTool({ name: "get_tela_settings", arguments: {} });
      assert.ok(!result.isError, JSON.stringify(result));
      return telaSettingsSchema.parse((result.structuredContent as ApiResult).data);
    };
    const { id, format: _format, configured: _configured, nextAction: _next, ...settings } = await get();
    const update = { ...settings, executablePath: path.join(h.root, "tela.exe"), modelsPath: path.join(h.root, "models"), device: 1, checkpoints: { fl2va: "base.safetensors" }, loras: { fl2va: { file: "h3/example.safetensors" } } };
    const pending = await client.callTool({ name: "update_tela_settings", arguments: update });
    assert.equal(pending.isError, undefined);
    const saved = await get();
    assert.equal(saved.id, id);
    assert.equal(saved.revision, 1);
    assert.equal(saved.device, 1);
    assert.deepEqual(saved.loras?.fl2va, { file: "h3/example.safetensors", strength: 1 });
    const stale = await client.callTool({ name: "update_tela_settings", arguments: update });
    assert.equal((stale.structuredContent as ApiResult).error?.code, "RESOURCE_REVISION_CONFLICT");
    const catalog = await client.callTool({ name: "list_capabilities", arguments: { limit: 100 } });
    assert.equal(catalog.isError, undefined);
    assert.ok(((catalog.structuredContent as ApiResult).data as { capabilities: { id: string; version: string }[] }).capabilities.some(capability => capability.id === "core.tela" && capability.version === "1"));
    const [admin, user] = await Promise.all([h.admin.token, h.user.token].map(token => fetch(base + "/api/v1/settings/tela", { headers: { Authorization: `Bearer ${token}` } })));
    assert.deepEqual(await admin.json(), saved);
    assert.equal(user.status, 403);
  } finally { await client.close(); }
});

test("stdio MCP 校验并发布 Tela 的 refCache 与 attnQuant", async t => {
  const h = await taskConcurrencyHarness(t);
  const service = new TelaService(h.store, async () => { throw new Error("unexpected CLI invocation"); });
  let protocolCalls = 0;
  const workspace = new WorkspaceService(h.store, path.join(h.root, "workspace.json"));
  await workspace.initialize({ format: "zane-studio.workspace/v1", scenes: [], workflows: {}, optionPresets: [], drafts: [] });
  t.after(() => workspace.shutdown());
  const assets = new AssetService(h.store, async () => h.settings, (project, runId) => h.service.getRun(project, runId));
  const executors = await loadCapabilityPackages({ llm: async () => { protocolCalls++; return {}; }, comfyui: async () => { protocolCalls++; return {}; }, condition: async () => { protocolCalls++; return {}; } });
  const scenes = new AiSceneService(workspace, executors, assets, async () => h.settings);
  const app = express();
  app.use(express.json());
  app.use(h.access.middleware(async () => h.settings.projectDirectory));
  app.use(createTelaRouter(service));
  app.use(createAiRouter(scenes, h.service, async () => h.settings));
  app.use((error: unknown, _req: express.Request, res: express.Response, _next: express.NextFunction) => {
    res.status(error instanceof HttpError ? error.status : 500).json({ code: error instanceof HttpError ? error.code : "INTERNAL_ERROR", error: String(error) });
  });
  const server = app.listen(0, "127.0.0.1");
  await new Promise<void>(resolve => server.once("listening", resolve));
  t.after(() => new Promise<void>(resolve => { server.close(() => resolve()); server.closeAllConnections(); }));
  const base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
  const client = new Client({ name: "isolated-tela-cache", version: "1.0.0" });
  const transport = new StdioClientTransport({ command: process.execPath, args: ["--import", "tsx", path.resolve("server/mcp/index.ts")], cwd: process.cwd(), env: { ZANE_BASE_URL: base, ZANE_API_TOKEN: h.admin.token }, stderr: "pipe" });
  t.after(() => client.close());
  await client.connect(transport);
  const call = async (name: string, args: Record<string, unknown> = {}) => (await client.callTool({ name, arguments: args })).structuredContent as ApiResult;
  const invoke = async <Result>(name: string, args?: Record<string, unknown>) => {
    const result = await call(name, args);
    assert.equal(result?.ok, true, JSON.stringify(result));
    return result.data as Result;
  };
  const scene = { id: "tela-cache-attention", title: "Tela 缓存与 FP4" };
  const config = {
    role: "ref2va", sampler: "lcm", spark: true, knots: [1, 0.972973, 0.923077, 0.8, 0.571429, 0.333333, 0], referenceMegapixels: 0.5, refCache: "auto", attnQuant: "fp4",
  };
  const workflow: RunWorkflowDefinition = {
    name: scene.title,
    inputs: [{ key: "prompt", type: "text", required: true }],
    steps: [{
      id: "tela", name: "Tela", kind: "capability", capabilityId: "core.tela", capabilityConfig: config,
      inputs: [{ key: "prompt", sourceRef: "input.prompt" }], outputs: [{ key: "result", type: "video_list" }],
    }],
    outputs: [{ key: "result", type: "video_list", sourceRef: "step.tela.outputs.result" }],
  };
  const draft = await invoke<{ revision: string }>("create_scene", { scene, workflow });
  const validated = await invoke<{ valid: boolean }>("validate_scene_draft", { sceneId: scene.id, revision: draft.revision });
  assert.equal(validated.valid, true);
  const publicationId = randomUUID();
  await invoke("publish_scene", { sceneId: scene.id, revision: draft.revision, publicationId });
  const published = await invoke<{ workflow: RunWorkflowDefinition }>("get_scene", { sceneId: scene.id, versionId: publicationId });
  assert.deepEqual(published.workflow.steps[0]?.capabilityConfig, config);

  const current = await invoke<{ revision: string }>("get_scene_draft", { sceneId: scene.id });
  const mismatched = await call("update_scene_draft", { sceneId: scene.id, revision: current.revision, workflow: { ...workflow, steps: [{ ...workflow.steps[0], capabilityConfig: { role: "fl2va", refCache: "auto" } }] } });
  assert.equal(mismatched.ok, true);
  const rejected = await call("validate_scene_draft", { sceneId: scene.id, revision: (mismatched.data as { revision: string }).revision });
  assert.equal(rejected.error?.code, "TELA_INVALID_CONFIG");
  assert.equal(protocolCalls, 0);
});
