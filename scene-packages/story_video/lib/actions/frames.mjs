/**
 * 静帧逐镜出图与多版本选片动作：produce_frame / select_frame_take。
 * 支持单镜独立抽卡、重抽与多版本 takes 切换，避免因单张图不满意整条重跑。
 */
import { buildAnchoredShotPrompt } from "../script.mjs";
import { normalizeMediaList, runBoundScene } from "../sdk.mjs";
import {
  appendFrameTake,
  createEmptySeries,
  createEmptyStory,
  getSelectedFrameImage,
  loadDoc,
  resolveInheritedContext,
  safeId,
  seriesStoreKey,
  storyKey,
  storyStoreKey,
  syncStorySummary,
  updateDoc,
} from "../state.mjs";
import { resolveEffectiveNegative, resolveEffectiveStyle } from "../style_presets.mjs";

function collectActiveReferences(ctx, storyDoc, extraRefs = []) {
  const charRefs = (ctx.character_assets || []).map((r) => r.url || r).filter(Boolean);
  const sceneRefs = (ctx.scene_assets || []).map((r) => r.url || r).filter(Boolean);
  const manualRefs = normalizeMediaList(extraRefs);
  const combined = [...manualRefs, ...charRefs, ...sceneRefs];
  if (combined.length) {
    return { refs: combined.slice(0, 16), hasCharacterRef: manualRefs.length > 0 || charRefs.length > 0 };
  }
  const firstCompleted = (storyDoc.frames || []).map((f) => getSelectedFrameImage(f)).find(Boolean);
  if (firstCompleted) {
    return { refs: [firstCompleted], hasCharacterRef: false };
  }
  return { refs: [], hasCharacterRef: false };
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

  const frames = Array.isArray(storyDoc.frames) ? storyDoc.frames : [];
  let targetIndices = [];
  if (targetFrameId.toLowerCase() === "all") {
    targetIndices = frames
      .map((f, idx) => (!getSelectedFrameImage(f) ? idx : -1))
      .filter((idx) => idx >= 0);
    if (!targetIndices.length && frames.length) {
      targetIndices = frames.map((_, idx) => idx);
    }
  } else {
    const idx = frames.findIndex((f) => f.frameId === targetFrameId);
    if (idx >= 0) {
      targetIndices = [idx];
    } else if (inputs.frame_prompt && String(inputs.frame_prompt).trim()) {
      frames.push({
        frameId: targetFrameId,
        index: frames.length + 1,
        text: String(inputs.frame_text || "").trim(),
        prompt: String(inputs.frame_prompt).trim(),
        selectedTakeId: null,
        takes: [],
      });
      targetIndices = [frames.length - 1];
    } else {
      throw new Error(`未找到静帧「${targetFrameId}」，请先调用 create_story 或传 frame_prompt`);
    }
  }

  const produced = [];
  for (const idx of targetIndices) {
    const frame = frames[idx];
    const overridePrompt = targetIndices.length === 1 && inputs.frame_prompt && String(inputs.frame_prompt).trim()
      ? String(inputs.frame_prompt).trim()
      : frame.prompt;
    const { refs, hasCharacterRef } = collectActiveReferences(ctx, { frames }, inputs.reference_images);
    const finalPrompt = buildAnchoredShotPrompt(overridePrompt, effectiveStyle, {
      hasCharacterRef,
      hasAnchorRef: refs.length > 0,
      stylePreset: ctx.style_preset,
      styleLock: ctx.style_lock,
      styleNegative: effectiveNegative,
      symbolicPropMode: ctx.symbolic_prop_mode,
      shotIndex: idx,
      totalShots: frames.length,
    });

    const res = await runBoundScene(framework, {
      scene: "image",
      inputValues: {
        provider: "auto",
        prompt: finalPrompt,
        ratio: ctx.ratio,
        mp: ctx.image_mp,
        ...(refs.length ? { images: refs } : {}),
      },
      title: `${series} #${episodeNo} 静帧 ${frame.frameId}`,
      expectType: "image_list",
      log,
    });

    const nextSeq = (Array.isArray(frame.takes) ? frame.takes.length : 0) + 1;
    const takeId = `take-${String(nextSeq).padStart(2, "0")}`;
    const take = {
      takeId,
      image: res.media[0],
      runId: res.runId,
      prompt: finalPrompt,
      createdAt: new Date().toISOString(),
    };
    frame.prompt = overridePrompt;
    appendFrameTake(frame, take);
    produced.push({
      frameId: frame.frameId,
      takeId,
      image: take.image,
      runId: res.runId,
      refCount: refs.length,
    });
  }

  const { value: savedDoc } = await updateDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
    (doc) => {
      doc.frames = frames;
      doc.updatedAt = new Date().toISOString();
    },
    log,
  );
  await syncStorySummary(framework, savedDoc, log);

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
        mode: "still_frame",
        frameCount: produced.length,
        refCount: last?.refCount ?? 0,
        symbolicPropMode: Boolean(ctx.symbolic_prop_mode),
        visualVerified: false,
      },
      message: `已完成 ${produced.length} 张静帧出图（${produced.map((p) => `${p.frameId}/${p.takeId}`).join(", ")}），请人工看图确认后再合片。`,
    },
  };
}

export async function selectFrameTake({ framework, inputs = {}, log }) {
  const series = safeId(inputs.series, "系列名");
  const episodeNo = safeId(inputs.episode_no ?? "1", "篇号/集号");
  const frameId = safeId(inputs.frame_id, "静帧编号");
  const takeId = safeId(inputs.take_id, "版本 take_id");

  let selected = null;
  const { value: savedDoc } = await updateDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
    (doc) => {
      const frame = (doc.frames || []).find((f) => f.frameId === frameId);
      if (!frame) throw new Error(`未找到静帧「${frameId}」`);
      const hit = (frame.takes || []).find((t) => t.takeId === takeId);
      if (!hit) throw new Error(`静帧「${frameId}」下不存在版本「${takeId}」`);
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
      message: `已将静帧「${frameId}」切换为历史版本「${takeId}」。`,
    },
  };
}
