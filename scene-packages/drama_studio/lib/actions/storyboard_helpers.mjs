import { buildDirectorBriefFromBoard, buildVisualBriefFromBoard, extractBoardDirectorMeta } from "../director.mjs";
import { MAX_SPEAKERS_PER_SEGMENT, MAX_STORYBOARD_SHEETS, deriveTargetBeatsForDuration, resolveFormatPreset, sanitizeStyleForNonBurstShot } from "../format_standards.mjs";
import { assetRefIdentity, filterPropsForContext, resolveSegmentAssetBindings, sortSegmentIds } from "../state.mjs";

export const SAFE_SHEET_BATCH_SIZE = 3;

export function formatSegmentId(index) {
  return "s" + String(index).padStart(2, "0");
}

export function resolveSheetOffset(inputs) {
  if (inputs?.sheet_offset !== undefined && inputs?.sheet_offset !== null && inputs?.sheet_offset !== "") {
    const n = Number(inputs.sheet_offset);
    if (Number.isFinite(n) && n >= 0) return Math.min(200, Math.floor(n));
  }
  const startSeg = typeof inputs?.start_segment === "string"
    ? inputs.start_segment.trim()
    : (typeof inputs?.segment === "string" ? inputs.segment.trim() : "");
  if (startSeg) {
    const match = startSeg.match(/^s?0*(\d+)$/i);
    if (match) {
      const idx = Number(match[1]);
      if (Number.isFinite(idx) && idx >= 1) return Math.min(200, idx - 1);
    }
  }
  return 0;
}

export function isTelaImageRefRejectedError(err) {
  const msg = String(err?.message ?? err ?? "");
  return /TELA_MEDIA_UNVERIFIED/i.test(msg)
    || (/Tela\s*serve/i.test(msg) && /references/i.test(msg));
}

export function sliceStoryForChunk(baseStory, chunkIdx, totalChunks) {
  const cleaned = String(baseStory || "").replace(/\r\n/g, "\n").trim();
  if (!cleaned || totalChunks <= 1) return cleaned;
  const paragraphs = cleaned.split(/\n{2,}/).map((p) => p.trim()).filter(Boolean);
  const lines = cleaned.split(/\n+/).map((p) => p.trim()).filter(Boolean);
  const sentences = cleaned.split(/(?<=[。！？!?；;])|(?<=\.)(?=\s)/u).filter((s) => s.trim());
  const units = paragraphs.length >= totalChunks ? paragraphs : lines.length >= totalChunks ? lines : sentences;
  if (units.length < totalChunks) return cleaned;
  const start = Math.floor((chunkIdx * units.length) / totalChunks);
  const end = chunkIdx === totalChunks - 1
    ? units.length
    : Math.max(start + 1, Math.floor(((chunkIdx + 1) * units.length) / totalChunks));
  const sep = units === paragraphs ? "\n\n" : units === lines ? "\n" : "";
  return units.slice(start, end).join(sep);
}

export function mergeStoryboardEntries(existingStoryboard, nextBoards, nextImages, nextText) {
  const prevBoards = Array.isArray(existingStoryboard?.boards) ? existingStoryboard.boards : [];
  const prevImages = Array.isArray(existingStoryboard?.images) ? existingStoryboard.images : [];
  const byKey = new Map();
  prevBoards.forEach((board, idx) => {
    const segId = board?.segment || formatSegmentId(board?.sheet_index || idx + 1);
    byKey.set(segId, { board, image: prevImages[idx] || null });
  });
  nextBoards.forEach((board, idx) => {
    const segId = board?.segment || formatSegmentId(board?.sheet_index || idx + 1);
    const prev = byKey.get(segId);
    byKey.set(segId, { board, image: nextImages[idx] || prev?.image || null });
  });
  const orderedSegIds = sortSegmentIds(Object.fromEntries(Array.from(byKey.keys()).map((k) => [k, true])));
  const mergedBoards = [];
  const mergedImages = [];
  for (const segId of orderedSegIds) {
    const entry = byKey.get(segId);
    if (!entry) continue;
    mergedBoards.push(entry.board);
    mergedImages.push(entry.image);
  }
  const prevText = String(existingStoryboard?.storyboard || "").trim();
  const curText = String(nextText || "").trim();
  const mergedText = prevText && curText && !prevText.includes(curText)
    ? `${prevText}\n\n${curText}`
    : (curText || prevText);
  return { boards: mergedBoards, images: mergedImages, storyboard: mergedText };
}

export function buildBriefFromBoard(board) {
  return buildDirectorBriefFromBoard(board);
}

export function formatDialogueEntryLine(entry) {
  if (!entry || typeof entry !== "object") return "";
  const line = String(entry.line ?? entry.text ?? entry.dialogue ?? "").trim();
  if (!line) return "";
  const speaker = String(entry.speaker ?? entry.role ?? entry.character ?? "").trim();
  if (speaker && !/^[^：:]{1,20}[：:]/.test(line)) return `${speaker}：${line}`;
  return line;
}

export function extractPreservedDialogue(existing) {
  const existingDialogueEntries = Array.isArray(existing?.dialogue_entries)
    ? existing.dialogue_entries.filter((e) => e && typeof e === "object")
    : [];
  const existingDialogueLines = Array.isArray(existing?.dialogue_lines)
    ? existing.dialogue_lines.map((l) => String(l || "").trim()).filter(Boolean)
    : [];
  const entryLines = existingDialogueEntries.map(formatDialogueEntryLine).filter(Boolean);
  const existingPanelDialogueLines = Array.isArray(existing?.panels)
    ? existing.panels
        .map((p) => {
          const dlg = String(p?.dialogue || "").trim();
          if (!dlg) return "";
          const sp = String(p?.speaker || "").trim();
          return (sp && !/^[^：:]{1,20}[：:]/.test(dlg)) ? `${sp}：${dlg}` : dlg;
        })
        .filter(Boolean)
    : [];
  const existingBriefDialogueLines = existing?.brief
    ? parseBriefPanelLinesForStoryboard(existing.brief)
        .map((p) => {
          const dlg = String(p?.dialogue || "").trim();
          if (!dlg) return "";
          const sp = String(p?.speaker || "").trim();
          return (sp && !/^[^：:]{1,20}[：:]/.test(dlg)) ? `${sp}：${dlg}` : dlg;
        })
        .filter(Boolean)
    : [];
  const preservedDialogueLines = existingDialogueLines.length
    ? existingDialogueLines
    : (entryLines.length
      ? entryLines
      : (existingPanelDialogueLines.length ? existingPanelDialogueLines : existingBriefDialogueLines));
  const entrySpeakers = Array.from(
    new Set(existingDialogueEntries.map((e) => String(e.speaker || "").trim()).filter(Boolean)),
  );
  const existingSpeakers = Array.isArray(existing?.speakers) && existing.speakers.length
    ? existing.speakers.map((s) => String(s || "").trim()).filter(Boolean)
    : entrySpeakers;
  const hasPreservedDialogue = existingDialogueEntries.length > 0 || preservedDialogueLines.length > 0;
  const wasAlreadyStoryboarded = Boolean(existing?.storyboard_image)
    || (Array.isArray(existing?.panels) && existing.panels.length > 0)
    || Array.isArray(existing?.dialogue_lines);
  return {
    existingDialogueEntries,
    preservedDialogueLines,
    existingSpeakers,
    hasPreservedDialogue,
    wasAlreadyStoryboarded,
  };
}

export function parseStoryboardShotsInput(raw) {
  if (Array.isArray(raw)) return raw.filter((item) => item && typeof item === "object");
  if (typeof raw === "string" && raw.trim()) {
    try {
      const parsed = JSON.parse(raw.trim());
      if (Array.isArray(parsed)) return parsed.filter((item) => item && typeof item === "object");
    } catch {
      return [];
    }
  }
  return [];
}

export function splitStoryIntoBeats(baseStory, maxSheets) {
  const cleaned = String(baseStory || "")
    .replace(/\r\n/g, "\n")
    .trim();
  if (!cleaned) return [];
  const paragraphs = cleaned
    .split(/\n{2,}/)
    .map((p) => p.trim())
    .filter(Boolean);
  if (paragraphs.length >= 2) {
    return paragraphs.slice(0, maxSheets);
  }
  const lines = cleaned
    .split(/\n+/)
    .map((p) => p.trim())
    .filter(Boolean);
  if (lines.length >= 2) {
    return lines.slice(0, maxSheets);
  }
  const sentences = cleaned
    .split(/(?<=[。！？!?])\s*/)
    .map((s) => s.trim())
    .filter(Boolean);
  if (sentences.length <= maxSheets) return sentences;
  const chunkSize = Math.ceil(sentences.length / maxSheets);
  const chunks = [];
  for (let i = 0; i < sentences.length && chunks.length < maxSheets; i += chunkSize) {
    chunks.push(sentences.slice(i, i + chunkSize).join(""));
  }
  return chunks;
}
export function buildSingleFrameImagePrompt({
  summary,
  action,
  shotType,
  cameraMove,
  style,
  ratio,
  bible,
  customPrompt = "",
  promptMode = "append",
}) {
  const shotDesc = [
    shotType ? `景别：${shotType}` : "景别：竖屏电影感近景/特写",
    cameraMove ? `运镜构图：${cameraMove}` : "",
    action || summary,
  ].filter(Boolean).join("；");
  const trimmedCustom = String(customPrompt || "").trim();
  const isReplace = String(promptMode || "append").trim().toLowerCase() === "replace";
  if (isReplace) {
    return [
      trimmedCustom,
      style ? `画面风格：${style}` : "",
      bible ? `角色与世界观设定：${String(bible).slice(0, 260)}` : "",
      `本镜画面内容：${shotDesc}`,
    ].filter(Boolean).join("\n");
  }
  return [
    trimmedCustom,
    `单格全画幅影视级分镜关键帧（${ratio}），严禁分格、严禁拼图、严禁漫画边框、严禁文字气泡与字幕。`,
    "严格保持参考图中角色的五官骨相、发型、服饰与场景光影一致性，高精度 3D 电影级建模与质感。",
    style ? `画面风格：${style}` : "",
    bible ? `角色与世界观设定：${String(bible).slice(0, 260)}` : "",
    `本镜画面内容：${shotDesc}`,
  ].filter(Boolean).join("\n");
}

export function buildBoardsFromContext({
  storyboardShots,
  episodeDoc,
  baseStory,
  maxSheets,
  sheetOffset = 0,
  formatPreset,
  style,
  ratio,
  bible,
  customPrompt = "",
  promptMode = "append",
}) {
  const limit = Math.min(MAX_STORYBOARD_SHEETS, Math.max(1, Number(maxSheets || 6)));
  const offset = Math.max(0, Math.floor(Number(sheetOffset || 0)));
  const defaultSec = Math.max(1, Math.min(15, Math.round(Number(formatPreset?.recommendedSegmentSeconds || 5))));
  const explicit = parseStoryboardShotsInput(storyboardShots);

  if (explicit.length) {
    return explicit.slice(0, limit).map((shot, idx) => {
      const sheetIndex = Number(shot.sheet_index) || (offset + idx + 1);
      const summary = String(shot.summary || shot.action || shot.brief || `第 ${sheetIndex} 镜`).trim();
      const action = String(shot.action || shot.summary || shot.brief || summary).trim();
      const shotType = String(shot.shot_type || shot.shotType || shot.camera || "中近景/特写").trim();
      const cameraMove = String(shot.camera_move || shot.cameraMove || "缓推/压迫低机位").trim();
      const dialogue = String(shot.dialogue || "").trim();
      const speaker = String(shot.speaker || "").trim();
      const speakers = Array.isArray(shot.speakers)
        ? shot.speakers.map((s) => String(s || "").trim()).filter(Boolean).slice(0, MAX_SPEAKERS_PER_SEGMENT)
        : (speaker ? [speaker] : []);
      const durationSec = Math.max(1, Math.min(15, Math.round(Number(shot.duration_sec || shot.target_seconds || defaultSec))));
      const imagePrompt = String(shot.image_prompt || "").trim()
        || buildSingleFrameImagePrompt({ summary, action, shotType, cameraMove, style, ratio, bible, customPrompt, promptMode });
      return {
        sheet_index: sheetIndex,
        ...(shot.segment ? { segment: String(shot.segment).trim() } : {}),
        duration_sec: durationSec,
        speakers,
        panel_count: 1,
        layout: "单格全画幅关键帧",
        summary,
        panels: [{
          panel_index: 1,
          shot_type: shotType,
          camera_move: cameraMove,
          action,
          dialogue,
          speaker,
        }],
        image_prompt: imagePrompt,
      };
    });
  }

  const planBeats = Array.isArray(episodeDoc?.plan?.plan_json?.beats)
    ? episodeDoc.plan.plan_json.beats
    : (Array.isArray(episodeDoc?.plan?.plan_json?.segments) ? episodeDoc.plan.plan_json.segments : []);
  if (planBeats.length) {
    return planBeats.slice(offset, offset + limit).map((beat, idx) => {
      const sheetIndex = offset + idx + 1;
      const summary = String(beat.summary || beat.visual || beat.action || `第 ${sheetIndex} 镜`).trim();
      const action = String(beat.visual || beat.action || summary).trim();
      const shotType = String(beat.shot_type || beat.camera || "近景/特写").trim();
      const cameraMove = String(beat.camera_move || "电影感推进").trim();
      const dialogue = String(beat.dialogue || beat.dialogue_or_vo || beat.line || "").trim();
      const speakers = Array.isArray(beat.speakers) && beat.speakers.length
        ? beat.speakers.map((s) => String(s || "").trim()).filter(Boolean).slice(0, MAX_SPEAKERS_PER_SEGMENT)
        : (beat.speaker ? [String(beat.speaker).trim()] : []);
      const speaker = String(beat.speaker || speakers[0] || "").trim();
      const durationSec = Math.max(1, Math.min(15, Math.round(Number(beat.duration_sec || beat.seconds || defaultSec))));
      return {
        sheet_index: sheetIndex,
        duration_sec: durationSec,
        speakers,
        panel_count: 1,
        layout: "单格全画幅关键帧",
        summary,
        panels: [{
          panel_index: 1,
          shot_type: shotType,
          camera_move: cameraMove,
          action,
          dialogue,
          speaker,
        }],
        image_prompt: buildSingleFrameImagePrompt({ summary, action, shotType, cameraMove, style, ratio, bible, customPrompt, promptMode }),
      };
    });
  }

  const existingSegIds = sortSegmentIds(episodeDoc?.segments || {}).filter((id) => {
    const rec = episodeDoc.segments[id];
    return rec && typeof rec.brief === "string" && rec.brief.trim();
  });
  if (existingSegIds.length) {
    return existingSegIds.slice(offset, offset + limit).map((segId, idx) => {
      const rec = episodeDoc.segments[segId];
      const summary = String(rec.brief || "").trim();
      const dialogue = Array.isArray(rec.dialogue_lines) ? rec.dialogue_lines.join(" / ") : "";
      const speakers = Array.isArray(rec.speakers) ? rec.speakers.slice(0, MAX_SPEAKERS_PER_SEGMENT) : [];
      const durationSec = Math.max(1, Math.min(15, Math.round(Number(rec.target_seconds || defaultSec))));
      return {
        sheet_index: offset + idx + 1,
        duration_sec: durationSec,
        speakers,
        panel_count: 1,
        layout: "单格全画幅关键帧",
        summary,
        panels: [{
          panel_index: 1,
          shot_type: "电影感近景/特写",
          camera_move: "节奏推进",
          action: summary,
          dialogue,
          speaker: speakers[0] || "",
        }],
        image_prompt: buildSingleFrameImagePrompt({
          summary,
          action: summary,
          shotType: "电影感近景/特写",
          cameraMove: "节奏推进",
          style,
          ratio,
          bible,
          customPrompt,
          promptMode,
        }),
      };
    });
  }
  const beats = splitStoryIntoBeats(baseStory, limit);
  return beats.map((text, idx) => {
    const sheetIndex = offset + idx + 1;
    const summary = text.slice(0, 220);
    return {
      sheet_index: sheetIndex,
      duration_sec: defaultSec,
      speakers: [],
      panel_count: 1,
      layout: "单格全画幅关键帧",
      summary,
      panels: [{
        panel_index: 1,
        shot_type: idx === 0 ? "强冲击特写/压迫低机位" : "电影感近景/反打特写",
        camera_move: "缓推聚焦表情",
        action: summary,
        dialogue: "",
        speaker: "",
      }],
      image_prompt: buildSingleFrameImagePrompt({
        summary,
        action: summary,
        shotType: idx === 0 ? "强冲击特写/压迫低机位" : "电影感近景/反打特写",
        cameraMove: "缓推聚焦表情",
        style,
        ratio,
        bible,
        customPrompt,
        promptMode,
      }),
    };
  });
}

export function parseBriefPanelLinesForStoryboard(brief) {
  const lines = String(brief || "").replace(/\r\n/g, "\n").split("\n");
  const parsed = [];
  for (const rawLine of lines) {
    const line = rawLine.trim();
    const m = line.match(/^(?:S?\d+-)?(\d+)｜(.+)$/i);
    if (!m) continue;
    const cols = m[2].split("｜").map((c) => c.trim()).filter(Boolean);
    if (!cols.length) continue;
    let shot_type = "";
    let camera = "";
    let dialogue = "";
    let speaker = "";
    const visualParts = [];
    for (const col of cols) {
      if (/^机位\/运镜[：:]/.test(col)) {
        camera = col.replace(/^机位\/运镜[：:]\s*/, "").trim();
      } else if (/^台词[：:]/.test(col)) {
        const rawDiag = col.replace(/^台词[：:]\s*/, "").trim();
        const dm = rawDiag.match(/^([^：:]{1,20})[：:]\s*(.+)$/);
        if (dm) {
          speaker = dm[1].trim();
          dialogue = dm[2].trim();
        } else {
          dialogue = rawDiag;
        }
      } else if (!shot_type) {
        shot_type = col;
      } else {
        visualParts.push(col);
      }
    }
    parsed.push({
      panel_index: Number(m[1]) || (parsed.length + 1),
      shot_type,
      camera,
      visual: visualParts.join("；") || shot_type,
      dialogue,
      speaker,
    });
  }
  return parsed.slice(0, 4);
}

export function buildSequentialPanelKeyframePrompt({
  panel,
  panelIndex,
  totalPanels,
  prevPanel = null,
  segSummary = "",
  style = "",
  ratio = "16:9 (Widescreen)",
  bible = "",
  lockedCharacterNames = [],
  lockedSceneNames = [],
  customPrompt = "",
  promptMode = "append",
}) {
  const visual = String(panel?.opening_frame_prompt || panel?.image_prompt || panel?.visual || panel?.action || segSummary || "").trim();
  const shotType = String(panel?.shot_type || "").trim();
  const camera = String(panel?.camera || panel?.camera_move || "").trim();
  const panelText = [shotType, camera, visual, panel?.dialogue || ""].filter(Boolean).join(" ");
  const safeStyle = sanitizeStyleForNonBurstShot(style, panelText);
  const openingDiscipline = `【I2V 0.00s 起始帧原则（严禁提前画高潮结果）】本图将直接作为第 ${panelIndex}/${totalPanels} 镜视频的第 0.00 秒起帧：严格画该镜头「刚切入/动作起势瞬间」的画面状态，严禁提前画出镜头中后段才发生的强光爆炸、雷电特效或终态高潮表情，把动态爆发留给视频模型演绎。`;
  const continuityLock = panelIndex > 1 && prevPanel
    ? `【跨镜视觉连续性硬锁（紧承上一镜）】第 1 张参考图是紧邻上一镜（第 ${panelIndex - 1}/${totalPanels} 镜）的真实起帧画面：本镜必须 100% 延续上一镜的昼夜天色、环境雾气与冷暖色温基调、角色五官发型服饰（严禁换衣或增减配饰）、道具完整几何结构（例如石碑/器物表面的凹槽孔洞数量与排布必须前后完全一致，严禁前一镜光面、后一镜突现孔洞）以及空间方位关系，仅按下方本镜机位自然切景。`
    : "";
  const fullFrameGuard = `纯电影单格全画幅画面（${ratio}），严禁多格拼图、分屏白边、漫画框线、文字气泡或水印。`;
  const isReplace = String(promptMode || "append").trim().toLowerCase() === "replace";
  const shotDesc = (panel?.opening_frame_prompt || panel?.image_prompt)
    ? visual
    : [
        shotType ? `景别：${shotType}` : "",
        camera ? `机位/构图：${camera}` : "",
        visual,
      ].filter(Boolean).join("；");
  const castLine = lockedCharacterNames.length || lockedSceneNames.length
    ? `角色与场景锁定：${[lockedCharacterNames.join("、"), lockedSceneNames.join("、")].filter(Boolean).join("；")}，外貌服饰与场景材质严格一致。`
    : "";
  return [
    isReplace ? String(customPrompt || "").trim() : "",
    openingDiscipline,
    continuityLock,
    shotDesc ? `本镜 0.00s 画面：${shotDesc}` : "",
    !isReplace && String(customPrompt || "").trim() ? `补充要求：${String(customPrompt || "").trim()}` : "",
    safeStyle ? `画面风格：${safeStyle}` : "",
    castLine,
    bible && panelIndex === 1 ? `世界观与角色要点：${String(bible).slice(0, 160)}` : "",
    fullFrameGuard,
  ].filter(Boolean).join("\n");
}

export function dedupeImageRefs(refs) {
  const out = [];
  const seen = new Set();
  for (const ref of refs) {
    if (!ref) continue;
    const key = assetRefIdentity(ref) || (typeof ref === "string" ? ref : JSON.stringify(ref));
    if (!key || seen.has(key)) continue;
    seen.add(key);
    out.push(ref);
  }
  return out;
}

