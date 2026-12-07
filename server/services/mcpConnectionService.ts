import {
  MCP_MAX_TOOLS, MCP_PROTOCOL_VERSION, MCP_SERVER_COLLECTION, MCP_SERVER_FORMAT, MCP_SERVER_LIST_FORMAT,
  MCP_TOOL_DISCOVERY_FORMAT, MCP_TRANSPORT,
  createMcpServer, deleteMcpServer, mcpServerDocumentId, mcpServerQuery,
  mcpServerSchema, normalizeMcpServerId, normalizeMcpServerName, normalizeMcpServerUrl, normalizeMcpTokenEnv, normalizeMcpTools,
  updateMcpServer, type McpServer, type McpServerList, type McpServerRecord, type McpTool, type McpToolDiscovery,
} from "../domain/mcpConnections.js";
import { contentRevision } from "../domain/sceneContent.js";
import { HttpError } from "../errors.js";
import { McpStreamableHttpClient, McpClientError, redactMcpText } from "../execution/mcpClient.js";
import { log } from "../observability/logger.js";
import type { SqliteStore } from "../storage/sqliteStore.js";

const SYSTEM = "@zane-system";
const COLLECTION = MCP_SERVER_COLLECTION;

function invalid(message: string) {
  return new HttpError(400, message, "INVALID_MCP_SERVER_REQUEST");
}
function conflict(message = "MCP 服务配置已变化，请重新读取并核对后保存；不要重放旧请求") {
  return new HttpError(409, message, "RESOURCE_REVISION_CONFLICT");
}

/** 系统级 MCP 服务注册表：UI、HTTP 与 MCP 共用同一份 SQLite 文档集合与 revision 保护。
 *
 *  安全边界：
 *  - 只保存 URL 与令牌的**环境变量名**；值只在执行时从工作台进程环境读取，绝不落库、不回显、不进日志。
 *  - 地址允许本机/内网（Magpie 等本机服务），但拒绝 URL 内嵌凭据、查询串与片段。
 *  - 发现只发 initialize / initialized / tools/list，不调用任何工具、不生成媒体、不计费。 */
export class McpConnectionService {
  constructor(private readonly store: SqliteStore) {}

  private savedServers(): McpServerRecord[] {
    return this.store.listDocuments<McpServerRecord>(SYSTEM, COLLECTION)
      .filter(document => typeof document?.id === "string" && document.id.startsWith(mcpServerDocumentId("")) && typeof document.serverId === "string")
      .sort((left, right) => left.serverId.localeCompare(right.serverId));
  }

  private saved(serverId: string): McpServerRecord | undefined {
    return this.store.getDocument<McpServerRecord>(SYSTEM, COLLECTION, mcpServerDocumentId(serverId));
  }

  private tokenValue(tokenEnv: string): string {
    if (!tokenEnv) return "";
    const value = process.env[tokenEnv];
    return typeof value === "string" && value.length ? value : "";
  }

  private project(record: McpServerRecord): McpServer {
    return mcpServerSchema.parse({
      format: MCP_SERVER_FORMAT,
      serverId: record.serverId,
      name: record.name,
      url: record.url,
      tokenEnv: record.tokenEnv ?? "",
      hasToken: Boolean(record.tokenEnv),
      tokenAvailable: Boolean(record.tokenEnv && this.tokenValue(record.tokenEnv)),
      enabled: record.enabled === true,
      configured: record.enabled === true && Boolean(record.name) && Boolean(record.url),
      tools: Array.isArray(record.tools) ? record.tools : [],
      toolsFetchedAt: record.toolsFetchedAt ?? null,
      revision: record.revision,
      transport: MCP_TRANSPORT,
      protocolVersion: MCP_PROTOCOL_VERSION,
      nextAction: "discover_tools_or_update_with_revision",
    });
  }

  read(input: unknown = {}): McpServerList {
    const parsed = mcpServerQuery.safeParse(input);
    if (!parsed.success) throw invalid("MCP 服务列表查询参数无效：limit 1–100，cursor 与 q 为可选");
    const { limit, cursor, q } = parsed.data;
    const keyword = q?.trim().toLowerCase();
    const servers = this.savedServers().filter(server => !keyword
      || server.serverId.toLowerCase().includes(keyword)
      || server.name.toLowerCase().includes(keyword)
      || server.url.toLowerCase().includes(keyword)
      || (server.tools ?? []).some(tool => tool.name.toLowerCase().includes(keyword)));
    const revision = contentRevision(servers.map(server => this.project(server)));
    let offset = 0;
    if (cursor) {
      try {
        const token = JSON.parse(Buffer.from(cursor, "base64url").toString("utf8")) as { format?: string; revision?: string; offset?: number };
        if (token.format !== "mcp-server-page/v1" || !Number.isSafeInteger(token.offset) || (token.offset ?? 0) < 1 || typeof token.revision !== "string") throw new Error();
        if (token.revision !== revision) throw new HttpError(409, "MCP 服务目录在分页期间变化，请重读第一页", "MCP_SERVER_PAGE_CHANGED", { currentRevision: revision, nextAction: "read_first_page" });
        if ((token.offset ?? 0) >= servers.length) throw new Error();
        offset = token.offset!;
      } catch (error) {
        if (error instanceof HttpError) throw error;
        throw invalid("MCP 服务列表游标无效");
      }
    }
    const page = servers.slice(offset, offset + limit).map(server => this.project(server));
    const nextOffset = offset + page.length;
    const hasMore = nextOffset < servers.length;
    return {
      format: MCP_SERVER_LIST_FORMAT,
      revision,
      total: servers.length,
      servers: page,
      hasMore,
      ...(hasMore ? { nextCursor: Buffer.from(JSON.stringify({ format: "mcp-server-page/v1", revision, offset: nextOffset })).toString("base64url") } : {}),
      transport: MCP_TRANSPORT,
      protocolVersion: MCP_PROTOCOL_VERSION,
      maxTools: MCP_MAX_TOOLS,
      nextAction: "create_or_update_server_then_discover_tools",
    };
  }

  get(serverId: string): McpServer {
    const id = this.normalizeId(serverId);
    const record = this.saved(id);
    if (!record) throw new HttpError(404, `MCP 服务不存在：${id}；先用 list_mcp_servers 读取当前目录`, "MCP_SERVER_NOT_FOUND");
    return this.project(record);
  }

  private normalizeId(value: string) {
    try { return normalizeMcpServerId(value); }
    catch (error) { throw invalid(error instanceof Error ? error.message : "MCP 服务 ID 无效"); }
  }

  private normalizeFields(input: { name: string; url: string; tokenEnv?: string }) {
    try {
      const name = normalizeMcpServerName(input.name);
      const url = normalizeMcpServerUrl(input.url);
      const tokenEnv = input.tokenEnv === undefined ? undefined : normalizeMcpTokenEnv(input.tokenEnv);
      if (!name || !url) throw new Error("MCP 服务需要填写名称与地址");
      return { name, url, tokenEnv };
    } catch (error) {
      throw invalid(error instanceof Error ? error.message : "MCP 服务设置无效");
    }
  }

  create(input: unknown, authorize: () => void): McpServer {
    const parsed = createMcpServer.safeParse(input);
    if (!parsed.success) throw invalid("新建 MCP 服务需要 serverId/name/url；tokenEnv 与 enabled 可选；不接受未知字段");
    const serverId = this.normalizeId(parsed.data.serverId);
    const fields = this.normalizeFields(parsed.data);
    if (this.store.getDocument(SYSTEM, COLLECTION, mcpServerDocumentId(serverId))) {
      throw new HttpError(409, `MCP 服务 ${serverId} 已存在；响应丢失时用 get_mcp_server 读同一 ID 对账，不换 ID 重建`, "MCP_SERVER_ALREADY_EXISTS");
    }
    try {
      this.store.putDocumentChecked<McpServerRecord>(SYSTEM, COLLECTION, {
        id: mcpServerDocumentId(serverId),
        revision: 0,
        serverId,
        name: fields.name,
        url: fields.url,
        tokenEnv: fields.tokenEnv ?? "",
        enabled: parsed.data.enabled === true,
        tools: [],
        toolsFetchedAt: null,
      }, 0, authorize);
    } catch (error) {
      if (error instanceof Error && error.message === "DOCUMENT_CONFLICT") {
        throw new HttpError(409, `MCP 服务 ${serverId} 已存在；响应丢失时用 get_mcp_server 读同一 ID 对账，不换 ID 重建`, "MCP_SERVER_ALREADY_EXISTS");
      }
      throw error;
    }
    log("info", "mcp.server_saved", { serverId, enabled: parsed.data.enabled === true, hasTokenEnv: Boolean(fields.tokenEnv), revision: 1 });
    return this.get(serverId);
  }

  update(serverId: string, input: unknown, authorize: () => void): McpServer {
    const id = this.normalizeId(serverId);
    const parsed = updateMcpServer.safeParse(input);
    if (!parsed.success) throw invalid("更新 MCP 服务需要当前 revision 与 name/url/enabled；tokenEnv 省略=保持、空串=清除；不接受未知字段");
    const existing = this.saved(id);
    if (!existing) throw new HttpError(404, `MCP 服务不存在：${id}；先用 list_mcp_servers 读取当前目录`, "MCP_SERVER_NOT_FOUND");
    const fields = this.normalizeFields(parsed.data);
    const tokenEnv = parsed.data.tokenEnv === undefined ? existing.tokenEnv ?? "" : fields.tokenEnv ?? "";
    // 地址或令牌来源变了，旧工具缓存不再可信：清空缓存，迫使重新发现，而不是让步骤引用过期目录。
    const invalidated = fields.url !== existing.url || tokenEnv !== (existing.tokenEnv ?? "");
    try {
      this.store.putDocumentChecked<McpServerRecord>(SYSTEM, COLLECTION, {
        id: mcpServerDocumentId(id),
        revision: parsed.data.revision,
        serverId: id,
        name: fields.name,
        url: fields.url,
        tokenEnv,
        enabled: parsed.data.enabled,
        tools: invalidated ? [] : existing.tools ?? [],
        toolsFetchedAt: invalidated ? null : existing.toolsFetchedAt ?? null,
      }, parsed.data.revision, authorize);
    } catch (error) {
      if (error instanceof Error && error.message === "DOCUMENT_CONFLICT") throw conflict();
      throw error;
    }
    log("info", "mcp.server_saved", { serverId: id, enabled: parsed.data.enabled, hasTokenEnv: Boolean(tokenEnv), cacheInvalidated: invalidated, revision: parsed.data.revision + 1 });
    return this.get(id);
  }

  remove(serverId: string, input: unknown, authorize: () => void): { serverId: string; deleted: boolean; nextAction: string } {
    const id = this.normalizeId(serverId);
    const parsed = deleteMcpServer.safeParse(input);
    if (!parsed.success) throw invalid("删除 MCP 服务需要当前 revision；不接受未知字段");
    if (!this.saved(id)) throw new HttpError(404, `MCP 服务不存在：${id}；先用 list_mcp_servers 读取当前目录`, "MCP_SERVER_NOT_FOUND");
    try {
      this.store.deleteDocumentChecked(SYSTEM, COLLECTION, mcpServerDocumentId(id), parsed.data.revision, authorize);
    } catch (error) {
      if (error instanceof Error && error.message === "DOCUMENT_CONFLICT") throw conflict("MCP 服务删除冲突：对象已被改动，请重新读取 revision 后再决定；不要重放删除");
      throw error;
    }
    log("info", "mcp.server_deleted", { serverId: id });
    return { serverId: id, deleted: true, nextAction: "list_mcp_servers" };
  }

  /** 运行期解析：步骤只引用 serverId。返回令牌值仅供执行器构造请求头，不进入任何持久化结果。 */
  connection(serverId: string): { serverId: string; url: string; token: string; enabled: boolean; tools: string[]; revision: number } {
    const id = this.normalizeId(serverId);
    const record = this.saved(id);
    if (!record) throw new HttpError(400, `MCP 服务不存在：${id}；请先在集成连接中配置并发现工具`, "MCP_SERVER_NOT_FOUND");
    if (!record.enabled) throw new HttpError(400, `MCP 服务未启用：${id}；请先在集成连接中启用它`, "MCP_SERVER_DISABLED");
    return {
      serverId: record.serverId, url: record.url, token: this.tokenValue(record.tokenEnv ?? ""), enabled: true,
      tools: (record.tools ?? []).map(tool => tool.name), revision: record.revision,
    };
  }

  /** 发现工具并写回缓存；失败不写空列表，也不清空旧缓存。 */
  async discover(serverId: string, authorize: () => void, timeoutMs = 60000): Promise<McpToolDiscovery> {
    const id = this.normalizeId(serverId);
    const record = this.saved(id);
    if (!record) throw new HttpError(404, `MCP 服务不存在：${id}；先用 list_mcp_servers 读取当前目录`, "MCP_SERVER_NOT_FOUND");
    const client = new McpStreamableHttpClient({ url: record.url, token: this.tokenValue(record.tokenEnv ?? ""), timeoutMs: Math.max(1000, Math.min(timeoutMs, 300000)) });
    let tools: McpTool[];
    try {
      tools = normalizeMcpTools(await client.listTools());
    } catch (error) {
      const message = redactMcpText(error instanceof McpClientError ? error.message : error instanceof Error ? error.message : String(error), this.tokenValue(record.tokenEnv ?? ""));
      // 失败不写空列表、也不清空旧缓存：宁可让用户看到旧目录与明确错误，也不要丢掉已发现的事实。
      throw new HttpError(502, "MCP 工具发现失败：" + message.slice(0, 600), "MCP_DISCOVERY_FAILED", { status: error instanceof McpClientError ? error.status : undefined });
    } finally {
      await client.close();
    }
    const toolsFetchedAt = new Date().toISOString();
    try {
      this.store.putDocumentChecked<McpServerRecord>(SYSTEM, COLLECTION, {
        id: mcpServerDocumentId(id),
        revision: record.revision,
        serverId: id,
        name: record.name,
        url: record.url,
        tokenEnv: record.tokenEnv ?? "",
        enabled: record.enabled,
        tools,
        toolsFetchedAt,
      }, record.revision, authorize);
    } catch (error) {
      if (error instanceof Error && error.message === "DOCUMENT_CONFLICT") {
        throw new HttpError(409, "发现工具期间该 MCP 服务配置已被改动，本次结果未写入；请重新读取后再次发现", "RESOURCE_REVISION_CONFLICT");
      }
      throw error;
    }
    log("info", "mcp.tools_discovered", { serverId: id, tools: tools.length, protocolVersion: client.protocol });
    return {
      format: MCP_TOOL_DISCOVERY_FORMAT,
      serverId: id,
      revision: record.revision + 1,
      tools,
      toolsFetchedAt,
      protocolVersion: client.protocol,
      nextAction: "use_tool_name_in_step",
    };
  }
}
