/**
 * 单镜首帧生成与选版动作（generate_keyframe / generate_keyframes / select_keyframe_take）。
 *
 * 首帧是「首帧 + 参考 I2V」主路线的第一步：
 * 融合包内全局人物锚点图 + 商品多角度参考图 + 真实手机实拍场景，先锁定 9:16 静态起帧再出片。
 */
import { buildKeyframePrompt } from "../prompts.mjs";
import {
  makeTakeId,
  mediaUrlOf,
  parseJsonArray,
  ratioToDimensions,
  runImageScene,
} from "../sdk.mjs";
import {
  creatorStoreKey,
  loadDoc,
  mutateDocCas,
  normalizeId,
  normalizeVideoNo,
  productStoreKey,
  resolveActiveClipKeyframe,
  resolveActiveCreatorAnchor,
  saveDocCas,
  summarizeVideo,
  updateSummary,
  videoStoreKey,
} from "../state.mjs";

async function loadVideoContext(framework, inputs) {
  const productId = normalizeId(inputs.product_id || inputs.product, "product_id");
  const videoNo = normalizeVideoNo(inputs.video_no || "v01");
  const vKey = videoStoreKey(productId, videoNo);
  const vLoaded = await loadDoc(framework, vKey);
  if (!vLoaded.exists || !vLoaded.value) {
    throw new Error(`未找到带货视频：${productId} / ${videoNo}，请先调用 create_video`);
  }
  const video = vLoaded.value;
  const pLoaded = await loadDoc(framework, productStoreKey(productId));
  const product = pLoaded.value || { productId, name: productId, referenceImages: [], appearanceLock: "" };
  const cLoaded = video.creatorId ? await loadDoc(framework, creatorStoreKey(video.creatorId)) : { exists: false, value: null };
  const creator = cLoaded.value || null;
  return { productId, videoNo, vKey, vLoaded, video, product, creator };
}

function collectKeyframeRefs(creator, product, clip) {
  const refs = [];
  let creatorRefIndex = null;
  const productRefIndices = [];

  if (creator && clip.creatorInFrame !== false) {
    const anchor = resolveActiveCreatorAnchor(creator);
    if (anchor?.image) {
      refs.push(anchor.image);
      creatorRefIndex = refs.length;
    }
  }
  if (product && clip.productInFrame !== false && Array.isArray(product.referenceImages)) {
    for (const img of product.referenceImages.slice(0, 4)) {
      refs.push(img);
      productRefIndices.push(refs.length);
    }
  }
  return { refs, creatorRefIndex, productRefIndices };
}

export async function generateKeyframe({ framework, inputs, log }) {
  const ctx = await loadVideoContext(framework, inputs);
  const clipId = normalizeId(inputs.clip_id, "clip_id");
  const clip = ctx.video.clips?.[clipId];
  if (!clip) {
    throw new Error(`视频 ${ctx.productId}/${ctx.videoNo} 不存在镜头：${clipId}`);
  }

  if (inputs.visual_brief !== undefined && String(inputs.visual_brief).trim()) {
    clip.visualBrief = String(inputs.visual_brief).trim();
  }

  const { refs, creatorRefIndex, productRefIndices } = collectKeyframeRefs(ctx.creator, ctx.product, clip);
  const prompt = buildKeyframePrompt({
    creator: ctx.creator,
    product: ctx.product,
    video: ctx.video,
    clip,
    creatorRefIndex,
    productRefIndices,
    directorNotes: String(inputs.director_notes || "").trim(),
  });
  const dims = ratioToDimensions(inputs.ratio || ctx.video.ratio || "9:16");
  const imageInputs = {
    prompt,
    ratio: dims.ratio,
    mp: String(inputs.image_mp || "1"),
    ...(refs.length ? { images: refs } : {}),
  };

  if (inputs.dry_run === true) {
    return {
      outputs: {
        action: "generate_keyframe",
        dryRun: true,
        productId: ctx.productId,
        videoNo: ctx.videoNo,
        clipId,
        refCount: refs.length,
        creatorRefIndex,
        productRefIndices,
        prompt,
        imageInputsPreview: imageInputs,
      },
    };
  }

  const imgRes = await runImageScene(framework, {
    inputValues: imageInputs,
    title: `UGC 首帧 · ${ctx.product.name} ${ctx.videoNo} ${clipId}`,
    log,
  });
  const image = imgRes.media[0];
  const takeId = makeTakeId("kf");
  const kfTake = {
    takeId,
    image,
    prompt,
    refCount: refs.length,
    sceneRunId: imgRes.runId,
    generationInput: {
      model: "image_generation",
      prompt,
      refImages: refs.map(mediaUrlOf).filter(Boolean),
      params: {
        ratio: dims.ratio,
        mp: imageInputs.mp,
        refCount: refs.length,
        productRefCount: productRefIndices.length,
        hasCreatorRef: Boolean(creatorRefIndex),
      },
    },
    createdAt: new Date().toISOString(),
  };

  const { value: latestVideo } = await mutateDocCas(framework, ctx.vKey, (doc) => {
    const targetClip = doc.clips?.[clipId];
    if (!targetClip) {
      throw new Error(`视频 ${ctx.productId}/${ctx.videoNo} 不存在镜头：${clipId}`);
    }
    if (!Array.isArray(targetClip.keyframeTakes)) targetClip.keyframeTakes = [];
    targetClip.keyframeTakes.push(kfTake);
    targetClip.activeKeyframeTakeId = takeId;
    return doc;
  });
  const summaryItem = summarizeVideo(latestVideo, {
    productName: ctx.product.name,
    creatorName: ctx.creator?.name || latestVideo.creatorId,
  });
  await updateSummary(framework, (summary) => {
    summary.videos[ctx.vKey] = summaryItem;
  });
  return {
    outputs: {
      action: "generate_keyframe",
      productId: ctx.productId,
      videoNo: ctx.videoNo,
      clipId,
      takeId,
      image,
      images: [image],
      previewUrl: mediaUrlOf(image),
      video: summaryItem,
    },
  };
}

export async function generateKeyframesBatch({ framework, inputs, log }) {
  const ctx = await loadVideoContext(framework, inputs);
  const onlyMissing = inputs.only_missing !== false;
  const requestedIds = inputs.clip_ids ? parseJsonArray(inputs.clip_ids, "clip_ids").map((x) => String(x).trim()).filter(Boolean) : [];
  const targetIds = requestedIds.length ? requestedIds : (ctx.video.clipOrder || []);
  if (!targetIds.length) {
    throw new Error(`视频 ${ctx.productId}/${ctx.videoNo} 尚未配置任何镜头`);
  }

  const results = [];
  const skipped = [];
  const images = [];
  for (const cid of targetIds) {
    const clip = ctx.video.clips?.[cid];
    if (!clip) {
      throw new Error(`视频 ${ctx.productId}/${ctx.videoNo} 不存在镜头：${cid}`);
    }
    if (onlyMissing && resolveActiveClipKeyframe(clip)) {
      skipped.push(cid);
      continue;
    }
    const res = await generateKeyframe({
      framework,
      inputs: {
        ...inputs,
        clip_id: cid,
        visual_brief: undefined,
      },
      log,
    });
    results.push({
      clipId: cid,
      takeId: res.outputs.takeId || null,
      dryRun: Boolean(res.outputs.dryRun),
      previewUrl: res.outputs.previewUrl || "",
    });
    if (res.outputs.image) images.push(res.outputs.image);
  }

  return {
    outputs: {
      action: "generate_keyframes",
      productId: ctx.productId,
      videoNo: ctx.videoNo,
      generatedCount: results.length,
      skippedClipIds: skipped,
      results,
      images,
    },
  };
}

export async function selectKeyframeTake({ framework, inputs, log }) {
  const ctx = await loadVideoContext(framework, inputs);
  const clipId = normalizeId(inputs.clip_id, "clip_id");
  const takeId = normalizeId(inputs.take_id, "take_id");
  const clip = ctx.video.clips?.[clipId];
  if (!clip) {
    throw new Error(`视频 ${ctx.productId}/${ctx.videoNo} 不存在镜头：${clipId}`);
  }
  const hit = (clip.keyframeTakes || []).find((t) => t && t.takeId === takeId);
  if (!hit) {
    throw new Error(`镜头 ${clipId} 不存在首帧版本：${takeId}`);
  }
  clip.activeKeyframeTakeId = takeId;
  await saveDocCas(framework, ctx.vKey, ctx.video, ctx.vLoaded.revision);
  log?.("info", "已切换单镜首帧版本", { productId: ctx.productId, videoNo: ctx.videoNo, clipId, takeId });
  return {
    outputs: {
      action: "select_keyframe_take",
      productId: ctx.productId,
      videoNo: ctx.videoNo,
      clipId,
      takeId,
      image: hit.image,
    },
  };
}
