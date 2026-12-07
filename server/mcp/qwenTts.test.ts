import assert from "node:assert/strict";
import { test } from "node:test";
import path from "node:path";
import express from "express";
import { Client } from "@modelcontextprotocol/client";
import { StdioClientTransport } from "@modelcontextprotocol/client/stdio";
import { createCapabilityRouter } from "../api/capabilityRoutes.js";
import { createQwenTtsRouter } from "../api/qwenTtsRoutes.js";
import { loadCapabilityPackages } from "../capabilities/loadPackages.js";
import { qwenTtsSettingsSchema } from "../domain/qwenTtsContracts.js";
import { HttpError } from "../errors.js";
import { QwenTtsService } from "../services/qwenTtsService.js";
import { taskConcurrencyHarness } from "../testing/taskConcurrencySupport.js";
import type { ApiResult } from "./httpClient.js";

test("Qwen3-TTS 的真实 stdio MCP 入口可读写配置并发现能力", async t => {
  const h = await taskConcurrencyHarness(t);
  const service = new QwenTtsService(h.store, async () => { throw new Error("不应执行 runner"); });
  const app = express();
  app.use(express.json());
  app.use(h.access.middleware(async () => h.settings.projectDirectory));
  app.use(createQwenTtsRouter(service));
  app.use(createCapabilityRouter(await loadCapabilityPackages({ comfyui: async () => ({}), llm: async () => ({}), condition: async () => ({ result: true }), qwenTts: async () => ({}) })));
  app.use((error: unknown, _req: express.Request, res: express.Response, _next: express.NextFunction) => res.status(error instanceof HttpError ? error.status : 500).json({ code: error instanceof HttpError ? error.code : "INTERNAL_ERROR", error: error instanceof Error ? error.message : "error" }));
  const server = app.listen(0, "127.0.0.1");
  await new Promise<void>(resolve => server.once("listening", resolve));
  t.after(() => new Promise<void>(resolve => { server.close(() => resolve()); server.closeAllConnections(); }));
  const base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
  const client = new Client({ name: "isolated-qwen-tts", version: "1.0.0" });
  const transport = new StdioClientTransport({ command: process.execPath, args: ["--import", "tsx", path.resolve("server/mcp/index.ts")], cwd: process.cwd(), env: { ZANE_BASE_URL: base, ZANE_API_TOKEN: h.admin.token }, stderr: "pipe" });
  try {
    await client.connect(transport);
    const get = await client.callTool({ name: "get_qwen_tts_settings", arguments: {} });
    assert.equal(get.isError, undefined);
    const settings = qwenTtsSettingsSchema.parse((get.structuredContent as ApiResult).data);
    const updated = await client.callTool({ name: "update_qwen_tts_settings", arguments: { revision: settings.revision, enabled: true, pythonPath: path.join(h.root, "python.exe"), runnerPath: path.join(h.root, "runner.py"), modelPath: path.join(h.root, "model"), device: "cuda:0", timeoutSeconds: 600 } });
    assert.equal(updated.isError, undefined);
    const catalog = await client.callTool({ name: "list_capabilities", arguments: { limit: 100 } });
    assert.equal(catalog.isError, undefined);
    assert.ok(((catalog.structuredContent as ApiResult).data as { capabilities: Array<{ id: string }> }).capabilities.some(item => item.id === "core.qwen_tts"));
  } finally { await client.close(); }
});
