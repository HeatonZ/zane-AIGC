/** Browser-side Tela H3 types and lightweight structural response guards (zero Zod). */
export const TELA_ROLES = ["fl2va", "ref2va", "image"] as const;
export type TelaRole = (typeof TELA_ROLES)[number];

export const TELA_DIRECTORIES = ["diffusion_models", "text_encoders", "vae", "loras"] as const;
export type TelaDirectory = (typeof TELA_DIRECTORIES)[number];

export const TELA_VRAM_BUDGETS = ["auto", "6gb", "8gb", "12gb", "14gb", "16gb"] as const;
export type TelaVramBudget = (typeof TELA_VRAM_BUDGETS)[number];

export const telaRole = { options: TELA_ROLES };

export const telaVramBudget = {
  options: TELA_VRAM_BUDGETS,
  parse(value: unknown): TelaVramBudget {
    if (typeof value === "string" && (TELA_VRAM_BUDGETS as readonly string[]).includes(value)) {
      return value as TelaVramBudget;
    }
    throw new Error("无效的 Tela 显存预算");
  },
};

export interface TelaLoraConfig {
  file: string;
  strength: number;
}

export interface TelaSettings {
  id: "tela";
  format: "zane-studio.tela/v1";
  configured: boolean;
  nextAction: "check_tela";
  revision: number;
  enabled: boolean;
  executablePath: string;
  modelsPath: string;
  checkpoints: Partial<Record<TelaRole, string>>;
  loras?: Partial<Record<TelaRole, TelaLoraConfig>>;
  textEncoder: string;
  videoVae: string;
  videoVaeDecoder?: string;
  audioVae: string;
  imageVae?: string;
  device: number;
  vramBudget: TelaVramBudget;
  timeoutMinutes: number;
  serveEnabled: boolean;
  serveIdleFreeSeconds: number;
}

export interface TelaReadiness {
  revision: number;
  configured: boolean;
  enabled: boolean;
  ready: boolean;
  executable: string;
  modelsRoot: string;
  version: string | null;
  doctor: {
    ok: boolean;
    gpu: boolean;
    support: string;
    ffmpeg: boolean | null;
    ffprobe: boolean | null;
  } | null;
  checks: Array<{ code: string; status: "pass" | "warn" | "fail"; message: string }>;
}

export interface TelaInventory {
  revision: number;
  directory: TelaDirectory;
  items: Array<{ name: string; bytes: number; modifiedAt: string }>;
  nextOffset: number | null;
}

function asObj(v: unknown): Record<string, unknown> {
  if (!v || typeof v !== "object" || Array.isArray(v)) throw new Error("Tela 响应格式无效");
  return v as Record<string, unknown>;
}

export const telaSettingsSchema = {
  parse(raw: unknown): TelaSettings {
    const o = asObj(raw);
    if (o.id !== "tela" || o.format !== "zane-studio.tela/v1" || typeof o.revision !== "number") {
      throw new Error("Tela 配置响应无效");
    }
    return raw as TelaSettings;
  },
};

export const telaReadinessSchema = {
  parse(raw: unknown): TelaReadiness {
    const o = asObj(raw);
    if (typeof o.revision !== "number" || typeof o.ready !== "boolean" || !Array.isArray(o.checks)) {
      throw new Error("Tela 预检响应无效");
    }
    return raw as TelaReadiness;
  },
};

export const telaInventorySchema = {
  parse(raw: unknown): TelaInventory {
    const o = asObj(raw);
    if (typeof o.revision !== "number" || !Array.isArray(o.items) || !(TELA_DIRECTORIES as readonly string[]).includes(String(o.directory))) {
      throw new Error("Tela 模型列表响应无效");
    }
    return raw as TelaInventory;
  },
};
