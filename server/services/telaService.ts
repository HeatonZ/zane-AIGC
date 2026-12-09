import { lstat, readdir, realpath, stat } from "node:fs/promises";
import path from "node:path";
import { isTelaLoraFile, isTelaModelName, telaInventoryQuery, updateTelaSettings, type TelaDirectory, type TelaReadiness, type TelaRole, type TelaSettings } from "../domain/telaContracts.js";
import { HttpError } from "../errors.js";
import { runTelaCommand, type TelaCommand } from "../execution/telaProcess.js";
import type { SqliteStore } from "../storage/sqliteStore.js";

const defaultSettings = {
  revision: 0, enabled: false, executablePath: "D:\\soft\\tela\\tela.exe", modelsPath: "D:\\project\\comfyui\\models",
  checkpoints: {}, textEncoder: "qwen3vl_32b_minimax_h3_int8_convrot.safetensors",
  videoVae: "minimax_h3_video_vae_fp16.safetensors", audioVae: "minimax_h3_audio_vae_fp32.safetensors",
  device: 0, vramBudget: "auto", timeoutMinutes: 120, serveEnabled: false, serveIdleFreeSeconds: 180,
} as const;
const system = "@zane-system";
const collection = "settings";
const id = "tela";
type SavedTela = Omit<TelaSettings, "configured" | "format" | "nextAction">;

export function insideTelaRoot(root: string, file: string) {
  const relative = path.relative(root, file);
  return Boolean(relative && relative !== ".." && !relative.startsWith(".." + path.sep) && !path.isAbsolute(relative));
}

/** Converts the one-shot flag pairs (for example ["--checkpoint", "/a"]) to serve options. */
export function telaModelOptions(flags: string[]) {
  const options: string[] = [];
  for (let index = 0; index + 1 < flags.length; index += 2) options.push(`${flags[index]!.slice(2)}=${flags[index + 1]}`);
  return options;
}

function requiredAssets(settings: TelaSettings, role: TelaRole) {
  const checkpoint = settings.checkpoints[role];
  if (!checkpoint) throw new HttpError(409, `Tela 尚未配置 ${role} 权重`, "TELA_NOT_CONFIGURED");
  return [
    ["checkpoint", "diffusion_models", checkpoint], ["text-encoder", "text_encoders", settings.textEncoder],
    ["video-vae", "vae", settings.videoVae],
    ...(role === "image" ? (settings.imageVae ? [["image-vae", "vae", settings.imageVae]] : []) : [
      ["audio-vae", "vae", settings.audioVae], ...(settings.videoVaeDecoder ? [["video-vae-decode", "vae", settings.videoVaeDecoder]] : []),
    ]),
  ];
}

export class TelaService {
  constructor(
    private readonly store: SqliteStore,
    readonly command: TelaCommand = runTelaCommand,
    private readonly onSettingsChanged?: (settings: TelaSettings) => void,
  ) {}

  read(): TelaSettings {
    const saved = this.store.getDocument<SavedTela>(system, collection, id);
    return { ...defaultSettings, ...saved, id, format: "zane-studio.tela/v1", configured: Boolean(saved && Object.keys(saved.checkpoints).length), nextAction: "check_tela" };
  }

  update(input: unknown, authorize = () => {}): TelaSettings {
    const parsed = updateTelaSettings.safeParse(input);
    if (!parsed.success || !path.isAbsolute(parsed.data.executablePath) || !path.isAbsolute(parsed.data.modelsPath) || (process.platform === "win32" && path.extname(parsed.data.executablePath).toLowerCase() !== ".exe") || Object.keys(parsed.data.loras ?? {}).some(role => !parsed.data.checkpoints[role as TelaRole])) {
      throw new HttpError(400, "Tela 配置需要当前 revision、绝对路径和有效的模型文件名", "TELA_INVALID_SETTINGS");
    }
    const { revision, ...config } = parsed.data;
    try { this.store.putDocumentChecked(system, collection, { ...config, id, revision }, revision, authorize); }
    catch (error) {
      if (error instanceof Error && error.message === "DOCUMENT_CONFLICT") throw new HttpError(409, "Tela 配置已变化，请重新读取同一配置后核对", "RESOURCE_REVISION_CONFLICT");
      throw error;
    }
    const saved = this.read();
    this.onSettingsChanged?.(saved);
    return saved;
  }

  private async modelDirectory(settings: TelaSettings, directory: string) {
    const root = await realpath(settings.modelsPath).catch(() => undefined);
    if (!root || !(await stat(root).catch(() => undefined))?.isDirectory()) throw new HttpError(409, "Tela 模型根目录不存在", "TELA_MODELS_MISSING");
    const folder = await realpath(path.join(root, directory)).catch(() => undefined);
    return folder && insideTelaRoot(root, folder) && (await stat(folder).catch(() => undefined))?.isDirectory() ? folder : undefined;
  }

  async inventory(input: unknown) {
    const parsed = telaInventoryQuery.safeParse(input);
    if (!parsed.success) throw new HttpError(400, "Tela 模型目录或分页参数无效", "TELA_INVALID_SETTINGS");
    const { directory, offset, limit } = parsed.data;
    const settings = this.read();
    const folder = await this.modelDirectory(settings, directory);
    const nested = directory === "loras";
    const names = folder ? (await readdir(folder, { withFileTypes: true, recursive: nested })).filter(entry => entry.isFile()).map(entry =>
      path.relative(folder, path.join(entry.parentPath, entry.name)).split(path.sep).join("/"),
    ).filter(nested ? isTelaLoraFile : isTelaModelName).sort() : [];
    const items = folder ? (await Promise.all(names.slice(offset, offset + limit).map(async name => {
      const info = await lstat(path.join(folder, name)).catch(() => undefined);
      return info?.isFile() ? { name, bytes: info.size, modifiedAt: info.mtime.toISOString() } : undefined;
    }))).filter(item => item !== undefined) : [];
    return { revision: settings.revision, directory, items, nextOffset: offset + limit < names.length ? offset + limit : null };
  }

  async executable(settings: TelaSettings) {
    if (!path.isAbsolute(settings.executablePath)) throw new HttpError(409, "Tela CLI 路径无效", "TELA_EXECUTABLE_MISSING");
    const info = await stat(settings.executablePath).catch(() => undefined);
    if (!info) throw new HttpError(409, "Tela CLI 文件不存在", "TELA_EXECUTABLE_MISSING");
    if (!info.isFile()) throw new HttpError(409, "Tela CLI 路径未指向文件", "TELA_EXECUTABLE_NOT_FILE");
    return realpath(settings.executablePath);
  }

  async modelArguments(settings: TelaSettings, role: TelaRole) {
    const flags: string[] = [];
    for (const [flag, directory, name] of requiredAssets(settings, role)) {
      const folder = await this.modelDirectory(settings, directory as TelaDirectory);
      const file = folder && isTelaModelName(name) ? await realpath(path.join(folder, name)).catch(() => undefined) : undefined;
      if (!folder || !file || !insideTelaRoot(folder, file) || !(await stat(file).catch(() => undefined))?.isFile()) throw new HttpError(409, `Tela 模型缺失或不可读取：${directory}/${name}`, "TELA_MODEL_FILE_MISSING");
      flags.push(`--${flag}`, file);
    }
    if (role === "image" && !settings.imageVae) flags.push("--image-vae", "off");
    flags.push("--lora", "none");
    const lora = settings.loras?.[role];
    if (lora) {
      const folder = await this.modelDirectory(settings, "loras");
      const file = folder && isTelaLoraFile(lora.file) ? await realpath(path.join(folder, lora.file)).catch(() => undefined) : undefined;
      if (!folder || !file || !insideTelaRoot(folder, file) || !(await stat(file).catch(() => undefined))?.isFile()) throw new HttpError(409, `Tela LoRA 缺失或不可读取：loras/${lora.file}`, "TELA_MODEL_FILE_MISSING");
      flags.push("--lora", `${file}:${lora.strength}`);
    }
    return flags;
  }

  async check(signal?: AbortSignal): Promise<TelaReadiness> {
    const settings = this.read();
    const result: TelaReadiness = { revision: settings.revision, configured: settings.configured, enabled: settings.enabled, ready: false, executable: settings.executablePath, modelsRoot: settings.modelsPath, version: null, doctor: null, checks: [] };
    const add = (code: string, status: "pass" | "warn" | "fail", message: string) => result.checks.push({ code, status, message: message.slice(0, 500) });
    const failed = (error: unknown, fallback: string) => add(error instanceof HttpError && error.code ? error.code : fallback, "fail", error instanceof Error ? error.message : "Tela 检查失败");
    if (!settings.enabled) add("TELA_DISABLED", "warn", "Tela 未启用");
    if (!settings.configured) add("TELA_NOT_CONFIGURED", "fail", "请先指定至少一个 checkpoint");
    try { await this.modelDirectory(settings, "diffusion_models"); } catch (error) { failed(error, "TELA_MODELS_MISSING"); }
    for (const role of Object.keys(settings.checkpoints) as TelaRole[]) {
      try { await this.modelArguments(settings, role); add("TELA_MODEL_FILES_OK", "pass", `${role} 的已配置文件存在`); }
      catch (error) { failed(error, "TELA_MODEL_FILE_MISSING"); }
    }
    let executable: string;
    try { executable = await this.executable(settings); }
    catch (error) { failed(error, "TELA_EXECUTABLE_MISSING"); return result; }
    for (const [probe, args, timeoutMs] of [
      ["VERSION", ["--version"], 10000], ["DOCTOR", ["doctor", "--json", "--device", String(settings.device), "--models", settings.modelsPath], 60000],
    ] as const) {
      try {
        const response = await this.command(executable, [...args], { modelsPath: settings.modelsPath, timeoutMs, signal });
        if (probe === "VERSION") {
          if (response.code !== 0 || !response.stdout.trim()) throw new Error("Tela --version 未返回版本");
          result.version = response.stdout.trim().slice(0, 200);
          add("TELA_VERSION_OK", "pass", result.version);
          continue;
        }
        let value;
        try { value = JSON.parse(response.stdout); if (typeof value?.ok !== "boolean") throw new Error(); }
        catch { add("TELA_DOCTOR_INVALID_JSON", "fail", "Tela doctor 未返回可识别的 JSON"); continue; }
        result.doctor = { ok: value.ok && response.code === 0, gpu: value.gpu?.ok === true, support: String(value.gpu?.support ?? "unknown").slice(0, 40), ffmpeg: value.media?.ffmpeg ?? null, ffprobe: value.media?.ffprobe ?? null };
        if (!result.doctor.gpu) add("TELA_DEVICE_UNSUPPORTED", "fail", "Tela 无法使用所选 CUDA 设备");
        else if (result.doctor.support !== "supported") add("TELA_DEVICE_UNTESTED", "warn", "Tela doctor 将该 CUDA 设备标为未测试");
        add(result.doctor.ok ? "TELA_DOCTOR_OK" : "TELA_DOCTOR_FAILED", result.doctor.ok ? "pass" : "fail", result.doctor.ok ? "Tela doctor 通过" : "Tela doctor 报告环境或模型缺项");
      } catch (error) {
        if (signal?.aborted) throw error;
        const timedOut = error instanceof HttpError && error.code === "TELA_PROCESS_TIMEOUT";
        add(`TELA_${probe}_${timedOut ? "TIMEOUT" : "FAILED"}`, "fail", timedOut ? "Tela 检查超时" : "Tela 检查执行失败");
      }
    }
    result.ready = result.enabled && result.checks.every(check => check.status !== "fail");
    return result;
  }
}
