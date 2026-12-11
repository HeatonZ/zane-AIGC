import { TaskConcurrencyService } from "./services/taskConcurrencyService.js";
import { createTaskConcurrencyRouter } from "./api/taskConcurrencyRoutes.js";
import { NotificationWebhookService } from "./services/notificationWebhookService.js";
import { RunSubscriptionService } from "./services/runSubscriptionService.js";
import { createNotificationWebhookRouter } from "./api/notificationWebhookRoutes.js";
import { LocalExportService } from "./services/localExportSettings.js";
import { DirectLlmService } from "./services/directLlmService.js";
import { createDirectLlmRouter } from "./api/directLlmRoutes.js";
import { McpConnectionService } from "./services/mcpConnectionService.js";
import { createMcpRouter } from "./api/mcpRoutes.js";
import { createMcpHttpRouter } from "./mcp/http.js";
import { createLocalExportRouter } from "./api/localExportRoutes.js";
import { createLocalMediaRouter } from "./api/localMediaRoutes.js";
import { createRunMediaExportRouter } from "./api/runMediaExportRoutes.js";
import { RunMediaExportService } from "./services/runMediaExportService.js";
import { createWorkbenchUpdateRouter } from "./api/workbenchUpdateRoutes.js";
import { createMetricsRouter } from "./api/metricsRoutes.js";
import { createSystemLogRouter } from "./api/systemLogRoutes.js";
import { createBottleneckRouter } from "./api/bottleneckRoutes.js";
import { BottleneckService } from "./services/bottleneckService.js";
import { SystemLogService } from "./services/systemLogService.js";
import { createQualityRouter } from "./api/qualityRoutes.js";
import { RunQualityService } from "./services/runQualityService.js";
import { systemLogBuffer } from "./observability/logger.js";
import { RunMetricsTracker } from "./services/runMetricsTracker.js";
import { createHealthRouter, createWorkspaceRouter, createFilesRouter, createSettingsRouter, createComfyuiRouter, createIntegrationRouter } from "./api/systemRoutes.js";
import { ProductionLifecycle } from "./runtime/productionLifecycle.js";
import { localBackendUrl, publishMcpGeneration } from "./runtime/mcpReload.js";
import { AI_CONTRACT_VERSION } from "./ai/operations.js";
import { AccessService, runSubmitter } from "./services/accessService.js";
import { UserPortalService } from "./services/userPortalService.js";
import { createAuthRouter, createAccessRouter } from "./api/accessRoutes.js";
import { createPackageRouter } from "./api/packageRoutes.js";
import { PackageService } from "./services/packageService.js";
import { PackageCatalogueService } from "./services/packageCatalogueService.js";
import { CodeScenePackageService } from "./services/codeScenePackageService.js";
import { PackageReviewWorkbenchService } from "./services/packageReviewWorkbenchService.js";
import { CdkLoginService } from "./services/cdkLoginService.js";
import { createAiRouter } from "./api/aiRoutes.js";
import { appendVary, createCompressionMiddleware } from "./api/compression.js";
import { buildStaticAssetIndex, createStaticAssetMiddleware, isImmutableAsset } from "./api/staticAssets.js";
import { AiSceneService } from "./services/aiSceneService.js";
import { ClipSelectionService } from "./services/clipSelectionService.js";
import { createClipSelectionRouter } from "./api/clipSelectionRoutes.js";
import { AssetService } from "./services/assetService.js";
import { createAssetRouter } from "./api/assetRoutes.js";
import { createCommercePackRouter } from "./api/commercePackRoutes.js";
import { createMediaRouter } from "./api/mediaRoutes.js";
import { SqliteStore } from "./storage/sqliteStore.js";
import { WorkspaceService } from "./services/workspaceService.js";
import { RunService } from "./services/runService.js";
import { loadCapabilityPackages } from "./capabilities/loadPackages.js";
import { createCapabilityRouter } from "./api/capabilityRoutes.js";
import { createRunRouter } from "./api/runRoutes.js";
import { log } from "./observability/logger.js";
import { comfyuiMaxConcurrency, databaseFile, maxActiveGpuSteps, maxActiveGeneralSteps, shutdownTimeoutMs, localExportRoot, directLlmEnvironment, runSubscriptionRouteConfig } from "./config.js";
import type { SavedSettings } from "./domain/types.js";
import { resolveIterationConcurrency } from "./domain/iterationConcurrency.js";
import { normalizeWorkflowTimeoutMinutes, workflowTimeoutMs, isProduction, port, host, localDirectory, settingsFile, distDirectory, defaults, workspaceFile } from "./config.js";
import { evaluateCondition } from "./execution/controlCondition.js";
import { runComfyUIStep } from "./execution/comfyStep.js";
import { runLlmStep } from "./execution/llmStep.js";
import { ResourceQueues } from "./execution/resourceQueue.js";
import express from "express";
import { randomUUID } from "node:crypto";
import { readFile, stat } from "node:fs/promises";
import path from "node:path";

import { createPublicUserApp, publicEntryGuard, validatePublicListener } from "./security/publicEntry.js";
import { createErrorHandler, redactErrorText } from "./security/errorHandler.js";
import { executeThirdPartyJsonRequest } from "./execution/thirdPartyJsonRequest.js";
import { LoginLimiter } from "./security/loginLimiter.js";
import { publicUserPort, publicUserHost, loginLimitOptions, trustProxySetting, allowLanIngress, maxActiveRunsPerUser, selfSignupEnabled, signupGrantCredits } from "./config.js";
import { CreditService } from "./services/creditService.js";
import { TelaService } from "./services/telaService.js";
import { createTelaRouter } from "./api/telaRoutes.js";
import { executeTelaStep } from "./execution/telaStep.js";
import { TelaServeManager } from "./execution/telaServe.js";
import { TelaGpuQueue } from "./execution/telaGpuQueue.js";
import { QwenTtsService } from "./services/qwenTtsService.js";
import { createQwenTtsRouter } from "./api/qwenTtsRoutes.js";
import { VideoPostprocService } from "./services/videoPostprocService.js";
import { createVideoPostprocRouter } from "./api/videoPostprocRoutes.js";
import { createRelayVsrUpscaler } from "./execution/relayVsrUpscaler.js";
import type { VideoPostprocCommand, VideoProbe } from "./execution/videoPostprocProcess.js";

import type { CandidateHandoff } from "./runtime/candidateBoot.js";

export function createVideoPostprocService(metadataStore: SqliteStore, { telaServe, telaService }: {
  telaServe: Pick<TelaServeManager, "upscale">;
  telaService: Pick<TelaService, "read" | "command">;
}, command?: VideoPostprocCommand, probe?: VideoProbe): VideoPostprocService {
  const service = new VideoPostprocService(metadataStore, command, probe, {
    tela: telaService,
    upscaler: {
      async upscale(input) {
        // Read the saved path at execution time so settings changes need no restart.
        const relayVsrUpscaler = createRelayVsrUpscaler({ telaServe, telaService, ffprobePath: service.read().ffprobePath });
        await relayVsrUpscaler.upscale(input);
      },
    },
  });
  return service;
}

/** Normal boot is unchanged; a verified candidate adopts its original HTTP server and lease. */
async function publishGeneration(boundPort: number) {
  await publishMcpGeneration(localBackendUrl(host, boundPort), AI_CONTRACT_VERSION);
  log("info", "server.mcp_reload_published", { contractVersion: AI_CONTRACT_VERSION });
}
export async function startWorkbench(handoff?: CandidateHandoff) {
  handoff?.signal.throwIfAborted();
  validatePublicListener(host, port, publicUserPort, allowLanIngress);
  const start = async () => {
    const metadataStore = new SqliteStore(databaseFile);
    let open = true;
    const closeStore = () => { if (open) { open = false; metadataStore.close(); } };
    try { return await assembleWorkbench(metadataStore, closeStore, handoff); }
    catch (error) { closeStore(); throw error; }
  };
  if (!handoff) return start();
  const address = handoff.server.address();
  if (!address || typeof address === "string") throw new Error("Candidate listener unavailable");
  let prepared: Awaited<ReturnType<typeof start>> | undefined;
  try {
    handoff.checkIdle();
    await publishMcpGeneration(localBackendUrl(host, address.port), AI_CONTRACT_VERSION, {
      signal: handoff.signal, prepare: async () => { handoff.checkIdle(); prepared = await start(); },
    });
    return prepared!;
  } catch (error) { await prepared?.abandon(); throw error; }
}
async function assembleWorkbench(metadataStore: SqliteStore, closeStore: () => void, handoff?: CandidateHandoff) {
const app = express();
app.disable("x-powered-by");
// Only a configured, same-host reverse proxy may set X-Forwarded-*; unset keeps headers untrusted.
if (trustProxySetting !== undefined) app.set("trust proxy", trustProxySetting);
const comfyuiQueues = new ResourceQueues();
const gpuQueue = new TelaGpuQueue();
const telaServe = new TelaServeManager({
  markerFile: path.join(localDirectory, "tela-serve.json"),
  // Lazy callback: runService is constructed below, but the timer only fires after startup.
  isRunActive: () => {
    const metrics = runService.metrics();
    return metrics.active > 0 || metrics.queued > 0;
  },
});
const telaService = new TelaService(metadataStore, undefined, settings => {
  // 关闭常驻 serve 后，新运行立即回到 one-shot；已发送的进行中渲染保持未知结果语义。
  if (settings.serveEnabled) telaServe.resume();
  else void telaServe.stopWhenIdle();
});
const qwenTtsService = new QwenTtsService(metadataStore);
const videoPostprocService = createVideoPostprocService(metadataStore, { telaServe, telaService });
const mcpConnections = new McpConnectionService(metadataStore);
const workspaceService = new WorkspaceService(metadataStore, workspaceFile);
const executors = await loadCapabilityPackages({
  async condition({ step, inputValues, stepValues, types }) {
    const control = step.control;
    if (!control || control.type !== "condition" || !control.rules.length) throw new Error("条件节点至少需要一条规则");
    const results = control.rules.map((rule) => evaluateCondition(rule, inputValues, stepValues, types));
    return { result: control.match === "all" ? results.every(Boolean) : results.some(Boolean) };
  },
  llm: (context, options) => runLlmStep(context.step, context.inputValues, context.stepValues, context.types, context.settings, context.signal, context.captureAgentPrompt, context.captureAgentResponse, { ...options, direct: options?.direct }),
  comfyui: (context, transform) => {
    // The per-step budget must match the concurrency the executor actually uses, including a
    // referenced (possibly empty = unlimited) value, before it is clamped by the global GPU budget.
    let stepConcurrency = 1;
    if (context.step.execution?.mode === "for_each") {
      try { stepConcurrency = resolveIterationConcurrency(context.step, context.inputValues).value; }
      catch { stepConcurrency = 1; }
    }
    return comfyuiQueues.run(context.settings.comfyuiBaseUrl, () => gpuQueue.shared(async () => {
      await telaServe.freeIfIdle();
      return runComfyUIStep(context.step, context.inputValues, context.stepValues, context.settings.comfyuiBaseUrl, context.signal, context.inputFields, context.types, workflowTimeoutMs(context.settings.workflowTimeoutMinutes), context, transform);
    }, context.signal), context.signal, Math.min(stepConcurrency, comfyuiMaxConcurrency));
  },
  thirdPartyRequest: executeThirdPartyJsonRequest,
  directLlm: selection => directLlm.target(selection.providerId, selection.model),
  mcpConnection: { connection: serverId => mcpConnections.connection(serverId) },
  tela: context => gpuQueue.exclusive(() => executeTelaStep(context, telaService, telaServe), context.signal),
  qwenTts: context => gpuQueue.exclusive(async () => { await telaServe.freeIfIdle(); return qwenTtsService.execute(context); }, context.signal),
  videoPostprocess: (context, plan, source) => gpuQueue.exclusive(async () => { await telaServe.freeIfIdle(); return videoPostprocService.execute(context, plan, source); }, context.signal),
});
const assetService: AssetService = new AssetService(metadataStore, readSettings, (project, id) => runService.getRun(project, id), () => {
  const address = server.address();
  return localBackendUrl(host, address && typeof address !== "string" ? address.port : port);
});
const taskConcurrency = new TaskConcurrencyService(metadataStore, maxActiveGpuSteps, maxActiveGeneralSteps, () => runService.metrics(), () => runService.refreshConcurrency());
const localExport = new LocalExportService(metadataStore, localExportRoot);
const directLlm = new DirectLlmService(metadataStore, directLlmEnvironment);
const runMetricsTracker = new RunMetricsTracker();
const creditService = new CreditService(metadataStore);
// 运行事件聚合通知：只旁路观察事件并异步投递，不参与运行状态机，也不建旁路数据库。
const notificationWebhook = new NotificationWebhookService(metadataStore);
// 运行状态订阅：接收路由只来自服务端环境配置（config.ts 启动期已校验），按认证用户索引；
// 客户端请求体不携带任何 url/secret。状态通知由持久 outbox 定时有界投递，停机前尽力清一次。
const runSubscriptions = new RunSubscriptionService({ store: metadataStore, routes: runSubscriptionRouteConfig });
let runSubscriptionTimer: ReturnType<typeof setInterval> | undefined;
let notificationGate: Parameters<NotificationWebhookService["observe"]>[] | undefined = handoff ? [] : undefined;
const runService: RunService = new RunService({ store: metadataStore, executors, loadSettings: readSettings, getStepConcurrencyLimits: () => taskConcurrency.getLimits(), getMaxActiveRunsPerUser: () => maxActiveRunsPerUser, getLocalExportRoot: () => localExport.root(), resolveAssets: (project, workflow, values) => assetService.resolveInputs(project, workflow, values), metricsTracker: runMetricsTracker, credits: creditService, observeEvents: (run, events) => { if (notificationGate) notificationGate.push([run, events]); else notificationWebhook.observe(run, events); } });
let lifecycle: ProductionLifecycle | undefined = handoff?.lifecycle;
const upgradeBootId = process.env.ZANE_UPGRADE_OPERATION_ID;
if (upgradeBootId && !/^[0-9a-f-]{36}$/i.test(upgradeBootId)) throw new Error("Invalid upgrade operation ID");
app.use((request, response, next) => {
  if (lifecycle) { lifecycle.middleware(request, response, next); return; }
  if (upgradeBootId && !["/api/health", "/api/ready"].includes(request.path)) { response.status(503).json({code:"WORKBENCH_UPGRADING",error:"新工作台正在健康检查，暂不接受业务请求。"}); return; }
  next();
});
app.use((request, response, next) => {
  const requestId = randomUUID();
  const started = performance.now();
  response.set("X-Request-ID", requestId);
  response.once("finish", () => log("info", "http.request", { requestId, method: request.method, path: request.path, status: response.statusCode, durationMs: Math.round(performance.now() - started) }));
  next();
});
app.use(publicEntryGuard);
// Registered before the routers so every JSON reply can negotiate an encoding.
// Streamed bodies (media, ranged video, SSE) pass through untouched.
app.use(createCompressionMiddleware());
app.use(express.json({ limit: "16mb" }));
const aiScenes = new AiSceneService(workspaceService, executors, assetService, readSettings);
const accessService = new AccessService(metadataStore, workspaceService, process.env.ZANE_ADMIN_TOKEN ?? "", new LoginLimiter(loginLimitOptions));
// 卡即身份：卡密作废后由 CreditService 回调这里，停用不再持有有效卡的用户并让旧会话立即失效。
creditService.bindIdentity(accessService);
const packageService = new PackageService(metadataStore, aiScenes, runService, accessService, creditService);
// 代码子工程（场景包）：磁盘工程 + 宿主框架。P1 只在启动时加载并在进程内提供执行入口，
// 管理端配置面与 HTTP 操作面属 P2；加载失败只影响该包，不影响工作台启动。
const codeScenePackages = new CodeScenePackageService({
  store: metadataStore,
  scenes: aiScenes,
  runs: runService,
  assets: assetService,
  // 计费与授权都复用既有服务：代码包不允许自建第二套账，也不允许自建第二套授权。
  credits: creditService,
  access: accessService,
  authorizeTaskRound: async (identity, packageId, manifest) => {
    const current = accessService.refresh(identity);
    accessService.authorizePackage(current, packageId);
    // 固定版本必须在包声明里；运行期不接受临时 sceneId/versionId，也不许空账号启动模型轮次。
    if (manifest.executor?.sceneId && !manifest.executor.versionId) throw new Error("固定场景版本缺失");
    if (!current.id) throw new Error("账号不存在");
    // 管理员在场景包工作台内不建积分账户、不参与预扣/结算；普通用户的模型轮次仍沿宿主
    // package run 的计费路径，账户不存在或余额不足时 reserveRun 会直接拒绝。
    if (current.role !== "admin") {
      const account = metadataStore.creditAccount(current.id);
      if (!account) throw new Error("账号不存在");
    }
  },
  loadSettings: readSettings,
  workbenchBaseUrl: () => localBackendUrl(host, port),
});
// 用户面唯一入口：场景包就是磁盘代码子工程，历史配置型包仅作为回退保留读取。
// 同一 packageId 只出一条目录项（代码包优先），运行记录按 packageRunId 归属分流。
const packageCatalogue = new PackageCatalogueService(packageService, codeScenePackages);
const packageReviewWorkbench = new PackageReviewWorkbenchService(codeScenePackages);
// CDK 登录：新卡自动建号、充值、只授权卡绑定的那个包（未绑定时按 defaultPackageIds，当前为空）。
const cdkLoginService = new CdkLoginService(
  metadataStore,
  input => accessService.create({ ...input, role: "user" }).then(result => result.user),
  async (userId, revision, packageIds) => {
    const known = new Set(await packageCatalogue.grantablePackageIds());
    // 卡上声明的包必须在可授权集合里，否则视为无效授权（不静默放行）
    const invalid = packageIds.filter(id => !known.has(id));
    if (invalid.length) { log("warn", "cdk.grant_unknown_package", { userId, invalid }); }
    const grant = packageIds.filter(id => known.has(id));
    if (!grant.length) return undefined;
    return accessService.setPackages({ userId, revision, packageIds: grant }, new Set(grant), undefined, "@cdk");
  },
  () => [],
);
// 任务质检（仅管理员）：有界证据包 + 结构化质检意见 + 外部的第三方评审。
// 复用同一 RunService 运行快照与 AccessService 身份，不新建旁路业务库。
// 同一个实例也供用户详情与管理员运行详情读取 quality 投影，避免第二套服务或第二份状态。
const runQualityService = new RunQualityService(
  accessService, readSettings,
  (project, id) => runService.getRun(project, id),
  (project, id) => runService.isPreparing(project, id),
  userId => { const user = accessService.find(userId); return user ? runSubmitter(user) : undefined; },
);
const portalService = new UserPortalService(accessService, aiScenes, runService, creditService, runQualityService);
app.use((_req, res, next) => { res.locals.httpSecurityPolicy = accessService.securityPolicy(Boolean(res.locals.publicUserOnly)); next(); });
app.use(createAuthRouter(accessService, { enabled: selfSignupEnabled, grant: signupGrantCredits, credits: creditService }, cdkLoginService));
app.use(accessService.middleware(async () => (await readSettings()).projectDirectory));
app.use(createMcpHttpRouter(accessService, {
  baseUrl: () => {
    const address = server.address();
    return localBackendUrl(host, address && typeof address !== "string" ? address.port : port);
  },
}));
app.use(createTaskConcurrencyRouter(taskConcurrency));
app.use(createNotificationWebhookRouter(notificationWebhook));
app.use(createLocalExportRouter(localExport));
app.use(createTelaRouter(telaService));
app.use(createQwenTtsRouter(qwenTtsService));
app.use(createVideoPostprocRouter(videoPostprocService));
app.use(createDirectLlmRouter(directLlm));
app.use(createMcpRouter(mcpConnections));
app.use(createLocalMediaRouter({ loadSettings: readSettings, getRun: (project, id) => runService.getRun(project, id), localExport }));
app.use(createWorkbenchUpdateRouter(localDirectory, process.env.ZANE_RELEASE_ID ?? "unversioned", isProduction));
app.use(createMetricsRouter(runService, metadataStore, runMetricsTracker));
app.use(createSystemLogRouter(new SystemLogService(systemLogBuffer, localDirectory)));
app.use(createBottleneckRouter(new BottleneckService({ store: metadataStore, loadProject: async () => (await readSettings()).projectDirectory, metrics: () => runService.metrics(), logSnapshot: () => systemLogBuffer.snapshot() })));
// 任务质检路由：同一个 RunQualityService 实例（上面已创建），不另起一套。
app.use(createQualityRouter(runQualityService));
app.use(createAccessRouter(accessService, portalService, creditService, packageCatalogue, runSubscriptions, packageReviewWorkbench));
app.use(createPackageRouter(packageService, codeScenePackages));
app.use(createAiRouter(aiScenes, runService, readSettings, userId => { const user = accessService.find(userId); return user ? runSubmitter(user) : undefined; }));
app.use(createRunRouter(runService, readSettings, userId => { const user = accessService.find(userId); return user ? runSubmitter(user) : undefined; }, runQualityService));
app.use(createRunMediaExportRouter(new RunMediaExportService(readSettings, (project, id) => runService.getRun(project, id), localExport)));
app.use(createCapabilityRouter(executors, workspaceService));
app.use(createAssetRouter(assetService));
app.use(createClipSelectionRouter(new ClipSelectionService(assetService, runService)));
app.use(createMediaRouter(readSettings));
app.use(createCommercePackRouter(readSettings, (project, id) => runService.getRun(project, id)));
app.use(createHealthRouter({ runService, executors }));
app.use(createWorkspaceRouter({ workspaceService }));
app.use(createFilesRouter());
app.use(createSettingsRouter({ readSettings, invalidateSettingsCache, normalizeProjectDirectory }));
app.use(createComfyuiRouter({ readSettings }));
app.use(createIntegrationRouter({ readSettings }));


// Settings are read on every request; serve from cache until the file's identity
// (mtime+size) changes or the writer invalidates it explicitly.
let settingsCache: { stamp: string; value: SavedSettings } | undefined;
function invalidateSettingsCache() { settingsCache = undefined; }

async function readSettings(): Promise<SavedSettings> {
  try {
    const info = await stat(settingsFile);
    const stamp = `${info.mtimeMs}:${info.size}`;
    if (settingsCache?.stamp === stamp) return settingsCache.value;
    const text = await readFile(settingsFile, "utf8");
    const parsed = JSON.parse(text) as Partial<SavedSettings>;
    const value: SavedSettings = {
      ...defaults,
      ...parsed,
      workflowTimeoutMinutes: normalizeWorkflowTimeoutMinutes(parsed.workflowTimeoutMinutes, defaults.workflowTimeoutMinutes),
      projectDirectory: normalizeProjectDirectory(parsed.projectDirectory, defaults.projectDirectory),
    };
    settingsCache = { stamp, value };
    return value;
  } catch {
    invalidateSettingsCache();
    return defaults;
  }
}

function normalizeProjectDirectory(value: unknown, fallback: string) {
  if (value === undefined) return fallback;
  if (typeof value !== "string" || !value.trim()) return "";
  return path.resolve(value.trim());
}

if (isProduction) {
  // Build-time variants (.br/.gz) are served before express.static, which would
  // otherwise always send the identity body: it sets Content-Length, and the
  // compression middleware must never buffer a length-bearing stream.
  const staticAssets = await buildStaticAssetIndex(distDirectory);
  app.use(createStaticAssetMiddleware(staticAssets));
  app.use(express.static(distDirectory, {
    index: false,
    // Hashed bundle names are content-addressed; everything else keeps Express's
    // default revalidation so a stale index.html cannot pin an old entrypoint.
    setHeaders: (response, filename) => {
      const relative = path.relative(distDirectory, filename);
      if (!isImmutableAsset(relative)) return;
      response.setHeader("Cache-Control", "public, max-age=31536000, immutable");
      // The identity response must declare the negotiation too, or a shared cache
      // could hand it to a client that only accepts brotli (correct, but larger).
      response.setHeader("Vary", appendVary(response.getHeader("Vary"), "Accept-Encoding"));
    },
  }));
  app.use((request, response, next) => {
    if (request.method !== "GET" || request.path === "/api" || request.path.startsWith("/api/") || path.extname(request.path)) {
      next();
      return;
    }
    response.sendFile(path.join(distDirectory, "index.html"), { dotfiles: "allow" }, (error) => {
      if (error) next(error);
    });
  });
}

app.use(createErrorHandler(isProduction, (error, status, context) => {
  // 错误日志必须自带「哪个请求」：只有 requestId 与状态码时，管理员在日志页无法判断是哪个接口失败。
  // 域名错误（4xx）保留 code 与可读原因；5xx 在 production 下原因已被 errorResponse 收敛为通用文案，
  // 这里仍记录原始 error.message 供本机排障，字段由 logRedaction 统一脱敏。
  log(status >= 500 ? "error" : "warn", "http.error", {
    ...(context.requestId ? { requestId: context.requestId } : {}),
    ...(context.method ? { method: context.method } : {}),
    ...(context.path ? { path: context.path } : {}),
    status,
    code: context.code,
    error: redactErrorText(error instanceof Error ? error.message : String(error)),
  });
}));

function armDispatch() {
  runSubscriptionTimer = setInterval(() => { void runSubscriptions.dispatch(20).catch(error => log("warn", "run_subscription.dispatch_failed", { error: error instanceof Error ? error.message : String(error) })); }, 1_000);
  runSubscriptionTimer.unref?.();
}
const loadScenePackages = () => codeScenePackages.loadAll().then(
  result => log("info", "scene_packages.loaded", { loaded: result.loaded, failed: result.failed, packageIds: result.packages.filter(item => item.status === "ok").map(item => item.packageId) }),
  error => log("warn", "scene_packages.load_failed", { error: error instanceof Error ? error.message : String(error) }),
);
const listeningPort = () => { const address = server.address(); return address && typeof address === "object" ? address.port : port; };
function checkCandidateIdle() {
  handoff!.signal.throwIfAborted();
  if (Object.values(metadataStore.unfinishedRunCounts()).some(count => count > 0)) throw new Error("Candidate is no longer idle");
}
let workersAttempted = false, packagesAttempted = false;
async function startWorkers() {
  if (handoff) {
    checkCandidateIdle();
    if (publicUserServer && !publicUserServer.listening) await new Promise<void>((resolve, reject) => {
      publicUserServer.once("listening", resolve); publicUserServer.once("error", reject);
    });
    packagesAttempted = true; await loadScenePackages();
    checkCandidateIdle();
    workersAttempted = true; await runService.start();
    handoff.signal.throwIfAborted();
    return; // Outbox and webhook delivery are armed only at the synchronous commit below.
  }
  await runService.start();
  armDispatch();
  await loadScenePackages();
  if (isProduction) {
    lifecycle = new ProductionLifecycle({ dataDirectory: localDirectory, port: listeningPort(), store: metadataStore, metrics: () => runService.metrics(), shutdown: () => shutdown(), releaseId: process.env.ZANE_RELEASE_ID });
    await lifecycle.start(); await publishGeneration(listeningPort());
  }
}

const server: import("node:http").Server = handoff?.server ?? app.listen(port, host, () => {
  void startWorkers().catch(error => { log("error", "worker.start_failed", { error: String(error) }); void shutdown(1); });
  const address = server.address();
  const listeningPort = address && typeof address === "object" ? address.port : port;
  console.log(`${isProduction ? "Production" : "Development"} server listening on http://${host}:${listeningPort}`);
  if (isProduction) console.log(`Serving web assets from ${distDirectory}`);
});

const publicUserServer = publicUserPort === undefined ? undefined : createPublicUserApp(app).listen(publicUserPort, publicUserHost, () => {
  const address = publicUserServer?.address();
  log("info", "server.public_user_listening", { host: publicUserHost, port: address && typeof address === "object" ? address.port : publicUserPort, entryMode: "user-only" });
});
publicUserServer?.on("error", (error) => { log("error", "server.public_user_failed", { error: redactErrorText(error.message) }); if (!notificationGate) void shutdown(1); });

let shuttingDown = false;
async function shutdown(exitCode = 0) {
  if (shuttingDown) return;
  shuttingDown = true;
  if (runSubscriptionTimer) clearInterval(runSubscriptionTimer);
  log("info", "server.shutdown_started");
  await codeScenePackages.dispose(shutdownTimeoutMs);
  server.close();
  publicUserServer?.close();
  await lifecycle?.close();
  await Promise.all([runService.shutdown(shutdownTimeoutMs), workspaceService.shutdown(), telaServe.stop()]);
  // 通知队列最后做一次短促的尽力投递；不等待过久，也不影响停机。
  if (runSubscriptionTimer) await runSubscriptions.dispatch(20).catch(() => undefined);
  await notificationWebhook.shutdown();
  server.closeAllConnections();
  publicUserServer?.closeAllConnections();
  closeStore();
  await lifecycle?.markClosed();
  log("info", "server.shutdown_completed");
  process.exit(exitCode);
}
let abandonment: Promise<void> | undefined;
function abandon() {
  return abandonment ??= (async () => {
    // No ordinary shutdown hook: it performs a final delivery. A rejected
    // candidate can only dispose resources actually started by this attempt.
    notificationGate = [];
    if (runSubscriptionTimer) clearInterval(runSubscriptionTimer);
    if (packagesAttempted) await codeScenePackages.dispose(shutdownTimeoutMs);
    if (workersAttempted) await Promise.all([runService.shutdown(shutdownTimeoutMs), telaServe.stop()]);
    await workspaceService.shutdown();
    publicUserServer?.close(); publicUserServer?.closeAllConnections();
    closeStore();
  })();
}
if (handoff) {
  try { await startWorkers(); }
  catch (error) { await abandon(); throw error; }
} else {
  process.once("SIGINT", () => { void shutdown(); });
  process.once("SIGTERM", () => { void shutdown(); });
}
return {
  handle: app, store: metadataStore, metrics: () => runService.metrics(), shutdown: () => shutdown(), abandon,
  commit() {
    const pending = notificationGate; notificationGate = undefined;
    armDispatch();
    for (const [run, events] of pending ?? []) {
      try { notificationWebhook.observe(run, events); }
      catch (error) { log("warn", "run.event_observer_failed", { error: String(error) }); }
    }
  },
};
}
