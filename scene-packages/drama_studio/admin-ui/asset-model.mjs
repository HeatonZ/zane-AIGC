/**
 * 纯逻辑资产视图模型（零 DOM 依赖，可供 admin-ui 与单元测试共同导入）。
 * 以 drama_studio 的分片账本（series_<hash> + ep_<hash>）为唯一真相源，
 * 结合实时 package_runs 核对僵尸 running 状态，输出五大资产分区：
 * 角色与音色 / 场景 / 道具 / 分镜 / 视频与合片。
 */

export function hashStoreToken(input) {
  const bytes = new TextEncoder().encode(String(input ?? ""));
  let h1 = 0x811c9dc5;
  let h2 = 0x9e3779b9;
  for (let i = 0; i < bytes.length; i += 1) {
    const b = bytes[i];
    h1 = Math.imul(h1 ^ b, 0x01000193) >>> 0;
    h2 = Math.imul(h2 ^ (b + i), 0x85ebca6b) >>> 0;
  }
  return h1.toString(16).padStart(8, "0") + h2.toString(16).padStart(8, "0");
}

export function seriesStoreKey(series) {
  return "series_" + hashStoreToken(series);
}

export function episodeStoreKey(series, episodeNo) {
  return "ep_" + hashStoreToken(String(series ?? "") + "\0" + String(episodeNo ?? ""));
}

export function toAdminMediaUrl(url) {
  if (typeof url !== "string" || !url.trim()) return "";
  const trimmed = url.trim();
  if (trimmed.startsWith("/api/v1/self/runs/")) {
    return trimmed.replace("/api/v1/self/runs/", "/api/v1/runs/");
  }
  return trimmed;
}

export function resolveAssetMediaUrl(ref) {
  if (!ref) return "";
  if (typeof ref === "string") return toAdminMediaUrl(ref);
  if (typeof ref !== "object") return "";
  const direct =
    ref.previewUrl ||
    ref.url ||
    ref.imageUrl ||
    ref.image ||
    ref.ref?.previewUrl ||
    ref.ref?.url ||
    "";
  if (typeof direct === "string" && direct.trim()) {
    return toAdminMediaUrl(direct);
  }
  const assetId = ref.assetId || ref.ref?.assetId;
  if (typeof assetId === "string" && assetId.trim()) {
    const version = ref.assetVersion ?? ref.ref?.assetVersion ?? 1;
    return `/api/v1/assets/${encodeURIComponent(assetId.trim())}/versions/${encodeURIComponent(String(version))}/media`;
  }
  return "";
}

export function naturalSegmentCompare(a, b) {
  return String(a || "").localeCompare(String(b || ""), "zh-CN", { numeric: true, sensitivity: "base" });
}

function assetIdentity(ref) {
  if (!ref) return "";
  if (typeof ref === "string") return toAdminMediaUrl(ref);
  if (typeof ref !== "object") return "";
  if (ref.assetId) return `asset:${ref.assetId}:${ref.assetVersion ?? ""}`;
  if (ref.url) return `url:${toAdminMediaUrl(ref.url)}`;
  if (ref.previewUrl) return `url:${toAdminMediaUrl(ref.previewUrl)}`;
  return `name:${ref.assetName || ref.name || ""}`;
}

function cleanDisplayName(rawName, series) {
  const name = String(rawName || "").trim();
  if (!name) return "未命名资产";
  const prefix = series ? `${series}-` : "";
  if (prefix && name.startsWith(prefix) && name.length > prefix.length) {
    return name.slice(prefix.length).trim();
  }
  return name;
}

function findHistoryEntries(doc, field, ref, series) {
  const bucket = doc?.asset_history?.[field];
  if (!bucket || typeof bucket !== "object") return [];
  const rawName = typeof ref === "object" ? (ref.assetName || ref.name || "") : "";
  const cleaned = cleanDisplayName(rawName, series);
  const candidates = [rawName, cleaned, cleaned.toLowerCase(), rawName.toLowerCase()].filter(Boolean);
  for (const key of candidates) {
    if (Array.isArray(bucket[key])) return bucket[key];
  }
  const id = typeof ref === "object" ? ref.assetId : "";
  if (id) {
    for (const entries of Object.values(bucket)) {
      if (Array.isArray(entries) && entries.some((e) => e?.ref?.assetId === id || e?.assetId === id)) {
        return entries;
      }
    }
  }
  return [];
}

export function buildAssetGroup({ seriesDoc, episodeDoc, field, series }) {
  const seriesList = Array.isArray(seriesDoc?.[field]) ? seriesDoc[field].filter(Boolean) : [];
  const episodeList = Array.isArray(episodeDoc?.[field]) ? episodeDoc[field].filter(Boolean) : [];
  const byId = new Map();

  const ingest = (ref, scope) => {
    const id = assetIdentity(ref);
    if (!id) return;
    const obj = typeof ref === "object" ? ref : { url: String(ref) };
    const rawName = obj.assetName || obj.name || "";
    const displayName = cleanDisplayName(rawName, series);
    const mediaUrl = resolveAssetMediaUrl(obj);
    const voiceRef = obj.voiceRef || null;
    const voiceUrl = resolveAssetMediaUrl(voiceRef);
    const voiceName = voiceRef && typeof voiceRef === "object" ? cleanDisplayName(voiceRef.assetName || voiceRef.name || "已绑定音色", series) : "";
    const seriesHist = findHistoryEntries(seriesDoc, field, obj, series);
    const epHist = findHistoryEntries(episodeDoc, field, obj, series);
    const history = epHist.length ? epHist : seriesHist;

    if (byId.has(id)) {
      const existing = byId.get(id);
      if (existing.scope !== scope) {
        existing.scope = "both";
      }
      if (!existing.voiceUrl && voiceUrl) {
        existing.voiceRef = voiceRef;
        existing.voiceUrl = voiceUrl;
        existing.voiceName = voiceName;
      }
      if (!existing.voiceNote && obj.voiceNote) {
        existing.voiceNote = obj.voiceNote;
      }
      return;
    }

    byId.set(id, {
      id,
      assetId: obj.assetId || null,
      assetVersion: obj.assetVersion ?? null,
      rawName: rawName || displayName,
      displayName,
      mediaUrl,
      scope, // "series" | "episode" | "both"
      voiceRef,
      voiceUrl,
      voiceName,
      voiceNote: obj.voiceNote || "",
      versionCount: Math.max(history.length, obj.assetVersion ? 1 : 0),
      history,
      ref: obj,
    });
  };

  for (const item of seriesList) ingest(item, "series");
  for (const item of episodeList) ingest(item, "episode");

  return Array.from(byId.values());
}

function summarizeQc(qc) {
  if (!qc || typeof qc !== "object") return null;
  const probe = qc.probe && typeof qc.probe === "object" ? qc.probe : {};
  const width = Number(probe.width || 0);
  const height = Number(probe.height || 0);
  const fps = Number(probe.fps || 0);
  const durationSec = Number(probe.durationSec || 0);
  const hasAudio = Boolean(probe.hasAudio);
  const warnings = Array.isArray(qc.warnings) ? qc.warnings : [];
  return {
    passed: qc.passed !== false && warnings.length === 0,
    resolution: width && height ? `${width}×${height}` : "",
    fps: fps ? `${Math.round(fps)}fps` : "",
    durationSec: durationSec ? `${Number(durationSec.toFixed(1))}s` : "",
    hasAudio,
    warningCount: warnings.length,
    warnings,
  };
}

export function extractFirstVideoUrl(files) {
  if (!Array.isArray(files)) return "";
  const urls = [];
  for (const f of files) {
    const url = typeof f === "string" ? toAdminMediaUrl(f) : resolveAssetMediaUrl(f);
    if (url) urls.push(url);
  }
  const upscaled = urls.find((u) => /-upscaled\.(?:mp4|mov|webm|mkv)(?:[?#]|$)/i.test(u));
  return upscaled || urls[0] || "";
}

function extractRunErrorMessage(run) {
  if (!run || typeof run !== "object") return "";
  const err = run.snapshot?.error || run.error;
  if (!err) return "";
  if (typeof err === "string") return err;
  return String(err.message || err.code || "");
}

export function buildEpisodeAssetWorkspace({
  seriesDoc = null,
  episodeDoc = null,
  runs = [],
  series = "",
  episodeNo = "",
} = {}) {
  const runById = new Map();
  for (const r of Array.isArray(runs) ? runs : []) {
    if (r?.packageRunId) runById.set(r.packageRunId, r);
  }

  const characters = buildAssetGroup({ seriesDoc, episodeDoc, field: "character_assets", series });
  const scenes = buildAssetGroup({ seriesDoc, episodeDoc, field: "scene_assets", series });
  const props = buildAssetGroup({ seriesDoc, episodeDoc, field: "prop_assets", series });
  const voiceBank = buildAssetGroup({ seriesDoc, episodeDoc, field: "voice_reference_audio", series });

  const rawSegments = episodeDoc?.segments && typeof episodeDoc.segments === "object" ? episodeDoc.segments : {};
  const segmentKeys = Object.keys(rawSegments).sort(naturalSegmentCompare);

  const storyboards = [];
  const videos = [];
  let storyboardCount = 0;
  let completedCount = 0;
  let runningCount = 0;
  let staleRunningCount = 0;
  let draftCount = 0;
  let failedCount = 0;
  const missingSegments = [];

  for (const segKey of segmentKeys) {
    const seg = rawSegments[segKey] || {};
    const rawStatus = String(seg.status || "draft").toLowerCase();
    const activeTakeId = seg.activeTakeId || null;
    const rawTakes = Array.isArray(seg.takes) ? seg.takes : [];

    const normalizedTakes = rawTakes
      .map((t, idx) => {
        const linkedRun = t?.packageRunId ? runById.get(t.packageRunId) : null;
        let tStatus = String(t?.status || "draft").toLowerCase();
        let staleReason = "";
        if (tStatus === "running" && linkedRun && (linkedRun.status === "failed" || linkedRun.status === "cancelled")) {
          tStatus = "stale_running";
          staleReason = extractRunErrorMessage(linkedRun) || "底层任务已取消或失败";
        }
        return {
          index: idx + 1,
          takeId: t?.takeId || `take-${idx + 1}`,
          status: tStatus,
          rawStatus: String(t?.status || "draft").toLowerCase(),
          isActive: Boolean(activeTakeId && t?.takeId === activeTakeId),
          videoUrl: extractFirstVideoUrl(t?.files),
          contactSheetUrl: resolveAssetMediaUrl(t?.contactSheet),
          openingSheetUrl: resolveAssetMediaUrl(t?.openingSheet),
          lastFrameUrl: resolveAssetMediaUrl(t?.lastFrame),
          at: t?.at || null,
          error: t?.error || staleReason || "",
          packageRunId: t?.packageRunId || null,
          sceneRunId: t?.sceneRunId || null,
          productionRoute: t?.productionRoute || "",
          panelSplitMode: t?.panelSplitMode || "",
          qc: summarizeQc(t?.qc),
        };
      })
      .reverse(); // newest first

    const activeTake =
      normalizedTakes.find((t) => t.isActive) ||
      normalizedTakes.find((t) => t.status === "completed") ||
      normalizedTakes[0] ||
      null;

    const linkedSegRun = seg.packageRunId ? runById.get(seg.packageRunId) : null;
    let effectiveStatus = rawStatus;
    let staleReason = "";
    if (rawStatus === "running") {
      if (linkedSegRun && (linkedSegRun.status === "failed" || linkedSegRun.status === "cancelled")) {
        effectiveStatus = "stale_running";
        staleReason = extractRunErrorMessage(linkedSegRun) || "对应运行已取消，分集状态尚未同步";
      } else if (activeTake && activeTake.status === "stale_running") {
        effectiveStatus = "stale_running";
        staleReason = activeTake.error || "对应运行已取消，分集状态尚未同步";
      }
    }

    const latestCompletedTake = normalizedTakes.find((t) => t.status === "completed" && t.videoUrl) || null;
    const activeVideoUrl =
      (activeTake && activeTake.videoUrl) ||
      extractFirstVideoUrl(seg.files) ||
      (effectiveStatus === "stale_running" && latestCompletedTake ? latestCompletedTake.videoUrl : "");

    const storyboardUrl = resolveAssetMediaUrl(seg.storyboard_image || seg.storyboardImage || seg.storyboard_ref);
    const keyframeUrl = resolveAssetMediaUrl(seg.keyframe_image || seg.keyframeImage || seg.keyframe);
    const hasStoryboard = Boolean(storyboardUrl || keyframeUrl);
    if (hasStoryboard) storyboardCount += 1;

    if (effectiveStatus === "completed") completedCount += 1;
    else if (effectiveStatus === "running") runningCount += 1;
    else if (effectiveStatus === "stale_running") staleRunningCount += 1;
    else if (effectiveStatus === "failed") failedCount += 1;
    else draftCount += 1;

    if (effectiveStatus !== "completed") {
      missingSegments.push(segKey);
    }

    const dialogueLines = Array.isArray(seg.dialogue_lines) ? seg.dialogue_lines.filter(Boolean) : [];
    const speakers = Array.isArray(seg.speakers) ? seg.speakers.filter(Boolean) : [];

    storyboards.push({
      segment: segKey,
      hasStoryboard,
      storyboardUrl,
      keyframeUrl,
      panelCount: seg.panel_count ?? (Array.isArray(seg.panels) ? seg.panels.length : null),
      panels: Array.isArray(seg.panels) ? seg.panels : [],
      targetSeconds: seg.target_seconds ?? null,
      storyboardMode: seg.storyboard_mode || "",
      brief: String(seg.brief || ""),
      speakers,
      dialogueLines,
      directorReview: seg.director_review && typeof seg.director_review === "object" ? seg.director_review : null,
      assetManifest: seg.asset_manifest && typeof seg.asset_manifest === "object" ? seg.asset_manifest : null,
      effectiveStatus,
    });

    videos.push({
      segment: segKey,
      rawStatus,
      effectiveStatus,
      staleReason,
      error: seg.error || staleReason || "",
      activeTakeId,
      activeTake,
      activeVideoUrl,
      fallbackTake: effectiveStatus === "stale_running" ? latestCompletedTake : null,
      contactSheetUrl: resolveAssetMediaUrl(seg.contactSheet) || activeTake?.contactSheetUrl || "",
      openingSheetUrl: resolveAssetMediaUrl(seg.openingSheet) || activeTake?.openingSheetUrl || "",
      reviewStatus: (() => {
        const rev = seg.director_review;
        const takeMatches = !activeTakeId || !rev?.takeId || rev.takeId === activeTakeId;
        if (rev && takeMatches && (rev.pendingRetake || rev.verdict === "retake")) return "retake";
        if (effectiveStatus === "completed" && rev?.verdict === "pass" && takeMatches) return "passed";
        return effectiveStatus === "completed" ? "pending" : effectiveStatus;
      })(),
      lastFrameUrl: resolveAssetMediaUrl(seg.lastFrame) || activeTake?.lastFrameUrl || "",
      storyboardUrl,
      qc: activeTake?.qc || summarizeQc(seg.qc),
      takes: normalizedTakes,
      totalTakeCount: normalizedTakes.length,
      completedTakeCount: normalizedTakes.filter((t) => t.status === "completed").length,
      packageRunId: seg.packageRunId || activeTake?.packageRunId || null,
      productionRoute: seg.productionRoute || activeTake?.productionRoute || "",
      panelSplitMode: seg.panelSplitMode || activeTake?.panelSplitMode || "",
      brief: String(seg.brief || ""),
      dialogueLines,
      speakers,
      targetSeconds: seg.target_seconds ?? null,
      panels: Array.isArray(seg.panels) ? seg.panels : [],
      directorReview: seg.director_review && typeof seg.director_review === "object" ? seg.director_review : null,
      assetManifest: seg.asset_manifest && typeof seg.asset_manifest === "object" ? seg.asset_manifest : null,
      at: seg.at || activeTake?.at || null,
    });
  }

  const totalSegments = segmentKeys.length;
  const mergedFile = toAdminMediaUrl(episodeDoc?.mergedFile || "");
  const mergedSegments = Array.isArray(episodeDoc?.mergedSegments) ? episodeDoc.mergedSegments : [];
  const hasEpisodeState = Boolean(episodeDoc && !episodeDoc.deleted);

  let pct = 0;
  if (totalSegments > 0) {
    // 20% 分镜就绪 + 70% 分段出片 + 10% 整集合片
    const sbPart = (storyboardCount / totalSegments) * 20;
    const vidPart = (completedCount / totalSegments) * 70;
    const mergePart = mergedFile ? 10 : 0;
    pct = Math.min(100, Math.round(sbPart + vidPart + mergePart));
  } else if (hasEpisodeState && (characters.length || scenes.length || props.length)) {
    pct = 15;
  }

  // 按当前分集创建时间拆分当前版本流水与删集重建前的历史流水
  const epCreatedMs = episodeDoc?.createdAt ? new Date(episodeDoc.createdAt).getTime() : NaN;
  const currentRuns = [];
  const archivedRuns = [];
  for (const r of Array.isArray(runs) ? runs : []) {
    const rMs = r?.createdAt ? new Date(r.createdAt).getTime() : NaN;
    if (Number.isFinite(epCreatedMs) && Number.isFinite(rMs) && rMs < epCreatedMs - 5000) {
      archivedRuns.push(r);
    } else {
      currentRuns.push(r);
    }
  }

  const boundVoiceCount = characters.filter((c) => Boolean(c.voiceUrl)).length;

  return {
    series,
    episodeNo: String(episodeNo || ""),
    hasSeriesState: Boolean(seriesDoc && !seriesDoc.deleted),
    hasEpisodeState,
    episodeCreatedAt: episodeDoc?.createdAt || null,
    episodeUpdatedAt: episodeDoc?.updatedAt || null,
    style: episodeDoc?.style || seriesDoc?.style || "",
    ratio: episodeDoc?.ratio || seriesDoc?.ratio || "",
    script: String(episodeDoc?.script || episodeDoc?.story?.downstream_story || episodeDoc?.idea || ""),
    directorStyle: episodeDoc?.director_style || seriesDoc?.director_style || "",
    directorTreatment: episodeDoc?.director_treatment || seriesDoc?.director_treatment || "",
    characterAssetsOverride: Boolean(episodeDoc?.character_assets_override),
    characters,
    voiceBank,
    boundVoiceCount,
    scenes,
    props,
    storyboards,
    videos,
    mergedEpisode: {
      mergedFile,
      mergedAt: episodeDoc?.mergedAt || null,
      mergedSegments,
      readyCount: completedCount,
      totalCount: totalSegments,
      missingSegments,
      canAssemble: completedCount > 0,
    },
    progress: {
      totalSegments,
      storyboardCount,
      completedCount,
      runningCount,
      staleRunningCount,
      draftCount,
      failedCount,
      merged: Boolean(mergedFile),
      pct,
    },
    currentRuns,
    archivedRuns,
  };
}
