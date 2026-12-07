import * as z from "zod/v4";

/** Control characters (including NUL) never belong in a path or model id. */
const hasControlCharacter = (value: string) => [...value].some(char => { const code = char.codePointAt(0) ?? 0; return code < 32 || code === 127; });
const absolutePath = z.string().trim().min(1).max(1024).refine(value => /^(?:[A-Za-z]:[\\/]|\/(?!\/))/u.test(value) && !hasControlCharacter(value), "必须是绝对路径");
/** The step may pick a model, but only a repository-style identifier. Absolute
 * paths and `..` segments would let scene config read arbitrary files through
 * the admin-configured runner, bypassing the settings boundary. */
const modelIdentifier = z.string().trim().min(1).max(512)
  .refine(value => !hasControlCharacter(value), "模型标识不能包含控制字符")
  .refine(value => !/^(?:[A-Za-z]:[\\/]|[\\/])/u.test(value) && !/(?:^|[\\/])\.\.(?:[\\/]|$)/u.test(value), "模型标识只能是仓库式标识，不能是绝对路径或包含 ..");

export const qwenTtsMode = z.enum(["custom_voice", "voice_design", "voice_clone"]);
export type QwenTtsMode = z.infer<typeof qwenTtsMode>;

export const qwenTtsStepConfigSchema = z.strictObject({
  mode: qwenTtsMode.default("custom_voice"),
  model: modelIdentifier.optional(),
  language: z.string().trim().max(64).optional(),
  voice: z.string().trim().max(128).optional(),
  instruct: z.string().max(4000).optional(),
  seed: z.int().min(-1).max(2_147_483_647).optional(),
  topK: z.int().min(1).max(100).optional(),
  topP: z.number().min(0.01).max(1).optional(),
  temperature: z.number().min(0.1).max(2).optional(),
  repetitionPenalty: z.number().min(1).max(2).optional(),
  maxNewTokens: z.int().min(256).max(8192).optional(),
});
export type QwenTtsStepConfig = z.infer<typeof qwenTtsStepConfigSchema>;

export const updateQwenTtsSettings = z.strictObject({
  revision: z.int().nonnegative(),
  enabled: z.boolean(),
  pythonPath: absolutePath,
  runnerPath: absolutePath,
  modelPath: absolutePath,
  device: z.string().trim().min(1).max(64).default("cuda:0"),
  timeoutSeconds: z.int().min(1).max(3600).default(600),
});

export const qwenTtsSettingsSchema = z.strictObject({
  revision: z.int().nonnegative(), enabled: z.boolean(), pythonPath: z.string().max(1024), runnerPath: z.string().max(1024), modelPath: z.string().max(1024), device: z.string().min(1).max(64), timeoutSeconds: z.int().min(1).max(3600),
  id: z.literal("qwen-tts"),
  format: z.literal("zane-studio.qwen-tts/v1"),
  configured: z.boolean(),
  nextAction: z.literal("check_qwen_tts"),
});
export type QwenTtsSettings = z.infer<typeof qwenTtsSettingsSchema>;
export const qwenTtsSettingsQuery = z.strictObject({});

export const qwenTtsReadinessSchema = z.strictObject({
  revision: z.int().nonnegative(), configured: z.boolean(), enabled: z.boolean(), ready: z.boolean(),
  pythonExists: z.boolean(), runnerExists: z.boolean(), modelExists: z.boolean(),
  checks: z.array(z.strictObject({ code: z.string(), status: z.enum(["pass", "warn", "fail"]), message: z.string().max(500) })),
});
export type QwenTtsReadiness = z.infer<typeof qwenTtsReadinessSchema>;

export const QWEN_TTS_CONTRACT = {
  version: "1",
  capabilityId: "core.qwen_tts",
  input: { text: "required text", mode: "optional auto|custom_voice|voice_design|voice_clone; auto prefers reference_audio, then voice_description, then preset voice", voice_description: "optional voice_design description", reference_audio: "optional current-run audio_list, at most one item", reference_text: "optional text", voice: "optional preset speaker" },
  output: { audio: "audio_list containing one archived WAV" },
  runner: { stdin: "JSON object", stdout: "{audioPath:string}", stderr: "bounded diagnostics" },
  errors: ["QWEN_TTS_DISABLED", "QWEN_TTS_NOT_CONFIGURED", "QWEN_TTS_INVALID_INPUT", "QWEN_TTS_INVALID_CONFIG", "QWEN_TTS_INVALID_OUTPUT", "QWEN_TTS_REFERENCE_INVALID", "QWEN_TTS_PROCESS_FAILED", "QWEN_TTS_PROCESS_TIMEOUT", "QWEN_TTS_OUTPUT_INVALID"],
} as const;
