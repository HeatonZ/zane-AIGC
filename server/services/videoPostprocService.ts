import { createHash } from "node:crypto";
import { createReadStream } from "node:fs";
import { copyFile, link, lstat, mkdir, mkdtemp, realpath, rm, stat, unlink } from "node:fs/promises";
import path from "node:path";
import { normalizeWorkflowTimeoutMinutes, workflowTimeoutMs } from "../config.js";
import {
  VIDEO_POSTPROC_CHECKPOINTS,
  legacyVideoPostprocPlanSchema,
  videoPostprocReadinessSchema,
  videoPostprocSettingsSchema,
  videoPostprocSettingsUpdateSchema,
  type VideoPostprocPlan,
  type VideoPostprocReadiness,
  type VideoPostprocSettings,
} from "../domain/videoPostprocContracts.js";
import { resolveVideoPostprocTarget } from "../domain/videoPostprocResolution.js";
import type { JsonValue } from "../domain/types.js";
import { HttpError } from "../errors.js";
import { createRuntimeMediaValue, type RuntimeMediaItem } from "../runtimeValue.js";
import { runArtifactPaths } from "../artifacts/runArtifacts.js";
import type { SqliteStore } from "../storage/sqliteStore.js";
import type { StepExecutionContext } from "../execution/workflowExecutor.js";
import { throwIfAborted } from "../execution/cancellation.js";
import {
  probeVideoFile,
  runVideoPostprocCommand,
  type VideoPostprocCommand,
  type VideoProbe,
  type VideoProbeResult,
} from "../execution/videoPostprocProcess.js";

const SYSTEM = "@zane-system";
const COLLECTION = "settings";
const ID = "video-postproc";
const MAX_INPUT_BYTES = 4 * 1024 ** 3;
const MAX_OUTPUT_BYTES = 8 * 1024 ** 3;
const HASH_CACHE = new Map<string, { key: string; hash: string }>();

type SavedSettings = Omit<VideoPostprocSettings, "id" | "format" | "configured" | "nextAction">;
const defaults = {
  revision: 0,
  enabled: false,
  pythonPath: "",
  runnerPath: "",
  seedvr2CliPath: "",
  modelPath: "",
  rifeRoot: "",
  rifeModelPath: "",
  ffprobePath: "",
  seedvr2BatchSize: 1,
  timeoutSeconds: 3600,
} satisfies SavedSettings;

export interface VideoPostprocServiceOptions {
  checkpoints?: Record<keyof typeof VIDEO_POSTPROC_CHECKPOINTS, { name: string; bytes: number; sha256: string }>;
}

function fail(message: string, code: string, status = 422): never {
  throw new HttpError(status, message, code);
}

function inside(root: string, candidate: string) {
  const relative = path.relative(path.resolve(root), path.resolve(candidate));
  return Boolean(relative) && relative !== ".." && !relative.startsWith(".." + path.sep) && !path.isAbsolute(relative);
}

async function sha256File(filePath: string, signal?: AbortSignal) {
  const info = await stat(filePath);
  const cacheKey = JSON.stringify([info.dev, info.ino, info.size, info.mtimeMs, info.ctimeMs]);
  const cached = HASH_CACHE.get(path.resolve(filePath));
  if (cached?.key === cacheKey) return cached.hash;
  const hash = createHash("sha256");
  for await (const chunk of createReadStream(filePath, { signal })) hash.update(chunk);
  const value = hash.digest("hex");
  HASH_CACHE.set(path.resolve(filePath), { key: cacheKey, hash: value });
  return value;
}

function safeName(value: string) {
  return value.replace(/[^A-Za-z0-9_.-]/g, "_").slice(0, 80) || "step";
}

function slotFor(context: StepExecutionContext) {
  return createHash("sha256").update(JSON.stringify([context.step.id, context.workflowItemIndex, context.itemIndex])).digest("hex").slice(0, 24);
}

export class VideoPostprocService {
  constructor(
    private readonly store: SqliteStore,
    readonly command: VideoPostprocCommand = runVideoPostprocCommand,
    readonly probe: VideoProbe = probeVideoFile,
    private readonly options: VideoPostprocServiceOptions = {},
  ) {}

  private current(): SavedSettings {
    return { ...defaults, ...this.store.getDocument<Partial<SavedSettings>>(SYSTEM, COLLECTION, ID) };
  }

  read(): VideoPostprocSettings {
    const current = this.current();
    return videoPostprocSettingsSchema.parse({
      ...current,
      id: ID,
      format: "zane-studio.video-postproc/v2",
      configured: Boolean(current.pythonPath && current.runnerPath && current.seedvr2CliPath && current.modelPath && current.rifeRoot && current.rifeModelPath && current.ffprobePath),
      nextAction: "check_video_postproc_readiness",
    });
  }

  update(input: unknown, authorize = () => {}): VideoPostprocSettings {
    const parsed = videoPostprocSettingsUpdateSchema.safeParse(input);
    if (!parsed.success) fail("视频后处理配置无效", "VIDEO_POSTPROC_INVALID_CONFIG", 400);
    try {
      this.store.putDocumentChecked(SYSTEM, COLLECTION, { id: ID, ...parsed.data }, parsed.data.revision, authorize);
    } catch (error) {
      if (error instanceof Error && error.message === "DOCUMENT_CONFLICT") throw new HttpError(409, "视频后处理配置已变化，请重新读取同一配置后核对", "RESOURCE_REVISION_CONFLICT");
      throw error;
    }
    return this.read();
  }

  async check(signal?: AbortSignal): Promise<VideoPostprocReadiness> {
    return this.inspect(this.read(), signal);
  }

  private async inspect(settings: VideoPostprocSettings, signal?: AbortSignal): Promise<VideoPostprocReadiness> {
    const checks: VideoPostprocReadiness["checks"] = [];
    const check = (code: string, status: "pass" | "warn" | "fail", message: string) => checks.push({ code, status, message: message.slice(0, 500) });
    throwIfAborted(signal);
    const pythonInfo = settings.pythonPath ? await stat(settings.pythonPath).catch(() => undefined) : undefined;
    const runnerInfo = settings.runnerPath ? await stat(settings.runnerPath).catch(() => undefined) : undefined;
    const seedvr2CliInfo = settings.seedvr2CliPath ? await stat(settings.seedvr2CliPath).catch(() => undefined) : undefined;
    const seedvr2WrapperInfo = settings.runnerPath ? await stat(path.join(path.dirname(settings.runnerPath), "seedvr2_cli_wrapper.py")).catch(() => undefined) : undefined;
    const ffprobeInfo = settings.ffprobePath ? await stat(settings.ffprobePath).catch(() => undefined) : undefined;
    const rifeRootInfo = settings.rifeRoot ? await stat(settings.rifeRoot).catch(() => undefined) : undefined;
    const rifeModelInfo = settings.rifeModelPath ? await stat(settings.rifeModelPath).catch(() => undefined) : undefined;
    const pythonExists = Boolean(pythonInfo?.isFile());
    const runnerExists = Boolean(runnerInfo?.isFile());
    const seedvr2CliExists = Boolean(seedvr2CliInfo?.isFile());
    const seedvr2WrapperExists = Boolean(seedvr2WrapperInfo?.isFile());
    const ffprobeExists = Boolean(ffprobeInfo?.isFile());
    const rifeFilesExist = Boolean(rifeRootInfo?.isDirectory() && rifeModelInfo?.isFile());
    if (!settings.enabled) check("VIDEO_POSTPROC_DISABLED", "warn", "视频后处理未启用");
    if (!settings.configured) check("VIDEO_POSTPROC_NOT_CONFIGURED", "fail", "请先配置 Python、runner、SeedVR2 CLI、模型目录、RIFE 和 ffprobe");
    check(pythonExists ? "VIDEO_POSTPROC_PYTHON_OK" : "VIDEO_POSTPROC_PYTHON_MISSING", pythonExists ? "pass" : "fail", pythonExists ? "Python 入口存在" : "Python 入口不存在");
    check(runnerExists ? "VIDEO_POSTPROC_RUNNER_OK" : "VIDEO_POSTPROC_RUNNER_MISSING", runnerExists ? "pass" : "fail", runnerExists ? "runner 脚本存在" : "runner 脚本不存在");
    check(seedvr2CliExists ? "VIDEO_POSTPROC_SEEDVR2_CLI_OK" : "VIDEO_POSTPROC_SEEDVR2_CLI_MISSING", seedvr2CliExists ? "pass" : "fail", seedvr2CliExists ? "SeedVR2 CLI 存在" : "SeedVR2 CLI 不存在");
    check(seedvr2WrapperExists ? "VIDEO_POSTPROC_SEEDVR2_WRAPPER_OK" : "VIDEO_POSTPROC_SEEDVR2_WRAPPER_MISSING", seedvr2WrapperExists ? "pass" : "fail", seedvr2WrapperExists ? "SeedVR2 兼容包装存在" : "SeedVR2 兼容包装不存在");
    check(ffprobeExists ? "VIDEO_POSTPROC_FFPROBE_OK" : "VIDEO_POSTPROC_FFPROBE_MISSING", ffprobeExists ? "pass" : "fail", ffprobeExists ? "ffprobe 存在" : "ffprobe 不存在");
    check(rifeFilesExist ? "VIDEO_POSTPROC_RIFE_OK" : "VIDEO_POSTPROC_RIFE_MISSING", rifeFilesExist ? "pass" : "fail", rifeFilesExist ? "RIFE 目录与权重存在" : "RIFE 目录或权重不存在");
    let modelFilesExist = false;
    let modelHashesOk = false;
    if (settings.modelPath) {
      const checkpoints = this.options.checkpoints ?? VIDEO_POSTPROC_CHECKPOINTS;
      const dit = path.join(settings.modelPath, checkpoints.dit.name);
      const vae = path.join(settings.modelPath, checkpoints.vae.name);
      const [ditInfo, vaeInfo] = await Promise.all([stat(dit).catch(() => undefined), stat(vae).catch(() => undefined)]);
      modelFilesExist = Boolean(ditInfo?.isFile() && vaeInfo?.isFile());
      if (!modelFilesExist) check("VIDEO_POSTPROC_MODEL_MISSING", "fail", "SeedVR2 DiT 或 VAE 权重不完整");
      else if (ditInfo?.size !== checkpoints.dit.bytes || vaeInfo?.size !== checkpoints.vae.bytes) {
        check("VIDEO_POSTPROC_MODEL_SIZE_INVALID", "fail", "SeedVR2 权重长度与校验记录不一致");
      } else {
        throwIfAborted(signal);
        const [ditHash, vaeHash] = await Promise.all([sha256File(dit, signal), sha256File(vae, signal)]).catch(() => []);
        throwIfAborted(signal);
        if (!ditHash || !vaeHash) check("VIDEO_POSTPROC_MODEL_UNREADABLE", "fail", "无法读取 SeedVR2 权重");
        else if (ditHash !== checkpoints.dit.sha256 || vaeHash !== checkpoints.vae.sha256) check("VIDEO_POSTPROC_MODEL_HASH_INVALID", "fail", "SeedVR2 权重的 SHA-256 与校验记录不一致");
        else {
          modelHashesOk = true;
          check("VIDEO_POSTPROC_MODEL_OK", "pass", "SeedVR2 DiT 与 VAE 权重已校验");
        }
      }
    } else check("VIDEO_POSTPROC_MODEL_MISSING", "fail", "未配置 SeedVR2 模型目录");
    const ready = Boolean(
      settings.enabled && settings.configured && pythonExists && runnerExists && seedvr2CliExists && seedvr2WrapperExists && ffprobeExists && rifeFilesExist && modelFilesExist && modelHashesOk,
    );
    return videoPostprocReadinessSchema.parse({
      revision: settings.revision,
      configured: settings.configured,
      enabled: settings.enabled,
      ready,
      pythonExists,
      runnerExists,
      seedvr2CliExists,
      seedvr2WrapperExists,
      modelFilesExist,
      rifeFilesExist,
      ffprobeExists,
      checks,
    });
  }

  async execute(context: StepExecutionContext, plan: VideoPostprocPlan, source: RuntimeMediaItem): Promise<{ interpolated: JsonValue; upscaled: JsonValue }> {
    throwIfAborted(context.signal);
    if (plan.schemaVersion === 1 || legacyVideoPostprocPlanSchema.safeParse(plan).success) fail("旧 v1 RelayVSR 计划因本机蓝屏事件永久停用；请显式迁移到 v2 SeedVR2", "VIDEO_POSTPROC_VALIDATION_BLOCKED", 409);
    const settings = this.read();
    if (!settings.enabled) fail("视频后处理未启用", "VIDEO_POSTPROC_DISABLED", 409);
    if (!settings.configured) fail("视频后处理尚未配置", "VIDEO_POSTPROC_NOT_CONFIGURED", 409);
    if (!source || source.kind !== "video") fail("视频后处理需要且只接受一个视频输入", "VIDEO_POSTPROC_INPUT_INVALID", 400);
    const readiness = await this.inspect(settings, context.signal);
    const blocker = readiness.checks.find((item) => item.status === "fail");
    if (blocker) fail(blocker.message, blocker.code, 409);
    const slot = slotFor(context);
    const workRoot = path.join(context.artifacts.directory, "video-postproc");
    await mkdir(workRoot, { recursive: true });
    const workDirectory = await mkdtemp(path.join(workRoot, slot + "-"));
    const inputPath = path.join(workDirectory, "input.mp4");
    const outputMedia = path.join(context.artifacts.directory, "outputs", "media");
    try {
      await this.copySource(context, source, inputPath);
      const sourceProbe = await this.probe(settings.ffprobePath, inputPath, { signal: context.signal });
      this.validatePlanAgainstSource(plan, sourceProbe);
      const dimensions = resolveVideoPostprocTarget(sourceProbe.video.width, sourceProbe.video.height, plan.output);
      const target = { ...dimensions, keepAudio: plan.output?.keepAudio ?? true };
      const timeoutMs = Math.min(
        settings.timeoutSeconds * 1000,
        workflowTimeoutMs(normalizeWorkflowTimeoutMinutes(context.settings.workflowTimeoutMinutes)),
      );
      const response = await this.command(settings.pythonPath, settings.runnerPath, {
        schemaVersion: 2,
        inputPath,
        workDirectory,
        seedvr2CliPath: settings.seedvr2CliPath,
        modelPath: settings.modelPath,
        rifeRoot: settings.rifeRoot,
        rifeModelPath: settings.rifeModelPath,
        ffprobePath: settings.ffprobePath,
        seedvr2BatchSize: settings.seedvr2BatchSize,
        trimStartFrames: plan.trimStartFrames,
        targetFps: plan.targetFps,
        output: target,
      }, { signal: context.signal, timeoutMs });
      if (response.code !== 0) fail("视频后处理 runner 失败（退出码 " + String(response.code ?? "未知") + "）：" + response.stderr.slice(-500), "VIDEO_POSTPROC_PROCESS_FAILED", 502);
      let receipt: { ok?: unknown; interpolated?: unknown; upscaled?: unknown } | null;
      try {
        receipt = JSON.parse(response.stdout) as typeof receipt;
      } catch {
        fail("视频后处理 runner 未返回可识别的 JSON", "VIDEO_POSTPROC_OUTPUT_INVALID", 502);
      }
      if (receipt?.ok !== true || receipt.interpolated !== "interpolated.mp4" || receipt.upscaled !== "upscaled.mp4") {
        fail("视频后处理 runner 回执无效", "VIDEO_POSTPROC_OUTPUT_INVALID", 502);
      }
      const interpolatedPath = path.join(workDirectory, "interpolated.mp4");
      const upscaledPath = path.join(workDirectory, "upscaled.mp4");
      const keptFrames = sourceProbe.video.frameCount - plan.trimStartFrames;
      const expectedFrames = Math.round(keptFrames * plan.targetFps / sourceProbe.video.fps);
      const expectedDuration = keptFrames / sourceProbe.video.fps;
      await this.validateOutput(interpolatedPath, workDirectory, settings.ffprobePath, sourceProbe.video.width, sourceProbe.video.height, plan.targetFps, expectedFrames, expectedDuration, sourceProbe.hasAudio, target.keepAudio, context.signal);
      await this.validateOutput(upscaledPath, workDirectory, settings.ffprobePath, target.width, target.height, plan.targetFps, expectedFrames, expectedDuration, sourceProbe.hasAudio, target.keepAudio, context.signal);
      const base = "video-postproc-" + safeName(context.step.id) + "-" + slot;
      const interpolatedName = base + "-interpolated.mp4";
      const upscaledName = base + "-upscaled.mp4";
      await mkdir(outputMedia, { recursive: true });
      const archived: string[] = [];
      try {
        for (const [file, name] of [[interpolatedPath, interpolatedName], [upscaledPath, upscaledName]]) {
          throwIfAborted(context.signal);
          const archive = path.join(outputMedia, name);
          await link(file, archive);
          archived.push(archive);
        }
        throwIfAborted(context.signal);
      } catch (error) {
        await Promise.all(archived.map((file) => unlink(file)));
        if (context.signal.aborted) throw error;
        fail("无法发布视频后处理输出", "VIDEO_POSTPROC_OUTPUT_INVALID", 502);
      }
      const media = (filename: string) => createRuntimeMediaValue("video", [{
        filename,
        url: "/api/v1/runs/" + context.runId + "/media/" + encodeURIComponent(filename),
        previewUrl: "/api/v1/runs/" + context.runId + "/media/" + encodeURIComponent(filename),
      }]);
      return { interpolated: media(interpolatedName), upscaled: media(upscaledName) };
    } finally {
      await rm(workDirectory, { recursive: true, force: true }).catch(() => undefined);
    }
  }

  private validatePlanAgainstSource(plan: VideoPostprocPlan, source: VideoProbeResult) {
    if (plan.trimStartFrames >= source.video.frameCount - 1) fail("裁头帧数超过输入可用范围", "VIDEO_POSTPROC_INPUT_INVALID", 400);
    if (plan.targetFps + 0.01 < source.video.fps) fail("目标帧率不能低于输入帧率", "VIDEO_POSTPROC_INPUT_INVALID", 400);
  }

  private async validateOutput(filePath: string, workDirectory: string, ffprobePath: string, width: number, height: number, fps: number, expectedFrames: number, expectedDuration: number, sourceHasAudio: boolean, keepAudio: boolean, signal: AbortSignal) {
    const info = await lstat(filePath).catch(() => undefined);
    if (!info?.isFile() || info.isSymbolicLink() || info.size <= 0 || info.size > MAX_OUTPUT_BYTES) fail("视频后处理输出不存在或大小越界", "VIDEO_POSTPROC_OUTPUT_INVALID", 502);
    const [real, workReal] = await Promise.all([realpath(filePath), realpath(workDirectory)]);
    if (!inside(workReal, real)) fail("视频后处理输出越出工作目录", "VIDEO_POSTPROC_OUTPUT_INVALID", 502);
    const probe = await this.probe(ffprobePath, filePath, { signal });
    if (probe.video.width !== width || probe.video.height !== height) fail("视频后处理输出宽高不符", "VIDEO_POSTPROC_OUTPUT_INVALID", 502);
    if (Math.abs(probe.video.fps - fps) > 0.05) fail("视频后处理输出帧率不符", "VIDEO_POSTPROC_OUTPUT_INVALID", 502);
    if (Math.abs(probe.video.frameCount - expectedFrames) > 1) fail("视频后处理输出帧数不符", "VIDEO_POSTPROC_OUTPUT_INVALID", 502);
    if (Math.abs(probe.video.durationSeconds - expectedDuration) > Math.max(0.1, 2 / fps)) fail("视频后处理输出时长不符", "VIDEO_POSTPROC_OUTPUT_INVALID", 502);
    if (keepAudio && sourceHasAudio && !probe.hasAudio) fail("视频后处理输出缺少原音轨", "VIDEO_POSTPROC_OUTPUT_INVALID", 502);
    if (!keepAudio && probe.hasAudio) fail("视频后处理被要求移除音轨但输出仍有音轨", "VIDEO_POSTPROC_OUTPUT_INVALID", 502);
    if (keepAudio && sourceHasAudio && probe.audioDurationSeconds !== undefined && Math.abs(probe.audioDurationSeconds - expectedDuration) > Math.max(0.25, 2 / fps)) {
      fail("视频后处理输出音轨时长不符", "VIDEO_POSTPROC_OUTPUT_INVALID", 502);
    }
  }

  private async copySource(context: StepExecutionContext, source: RuntimeMediaItem, destination: string) {
    const roots = new Set<string>([context.artifacts.directory]);
    const allowedRunIds = new Set<string>([context.runId, ...(context.localExportRunIds ?? [])]);
    if (context.settings.projectDirectory) {
      for (const runId of context.localExportRunIds ?? []) roots.add(runArtifactPaths(context.settings.projectDirectory, runId).directory);
    }
    let candidate: string | undefined;
    if (source.locator.type === "path") candidate = source.locator.value;
    if (source.locator.type === "url") {
      const match = /^\/api\/(?:v1|workflows)\/runs\/([a-f0-9-]{36})\/media\/([^/?#]+)$/i.exec(source.locator.value);
      if (match && allowedRunIds.has(match[1])) {
        let filename: string;
        try { filename = decodeURIComponent(match[2]); }
        catch { fail("归档视频文件名编码无效", "VIDEO_POSTPROC_INPUT_INVALID", 400); }
        if (filename && !/[\\/:\0]/.test(filename) && filename !== "." && filename !== "..") {
          const runDirectory = runArtifactPaths(context.settings.projectDirectory, match[1]).directory;
          candidate = path.join(runDirectory, "outputs", "media", filename);
        }
      }
    }
    if (!candidate) fail("视频后处理只接受当前运行或授权来源运行的归档视频", "VIDEO_POSTPROC_INPUT_INVALID", 400);
    const info = await lstat(candidate).catch(() => undefined);
    if (!info?.isFile() || info.isSymbolicLink()) fail("视频后处理输入不是可读归档文件", "VIDEO_POSTPROC_INPUT_INVALID", 400);
    const real = await realpath(candidate);
    const allowed = [...roots].some((root) => {
      const base = path.resolve(root);
      return inside(path.join(base, "inputs", "files"), real) || inside(path.join(base, "outputs", "media"), real);
    });
    if (!allowed) fail("视频后处理输入越出授权归档目录", "VIDEO_POSTPROC_INPUT_INVALID", 400);
    if (info.size <= 0 || info.size > MAX_INPUT_BYTES) fail("视频后处理输入为空或超过 4 GB 上限", "VIDEO_POSTPROC_INPUT_INVALID", 400);
    throwIfAborted(context.signal);
    await copyFile(real, destination);
  }

}
