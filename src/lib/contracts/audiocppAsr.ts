/** Browser-side local audio.cpp ASR / audio analysis types and response guards (zero Zod). */
export type AudioCppAsrBackend = "cuda" | "cpu" | "vulkan" | "hip" | "best";

export interface AudioCppAsrSettings {
  revision: number;
  enabled: boolean;
  executablePath: string;
  modelPath: string;
  defaultFamily: string;
  backend: AudioCppAsrBackend;
  device: number;
  timeoutSeconds: number;
  id: "audiocpp-asr";
  format: "zane-studio.audiocpp-asr/v1";
  configured: boolean;
  nextAction: "check_audiocpp_asr_settings";
}

export interface AudioCppAsrReadiness {
  revision: number;
  configured: boolean;
  enabled: boolean;
  ready: boolean;
  executableExists: boolean;
  modelExists: boolean;
  version: string;
  checks: Array<{ code: string; status: "pass" | "warn" | "fail"; message: string }>;
}

function asObj(v: unknown): Record<string, unknown> {
  if (!v || typeof v !== "object" || Array.isArray(v)) throw new Error("audio.cpp ASR 响应格式无效");
  return v as Record<string, unknown>;
}

export const audioCppAsrSettingsSchema = {
  parse(raw: unknown): AudioCppAsrSettings {
    const o = asObj(raw);
    if (o.id !== "audiocpp-asr" || o.format !== "zane-studio.audiocpp-asr/v1" || typeof o.revision !== "number" || typeof o.enabled !== "boolean") {
      throw new Error("audio.cpp ASR 配置响应无效");
    }
    return raw as AudioCppAsrSettings;
  },
};

export const audioCppAsrReadinessSchema = {
  parse(raw: unknown): AudioCppAsrReadiness {
    const o = asObj(raw);
    if (typeof o.revision !== "number" || typeof o.ready !== "boolean" || !Array.isArray(o.checks)) {
      throw new Error("audio.cpp ASR 预检响应无效");
    }
    return raw as AudioCppAsrReadiness;
  },
};
