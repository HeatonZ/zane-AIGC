/** Browser-side Qwen3-TTS types and lightweight structural response guards (zero Zod). */
export type QwenTtsMode = "custom_voice" | "voice_design" | "voice_clone";

export interface QwenTtsSettings {
  revision: number;
  enabled: boolean;
  pythonPath: string;
  runnerPath: string;
  modelPath: string;
  device: string;
  timeoutSeconds: number;
  id: "qwen-tts";
  format: "zane-studio.qwen-tts/v1";
  configured: boolean;
  nextAction: "check_qwen_tts";
}

export interface QwenTtsReadiness {
  revision: number;
  configured: boolean;
  enabled: boolean;
  ready: boolean;
  pythonExists: boolean;
  runnerExists: boolean;
  modelExists: boolean;
  checks: Array<{ code: string; status: "pass" | "warn" | "fail"; message: string }>;
}

function asObj(v: unknown): Record<string, unknown> {
  if (!v || typeof v !== "object" || Array.isArray(v)) throw new Error("Qwen3-TTS 响应格式无效");
  return v as Record<string, unknown>;
}

export const qwenTtsSettingsSchema = {
  parse(raw: unknown): QwenTtsSettings {
    const o = asObj(raw);
    if (o.id !== "qwen-tts" || o.format !== "zane-studio.qwen-tts/v1" || typeof o.revision !== "number" || typeof o.enabled !== "boolean") {
      throw new Error("Qwen3-TTS 配置响应无效");
    }
    return raw as QwenTtsSettings;
  },
};

export const qwenTtsReadinessSchema = {
  parse(raw: unknown): QwenTtsReadiness {
    const o = asObj(raw);
    if (typeof o.revision !== "number" || typeof o.ready !== "boolean" || !Array.isArray(o.checks)) {
      throw new Error("Qwen3-TTS 预检响应无效");
    }
    return raw as QwenTtsReadiness;
  },
};
