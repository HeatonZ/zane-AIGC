/**
 * MiniMax-H3 Official Structured Video Prompt Compiler (Agent-First).
 *
 * Compiles drama_studio segment context (brief, ordered beats, speakers/dialogue,
 * reference images, voice audio refs, first/last frame lock, BGM policy) into
 * canonical MiniMax-H3 schemas:
 * - Ref2VA (multi-reference): 6 sections
 *   (subject_definitions, summary, retention_analysis, detailed_description,
 *    overall_soundscape, non_diegetic_music)
 * - Base (I2VA / FL2VA / T2VA): keyframe alignment line + 3 sections
 *   (integrated_multimodal_description, overall_soundscape, non_diegetic_music)
 */

export function formatH3Timestamp(seconds) {
  const safe = Math.max(0, Number(seconds) || 0);
  const mins = Math.floor(safe / 60);
  const secs = safe - mins * 60;
  return `${String(mins).padStart(2, "0")}:${secs.toFixed(3).padStart(6, "0")}`;
}

export function resolveH3Mode({ useFirstFrameLock = false, hasLastFrame = false, refEntries = [] } = {}) {
  if (useFirstFrameLock && hasLastFrame) return "fl2va";
  if (useFirstFrameLock) return "i2va";
  if (Array.isArray(refEntries) && refEntries.length > 0) return "ref2va";
  return "t2va";
}

function formatDialogueLineForH3(line, idx, speakerSubjectMap, allowInnerMonologue = true) {
  const raw = String(line || "").trim();
  if (!raw) return "";
  const isOs = /(?:内心|OS|心声|独白|voiceover)/i.test(raw);
  const match = raw.match(/^([^：:（(]+?)(?:[（(][^）)]*[）)])?[：:]\s*(.+)$/);
  const speakerName = match ? match[1].trim() : "";
  const spokenText = match ? match[2].trim() : raw;
  const speakerTag = `(S${idx + 1})`;
  const subjectPrefix = speakerName && speakerSubjectMap.has(speakerName)
    ? `${speakerSubjectMap.get(speakerName)} ${speakerTag}`
    : speakerTag;
  if (isOs && allowInnerMonologue) {
    return `${subjectPrefix} says in an off-screen voiceover (lips remain closed): <d>[Chinese] ${spokenText}</d>`;
  }
  return `${subjectPrefix} says: <d>[Chinese] ${spokenText}</d>`;
}

function buildShotTimelineLines({
  brief,
  orderedBeats = [],
  durationSec = 12,
  dialogueLines = [],
  speakerSubjectMap = new Map(),
  allowInnerMonologue = true,
  shotMode = "standard",
}) {
  const cleanBeats = Array.isArray(orderedBeats)
    ? orderedBeats.filter((b) => b && typeof b === "object" && (b.visual || b.action || b.summary || b.dialogue))
    : [];

  if (shotMode === "fast_cut" || cleanBeats.length <= 1) {
    const singleBeat = cleanBeats[0];
    const desc = singleBeat
      ? [singleBeat.shot_type, singleBeat.camera_move, singleBeat.visual || singleBeat.action || singleBeat.summary].filter(Boolean).join(", ")
      : String(brief || "").trim();
    const formattedLines = (Array.isArray(dialogueLines) ? dialogueLines : [])
      .map((line, i) => formatDialogueLineForH3(line, i, speakerSubjectMap, allowInnerMonologue))
      .filter(Boolean);
    const dialogueSuffix = formattedLines.length ? ` ${formattedLines.join(" ")}` : "";
    return {
      shotCount: 1,
      text: `[Shot 1] ${desc}.${dialogueSuffix}`,
    };
  }

  const maxShots = Math.min(4, cleanBeats.length);
  const slices = cleanBeats.slice(0, maxShots);
  const stepSec = Number(durationSec) > 0 ? Number(durationSec) / slices.length : 3;
  const shotStrings = [];
  let cursor = 0;

  for (let i = 0; i < slices.length; i++) {
    const beat = slices[i];
    const startSec = Number.isFinite(Number(beat.start_sec)) ? Number(beat.start_sec) : cursor;
    const beatDur = Number.isFinite(Number(beat.duration_sec)) && Number(beat.duration_sec) > 0
      ? Number(beat.duration_sec)
      : stepSec;
    cursor = startSec + beatDur;

    const visual = [beat.shot_type, beat.camera_move, beat.visual || beat.action || beat.summary]
      .filter(Boolean)
      .join(", ");
    const beatDialogue = beat.dialogue
      ? formatDialogueLineForH3(
          beat.speaker ? `${beat.speaker}：${beat.dialogue}` : beat.dialogue,
          i,
          speakerSubjectMap,
          allowInnerMonologue,
        )
      : "";
    const prefix = i === 0
      ? "[Shot 1]"
      : `[Shot ${i + 1}] At ${formatH3Timestamp(startSec)},`;
    shotStrings.push(`${prefix} ${visual}.${beatDialogue ? ` ${beatDialogue}` : ""}`);
  }

  return {
    shotCount: slices.length,
    text: shotStrings.join(" "),
  };
}

export function buildH3StructuredPromptBlock({
  useFirstFrameLock = false,
  hasLastFrame = false,
  durationSec = 12,
  brief = "",
  orderedBeats = [],
  dialogueLines = [],
  refEntries = [],
  voiceRefEntries = [],
  style = "",
  allowBackgroundMusic = false,
  allowInnerMonologue = true,
  shotMode = "standard",
} = {}) {
  const mode = resolveH3Mode({ useFirstFrameLock, hasLastFrame, refEntries });
  const effectiveDuration = Math.max(2, Number(durationSec) || 12).toFixed(2);
  const soundscape = "Crisp diegetic ambient atmosphere, realistic physical foley (footsteps, cloth rustle, prop impacts, subtle breaths), no repeated dialogue.";
  const nonDiegeticMusic = allowBackgroundMusic
    ? "Subtle cinematic underscore matching the emotional arc."
    : "N/A";

  const speakerSubjectMap = new Map();
  const subjectDefLines = [];
  let subjectIdx = 1;

  if (mode === "ref2va") {
    for (let i = 0; i < refEntries.length; i++) {
      const entry = refEntries[i];
      const picTag = `<Picture ${i + 1}>`;
      if (entry.role === "storyboard" || entry.role === "prev_last_frame") {
        subjectDefLines.push(`${picTag} is the composition and continuity reference anchor (${entry.label}).`);
      } else {
        const subTag = `<Subject ${subjectIdx}>`;
        subjectIdx += 1;
        if (entry.role === "character" && entry.name) {
          speakerSubjectMap.set(entry.name, subTag);
        }
        subjectDefLines.push(`${subTag} is defined from ${picTag} (${entry.label}), preserving exact facial identity, hairstyle, costume, and material textures.`);
      }
    }
    for (let i = 0; i < voiceRefEntries.length; i++) {
      const v = voiceRefEntries[i];
      subjectDefLines.push(`<Audio ${i + 1}> is the reference voice timbre (${v.label}).`);
    }
  }

  const timeline = buildShotTimelineLines({
    brief,
    orderedBeats,
    durationSec: Number(effectiveDuration),
    dialogueLines,
    speakerSubjectMap,
    allowInnerMonologue,
    shotMode,
  });

  if (mode === "ref2va") {
    const sections = [
      "【MiniMax-H3 Ref2VA Official Structured Prompt】",
      `subject_definitions:\n${subjectDefLines.join("\n")}`,
      `summary: ${style ? `${style}. ` : ""}Multi-reference ${effectiveDuration}s dramatic sequence with strict character/scene/storyboard lock and ${timeline.shotCount} clean hard-cut shot(s).`,
      "retention_analysis: Strictly preserve all defined subject facial features, costumes, props, and environment lighting from their source reference pictures; follow storyboard framing without rendering grid borders or text overlays; match reference audio voice timbres to speaking subjects.",
      `detailed_description: ${timeline.text}`,
      `overall_soundscape: ${soundscape}`,
      `non_diegetic_music: ${nonDiegeticMusic}`,
    ];
    return { mode, shotCount: timeline.shotCount, block: sections.join("\n\n") };
  }

  const alignmentLine = mode === "fl2va"
    ? `How the reference pictures align with the target video — Picture 1 (from Shot 1) aligns with the 0.00-second mark of the target video; Picture 2 (from Shot ${timeline.shotCount}) aligns with the ${effectiveDuration}-second mark of the target video.`
    : mode === "i2va"
      ? "For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced."
      : "";

  const baseSections = [
    `【MiniMax-H3 ${mode.toUpperCase()} Official Structured Prompt】`,
    ...(alignmentLine ? [alignmentLine] : []),
    `integrated_multimodal_description: ${style ? `[Style: ${style}] ` : ""}${timeline.text}`,
    `overall_soundscape: ${soundscape}`,
    `non_diegetic_music: ${nonDiegeticMusic}`,
  ];
  return { mode, shotCount: timeline.shotCount, block: baseSections.join("\n\n") };
}
