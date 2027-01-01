/**
 * 分镜逐镜出图与多版本选片动作：produce_frame / select_frame_take。
 * 支持单镜独立抽卡、重抽与多版本 takes 切换，避免因单张图不满意整条重跑。
 */
import { VALID_FRAME_MOTIONS, buildAnchoredShotPrompt } from "../script.mjs";
import { extractMedia, normalizeMediaList, runImageScene } from "../sdk.mjs";
import {
  appendFrameTake,
  assetRefIdentity,
  createEmptySeries,
  createEmptyStory,
  filterAssetsForShot,
  getSelectedFrameImage,
  loadDoc,
  nextTakeId,
  normalizeBool,
  normalizeNameList,
  resolveInheritedContext,
  safeId,
  seriesStoreKey,
  storyKey,
  storyStoreKey,
  syncStorySummary,
  toRuntimeMediaRef,
  updateDoc,
} from "../state.mjs";
import { resolveEffectiveNegative, resolveEffectiveStyle } from "../style_presets.mjs";

function resolveFrameMeta(frame, inputs, isSingleTarget) {
  const pickStr = (frameVal, inputVal) => (
    isSingleTarget && inputVal !== undefined && String(inputVal).trim() !== ""
      ? String(inputVal).trim()
      : String(frameVal || "").trim()
  );
  const pickNames = (frameVal, inputVal) => (
    isSingleTarget && inputVal !== undefined && inputVal !== null && String(inputVal).trim() !== ""
      ? normalizeNameList(inputVal)
      : normalizeNameList(frameVal)
  );
  const rawMotion = pickStr(frame.motion, inputs.frame_motion).toLowerCase();
  const motion = VALID_FRAME_MOTIONS.has(rawMotion) ? rawMotion : "";
  const rawWeight = isSingleTarget && inputs.duration_weight !== undefined && inputs.duration_weight !== ""
    ? Number(inputs.duration_weight)
    : Number(frame.durationWeight);
  const durationWeight = Number.isFinite(rawWeight) && rawWeight > 0 ? Number(rawWeight.toFixed(3)) : null;
  let inheritPrevFrame = frame.inheritPrevFrame;
  if (isSingleTarget && inputs.inherit_prev_frame !== undefined && inputs.inherit_prev_frame !== "") {
    inheritPrevFrame = normalizeBool(inputs.inherit_prev_frame, false);
  }
  const explicitEmptyChars = isSingleTarget && Array.isArray(inputs.character_names) && inputs.character_names.length === 0;
  const rawPropNames = pickNames(frame.propNames, inputs.prop_names);
  const rawSceneName = pickStr(frame.sceneName, inputs.scene_name);
  const characterNames = explicitEmptyChars ? [] : pickNames(frame.characterNames, inputs.character_names);
  const frameExplicitEmptyChars = Array.isArray(frame.characterNames)
    && frame.characterNames.length === 0
    && (rawPropNames.length > 0 || Boolean(rawSceneName));
  return {
    shotType: pickStr(frame.shotType, inputs.shot_type),
    cameraAngle: pickStr(frame.cameraAngle, inputs.camera_angle),
    lighting: pickStr(frame.lighting, inputs.lighting),
    depthLayers: pickStr(frame.depthLayers, inputs.depth_layers),
    action: pickStr(frame.action, inputs.shot_action),
    characterNames,
    emptyExplicitChars: explicitEmptyChars || (characterNames.length === 0 && frameExplicitEmptyChars),
    sceneName: rawSceneName,
    propNames: rawPropNames,
    inheritPrevFrame,
    motion,
    durationWeight,
  };
}

function collectFrameReferences({ ctx, workingFrames, frame, frameIdx, extraRefs = [], inheritPrevFrame = false, series = "" }) {
  const contextText = [
    frame.text || "",
    frame.prompt || "",
    frame.action || "",
    frame.lighting || "",
    frame.depthLayers || "",
    ...(Array.isArray(frame.propNames) ? frame.propNames : []),
  ].filter(Boolean).join("\n");

  const prevFrame = inheritPrevFrame && frameIdx > 0 ? workingFrames[frameIdx - 1] : null;
  const prevFrameRef = prevFrame ? toRuntimeMediaRef(getSelectedFrameImage(prevFrame)) : null;
  const manualRefs = normalizeMediaList(extraRefs).map((r) => toRuntimeMediaRef(r)).filter(Boolean);
  const charRefs = filterAssetsForShot(ctx.character_assets, {
    explicitNames: frame.characterNames,
    matchByContext: false,
    emptyExplicitMeansNone: Boolean(frame.emptyExplicitChars),
    seriesName: series,
  }).map((r) => toRuntimeMediaRef(r)).filter(Boolean);
  const sceneRefs = filterAssetsForShot(ctx.scene_assets, {
    explicitNames: frame.sceneName ? [frame.sceneName] : [],
    matchByContext: false,
    seriesName: series,
  }).map((r) => toRuntimeMediaRef(r)).filter(Boolean);
  const propRefs = filterAssetsForShot(ctx.prop_assets, {
    explicitNames: frame.propNames,
    contextText,
    matchByContext: true,
    seriesName: series,
  }).map((r) => toRuntimeMediaRef(r)).filter(Boolean);

  const combined = [];
  const seen = new Set();
  const ordered = [
    ...(prevFrameRef ? [prevFrameRef] : []),
    ...manualRefs,
    ...charRefs,
    ...sceneRefs,
    ...propRefs,
  ];
  for (const ref of ordered) {
    const id = assetRefIdentity(ref);
    if (!id || seen.has(id)) continue;
    seen.add(id);
    combined.push(ref);
    if (combined.length >= 16) break;
  }
  if (combined.length) {
    return {
      refs: combined,
      hasCharacterRef: manualRefs.length > 0 || charRefs.length > 0,
      hasSceneRef: sceneRefs.length > 0,
      hasPropRef: propRefs.length > 0,
      hasPrevFrameRef: Boolean(prevFrameRef),
      prevFrameSummary: prevFrame ? String(prevFrame.action || prevFrame.text || prevFrame.prompt || "").slice(0, 80) : "",
      matchedPropCount: propRefs.length,
      matchedCharCount: charRefs.length,
    };
  }
  const firstCompleted = (workingFrames || [])
    .map((f) => toRuntimeMediaRef(getSelectedFrameImage(f)))
    .find(Boolean);
  if (firstCompleted) {
    return {
      refs: [firstCompleted],
      hasCharacterRef: false,
      hasSceneRef: false,
      hasPropRef: false,
      hasPrevFrameRef: false,
      prevFrameSummary: "",
      matchedPropCount: 0,
      matchedCharCount: 0,
    };
  }
  return {
    refs: [],
    hasCharacterRef: false,
    hasSceneRef: false,
    hasPropRef: false,
    hasPrevFrameRef: false,
    prevFrameSummary: "",
    matchedPropCount: 0,
    matchedCharCount: 0,
  };
}

export async function produceFrame({ framework, inputs = {}, log }) {
  const series = safeId(inputs.series, "系列名");
  const episodeNo = safeId(inputs.episode_no ?? "1", "篇号/集号");
  const targetFrameId = String(inputs.frame_id || "f01").trim();

  const { value: seriesDoc } = await loadDoc(framework, seriesStoreKey(series), () => createEmptySeries(series));
  const { value: storyDoc } = await loadDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
  );

  const ctx = resolveInheritedContext(seriesDoc, storyDoc, inputs);
  const effectiveStyle = resolveEffectiveStyle({
    stylePreset: ctx.style_preset,
    imageStyle: ctx.image_style,
    styleLock: ctx.style_lock,
  });
  const effectiveNegative = resolveEffectiveNegative({
    stylePreset: ctx.style_preset,
    styleNegative: ctx.style_negative,
  });

  const workingFrames = Array.isArray(storyDoc.frames) ? structuredClone(storyDoc.frames) : [];
  let targetIndices = [];
  if (targetFrameId.toLowerCase() === "all") {
    targetIndices = workingFrames
      .map((f, idx) => (!getSelectedFrameImage(f) ? idx : -1))
      .filter((idx) => idx >= 0);
    if (!targetIndices.length && workingFrames.length) {
      targetIndices = workingFrames.map((_, idx) => idx);
    }
  } else {
    const idx = workingFrames.findIndex((f) => f.frameId === targetFrameId);
    if (idx >= 0) {
      targetIndices = [idx];
    } else if (inputs.frame_prompt && String(inputs.frame_prompt).trim()) {
      workingFrames.push({
        frameId: targetFrameId,
        index: workingFrames.length + 1,
        text: String(inputs.frame_text || "").trim(),
        prompt: String(inputs.frame_prompt).trim(),
        shotType: "",
        cameraAngle: "",
        lighting: "",
        depthLayers: "",
        action: "",
        characterNames: [],
        sceneName: "",
        propNames: [],
        inheritPrevFrame: null,
        motion: "",
        durationWeight: null,
        selectedTakeId: null,
        takes: [],
      });
      targetIndices = [workingFrames.length - 1];
    } else {
      throw new Error(`未找到分镜「${targetFrameId}」，请先调用 create_story 或传 frame_prompt`);
    }
  }

  const isSingleTarget = targetIndices.length === 1;
  const generatedItems = [];
  for (const idx of targetIndices) {
    const frame = workingFrames[idx];
    const overridePrompt = isSingleTarget && inputs.frame_prompt && String(inputs.frame_prompt).trim()
      ? String(inputs.frame_prompt).trim()
      : frame.prompt;
    const meta = resolveFrameMeta(frame, inputs, isSingleTarget);
    const effectiveFrame = { ...frame, ...meta, prompt: overridePrompt };
    const effectiveInheritPrev = meta.inheritPrevFrame !== null && meta.inheritPrevFrame !== undefined
      ? Boolean(meta.inheritPrevFrame)
      : Boolean(ctx.inherit_prev_frame);
    const {
      refs,
      hasCharacterRef,
      hasSceneRef,
      hasPropRef,
      hasPrevFrameRef,
      prevFrameSummary,
      matchedPropCount,
      matchedCharCount,
    } = collectFrameReferences({
      ctx,
      workingFrames,
      frame: effectiveFrame,
      frameIdx: idx,
      extraRefs: inputs.reference_images,
      inheritPrevFrame: effectiveInheritPrev,
      series,
    });
    const finalPrompt = buildAnchoredShotPrompt(overridePrompt, effectiveStyle, {
      hasCharacterRef,
      hasAnchorRef: refs.length > 0,
      hasSceneRef,
      hasPropRef,
      hasPrevFrameRef,
      prevFrameSummary,
      storyboard: meta,
      stylePreset: ctx.style_preset,
      styleLock: ctx.style_lock,
      styleNegative: effectiveNegative,
      symbolicPropMode: ctx.symbolic_prop_mode,
      shotIndex: idx,
      totalShots: workingFrames.length,
    });

    const res = await runImageScene(framework, {
      inputValues: {
        provider: ctx.image_provider,
        prompt: finalPrompt,
        ratio: ctx.ratio,
        mp: ctx.image_mp,
        ...(refs.length ? { images: refs } : {}),
      },
      title: `${series} #${episodeNo} 分镜 ${frame.frameId}`,
      log,
    });

    const createdAt = new Date().toISOString();
    const finalImages = extractMedia(
      (res.outputs || []).filter((item) => item && item.stepId === "final_result" && item.key === "images"),
      "image_list",
    );
    const image = finalImages[0] || res.media[0];
    generatedItems.push({
      frameId: frame.frameId,
      text: frame.text || "",
      overridePrompt,
      meta,
      image,
      runId: res.runId,
      imageProvider: res.imageProvider,
      prompt: finalPrompt,
      refCount: refs.length,
      propRefCount: matchedPropCount,
      charRefCount: matchedCharCount,
      hasPrevFrameAnchor: hasPrevFrameRef,
      createdAt,
    });
    // Update local working copy only so subsequent frames in the same "all" batch can anchor to it.
    Object.assign(frame, meta);
    appendFrameTake(frame, {
      takeId: nextTakeId(frame.takes, "take"),
      image,
      runId: res.runId,
      imageProvider: res.imageProvider,
      prompt: finalPrompt,
      createdAt,
    });
  }

  let producedByFrameId = new Map();
  const { value: savedDoc } = await updateDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
    (doc) => {
      producedByFrameId = new Map();
      if (!Array.isArray(doc.frames)) doc.frames = [];
      for (const item of generatedItems) {
        let targetFrame = doc.frames.find((f) => f && f.frameId === item.frameId);
        if (!targetFrame) {
          targetFrame = {
            frameId: item.frameId,
            index: doc.frames.length + 1,
            text: item.text,
            prompt: item.overridePrompt,
            ...item.meta,
            selectedTakeId: null,
            takes: [],
          };
          doc.frames.push(targetFrame);
        } else {
          if (item.overridePrompt) targetFrame.prompt = item.overridePrompt;
          if (item.meta) Object.assign(targetFrame, item.meta);
        }
        const takeId = nextTakeId(targetFrame.takes, "take");
        appendFrameTake(targetFrame, {
          takeId,
          image: item.image,
          runId: item.runId,
          imageProvider: item.imageProvider,
          prompt: item.prompt,
          createdAt: item.createdAt,
        });
        producedByFrameId.set(item.frameId, takeId);
      }
      doc.updatedAt = new Date().toISOString();
    },
    log,
  );
  await syncStorySummary(framework, savedDoc, log);

  const produced = generatedItems.map((item) => ({
    frameId: item.frameId,
    takeId: producedByFrameId.get(item.frameId),
    image: item.image,
    runId: item.runId,
    imageProvider: item.imageProvider,
    refCount: item.refCount,
    propRefCount: item.propRefCount,
    hasPrevFrameAnchor: item.hasPrevFrameAnchor,
    ...(item.meta?.shotType ? { shotType: item.meta.shotType } : {}),
    ...(item.meta?.cameraAngle ? { cameraAngle: item.meta.cameraAngle } : {}),
  }));

  const last = produced[produced.length - 1];
  return {
    outputs: {
      action: "produce_frame",
      series,
      episodeNo,
      storyId: storyKey(series, episodeNo),
      frameId: produced.length === 1 ? last.frameId : targetFrameId,
      takeId: produced.length === 1 ? last.takeId : null,
      image: produced.length === 1 ? last.image : null,
      produced,
      images: produced.map((p) => p.image),
      receipt: {
        mode: "storyboard_frame",
        frameCount: produced.length,
        refCount: last?.refCount ?? 0,
        propRefCount: last?.propRefCount ?? 0,
        hasPrevFrameAnchor: Boolean(last?.hasPrevFrameAnchor),
        ...(last?.shotType ? { shotType: last.shotType } : {}),
        ...(last?.cameraAngle ? { cameraAngle: last.cameraAngle } : {}),
        requestedImageProvider: ctx.image_provider,
        imageProvider: last?.imageProvider || ctx.image_provider,
        symbolicPropMode: Boolean(ctx.symbolic_prop_mode),
        visualVerified: false,
      },
      message: `已完成 ${produced.length} 张分镜出图（${produced.map((p) => `${p.frameId}/${p.takeId}`).join(", ")}），请人工看图确认后再合片或交给外部剪辑。`,
    },
  };
}

export async function selectFrameTake({ framework, inputs = {}, log }) {
  const series = safeId(inputs.series, "系列名");
  const episodeNo = safeId(inputs.episode_no ?? "1", "篇号/集号");
  const frameId = safeId(inputs.frame_id, "分镜编号");
  const takeId = safeId(inputs.take_id, "版本 take_id");

  let selected = null;
  const { value: savedDoc } = await updateDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
    (doc) => {
      const frame = (doc.frames || []).find((f) => f.frameId === frameId);
      if (!frame) throw new Error(`未找到分镜「${frameId}」`);
      const hit = (frame.takes || []).find((t) => t.takeId === takeId);
      if (!hit) throw new Error(`分镜「${frameId}」下不存在版本「${takeId}」`);
      frame.selectedTakeId = takeId;
      frame.updatedAt = new Date().toISOString();
      selected = hit;
      doc.updatedAt = new Date().toISOString();
    },
    log,
  );
  await syncStorySummary(framework, savedDoc, log);

  return {
    outputs: {
      action: "select_frame_take",
      series,
      episodeNo,
      storyId: storyKey(series, episodeNo),
      frameId,
      takeId,
      image: selected.image,
      message: `已将分镜「${frameId}」切换为历史版本「${takeId}」。`,
    },
  };
}
