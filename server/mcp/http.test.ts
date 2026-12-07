import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import test from "node:test";
import express from "express";
import { Client, StreamableHTTPClientTransport } from "@modelcontextprotocol/client";
import { aiHarness } from "../testing/aiSupport.js";
import { AccessService } from "../services/accessService.js";
import { createAiRouter } from "../api/aiRoutes.js";
import { createCapabilityRouter } from "../api/capabilityRoutes.js";
import { createErrorHandler } from "../security/errorHandler.js";
import { aiOperations } from "../ai/operations.js";
import { AI_MCP_EXCLUDED_OPERATION_NAMES } from "../ai/features.js";
import { MCP_IMAGE_TOOL_NAMES } from "./server.js";
import { createMcpHttpRouter } from "./http.js";

const operatorToken = "mcp-http-operator-credential-".repeat(2);
const password = "mcp-http-user-password-2026";

async function connect(base: string, token: string) {
  const transport = new StreamableHTTPClientTransport(new URL(base + "/mcp"), {
    authProvider: { token: async () => token },
  });
  const client = new Client({ name: "zane-http-mcp-test", version: "1.0.0" });
  await client.connect(transport);
  return client;
}

async function harness(t: Parameters<typeof aiHarness>[0]) {
  const h = await aiHarness(t);
  const access = new AccessService(h.store, h.workspace, operatorToken);
  const app = express();
  app.use((_request, response, next) => {
    response.set("X-Request-ID", "mcp-http-test-request");
    next();
  });
  app.use(express.json());
  app.use(access.middleware(async () => h.settings.projectDirectory));
  const server = app.listen(0, "127.0.0.1");
  await new Promise<void>(resolve => server.once("listening", resolve));
  const base = "http://127.0.0.1:" + (server.address() as { port: number }).port;
  app.use(createMcpHttpRouter(access, { baseUrl: base }));
  app.use(createAiRouter(h.scenes, h.service, async () => h.settings));
  app.use(createCapabilityRouter(h.executors));
  app.use(createErrorHandler(false));
  t.after(() => new Promise<void>(resolve => {
    server.close(() => resolve());
    server.closeAllConnections();
  }));

  const user = (await access.create({ userId: randomUUID(), username: "mcp-http-user", displayName: "HTTP 用户", password, role: "user" })).user;
  const userLogin = await access.login("mcp-http-user", password);
  return { ...h, access, base, user, userToken: userLogin.token, adminToken: operatorToken };
}

test("Streamable HTTP MCP：Bearer 鉴权、工具/资源发现和普通用户过滤", async t => {
  const h = await harness(t);
  const session = await fetch(h.base + "/mcp", {
    method: "GET",
    headers: { Authorization: "Bearer " + h.adminToken, Accept: "text/event-stream" },
  });
  assert.equal(session.status, 405);
  assert.equal(session.headers.get("allow"), "POST");
  assert.equal((await session.json() as { code: string }).code, "MCP_STATELESS_TRANSPORT");

  const missing = await fetch(h.base + "/mcp", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json, text/event-stream" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2026-07-28", capabilities: {}, clientInfo: { name: "missing", version: "1" } } }),
  });
  assert.equal(missing.status, 401);
  assert.equal(missing.headers.get("www-authenticate"), "Bearer");
  assert.equal((await missing.json() as { code: string }).code, "AUTH_REQUIRED");

  const invalid = await fetch(h.base + "/mcp", {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: "Bearer invalid-token" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2026-07-28", capabilities: {}, clientInfo: { name: "invalid", version: "1" } } }),
  });
  assert.equal(invalid.status, 401);
  assert.equal((await invalid.json() as { code: string }).code, "AUTH_REQUIRED");

  const crossOrigin = await fetch(h.base + "/mcp", {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: "Bearer " + h.adminToken, Origin: "http://evil.example" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/list", params: {} }),
  });
  assert.equal(crossOrigin.status, 403);
  assert.equal((await crossOrigin.json() as { code: string }).code, "INVALID_REQUEST_ORIGIN");

  const admin = await connect(h.base, h.adminToken);
  t.after(() => admin.close());
  const adminTools = (await admin.listTools()).tools;
  assert.deepEqual(
    adminTools.map(tool => tool.name).sort(),
    [...aiOperations.map(operation => operation.name).filter(name => !AI_MCP_EXCLUDED_OPERATION_NAMES.has(name)), ...MCP_IMAGE_TOOL_NAMES].sort(),
  );
  const resources = await admin.listResources();
  assert.ok(resources.resources.some(resource => resource.uri === "zane://guide"));
  const workbench = await admin.callTool({ name: "get_workbench", arguments: {} });
  assert.equal(workbench.isError, undefined);
  assert.equal((workbench.structuredContent as { ok: boolean }).ok, true);

  const user = await connect(h.base, h.userToken);
  t.after(() => user.close());
  const userTools = (await user.listTools()).tools.map(tool => tool.name).sort();
  assert.deepEqual(userTools, adminTools.map(tool => tool.name).sort(), "工具注册面必须与 stdio 同源");
  const userWorkbench = await user.callTool({ name: "get_workbench", arguments: {} });
  assert.equal(userWorkbench.isError, undefined);
  const userData = userWorkbench.structuredContent as { ok: boolean; data: { identity: { username: string; role: string }; mode: string } };
  assert.equal(userData.ok, true);
  assert.equal(userData.data.mode, "admin");
  assert.equal(userData.data.identity.username, "mcp-http-user");
  assert.equal(userData.data.identity.role, "user");

  const sse = await fetch(h.base + "/mcp", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json, text/event-stream", Authorization: "Bearer " + h.adminToken },
    body: JSON.stringify({ jsonrpc: "2.0", id: 2, method: "tools/list", params: {} }),
  });
  assert.equal(sse.status, 200);
  assert.match(sse.headers.get("content-type") ?? "", /text\/event-stream/);
  await sse.body?.cancel();

  const invalidAccept = await fetch(h.base + "/mcp", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json", Authorization: "Bearer " + h.adminToken },
    body: JSON.stringify({ jsonrpc: "2.0", id: 3, method: "tools/list", params: {} }),
  });
  assert.equal(invalidAccept.status, 406);
});
