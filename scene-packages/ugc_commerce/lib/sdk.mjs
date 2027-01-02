/**
 * AI 真人 UGC 带货（ugc_commerce）工作台 SDK 适配层。
 */

function canonicalMediaType(type) {
  const raw = String(type || "").trim().toLowerCase();
  if (raw === "audio" || raw === "audio_list") return "audio";
  if (raw === "image" || raw === "image_list") return "image";
  if (raw === "video" || raw === "video_list") return "video";
  return raw;
}

export function extractMedia(outputs, targetType) {
  const seen = new Set();
  const list = [];
  const want = canonicalMediaType(targetType);
  for (const item of outputs || []) {
    if (!item || canonicalMediaType(item.type) !== want) continue;
    const values = Array.isArray(item.value) ? item.value : item.value ? [item.value] : [];
    for (const value of values) {
      const key = typeof value === "string" ? value : JSON.stringify(value);
      if (seen.has(key)) continue;
      seen.add(key);
      list.push(value);
    }
  }
  return list;
}

export function extractOutput(outputs, key) {
  let hit = undefined;
  for (const item of outputs || []) {
    if (item && item.key === key) hit = item.value;
  }
  return hit;
}

export function mediaUrlOf(item) {
  if (!item) return "";
  if (typeof item === "string") return item.trim();
  if (typeof item === "object") {
    return String(item.previewUrl || item.url || "").trim();
  }
  return "";
}

export function isValidMediaRef(item) {
  if (typeof item === "string") return item.trim().length > 0;
  if (item && typeof item === "object") {
    return Boolean((item.assetId && Number(item.assetVersion) > 0) || item.url || item.previewUrl);
  }
  return false;
}

export function normalizeMediaList(raw) {
  if (!raw) return [];
  const arr = Array.isArray(raw) ? raw : [raw];
  return arr.filter(isValidMediaRef);
}

export function normalizeSingleMedia(raw) {
  const list = normalizeMediaList(raw);
  return list.length ? list[0] : null;
}

export function parseJsonArray(raw, fieldName) {
  if (raw === undefined || raw === null || raw === "") return [];
  let parsed = raw;
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (!trimmed) return [];
    try {
      parsed = JSON.parse(trimmed);
    } catch {
      throw new Error(`${fieldName} 必须为合法 JSON 数组`);
    }
  }
  if (!Array.isArray(parsed)) {
    throw new Error(`${fieldName} 必须为数组`);
  }
  return parsed;
}

export async function runBoundScene(framework, { scene, inputValues, title, expectType, log }) {
  const available = typeof framework?.scenes?.list === "function" ? framework.scenes.list() : [];
  if (available.length && !available.some((item) => item.key === scene)) {
    throw new Error(`场景包未绑定「${scene}」执行器，请在后台配置该场景后再试`);
  }
  const finished = await framework.scenes.run({ scene, inputValues, title });
  if (!finished || finished.status !== "completed") {
    const err = new Error(`工作台场景「${scene}」执行失败：${finished?.error || finished?.status || "unknown"}`);
    if (typeof finished?.errorCode === "string" && finished.errorCode.trim()) {
      err.code = finished.errorCode;
    }
    // 失败可诊断：把「子运行 ID」结构化带出包层（→ worker 错误帧 → 平台回执）。
    // 以前 code 挂在 err.code 上，但包层往上抛时丢了；前端只剩「运行未成功」。
    if (typeof finished?.runId === "string" && finished.runId.trim()) {
      err.sceneRunId = finished.runId;
    }
    err.scene = scene;
    throw err;
  }
  const media = expectType ? extractMedia(finished.outputs, expectType) : [];
  if (expectType && !media.length) {
    throw new Error(`工作台场景「${scene}」已完成但未返回 ${expectType} 产物`);
  }
  const outputs = Array.isArray(finished.outputs) ? finished.outputs : [];
  log?.("info", `子场景「${scene}」完成`, { sceneRunId: finished.runId, count: media.length });
  return {
    runId: finished.runId,
    outputs,
    media,
    get: (key) => extractOutput(outputs, key),
  };
}

export async function runImageScene(framework, { inputValues = {}, title, log }) {
  const refs = Array.isArray(inputValues.images) ? inputValues.images.filter(Boolean) : [];
  const effectiveInputs = { ...inputValues };
  if (refs.length > 0 && (String(effectiveInputs.mp ?? "") === "2" || String(effectiveInputs.mp ?? "") === "4")) {
    effectiveInputs.mp = "1";
    log?.("info", "带参考图生图自动切换为 1MP 路由", { title, refCount: refs.length });
  }
  return runBoundScene(framework, {
    scene: "image",
    inputValues: effectiveInputs,
    title,
    expectType: "image_list",
    log,
  });
}
export const STANDARD_RESOLUTIONS = {
  "9:16": {
    "480p": { width: 480, height: 854, mp: "0.5", label: "480P" },
    "720p": { width: 720, height: 1280, mp: "1", label: "720P" },
    "1080p": { width: 1080, height: 1920, mp: "2", label: "1080P" },
    "2k": { width: 1440, height: 2560, mp: "2", label: "2K" },
  },
  "16:9": {
    "480p": { width: 854, height: 480, mp: "0.5", label: "480P" },
    "720p": { width: 1280, height: 720, mp: "1", label: "720P" },
    "1080p": { width: 1920, height: 1080, mp: "2", label: "1080P" },
    "2k": { width: 2560, height: 1440, mp: "2", label: "2K" },
  },
  "1:1": {
    "480p": { width: 480, height: 480, mp: "0.5", label: "480P" },
    "720p": { width: 720, height: 720, mp: "1", label: "720P" },
    "1080p": { width: 1080, height: 1080, mp: "2", label: "1080P" },
    "2k": { width: 1440, height: 1440, mp: "2", label: "2K" },
  },
  "3:4": {
    "480p": { width: 480, height: 640, mp: "0.5", label: "480P" },
    "720p": { width: 720, height: 960, mp: "1", label: "720P" },
    "1080p": { width: 1080, height: 1440, mp: "2", label: "1080P" },
    "2k": { width: 1440, height: 1920, mp: "2", label: "2K" },
  },
};

export function normalizeStandardResolution(rawResolution, legacyVideoMp) {
  const raw = String(rawResolution || "").trim().toLowerCase();
  if (raw === "480p" || raw === "480") return "480p";
  if (raw === "720p" || raw === "720") return "720p";
  if (raw === "1080p" || raw === "1080" || raw === "fhd") return "1080p";
  if (raw === "2k" || raw === "1440p" || raw === "1440" || raw === "qhd") return "2k";
  const mp = String(legacyVideoMp || "").trim();
  if (mp === "0.5") return "480p";
  if (mp === "1") return "720p";
  if (mp === "2") return "1080p";
  return "1080p";
}

export function resolveStandardResolution(rawResolution, ratio = "9:16", legacyVideoMp = undefined) {
  const r = String(ratio || "9:16").trim();
  const normRatio = STANDARD_RESOLUTIONS[r] ? r : "9:16";
  const resolution = normalizeStandardResolution(rawResolution, legacyVideoMp);
  const entry = STANDARD_RESOLUTIONS[normRatio][resolution] || STANDARD_RESOLUTIONS[normRatio]["1080p"];
  return {
    resolution,
    label: entry.label,
    mp: entry.mp,
    width: entry.width,
    height: entry.height,
    ratio: normRatio,
  };
}

export function ratioToDimensions(ratio) {
  const r = String(ratio || "9:16").trim();
  if (r === "16:9") return { width: 1280, height: 720, ratio: "16:9" };
  if (r === "1:1") return { width: 1024, height: 1024, ratio: "1:1" };
  if (r === "3:4") return { width: 864, height: 1152, ratio: "3:4" };
  return { width: 720, height: 1280, ratio: "9:16" };
}

export function makeTakeId(prefix = "t") {
  const ts = Date.now().toString(36);
  const rand = Math.random().toString(36).slice(2, 6);
  return `${prefix}_${ts}_${rand}`;
}
