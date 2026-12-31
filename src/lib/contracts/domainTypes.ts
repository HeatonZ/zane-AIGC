/**
 * Pure browser DTO definitions replacing legacy type-only cross-directory imports across `src/`.
 * Zero Zod, zero Node built-ins, zero server modules.
 */
import type { WorkflowMediaRole } from "./workflowMediaRoles";
import type { ConditionExpression } from "./stepFallback";

export type { WorkflowMediaRole, ConditionExpression };

// ---- Rerun & Review Contracts ----
export interface StepEdit {
  stepId: string;
  itemIndex?: number;
  promptTemplate?: string;
  capabilityConfig?: Record<string, unknown>;
  inputs?: Array<{ key: string; source: "reference" | "literal"; ref?: string; literal?: unknown; literalType?: string; required?: boolean; optional?: boolean }>;
  comfyui?: { workflow: string; bindings: Array<{ direction: "input" | "output"; nodeId: string; propertyName: string; type: string; key: string; target?: string; source?: "reference" | "literal"; ref?: string; literal?: unknown; required?: boolean; optional?: boolean; sourceInputFormat?: "image" | "audio" | "video" }> };
}

export interface OutputEdit {
  stepId: string;
  itemIndex?: number;
  outputs: Record<string, unknown>;
}

export interface RerunRequest {
  inputOverrides?: Record<string, unknown>;
  stepOverrides?: StepEdit[];
  outputOverrides?: OutputEdit[];
  rerunSteps?: Array<{ stepId: string; itemIndexes?: number[] }>;
}

export interface RerunPlanStep {
  stepId: string;
  name: string;
  action: "reuse" | "run" | "replace";
  reason: string;
  runItemIndexes?: number[];
  reuseItemIndexes?: number[];
}

export interface RerunPlan {
  sourceRunId: string;
  steps: RerunPlanStep[];
  changedInputKeys: string[];
}

export interface StepFeedback {
  stepId: string;
  itemIndex?: number;
  message: string;
}

export interface StepFeedbackRecord extends StepFeedback {
  id: string;
  sourceRunId: string;
  createdAt: string;
  originalOutputs: Record<string, unknown>;
  sourceValue?: unknown;
  originalItems?: Array<{ index: number; value: unknown; outputs: Record<string, unknown> }>;
}

export interface PendingReview {
  id: string;
  stepId: string;
  name: string;
  createdAt: string;
  instruction?: string;
  scope?: "step" | "batch_items";
  afterItems?: number;
}

export interface ReviewDecision {
  reviewId: string;
  stepId: string;
  action: "approve" | "redo";
  at: string;
  actorId?: string;
  feedback?: string;
  feedbackId?: string;
  originalOutputs?: Record<string, unknown>;
  editedOutputs?: Record<string, unknown>;
}

// ---- Production, Asset Library, Clips, Media Export ----
export type AssetKind = "image" | "video" | "audio" | "other";
export type AssetCategory = "character" | "scene" | "prop" | "voice" | "material";

export interface AssetSource {
  runId: string;
  stepId?: string;
  itemIndex?: number;
  outputKey: string;
  mediaIndex: number;
}

export interface AssetVersion {
  version: number;
  createdAt: string;
  sha256: string;
  bytes: number;
  filename: string;
  originalName: string;
  source?: AssetSource;
  parameters?: Record<string, unknown>;
}

export interface AssetRecord {
  ownerUserId?: string;
  id: string;
  revision: number;
  name: string;
  category: AssetCategory;
  kind: AssetKind;
  description?: string;
  group: string;
  tags: string[];
  project?: string;
  createdAt: string;
  updatedAt: string;
  archivedAt?: string;
  currentVersion: number;
  versions: AssetVersion[];
}

export interface AssetReference {
  assetId: string;
  assetVersion: number;
  previewUrl?: string;
  assetName?: string;
}

export type AssetSummary = Omit<AssetRecord, "versions" | "description"> & {
  description: string;
  versionCount: number;
  versionsOmitted: true;
};

export type AssetVersionSummary = Omit<AssetVersion, "parameters" | "filename"> & {
  parametersOmitted: boolean;
  reference: AssetReference;
};

export interface AssetPage {
  schemaVersion: 1;
  catalogRevision: string;
  assets: AssetSummary[];
  total: number;
  hasMore: boolean;
  nextCursor?: string;
  nextAction: "get_asset";
}

export interface AssetEnvelope {
  asset: AssetSummary;
  reference: AssetReference;
  nextAction: "save_reference_or_list_asset_versions";
}

export interface AssetVersionPage {
  schemaVersion: 1;
  assetId: string;
  revision: number;
  versions: AssetVersionSummary[];
  total: number;
  hasMore: boolean;
  nextCursor?: string;
  nextAction: "get_asset_version";
}

export interface AssetVersionEnvelope {
  assetId: string;
  revision: number;
  version: AssetVersionSummary;
  parameters?: {
    encoding: "json";
    totalChars: number;
    offset: number;
    text: string;
    hasMore: boolean;
    nextOffset?: number;
  };
  nextAction: "save_reference_or_read_parameters";
}

export interface ClipChoice {
  shotId: string;
  source: AssetSource;
  assetId?: string;
  assetVersion?: number;
}

export interface ClipSelection {
  id: string;
  revision: number;
  name: string;
  sourceRunId: string;
  sceneId: string;
  generationStepId: string;
  outputKey: string;
  createdAt: string;
  updatedAt: string;
  shots: Array<{ shotId: string; index: number; value: unknown; choice?: ClipChoice }>;
  lastRunId?: string;
}

export interface ClipCandidate {
  source: AssetSource;
  previewUrl: string;
  runTitle: string;
  createdAt: string;
}

export interface RunMediaExport {
  schemaVersion: 1;
  runId: string;
  outputKey: string;
  stepId?: string;
  itemIndex?: number;
  revision: string;
  incomplete: boolean;
  fileCount: number;
  totalBytes: number;
  downloadUrl: string;
  nextAction: "download_archive";
}

// ---- Review Workbench & Package Presentation ----
export const REVIEW_WORKBENCH_ACTION_IDS = [
  "review.approve",
  "review.reject",
  "review.skip",
  "review.edit",
  "rules.save",
  "task.start",
  "task.pause",
  "task.once",
  "feedback.import",
  "feedback.evaluate",
] as const;

export type ReviewWorkbenchActionId = typeof REVIEW_WORKBENCH_ACTION_IDS[number];

export type ReviewWorkbenchFieldSource =
  | { key: string; source: "item"; from: string }
  | { key: string; source: "user"; label?: string; type?: "text" | "textarea" | "number" | "boolean"; required?: boolean; maxLength?: number };

export type ReviewWorkbenchDetailField = "body" | "context" | "url" | "candidates";

export interface ReviewWorkbenchLifecycle {
  actionId: "task.tick";
  intervalMs: number;
  maxRounds?: number;
  fixedInputs?: Record<string, string | number | boolean>;
}

export interface ReviewWorkbenchAction {
  id: ReviewWorkbenchActionId;
  label: string;
  runAction: string;
  fixed?: Record<string, string | number | boolean>;
  fields?: ReviewWorkbenchFieldSource[];
}

export interface ReviewWorkbenchContract {
  stateKey: string;
  private?: boolean;
  listPath?: string;
  itemFields?: { id?: string; title?: string; status?: string } & Partial<Record<ReviewWorkbenchDetailField, string>>;
  task?: { path: string; statusField: string; fields?: string[]; lifecycle?: ReviewWorkbenchLifecycle };
  rules?: { path: string; inputKey: string; label?: string; valueField?: string };
  actions: ReviewWorkbenchAction[];
}

export interface PackagePresentationTheme {
  accent?: string;
  accentSoft?: string;
  heroFrom?: string;
  heroTo?: string;
  dark?: boolean;
  surface?: "light" | "dark";
}

export type PackagePageAction = "form" | "results";

export type PackagePageBlock =
  | { type: "hero"; eyebrow?: string; headline?: string; subline?: string; align?: "left" | "center"; showcase?: Array<{ url: string; caption?: string }>; actions?: Array<{ label: string; action: PackagePageAction }> }
  | { type: "features"; title?: string; subtitle?: string; items: Array<{ title: string; detail?: string; badge?: string }> }
  | { type: "gallery"; title?: string; subtitle?: string; columns?: 2 | 3 | 4; items: Array<{ url: string; caption?: string }> }
  | { type: "steps"; title?: string; subtitle?: string; items: Array<{ title: string; detail?: string }> }
  | { type: "text"; title?: string; subtitle?: string; body: string; align?: "left" | "center" }
  | { type: "form"; title?: string; subtitle?: string; submitLabel?: string; note?: string }
  | { type: "results"; title?: string; subtitle?: string; emptyHint?: string }
  | { type: "faq"; title?: string; subtitle?: string; items: Array<{ question: string; answer: string }> }
  | { type: "cta"; headline: string; subline?: string; label?: string; action?: PackagePageAction };

export interface PackagePresentation {
  theme?: PackagePresentationTheme;
  hero?: { eyebrow?: string; headline?: string; subline?: string; showcase?: Array<{ url: string; caption?: string }> };
  highlights?: Array<{ title: string; detail?: string }>;
  promptIdeas?: Array<{ label: string; value: string; inputKey?: string }>;
  presets?: Array<{ label: string; description?: string; values: Record<string, unknown> }>;
  resultLabels?: { sectionTitle?: string; emptyHint?: string; cta?: string };
  layout?: "page" | "workspace";
  workspace?: {
    badge?: string;
    title?: string;
    subtitle?: string;
    resultTitle?: string;
    emptyHint?: string;
    history?: boolean;
    historyPlacement?: "bottom" | "rail";
    historyTitle?: string;
    showQuickStarts?: boolean;
    /** 分步动作工作流：按阶段分组展示中文动作按钮，并仅显示当前动作所需字段 + 折叠高级选项。 */
    actionStages?: WorkspaceActionStage[];
    /** UGC 带货专用工作台：人物管理、商品管理（含提交出片、BGM 管理、字幕管理、运行历史）。 */
    ugcStudio?: { stateKey?: string };
    stateSummary?: { title?: string; format?: "list" | "text"; stateKey?: string };
    multiTurn?: {
      stateKey: string;
      identityFields: string[];
      createFields: string[];
      /** 声明了 seriesFields 时启用「先建剧（全局设定只配一次）→ 再在剧下建集」三层工作流。 */
      seriesFields?: string[];
      /** 在已有剧下新建集时只需填写的字段（如 episode_no、idea）。 */
      episodeCreateFields?: string[];
      seriesAction?: string;
      seriesUpdateAction?: string;
      segmentFields: string[];
      results?: { keyField: string; statusField: string; runIdField: string; outputsField: string };
      stageActions?: MultiTurnStageAction[];
    };
    reviewWorkbench?: ReviewWorkbenchContract;
  };
  page?: PackagePageBlock[];
  navLabel?: string;
  footer?: { text?: string; links?: Array<{ label: string; href: string }> };
}
export interface WorkspaceActionItem {
  action: string;
  label: string;
  hint?: string;
  costHint?: string;
  cta?: string;
  fields: string[];
  advancedFields?: string[];
}

export interface WorkspaceActionStage {
  id: string;
  label: string;
  actions: WorkspaceActionItem[];
}

export interface MultiTurnStageAction {
  action: string;
  label: string;
  description?: string;
  scope: "wizard" | "episode" | "segment";
  stateField?: string;
  inputFields?: string[];
  /** 在分集步骤卡上显示本步骤提交的可选输入。未声明时保持精简卡片。 */
  showInputFields?: boolean;
  requiresCompletedSegment?: boolean;
}


// ---- Access & Business Run Projections ----
export interface UserAccount {
  id: string;
  revision: number;
  username: string;
  displayName: string;
  role: "admin" | "user";
  enabled: boolean;
  sceneIds: string[];
  packageIds?: string[];
  createdAt: string;
  updatedAt: string;
}

export interface BusinessInputProjection {
  key: string;
  label: string;
  type: string;
  required: boolean;
  minimum?: number;
  maximum?: number;
  present: boolean;
  value?: unknown;
  valueOmitted?: boolean;
  omissionReason?: string;
  nextAction?: string;
  valueBytes: number;
  valuePage: {
    kind: string;
    total: number;
    offset: number;
    count: number;
    pageSize: number;
    complete: boolean;
    hasMore: boolean;
    nextValueOffset?: number;
  };
}

export interface BusinessInputPage {
  runId: string;
  revision: string;
  projection: "business";
  snapshot: "recorded_run";
  inputs: BusinessInputProjection[];
  total: number;
  hasMore: boolean;
  nextCursor?: string;
  nextAction: string;
}

export interface RunReceipt {
  format: string;
  runId: string;
  access: "owner" | "operator";
  projection: "run_receipt";
  snapshot: {
    sceneId: string;
    versionId: string | null;
    version: string | null;
    publishedAt: string | null;
    source: "recorded_published_snapshot" | "historical_snapshot_unknown";
    note?: string;
  };
  status: string;
  nextAction: string;
  startedAt?: string;
  inputs: {
    total: number;
    fields: Array<{
      key: string;
      label: string;
      type: string;
      required: boolean;
      present: boolean;
      valueOmitted: true;
      fixedAssetCount: number;
      unknownAssetReference?: true;
    }>;
    fieldsOmitted: number;
    nextAction: string;
  };
  fixedAssets: {
    references: Array<{
      assetId: string;
      assetVersion: number;
      assetName?: string;
      source: { origin: "recorded_input_field" | "recorded_input_extra_key"; fieldKey: string; fieldLabel?: string };
    }>;
    referencesFound: number;
    referencesOmitted: number;
    unknownFields: Array<{ fieldKey: string; reason: "legacy_or_runtime_locator_omitted" }>;
    verification: string;
  };
  artifacts: {
    finalOutputs: {
      available: boolean;
      count: number;
      selector: { tool: string; outputKeys: Array<{ key: string; type: string; label: string; media: boolean }>; omitted: number };
      revision: { source: string; semantics: string };
    };
    stepResults: {
      available: boolean;
      count: number;
      selector: { tool: string; steps: Array<{ stepId: string; status: string; outputCount: number; itemCount: number; hasMediaOutput?: boolean; hasItemMediaOutput?: boolean }>; omitted: number };
      revision: { source: string; semantics: string };
    };
    mediaExport: {
      available: boolean;
      state: string;
      selector: { tool: string; candidates: Array<{ outputKey: string; stepId?: string; itemIndex?: number }>; omitted: number };
      revision: { source: string; semantics: string };
    };
    imagePreview: {
      available: boolean;
      selector: { tool: string; candidates: Array<{ outputKey: string; stepId?: string; itemIndex?: number }>; requiresRevisionFrom: string };
      revision: { source: string; semantics: string };
    };
  };
  reuse: {
    state: string;
    sources: Array<{ kind: "resume" | "rerun" | "step_reuse" | "item_reuse"; runId: string; evidence: string; stepId?: string; itemIndex?: number }>;
    sourcesOmitted: number;
  };
  quality: {
    spec: { state: string };
    content: { state: string };
    delivery: { state: string };
    overall: string;
  } & Record<string, unknown>;
  revision: string;
}

export interface BusinessRun {
  runId: string;
  sceneId: string;
  workflowName: string;
  versionId?: string;
  version?: string;
  publishedAt?: string;
  runTitle?: string;
  status: string;
  createdAt: string;
  startedAt?: string;
  queueDurationMs?: number;
  finishedAt?: string;
  totalDurationMs?: number;
  steps: Array<{
    stepId: string;
    order: number;
    name: string;
    status: string;
    startedAt?: string;
    durationMs?: number;
    inputCount: number;
    outputCount: number;
    expectedOutputCount: number;
    warningCount?: number;
    itemProgress?: Record<string, number>;
    reviewStatus?: string;
    reused: boolean;
    replaced: boolean;
  }>;
  progress: Record<string, number> & { settled: number };
  pendingReview?: PendingReview;
  error?: string;
  inputCount: number;
  outputCount: number;
  expectedOutputCount: number;
  reviewCount: number;
  projection: "business";
  nextAction: string;
  receipt: RunReceipt;
  revision: string;
}

// ---- ComfyUI, System Logs, Concurrency, Direct LLM, MCP, Local Export, Webhooks ----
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

export type LogLevelName = "info" | "warn" | "error";
export type LogOpsFile =
  | "watchdog.log"
  | "watchdog-server.log"
  | "server.stdout.log"
  | "server.stderr.log"
  | "zane-server.stdout.log"
  | "zane-server.stderr.log";

export interface SystemLogEntry {
  sequence: number;
  time: string;
  level: LogLevelName;
  event: string;
  fields: Record<string, unknown>;
  truncated?: boolean;
}

export interface SystemLogOpsLine {
  lineNumber: number;
  text: string;
  truncated?: boolean;
}

/**
 * PostgreSQL `system_logs` is authoritative; the process ring is only the
 * not-yet-persisted window and the read fallback. `source` says which one answered:
 * "database" = durable rows, "process" = this process' in-memory ring only.
 */
export interface SystemLogPage {
  schemaVersion: 1;
  source: "process" | "database";
  revision: string;
  entries: SystemLogEntry[];
  total: number;
  hasMore: boolean;
  nextCursor?: string;
  buffer: {
    capacity: number;
    size: number;
    dropped: number;
    retainedFromSequence: number;
  };
  levelsAvailable: LogLevelName[];
  nextAction: "read_ops_log_or_narrow_filter";
  /** True only when the rows on this page came from `system_logs`. */
  persisted: boolean;
  /** Records the writer has accepted but not committed yet. */
  pending: number;
  /** Records evicted before they could be committed (buffer or queue overflow). */
  dropped: number;
  /** Rows removed by the retention/row-cap purge. */
  purged: number;
  /** True when the writer is degraded, so `pending` may not drain. */
  fallback: boolean;
  /** Why the database could not answer, e.g. "database_not_configured". */
  readFailure?: string | null;
}

export interface OpsLogPage {
  schemaVersion: 1;
  source: "ops";
  file: LogOpsFile;
  lines: SystemLogOpsLine[];
  totalLines: number;
  tailLines: number;
  scannedWholeFile: boolean;
  scannedBytes: number;
  complete: boolean;
  available: LogOpsFile[];
  missing: boolean;
  truncated: boolean;
  nextAction: "read_process_buffer_or_narrow_filter";
}

export interface TaskConcurrencySettings {
  format: "zane-studio.task-concurrency/v2";
  id: "task-concurrency";
  revision: number;
  maxActiveGpuSteps: number;
  defaultMaxActiveGpuSteps: number;
  maxActiveGeneralSteps: number;
  defaultMaxActiveGeneralSteps: number;
  maxActiveRuns: number;
  generalMaxActiveRuns: number;
  source: "environment" | "saved";
  scope: "system";
  applyPolicy: "immediate_without_interrupting_active_steps";
  worker: {
    activeRuns: number;
    queuedRuns: number;
    preparingRuns: number;
    gpuActiveSteps: number;
    gpuQueuedSteps: number;
    generalActiveSteps: number;
    generalQueuedSteps: number;
    active: number;
    queued: number;
    preparing: number;
    comfyuiActive: number;
    comfyuiQueued: number;
    generalActive: number;
    generalQueued: number;
  };
  nextAction: "update_with_revision";
}

export type DirectLlmProtocol = "openai-chat" | "anthropic";
export type DirectLlmCredentialSource = "provider-apiKey" | "environment" | "unset";

export interface DirectLlmCredentialView {
  configured: boolean;
  source: DirectLlmCredentialSource;
  apiKeyMasked: string;
  lastFour: string;
  plaintextAtRest: boolean;
  notes: string;
}

export interface DirectLlmProvider {
  format: string;
  providerId: string;
  name: string;
  protocol: DirectLlmProtocol;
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
  secretStorage: "server_database_plaintext";
  apiKeyEnvPattern: string;
  providerIdPattern: string;
  scope: "system";
  appliesTo: "core.llm";
  request: {
    method: "POST";
    endpointSuffix: string;
    modelsEndpointSuffix: string;
    authentication: string;
    retries: 0;
    timeoutSource: "workflowTimeoutMinutes";
  };
  nextAction: "update_with_revision";
}

export interface DirectLlmProviderList {
  format: string;
  revision: string;
  total: number;
  providers: DirectLlmProvider[];
  hasMore: boolean;
  nextCursor?: string;
  protocols: DirectLlmProtocol[];
  providerIdPattern: string;
  apiKeyEnvPattern: string;
  apiKeyMaxLength: number;
  reservedDefaultProviderId: string;
  secretStorage: "server_database_plaintext";
  secretStorageNotice: string;
  nextAction: "create_or_update_provider_with_revision";
}

export interface DirectLlmModelQuery {
  format: string;
  providerId: string;
  revision: number;
  fetched: string[];
  added: string[];
  models: string[];
  modelsFetchedAt: string;
  nextAction: "use_model_ids_in_step_or_provider";
}

export interface McpToolAnnotations {
  readOnlyHint?: boolean;
  destructiveHint?: boolean;
  idempotentHint?: boolean;
  openWorldHint?: boolean;
}

export interface McpTool {
  name: string;
  title?: string;
  description?: string;
  inputSchema?: Record<string, unknown>;
  annotations?: McpToolAnnotations;
}

export interface McpServer {
  format: string;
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
  transport: string;
  protocolVersion: string;
  nextAction: "discover_tools_or_update_with_revision";
}

export interface McpServerList {
  format: string;
  revision: string;
  total: number;
  servers: McpServer[];
  hasMore: boolean;
  nextCursor?: string;
  transport: string;
  protocolVersion: string;
  maxTools: number;
  nextAction: "create_or_update_server_then_discover_tools";
}

export interface McpToolDiscovery {
  format: string;
  serverId: string;
  revision: number;
  tools: McpTool[];
  toolsFetchedAt: string;
  protocolVersion: string;
  nextAction: "use_tool_name_in_step";
}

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
  limits: {
    files: number;
    fileBytes: number;
    totalBytes: number;
  };
  nextAction: "update_with_revision";
}

export interface NotificationWebhookSettings {
  format: string;
  id: string;
  revision: number;
  enabled: boolean;
  urlMasked: string;
  configured: boolean;
  hasUrl: boolean;
  webhookFormat: "discord" | "slack" | "feishu" | "generic";
  events: string[];
  supportedEvents: string[];
  formats: Array<{
    id: "discord" | "slack" | "feishu" | "generic";
    label: string;
    maxChars: number;
  }>;
  aggregateSeconds: number;
  scope: "system";
  limits: {
    eventsPerMessage: number;
    minAggregateSeconds: number;
    maxAggregateSeconds: number;
    maxPendingEvents: number;
    messageChars: number;
  };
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
  format: string;
  id: string;
  attempted: boolean;
  sent: boolean;
  status: number;
  urlMasked: string;
  attemptedAt: string;
  error?: string;
  nextAction: "update_with_revision" | "get_notification_webhook";
}
