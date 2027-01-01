/**
 * 故事视频一键直出编排（兼容 v2.x 快速入口）：配音 + 多图片 + 居中大字幕 + 配套音乐 → MP4。
 * 同时支持 v3.0 风格预设（style_preset）、画风硬锁（style_lock）与符号化道具保底（symbolic_prop_mode）。
 */
import {
  buildAnchoredShotPrompt,
  buildCharacterReferencePrompt,
  buildCoverPrompt,
  buildDefaultBgmCaption,
  estimateBgmSeconds,
  parseImagePrompts,
  parseStoryboardFramesInput,
  resolveImageStyle,
  splitStoryIntoLines,
  splitSubtitleCues,
} from "./script.mjs";
import { normalizeMediaList, runBoundScene, runImageScene } from "./sdk.mjs";
import {
  assetRefIdentity,
  filterAssetsForShot,
  normalizeBool,
  normalizeExportBackend,
  normalizeExportBackendFallback,
  normalizeImageProvider,
  normalizeRatioOption,
  normalizeVoxSpec,
  resolveNarratorVoiceContext,
  toRuntimeMediaRef,
} from "./state.mjs";
import {
  resolveEffectiveNegative,
  resolveAudioCppCloneInstruct,
  resolveAudioCppVoiceInstruct,
} from "./style_presets.mjs";
import { evaluateStoryCraft } from "./narrative.mjs";

const VALID_POSITIONS = new Set(["center", "bottom", "top", "none"]);
const VALID_SIZES = new Set(["small", "medium", "large", "xlarge"]);
const VALID_COLORS = new Set(["white_outline", "yellow_outline", "white_box"]);
const VALID_BGM_MODES = new Set(["auto", "upload", "none"]);
const VALID_MOTIONS = new Set([
  "ken_burns",
  "cinematic",
  "static",
  "zoom_in",
  "zoom_out",
  "pan_left",
  "pan_right",
  "tilt_up",
  "tilt_down",
  "dramatic_push",
]);
const VALID_TRANSITIONS = new Set(["crossfade", "cut"]);
const VALID_IMAGE_MP = new Set(["1", "2", "4"]);

function clampBgmVolume(value) {
  const num = Number(value);
  if (!Number.isFinite(num)) return 0.18;
  return Math.max(0.05, Math.min(0.5, num));
}

export async function createStoryVideo({ framework, inputs = {}, log = framework.log }) {
  const storyLines = splitStoryIntoLines(inputs.story);
  const uploadedImages = normalizeMediaList(inputs.images).map((r) => toRuntimeMediaRef(r)).filter(Boolean);
  const uploadedReferenceImages = normalizeMediaList(inputs.reference_images).map((r) => toRuntimeMediaRef(r)).filter(Boolean);
  const uploadedPropAssets = normalizeMediaList(inputs.prop_assets).map((r) => toRuntimeMediaRef(r)).filter(Boolean);
  const uploadedVoice = normalizeMediaList(inputs.voice_audio).map((r) => toRuntimeMediaRef(r)).filter(Boolean);
  const voiceCtx = await resolveNarratorVoiceContext(framework, { inputs, log });
  const voiceRef = voiceCtx.voiceReference;
  const voiceRefText = voiceCtx.voiceReferenceText;
  const uploadedBgm = normalizeMediaList(inputs.bgm_audio).map((r) => toRuntimeMediaRef(r)).filter(Boolean);
  const characterPrompt = String(inputs.character_prompt ?? "").trim();
  const stylePreset = String(inputs.style_preset ?? "").trim();
  const styleLock = String(inputs.style_lock ?? "").trim();
  const styleNegative = resolveEffectiveNegative({
    stylePreset,
    styleNegative: inputs.style_negative,
  });
  const symbolicPropMode = normalizeBool(inputs.symbolic_prop_mode, false);
  const inheritPrevFrame = normalizeBool(inputs.inherit_prev_frame, false);
  const imageStyle = resolveImageStyle(inputs.image_style, stylePreset, styleLock);
  const structuredFrames = parseStoryboardFramesInput(inputs.storyboard_frames);

  const ratio = String(inputs.ratio || "9:16 (Portrait Widescreen)").trim();
  const subtitlePosition = VALID_POSITIONS.has(String(inputs.subtitle_position || "center"))
    ? String(inputs.subtitle_position || "center")
    : "center";
  const subtitleSize = VALID_SIZES.has(String(inputs.subtitle_size || "large"))
    ? String(inputs.subtitle_size || "large")
    : "large";
  const subtitleColor = VALID_COLORS.has(String(inputs.subtitle_color || "white_outline"))
    ? String(inputs.subtitle_color || "white_outline")
    : "white_outline";
  const autoSubtitles = normalizeBool(inputs.auto_subtitles, true);
  const bgmMode = VALID_BGM_MODES.has(String(inputs.bgm_mode || "none"))
    ? String(inputs.bgm_mode || "none")
    : "none";
  const motion = VALID_MOTIONS.has(String(inputs.motion || "cinematic"))
    ? String(inputs.motion || "cinematic")
    : "cinematic";
  const transition = VALID_TRANSITIONS.has(String(inputs.transition || "crossfade"))
    ? String(inputs.transition || "crossfade")
    : "crossfade";
  const bgmVolume = clampBgmVolume(inputs.bgm_volume);
  const exportBackend = normalizeExportBackend(inputs.export_backend, "ffmpeg");
  const exportBackendFallback = normalizeExportBackendFallback(inputs.export_backend_fallback, "none");
  const bgmSidechain = inputs.bgm_sidechain !== undefined && inputs.bgm_sidechain !== null && inputs.bgm_sidechain !== ""
    ? normalizeBool(inputs.bgm_sidechain, exportBackend === "vox")
    : exportBackend === "vox";
  const voxNarrationPacing = inputs.vox_narration_pacing !== undefined && inputs.vox_narration_pacing !== null && inputs.vox_narration_pacing !== ""
    ? normalizeBool(inputs.vox_narration_pacing, exportBackend === "vox")
    : exportBackend === "vox";
  const voxSpec = normalizeVoxSpec(inputs.vox_spec);
  const rawImageMp = String(inputs.image_mp ?? "1").trim();
  const imageMp = VALID_IMAGE_MP.has(rawImageMp) ? rawImageMp : "1";
  const imageProvider = normalizeImageProvider(inputs.image_provider, "gpt");
  const isClone = voiceRef.length > 0;
  const voiceInstruct = isClone
    ? resolveAudioCppCloneInstruct({
        stylePreset,
        voiceInstruct: voiceCtx.voiceInstruct,
        hasReferenceText: Boolean(voiceRefText),
      })
    : resolveAudioCppVoiceInstruct({
        voice: voiceCtx.voice,
        stylePreset,
        voiceInstruct: voiceCtx.voiceInstruct,
      });

  if (!uploadedVoice.length && !storyLines.length) {
    throw new Error("请填写「故事文案 / 旁白字幕」，或上传「现成配音音频」");
  }

  const plannedPrompts = uploadedImages.length
    ? []
    : (structuredFrames.length
      ? structuredFrames.map((f) => f.prompt || f.action || f.text || "")
      : parseImagePrompts(inputs.image_prompts, storyLines, imageStyle));
  let narrativeAudit = null;
  const warnings = [];
  if (storyLines.length) {
    narrativeAudit = evaluateStoryCraft({
      story: inputs.story,
      storyLines,
      storyTrack: inputs.story_track,
      frameCount: uploadedImages.length || plannedPrompts.length || Math.max(1, storyLines.length),
    });
    if (narrativeAudit.issues.length) {
      warnings.push(
        `口播与节奏体检提示（${narrativeAudit.issues.length} 条，不阻断出片）：${narrativeAudit.issues.map((it) => it.message).join("；")}`,
      );
    }
  }

  // 1. 准备配音（优先使用上传的配音音频；否则整段一次调用 TTS 生成以保持自然语速与语调连贯）
  const narrationAudios = [];
  const ttsRunIds = [];
  if (uploadedVoice.length) {
    narrationAudios.push(uploadedVoice[0]);
  } else {
    const fullNarrationText = storyLines.join("\n");
    const ttsInput = {
      text: fullNarrationText,
      mode: isClone ? "voice_clone" : "voice_design",
      ...(voiceInstruct ? { instruct: voiceInstruct } : {}),
      ...(isClone ? { reference_audio: [voiceRef[0]] } : {}),
      ...(isClone && voiceRefText ? { reference_text: voiceRefText } : {}),
    };
    const res = await runBoundScene(framework, {
      scene: "tts",
      inputValues: ttsInput,
      title: "故事旁白配音",
      expectType: "audio_list",
      log,
    });
    narrationAudios.push(res.media[0]);
    ttsRunIds.push(res.runId);
  }

  // 2. 准备多张配图（优先使用上传的图片；未上传时先锁定人物/画风参考图，再按统一画风自动生图）
  const images = [...uploadedImages];
  const imageRunIds = [];
  const imageProviders = [];
  let characterReferenceRunId = null;
  let characterReferenceImage = null;
  let imageMotions = null;
  let imageWeights = null;
  if (!images.length) {
    const prompts = structuredFrames.length
      ? structuredFrames.map((f, idx) => f.prompt || f.action || f.text || `第 ${idx + 1} 镜电影感分镜关键帧`)
      : parseImagePrompts(inputs.image_prompts, storyLines, imageStyle);
    if (!prompts.length) {
      throw new Error("请上传至少 1 张分镜图，或填写「分镜描述」/「故事文案」以自动分镜出图");
    }
    if (structuredFrames.length) {
      if (structuredFrames.some((f) => Boolean(f.motion))) {
        imageMotions = structuredFrames.map((f) => f.motion || "");
      }
      if (structuredFrames.some((f) => Number(f.durationWeight) > 0)) {
        imageWeights = structuredFrames.map((f) => (Number(f.durationWeight) > 0 ? Number(f.durationWeight) : 1));
      }
    }

    let referenceImages = [...uploadedReferenceImages];
    let hasCharacterRef = referenceImages.length > 0;
    if (!referenceImages.length && characterPrompt) {
      const refRes = await runImageScene(framework, {
        inputValues: {
          provider: imageProvider,
          prompt: buildCharacterReferencePrompt(characterPrompt, imageStyle, {
            stylePreset,
            styleLock,
            styleNegative,
          }),
          ratio,
          mp: imageMp,
        },
        title: "故事人物与画风参考图",
        log,
      });
      characterReferenceImage = refRes.media[0];
      characterReferenceRunId = refRes.runId;
      imageProviders.push(refRes.imageProvider);
      referenceImages = [characterReferenceImage];
      hasCharacterRef = true;
    }

    for (let i = 0; i < prompts.length; i += 1) {
      const sb = structuredFrames[i] || null;
      const usePrevFrame = sb?.inheritPrevFrame !== null && sb?.inheritPrevFrame !== undefined
        ? Boolean(sb.inheritPrevFrame)
        : inheritPrevFrame;
      const prevRef = usePrevFrame && i > 0 ? images[i - 1] : null;
      const propContext = [sb?.text || "", prompts[i], sb?.action || "", ...(sb?.propNames || [])].filter(Boolean).join("\n");
      const matchedProps = filterAssetsForShot(uploadedPropAssets, {
        explicitNames: sb?.propNames || [],
        contextText: propContext,
        matchByContext: true,
      });
      const baseRefs = referenceImages.length
        ? referenceImages
        : images.length
          ? [images[0]]
          : [];
      const activeRefs = [];
      const seenRef = new Set();
      for (const ref of [...(prevRef ? [prevRef] : []), ...baseRefs, ...matchedProps]) {
        const id = assetRefIdentity(ref);
        if (!id || seenRef.has(id)) continue;
        seenRef.add(id);
        activeRefs.push(ref);
        if (activeRefs.length >= 16) break;
      }
      const finalPrompt = activeRefs.length || stylePreset || symbolicPropMode || styleNegative || sb
        ? buildAnchoredShotPrompt(prompts[i], imageStyle, {
            hasCharacterRef,
            hasAnchorRef: activeRefs.length > 0,
            hasPropRef: matchedProps.length > 0,
            hasPrevFrameRef: Boolean(prevRef),
            prevFrameSummary: prevRef ? String(structuredFrames[i - 1]?.action || structuredFrames[i - 1]?.text || prompts[i - 1] || "").slice(0, 80) : "",
            storyboard: sb,
            stylePreset,
            styleLock,
            styleNegative,
            symbolicPropMode,
            shotIndex: i,
            totalShots: prompts.length,
          })
        : prompts[i];
      const res = await runImageScene(framework, {
        inputValues: {
          provider: imageProvider,
          prompt: finalPrompt,
          ratio,
          mp: imageMp,
          ...(activeRefs.length ? { images: activeRefs } : {}),
        },
        title: `故事分镜图 ${i + 1}/${prompts.length}`,
        log,
      });
      images.push(res.media[0]);
      imageRunIds.push(res.runId);
      imageProviders.push(res.imageProvider);
    }
  }

  // 3. 准备配套音乐（auto 自动生成 / upload 使用上传 / none 不加配乐）
  let bgmAudio = null;
  let bgmRunId = null;
  let bgmFallbackReason = null;
  if (bgmMode === "upload") {
    if (!uploadedBgm.length) {
      throw new Error("已选择使用自备配乐（upload），请上传「自备配乐」音频");
    }
    bgmAudio = uploadedBgm[0];
  } else if (bgmMode === "auto") {
    const caption = buildDefaultBgmCaption(inputs.bgm_prompt, storyLines, stylePreset);
    const durationSeconds = estimateBgmSeconds(storyLines);
    try {
      const res = await runBoundScene(framework, {
        scene: "music",
        inputValues: {
          caption,
          lyrics: "[Instrumental]",
          duration_seconds: durationSeconds,
          seed: 0,
        },
        title: "故事配套音乐",
        expectType: "audio_list",
        log,
      });
      bgmAudio = res.media[0];
      bgmRunId = res.runId;
    } catch (err) {
      bgmFallbackReason = err instanceof Error ? err.message : String(err);
      log?.("warn", "自动配套音乐暂不可用，已降级为无背景音乐继续合成", {
        reason: bgmFallbackReason,
      });
    }
  }

  // 3.5 可选封面生成（with_cover=true 时，基于主角参考图或首张静帧生成故事封面）
  let coverImage = null;
  let coverRunId = null;
  const withCover = normalizeBool(inputs.with_cover, false);
  if (withCover) {
    const coverRatio = normalizeRatioOption(inputs.cover_ratio || ratio, ratio);
    const coverRefs = [...uploadedReferenceImages, ...(characterReferenceImage ? [characterReferenceImage] : []), ...images.slice(0, 2)].filter(Boolean).slice(0, 16);
    const coverPromptText = buildCoverPrompt({
      coverPrompt: inputs.cover_prompt,
      coverTitle: inputs.cover_title || inputs.title || inputs.series || "",
      storyLines,
      characterPrompt,
      style: imageStyle,
      stylePreset,
      styleLock,
      styleNegative,
      symbolicPropMode,
      hasCharacterRef: uploadedReferenceImages.length > 0 || Boolean(characterReferenceImage),
      hasAnchorRef: coverRefs.length > 0,
    });
    const coverRes = await runImageScene(framework, {
      inputValues: {
        provider: imageProvider,
        prompt: coverPromptText,
        ratio: coverRatio,
        mp: imageMp,
        ...(coverRefs.length ? { images: coverRefs } : {}),
      },
      title: "故事视频封面",
      log,
    });
    coverImage = coverRes.media[0];
    coverRunId = coverRes.runId;
    imageProviders.push(coverRes.imageProvider);
  }

  // 4. 调用后端受控 ffmpeg / vox(Remotion) 合成完整 MP4
  const composed = await framework.localExport.writePlan({
    kind: "story-video",
    images,
    narrationAudios,
    ...(bgmAudio ? { bgmAudio, bgmVolume } : {}),
    ...(imageMotions ? { imageMotions } : {}),
    ...(imageWeights ? { imageWeights } : {}),
    ...(exportBackend !== "ffmpeg" ? { exportBackend } : {}),
    ...(exportBackendFallback !== "none" ? { exportBackendFallback } : {}),
    ...(bgmSidechain ? { bgmSidechain: true } : {}),
    ...(exportBackend === "vox" ? { voxNarrationPacing } : {}),
    ...(voxSpec ? { voxSpec } : {}),
    ...(exportBackend === "vox" && uploadedPropAssets.length ? { propAssets: uploadedPropAssets } : {}),
    ...(exportBackend === "vox" && uploadedReferenceImages.length ? { characterAssets: uploadedReferenceImages } : {}),
    ...(exportBackend === "vox" && inputs.title ? { storyTitle: String(inputs.title).trim() } : {}),
    ...(exportBackend === "vox" && stylePreset ? { stylePreset } : {}),
    cues: splitSubtitleCues(storyLines).map((text) => ({ text })),
    subtitleBurn: autoSubtitles,
    ratio,
    motion,
    transition,
    subtitle: {
      position: subtitlePosition,
      size: subtitleSize,
      color: subtitleColor,
    },
    fps: exportBackend === "vox" ? 25 : 30,
  });
  const resolvedBackend = composed.exportBackend || exportBackend;

  log?.("info", "故事视频合成完成", {
    url: composed.url,
    duration: composed.duration,
    imageCount: composed.imageCount,
    hasBgm: composed.hasBgm,
  });

  const totalChars = storyLines.reduce(
    (sum, line) => sum + line.replace(/\s+/g, "").length,
    0,
  );
  const charsPerSec =
    composed.duration > 0 ? Number((totalChars / composed.duration).toFixed(2)) : 0;

  return {
    outputs: {
      action: "create_story_video",
      video: composed.url,
      result: [composed.url],
      duration: composed.duration,
      width: composed.width,
      height: composed.height,
      imageCount: composed.imageCount,
      subtitleCount: composed.subtitleCount,
      hasBgm: Boolean(composed.hasBgm),
      ...(exportBackend !== "ffmpeg" || composed.exportBackend ? { exportBackend: resolvedBackend } : {}),
      ...(composed.exportFallbackReason ? { exportFallbackReason: composed.exportFallbackReason } : {}),
      ...(composed.templateVersion ? { templateVersion: composed.templateVersion } : {}),
      ...(composed.integratedLufs !== undefined ? { integratedLufs: composed.integratedLufs } : {}),
      ...(composed.truePeakDbfs !== undefined ? { truePeakDbfs: composed.truePeakDbfs } : {}),
      ...(composed.blackFrameCount !== undefined ? { blackFrameCount: composed.blackFrameCount } : {}),
      ...(composed.timings ? { timings: composed.timings } : {}),
      subtitle: {
        position: subtitlePosition,
        size: subtitleSize,
        color: subtitleColor,
      },
      autoSubtitles,
      ...(Array.isArray(composed.cues) && composed.cues.length
        ? { cues: composed.cues }
        : {}),
      speechRate: {
        totalChars,
        duration: composed.duration,
        charsPerSec,
      },
      imageStyle,
      ...(narrativeAudit ? { narrativeAudit } : {}),
      ...(warnings.length ? { warnings } : {}),
      ...(characterReferenceRunId ? { characterReferenceRunId } : {}),
      ...(characterReferenceImage ? { characterReferenceImage } : {}),
      ...(coverImage ? { cover: coverImage } : {}),
      ...(coverRunId ? { coverRunId } : {}),
      ...(ttsRunIds.length ? { ttsRunIds } : {}),
      ...(imageRunIds.length ? { imageRunIds } : {}),
      ...(voiceCtx.narratorId ? { narratorId: voiceCtx.narratorId, narratorName: voiceCtx.narrator?.name || voiceCtx.narratorId } : {}),
      ...(bgmRunId ? { bgmRunId } : {}),
      ...(bgmFallbackReason ? { bgmFallbackReason } : {}),
      receipt: {
        mode: "one_click_storyboard_video",
        ...(exportBackend !== "ffmpeg" || composed.exportBackend ? { exportBackend: resolvedBackend } : {}),
        ...(composed.exportFallbackReason ? { exportFallbackReason: composed.exportFallbackReason } : {}),
        ...(composed.templateVersion ? { templateVersion: composed.templateVersion } : {}),
        ...(composed.integratedLufs !== undefined ? { integratedLufs: composed.integratedLufs } : {}),
        ...(composed.truePeakDbfs !== undefined ? { truePeakDbfs: composed.truePeakDbfs } : {}),
        ...(composed.blackFrameCount !== undefined ? { blackFrameCount: composed.blackFrameCount } : {}),
        imageCount: composed.imageCount,
        requestedImageProvider: imageProvider,
        imageProvider: imageProviders[imageProviders.length - 1] || imageProvider,
        ...(imageProviders.length ? { imageProviders } : {}),
        hasBgm: Boolean(composed.hasBgm),
        hasCover: Boolean(coverImage),
        duration: composed.duration,
        symbolicPropMode,
        visualVerified: false,
      },
    },
  };
}
