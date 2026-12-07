import type { WorkflowMediaRole } from "../server/domain/workflowMediaRoles.js";
export type { WorkflowMediaRole };

export type SceneId = string;

export type PageId = "home" | "history" | "runs" | "assets" | "packages" | "sceneReview" | "connections" | "studio" | "flows" | "users" | "credits" | "feedback" | "logs";

export interface SceneModule {
  id: SceneId;
  title: string;
  shortTitle: string;
  summary: string;
  description: string;
  cover: string;
  coverPosition?: string;
  accent: "green" | "coral";
  stages: string[];
}

export interface WorkflowDraft {
  id: string;
  sceneId: SceneId;
  title: string;
  runTitle?: string;
  summary: string;
  inputValues?: Record<string, JsonValue>;
  createdAt: string;
  isFavorite?: boolean;
  status: "draft" | "completed" | "failed";
  runResult?: WorkflowRunResult;
}

export interface WorkspaceSnapshot {
  revision?: number;
  format: "zane-studio.workspace/v1";
  scenes: SceneModule[];
  workflows: Record<SceneId, WorkflowDefinition>;
  optionPresets: WorkflowOptionPreset[];
  drafts: WorkflowDraft[];
  sceneVersions: Record<SceneId, SceneVersionRecord>;
}

export type ConnectionStatus = "connected" | "not_configured" | "disconnected";

export interface ConnectorState {
  id: "comfyui";
  name: string;
  status: ConnectionStatus;
  message: string;
  checkedAt?: string;
}

export interface ConnectionSettings {
  comfyuiBaseUrl: string;
  projectDirectory: string;
  workflowTimeoutMinutes: number;
}

export type SceneDetails = Omit<SceneModule, "id">;

export type JsonValue = string | number | boolean | null | JsonValue[] | { [key: string]: JsonValue };

/**
 * Runtime media contract: image and video values are tagged collections whose
 * `items` array is always flat. The legacy `image`/`video` type names remain
 * in workflow definitions for compatibility; they describe the item kind,
 * not a scalar runtime value.
 */
export type WorkflowMediaKind = "image" | "video" | "audio";
export type WorkflowMediaLocator =
  | { type: "path"; value: string }
  | { type: "url"; value: string }
  | { type: "comfy"; filename: string; subfolder: string; location: "input" | "output" };

export interface WorkflowMediaItem {
  id: string;
  kind: WorkflowMediaKind;
  locator: WorkflowMediaLocator;
  filename?: string;
  mimeType?: string;
}

export interface WorkflowMediaValue {
  kind: "media";
  __zaneRuntime: "media";
  mediaKind: WorkflowMediaKind;
  items: WorkflowMediaItem[];
}

export type WorkflowMediaSelection =
  | { mode: "all" }
  | { mode: "item"; index: number }
  | { mode: "for_each" };

export interface ComfyImageAttachment {
  id: string;
  filename: string;
  subfolder: string;
  type: "input";
  url: string;
}

export interface ComfyAudioAttachment {
  id: string;
  filename: string;
  subfolder: string;
  type: "input";
  url: string;
}

export type WorkflowMediaListType = "image_list" | "video_list" | "audio_list";
export type WorkflowLegacyMediaType = "image" | "video" | "audio";
export type WorkflowFieldType = "text" | "textarea" | "number" | "boolean" | "select" | WorkflowMediaListType | WorkflowLegacyMediaType | "json";
export interface WorkflowObjectArrayItemField {
  key: string;
  label: string;
  type: "text" | "number" | "boolean" | "select";
  required: boolean;
  minimum?: number;
  maximum?: number;
  placeholder?: string;
  options?: string[];
}
export type WorkflowStepKind = "comfyui" | "manual" | "control" | "capability";
export type WorkflowVariableType = Exclude<WorkflowFieldType, "textarea" | "select">;
export type WorkflowValueSource = "literal" | "reference";

export type WorkflowConditionOperator =
  | "equals"
  | "not_equals"
  | "greater_than"
  | "greater_or_equal"
  | "less_than"
  | "less_or_equal"
  | "contains"
  | "not_contains"
  | "is_empty"
  | "is_not_empty";

export interface WorkflowConditionRule {
  id: string;
  leftRef: string;
  operator: WorkflowConditionOperator;
  valueSource: "literal" | "reference";
  rightValue: string;
  rightRef: string;
}

export interface WorkflowControlConfig {
  type: "condition";
  match: "all" | "any";
  rules: WorkflowConditionRule[];
}

/** Generic start condition attached to every step; rules reuse the condition vocabulary. */
export interface WorkflowStartCondition {
  match: "all" | "any";
  rules: WorkflowConditionRule[];
}
export interface WorkflowRunCondition {
  conditionStepId: string;
  expectedResult: boolean;
}

export interface WorkflowInputField {
  mediaRole?: WorkflowMediaRole;
  key: string;
  label: string;
  type: WorkflowFieldType;
  required: boolean;
  minimum?: number;
  maximum?: number;
  /** Hides the field from scene input forms while retaining it in the input contract and workflow. */
  hidden?: boolean;
  placeholder?: string;
  options?: string[];
  optionPresetId?: string;
  defaultValue?: JsonValue;
  /** Renders a json array as a repeatable row form and validates every row against itemFields. */
  inputMode?: "object_array";
  itemFields?: WorkflowObjectArrayItemField[];
}

export interface WorkflowOptionPreset {
  id: string;
  name: string;
  options: string[];
}

export interface SceneVersion {
  publication?: { expectedRevision: string; draftContentHash: string };
  id: string;
  version: string;
  publishedAt: string;
  scene: SceneModule;
  workflow: WorkflowDefinition;
  optionPresets: WorkflowOptionPreset[];
}

export interface SceneVersionRecord {
  publishedVersionId: string | null;
  versions: SceneVersion[];
}

export interface WorkflowStepInput {
  key: string;
  label: string;
  sourceRef: string;
  valueSource?: WorkflowValueSource;
  literalValue?: string;
  literalType?: WorkflowVariableType;
  referenceType?: "image_list" | "video_list" | "audio_list";
  selection?: WorkflowMediaSelection;
}

export interface WorkflowStepOutput {
  key: string;
  label: string;
  description?: string;
  type: WorkflowVariableType;
}

export interface WorkflowStepDefinition {
  id: string;
  name: string;
  kind: WorkflowStepKind;
  capabilityId?: string;
  capabilityVersion?: string;
  capabilityConfig?: Record<string, JsonValue>;
  inputs: WorkflowStepInput[];
  outputs: WorkflowStepOutput[];
  promptTemplate: string;
  execution?: WorkflowExecutionConfig;
  comfyui?: ComfyUIWorkflowConfig;
  control?: WorkflowControlConfig;
  review?: { enabled: boolean; instruction?: string };
/** Runs only when the rules hold; a skipped step contributes null outputs downstream. */
  startCondition?: WorkflowStartCondition;
  fallback?: import("../server/domain/stepFallback.js").StepFallback;
  runCondition?: WorkflowRunCondition;
}

export interface ComfyUIBinding {
  mediaRole?: WorkflowMediaRole;
  key: string;
  label: string;
  direction: "input" | "output";
  nodeId: string;
  property: string;
  type: WorkflowVariableType;
  options?: string[];
  required?: boolean;
  sourceRef?: string;
  valueSource?: WorkflowValueSource;
  literalValue?: string;
  selection?: WorkflowMediaSelection;
  sourceInputFormat?: {
    type: WorkflowFieldType;
    required: boolean;
    options?: string[];
    optionPresetId?: string;
  };
  sourceOutputFormat?: {
    stepId: string;
    outputKey: string;
    type: WorkflowVariableType;
  };
}

export interface ComfyUIWorkflowConfig {
  workflowFile: string;
  bindings: ComfyUIBinding[];
  adapter?: string;
  h3LongVideo?: {
    planRef: string;
    promptRowsRef: string;
    referenceImagesRef: string;
    materialNoteRef?: string;
  };
}

export interface WorkflowOutputField {
  key: string;
  label: string;
  type: WorkflowVariableType;
  sourceRef: string;
  selection?: WorkflowMediaSelection;
}

export type WorkflowExecutionMode = "once" | "for_each";
export type WorkflowIterationErrorPolicy = "continue" | "stop";

export interface WorkflowExecutionConfig {
  mode: WorkflowExecutionMode;
  sourceRef?: string;
  onError?: WorkflowIterationErrorPolicy;
  maxConcurrency?: number;
  /** 并发取自已声明的 number 输入；留空表示不限制（仍受全局预算约束）。 */
  maxConcurrencyRef?: string;
  /** for_each 第 N 项完成后的循环内确认点（调度屏障）。 */
  reviewAfterItems?: number;
  /** for_each 单项瞬时失败的重试次数（0–3，默认0=只执行一次；重试会再次调用模型并可能计费）。 */
  itemRetries?: number;
  /** 首次重试等待秒数（整数0–60，默认5，指数退避、上限60）。 */
  itemRetryDelaySeconds?: number;
  carry?: { outputKey: string; initialSourceRef?: string };
}

export interface WorkflowDefinition {
  sceneId: SceneId;
  name: string;
  inputs: WorkflowInputField[];
  steps: WorkflowStepDefinition[];
  outputs: WorkflowOutputField[];
  execution?: Omit<WorkflowExecutionConfig, "carry">;
}

export interface WorkflowRunStepResult {
  warnings?: string[];
  fallbackStepId?: string;
  outcomeUnknown?: boolean;
  review?: { status: "pending" | "approved"; id: string; decidedAt?: string };
  reusedFromRunId?: string;
  replaced?: boolean;
  stepId: string;
  capabilityId?: string;
  capabilityVersion?: string;
  name: string;
  status: "running" | "completed" | "completed_with_errors" | "skipped" | "failed" | "cancelled";
  startedAt?: string;
  finishedAt?: string;
  durationMs?: number;
  message?: string;
  inputs?: Record<string, JsonValue>;
  inputLabels?: Record<string, string>;
  agentPrompt?: string;
  agentResponse?: string;
  outputs?: Record<string, JsonValue>;
  outputLabels?: Record<string, string>;
  outputTypes?: Record<string, string>;
  items?: WorkflowRunStepItemResult[];
}

export interface WorkflowRunStepItemResult {
  warnings?: string[];
  reusedFromRunId?: string;
  replaced?: boolean;
  stepSnapshot?: WorkflowStepDefinition;
  index: number;
  value: JsonValue;
  status: "running" | "completed" | "skipped" | "failed" | "cancelled";
  startedAt?: string;
  finishedAt?: string;
  durationMs?: number;
  inputs?: Record<string, JsonValue>;
  agentPrompt?: string;
  agentResponse?: string;
  outputs?: Record<string, JsonValue>;
  error?: string;
}

export interface WorkflowRunOutput {
  key: string;
  label: string;
  type: WorkflowVariableType;
  value: JsonValue;
}

export type WorkflowRunItemStatus = "running" | "completed" | "failed" | "cancelled";

export interface WorkflowRunItemResult {
  index: number;
  value: JsonValue;
  status: WorkflowRunItemStatus;
  steps: WorkflowRunStepResult[];
  outputs: WorkflowRunOutput[];
  error?: string;
}

export type WorkflowRunStatus = "waiting" | "queued" | "running" | "cancelling" | "completed" | "failed" | "cancelled" | "stale";

export interface WorkflowRunResult {
  runId: string;
  status: WorkflowRunStatus;
  steps: WorkflowRunStepResult[];
  outputs: WorkflowRunOutput[];
  items?: WorkflowRunItemResult[];
  error?: string;
  cancellationReason?: string;
  startedAt?: string;
  finishedAt?: string;
  durationMs?: number;
  archiveWarnings?: string[];
  pendingReview?: import("../server/domain/productionContracts").PendingReview;
  reviewHistory?: import("../server/domain/productionContracts").ReviewDecision[];
  feedbackHistory?: import("../server/domain/feedbackContracts.js").StepFeedbackRecord[];
  resumedFromRunId?: string;
  rerunFromRunId?: string;
  rerunPlan?: import("../server/domain/rerunContracts.js").RerunPlan;
  rerunRequest?: import("../server/domain/rerunContracts.js").RerunRequest;
  artifacts?: WorkflowRunArtifacts;
}

export interface WorkflowRunArtifacts {
  directory: string;
  inputs: string;
  workflow: string;
  runtime: string;
  output: string;
}

export interface WorkflowRunSubmitter {
  userId: string;
  username: string;
  displayName: string;
}

export interface WorkflowRunHistoryItem {
  ownerUserId?: string;
  submitter?: WorkflowRunSubmitter;
  createdAt?: string;
  runId: string;
  sceneId: SceneId;
  workflowName: string;
  runTitle?: string;
  status: WorkflowRunResult["status"];
  startedAt: string;
  finishedAt?: string;
  durationMs?: number;
  stepCount: number;
  outputCount: number;
  error?: string;
  artifacts: WorkflowRunArtifacts;
}

export interface WorkflowRunRecord extends WorkflowRunResult {
  ownerUserId?: string;
  submitter?: WorkflowRunSubmitter;
  sceneId: SceneId;
  workflowName: string;
  runTitle?: string;
  inputValues: Record<string, JsonValue>;
  workflow?: WorkflowDefinition;
  receipt?: import("../server/services/runDetailService.js").RunReceipt;
}

export interface ComfyUIWorkflowSummary {
  filename: string;
  size?: number;
  modified?: number;
}

export interface ComfyUIWorkflowNode {
  id: string;
  type: string;
  inputProperties: string[];
  outputProperties: string[];
}

export interface ComfyUIPropertyInfo {
  name: string;
  type: WorkflowVariableType;
  options?: string[];
  required?: boolean;
}

export interface ComfyUINodeInfo {
  type: string;
  inputs: ComfyUIPropertyInfo[];
  outputs: ComfyUIPropertyInfo[];
}

export interface ComfyUIWorkflowDetail {
  filename: string;
  format: "ui" | "api" | "unknown";
  converted?: boolean;
  nodes: ComfyUIWorkflowNode[];
}

/** Administrator-only structured log window and ops-log tail; never cached in localStorage.
 *  进程内窗口重启即清零，运维日志来自数据目录白名单文件；两者都只读。 */
export type { SystemLogPage, OpsLogPage, SystemLogEntry, SystemLogOpsLine, LogLevelName, LogOpsFile } from "../server/domain/systemLogContracts";

/** Administrator-only, system-wide scheduler configuration; never cached in localStorage. */
export interface TaskConcurrencySettings {
  format: "zane-studio.task-concurrency/v2";
  id: "task-concurrency";
  revision: number;
  /** GPU 步骤池同时执行上限（ComfyUI、Tela、Qwen3-TTS、视频后处理）；任务本身可同时推进。 */
  maxActiveGpuSteps: number;
  defaultMaxActiveGpuSteps: number;
  /** 通用步骤池同时执行上限（提示词、远程 LLM、HTTP、代码等非 GPU 步骤）。 */
  maxActiveGeneralSteps: number;
  defaultMaxActiveGeneralSteps: number;
  /** @deprecated 旧运行级别名，等同 maxActiveGpuSteps；现在表示步骤数，不是运行数。 */
  maxActiveRuns: number;
  /** @deprecated 旧运行级别名，等同 maxActiveGeneralSteps；现在表示步骤数，不是运行数。 */
  generalMaxActiveRuns: number;
  source: "environment" | "saved";
  scope: "system";
  applyPolicy: "immediate_without_interrupting_active_steps";
  /** activeRuns/queuedRuns/preparingRuns 是运行生命周期；*Steps 是步骤资源计数。旧字段为兼容别名。 */
  worker: {
    activeRuns: number; queuedRuns: number; preparingRuns: number;
    gpuActiveSteps: number; gpuQueuedSteps: number; generalActiveSteps: number; generalQueuedSteps: number;
    /** @deprecated 等同 activeRuns。 */
    active: number;
    /** @deprecated 等同 queuedRuns。 */
    queued: number;
    /** @deprecated 等同 preparingRuns。 */
    preparing: number;
    /** @deprecated 等同 gpuActiveSteps（步骤数，不是运行数）。 */
    comfyuiActive: number;
    /** @deprecated 等同 gpuQueuedSteps（步骤数，不是运行数）。 */
    comfyuiQueued: number;
    /** @deprecated 等同 generalActiveSteps（步骤数，不是运行数）。 */
    generalActive: number;
    /** @deprecated 等同 generalQueuedSteps（步骤数，不是运行数）。 */
    generalQueued: number;
  };
  nextAction: "update_with_revision";
}

/** Administrator-only direct model-provider registry; never cached in localStorage.
 *  密钥：apiKey 是页面上直接填写的**明文**密钥，明文保存在本机 SQLite（用户明确选择）；
 *  读接口永不回显明文，只给 credential 掩码。apiKeyEnv 是兼容回退的环境变量**名**。 */
export interface DirectLlmCredentialView {
  configured: boolean;
  source: "provider-apiKey" | "environment" | "unset";
  apiKeyMasked: string;
  lastFour: string;
  plaintextAtRest: boolean;
  notes: string;
}

export interface DirectLlmProvider {
  format: "zane-studio.direct-llm-provider/v1";
  providerId: string;
  name: string;
  protocol: "openai-chat" | "anthropic";
  baseUrl: string;
  apiKeyEnv: string;
  hasApiKey: boolean;
  credential: DirectLlmCredentialView;
  models: string[];
  modelsFetchedAt: string | null;
  enabled: boolean;
  revision: number;
  origin: "saved" | "legacy-singleton" | "environment";
  reservedDefault: boolean;
  configured: boolean;
  hasModels: boolean;
  secretStorage: "local_sqlite_plaintext";
  apiKeyEnvPattern: string;
  providerIdPattern: string;
  scope: "system";
  appliesTo: "core.llm";
  request: {
    method: "POST";
    endpointSuffix: string;
    modelsEndpointSuffix: "/models";
    authentication: string;
    retries: 0;
    timeoutSource: "workflowTimeoutMinutes";
  };
  nextAction: "update_with_revision";
}

export interface DirectLlmProviderList {
  format: "zane-studio.direct-llm-provider-list/v1";
  revision: string;
  total: number;
  providers: DirectLlmProvider[];
  hasMore: boolean;
  nextCursor?: string;
  protocols: Array<"openai-chat" | "anthropic">;
  providerIdPattern: string;
  apiKeyEnvPattern: string;
  apiKeyMaxLength: number;
  reservedDefaultProviderId: string;
  secretStorage: "local_sqlite_plaintext";
  secretStorageNotice: string;
  nextAction: "create_or_update_provider_with_revision";
}

export interface DirectLlmModelQuery {
  format: "zane-studio.direct-llm-models/v1";
  providerId: string;
  revision: number;
  fetched: string[];
  added: string[];
  models: string[];
  modelsFetchedAt: string;
  nextAction: "use_model_ids_in_step_or_provider";
}

export interface DirectLlmProviderDeletion {
  providerId: string;
  deleted: boolean;
  nextAction: "list_direct_llm_providers";
}

/** System MCP service registry (Streamable HTTP). 只保存 URL 与可选 tokenEnv 的**变量名**，
 *  令牌值永不返回；工具目录是最近一次成功发现的缓存。 */
export interface McpTool {
  name: string;
  title?: string;
  description?: string;
  inputSchema?: Record<string, unknown>;
  annotations?: { readOnlyHint?: boolean; destructiveHint?: boolean; idempotentHint?: boolean; openWorldHint?: boolean };
}

export interface McpServer {
  format: "zane-studio.mcp-server/v1";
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
  transport: "streamable-http";
  protocolVersion: string;
  nextAction: "discover_tools_or_update_with_revision";
}

export interface McpServerList {
  format: "zane-studio.mcp-server-list/v1";
  revision: string;
  total: number;
  servers: McpServer[];
  hasMore: boolean;
  nextCursor?: string;
  transport: "streamable-http";
  protocolVersion: string;
  maxTools: number;
  nextAction: "create_or_update_server_then_discover_tools";
}

export interface McpToolDiscovery {
  format: "zane-studio.mcp-tool-discovery/v1";
  serverId: string;
  revision: number;
  tools: McpTool[];
  toolsFetchedAt: string;
  protocolVersion: string;
  nextAction: "use_tool_name_in_step";
}

export interface McpServerDeletion {
  serverId: string;
  deleted: boolean;
  nextAction: "list_mcp_servers";
}

export interface McpServerInput {
  revision: number;
  name: string;
  url: string;
  tokenEnv?: string;
  enabled: boolean;
}

/** 更新请求体。**apiKey 是三态**：省略=保持已保存的密钥、空串=清除、非空=替换；
 *  models 省略表示保持现有模型列表。 */
export interface DirectLlmProviderInput {
  revision: number;
  name: string;
  protocol: DirectLlmProvider["protocol"];
  baseUrl: string;
  apiKey?: string;
  apiKeyEnv?: string;
  models?: string[];
  enabled: boolean;
}

/** Administrator-only controlled local export root; never cached in localStorage.
 *  空 root 表示能力关闭。只有 core.code 步骤可选使用，且写盘由宿主在沙箱之外完成。 */
export interface LocalExportSettings {
  format: "zane-studio.local-export/v1";
  id: "local-export";
  revision: number;
  root: string;
  source: "environment" | "saved" | "unset";
  configured: boolean;
  enabled: boolean;
  scope: "system";
  appliesTo: "core.code.localExport";
  conflictPolicies: string[];
  limits: { files: number; fileBytes: number; totalBytes: number };
  nextAction: "update_with_revision";
}

/** Administrator-only run-event notification webhook. The URL usually carries a platform
 *  token, so the server only ever returns `urlMasked`; never cached in localStorage. */
export interface NotificationWebhookSettings {
  format: "zane-studio.notification-webhook/v1";
  id: "notification-webhook";
  revision: number;
  enabled: boolean;
  configured: boolean;
  hasUrl: boolean;
  urlMasked: string;
  webhookFormat: "discord" | "slack" | "feishu" | "generic";
  events: string[];
  supportedEvents: string[];
  formats: Array<{ id: "discord" | "slack" | "feishu" | "generic"; label: string; maxChars: number }>;
  aggregateSeconds: number;
  scope: "system";
  limits: { eventsPerMessage: number; minAggregateSeconds: number; maxAggregateSeconds: number; maxPendingEvents: number; messageChars: number };
  delivery: {
    pendingEvents: number;
    deliveredMessages: number;
    deliveredEvents: number;
    failedMessages: number;
    droppedEvents: number;
    lastAttemptAt?: string;
    lastSuccessAt?: string;
    lastError?: string;
  };
  storageNotice: string;
  nextAction: "update_with_revision" | "test_notification_webhook";
}

export interface NotificationWebhookTestResult {
  format: "zane-studio.notification-webhook/v1";
  id: "notification-webhook";
  attempted: boolean;
  sent: boolean;
  status: number;
  urlMasked: string;
  attemptedAt: string;
  error?: string;
  nextAction: "update_with_revision" | "get_notification_webhook";
}
