/**
 * 故事视频（story_video v2.0.0）工作台 SDK 适配层。
 */
import { normalizeImageProvider } from "./state.mjs";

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

export async function runBoundScene(framework, { scene, inputValues, title, expectType, rejectDegradedFallback = false, log }) {
  const available = typeof framework?.scenes?.list === "function" ? framework.scenes.list() : [];
  if (available.length && !available.some((item) => item.key === scene)) {
    throw new Error(`场景包未绑定「${scene}」执行器，请在后台配置该场景后再试`);
  }
  const finished = await framework.scenes.run({
    scene,
    inputValues,
    title,
    ...(rejectDegradedFallback ? { rejectDegradedFallback: true } : {}),
  });
  if (!finished || finished.status !== "completed") {
    const err = new Error(`工作台场景「${scene}」执行失败：${finished?.error || finished?.status || "unknown"}`);
    if (typeof finished?.errorCode === "string" && finished.errorCode.trim()) {
      err.code = finished.errorCode;
    }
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
    degraded: Boolean(finished.degraded),
    degradedSteps: Array.isArray(finished.degradedSteps) ? finished.degradedSteps : [],
    get: (key) => extractOutput(outputs, key),
  };
}

export function extractImageMeta(outputs) {
  let fallback = null;
  for (const item of outputs || []) {
    if (!item || item.key !== "meta") continue;
    if (item.value && typeof item.value === "object" && !Array.isArray(item.value)) {
      if (item.stepId === "final_result") return item.value;
      fallback = item.value;
    }
  }
  return fallback;
}

function isTelaReferenceBlockedError(err) {
  const msg = String(err?.message ?? err ?? "");
  return /TELA_MEDIA_UNVERIFIED/i.test(msg) || (/Tela\s*serve/i.test(msg) && /references/i.test(msg));
}

function enforceImageProviderLock(res, requestedProvider) {
  const imageMeta = extractImageMeta(res.outputs);
  const actualProvider = String(imageMeta?.provider || "").trim().toLowerCase();
  if (requestedProvider === "gpt" && (res.degraded || actualProvider === "local")) {
    const err = new Error("已锁定 image_provider=gpt，拒绝混入本地生图结果");
    err.code = "IMAGE_PROVIDER_MISMATCH";
    throw err;
  }
  if (requestedProvider === "local" && actualProvider.startsWith("gpt")) {
    const err = new Error("已锁定 image_provider=local，拒绝混入 GPT 生图结果");
    err.code = "IMAGE_PROVIDER_MISMATCH";
    throw err;
  }
  return { ...res, imageMeta, imageProvider: actualProvider || requestedProvider };
}

export async function runImageScene(framework, { inputValues = {}, title, log }) {
  const refs = Array.isArray(inputValues.images) ? inputValues.images.filter(Boolean) : [];
  const hasRefs = refs.length > 0;
  const requestedProvider = normalizeImageProvider(inputValues.provider, "gpt");
  const requestedMp = String(inputValues.mp ?? "").trim();
  const effectiveInputs = { ...inputValues, provider: requestedProvider };
  if (requestedProvider === "gpt" && requestedMp && requestedMp !== "1") {
    effectiveInputs.mp = "1";
    log?.("info", "锁定 GPT 生图自动使用 1MP，避免触发本地 Tela 路由", {
      title,
      requestedMp,
      refCount: refs.length,
    });
  } else if (hasRefs && (requestedMp === "2" || requestedMp === "4")) {
    effectiveInputs.mp = "1";
    log?.("info", "带参考图生图自动切换为 1MP 路由，避免本地 Tela 拒绝参考图", {
      title,
      requestedMp,
      refCount: refs.length,
    });
  }
  const strictProvider = requestedProvider === "gpt" || requestedProvider === "local";
  try {
    const res = await runBoundScene(framework, {
      scene: "image",
      inputValues: effectiveInputs,
      title,
      expectType: "image_list",
      rejectDegradedFallback: strictProvider,
      log,
    });
    return enforceImageProviderLock(res, requestedProvider);
  } catch (err) {
    if (requestedProvider === "gpt" || !hasRefs || !isTelaReferenceBlockedError(err)) throw err;
    log?.("warn", "带参考图生图回退 Tela 被拒，自动改用无参考图纯文本兜底重绘", {
      title,
      refCount: refs.length,
      error: String(err?.message ?? err).slice(0, 200),
    });
    const fallbackInputs = { ...effectiveInputs };
    delete fallbackInputs.images;
    const res = await runBoundScene(framework, {
      scene: "image",
      inputValues: fallbackInputs,
      title: `${title || "故事配图"}（纯文本回退）`,
      expectType: "image_list",
      rejectDegradedFallback: strictProvider,
      log,
    });
    return enforceImageProviderLock(res, requestedProvider);
  }
}
