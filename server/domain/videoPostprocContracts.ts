import * as z from "zod/v4";
import { HttpError } from "../errors.js";

/** The host operation is deliberately a closed vocabulary. Scene code can
 * choose processing parameters, but it cannot choose a program, path, URL,
 * model, or arbitrary process. */
const videoPostprocDeclarationV1Schema = z.strictObject({
  type: z.literal("video_postprocess"),
  version: z.literal(1),
});
const videoPostprocDeclarationV2Schema = z.strictObject({
  type: z.literal("video_postprocess"),
  version: z.literal(2),
});
export const videoPostprocDeclarationSchema = z.union([videoPostprocDeclarationV1Schema, videoPostprocDeclarationV2Schema]);
export type VideoPostprocDeclaration = z.infer<typeof videoPostprocDeclarationSchema>;

const evenDimension = z.int().min(64).max(7680).refine((value) => value % 2 === 0, "宽高必须是偶数");

function planSchema(version: 1 | 2) {
  return z.strictObject({
    schemaVersion: z.literal(version),
    operation: z.literal("video_postprocess"),
    source: z.literal("video"),
    trimStartFrames: z.int().min(0).max(10_000_000).default(0),
    targetFps: z.int().min(1).max(120),
    output: z.strictObject({
      width: evenDimension,
      height: evenDimension,
      keepAudio: z.boolean().default(true),
    }).optional(),
  });
}

export const videoPostprocPlanSchema = z.discriminatedUnion("schemaVersion", [planSchema(1), planSchema(2)]);
/* Legacy v1 plans remain parseable so old published snapshots fail with the
 * documented RelayVSR stability blocker instead of becoming silently valid. */
export const legacyVideoPostprocPlanSchema = z.strictObject({
  schemaVersion: z.literal(1),
  operation: z.literal("video_postprocess"),
  source: z.literal("video"),
  trimStartFrames: z.int().min(0).max(10_000_000).default(0),
  targetFps: z.int().min(1).max(120),
  output: z.strictObject({
    width: evenDimension,
    height: evenDimension,
    keepAudio: z.boolean().default(true),
  }).optional(),
});
export type VideoPostprocPlan = z.infer<typeof videoPostprocPlanSchema>;

const hasControlCharacter = (value: string) => [...value].some((char) => { const code = char.codePointAt(0) ?? 0; return code < 32 || code === 127; });
const optionalAbsolutePath = z.string().trim().max(1024)
  .refine((value) => !value || (/^(?:[A-Za-z]:[\\/]|\/(?!\/))/u.test(value) && !hasControlCharacter(value)), "必须是绝对路径");

export const videoPostprocSettingsUpdateSchema = z.strictObject({
  revision: z.int().nonnegative().describe("当前配置 revision，初始为 0。用 get_video_postproc_settings 对账"),
  enabled: z.boolean().describe("启用后仍经 GPU 独占队列执行；真实媒体生成须由运行显式触发"),
  pythonPath: optionalAbsolutePath.describe("服务端 Python 可执行文件绝对路径"),
  runnerPath: optionalAbsolutePath.describe("服务端 runner 脚本绝对路径"),
  rifeRoot: optionalAbsolutePath.describe("含独立 rife 包的服务端目录绝对路径"),
  rifeModelPath: optionalAbsolutePath.describe("服务端 RIFE 权重文件绝对路径"),
  ffprobePath: optionalAbsolutePath.describe("服务端 ffprobe 可执行文件绝对路径，ffmpeg 位于同目录"),
  timeoutSeconds: z.int().min(1).max(21_600).default(3_600).describe("单次 runner 超时秒数，默认 3600"),
});
export type VideoPostprocSettingsUpdate = z.infer<typeof videoPostprocSettingsUpdateSchema>;

export const videoPostprocSettingsSchema = z.strictObject({
  id: z.literal("video-postproc"),
  format: z.literal("zane-studio.video-postproc/v2"),
  revision: z.int().nonnegative(),
  enabled: z.boolean(),
  pythonPath: z.string().max(1024),
  runnerPath: z.string().max(1024),
  rifeRoot: z.string().max(1024),
  rifeModelPath: z.string().max(1024),
  ffprobePath: z.string().max(1024),
  timeoutSeconds: z.int().min(1).max(21_600),
  configured: z.boolean(),
  nextAction: z.literal("check_video_postproc_readiness"),
});
export type VideoPostprocSettings = z.infer<typeof videoPostprocSettingsSchema>;

export const videoPostprocReadinessSchema = z.strictObject({
  revision: z.int().nonnegative(),
  configured: z.boolean(),
  enabled: z.boolean(),
  ready: z.boolean(),
  pythonExists: z.boolean(),
  runnerExists: z.boolean(),
  rifeFilesExist: z.boolean(),
  ffprobeExists: z.boolean(),
  relayVsr: z.strictObject({
    ditFound: z.boolean(),
    vaeFound: z.boolean(),
    executableExists: z.boolean(),
    versionSupported: z.boolean(),
  }),
  checks: z.array(z.strictObject({
    code: z.string(),
    status: z.enum(["pass", "warn", "fail"]),
    message: z.string().max(500),
  })),
});
export type VideoPostprocReadiness = z.infer<typeof videoPostprocReadinessSchema>;

export const videoPostprocSettingsQuery = z.strictObject({});

function invalid(message: string, code: string): never {
  throw new HttpError(400, message, code);
}

export function parseVideoPostprocDeclaration(value: unknown): VideoPostprocDeclaration {
  const parsed = videoPostprocDeclarationSchema.safeParse(value);
  if (!parsed.success) invalid("video_postprocess 声明必须是 {type:'video_postprocess',version:2}（旧 version:1 仅保留兼容）", "INVALID_CODE_CONFIG");
  return parsed.data;
}

export function parseVideoPostprocPlan(value: unknown): VideoPostprocPlan {
  const parsed = videoPostprocPlanSchema.safeParse(value);
  if (!parsed.success) invalid("video_postprocess 处理计划无效：" + parsed.error.issues.map((issue) => issue.message).join("；"), "INVALID_CODE_OUTPUT");
  return parsed.data;
}

/** Machine contract for the host operation; mirrored into the AI OpenAPI as
 * x-video-postprocess and the core.code x-code-step contract. */
export const VIDEO_POSTPROC_CONTRACT = {
  version: "2",
  operation: "video_postprocess",
  declaration: { type: "video_postprocess", version: 2 },
  legacyDeclaration: { type: "video_postprocess", version: 1, status: "blocked RelayVSR compatibility only" },
  input: { key: "video", referenceType: "video_list", count: 1 },
  plan: {
    output: "plan",
    fields: "schemaVersion=2, operation=video_postprocess, source=video, trimStartFrames 0-10000000 (default 0), targetFps 1-120, optional output {width,height 64-7680 even, same aspect ratio and short side supported by RelayVSR, keepAudio (default true)}; omitted output defaults to 1080p short side",
    rejected: "paths, URLs, executables, model locations, extra fields, non-integers and out-of-range values",
  },
  outputs: { interpolated: "video_list; RIFE result", upscaled: "video_list; Tela 0.5.19 native RelayVSR result (default 1080p short side)" },
  models: { selector: "relayvsr:x2", policy: "Tela 0.5.19 native RelayVSR only" },
  readiness: "check_video_postproc_readiness verifies RIFE files, RelayVSR DiT/VAE weights, the Tela executable and its 0.5.19+ version without launching inference",
  blocker: "VIDEO_POSTPROC_VALIDATION_BLOCKED: version 1 RelayVSR plans stay blocked after two Windows bugchecks on 2026-12-06; migrate scenes explicitly to version 2 RelayVSR",
  sideEffects: { configure: "SQLite settings only", check: "read-only local files and hashes", execute: "starts the fixed local runner inside the GPU exclusive queue and archives two videos" },
  errors: ["INVALID_CODE_CONFIG", "INVALID_CODE_INPUT", "INVALID_CODE_OUTPUT", "VIDEO_POSTPROC_DISABLED", "VIDEO_POSTPROC_NOT_CONFIGURED", "VIDEO_POSTPROC_VALIDATION_BLOCKED", "VIDEO_POSTPROC_INPUT_INVALID", "VIDEO_POSTPROC_PROCESS_FAILED", "VIDEO_POSTPROC_PROCESS_TIMEOUT", "VIDEO_POSTPROC_PROBE_FAILED", "VIDEO_POSTPROC_OUTPUT_INVALID"],
} as const;
