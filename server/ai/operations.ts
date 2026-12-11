import { taskConcurrencyQuery, updateTaskConcurrency } from "../domain/taskConcurrencyContracts.js";
import { bottleneckReportQuery } from "../domain/bottleneckContracts.js";
import { notificationWebhookQuery, updateNotificationWebhook, NOTIFICATION_WEBHOOK_CONTRACT } from "../domain/notificationWebhook.js";
import { localExportQuery, updateLocalExportRoot } from "../domain/localExport.js";
import { createDirectLlmProvider, deleteDirectLlmProvider, directLlmProviderKey, directLlmProviderQuery, legacyDirectLlmProviderId, updateDirectLlmProvider } from "../domain/directLlm.js";
import { createMcpServer, deleteMcpServer, discoverMcpTools, mcpServerKey, mcpServerQuery, updateMcpServer } from "../domain/mcpConnections.js";
import { telaInventoryQuery, telaSettingsQuery, updateTelaSettings } from "../domain/telaContracts.js";
import { qwenTtsSettingsQuery, updateQwenTtsSettings, QWEN_TTS_CONTRACT } from "../domain/qwenTtsContracts.js";
import { videoPostprocSettingsQuery, videoPostprocSettingsUpdateSchema, VIDEO_POSTPROC_CONTRACT } from "../domain/videoPostprocContracts.js";
import { opsLogQuery, systemLogQuery } from "../domain/systemLogContracts.js";
import { runAuditQuery, runCritiqueKey, runCritiqueQuery, createRunCritique, updateRunCritique, RUN_QUALITY_CONTRACT } from "../domain/runQualityContracts.js";
import { runMediaExportQuery, runMediaLandingRequest } from "../domain/runMediaExportContracts.js";
import { upgradeQuery } from "../domain/workbenchUpdateContracts.js";
import { createSystemFeedback, systemFeedbackKey, systemFeedbackQuery, handleSystemFeedback, ownReviewRequest } from "../domain/systemFeedbackContracts.js";
import { draftFavoriteRequest } from "./taskDraftSchemas.js";
import { catalogueDetailQuery, navigationQuery } from "./discovery.js";
import { sceneDiffQuery, sceneDiffValueQuery } from "./sceneDiffSchemas.js";
export { ASSET_MEDIA_EXECUTION_CONTRACT } from "../domain/assetMediaReference.js";
export { H3_PROMPT_SECTIONS_CONTRACT } from "../execution/longTextVideo.js";
export { LLM_OUTPUT_JSON_CONTRACT } from "../execution/llmOutput.js";
export { AI_MCP_TRANSPORT_CONTRACT } from "./mcpRuntimeContract.js";
import * as z from "zod/v4";
import { assetQuerySchema, assetPageSchema, assetVersionQuerySchema, ownAssetQuerySchema, saveAssetSchema, uploadAssetSchema, updateAssetSchema } from "../domain/assetLibraryContracts.js";
import { accessPage, runListPage, runSearchText, userCreate, userUpdate, userAccess, passwordReset, ownScene, ownPreparation, ownSubmission, ownDraft, credentialCreate, credentialRevoke, runInputQuery, runActivityQuery, ownCreditLedgerQuery, ownRedeemCode, adminRedeemBatch, adminRedeemCodeKey, adminRedeemBatchKey, adminCreditAdjust, ownPackageQuery, ownPackageStateQuery, ownPackagePrepare, ownPackageSubmit, ownPackageConfirmItem, packageRunKey, packageDraftCreate, packageDraftUpdate, packagePublish, packageAccess } from "./accessSchemas.js";
import { createScene, updateSceneDraft, revisionRequest, publishScene, restoreSceneDraft, saveOptionPreset, presetQuery, outputQuery, stepResultQuery, sceneQuery } from "./sceneSchemas.js";
import { changes, id, runId, runStatuses, scenePreparation, sceneSubmission, source, stepChanges, values, capabilityQuery, runSubscriptionCreate, runSubscriptionKey, runSubscriptionCancel } from "./schemas.js";

export { COMFY_STATIC_SWITCH_CONTRACT } from "../comfyuiStaticSwitches.js";
export { COMFY_UI_ROUTING_CONTRACT } from "../comfyuiReroutes.js";
export { HTTP_SECURITY_CONTRACT } from "../security/contracts.js";
export { THIRD_PARTY_JSON_REQUEST_CONTRACT } from "../execution/thirdPartyJsonRequest.js";
export { CODE_STEP_CONTRACT } from "../execution/codeSandbox.js";
export { LOCAL_FILE_ACCESS_CONTRACT } from "../domain/localExport.js";
export { LOCAL_EXPORT_CONTRACT } from "../domain/localExport.js";
export { NOTIFICATION_WEBHOOK_CONTRACT };
export { LOCAL_MEDIA_CONTRACT } from "../domain/localMedia.js";
export { RUN_QUALITY_CONTRACT };
export { DIRECT_LLM_CONTRACT } from "../domain/directLlm.js";
export { MCP_CONNECTION_CONTRACT } from "../domain/mcpConnections.js";
export { QWEN_TTS_CONTRACT };
export { VIDEO_POSTPROC_CONTRACT };
export const AI_CONTRACT_VERSION = "1.7.31";
export interface AiOperation {
  name: string; path: string; method: "GET" | "POST" | "PATCH" | "DELETE"; description: string;
  schema: z.ZodObject; success: number; effect: "read" | "write" | "execute";
  upload?: boolean;
  access?: "authenticated" | "admin";
}
const operation = (name: string, path: string, method: AiOperation["method"], description: string, schema: z.ZodObject, effect: AiOperation["effect"] = "read", success = 200): AiOperation => ({ name, path, method, description, schema, effect, success });
const empty = z.object({}).strict();
const run = z.object({ runId }).strict();


const revision = z.int().positive().describe("先读取对象取得当前 revision；409 后重新读取，不能盲重试写入");
const workspace = z.object({ format: z.literal("zane-studio.workspace/v1"), revision: z.int().positive().optional(), scenes: z.array(values), workflows: z.record(z.string(), values), optionPresets: z.array(values), drafts: z.array(values), sceneVersions: z.record(z.string(), values).optional() }).strict();

/** The same catalogue drives MCP tools, discovery and OpenAPI; no arbitrary HTTP proxy tool.
 *
 * Description budget: an entry states routing, preconditions, effects, recovery and the machine
 * contract name — the facts that change what a caller does *before* it calls. Field-level semantics
 * live in the schema `.describe()` (delivered in the same tools/list payload, at the point of use);
 * long-form rationale lives in the guide sections referenced here and in AI_OPERATOR_CHANGELOG.
 * Restating either here re-sends it on every MCP session and lets the copies drift apart. */
const self = (name: string, path: string, method: AiOperation["method"], description: string, schema: z.ZodObject, effect: AiOperation["effect"] = "read", success = 200): AiOperation => ({ ...operation(name,path,method,description,schema,effect,success), access: "authenticated" });
export const aiOperations: AiOperation[] = [
  operation("get_task_concurrency", "/api/v1/settings/task-concurrency", "GET", "读取步骤级并发上限：maxActiveGpuSteps（GPU 步骤池）与 maxActiveGeneralSteps（通用步骤池）、环境默认值、运行生命周期计数（activeRuns/queuedRuns/preparingRuns）、步骤执行/排队计数（gpuActiveSteps/gpuQueuedSteps/generalActiveSteps/generalQueuedSteps）与当前 revision。maxActiveRuns/generalMaxActiveRuns 仅为已弃用兼容别名，现表示步骤数。未保存时 revision 为 0。", taskConcurrencyQuery),
  operation("get_system_metrics", "/api/v1/maintenance/metrics", "GET", "只读运行时指标：进程（node/平台/运行秒数/RSS/堆）与运行队列（步骤上限 maxActiveGpuSteps/maxActiveGeneralSteps；运行生命周期 activeRuns/queuedRuns/preparingRuns；步骤资源计数 gpuActiveSteps/gpuQueuedSteps/generalActiveSteps/generalQueuedSteps；已弃用别名 active/queued/preparing 等同运行计数，comfyuiActive/comfyuiQueued/generalActive/generalQueued 等同步骤计数），accepting/ready/subscribers、未完成计数；diagnostics=1 追加 SQLite PRAGMA quick_check。不含场景内容、运行明细或凭据，不执行变更。", empty),
  operation("get_bottleneck_report", "/api/v1/maintenance/bottleneck-report", "GET", "管理员只读瓶颈报告，按资源池与提供商汇总有界运行历史、队列快照和通知失败。耗时为本地生命周期观测，不代表上游延迟；详见手册 §10.5 与 schema。", bottleneckReportQuery),
  operation("get_system_logs", "/api/v1/maintenance/logs", "GET", "只读进程内结构化日志窗口（有界环形缓冲，重启清零；容量 ZANE_LOG_BUFFER_ENTRIES）。excludeEvent 可排除前缀（逗号分隔）。游标是 sequence keyset 锚点、追加安全；换筛选复用旧游标 400 INVALID_LOG_CURSOR，更早条目被容量挤出 409 LOG_PAGE_CHANGED 须重读第一页。字段已脱敏、超长值标记 truncated；不含提示词与运行输入全文。细节见手册 §10.2。", systemLogQuery),
  operation("get_ops_log", "/api/v1/maintenance/logs/ops", "GET", "只读运维日志文件尾部；file 只取服务端白名单成员，不接受任意路径（不是文件读取代理）。默认末尾200行（最大2000），可按 level/q 过滤。必须读 complete/scannedWholeFile：complete 才是整份文件，超限只扫描末尾窗口。行已脱敏。细节见手册 §10.2。", opsLogQuery),
  operation("update_task_concurrency", "/api/v1/settings/task-concurrency", "PATCH", "用当前 revision 更新步骤级并发上限，SQLite 即时生效、任务可同时推进：maxActiveGpuSteps（ComfyUI、Tela、Qwen3-TTS、视频后处理等 GPU 步骤同时执行上限，1–32）与可选 maxActiveGeneralSteps（提示词、远程 LLM、HTTP、代码等非 GPU 步骤上限，1–32；省略=保持当前生效值），两者同一次 revision 保存；旧客户端别名 maxActiveRuns/generalMaxActiveRuns 仍接受，但不可与 canonical 字段同时给出不同值。调高即时放行等待步骤，调低不打断已取得名额的步骤，执行中步骤数可能暂时高于新上限。不提交任务、不审批、不发布、不调用模型。409 或回执丢失先 get_task_concurrency 对账，不自动重放。", updateTaskConcurrency, "write"),
  operation("get_notification_webhook", "/api/v1/settings/notification-webhook", "GET", "读取运行事件聚合通知的固定单例配置、revision、投递统计与可用平台适配器（formats：id/label/maxChars）。地址含平台 token：只返回 urlMasked 与 hasUrl，明文永不回显。只读，不发送通知、不执行生成。", notificationWebhookQuery),
  operation("update_notification_webhook", "/api/v1/settings/notification-webhook", "PATCH", "用当前 revision 更新运行事件聚合通知。url 三态为省略保持、空串清除、非空替换。webhookFormat 支持 discord、slack、feishu、generic。events 按白名单完整替换。aggregateSeconds 为 5–300 秒。enabled 启用时要求有地址且至少 1 个事件，清除地址同时关闭通知。仅改配置。409 或回执丢失先 get_notification_webhook 对账。", updateNotificationWebhook, "write"),
  operation("test_notification_webhook", "/api/v1/settings/notification-webhook/test", "POST", "按已保存地址和平台发送固定测试消息。服务端仅在网络失败、超时、429 或 5xx 时重试一次。投递失败返回 sent:false 和脱敏摘要。回执丢失时可能已送达，先核对目标端。不改配置、不调用模型、不计费。", notificationWebhookQuery, "write"),
  operation("get_run_media_export", "/api/v1/runs/{runId}/media-export", "GET", "读取指定最终/步骤媒体输出的归档ZIP信息；只核对已归档文件，不生成、不下载远程媒体。仅终态；返回 incomplete/fileCount/revision 与需鉴权 downloadUrl，下载必须用该 revision（内容变化409重读）。清单与媒体用 get_run_outputs/get_step_result。", runMediaExportQuery.extend({ runId }).strict()),
  operation("get_local_export", "/api/v1/settings/local-export", "GET", "读取本地导出根目录（固定单例）与 revision。这是 core.code localExport 写盘与 fileAccess 读文件共用的唯一授权边界：只允许根目录内部，两者各自独立开关。沙箱没有文件系统权限。未配置时分别报 LOCAL_EXPORT_DISABLED / FILE_ACCESS_DISABLED。只读。契约 x-local-export、x-local-file-access。", localExportQuery),
  operation("update_local_export", "/api/v1/settings/local-export", "PATCH", "用当前 revision 设置本地导出根目录 root（绝对路径、不能是盘符根；空串关闭该能力）。保存前真实创建并写入探测。该 root 是 localExport 与 fileAccess 的唯一安全边界：任何 target/路径归一化后必须落在其内，否则 LOCAL_EXPORT_OUTSIDE_ROOT / FILE_OUTSIDE_ROOT，符号链接指向根外同样拒绝。仅改配置，不发布、不执行。409 或回执丢失先 get_local_export 对账。", updateLocalExportRoot, "write"),
  operation("get_tela_settings", "/api/v1/settings/tela", "GET", "读取管理员 Tela 配置与 revision，不启动 CLI。", telaSettingsQuery),
  operation("update_tela_settings", "/api/v1/settings/tela", "PATCH", "按当前 revision 完整保存 Tela 配置及可选角色 LoRA（loras 目录内相对文件名及 strength）；409/回执丢失先读 get_tela_settings 对账。", updateTelaSettings, "write"),
  operation("check_tela", "/api/v1/settings/tela/check", "POST", "运行 Tela 版本与 doctor 检查，不执行 render。", empty, "execute"),
  operation("get_qwen_tts_settings", "/api/v1/settings/qwen-tts", "GET", "读取管理员 Qwen3-TTS 本机 runner 配置与 revision，不启动 Python 或模型。", qwenTtsSettingsQuery),
  operation("update_qwen_tts_settings", "/api/v1/settings/qwen-tts", "PATCH", "按当前 revision 完整保存 Qwen3-TTS 的 Python、runner、模型目录、设备和超时配置；409或回执丢失先读取 get_qwen_tts_settings 对账。", updateQwenTtsSettings, "write"),
  operation("check_qwen_tts", "/api/v1/settings/qwen-tts/check", "POST", "检查 Qwen3-TTS Python、runner 和模型路径是否存在，不启动 runner、不生成音频。", empty, "execute"),
  operation("get_video_postproc_settings", "/api/v1/settings/video-postproc", "GET", "读取管理员视频后处理 runner 配置与 revision；不启动 Python、不加载模型。", videoPostprocSettingsQuery),
  operation("update_video_postproc_settings", "/api/v1/settings/video-postproc", "PATCH", "按当前 revision 完整保存视频后处理的启用开关、Python、RIFE runner、RIFE 根目录与权重、ffprobe 和超时；Tela 可执行文件、模型根目录、设备与 serve 设置由 Tela 设置提供；409 或回执丢失先读取 get_video_postproc_settings 对账。", videoPostprocSettingsUpdateSchema, "write"),
  operation("check_video_postproc_readiness", "/api/v1/settings/video-postproc/check", "POST", "只读检查 Python、runner、RIFE、ffprobe、Tela 可执行文件与 >=0.5.19 版本，以及 RelayVSR DiT/Flash VAE 权重；返回 relayVsr 就绪对象，不启动推理。", empty),
  operation("list_tela_models", "/api/v1/settings/tela/models", "GET", "分页读取受限模型目录元数据，不读文件内容。", telaInventoryQuery),
  operation("list_direct_llm_providers", "/api/v1/settings/direct-llm/providers", "GET", "分页读取「直连模型提供商」注册表与列表 revision；core.llm 始终按所选提供商的 protocol 直接请求，没有关闭直连的开关。密钥以明文存本机 SQLite（产品选定），读接口永不回显明文、只给 credential.apiKeyMasked 与 hasApiKey；baseUrl 允许本机/内网。含保留的默认提供商（providerId " + legacyDirectLlmProviderId + "，reservedDefault，不可删除）。默认limit24、最大100；目录变化 409 DIRECT_LLM_PROVIDER_PAGE_CHANGED 重读第一页。契约 x-direct-llm v3，细节见手册 §1.4。", directLlmProviderQuery),
  operation("get_direct_llm_provider", "/api/v1/settings/direct-llm/providers/{providerId}", "GET", "按稳定 providerId 读取该提供商的配置、revision、origin 与可用模型缓存。origin=saved 时 revision 从 1 起；legacy-singleton/environment 表示来自 1.5.39 单例或环境默认值（revision=0），首次保存会写成新式文档。永不返回密钥明文。不存在返回 404 DIRECT_LLM_PROVIDER_NOT_FOUND。只读，不调用模型。", directLlmProviderKey),
  operation("create_direct_llm_provider", "/api/v1/settings/direct-llm/providers", "POST", "新建一个直连模型提供商。providerId 由客户端预生成并持久保存：回执丢失用 get_direct_llm_provider 读同一 ID 对账，不换 ID 重建；重复 ID 返回 409 PROVIDER_ALREADY_EXISTS（不是幂等成功）。必填 providerId/name/protocol/baseUrl，且 apiKey 与 apiKeyEnv 至少填一个。apiKey 明文写入本机 SQLite，读接口只回掩码与末4位。enabled=true 需配置齐全，否则400。只改配置，不执行、不计费。", createDirectLlmProvider, "write", 201),
  operation("update_direct_llm_provider", "/api/v1/settings/direct-llm/providers/{providerId}", "PATCH", "用当前 revision 更新 name/protocol/baseUrl/apiKey/apiKeyEnv/enabled（models 省略=保持、给出=完整替换）；providerId 不可改。apiKey 三态：省略=保持已保存密钥（只改名称或地址不会清空）、空串=清除、非空=替换。首次保存保留的默认提供商会写成新式文档并删除旧单例，避免同一 ID 两个真相。409 或回执丢失先读同一 ID 对账。只改配置，不执行、不计费。", updateDirectLlmProvider.extend({ providerId: directLlmProviderKey.shape.providerId }).strict(), "write"),
  operation("delete_direct_llm_provider", "/api/v1/settings/direct-llm/providers/{providerId}", "DELETE", "用当前 revision 删除一个直连模型提供商记录。保留的默认提供商拒绝删除（400）：改为 update 置 enabled=false，或让步骤显式选择另一个。删除只移除配置记录：不删除历史运行、媒体、素材或已发布快照；引用它的新执行会明确失败。409 或回执丢失先 list_direct_llm_providers 对账。", deleteDirectLlmProvider.extend({ providerId: directLlmProviderKey.shape.providerId }).strict(), "write"),
  operation("query_direct_llm_models", "/api/v1/settings/direct-llm/providers/{providerId}/models", "POST", "按该提供商协议 GET <baseUrl>/models（真实访问一次，用保存的明文密钥或 apiKeyEnv 指向的环境变量），成功后与已有 models 合并去重并更新 modelsFetchedAt。手填模型永不丢失，返回 data:[] 也不清空本地列表。只发一次 GET、不重试、不调用模型、不计费。失败明确报错并带上游状态码，绝不用空列表冒充成功。并发改动返回409，本次结果不写入。", directLlmProviderKey, "write"),
  operation("list_mcp_servers", "/api/v1/settings/mcp-servers", "GET", "分页读取 MCP 服务（URL/变量名/启用/工具目录）；**令牌值永不返回**。limit≤100，目录变化 409 重读首页。见 §1.7。", mcpServerQuery),
  operation("get_mcp_server", "/api/v1/settings/mcp-servers/{serverId}", "GET", "按 serverId 读配置、revision 与工具目录；不存在 404。只读，不连上游。", mcpServerKey),
  operation("create_mcp_server", "/api/v1/settings/mcp-servers", "POST", "新建服务；serverId 预生成并保存，回执丢失用 get 对账，重复 409。只改配置，不连接、不发现、不计费。", createMcpServer, "write", 201),
  operation("update_mcp_server", "/api/v1/settings/mcp-servers/{serverId}", "PATCH", "用当前 revision 更新；tokenEnv 省略=保持、空串=清除。409 或回执丢失先重读同一 ID。", updateMcpServer.extend({ serverId: mcpServerKey.shape.serverId }).strict(), "write"),
  operation("delete_mcp_server", "/api/v1/settings/mcp-servers/{serverId}", "DELETE", "用当前 revision 删除配置与工具缓存；不删运行、媒体或快照。409 先 list 对账。", deleteMcpServer.extend({ serverId: mcpServerKey.shape.serverId }).strict(), "write"),
  operation("discover_mcp_tools", "/api/v1/settings/mcp-servers/{serverId}/tools", "POST", "initialize→initialized→tools/list（含分页）发现并写回缓存；**不调用工具、不生成、不计费**；失败 502 不写空列表。", discoverMcpTools.extend({ serverId: mcpServerKey.shape.serverId }).strict(), "write"),
  self("get_own_run_media_export", "/api/v1/self/runs/{runId}/media-export", "GET", "本人终态运行媒体归档ZIP信息；实时身份、场景授权与归属校验，与管理员复用同一导出服务。可用stepId显式导出已完成部分，不读取任意路径、不调用模型；返回固定revision下载地址。", runMediaExportQuery.extend({ runId }).strict()),
  operation("land_run_media", "/api/v1/runs/{runId}/media-landing", "POST", "管理员按revision将单张归档图片/音频写入local-export根目录；target须在根内、扩展名一致。默认skip，相同内容幂等；支持overwrite/fail。返回路径和SHA256。", runMediaLandingRequest.extend({ runId }).strict(), "write"),

  operation("get_workbench_upgrade", "/api/v1/maintenance/upgrade", "GET", "只读本地安全升级回执；可按原 UUID operationId 精确对账，省略读最近一次。返回 revision/state/checkPassed/阻塞原因/下一步，不执行构建、不关停、不审批、不续跑。升级只由本机专用 npm run update:prod 执行；没有远程任意命令或数据库执行代理。未知回执沿用原 ID，不能重投新升级。", upgradeQuery),
  self("get_runtime_release", "/api/v1/self/runtime-release", "GET", "已认证用户只读当前工作台 releaseId、契约版本与环境；不含运维路径、进程或凭据。只提示可刷新，不自动刷新或恢复 outbox；不生成、不执行升级。", empty),
  self("submit_system_feedback", "/api/v1/self/system-feedback", "POST", "提交系统问题/建议给管理员；不发送给 Agent、不生成、不修改模板。调用前保存 UUID feedbackId；关联 runId 必须为可读取任务。回执丢失先 get_own_system_feedback 按原 ID 对账，404 后显式决定是否原 ID 提交；不能自动换 ID 或重放。重复 ID 返回 409 SYSTEM_FEEDBACK_ALREADY_EXISTS。", createSystemFeedback, "write", 201),
  self("list_own_system_feedback", "/api/v1/self/system-feedback", "GET", "仅本人反馈，status 可选，limit 默认50/最大200；身份/状态/revision 绑定分页。列表省略 description/reply 并明确标记，详情完整读取；旧游标 409 重读首页。", systemFeedbackQuery),
  self("get_own_system_feedback", "/api/v1/self/system-feedback/{feedbackId}", "GET", "按原 feedbackId 读取本人反馈完整正文、管理员回复、status/revision；他人或不存在 404。只读，不向 Agent 注入内容。", systemFeedbackKey),
  operation("list_system_feedback", "/api/v1/system-feedback", "GET", "仅管理员分页读取系统反馈；status 可选，limit 默认50/最大200，列表明确省略正文/回复。先 get_system_feedback 完整读取再处理。", systemFeedbackQuery),
  operation("get_system_feedback", "/api/v1/system-feedback/{feedbackId}", "GET", "仅管理员完整读取系统反馈和当前 revision，不执行模型。", systemFeedbackKey),
  operation("handle_system_feedback", "/api/v1/system-feedback/{feedbackId}/handle", "POST", "仅管理员以当前 revision 更新处理状态和回复（必填）。pending→processing/resolved/rejected；processing 可回复或结束；已结束须先回 processing 显式重开，不能改回 pending。只更新反馈，不进入 Agent 提示词、不发布、不执行。409 或回执丢失先 get_system_feedback 对账，不自动重放。", handleSystemFeedback, "write"),
  self("get_current_user", "/api/v1/self/account", "GET", "读取凭证所属用户与角色，不能指定其他 userId。普通用户只使用 self 操作；管理员可管理场景与用户。", empty),
  operation("list_users", "/api/v1/users", "GET", "仅管理员。revision 绑定分页读取用户、状态和场景授权，不返回密码或会话。", accessPage),
  operation("get_user", "/api/v1/users/{userId}", "GET", "仅管理员。读取用户和 sceneIds，编辑/授权前保存 revision。", z.object({userId:id}).strict()),
  operation("create_user", "/api/v1/users", "POST", "仅管理员。保存 userId 后创建，默认 user 且空授权。密码至少10字符；响应丢失按同一 ID 对账，不重建。", userCreate,"write",201),
  operation("update_user", "/api/v1/users/{userId}", "PATCH", "仅管理员。revision 保护名称/角色/启停。角色或状态变化使旧会话和 AI 凭证失效；不能降级/停用最后管理员。普通用户可用范围由卡密绑定的服务决定。", userUpdate,"write"),
  operation("set_user_scene_access", "/api/v1/users/{userId}/scene-access", "POST", "仅管理员。用 revision 设置完整 sceneIds 授权集（兼容旧账户与直接跑场景；卡密用户由绑定服务授权）。不发布、不执行；新场景不自动授权。", userAccess,"write"),
  operation("reset_user_password", "/api/v1/users/{userId}/password", "POST", "仅管理员。revision 保护重置密码，所有旧会话/AI 凭证失效。敏感参数不要记录或转发。", passwordReset,"write"),
  self("get_own_credits", "/api/v1/self/credits", "GET", "本人积分余额与在跑占用：available=balance（预扣已扣进余额），reserved 只作对账。只读。口径见手册 §12。", empty),
  self("list_own_credit_entries", "/api/v1/self/credits/entries", "GET", "本人积分流水分页（新到旧，keyset 游标）：kind 区分兑换/调账/预扣/结算，ref_id 可反查运行。只读。", ownCreditLedgerQuery),
  self("redeem_own_code", "/api/v1/self/credits/redeem", "POST", "兑换本人卡密：与记账同事务，同码重复提交返回已兑换回执不重复加分；无效/已用/作废统一拒绝防枚举。", ownRedeemCode, "write"),
  operation("list_redeem_batches", "/api/v1/redeem-batches", "GET", "仅管理员。卡密批次与未用/已用/作废计数；逐张明文用 list_redeem_codes 读取。", empty),
  operation("list_redeem_codes", "/api/v1/redeem-batches/{batchId}/codes", "GET", "仅管理员。批次逐张码明细：**完整卡密明文**、状态、面值与兑换人。明文存本机 SQLite 可随时回读；创建于该能力上线前的旧批次 recoverable=false（只有末四位，只能作废重发）。批次不存在 404 REDEEM_BATCH_NOT_FOUND。只读。", adminRedeemBatchKey.extend({ batchId: id }).strict()),
  operation("create_redeem_batch", "/api/v1/redeem-batches", "POST", "仅管理员。生成卡密批次（≤500张），明文存本机 SQLite 可随时经 list_redeem_codes 回读。**幂等且固定返回 200**，用响应体 created 区分：true=本次新建；false=同 batchId 已存在，返回原批次与它的明文，不新建也不重复发码。", adminRedeemBatch, "write"),
  operation("void_redeem_code", "/api/v1/redeem-codes/{codeId}/void", "POST", "仅管理员。作废单张卡密，**已兑换的也可以作废（退款场景）**：默认 reclaim=true 按面值从兑换人账户收回并写 cdk_refund 负向流水（幂等键 cdk_refund:<codeId>）。余额不足不拒绝：扣到余额为 0 为止，未收回的差额在 shortfall 返回，永不出现负余额。reclaim=false 只作废不退分。作废后不可再兑换；重复调用幂等。卡即身份：兑换人失去最后一枚有效卡时账户自动停用（suspendedUsers），会话与AI凭证立即失效，换新卡即恢复。", adminRedeemCodeKey.extend({ codeId: id }).extend({ reclaim: z.boolean().default(true) }).strict(), "write"),
  operation("void_redeem_batch", "/api/v1/redeem-batches/{batchId}/void", "POST", "仅管理员。整批作废：默认 includeRedeemed=true，未使用的全部作废、已兑换的逐张按 reclaim（默认 true）收回；余额不足的扣到 0 为止并照样作废，缺口合计在 shortfall、逐张缺口在 partial 返回。includeRedeemed=false 退回旧行为（只作废未使用的）。重复调用幂等。失去最后一枚有效卡的用户自动停用（suspendedUsers）。见手册 §12。", adminRedeemBatchKey.extend({ batchId: id }).extend({ reclaim: z.boolean().default(true), includeRedeemed: z.boolean().default(true) }).strict(), "write"),
  operation("get_credit_reconciliation", "/api/v1/settings/credits/reconciliation", "GET", "仅管理员。积分账本对账（只读）：逐账户列出余额、流水累计、未结算预扣，并单列余额≠流水（绕过账本）与退款超过预扣（多退）两类异常。结算写错时余额与流水仍然一致，所以必须同时看 reserved；只报告事实与计数，不自动修复。", empty),
  operation("adjust_user_credits", "/api/v1/users/{userId}/credits", "POST", "仅管理员。按 revision 加减积分（正赠负收），必须写 note；余额不能为负，旧 revision 409 后重读。只写账本。", adminCreditAdjust, "write"),
  self("list_available_scenes", "/api/v1/self/scenes", "GET", "分页读取当前用户授权且已发布的业务目录；标题取发布版，不返回草稿。游标绑定目录和授权 revision。", accessPage),
  self("list_available_packages", "/api/v1/self/packages", "GET", "用户面产品目录：只列已授权且已发布的包。", accessPage),
  self("get_available_package", "/api/v1/self/packages/{packageId}", "GET", "读取已授权包的固定发布版：包级输入、项名与确认点、余额，以及 presentation（用户页区块与主题）。", ownPackageQuery),
  self("prepare_own_package", "/api/v1/self/packages/{packageId}/prepare", "POST", "包预检（无副作用）：返回上限价 costPlan 与余额，不创建运行。", ownPackagePrepare.extend({ packageId: id }).strict()),
  self("submit_own_package", "/api/v1/self/packages/{packageId}/runs", "POST", "提交包：一次预扣全部上限价，逐项串行提交。保存 packageRunId；丢回执只查同一ID；遇确认点/失败/取消即停。", ownPackageSubmit.extend({ packageId: id }).strict(), "execute", 202),
  self("list_own_package_runs", "/api/v1/self/package-runs", "GET", "本人服务运行分页：服务级进度、阶段与结算。", accessPage),
  self("get_own_package_run", "/api/v1/self/package-runs/{packageRunId}", "GET", "读取本人服务运行：进度、阶段与结算；确认点给出第几步与 itemId。不含内部组件与错误原文。", packageRunKey),
  self("get_own_package_outputs", "/api/v1/self/package-runs/{packageRunId}/outputs", "GET", "产出媒体地址。", packageRunKey),
  self("get_own_package_state", "/api/v1/self/packages/{packageId}/state", "GET", "读取本人授权包投影的工程状态（只读）：value 是包在运行期用 framework.store.set 写下的 JSON 原样返回，宿主不投影、不改写；key 省略时返回该包最近更新的那条账，响应 key 说明实际读出的是哪条。授权单元仍是 packageIds，未授权 403；值超过 1MB 报 400 而不是截断；不返回磁盘路径、入口文件或执行场景 ID。写入口只有包自己的 run()——本接口绝不接受写入。", ownPackageStateQuery),
  self("get_own_package_run_inputs", "/api/v1/self/package-runs/{packageRunId}/inputs", "GET", "只读本人服务运行的原始输入：字段取该次运行固化的包发布快照、值取提交时快照，改版不影响。分页/省略/媒体投影同 get_own_run_inputs。返回值可直接作为 prepare_own_package/submit_own_package 的 inputValues。", packageRunKey.extend(runInputQuery.shape).strict()),
  self("confirm_own_package_item", "/api/v1/self/package-runs/{packageRunId}/items/{itemId}/confirm", "POST", "确认点：approve 继续、redo 重跑本项；失败态用 retry 重试失败项（费用沿用本次预扣）。", ownPackageConfirmItem.extend({ packageRunId: z.uuid(), itemId: id }).strict(), "execute", 202),
  self("cancel_own_package_run", "/api/v1/self/package-runs/{packageRunId}/cancel", "POST", "取消本人包运行：尽力取消在途子运行，按已完成项结算并退还差额。", packageRunKey, "write"),
  operation("list_package_drafts", "/api/v1/packages", "GET", "仅管理员。包草稿目录。", empty),
  operation("get_package_draft", "/api/v1/packages/{packageId}", "GET", "仅管理员。读取包草稿、revision 与已发布版本目录。", z.object({ packageId: id }).strict()),
  operation("create_package_draft", "/api/v1/packages", "POST", "仅管理员。创建包草稿：包级输入 + 组件绑定 + 服务页面（见手册 §13）。校验项ID与引用。不发布。", packageDraftCreate, "write", 201),
  operation("update_package_draft", "/api/v1/packages/{packageId}", "PATCH", "仅管理员。用当前 revision 修改包草稿（见手册 §13），校验同创建。presentation 省略=保持。", packageDraftUpdate.extend({ packageId: id }).strict(), "write"),
  operation("publish_package", "/api/v1/packages/{packageId}/publish", "POST", "仅管理员。发布包：内嵌组件快照并固化定价与页面。先保存 publicationId，重复调用对账。", packagePublish.extend({ packageId: id }).strict(), "write", 201),
  operation("set_user_package_access", "/api/v1/users/{userId}/package-access", "POST", "仅管理员。用 revision 设置完整包授权集；组件场景无需单独授权。", packageAccess, "write"),

  self("get_available_scene", "/api/v1/self/scenes/{sceneId}", "GET", "读取当前授权场景的固定发布版业务表单，返回 fields 与 inputSchema。number 字段可含 minimum/maximum；required=false 可留空；hidden=true 仅从网页表单隐藏、仍在输入契约中（HTTP/MCP 可显式提交）；对象数组以 inputMode=object_array 与 itemFields 描述行字段。inputSchema 允许额外输入键透传，已声明字段仍有类型与必填校验。不返回完整工作流、提示词、连接或本机路径。", ownScene),
  self("prepare_own_scene", "/api/v1/self/scenes/{sceneId}/prepare", "POST", "只读预检本人授权、versionId 与输入；对象数组按发布快照 itemFields 逐行校验；允许额外输入键透传并保存在运行输入中。不生成。媒体仅本人上传的 assetId+assetVersion，拒绝任意路径；媒体执行契约见手册 §7。", ownPreparation),
  self("submit_own_scene", "/api/v1/self/scenes/{sceneId}/runs", "POST", "可能付费。先保存 runId；服务端由发布快照构造流程与归属，允许额外输入键透传。可选 runTitle（≤120字符）作为运行标题。图片固定版本归档后 core.llm 读为 inline 图片、ComfyUI 上传同一来源；不使用 previewUrl 作凭证。版本/授权变化拒绝；响应丢失只查同一 runId。", ownSubmission,"execute",202),
  self("list_own_drafts", "/api/v1/self/drafts", "GET", "分页读取本人输入草稿元数据，isFavorite 优先、同组 updatedAt 降序、ID 稳定破同序；旧草稿默认未收藏。inputValuesOmitted:true 时用 get_own_draft 读完整输入。收藏变更使旧游标 409 ACCESS_PAGE_CHANGED，重读首页。不是流程草稿。", accessPage),
  self("get_own_draft", "/api/v1/self/drafts/{draftId}", "GET", "读取本人草稿和 revision；历史全局草稿不自动分配给用户。", z.object({draftId:id}).strict()),
  self("set_own_draft_favorite", "/api/v1/self/drafts/{draftId}/favorite", "PATCH", "本人草稿收藏或取消收藏，isFavorite 必须是明确布尔目标值。用 get_own_draft 的当前 revision；不改变输入、发布绑定或 updatedAt，不生成。只能操作服务端身份归属的草稿，不接受 userId/owner。409 或回执丢失先按原 draftId 对账，不自动重放。", draftFavoriteRequest.extend({draftId:id}).strict(), "write"),
  self("save_own_draft", "/api/v1/self/drafts", "POST", "保存本人输入草稿。新对象 revision:0；更新用读取到的 revision。先保存 draftId；响应丢失按同一 ID 对账。输入最大512KB。可选 runTitle（≤120字符）与 title（场景标题）分开保存；保存请求是完整替换，省略或留空即清除已保存标题。", ownDraft,"write"),
  self("list_own_runs", "/api/v1/self/runs", "GET", "按本人归属过滤后分页任务；不会返回其他用户或未归属历史任务。q 按字面匹配运行标题、流程名、场景 ID、运行编号、错误与提交人，只在本人的任务内搜索；游标绑定关键字，换 q 后必须从第一页重读。", runListPage),
  self("create_own_run_subscription", "/api/v1/self/run-subscriptions", "POST", "为本人拥有的 scene_run 或 package_run 建立持久状态订阅。创建前生成并保存 subscriptionId；响应丢失后按原 ID 读取对账。只传编号、运行种类、原 runId、关注状态和可选业务上下文；目标路由/凭证只来自服务端按认证用户映射的配置。发送给外部 Agent 的通知明确要求新会话先用同一 runId 重读状态后再行动。", runSubscriptionCreate, "write", 201),
  self("get_own_run_subscription", "/api/v1/self/run-subscriptions/{subscriptionId}", "GET", "按本人身份读取订阅状态、revision、nextAction，以及该订阅的通知派发摘要（已投递时间、尝试次数、下次重试时间、最后错误码，最多20条事件明细）。摘要不含接收URL、secret、请求体或堆栈；他人或不存在均404。", runSubscriptionKey),
  self("cancel_own_run_subscription", "/api/v1/self/run-subscriptions/{subscriptionId}/cancel", "POST", "用当前 revision 取消本人订阅并原子取消未投递通知；旧 revision 冲突后先读取当前订阅。", runSubscriptionCancel, "write"),
  self("get_own_run", "/api/v1/self/runs/{runId}", "GET", "按保存的 runId 读取本人任务的 revision、固定快照版本、步骤计数与真实时间；receipt 为只读回执（quality 分层见 x-run-quality；缺失即未验证），字段语义见 RunReceipt schema/手册。每步含 startedAt，结束后写 durationMs；for_each 的 durationMs 是墙钟总历时、不含审核等待。progress 是步骤计数，不是耗时百分比或 ETA。输入/动态分别按需读取，不返回执行流程或内部错误路径。RUN_PREPARING 时稍后查询同一 ID。", run),
  self("list_own_run_subscriptions", "/api/v1/self/runs/{runId}/subscriptions", "GET", "只读列出本人某次运行的全部订阅（含已取消，最新在前）：关注状态集合、revision、创建/取消时间，以及每个订阅的通知派发摘要（已投递时间、尝试次数、最后错误码，最多20条）。唤醒后据此确认通知来源；未订阅过返回空数组。不返回接收地址、密钥、请求体或堆栈。", run),
  self("get_own_run_inputs", "/api/v1/self/runs/{runId}/inputs", "GET", "只读本人运行原始输入快照，标签/类型/范围取运行快照而非最新场景。inputKey 选字段；valueOffset/valueLimit 分段字符串(Unicode码点)、数组(项)、对象(键)，默认2000、最大8192。maxValueBytes 为单页总值预算，省略明确标记、不能当空值。游标绑定运行/查询/revision，变化 409 RESULT_PAGE_CHANGED 重读首页。不返回媒体本机路径或任意 URL。", run.extend(runInputQuery.shape).strict()),
  self("get_own_run_activity", "/api/v1/self/runs/{runId}/activity", "GET", "按 sequence 增量分页本人任务的业务事件：排队、执行、步骤/逐项完成与失败、审核和结束。默认30、最大100；hasMore 时用 nextSequence 继续。过滤内部 checkpoint 与错误 payload，不返回日志、提示词或连接配置；空页不代表执行结束，状态用 get_own_run 核验。只读。", run.extend(runActivityQuery.shape).strict()),
  self("get_own_outputs", "/api/v1/self/runs/{runId}/outputs", "GET", "分页读取本人最终结果；数组用 valueOffset/valueLimit；长文本可用 textLimit（最大32768）与 textOffset 按 Unicode 码点读取，valuePage.kind:string 标记。大值明确省略或分段；媒体用权限校验的 output-media 地址，不返回本机路径。", run.extend(outputQuery.shape).strict()),
  self("get_own_step_result", "/api/v1/self/runs/{runId}/steps/{stepId}", "GET", "按步骤/逐项读取本人业务结果与真实用时，复用结果分页；长文本可用 textOffset/textLimit 分段。不返回提示词或工作流配置，也不返回管理员可见的 外部模型原始错误回复。", run.extend({stepId:id,...stepResultQuery.shape}).strict()),
  self("wait_own_run", "/api/v1/self/runs/{runId}/wait", "GET", "最长30秒等待本人任务。timedOut 不代表失败；返回前再次核验身份。", run.extend({timeoutSeconds:z.coerce.number().int().min(1).max(30).default(20)}).strict()),
  self("cancel_own_run", "/api/v1/self/runs/{runId}/cancel", "POST", "请求取消本人已接受任务，无需保留场景授权；仍需有效身份及本人归属，遵循真实状态。", run,"write"),
  self("review_own_run", "/api/v1/self/runs/{runId}/review", "POST", "可能付费。仅本人且仍授权；用最新 reviewId 批准或退回。系统问题走 submit_system_feedback；此操作只提交审核决定。409 重读，不重放。", run.extend(ownReviewRequest.shape).strict(),"execute",202),
  self("resume_own_run", "/api/v1/self/runs/{runId}/resume", "POST", "按本人既有执行快照续跑，可能付费。保存 newRunId；不能绕过 waiting，不能修改流程或输入。", run.extend({newRunId:z.uuid()}).strict(),"execute",202),
  self("list_own_assets", "/api/v1/self/assets", "GET", "分页读取本人未归档素材，按名称/说明/分组/项目/标签检索并按媒体类型或项目筛选；不返回他人或未归属历史。摘要省略版本历史与大参数；previewUrl 仅供预览，不是执行端下载凭证。游标绑定身份、筛选与目录快照，ASSET_PAGE_CHANGED 重读第一页。", ownAssetQuerySchema),
  self("list_own_asset_projects", "/api/v1/self/assets/projects", "GET", "只读本人素材项目计数 [{project,count}]，范围仅本人未归档素材，按计数降序、名称升序；空项目不计入。用于 list_own_assets 的 project 筛选，不生成。", empty),
  { ...self("upload_own_asset", "/api/v1/self/assets/upload", "POST", "上传本人媒体。调用前保存 assetId(UUID)，重复 ID 拒绝；回执丢失用 get_own_asset 对账。filePath 是 MCP 所在机器路径，最大250MB；可选 project 分类（≤160字符）。不执行生成。", z.object({assetId:z.uuid(),filePath:z.string().min(1),name:z.string().min(1).max(160),kind:z.enum(["image","video","audio"]),project:z.string().trim().max(160).optional()}).strict(),"write",201),upload:true },
  self("get_own_asset", "/api/v1/self/assets/{assetId}", "GET", "按预先保存的 ID 读取本人上传素材与固定版本引用；不返回存储文件路径。", z.object({assetId:id}).strict()),
  self("list_own_tokens", "/api/v1/self/tokens", "GET", "分页读取本人 AI 凭证元数据，不返回密钥。禁用/改角色/重置密码使旧凭证失效。", accessPage),
  self("create_own_token", "/api/v1/self/tokens", "POST", "保存 tokenId 后创建90天本人 AI 凭证，继承实时角色与场景授权。token 明文只返回一次，立即保存；丢回执先按原 ID 对账并显式吊销，不重放。", credentialCreate,"write",201),
  self("revoke_own_token", "/api/v1/self/tokens/{tokenId}/revoke", "POST", "用当前 revision 吊销本人凭证；不能吊销他人凭证。", credentialRevoke,"write"),
  self("get_workbench", "/api/v1/ai", "GET", "首先读取：契约版本、当前身份、可用操作入口与 security（entryMode、管理入口监听类别 managementIngress、登录限流策略；只读发现，AI 不能修改监听或限流配置）。detail（默认 summary）只返回路由/副作用/权限事实并显式标记省略的说明文本，detail=full 返回完整说明。管理员含项目配置与 worker 管理摘要，普通用户仅就绪/接受状态。用户专用入口拒绝管理路径与管理员凭证，429 遵守 Retry-After 不自动重放。不会执行外部生成。", catalogueDetailQuery),
  self("navigate_workbench", "/api/v1/ai/navigation", "POST", "按目标匹配既有工具与真实effect/access，不调用工具、不写入。未知目标返回空列表。", navigationQuery),
  operation("list_capabilities", "/api/v1/capabilities", "GET", "分页读取已安装能力及 usage 适用范围；目录统一、不分基础/专用等级，场景差异用 Profile/提示词/输入输出/ComfyUI 绑定表达，场景特有编排用 core.code。compatibilityOnly:true 仅兼容已有发布快照与历史运行。能力级事实（重试/沙箱限制/端口语义/valueSchema/退役清单）以各能力的 usage 与 description 为唯一来源。compatibilityUsage=true 额外返回退役能力被引用的场景数（仅第一页）。默认limit50、最大100。", capabilityQuery),
  operation("get_workspace_status", "/api/workspace/status", "GET", "轻量读取 SQLite 权威工作区 revision、初始化状态与视图边界；与浏览器同源。revision 变化后重读目录/对象，不能用本地缓存覆盖。不会发布或生成。", empty),
  operation("get_workspace", "/api/workspace", "GET", "读取权威工作区和 revision，包括草稿与发布版本。日常生产优先使用场景工具。", empty),
  operation("initialize_workspace", "/api/workspace/initialize", "POST", "仅在服务端尚无工作区时初始化；已有工作区返回 created:false，不覆盖。必须提供完整快照；空初始化使用空 scenes/workflows/optionPresets/drafts。网页不读取旧浏览器场景用于初始化；只有显式批量导入才传入已核对的业务数据。", workspace, "write"),
  operation("merge_workspace", "/api/workspace/merge", "POST", "三方合并工作区，用于配置场景、流程和发布快照。base 必须是先前读取的原始快照；workspace 是在其上编辑的完整快照。冲突 409 时重新读取与合并，不覆盖数据库或镜像文件。只用于高级批量操作；不生成媒体。", z.object({ base: workspace, workspace }).strict(), "write"),
  operation("list_task_drafts", "/api/v1/task-drafts", "GET", "管理员分页读取原全局任务草稿；历史不自动分配给用户。isFavorite 优先、同组 createdAt 降序、ID 稳定破同序；默认50、最多200。列表明确省略 summary/inputValues/runResult，完整输入用 get_task_draft、运行结果按 runId 用 get_run 读取。写入用 workspaceRevision 或对象 revision。游标绑定身份与工作区 revision，变化 409 ACCESS_PAGE_CHANGED 重读首页。", accessPage),
  operation("get_task_draft", "/api/v1/task-drafts/{draftId}", "GET", "管理员按 ID 读取原全局任务草稿的完整摘要/输入及 isFavorite；返回的 revision 是当前工作区整数，用于收藏写入。旧草稿默认未收藏。runResult 明确省略，提供 runId 时用 get_run 读取；不生成，不改归属。", z.object({draftId:id}).strict()),
  operation("set_task_draft_favorite", "/api/v1/task-drafts/{draftId}/favorite", "PATCH", "管理员收藏/取消收藏原全局任务草稿；isFavorite 必须为明确布尔目标值，revision 用 get_task_draft 的工作区整数。与 UI 共用 SQLite 工作区及锁，不修改内容、createdAt、发布或执行状态；同值不增加 revision。409 或回执丢失按原 draftId 对账，不自动重放或换 ID。", draftFavoriteRequest.extend({draftId:id}).strict(), "write"),
  operation("list_scenes", "/api/v1/scenes", "GET", "分页读取与浏览器同序的草稿场景目录。title/summary 属于草稿，publishedTitle/publishedSummary 属于当前发布快照，draftRevision 与 draftMatchesPublished 用于核对差异。默认limit50、最大200；hasMore 时按 nextCursor 继续；目录变更 409 SCENE_PAGE_CHANGED 重读第一页。创作仍用 get_scene 的发布版，不能自动发布草稿。", sceneQuery),
  operation("create_scene", "/api/v1/scenes", "POST", "创建单场景草稿及流程，可附带引用的新预设；空工作区原子初始化。先保存 scene.id，响应丢失读同一 ID。步骤支持 startCondition、fallback 与 for_each，详见手册 §10。创建不发布、不执行。", createScene, "write", 201),
  operation("get_scene_draft", "/api/v1/scenes/{sceneId}/draft", "GET", "读取单场景草稿、关联预设、内容 revision、发布版本目录与缺失预设。scene.title 是草稿展示标题，workflow.name 是独立流程配置名、不作场景标题。不搬整工作区；发布版仍用 get_scene。", z.object({ sceneId: id }).strict()),
  operation("get_scene_draft_diff", "/api/v1/scenes/{sceneId}/draft/diff", "GET", "只读预览服务端草稿与当前固定发布快照的字段差异；尚未发布则对空基线显示新增。步骤按发布时同一本地能力规范化，规范化失败返回 preparationWarnings（不阻止预览，但仍须校验）。按稳定 ID/key 对齐，顺序变化单独列出，关联预设取发布快照。返回 baseline/versionId、draftRevision 与独立 diff revision、全量 summary 与分页 changes；大值每侧默认4000码点，complete:false 用 get_scene_draft_diff_value 续读，不静默截断。contentHash 可核对 UI 保存状态；后续页/值必须沿用 revision，变化 409 重读第一页。不会保存、发布或生成。", sceneDiffQuery.extend({ sceneId: id }).strict()),
  operation("get_scene_draft_diff_value", "/api/v1/scenes/{sceneId}/draft/diff/value", "GET", "按差异 revision/changeId/side 分段读取一个差异值的完整文本或格式化 JSON；offset/limit 按 Unicode 码点，沿用 nextOffset，complete:true 才读完。409 SCENE_DIFF_CHANGED 重读差异，不拼接不同快照。不存在 404 SCENE_DIFF_CHANGE_NOT_FOUND，越界 400 INVALID_SCENE_DIFF_OFFSET。只读，不保存/发布/执行。", sceneDiffValueQuery.extend({ sceneId: id }).strict()),
  operation("update_scene_draft", "/api/v1/scenes/{sceneId}/draft", "PATCH", "以当前 revision 完整替换提供的 scene/workflow 部分，省略部分保留。可添加引用的新预设。数字输入支持范围，步骤支持 startCondition、fallback、for_each，见手册 §10。配置不发布、不执行。冲突时按 currentRevision 重读。能力细节（含 ordinalField）见 list_capabilities。", updateSceneDraft.extend({ sceneId: id }).strict(), "write"),
  operation("validate_scene_draft", "/api/v1/scenes/{sceneId}/validate", "POST", "校验指定 revision 草稿的结构、引用、默认值、预设与已安装能力；默认值必须匹配字段类型、select 值须在选项中。无生成副作用，不探测远程服务，也不发布。", revisionRequest.extend({ sceneId: id }).strict()),
  operation("publish_scene", "/api/v1/scenes/{sceneId}/publish", "POST", "发布指定 revision 草稿；服务端生成哈希、不可变快照并固定能力版本，不执行生成。调用前保存 publicationId(UUID)，成为 versionId。同 ID 同请求重读可对账，重复调用不会重复发布；仅保留最近10版。", publishScene.extend({ sceneId: id }).strict(), "write", 201),
  operation("restore_scene_draft", "/api/v1/scenes/{sceneId}/restore", "POST", "用当前 revision 恢复保留的发布版本到草稿，不自动发布。冲突共享预设会克隆并重映射，不影响其他场景；已有运行快照不变。", restoreSceneDraft.extend({ sceneId: id }).strict(), "write"),
  operation("delete_scene", "/api/v1/scenes/{sceneId}", "DELETE", "用当前草稿 revision 显式删除该场景、草稿及工作区发布目录；不删除历史运行、媒体或素材。只在用户明确要求删除时使用。", revisionRequest.extend({ sceneId: id }).strict(), "write"),
  operation("list_option_presets", "/api/v1/option-presets", "GET", "分页读取共享选项预设、内容 revision 及引用它的草稿场景；不读取整工作区。", presetQuery),
  operation("save_option_preset", "/api/v1/option-presets", "POST", "创建/替换完整共享预设：新建省略 revision，修改现有必须带当前 revision。改动影响引用它的草稿，不修改历史发布快照；先查看使用场景。", saveOptionPreset, "write"),
  operation("delete_option_preset", "/api/v1/option-presets/{presetId}", "DELETE", "用当前 revision 删除未被草稿引用的共享预设；有引用返回冲突和 sceneIds，不暗中解除引用。已发布快照不变。", revisionRequest.extend({ presetId: id }).strict(), "write"),
  operation("get_scene", "/api/v1/scenes/{sceneId}", "GET", "取得已发布版本的流程、inputSchema/默认值/必填汇总/示例、输出与费用/审核节点。workflow.inputs[].hidden 只影响网页表单展示，字段仍保留在输入契约与执行中（隐藏必填字段需要有效默认值）；对象数组表单用 inputMode=object_array 与 itemFields 定义，并反映在 inputSchema/inputRequirements。inputSchema 允许未声明的额外输入键透传，已声明字段仍有类型与必填校验。场景展示用该快照 scene.title 而非 workflow.name。省略 versionId 读取当前发布版；之后固定返回的 versionId。", z.object({ sceneId: id, versionId: id.optional() }).strict()),
  operation("prepare_scene", "/api/v1/scenes/{sceneId}/prepare", "POST", "无生成副作用预检：固定已发布版本、填默认值、允许额外输入键透传并保存在运行输入中；额外键不作为场景字段参与字段级校验，已声明字段仍校验类型/选项、必填、素材版本/文件与能力配置。返回执行/审核边界：reviewSteps 列出步骤边界审核与循环内确认点（batch_checkpoint 带 afterItems），外部步骤标注 mayCostMoney。并发引用在此按输入解析，0/负数/小数/超32 返回 400 INVALID_ITERATION_CONCURRENCY，留空=不限制。不是外部服务健康或计费承诺，提交时仍重新校验。媒体首选 assetId+assetVersion 固定引用，返回媒体执行契约（含 audioConsumers）。`core.tela` 分镜须绑定步骤输入 shots，并在 inputValues.shots 传入 prompt/seconds 数组。", scenePreparation.extend({ sceneId: id }).strict()),
  operation("submit_scene", "/api/v1/scenes/{sceneId}/runs", "POST", "执行已确认发布版，可能调用付费大模型/ComfyUI；core.llm 仅按 x-core-llm-retry 显式重试。其他步骤失败不自动重试。开始条件不满足直接跳过；输出为 null、下游按 null 继续。必须提供固定 versionId 与预先保存的 runId；响应丢失只查同一 runId。素材固定版本由后端解析归档（见 x-asset-media-execution.audioConsumers）；UI 工作流按 x-comfy-ui-routing 与 x-comfy-static-switch 处理；大模型按 x-llm-output-json 解析。细节见手册 §3、§7。", sceneSubmission.extend({ sceneId: id }).strict(), "execute", 202),
  operation("list_runs", "/api/v1/runs", "GET", "分页查询运行摘要，保留 nextCursor 继续读取。每条含服务端绑定的 ownerUserId 与 submitter 身份快照；旧记录有归属但无快照时按当前档案补齐，不改写历史。q 按字面（% 与 _ 不当通配）匹配运行标题、流程名、场景 ID、运行编号、错误与提交人，并把结果限定在该关键字内；游标绑定当前筛选，换 q/status/sceneId 后必须从第一页重读，不拼接不同查询的页。", z.object({ sceneId: id.optional(), status: runStatuses.optional(), q: runSearchText, limit: z.int().min(1).max(200).optional(), cursor: z.string().optional() }).strict()),
  operation("get_run_outputs", "/api/v1/runs/{runId}/outputs", "GET", "按 outputKey 读取最终输出；目录 cursor 分页，数组 valueOffset/valueLimit 分段，长文本可显式传 textOffset/textLimit 按 Unicode 码点分段（最大32768）。includeValues:false 只取元数据，值超 maxValueBytes 明确省略，不静默截断；媒体含精确 source 与 HTTP 预览地址。", outputQuery.extend({ runId }).strict()),
  operation("get_step_result", "/api/v1/runs/{runId}/steps/{stepId}/result", "GET", "读取指定步骤结果与真实用时，不带提示词、输入或完整流程。可指定 outputKey/itemIndex；foreach 结果 cursor 分页、数组值分段，文本可显式 textOffset/textLimit 分段；外部模型解析或输出校验失败时返回完整原始回复的分页投影，保留首尾空白。结果变化（含 warnings 或原始回复）时旧 cursor 409 重读第一页。warnings 为非阻断提示，不当成 error 或自动重试原因。", stepResultQuery.extend({ runId, stepId: id }).strict()),
  operation("get_run", "/api/v1/runs/{runId}", "GET", "读取完整运行快照、输入、步骤结果、pendingReview 与输出，并返回 submitter 身份快照；receipt 为只读回执（quality 分层见 x-run-quality；缺失即未验证），字段语义见 RunReceipt schema/手册。步骤与 for_each 各项含 startedAt 与结束后的 durationMs；已执行大模型步骤含实际发送的 agentPrompt（for_each 在各 item.agentPrompt），解析或输出校验失败时保存完整未 trim 的原始回复 agentResponse（用 get_step_result 分页读取）。旧记录有归属但无快照时按当前档案补齐，不改写历史；原失败快照不因后台修复而改写。waiting 是审核不是失败；pendingReview.scope=batch_items 表示 for_each 循环内确认点（步骤仍 running，afterItems 是已产出项数）；stale 需显式恢复。", run),
  operation("wait_run", "/api/v1/runs/{runId}/wait", "GET", "最多等待30秒，到终态或 waiting 即返回摘要、提交人快照与审核信息。不取消后台运行。timedOut:true 仅表示等待窗口耗尽，继续查询；最终输出用 get_run_outputs，事件用 get_run_events。", run.extend({ timeoutSeconds: z.int().min(0).max(30).default(20) }).strict()),
  operation("get_run_events", "/api/v1/runs/{runId}/events/history", "GET", "按 sequence 游标读取持久化事件；下一次 after 使用 nextSequence，避免重复消费。", run.extend({ after: z.int().nonnegative().default(0), limit: z.int().min(1).max(1000).default(100) }).strict()),
  operation("cancel_run", "/api/v1/runs/{runId}/cancel", "POST", "显式取消此运行；已发送的外部请求未必能撤销费用。cancelling 时继续等待收尾，不把迟到结果当成功。", run, "execute"),
  operation("resume_run", "/api/v1/runs/{sourceRunId}/resume", "POST", "从非活动、非 waiting 运行创建新运行，复用已持久化的完成步骤；未 checkpoint 的外部请求可能重做/计费，不是 exactly-once。必须保存新 runId。状态传递 for_each 仅复用来源值匹配、状态有效的连续完成前缀，缺口后全部重算；失败停止后续项。H3 生成前按 x-h3-prompt-sections 归一化已声明标题，缺段/重复/顺序问题只记 warnings、不阻止生成、不补正文、不重调已完成 Writer/AIXG。", z.object({ sourceRunId: runId, runId, runTitle: z.string().max(120).optional() }).strict(), "execute", 202),
  operation("preview_rerun", "/api/v1/runs/{sourceRunId}/rerun/preview", "POST", "先预览局部修改会复用/替换/重跑哪些节点和镜头；不执行生成。changes 里的配置对象是完整替换，不是局部 merge。", z.object({ sourceRunId: runId, changes }).strict()),
  operation("rerun", "/api/v1/runs/{sourceRunId}/rerun", "POST", "执行先前预览的局部重做，可能付费；changes 必须与确认的预览一致。必须保存新 runId；响应丢失只查该 ID。waiting 不可绕过审核。", z.object({ sourceRunId: runId, runId, runTitle: z.string().max(120).optional(), changes }).strict(), "execute", 202),
  operation("review_run", "/api/v1/runs/{runId}/review", "POST", "处理当前 pendingReview：approve 可启动后续付费生成，redo 重做当前步骤并再次审核。必须使用最新 reviewId；outputs 编辑仅单次节点，foreach 是整批审核、不支持 outputs 编辑。pendingReview.scope=batch_items 表示 for_each 循环内确认点（execution.reviewAfterItems=N）：approve 复用已完成的前 N 项继续剩余项、不再在该点暂停，redo 重做截至该点的这一段并再次暂停；都不重复生成已确认的前段。409 后重读，不重放旧决定。", run.extend({ reviewId: id, action: z.enum(["approve", "redo"]), outputs: values.optional(), stepChanges: stepChanges.omit({ comfyui: true }).optional() }).strict(), "execute", 202),
  operation("get_run_audit", "/api/v1/runs/{runId}/audit", "GET", "只读一次运行的质检材料包（契约 x-run-quality v1）：有界、可续读、带省略标记的证据索引——运行身份与固定发布版本、血缘、pendingReview、脱敏且受预算的输入值、逐步状态/真实用时/警告/审核状态/逐项计数/输出元数据，以及该步骤实际发出的提示词与解析失败时才保存的原始回复（按 promptLimit 截断，默认2000、最大8000码点，另有整包预算）。省略或未读完的项给出 promptPage 与 nextAction；for_each 只内联前 itemSample 项（默认2、最大10）；步骤与最终输出一律不内联值，只给元数据。不返回本机路径、归档目录、提示词模板或连接配置。只读，不生成、不调用模型、不计费。", runAuditQuery),
  operation("submit_run_critique", "/api/v1/runs/{runId}/critiques", "POST", "为一次运行提交结构化质检意见（契约 x-run-quality v1）：scope=spec|content|delivery（默认content，旧记录缺失按content读）、verdict=pass|warn|fail、可选0–100分、summary、findings（severity/category/evidence/stepId/itemIndex）与 recommendations。先保存 critiqueId（UUID）：重复 ID 返回 409 RUN_CRITIQUE_ALREADY_EXISTS（不是幂等成功），回执丢失读同一 ID 对账、不换 ID 重投。source 只接受 manual|agent；findings 省略 id 时服务端按顺序补 f1..fN；引用不存在步骤的 finding 直接拒绝，不静默丢弃证据。新记录 revision=1、status=open。只写质检记录，不重跑、不发布、不调用模型、不计费。", createRunCritique.extend({ runId }).strict(), "write", 201),
  operation("list_run_critiques", "/api/v1/runs/{runId}/critiques", "GET", "分页读取一次运行的质检意见索引：按创建时间倒序、ID 稳定破同序，可按 verdict/status 筛选。列表省略正文（summaryOmitted/findingsOmitted/recommendationsOmitted=true），逐条详情用 get_run_critique。游标绑定运行与筛选条件，目录变化 409 ACCESS_PAGE_CHANGED 需重读第一页、不拼接。只读，不执行生成。", runCritiqueQuery),
  operation("get_run_critique", "/api/v1/quality/critiques/{critiqueId}", "GET", "按 critiqueId 读取一条完整质检意见并给出下一步：open→update_run_critique，accepted→preview_rerun（按建议局部重做前先预览），dismissed/fixed→get_run_audit。不存在返回 404 RUN_CRITIQUE_NOT_FOUND。只读，不重跑、不发布、不调用模型。", runCritiqueKey),
  operation("update_run_critique", "/api/v1/quality/critiques/{critiqueId}", "PATCH", "用当前 revision 收敛一条质检意见的状态：open→accepted|dismissed，accepted→fixed|dismissed，dismissed|fixed→open（显式重开，不允许静默跳转）。可选 note 记录处理理由。非法跳转 409 RUN_CRITIQUE_STATE_CONFLICT；revision 过期 409 RUN_CRITIQUE_REVISION_CONFLICT（重读同一 critiqueId 后再决定，不盲重试）。只更新质检记录，不重跑、不发布、不调用模型、不计费。", updateRunCritique.extend({ critiqueId: runCritiqueKey.shape.critiqueId }).strict(), "write"),
  operation("list_assets", "/api/v1/assets", "GET", "管理员素材库：按名称/说明/分组/项目/标签检索，kind/category/group/tag/project 筛选，默认24条最多100条；archived:true 包含归档。仅返回元数据摘要，版本与参数明确省略；用 nextCursor 继续，ASSET_PAGE_CHANGED 重读第一页。执行输入固定 assetId+assetVersion。", assetQuerySchema),
  operation("list_asset_projects", "/api/v1/assets/projects", "GET", "管理员只读。返回素材库内非空项目的去重计数 [{project,count}]，按计数降序、名称升序，供 list_assets 的 project 筛选与前端下拉；空/缺失项目不计入。不生成。", empty),
  operation("get_asset", "/api/v1/assets/{assetId}", "GET", "读取素材元数据、说明、revision、versionCount 与当前固定 reference，不返回版本历史（用 list_asset_versions 按页读取）。可用 createId 对账丢失的创建回执。执行输入直接用 assetId+assetVersion，不把 previewUrl 当下载授权；内部解析不向外部服务转发工作台凭证。", z.object({ assetId: id }).strict()),
  operation("list_asset_versions", "/api/v1/assets/{assetId}/versions", "GET", "按页读取素材版本（从新到旧）与精确 source/sha256/bytes/reference，生成参数明确省略。游标绑定素材 revision、对象与身份；变化需重读第一页。", assetPageSchema.extend({ assetId: id })),
  operation("get_asset_version", "/api/v1/assets/{assetId}/versions/{version}", "GET", "读取一个固定素材版本，不生成、不下载。includeParameters:true 按 JSON 字符分段读取生成参数（默认8000、最多16000）；hasMore 时沿 nextOffset 继续，拼完再解析，不能把片段当完整 JSON。媒体 GET/HEAD/Range 地址在 reference。", assetVersionQuerySchema.extend({ assetId: id, version: z.int().positive() })),
  operation("save_asset", "/api/v1/assets", "POST", "将完成步骤或最终输出收藏为素材。source 精确定位输出；新建先保存 createId，新增版本带 assetId+当前 revision，二者互斥。可保存 description/group/tags/project 供 AI 检索；project 空串=清空/未分类。可能复制/下载输出，不重新生成；丢回执先 get_asset 对账，不换 ID 重投。", saveAssetSchema, "write", 201),
  { ...operation("upload_asset", "/api/v1/assets/upload", "POST", "上传 MCP 所在机器的本地媒体（最多250MB），filePath 须绝对路径。新建先保存 createId，新增版本带 assetId+revision。支持 description/group/tags/project；project 空串=清空/未分类，省略=保留原值。返回固定 reference，无完整历史。丢回执先查询原 ID；不会自动重试。", uploadAssetSchema.safeExtend({ filePath: z.string().min(1) }), "write", 201), upload: true },
  operation("update_asset", "/api/v1/assets/{assetId}", "PATCH", "部分更新名称/说明/分类/分组/标签/项目/归档；不删除版本，tags 提供时完整替换。project 省略=保留、空串=清空、非空=覆盖。必须带当前 revision，409 重读。归档后历史固定引用仍可用。", updateAssetSchema.extend({ assetId: id }), "write"),
  operation("list_clip_selections", "/api/v1/clip-selections", "GET", "查询持久化镜头选版清单；runId 筛选同一续跑/修订家族。", z.object({ runId: runId.optional() }).strict()),
  operation("create_clip_selection", "/api/v1/clip-selections", "POST", "从终态运行的 foreach 视频步骤创建选片清单；成功镜头自动固定为素材版本，失败镜头保留空位。", z.object({ sourceRunId: runId, stepId: id, outputKey: id, name: z.string().min(1).max(160) }).strict(), "write", 201),
  operation("get_clip_selection", "/api/v1/clip-selections/{id}", "GET", "读取清单、revision、完整 shotId、选择与 lastRunId；不要猜镜头 ID。", z.object({ id }).strict()),
  operation("get_clip_candidates", "/api/v1/clip-selections/{id}/candidates", "GET", "查询同一修订家族且分镜内容一致的镜头候选及媒体地址。", z.object({ id }).strict()),
  operation("update_clip_selection", "/api/v1/clip-selections/{id}", "PATCH", "用当前 revision 修改名称、完整 shotOrder 或一个 shotId 的 source；source:null 清除该镜头。候选选择会固定媒体版本，不自动跟随新生成。", z.object({ id, revision, name: z.string().min(1).max(160).optional(), shotOrder: z.array(id).optional(), shotId: id.optional(), source: source.nullable().optional() }).strict(), "write"),
  operation("compose_clip_selection", "/api/v1/clip-selections/{id}/compose", "POST", "按完整选片清单创建仅本地自定义代码整理运行，按镜头顺序输出成片媒体序列与清单 JSON，不调用模型、不生成新媒体文件。需要最新 revision 与保存的新 runId。缺镜头拒绝整理；丢回执先查询 runId 与清单 lastRunId。", z.object({ id, revision, runId }).strict(), "execute", 202),
];

export function operationRequest(operation: AiOperation, input: Record<string, unknown>) {
  const args = { ...input };
  const path = operation.path.replace(/\{([^}]+)\}/g, (_match, key: string) => { const value = args[key]; delete args[key]; return encodeURIComponent(String(value)); });
  return { path, args };
}
