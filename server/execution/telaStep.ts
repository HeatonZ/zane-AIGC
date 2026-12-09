import { createHash, randomUUID } from "node:crypto";
import { createReadStream } from "node:fs";
import { copyFile, lstat, mkdir, open, readFile, realpath, rename, rm, writeFile } from "node:fs/promises";
import path from "node:path";
import * as z from "zod/v4";
import { normalizeWorkflowTimeoutMinutes } from "../config.js";
import { telaStepConfig, normalizeTelaStoryboard, type TelaStepConfig } from "../domain/telaContracts.js";
import type { JsonValue, RunStep } from "../domain/types.js";
import { resolveStepInputs } from "../domain/workflowValues.js";
import { HttpError } from "../errors.js";
import { log } from "../observability/logger.js";
import { createRuntimeMediaValue, runtimeMediaItems, type RuntimeMediaKind } from "../runtimeValue.js";
import { insideTelaRoot, telaModelOptions, type TelaService } from "../services/telaService.js";
import { throwIfAborted } from "./cancellation.js";
import { TelaServeUnavailableError, type TelaServeRequest, type TelaServeRunner } from "./telaServe.js";
import type { StepExecutionContext } from "./workflowExecutor.js";

const mediaPorts = { references: "image", guide: "video", audio_input: "audio", audio_reference: "audio", first_frame: "image", last_frame: "image" } as const;
const scalarInput = z.object({
  prompt: z.string().min(1).max(16000).refine(value => Boolean(value.trim()) && !value.includes("\0")).optional(),
  prompt_neg: z.string().max(16000).refine(value => !value.includes("\0")).optional(),
  seed: z.int().min(-1).optional(), size: z.string().max(32).regex(/^(?:[1-9]\d{0,3}x[1-9]\d{0,3}|(?=[\d.]*[1-9])\d+(?:\.\d+)?mp)$/i).optional(),
  frames: z.int().min(1).max(10000).optional(), audio: z.enum(["generate", "forced", "none"]).optional(),
});
const optionFlags = {
  sampler: "sampler", steps: "steps", cfg: "cfg", shift: "shift", spark: "spark", stepCache: "step-cache",
  stepCacheThreshold: "step-cache-thresh", windowFrames: "window-frames", windowOverlap: "window-overlap", windowBlend: "window-blend", refTokens: "ref-tokens", refCache: "ref-cache",
} as const;
const videoOptions = ["spark", "stepCache", "stepCacheThreshold", "windowFrames", "windowOverlap", "windowBlend", "attnQuant"] as const;
const markerSchema = z.discriminatedUnion("state", [
  z.object({ version: z.literal(1), state: z.literal("submitting"), request: z.string() }),
  z.object({ version: z.literal(1), state: z.literal("running"), request: z.string(), pid: z.int().positive(), port: z.int().positive().optional() }),
  z.object({ version: z.literal(1), state: z.literal("completed"), request: z.string(), sha256: z.string(), size: z.int().positive() }),
]);
type Marker = z.infer<typeof markerSchema>;

function stepOptionPairs(config: TelaStepConfig) {
  const pairs: [string, string][] = [];
  for (const [key, flag] of Object.entries(optionFlags) as [keyof typeof optionFlags, string][]) {
    const value = config[key];
    if (value !== undefined) pairs.push([flag, typeof value === "boolean" ? (value ? "on" : "off") : String(value)]);
  }
  if (config.attnQuant) pairs.push(["quant", `attn=${config.attnQuant}`]);
  if (config.knots) pairs.push(["knots", config.knots.join(",")]);
  return pairs;
}

export function validateTelaStep(step: RunStep): TelaStepConfig {
  const parsed = telaStepConfig.safeParse(step.capabilityConfig);
  if (!parsed.success) throw new HttpError(400, "Tela 角色或参数无效", "TELA_INVALID_CONFIG");
  const config = parsed.data;
  const output = step.outputs?.[0];
  if (step.outputs?.length !== 1 || output?.key !== "result" || output.type !== (config.role === "image" ? "image_list" : "video_list")) {
    throw new HttpError(400, "Tela 只允许一个与角色匹配的 result 媒体输出", "TELA_INVALID_OUTPUT");
  }
  if ((config.role === "image" && videoOptions.some(key => config[key] !== undefined)) || (config.role !== "ref2va" && (config.refTokens !== undefined || config.refCache !== undefined))) {
    throw new HttpError(400, "所选 Tela 角色不支持此采样参数", "TELA_INVALID_CONFIG");
  }
  return config;
}

function inputError(message: string) { return new HttpError(400, message, "TELA_INVALID_INPUT"); }
function unknownOutcome() { return new HttpError(409, "Tela 提交结果未知或归档已变化，请核对原运行后显式重做", "TELA_OUTCOME_UNKNOWN"); }

async function mediaPaths(runId: string, runRoot: string, key: keyof typeof mediaPorts, kind: RuntimeMediaKind, value: unknown) {
  if (value == null || value === "" || (Array.isArray(value) && !value.length)) return [];
  const items = runtimeMediaItems(value, kind);
  if (items.length > (key === "references" ? 9 : 1)) throw inputError(`Tela 输入 ${key} 数量超限`);
  if (!items.length && typeof value === "object" && "items" in value && Array.isArray(value.items) && !value.items.length) return [];
  if (!items.length) throw inputError(`Tela 输入 ${key} 需要归档媒体`);
  return Promise.all(items.map(async item => {
    let candidate: string | undefined;
    if (item.kind === kind && item.locator.type === "path" && path.isAbsolute(item.locator.value)) candidate = item.locator.value;
    if (item.kind === kind && item.locator.type === "url") {
      const match = /^\/api\/(?:v1|workflows)\/runs\/([^/]+)\/media\/([A-Za-z0-9_.-]+)$/.exec(item.locator.value);
      if (match?.[1] === runId) candidate = path.join(runRoot, "outputs", "media", match[2]);
    }
    const resolved = candidate && await realpath(candidate).catch(() => undefined);
    const allowed = [path.join(runRoot, "inputs", "files"), path.join(runRoot, "outputs", "media")];
    if (!resolved || !allowed.some(root => insideTelaRoot(root, resolved)) || !(await lstat(resolved).catch(() => undefined))?.isFile()) throw inputError(`Tela 输入 ${key} 需要本次运行已归档的媒体`);
    return resolved;
  }));
}

async function fileFingerprint(file: string, format?: "image" | "video") {
  const info = await lstat(file);
  if (!info.isFile() || !info.size || (format && info.size > 2_000_000_000)) throw new Error("文件不存在、为空或超出归档上限");
  if (format) {
    const handle = await open(file, "r");
    try {
      const header = Buffer.alloc(12);
      await handle.read(header, 0, header.length, 0);
      if (format === "image" ? header.subarray(0, 8).toString("hex") !== "89504e470d0a1a0a" : header.toString("ascii", 4, 8) !== "ftyp") throw new Error("媒体文件格式无效");
    } finally { await handle.close(); }
  }
  const hash = createHash("sha256");
  for await (const chunk of createReadStream(file)) hash.update(chunk);
  return { size: info.size, sha256: hash.digest("hex") };
}

async function getMarker(directory: string): Promise<Marker | undefined> {
  try {
    const target = path.join(directory, "receipt.json");
    const info = await lstat(target);
    if (!info.isFile() || info.size > 4096) throw unknownOutcome();
    return markerSchema.parse(JSON.parse(await readFile(target, "utf8")));
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return undefined;
    throw unknownOutcome();
  }
}

async function putMarker(directory: string, marker: Marker) {
  const staging = path.join(directory, `${randomUUID()}.tmp`);
  await writeFile(staging, JSON.stringify(marker), { flag: "wx", flush: true });
  await rename(staging, path.join(directory, "receipt.json"));
}

export async function executeTelaStep(context: StepExecutionContext, service: TelaService, serve?: TelaServeRunner): Promise<Record<string, JsonValue>> {
  throwIfAborted(context.signal);
  const config = validateTelaStep(context.step);
  const resolved = resolveStepInputs(context.step, context.inputValues, context.stepValues);
  const inputs = scalarInput.safeParse(Object.fromEntries(Object.entries(resolved).map(([key, value]) => [key, value ?? undefined])));
  if (!inputs.success) throw inputError(`Tela 输入无效：${inputs.error.issues[0]?.path.join(".") ?? "prompt"}`);
  const { prompt, prompt_neg, seed, size, frames, audio } = inputs.data;
  const storyboard = normalizeTelaStoryboard(resolved.shots);
  if (Boolean(prompt) === Boolean(storyboard)) throw inputError("Tela 需要 prompt 或 shots 且不能同时提供");
  const useStoryboard = storyboard !== undefined;
  const kind = config.role === "image" ? "image" : "video";
  const root = await realpath(context.artifacts.directory);
  const media = Object.fromEntries(await Promise.all(Object.entries(mediaPorts).map(async ([key, value]) => [key, await mediaPaths(context.runId, root, key as keyof typeof mediaPorts, value, resolved[key])]))) as Record<keyof typeof mediaPorts, string[]>;
  const { references, guide, audio_input: sound, audio_reference: audioReference, first_frame: first, last_frame: last } = media;
  if ((kind === "image" && (guide.length || sound.length || audioReference.length || first.length || last.length || (frames !== undefined && frames !== 1) || (audio !== undefined && audio !== "none"))) ||
      (kind === "video" && frames !== undefined && frames < 5) ||
      (config.role === "fl2va" && (references.length || guide.length || audioReference.length)) || (config.role === "ref2va" && (first.length || last.length)) ||
      (audio === "forced" && !guide.length && !sound.length) || (sound.length && audio !== "forced") ||
      (audioReference.length && audio !== undefined && audio !== "generate")) throw inputError("Tela 的帧数或媒体组合与所选角色不匹配");
  if (storyboard && (config.role === "image" || prompt_neg !== undefined || seed !== undefined || frames !== undefined || audio !== undefined || Object.values(media).some(files => files.length > 0))) throw inputError("Tela shots 仅支持视频角色、全局尺寸和无额外媒体输入");

  const slot = createHash("sha256").update(JSON.stringify([context.step.id, context.workflowItemIndex, context.itemIndex])).digest("hex").slice(0, 32);
  const filename = `tela-${slot}.${kind === "image" ? "png" : "mp4"}`;
  const mediaDirectory = path.join(root, "outputs", "media");
  await mkdir(mediaDirectory, { recursive: true });
  if (!(insideTelaRoot(root, await realpath(mediaDirectory)))) throw unknownOutcome();
  const outputFile = path.join(mediaDirectory, filename);
  const result = { result: createRuntimeMediaValue(kind, [{ url: `/api/v1/runs/${context.runId}/media/${filename}` }]) };
  const settings = service.read();
  if (!settings.enabled) throw new HttpError(409, "Tela 未启用", "TELA_DISABLED");
  const mediaFingerprints = await Promise.all(Object.values(media).map(files => Promise.all(files.map(file => fileFingerprint(file)))));
  const fields = [settings.revision, config, inputs.data];
  const fingerprintOf = (parts: unknown[]) => createHash("sha256").update(JSON.stringify(parts)).digest("hex");
  // Keep new prompt-only receipts readable by earlier workbenches. A transitional writer
  // inserted a null storyboard field; accept that encoding only for the same prompt inputs.
  const request = fingerprintOf(storyboard ? [...fields, storyboard, mediaFingerprints] : [...fields, mediaFingerprints]);
  const privateRoot = path.join(root, "tela");
  await mkdir(privateRoot, { recursive: true });
  if (!(insideTelaRoot(root, await realpath(privateRoot)))) throw unknownOutcome();
  const directory = path.join(privateRoot, slot);
  const claim = () => mkdir(directory).catch(error => { if ((error as NodeJS.ErrnoException).code === "EEXIST") throw unknownOutcome(); throw error; });
  const source = context.resumeSourceDirectory && !context.rerunFromRunId ? await realpath(context.resumeSourceDirectory) : undefined;
  const previousRun = source && source !== root ? source : undefined;
  const localMarker = await getMarker(directory);
  const sourceMarker = localMarker === undefined && previousRun ? await getMarker(path.join(previousRun, "tela", slot)) : undefined;
  const marker = localMarker ?? sourceMarker;
  if (marker) {
    if (sourceMarker) {
      await claim();
      await putMarker(directory, { version: 1, state: "submitting", request });
    }
    if (marker.state !== "completed" || (marker.request !== request && (storyboard || marker.request !== fingerprintOf([...fields, null, mediaFingerprints])))) throw unknownOutcome();
    const priorFile = sourceMarker ? path.join(previousRun!, "outputs", "media", filename) : outputFile;
    const fingerprint = await fileFingerprint(priorFile, kind).catch(() => undefined);
    if (fingerprint?.size !== marker.size || fingerprint.sha256 !== marker.sha256) throw unknownOutcome();
    if (sourceMarker) {
      const copy = path.join(directory, filename);
      try {
        await copyFile(priorFile, copy);
        const copied = await fileFingerprint(copy, kind);
        if (copied.sha256 !== marker.sha256 || copied.size !== marker.size) throw unknownOutcome();
        throwIfAborted(context.signal);
        await rename(copy, outputFile);
        await putMarker(directory, marker);
      } finally { await rm(copy, { force: true }); }
    }
    return result;
  }

  const [executable, models] = await Promise.all([service.executable(settings), service.modelArguments(settings, config.role)]);
  throwIfAborted(context.signal);
  await claim();
  const promptFile = path.join(directory, "prompt.txt");
  const storyboardFile = path.join(directory, "storyboard.json");
  const negativeFile = path.join(directory, "negative.txt");
  const temporary = path.join(directory, filename);
  if (prompt) await writeFile(promptFile, prompt, { flag: "wx" });
  if (storyboard) await writeFile(storyboardFile, JSON.stringify({ shots: storyboard }), { flag: "wx" });
  if (prompt_neg) await writeFile(negativeFile, prompt_neg, { flag: "wx" });
  const args = ["render", "--models", settings.modelsPath, ...models, "--device", String(settings.device), "--vram-budget", config.vramBudget ?? settings.vramBudget,
    "--preview", "off", ...(useStoryboard ? ["--shots", `@${storyboardFile}`] : ["--prompt", `@${promptFile}`]), "-o", temporary];
  if (prompt_neg) args.push("--prompt-neg", `@${negativeFile}`);
  if (seed !== undefined) args.push("--seed", String(seed));
  if (size) args.push("--size", size);
  if (frames !== undefined || kind === "image") args.push("--frames", String(frames ?? 1));
  if (sound.length) args.push("--audio", sound[0]);
  else if (audio || kind === "image") args.push("--audio", audio ?? "none");
  const referenceSize = `:${config.referenceMegapixels ?? 1}mp`;
  for (const reference of references) args.push("--ref", reference + referenceSize);
  if (guide.length) args.push("--ref", guide[0]);
  if (audioReference.length) args.push("--ref", audioReference[0]);
  if (first.length) args.push("--first-frame", first[0]);
  if (last.length) args.push("--last-frame", last[0]);
  for (const [flag, value] of stepOptionPairs(config)) args.push(`--${flag}`, value);
  const modelOptions = telaModelOptions(models);
  const serveOptions = [...modelOptions, ...stepOptionPairs(config).filter(([key]) => key !== "cfg").map(([key, value]) => `${key}=${value}`)];
  const timeoutMs = Math.min(settings.timeoutMinutes, normalizeWorkflowTimeoutMinutes(context.settings.workflowTimeoutMinutes)) * 60000;
  const deadline = Date.now() + timeoutMs;
  let acknowledgedServe = false;
  const serveRequest: TelaServeRequest = {
    role: config.role, executable, modelsPath: settings.modelsPath, device: settings.device,
    prompt: prompt ?? "", promptNeg: prompt_neg, out: temporary,
    refs: [...references.map(reference => reference + referenceSize), ...guide, ...sound, ...audioReference],
    firstFrame: first[0], lastFrame: last[0], size,
    frames: frames !== undefined || kind === "image" ? (frames ?? 1) : undefined,
    seed, cfg: config.cfg, audio: sound.length ? audio : (audio ?? (kind === "image" ? "none" : undefined)),
    options: serveOptions,
    startupOptions: modelOptions,
    // Include every request field that becomes an engine option in serve's effective option list.
    // refs, seed, frames and prompt affect inputs only; vram/audio/frame options affect h3_set.
    modelSignature: JSON.stringify([config.role, serveOptions, config.vramBudget ?? settings.vramBudget, audio ?? null, first[0] ?? null, last[0] ?? null, size ?? null]),
    vramBudget: config.vramBudget ?? settings.vramBudget,
    timeoutMs, idleFreeSeconds: settings.serveIdleFreeSeconds, signal: context.signal,
    onSpawn: async receipt => {
      acknowledgedServe = true;
      await putMarker(directory, { version: 1, state: "running", request, pid: receipt.pid, port: receipt.port });
    },
  };
  await putMarker(directory, { version: 1, state: "submitting", request });
  try {
    let served = false;
    if (settings.serveEnabled && !useStoryboard) {
      if (serve) {
        try {
          await serve.render(serveRequest);
          served = true;
        } catch (error) {
          if (!(error instanceof TelaServeUnavailableError) || acknowledgedServe) throw error;
          log("warn", "tela.serve_fallback", { error: error.message });
        }
      } else {
        log("warn", "tela.serve_unavailable", { reason: "manager missing" });
      }
    } else if (useStoryboard) {
      log("info", "tela.storyboard_cli_fallback", { runId: context.runId, stepId: context.step.id });
    }
    if (!served) {
      const remaining = deadline - Date.now();
      if (remaining <= 0) throw new HttpError(504, "Tela 请求超时", "TELA_PROCESS_TIMEOUT");
      const response = await service.command(executable, args, {
        modelsPath: settings.modelsPath, signal: context.signal, timeoutMs: remaining,
        onSpawn: pid => putMarker(directory, { version: 1, state: "running", request, pid }),
      });
      throwIfAborted(context.signal);
      if (response.code !== 0) throw new HttpError(502, `Tela render 失败（退出码 ${response.code ?? "未知"}）`, "TELA_RENDER_FAILED");
    }
    throwIfAborted(context.signal);
    const fingerprint = await fileFingerprint(temporary, kind).catch(() => { throw new HttpError(502, "Tela 未生成有效的 PNG 或 MP4", "TELA_INVALID_OUTPUT"); });
    throwIfAborted(context.signal);
    await rename(temporary, outputFile);
    await putMarker(directory, { version: 1, state: "completed", request, ...fingerprint });
    return result;
  } finally {
    await Promise.all([temporary, promptFile, storyboardFile, negativeFile].map(file => rm(file, { force: true }).catch(() => undefined)));
  }
}
