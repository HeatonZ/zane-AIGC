import type { AI_FOUNDATION_FEATURES } from "./features.js";
import type { AiOperation } from "./operations.js";
import * as z from "zod/v4";

/**
 * Discovery projections. `get_workbench` is read on every session and used to cost ~81KB,
 * because it re-sent every tool description and every feature essay even though MCP clients
 * already receive the same text from `tools/list` and `zane://openapi`. The summary projection
 * keeps the routing/effect/role facts and drops only prose, and it always says so explicitly
 * instead of silently returning a thinner object.
 */
export type CatalogueDetail = "summary" | "full";
export const catalogueDetailQuery = z.object({
  detail: z.enum(["summary", "full"]).default("summary").describe("目录详细度。summary（默认）返回路由、副作用与权限事实并明确标记省略的说明文本，用于降低每次发现成本；full 返回与契约版本完全一致的完整说明。两者都是只读发现，不发布、不执行。"),
}).strict();
export const navigationQuery = z.object({
  intent: z.string().trim().min(1).max(160).describe("希望完成的目标，最多160字符；只做目录匹配，不执行任何工具。"),
}).strict();
export type NavigationIntent = "discover_capabilities" | "find_scene" | "prepare_submission" | "query_run" | "read_media" | "quality_check" | "deliver_output" | "unknown";
export type NavigationMode = "admin" | "user";
export interface NavigationTool { name: string; effect: AiOperation["effect"]; access: "authenticated" | "admin"; reason: string; transport?: "mcp"; }
export interface NavigationRecommendation { intent: NavigationIntent; nextAction: string; tools: NavigationTool[]; }

/** MCP-only tools that are not HTTP operations: declared here so navigation never invents a name.
 * They are real tools on the MCP surface (see server/mcp/server.ts) and are marked transport=mcp so
 * an HTTP-only caller is not told to call something that has no HTTP route. */
const NAVIGATION_MCP_TOOLS: Record<string, { effect: AiOperation["effect"]; access: "authenticated" | "admin" }> = {
  get_run_image: { effect: "read", access: "admin" },
  get_own_run_image: { effect: "read", access: "authenticated" },
};

const NAVIGATION: Array<{ intent: Exclude<NavigationIntent, "unknown">; match: RegExp; nextAction: string; tools: Array<[string, string]> }> = [
  { intent: "discover_capabilities", match: /能力|capabilit|工具目录|可用工具|可以做什么/i, nextAction: "按需读取能力目录或工作台摘要，再查看相关能力的 usage。", tools: [["list_capabilities", "读取已安装能力、适用范围与兼容边界。"], ["get_workbench", "读取精简入口、权限与运行状态摘要。"]] },
  { intent: "find_scene", match: /场景|scene|流程|已发布服务/i, nextAction: "先读取当前身份可见的场景目录，再读取目标场景的发布版或草稿。", tools: [["list_scenes", "管理员读取场景草稿与发布目录。"], ["list_available_scenes", "普通用户仅读取已授权且已发布场景。"], ["get_scene", "管理员读取固定发布版及输入契约。"], ["get_available_scene", "普通用户读取已授权发布版及输入契约。"], ["get_scene_draft", "管理员读取指定场景草稿。"]] },
  { intent: "prepare_submission", match: /准备提交|预检|prepare|提交.*(场景|任务|运行)|运行.*场景/i, nextAction: "读取已发布场景与输入契约，先做只读预检；只有获得提交授权后才提交。", tools: [["get_scene", "管理员读取发布版输入契约。"], ["get_available_scene", "普通用户读取获授权的发布版。"], ["prepare_scene", "管理员只读预检输入与固定版本。"], ["prepare_own_scene", "普通用户只读预检本人授权场景。"], ["submit_scene", "会创建运行并可能产生费用；仅在明确授权后调用。"], ["submit_own_scene", "会创建本人运行并可能产生费用；仅在明确授权后调用。"]] },
  { intent: "query_run", match: /查询运行|运行状态|run status|任务进度|运行结果/i, nextAction: "用已知运行编号读取状态，再按需分页读取步骤、事件或输出。", tools: [["get_run", "管理员读取运行状态与摘要。"], ["get_own_run", "普通用户读取本人运行状态。"], ["get_run_outputs", "管理员分页读取最终输出。"], ["get_own_outputs", "普通用户分页读取本人最终输出。"], ["get_step_result", "管理员读取指定步骤结果。"], ["get_own_step_result", "普通用户读取本人步骤结果。"]] },
  { intent: "read_media", match: /读取媒体|查看图片|下载.*(图片|音频|媒体)|媒体文件/i, nextAction: "先读取导出清单和 revision，再按授权工具读取指定媒体。", tools: [["get_run_media_export", "管理员读取归档媒体清单。"], ["get_own_run_media_export", "普通用户读取本人归档媒体清单。"], ["get_run_image", "管理员读取一张归档图片；MCP返回image内容块。"], ["get_own_run_image", "普通用户读取本人归档图片；MCP返回image内容块。"], ["land_run_media", "管理员写入本地导出目录，属于write操作。"]] },
  { intent: "quality_check", match: /瓶颈|资源池|provider延迟|吞吐|质量审核|质检|质量检查|audit|critique|质量证据/i, nextAction: "读取管理员可见的只读质量或瓶颈证据；瓶颈报告以本地生命周期时间为准。", tools: [["get_bottleneck_report", "管理员读取有界 pool/provider 瓶颈统计。"], ["get_run_audit", "仅读取运行质量证据包。"], ["list_run_critiques", "读取已有评审结论。"], ["get_run_critique", "读取单条评审结论。"], ["submit_run_critique", "写入评审结论，属于write操作。"], ["get_own_run", "普通用户读取本人运行状态与摘要。"], ["get_own_outputs", "普通用户分页读取本人结果与警告。"], ["get_own_step_result", "普通用户读取本人步骤结果与业务警告。"]] },
  { intent: "deliver_output", match: /交付|导出.*(结果|媒体|文件)|保存.*(结果|媒体)|落盘/i, nextAction: "先核验归档清单与版本，再按交付方式读取或落盘；落盘会写文件。", tools: [["get_run_media_export", "仅读取管理员归档清单。"], ["get_own_run_media_export", "仅读取本人归档清单。"], ["get_run_image", "管理员经MCP读取单张图片。"], ["get_own_run_image", "普通用户经MCP读取本人图片。"], ["land_run_media", "管理员将媒体写入本地目录，属于write操作。"]] },
];

export function navigateIntent(intentText: string, operations: readonly AiOperation[], mode: NavigationMode = "admin", maxTools = 8): NavigationRecommendation {
  const normalized = intentText.normalize("NFKC").toLocaleLowerCase();
  // 最长命中优先：「准备提交运行」不应被更短的「运行」类关键词抢走；同长度按表内顺序。
  let route: typeof NAVIGATION[number] | undefined;
  let best = 0;
  for (const candidate of NAVIGATION) {
    const hit = normalized.match(candidate.match)?.[0];
    if (hit && hit.length > best) { route = candidate; best = hit.length; }
  }
  if (!route) return { intent: "unknown", nextAction: "意图未匹配。可描述为发现能力、找场景、准备提交、查询运行、读取媒体、质检或交付；完整目录用 get_workbench?detail=full。", tools: [] };
  // effect/access 只从真实操作定义读取，不在这里另写一份，避免把写操作误标成只读。
  const tools = route.tools.flatMap(([name, reason]): NavigationTool[] => {
    const operation = operations.find(item => item.name === name);
    if (operation) {
      const access = operation.access ?? "admin";
      return mode === "user" && access === "admin" ? [] : [{ name, effect: operation.effect, access, reason }];
    }
    const mcpTool = NAVIGATION_MCP_TOOLS[name];
    return mcpTool && !(mode === "user" && mcpTool.access === "admin") ? [{ name, ...mcpTool, reason, transport: "mcp" as const }] : [];
  }).slice(0, maxTools);
  return { intent: route.intent, nextAction: route.nextAction, tools };
}

export const CATALOGUE_SUMMARY_OMISSION = {
  descriptionsOmitted: true,
  omissionReason: "summary（默认）省略 features/operations 的说明文本以降低每次发现成本，只保留路由、副作用与权限事实；这不是字段缺失或空值。完整说明用 detail=full，或读 MCP tools/list、zane://openapi、list_capabilities。",
  fullDetail: "/api/v1/ai?detail=full",
} as const;

export interface CatalogueOperation {
  name: string; path: string; method: AiOperation["method"]; effect: AiOperation["effect"]; access: "authenticated" | "admin"; description?: string;
}
export interface CatalogueFeature { id: string; operations: readonly string[]; description?: string }

export function catalogueOperations(operations: readonly AiOperation[], detail: CatalogueDetail): CatalogueOperation[] {
  return operations.map(operation => ({
    name: operation.name, path: operation.path, method: operation.method,
    effect: operation.effect, access: operation.access ?? "admin",
    ...(detail === "full" ? { description: operation.description } : {}),
  }));
}
export function catalogueFeatures(features: typeof AI_FOUNDATION_FEATURES, detail: CatalogueDetail): CatalogueFeature[] {
  return features.map(feature => ({ id: feature.id, operations: feature.operations, ...(detail === "full" ? { description: feature.description } : {}) }));
}
