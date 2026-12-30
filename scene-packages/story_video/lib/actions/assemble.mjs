/**
 * 整篇故事分镜合片动作：assemble_story。
 * 优先复用故事账本里已缓存的旁白配音、已选中的逐镜分镜图与已缓存配乐，零重复生成成本合成 MP4。
 */
import { generateBgm, synthesizeVoice } from "./audio.mjs";
import { generateCover } from "./cover.mjs";
import { splitSubtitleCues } from "../script.mjs";
import { produceFrame } from "./frames.mjs";
import {
  createEmptySeries,
  createEmptyStory,
  getSelectedCoverImage,
  getSelectedFrameImage,
  loadDoc,
  normalizeBool,
  normalizeExportBackend,
  normalizeExportBackendFallback,
  normalizeVoxSpec,
  resolveInheritedContext,
  safeId,
  seriesStoreKey,
  storyKey,
  storyStoreKey,
  syncStorySummary,
  updateDoc,
} from "../state.mjs";

export async function assembleStory({ framework, inputs = {}, log, runId }) {
  const series = safeId(inputs.series, "系列名");
  const episodeNo = safeId(inputs.episode_no ?? "1", "篇号/集号");

  const { value: seriesDoc } = await loadDoc(framework, seriesStoreKey(series), () => createEmptySeries(series));
  let { value: storyDoc } = await loadDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
  );
  const ctx = resolveInheritedContext(seriesDoc, storyDoc, inputs);
  const autoSubtitles = normalizeBool(ctx.auto_subtitles, true);

  // 1. 旁白音轨：有缓存直接复用，未生成则自动补跑一次 TTS
  let reusedVoice = Boolean(storyDoc.narration?.audio && !storyDoc.narration?.stale);
  if (!reusedVoice) {
    await synthesizeVoice({ framework, inputs: { ...inputs, series, episode_no: episodeNo }, log });
    ({ value: storyDoc } = await loadDoc(
      framework,
      storyStoreKey(series, episodeNo),
      () => createEmptyStory(series, episodeNo),
    ));
  }

  // 2. 分镜图列表：优先取每镜已选中的 take；若有缺图则自动补齐缺失分镜图
  const missingFrames = (storyDoc.frames || []).filter((f) => !getSelectedFrameImage(f));
  if (missingFrames.length || !(storyDoc.frames || []).length) {
    await produceFrame({
      framework,
      inputs: { ...inputs, series, episode_no: episodeNo, frame_id: "all" },
      log,
    });
    ({ value: storyDoc } = await loadDoc(
      framework,
      storyStoreKey(series, episodeNo),
      () => createEmptyStory(series, episodeNo),
    ));
  }

  const activeFrames = (storyDoc.frames || []).filter((f) => Boolean(getSelectedFrameImage(f)));
  const images = activeFrames.map((f) => getSelectedFrameImage(f)).filter(Boolean);
  if (!images.length) {
    throw new Error("没有可用的分镜图，请先通过 create_story 与 produce_frame 生成分镜图");
  }
  const hasPerFrameMotion = activeFrames.some((f) => Boolean(String(f.motion || "").trim()));
  const imageMotions = hasPerFrameMotion
    ? activeFrames.map((f) => String(f.motion || "").trim())
    : null;
  const hasPerFrameWeight = activeFrames.some((f) => Number(f.durationWeight) > 0);
  const imageWeights = hasPerFrameWeight
    ? activeFrames.map((f) => (Number(f.durationWeight) > 0 ? Number(f.durationWeight) : 1))
    : null;

  // 3. 配乐：根据 bgm_mode 复用缓存或按需生成
  let bgmAudio = null;
  let bgmFallbackReason = null;
  if (ctx.bgm_mode !== "none") {
    if (storyDoc.bgm?.audio) {
      bgmAudio = storyDoc.bgm.audio;
    } else if (ctx.bgm_mode === "auto" || ctx.bgm_mode === "upload") {
      try {
        const bgmRes = await generateBgm({ framework, inputs: { ...inputs, series, episode_no: episodeNo }, log });
        bgmAudio = bgmRes.outputs.audio;
      } catch (err) {
        bgmFallbackReason = err instanceof Error ? err.message : String(err);
        log?.("warn", "合片阶段自动配乐失败，已降级为无 BGM 合成", { reason: bgmFallbackReason });
      }
    }
  }

  // 4. 封面：若已生成则随成片回执一并返回；若显式要求 with_cover 且尚未出封面则自动补出
  let coverUrl = getSelectedCoverImage(storyDoc);
  if (!coverUrl && normalizeBool(inputs.with_cover, false)) {
    const coverRes = await generateCover({
      framework,
      inputs: { ...inputs, series, episode_no: episodeNo },
      log,
    });
    coverUrl = coverRes.outputs.cover;
  }

  const storyLines = Array.isArray(storyDoc.storyLines) ? storyDoc.storyLines : [];
  const exportBackend = normalizeExportBackend(inputs.export_backend ?? ctx.export_backend, "ffmpeg");
  const exportBackendFallback = normalizeExportBackendFallback(
    inputs.export_backend_fallback ?? ctx.export_backend_fallback,
    "none",
  );
  const bgmSidechain = inputs.bgm_sidechain !== undefined && inputs.bgm_sidechain !== null && inputs.bgm_sidechain !== ""
    ? normalizeBool(inputs.bgm_sidechain, exportBackend === "vox")
    : Boolean(ctx.bgm_sidechain);
  const voxNarrationPacing = inputs.vox_narration_pacing !== undefined && inputs.vox_narration_pacing !== null && inputs.vox_narration_pacing !== ""
    ? normalizeBool(inputs.vox_narration_pacing, exportBackend === "vox")
    : Boolean(ctx.vox_narration_pacing);
  const incomingVoxSpec = normalizeVoxSpec(inputs.vox_spec);
  const voxSpec = incomingVoxSpec || (storyDoc.vox_spec && typeof storyDoc.vox_spec === "object" ? storyDoc.vox_spec : null);

  const composed = await framework.localExport.writePlan({
    kind: "story-video",
    images,
    narrationAudios: [storyDoc.narration.audio],
    ...(bgmAudio ? { bgmAudio, bgmVolume: ctx.bgm_volume } : {}),
    ...(imageMotions ? { imageMotions } : {}),
    ...(imageWeights ? { imageWeights } : {}),
    exportBackend,
    exportBackendFallback,
    bgmSidechain,
    voxNarrationPacing,
    ...(voxSpec ? { voxSpec } : {}),
    frameIds: activeFrames.map((f) => String(f.frameId || "").trim()).filter(Boolean),
    frameTexts: activeFrames.map((f) => String(f.text || "").trim()),
    framePrompts: activeFrames.map((f) => String(f.prompt || "").trim()),
    ...(ctx.prop_assets?.length ? { propAssets: ctx.prop_assets } : {}),
    ...(ctx.character_assets?.length ? { characterAssets: ctx.character_assets } : {}),
    ...(storyDoc.title ? { storyTitle: storyDoc.title } : {}),
    ...(ctx.style_preset ? { stylePreset: ctx.style_preset } : {}),
    cues: splitSubtitleCues(storyLines).map((text) => ({ text })),
    subtitleBurn: autoSubtitles,
    ratio: ctx.ratio,
    motion: ctx.motion,
    transition: ctx.transition,
    subtitle: {
      position: ctx.subtitle_position,
      size: ctx.subtitle_size,
      color: ctx.subtitle_color,
    },
    fps: exportBackend === "vox" ? 25 : 30,
  });

  const resolvedBackend = composed.exportBackend || exportBackend;
  const totalChars = storyLines.reduce((sum, line) => sum + line.replace(/\s+/g, "").length, 0);
  const charsPerSec = composed.duration > 0 ? Number((totalChars / composed.duration).toFixed(2)) : 0;
  const finalVideo = {
    url: composed.url,
    duration: composed.duration,
    width: composed.width,
    height: composed.height,
    imageCount: composed.imageCount,
    subtitleCount: composed.subtitleCount,
    autoSubtitles,
    hasBgm: Boolean(composed.hasBgm),
    exportBackend: resolvedBackend,
    ...(composed.exportFallbackReason ? { exportFallbackReason: composed.exportFallbackReason } : {}),
    ...(composed.templateVersion ? { templateVersion: composed.templateVersion } : {}),
    ...(composed.integratedLufs !== undefined ? { integratedLufs: composed.integratedLufs } : {}),
    ...(composed.truePeakDbfs !== undefined ? { truePeakDbfs: composed.truePeakDbfs } : {}),
    ...(composed.blackFrameCount !== undefined ? { blackFrameCount: composed.blackFrameCount } : {}),
    ...(composed.shotCount !== undefined ? { shotCount: composed.shotCount } : {}),
    ...(composed.timings ? { timings: composed.timings } : {}),
    speechRate: { totalChars, duration: composed.duration, charsPerSec },
    cues: Array.isArray(composed.cues) ? composed.cues : [],
    runId: runId || null,
    updatedAt: new Date().toISOString(),
  };

  const { value: savedDoc } = await updateDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
    (doc) => {
      if (incomingVoxSpec) doc.vox_spec = incomingVoxSpec;
      doc.finalVideo = finalVideo;
      doc.updatedAt = finalVideo.updatedAt;
    },
    log,
  );
  await syncStorySummary(framework, savedDoc, log);

  return {
    outputs: {
      action: "assemble_story",
      series,
      episodeNo,
      storyId: storyKey(series, episodeNo),
      video: composed.url,
      result: [composed.url],
      duration: composed.duration,
      width: composed.width,
      height: composed.height,
      imageCount: composed.imageCount,
      subtitleCount: composed.subtitleCount,
      autoSubtitles,
      hasBgm: Boolean(composed.hasBgm),
      exportBackend: resolvedBackend,
      ...(composed.exportFallbackReason ? { exportFallbackReason: composed.exportFallbackReason } : {}),
      ...(composed.templateVersion ? { templateVersion: composed.templateVersion } : {}),
      ...(composed.integratedLufs !== undefined ? { integratedLufs: composed.integratedLufs } : {}),
      ...(composed.truePeakDbfs !== undefined ? { truePeakDbfs: composed.truePeakDbfs } : {}),
      ...(composed.blackFrameCount !== undefined ? { blackFrameCount: composed.blackFrameCount } : {}),
      ...(composed.timings ? { timings: composed.timings } : {}),
      reusedVoice,
      ...(coverUrl ? { cover: coverUrl } : {}),
      speechRate: finalVideo.speechRate,
      ...(finalVideo.cues.length ? { cues: finalVideo.cues } : {}),
      ...(bgmFallbackReason ? { bgmFallbackReason } : {}),
      receipt: {
        mode: "assemble_story",
        exportBackend: resolvedBackend,
        ...(composed.exportFallbackReason ? { exportFallbackReason: composed.exportFallbackReason } : {}),
        ...(composed.templateVersion ? { templateVersion: composed.templateVersion } : {}),
        ...(composed.integratedLufs !== undefined ? { integratedLufs: composed.integratedLufs } : {}),
        ...(composed.truePeakDbfs !== undefined ? { truePeakDbfs: composed.truePeakDbfs } : {}),
        ...(composed.blackFrameCount !== undefined ? { blackFrameCount: composed.blackFrameCount } : {}),
        imageCount: images.length,
        reusedVoice,
        hasBgm: Boolean(composed.hasBgm),
        hasCover: Boolean(coverUrl),
        duration: composed.duration,
        visualVerified: false,
      },
      message: `已完成「${series} 第${episodeNo}篇」整片合成（${resolvedBackend}，${composed.duration}s，${images.length} 张分镜图${reusedVoice ? "，已复用缓存旁白" : ""}）。`,
    },
  };
}
