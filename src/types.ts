import type { ComfyUIWorkflowNode } from "../server/domain/types.js";
import type { DirectLlmProvider } from "../server/domain/directLlm.js";
import type * as Registry from "../server/domain/mcpConnections.js";
import type { LocalExportSettings as LocalExportView } from "../server/domain/localExport.js";
import type { NotificationWebhookSettings as WebhookView } from "../server/domain/notificationWebhook.js";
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

export type { ComfyUIWorkflowSummary } from "../server/domain/types.js";

export type { ComfyUIWorkflowNode };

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
export type { TaskConcurrencySettings } from "../server/domain/taskConcurrencyContracts.js";

/** Administrator-only direct model-provider registry; never cached in localStorage.
 *  密钥：apiKey 是页面上直接填写的**明文**密钥，明文保存在本机 SQLite（用户明确选择）；
 *  读接口永不回显明文，只给 credential 掩码。apiKeyEnv 是兼容回退的环境变量**名**。 */
export type { DirectLlmCredentialView, DirectLlmModelQuery, DirectLlmProviderList } from "../server/domain/directLlm.js";

export type { DirectLlmProvider };

export interface DirectLlmProviderDeletion {
  providerId: string;
  deleted: boolean;
  nextAction: "list_direct_llm_providers";
}

/** System MCP service registry (Streamable HTTP). 只保存 URL 与可选 tokenEnv 的**变量名**，
 *  令牌值永不返回；工具目录是最近一次成功发现的缓存。 */
export interface McpTool extends Omit<Registry.McpTool, "inputSchema"> {
  // The editor also holds unvalidated JSON drafts; do not narrow them to the server's JSONType.
  inputSchema?: Record<string, unknown>;
}

export interface McpServer extends Omit<Registry.McpServerView, "tools"> {
  tools: McpTool[];
}

export interface McpServerList extends Omit<Registry.McpServerList, "servers"> {
  servers: McpServer[];
}

export interface McpToolDiscovery extends Omit<Registry.McpToolDiscovery, "tools"> {
  tools: McpTool[];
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
export interface LocalExportSettings extends Omit<LocalExportView, "conflictPolicies"> {
  conflictPolicies: string[];
}

/** Administrator-only run-event notification webhook. The URL usually carries a platform
 *  token, so the server only ever returns `urlMasked`; never cached in localStorage. */
export interface NotificationWebhookSettings extends Omit<WebhookView, "events" | "supportedEvents"> {
  events: string[];
  supportedEvents: string[];
}

export type { NotificationWebhookTestResult } from "../server/domain/notificationWebhook.js";
