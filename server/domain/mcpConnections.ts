import * as z from "zod/v4";

/** 系统级 MCP 服务连接配置与工具目录契约。
 *
 *  这里只保存「连到哪个 MCP 服务、用什么工具」的配置与发现结果，不保存任何凭据值：
 *  可选的 tokenEnv 只是一个环境变量名，值由执行进程在调用时读取，读接口、日志、运行记录
 *  与发布快照都只看得到变量名。URL 允许本机/内网地址（Magpie 等本机服务正是这种形态），
 *  但拒绝 URL 内嵌用户名密码、查询串与片段。 */

export const MCP_SERVER_COLLECTION = "settings";
export const MCP_SERVER_ID_PREFIX = "mcp-server:";
export const MCP_SERVER_FORMAT = "zane-studio.mcp-server/v1";
export const MCP_SERVER_LIST_FORMAT = "zane-studio.mcp-server-list/v1";
export const MCP_TOOL_DISCOVERY_FORMAT = "zane-studio.mcp-tool-discovery/v1";
export const MCP_SERVER_ID_PATTERN = "^[a-zA-Z0-9][a-zA-Z0-9_.-]*$";
export const MCP_TOKEN_ENV_PATTERN = "^MCP_[A-Z0-9_]{1,124}$";
/** Streamable HTTP 是唯一传输；stdio 子进程不由工作台管理（本机客户端自行启动）。 */
export const MCP_TRANSPORT = "streamable-http";
/** 与 Magpie 实测一致的协议版本；服务端返回别的版本时以服务端为准并记录。 */
export const MCP_PROTOCOL_VERSION = "2025-03-26";
export const MCP_MAX_TOOLS = 200;
export const MCP_MAX_TOOL_SCHEMA_BYTES = 128 * 1024;

export const mcpServerIdSchema = z.string().regex(/^[a-zA-Z0-9][a-zA-Z0-9_.-]*$/);
export const mcpTokenEnvSchema = z.string().regex(/^[A-Z][A-Z0-9_]{0,127}$/);

export const mcpToolAnnotationsSchema = z.object({
  readOnlyHint: z.boolean().optional(),
  destructiveHint: z.boolean().optional(),
  idempotentHint: z.boolean().optional(),
  openWorldHint: z.boolean().optional(),
}).strict();
export type McpToolAnnotations = z.infer<typeof mcpToolAnnotationsSchema>;

export const mcpToolSchema = z.object({
  name: z.string().min(1).max(200),
  title: z.string().max(200).optional(),
  description: z.string().max(8000).optional(),
  inputSchema: z.record(z.string(), z.json()).optional(),
  annotations: mcpToolAnnotationsSchema.optional(),
}).strict();
export type McpTool = z.infer<typeof mcpToolSchema>;

/** 落库形态：serverId 稳定，revision 各自保护；tools 是最近一次成功发现的缓存。 */
export interface McpServerRecord {
  id: string;
  revision: number;
  serverId: string;
  name: string;
  url: string;
  tokenEnv: string;
  enabled: boolean;
  tools: McpTool[];
  toolsFetchedAt: string | null;
}

export interface McpServer {
  format: typeof MCP_SERVER_FORMAT;
  serverId: string;
  name: string;
  url: string;
  tokenEnv: string;
  hasToken: boolean;
  tokenAvailable: boolean;
  enabled: boolean;
  configured: boolean;
  tools: McpTool[];
  toolsFetchedAt: string | null;
  revision: number;
  transport: typeof MCP_TRANSPORT;
  protocolVersion: string;
  nextAction: "discover_tools_or_update_with_revision";
}

export const mcpServerSchema = z.object({
  format: z.literal(MCP_SERVER_FORMAT),
  serverId: z.string(),
  name: z.string(),
  url: z.string(),
  tokenEnv: z.string().describe("可选的环境变量名；只保存变量名，密钥值永不返回、永不落库"),
  hasToken: z.boolean().describe("是否配置了 tokenEnv"),
  tokenAvailable: z.boolean().describe("执行进程环境里是否真的有该变量；只报告存在性，不回显值"),
  enabled: z.boolean(),
  configured: z.boolean(),
  tools: z.array(mcpToolSchema),
  toolsFetchedAt: z.string().nullable(),
  revision: z.int().nonnegative(),
  transport: z.literal(MCP_TRANSPORT),
  protocolVersion: z.string(),
  nextAction: z.literal("discover_tools_or_update_with_revision"),
}).strict();
export type McpServerView = z.infer<typeof mcpServerSchema>;

export const mcpServerQuery = z.object({
  limit: z.coerce.number().int().min(1).max(100).default(24).describe("单页 MCP 服务数量；默认24，最大100；hasMore 时用同一列表 revision 的 nextCursor 继续读取"),
  cursor: z.string().min(1).max(2048).optional().describe("上页 nextCursor，绑定列表 revision；409 MCP_SERVER_PAGE_CHANGED 时重读第一页"),
  q: z.string().max(200).optional().describe("可选关键词，按 serverId、显示名、URL 或已发现工具名过滤"),
}).strict();

export const mcpServerKey = z.object({
  serverId: mcpServerIdSchema.describe("MCP 服务稳定 ID（客户端预生成的 UUID 或 slug）；不存在返回 404 MCP_SERVER_NOT_FOUND"),
}).strict();

export const mcpServerFields = {
  name: z.string().max(160).describe("显示名，例如「Magpie 图像」「本机知识库」；只用于展示与检索，不构成身份"),
  url: z.string().max(1024).describe("Streamable HTTP 端点完整地址，例如 http://127.0.0.1:3425/mcp/magpie/image；允许本机/内网/回环（这是有意例外），只接受 http/https，拒绝 URL 内嵌用户名密码、查询串与片段"),
  tokenEnv: z.string().max(128).optional().describe("可选：Bearer 令牌的**环境变量名**（^MCP_[A-Z0-9_]{1,124}$），执行时从工作台进程环境读取；只保存变量名，值永不落库、不回显、不进日志/运行/快照。空串表示清除"),
  enabled: z.boolean().optional().describe("true 时步骤可选该服务；默认 false。启用需要 name/url，不要求令牌（本机服务通常不需要）"),
} as const;

export const createMcpServer = z.object({
  serverId: mcpServerIdSchema.describe("调用前生成并保存的稳定 ID（UUID 或 slug）；响应丢失用 get_mcp_server 读同一 ID 对账，不换 ID 重建。重复 ID 返回 409 MCP_SERVER_ALREADY_EXISTS"),
  ...mcpServerFields,
}).strict();

export const updateMcpServer = z.object({
  revision: z.int().nonnegative().describe("读取服务得到的当前 revision；409 或响应丢失后先重新读取，不自动重放"),
  name: mcpServerFields.name,
  url: mcpServerFields.url,
  tokenEnv: mcpServerFields.tokenEnv,
  enabled: z.boolean().describe("完整替换；true 需要 name/url"),
}).strict();

export const deleteMcpServer = z.object({
  revision: z.int().nonnegative().describe("读取服务得到的当前 revision；旧 revision 返回 409 RESOURCE_REVISION_CONFLICT"),
}).strict();

export const discoverMcpTools = z.object({}).strict();

export const mcpToolDiscoverySchema = z.object({
  format: z.literal(MCP_TOOL_DISCOVERY_FORMAT),
  serverId: z.string(),
  revision: z.int().nonnegative(),
  tools: z.array(mcpToolSchema),
  toolsFetchedAt: z.string(),
  protocolVersion: z.string(),
  nextAction: z.literal("use_tool_name_in_step"),
}).strict();
export type McpToolDiscovery = z.infer<typeof mcpToolDiscoverySchema>;

export const mcpServerListSchema = z.object({
  format: z.literal(MCP_SERVER_LIST_FORMAT),
  revision: z.string(),
  total: z.int().nonnegative(),
  servers: z.array(mcpServerSchema),
  hasMore: z.boolean(),
  nextCursor: z.string().optional(),
  transport: z.literal(MCP_TRANSPORT),
  protocolVersion: z.string(),
  maxTools: z.int().positive(),
  nextAction: z.literal("create_or_update_server_then_discover_tools"),
}).strict();
export type McpServerList = z.infer<typeof mcpServerListSchema>;

/** 机器契约：MCP 服务配置、发现与 core.mcp_tool 执行共享同一份事实。 */
export const MCP_CONNECTION_CONTRACT = {
  version: "1",
  transport: {
    type: MCP_TRANSPORT,
    endpoints: "POST <url> with Content-Type: application/json and Accept: application/json, text/event-stream; a text/event-stream body is parsed as SSE, a JSON body as one JSON-RPC response; Mcp-Session-Id from the initialize response is sent on later requests and DELETE <url> ends the session best-effort",
    methods: ["initialize", "notifications/initialized", "tools/list", "tools/call"],
    protocols: [MCP_PROTOCOL_VERSION],
    limits: { tools: MCP_MAX_TOOLS, toolSchemaBytes: MCP_MAX_TOOL_SCHEMA_BYTES, requestTimeoutSeconds: "workflowTimeoutMinutes", discoveryCalls: "initialize + initialized + tools/list pages; never tools/call" },
  },
  servers: {
    storage: "authoritative SQLite production_documents, one revision-protected document per server (collection settings, id mcp-server:<serverId>); never browser storage and never a scenario definition",
    fields: {
      serverId: { type: "string", format: MCP_SERVER_ID_PATTERN, description: "stable client-chosen UUID or slug; part of the document id and never rewritten" },
      name: { type: "string", maximumLength: 160, required: true, description: "display name only; it is not an identity" },
      url: { type: "string", maximumLength: 1024, required: true, protocol: "http|https", addressPolicy: "loopback and private addresses are allowed on purpose (Magpie and other local MCP services); no embedded username/password, query string or fragment", credentialsInUrl: "rejected" },
      tokenEnv: { type: "string", format: MCP_TOKEN_ENV_PATTERN, optional: true, description: "Bearer token environment variable NAME only; it must begin with MCP_. The value is read from the workbench process environment at request time and is never stored, returned, logged, written to a run record, run input archive, published snapshot or export manifest", writeSemantics: { omitted: "keep the stored environment variable name unchanged", emptyString: "clear it", nonEmpty: "replace it" } },
      tools: { type: "array", maximumItems: MCP_MAX_TOOLS, description: "last successful tools/list cache; discovery never calls a tool and never generates media or incurs model cost" },
      toolsFetchedAt: { type: ["string", "null"], default: null },
      enabled: { type: "boolean", default: false },
      revision: { type: "integer", minimum: 0 },
    },
    conflicts: {
      createDuplicate: 409, createDuplicateCode: "MCP_SERVER_ALREADY_EXISTS",
      updateDeleteOrStaleDiscovery: 409, updateDeleteCode: "RESOURCE_REVISION_CONFLICT",
      listCursor: 409, listCursorCode: "MCP_SERVER_PAGE_CHANGED",
      unknownServer: 404, unknownServerCode: "MCP_SERVER_NOT_FOUND",
      disabledServer: 400, disabledServerCode: "MCP_SERVER_DISABLED",
    },
  },
  step: {
    capabilityId: "core.mcp_tool",
    version: "1",
    selection: "capabilityConfig.connectionId + capabilityConfig.toolName; the tool's inputSchema is copied into the step's declared inputs, and capabilityConfig.arguments is a JSON template with {{inputKey}} placeholders",
    referenceImages: "capabilityConfig.referenceImages = [{inputKey, argument, mode:data_url|url|path, maxItems?}]; only the run's declared and archived images are read, converted to data URLs by default, and written into the named tool argument; no arbitrary local path and no other run's file",
    outputs: { result: "structuredContent, or parsed text JSON, or {text}; optional resultPath selects a value inside it", text: "concatenated text content; optional textPath selects a value inside the structured result", images: "MCP image content blocks plus optional imagePaths URL fields; bytes are archived under this run's outputs/media and returned as authenticated run media URLs. Only images at the configured server origin or capabilityConfig.imageHosts are downloaded, following no redirects, at most 16 images / 20MB each / 64MB total", task: "async task metadata: {tool, taskId, resultTool, polls}" },
    mediaSupport: "text/JSON and image results are archived; video results are not archived and generate_video is rejected explicitly with MCP_VIDEO_UNSUPPORTED",
    revisionPin: "optional capabilityConfig.connectionRevision pins the server revision observed when the step was configured; when the server document changed the step fails with MCP_CONNECTION_REVISION_CHANGED instead of silently using another endpoint",
    async: {
      trigger: "a tool result that contains a task id at capabilityConfig.taskIdPath, in structuredContent.id/taskId/generationId, in JSON text, or as a standalone id token",
      polling: "capabilityConfig.taskResultTool (default generation_result) with capabilityConfig.taskIdArgument (default id), every pollIntervalSeconds (1-30, default 2) up to pollTimeoutSeconds (30-1800, default 600) and the run's step timeout",
      dedup: "the task id is written to the run archive (mcp/<stepId>.json) immediately after submission; resume/re-execution of the same run polls the same id instead of calling the generating tool again. A marker with status=submitting is persisted BEFORE tools/call and a failed write aborts the step without sending; a later run that finds submitting (result unknown) refuses to resend and fails with MCP_SUBMIT_UNCERTAIN unless onTaskUnavailable=regenerate. New runIds inherit the source run's marker. The marker also records a completed result so a crash after generation cannot pay twice. onTaskUnavailable=fail (default) never silently regenerates; regenerate is opt-in",
      cancellation: "the run AbortSignal aborts both the tools/call request and the poll wait",
    },
    failureMessages: ["MCP 服务不存在", "MCP 服务未启用", "MCP 工具未在最近一次发现中登记", "MCP 连接失败", "MCP 请求超时", "MCP 工具执行失败", "MCP 异步任务结果不可用", "MCP 异步任务等待超时", "MCP 上一次提交结果未知", "MCP 图片输入无效", "MCP 图片结果无效"],
  },
  sideEffects: {
    configure: "none",
    discover: "initialize + notifications/initialized + tools/list against the configured server, then one revision-protected cache write; never calls a tool, generates media or incurs model cost",
    execute: "one tools/call per step (plus result-tool polls for async tasks); may create a paid generation at the configured server; never retried automatically and never regenerated after a submitted task id is known",
  },
} as const;

/** URL 归一化：保留路径，去掉末尾斜杠；拒绝凭据、查询串与片段。 */
export function normalizeMcpServerUrl(value: string): string {
  const trimmed = value.trim();
  if (!trimmed) return "";
  if (trimmed.length > 1024) throw new Error("MCP 服务地址过长，最多 1024 个字符");
  if (/[\0\r\n\t]/.test(trimmed)) throw new Error("MCP 服务地址不能包含控制字符");
  let parsed: URL;
  try { parsed = new URL(trimmed); }
  catch { throw new Error("MCP 服务地址必须是完整的 http(s) 地址，例如 http://127.0.0.1:3425/mcp/magpie/image"); }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") throw new Error("MCP 服务地址只支持 http 或 https");
  if (parsed.username || parsed.password) throw new Error("MCP 服务地址不能内嵌用户名或密码；令牌只通过 tokenEnv 环境变量名提供");
  if (parsed.search || parsed.hash) throw new Error("MCP 服务地址不能带查询串或片段");
  return parsed.toString().replace(/\/+$/, "");
}

export function normalizeMcpServerId(value: string): string {
  const trimmed = value.trim();
  if (!trimmed) throw new Error("MCP 服务 ID 不能为空");
  if (trimmed.length > 200) throw new Error("MCP 服务 ID 过长，最多 200 个字符");
  if (!/^[a-zA-Z0-9][a-zA-Z0-9_.-]*$/.test(trimmed)) throw new Error("MCP 服务 ID 只能使用字母、数字和 _ . -，且以字母或数字开头");
  return trimmed;
}

export function normalizeMcpServerName(value: string): string {
  const trimmed = value.trim();
  if (!trimmed) return "";
  if (trimmed.length > 160) throw new Error("MCP 服务名称过长，最多 160 个字符");
  if (/[\0\r\n\t]/.test(trimmed)) throw new Error("MCP 服务名称不能包含控制字符");
  return trimmed;
}

/** 只校验变量名格式；任何情况下都不读取、不回显、不比较它的值。 */
export function normalizeMcpTokenEnv(value: string): string {
  const trimmed = value.trim();
  if (!trimmed) return "";
  if (!/^MCP_[A-Z0-9_]{1,124}$/.test(trimmed)) throw new Error("MCP 令牌环境变量名必须以 MCP_ 开头，后续仅使用大写字母、数字和下划线");
  return trimmed;
}

export function mcpServerDocumentId(serverId: string): string {
  return MCP_SERVER_ID_PREFIX + serverId;
}

/** 服务端返回的工具目录：只保留可序列化的描述性字段，按 name 去重并排序。 */
export function normalizeMcpTools(value: unknown): McpTool[] {
  if (!Array.isArray(value)) throw new Error("MCP tools/list 没有返回工具数组");
  const seen = new Set<string>();
  const tools: McpTool[] = [];
  for (const item of value) {
    if (!item || typeof item !== "object" || Array.isArray(item)) continue;
    const record = item as Record<string, unknown>;
    const name = typeof record.name === "string" ? record.name.trim() : "";
    if (!name || name.length > 200 || seen.has(name)) continue;
    seen.add(name);
    const inputSchema = record.inputSchema && typeof record.inputSchema === "object" && !Array.isArray(record.inputSchema)
      ? record.inputSchema as McpTool["inputSchema"]
      : undefined;
    if (inputSchema) {
      let serialized = "";
      try { serialized = JSON.stringify(inputSchema); } catch { throw new Error(`MCP 工具 ${name} 的 inputSchema 不可序列化`); }
      if (serialized.length > MCP_MAX_TOOL_SCHEMA_BYTES) throw new Error(`MCP 工具 ${name} 的 inputSchema 超过 ${MCP_MAX_TOOL_SCHEMA_BYTES} 字节`);
    }
    const annotations = record.annotations && typeof record.annotations === "object" && !Array.isArray(record.annotations)
      ? Object.fromEntries(Object.entries(record.annotations as Record<string, unknown>).filter(([key, value]) => ["readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"].includes(key) && typeof value === "boolean"))
      : undefined;
    tools.push({
      name,
      ...(typeof record.title === "string" && record.title.trim() ? { title: record.title.trim().slice(0, 200) } : {}),
      ...(typeof record.description === "string" && record.description.trim() ? { description: record.description.trim().slice(0, 8000) } : {}),
      ...(inputSchema ? { inputSchema } : {}),
      ...(annotations && Object.keys(annotations).length ? { annotations: annotations as McpTool["annotations"] } : {}),
    });
  }
  if (tools.length > MCP_MAX_TOOLS) throw new Error(`MCP 工具数量超过上限 ${MCP_MAX_TOOLS}`);
  return tools.sort((left, right) => left.name.localeCompare(right.name));
}
