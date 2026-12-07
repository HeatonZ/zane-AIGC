import { createHash } from "node:crypto";
import { copyFile, lstat, mkdir, readFile, realpath, stat } from "node:fs/promises";
import path from "node:path";
import { qwenTtsSettingsSchema, qwenTtsStepConfigSchema, type QwenTtsReadiness, type QwenTtsSettings, type QwenTtsStepConfig, updateQwenTtsSettings } from "../domain/qwenTtsContracts.js";
import type { JsonValue, RunStep } from "../domain/types.js";
import { resolveStepInputs } from "../domain/workflowValues.js";
import { HttpError } from "../errors.js";
import { createRuntimeMediaValue, runtimeMediaItems } from "../runtimeValue.js";
import type { SqliteStore } from "../storage/sqliteStore.js";
import { throwIfAborted } from "../execution/cancellation.js";
import { runQwenTtsCommand, type QwenTtsCommand, type QwenTtsRunnerInput } from "../execution/qwenTtsProcess.js";
import type { StepExecutionContext } from "../execution/workflowExecutor.js";
import { normalizeWorkflowTimeoutMinutes, workflowTimeoutMs } from "../config.js";

const SYSTEM = "@zane-system";
const COLLECTION = "settings";
const ID = "qwen-tts";
const defaults = { revision: 0, enabled: false, pythonPath: "", runnerPath: "", modelPath: "", device: "cuda:0", timeoutSeconds: 600 } satisfies Omit<QwenTtsSettings, "id" | "format" | "configured" | "nextAction">;
type SavedSettings = Omit<QwenTtsSettings, "id" | "format" | "configured" | "nextAction">;
export type { QwenTtsCommand } from "../execution/qwenTtsProcess.js";

function invalid(message: string, code = "QWEN_TTS_INVALID_CONFIG"): never { throw new HttpError(400, message, code); }
function inside(root: string, candidate: string) { const relative = path.relative(root, candidate); return Boolean(relative && relative !== ".." && !relative.startsWith(".." + path.sep) && !path.isAbsolute(relative)); }
function outputInvalid(message: string): never { throw new HttpError(502, message, "QWEN_TTS_OUTPUT_INVALID"); }

export class QwenTtsService {
  constructor(private readonly store: SqliteStore, readonly command: QwenTtsCommand = runQwenTtsCommand) {}

  private current(): SavedSettings { return { ...defaults, ...this.store.getDocument<Partial<SavedSettings>>(SYSTEM, COLLECTION, ID) }; }
  read(): QwenTtsSettings {
    const current = this.current();
    return qwenTtsSettingsSchema.parse({ ...current, id: ID, format: "zane-studio.qwen-tts/v1", configured: Boolean(current.pythonPath && current.runnerPath && current.modelPath), nextAction: "check_qwen_tts" });
  }
  update(input: unknown, authorize = () => {}): QwenTtsSettings {
    const parsed = updateQwenTtsSettings.safeParse(input);
    if (!parsed.success) invalid("Qwen3-TTS 配置无效");
    try { this.store.putDocumentChecked(SYSTEM, COLLECTION, { id: ID, ...parsed.data }, parsed.data.revision, authorize); }
    catch (error) { if (error instanceof Error && error.message === "DOCUMENT_CONFLICT") throw new HttpError(409, "Qwen3-TTS 配置已变化，请重新读取同一配置后核对", "RESOURCE_REVISION_CONFLICT"); throw error; }
    return this.read();
  }
  async check(signal?: AbortSignal): Promise<QwenTtsReadiness> {
    const settings = this.read();
    const checks: QwenTtsReadiness["checks"] = [];
    const check = (code: string, status: "pass" | "warn" | "fail", message: string) => checks.push({ code, status, message: message.slice(0, 500) });
    const pythonExists = Boolean(settings.pythonPath && (await stat(settings.pythonPath).catch(() => undefined))?.isFile());
    const runnerExists = Boolean(settings.runnerPath && (await stat(settings.runnerPath).catch(() => undefined))?.isFile());
    const modelInfo = settings.modelPath ? await stat(settings.modelPath).catch(() => undefined) : undefined;
    const modelExists = Boolean(modelInfo && (modelInfo.isDirectory() || modelInfo.isFile()));
    if (!settings.enabled) check("QWEN_TTS_DISABLED", "warn", "Qwen3-TTS 未启用");
    if (!settings.configured) check("QWEN_TTS_NOT_CONFIGURED", "fail", "请先配置 Python、runner 和模型路径");
    if (pythonExists) check("QWEN_TTS_PYTHON_OK", "pass", "Python 入口存在"); else check("QWEN_TTS_PYTHON_MISSING", "fail", "Python 入口不存在");
    if (runnerExists) check("QWEN_TTS_RUNNER_OK", "pass", "runner 脚本存在"); else check("QWEN_TTS_RUNNER_MISSING", "fail", "runner 脚本不存在");
    if (modelExists) check("QWEN_TTS_MODEL_OK", "pass", "模型路径存在"); else check("QWEN_TTS_MODEL_MISSING", "fail", "模型路径不存在");
    if (signal?.aborted) throw signal.reason;
    return { revision: settings.revision, configured: settings.configured, enabled: settings.enabled, ready: settings.enabled && settings.configured && pythonExists && runnerExists && modelExists, pythonExists, runnerExists, modelExists, checks };
  }

  async execute(context: StepExecutionContext): Promise<Record<string, JsonValue>> {
    throwIfAborted(context.signal);
    const settings = this.read();
    if (!settings.enabled) throw new HttpError(409, "Qwen3-TTS 未启用", "QWEN_TTS_DISABLED");
    if (!settings.configured) throw new HttpError(409, "Qwen3-TTS 尚未配置", "QWEN_TTS_NOT_CONFIGURED");
    const config = qwenTtsStepConfigSchema.safeParse(context.step.capabilityConfig ?? {});
    if (!config.success) invalid("Qwen3-TTS 步骤配置无效");
    const resolved = resolveStepInputs(context.step, context.inputValues, context.stepValues);
    const text = typeof resolved.text === "string" ? resolved.text.trim() : "";
    if (!text || text.length > 32_000) invalid("Qwen3-TTS 文本不能为空且最多32000字", "QWEN_TTS_INVALID_INPUT");
    const references = runtimeMediaItems(resolved.reference_audio, "audio");
    const requestedMode = typeof resolved.mode === "string" ? resolved.mode.trim() : "";
    if (requestedMode && !["auto", "custom_voice", "voice_design", "voice_clone"].includes(requestedMode)) invalid("Qwen3-TTS 生成模式无效", "QWEN_TTS_INVALID_INPUT");
    const voiceDescription = typeof resolved.voice_description === "string" ? resolved.voice_description.trim() : "";
    // auto: reference audio wins, then a voice description, then the preset speaker.
    const mode = requestedMode === "auto" || requestedMode === ""
      ? references.length ? "voice_clone" : voiceDescription ? "voice_design" : "custom_voice"
      : requestedMode;
    if (references.length > 1 || (mode === "voice_clone" && references.length !== 1)) invalid("voice_clone 必须提供一个当前运行的参考音频", "QWEN_TTS_REFERENCE_INVALID");
    const referenceAudioPath = references[0] ? await this.currentRunAudioPath(context, references[0].locator) : undefined;
    const slot = createHash("sha256").update(JSON.stringify([context.step.id, context.workflowItemIndex, context.itemIndex])).digest("hex").slice(0, 24);
    const workspace = path.join(context.artifacts.directory, "qwen-tts", slot);
    const outputDirectory = path.join(context.artifacts.directory, "outputs", "media");
    await mkdir(workspace, { recursive: true });
    await mkdir(outputDirectory, { recursive: true });
    const outputPath = path.join(workspace, "output.wav");
    const voice = typeof resolved.voice === "string" && resolved.voice.trim() ? resolved.voice.trim() : config.data.voice;
    const numberInput = (key: string, maximum: number) => typeof resolved[key] === "number" && Number.isFinite(resolved[key]) && resolved[key] >= 0 && resolved[key] <= maximum ? resolved[key] as number : undefined;
    const sampling = {
      ...(config.data.seed !== undefined ? { seed: config.data.seed } : numberInput("seed", 2_147_483_647) !== undefined ? { seed: numberInput("seed", 2_147_483_647) } : {}),
      ...(config.data.topK !== undefined ? { topK: config.data.topK } : numberInput("top_k", 100) !== undefined ? { topK: numberInput("top_k", 100) } : {}),
      ...(config.data.topP !== undefined ? { topP: config.data.topP } : numberInput("top_p", 1) !== undefined ? { topP: numberInput("top_p", 1) } : {}),
      ...(config.data.temperature !== undefined ? { temperature: config.data.temperature } : numberInput("temperature", 2) !== undefined ? { temperature: numberInput("temperature", 2) } : {}),
      ...(config.data.repetitionPenalty !== undefined ? { repetitionPenalty: config.data.repetitionPenalty } : numberInput("repetition_penalty", 2) !== undefined ? { repetitionPenalty: numberInput("repetition_penalty", 2) } : {}),
      ...(config.data.maxNewTokens !== undefined ? { maxNewTokens: config.data.maxNewTokens } : numberInput("max_new_tokens", 8192) !== undefined ? { maxNewTokens: numberInput("max_new_tokens", 8192) } : {}),
    };
    const instruct = mode === "voice_design"
      ? voiceDescription || config.data.instruct
      : typeof resolved.instruct === "string" && resolved.instruct.trim() ? resolved.instruct.trim() : config.data.instruct;
    const input: QwenTtsRunnerInput = { text, mode, model: config.data.model ?? "", modelPath: settings.modelPath, device: settings.device, outputPath, ...sampling, ...(config.data.language ? { language: config.data.language } : {}), ...(voice ? { voice } : {}), ...(instruct ? { instruct } : {}), ...(referenceAudioPath ? { referenceAudioPath } : {}), ...(typeof resolved.reference_text === "string" ? { referenceText: resolved.reference_text } : {}) };
    const timeoutMs = Math.min(settings.timeoutSeconds * 1000, workflowTimeoutMs(normalizeWorkflowTimeoutMinutes(context.settings.workflowTimeoutMinutes)));
    const response = await this.command(settings.pythonPath, settings.runnerPath, input, { signal: context.signal, timeoutMs });
    if (response.code !== 0) throw new HttpError(502, `Qwen3-TTS runner 失败（退出码 ${response.code ?? "未知"}）`, "QWEN_TTS_PROCESS_FAILED");
    let payload: unknown;
    try { payload = JSON.parse(response.stdout); } catch {
      // Third-party libraries sometimes print to stdout before the receipt.
      // Accept the last JSON object that actually carries `audioPath`.
      const lines = response.stdout.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
      for (let index = lines.length - 1; index >= 0; index -= 1) {
        try {
          const candidate = JSON.parse(lines[index]!);
          if (typeof candidate === "object" && candidate !== null && typeof (candidate as { audioPath?: unknown }).audioPath === "string") { payload = candidate; break; }
        } catch { /* keep scanning */ }
      }
      if (payload === undefined) return outputInvalid("Qwen3-TTS runner 未返回可识别的 JSON");
    }
    const audioPath = typeof payload === "object" && payload !== null && typeof (payload as { audioPath?: unknown }).audioPath === "string" ? (payload as { audioPath: string }).audioPath : "";
    const resolvedAudio = audioPath && await realpath(audioPath).catch(() => undefined);
    const resolvedWorkspace = await realpath(workspace).catch(() => undefined);
    if (!resolvedAudio || !resolvedWorkspace || !inside(resolvedWorkspace, resolvedAudio) || !(await lstat(resolvedAudio).catch(() => undefined))?.isFile()) return outputInvalid("Qwen3-TTS 输出文件越出 runner 工作目录或不存在");
    const header = await readFile(resolvedAudio).then(bytes => bytes.subarray(0, 12)).catch(() => Buffer.alloc(0));
    if (header.subarray(0, 4).toString("ascii") !== "RIFF" || header.subarray(8, 12).toString("ascii") !== "WAVE") return outputInvalid("Qwen3-TTS 输出不是有效 WAV");
    throwIfAborted(context.signal);
    const safeStep = context.step.id.replace(/[^A-Za-z0-9_.-]/g, "_").slice(0, 80) || "step";
    const filename = `qwen-tts-${safeStep}-${slot}.wav`;
    await copyFile(resolvedAudio, path.join(outputDirectory, filename));
    const url = `/api/v1/runs/${context.runId}/media/${encodeURIComponent(filename)}`;
    return { audio: createRuntimeMediaValue("audio", [{ filename, url, previewUrl: url }]) };
  }

  private async currentRunAudioPath(context: StepExecutionContext, locator: { type: string; value?: string }) {
    let candidatePath: string | undefined;
    if (locator.type === "path" && locator.value) candidatePath = locator.value;
    if (locator.type === "url" && locator.value) {
      const match = /^\/api\/(?:v1|workflows)\/runs\/([^/]+)\/media\/([A-Za-z0-9_.-]+)$/.exec(locator.value);
      if (match?.[1] === context.runId) candidatePath = path.join(context.artifacts.directory, "outputs", "media", match[2]);
    }
    if (!candidatePath) throw new HttpError(400, "参考音频必须来自当前运行归档", "QWEN_TTS_REFERENCE_INVALID");
    const candidate = await realpath(candidatePath).catch(() => undefined);
    const roots = await Promise.all(["inputs/files", "outputs/media"].map(relative => realpath(path.join(context.artifacts.directory, relative)).catch(() => undefined)));
    if (!candidate || !roots.some(root => root && (candidate === root || inside(root, candidate))) || !(await lstat(candidate).catch(() => undefined))?.isFile()) throw new HttpError(400, "参考音频必须来自当前运行归档", "QWEN_TTS_REFERENCE_INVALID");
    return candidate;
  }
}

export function validateQwenTtsStep(step: RunStep): QwenTtsStepConfig {
  const parsed = qwenTtsStepConfigSchema.safeParse(step.capabilityConfig ?? {});
  if (!parsed.success) invalid("Qwen3-TTS 步骤配置无效");
  const output = step.outputs?.[0];
  if (step.outputs?.length !== 1 || output?.key !== "audio" || output.type !== "audio_list") invalid("Qwen3-TTS 只允许一个 audio 音频输出", "QWEN_TTS_INVALID_OUTPUT");
  const audio = step.inputs?.find(input => input.key === "reference_audio");
  if (audio && audio.referenceType !== "audio_list") invalid("Qwen3-TTS 参考音频必须声明为 audio_list", "QWEN_TTS_REFERENCE_INVALID");
  if (parsed.data.mode === "voice_clone" && !audio) invalid("voice_clone 步骤必须声明 reference_audio", "QWEN_TTS_REFERENCE_INVALID");
  return parsed.data;
}
