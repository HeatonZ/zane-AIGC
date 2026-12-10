import assert from "node:assert/strict";
import test from "node:test";
import path from "node:path";
import { randomUUID } from "node:crypto";
import { Client } from "@modelcontextprotocol/client";
import { StdioClientTransport } from "@modelcontextprotocol/client/stdio";
import express from "express";
import { harness } from "../testing/testSupport.js";
import { atOffset, directStep, lifecycle, logSnapshot, makeRun, seedRun } from "../testing/bottleneckFixtures.js";
import { WorkspaceService } from "../services/workspaceService.js";
import { AccessService } from "../services/accessService.js";
import { BottleneckService } from "../services/bottleneckService.js";
import { createBottleneckRouter } from "../api/bottleneckRoutes.js";
import { handleBottleneckReport } from "../api/bottleneckReportHandler.js";
import { aiOperations } from "../ai/operations.js";
import { HttpError } from "../errors.js";
import { bottleneckReportSchema } from "../domain/bottleneckContracts.js";
import { seedTimingBenchmark, assertTimingBenchmark } from "../testing/bottleneckStepFixtures.js";
import type { ApiResult } from "./httpClient.js";

/** Real stdio MCP closed loop: schema → tool registration → HTTP admin route → read-only service. */
test("真实stdio MCP闭环：get_bottleneck_report可见且只读取有界管理员报告", async t => {
  assert.ok(aiOperations.some(operation => operation.name === "get_bottleneck_report" && operation.method === "GET" && operation.path === "/api/v1/maintenance/bottleneck-report"));
  const h = await harness(t);
  const workspace = new WorkspaceService(h.store, path.join(h.root, "workspace.json"));
  t.after(() => workspace.shutdown());
  const access = new AccessService(h.store, workspace, "");
  const username = "bottleneck-mcp-admin";
  const user = (await access.create({ userId: randomUUID(), username, displayName: username, password: "isolated-bottleneck-mcp-password", role: "admin" })).user;
  const admin = (await access.login(username, "isolated-bottleneck-mcp-password"));
  assert.equal(user.role, "admin");
  seedRun(h.store, h.settings.projectDirectory, makeRun(randomUUID(), { workflowSteps: [directStep("mcp-provider")], createdAt: atOffset(-30), startedAt: atOffset(-20), finishedAt: atOffset(-10) }), lifecycle(-20, -10, -30));
  const service = new BottleneckService({ store: h.store, loadProject: async () => h.settings.projectDirectory, now: () => new Date(atOffset(0)), metrics: () => ({}), logSnapshot: () => logSnapshot() });
  const app = express();
  app.use(express.json());
  app.use(access.middleware(async () => h.settings.projectDirectory));
  app.use(createBottleneckRouter(service, () => handleBottleneckReport));
  app.use((error: unknown, _req: express.Request, res: express.Response, _next: express.NextFunction) => {
    res.status(error instanceof HttpError ? error.status : 500).json({ error: (error as Error).message, code: error instanceof HttpError ? error.code : "INTERNAL_ERROR" });
  });
  const server = app.listen(0, "127.0.0.1");
  await new Promise<void>(resolve => server.once("listening", resolve));
  t.after(() => new Promise<void>(resolve => { server.close(() => resolve()); server.closeAllConnections(); }));
  const base = "http://127.0.0.1:" + (server.address() as { port: number }).port;

  const transport = new StdioClientTransport({ command: process.execPath, args: ["--import", "tsx", path.resolve("server/mcp/index.ts")], cwd: process.cwd(), env: { ...Object.fromEntries(Object.entries(process.env).filter((item): item is [string, string] => typeof item[1] === "string")), ZANE_BASE_URL: base, ZANE_API_TOKEN: admin.token }, stderr: "pipe" });
  const client = new Client({ name: "isolated-bottleneck-mcp", version: "1.0.0" });
  t.after(() => client.close());
  await client.connect(transport);

  const tools = await client.listTools();
  const tool = tools.tools.find(item => item.name === "get_bottleneck_report");
  assert.ok(tool, "MCP 应注册 get_bottleneck_report");
  assert.equal(tool.annotations?.readOnlyHint, true);
  assert.equal(tool.annotations?.idempotentHint, true);
  assert.equal(tool.annotations?.destructiveHint, false);
  assert.equal(tool.annotations?.openWorldHint, false);

  const result = await client.callTool({ name: "get_bottleneck_report", arguments: { windowHours: 24, limit: 5 } });
  assert.equal(result.isError, undefined);
  const payload = result.structuredContent as ApiResult;
  assert.equal(payload.ok, true);
  const report = bottleneckReportSchema.parse(payload.data);
  assert.equal(report.filters.limit, 5);
  assert.equal(report.totals.runsObserved, 1);
  assert.equal(report.nextAction, "read_only");
  assert.doesNotMatch(JSON.stringify(report), /SECRET_PROMPT_VALUE|SECRET_API_KEY_VALUE|SECRET\/PROJECT\/PATH/);

  assert.equal(Object.hasOwn(report, "stepTimings"), false);
  seedTimingBenchmark(h.store, h.settings.projectDirectory);
  const measured = await client.callTool({ name: "get_bottleneck_report", arguments: {view: "steps"} });
  assert.equal(measured.isError, undefined);
  const measuredPayload = measured.structuredContent as ApiResult;
  assert.equal(measuredPayload.ok, true);
  assertTimingBenchmark(bottleneckReportSchema.parse(measuredPayload.data));

  const invalid = await client.callTool({ name: "get_bottleneck_report", arguments: { windowHours: 169 } });
  assert.equal(invalid.isError, true);
  // MCP 的 inputSchema 先在工具边界拒绝越界值；HTTP 边界另由 router 测试 INVALID_BOTTLENECK_QUERY。
  const invalidText = invalid.content?.map(item => ("text" in item ? item.text : "")).join(" ") ?? "";
  assert.match(invalidText, /windowHours|168|169|Invalid arguments/i);
});
