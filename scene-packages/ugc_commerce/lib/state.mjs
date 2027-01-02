/**
 * AI 真人 UGC 带货（ugc_commerce）包内状态存储与摘要同步。
 *
 * 三层存储结构（全部位于 ugc_commerce 场景包私有 KV store）：
 * - summary                          全包索引（人物库、商品库、商品下多条视频）
 * - creator.<token>                  包内全局人物档案（锚点图 + 固定音色锁）
 * - product.<token>                  商品档案（多角度参考图 + 外观硬约束 + 下属视频列表）
 * - video.<productToken>.<videoNo>   商品下的单条 30 秒带货视频（镜头表、首帧、多版出片、成片）
 */
import { mediaUrlOf } from "./sdk.mjs";

export const SUMMARY_KEY = "summary";
export const MAX_RECOMMENDED_VIDEO_SECONDS = 30;
export const MAX_HARD_VIDEO_SECONDS = 35;
/**
 * 单镜口径（与全片硬顶解耦）：底层场景 `video-prompt-text` 写死
 * `ensure(totalSeconds <= 30, "视频时长最多 30 秒")`，帧网格 `5 + ceil((ceil(sec*24)-5)/17)*17`
 * 下 30s = 736 帧；31–35 会在下游再炸一次，所以单镜硬顶固定 30，超限直接报错。
 */
export const MIN_CLIP_SECONDS = 2;
export const MAX_CLIP_SECONDS = 30;

/**
 * 单镜时长唯一入口：越界抛错，绝不静默夹取。
 * 历史 bug：produce.mjs 对 2–15 之外的输入直接忽略，传 30 被悄悄丢掉、保留旧值 15。
 */
export function normalizeClipSeconds(raw, fallback = 5) {
  if (raw === undefined || raw === null || raw === "") return fallback;
  const seconds = Number(raw);
  if (!Number.isFinite(seconds)) {
    throw new Error(`单镜时长必须是数字，收到：${String(raw)}`);
  }
  if (seconds > MAX_CLIP_SECONDS) {
    throw new Error(`单镜时长上限 ${MAX_CLIP_SECONDS} 秒，收到 ${String(raw)}`);
  }
  if (seconds < MIN_CLIP_SECONDS) {
    throw new Error(`单镜时长下限 ${MIN_CLIP_SECONDS} 秒，收到 ${String(raw)}`);
  }
  return seconds;
}

export function normalizeId(raw, fieldName = "ID") {
  const text = String(raw ?? "").trim();
  if (!text) {
    throw new Error(`缺少必填参数：${fieldName}`);
  }
  return text;
}

export function hashStoreToken(raw) {
  const text = String(raw ?? "").trim();
  let h1 = 0x811c9dc5;
  let h2 = 0x9e3779b1;
  for (let i = 0; i < text.length; i += 1) {
    const code = text.charCodeAt(i);
    h1 ^= code;
    h1 = Math.imul(h1, 0x01000193) >>> 0;
    h2 ^= code;
    h2 = Math.imul(h2, 0x85ebca6b) >>> 0;
  }
  const slug = text
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 24);
  const hash = `${h1.toString(16).padStart(8, "0")}${h2.toString(16).padStart(8, "0")}`;
  return slug ? `${slug}-${hash.slice(0, 8)}` : hash;
}

export function creatorStoreKey(creatorId) {
  return `creator.${hashStoreToken(normalizeId(creatorId, "creator_id"))}`;
}

export function productStoreKey(productId) {
  return `product.${hashStoreToken(normalizeId(productId, "product_id"))}`;
}

export function normalizeVideoNo(raw) {
  const text = String(raw ?? "").trim();
  if (!text) return "v01";
  if (/^\d+$/.test(text)) {
    return `v${text.padStart(2, "0")}`;
  }
  return text;
}

export function videoStoreKey(productId, videoNo) {
  return `video.${hashStoreToken(normalizeId(productId, "product_id"))}.${hashStoreToken(normalizeVideoNo(videoNo))}`;
}

export function createEmptySummary() {
  return {
    schemaVersion: 1,
    creators: {},
    products: {},
    videos: {},
    updatedAt: new Date().toISOString(),
  };
}

export function createEmptyCreator(creatorId) {
  const id = normalizeId(creatorId, "creator_id");
  const now = new Date().toISOString();
  return {
    creatorId: id,
    name: id,
    appearance: "",
    personaNote: "",
    anchorTakes: [],
    activeAnchorId: null,
    voice: {
      referenceAudio: null,
      voiceDesign: "",
      sampleText: "",
      generatedAt: null,
    },
    createdAt: now,
    updatedAt: now,
  };
}

export function createEmptyProduct(productId) {
  const id = normalizeId(productId, "product_id");
  const now = new Date().toISOString();
  return {
    productId: id,
    name: id,
    brand: "",
    category: "",
    appearanceLock: "",
    negativeConstraints: "",
    featureChecklist: [],
    sellingPoints: [],
    referenceImages: [],
    anchorTakes: [],
    videoNos: [],
    createdAt: now,
    updatedAt: now,
  };
}

export function createEmptyVideo(productId, videoNo) {
  const pid = normalizeId(productId, "product_id");
  const vno = normalizeVideoNo(videoNo);
  const now = new Date().toISOString();
  return {
    productId: pid,
    videoNo: vno,
    title: `${pid} ${vno}`,
    creatorId: "",
    ratio: "9:16",
    outfitOverride: "",
    ratio: "9:16",
    ratio: "9:16",
    outputResolution: "1080p",
    refWeight: "high",
    clipOrder: [],
    clips: {},
    bgm: null,
    bgmTakes: [],
    activeBgmId: null,
    bgmEnabled: true,
    bgmVolume: 0.2,
    subtitleConfig: {
      enabled: true,
      size: "large",
      position: "bottom",
      style: "bold_outline",
    },
    mergedFile: null,
    mergedClips: [],
    mergedQc: null,
    lastEditingPlan: null,
    lastEditingPlanAt: null,
    createdAt: now,
    updatedAt: now,
  };
}

export async function loadDoc(framework, key, factory) {
  const row = await framework.store.get(key);
  if (!row || row.value === undefined || row.value === null) {
    return {
      exists: false,
      revision: 0,
      value: factory ? factory() : null,
    };
  }
  return {
    exists: true,
    revision: Number(row.revision || 0),
    value: row.value,
  };
}

export async function saveDocCas(framework, key, doc, expectedRevision) {
  doc.updatedAt = new Date().toISOString();
  const options = expectedRevision > 0 ? { expectedRevision } : undefined;
  return framework.store.set(key, doc, options);
}
export async function mutateDocCas(framework, key, mutator, maxRetries = 8) {
  let lastError = null;
  for (let attempt = 0; attempt < maxRetries; attempt += 1) {
    const loaded = await loadDoc(framework, key);
    if (!loaded.exists || !loaded.value) {
      throw new Error(`未找到状态文档：${key}`);
    }
    const nextValue = (await mutator(loaded.value)) || loaded.value;
    try {
      const saved = await saveDocCas(framework, key, nextValue, loaded.revision);
      return { value: nextValue, revision: Number(saved?.revision || loaded.revision + 1) };
    } catch (err) {
      const msg = String(err?.message || err || "");
      if (msg.includes("REVISION_MISMATCH") || msg.includes("revision") || msg.includes("409")) {
        lastError = err;
        continue;
      }
      throw err;
    }
  }
  throw lastError || new Error(`并发保存 ${key} 冲突重试次数耗尽，请稍后重试`);
}


export function resolveActiveCreatorAnchor(creator) {
  if (!creator || !Array.isArray(creator.anchorTakes) || !creator.anchorTakes.length) {
    return null;
  }
  const active = creator.activeAnchorId
    ? creator.anchorTakes.find((t) => t && t.takeId === creator.activeAnchorId)
    : null;
  return active || creator.anchorTakes[creator.anchorTakes.length - 1] || null;
}

export function resolveActiveClipKeyframe(clip) {
  if (!clip || !Array.isArray(clip.keyframeTakes) || !clip.keyframeTakes.length) {
    return null;
  }
  const active = clip.activeKeyframeTakeId
    ? clip.keyframeTakes.find((t) => t && t.takeId === clip.activeKeyframeTakeId)
    : null;
  return active || clip.keyframeTakes[clip.keyframeTakes.length - 1] || null;
}

export function resolveClipLastFrame(clip) {
  if (!clip || typeof clip !== "object") return null;
  return clip.lastFrameImage || null;
}

export function listBgmTakes(video) {
  if (!video || typeof video !== "object") return [];
  if (Array.isArray(video.bgmTakes) && video.bgmTakes.length) {
    return video.bgmTakes.filter((t) => t && t.audio);
  }
  if (video.bgm?.audio) {
    return [
      {
        takeId: video.bgm.takeId || "bgm_legacy",
        audio: video.bgm.audio,
        prompt: video.bgm.prompt || "",
        stylePreset: video.bgm.stylePreset || "upbeat_acoustic",
        durationSeconds: Number(video.bgm.durationSeconds || video.targetSeconds || 24),
        source: video.bgm.source || "generated",
        sceneRunId: video.bgm.sceneRunId || null,
        createdAt: video.bgm.createdAt || video.updatedAt || null,
      },
    ];
  }
  return [];
}

export function resolveActiveBgmTake(video) {
  if (!video || typeof video !== "object") return null;
  if (video.bgmEnabled === false) return null;
  const takes = listBgmTakes(video);
  if (!takes.length) return null;
  if (video.activeBgmId === null && Array.isArray(video.bgmTakes) && video.bgmTakes.length) {
    return null;
  }
  if (video.activeBgmId) {
    const hit = takes.find((t) => t.takeId === video.activeBgmId);
    if (hit) return hit;
  }
  return takes[takes.length - 1] || null;
}

export function resolveActiveClipTake(clip) {
  if (!clip || !Array.isArray(clip.takes) || !clip.takes.length) {
    return null;
  }
  const active = clip.activeTakeId
    ? clip.takes.find((t) => t && t.takeId === clip.activeTakeId)
    : null;
  return active || clip.takes[clip.takes.length - 1] || null;
}

export function summarizeCreator(creator) {
  const anchor = resolveActiveCreatorAnchor(creator);
  const hasVoice = Boolean(creator?.voice?.referenceAudio);
  return {
    creatorId: creator.creatorId,
    name: creator.name || creator.creatorId,
    appearance: creator.appearance || "",
    personaNote: creator.personaNote || "",
    anchorCount: Array.isArray(creator.anchorTakes) ? creator.anchorTakes.length : 0,
    activeAnchorId: anchor?.takeId || null,
    activeAnchorPreview: mediaUrlOf(anchor?.image),
    hasVoice,
    voiceMode: hasVoice ? "creator_voice_ref" : "h3_default",
    voiceDesign: creator?.voice?.voiceDesign || "",
    voicePreview: mediaUrlOf(creator?.voice?.referenceAudio),
    updatedAt: creator.updatedAt || null,
  };
}

export function summarizeProduct(product) {
  const refs = Array.isArray(product.referenceImages) ? product.referenceImages : [];
  return {
    productId: product.productId,
    name: product.name || product.productId,
    brand: product.brand || "",
    category: product.category || "",
    appearanceLock: product.appearanceLock || "",
    negativeConstraints: product.negativeConstraints || "",
    featureChecklist: Array.isArray(product.featureChecklist) ? product.featureChecklist : [],
    refCount: refs.length,
    anchorTakeCount: Array.isArray(product.anchorTakes) ? product.anchorTakes.length : 0,
    primaryImagePreview: mediaUrlOf(refs[0]),
    videoNos: Array.isArray(product.videoNos) ? product.videoNos : [],
    videoCount: Array.isArray(product.videoNos) ? product.videoNos.length : 0,
    updatedAt: product.updatedAt || null,
  };
}

export function summarizeVideo(video, { productName = "", creatorName = "" } = {}) {
  const order = Array.isArray(video.clipOrder) ? video.clipOrder : Object.keys(video.clips || {});
  let plannedSeconds = 0;
  let keyframeCount = 0;
  let completedClipCount = 0;
  for (const cid of order) {
    const clip = video.clips?.[cid];
    if (!clip) continue;
    plannedSeconds += Number(clip.durationSeconds || 0);
    if (resolveActiveClipKeyframe(clip)) keyframeCount += 1;
    if (resolveActiveClipTake(clip)) completedClipCount += 1;
  }
  return {
    videoKey: videoStoreKey(video.productId, video.videoNo),
    productId: video.productId,
    productName: productName || video.productId,
    videoNo: video.videoNo,
    title: video.title || `${video.productId} ${video.videoNo}`,
    creatorId: video.creatorId || "",
    creatorName: creatorName || video.creatorId || "",
    hookAngle: video.hookAngle || "",
    ratio: video.ratio || "9:16",
    refWeight: video.refWeight || "high",
    plannedSeconds: Math.round(plannedSeconds * 10) / 10,
    mergedDurationSeconds: Number(video.mergedDurationSeconds || 0) || null,
    clipCount: order.length,
    keyframeCount,
    completedClipCount,
    hasBgm: Boolean(resolveActiveBgmTake(video)?.audio),
    bgmEnabled: video.bgmEnabled !== false,
    bgmTakeCount: listBgmTakes(video).length,
    bgmUrl: mediaUrlOf(resolveActiveBgmTake(video)?.audio),
    subtitleEnabled: video.subtitleConfig?.enabled !== false,
    mergedFile: video.mergedFile || null,
    mergedAt: video.mergedAt || null,
    updatedAt: video.updatedAt || null,
  };
}

export async function updateSummary(framework, mutator) {
  for (let attempt = 0; attempt < 4; attempt += 1) {
    const loaded = await loadDoc(framework, SUMMARY_KEY, createEmptySummary);
    const summary = loaded.value || createEmptySummary();
    if (!summary.creators || typeof summary.creators !== "object") summary.creators = {};
    if (!summary.products || typeof summary.products !== "object") summary.products = {};
    if (!summary.videos || typeof summary.videos !== "object") summary.videos = {};
    mutator(summary);
    summary.updatedAt = new Date().toISOString();
    try {
      await saveDocCas(framework, SUMMARY_KEY, summary, loaded.revision);
      return summary;
    } catch (err) {
      if (attempt === 3) throw err;
    }
  }
  return createEmptySummary();
}
