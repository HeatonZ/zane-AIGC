import * as z from "zod/v4";
import { HttpError } from "../errors.js";

const promptText = z.string().min(1).max(16000).refine(value => Boolean(value.trim()) && !value.includes("\0"));
export const telaShot = z.strictObject({ prompt: promptText, seconds: z.number().finite().min(1).max(30) });
export const telaStoryboard = z.array(telaShot).min(1).max(60).refine(shots => shots.reduce((sum, shot) => sum + shot.seconds, 0) <= 300);
export function normalizeTelaStoryboard(value: unknown) {
  if (value === undefined || value === null || value === "") return undefined;
  if (Array.isArray(value) && value.length === 0) return undefined;
  const parsed = telaStoryboard.safeParse(value);
  if (!parsed.success) throw new HttpError(400, "Tela shots 输入无效", "TELA_INVALID_INPUT");
  return parsed.data;
}

export const telaRole = z.enum(["fl2va", "ref2va", "image"]);
export type TelaRole = z.infer<typeof telaRole>;
export const telaDirectory = z.enum(["diffusion_models", "text_encoders", "vae", "loras"]);
export type TelaDirectory = z.infer<typeof telaDirectory>;
const modelName = z.string().max(255).regex(/^(?!.*\.\.)(?![ .])[^<>:"/\\|?*\p{Cc}]+\.safetensors$/iu);
const loraFile = z.string().max(512).refine(value => {
  const parts = value.split("/");
  return modelName.safeParse(parts.pop()).success && parts.every(part => /^[\p{L}\p{N}_-]+(?:[ .][\p{L}\p{N}_-]+)*$/u.test(part));
}).describe("loras 目录内的相对文件名，子目录使用 /，例如 h3/model.safetensors。");
const telaLora = z.strictObject({ file: loraFile, strength: z.number().min(0).max(2).default(1) });
const localPath = z.string().trim().max(1024).regex(/^(?:[a-zA-Z]:[/\\]|\/(?!\/))[^\p{Cc}]+$/u);
export const telaVramBudget = z.enum(["auto", "6gb", "8gb", "12gb", "16gb"]);
export const telaConfig = z.strictObject({
  enabled: z.boolean(),
  executablePath: localPath,
  modelsPath: localPath,
  checkpoints: z.partialRecord(telaRole, modelName),
  loras: z.partialRecord(telaRole, telaLora).optional().describe("每个已配置角色可选一个 LoRA；省略时清除对应角色的 LoRA。"),
  textEncoder: modelName,
  videoVae: modelName,
  videoVaeDecoder: modelName.optional(),
  audioVae: modelName,
  imageVae: modelName.optional(),
  device: z.int().min(0).max(15).default(0),
  vramBudget: telaVramBudget.default("auto"),
  timeoutMinutes: z.int().min(1).max(24 * 60).default(120),
  serveEnabled: z.boolean().default(false).describe("是否由工作台托管常驻 tela serve；关闭时每次运行启动独立 CLI。"),
  serveIdleFreeSeconds: z.int().min(0).max(3600).default(180).describe("Tela 空闲后释放显存的秒数；默认 180，0 表示只由其他 GPU 步骤显式触发。"),
});
export const telaSettingsQuery = z.strictObject({});
export const updateTelaSettings = telaConfig.extend({ revision: z.int().nonnegative().describe("当前 revision，初始为 0。冲突或响应丢失后先读同一单例对账。") });
export const telaSettingsSchema = updateTelaSettings.extend({
  id: z.literal("tela"), format: z.literal("zane-studio.tela/v1"), configured: z.boolean(), nextAction: z.literal("check_tela"),
});
export type TelaSettings = z.infer<typeof telaSettingsSchema>;
export const telaInventoryQuery = z.strictObject({
  directory: telaDirectory,
  offset: z.coerce.number<string | number>().int().nonnegative().max(100_000).default(0),
  limit: z.coerce.number<string | number>().int().min(1).max(100).default(50),
});
export const telaInventorySchema = z.strictObject({
  revision: z.int().nonnegative(), directory: telaDirectory,
  items: z.array(z.strictObject({ name: z.union([modelName, loraFile]), bytes: z.int().nonnegative(), modifiedAt: z.string() })),
  nextOffset: z.int().nonnegative().nullable(),
});
export const telaReadinessSchema = z.strictObject({
  revision: z.int().nonnegative(), configured: z.boolean(), enabled: z.boolean(), ready: z.boolean(),
  executable: z.string(), modelsRoot: z.string(), version: z.string().nullable(),
  doctor: z.strictObject({ ok: z.boolean(), gpu: z.boolean(), support: z.string(), ffmpeg: z.boolean().nullable(), ffprobe: z.boolean().nullable() }).nullable(),
  checks: z.array(z.strictObject({ code: z.string(), status: z.enum(["pass", "warn", "fail"]), message: z.string().max(500) })),
});
export type TelaReadiness = z.infer<typeof telaReadinessSchema>;
export const telaStepConfig = z.strictObject({
  role: telaRole,
  sampler: z.enum(["lcm", "euler", "piflow"]).optional(),
  steps: z.int().min(1).max(200).optional(),
  knots: z.array(z.number().min(0).max(1)).min(2).max(201).refine(values =>
    values[0] === 1 && values.at(-1) === 0 && values.every((value, index) => index === 0 || value < values[index - 1]!),
  ).optional().describe("严格递减的 sigma 数组，从 1 到 0；同时指定 steps 时须等于数组长度减 1。"),
  cfg: z.number().min(0).max(20).optional(),
  shift: z.string().regex(/^\d+(?:\.\d+)?\/\d+(?:\.\d+)?$/).refine(value => value.split("/").every(part => Number(part) > 0 && Number.isFinite(Number(part)))).optional(),
  spark: z.boolean().optional(),
  stepCache: z.enum(["off", "reuse", "tea", "taylor"]).optional(),
  stepCacheThreshold: z.number().min(0).max(1).optional(),
  windowFrames: z.int().min(0).max(1000).optional(),
  windowOverlap: z.int().min(0).max(1000).optional(),
  windowBlend: z.enum(["auto", "average", "pin"]).optional(),
  refTokens: z.enum(["full", "codec", "pcrg"]).optional(),
  refCache: z.enum(["off", "auto", "dna"]).optional().describe("Ref2VA 的 DnA 参考缓存；auto 由 Tela 决定是否启用。"),
  attnQuant: z.enum(["fp8", "fp4"]).optional().describe("视频注意力量化；fp4 需要 RTX 50 系 Blackwell（sm_120+）。"),
  referenceMegapixels: z.number().min(0.05).max(4).default(1).describe("参考图上限（MP）；范围 0.05–4，默认 1 MP。按原比例缩小每张 --ref 图片，不放大；显式设置可调整，引导视频和参考音频不受影响。"),
  vramBudget: telaVramBudget.optional(),
}).refine(config => !config.knots || config.steps === undefined || config.steps === config.knots.length - 1);
export type TelaStepConfig = z.infer<typeof telaStepConfig>;

export function isTelaModelName(name: string) { return modelName.safeParse(name).success; }
export function isTelaLoraFile(name: string) { return loraFile.safeParse(name).success; }
