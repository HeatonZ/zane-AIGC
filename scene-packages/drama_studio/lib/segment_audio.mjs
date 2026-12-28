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
  if (!["external", "silent", "script"].includes(mode)) throw new Error("INVALID_AUDIO_MODE: 仅支持 external/silent/script，无 native/generate 模式");
  if (mode === "silent" && entries.length) throw new Error("SILENT_WITH_DIALOGUE: silent 仅允许空对白");
  const policy = inputs.long_audio_policy ?? "reject";
  if (!["reject", "atempo"].includes(policy)) throw new Error("INVALID_AUDIO_POLICY: 长轨仅支持 reject 或显式 atempo");
  return mode;
}

export function frameDuration(seconds) {
  return (5 + Math.ceil((Math.ceil(Math.max(2, seconds) * 24) - 5) / 17) * 17) / 24;
}

export function silentH3Prompt(prompt) {
  return String(prompt)
    .replace(/<Audio\s*\d*\s*>/gi, "")
    .replace(/match reference audio voice timbres to speaking subjects[;.]?/gi, "")
    .replace(/character\/scene\/voice reference conditioning/gi, "character/scene reference conditioning")
    .replace(/^overall_soundscape:.*$/gm, "overall_soundscape: N/A; silent visual track, external audio.cpp dialogue added in post-production.")
    .replace(/^non_diegetic_music:.*$/gm, "non_diegetic_music: N/A")
    + "\n\n【外轨无声拍摄】H3 只生成无声画面与对白口型表演，不生成对白、音乐或音效；完整对白由 audio.cpp 后期外轨提供。";
}

function checkAbort(signal) {
  if (signal?.aborted) throw new Error("RUN_CANCELLED: 本次分段已取消");
}

export function dialogueVoiceBindings(entries, voiceEntries) {
  return entries.map(entry => {
    const explicit = entry.audio_index ? voiceEntries[entry.audio_index - 1] : null;
    const matched = explicit || matchSpeakerToIndexedRef(entry.speaker, voiceEntries)?.entry;
    return { speaker: entry.speaker || "", line: entry.line,
      mode: matched?.ref ? "voice_clone" : "voice_design", reference: matched?.ref ?? null };
  });
}

export async function prepareDialogue({ framework, inputs, entries, voiceEntries, duration, title, signal }) {
  checkAbort(signal);
  const tracks = [];
  const bindings = dialogueVoiceBindings(entries, voiceEntries);
  for (const [index, entry] of entries.entries()) {
    checkAbort(signal);
    const ref = bindings[index].reference;
    const voice = await runBoundScene(framework, { scene: "voice", title: `${title} ${entry.speaker || "对白"}`, signal,
      inputValues: { text: entry.line, mode: ref ? "voice_clone" : "voice_design",
        ...(ref ? { reference_audio: [ref] } : { voice_description: entry.voice_desc || `${entry.speaker || "角色"}，清晰自然，${entry.emotion || "情绪克制"}` }) } });
    checkAbort(signal);
    if (!voice.audios?.length) throw new Error("DIALOGUE_AUDIO_MISSING: audio.cpp 子 run 未返回完整台词 WAV");
    tracks.push({ audio: voice.audios[0], runId: voice.runId, speaker: entry.speaker || "", line: entry.line });
  }
  const sfxTracks = (inputs.sfx_tracks || []).map(t => ({ audio: t.audio,
    startSec: Number(t.start_sec ?? t.startSec ?? 0), volume: Number(t.volume ?? 0.85),
    ...(t.source !== undefined ? { source: t.source } : {}) }));
  const prepared = await framework.localExport.writePlan({ kind: "segment-audio", phase: "prepare", tracks, sfxTracks,
    targetDurationSec: duration, longAudioPolicy: inputs.long_audio_policy ?? "reject", title });
  if (signal?.aborted) {
    if (prepared?.ticket) {
      await framework.localExport.writePlan({ kind: "segment-audio", phase: "cleanup", ticket: prepared.ticket });
    }
    checkAbort(signal);
  }
  if (!prepared?.ticket) throw new Error("DIALOGUE_AUDIO_MISSING: host 未返回音轨票据，禁止 H3 调用");
  return prepared;
}

export async function mixDialogue({ framework, prepared, clips, title, signal }) {
  checkAbort(signal);
  const result = await framework.localExport.writePlan({ kind: "segment-audio", phase: "mix", ticket: prepared.ticket, clips, title });
  checkAbort(signal);
  if (!result?.file || result.audioReceipt?.rawAudioStreamCount !== 0) throw new Error("AUDIO_MIX_UNVERIFIED: host 未证实 H3 raw 无声或成片缺失");
  return result;
}
