import { COMFY_STATIC_SWITCH_CONTRACT } from "../comfyuiStaticSwitches.js";
import { COMFY_UI_ROUTING_CONTRACT } from "../comfyuiReroutes.js";
import { ITERATION_CARRY_CONTRACT } from "../domain/iterationCarry.js";
import { ITERATION_RETRY_CONTRACT } from "../domain/iterationRetry.js";
import { taskConcurrencySettingsSchema } from "../domain/taskConcurrencyContracts.js";
import { telaInventorySchema, telaReadinessSchema, telaSettingsSchema, telaStepConfig } from "../domain/telaContracts.js";
import { qwenTtsReadinessSchema, qwenTtsSettingsSchema, qwenTtsStepConfigSchema, QWEN_TTS_CONTRACT } from "../domain/qwenTtsContracts.js";
import { videoPostprocReadinessSchema, videoPostprocPlanSchema, videoPostprocSettingsSchema, VIDEO_POSTPROC_CONTRACT } from "../domain/videoPostprocContracts.js";
import { isDeepStrictEqual } from "node:util";
import { bottleneckReportSchema } from "../domain/bottleneckContracts.js";
import { notificationWebhookSettingsSchema, notificationWebhookTestResultSchema, NOTIFICATION_WEBHOOK_CONTRACT } from "../domain/notificationWebhook.js";
import { localExportSettingsSchema, LOCAL_EXPORT_CONTRACT, LOCAL_FILE_ACCESS_CONTRACT } from "../domain/localExport.js";
import { directLlmCredentialViewSchema, directLlmModelQuerySchema, directLlmProviderListSchema, directLlmProviderSchema, DIRECT_LLM_CONTRACT } from "../domain/directLlm.js";
import { mcpServerListSchema, mcpServerSchema, mcpToolDiscoverySchema, mcpToolSchema, MCP_CONNECTION_CONTRACT } from "../domain/mcpConnections.js";
import { CREDIT_CONTRACT } from "../domain/creditContracts.js";
import { PACKAGE_CONTRACT } from "../domain/packageContracts.js";
import { LOCAL_MEDIA_CONTRACT } from "../domain/localMedia.js";
import { runMediaExportSchema, runMediaLandingSchema } from "../domain/runMediaExportContracts.js";
import { systemLogPageSchema, opsLogPageSchema } from "../domain/systemLogContracts.js";
import { dataZipConfigSchema } from "../domain/dataZipContracts.js";
import { upgradeStatusSchema, runtimeReleaseSchema } from "../domain/workbenchUpdateContracts.js";
import { systemFeedbackSchema, systemFeedbackEnvelope, systemFeedbackPage } from "../domain/systemFeedbackContracts.js";
import { RUN_QUALITY_CONTRACT, runAuditSchema, runCritiqueEnvelope, runCritiquePage, runCritiqueSchema, runCritiqueSummarySchema } from "../domain/runQualityContracts.js";
import { runQualityLayerSchema, runQualityProjectionSchema } from "../domain/runQualityProjection.js";
import { taskDraftSchema, taskDraftEnvelopeSchema, taskDraftPageSchema } from "./taskDraftSchemas.js";
import { sceneDiffPageSchema, sceneDiffValuePageSchema } from "./sceneDiffSchemas.js";
import { ASSET_MEDIA_EXECUTION_CONTRACT } from "../domain/assetMediaReference.js";
import { H3_PROMPT_SECTIONS_CONTRACT } from "../execution/longTextVideo.js";
import { LLM_OUTPUT_JSON_CONTRACT } from "../execution/llmOutput.js";
import { CORE_LLM_RETRY_CONTRACT } from "../execution/llmRetryContract.js";
import { THIRD_PARTY_JSON_REQUEST_CONTRACT } from "../execution/thirdPartyJsonRequest.js";
import { CODE_STEP_CONTRACT } from "../execution/codeSandbox.js";
import { AI_MCP_TRANSPORT_CONTRACT } from "./mcpRuntimeContract.js";
import { AI_GUIDE_SECTION_IDS } from "./guide.js";
import { ASSET_RESPONSE_SCHEMAS, ASSET_OUTPUT_TYPES } from "./assetContracts.js";
import { adminSetup, authLogin } from "./accessSchemas.js";
import { ACCESS_RESPONSE_SCHEMAS, ACCESS_OUTPUT_TYPES } from "./accessContracts.js";
import * as z from "zod/v4";
import { publicRequestAllowed } from "../security/publicEntry.js";
import { HTTP_SECURITY_CONTRACT } from "../security/contracts.js";
import { aiOperations, AI_CONTRACT_VERSION } from "./operations.js";
import { runId, values } from "./schemas.js";
import { imageLayoutSchema } from "../domain/imageLayoutContracts.js";
import { mediaReferenceGroupsSchema, mediaReferenceSelectionSchema } from "../domain/mediaReferenceContracts.js";
import { capabilityDefinitionSchema, capabilityUsageSchema } from "./capabilitySchemas.js";
import { sceneDocument, workflowDocument, optionPreset } from "./sceneSchemas.js";

type Schema = Record<string, unknown>;
const ref = (name: string) => ({ $ref: "#/components/schemas/" + name });
const object = { type: "object", additionalProperties: true };
const stepRecoveryProperties = {
  fallbackStepId: { type: "string", description: "明确失败后选择的后续步骤 ID，可按该 ID 读取状态和输出" },
  outcomeUnknown: { type: "boolean", description: "上游可能已执行，先核对原运行和上游结果再决定恢复" },
};
export const outputTypes: Record<string, string> = { navigate_workbench: "NavigationRecommendation", get_workbench: "WorkbenchEntry", list_runs: "RunPage", get_task_concurrency: "TaskConcurrencySettings", update_task_concurrency: "TaskConcurrencySettings", get_notification_webhook: "NotificationWebhookSettings", update_notification_webhook: "NotificationWebhookSettings", test_notification_webhook: "NotificationWebhookTestResult", get_local_export: "LocalExportSettings", update_local_export: "LocalExportSettings", get_direct_llm_provider: "DirectLlmProvider", create_direct_llm_provider: "DirectLlmProvider", update_direct_llm_provider: "DirectLlmProvider", delete_direct_llm_provider: "DirectLlmProviderDeletion", list_direct_llm_providers: "DirectLlmProviderList", query_direct_llm_models: "DirectLlmModelQuery", list_mcp_servers: "McpServerList", get_mcp_server: "McpServer", create_mcp_server: "McpServer", update_mcp_server: "McpServer", delete_mcp_server: "McpServerDeletion", discover_mcp_tools: "McpToolDiscovery", get_system_metrics: "SystemMetrics", get_bottleneck_report: "BottleneckReport", get_system_logs: "SystemLogPage", get_ops_log: "OpsLogPage", get_workspace: "WorkspaceEnvelope", initialize_workspace: "WorkspaceEnvelope", merge_workspace: "WorkspaceEnvelope", validate_scene_draft: "SceneDraftValidation", delete_scene: "SceneDeletion", delete_option_preset: "OptionPresetMutation", preview_rerun: "RerunPreview", list_clip_selections: "ClipSelectionList", create_clip_selection: "ClipSelectionEnvelope", get_clip_selection: "ClipSelectionEnvelope", get_clip_candidates: "ClipCandidates", update_clip_selection: "ClipSelectionEnvelope", compose_clip_selection: "ClipComposition", get_run_media_export: "RunMediaExport", get_own_run_media_export: "RunMediaExport", land_run_media: "RunMediaLanding", get_workbench_upgrade: "WorkbenchUpgradeStatus", get_runtime_release: "RuntimeRelease", submit_system_feedback: "SystemFeedbackEnvelope", get_own_system_feedback: "SystemFeedbackEnvelope", get_system_feedback: "SystemFeedbackEnvelope", handle_system_feedback: "SystemFeedbackEnvelope", list_own_system_feedback: "SystemFeedbackPage", list_system_feedback: "SystemFeedbackPage", get_run_audit: "RunAudit", submit_run_critique: "RunCritiqueEnvelope", list_run_critiques: "RunCritiquePage", get_run_critique: "RunCritiqueEnvelope", update_run_critique: "RunCritiqueEnvelope", ...ASSET_OUTPUT_TYPES, list_task_drafts: "TaskDraftPage", get_task_draft: "TaskDraftEnvelope", set_task_draft_favorite: "TaskDraftEnvelope", get_workspace_status: "WorkspaceStatus", list_scenes: "SceneCatalog", list_capabilities: "CapabilityCatalog", create_scene: "SceneDraft", get_scene_draft: "SceneDraft", get_scene_draft_diff: "SceneDiffPage", get_scene_draft_diff_value: "SceneDiffValuePage", update_scene_draft: "SceneDraft", restore_scene_draft: "SceneDraft", publish_scene: "ScenePublication", get_scene: "PublishedScene", prepare_scene: "PublishedScene", list_option_presets: "OptionPresetPage", save_option_preset: "OptionPresetMutation", get_run_outputs: "RunOutputPage", get_step_result: "StepResult", get_run: "RunRecord", wait_run: "RunObservation", submit_scene: "SubmittedRun", resume_run: "SubmittedRun", rerun: "SubmittedRun", review_run: "SubmittedRun", cancel_run: "RunRecord", get_run_events: "EventPage", create_own_run_subscription: "RunSubscriptionCreate", get_own_run_subscription: "RunSubscriptionDetail", list_own_run_subscriptions: "RunSubscriptionList", cancel_own_run_subscription: "RunSubscriptionCancel"};
Object.assign(outputTypes, { get_tela_settings: "TelaSettings", update_tela_settings: "TelaSettings", check_tela: "TelaReadiness", list_tela_models: "TelaModelInventory", get_qwen_tts_settings: "QwenTtsSettings", update_qwen_tts_settings: "QwenTtsSettings", check_qwen_tts: "QwenTtsReadiness", get_video_postproc_settings: "VideoPostprocSettings", update_video_postproc_settings: "VideoPostprocSettings", check_video_postproc_readiness: "VideoPostprocReadiness" });
const status = { type: "string", enum: ["queued", "running", "cancelling", "waiting", "completed", "failed", "cancelled", "stale"] };
const observation: Schema = { type: "object", required: ["runId", "status", "timedOut", "nextAction"], properties: { runId: { type: "string" }, sceneId: { type: "string" }, status, runTitle: { type: "string" }, workflowName: { type: "string" }, createdAt: { type: "string" }, finishedAt: { type: "string" }, submitter: ref("RunSubmitter"), timedOut: { type: "boolean", description: "等待窗口耗尽，不代表任务失败" }, nextAction: { type: "string", enum: ["wait", "review", "inspect_before_recovery", "read_outputs"] }, pendingReview: ref("PendingReview"), steps: { type: "array", items: object }, outputCount: { type: "integer" }, error: { type: "string" } }, additionalProperties: true };

const schemaOf = (source: z.ZodType, name: string): Schema => {
  const schema = z.toJSONSchema(source, { io: "input" }) as Schema;
  delete schema.$schema;
  return JSON.parse(JSON.stringify(schema).replace(/#\/\$defs\//g, "#/components/schemas/" + name + "/$defs/")) as Schema;
};
// zod 会把「任意 JSON 值」的递归定义按组件各生成一份 $defs 副本（约 34 份，每份近 300 字节）。
// 这些副本逐字段等价，只是把自引用指向各自的组件路径；收成一个 JsonValue 组件后语义不变，
// 但不再让同一段递归 schema 重复占据契约体积预算。
const JSON_VALUE_REF = "#/components/schemas/JsonValue";
const jsonValueSchema = (): Schema => ({
  description: "任意 JSON 值（递归）：string/number/boolean/null/数组/对象。",
  anyOf: [
    { type: "string" }, { type: "number" }, { type: "boolean" }, { type: "null" },
    { type: "array", items: { $ref: JSON_VALUE_REF } },
    { type: "object", propertyNames: { type: "string" }, additionalProperties: { $ref: JSON_VALUE_REF } },
  ],
});
const isRecursiveJsonValue = (node: Schema | undefined, selfRef: string): boolean => {
  if (!node || Object.keys(node).length !== 1) return false;
  const anyOf = node.anyOf as Schema[] | undefined;
  if (!Array.isArray(anyOf) || anyOf.length !== 6) return false;
  const [s, n, b, nul, arr, obj] = anyOf as Schema[];
  if (s.type !== "string" || n.type !== "number" || b.type !== "boolean" || nul.type !== "null") return false;
  if (arr.type !== "array" || (arr.items as Schema).$ref !== selfRef) return false;
  if (obj.type !== "object" || (obj.propertyNames as Schema).type !== "string" || (obj.additionalProperties as Schema).$ref !== selfRef) return false;
  return true;
};
// 只收完全等价的递归 JSON 值定义；带额外约束/说明的 $defs 原样保留，不做猜测式合并。
function hoistJsonValueSchemas(document: Schema): void {
  const components = document.components as { schemas: Record<string, Schema> };
  const replacements = new Map<string, string>();
  for (const [name, schema] of Object.entries(components.schemas)) {
    const defs = schema.$defs as Record<string, Schema> | undefined;
    if (!defs) continue;
    for (const [key, definition] of Object.entries(defs)) {
      const selfRef = "#/components/schemas/" + name + "/$defs/" + key;
      if (!isRecursiveJsonValue(definition, selfRef)) continue;
      replacements.set(selfRef, JSON_VALUE_REF);
      delete defs[key];
    }
    if (!Object.keys(defs).length) delete schema.$defs;
  }
  if (!replacements.size) return;
  const rewrite = (node: unknown): void => {
    if (Array.isArray(node)) { for (const item of node) rewrite(item); return; }
    if (!node || typeof node !== "object") return;
    const record = node as Record<string, unknown>;
    if (typeof record.$ref === "string") record.$ref = replacements.get(record.$ref) ?? record.$ref;
    for (const value of Object.values(record)) rewrite(value);
  };
  rewrite(document);
  components.schemas.JsonValue = jsonValueSchema();
}
export function createAiOpenApi(options: { userOnly?: boolean; mcpExcludedOperationNames?: ReadonlySet<string> } = {}) {
  const schemas: Record<string, Schema> = {
    WorkbenchUpgradeStatus: schemaOf(upgradeStatusSchema, "WorkbenchUpgradeStatus"), RuntimeRelease: schemaOf(runtimeReleaseSchema, "RuntimeRelease"),
    SystemFeedback: schemaOf(systemFeedbackSchema, "SystemFeedback"), SystemFeedbackEnvelope: schemaOf(systemFeedbackEnvelope, "SystemFeedbackEnvelope"), SystemFeedbackPage: schemaOf(systemFeedbackPage, "SystemFeedbackPage"),
    RunAudit: schemaOf(runAuditSchema, "RunAudit"), RunCritique: schemaOf(runCritiqueSchema, "RunCritique"), RunCritiqueSummary: schemaOf(runCritiqueSummarySchema, "RunCritiqueSummary"),
    RunCritiqueEnvelope: schemaOf(runCritiqueEnvelope, "RunCritiqueEnvelope"), RunCritiquePage: schemaOf(runCritiquePage, "RunCritiquePage"),
    RunQualityLayer: schemaOf(runQualityLayerSchema, "RunQualityLayer"), RunQuality: schemaOf(runQualityProjectionSchema, "RunQuality"),
    TaskDraft: schemaOf(taskDraftSchema, "TaskDraft"), TaskDraftEnvelope: schemaOf(taskDraftEnvelopeSchema, "TaskDraftEnvelope"), TaskDraftPage: schemaOf(taskDraftPageSchema, "TaskDraftPage"),
    ...ACCESS_RESPONSE_SCHEMAS,
    ...ASSET_RESPONSE_SCHEMAS,
    RunStatus: status,
    RunSubmitter: { type: "object", required: ["userId", "username", "displayName"], properties: { userId: { type: "string", description: "由已验证服务端身份绑定的稳定用户ID；不是请求参数" }, username: { type: "string", description: "提交时的登录名快照" }, displayName: { type: "string", description: "提交时的显示名快照" } }, additionalProperties: false },
    RunSummary: { type: "object", required: ["runId", "sceneId", "workflowName", "status", "startedAt", "createdAt", "stepCount", "outputCount", "artifacts"], properties: { ownerUserId: { type: "string", description: "服务端验证身份的稳定归属ID；缺省表示历史未归属" }, submitter: ref("RunSubmitter"), runId: { type: "string" }, sceneId: { type: "string" }, workflowName: { type: "string" }, runTitle: { type: "string" }, status: ref("RunStatus"), startedAt: { type: "string" }, createdAt: { type: "string" }, finishedAt: { type: "string" }, durationMs: { type: "integer" }, stepCount: { type: "integer" }, outputCount: { type: "integer" }, error: { type: "string" }, artifacts: { type: "object", required: ["directory", "inputs", "workflow", "runtime", "output"], properties: { directory: { type: "string" }, inputs: { type: "string" }, workflow: { type: "string" }, runtime: { type: "string" }, output: { type: "string" } }, additionalProperties: false } }, additionalProperties: true },
    RunPage: { type: "object", required: ["projectDirectory", "runs"], properties: { projectDirectory: { type: "string" }, runs: { type: "array", items: ref("RunSummary") }, nextCursor: { type: "string" } }, additionalProperties: false },
    // 运行订阅：字段与 accessRoutes 的真实返回逐项一致（subscription.id 是客户端预生成的稳定编号）。
    RunSubscription: { type: "object", required: ["id", "ownerUserId", "projectDirectory", "runKind", "runId", "statuses", "context", "revision", "status", "createdAt"], properties: {
      id: { type: "string", description: "订阅编号；创建时由客户端生成并保存，响应丢失后按同一编号读取对账" },
      ownerUserId: { type: "string", description: "服务端按认证身份绑定的归属ID；不是请求参数" },
      projectDirectory: { type: "string", description: "创建时所属项目目录；订阅只匹配该项目的运行转移" },
      runKind: { type: "string", enum: ["scene_run", "package_run"] },
      runId: { type: "string" }, statuses: { type: "array", items: { type: "string", enum: ["waiting", "completed", "completed_with_errors", "failed", "cancelled", "stale"] } },
      context: { type: "object", additionalProperties: true, description: "创建时随通知转交的业务上下文；不含路由凭证" },
      revision: { type: "integer", description: "取消必须带当前revision；变化后先重读" },
      status: { type: "string", enum: ["active", "cancelled"] },
      createdAt: { type: "string" }, cancelledAt: { type: "string", description: "取消时间；未取消时省略" },
    }, additionalProperties: false },
    RunSubscriptionDeliveryEvent: { type: "object", required: ["outboxId", "eventStatus", "status", "attempts", "createdAt", "nextAt"], properties: {
      outboxId: { type: "string", description: "通知派发编号；用于与外部接收方回执对账" }, eventStatus: { type: "string" },
      status: { type: "string", enum: ["pending", "claimed", "accepted", "failed", "cancelled"] },
      attempts: { type: "integer", description: "该事件的累计派发尝试次数" },
      createdAt: { type: "string" }, nextAt: { type: "string", description: "该事件的下次可派发时间；已接受/失败/取消时不再重试" },
      acceptedAt: { type: "string", description: "已投递时间；未接受时省略" },
      lastError: { type: "string", description: "最后错误码摘要（截断到160字符）；不含URL、secret、请求体或堆栈" },
    }, additionalProperties: false },
    RunSubscriptionDelivery: { type: "object", required: ["total", "pending", "claimed", "accepted", "failed", "cancelled", "attempts", "events", "hasMore"], properties: {
      total: { type: "integer" }, pending: { type: "integer" }, claimed: { type: "integer" }, accepted: { type: "integer" }, failed: { type: "integer" }, cancelled: { type: "integer" },
      attempts: { type: "integer", description: "该订阅全部事件的累计尝试次数" },
      lastAcceptedAt: { type: "string", description: "最近一次成功投递时间；从未成功时省略" },
      nextRetryAt: { type: "string", description: "最早的待重试时间；没有待派发事件时省略" },
      lastError: { type: "string", description: "最近一条错误码摘要；从未失败时省略" },
      events: { type: "array", maxItems: 20, items: ref("RunSubscriptionDeliveryEvent"), description: "最近的派发事件明细，最多20条" },
      hasMore: { type: "boolean", description: "true表示事件明细被截断；用total读取完整数量" },
    }, additionalProperties: false },
    RunSubscriptionCreate: { type: "object", required: ["subscription", "created", "nextAction"], properties: {
      subscription: ref("RunSubscription"), created: { type: "boolean", description: "true为本次新建；false为同编号的既有订阅回执（不新建、不重复派发）" },
      nextAction: { type: "string", description: "下一步建议：用get_own_run_subscription读取状态与投递摘要" },
    }, additionalProperties: false },
    RunSubscriptionDetail: { type: "object", required: ["subscription", "delivery", "nextAction"], properties: {
      subscription: ref("RunSubscription"), delivery: { ...ref("RunSubscriptionDelivery"), description: "该订阅的outbox派发状态摘要：已投递时间、尝试次数、下次重试时间与最后错误码" },
      nextAction: { type: "string" },
    }, additionalProperties: false },
    RunSubscriptionCancel: { type: "object", required: ["subscription", "nextAction"], properties: {
      subscription: ref("RunSubscription"), nextAction: { type: "string" },
    }, additionalProperties: false },
    RunSubscriptionList: { type: "object", required: ["runId", "subscriptions"], properties: {
      runId: { type: "string", description: "被查询的运行ID" },
      subscriptions: { type: "array", description: "本人名下该运行的全部订阅（含已取消），最新创建在前；未订阅过为空数组", items: {
        type: "object", required: ["id", "runKind", "runId", "statuses", "status", "revision", "createdAt", "delivery"], properties: {
          id: { type: "string" }, runKind: { type: "string", enum: ["scene_run", "package_run"] }, runId: { type: "string" },
          statuses: { type: "array", items: { type: "string", enum: ["waiting", "completed", "completed_with_errors", "failed", "cancelled", "stale"] } },
          status: { type: "string", enum: ["active", "cancelled"] }, revision: { type: "integer" },
          createdAt: { type: "string" }, cancelledAt: { type: "string" }, context: { type: "object", additionalProperties: true },
          delivery: { ...ref("RunSubscriptionDelivery"), description: "该订阅的outbox派发状态摘要：已投递时间、尝试次数、下次重试时间与最后错误码" },
        }, additionalProperties: false } },
    }, additionalProperties: false },
    ImageLayout: schemaOf(imageLayoutSchema, "ImageLayout"),
    TaskConcurrencySettings: schemaOf(taskConcurrencySettingsSchema, "TaskConcurrencySettings"),
    TelaSettings: schemaOf(telaSettingsSchema, "TelaSettings"),
    TelaReadiness: schemaOf(telaReadinessSchema, "TelaReadiness"),
    TelaModelInventory: schemaOf(telaInventorySchema, "TelaModelInventory"),
    TelaStepConfig: schemaOf(telaStepConfig, "TelaStepConfig"),
    QwenTtsSettings: schemaOf(qwenTtsSettingsSchema, "QwenTtsSettings"),
    QwenTtsReadiness: schemaOf(qwenTtsReadinessSchema, "QwenTtsReadiness"),
    QwenTtsStepConfig: schemaOf(qwenTtsStepConfigSchema, "QwenTtsStepConfig"),
    VideoPostprocSettings: schemaOf(videoPostprocSettingsSchema, "VideoPostprocSettings"),
    VideoPostprocReadiness: schemaOf(videoPostprocReadinessSchema, "VideoPostprocReadiness"),
    VideoPostprocPlan: schemaOf(videoPostprocPlanSchema, "VideoPostprocPlan"),
    NotificationWebhookSettings: schemaOf(notificationWebhookSettingsSchema, "NotificationWebhookSettings"),
    NotificationWebhookTestResult: schemaOf(notificationWebhookTestResultSchema, "NotificationWebhookTestResult"),
    LocalExportSettings: schemaOf(localExportSettingsSchema, "LocalExportSettings"),
    DirectLlmProvider: schemaOf(directLlmProviderSchema, "DirectLlmProvider"),
    DirectLlmCredentialView: schemaOf(directLlmCredentialViewSchema, "DirectLlmCredentialView"),
    DirectLlmProviderList: schemaOf(directLlmProviderListSchema, "DirectLlmProviderList"),
    DirectLlmModelQuery: schemaOf(directLlmModelQuerySchema, "DirectLlmModelQuery"),
    McpTool: schemaOf(mcpToolSchema, "McpTool"),
    McpServer: schemaOf(mcpServerSchema, "McpServer"),
    McpServerList: schemaOf(mcpServerListSchema, "McpServerList"),
    McpToolDiscovery: schemaOf(mcpToolDiscoverySchema, "McpToolDiscovery"),
    McpServerDeletion: { type: "object", required: ["serverId", "deleted", "nextAction"], properties: { serverId: { type: "string", description: "被删除的 MCP 服务稳定 ID" }, deleted: { type: "boolean" }, nextAction: { const: "list_mcp_servers", description: "删除只移除配置与工具缓存；不删除历史运行、媒体、已发布快照或任何上游数据" } }, additionalProperties: false },
    DirectLlmProviderDeletion: { type: "object", required: ["providerId", "deleted", "nextAction"], properties: { providerId: { type: "string", description: "被删除的提供商稳定 ID" }, deleted: { type: "boolean" }, nextAction: { const: "list_direct_llm_providers", description: "删除只移除配置记录；不删除历史运行、媒体、素材或已发布快照，引用它的新执行会明确失败" } }, additionalProperties: false },
    RunMediaExport: schemaOf(runMediaExportSchema, "RunMediaExport"),
    RunMediaLanding: schemaOf(runMediaLandingSchema, "RunMediaLanding"),
    SystemLogPage: schemaOf(systemLogPageSchema, "SystemLogPage"),
    OpsLogPage: schemaOf(opsLogPageSchema, "OpsLogPage"),
    DataZipConfig: schemaOf(dataZipConfigSchema, "DataZipConfig"),
    MediaReferenceGroups: schemaOf(mediaReferenceGroupsSchema, "MediaReferenceGroups"),
    MediaReferenceSelection: schemaOf(mediaReferenceSelectionSchema, "MediaReferenceSelection"),
    CapabilityUsage: schemaOf(capabilityUsageSchema, "CapabilityUsage"),
    CapabilityDefinition: schemaOf(capabilityDefinitionSchema, "CapabilityDefinition"),
    CapabilityCatalog: { type: "object", required: ["schemaVersion", "revision", "selectionPolicy", "capabilities", "hasMore"], properties: {
      schemaVersion: { type: "integer", const: 1 }, revision: { type: "string", pattern: "^[a-f0-9]{64}$", description: "完整能力目录快照revision；跨页保持一致" },
      selectionPolicy: { type: "object", required: ["sceneDifferences", "sceneSpecificLogic"], properties: { sceneDifferences: { const: "configuration-first" }, sceneSpecificLogic: { const: "core.code" } }, additionalProperties: false },
      capabilities: { type: "array", items: ref("CapabilityDefinition"), description: "完整声明，不截断字段；按安装注册顺序返回，不分基础/专用等级" }, hasMore: { type: "boolean" }, nextCursor: { type: "string", description: "hasMore:true时提供；绑定revision" },
    }, additionalProperties: false },
    WorkspaceStatus: { type: "object", required: ["authority", "initialized", "workspaceRevision", "catalogView", "executionView"], properties: { authority: { const: "sqlite" }, initialized: { type: "boolean" }, workspaceRevision: { type: ["integer", "null"], description: "数字工作区revision，与网页及get_workspace相同；变化后重读，不代表场景内容revision" }, catalogView: { const: "draft" }, executionView: { const: "published" } }, additionalProperties: false },
    BottleneckReport: schemaOf(bottleneckReportSchema, "BottleneckReport"),
    SystemMetrics: { type: "object", required: ["time", "process", "runs", "nextAction"], properties: { time: { type: "string" }, process: { type: "object", required: ["node", "platform", "uptimeSec", "rssMb", "heapUsedMb"], properties: { node: { type: "string" }, platform: { type: "string" }, uptimeSec: { type: "integer" }, rssMb: { type: "integer" }, heapUsedMb: { type: "integer" } }, additionalProperties: false }, runs: { type: "object", required: ["maxActiveGpuSteps", "maxActiveGeneralSteps", "maxActiveRuns", "generalMaxActiveRuns", "activeRuns", "queuedRuns", "preparingRuns", "gpuActiveSteps", "gpuQueuedSteps", "generalActiveSteps", "generalQueuedSteps", "active", "queued", "preparing", "comfyuiActive", "comfyuiQueued", "generalActive", "generalQueued", "accepting", "ready", "subscribers", "unfinished"], properties: { maxActiveGpuSteps: { type: "integer", description: "GPU 步骤池同时执行上限（ComfyUI、Tela、Qwen3-TTS、视频后处理）" }, maxActiveGeneralSteps: { type: "integer", description: "通用步骤池同时执行上限（提示词、远程 LLM、HTTP、代码等）" }, maxActiveRuns: { type: "integer", description: "已弃用别名，等同 maxActiveGpuSteps（步骤数，不是运行数）" }, generalMaxActiveRuns: { type: "integer", description: "已弃用别名，等同 maxActiveGeneralSteps（步骤数，不是运行数）" }, activeRuns: { type: "integer", description: "运行生命周期：执行中运行数" }, queuedRuns: { type: "integer", description: "运行生命周期：排队运行数" }, preparingRuns: { type: "integer", description: "运行生命周期：准备中运行数" }, gpuActiveSteps: { type: "integer", description: "GPU 步骤池执行中步骤数" }, gpuQueuedSteps: { type: "integer", description: "GPU 步骤池排队步骤数" }, generalActiveSteps: { type: "integer", description: "通用步骤池执行中步骤数" }, generalQueuedSteps: { type: "integer", description: "通用步骤池排队步骤数" }, active: { type: "integer", description: "已弃用别名，等同 activeRuns" }, queued: { type: "integer", description: "已弃用别名，等同 queuedRuns" }, preparing: { type: "integer", description: "已弃用别名，等同 preparingRuns" }, comfyuiActive: { type: "integer", description: "已弃用别名，等同 gpuActiveSteps" }, comfyuiQueued: { type: "integer", description: "已弃用别名，等同 gpuQueuedSteps" }, generalActive: { type: "integer", description: "已弃用别名，等同 generalActiveSteps" }, generalQueued: { type: "integer", description: "已弃用别名，等同 generalQueuedSteps" }, accepting: { type: "boolean" }, ready: { type: "boolean" }, subscribers: { type: "integer" }, unfinished: { type: "object", additionalProperties: { type: "integer" } } }, additionalProperties: false }, database: { type: "object", required: ["quickCheck"], properties: { quickCheck: { type: "array", items: { type: "string" } } }, additionalProperties: false }, nextAction: { const: "read_only" } }, additionalProperties: false },
    WorkbenchEntry: { type: "object", required: ["name", "contractVersion", "security", "worker", "projectConfigured", "endpoints", "features", "runtimeContext", "submissionPolicy", "operations"], properties: { identity: { type: "object", additionalProperties: true, description: "已认证时返回本人身份摘要" }, mode: { type: "string", enum: ["admin", "user"] }, name: { const: "zane-workbench" }, contractVersion: { type: "string" }, security: { type: "object", additionalProperties: true }, worker: { type: "object", additionalProperties: true, description: "管理员含完整队列指标；普通用户仅就绪/接受状态" }, projectConfigured: { type: "boolean" }, projectDirectory: { type: "string", description: "仅管理员返回本机项目目录" }, endpoints: { type: "object", required: ["openapi", "guide", "scenes", "capabilities", "assets"], properties: { openapi: { type: "string" }, guide: { type: "string" }, scenes: { type: "string" }, capabilities: { type: "string" }, assets: { type: "string" } }, additionalProperties: false }, features: { type: "array", items: { type: "object", additionalProperties: true } }, runtimeContext: { type: "object", additionalProperties: true }, submissionPolicy: { type: "object", additionalProperties: true }, operations: { type: "array", items: { type: "object", required: ["name", "path", "method", "description", "effect", "access"], additionalProperties: true } } }, additionalProperties: false },
    // 工作区整体快照：字段随场景模型演进，这里只固定外层信封与权威标记。
    WorkspaceEnvelope: { type: "object", properties: { workspace: { type: ["object", "null"], additionalProperties: true, description: "权威工作区快照（含 revision）；未初始化时为 null" }, created: { type: "boolean" }, result: { type: "object", additionalProperties: true } }, additionalProperties: true },
    SceneDraftValidation: { type: "object", additionalProperties: true, description: "草稿校验结果：valid 与逐项错误列表" },
    SceneDeletion: { type: "object", required: ["sceneId", "deleted", "deletedVersionIds", "preservedRuns", "preservedAssets", "workspaceRevision", "nextAction"], properties: { sceneId: { type: "string", format: "uuid" }, deleted: { const: true }, deletedVersionIds: { type: "array", items: { type: "string", format: "uuid" }, description: "从工作区场景目录移除的发布版本ID；归档运行和媒体仍然保留" }, preservedRuns: { const: true }, preservedAssets: { const: true }, workspaceRevision: { type: "integer", minimum: 0 }, nextAction: { const: "list_scenes" } }, additionalProperties: false, description: "删除场景草稿与工作区发布版本元数据后的回执；不删除历史运行、媒体或素材" },
    RerunPreview: { type: "object", additionalProperties: true, description: "局部重做预览：复用/替换/重跑的步骤与逐项编号" },
    ClipSelectionList: { type: "object", required: ["selections"], properties: { selections: { type: "array", items: { type: "object", additionalProperties: true } }, nextAction: { type: "string" } }, additionalProperties: true },
    ClipSelectionEnvelope: { type: "object", required: ["selection"], properties: { selection: { type: "object", additionalProperties: true }, nextAction: { type: "string" } }, additionalProperties: true },
    ClipCandidates: { type: "object", required: ["candidates"], properties: { candidates: { type: "array", items: { type: "object", additionalProperties: true } }, nextAction: { type: "string" } }, additionalProperties: true },
    ClipComposition: { type: "object", additionalProperties: true, description: "按选片清单创建的本地整理运行回执" },
    SceneCatalogItem: { type: "object", required: ["sceneId", "title", "summary", "draftRevision", "draftMatchesPublished", "publishedTitle", "publishedSummary", "publishedVersionId", "publishedVersion", "publishedAt", "versions"], properties: {
      sceneId: { type: "string" }, title: { type: "string", description: "目录/流程草稿名称，与网页目录一致，不是发布快照名称" }, summary: { type: "string" }, draftRevision: { type: "string", pattern: "^[a-f0-9]{64}$" }, draftMatchesPublished: { type: "boolean", description: "使用与get_scene_draft相同的内容比较，包括发布时能力版本固定" }, publishedTitle: { type: ["string", "null"], description: "当前发布快照名称，与创作页/get_scene一致" }, publishedSummary: { type: ["string", "null"] }, publishedVersionId: { type: ["string", "null"] }, publishedVersion: { type: ["string", "null"] }, publishedAt: { type: ["string", "null"] }, versions: { type: "array", maxItems: 10, items: { type: "object", required: ["versionId", "version", "publishedAt"], properties: { versionId: { type: "string" }, version: { type: "string" }, publishedAt: { type: "string" } }, additionalProperties: false } },
    }, additionalProperties: false },
    SceneCatalog: { type: "object", required: ["workspaceRevision", "initialized", "catalogView", "executionView", "total", "scenes", "hasMore"], properties: { workspaceRevision: { type: ["integer", "null"] }, initialized: { type: "boolean" }, catalogView: { const: "draft" }, executionView: { const: "published" }, total: { type: "integer" }, scenes: { type: "array", items: ref("SceneCatalogItem") }, hasMore: { type: "boolean" }, nextCursor: { type: "string", description: "绑定当前工作区revision与目录顺序；场景编辑/删除/排序后返回409 SCENE_PAGE_CHANGED，重读第一页" } }, additionalProperties: false },
    SceneDiffPage: schemaOf(sceneDiffPageSchema, "SceneDiffPage"),
    SceneDiffValuePage: schemaOf(sceneDiffValuePageSchema, "SceneDiffValuePage"),
    SceneDocument: schemaOf(sceneDocument, "SceneDocument"),
    WorkflowDocument: schemaOf(workflowDocument, "WorkflowDocument"),
    // Input-only derived-field prohibitions must not invalidate the read projection.
    OptionPreset: schemaOf(optionPreset.omit({ revision: true, usedBySceneIds: true }), "OptionPreset"),
    OptionPresetMutation: { type: "object", required: ["created", "preset", "workspaceRevision"], properties: { created: { type: "boolean" }, preset: { allOf: [ref("OptionPreset"), { type: "object", required: ["revision"], properties: { revision: { type: "string", pattern: "^[a-f0-9]{64}$" } } }] }, workspaceRevision: { type: "integer" } }, additionalProperties: true },
    SceneDraft: { type: "object", required: ["view", "sceneId", "revision", "scene", "workflow", "optionPresets", "publishedVersionId"], properties: { view: { const: "draft" }, sceneId: { type: "string" }, revision: { type: "string", pattern: "^[a-f0-9]{64}$" }, workspaceRevision: { type: ["integer", "null"] }, contentHash: { type: "string" }, scene: ref("SceneDocument"), workflow: { anyOf: [ref("WorkflowDocument"), { type: "null" }], description: "完整草稿流程；图生图场景用 core.llm 的 providerId/model 与 promptTemplate/text 输出绑定，保留原图顺序和采样配置；草稿不等于已发布快照" }, optionPresets: { type: "array", items: ref("OptionPreset") }, publishedVersionId: { type: ["string", "null"] }, versions: { type: "array", items: object }, missingPresetIds: { type: "array", items: { type: "string" } }, draftMatchesPublished: { type: "boolean" } }, additionalProperties: true },
    ScenePublication: { type: "object", required: ["sceneId", "versionId", "version", "created", "isCurrentPublished", "revision"], properties: { view: { const: "published" }, sceneId: { type: "string" }, versionId: { type: "string" }, version: { type: "string", pattern: "^[a-f0-9]{8}$" }, publishedAt: { type: "string" }, revision: { type: "string" }, created: { type: "boolean" }, isCurrentPublished: { type: "boolean" } }, additionalProperties: true },
    MediaExecutionAccess: { type: "object", const: ASSET_MEDIA_EXECUTION_CONTRACT, description: "固定素材版本的服务端内部执行读取与凭证边界；不授予客户端读取或签名权限" },
    SceneInputRequirement: { type: "object", required: ["key", "type", "required", "hidden", "needsValue"], properties: { key: { type: "string" }, type: { type: "string" }, required: { type: "boolean" }, minimum: { type: "number", description: "数字输入（或数字行字段）的包含下限；省略表示不限制" }, maximum: { type: "number", description: "数字输入（或数字行字段）的包含上限；省略表示不限制" }, hidden: { type: "boolean", description: "网页表单展示设置，不是访问控制；值仍参与输入契约和执行。隐藏必填字段必须有有效默认值" }, needsValue: { type: "boolean" }, mediaRole: { type: "string", enum: ["reference", "character", "scene", "prop", "voice_reference"], description: "仅兼容旧发布快照的素材用途标记，新场景不再配置；分类含义写在输入名称里，它不改变媒体类型、权限、固定版本或执行行为" }, options: { type: "array", items: { type: "string" } }, inputMode: { type: "string", enum: ["object_array"], description: "用户以可增删的行表单填写对象数组，不提交JSON文本" }, itemFields: { type: "array", items: { type: "object", required: ["key", "label", "type", "required"], properties: { key: { type: "string" }, label: { type: "string" }, type: { type: "string", enum: ["text", "number", "boolean", "select"] }, required: { type: "boolean" }, minimum: { type: "number" }, maximum: { type: "number" }, options: { type: "array", items: { type: "string" } } }, additionalProperties: true } }, defaultValue: {}, mediaReference: { type: "object", required: ["assetId", "assetVersion"], properties: { assetId: { type: "string" }, assetVersion: { type: "string", description: "正整数固定版本的说明，不是可执行示例" } }, additionalProperties: false }, mediaExecution: ref("MediaExecutionAccess") }, additionalProperties: false },
    PublishedScene: { type: "object", required: ["view", "sceneId", "versionId", "workflow", "inputSchema", "inputDefaults", "inputRequirements", "missingRequiredInputs", "inputExamples"], properties: { sceneId: { type: "string" }, versionId: { type: "string" }, version: { type: "string" }, scene: { ...ref("SceneDocument"), description: "指定发布快照的场景，scene.title用于创作与该版本的展示，不取最新草稿或workflow.name" }, workflow: { ...ref("WorkflowDocument"), description: "指定发布快照的流程；name是独立配置名，不是场景标题，不因展示修复改写" }, inputSchema: { ...object, description: "按固定发布快照描述已声明字段、字段级约束与默认值；字段x-hidden:true表示从网页输入表单隐藏，但值仍参与契约和执行且HTTP/MCP仍可显式提交，这不是访问控制；additionalProperties为true，未声明的额外键可透传并保存到运行输入，但不作为workflow.inputs字段校验，也不改变工作流绑定。旧快照的媒体属性可能含x-media-role（人物/场景/道具/参考音色），与inputRequirements.mediaRole同取快照，仅用于兼容历史；新场景不配置该字段，不读取草稿。公开prompt是想法而非AIXG最终提示词" }, inputDefaults: { ...object, description: "固定发布快照中的显式默认值；新版图生图ratio默认1:1 (Square)、mp默认1（MP），不是新增用户字段" }, inputRequirements: { type: "array", items: ref("SceneInputRequirement") }, missingRequiredInputs: { type: "array", items: { type: "string" } }, inputExamples: { type: "array", items: { type: "object", required: ["inputValues", "requiresUserInput", "missingRequiredInputs", "syntacticallyComplete"], properties: { inputValues: object, requiresUserInput: { type: "array", items: { type: "string" } }, missingRequiredInputs: { type: "array", items: { type: "string" } }, syntacticallyComplete: { type: "boolean" } }, additionalProperties: true } }, boundaries: object }, additionalProperties: true },
    OptionPresetPage: { type: "object", required: ["presets", "hasMore"], properties: { presets: { type: "array", items: { allOf: [ref("OptionPreset"), { type: "object", required: ["revision", "usedBySceneIds"], properties: { revision: { type: "string" }, usedBySceneIds: { type: "array", items: { type: "string" } } } }] } }, hasMore: { type: "boolean" }, nextCursor: { type: "string" } }, additionalProperties: true },
    OutputProjection: { type: "object", required: ["key", "type", "source", "valuePage"], properties: { key: { type: "string" }, type: { type: "string" }, label: { type: "string" }, source: object, value: {}, valueOmitted: { type: "boolean" }, omissionReason: { type: "string" }, valueBytes: { type: "integer" }, valuePage: { type: "object", required: ["kind", "total", "offset", "count", "pageSize", "complete", "hasMore"], properties: { kind: { enum: ["array", "scalar", "string"] }, total: { type: "integer" }, offset: { type: "integer" }, count: { type: "integer" }, pageSize: { type: "integer" }, complete: { type: "boolean" }, hasMore: { type: "boolean" }, nextValueOffset: { type: "integer" } } }, mediaReferences: { type: "array", items: { type: "object", required: ["source", "url"], properties: { source: object, url: { type: "string" } } } } }, additionalProperties: true },
    AgentResponseProjection: { type: "object", required: ["valuePage", "valueBytes"], properties: { value: { type: "string", description: "完整外部模型原始返回，按textOffset/textLimit分段时为当前片段；保留首尾空白" }, valueOmitted: { type: "boolean" }, omissionReason: { type: "string" }, valueBytes: { type: "integer" }, nextAction: { type: "string" }, valuePage: { type: "object", required: ["kind", "total", "offset", "count", "pageSize", "complete", "hasMore"], properties: { kind: { enum: ["scalar", "string"] }, total: { type: "integer" }, offset: { type: "integer" }, count: { type: "integer" }, pageSize: { type: "integer" }, complete: { type: "boolean" }, hasMore: { type: "boolean" }, nextValueOffset: { type: "integer" } } } }, additionalProperties: false },
    RunOutputPage: { type: "object", required: ["runId", "status", "revision", "outputs", "total", "hasMore"], properties: { runId: { type: "string" }, status, revision: { type: "string" }, outputs: { type: "array", items: ref("OutputProjection") }, total: { type: "integer" }, hasMore: { type: "boolean" }, nextCursor: { type: "string" } }, additionalProperties: true },
    StepResult: { type: "object", required: ["runId", "stepId", "status", "revision", "items", "hasMore"], properties: { runId: { type: "string" }, stepId: { type: "string" }, status: { enum: ["running", "completed", "skipped", "failed", "cancelled"] }, startedAt: { type: "string", description: "步骤实际开始时间；运行中可用于计算实时用时" }, durationMs: { type: "integer", description: "步骤实际执行用时；for_each是墙钟时间，不含审核等待；历史记录可能缺失" }, revision: { type: "string" }, warnings: { type: "array", items: { type: "string" }, description: "非阻断业务提示；不会改变运行状态，不自动重试模型" }, agentResponse: { ...ref("AgentResponseProjection"), description: "解析或输出校验失败时保存的外部模型完整原始返回" }, outputs: { type: "array", items: ref("OutputProjection") }, items: { type: "array", items: { type: "object", required: ["index", "status", "outputs"], properties: { index: { type: "integer" }, status: { type: "string" }, startedAt: { type: "string", description: "逐项实际开始时间；运行中可用于计算实时用时" }, durationMs: { type: "integer", description: "该逐项执行的实际用时" }, warnings: { type: "array", items: { type: "string" }, description: "非阻断业务提示；不会改变运行状态，不自动重试模型" }, agentResponse: { ...ref("AgentResponseProjection"), description: "该for_each项解析或输出校验失败时保存的外部模型完整原始返回" }, outputs: { type: "array", items: ref("OutputProjection") } }, additionalProperties: true } }, hasMore: { type: "boolean" }, nextCursor: { type: "string" } }, additionalProperties: true },
    ApiError: { type: "object", required: ["error", "code"], properties: { error: { type: "string" }, code: { type: "string" }, requestId: { type: "string" }, details: object } },
    SubmittedRun: { type: "object", required: ["runId", "status"], properties: { runId: { type: "string" }, status, createdAt: { type: "string" }, sceneId: { type: "string" }, versionId: { type: "string" }, version: { type: "string" } }, additionalProperties: true },
    PendingReview: { type: "object", required: ["id", "stepId", "name", "createdAt"], properties: { id: { type: "string" }, stepId: { type: "string" }, name: { type: "string" }, createdAt: { type: "string" }, scope: { type: "string", enum: ["step", "batch_items"], description: "batch_items 表示 for_each 步骤在第 N 项后的循环内确认：步骤仍为 running，剩余项等待批准；省略为步骤边界确认" }, afterItems: { type: "integer", description: "batch_items 确认点已产出的项数" }, instruction: { type: "string" } } },
    RunRecord: {
      type: "object", required: ["runId", "status", "workflow", "inputValues", "steps", "outputs"],
      properties: {
        ownerUserId: { type: "string", description: "服务端验证身份的稳定归属ID；未归属历史省略" }, submitter: ref("RunSubmitter"), runId: { type: "string" }, sceneId: { type: "string" }, status,
        workflow: object, inputValues: object, pendingReview: ref("PendingReview"),
        steps: { type: "array", items: { type: "object", properties: {
          ...stepRecoveryProperties,
          startedAt: { type: "string", description: "步骤实际开始时间；运行中可用于计算实时用时" }, finishedAt: { type: "string" }, durationMs: { type: "integer", description: "步骤实际执行用时；for_each是墙钟时间，不含审核等待" },
          agentPrompt: { type: "string", description: "该步骤实际发送给大模型的完整文本，包含模板展开、解析后的步骤输入、反馈和输出要求；仅执行时保存，历史快照不补写" },
          agentResponse: { type: "string", description: "解析或输出校验失败时保存的外部模型完整原始返回，保留首尾空白；未失败不写入，旧历史不补写" },
          warnings: { type: "array", items: { type: "string" }, description: "非阻断业务提示；不会改变运行状态，不自动重试模型" },
          items: { type: "array", items: { type: "object", properties: {
            startedAt: { type: "string", description: "逐项实际开始时间；运行中可用于计算实时用时" }, finishedAt: { type: "string" }, durationMs: { type: "integer", description: "该逐项执行的实际用时" },
            agentPrompt: { type: "string", description: "该for_each项实际发送给模型的完整文本" },
            agentResponse: { type: "string", description: "该for_each项解析或输出校验失败时保存的外部模型完整原始返回，保留首尾空白" },
            warnings: { type: "array", items: { type: "string" }, description: "非阻断业务提示；不会改变运行状态，不自动重试模型" },
          }, additionalProperties: true } },
        }, additionalProperties: true } },
        outputs: { type: "array", items: { type: "object", required: ["key", "type", "value"], properties: { key: { type: "string" }, label: { type: "string" }, type: { type: "string" }, value: {} } } },
        error: { type: "string" }, archiveWarnings: { type: "array", items: { type: "string" } }, receipt: ref("RunReceipt"),
      }, additionalProperties: true,
    },
    RunObservation: observation,
    EventPage: { type: "object", required: ["events", "nextSequence", "hasMore"], properties: { events: { type: "array", items: { type: "object", required: ["runId", "sequence", "type", "at"], properties: { runId: { type: "string" }, sequence: { type: "integer" }, type: { type: "string" }, at: { type: "string" }, payload: object }, additionalProperties: true } }, nextSequence: { type: "integer" }, hasMore: { type: "boolean" } } },
  };
  schemas.StepResult.properties = { ...(schemas.StepResult.properties as Schema), ...stepRecoveryProperties };
  const paths: Record<string, Record<string, unknown>> = {};
  // 错误矩阵定义一次、按组件复用：同一份 400/401/403/404/409/413/429/500/503 说明此前内联进每个
  // 操作（同一段文本重复约 139 次，占文档近一半体积），现在各操作只保留一个 $ref。
  const errorCodes = [400, 401, 403, 404, 409, 413, 429, 500, 503] as const;
  const errorNames: Record<number, string> = { 400: "BadRequest", 401: "Unauthorized", 403: "Forbidden", 404: "NotFound", 409: "Conflict", 413: "PayloadTooLarge", 429: "TooManyRequests", 500: "InternalServerError", 503: "ServiceUnavailable" };
  const errorResponse = (code: number): Schema => ({
    description: code === 429 ? "LOGIN_RATE_LIMITED；遵守Retry-After秒数，不自动重放登录或业务写入。" : code === 409 ? "状态/版本冲突；RUN_PREPARING 遵守 Retry-After。其它冲突先重读，禁止盲重试。" : "业务错误；执行响应5xx可能已经提交，查询原runId。",
    headers: { "X-Request-ID": { schema: { type: "string" } }, "Retry-After": { schema: { type: "string" }, description: "RUN_PREPARING 的重查或LOGIN_RATE_LIMITED的登录等待秒数" } },
    content: { "application/json": { schema: ref("ApiError") } },
  });
  const errorResponses: Record<string, Schema> = {
    ...Object.fromEntries(errorCodes.map(code => [errorNames[code], errorResponse(code)])),
    // 提供商创建要的是「重复 ID」而不是泛化的状态冲突，因此单独占一个组件。
    ProviderAlreadyExists: { ...errorResponse(409), description: "PROVIDER_ALREADY_EXISTS：该 providerId 已存在。回执丢失时用 get_direct_llm_provider 读同一 ID 对账，不换 ID 重建。" },
  };
  const errors = Object.fromEntries(errorCodes.map(code => [String(code), { $ref: "#/components/responses/" + errorNames[code] }]));
  const install = (operation: typeof aiOperations[number]) => {
    const name = operation.name + "Input";
    const input = z.toJSONSchema(operation.schema, { io: "input" }) as Schema;
    delete input.$schema;
    // Zod recursive JSON refs are document-root relative. Relocate them into their component.
    const encoded = JSON.stringify(input).replace(/#\/\$defs\//g, "#/components/schemas/" + name + "/$defs/");
    schemas[name] = JSON.parse(encoded) as Schema;
    const properties = schemas[name].properties as Record<string, Schema>;
    const required = schemas[name].required as string[] ?? [];
    const pathNames = [...operation.path.matchAll(/\{([^}]+)\}/g)].map(match => match[1]);
    const parameters: unknown[] = pathNames.map(key => ({ name: key, in: "path", required: true, schema: { $ref: "#/components/schemas/" + name + "/properties/" + key } }));
    const rest = Object.keys(properties).filter(key => !pathNames.includes(key) && !(operation.upload && key === "filePath"));
    if (operation.method === "GET" || operation.upload) parameters.push(...rest.map(key => ({ name: key, in: "query", required: required.includes(key), schema: { $ref: "#/components/schemas/" + name + "/properties/" + key } })));
    let requestBody: unknown;
    if (operation.upload) {
      parameters.push({ name: "X-File-Name", in: "header", required: true, description: "encodeURIComponent 编码的文件名", schema: { type: "string" } });
      requestBody = { required: true, content: { "application/octet-stream": { schema: { type: "string", format: "binary", description: "最大250MB；filePath仅用于stdio工具，不是HTTP参数" } } } };
    } else if (operation.method !== "GET" && rest.length) {
      requestBody = { required: required.some(key => rest.includes(key)), content: { "application/json": { schema: { type: "object", properties: Object.fromEntries(rest.map(key => [key, { $ref: "#/components/schemas/" + name + "/properties/" + key }])), ...(required.some(key => rest.includes(key)) ? { required: required.filter(key => rest.includes(key)) } : {}), additionalProperties: false } } } };
    }
    paths[operation.path] ??= {};
    paths[operation.path][operation.method.toLowerCase()] = { operationId: operation.name, description: operation.description, "x-ai-effect": operation.effect, "x-access-role": operation.access ?? "admin", security:[{BearerAuth:[]},{SessionCookie:[]}], ...(options.mcpExcludedOperationNames?.has(operation.name) ? {} : { "x-mcp-tool": operation.name }), ...(parameters.length ? { parameters } : {}), ...(requestBody ? { requestBody } : {}), responses: { [operation.success]: { description: operation.success === 202 ? "已接受；保存runId，有限等待或查询，不能重复提交。" : "成功。HTTP直接返回业务对象；MCP包裹为{ok,data,requestId?}。", headers: { "X-Request-ID": { schema: { type: "string" } } }, content: { "application/json": { schema: (ACCESS_OUTPUT_TYPES[operation.name] ?? outputTypes[operation.name]) ? ref(ACCESS_OUTPUT_TYPES[operation.name] ?? outputTypes[operation.name]) : object } } }, ...errors } };
  };
  aiOperations.forEach(install);
  // 目标导航的响应形状已在 outputTypes 登记，通用 install() 已生成回执；这里只补响应组件。
  schemas.NavigationRecommendation = { type: "object", required: ["intent", "nextAction", "tools"], properties: { intent: { type: "string", enum: ["discover_capabilities", "find_scene", "prepare_submission", "query_run", "read_media", "quality_check", "deliver_output", "unknown"] }, nextAction: { type: "string", maxLength: 300 }, tools: { type: "array", maxItems: 8, items: { type: "object", required: ["name", "effect", "access", "reason"], properties: { name: { type: "string" }, effect: { type: "string", enum: ["read", "write", "execute"] }, access: { type: "string", enum: ["authenticated", "admin"] }, reason: { type: "string", maxLength: 160 }, transport: { type: "string", enum: ["mcp"], description: "仅MCP工具（无HTTP路由）；省略为HTTP操作。" } }, additionalProperties: false } } }, additionalProperties: false };
  for (const operation of [
    { name: "auth_status_http", path: "/api/auth/status", method: "GET" as const, schema: z.object({}).strict(), effect: "read" as const, success: 200, description: "只读初始化状态；不泄露账号，不自动创建管理员。", responseType: "AuthStatus" },
    { name: "auth_setup_http", path: "/api/auth/setup", method: "POST" as const, schema: adminSetup, effect: "write" as const, success: 201, description: "仅服务器loopback显式初始化首个管理员；无默认密码。保存userId，响应丢失先查初始化状态，再用原登录名登录，不能自动重复创建。成功设置HttpOnly会话Cookie，不返回会话密钥。", responseType: "UserEnvelope" },
    { name: "auth_login_http", path: "/api/auth/login", method: "POST" as const, schema: authLogin, effect: "write" as const, success: 200, description: "人工配置账户后的浏览器登录。成功设置HttpOnly会话Cookie；AI优先使用本人API token，不把管理员密码放入工具配置。", responseType: "UserEnvelope" },
    { name: "auth_logout_http", path: "/api/v1/self/logout", method: "POST" as const, schema: z.object({}).strict(), effect: "write" as const, success: 200, description: "吊销当前会话/凭证并清除浏览器会话Cookie。其他设备会话不受影响；不删除用户或数据。", responseType: "AuthLogout" },
  ]) {
    install(operation);
    const document = paths[operation.path][operation.method.toLowerCase()] as Schema;
    delete document["x-mcp-tool"];
    document["x-access-role"] = operation.name === "auth_logout_http" ? "authenticated" : operation.name === "auth_setup_http" ? "local_setup" : "public";
    if (operation.name !== "auth_logout_http") document.security = [];
    const responses = document.responses as Record<string, Schema>;
    responses[operation.success].content = { "application/json": { schema: ref(operation.responseType) } };
  }
  const publishResponses = (paths["/api/v1/scenes/{sceneId}/publish"].post as { responses: Record<string, Schema> }).responses;
  publishResponses["200"] = { ...publishResponses["201"], description: "同publicationId、同revision的已保存发布回执；不创建新版本，也不切回旧发布指针。" };
  // 发码幂等且固定 200：用响应体 created 区分新建与重复回执，没有 201。
  const batchResponses = (paths["/api/v1/redeem-batches"].post as { responses: Record<string, Schema> }).responses;
  batchResponses["200"].description = "新建或同 batchId 的既有批次回执，均返回 200：created=true 为本次新建，created=false 为原批次与它的明文（不新建、不重复发码）。";
  // 提供商创建也要声明重复 ID 的 409 语义（不是幂等成功）。错误矩阵已含 409，这里换成更精确的组件。
  const providerResponses = (paths["/api/v1/settings/direct-llm/providers"].post as { responses: Record<string, Schema> }).responses;
  providerResponses["409"] = { $ref: "#/components/responses/ProviderAlreadyExists" };
  install({ name: "submit_workflow_http", path: "/api/v1/runs", method: "POST", schema: z.object({ runId, workflow: z.object({ sceneId: z.string().optional(), name: z.string().optional(), inputs: z.array(values).max(200), steps: z.array(values).max(100), outputs: z.array(values), execution: values.optional() }).passthrough(), inputValues: values, runTitle: z.string().max(120).optional() }).strict(), effect: "execute", success: 202, description: "高级HTTP入口：直接提交完整流程快照，无需写入工作区。AI推荐submit_scene；此接口服务端兼容省略runId，但自动化客户端必须预先保存runId以便提交对账。" });
  // This HTTP-only operation isn't a registered MCP tool.
  delete (paths["/api/v1/runs"].post as Schema)["x-mcp-tool"];
  for (const mediaPath of ["/api/v1/assets/{assetId}/versions/{version}/media", "/api/v1/assets/{assetId}/versions/{version}/preview", "/api/v1/runs/{runId}/output-media", "/api/v1/runs/{runId}/local-media", "/api/v1/runs/{runId}/media/{filename}", "/api/v1/runs/{runId}/media/{filename}/preview"]) {
    const parameters: unknown[] = [...mediaPath.matchAll(/\{([^}]+)\}/g)].map(match => ({ name: match[1], in: "path", required: true, schema: match[1] === "version" ? { type: "integer", minimum: 1 } : { type: "string" } }));
    parameters.push({ name: "Range", in: "header", schema: { type: "string" } });
    if (mediaPath.endsWith("output-media")) for (const key of ["stepId", "itemIndex", "outputKey", "mediaIndex"]) parameters.push({ name: key, in: "query", required: key === "outputKey", schema: key.endsWith("Index") ? { type: "integer", minimum: 0 } : { type: "string" } });
    // 本地媒体查看只接受坐标，不接受路径：可读范围由管理员配置的 local-export 根目录决定。
    if (mediaPath.endsWith("local-media")) for (const key of ["stepId", "itemIndex", "outputKey", "mediaIndex"]) parameters.push({ name: key, in: "query", required: key === "outputKey", schema: key.endsWith("Index") ? { type: "integer", minimum: 0 } : { type: "string" } });
    const preview = mediaPath.endsWith("/preview");
    if (preview || mediaPath.endsWith("output-media") || mediaPath.endsWith("local-media")) parameters.push({ name: "w", in: "query", required: false, schema: { type: "integer", minimum: 16, maximum: 2048, default: 512, description: "显示用缩放宽度：图片返回 WebP 派生图，非图片或缩放失败回退原字节；省略为原媒体。" } });
    const localMedia = mediaPath.endsWith("local-media");
    const op = { description: localMedia ? "仅管理员：读取运行结果里已记录的本机媒体文件（core.code fileAccess 写进 text/json 输出的角色图、参考图等）。只接受 (stepId,itemIndex,outputKey,mediaIndex) 坐标，不接受路径；服务端从运行记录重新解析该值，并要求它落在管理员配置的 local-export 根目录内部，越界与符号链接逃逸都拒绝。未配置根目录报 FILE_ACCESS_DISABLED；文件缺失 404。支持 HEAD/Range 与 w 缩放。不写文件、不生成媒体、不调用模型。" : preview ? "读取服务端归档媒体的缩放预览（WebP 派生图，仅显示用，不修改原媒体、不参与执行/导出/归档）。图片按 w 缩放，非图片或缩放失败回退原字节；鉴权与原媒体完全一致。支持 HEAD/Range。输出定位由记录解析，不接受任意本地路径。最终输出不传 stepId/itemIndex。" : "读取服务端归档媒体；支持 HEAD/Range。输出定位由记录解析，不接受任意本地路径。最终输出不传 stepId/itemIndex。", parameters, responses: { 200: { description: preview || localMedia ? "预览内容或回退的原媒体" : "媒体内容", content: preview || localMedia ? { "image/webp": { schema: { type: "string", format: "binary" } }, "application/octet-stream": { schema: { type: "string", format: "binary" } } } : { "application/octet-stream": { schema: { type: "string", format: "binary" } } } }, 206: { description: "Range 内容" }, 416: { description: "Range 无效" }, ...errors } };
    const kind = mediaPath.includes("assets") ? "asset" : mediaPath.includes("output-media") ? "output" : mediaPath.includes("local-media") ? "local" : "archived";
    paths[mediaPath] = { get: { ...op, operationId: "media_" + kind + (preview ? "_preview" : "") }, head: { ...op, operationId: "head_" + kind + (preview ? "_preview" : ""), responses: { 200: { description: "媒体头，无 body" }, ...errors } } };
  }
  paths["/api/v1/runs/{runId}/events"] = { get: { operationId: "stream_run_events", description: "SSE事件流。重连携带Last-Event-ID或after；终态发送完关闭。MCP不保持无限等待。", parameters: [{ name: "runId", in: "path", required: true, schema: { type: "string" } }, { name: "after", in: "query", schema: { type: "integer", minimum: 0 } }, { name: "Last-Event-ID", in: "header", schema: { type: "string" } }], responses: { 200: { description: "id为sequence；data为{event,run}。", content: { "text/event-stream": { schema: { type: "string" } } } }, ...errors } } };
  paths["/api/v1/ai/openapi.json"] = { get: { operationId: "get_ai_openapi", responses: { 200: { description: "此OpenAPI文档", content: { "application/json": { schema: object } } } } } };
  paths["/api/v1/ai/guide"] = { get: { operationId: "get_ai_guide", description: "AI操作手册（伞式目录）。默认 index/handbook 只返回目录：节号、标题、子节、字节数与分节读取入口，正文不随会话下发；detail=<节号>（如 9、10.2）返回该节正文（父节含其子节），detail=full 返回目录+全部正文+历史变更记录，detail=changelog 只返回按版本倒序的历史变更小节。未知 detail 返回 400，不静默降级。", parameters: [{ name: "detail", in: "query", required: false, schema: { type: "string", enum: ["index", "handbook", "full", "changelog", ...AI_GUIDE_SECTION_IDS], default: "index" }, description: "目录（index/handbook，默认）、整本（full）、历史变更（changelog），或伞式目录里的节号" }], responses: { 200: { description: "手册目录、某一节正文、整本手册或历史变更记录", content: { "text/markdown": { schema: { type: "string" } } } }, ...errors } } };
  if (options.userOnly) for (const [path, methods] of Object.entries(paths)) {
    for (const method of Object.keys(methods)) if (!publicRequestAllowed(method.toUpperCase(), path.replace(/\{[^}]+\}/g, "1"))) delete methods[method];
    if (!Object.keys(methods).length) delete paths[path];
  }
  const document = { openapi: "3.1.0", "x-comfy-ui-routing": COMFY_UI_ROUTING_CONTRACT, "x-run-quality": RUN_QUALITY_CONTRACT, "x-comfy-static-switch": COMFY_STATIC_SWITCH_CONTRACT, "x-for-each-carry": ITERATION_CARRY_CONTRACT, "x-for-each-item-retry": ITERATION_RETRY_CONTRACT, "x-http-security": HTTP_SECURITY_CONTRACT, "x-third-party-json-request": THIRD_PARTY_JSON_REQUEST_CONTRACT, "x-code-step": CODE_STEP_CONTRACT, "x-local-export": LOCAL_EXPORT_CONTRACT, "x-local-file-access": LOCAL_FILE_ACCESS_CONTRACT, "x-local-media": LOCAL_MEDIA_CONTRACT, "x-notification-webhook": NOTIFICATION_WEBHOOK_CONTRACT, "x-direct-llm": DIRECT_LLM_CONTRACT, "x-core-llm-retry": CORE_LLM_RETRY_CONTRACT, "x-mcp-connections": MCP_CONNECTION_CONTRACT, "x-credits": CREDIT_CONTRACT, "x-packages": PACKAGE_CONTRACT, "x-entry-mode": options.userOnly ? "user-only" : "full", "x-h3-prompt-sections": H3_PROMPT_SECTIONS_CONTRACT, "x-llm-output-json": LLM_OUTPUT_JSON_CONTRACT, "x-mcp-transport": AI_MCP_TRANSPORT_CONTRACT, "x-asset-media-execution": ASSET_MEDIA_EXECUTION_CONTRACT, "x-video-postprocess": VIDEO_POSTPROC_CONTRACT, info: { title: "Zane Workbench AI API", version: AI_CONTRACT_VERSION, description: "AI操作面契约，不是所有旧版设置/连接器接口的全集。工具参数与文档同源；只读/预检不生成，执行可能计费。MCP响应包装与原HTTP对象不同。" }, servers: [{ url: "/", description: "以实际工作台后台地址为基址" }], paths, security: [{BearerAuth:[]},{SessionCookie:[]}], components: { schemas, responses: errorResponses, securitySchemes:{BearerAuth:{type:"http",scheme:"bearer",description:"ZANE_API_TOKEN，继承本人实时角色和场景授权"},SessionCookie:{type:"apiKey",in:"cookie",name:"zane_session"}} } };
  Object.assign(document, { "x-qwen3-tts": QWEN_TTS_CONTRACT });
  hoistJsonValueSchemas(document);
  for (const name of ["create_sceneInput", "update_scene_draftInput"]) {
    const properties = schemas[name].properties as Record<string, Schema>;
    for (const [key, component] of [["scene", "SceneDocument"], ["workflow", "WorkflowDocument"]]) {
      if (isDeepStrictEqual(properties[key], schemas[component])) properties[key] = ref(component);
    }
  }
  return document;
}
