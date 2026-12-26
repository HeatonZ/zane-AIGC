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

export function resolveH3Mode({ useFirstFrameLock = false, hasLastFrame = false, refEntries = [], voiceRefEntries = [], allowHybridMode = false } = {}) {
  if (useFirstFrameLock && hasLastFrame) return "fl2va";
  if (useFirstFrameLock) {
    const hasRefs = (Array.isArray(refEntries) && refEntries.length > 0)
      || (Array.isArray(voiceRefEntries) && voiceRefEntries.length > 0);
    if (allowHybridMode && hasRefs) return "i2va_ref2va";
    return "i2va";
  }
  if (Array.isArray(refEntries) && refEntries.length > 0) return "ref2va";
  return "t2va";
}

function normalizeSpeakerKey(raw) {
  return String(raw || "")
    .replace(/[（(][^）)]*[）)]/g, "")
    .replace(/[·・][^·・]*(?:定妆|四视图|三视图|设定页|设定图|未激活版|爆发版).*$/g, "")
    .replace(/角色定妆参考图|定妆参考图|定妆四视图设定页|四视图设定页|定妆照|四视图|设定页|设定图|定妆|参考图|三视图/g, "")
    .replace(/[·・\-—_\s]/g, "")
    .trim()
    .toLowerCase();
}

function lookupSpeakerSubject(speakerName, speakerSubjectMap) {
  if (!speakerName) return "";
  if (speakerSubjectMap.has(speakerName)) return speakerSubjectMap.get(speakerName);
  const norm = normalizeSpeakerKey(speakerName);
  if (!norm) return "";
  if (speakerSubjectMap.has(norm)) return speakerSubjectMap.get(norm);
  for (const [k, v] of speakerSubjectMap.entries()) {
    const kn = normalizeSpeakerKey(k);
    if (kn && (kn === norm || kn.includes(norm) || norm.includes(kn))) return v;
  }
  return "";
}

function formatDialogueLineForH3(lineOrEntry, idx, speakerSubjectMap, allowInnerMonologue = true, audioTag = "") {
  const isEntryObj = lineOrEntry && typeof lineOrEntry === "object";
  const raw = isEntryObj ? String(lineOrEntry.line || "").trim() : String(lineOrEntry || "").trim();
  if (!raw) return "";
  const isOs = isEntryObj
    ? lineOrEntry.mode === "inner_monologue"
    : /(?:内心|OS|心声|独白|voiceover)/i.test(raw);
  const match = !isEntryObj ? raw.match(/^([^：:（(]+?)(?:[（(][^）)]*[）)])?[：:]\s*(.+)$/) : null;
  const speakerName = isEntryObj
    ? String(lineOrEntry.speaker || "").trim()
    : (match ? match[1].trim() : "");
  const spokenText = (isEntryObj ? raw : (match ? match[2].trim() : raw))
    .replace(/^(?:[（(\[【][^）)\]】]{0,28}(?:内心戏|内心独白|内心\s*OS|内心|心声|(?<![A-Za-z])OS(?![A-Za-z]))[^）)\]】]{0,28}[）)\]】]\s*)+/i, "")
    .trim();
  if (!spokenText) return "";
  const speakerTag = `(S${idx + 1})`;
  const matchedSubject = lookupSpeakerSubject(speakerName, speakerSubjectMap);
  const subjectPrefix = matchedSubject
    ? `${matchedSubject} ${speakerTag}`
    : (speakerName ? `${speakerName} ${speakerTag}` : speakerTag);
  const voiceHint = audioTag ? ` using the timbre of ${audioTag}` : "";
  if (isOs && allowInnerMonologue) {
    return `${subjectPrefix} says in an off-screen voiceover (lips remain closed)${voiceHint}: <d>[Chinese] ${spokenText}</d>`;
  }
  return `${subjectPrefix} says${voiceHint}: <d>[Chinese] ${spokenText}</d>`;
}

function distributeDialogueToShots(items, shotCount) {
  const buckets = Array.from({ length: shotCount }, () => []);
  const m = Array.isArray(items) ? items.length : 0;
  if (!m || shotCount <= 0) return buckets;
  if (m <= shotCount) {
    for (let k = 0; k < m; k++) {
      buckets[k].push({ item: items[k], globalIdx: k });
    }
    return buckets;
  }
  for (let i = 0; i < shotCount; i++) {
    const start = Math.floor((i * m) / shotCount);
    const end = Math.floor(((i + 1) * m) / shotCount);
    for (let k = start; k < end; k++) {
      buckets[i].push({ item: items[k], globalIdx: k });
    }
  }
  return buckets;
}

function buildShotTimelineLines({
  brief,
  orderedBeats = [],
  durationSec = 12,
  dialogueLines = [],
  dialogueEntries = [],
  speakerBindings = [],
  fallbackVoiceBindings = [],
  allowAudioTags = true,
  speakerSubjectMap = new Map(),
  panelPicMap = new Map(),
  allowInnerMonologue = true,
  shotMode = "standard",
  explicitDialogueOverride = false,
}) {
  const cleanBeats = Array.isArray(orderedBeats)
    ? orderedBeats.filter((b) => b && typeof b === "object" && (b.visual || b.action || b.summary || b.dialogue))
    : [];
  const effectiveDialogueItems = Array.isArray(dialogueEntries) && dialogueEntries.length
    ? dialogueEntries
    : (Array.isArray(dialogueLines) ? dialogueLines : []);
  const getAudioTag = (idx, speakerName = "") => {
    if (!allowAudioTags) return "";
    const bindings = Array.isArray(speakerBindings) ? speakerBindings : [];
    const fallbacks = Array.isArray(fallbackVoiceBindings) ? fallbackVoiceBindings : [];
    const namePool = [...bindings.filter((b) => b && b.audio), ...fallbacks.filter((b) => b && b.audio)];
    const normSpeaker = normalizeSpeakerKey(speakerName);
    if (normSpeaker && namePool.length) {
      // Pass 1: exact normalized match first (avoids "长老" stealing "大长老")
      for (const binding of namePool) {
        const bn = normalizeSpeakerKey(binding?.speaker);
        if (bn && bn === normSpeaker) return binding?.audio || "";
      }
      // Pass 2: substring fallback
      for (const binding of namePool) {
        const bn = normalizeSpeakerKey(binding?.speaker);
        if (bn && (bn.includes(normSpeaker) || normSpeaker.includes(bn))) {
          return binding?.audio || "";
        }
      }
      // If a speaker was named explicitly and matches none of the bound voices, do not guess another speaker's voice
      return "";
    }
    // Unnamed line: index the UNFILTERED original speakerBindings so indices never shift or duplicate
    const binding = bindings[idx];
    return binding?.audio || "";
  };

  if (shotMode === "fast_cut" || cleanBeats.length <= 1) {
    const singleBeat = cleanBeats[0];
    const desc = singleBeat
      ? [singleBeat.shot_type, singleBeat.camera_move || singleBeat.camera, singleBeat.visual || singleBeat.action || singleBeat.summary].filter(Boolean).join(", ")
      : String(brief || "").trim();
    const formattedLines = effectiveDialogueItems
      .map((item, i) => {
        const rawText = item && typeof item === "object" ? String(item.line || "").trim() : String(item || "").trim();
        const itemSpeaker = item && typeof item === "object"
          ? String(item.speaker || singleBeat?.speaker || "").trim()
          : (rawText.match(/^([^：:（(]+?)(?:[（(][^）)]*[）)])?[：:]/)?.[1]?.trim() || String(singleBeat?.speaker || "").trim());
        return formatDialogueLineForH3(item, i, speakerSubjectMap, allowInnerMonologue, getAudioTag(i, itemSpeaker));
      })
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
  let speakerCounter = 0;
  const anyBeatHasDialogue = slices.some((b) => Boolean(b.dialogue && String(b.dialogue).trim()));
  let useDistributedDialogue = !anyBeatHasDialogue && effectiveDialogueItems.length > 0;
  if (explicitDialogueOverride && effectiveDialogueItems.length > 0) {
    if (!anyBeatHasDialogue) {
      useDistributedDialogue = true;
    } else {
      const matchedIndices = new Set();
      let allBeatsMatch = true;
      for (const b of slices) {
        if (!b.dialogue || !String(b.dialogue).trim()) continue;
        const cleanBeatDlg = String(b.dialogue).replace(/^[^：:]{1,20}[：:]\s*/, "").trim();
        const idx = effectiveDialogueItems.findIndex((item, itemIdx) => {
          if (matchedIndices.has(itemIdx)) return false;
          const text = item && typeof item === "object" ? String(item.line || "") : String(item || "");
          return text && (String(b.dialogue).includes(text) || text.includes(cleanBeatDlg));
        });
        if (idx < 0) {
          allBeatsMatch = false;
          break;
        }
        matchedIndices.add(idx);
      }
      if (!allBeatsMatch || matchedIndices.size < effectiveDialogueItems.length) {
        useDistributedDialogue = true;
      }
    }
  }
  const distributedBuckets = useDistributedDialogue
    ? distributeDialogueToShots(effectiveDialogueItems, slices.length)
    : null;

  for (let i = 0; i < slices.length; i++) {
    const beat = slices[i];
    const startSec = Number.isFinite(Number(beat.start_sec)) ? Number(beat.start_sec) : cursor;
    const beatDur = Number.isFinite(Number(beat.duration_sec)) && Number(beat.duration_sec) > 0
      ? Number(beat.duration_sec)
      : stepSec;
    cursor = startSec + beatDur;

    const visual = [beat.shot_type, beat.camera_move || beat.camera, beat.visual || beat.action || beat.summary]
      .filter(Boolean)
      .join(", ");
    let beatDialogue = "";
    if (distributedBuckets) {
      beatDialogue = distributedBuckets[i]
        .map(({ item, globalIdx }) => {
          const itemSpeaker = item && typeof item === "object"
            ? String(item.speaker || beat.speaker || "").trim()
            : (String(item || "").match(/^([^：:（(]+?)(?:[（(][^）)]*[）)])?[：:]/)?.[1]?.trim() || String(beat.speaker || "").trim());
          return formatDialogueLineForH3(
            item,
            globalIdx,
            speakerSubjectMap,
            allowInnerMonologue,
            getAudioTag(globalIdx, itemSpeaker),
          );
        })
        .filter(Boolean)
        .join(" ");
    } else if (beat.dialogue && String(beat.dialogue).trim()) {
      const matchedEntryIdx = effectiveDialogueItems.findIndex((item) => {
        const text = item && typeof item === "object" ? String(item.line || "") : String(item || "");
        return text && (String(beat.dialogue).includes(text) || text.includes(String(beat.dialogue).replace(/^[^：:]{1,20}[：:]\s*/, "").trim()));
      });
      const entryIdx = matchedEntryIdx >= 0 ? matchedEntryIdx : speakerCounter;
      const sourceItem = matchedEntryIdx >= 0
        ? effectiveDialogueItems[matchedEntryIdx]
        : (beat.speaker ? `${beat.speaker}：${beat.dialogue}` : beat.dialogue);
      const sourceSpeaker = sourceItem && typeof sourceItem === "object"
        ? String(sourceItem.speaker || beat.speaker || "").trim()
        : (String(sourceItem || "").match(/^([^：:（(]+?)(?:[（(][^）)]*[）)])?[：:]/)?.[1]?.trim() || String(beat.speaker || "").trim());
      beatDialogue = formatDialogueLineForH3(
        sourceItem,
        entryIdx,
        speakerSubjectMap,
        allowInnerMonologue,
        getAudioTag(entryIdx, sourceSpeaker),
      );
      speakerCounter += 1;
    }
    const prefix = i === 0
      ? "[Shot 1]"
      : `[Shot ${i + 1}] At ${formatH3Timestamp(startSec)},`;
    const panelPicTag = panelPicMap.get(i + 1);
    const panelAnchor = panelPicTag
      ? (i === 0
        ? `Opening seamlessly from the exact framing, composition, and orientation of ${panelPicTag}, `
        : `matching the exact framing, layout, and prop geometry of ${panelPicTag}, `)
      : "";
    shotStrings.push(`${prefix} ${panelAnchor}${visual}.${beatDialogue ? ` ${beatDialogue}` : ""}`);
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
  dialogueEntries = [],
  speakerBindings = [],
  refEntries = [],
  voiceRefEntries = [],
  style = "",
  allowBackgroundMusic = false,
  allowInnerMonologue = true,
  shotMode = "standard",
  allowHybridMode = false,
  explicitDialogueOverride = false,
} = {}) {
  const mode = resolveH3Mode({ useFirstFrameLock, hasLastFrame, refEntries, voiceRefEntries, allowHybridMode });
  const isRefFamily = mode === "ref2va" || mode === "i2va_ref2va";
  const effectiveDuration = Math.max(2, Number(durationSec) || 12).toFixed(2);
  const soundscape = "Crisp diegetic ambient atmosphere, realistic physical foley (footsteps, cloth rustle, prop impacts, subtle breaths), no repeated dialogue.";
  const nonDiegeticMusic = allowBackgroundMusic
    ? "Subtle cinematic underscore matching the emotional arc."
    : "N/A";

  const speakerSubjectMap = new Map();
  const panelPicMap = new Map();
  const subjectDefLines = [];
  let prevFramePicTag = null;
  let subjectIdx = 1;

  if (isRefFamily) {
    if (mode === "i2va_ref2va") {
      subjectDefLines.push("First Frame (locked 0.00s opening frame of [Shot 1]): exact visual composition, framing, lighting, character faces, and textures to open seamlessly from; do NOT treat the first frame as a numbered reference picture.");
    }
    for (let i = 0; i < refEntries.length; i++) {
      const entry = refEntries[i];
      const picTag = `<Picture ${i + 1}>`;
      if (entry.role === "prev_last_frame") {
        prevFramePicTag = picTag;
        subjectDefLines.push(`${picTag} is the exact opening continuity frame from the end of the previous segment (${entry.label}); [Shot 1] MUST open seamlessly from this exact camera angle, lighting, character pose, and spatial layout before advancing.`);
      } else if (entry.role === "storyboard_panel") {
        const pIdx = Number(entry.panelIndex) || (panelPicMap.size + 1);
        panelPicMap.set(pIdx, picTag);
        subjectDefLines.push(`${picTag} is the exact full-frame composition, framing, lighting, and prop-state reference for [Shot ${pIdx}] (${entry.label}); [Shot ${pIdx}] MUST open cleanly from this exact camera angle, subject blocking, and prop geometry without panel borders or text.`);
      } else if (entry.role === "storyboard") {
        subjectDefLines.push(`${picTag} is the visual framing and shot-layout reference (${entry.label}; follow framing only, never render panel borders or text). [Shot 1] MUST open from Panel 1's exact camera direction, subject facing orientation, left/right blocking, and relaxed background crowd posture without sudden 180-degree turns, contradictory reverse angles, floor clipping, or synchronized cloned crowd gestures.`);
      } else {
        const subTag = `<Subject ${subjectIdx}>`;
        subjectIdx += 1;
        if (entry.role === "character" && entry.name) {
          speakerSubjectMap.set(entry.name, subTag);
          const norm = normalizeSpeakerKey(entry.name);
          if (norm) speakerSubjectMap.set(norm, subTag);
        }
        const preservationClause = entry.role === "scene"
          ? "locking architectural layout, ground material, color palette, and natural atmospheric depth (keep background crowd organic and varied, never identical cloned figures in rigid rows)."
          : entry.role === "prop"
            ? "preserving exact silhouette, material texture, and activation state."
            : "preserving exact facial identity, hairstyle, age proportions, and costume details (do not invent extra fur trim or unreferenced ornaments).";
        subjectDefLines.push(`${subTag} is defined from ${picTag} (${entry.label}), ${preservationClause}`);
      }
    }
    for (let i = 0; i < voiceRefEntries.length; i++) {
      const v = voiceRefEntries[i];
      subjectDefLines.push(`<Audio ${i + 1}> is the reference voice timbre (${v.label}).`);
    }
  }

  const fallbackVoiceBindings = isRefFamily
    ? voiceRefEntries.map((v, vi) => ({ speaker: v?.name || "", audio: `<Audio ${vi + 1}>` }))
    : [];

  const timeline = buildShotTimelineLines({
    brief,
    orderedBeats,
    durationSec: Number(effectiveDuration),
    dialogueLines,
    dialogueEntries,
    speakerBindings,
    fallbackVoiceBindings,
    allowAudioTags: isRefFamily,
    speakerSubjectMap,
    panelPicMap,
    allowInnerMonologue,
    shotMode,
    explicitDialogueOverride,
  });

  if (isRefFamily) {
    const openingPrefix = mode === "i2va_ref2va" && !/^\[Shot 1\]\s+Opening seamlessly/i.test(timeline.text)
      ? "[Shot 1] Opening seamlessly from the exact first frame, "
      : (prevFramePicTag && /^\[Shot 1\]\s+/.test(timeline.text) && !panelPicMap.has(1)
        ? `[Shot 1] Opening seamlessly from the exact end-frame composition, lighting, and pose of ${prevFramePicTag}, `
        : "");
    const detailedText = openingPrefix
      ? timeline.text.replace(/^\[Shot 1\]\s+/, openingPrefix)
      : timeline.text;
    const headerLabel = mode === "i2va_ref2va"
      ? "【MiniMax-H3 I2VA+Ref2VA Official Structured Prompt】"
      : "【MiniMax-H3 Ref2VA Official Structured Prompt】";
    const summaryText = mode === "i2va_ref2va"
      ? `${style ? `${style}. ` : ""}First-frame locked ${effectiveDuration}s sequence with character/scene/voice reference conditioning and ${timeline.shotCount} clean shot(s).`
      : `${style ? `${style}. ` : ""}Multi-reference ${effectiveDuration}s dramatic sequence with strict character/scene/storyboard lock and ${timeline.shotCount} clean hard-cut shot(s).`;
    const retentionText = mode === "i2va_ref2va"
      ? "retention_analysis: Open [Shot 1] at 0.00 seconds seamlessly from the locked first frame preserving exact composition, lighting, textures, and facial fidelity; keep all defined subject/prop/scene identities from their source reference pictures and match reference audio voice timbres to speaking subjects; never render grid borders or text overlays."
      : "retention_analysis: Strictly preserve all defined subject facial features, costumes, props, and environment lighting from their source reference pictures; follow storyboard framing without rendering grid borders or text overlays; open [Shot 1] seamlessly from storyboard Panel 1 orientation and blocking to prevent early-frame morphing or clipping; keep hands and limbs naturally attached to arms and torsos (never floating disembodied hands); preserve exact prop geometry and light-indicator positions (never drift an activated bottom glow upward); keep background figures organic and varied without synchronized cloned gestures, and avoid muddy dust-cloud artifacts; match reference audio voice timbres to speaking subjects.";
    const sections = [
      headerLabel,
      `subject_definitions:\n${subjectDefLines.join("\n")}`,
      `summary: ${summaryText}`,
      retentionText,
      `detailed_description: ${detailedText}`,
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
