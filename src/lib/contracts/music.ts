/** Browser-side local music generation (audio.cpp / ACE-Step 1.5) types and response guards (zero Zod). */
export type MusicBackend = "cuda" | "cpu" | "vulkan" | "hip" | "best";

export interface MusicSettings {
  revision: number;
  enabled: boolean;
  executablePath: string;
  modelPath: string;
  backend: MusicBackend;
  device: number;
  defaultDurationSeconds: number;
  defaultSteps: number;
  timeoutSeconds: number;
  id: "music";
  format: "zane-studio.music/v1";
  configured: boolean;
  nextAction: "check_music_settings";
}

export interface MusicReadiness {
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
  if (!v || typeof v !== "object" || Array.isArray(v)) throw new Error("音乐生成响应格式无效");
  return v as Record<string, unknown>;
}

export const musicSettingsSchema = {
  parse(raw: unknown): MusicSettings {
    const o = asObj(raw);
    if (o.id !== "music" || o.format !== "zane-studio.music/v1" || typeof o.revision !== "number" || typeof o.enabled !== "boolean") {
      throw new Error("音乐生成配置响应无效");
    }
    return raw as MusicSettings;
  },
};

export const musicReadinessSchema = {
  parse(raw: unknown): MusicReadiness {
    const o = asObj(raw);
    if (typeof o.revision !== "number" || typeof o.ready !== "boolean" || !Array.isArray(o.checks)) {
      throw new Error("音乐生成预检响应无效");
    }
    return raw as MusicReadiness;
  },
};
