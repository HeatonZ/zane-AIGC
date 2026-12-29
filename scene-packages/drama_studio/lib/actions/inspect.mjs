/**
 * 短剧工坊 Agent-first 只读全景仪表盘与卡死状态自愈工具：
 * - inspect_episode：单次调用返回剧集/分集/分段全景进度、资产覆盖度、疑似卡死段、可合片状态与下一步推荐动作。
 * - reset_stale_segments：安全清理卡死在 running 状态的孤儿 take，有历史完成版则回滚至最新完成版，否则重置为 draft。
 */
import { auditEpisodeContent } from "../format_standards.mjs";
import {
  auditEpisodeAssetCoverage,
  createEmptyEpisode,
  createEmptySeries,
  episodeKey,
  episodeLabel,
  episodeStoreKey,
  legacyTakes,
  loadDoc,
  resolveInheritedContext,
  resolveSegmentReviewBreakdown,
  resolveSegmentReviewStatus,
  resolveStoryReviewStatus,
  safeId,
  seriesStoreKey,
  snapshotTake,
  sortSegmentIds,
  syncSummary,
  updateDoc,
} from "../state.mjs";

const DEFAULT_STALE_MINUTES = 15;
const INSPECT_STALE_MINUTES = 30;

function compactRefInfo(ref, seriesName = "") {
  if (!ref) return null;
  if (typeof ref === "string") return { url: ref };
  const rawName = String(ref.assetName || ref.name || "").trim();
  const displayName = seriesName && rawName.startsWith(`${seriesName}-`)
    ? rawName.slice(seriesName.length + 1).trim()
    : rawName;
  return {
    ...(ref.entityId ? { entityId: ref.entityId } : {}),
    ...(ref.assetId ? { assetId: ref.assetId } : {}),
    ...(ref.assetVersion != null ? { assetVersion: ref.assetVersion } : {}),
    name: displayName || rawName || ref.assetId || "",
    ...(ref.previewUrl ? { previewUrl: ref.previewUrl } : (ref.url ? { url: ref.url } : {})),
    ...(ref.voiceRef ? { hasVoice: true, ...(ref.voiceNote ? { voiceNote: ref.voiceNote } : {}), voiceRef: ref.voiceRef } : { hasVoice: false }),
  };
}

function minutesSinceIso(iso, nowMs = Date.now()) {
  if (!iso) return null;
  const t = new Date(iso).getTime();
  if (!Number.isFinite(t)) return null;
  return Math.max(0, Math.round(((nowMs - t) / 60000) * 10) / 10);
}

function summarizeEpisodeFromSummary(epSum) {
  if (!epSum || typeof epSum !== "object" || epSum.deleted) return null;
  const st = epSum.stages || {};
  return {
    episodeNo: String(epSum.episode_no ?? ""),
    key: epSum.key || "",
    label: epSum.label || "",
    ratio: epSum.ratio || "",
    mp: epSum.mp || "",
    stages: {
      story: Boolean(st.story),
      assets: Boolean(st.assets),
      storyboard: Boolean(st.storyboard),
      segmentsCompleted: Number(st.segmentsCompleted || 0),
      segmentsTotal: Number(st.segmentsTotal || 0),
      merged: Boolean(st.merged),
    },
    mergedFile: epSum.mergedFile || null,
    updatedAt: epSum.updatedAt || null,
  };
}

function computeNextAction({
  series,
  episodeNo,
  hasStoryText,
  storyReview,
  assets,
  assetCoverage,
  segments,
  staleRunningSegments,
  mergedFile,
}) {
  if (staleRunningSegments.length > 0) {
    return {
      tool: "reset_stale_segments",
      reason: `检测到 ${staleRunningSegments.length} 个疑似卡死运行中的分段（${staleRunningSegments.map((s) => s.segment).join("、")}），建议先重置清理状态再继续出片。`,
      suggestedArgs: { series, episode_no: episodeNo, force: false },
    };
  }
  if (hasStoryText && storyReview?.status === "revise") {
    return {
      tool: "update_episode",
      reason: `剧情审查未通过（待修订）${storyReview.directorNotes ? `：${storyReview.directorNotes}` : ""}；请先修订剧本并重新调用 review_story 复审。`,
      suggestedArgs: { series, episode_no: episodeNo },
    };
  }
  if (hasStoryText && segments.length === 0 && storyReview?.status !== "passed") {
    return {
      tool: "review_story",
      reason: storyReview?.status === "stale"
        ? "剧本内容已变更，原剧情审查已过期；建议先调用 review_story 复审剧情后再进入定妆与分镜。"
        : "已有剧本/故事但尚未通过剧情审查，建议先调用 review_story 审查剧情与台词质量。",
      suggestedArgs: { series, episode_no: episodeNo },
    };
  }
  const hasChars = assets.characters.length > 0;
  const hasScenes = assets.scenes.length > 0;
  if (!hasChars && !hasScenes) {
    return {
      tool: "design_visual_assets",
      reason: "尚未生成角色与场景定妆资产，建议先定妆锁定全剧视觉与音色。",
      suggestedArgs: { series, episode_no: episodeNo },
    };
  }
  if (segments.length === 0) {
    return {
      tool: "generate_storyboard",
      reason: "本集尚未拆解分镜与分段队列，建议先生成分镜脚本与分镜图。",
      suggestedArgs: { series, episode_no: episodeNo },
    };
  }
  if (assetCoverage.missingVoiceCharacters.length > 0) {
    return {
      tool: "design_visual_assets",
      reason: `有 ${assetCoverage.missingVoiceCharacters.length} 个已定妆角色尚未绑定专属音色（${assetCoverage.missingVoiceCharacters.map((c) => c.speaker).join("、")}），建议补生成锁定音色防止串音。`,
      suggestedArgs: { series, episode_no: episodeNo, asset_scope: "仅角色音色" },
    };
  }
  const missingSb = segments.filter((s) => !s.hasStoryboard);
  if (missingSb.length > 0) {
    return {
      tool: "generate_storyboard",
      reason: `分段 ${missingSb[0].segment} 等共 ${missingSb.length} 段缺少分镜图锚定，建议先补绘分镜图。`,
      suggestedArgs: { series, episode_no: episodeNo, segment: missingSb[0].segment },
    };
  }
  const pendingRetakeSeg = segments.find((s) => s.hasPendingReview);
  if (pendingRetakeSeg) {
    return {
      tool: "produce_segment",
      reason: `分段 ${pendingRetakeSeg.segment} 已有待执行的审片返工讲戏指令，建议重拍该段。`,
      suggestedArgs: { series, episode_no: episodeNo, segment: pendingRetakeSeg.segment, dry_run: true },
    };
  }
  const pendingVideoReview = segments.find(
    (s) => s.status === "completed" && s.reviewStatus !== "passed" && s.reviewStatus !== "agent_passed",
  );
  if (pendingVideoReview) {
    return {
      tool: "review_segment",
      reason: `分段 ${pendingVideoReview.segment} 已出片但当前版本尚未审片通过，请调用 review_segment 查看 openingSheet（前 3 秒 4fps 密集帧）、contactSheet 与 ASR/信号 QC 验收。`,
      suggestedArgs: { series, episode_no: episodeNo, segment: pendingVideoReview.segment },
    };
  }
  const nextPending = segments.find((s) => s.status !== "completed" && s.status !== "running");
  if (nextPending) {
    const completedCount = segments.filter((s) => s.status === "completed").length;
    return {
      tool: "produce_segment",
      reason: completedCount > 0
        ? `已完成 ${completedCount}/${segments.length} 段且均已审片，建议先用 dry_run=true 预检下一段 ${nextPending.segment}，确认参考图与提示词后再正式出片（也可先调用 assemble_episode(allow_partial=true) 预览粗剪）。`
        : `分镜已就绪，建议先用 dry_run=true 预检 ${nextPending.segment}，确认参考图与提示词无误后再正式出片。`,
      suggestedArgs: { series, episode_no: episodeNo, segment: nextPending.segment, dry_run: true },
    };
  }
  if (segments.every((s) => s.status === "completed") && !mergedFile) {
    const pendingHuman = segments.filter((s) => s.reviewStatus === "agent_passed").map((s) => s.segment);
    return {
      tool: "assemble_episode",
      reason: pendingHuman.length > 0
        ? `全部 ${segments.length} 段已通过 Agent 核验（其中 ${pendingHuman.join("、")} 待可选人工实听），可直接用 review_gate='agent_auto' 合片，或人工实听签收后用 full 合片。`
        : `全部 ${segments.length} 段已出片并审片通过，可立即合成为整集 MP4。`,
      suggestedArgs: pendingHuman.length > 0
        ? { series, episode_no: episodeNo, review_gate: "agent_auto" }
        : { series, episode_no: episodeNo },
    };
  }
  const stillRunning = segments.filter((s) => s.status === "running");
  if (stillRunning.length > 0) {
    return {
      tool: "list_runs",
      reason: `当前有 ${stillRunning.length} 段正在运行（${stillRunning.map((s) => s.segment).join("、")}），可用 list_runs 或 wait_run 跟进。`,
      suggestedArgs: { status: "running" },
    };
  }
  return {
    tool: "assemble_episode",
    reason: "全部流程已完成，可按需重拍单段或重新合片。",
    suggestedArgs: { series, episode_no: episodeNo },
  };
}

export async function inspectEpisode({ framework, inputs }) {
  const series = safeId(inputs.series, "剧名");
  const hasEpisodeNo = inputs.episode_no !== undefined && inputs.episode_no !== null && String(inputs.episode_no).trim() !== "";
  const episodeNo = hasEpisodeNo ? safeId(inputs.episode_no, "集号") : "";
  const targetSeg = typeof inputs.segment === "string" && inputs.segment.trim() ? safeId(inputs.segment, "段号") : "";

  const { doc: seriesDocObj, value: seriesDoc } = await loadDoc(
    framework,
    seriesStoreKey(series),
    () => createEmptySeries(series),
  );
  if (!seriesDocObj?.value || seriesDoc?.deleted) {
    throw new Error(`未找到剧集档案：${series}（请先调用 create_series 或检查剧名）`);
  }

  if (!hasEpisodeNo) {
    const { value: summary } = await loadDoc(framework, "episode-state", () => ({ episodes: {} }));
    const episodes = Object.values(summary?.episodes || {})
      .filter((ep) => ep && ep.series === series && !ep.deleted)
      .map(summarizeEpisodeFromSummary)
      .filter(Boolean)
      .sort((a, b) => a.episodeNo.localeCompare(b.episodeNo, "en", { numeric: true }));

    const seriesAssets = {
      characters: (Array.isArray(seriesDoc.character_assets) ? seriesDoc.character_assets : []).map((r) => compactRefInfo(r, series)).filter(Boolean),
      scenes: (Array.isArray(seriesDoc.scene_assets) ? seriesDoc.scene_assets : []).map((r) => compactRefInfo(r, series)).filter(Boolean),
      props: (Array.isArray(seriesDoc.prop_assets) ? seriesDoc.prop_assets : []).map((r) => compactRefInfo(r, series)).filter(Boolean),
      voices: (Array.isArray(seriesDoc.voice_reference_audio) ? seriesDoc.voice_reference_audio : []).map((r) => compactRefInfo(r, series)).filter(Boolean),
    };
    const payload = {
      action: "inspect_episode",
      scope: "series",
      series,
      formatPreset: seriesDoc.format_preset || "3d_manju",
      genre: seriesDoc.genre || "",
      style: seriesDoc.style || "",
      directorStyle: seriesDoc.director_style || "",
      directorTreatment: seriesDoc.director_treatment || "",
      seriesBible: seriesDoc.series_bible || "",
      ratio: seriesDoc.ratio || "",
      mp: seriesDoc.mp || "",
      episodeSeconds: seriesDoc.episode_seconds ?? null,
      targetBeats: seriesDoc.target_beats ?? null,
      symbolicPropMode: seriesDoc.symbolic_prop_mode !== false,
      assets: seriesAssets,
      episodes,
      nextRecommendedAction: episodes.length
        ? {
            tool: "inspect_episode",
            reason: `该剧共有 ${episodes.length} 集，建议继续查看第 ${episodes[0].episodeNo} 集详情。`,
            suggestedArgs: { series, episode_no: episodes[0].episodeNo },
          }
        : {
            tool: "create_episode",
            reason: "该剧尚未创建分集，建议先创建第 1 集。",
            suggestedArgs: { series, episode_no: "1" },
          },
    };
    return { ...payload, outputs: payload };
  }

  const key = episodeKey(series, episodeNo);
  const label = episodeLabel(series, episodeNo);
  const { doc: epDocObj, value: epDoc } = await loadDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
  );
  if (!epDocObj?.value || epDoc?.deleted) {
    throw new Error(`未找到分集档案：${label}（请先调用 create_episode）`);
  }

  const inherited = resolveInheritedContext({}, epDoc, seriesDoc);
  const nowMs = Date.now();
  const segIds = sortSegmentIds(epDoc.segments || {});
  const segments = [];
  const staleRunningSegments = [];
  let storyboardCount = 0;
  let completedCount = 0;
  let runningCount = 0;
  let failedCount = 0;
  let draftCount = 0;

  for (const sid of segIds) {
    const seg = epDoc.segments[sid];
    if (!seg) continue;
    const status = String(seg.status || "draft").toLowerCase();
    const hasStoryboard = Boolean(seg.storyboard_image || seg.keyframe_image);
    if (hasStoryboard) storyboardCount += 1;
    if (status === "completed") completedCount += 1;
    else if (status === "running") runningCount += 1;
    else if (status === "failed") failedCount += 1;
    else draftCount += 1;

    const takes = legacyTakes(seg);
    const activeTake = takes.find((t) => t.takeId === seg.activeTakeId) || null;
    const lastAt = seg.at || activeTake?.at || null;
    const ageMin = minutesSinceIso(lastAt, nowMs);
    if (status === "running" && (ageMin == null || ageMin >= INSPECT_STALE_MINUTES)) {
      staleRunningSegments.push({
        segment: sid,
        takeId: seg.activeTakeId || null,
        packageRunId: seg.packageRunId || activeTake?.packageRunId || null,
        lastUpdatedAt: lastAt,
        ageMinutes: ageMin,
        hasCompletedFallback: takes.some((t) => t.status === "completed"),
      });
    }

    segments.push({
      segment: sid,
      status,
      targetSeconds: seg.target_seconds ?? null,
      panelCount: seg.panel_count ?? (Array.isArray(seg.panels) ? seg.panels.length : null),
      hasStoryboard,
      storyboardImage: seg.storyboard_image ? compactRefInfo(seg.storyboard_image, series) : null,
      hasLockedVoice: Array.isArray(seg.voice_lines) && seg.voice_lines.length > 0,
      voiceDurationSec: Number.isFinite(Number(seg.voice_duration_sec)) ? Number(seg.voice_duration_sec) : null,
      recommendedSeconds: Number.isFinite(Number(seg.recommended_seconds)) ? Number(seg.recommended_seconds) : null,
      takesCount: takes.length,
      activeTakeId: seg.activeTakeId || null,
      speakers: Array.isArray(seg.speakers) ? seg.speakers : [],
      dialogueLines: Array.isArray(seg.dialogue_lines) ? seg.dialogue_lines : [],
      assetManifest: seg.asset_manifest || null,
      qc: seg.qc
        ? {
            passed: Boolean(seg.qc.passed),
            warningCount: Number(seg.qc.warningCount || (Array.isArray(seg.qc.warnings) ? seg.qc.warnings.length : 0)),
            warnings: Array.isArray(seg.qc.warnings) ? seg.qc.warnings : [],
            durationSec: seg.qc.probe?.durationSec ?? seg.qc.durationSec ?? null,
            clippingRisk: Boolean(seg.qc.audio?.clippingRisk ?? seg.qc.clippingRisk),
          }
        : null,
      contactSheet: seg.contactSheet ? compactRefInfo(seg.contactSheet, series) : null,
      openingSheet: seg.openingSheet ? compactRefInfo(seg.openingSheet, series) : null,
      reviewStatus: resolveSegmentReviewStatus(seg),
      reviewBreakdown: resolveSegmentReviewBreakdown(seg),
      previewFrames: Array.isArray(seg.previewFrames)
        ? seg.previewFrames.slice(0, 4).map((f) => ({
            position: f.position || null,
            timestampSec: f.timestampSec ?? null,
            ...(f.previewUrl ? { previewUrl: f.previewUrl } : {}),
            ...(f.ref?.assetId ? { assetId: f.ref.assetId, assetVersion: f.ref.assetVersion ?? 1 } : {}),
          }))
        : [],
      hasPendingReview: Boolean(seg.director_review?.pendingRetake),
      ...(seg.error ? { error: String(seg.error).slice(0, 300) } : {}),
    });
  }

  const assets = {
    characterAssetsSource: inherited.character_assets_source,
    characterAssetsOverride: Boolean(epDoc.character_assets_override),
    characters: inherited.character_assets.map((r) => compactRefInfo(r, series)).filter(Boolean),
    scenes: inherited.scene_assets.map((r) => compactRefInfo(r, series)).filter(Boolean),
    props: inherited.prop_assets.map((r) => compactRefInfo(r, series)).filter(Boolean),
    voices: inherited.voice_reference_audio.map((r) => compactRefInfo(r, series)).filter(Boolean),
  };

  const assetCoverage = auditEpisodeAssetCoverage({
    segments: epDoc.segments || {},
    characterAssets: inherited.character_assets,
    seriesName: series,
  });

  const totalSegments = segIds.length;
  const mergedFile = epDoc.mergedFile || null;
  const completionPct = totalSegments > 0
    ? Math.min(100, Math.round((storyboardCount / totalSegments) * 20 + (completedCount / totalSegments) * 70 + (mergedFile ? 10 : 0)))
    : (assets.characters.length || assets.scenes.length ? 15 : 0);

  const storyReview = resolveStoryReviewStatus(epDoc);
  const reviewedCount = segments.filter((s) => s.reviewStatus === "passed").length;
  const agentReviewedCount = segments.filter((s) => s.reviewStatus === "passed" || s.reviewStatus === "agent_passed").length;
  const pendingHumanAudioSegments = segments.filter((s) => s.reviewStatus === "agent_passed").map((s) => s.segment);
  const stages = {
    story: Boolean(epDoc.story || epDoc.script || epDoc.idea),
    storyReviewed: storyReview.status === "passed",
    assets: assets.characters.length > 0 || assets.scenes.length > 0,
    storyboard: Boolean(epDoc.storyboard) || storyboardCount > 0,
    storyboardCount,
    segmentsTotal: totalSegments,
    segmentsCompleted: completedCount,
    segmentsReviewed: reviewedCount,
    segmentsAgentReviewed: agentReviewedCount,
    segmentsRunning: runningCount,
    segmentsFailed: failedCount,
    segmentsDraft: draftCount,
    merged: Boolean(mergedFile),
  };

  const scriptText = String(epDoc.script || epDoc.plan?.storyboard_story || epDoc.story?.downstream_story || epDoc.idea || "");
  const auditBoards = Array.isArray(epDoc.storyboard?.boards) && epDoc.storyboard.boards.length
    ? epDoc.storyboard.boards
    : segIds.map((segId, idx) => {
        const rec = epDoc.segments?.[segId] || {};
        return {
          segment: segId,
          sheet_index: idx + 1,
          duration_sec: rec.target_seconds,
          panel_count: rec.panel_count,
          speakers: Array.isArray(rec.speakers) ? rec.speakers : [],
          summary: rec.brief || "",
          beat_role: rec.director?.beat_role || "",
          cut_out: rec.director?.cut_out || "",
          dialogue_lines: Array.isArray(rec.dialogue_lines) ? rec.dialogue_lines : [],
          panels: Array.isArray(rec.panels) && rec.panels.length
            ? rec.panels
            : (Array.isArray(rec.dialogue_lines) ? rec.dialogue_lines.map((line) => ({ dialogue: line })) : []),
        };
      });
  const fullContentAudit = auditEpisodeContent({
    formatPreset: inherited.format_preset,
    formatOverrides: inherited.format_overrides,
    storyText: scriptText,
    planJson: epDoc.plan?.plan_json || null,
    boards: auditBoards,
    segments: epDoc.segments || {},
  });
  const contentAudit = {
    score: fullContentAudit.score,
    level: fullContentAudit.level,
    warnings: fullContentAudit.warnings,
    recommendations: fullContentAudit.recommendations,
    failedChecks: (fullContentAudit.checks || []).filter((c) => !c.passed),
  };
  const plannedDurationSec = Math.round(
    segments.reduce((sum, seg) => sum + (Number(seg.targetSeconds) > 0 ? Number(seg.targetSeconds) : 0), 0) * 10,
  ) / 10;
  const payload = {
    action: "inspect_episode",
    scope: "episode",
    series,
    episodeNo,
    episodeKey: key,
    episode: label,
    formatPreset: inherited.format_preset,
    genre: inherited.genre,
    style: inherited.style,
    directorStyle: inherited.director_style,
    directorTreatment: inherited.director_treatment,
    ratio: inherited.ratio,
    mp: inherited.mp,
    episodeSeconds: inherited.episode_seconds ?? epDoc.plan?.plan_json?.target_seconds ?? null,
    targetBeats: inherited.target_beats ?? epDoc.plan?.plan_json?.target_beats ?? null,
    plannedDurationSec,
    symbolicPropMode: inherited.symbolic_prop_mode,
    scriptSummary: {
      length: scriptText.length,
      preview: scriptText.slice(0, 400),
    },
    stages,
    completionPct,
    assets,
    assetCoverage,
    contentAudit,
    storyReview,
    segments,
    pendingHumanAudioSegments,
    staleRunningSegments,
    animatic: epDoc.animatic
      ? {
          file: epDoc.animatic.file || epDoc.animatic.url || null,
          url: epDoc.animatic.url || epDoc.animatic.file || null,
          durationSec: epDoc.animatic.durationSec ?? null,
          shotCount: epDoc.animatic.shotCount ?? null,
          subtitleCount: epDoc.animatic.subtitleCount ?? null,
          at: epDoc.animatic.at || null,
        }
      : null,
    mergedEpisode: {
      mergedFile,
      mergedAt: epDoc.mergedAt || null,
      mergedSegments: Array.isArray(epDoc.mergedSegments) ? epDoc.mergedSegments : [],
      canAssemblePartial: completedCount > 0,
      canAssembleFull: totalSegments > 0 && completedCount === totalSegments,
    },
    nextRecommendedAction: computeNextAction({
      series,
      episodeNo,
      hasStoryText: Boolean(scriptText.trim()),
      storyReview,
      assets,
      assetCoverage,
      segments,
      staleRunningSegments,
      mergedFile,
    }),
  };

  if (targetSeg) {
    const segRec = epDoc.segments?.[targetSeg];
    if (!segRec) {
      throw new Error(`未找到分段：${targetSeg}`);
    }
    payload.segmentDetail = {
      segment: targetSeg,
      status: segRec.status || "draft",
      brief: segRec.brief || "",
      visualBrief: segRec.visual_brief || "",
      panels: Array.isArray(segRec.panels) ? segRec.panels : [],
      director: segRec.director || null,
      directorReview: segRec.director_review || null,
      speakers: Array.isArray(segRec.speakers) ? segRec.speakers : [],
      dialogueLines: Array.isArray(segRec.dialogue_lines) ? segRec.dialogue_lines : [],
      dialogueEntries: Array.isArray(segRec.dialogue_entries) ? segRec.dialogue_entries : [],
      assetManifest: segRec.asset_manifest || null,
      takes: legacyTakes(segRec).map((t, i) => ({
        index: i + 1,
        takeId: t.takeId,
        status: t.status,
        at: t.at || null,
        packageRunId: t.packageRunId || null,
        sceneRunId: t.sceneRunId || null,
        error: t.error || null,
        qc: t.qc || null,
      })),
    };
  }

  return { ...payload, outputs: payload };
}

export async function resetStaleSegments({ framework, inputs, log }) {
  const series = safeId(inputs.series, "剧名");
  const episodeNo = safeId(inputs.episode_no, "集号");
  const targetSeg = typeof inputs.segment === "string" && inputs.segment.trim() ? safeId(inputs.segment, "段号") : "";
  const force = inputs.force === true;
  const rawMinAge = inputs.min_age_minutes;
  const minAgeMinutes = force
    ? 0
    : (rawMinAge !== undefined && rawMinAge !== null && rawMinAge !== "" && Number.isFinite(Number(rawMinAge)))
      ? Math.max(0, Number(rawMinAge))
      : (targetSeg ? 0 : DEFAULT_STALE_MINUTES);

  const label = episodeLabel(series, episodeNo);
  const storeKey = episodeStoreKey(series, episodeNo);
  const { doc: existingEpDoc } = await loadDoc(framework, storeKey, () => createEmptyEpisode(series, episodeNo));
  if (!existingEpDoc?.value || existingEpDoc.value.deleted) {
    throw new Error(`未找到分集档案：${label}`);
  }

  const nowMs = Date.now();
  const resetSegments = [];
  const skippedSegments = [];

  const { value: updatedEp } = await updateDoc(
    framework,
    storeKey,
    () => createEmptyEpisode(series, episodeNo),
    (ep) => {
      if (!ep.segments || typeof ep.segments !== "object") return;
      const candidates = targetSeg ? [targetSeg] : sortSegmentIds(ep.segments);
      for (const sid of candidates) {
        const rec = ep.segments[sid];
        if (!rec) {
          if (targetSeg) throw new Error(`分段不存在：${targetSeg}`);
          continue;
        }
        const takes = legacyTakes(rec);
        const runningTakes = takes.filter((t) => t.status === "running");
        const isSegRunning = rec.status === "running" || runningTakes.length > 0;
        if (!isSegRunning) continue;

        const newestRunningAt = runningTakes[runningTakes.length - 1]?.at || rec.at || null;
        const ageMinutes = minutesSinceIso(newestRunningAt, nowMs);
        if (!force && minAgeMinutes > 0 && ageMinutes != null && ageMinutes < minAgeMinutes) {
          skippedSegments.push({
            segment: sid,
            ageMinutes,
            reason: `距离最近更新仅 ${ageMinutes} 分钟（阈值 ${minAgeMinutes} 分钟），为防误重置正在执行中的任务已跳过；确认已卡死可传 force=true`,
          });
          continue;
        }

        for (const t of takes) {
          if (t.status === "running") {
            t.status = "failed";
            t.error = "运行已中断，已通过 reset_stale_segments 同步重置";
            t.at = new Date().toISOString();
          }
        }
        rec.takes = takes;
        const latestCompleted = [...takes].reverse().find((t) => t.status === "completed");
        if (latestCompleted) {
          snapshotTake(rec, latestCompleted);
          rec.error = null;
          resetSegments.push({
            segment: sid,
            previousStatus: "running",
            nextStatus: "completed",
            restoredToTakeId: latestCompleted.takeId,
          });
        } else {
          rec.status = "draft";
          rec.activeTakeId = null;
          rec.sceneRunId = null;
          rec.packageRunId = null;
          rec.files = [];
          rec.error = null;
          resetSegments.push({
            segment: sid,
            previousStatus: "running",
            nextStatus: "draft",
            restoredToTakeId: null,
          });
        }
      }
    },
    log,
  );

  if (resetSegments.length > 0) {
    await syncSummary(framework, updatedEp, log);
    log?.("info", "已重置卡死分段状态", { episode: label, count: resetSegments.length, segments: resetSegments.map((r) => r.segment) });
  }

  const payload = {
    action: "reset_stale_segments",
    episode: label,
    episodeKey: episodeKey(series, episodeNo),
    resetCount: resetSegments.length,
    resetSegments,
    ...(skippedSegments.length ? { skippedSegments } : {}),
  };
  return { ...payload, outputs: payload };
}
