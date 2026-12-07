import express from "express";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import path from "node:path";
import { randomUUID } from "node:crypto";
import type { TestContext } from "node:test";
import { harness } from "./testSupport.js";
import { WorkspaceService } from "../services/workspaceService.js";
import { AccessService } from "../services/accessService.js";
import { McpConnectionService } from "../services/mcpConnectionService.js";
import { createMcpRouter } from "../api/mcpRoutes.js";
import { HttpError } from "../errors.js";

/** 隔离的 MCP 注册表闭环：真实 HTTP 路由 + 真实身份中间件 + 临时 SQLite；
 *  上游是下面的假 MCP 服务，全程回环地址，不访问外网、不生成媒体。 */
export async function mcpHarness(t: TestContext) {
  const h = await harness(t);
  const service = new McpConnectionService(h.store);
  const workspace = new WorkspaceService(h.store, path.join(h.root, "workspace.json"));
  t.after(() => workspace.shutdown());
  const access = new AccessService(h.store, workspace, "");
  async function createUser(username: string, role: "admin" | "user") {
    const user = (await access.create({ userId: randomUUID(), username, displayName: username, password: "isolated-mcp-registry-password", role })).user;
    const session = await access.login(username, "isolated-mcp-registry-password");
    return { ...session, user };
  }
  const admin = await createUser("admin", "admin");
  const user = await createUser("user", "user");
  const app = express();
  app.use(express.json());
  app.use(access.middleware(async () => h.settings.projectDirectory));
  app.use(createMcpRouter(service));
  app.use((error: unknown, _req: express.Request, res: express.Response, _next: express.NextFunction) => {
    res.status(error instanceof HttpError ? error.status : 500).json({ error: (error as Error).message, code: error instanceof HttpError ? error.code : "INTERNAL_ERROR" });
  });
  const server = app.listen(0, "127.0.0.1");
  await new Promise<void>(resolve => server.once("listening", resolve));
  t.after(() => new Promise<void>(resolve => { server.close(() => resolve()); server.closeAllConnections(); }));
  const base = "http://127.0.0.1:" + (server.address() as AddressInfo).port;
  const endpoints = "/api/v1/settings/mcp-servers";
  async function request(token = admin.token, method: "GET" | "POST" | "PATCH" | "DELETE" = "GET", suffix = "", body?: unknown) {
    return fetch(base + endpoints + suffix, {
      method,
      headers: { "Content-Type": "application/json", ...(token ? { Authorization: "Bearer " + token } : {}) },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  }
  return { ...h, base, service, access, admin, user, request };
}

export interface FakeMcpRequest { method: string; headers: Record<string, string>; body: string; rpc?: { method?: string; id?: number; params?: Record<string, unknown> } }

/** 假 MCP 服务：JSON 或 SSE 响应、会话头、tools/list 分页与 tools/call 都按真实协议走。 */
export async function fakeMcpServer(t: TestContext, options: {
  mode?: "json" | "sse";
  sessionId?: string;
  tools?: unknown[];
  pages?: unknown[][];
  call?: (name: string, args: Record<string, unknown>, index: number) => unknown;
  failDiscovery?: number;
}) {
  const requests: FakeMcpRequest[] = [];
  let calls = 0;
  const mode = options.mode ?? "json";
  const sessionId = options.sessionId ?? "session-" + randomUUID();
  const send = (res: import("node:http").ServerResponse, id: unknown, result: unknown) => {
    const payload = JSON.stringify({ jsonrpc: "2.0", id, result });
    if (mode === "sse") {
      res.writeHead(200, { "Content-Type": "text/event-stream", "Mcp-Session-Id": sessionId });
      res.end("event: message\ndata: " + payload + "\n\n");
    } else {
      res.writeHead(200, { "Content-Type": "application/json", "Mcp-Session-Id": sessionId });
      res.end(payload);
    }
  };
  const server = createServer((req, res) => {
    const chunks: Buffer[] = [];
    req.on("data", chunk => chunks.push(chunk as Buffer));
    req.on("end", () => {
      const body = Buffer.concat(chunks).toString("utf8");
      const record: FakeMcpRequest = { method: String(req.method), headers: Object.fromEntries(Object.entries(req.headers).map(([key, value]) => [key.toLowerCase(), Array.isArray(value) ? value.join(",") : String(value ?? "")])), body };
      requests.push(record);
      if (req.method === "DELETE") { res.writeHead(204); res.end(); return; }
      if (req.method !== "POST") { res.writeHead(405); res.end(); return; }
      if (options.failDiscovery) { res.writeHead(options.failDiscovery, { "Content-Type": "text/plain" }); res.end("upstream failed"); return; }
      const rpc = JSON.parse(body) as { method?: string; id?: number; params?: Record<string, unknown> };
      record.rpc = rpc;
      if (rpc.method === "initialize") { send(res, rpc.id, { protocolVersion: "2025-03-26", capabilities: { tools: {} }, serverInfo: { name: "fake-mcp", version: "1" } }); return; }
      if (rpc.method === "notifications/initialized") { res.writeHead(202); res.end(); return; }
      if (rpc.method === "tools/list") {
        const pages = options.pages ?? [options.tools ?? []];
        const cursor = rpc.params?.cursor;
        const index = typeof cursor === "string" && cursor.startsWith("page-") ? Number(cursor.slice(5)) : 0;
        send(res, rpc.id, { tools: pages[index] ?? [], ...(index + 1 < pages.length ? { nextCursor: "page-" + (index + 1) } : {}) });
        return;
      }
      if (rpc.method === "tools/call") {
        const name = String(rpc.params?.name ?? "");
        const args = (rpc.params?.arguments ?? {}) as Record<string, unknown>;
        calls += 1;
        send(res, rpc.id, options.call ? options.call(name, args, calls - 1) : { content: [{ type: "text", text: "ok" }] });
        return;
      }
      res.writeHead(400, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ jsonrpc: "2.0", id: rpc.id ?? null, error: { code: -32601, message: "method not found" } }));
    });
  });
  server.listen(0, "127.0.0.1");
  await new Promise<void>(resolve => server.once("listening", resolve));
  t.after(() => new Promise<void>(resolve => { server.close(() => resolve()); server.closeAllConnections(); }));
  const url = "http://127.0.0.1:" + (server.address() as AddressInfo).port + "/mcp/magpie/image";
  return { url, requests, get calls() { return calls; } };
}
