import { deriveAutoOverlaysFromEpisode, resolveFormatPreset } from "../format_standards.mjs";
import { rejectAutomaticSfx } from "../segment_audio.mjs";
import {
  createEmptyEpisode,
  createEmptySeries,
  episodeKey,
  episodeLabel,
  episodeStoreKey,
  loadDoc,
  resolveInheritedContext,
  resolveSegmentReviewStatus,
  safeId,
  seriesStoreKey,
  syncSummary,
} from "../state.mjs";

function parseJsonArrayInput(raw, fieldName) {
  if (raw == null || raw === "") return [];
  let parsed = raw;
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (!trimmed) return [];
    try {
      parsed = JSON.parse(trimmed);
    } catch {
      throw new Error(`${fieldName} 必须为合法 JSON 数组`);
    }
  }
  if (!Array.isArray(parsed)) {
    throw new Error(`${fieldName} 必须为数组`);
  }
  return parsed;
}

function editingPlanError(code, detail) {
  const error = new Error(`${code}: ${detail}`);
  error.code = code;
  return error;
}

function parseEditingPlanInput(raw) {
  let parsed = raw;
  if (typeof raw === "string") {
    try {
      parsed = JSON.parse(raw);
    } catch {
      throw editingPlanError("EDITING_PLAN_INVALID", "editing_plan 必须为对象或合法 JSON 对象字符串");
    }
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw editingPlanError("EDITING_PLAN_INVALID", "editing_plan 必须为对象或 JSON 对象字符串");
  }
  return parsed;
}

function finiteNumber(value) {
  return typeof value === "number" && Number.isFinite(value);
}

function mediaBasename(value) {
  const raw = typeof value === "string" ? value : fileEntryUrl(value);
  const clean = String(raw || "").trim().split(/[?#]/, 1)[0].replace(/\\/g, "/");
  const base = clean.slice(clean.lastIndexOf("/") + 1);
  try {
    return decodeURIComponent(base);
  } catch {
    return base;
  }
}

function normalizeMediaBasename(value) {
  const base = mediaBasename(value).toLowerCase().replace(/^media-\d+-/, "");
  if (!base) return [];
  return [...new Set([
    base,
    base.replace(/-[0-9a-f]{8}(?=\.[^.]+$)/, ""),
  ].filter(Boolean))];
}

function segmentFileBasenames(file) {
  const values = typeof file === "string"
    ? [file]
    : (file && typeof file === "object"
      ? [file.name, file.url, file.previewUrl, file.path, file.locator?.value]
      : []);
  return values.flatMap(value => normalizeMediaBasename(value));
}

function mapEditingPlanCaptions(captions) {
  if (captions == null) return { overlays: [], count: 0 };
  if (typeof captions !== "object" || Array.isArray(captions)) {
    throw editingPlanError("EDITING_PLAN_INVALID", "captions 必须为对象");
  }
  if (!Array.isArray(captions.cues) || captions.cues.length < 1 || captions.cues.length > 150) {
    throw editingPlanError("EDITING_PLAN_INVALID", "captions.cues 必须为 1–150 条");
  }
  const style = captions.style == null ? {} : captions.style;
  if (!style || typeof style !== "object" || Array.isArray(style)) {
    throw editingPlanError("EDITING_PLAN_INVALID", "captions.style 必须为对象");
  }
  const fontSize = style.fontSize == null ? 0.032 : style.fontSize;
  if (!finiteNumber(fontSize) || fontSize <= 0) {
    throw editingPlanError("EDITING_PLAN_INVALID", "captions.style.fontSize 必须为正数");
  }
  const overlays = captions.cues.map((cue, index) => {
    if (!cue || typeof cue !== "object" || Array.isArray(cue)) {
      throw editingPlanError("EDITING_PLAN_INVALID", `captions.cues[${index}] 必须为对象`);
    }
    if (typeof cue.text !== "string" || !cue.text.trim()) {
      throw editingPlanError("EDITING_PLAN_INVALID", `captions.cues[${index}].text 不能为空`);
    }
    if (!finiteNumber(cue.start) || cue.start < 0 || !finiteNumber(cue.end) || cue.end <= cue.start) {
      throw editingPlanError("EDITING_PLAN_INVALID", `captions.cues[${index}] 的 start/end 无效`);
    }
    return {
      type: "text",
      text: cue.text.trim(),
      startSec: cue.start,
      endSec: cue.end,
      position: "bottom",
      fontSize: Math.max(1, Math.round(fontSize * 1920)),
    };
  });
  return { overlays, count: overlays.length };
}

function buildEditingPlanImport(plan, target) {
  if (!plan || typeof plan !== "object" || Array.isArray(plan)) {
    throw editingPlanError("EDITING_PLAN_INVALID", "editing_plan 必须为对象或 JSON 对象字符串");
  }
  if (plan.schema !== "zane.editing_plan/v1") {
    throw editingPlanError("EDITING_PLAN_INVALID", "editing_plan.schema 必须为 zane.editing_plan/v1");
  }
  if (!Array.isArray(plan.media) || plan.media.length === 0) {
    throw editingPlanError("EDITING_PLAN_INVALID", "editing_plan.media 必须为非空数组");
  }
  const mediaById = new Map();
  let videoCount = 0;
  for (let index = 0; index < plan.media.length; index++) {
    const media = plan.media[index];
    if (!media || typeof media !== "object" || Array.isArray(media)) {
      throw editingPlanError("EDITING_PLAN_INVALID", `media[${index}] 必须为对象`);
    }
    const id = typeof media.id === "string" ? media.id.trim() : "";
    const kind = String(media.kind || "").trim().toLowerCase();
    if (!id || !["video", "audio"].includes(kind) || typeof media.path !== "string" || !media.path.trim()) {
      throw editingPlanError("EDITING_PLAN_INVALID", `media[${index}] 必须包含有效的 id/kind/path`);
    }
    if (mediaById.has(id)) {
      throw editingPlanError("EDITING_PLAN_INVALID", `media[${index}].id 重复：${id}`);
    }
    if (kind === "video") videoCount++;
    mediaById.set(id, { kind, path: media.path.trim() });
  }
  if (videoCount === 0) {
    throw editingPlanError("EDITING_PLAN_INVALID", "editing_plan.media 至少需要 1 个 video");
  }
  if (!Array.isArray(plan.clips) || plan.clips.length < 1 || plan.clips.length > 60) {
    throw editingPlanError("EDITING_PLAN_INVALID", "editing_plan.clips 必须为 1–60 条");
  }
  const normalizedClips = plan.clips.map((clip, index) => {
    if (!clip || typeof clip !== "object" || Array.isArray(clip)) {
      throw editingPlanError("EDITING_PLAN_INVALID", `clips[${index}] 必须为对象`);
    }
    const mediaId = typeof clip.media === "string" ? clip.media.trim() : "";
    const media = mediaById.get(mediaId);
    if (!media || media.kind !== "video") {
      throw editingPlanError("EDITING_PLAN_INVALID", `clips[${index}].media 必须引用有效的 video media`);
    }
    const sourceIn = clip.sourceIn == null ? 0 : clip.sourceIn;
    if (!finiteNumber(sourceIn) || sourceIn < 0) {
      throw editingPlanError("EDITING_PLAN_INVALID", `clips[${index}].sourceIn 必须为非负数`);
    }
    if (!finiteNumber(clip.sourceOut) || clip.sourceOut <= sourceIn) {
      throw editingPlanError("EDITING_PLAN_INVALID", `clips[${index}].sourceOut 必须大于 sourceIn`);
    }
    const speed = clip.speed == null ? 1 : clip.speed;
    if (!finiteNumber(speed) || speed <= 0) {
      throw editingPlanError("EDITING_PLAN_INVALID", `clips[${index}].speed 必须为正数`);
    }
    return {
      mediaId,
      mediaPath: media.path,
      sourceIn,
      sourceOut: clip.sourceOut,
      durationSec: Number(((clip.sourceOut - sourceIn) / speed).toFixed(6)),
    };
  });
  if (plan.audio != null && !Array.isArray(plan.audio)) {
    throw editingPlanError("EDITING_PLAN_INVALID", "editing_plan.audio 必须为数组");
  }
  const unsupported = [];
  if (Array.isArray(plan.audio) && plan.audio.length > 0) unsupported.push("audio");
  if (Object.hasOwn(plan, "title") && plan.title != null) unsupported.push("title");
  if (unsupported.length > 0) {
    throw editingPlanError(
      "EDITING_PLAN_UNSUPPORTED",
      `editing_plan 暂不支持 ${unsupported.join("/")}；请仅导入 clips 与 captions`,
    );
  }
  const captions = mapEditingPlanCaptions(plan.captions);

  const completedSegments = Object.values(target.segments || {})
    .filter(seg => seg && typeof seg.segment === "string" && seg.status === "completed"
      && seg.sceneRunId && Array.isArray(seg.files) && seg.files.length > 0)
    .sort((a, b) => a.segment.localeCompare(b.segment, "en", { numeric: true }));
  const searchableSegments = completedSegments.map(seg => ({
    segment: seg.segment,
    basenames: new Set(seg.files.flatMap(segmentFileBasenames)),
  }));
  const resolvedSegments = normalizedClips.map((clip) => {
    const candidates = normalizeMediaBasename(clip.mediaPath);
    const matches = searchableSegments.filter(entry =>
      candidates.some(candidate => entry.basenames.has(candidate)),
    );
    return matches.length === 1 ? matches[0].segment : null;
  });
  let usedOrderFallback = false;
  if (resolvedSegments.some(segment => segment == null)) {
    if (completedSegments.length === normalizedClips.length && completedSegments.length > 0) {
      usedOrderFallback = true;
      for (let index = 0; index < resolvedSegments.length; index++) {
        resolvedSegments[index] = completedSegments[index].segment;
      }
    } else {
      const unresolved = normalizedClips
        .map((clip, index) => resolvedSegments[index] == null ? `clips[${index}](${clip.mediaId})` : null)
        .filter(Boolean);
      throw editingPlanError(
        "EDITING_PLAN_UNMAPPED",
        `无法把 ${unresolved.join("、")} 映射到本集已完成分段；v1 仅支持同一集已登记分段`,
      );
    }
  }
  const clips = normalizedClips.map((clip, index) => ({
    segment: resolvedSegments[index],
    trim_start: clip.sourceIn,
    trim_end: clip.sourceOut,
    duration_sec: clip.durationSec,
  }));
  return {
    clips,
    captionOverlays: captions.overlays,
    captionsMapped: captions.count,
    usedOrderFallback,
  };
}

function fileEntryUrl(item) {
  if (typeof item === "string") return item;
  if (!item || typeof item !== "object") return "";
  return String(item.previewUrl || item.url || item.locator?.value || "");
}

function prioritizeUpscaledFiles(files) {
  if (!Array.isArray(files) || files.length <= 1) return files;
  const upscaledIdx = files.findIndex((item) => /-upscaled\.(?:mp4|mov|webm|mkv)(?:[?#]|$)/i.test(fileEntryUrl(item)));
  if (upscaledIdx <= 0) return files;
  return [files[upscaledIdx], ...files.slice(0, upscaledIdx), ...files.slice(upscaledIdx + 1)];
}

async function prepareEpisodeAssembly({ framework, inputs, log }) {
  rejectAutomaticSfx(inputs);
  const series = safeId(inputs.series, "剧集名");
  const episodeNo = safeId(inputs.episode_no, "集号");
  const key = episodeKey(series, episodeNo);
  const storeKey = episodeStoreKey(series, episodeNo);

  const { doc, value: target, revision } = await loadDoc(framework, storeKey, () => createEmptyEpisode(series, episodeNo));
  if (!doc || !doc.value) throw new Error("请先创建这一集");
  const { value: seriesDoc } = await loadDoc(framework, seriesStoreKey(series), () => createEmptySeries(series));
  const inherited = resolveInheritedContext(inputs, target, seriesDoc);
  const formatPreset = resolveFormatPreset(inherited.format_preset, inherited.format_overrides);

  let rawClips = parseJsonArrayInput(inputs.clips ?? inputs.edit_list, "clips");
  const rawOverlays = parseJsonArrayInput(inputs.overlays, "overlays");
  const rawSfx = parseJsonArrayInput(inputs.sfx_tracks, "sfx_tracks");
  const rawFx = parseJsonArrayInput(inputs.fx_events, "fx_events");
  const rawDub = parseJsonArrayInput(inputs.dub_tracks, "dub_tracks");
  const editingPlanProvided = inputs.editing_plan != null
    && !(typeof inputs.editing_plan === "string" && inputs.editing_plan.trim() === "");
  if (editingPlanProvided && rawClips.length > 0) {
    throw editingPlanError("EDITING_PLAN_CONFLICT", "clips 与 editing_plan 不能同时传入");
  }
  const hasExplicitAutoJCut = inputs.auto_j_cut_sec !== undefined && inputs.auto_j_cut_sec !== null && String(inputs.auto_j_cut_sec).trim() !== "";
  const autoJCutSec = hasExplicitAutoJCut && Number.isFinite(Number(inputs.auto_j_cut_sec))
    ? Math.max(0, Math.min(2.0, Number(inputs.auto_j_cut_sec)))
    : 0;
  const autoTrimVoiceTail = inputs.auto_trim_voice_tail !== false;
  const hasExplicitTailPad = inputs.voice_tail_pad_sec != null && String(inputs.voice_tail_pad_sec).trim() !== "";
  const voiceTailPadSec = hasExplicitTailPad && Number.isFinite(Number(inputs.voice_tail_pad_sec))
    ? Math.max(0.05, Math.min(1.5, Number(inputs.voice_tail_pad_sec)))
    : 0.35;
  const isPureInnerMonologueSegment = (seg) => {
    if (!seg || typeof seg !== "object") return false;
    if (seg.lipSyncMode === "closed") return true;
    const entries = Array.isArray(seg.dialogue_entries) ? seg.dialogue_entries.filter((e) => e && String(e.line || "").trim()) : [];
    return entries.length > 0 && entries.every((e) => e.mode === "inner_monologue");
  };
  const resolveDefaultJCutSec = (seg, idx) => {
    if (idx <= 0) return 0;
    if (hasExplicitAutoJCut) return autoJCutSec;
    return isPureInnerMonologueSegment(seg) ? 0.15 : 0;
  };
  const allowPartial = inputs.allow_partial === true || inputs.completed_only === true;
  let editingPlanImport = null;
  let editingPlanCaptionOverlays = [];
  let editingPlanHasCaptions = false;
  const warnings = [];
  if (rawFx.length > 0) {
    const fxWarning = "fx_events 为历史兼容参数：工作台剪辑已封顶于轻量合片，复杂画面特效与精剪请使用 export_editing_plan 导出工程至外部 NLE 或独立剪辑工具。";
    warnings.push(fxWarning);
    log("warn", fxWarning, { episodeKey: key });
  }
  if (editingPlanProvided) {
    const imported = buildEditingPlanImport(parseEditingPlanInput(inputs.editing_plan), target);
    rawClips = imported.clips;
    editingPlanCaptionOverlays = imported.captionOverlays;
    editingPlanHasCaptions = imported.captionsMapped > 0;
    editingPlanImport = {
      clips: imported.clips,
      captionsMapped: imported.captionsMapped,
      usedOrderFallback: imported.usedOrderFallback,
    };
    if (imported.usedOrderFallback) {
      const warning = "used_order_fallback: editing_plan 媒体名无法唯一映射到本集已完成分段，已按 clips 顺序与分段顺序一一对应";
      warnings.push(warning);
      log("warn", warning, { episodeKey: key });
    }
  }
  let planSegments;
  let segments;
  let skippedSegments = [];
  let totalRegisteredSegments = 0;
  const expandSegmentClips = (seg, { jCutSec = 0, explicitTrim = null, tailPadSec = null, isLastClip = false } = {}) => {
    const segTrim = explicitTrim || (seg.trim && typeof seg.trim === "object" ? seg.trim : null);
    const hasTrim = segTrim && (segTrim.trimStart != null || segTrim.trimEnd != null || segTrim.durationSec != null);
    const verifiedMixed = seg.audioMode === "external" && seg.audioReceipt?.rawAudioStreamCount === 0
      && seg.dialogueFingerprint === seg.audioReceipt?.dialogueFingerprint;
    if (seg.audioMode === "native") {
      return [{
        segment: seg.segment,
        runId: seg.sceneRunId,
        files: prioritizeUpscaledFiles(seg.files),
        audioMode: "native",
        keepOriginalAudio: true,
        requiresDialogue: false,
        ...(segTrim?.trimStart != null ? { trimStart: segTrim.trimStart } : {}),
        ...(segTrim?.trimEnd != null ? { trimEnd: segTrim.trimEnd } : {}),
        ...(segTrim?.durationSec != null ? { durationSec: segTrim.durationSec } : {}),
        ...(jCutSec > 0 ? { jCutSec } : {}),
      }];
    }
    if (!hasTrim && !verifiedMixed && Array.isArray(seg.subClips) && seg.subClips.length > 0) {
      const validSubs = seg.subClips.filter((sub) => sub && sub.runId && Array.isArray(sub.files) && sub.files.length > 0);
      if (validSubs.length > 0) {
        return validSubs.map((sub, subIdx) => ({
          runId: sub.runId,
          files: prioritizeUpscaledFiles(sub.files),
          audioMode: "raw",
          keepOriginalAudio: false,
          requiresDialogue: Boolean(seg.dialogue_entries?.length || seg.dialogue_lines?.length),
          ...(subIdx === 0 && jCutSec > 0 ? { jCutSec } : {}),
        }));
      }
    }
    let autoTrim = null;
    let autoTrimSpeechTail = false;
    const effectiveTailPad = tailPadSec != null && Number.isFinite(Number(tailPadSec))
      ? Math.max(0.05, Math.min(2.0, Number(tailPadSec)))
      : (!hasExplicitTailPad && isLastClip ? Math.max(voiceTailPadSec, 0.65) : voiceTailPadSec);
    if (autoTrimVoiceTail && !hasTrim && verifiedMixed) {
      const rawDur = Number(seg.qc?.probe?.durationSec ?? seg.qc?.durationSec ?? seg.audioReceipt?.durationSec ?? 0);
      const exactSpeechEnd = Number(seg.audioReceipt?.speechEndSec ?? seg.voice_speech_end_sec);
      if (Number.isFinite(exactSpeechEnd) && exactSpeechEnd > 0) {
        const targetEnd = Math.round(Math.max(0.8, exactSpeechEnd + effectiveTailPad) * 1000) / 1000;
        if (Number.isFinite(rawDur) && rawDur > targetEnd + 0.08 && targetEnd < rawDur) {
          autoTrim = { trimStart: 0, trimEnd: targetEnd, durationSec: targetEnd };
        }
      } else if (Number.isFinite(Number(seg.voice_duration_sec)) && Number(seg.voice_duration_sec) > 0) {
        const gap = Number.isFinite(Number(seg.voice_track_gap_sec)) && Number(seg.voice_track_gap_sec) >= 0
          ? Math.min(2, Number(seg.voice_track_gap_sec))
          : 0;
        const lineCount = Array.isArray(seg.voice_lines) ? seg.voice_lines.length : 1;
        const span = Number(seg.voice_duration_sec) + gap * Math.max(0, lineCount - 1);
        const leadIn = Math.max(0, Math.min(1.5, Number(seg.audioReceipt?.leadInSec ?? seg.voice_lead_in_sec ?? 0) || 0));
        const targetEnd = Math.round(Math.max(0.8, leadIn + span + effectiveTailPad) * 1000) / 1000;
        if (Number.isFinite(rawDur) && rawDur > targetEnd + 0.08 && targetEnd < rawDur) {
          autoTrim = { trimStart: 0, trimEnd: targetEnd, durationSec: targetEnd };
        }
        autoTrimSpeechTail = true;
      }
    }
    const effectiveTrim = segTrim || autoTrim;
    return [{
      ...(verifiedMixed ? { segment: seg.segment } : {}),
      runId: seg.sceneRunId,
      files: prioritizeUpscaledFiles(seg.files),
      audioMode: verifiedMixed ? "external" : "raw",
      ...(verifiedMixed ? { keepOriginalAudio: true, audioTicket: {
        packageRunId: seg.packageRunId,
        ticket: seg.audioReceipt.ticket,
        dialogueFingerprint: seg.audioReceipt.dialogueFingerprint,
      } } : { keepOriginalAudio: false, requiresDialogue: Boolean(seg.dialogue_entries?.length || seg.dialogue_lines?.length) }),
      ...(hasTrim ? { explicitTrim: true } : {}),
      ...(autoTrimSpeechTail ? { autoTrimSpeechTail: true, voiceTailPadSec: effectiveTailPad } : {}),
      ...(effectiveTrim?.trimStart != null ? { trimStart: effectiveTrim.trimStart } : {}),
      ...(effectiveTrim?.trimEnd != null ? { trimEnd: effectiveTrim.trimEnd } : {}),
      ...(effectiveTrim?.durationSec != null ? { durationSec: effectiveTrim.durationSec } : {}),
      ...(jCutSec > 0 ? { jCutSec } : {}),
    }];
  };

  if (rawClips.length > 0) {
    planSegments = [];
    segments = [];
    for (const item of rawClips) {
      if (!item || typeof item !== "object" || typeof item.segment !== "string" || !item.segment.trim()) {
        throw new Error("clips 每项必须指定有效的 segment 段号");
      }
      const segId = item.segment.trim();
      const seg = target.segments?.[segId];
      if (!seg || seg.status !== "completed" || !seg.sceneRunId) {
        throw new Error(`剪辑单引用的分段未完成或不存在：${segId}`);
      }
      const segTrim = seg.trim && typeof seg.trim === "object" ? seg.trim : null;
      const trimStart = item.trim_start ?? item.trimStart ?? item.in_sec ?? segTrim?.trimStart;
      const trimEnd = item.trim_end ?? item.trimEnd ?? item.out_sec ?? segTrim?.trimEnd;
      const durationSec = item.duration_sec ?? item.durationSec ?? segTrim?.durationSec;
      const jCutSec = item.j_cut_sec ?? item.jCutSec;
      const lCutSec = item.l_cut_sec ?? item.lCutSec;
      const resolvedJCut = jCutSec != null && Number.isFinite(Number(jCutSec)) && Number(jCutSec) > 0
        ? Math.min(2.0, Number(jCutSec))
        : resolveDefaultJCutSec(seg, planSegments.length);
      const explicitTrim = {
        ...(trimStart != null && Number.isFinite(Number(trimStart)) ? { trimStart: Math.max(0, Number(trimStart)) } : {}),
        ...(trimEnd != null && Number.isFinite(Number(trimEnd)) ? { trimEnd: Math.max(0, Number(trimEnd)) } : {}),
        ...(durationSec != null && Number.isFinite(Number(durationSec)) && Number(durationSec) > 0 ? { durationSec: Number(durationSec) } : {}),
      };
      const clipTailPadRaw = item.tail_pad_sec ?? item.tailPadSec;
      const clipTailPad = clipTailPadRaw != null && String(clipTailPadRaw).trim() !== "" && Number.isFinite(Number(clipTailPadRaw))
        ? Number(clipTailPadRaw)
        : null;
      const expanded = expandSegmentClips(seg, {
        jCutSec: resolvedJCut,
        explicitTrim: Object.keys(explicitTrim).length ? explicitTrim : null,
        tailPadSec: clipTailPad,
        isLastClip: segments.length === rawClips.length - 1,
      });
      if (lCutSec != null && Number.isFinite(Number(lCutSec)) && Number(lCutSec) > 0) {
        expanded[expanded.length - 1].lCutSec = Math.min(2.0, Number(lCutSec));
      }
      planSegments.push(...expanded);
      segments.push(segId);
    }
  } else {
    const ordered = Object.values(target.segments || {})
      .filter(seg => seg && typeof seg.segment === "string")
      .sort((a, b) => a.segment.localeCompare(b.segment, "en", { numeric: true }));
    totalRegisteredSegments = ordered.length;
    const completed = ordered.filter(seg => seg.status === "completed" && seg.sceneRunId);
    const incomplete = ordered.filter(seg => seg.status !== "completed" || !seg.sceneRunId);
    if (!ordered.length) {
      throw new Error("所有已登记分段完成后才可拼片");
    }
    if (incomplete.length > 0 && !allowPartial) {
      throw new Error(`所有已登记分段完成后才可拼片；若需先拼出已完成分段做粗剪预览，请传 allow_partial: true（当前已完成 ${completed.length}/${ordered.length} 段）`);
    }
    if (allowPartial && completed.length === 0) {
      throw new Error("当前尚无已完成分段可合片");
    }
    const targetList = allowPartial ? completed : ordered;
    skippedSegments = allowPartial ? incomplete.map(seg => seg.segment) : [];
    planSegments = targetList.flatMap((seg, idx) =>
      expandSegmentClips(seg, {
        jCutSec: resolveDefaultJCutSec(seg, idx),
        isLastClip: idx === targetList.length - 1,
      }),
    );
    segments = targetList.map(seg => seg.segment);
  }

  const explicitOverlays = [
    ...editingPlanCaptionOverlays,
    ...rawOverlays
      .filter(ov => ov && typeof ov === "object" && typeof ov.text === "string" && ov.text.trim())
      .map(ov => ({
        type: String(ov.type || "text").trim().toLowerCase(),
        text: ov.text.trim(),
        startSec: Number.isFinite(Number(ov.start_sec ?? ov.startSec)) ? Math.max(0, Number(ov.start_sec ?? ov.startSec)) : 0,
        endSec: Number.isFinite(Number(ov.end_sec ?? ov.endSec)) ? Math.max(0.1, Number(ov.end_sec ?? ov.endSec)) : 3,
        position: String(ov.position || "bottom").trim(),
        ...(Number.isFinite(Number(ov.font_size ?? ov.fontSize)) ? { fontSize: Number(ov.font_size ?? ov.fontSize) } : {}),
        ...(typeof ov.color === "string" && ov.color.trim() ? { color: ov.color.trim() } : {}),
      })),
  ];
  const autoSubtitlesEnabled = !editingPlanHasCaptions && inputs.auto_subtitles !== false;
  let customSubtitleStyle = null;
  if (inputs.subtitle_style !== undefined && inputs.subtitle_style !== null && inputs.subtitle_style !== "") {
    if (typeof inputs.subtitle_style === "string") {
      try {
        customSubtitleStyle = JSON.parse(inputs.subtitle_style);
      } catch {
        throw new Error("subtitle_style 必须为合法 JSON 对象");
      }
    } else if (typeof inputs.subtitle_style === "object" && !Array.isArray(inputs.subtitle_style)) {
      customSubtitleStyle = inputs.subtitle_style;
    } else {
      throw new Error("subtitle_style 必须为 JSON 对象");
    }
  }
  const autoOverlays = autoSubtitlesEnabled
    ? deriveAutoOverlaysFromEpisode(target, segments, planSegments, {
        formatPreset: target.format_preset,
        formatOverrides: target.format_overrides,
        subtitleStyle: customSubtitleStyle,
      })
    : [];
  const normalizedOverlays = [...autoOverlays, ...explicitOverlays];

  // 计算每个片段在成片时间轴上的起止秒数，供 segment 锚定音效精准卡点
  const segmentTimeline = new Map();
  let cursorSec = 0;
  for (let i = 0; i < segments.length; i++) {
    const segId = segments[i];
    const planSeg = planSegments[i] || {};
    const segDoc = target.segments?.[segId] || {};
    const rawDuration = Number(segDoc.qc?.probe?.durationSec ?? segDoc.qc?.durationSec ?? segDoc.target_seconds ?? formatPreset.recommendedSegmentSeconds ?? 5);
    const baseDur = Number.isFinite(rawDuration) && rawDuration > 0 ? rawDuration : 5;
    let clipDur = baseDur;
    if (planSeg.durationSec != null && Number.isFinite(Number(planSeg.durationSec)) && Number(planSeg.durationSec) > 0) {
      clipDur = Number(planSeg.durationSec);
    } else if (planSeg.trimEnd != null && Number.isFinite(Number(planSeg.trimEnd))) {
      const start = Number(planSeg.trimStart || 0);
      clipDur = Math.max(0.1, Number(planSeg.trimEnd) - start);
    } else if (planSeg.trimStart != null && Number.isFinite(Number(planSeg.trimStart))) {
      clipDur = Math.max(0.1, baseDur - Number(planSeg.trimStart));
    }
    const startSec = Number(cursorSec.toFixed(3));
    const endSec = Number((cursorSec + clipDur).toFixed(3));
    if (!segmentTimeline.has(segId)) {
      segmentTimeline.set(segId, { startSec, endSec, durationSec: Number(clipDur.toFixed(3)) });
    }
    cursorSec = endSec;
  }

  const resolveAnchoredStart = (item) => {
    let resolvedStart = Number.isFinite(Number(item.start_sec ?? item.startSec))
      ? Math.max(0, Number(item.start_sec ?? item.startSec))
      : 0;
    const segRef = typeof item.segment === "string" ? item.segment.trim() : "";
    const anchor = typeof item.anchor === "string" ? item.anchor.trim().toLowerCase() : "start";
    if (segRef && segmentTimeline.has(segRef)) {
      const span = segmentTimeline.get(segRef);
      const rel = Number.isFinite(Number(item.at_sec ?? item.atSec ?? item.offset_sec ?? item.offsetSec))
        ? Number(item.at_sec ?? item.atSec ?? item.offset_sec ?? item.offsetSec)
        : 0;
      const base = anchor === "end" ? span.endSec : span.startSec;
      resolvedStart = Math.max(0, Number((base + rel).toFixed(3)));
    }
    return { startSec: resolvedStart, segRef, anchor };
  };

  const normalizedSfx = rawSfx
    .filter(s => s && typeof s === "object" && s.audio)
    .map(s => {
      const { startSec, segRef, anchor } = resolveAnchoredStart(s);
      return {
        audio: s.audio,
        startSec,
        volume: Number.isFinite(Number(s.volume)) ? Number(s.volume) : 0.85,
        ...(segRef ? { segment: segRef, anchor } : {}),
      };
    });

  const normalizedFx = rawFx
    .filter(f => f && typeof f === "object" && typeof (f.type ?? f.kind) === "string")
    .map(f => {
      const kind = String(f.type ?? f.kind).trim().toLowerCase();
      const { startSec, segRef, anchor } = resolveAnchoredStart(f);
      return {
        type: kind,
        startSec,
        durationSec: Number.isFinite(Number(f.duration_sec ?? f.durationSec))
          ? Math.max(0.06, Number(f.duration_sec ?? f.durationSec))
          : 0.25,
        intensity: Number.isFinite(Number(f.intensity)) ? Number(f.intensity) : 1.0,
        ...(segRef ? { segment: segRef, anchor } : {}),
      };
    })
    .filter(f => ["shake", "flash_white", "flash_black", "punch_zoom"].includes(f.type));

  const normalizedDub = rawDub
    .filter(d => d && typeof d === "object" && d.audio)
    .filter(d => {
      const seg = typeof d.segment === "string" ? target.segments?.[d.segment.trim()] : null;
      if (seg?.audioMode === "external" && seg.dialogueFingerprint
          && seg.audioReceipt?.dialogueFingerprint === seg.dialogueFingerprint) {
        throw new Error(`DUPLICATE_DIALOGUE：分段 ${d.segment} 已含 audio.cpp 完整对白成片，禁止整集再叠同段 dub_tracks`);
      }
      return true;
    })
    .map(d => {
      const { startSec, segRef, anchor } = resolveAnchoredStart(d);
      const explicitDur = d.duration_sec ?? d.durationSec;
      const spanDur = segRef && segmentTimeline.has(segRef) ? segmentTimeline.get(segRef).durationSec : null;
      const durationSec = explicitDur != null && Number.isFinite(Number(explicitDur)) && Number(explicitDur) > 0
        ? Number(explicitDur)
        : spanDur;
      const replaceMode = String(d.replace_mode ?? d.replaceMode ?? "mute_original").trim().toLowerCase();
      return {
        audio: d.audio,
        startSec,
        ...(durationSec != null ? { durationSec } : {}),
        volume: Number.isFinite(Number(d.volume)) ? Number(d.volume) : 1.0,
        replaceMode: ["mute_original", "duck_original", "mix"].includes(replaceMode) ? replaceMode : "mute_original",
        ...(segRef ? { segment: segRef, anchor } : {}),
      };
    });

  const bgmAudio = Array.isArray(inputs.bgm_audio) ? inputs.bgm_audio[0] : (inputs.bgm_audio || null);
  if (bgmAudio && formatPreset.allowBackgroundMusic === false) {
    throw new Error(
      "短剧工坊默认禁止混入背景音乐/配乐（bgm_audio），仅允许保留必要的对白原声与 sfx_tracks 音效；如确需例外，请在剧集或分集显式设置 format_overrides: {\"allowBackgroundMusic\": true}。",
    );
  }
  const keepOriginalAudio = typeof inputs.keep_original_audio === "boolean" ? inputs.keep_original_audio : undefined;
  const originalVolume = inputs.original_volume != null && Number.isFinite(Number(inputs.original_volume))
    ? Number(inputs.original_volume)
    : undefined;
  const bgmVolume = inputs.bgm_volume != null && Number.isFinite(Number(inputs.bgm_volume))
    ? Number(inputs.bgm_volume)
    : undefined;
  const ALLOWED_ROOM_TONES = new Set(["none", "quiet_room", "night_exterior", "tension_drone"]);
  const rawRoomTone = typeof inputs.room_tone === "string" ? inputs.room_tone.trim().toLowerCase() : "";
  if (rawRoomTone && !ALLOWED_ROOM_TONES.has(rawRoomTone)) {
    throw new Error(`INVALID_ROOM_TONE: room_tone 仅支持 none/quiet_room/night_exterior/tension_drone，收到 ${rawRoomTone}`);
  }
  const hasVerifiedExternalAudio = planSegments.some((seg) => seg && seg.audioMode === "external" && seg.audioTicket);
  const roomTone = rawRoomTone
    || (hasVerifiedExternalAudio && !bgmAudio && keepOriginalAudio !== false ? "quiet_room" : "none");
  const hasClippingRisk = segments.some((segId) => {
    const seg = target.segments?.[segId];
    return Boolean(seg?.qc?.audio?.clippingRisk === true || seg?.qc?.clippingRisk === true);
  });
  const autoAudioLimiterReason = (typeof inputs.audio_limiter !== "boolean" && hasClippingRisk)
    ? "检测到分段存在音频削波风险，已自动启用 -1.0 dB 防削波限幅"
    : null;
  const audioLimiter = typeof inputs.audio_limiter === "boolean"
    ? inputs.audio_limiter
    : ((hasClippingRisk || bgmAudio || (roomTone && roomTone !== "none") || normalizedSfx.length > 0 || normalizedDub.length > 0 || normalizedOverlays.length > 0 || normalizedFx.length > 0 || autoJCutSec > 0) ? true : undefined);

  const rawReviewGate = typeof inputs.review_gate === "string" ? inputs.review_gate.trim().toLowerCase() : "";
  if (rawReviewGate && rawReviewGate !== "none" && rawReviewGate !== "agent_auto" && rawReviewGate !== "full") {
    throw new Error("review_gate 只接受 none、agent_auto 或 full");
  }
  const reviewGate = rawReviewGate || (inputs.require_reviewed === true ? "full" : "none");
  const unreviewedSegments = segments.filter((segId) => {
    const status = resolveSegmentReviewStatus(target.segments?.[segId]);
    return status !== "passed" && status !== "agent_passed";
  });
  const pendingHumanAudioSegments = segments.filter(
    (segId) => resolveSegmentReviewStatus(target.segments?.[segId]) === "agent_passed",
  );
  const notFullyReviewedSegments = [...unreviewedSegments, ...pendingHumanAudioSegments];
  if (reviewGate === "full" && notFullyReviewedSegments.length > 0) {
    const gateLabel = inputs.require_reviewed === true ? "require_reviewed=true" : "review_gate=full";
    const details = [];
    if (unreviewedSegments.length > 0) {
      details.push(`未审片分段 ${unreviewedSegments.join("、")}`);
    }
    if (pendingHumanAudioSegments.length > 0) {
      details.push(`仅通过 Agent 自动核验、待人工实听签收分段 ${pendingHumanAudioSegments.join("、")}`);
    }
    throw new Error(
      `合片拦截（${gateLabel}）：${details.join("；")}；请完成 review_segment（人工实听签收传 review_scope="human_audio"），或若无需人工实听可改为 review_gate="agent_auto"。`,
    );
  }
  if (reviewGate === "agent_auto" && unreviewedSegments.length > 0) {
    throw new Error(
      `合片拦截（review_gate=agent_auto）：分段 ${unreviewedSegments.join("、")} 尚未完成 Agent 审片核验；请先调用 review_segment(review_verdict="pass", review_scope="agent_auto")。`,
    );
  }
  const warningParts = [];
  if (unreviewedSegments.length > 0) {
    warningParts.push(`包含 ${unreviewedSegments.length} 个未审片分段（${unreviewedSegments.join("、")}）`);
  }
  if (pendingHumanAudioSegments.length > 0) {
    warningParts.push(`包含 ${pendingHumanAudioSegments.length} 个仅通过 Agent 核验、待可选人工实听的分段（${pendingHumanAudioSegments.join("、")}）`);
  }
  const reviewWarning = warningParts.length > 0
    ? `提示：本次合片${warningParts.join("，")}，建议按需调用 review_segment 核验。`
    : null;

  const exportPlanBase = {
    kind: "episode-video",
    title: target.label || episodeLabel(series, episodeNo),
    segments: planSegments.map(seg => ({ ...seg, ...(seg.keepOriginalAudio ? { keepOriginalAudio: true } : {}) })),
    ...(normalizedOverlays.length ? { overlays: normalizedOverlays } : {}),
    ...(normalizedFx.length ? { fxEvents: normalizedFx.map(({ type, startSec, durationSec, intensity }) => ({ type, startSec, durationSec, intensity })) } : {}),
    ...(keepOriginalAudio !== undefined ? { keepOriginalAudio } : {}),
    ...(originalVolume !== undefined ? { originalVolume } : {}),
    ...(bgmAudio ? { bgmAudio } : {}),
    ...(bgmVolume !== undefined ? { bgmVolume } : {}),
    ...(normalizedSfx.length ? { sfxTracks: normalizedSfx.map(({ audio, startSec, volume }) => ({ audio, startSec, volume })) } : {}),
    ...(normalizedDub.length ? { dubTracks: normalizedDub.map(({ audio, startSec, durationSec, volume, replaceMode }) => ({ audio, startSec, ...(durationSec != null ? { durationSec } : {}), volume, replaceMode })) } : {}),
    ...(audioLimiter !== undefined ? { audioLimiter } : {}),
    ...(roomTone && roomTone !== "none" ? { roomTone } : {}),
  };

  return {
    series,
    episodeNo,
    key,
    storeKey,
    revision,
    segments,
    allowPartial,
    skippedSegments,
    totalRegisteredSegments,
    editingPlanImport,
    warnings,
    reviewGate,
    unreviewedSegments,
    pendingHumanAudioSegments,
    reviewWarning,
    autoAudioLimiterReason,
    normalizedSfx,
    normalizedFx,
    normalizedDub,
    exportPlanBase,
  };
}

export async function exportEditingPlan({ framework, inputs, log }) {
  const prep = await prepareEpisodeAssembly({ framework, inputs, log });
  const exportPlan = {
    ...prep.exportPlanBase,
    planOnly: true,
    emitEditingPlan: true,
    emitOtio: inputs.emit_otio !== false,
  };

  const result = await framework.localExport.writePlan(exportPlan);

  const current = await loadDoc(framework, prep.storeKey, () => createEmptyEpisode(prep.series, prep.episodeNo));
  if (current.revision !== prep.revision) {
    throw new Error("导出剪辑工程期间工程账发生变化，请按当前选片重新导出");
  }

  Object.assign(current.value, {
    lastEditingPlanAt: new Date().toISOString(),
    lastEditingPlan: result.editingPlan,
  });
  await framework.store.set(prep.storeKey, current.value, { expectedRevision: prep.revision });
  await syncSummary(framework, current.value, log);

  log("info", "零渲染剪辑工程导出完成", { episodeKey: prep.key, segments: prep.segments, mode: "editing_plan_only" });
  return {
    outputs: {
      action: "export_editing_plan",
      episodeKey: prep.key,
      segments: prep.segments,
      mode: "editing_plan_only",
      editingPlan: result.editingPlan,
      ...(result.editingPlan?.otio ? { otio: result.editingPlan.otio } : {}),
      ...(prep.editingPlanImport ? { editingPlanImport: prep.editingPlanImport } : {}),
      ...(prep.warnings.length ? { warnings: prep.warnings } : {}),
      ...(prep.allowPartial ? {
        isPartial: prep.skippedSegments.length > 0,
        skippedSegments: prep.skippedSegments,
        completedCount: prep.segments.length,
        totalCount: prep.totalRegisteredSegments || prep.segments.length,
      } : {}),
      reviewGate: prep.reviewGate,
      unreviewedSegments: prep.unreviewedSegments,
      pendingHumanAudioSegments: prep.pendingHumanAudioSegments,
      ...(prep.reviewWarning ? { reviewWarning: prep.reviewWarning } : {}),
    },
  };
}

export async function rebuildEpisode({ framework, inputs, log }) {
  const exportBackend = inputs.export_backend == null || inputs.export_backend === "" ? "concat" : inputs.export_backend;
  if (exportBackend !== "ffmpeg" && exportBackend !== "concat") {
    throw new Error("export_backend 只接受 ffmpeg 或 concat（留空默认 concat）");
  }
  const prep = await prepareEpisodeAssembly({ framework, inputs, log });
  const emitOtio = inputs.emit_otio === true;
  const emitEditingPlan = inputs.emit_editing_plan === true || emitOtio;

  const exportPlan = {
    ...prep.exportPlanBase,
    ...(emitEditingPlan ? { emitEditingPlan: true } : {}),
    ...(emitOtio ? { emitOtio: true } : {}),
    ...(exportBackend === "ffmpeg" ? { exportBackend } : { exportBackend, exportBackendFallback: inputs.export_backend_fallback !== false }),
  };

  const result = await framework.localExport.writePlan(exportPlan);

  const current = await loadDoc(framework, prep.storeKey, () => createEmptyEpisode(prep.series, prep.episodeNo));
  if (current.revision !== prep.revision) {
    throw new Error("拼片期间工程账发生变化，请按当前选片重新拼接");
  }

  Object.assign(current.value, {
    mergedAt: new Date().toISOString(),
    mergedFile: result.url,
    mergedSegments: prep.segments,
    ...(result.qc ? { mergedQc: result.qc } : {}),
  });
  await framework.store.set(prep.storeKey, current.value, { expectedRevision: prep.revision });
  await syncSummary(framework, current.value, log);

  log("info", "整集拼片完成", { episodeKey: prep.key, segments: prep.segments, mode: result.mode || "concat_copy" });
  return {
    outputs: {
      action: "rebuild_episode",
      episodeKey: prep.key,
      file: result.url,
      result: [result.url],
      segments: prep.segments,
      ...(prep.editingPlanImport ? { editingPlanImport: prep.editingPlanImport } : {}),
      ...(prep.warnings.length ? { warnings: prep.warnings } : {}),
      ...(prep.allowPartial ? {
        isPartial: prep.skippedSegments.length > 0,
        skippedSegments: prep.skippedSegments,
        completedCount: prep.segments.length,
        totalCount: prep.totalRegisteredSegments || prep.segments.length,
      } : {}),
      reviewGate: prep.reviewGate,
      unreviewedSegments: prep.unreviewedSegments,
      pendingHumanAudioSegments: prep.pendingHumanAudioSegments,
      ...(prep.reviewWarning ? { reviewWarning: prep.reviewWarning } : {}),
      ...(prep.autoAudioLimiterReason ? { autoAudioLimiterReason: prep.autoAudioLimiterReason } : {}),
      ...(result.mode ? { mode: result.mode } : {}),
      ...(result.durationSec != null ? { durationSec: result.durationSec } : {}),
      ...(result.overlayCount != null ? { overlayCount: result.overlayCount } : {}),
      ...(result.hasBgm != null ? { hasBgm: result.hasBgm } : {}),
      ...(result.sfxCount != null ? { sfxCount: result.sfxCount } : {}),
      ...(result.sfxSources ? { sfxSources: result.sfxSources } : {}),
      ...(result.bgmSource ? { bgmSource: result.bgmSource } : {}),
      ...(result.clipAudio ? { clipAudio: result.clipAudio } : {}),
      ...(result.fxCount != null ? { fxCount: result.fxCount } : {}),
      ...(result.dubCount != null ? { dubCount: result.dubCount } : {}),
      ...(prep.normalizedSfx.length ? { sfxTimeline: prep.normalizedSfx.map(({ startSec, volume, segment, anchor }) => ({ startSec, volume, ...(segment ? { segment, anchor } : {}) })) } : {}),
      ...(prep.normalizedFx.length ? { fxTimeline: prep.normalizedFx.map(({ type, startSec, durationSec, intensity, segment, anchor }) => ({ type, startSec, durationSec, intensity, ...(segment ? { segment, anchor } : {}) })) } : {}),
      ...(prep.normalizedDub.length ? { dubTimeline: prep.normalizedDub.map(({ startSec, durationSec, volume, replaceMode, segment, anchor }) => ({ startSec, ...(durationSec != null ? { durationSec } : {}), volume, replaceMode, ...(segment ? { segment, anchor } : {}) })) } : {}),
      ...(result.audioLimiter != null ? { audioLimiter: result.audioLimiter } : {}),
      ...(result.effectiveJCutSec != null ? { effectiveJCutSec: result.effectiveJCutSec } : {}),
      ...(result.effectiveLCutSec != null ? { effectiveLCutSec: result.effectiveLCutSec } : {}),
      ...(result.qc ? { qc: result.qc } : {}),
      ...(result.editingPlan ? { editingPlan: result.editingPlan } : {}),
      ...(result.editingPlan?.otio ? { otio: result.editingPlan.otio } : {}),
      ...(result.exportBackend ? { exportBackend: result.exportBackend } : {}),
      ...(result.editResult ? { editResult: result.editResult } : {}),
      ...(result.fallbackReason ? { fallbackReason: result.fallbackReason } : {}),
    },
  };
}
