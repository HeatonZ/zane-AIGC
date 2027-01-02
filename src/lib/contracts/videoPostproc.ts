/** Browser-side video post-processing (RIFE + Tela RelayVSR x2) types and guards (zero Zod). */

export interface VideoPostprocSettings {
  revision: number;
  enabled: boolean;
  pythonPath: string;
  runnerPath: string;
  rifeRoot: string;
  rifeModelPath: string;
  ffprobePath: string;
  timeoutSeconds: number;
  upscaleInterval: number;
  upscaleDetail: number | null;
  id: "video-postproc";
  format: "zane-studio.video-postproc/v2";
  configured: boolean;
  nextAction: "check_video_postproc_readiness";
}

export interface VideoPostprocReadiness {
  revision: number;
  configured: boolean;
  enabled: boolean;
  ready: boolean;
  pythonExists: boolean;
  runnerExists: boolean;
  rifeFilesExist: boolean;
  ffprobeExists: boolean;
  relayVsr: {
    ditFound: boolean;
    vaeFound: boolean;
    executableExists: boolean;
    versionSupported: boolean;
  };
  checks: Array<{ code: string; status: "pass" | "warn" | "fail"; message: string }>;
}

function asObj(v: unknown): Record<string, unknown> {
  if (!v || typeof v !== "object" || Array.isArray(v)) throw new Error("视频后处理响应格式无效");
  return v as Record<string, unknown>;
}

export const videoPostprocSettingsSchema = {
  parse(raw: unknown): VideoPostprocSettings {
    const o = asObj(raw);
    if (o.id !== "video-postproc" || o.format !== "zane-studio.video-postproc/v2" || typeof o.revision !== "number" || typeof o.enabled !== "boolean") {
      throw new Error("视频后处理配置响应无效");
    }
    return raw as VideoPostprocSettings;
  },
};

export const videoPostprocReadinessSchema = {
  parse(raw: unknown): VideoPostprocReadiness {
    const o = asObj(raw);
    if (typeof o.revision !== "number" || typeof o.ready !== "boolean" || !Array.isArray(o.checks)) {
      throw new Error("视频后处理预检响应无效");
    }
    return raw as VideoPostprocReadiness;
  },
};
