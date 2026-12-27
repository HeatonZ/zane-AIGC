/**
 * AIGC 工作台 SDK 适配层：统一封装 scenes.run、assets.save 与产物提取。
 */

export function extractByType(outputs, targetType) {
  const seen = new Set();
  const list = [];
  for (const item of outputs || []) {
    if (!item || item.type !== targetType) continue;
    const values = Array.isArray(item.value) ? item.value : item.value ? [item.value] : [];
    for (const value of values) {
      const dedupeKey = typeof value === "string" ? value : JSON.stringify(value);
      if (seen.has(dedupeKey)) continue;
      seen.add(dedupeKey);
      list.push(value);
    }
  }
  return list;
}
export function extractFinalByType(outputs, targetType) {
  let latest = [];
  for (const item of outputs || []) {
    if (!item || item.type !== targetType) continue;
    const values = Array.isArray(item.value) ? item.value : item.value ? [item.value] : [];
    const deduped = [];
    const seen = new Set();
    for (const value of values) {
      const dedupeKey = typeof value === "string" ? value : JSON.stringify(value);
      if (seen.has(dedupeKey)) continue;
      seen.add(dedupeKey);
      deduped.push(value);
    }
    if (deduped.length) latest = deduped;
  }
  return latest;
}


export function extractOutput(outputs, key) {
  let hit = undefined;
  for (const item of outputs || []) {
    if (item && item.key === key) hit = item.value;
  }
  return hit;
}

export function extractTexts(outputs) {
  const list = [];
  for (const output of outputs || []) {
    if (!output || !/^(text|json)$/.test(String(output.type || ""))) continue;
    const values = Array.isArray(output.value) ? output.value : [output.value];
    for (const value of values) {
      if (typeof value === "string" && value.trim()) {
        list.push({ key: output.key, text: value });
      }
    }
  }
  return list;
}

export async function runBoundScene(framework, { scene, inputValues, title, signal }) {
  if (signal?.aborted) {
    const cancelled = new Error("RUN_CANCELLED: 本次场景子任务已取消");
    cancelled.code = "RUN_CANCELLED";
    throw cancelled;
  }
  const finished = await framework.scenes.run({ scene, inputValues, title });
  if (signal?.aborted) {
    const cancelled = new Error("RUN_CANCELLED: 本次场景子任务已取消");
    cancelled.code = "RUN_CANCELLED";
    throw cancelled;
  }
  if (!finished || finished.status !== "completed") {
    const err = new Error("工作台场景「" + scene + "」执行失败：" + (finished?.error || finished?.status || "unknown"));
    if (typeof finished?.errorCode === "string" && finished.errorCode.trim()) {
      err.code = finished.errorCode;
    }
    throw err;
  }
  const outputs = Array.isArray(finished.outputs) ? finished.outputs : [];
  return {
    runId: finished.runId,
    outputs,
    images: extractFinalByType(outputs, "image_list"),
    videos: extractFinalByType(outputs, "video_list"),
    audios: extractFinalByType(outputs, "audio_list"),
    texts: extractTexts(outputs),
    get: (key) => extractOutput(outputs, key),
  };
}
export async function saveMediaAsset(framework, { name, runId, outputKey, mediaIndex = 0, mediaValue, log }) {
  if (!framework.assets || typeof framework.assets.save !== "function") {
    return mediaValue;
  }
  try {
    const saved = await framework.assets.save({
      name,
      source: { runId, outputKey, mediaIndex },
    });
    if (saved && typeof saved === "object") {
      const refObj = (saved.reference && typeof saved.reference === "object")
        ? saved.reference
        : (saved.assetId ? saved : null);
      if (refObj) {
        return name && !refObj.assetName ? { ...refObj, assetName: name } : refObj;
      }
      if (saved.url) return saved.url;
    }
    return saved || mediaValue;
  } catch (error) {
    log?.("warn", "素材入库失败，回退使用本次运行归档引用", { name, error: String(error?.message ?? error) });
    return mediaValue;
  }
}
