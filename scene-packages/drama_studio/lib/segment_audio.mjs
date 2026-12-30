import { matchSpeakerToIndexedRef } from "./format_standards.mjs";
import { runBoundScene } from "./sdk.mjs";

export function rejectAutomaticSfx(inputs) {
  if (inputs.sfx_tracks != null && (!Array.isArray(inputs.sfx_tracks) || inputs.sfx_tracks.length > 100)) {
    throw new Error("INVALID_SFX_TRACKS: 用户 SFX 需要数组，最多 100 条");
  }
  const tracks = inputs.sfx_tracks || [];
  if (inputs.generate_sfx === true || ["auto", "generate", "native"].includes(inputs.sfx_mode)
      || tracks.some(t => t?.generate === true || (!t?.audio && (t?.prompt || t?.text)))) {
    throw new Error("AUTO_SFX_UNSUPPORTED: 无独立 SFX provider，不支持自动生成 SFX；仅支持明确用户提供的音效素材");
  }
  if (tracks.some(t => !t || typeof t !== "object" || !t.audio)) {
    throw new Error("INVALID_SFX_TRACKS: 每条用户 SFX 需要明确音频素材");
  }
}

export function audioMode(inputs, entries) {
  rejectAutomaticSfx(inputs);
  const mode = inputs.audio_mode ?? "external";
  if (!["external", "silent", "script", "native"].includes(mode)) throw new Error("INVALID_AUDIO_MODE: 仅支持 external/silent/script/native");
  if (mode === "silent" && entries.length) throw new Error("SILENT_WITH_DIALOGUE: silent 仅允许空对白");
  const policy = inputs.long_audio_policy ?? "reject";
  if (!["reject", "atempo"].includes(policy)) throw new Error("INVALID_AUDIO_POLICY: 长轨仅支持 reject 或显式 atempo");
  return mode;
}

export function frameDuration(seconds) {
  return (5 + Math.ceil((Math.ceil(Math.max(1, seconds) * 24) - 5) / 17) * 17) / 24;
}

export function recommendedSecondsForAudio(audioDurationSec, { padSec = 0.4, leadInSec = 0, minSeconds = 1, maxSeconds = 30 } = {}) {
  const safeAudio = Number.isFinite(Number(audioDurationSec)) ? Math.max(0, Number(audioDurationSec)) : 0;
  const safePad = Number.isFinite(Number(padSec)) ? Math.max(0, Number(padSec)) : 0.4;
  const safeLeadIn = Number.isFinite(Number(leadInSec)) ? Math.max(0, Math.min(1.5, Number(leadInSec))) : 0;
  const safeMin = Math.max(1, Math.round(Number(minSeconds) || 1));
  const safeMax = Math.max(safeMin, Math.round(Number(maxSeconds) || 30));
  const requiredSeconds = safeLeadIn + safeAudio + safePad;
  for (let s = safeMin; s <= safeMax; s += 1) {
    const fd = frameDuration(s);
    if (fd >= requiredSeconds) {
      return {
        targetSeconds: s,
        frameDurationSec: fd,
        requiredSeconds: Math.round(requiredSeconds * 1000) / 1000,
        overflow: false,
      };
    }
  }
  return {
    targetSeconds: safeMax,
    frameDurationSec: frameDuration(safeMax),
    requiredSeconds: Math.round(requiredSeconds * 1000) / 1000,
    overflow: true,
  };
}

export function dialogueLineKey(speaker, line) {
  return JSON.stringify([String(speaker || "").trim(), String(line || "").trim()]);
}

export function matchLockedVoiceLines(entries, lockedVoiceLines) {
  if (!Array.isArray(lockedVoiceLines) || !lockedVoiceLines.length) {
    return { matched: false, tracks: [], totalDurationSec: null, reason: "no_locked_voice_lines" };
  }
  if (!Array.isArray(entries) || lockedVoiceLines.length !== entries.length) {
    return { matched: false, tracks: [], totalDurationSec: null, reason: "dialogue_count_mismatch" };
  }
  const tracks = [];
  let allHaveDuration = true;
  let totalDuration = 0;
  for (let idx = 0; idx < entries.length; idx += 1) {
    const entry = entries[idx];
    const locked = lockedVoiceLines[idx];
    if (!locked || typeof locked !== "object" || Array.isArray(locked)) {
      return { matched: false, tracks: [], totalDurationSec: null, reason: "invalid_locked_voice_entry" };
    }
    const expectedKey = dialogueLineKey(entry?.speaker, entry?.line);
    const lockedKey = dialogueLineKey(locked.speaker, locked.line);
    if (expectedKey !== lockedKey) {
      return { matched: false, tracks: [], totalDurationSec: null, reason: "dialogue_text_mismatch" };
    }
    const audio = typeof locked.audio === "string" ? locked.audio.trim() : "";
    const runId = typeof locked.runId === "string" ? locked.runId.trim() : "";
    if (!audio || !runId) {
      return { matched: false, tracks: [], totalDurationSec: null, reason: "missing_audio_or_run_id" };
    }
    const dur = Number(locked.durationSec);
    if (Number.isFinite(dur) && dur > 0) {
      totalDuration += dur;
    } else {
      allHaveDuration = false;
    }
    tracks.push({
      audio,
      runId,
      speaker: String(entry.speaker || ""),
      line: String(entry.line || ""),
      ...(Number.isFinite(dur) && dur > 0 ? { durationSec: dur } : {}),
    });
  }
  return {
    matched: true,
    tracks,
    totalDurationSec: allHaveDuration ? Math.round(totalDuration * 1000000) / 1000000 : null,
    reason: null,
  };
}

export async function probeDialogueTracks({ framework, tracks, trackGapSec = 0, signal }) {
  checkAbort(signal);
  const gap = Number.isFinite(Number(trackGapSec)) ? Math.max(0, Math.min(2, Number(trackGapSec))) : 0;
  const result = await framework.localExport.writePlan({
    kind: "segment-audio",
    phase: "probe",
    tracks,
    trackGapSec: gap,
  });
  checkAbort(signal);
  if (!result || !Array.isArray(result.tracks)) {
    throw new Error("DIALOGUE_PROBE_FAILED: host 未返回实测音轨时长");
  }
  return result;
}

export function silentH3Prompt(prompt, { stripDialogue = false, forcedAudio = false } = {}) {
  let text = String(prompt)
    .replace(/<Audio\s*\d*\s*>/gi, "")
    .replace(/match reference audio voice timbres to speaking subjects[;.]?/gi, "")
    .replace(/character\/scene\/voice reference conditioning/gi, "character/scene reference conditioning")
    .replace(/^overall_soundscape:.*$/gm, "overall_soundscape: N/A; silent visual track, external audio.cpp dialogue added in post-production.")
    .replace(/^non_diegetic_music:.*$/gm, "non_diegetic_music: N/A");
  if (forcedAudio) {
    return text.trim() + "\n\n【声驱口型拍摄】本段已传入 audio.cpp 真实完整对白音轨（forced audio）；开头静音段先自然入画、眼神落定并保持闭唇微息，角色须严格随输入音轨的起止、重音与停顿自然开口吐字、停顿换气并在句末静音段自然闭合嘴唇，保持自然神态与肢体表演，不额外生成背景音乐或无关音效。";
  }
  if (stripDialogue) {
    text = text
      .replace(/(?:<Subject\s+\d+>\s+|[^\s.,;!?()[\]]{1,24}\s+)?\(S\d+\)\s+says\b[^:<]*:\s*<d\b[^>]*>[\s\S]*?<\/d>/gi, "")
      .replace(/<d\b[^>]*>[\s\S]*?<\/d>/gi, "")
      .replace(/[ \t]{2,}/g, " ")
      .replace(/\s+\./g, ".")
      .trim();
    return text + "\n\n【外轨无声拍摄】H3 只生成无声画面与自然神态/肢体表演，严禁输出对白标签或台词文本，严禁让角色刻意大张嘴念台词；完整对白由 audio.cpp 后期外轨提供。";
  }
  return text + "\n\n【外轨无声拍摄】H3 只生成无声画面与对白口型表演，不生成对白、音乐或音效；完整对白由 audio.cpp 后期外轨提供。";
}

function checkAbort(signal) {
  if (signal?.aborted) throw new Error("RUN_CANCELLED: 本次分段已取消");
}

export function dialogueVoiceBindings(entries, voiceEntries) {
  return entries.map(entry => {
    const explicit = entry.audio_index ? voiceEntries[entry.audio_index - 1] : null;
    const matched = explicit || matchSpeakerToIndexedRef(entry.speaker, voiceEntries)?.entry;
    const referenceText = String(matched?.voiceSampleText || matched?.ref?.voiceSampleText || "").trim().slice(0, 120);
    return { speaker: entry.speaker || "", line: entry.line,
      mode: matched?.ref ? "voice_clone" : "voice_design", reference: matched?.ref ?? null, referenceText };
  });
}

export async function prepareDialogue({
  framework, inputs, entries, voiceEntries, duration, title, signal,
  reusedTracks = null, trackGapSec = 0, leadInSec = 0,
  allowAutoExpand = false, padSec = 0.25, maxExpandSec = 30,
}) {
  checkAbort(signal);
  const canReuse = Array.isArray(reusedTracks) && entries.length > 0 && reusedTracks.length === entries.length;
  const tracks = [];
  let reusedCount = 0;
  let generatedCount = 0;
  if (canReuse) {
    for (let index = 0; index < entries.length; index += 1) {
      checkAbort(signal);
      const entry = entries[index];
      const reused = reusedTracks[index];
      tracks.push({
        audio: reused.audio,
        runId: reused.runId,
        speaker: entry.speaker || "",
        line: entry.line,
      });
      reusedCount += 1;
    }
  } else {
    const bindings = dialogueVoiceBindings(entries, voiceEntries);
    for (const [index, entry] of entries.entries()) {
      checkAbort(signal);
      const ref = bindings[index].reference;
      const referenceText = bindings[index].referenceText || "";
      const actingInstruct = String(entry.instruct || entry.emotion || "").trim().slice(0, 160);
      const voice = await runBoundScene(framework, { scene: "voice", title: `${title} ${entry.speaker || "对白"}`, signal,
        inputValues: { text: entry.line, mode: ref ? "voice_clone" : "voice_design",
          ...(ref
            ? {
                reference_audio: [ref],
                ...(referenceText ? { reference_text: referenceText } : {}),
                ...(actingInstruct ? { instruct: actingInstruct } : {}),
              }
            : { voice_description: entry.voice_desc || `${entry.speaker || "角色"}，清晰自然，${entry.emotion || "情绪克制"}` }) } });
      checkAbort(signal);
      if (!voice.audios?.length) throw new Error("DIALOGUE_AUDIO_MISSING: audio.cpp 子 run 未返回完整台词 WAV");
      tracks.push({ audio: voice.audios[0], runId: voice.runId, speaker: entry.speaker || "", line: entry.line });
      generatedCount += 1;
    }
  }
  const sfxTracks = (inputs.sfx_tracks || []).map(t => ({ audio: t.audio,
    startSec: Number(t.start_sec ?? t.startSec ?? 0), volume: Number(t.volume ?? 0.85),
    ...(t.source !== undefined ? { source: t.source } : {}) }));
  const gap = Number.isFinite(Number(trackGapSec)) ? Math.max(0, Math.min(2, Number(trackGapSec))) : 0;
  const safeLeadIn = Number.isFinite(Number(leadInSec)) ? Math.max(0, Math.min(1.5, Number(leadInSec))) : 0;
  const buildPlan = (targetSec) => ({
    kind: "segment-audio", phase: "prepare", tracks, sfxTracks,
    targetDurationSec: targetSec, longAudioPolicy: inputs.long_audio_policy ?? "reject", title,
    ...(gap > 0 ? { trackGapSec: gap } : {}),
    ...(safeLeadIn > 0 ? { leadInSec: safeLeadIn } : {}),
  });
  let prepared;
  let autoExpandedFromSec = null;
  let autoExpandedToSec = null;
  try {
    prepared = await framework.localExport.writePlan(buildPlan(duration));
  } catch (err) {
    const msg = String(err?.message ?? err ?? "");
    const canExpand = allowAutoExpand
      && tracks.length > 0
      && (inputs.long_audio_policy ?? "reject") !== "atempo"
      && msg.includes("DIALOGUE_AUDIO_TOO_LONG");
    if (!canExpand) throw err;
    const probed = await probeDialogueTracks({ framework, tracks, trackGapSec: gap, signal });
    const expanded = recommendedSecondsForAudio(probed.totalDurationSec, {
      padSec,
      leadInSec: safeLeadIn,
      maxSeconds: maxExpandSec,
    });
    const expandedFrameSec = frameDuration(expanded.targetSeconds);
    if (expandedFrameSec <= duration || expanded.targetSeconds > maxExpandSec) throw err;
    prepared = await framework.localExport.writePlan(buildPlan(expandedFrameSec));
    autoExpandedFromSec = duration;
    autoExpandedToSec = expanded.targetSeconds;
  }
  if (signal?.aborted) {
    if (prepared?.ticket) {
      await framework.localExport.writePlan({ kind: "segment-audio", phase: "cleanup", ticket: prepared.ticket });
    }
    checkAbort(signal);
  }
  if (!prepared?.ticket) throw new Error("DIALOGUE_AUDIO_MISSING: host 未返回音轨票据，禁止 H3 调用");
  return {
    ...prepared,
    voiceReused: canReuse,
    reusedCount,
    generatedCount,
    ...(autoExpandedToSec != null ? { autoExpandedFromSec, autoExpandedToSec } : {}),
  };
}

export async function mixDialogue({ framework, prepared, clips, title, signal }) {
  checkAbort(signal);
  const result = await framework.localExport.writePlan({ kind: "segment-audio", phase: "mix", ticket: prepared.ticket, clips, title });
  checkAbort(signal);
  if (!result?.file || result.audioReceipt?.rawAudioStreamCount !== 0) throw new Error("AUDIO_MIX_UNVERIFIED: host 未证实 H3 raw 无声或成片缺失");
  return result;
}
