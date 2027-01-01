/**
 * 故事分镜工坊 Agent-first 只读全景查询工具：inspect_story。
 * - 只传 series：返回系列全局设定、角色/场景/道具资产列表、以及该系列下所有分篇的进度摘要。
 * - 同时传 series + episode_no：返回该篇的完整制作状态（分镜 takes、封面 takes、旁白/配乐缓存与 stale 状态、成片记录、工程体检）与下一步推荐动作。
 */
import {
  SUMMARY_KEY,
  createEmptySeries,
  createEmptyStory,
  createEmptySummary,
  getSelectedCoverImage,
  getSelectedFrameImage,
  loadDoc,
  resolveInheritedContext,
  resolveNarratorVoiceContext,
  safeId,
  seriesStoreKey,
  storyKey,
  storyLabel,
  storyStoreKey,
} from "../state.mjs";

function compactAssetInfo(ref) {
  if (!ref) return null;
  if (typeof ref === "string") return { url: ref };
  return {
    ...(ref.assetId ? { assetId: ref.assetId } : {}),
    ...(ref.assetVersion != null ? { assetVersion: ref.assetVersion } : {}),
    ...(ref.assetName || ref.name ? { name: ref.assetName || ref.name } : {}),
    ...(ref.url ? { url: ref.url } : {}),
  };
}

function normalizeProviderFamily(raw) {
  const s = String(raw || "").trim().toLowerCase();
  if (!s) return "unknown";
  if (s === "gpt" || s.startsWith("gpt_")) return "gpt";
  if (s === "local") return "local";
  return s;
}

function buildProviderAudit(frames = [], expectedProvider = "gpt") {
  const counts = {};
  const knownFamilies = new Set();
  const entries = [];
  for (const frame of frames) {
    if (!frame || !frame.hasImage) continue;
    const selected = (frame.takes || []).find((t) => t.takeId === frame.selectedTakeId)
      || (frame.takes || [])[(frame.takes || []).length - 1]
      || null;
    const family = normalizeProviderFamily(selected?.imageProvider);
    counts[family] = (counts[family] || 0) + 1;
    if (family !== "unknown") knownFamilies.add(family);
    entries.push({ frameId: frame.frameId, family });
  }
  const expectedFamily = expectedProvider && expectedProvider !== "auto"
    ? normalizeProviderFamily(expectedProvider)
    : "";
  let targetFamily = expectedFamily;
  if (!targetFamily) {
    let bestCount = -1;
    for (const [fam, cnt] of Object.entries(counts)) {
      if (fam !== "unknown" && cnt > bestCount) {
        bestCount = cnt;
        targetFamily = fam;
      }
    }
  }
  const mixedFrameIds = targetFamily
    ? entries.filter((e) => e.family !== "unknown" && e.family !== targetFamily).map((e) => e.frameId)
    : [];
  const consistent = knownFamilies.size <= 1 && mixedFrameIds.length === 0;
  return {
    expectedProvider: expectedProvider || "gpt",
    families: Array.from(knownFamilies),
    counts,
    mixedFrameIds,
    consistent,
  };
}

function computeNextAction({ series, episodeNo, storyDoc, frames, coverImage, narrationReady, finalVideo }) {
  if (!storyDoc.story && !frames.length) {
    return {
      tool: "create_story",
      reason: "本篇尚未写入故事文案与分镜规划，请先调用 create_story 传入 story。",
      suggestedArgs: { series, episode_no: episodeNo },
    };
  }
  const missingFrames = frames.filter((f) => !f.hasImage);
  if (missingFrames.length > 0) {
    return {
      tool: "produce_frame",
      reason: `尚有 ${missingFrames.length}/${frames.length} 张分镜图未出图（首张缺失：${missingFrames[0].frameId}），可调用 produce_frame 逐镜出图或传 frame_id="all" 批量补齐。`,
      suggestedArgs: { series, episode_no: episodeNo, frame_id: missingFrames.length === 1 ? missingFrames[0].frameId : "all" },
    };
  }
  if (!narrationReady) {
    return {
      tool: "synthesize_voice",
      reason: storyDoc.narration?.stale
        ? "故事正文已更新，原缓存旁白已过期，建议先调用 synthesize_voice 重新配音。"
        : "尚未生成或绑定旁白音轨，建议先调用 synthesize_voice 缓存旁白。",
      suggestedArgs: { series, episode_no: episodeNo },
    };
  }
  if (!finalVideo?.url) {
    return {
      tool: "assemble_story",
      reason: `全部 ${frames.length} 张分镜图与旁白均已就绪${coverImage ? "（含封面）" : ""}，可立即调用 assemble_story 合成 MP4，或直接读取本清单交付外部剪辑/Remotion。`,
      suggestedArgs: { series, episode_no: episodeNo },
    };
  }
  return {
    tool: "assemble_story",
    reason: "成片已生成，可按需重抽单镜、切换 take、生成封面或重新合片。",
    suggestedArgs: { series, episode_no: episodeNo },
  };
}

export async function inspectStory({ framework, inputs = {} }) {
  const series = safeId(inputs.series, "系列名");
  const hasEpisodeNo = inputs.episode_no !== undefined && inputs.episode_no !== null && String(inputs.episode_no).trim() !== "";
  const episodeNo = hasEpisodeNo ? safeId(inputs.episode_no, "篇号/集号") : "";

  const { doc: seriesDocObj, value: seriesDoc } = await loadDoc(
    framework,
    seriesStoreKey(series),
    () => createEmptySeries(series),
  );
  const seriesExists = Boolean(seriesDocObj && !seriesDoc.deleted);

  if (!hasEpisodeNo) {
    const { value: summary } = await loadDoc(framework, SUMMARY_KEY, createEmptySummary);
    const stories = Object.values(summary.stories || {})
      .filter((item) => item && item.series === series)
      .sort((a, b) => String(a.episode_no || "").localeCompare(String(b.episode_no || ""), "zh-Hans-CN", { numeric: true }))
      .map((item) => ({
        episodeNo: String(item.episode_no ?? ""),
        storyId: item.storyId || storyKey(series, item.episode_no),
        title: item.title || storyLabel(series, item.episode_no),
        completedFrames: Number(item.completedFrames || 0),
        totalFrames: Array.isArray(item.frames) ? item.frames.length : 0,
        hasNarration: Boolean(item.hasNarration),
        hasBgm: Boolean(item.hasBgm),
        hasCover: Boolean(item.hasCover),
        hasFinalVideo: Boolean(item.hasFinalVideo),
        finalVideoUrl: item.finalVideoUrl || null,
        duration: item.duration ?? null,
        updatedAt: item.updatedAt || null,
      }));

    return {
      outputs: {
        action: "inspect_story",
        scope: "series",
        series,
        exists: seriesExists,
        settings: seriesExists
          ? {
              seriesBible: seriesDoc.series_bible || "",
              stylePreset: seriesDoc.style_preset || "",
              imageStyle: seriesDoc.image_style || "",
              styleLock: seriesDoc.style_lock || "",
              styleNegative: seriesDoc.style_negative || "",
              symbolicPropMode: Boolean(seriesDoc.symbolic_prop_mode),
              inheritPrevFrame: Boolean(seriesDoc.inherit_prev_frame),
              ratio: seriesDoc.ratio || "",
              imageMp: seriesDoc.image_mp || "1",
              imageProvider: seriesDoc.image_provider || "gpt",
              narratorId: seriesDoc.narrator_id || "",
              voice: seriesDoc.voice || "",
              voiceInstruct: seriesDoc.voice_instruct || "",
              bgmMode: seriesDoc.bgm_mode || "none",
              bgmSidechain: Boolean(seriesDoc.bgm_sidechain),
              exportBackend: seriesDoc.export_backend || "ffmpeg",
              exportBackendFallback: seriesDoc.export_backend_fallback || "none",
              voxNarrationPacing: seriesDoc.vox_narration_pacing ?? null,
              motion: seriesDoc.motion || "ken_burns",
              transition: seriesDoc.transition || "crossfade",
            }
          : null,
        assets: {
          characters: (seriesDoc.character_assets || []).map(compactAssetInfo).filter(Boolean),
          scenes: (seriesDoc.scene_assets || []).map(compactAssetInfo).filter(Boolean),
          props: (seriesDoc.prop_assets || []).map(compactAssetInfo).filter(Boolean),
          voiceReferences: (seriesDoc.voice_reference || []).map(compactAssetInfo).filter(Boolean),
        },
        storyCount: stories.length,
        stories,
        message: seriesExists
          ? `系列「${series}」当前共有 ${stories.length} 篇故事、${(seriesDoc.character_assets || []).length} 个主角参考资产、${(seriesDoc.scene_assets || []).length} 个场景参考资产与 ${(seriesDoc.prop_assets || []).length} 个道具参考资产。`
          : `系列「${series}」尚未创建。`,
      },
    };
  }

  const { doc: storyDocObj, value: storyDoc } = await loadDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
  );
  const storyExists = Boolean(storyDocObj && !storyDoc.deleted);
  const ctx = resolveInheritedContext(seriesDoc, storyDoc, {});
  const voiceCtx = await resolveNarratorVoiceContext(framework, { seriesDoc, storyDoc, inputs: {} });
  const frames = (Array.isArray(storyDoc.frames) ? storyDoc.frames : []).map((f) => {
    const selectedImage = getSelectedFrameImage(f);
    return {
      frameId: f.frameId,
      index: f.index,
      text: f.text || "",
      prompt: f.prompt || "",
      shotType: f.shotType || "",
      cameraAngle: f.cameraAngle || "",
      lighting: f.lighting || "",
      depthLayers: f.depthLayers || "",
      action: f.action || "",
      characterNames: Array.isArray(f.characterNames) ? f.characterNames : [],
      sceneName: f.sceneName || "",
      propNames: Array.isArray(f.propNames) ? f.propNames : [],
      inheritPrevFrame: f.inheritPrevFrame ?? null,
      motion: f.motion || "",
      durationWeight: f.durationWeight ?? null,
      selectedTakeId: f.selectedTakeId || null,
      takeCount: Array.isArray(f.takes) ? f.takes.length : 0,
      hasImage: Boolean(selectedImage),
      selectedImage,
      takes: (Array.isArray(f.takes) ? f.takes : []).map((t) => ({
        takeId: t.takeId,
        image: t.image || null,
        runId: t.runId || null,
        imageProvider: t.imageProvider || null,
        createdAt: t.createdAt || null,
      })),
    };
  });
  const completedFrames = frames.filter((f) => f.hasImage).length;
  const coverImage = getSelectedCoverImage(storyDoc);
  const narrationReady = Boolean(storyDoc.narration?.audio && !storyDoc.narration?.stale);
  const providerAudit = buildProviderAudit(frames, ctx.image_provider);
  const nextAction = computeNextAction({
    series,
    episodeNo,
    storyDoc,
    frames,
    coverImage,
    narrationReady,
    finalVideo: storyDoc.finalVideo,
  });

  return {
    outputs: {
      action: "inspect_story",
      scope: "story",
      series,
      episodeNo,
      storyId: storyKey(series, episodeNo),
      exists: storyExists,
      title: storyDoc.title || storyLabel(series, episodeNo),
      lineCount: Array.isArray(storyDoc.storyLines) ? storyDoc.storyLines.length : 0,
      effectiveSettings: {
        stylePreset: ctx.style_preset,
        imageStyle: ctx.image_style,
        styleLock: ctx.style_lock,
        styleNegative: ctx.style_negative,
        symbolicPropMode: Boolean(ctx.symbolic_prop_mode),
        inheritPrevFrame: Boolean(ctx.inherit_prev_frame),
        ratio: ctx.ratio,
        imageMp: ctx.image_mp,
        imageProvider: ctx.image_provider,
        narratorId: voiceCtx.narratorId || "",
        narratorName: voiceCtx.narrator?.name || "",
        voice: voiceCtx.voice,
        bgmMode: ctx.bgm_mode,
        bgmSidechain: Boolean(ctx.bgm_sidechain),
        exportBackend: ctx.export_backend,
        exportBackendFallback: ctx.export_backend_fallback,
        voxNarrationPacing: Boolean(ctx.vox_narration_pacing),
        autoSubtitles: Boolean(ctx.auto_subtitles),
        motion: ctx.motion,
        transition: ctx.transition,
      },
      hasVoxSpec: Boolean(storyDoc.vox_spec),
      voxSpecSummary: storyDoc.vox_spec && typeof storyDoc.vox_spec === "object"
        ? {
            title: storyDoc.vox_spec.title || "",
            shotCount: Array.isArray(storyDoc.vox_spec.shots) ? storyDoc.vox_spec.shots.length : 0,
            templateKinds: Array.isArray(storyDoc.vox_spec.shots)
              ? Array.from(new Set(storyDoc.vox_spec.shots.map((s) => s?.kind).filter(Boolean)))
              : [],
          }
        : null,
      assets: {
        characters: (ctx.character_assets || []).map(compactAssetInfo).filter(Boolean),
        scenes: (ctx.scene_assets || []).map(compactAssetInfo).filter(Boolean),
        props: (ctx.prop_assets || []).map(compactAssetInfo).filter(Boolean),
        voiceReferences: (voiceCtx.voiceReference.length ? voiceCtx.voiceReference : (ctx.voice_reference || [])).map(compactAssetInfo).filter(Boolean),
      },
      progress: {
        completedFrames,
        totalFrames: frames.length,
        hasNarration: Boolean(storyDoc.narration?.audio),
        narrationStale: Boolean(storyDoc.narration?.stale),
        hasBgm: Boolean(storyDoc.bgm?.audio),
        hasCover: Boolean(coverImage),
        hasFinalVideo: Boolean(storyDoc.finalVideo?.url),
      },
      frames,
      cover: storyDoc.cover
        ? {
            selectedTakeId: storyDoc.cover.selectedTakeId || null,
            selectedImage: coverImage,
            takeCount: Array.isArray(storyDoc.cover.takes) ? storyDoc.cover.takes.length : 0,
          }
        : null,
      narration: storyDoc.narration
        ? {
            audio: storyDoc.narration.audio || null,
            source: storyDoc.narration.source || "",
            mode: storyDoc.narration.mode || "",
            narratorId: storyDoc.narration.narratorId || null,
            narratorName: storyDoc.narration.narratorName || null,
            voice: storyDoc.narration.voice || "",
            stale: Boolean(storyDoc.narration.stale),
            updatedAt: storyDoc.narration.updatedAt || null,
          }
        : null,
      bgm: storyDoc.bgm
        ? {
            audio: storyDoc.bgm.audio || null,
            mode: storyDoc.bgm.mode || "",
            volume: storyDoc.bgm.volume ?? ctx.bgm_volume,
            updatedAt: storyDoc.bgm.updatedAt || null,
          }
        : null,
      finalVideo: storyDoc.finalVideo || null,
      providerAudit,
      narrativeAudit: storyDoc.narrativeAudit || null,
      nextAction,
      message: storyExists
        ? `「${storyLabel(series, episodeNo)}」：分镜 ${completedFrames}/${frames.length}，旁白${narrationReady ? "已就绪" : (storyDoc.narration?.stale ? "已过期" : "未生成")}，成片${storyDoc.finalVideo?.url ? "已合成" : "未合成"}；下一步建议 ${nextAction.tool}。`
        : `「${storyLabel(series, episodeNo)}」尚未创建。`,
    },
  };
}
