import { matchSpeakerToIndexedRef, normalizeDialogueEntries } from "../format_standards.mjs";
import { runBoundScene, saveMediaAsset } from "../sdk.mjs";
import { probeDialogueTracks, recommendedSecondsForAudio } from "../segment_audio.mjs";
import {
  createEmptyEpisode,
  createEmptySeries,
  episodeKey,
  episodeLabel,
  episodeStoreKey,
  loadDoc,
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

const CHARACTER_ASSET_SUFFIX_RE = /(?:[·・\-—_]\s*(?:定妆四视图设定页|四视图设定页|三视图设定页|定妆三视图设定页|定妆设定页|定妆四视图|定妆三视图|四视图|三视图|定妆照|设定页|设定图|母图))$/;

function parseVoiceTracks(raw) {
  if (raw == null || raw === "") return null;
  let parsed = raw;
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (!trimmed) return null;
    try {
      parsed = JSON.parse(trimmed);
    } catch {
      throw new Error("voice_tracks 必须为合法 JSON 数组");
    }
  }
  if (!Array.isArray(parsed)) throw new Error("voice_tracks 必须为数组");
  return parsed;
}

function stripCharacterAssetSuffix(raw) {
  return String(raw || "").trim().replace(CHARACTER_ASSET_SUFFIX_RE, "").trim();
}

function characterDisplayName(ref, series = "") {
  let raw = typeof ref === "object"
    ? String(ref?.assetName || ref?.name || ref?.label || "").trim()
    : String(ref || "").trim();
  if (series && raw.startsWith(`${series}-`)) raw = raw.slice(series.length + 1);
  return stripCharacterAssetSuffix(raw) || raw;
}

function voiceRefDisplayName(ref) {
  if (typeof ref === "string") {
    const base = ref.split(/[\\/]/).pop() || ref;
    return base.replace(/[?#].*$/, "").replace(/\.[a-z0-9]{2,5}$/i, "").trim();
  }
  if (ref && typeof ref === "object") {
    return String(ref.assetName || ref.name || ref.label || ref.title || "").trim();
  }
  return "";
}

function referenceList(raw) {
  if (raw == null || raw === "") return [];
  return (Array.isArray(raw) ? raw : [raw]).filter(Boolean);
}

function countTextLines(values) {
  return values.reduce(
    (total, value) => total + String(value || "").split(/\r?\n/).filter((line) => line.trim()).length,
    0,
  );
}

function textFingerprint(text) {
  const bytes = new TextEncoder().encode(String(text ?? ""));
  let h1 = 0x811c9dc5;
  let h2 = 0x9e3779b9;
  for (let i = 0; i < bytes.length; i++) {
    const b = bytes[i];
    h1 = Math.imul(h1 ^ b, 0x01000193) >>> 0;
    h2 = Math.imul(h2 ^ (b + i), 0x85ebca6b) >>> 0;
  }
  return h1.toString(16).padStart(8, "0") + h2.toString(16).padStart(8, "0");
}

function collectEpisodeDialogue(episodeDoc) {
  const bySpeaker = new Map();
  const segments = Object.values(episodeDoc?.segments || {})
    .filter((segment) => segment && typeof segment === "object");
  for (const segment of segments) {
    const source = Array.isArray(segment.dialogue_entries) && segment.dialogue_entries.length
      ? segment.dialogue_entries
      : (Array.isArray(segment.dialogue_lines) ? segment.dialogue_lines : []);
    if (!source.length) continue;
    const entries = normalizeDialogueEntries(
      source,
      [],
      Array.isArray(segment.speakers) ? segment.speakers : [],
    );
    for (const entry of entries) {
      const speaker = String(entry.speaker || "").trim();
      const line = String(entry.line || "").trim();
      if (!speaker || !line) continue;
      const record = bySpeaker.get(speaker) || { speaker, lines: [] };
      record.lines.push(line);
      bySpeaker.set(speaker, record);
    }
  }
  return bySpeaker;
}

function buildRequestedTracks(rawTracks, dialogueBySpeaker) {
  if (!rawTracks) return [...dialogueBySpeaker.values()];
  const merged = new Map();
  for (const item of rawTracks) {
    if (!item || typeof item !== "object" || Array.isArray(item)) {
      throw new Error("voice_tracks 每项必须为对象");
    }
    const speaker = String(item.speaker || item.character || item.role || "").trim();
    if (!speaker) throw new Error("voice_tracks 每项必须包含 speaker");
    const record = merged.get(speaker) || {
      speaker,
      explicitTexts: [],
      overrides: {},
    };
    const explicitText = String(item.text ?? item.line ?? "").trim();
    if (explicitText) record.explicitTexts.push(explicitText);
    const mode = String(item.mode || "").trim();
    if (mode) record.overrides.mode = mode;
    const references = referenceList(item.reference_audio);
    if (references.length) record.overrides.reference_audio = references;
    const voiceDescription = String(item.voice_description || "").trim();
    if (voiceDescription) record.overrides.voice_description = voiceDescription;
    const referenceText = String(item.reference_text || "").trim();
    if (referenceText) record.overrides.reference_text = referenceText;
    const instruct = String(item.instruct || "").trim();
    if (instruct) record.overrides.instruct = instruct;
    const emotion = String(item.emotion || "").trim();
    if (emotion) record.overrides.emotion = emotion;
    merged.set(speaker, record);
  }
  return [...merged.values()].map((record) => ({
    speaker: record.speaker,
    lines: record.explicitTexts.length
      ? record.explicitTexts
      : (dialogueBySpeaker.get(record.speaker)?.lines || []),
    overrides: record.overrides,
  }));
}

function buildCharacterIndex(characterAssets, series) {
  return (Array.isArray(characterAssets) ? characterAssets : [])
    .filter(Boolean)
    .map((ref) => ({ name: characterDisplayName(ref, series), ref }))
    .filter((entry) => entry.name);
}

function buildVoiceIndex(voiceRefs) {
  return (Array.isArray(voiceRefs) ? voiceRefs : [])
    .filter(Boolean)
    .map((ref) => ({ name: voiceRefDisplayName(ref), ref }))
    .filter((entry) => entry.name);
}

function resolveVoiceInput({ text, speaker, overrides, characterIndex, voiceIndex }) {
  const characterHit = matchSpeakerToIndexedRef(speaker, characterIndex);
  const character = characterHit?.entry || null;
  const characterName = character?.name || speaker;
  let references = overrides.reference_audio || [];
  let voiceHit = null;
  if (!references.length && character?.ref?.voiceRef) {
    references = [character.ref.voiceRef];
  }
  if (!references.length) {
    voiceHit = matchSpeakerToIndexedRef(speaker, voiceIndex);
    if (voiceHit?.entry?.ref) references = [voiceHit.entry.ref];
  }

  let mode = overrides.mode || (references.length ? "voice_clone" : "voice_design");
  if (mode === "voice_clone" && !references.length) mode = "voice_design";
  const voiceDescription = overrides.voice_description
    || String(character?.ref?.voiceNote || "").trim()
    || `${characterName}，清晰自然，情绪克制`;
  const referenceText = mode === "voice_clone"
    ? String(
        overrides.reference_text
        || character?.ref?.voiceSampleText
        || voiceHit?.entry?.ref?.voiceSampleText
        || "",
      ).trim().slice(0, 120)
    : "";
  const actingInstruct = mode === "voice_clone"
    ? String(overrides.instruct || overrides.emotion || "").trim().slice(0, 160)
    : "";

  return {
    inputValues: {
      text,
      mode,
      ...(mode === "voice_clone"
        ? {
            reference_audio: references,
            ...(referenceText ? { reference_text: referenceText } : {}),
            ...(actingInstruct ? { instruct: actingInstruct } : {}),
          }
        : { voice_description: voiceDescription }),
    },
    mode,
    characters: character ? [character.name] : [],
  };
}

function parseSegmentFilter(raw) {
  if (raw == null || raw === "") return null;
  let parsed = raw;
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (!trimmed) return null;
    if (trimmed.startsWith("[")) {
      try {
        parsed = JSON.parse(trimmed);
      } catch {
        throw new Error("segments 必须为合法 JSON 数组或逗号分隔段号");
      }
    } else {
      parsed = trimmed.split(/[,，\s]+/).filter(Boolean);
    }
  }
  if (!Array.isArray(parsed)) throw new Error("segments 必须为段号数组");
  const ids = parsed.map((item) => String(item || "").trim()).filter(Boolean);
  return ids.length ? new Set(ids) : null;
}

function clampNumber(raw, fallback, min, max) {
  if (raw === undefined || raw === null || raw === "") return fallback;
  const num = Number(raw);
  if (!Number.isFinite(num)) return fallback;
  return Math.max(min, Math.min(max, num));
}

function segmentDialogueEntries(segment) {
  if (!segment || typeof segment !== "object") return [];
  const source = Array.isArray(segment.dialogue_entries) && segment.dialogue_entries.length
    ? segment.dialogue_entries
    : (Array.isArray(segment.dialogue_lines) ? segment.dialogue_lines : []);
  if (!source.length) return [];
  return normalizeDialogueEntries(
    source,
    [],
    Array.isArray(segment.speakers) ? segment.speakers : [],
  ).filter((entry) => entry && typeof entry.line === "string" && entry.line.trim());
}

function lineVoiceFingerprint({ speaker, line, mode, inputValues }) {
  return textFingerprint(JSON.stringify([
    String(speaker || "").trim(),
    String(line || "").trim(),
    String(mode || ""),
    inputValues?.reference_audio ?? null,
    inputValues?.reference_text ?? null,
    inputValues?.instruct ?? null,
    inputValues?.voice_description ?? null,
  ]));
}

async function renderSegmentVoiceTracks({
  framework,
  inputs,
  log,
  signal,
  series,
  episodeNo,
  key,
  storeKey,
  episodeDoc,
  characterIndex,
  voiceIndex,
}) {
  const filter = parseSegmentFilter(inputs.segments);
  const padSec = clampNumber(inputs.pad_sec, 0.4, 0, 3);
  const leadInSec = clampNumber(inputs.voice_lead_in_sec ?? inputs.lead_in_sec, 0.25, 0, 1.5);
  const trackGapSec = clampNumber(inputs.track_gap_sec, 0, 0, 2);
  const applyRecommended = inputs.apply_recommended_duration !== false;
  const force = inputs.force === true;

  const orderedSegIds = orderedSegmentIds(episodeDoc.segments || {}).filter((segId) => !filter || filter.has(segId));
  const targetSegments = orderedSegIds.filter((segId) => segmentDialogueEntries(episodeDoc.segments?.[segId]).length > 0);
  if (!targetSegments.length) {
    throw new Error("本集指定分段没有可生成预配音的角色台词");
  }

  const segmentResults = [];
  const updates = {};
  const failed = [];
  let totalAudioDurationSec = 0;

  for (const segId of targetSegments) {
    if (signal?.aborted) {
      const cancelled = new Error("RUN_CANCELLED: 本次分段预配音已取消");
      cancelled.code = "RUN_CANCELLED";
      throw cancelled;
    }
    const seg = episodeDoc.segments?.[segId] || {};
    const entries = segmentDialogueEntries(seg);
    const cachedLines = Array.isArray(seg.voice_lines) ? seg.voice_lines : [];
    const preparedLines = [];
    let segFailed = false;

    for (let idx = 0; idx < entries.length; idx += 1) {
      if (signal?.aborted) {
        const cancelled = new Error("RUN_CANCELLED: 本次分段预配音已取消");
        cancelled.code = "RUN_CANCELLED";
        throw cancelled;
      }
      const entry = entries[idx];
      const speaker = String(entry.speaker || "").trim();
      const line = String(entry.line || "").trim();
      const overrides = {
        ...(entry.voice_desc ? { voice_description: entry.voice_desc } : {}),
        ...(entry.emotion ? { emotion: entry.emotion } : {}),
        ...(entry.instruct ? { instruct: entry.instruct } : {}),
      };
      const resolved = resolveVoiceInput({
        text: line,
        speaker,
        overrides,
        characterIndex,
        voiceIndex,
      });
      const fp = lineVoiceFingerprint({ speaker, line, mode: resolved.mode, inputValues: resolved.inputValues });
      const cached = cachedLines[idx];
      if (!force && cached && cached.fingerprint === fp && cached.audio && cached.runId) {
        preparedLines.push({
          speaker,
          line,
          runId: cached.runId,
          audio: cached.audio,
          ...(cached.assetRef ? { assetRef: cached.assetRef } : {}),
          mode: cached.mode || resolved.mode,
          fingerprint: fp,
          reused: true,
        });
        continue;
      }
      try {
        const voice = await runBoundScene(framework, {
          scene: "voice",
          inputValues: resolved.inputValues,
          title: `${series}-${episodeNo} ${segId} ${speaker || "对白"} #${idx + 1}`,
          signal,
        });
        const audio = voice.audios?.[0];
        if (!audio) throw new Error("VOICE_AUDIO_MISSING: audio.cpp voice 子 run 未返回 WAV");
        const assetRef = await saveMediaAsset(framework, {
          name: `${series}-${episodeNo}-${segId}-voice-${idx + 1}`,
          runId: voice.runId,
          outputKey: "audio_list",
          mediaIndex: 0,
          log,
        }).catch(() => null);
        preparedLines.push({
          speaker,
          line,
          runId: voice.runId,
          audio,
          ...(assetRef ? { assetRef } : {}),
          mode: resolved.mode,
          fingerprint: fp,
          reused: false,
        });
      } catch (error) {
        if (error?.code === "RUN_CANCELLED" || signal?.aborted) throw error;
        const message = String(error?.message ?? error).slice(0, 500);
        failed.push({ segment: segId, lineIndex: idx + 1, speaker, line, error: message });
        log?.("warn", "分段预配音单句失败", { series, episodeNo, segment: segId, lineIndex: idx + 1, speaker, error: message });
        segFailed = true;
        break;
      }
    }

    if (segFailed || preparedLines.length !== entries.length) continue;

    let probed;
    try {
      probed = await probeDialogueTracks({
        framework,
        tracks: preparedLines.map((item) => ({
          audio: item.audio,
          runId: item.runId,
          speaker: item.speaker,
          line: item.line,
        })),
        trackGapSec,
        signal,
      });
    } catch (error) {
      if (error?.code === "RUN_CANCELLED" || signal?.aborted) throw error;
      const message = String(error?.message ?? error).slice(0, 500);
      failed.push({ segment: segId, error: `probe 失败：${message}` });
      log?.("warn", "分段预配音实测时长失败", { series, episodeNo, segment: segId, error: message });
      continue;
    }

    const totalSec = Number(probed.totalDurationSec ?? 0);
    const totalSpeechEndSec = Number.isFinite(Number(probed.totalSpeechEndSec)) && Number(probed.totalSpeechEndSec) > 0
      ? Math.min(totalSec, Number(probed.totalSpeechEndSec))
      : totalSec;
    const rec = recommendedSecondsForAudio(totalSpeechEndSec, { padSec, leadInSec });
    const nowIso = new Date().toISOString();
    const persistedLines = preparedLines.map((item, idx) => {
      const probedItem = probed.tracks[idx] || {};
      const dur = Number(probedItem.durationSec ?? 0);
      const speechEnd = Number(probedItem.speechEndSec);
      return {
        speaker: item.speaker,
        line: item.line,
        runId: item.runId,
        audio: item.audio,
        ...(item.assetRef ? { assetRef: item.assetRef } : {}),
        mode: item.mode,
        fingerprint: item.fingerprint,
        durationSec: Math.round(dur * 1000000) / 1000000,
        ...(Number.isFinite(speechEnd) && speechEnd > 0 ? { speechEndSec: Math.round(speechEnd * 1000000) / 1000000 } : {}),
        at: nowIso,
      };
    });

    updates[segId] = {
      voice_lines: persistedLines,
      voice_duration_sec: Math.round(totalSec * 1000000) / 1000000,
      voice_speech_end_sec: Math.round(totalSpeechEndSec * 1000000) / 1000000,
      recommended_seconds: rec.targetSeconds,
      voice_pad_sec: padSec,
      voice_lead_in_sec: leadInSec,
      voice_track_gap_sec: trackGapSec,
      overflow: rec.overflow,
      at: nowIso,
    };
    totalAudioDurationSec += totalSec;
    segmentResults.push({
      segment: segId,
      lineCount: persistedLines.length,
      voiceDurationSec: Math.round(totalSec * 1000) / 1000,
      speechEndSec: Math.round(totalSpeechEndSec * 1000) / 1000,
      leadInSec,
      recommendedSeconds: rec.targetSeconds,
      frameDurationSec: Math.round(rec.frameDurationSec * 1000) / 1000,
      overflow: rec.overflow,
      appliedTargetSeconds: applyRecommended && seg.status !== "completed",
      reusedCount: preparedLines.filter((item) => item.reused).length,
      generatedCount: preparedLines.filter((item) => !item.reused).length,
      lines: persistedLines.map(({ fingerprint: _fp, ...line }) => line),
      ...(rec.overflow
        ? { warning: `本段配音总长 ${totalSec.toFixed(2)}s 超过单段上限 30s，建议拆分本段镜头后再出片。` }
        : {}),
    });
  }

  if (!segmentResults.length) {
    const error = new Error(
      `全部 ${failed.length} 个分段预配音均失败：`
      + failed.map((item) => `${item.segment}（${item.error}）`).join("；"),
    );
    error.code = "VOICE_TRACKS_ALL_FAILED";
    error.results = failed;
    throw error;
  }

  let cacheWarning = null;
  try {
    await updateDoc(
      framework,
      storeKey,
      () => createEmptyEpisode(series, episodeNo),
      (episode) => {
        if (!episode.segments || typeof episode.segments !== "object") episode.segments = {};
        for (const [segId, data] of Object.entries(updates)) {
          const rec = episode.segments[segId];
          if (!rec || typeof rec !== "object") continue;
          rec.voice_lines = data.voice_lines;
          rec.voice_duration_sec = data.voice_duration_sec;
          rec.voice_speech_end_sec = data.voice_speech_end_sec;
          rec.recommended_seconds = data.recommended_seconds;
          rec.voice_pad_sec = data.voice_pad_sec;
          rec.voice_lead_in_sec = data.voice_lead_in_sec;
          rec.voice_track_gap_sec = data.voice_track_gap_sec;
          if (applyRecommended && rec.status !== "completed") {
            rec.target_seconds = data.recommended_seconds;
          }
        }
        episode.updatedAt = new Date().toISOString();
      },
      log,
    );
  } catch (error) {
    cacheWarning = `分段预配音已生成，但未写入分集账本：${String(error?.message ?? error)}`;
    log?.("warn", "分段预配音账本写入失败", { series, episodeNo, error: cacheWarning });
  }

  const hasOverflow = segmentResults.some((item) => item.overflow);
  const payload = {
    action: "render_voice_tracks",
    granularity: "segment",
    series,
    episode: episodeLabel(series, episodeNo),
    episodeKey: key,
    segments: segmentResults,
    totalAudioDurationSec: Math.round(totalAudioDurationSec * 1000) / 1000,
    failed,
    ...(cacheWarning ? { cacheWarning } : {}),
    nextActionHint: failed.length
      ? "部分分段预配音失败，可传 segments=[\"s01\"] 仅重试失败分段；其余分段已锁定真实时长。"
      : hasOverflow
        ? "存在配音总长超过 30s 的分段，建议先拆段；其余分段可直接调用 render_animatic 做静态预演。"
        : "全部目标分段预配音已锁定真实时长并回写推荐 target_seconds；建议先调用 render_animatic 生成静态预演检查节奏与一致性，再调用 render_episode / produce_segment（会自动复用预配音，不再重配）。",
  };
  return { ...payload, outputs: payload };
}

export async function renderVoiceTracks({ framework, inputs, log, signal }) {
  const series = safeId(inputs.series, "剧名");
  const episodeNo = safeId(inputs.episode_no, "集号");
  const key = episodeKey(series, episodeNo);
  const storeKey = episodeStoreKey(series, episodeNo);

  const { value: episodeDoc } = await loadDoc(
    framework,
    storeKey,
    () => createEmptyEpisode(series, episodeNo),
  );
  if (!episodeDoc || episodeDoc.deleted) throw new Error("未找到该分集档案，请先新建这一集");
  const { value: seriesDoc } = await loadDoc(
    framework,
    seriesStoreKey(series),
    () => createEmptySeries(series),
  );
  const inherited = resolveInheritedContext(inputs, episodeDoc, seriesDoc);
  const characterIndex = buildCharacterIndex(inherited.character_assets, series);
  const voiceIndex = buildVoiceIndex(inherited.voice_reference_audio);

  const granularity = String(inputs.granularity || "speaker").trim().toLowerCase();
  if (!["speaker", "segment"].includes(granularity)) {
    throw new Error("granularity 仅支持 speaker 或 segment");
  }
  if (granularity === "segment") {
    return renderSegmentVoiceTracks({
      framework,
      inputs,
      log,
      signal,
      series,
      episodeNo,
      key,
      storeKey,
      episodeDoc,
      characterIndex,
      voiceIndex,
    });
  }

  const dialogueBySpeaker = collectEpisodeDialogue(episodeDoc);
  const requested = buildRequestedTracks(parseVoiceTracks(inputs.voice_tracks), dialogueBySpeaker);
  if (!requested.length) throw new Error("本集没有可生成整轨 TTS 的角色台词");

  const force = inputs.force === true;
  const tracks = [];
  const failed = [];
  for (const request of requested) {
    if (signal?.aborted) {
      const cancelled = new Error("RUN_CANCELLED: 本次批量整轨已取消");
      cancelled.code = "RUN_CANCELLED";
      throw cancelled;
    }
    const speaker = request.speaker;
    const text = request.lines.join("\n").trim();
    const lineCount = countTextLines(request.lines);
    if (!text) {
      failed.push({ speaker, lineCount: 0, error: "该角色没有可用台词" });
      log?.("warn", "角色整轨 TTS 跳过：没有台词", { series, episodeNo, speaker });
      continue;
    }

    const fingerprint = textFingerprint(text);
    const cached = episodeDoc.voice_tracks?.[speaker];
    if (!force && cached && cached.fingerprint === fingerprint && cached.runId && cached.audio) {
      tracks.push({
        speaker,
        runId: cached.runId,
        audio: cached.audio,
        ...(cached.assetRef ? { assetRef: cached.assetRef } : {}),
        lineCount,
        mode: cached.mode || "voice_clone",
        characters: Array.isArray(cached.characters) ? cached.characters : [],
        reused: true,
      });
      continue;
    }

    const resolved = resolveVoiceInput({
      text,
      speaker,
      overrides: request.overrides || {},
      characterIndex,
      voiceIndex,
    });
    try {
      const voice = await runBoundScene(framework, {
        scene: "voice",
        inputValues: resolved.inputValues,
        title: `${series}-${episodeNo} ${speaker} 整轨`,
        signal,
      });
      const audio = voice.audios?.[0];
      if (!audio) throw new Error("VOICE_AUDIO_MISSING: audio.cpp voice 子 run 未返回整轨 WAV");
      const assetRef = await saveMediaAsset(framework, {
        name: `${series}-${episodeNo}-${speaker}-voice`,
        runId: voice.runId,
        outputKey: "audio_list",
        mediaIndex: 0,
        log,
      });
      tracks.push({
        speaker,
        runId: voice.runId,
        audio,
        ...(assetRef ? { assetRef } : {}),
        lineCount,
        mode: resolved.mode,
        characters: resolved.characters,
        fingerprint,
        text,
      });
    } catch (error) {
      if (error?.code === "RUN_CANCELLED" || signal?.aborted) throw error;
      const message = String(error?.message ?? error).slice(0, 500);
      failed.push({ speaker, lineCount, error: message });
      log?.("warn", "角色整轨 TTS 失败，继续下一个角色", { series, episodeNo, speaker, error: message });
    }
  }

  if (!tracks.length) {
    const error = new Error(
      `全部 ${failed.length} 个角色整轨 TTS 均失败：`
      + failed.map((item) => `${item.speaker}（${item.error}）`).join("；"),
    );
    error.code = "VOICE_TRACKS_ALL_FAILED";
    error.results = failed;
    throw error;
  }

  let cacheWarning = null;
  const freshTracks = tracks.filter((track) => !track.reused);
  if (freshTracks.length) {
    try {
      await updateDoc(
        framework,
        storeKey,
        () => createEmptyEpisode(series, episodeNo),
        (episode) => {
          if (!episode.voice_tracks || typeof episode.voice_tracks !== "object" || Array.isArray(episode.voice_tracks)) {
            episode.voice_tracks = {};
          }
          for (const track of freshTracks) {
            episode.voice_tracks[track.speaker] = {
              speaker: track.speaker,
              fingerprint: track.fingerprint,
              runId: track.runId,
              audio: track.audio,
              ...(track.assetRef ? { assetRef: track.assetRef } : {}),
              lineCount: track.lineCount,
              mode: track.mode,
              characters: track.characters,
              at: new Date().toISOString(),
            };
          }
          episode.updatedAt = new Date().toISOString();
        },
        log,
      );
    } catch (error) {
      cacheWarning = `整轨已生成，但未写入分集账本：${String(error?.message ?? error)}`;
      log?.("warn", "角色整轨已生成，但缓存账本写入失败", { series, episodeNo, error: cacheWarning });
    }
  }

  const outputTracks = tracks.map(({ fingerprint, text: _text, ...track }) => track);
  return {
    outputs: {
      action: "render_voice_tracks",
      series,
      episode: episodeLabel(series, episodeNo),
      episodeKey: key,
      tracks: outputTracks,
      failed,
      ...(cacheWarning ? { cacheWarning } : {}),
      ...(failed.length
        ? { nextActionHint: "可传 voice_tracks 仅重试失败角色，例如 [{\"speaker\":\"角色名\",\"text\":\"...\"}]。" }
        : {}),
    },
  };
}
