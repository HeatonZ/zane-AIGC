import { Readable } from "node:stream";
import { Router, type Request, type Response } from "express";
import { createMcpHandler } from "@modelcontextprotocol/server";
import { HttpError } from "../errors.js";
import { assertRequestOrigin } from "../security/requestOrigin.js";
import type { AccessService } from "../services/accessService.js";
import { WorkbenchHttpClient } from "./httpClient.js";
import { createWorkbenchMcp } from "./server.js";

export interface McpHttpOptions {
  baseUrl: string | (() => string);
  timeoutMs?: number;
}

function bearerToken(request: Request): string {
  const value = request.get("Authorization") ?? "";
  const match = /^Bearer\s+(\S+)$/i.exec(value);
  if (!match) throw new HttpError(401, "请提供 Bearer MCP 凭证", "AUTH_REQUIRED");
  return match[1];
}

function requestUrl(request: Request): string {
  return `${request.protocol}://${request.get("host") ?? "127.0.0.1"}${request.originalUrl}`;
}

function webRequest(request: Request, signal: AbortSignal, body: string): globalThis.Request {
  const headers = new Headers();
  for (const [name, value] of Object.entries(request.headers)) {
    if (name === "content-length") continue;
    if (Array.isArray(value)) headers.set(name, value.join(", "));
    else if (value !== undefined) headers.set(name, value);
  }
  const method = request.method.toUpperCase();
  return new globalThis.Request(requestUrl(request), { method, headers, signal, body: method === "GET" || method === "HEAD" ? undefined : body, ...(method === "GET" || method === "HEAD" ? {} : { duplex: "half" as const }) });
}

async function writeWebResponse(webResponse: globalThis.Response, response: Response) {
  response.status(webResponse.status);
  webResponse.headers.forEach((value, key) => response.setHeader(key, value));
  if (!webResponse.body) {
    response.end();
    return;
  }
  const body = Readable.fromWeb(webResponse.body as never);
  body.once("error", () => { if (!response.destroyed) response.destroy(); });
  response.once("error", () => body.destroy());
  body.pipe(response);
}

function unauthorized(response: Response): void {
  response.setHeader("WWW-Authenticate", "Bearer");
  response.status(401).json({ error: "MCP Bearer 凭证无效或缺失", code: "AUTH_REQUIRED" });
}

/** Authenticated, stateless Streamable HTTP MCP entry point. */
export function createMcpHttpRouter(access: AccessService, options: McpHttpOptions) {
  const timeoutMs = options.timeoutMs ?? 45_000;
  const baseUrl = () => typeof options.baseUrl === "function" ? options.baseUrl() : options.baseUrl;
  const handler = createMcpHandler(
    context => createWorkbenchMcp(new WorkbenchHttpClient(baseUrl(), timeoutMs, context.authInfo?.token ?? "")),
    { legacy: "stateless", responseMode: "auto" },
  );
  const router = Router();

  router.all("/mcp", async (request, response, next) => {
    try {
      assertRequestOrigin(request);
      const token = bearerToken(request);
      access.authenticate(token);
      if (request.method === "GET" || request.method === "DELETE") {
        response.status(405).set("Allow", "POST").json({ error: "MCP 传输为无状态单请求模式，不支持会话 GET/DELETE", code: "MCP_STATELESS_TRANSPORT" });
        return;
      }
      const controller = new AbortController();
      const abort = () => controller.abort();
      request.once("aborted", abort);
      response.once("close", () => { if (!response.writableEnded) abort(); });
      const body = request.body === undefined ? "" : JSON.stringify(request.body);
      const result = await handler.fetch(webRequest(request, controller.signal, body), {
        authInfo: { token, clientId: "zane-bearer", scopes: [] },
      });
      response.once("close", () => {
        if (!response.writableFinished) controller.abort();
      });
      await writeWebResponse(result, response);
    } catch (error) {
      if (error instanceof HttpError && error.status === 401) {
        unauthorized(response);
        return;
      }
      next(error);
    }
  });
  return router;
}
