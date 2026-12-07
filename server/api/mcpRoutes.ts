import { Router, type Response } from "express";
import { mcpServerKey, mcpServerQuery } from "../domain/mcpConnections.js";
import { HttpError } from "../errors.js";
import type { McpConnectionService } from "../services/mcpConnectionService.js";

function authorize(res: Response) {
  // Fail closed if mounted without the shared identity middleware.
  if (typeof res.locals.authorizeAdmin !== "function") throw new HttpError(403, "需要管理员权限", "ADMIN_REQUIRED");
  res.locals.authorizeAdmin();
}
function parseQuery(input: unknown) {
  const parsed = mcpServerQuery.safeParse(input);
  if (!parsed.success) throw new HttpError(400, "MCP 服务列表查询参数无效：limit 1–100，cursor 与 q 为可选", "INVALID_MCP_SERVER_REQUEST");
  return parsed.data;
}
function serverId(value: string | string[] | undefined) {
  const parsed = mcpServerKey.safeParse({ serverId: Array.isArray(value) ? value[0] : value });
  if (!parsed.success) throw new HttpError(400, "MCP 服务 ID 无效：只能使用字母、数字和 _ . -，且以字母或数字开头", "INVALID_MCP_SERVER_REQUEST");
  return parsed.data.serverId;
}
function noQuery(req: { query: Record<string, unknown> }) {
  if (Object.keys(req.query).length) throw new HttpError(400, "此操作不接受查询参数", "INVALID_MCP_SERVER_REQUEST");
}

/** 系统 MCP 服务注册表：只有管理员能读写，普通用户看不到也改不了。
 *  响应只含 URL、令牌环境变量名与工具目录，绝不回显令牌值。
 *  发现工具会真实访问该 MCP 服务，但只发 initialize / initialized / tools/list：
 *  不调用任何工具、不生成媒体、不计费。 */
export function createMcpRouter(service: McpConnectionService) {
  const router = Router();
  router.get("/api/v1/settings/mcp-servers", (req, res) => {
    authorize(res);
    const query = parseQuery(req.query);
    res.set("Cache-Control", "no-store").json(service.read(query));
  });
  router.post("/api/v1/settings/mcp-servers", (req, res) => {
    authorize(res);
    noQuery(req);
    res.set("Cache-Control", "no-store").status(201).json(service.create(req.body, () => authorize(res)));
  });
  router.get("/api/v1/settings/mcp-servers/:serverId", (req, res) => {
    authorize(res);
    noQuery(req);
    res.set("Cache-Control", "no-store").json(service.get(serverId(req.params.serverId)));
  });
  router.patch("/api/v1/settings/mcp-servers/:serverId", (req, res) => {
    authorize(res);
    noQuery(req);
    res.set("Cache-Control", "no-store").json(service.update(serverId(req.params.serverId), req.body, () => authorize(res)));
  });
  router.delete("/api/v1/settings/mcp-servers/:serverId", (req, res) => {
    authorize(res);
    noQuery(req);
    res.set("Cache-Control", "no-store").json(service.remove(serverId(req.params.serverId), req.body, () => authorize(res)));
  });
  router.post("/api/v1/settings/mcp-servers/:serverId/tools", async (req, res) => {
    authorize(res);
    noQuery(req);
    res.set("Cache-Control", "no-store").json(await service.discover(serverId(req.params.serverId), () => authorize(res)));
  });
  return router;
}
