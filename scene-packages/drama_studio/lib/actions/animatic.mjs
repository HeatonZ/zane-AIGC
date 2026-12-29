/**
 * 零 GPU 2D 静态预演（Animatic / 动态故事板）：
 * 将一镜一张分镜单图 + 已锁定预配音 + 临时字幕按真实时长快速拼成预演 MP4，
 * 作为批量调用 render_episode / produce_segment 烧视频算力之前的节奏与连贯性门禁。
 */
import { normalizeDialogueEntries, resolveFormatPreset } from "../format_standards.mjs";
import { matchLockedVoiceLines } from "../segment_audio.mjs";
import {
  createEmptyEpisode,
  createEmptySeries,
  episodeKey,
  episodeLabel,
  episodeStoreKey,
  loadDoc,
  normalizeRatioOption,
  resolveInheritedContext,
  safeId,
  seriesStoreKey,
  updateDoc,
} from "../state.mjs";

function orderedSegmentIds(segmentsObj) {
  return Object.entries(segmentsObj || {})
    .filter(([, seg]) => seg && typeof seg === "object")
    .map(([key, seg]) => String(seg.segment || key).trim())
    .filter(Boolean)
    .sort((a, b) => a.localeCompare(b, "en", { numeric: true }));
}

function clampNumber(raw, fallback, min, max) {
  if (raw === undefined || raw === null || raw === "") return fallback;
  const num = Number(raw);
  if (!Number.isFinite(num)) return fallback;
  return Math.max(min, Math.min(max, num));
}

function parseJsonArray(raw, fieldName) {
  if (raw == null || raw === "") return null;
  let parsed = raw;
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (!trimmed) return null;
    try {
      parsed = JSON.parse(trimmed);
    } catch {
      throw new Error(`INVALID_${fieldName.toUpperCase()}: ${fieldName} 必须为合法 JSON 数组`);
    }
  }
  if (!Array.isArray(parsed)) {
    throw new Error(`INVALID_${fieldName.toUpperCase()}: ${fieldName} 必须为数组`);
  }
  return parsed;
}

function parseSegmentFilter(raw) {
  if (raw == null || raw === "") return null;
  if (typeof raw === "string" && !raw.trim().startsWith("[")) {
    const list = raw.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean);
    return list.length ? new Set(list) : null;
  }
  const arr = parseJsonArray(raw, "segments");
  if (!arr) return null;
  const ids = arr.map((item) => String(item || "").trim()).filter(Boolean);
  return ids.length ? new Set(ids) : null;
}

function segmentDialogueEntries(seg) {
  if (!seg || typeof seg !== "object") return [];
  const source = Array.isArray(seg.dialogue_entries) && seg.dialogue_entries.length
    ? seg.dialogue_entries
    : (Array.isArray(seg.dialogue_lines) ? seg.dialogue_lines : []);
  if (!source.length) return [];
  return normalizeDialogueEntries(
    source,
    [],
    Array.isArray(seg.speakers) ? seg.speakers : [],
  ).filter((entry) => entry && typeof entry.line === "string" && entry.line.trim());
}

function formatSubtitleLine(entry) {
  const line = String(entry?.line ?? entry ?? "").trim();
  if (!line) return "";
  const speaker = String(entry?.speaker ?? "").trim();
  return speaker ? `${speaker}：${line}` : line;
}

function resolveShotImage(shot, seg) {
  if (shot?.image) return shot.image;
  if (seg?.storyboard_image) return seg.storyboard_image;
  if (Array.isArray(seg?.panel_keyframes) && seg.panel_keyframes[0]?.ref) {
    return seg.panel_keyframes[0].ref;
  }
  if (seg?.last_frame) return seg.last_frame;
  return null;
}

function resolveShotAudios(shot, seg, entries) {
  if (Array.isArray(shot?.audios)) return shot.audios.filter(Boolean);
  if (shot?.audio) return [shot.audio];
  if (entries.length && Array.isArray(seg?.voice_lines) && seg.voice_lines.length) {
    const match = matchLockedVoiceLines(entries, seg.voice_lines);
    if (match.matched) return match.tracks.map((track) => track.audio);
  }
  return [];
}

function resolveShotSubtitles(shot, seg, entries, usedVoiceLines) {
  if (Array.isArray(shot?.subtitles)) return shot.subtitles.filter(Boolean);
  if (typeof shot?.subtitle === "string" && shot.subtitle.trim()) return [shot.subtitle.trim()];
  if (usedVoiceLines && Array.isArray(seg?.voice_lines) && seg.voice_lines.length) {
    return seg.voice_lines.map(formatSubtitleLine).filter(Boolean);
  }
  if (entries.length) {
    return entries.map(formatSubtitleLine).filter(Boolean);
  }
  return [];
}

export async function renderAnimatic({ framework, inputs = {}, log, runId, signal }) {
  if (signal?.aborted) {
    const cancelled = new Error("RUN_CANCELLED: 静态预演已取消");
    cancelled.code = "RUN_CANCELLED";
    throw cancelled;
  }
  const series = safeId(inputs.series, "剧名");
  const episodeNo = safeId(inputs.episode_no, "集号");
  const key = episodeKey(series, episodeNo);
  const label = episodeLabel(series, episodeNo);
  const storeKey = episodeStoreKey(series, episodeNo);

  const { value: episodeDoc } = await loadDoc(
    framework,
    storeKey,
    () => createEmptyEpisode(series, episodeNo),
  );
  if (!episodeDoc || episodeDoc.deleted) {
    throw new Error("未找到该分集档案，请先新建这一集");
  }
  const { value: seriesDoc } = await loadDoc(
    framework,
    seriesStoreKey(series),
    () => createEmptySeries(series),
  );
  const inherited = resolveInheritedContext(inputs, episodeDoc, seriesDoc);
  const formatPreset = resolveFormatPreset(inherited.format_preset, inherited.format_overrides);
  const effectiveRatio = normalizeRatioOption(
    inherited.ratio,
    formatPreset.defaultRatio || "9:16 (Portrait Widescreen)",
  );
  const fps = Math.round(clampNumber(inputs.fps, 24, 12, 30));
  const padSec = clampNumber(inputs.pad_sec ?? inputs.voice_pad_sec, 0.4, 0, 3);
  const trackGapSec = clampNumber(inputs.track_gap_sec, 0, 0, 2);
  const defaultSilentSec = clampNumber(inputs.default_silent_sec, 3.0, 0.5, 30);
  const includeSubtitles = inputs.include_subtitles !== false;
  const subtitleStyle = inputs.subtitle_style && typeof inputs.subtitle_style === "object"
    ? inputs.subtitle_style
    : {};

  const rawOverrideShots = parseJsonArray(inputs.animatic_shots, "animatic_shots");
  const filter = parseSegmentFilter(inputs.segments);

  const rawPlanItems = rawOverrideShots
    ? rawOverrideShots.map((shot, idx) => {
        if (!shot || typeof shot !== "object" || Array.isArray(shot)) {
          throw new Error(`INVALID_ANIMATIC_SHOTS: animatic_shots[${idx}] 必须为对象`);
        }
        const segId = String(shot.segment || `s${String(idx + 1).padStart(2, "0")}`).trim();
        return { segId, shot, seg: episodeDoc.segments?.[segId] || null };
      })
    : orderedSegmentIds(episodeDoc.segments || {})
        .filter((segId) => !filter || filter.has(segId))
        .map((segId) => ({ segId, shot: {}, seg: episodeDoc.segments?.[segId] || null }));

  if (!rawPlanItems.length) {
    throw new Error("本集没有可用于静态预演的分段，请先生成分镜或传入 animatic_shots");
  }

  const missingImages = [];
  const exportShots = [];
  for (const { segId, shot, seg } of rawPlanItems) {
    const image = resolveShotImage(shot, seg);
    if (!image) {
      missingImages.push(segId);
      continue;
    }
    const entries = segmentDialogueEntries(seg);
    const hasExplicitAudio = Array.isArray(shot?.audios) || Boolean(shot?.audio);
    const audios = resolveShotAudios(shot, seg, entries);
    const usedVoiceLines = !hasExplicitAudio && audios.length > 0 && Array.isArray(seg?.voice_lines) && seg.voice_lines.length === audios.length;
    const subtitles = resolveShotSubtitles(shot, seg, entries, usedVoiceLines);

    const explicitDuration = shot?.duration_sec ?? shot?.durationSec;
    const hasExplicitDuration = explicitDuration !== undefined && explicitDuration !== null && String(explicitDuration).trim() !== "" && Number.isFinite(Number(explicitDuration));
    let durationSec;
    if (hasExplicitDuration) {
      durationSec = Number(explicitDuration);
    } else if (audios.length > 0) {
      durationSec = undefined;
    } else if (Number.isFinite(Number(seg?.target_seconds)) && Number(seg.target_seconds) > 0) {
      durationSec = Math.max(0.5, Math.min(60, Number(seg.target_seconds)));
    } else {
      durationSec = defaultSilentSec;
    }

    exportShots.push({
      segment: segId,
      image,
      ...(audios.length ? { audios } : {}),
      ...(subtitles.length ? { subtitles } : {}),
      ...(durationSec !== undefined ? { durationSec } : {}),
      ...(shot?.pad_sec !== undefined || shot?.padSec !== undefined ? { padSec: Number(shot.pad_sec ?? shot.padSec) } : {}),
      ...(shot?.track_gap_sec !== undefined || shot?.trackGapSec !== undefined ? { trackGapSec: Number(shot.track_gap_sec ?? shot.trackGapSec) } : {}),
    });
  }

  if (missingImages.length) {
    throw new Error(
      `ANIMATIC_IMAGE_MISSING: 以下分段缺少分镜单图，无法生成静态预演：${missingImages.join("、")}；请先调用 generate_storyboard 补图`,
    );
  }

  log?.("info", "开始生成零 GPU 静态预演", {
    series,
    episodeNo,
    shotCount: exportShots.length,
    ratio: effectiveRatio,
    fps,
    includeSubtitles,
  });

  const exportRes = await framework.localExport.writePlan({
    kind: "animatic-video",
    title: `${label} 静态预演`,
    ratio: effectiveRatio,
    fps,
    padSec,
    trackGapSec,
    defaultSilentSec,
    includeSubtitles,
    subtitleStyle,
    shots: exportShots,
  });

  const animaticRecord = {
    file: exportRes?.file || exportRes?.url || null,
    url: exportRes?.url || exportRes?.file || null,
    ref: exportRes?.ref || null,
    packageRunId: runId || null,
    durationSec: Number(exportRes?.durationSec ?? 0),
    shotCount: Number(exportRes?.shotCount ?? exportShots.length),
    subtitleCount: Number(exportRes?.subtitleCount ?? 0),
    includeSubtitles,
    ratio: effectiveRatio,
    fps,
    shots: Array.isArray(exportRes?.shots) ? exportRes.shots : [],
    at: new Date().toISOString(),
  };

  await updateDoc(
    framework,
    storeKey,
    () => createEmptyEpisode(series, episodeNo),
    (episode) => {
      episode.animatic = animaticRecord;
      episode.updatedAt = animaticRecord.at;
    },
    log,
  ).catch((error) => {
    log?.("warn", "静态预演已生成，但未能回写分集账本", {
      series,
      episodeNo,
      error: String(error?.message ?? error),
    });
  });

  const payload = {
    action: "render_animatic",
    series,
    episode: label,
    episodeKey: key,
    file: animaticRecord.file,
    url: animaticRecord.url,
    ...(animaticRecord.ref ? { ref: animaticRecord.ref } : {}),
    durationSec: animaticRecord.durationSec,
    shotCount: animaticRecord.shotCount,
    subtitleCount: animaticRecord.subtitleCount,
    includeSubtitles,
    ratio: effectiveRatio,
    fps,
    shots: animaticRecord.shots,
    ...(Array.isArray(exportRes?.cues) ? { cues: exportRes.cues } : {}),
    ...(exportRes?.qc ? { qc: exportRes.qc } : {}),
    nextActionHint: "静态预演已生成（零视频 GPU 算力）。请先检查节奏、人物/服装/场景连贯性与视线轴线；确认无误后再调用 render_episode 或 produce_segment 出动态视频。",
  };
  return { ...payload, outputs: payload };
}
