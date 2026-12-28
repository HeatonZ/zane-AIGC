import { matchSpeakerToIndexedRef, normalizeDialogueEntries } from "../format_standards.mjs";
import { runBoundScene, saveMediaAsset } from "../sdk.mjs";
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
  if (!references.length && character?.ref?.voiceRef) {
    references = [character.ref.voiceRef];
  }
  if (!references.length) {
    const voiceHit = matchSpeakerToIndexedRef(speaker, voiceIndex);
    if (voiceHit?.entry?.ref) references = [voiceHit.entry.ref];
  }

  let mode = overrides.mode || (references.length ? "voice_clone" : "voice_design");
  if (mode === "voice_clone" && !references.length) mode = "voice_design";
  const voiceDescription = overrides.voice_description
    || String(character?.ref?.voiceNote || "").trim()
    || `${characterName}，清晰自然，情绪克制`;

  return {
    inputValues: {
      text,
      mode,
      ...(mode === "voice_clone"
        ? { reference_audio: references }
        : { voice_description: voiceDescription }),
    },
    mode,
    characters: character ? [character.name] : [],
  };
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
