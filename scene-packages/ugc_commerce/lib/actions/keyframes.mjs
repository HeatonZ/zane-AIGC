/**
 * 单镜首帧生成与选版动作（generate_keyframe / generate_keyframes / select_keyframe_take）。
 *
 * 首帧是「首帧 + 参考 I2V」主路线的第一步：
 * 融合包内全局人物锚点图 + 商品多角度参考图 + 真实手机实拍场景，先锁定 9:16 静态起帧再出片。
 */
import { buildKeyframePrompt, deriveProductFeatureChecklist } from "../prompts.mjs";
import {
  makeTakeId,
  mediaUrlOf,
  parseJsonArray,
  ratioToDimensions,
  runBoundScene,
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
async function evaluateKeyframeProductChecklist({ framework, product, clip, image, refs, prompt, checklist, log }) {
  const checkedAt = new Date().toISOString();
  if (!checklist.length || clip.productInFrame === false) {
    return {
      passed: true,
      mode: "skipped",
      checklist,
      items: [],
      issues: [],
      checkedAt,
    };
  }

  // 1. 若宿主或测试注入了专用首帧视觉核对钩子（framework.qa.checkKeyframe）
  if (typeof framework?.qa?.checkKeyframe === "function") {
    const raw = await framework.qa.checkKeyframe({
      image,
      referenceImages: refs,
      product,
      clip,
      checklist,
    });
    const issues = Array.isArray(raw?.issues) ? raw.issues.map((s) => String(s || "").trim()).filter(Boolean) : [];
    const items = Array.isArray(raw?.items) && raw.items.length
      ? raw.items
      : checklist.map((feature) => ({
        feature,
        passed: raw?.passed !== false && !issues.some((i) => i.includes(feature)),
        note: "",
      }));
    return {
      passed: raw?.passed !== false && issues.length === 0,
      mode: "vision_qa",
      checklist,
      items,
      issues,
      checkedAt,
    };
  }

  // 2. 若工作台绑定了视觉质检子场景（keyframe_qa / vision_qa / qa）
  const available = typeof framework?.scenes?.list === "function" ? framework.scenes.list() : [];
  const qaScene = available.find((s) => ["keyframe_qa", "vision_qa", "qa"].includes(String(s?.key || "")));
  if (qaScene) {
    try {
      const qaRes = await runBoundScene(framework, {
        scene: qaScene.key,
        inputValues: {
          image: [image],
          ...(refs.length ? { reference_images: refs } : {}),
          product_name: product.name || product.productId,
          appearance_lock: product.appearanceLock || "",
          negative_constraints: product.negativeConstraints || "",
          checklist: JSON.stringify(checklist),
        },
        title: `首帧商品特征核对 · ${product.name || product.productId} ${clip.clipId}`,
        log,
      });
      const verdict = qaRes.get("qa_result") || qaRes.get("result") || qaRes.get("verdict") || null;
      const parsed = typeof verdict === "string"
        ? (() => { try { return JSON.parse(verdict); } catch { return null; } })()
        : (verdict && typeof verdict === "object" ? verdict : null);
      if (parsed) {
        const issues = Array.isArray(parsed.issues) ? parsed.issues.map((s) => String(s || "").trim()).filter(Boolean) : [];
        const items = Array.isArray(parsed.items) && parsed.items.length
          ? parsed.items
          : checklist.map((feature) => ({
            feature,
            passed: parsed.passed !== false && !issues.some((i) => i.includes(feature)),
            note: "",
          }));
        return {
          passed: parsed.passed !== false && issues.length === 0,
          mode: "vision_qa",
          checklist,
          items,
          issues,
          checkedAt,
        };
      }
    } catch (err) {
      log?.("warn", "首帧视觉质检场景执行失败，回退为约束核对清单", { error: String(err?.message || err) });
    }
  }

  // 3. 确定性约束核对（确保所有锁定特征与负面禁忌已注入提示词且携带商品参考图）
  const issues = [];
  const items = checklist.map((feature) => {
    const core = feature.replace(/^(外观锁定：|禁止出现：)/, "").trim();
    const injected = !core || prompt.includes(core);
    if (!injected) {
      issues.push(`提示词未包含特征约束：${feature}`);
    }
    return {
      feature,
      passed: injected,
      note: injected ? "已强制注入生成约束" : "未注入",
    };
  });
  return {
    passed: issues.length === 0,
    mode: "constraint_guard",
    checklist,
    items,
    issues,
    checkedAt,
  };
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
  const checklist = clip.productInFrame === false ? [] : deriveProductFeatureChecklist(ctx.product);
  const baseDirectorNotes = String(inputs.director_notes || "").trim();
  const dims = ratioToDimensions(inputs.ratio || ctx.video.ratio || "9:16");
  const imageMp = String(inputs.image_mp || "1");

  const buildInputsForAttempt = (extraCorrection = "") => {
    const combinedNotes = [baseDirectorNotes, extraCorrection].filter(Boolean).join("\n");
    const prompt = buildKeyframePrompt({
      creator: ctx.creator,
      product: ctx.product,
      video: ctx.video,
      clip,
      creatorRefIndex,
      productRefIndices,
      directorNotes: combinedNotes,
    });
    return {
      prompt,
      imageInputs: {
        prompt,
        ratio: dims.ratio,
        mp: imageMp,
        ...(refs.length ? { images: refs } : {}),
      },
    };
  };

  if (inputs.dry_run === true) {
    const { prompt, imageInputs } = buildInputsForAttempt();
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
        checklist,
        prompt,
        imageInputsPreview: imageInputs,
      },
    };
  }

  const autoQa = inputs.auto_qa_keyframe !== false;
  const maxRetriesRaw = Number(inputs.qa_max_retries ?? 2);
  const maxRetries = autoQa && Number.isFinite(maxRetriesRaw) ? Math.max(0, Math.min(3, Math.round(maxRetriesRaw))) : 0;

  let correctionNote = "";
  let finalImgRes = null;
  let finalPrompt = "";
  let finalQaCheck = null;
  let attempts = 0;

  for (let attempt = 0; attempt <= maxRetries; attempt += 1) {
    attempts = attempt + 1;
    const { prompt, imageInputs } = buildInputsForAttempt(correctionNote);
    const imgRes = await runImageScene(framework, {
      inputValues: imageInputs,
      title: `UGC 首帧 · ${ctx.product.name} ${ctx.videoNo} ${clipId}${attempt > 0 ? `（特征修正重抽 #${attempt}）` : ""}`,
      log,
    });
    const candidateImage = imgRes.media[0];
    const qaCheck = await evaluateKeyframeProductChecklist({
      framework,
      product: ctx.product,
      clip,
      image: candidateImage,
      refs,
      prompt,
      checklist,
      log,
    });
    finalImgRes = imgRes;
    finalPrompt = prompt;
    finalQaCheck = { ...qaCheck, attempts };
    if (qaCheck.passed || attempt >= maxRetries) {
      break;
    }
    const issueSummary = qaCheck.issues.length ? qaCheck.issues.join("；") : "商品关键特征与锁定描述不符";
    correctionNote = `【上轮首帧商品特征核对未通过（第 ${attempts} 次），本轮必须彻底修正】${issueSummary}`;
    log?.("warn", "首帧商品特征核对未通过，自动重抽", {
      clipId,
      attempt: attempts,
      issues: qaCheck.issues,
    });
  }

  const image = finalImgRes.media[0];
  const takeId = makeTakeId("kf");
  const kfTake = {
    takeId,
    image,
    prompt: finalPrompt,
    refCount: refs.length,
    sceneRunId: finalImgRes.runId,
    qaCheck: finalQaCheck,
    generationInput: {
      model: "image_generation",
      prompt: finalPrompt,
      refImages: refs.map(mediaUrlOf).filter(Boolean),
      params: {
        ratio: dims.ratio,
        mp: imageMp,
        refCount: refs.length,
        productRefCount: productRefIndices.length,
        hasCreatorRef: Boolean(creatorRefIndex),
        ...(ctx.product.negativeConstraints ? { negativeConstraints: ctx.product.negativeConstraints } : {}),
        qaAttempts: attempts,
        qaPassed: finalQaCheck?.passed !== false,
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
      qaCheck: finalQaCheck,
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
