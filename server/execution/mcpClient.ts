import { MCP_PROTOCOL_VERSION, type McpTool } from "../domain/mcpConnections.js";

/** 直接的 Streamable HTTP MCP 客户端：initialize → notifications/initialized → tools/list / tools/call。
 *
 *  没有第三方 MCP SDK 依赖，也没有子进程：工作台只向管理员配置的 HTTP 端点发请求。
 *  这里绝不记录或抛出 Authorization 头的值；错误消息只保留状态码、JSON-RPC code 与有界摘要。 */

export class McpClientError extends Error {
  constructor(
    message: string,
    public readonly code: "MCP_HTTP_ERROR" | "MCP_RPC_ERROR" | "MCP_TIMEOUT" | "MCP_PROTOCOL_ERROR" | "MCP_CONNECTION_ERROR",
    public readonly status?: number,
    public readonly rpcCode?: number,
  ) {
    super(message);
    this.name = "McpClientError";
  }
}

export interface McpClientOptions {
  url: string;
  /** 只从环境变量读取后传入；不会出现在任何错误消息里。 */
  token?: string;
  timeoutMs: number;
}

export interface McpToolCallResult {
  content: Array<Record<string, unknown>>;
  structuredContent?: Record<string, unknown>;
  isError: boolean;
}

interface JsonRpcResponse {
  jsonrpc?: string;
  id?: string | number | null;
  result?: unknown;
  error?: { code?: number; message?: string; data?: unknown };
}

/** 错误与日志里出现的令牌必须被抹掉：上游可能把 Authorization 原样回显。 */
export function redactMcpText(value: string, token?: string): string {
  let text = value;
  if (token && token.length >= 4) text = text.split(token).join("[已隐藏]");
  return text.replace(/(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}/gi, "$1[已隐藏]");
}

function bounded(value: unknown, limit = 400) {
  const text = typeof value === "string" ? value : value instanceof Error ? value.message : String(value ?? "");
  return text.replace(/[\0\r\n\t]+/g, " ").slice(0, limit);
}

function responseError(payload: JsonRpcResponse): McpClientError {
  const code = typeof payload.error?.code === "number" ? payload.error.code : undefined;
  return new McpClientError("MCP 服务返回错误" + (code === undefined ? "" : `（${code}）`) + "：" + bounded(payload.error?.message ?? "未知错误", 400), "MCP_RPC_ERROR", undefined, code);
}

/** 从 SSE 流中读取与 id 匹配的 JSON-RPC 响应；同时忽略通知与其它 id。 */
async function readSseResponse(response: Response, id: number, signal: AbortSignal): Promise<JsonRpcResponse | undefined> {
  const body = response.body;
  if (!body) throw new McpClientError("MCP 服务返回了空的事件流", "MCP_PROTOCOL_ERROR", response.status);
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  const handleBlock = (block: string): JsonRpcResponse | undefined => {
    const data: string[] = [];
    for (const line of block.split(/\r?\n/)) {
      if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
    }
    if (!data.length) return undefined;
    const text = data.join("\n").trim();
    if (!text || text === "[DONE]") return undefined;
    let payload: JsonRpcResponse | JsonRpcResponse[];
    try { payload = JSON.parse(text) as JsonRpcResponse | JsonRpcResponse[]; }
    catch { return undefined; }
    for (const item of Array.isArray(payload) ? payload : [payload]) {
      if (item && item.id === id) return item;
    }
    return undefined;
  };
  try {
    while (true) {
      signal.throwIfAborted();
      const { done, value } = await reader.read();
      if (done) break;
      buffer = (buffer + decoder.decode(value, { stream: true })).replace(/\r\n/g, "\n");
      let index = buffer.indexOf("\n\n");
      while (index >= 0) {
        const block = buffer.slice(0, index);
        buffer = buffer.slice(index + 2);
        const found = handleBlock(block);
        if (found) return found;
        index = buffer.indexOf("\n\n");
      }
    }
    buffer = (buffer + decoder.decode()).replace(/\r\n/g, "\n");
    if (buffer.trim()) return handleBlock(buffer);
    return undefined;
  } finally {
    reader.releaseLock();
    if (!body.locked) await body.cancel().catch(() => undefined);
  }
}

export class McpStreamableHttpClient {
  readonly url: string;
  private readonly token: string;
  private readonly timeoutMs: number;
  private nextId = 1;
  private sessionId = "";
  private protocolVersion = MCP_PROTOCOL_VERSION;
  private initialized = false;

  constructor(options: McpClientOptions) {
    this.url = options.url;
    this.token = options.token ?? "";
    this.timeoutMs = options.timeoutMs;
  }

  get protocol() { return this.protocolVersion; }

  private headers(extra?: Record<string, string>) {
    return {
      "Content-Type": "application/json",
      "Accept": "application/json, text/event-stream",
      ...(this.sessionId ? { "Mcp-Session-Id": this.sessionId } : {}),
      ...(this.initialized ? { "MCP-Protocol-Version": this.protocolVersion } : {}),
      ...(this.token ? { "Authorization": "Bearer " + this.token } : {}),
      ...extra,
    };
  }

  /** 所有对外文案统一脱敏：令牌值不进入错误消息、返回体或日志。 */
  private safe(value: unknown, limit = 400) {
    return redactMcpText(bounded(value, limit), this.token);
  }

  private timeout(signal?: AbortSignal) {
    const timeout = AbortSignal.timeout(this.timeoutMs);
    return signal ? AbortSignal.any([timeout, signal]) : timeout;
  }

  private translate(error: unknown, signal?: AbortSignal): never {
    if (error instanceof McpClientError) throw error;
    if (signal?.aborted) throw error;
    if (error instanceof Error && (error.name === "TimeoutError" || error.name === "AbortError")) throw new McpClientError("MCP 请求超时", "MCP_TIMEOUT");
    throw new McpClientError("MCP 连接失败：" + this.safe(error), "MCP_CONNECTION_ERROR");
  }

  /** 发送一个 JSON-RPC 请求。http 错误只带状态码；响应体只取有界摘要。 */
  private async request(method: string, params: Record<string, unknown>, signal?: AbortSignal): Promise<unknown> {
    const id = this.nextId++;
    const combined = this.timeout(signal);
    try {
      const response = await fetch(this.url, {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify({ jsonrpc: "2.0", id, method, params }),
        signal: combined,
        redirect: "error",
      });
      const session = response.headers.get("mcp-session-id");
      if (session) this.sessionId = session;
      if (!response.ok) {
        const text = this.safe(await response.text().catch(() => ""));
        throw new McpClientError("MCP 服务返回 HTTP " + response.status + (text ? "：" + text : ""), "MCP_HTTP_ERROR", response.status);
      }
      const contentType = response.headers.get("content-type") ?? "";
      let payload: JsonRpcResponse | undefined;
      if (contentType.includes("text/event-stream")) payload = await readSseResponse(response, id, combined);
      else {
        const text = await response.text();
        if (!text.trim()) throw new McpClientError("MCP 服务返回了空响应", "MCP_PROTOCOL_ERROR", response.status);
        let parsed: JsonRpcResponse | JsonRpcResponse[];
        try { parsed = JSON.parse(text) as JsonRpcResponse | JsonRpcResponse[]; }
        catch { throw new McpClientError("MCP 服务返回了非 JSON 响应", "MCP_PROTOCOL_ERROR", response.status); }
        payload = (Array.isArray(parsed) ? parsed : [parsed]).find(item => item && item.id === id);
      }
      if (!payload) throw new McpClientError("MCP 服务没有返回 id=" + id + " 的响应", "MCP_PROTOCOL_ERROR", response.status);
      if (payload.error) throw responseError(payload);
      return payload.result;
    } catch (error) {
      this.translate(error, signal);
    }
  }

  /** 通知没有 id，服务器通常返回 202；响应体被忽略。 */
  private async notify(method: string, params: Record<string, unknown>, signal?: AbortSignal): Promise<void> {
    const combined = this.timeout(signal);
    try {
      const response = await fetch(this.url, {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify({ jsonrpc: "2.0", method, params }),
        signal: combined,
        redirect: "error",
      });
      const session = response.headers.get("mcp-session-id");
      if (session) this.sessionId = session;
      if (!response.ok) throw new McpClientError("MCP 服务返回 HTTP " + response.status, "MCP_HTTP_ERROR", response.status);
      await response.body?.cancel().catch(() => undefined);
    } catch (error) {
      this.translate(error, signal);
    }
  }

  async initialize(signal?: AbortSignal): Promise<string> {
    if (this.initialized) return this.protocolVersion;
    const result = await this.request("initialize", {
      protocolVersion: MCP_PROTOCOL_VERSION,
      capabilities: {},
      clientInfo: { name: "zane-workbench", version: "1" },
    }, signal) as Record<string, unknown> | undefined;
    if (result && typeof result.protocolVersion === "string" && result.protocolVersion.trim()) this.protocolVersion = result.protocolVersion.trim().slice(0, 40);
    this.initialized = true;
    await this.notify("notifications/initialized", {}, signal);
    return this.protocolVersion;
  }

  /** 发现工具：只发 initialize / initialized / tools/list，绝不调用工具。 */
  async listTools(signal?: AbortSignal): Promise<McpTool[]> {
    await this.initialize(signal);
    const tools: McpTool[] = [];
    let cursor: string | undefined;
    for (let page = 0; page < 20; page += 1) {
      const result = await this.request("tools/list", cursor ? { cursor } : {}, signal) as Record<string, unknown> | undefined;
      const list = Array.isArray(result?.tools) ? result.tools : [];
      tools.push(...list as McpTool[]);
      const next = typeof result?.nextCursor === "string" && result.nextCursor.trim() ? result.nextCursor.trim().slice(0, 2048) : undefined;
      if (!next) return tools;
      cursor = next;
    }
    throw new McpClientError("MCP tools/list 分页超过 20 页", "MCP_PROTOCOL_ERROR");
  }

  /** 调用一个工具。一次调用只发一次请求，不自动重试（可能产生付费生成）。 */
  async callTool(name: string, args: Record<string, unknown>, signal?: AbortSignal): Promise<McpToolCallResult> {
    await this.initialize(signal);
    const result = await this.request("tools/call", { name, arguments: args }, signal) as Record<string, unknown> | undefined;
    if (!result || typeof result !== "object") throw new McpClientError("MCP tools/call 没有返回结果对象", "MCP_PROTOCOL_ERROR");
    const content = Array.isArray(result.content)
      ? result.content.filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === "object" && !Array.isArray(item))
      : [];
    return {
      content,
      ...(result.structuredContent && typeof result.structuredContent === "object" && !Array.isArray(result.structuredContent) ? { structuredContent: result.structuredContent as Record<string, unknown> } : {}),
      isError: result.isError === true,
    };
  }

  /** 尽力关闭会话；失败不影响步骤结果。 */
  async close(): Promise<void> {
    if (!this.sessionId) return;
    try {
      await fetch(this.url, { method: "DELETE", headers: this.headers(), signal: AbortSignal.timeout(5000), redirect: "error" });
    } catch { /* best effort */ }
    this.sessionId = "";
    this.initialized = false;
  }
}
