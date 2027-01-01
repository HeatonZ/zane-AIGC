/**
 * 故事视频封面制作与多版本选片动作：generate_cover / select_cover_take。
 * 继承系列/篇目画风锁、定妆资产与已选静帧作为视觉锚点，支持独立指定封面画幅（如 3:4 / 9:16 / 16:9）与多版抽卡切换。
 */
import { buildCoverPrompt } from "../script.mjs";
import { normalizeMediaList, runImageScene } from "../sdk.mjs";
import {
  appendCoverTake,
  assetRefIdentity,
  createEmptySeries,
  createEmptyStory,
  filterAssetsForShot,
  getSelectedFrameImage,
  loadDoc,
  nextTakeId,
  normalizeRatioOption,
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

function collectCoverReferences(ctx, storyDoc, extraRefs = [], coverContextText = "") {
  const manualRefs = normalizeMediaList(extraRefs).map((r) => toRuntimeMediaRef(r)).filter(Boolean);
  const charRefs = (ctx.character_assets || []).map((r) => toRuntimeMediaRef(r)).filter(Boolean);
  const sceneRefs = (ctx.scene_assets || []).map((r) => toRuntimeMediaRef(r)).filter(Boolean);
  const propRefs = filterAssetsForShot(ctx.prop_assets, {
    contextText: coverContextText,
    matchByContext: true,
    seriesName: storyDoc?.series || "",
  }).map((r) => toRuntimeMediaRef(r)).filter(Boolean);
  const frameRefs = (storyDoc.frames || [])
    .map((f) => toRuntimeMediaRef(getSelectedFrameImage(f)))
    .filter(Boolean)
    .slice(0, 2);

  const combined = [];
  const seen = new Set();
  for (const ref of [...manualRefs, ...charRefs, ...sceneRefs, ...propRefs, ...frameRefs]) {
    const id = assetRefIdentity(ref);
    if (!id || seen.has(id)) continue;
    seen.add(id);
    combined.push(ref);
    if (combined.length >= 16) break;
  }
  return {
    refs: combined,
    hasCharacterRef: manualRefs.length > 0 || charRefs.length > 0,
    hasPropRef: propRefs.length > 0,
  };
}

export async function generateCover({ framework, inputs = {}, log }) {
  const series = safeId(inputs.series, "系列名");
  const episodeNo = safeId(inputs.episode_no ?? "1", "篇号/集号");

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
  const coverRatio = normalizeRatioOption(inputs.cover_ratio || ctx.ratio, ctx.ratio);
  const coverContextText = [
    inputs.cover_prompt || "",
    inputs.cover_title || storyDoc.title || "",
    Array.isArray(storyDoc.storyLines) ? storyDoc.storyLines.slice(0, 3).join(" ") : "",
  ].filter(Boolean).join(" ");
  const { refs, hasCharacterRef } = collectCoverReferences(ctx, storyDoc, inputs.reference_images, coverContextText);

  const finalPrompt = buildCoverPrompt({
    coverPrompt: inputs.cover_prompt,
    coverTitle: inputs.cover_title || storyDoc.title || series,
    storyLines: storyDoc.storyLines,
    seriesBible: ctx.series_bible,
    characterPrompt: ctx.character_prompt,
    style: effectiveStyle,
    stylePreset: ctx.style_preset,
    styleLock: ctx.style_lock,
    styleNegative: effectiveNegative,
    symbolicPropMode: ctx.symbolic_prop_mode,
    hasCharacterRef,
    hasAnchorRef: refs.length > 0,
  });

  const res = await runImageScene(framework, {
    inputValues: {
      provider: ctx.image_provider,
      prompt: finalPrompt,
      ratio: coverRatio,
      mp: ctx.image_mp,
      ...(refs.length ? { images: refs } : {}),
    },
    title: `${series} #${episodeNo} 故事封面`,
    log,
  });

  const createdAt = new Date().toISOString();
  const coverImage = res.media[0];
  let assignedTakeId = "";
  const { value: savedDoc } = await updateDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
    (doc) => {
      assignedTakeId = nextTakeId(doc.cover?.takes || [], "cover");
      appendCoverTake(
        doc,
        {
          takeId: assignedTakeId,
          image: coverImage,
          runId: res.runId,
          imageProvider: res.imageProvider,
          prompt: finalPrompt,
          ratio: coverRatio,
          createdAt,
        },
        String(inputs.cover_prompt || "").trim(),
      );
      doc.updatedAt = createdAt;
    },
    log,
  );
  await syncStorySummary(framework, savedDoc, log);

  return {
    outputs: {
      action: "generate_cover",
      series,
      episodeNo,
      storyId: storyKey(series, episodeNo),
      takeId: assignedTakeId,
      cover: coverImage,
      image: coverImage,
      ratio: coverRatio,
      runId: res.runId,
      imageProvider: res.imageProvider,
      refCount: refs.length,
      coverTakeCount: Array.isArray(savedDoc.cover?.takes) ? savedDoc.cover.takes.length : 1,
      receipt: {
        mode: "story_cover",
        ratio: coverRatio,
        requestedImageProvider: ctx.image_provider,
        imageProvider: res.imageProvider,
        refCount: refs.length,
        symbolicPropMode: Boolean(ctx.symbolic_prop_mode),
        visualVerified: false,
      },
      message: `已完成「${series} 第${episodeNo}篇」封面出图（${assignedTakeId}，画幅 ${coverRatio.split(" ")[0]}），请人工看图确认。`,
    },
  };
}

export async function selectCoverTake({ framework, inputs = {}, log }) {
  const series = safeId(inputs.series, "系列名");
  const episodeNo = safeId(inputs.episode_no ?? "1", "篇号/集号");
  const takeId = safeId(inputs.take_id, "封面版本 take_id");

  let selected = null;
  const { value: savedDoc } = await updateDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
    (doc) => {
      const takes = Array.isArray(doc.cover?.takes) ? doc.cover.takes : [];
      const hit = takes.find((t) => t.takeId === takeId);
      if (!hit) throw new Error(`当前故事下不存在封面版本「${takeId}」`);
      doc.cover.selectedTakeId = takeId;
      doc.cover.updatedAt = new Date().toISOString();
      selected = hit;
      doc.updatedAt = doc.cover.updatedAt;
    },
    log,
  );
  await syncStorySummary(framework, savedDoc, log);

  return {
    outputs: {
      action: "select_cover_take",
      series,
      episodeNo,
      storyId: storyKey(series, episodeNo),
      takeId,
      cover: selected.image,
      image: selected.image,
      ratio: selected.ratio || null,
      message: `已将「${series} 第${episodeNo}篇」封面切换为历史版本「${takeId}」。`,
    },
  };
}
