/**
 * 商品下的多条 30 秒带货视频管理动作（create_video / update_video / delete_video / inspect_video）。
 */
import { normalizeRefWeight, resolveClipAudioPlan } from "../prompts.mjs";
import { normalizeSingleMedia, normalizeStandardResolution, parseJsonArray } from "../sdk.mjs";
import {
  createEmptyProduct,
  createEmptyVideo,
  creatorStoreKey,
  loadDoc,
  MAX_HARD_VIDEO_SECONDS,
  MAX_RECOMMENDED_VIDEO_SECONDS,
  normalizeId,
  normalizeVideoNo,
  productStoreKey,
  resolveActiveClipKeyframe,
  resolveActiveClipTake,
  resolveClipLastFrame,
  saveDocCas,
  summarizeProduct,
  summarizeVideo,
  updateSummary,
  videoStoreKey,
} from "../state.mjs";

const VALID_ROLES = new Set(["hook", "talking_head", "product_demo", "comparison", "cta"]);
const VALID_AUDIO_MODES = new Set(["auto", "native", "forced", "silent"]);

function normalizeClipInput(raw, index, existing = null) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    throw new Error(`clips[${index}] 必须为对象`);
  }
  const clipId = String(raw.clip_id || raw.clipId || existing?.clipId || `c${String(index + 1).padStart(2, "0")}`).trim();
  const roleRaw = String(raw.role || existing?.role || (index === 0 ? "hook" : "talking_head")).trim().toLowerCase();
  const role = VALID_ROLES.has(roleRaw) ? roleRaw : "talking_head";
  const durationRaw = Number(raw.duration_seconds ?? raw.durationSeconds ?? existing?.durationSeconds ?? 5);
  const durationSeconds = Number.isFinite(durationRaw) ? Math.min(15, Math.max(2, durationRaw)) : 5;
  const audioModeRaw = String(raw.audio_mode || raw.audioMode || existing?.audioMode || "auto").trim().toLowerCase();
  const audioMode = VALID_AUDIO_MODES.has(audioModeRaw) ? audioModeRaw : "auto";
  const isBRoll = role === "product_demo" || role === "comparison";
  const clearLastFrame = raw.clear_last_frame === true || raw.clearLastFrame === true;
  const hasExplicitLastFrame = raw.last_frame_image !== undefined || raw.lastFrameImage !== undefined;
  const lastFrameImage = clearLastFrame
    ? null
    : (hasExplicitLastFrame
      ? (normalizeSingleMedia(raw.last_frame_image ?? raw.lastFrameImage) || null)
      : (existing?.lastFrameImage || null));

  return {
    clipId,
    role,
    durationSeconds,
    visualBrief: String(raw.visual_brief ?? raw.visualBrief ?? existing?.visualBrief ?? "").trim(),
    spokenLine: String(raw.spoken_line ?? raw.spokenLine ?? existing?.spokenLine ?? "").trim(),
    cameraStyle: String(raw.camera_style ?? raw.cameraStyle ?? existing?.cameraStyle ?? "").trim(),
    productInFrame: raw.product_in_frame !== undefined
      ? Boolean(raw.product_in_frame)
      : (raw.productInFrame !== undefined ? Boolean(raw.productInFrame) : (existing?.productInFrame ?? true)),
    creatorInFrame: raw.creator_in_frame !== undefined
      ? Boolean(raw.creator_in_frame)
      : (raw.creatorInFrame !== undefined ? Boolean(raw.creatorInFrame) : (existing?.creatorInFrame ?? !isBRoll)),
    audioMode,
    keyframeTakes: Array.isArray(existing?.keyframeTakes) ? existing.keyframeTakes : [],
    activeKeyframeTakeId: existing?.activeKeyframeTakeId || null,
    lastFrameImage,
    takes: Array.isArray(existing?.takes) ? existing.takes : [],
    activeTakeId: existing?.activeTakeId || null,
    voiceTrack: existing?.voiceTrack || null,
  };
}

function applyClipsToVideo(video, rawClips) {
  const arr = parseJsonArray(rawClips, "clips");
  if (!arr.length) return { warnings: [] };
  const nextOrder = [];
  const nextClips = {};
  let totalSeconds = 0;

  for (let i = 0; i < arr.length; i += 1) {
    const candidateId = String(arr[i]?.clip_id || arr[i]?.clipId || `c${String(i + 1).padStart(2, "0")}`).trim();
    const existing = video.clips?.[candidateId] || null;
    const normalized = normalizeClipInput(arr[i], i, existing);
    if (nextClips[normalized.clipId]) {
      throw new Error(`镜头 ID 重复：${normalized.clipId}`);
    }
    nextOrder.push(normalized.clipId);
    nextClips[normalized.clipId] = normalized;
    totalSeconds += normalized.durationSeconds;
  }

  if (totalSeconds > MAX_HARD_VIDEO_SECONDS) {
    throw new Error(
      `本条视频镜头总时长 ${totalSeconds} 秒超过上限 ${MAX_HARD_VIDEO_SECONDS} 秒（UGC 带货面向 30 秒内短视频，请精简镜头时长）`,
    );
  }
  const warnings = [];
  if (totalSeconds > MAX_RECOMMENDED_VIDEO_SECONDS) {
    warnings.push(`当前镜头总时长 ${totalSeconds} 秒略超 30 秒建议线，建议控制在 15–30 秒内以提高完播率。`);
  }

  video.clipOrder = nextOrder;
  video.clips = nextClips;
  return { warnings, totalSeconds };
}

function pickNextVideoNo(existingNos) {
  const used = new Set((existingNos || []).map((v) => normalizeVideoNo(v)));
  for (let i = 1; i <= 999; i += 1) {
    const candidate = `v${String(i).padStart(2, "0")}`;
    if (!used.has(candidate)) return candidate;
  }
  return `v${Date.now().toString(36).slice(-4)}`;
}

async function ensureProductDoc(framework, productId) {
  const pKey = productStoreKey(productId);
  const loaded = await loadDoc(framework, pKey, () => createEmptyProduct(productId));
  return { key: pKey, loaded };
}

export async function createVideo({ framework, inputs, log }) {
  const productId = normalizeId(inputs.product_id || inputs.product, "product_id");
  const { key: pKey, loaded: pLoaded } = await ensureProductDoc(framework, productId);
  const product = pLoaded.value;

  const videoNo = inputs.video_no ? normalizeVideoNo(inputs.video_no) : pickNextVideoNo(product.videoNos);
  const vKey = videoStoreKey(productId, videoNo);
  const vLoaded = await loadDoc(framework, vKey, () => createEmptyVideo(productId, videoNo));
  const video = vLoaded.value;

  const creatorId = String(inputs.creator_id || inputs.creator || video.creatorId || "").trim();
  let creatorName = "";
  if (creatorId) {
    const cLoaded = await loadDoc(framework, creatorStoreKey(creatorId));
    if (!cLoaded.exists || !cLoaded.value) {
      throw new Error(`未找到包内全局人物「${creatorId}」，请先调用 upsert_creator 或 generate_creator_anchor 创建人物`);
    }
    video.creatorId = cLoaded.value.creatorId;
    creatorName = cLoaded.value.name || cLoaded.value.creatorId;
  }

  if (inputs.title) video.title = String(inputs.title).trim();
  if (inputs.hook_angle !== undefined) video.hookAngle = String(inputs.hook_angle || "").trim();
  if (inputs.setting !== undefined && String(inputs.setting).trim()) {
    video.setting = String(inputs.setting).trim();
  }
  if (inputs.outfit_override !== undefined) {
    video.outfitOverride = String(inputs.outfit_override || "").trim();
  }
  if (inputs.ratio) video.ratio = String(inputs.ratio).trim();
  if (inputs.video_resolution !== undefined && String(inputs.video_resolution).trim()) {
    video.outputResolution = normalizeStandardResolution(inputs.video_resolution);
  } else if (inputs.output_resolution !== undefined && String(inputs.output_resolution).trim()) {
    video.outputResolution = normalizeStandardResolution(inputs.output_resolution);
  }
  if (inputs.ref_weight !== undefined && String(inputs.ref_weight).trim()) {
    video.refWeight = normalizeRefWeight(inputs.ref_weight);
  }
  if (inputs.target_seconds !== undefined && inputs.target_seconds !== null && inputs.target_seconds !== "") {
    const sec = Number(inputs.target_seconds);
    if (!Number.isFinite(sec) || sec < 5 || sec > MAX_HARD_VIDEO_SECONDS) {
      throw new Error(`target_seconds 必须在 5–${MAX_HARD_VIDEO_SECONDS} 秒之间`);
    }
    video.targetSeconds = sec;
  }

  const clipMeta = inputs.clips !== undefined ? applyClipsToVideo(video, inputs.clips) : { warnings: [] };

  const hasSingleClipLastFrameOp = inputs.clip_id
    && (inputs.clear_last_frame === true || inputs.last_frame_image !== undefined || inputs.last_frame !== undefined);
  if (hasSingleClipLastFrameOp) {
    const targetClipId = normalizeId(inputs.clip_id, "clip_id");
    const targetClip = video.clips?.[targetClipId];
    if (!targetClip) {
      throw new Error(`视频 ${productId}/${videoNo} 不存在镜头：${targetClipId}`);
    }
    if (inputs.clear_last_frame === true) {
      targetClip.lastFrameImage = null;
    } else {
      targetClip.lastFrameImage = normalizeSingleMedia(inputs.last_frame_image ?? inputs.last_frame) || null;
    }
  }

  await saveDocCas(framework, vKey, video, vLoaded.revision);

  if (!Array.isArray(product.videoNos)) product.videoNos = [];
  if (!product.videoNos.includes(videoNo)) {
    product.videoNos.push(videoNo);
    await saveDocCas(framework, pKey, product, pLoaded.revision);
  } else if (!pLoaded.exists) {
    await saveDocCas(framework, pKey, product, pLoaded.revision);
  }

  const videoSummary = summarizeVideo(video, { productName: product.name, creatorName });
  await updateSummary(framework, (summary) => {
    summary.products[pKey] = summarizeProduct(product);
    summary.videos[vKey] = videoSummary;
  });

  log?.("info", "已创建/更新带货视频", {
    productId,
    videoNo,
    creatorId: video.creatorId,
    clipCount: video.clipOrder.length,
  });

  return {
    outputs: {
      action: "create_video",
      video: videoSummary,
      videoDoc: video,
      warnings: clipMeta.warnings || [],
    },
  };
}

export async function updateVideo(ctx) {
  const res = await createVideo(ctx);
  res.outputs.action = "update_video";
  return res;
}

export async function deleteVideo({ framework, inputs, log }) {
  const productId = normalizeId(inputs.product_id || inputs.product, "product_id");
  const videoNo = normalizeVideoNo(normalizeId(inputs.video_no, "video_no"));
  const vKey = videoStoreKey(productId, videoNo);
  const pKey = productStoreKey(productId);

  const vLoaded = await loadDoc(framework, vKey);
  if (vLoaded.exists && typeof framework.store.delete === "function") {
    await framework.store.delete(vKey);
  }

  const pLoaded = await loadDoc(framework, pKey);
  if (pLoaded.exists && pLoaded.value) {
    pLoaded.value.videoNos = (pLoaded.value.videoNos || []).filter((n) => n !== videoNo);
    await saveDocCas(framework, pKey, pLoaded.value, pLoaded.revision);
  }

  await updateSummary(framework, (summary) => {
    delete summary.videos[vKey];
    if (pLoaded.exists && pLoaded.value) {
      summary.products[pKey] = summarizeProduct(pLoaded.value);
    }
  });

  log?.("info", "已删除带货视频", { productId, videoNo });
  return {
    outputs: {
      action: "delete_video",
      productId,
      videoNo,
      deleted: vLoaded.exists,
    },
  };
}

export async function inspectVideo({ framework, inputs }) {
  const productId = normalizeId(inputs.product_id || inputs.product, "product_id");
  const videoNo = normalizeVideoNo(inputs.video_no || "v01");
  const vKey = videoStoreKey(productId, videoNo);
  const vLoaded = await loadDoc(framework, vKey);
  if (!vLoaded.exists || !vLoaded.value) {
    throw new Error(`未找到带货视频：${productId} / ${videoNo}`);
  }
  const video = vLoaded.value;
  const pLoaded = await loadDoc(framework, productStoreKey(productId));
  const cLoaded = video.creatorId ? await loadDoc(framework, creatorStoreKey(video.creatorId)) : { exists: false, value: null };
  const creator = cLoaded.value || null;

  const clipDetails = (video.clipOrder || []).map((cid) => {
    const clip = video.clips?.[cid];
    if (!clip) return null;
    const kf = resolveActiveClipKeyframe(clip);
    const take = resolveActiveClipTake(clip);
    const audioPlan = resolveClipAudioPlan({ clip, creator });
    return {
      clipId: clip.clipId,
      role: clip.role,
      durationSeconds: clip.durationSeconds,
      visualBrief: clip.visualBrief,
      spokenLine: clip.spokenLine,
      keyframeTakeCount: (clip.keyframeTakes || []).length,
      activeKeyframeTakeId: kf?.takeId || null,
      hasLastFrame: Boolean(resolveClipLastFrame(clip)),
      lastFrameImage: resolveClipLastFrame(clip),
      videoTakeCount: (clip.takes || []).length,
      keyframeTakeCount: (clip.keyframeTakes || []).length,
      activeKeyframeTakeId: kf?.takeId || null,
      videoTakeCount: (clip.takes || []).length,
      activeTakeId: take?.takeId || null,
    };
  }).filter(Boolean);

  return {
    outputs: {
      action: "inspect_video",
      video: summarizeVideo(video, {
        productName: pLoaded.value?.name || productId,
        creatorName: creator?.name || video.creatorId,
      }),
      videoDoc: video,
      creator: creator ? { creatorId: creator.creatorId, name: creator.name, hasVoice: Boolean(creator.voice?.referenceAudio) } : null,
      clips: clipDetails,
    },
  };
}
