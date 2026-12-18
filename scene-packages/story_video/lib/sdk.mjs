/**
 * 故事视频（story_video v2.0.0）工作台 SDK 适配层。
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

export function normalizeMediaList(raw) {
  if (!raw) return [];
  const arr = Array.isArray(raw) ? raw : [raw];
  return arr.filter((item) => {
    if (typeof item === "string") return item.trim().length > 0;
    if (item && typeof item === "object") {
      return Boolean((item.assetId && Number(item.assetVersion) > 0) || item.url);
    }
    return false;
  });
}

export async function runBoundScene(framework, { scene, inputValues, title, expectType, log }) {
  const available = typeof framework?.scenes?.list === "function" ? framework.scenes.list() : [];
  if (available.length && !available.some((item) => item.key === scene)) {
    throw new Error(`场景包未绑定「${scene}」执行器，请在后台配置该场景后再试`);
  }
  const finished = await framework.scenes.run({ scene, inputValues, title });
  if (!finished || finished.status !== "completed") {
    throw new Error(`工作台场景「${scene}」执行失败：${finished?.error || finished?.status || "unknown"}`);
  }
  const media = expectType ? extractMedia(finished.outputs, expectType) : [];
  if (expectType && !media.length) {
    throw new Error(`工作台场景「${scene}」已完成但未返回 ${expectType} 产物`);
  }
  log?.("info", `子场景「${scene}」完成`, { sceneRunId: finished.runId, count: media.length });
  return { runId: finished.runId, outputs: finished.outputs || [], media };
}
