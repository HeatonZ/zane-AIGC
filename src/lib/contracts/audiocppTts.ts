/** Browser-side local audio.cpp TTS types and response guards (zero Zod). */
export type AudioCppTtsBackend = "cuda" | "cpu" | "vulkan" | "hip" | "best";
export type AudioCppTtsDefaultFamily = "" | "voxcpm2" | "ming3_tts" | "qwen3_tts";
export type AudioCppTtsFamily = "voxcpm2" | "ming3_tts" | "qwen3_tts";

export interface AudioCppTtsSettings {
  revision: number;
  enabled: boolean;
  executablePath: string;
  voxcpm2ModelPath: string;
  ming3TtsModelPath: string;
  /** Design-only Qwen3-TTS VoiceDesign GGUF; voice_clone still uses voxcpm2. */
  qwen3TtsModelPath: string;
  defaultFamily: AudioCppTtsDefaultFamily;
  activeFamily?: AudioCppTtsFamily;
  backend: AudioCppTtsBackend;
  device: number;
  timeoutSeconds: number;
  id: "audiocpp-tts";
  format: "zane-studio.audiocpp-tts/v1";
  configured: boolean;
  nextAction: "check_audiocpp_tts_settings";
}

export interface AudioCppTtsReadiness {
  revision: number;
  configured: boolean;
  enabled: boolean;
  ready: boolean;
  executableExists: boolean;
  voxcpm2ModelExists: boolean;
  ming3TtsModelExists: boolean;
  qwen3TtsModelExists?: boolean;
  defaultFamily: AudioCppTtsDefaultFamily;
  activeFamily: AudioCppTtsFamily;
  version: string;
  checks: Array<{ code: string; status: "pass" | "warn" | "fail"; message: string }>;
}

function asObj(v: unknown): Record<string, unknown> {
  if (!v || typeof v !== "object" || Array.isArray(v)) throw new Error("audio.cpp TTS 响应格式无效");
  return v as Record<string, unknown>;
}

export const audioCppTtsSettingsSchema = {
  parse(raw: unknown): AudioCppTtsSettings {
    const o = asObj(raw);
    if (o.id !== "audiocpp-tts" || o.format !== "zane-studio.audiocpp-tts/v1" || typeof o.revision !== "number" || typeof o.enabled !== "boolean") {
      throw new Error("audio.cpp TTS 配置响应无效");
    }
    return raw as AudioCppTtsSettings;
  },
};

export const audioCppTtsReadinessSchema = {
  parse(raw: unknown): AudioCppTtsReadiness {
    const o = asObj(raw);
    if (typeof o.revision !== "number" || typeof o.ready !== "boolean" || !Array.isArray(o.checks)) {
      throw new Error("audio.cpp TTS 预检响应无效");
    }
    return raw as AudioCppTtsReadiness;
  },
};
