import { normalizeOrderedBeats } from "../director.mjs";
import { normalizeDialogueEntries } from "../format_standards.mjs";
import { assetRefIdentity, resolvePreviousSegmentLastFrame } from "../state.mjs";

export function isExplicitEmptyDialogueInput(raw) {
  if (Array.isArray(raw)) return raw.length === 0;
  if (typeof raw === "string") {
    const text = raw.trim();
    if (!text.startsWith("[")) return false;
    try {
      const parsed = JSON.parse(text);
      return Array.isArray(parsed) && parsed.length === 0;
    } catch {
      return false;
    }
  }
  return false;
}

export function extractGenerationMode(outputs) {
  for (const item of outputs || []) {
    if (!item) continue;
    const key = String(item.key || "").toLowerCase();
    if (key === "mode" && typeof item.value === "string" && item.value.trim()) {
      return item.value.trim();
    }
    if (key === "request") {
      const raw = item.value;
      if (raw && typeof raw === "object" && typeof raw.mode === "string" && raw.mode.trim()) {
        return raw.mode.trim();
      }
      if (typeof raw === "string" && raw.trim().startsWith("{")) {
        try {
          const parsed = JSON.parse(raw);
          if (parsed && typeof parsed.mode === "string" && parsed.mode.trim()) {
            return parsed.mode.trim();
          }
        } catch {
          // ignore malformed request text
        }
      }
    }
  }
  return null;
}

export function resolveRefDisplayName(ref, fallbackLabel, series, generatedAssets) {
  const prefix = series ? `${series}-` : "";
  const stripPrefix = (name) => {
    const s = String(name || "").trim();
    if (!s) return "";
    return prefix && s.startsWith(prefix) ? s.slice(prefix.length).trim() : s;
  };
  if (ref && typeof ref === "object") {
    const direct = stripPrefix(ref.assetName || ref.name || ref.label);
    if (direct) return direct;
    if (ref.assetId && Array.isArray(generatedAssets)) {
      const matched = generatedAssets.find((item) => item?.ref?.assetId === ref.assetId);
      const matchedName = stripPrefix(matched?.name || matched?.ref?.assetName);
      if (matchedName) return matchedName;
    }
  } else if (typeof ref === "string" && Array.isArray(generatedAssets)) {
    const matched = generatedAssets.find((item) => item?.url === ref || item?.ref === ref);
    const matchedName = stripPrefix(matched?.name || matched?.ref?.assetName);
    if (matchedName) return matchedName;
  }
  return fallbackLabel;
}


export function sameImageSource(left, right) {
  if (!left || !right) return false;
  if (left.assetId && right.assetId) {
    return String(left.assetId) === String(right.assetId)
      && (left.assetVersion == null || right.assetVersion == null
        || String(left.assetVersion) === String(right.assetVersion));
  }
  const leftUrl = typeof left === "string" ? left : (left.url || left.previewUrl);
  const rightUrl = typeof right === "string" ? right : (right.url || right.previewUrl);
  return Boolean(leftUrl && leftUrl === rightUrl) || assetRefIdentity(left) === assetRefIdentity(right);
}

export function pickRetakeAssets(available, pinned, role) {
  if (!Array.isArray(pinned) || !pinned.length) return null;
  const filtered = pinned.map(({ assetId, assetVersion }) => {
    const ref = available.find(item => item?.assetId === assetId && item?.assetVersion === assetVersion);
    if (!ref || !assetId || !Number.isInteger(assetVersion) || assetVersion < 1) {
      throw new PreflightError("UNKNOWN_ASSET_REF", `已登记的${role}图片版本已变更，请重新检查本集素材`);
    }
    // Only a pinned asset pointer: the child resolves ownership and bytes.
    // Do not carry old url/path/locator values or smuggled voice references.
    return { assetId, assetVersion, ...(typeof ref.assetName === "string" ? { assetName: ref.assetName } : {}) };
  });
  return { filtered, applied: true, matchedSelectors: filtered.map(ref => ref.assetId) };
}

export function parseBriefPanelLines(brief) {
  const lines = String(brief || "").replace(/\r\n/g, "\n").split("\n");
  const parsed = [];
  for (const rawLine of lines) {
    const line = rawLine.trim();
    const m = line.match(/^(?:S?\d+-)?(\d+)｜(.+)$/i);
    if (!m) continue;
    const cols = m[2].split("｜").map((c) => c.trim()).filter(Boolean);
    if (!cols.length) continue;
    let shot_type = "";
    let camera_move = "";
    let dialogue = "";
    let speaker = "";
    const visualParts = [];
    for (const col of cols) {
      if (/^(?:机位\/运镜|机位|运镜)[：:]/.test(col)) {
        camera_move = col.replace(/^(?:机位\/运镜|机位|运镜)[：:]\s*/, "").trim();
      } else if (/^(?:台词|对白)[：:]/.test(col)) {
        const dText = col.replace(/^(?:台词|对白)[：:]\s*/, "").trim();
        const sm = dText.match(/^([^：:（(]{1,16})[：:]\s*(.+)$/);
        if (sm && !/^(?:第一人称|内心|OS|心声)/i.test(sm[1])) {
          speaker = sm[1].trim();
          dialogue = sm[2].trim();
        } else {
          dialogue = dText;
        }
      } else if (!shot_type && col.length <= 24) {
        shot_type = col;
      } else {
        visualParts.push(col);
      }
    }
    const visual = visualParts.join("，").trim();
    if (visual || dialogue) {
      parsed.push({
        order: Number(m[1]) || (parsed.length + 1),
        shot_type,
        camera_move,
        visual,
        dialogue,
        speaker,
      });
    }
  }
  return parsed;
}

export function deriveBeatsFromSegment(plannedSeg, brief, { explicitBrief = false } = {}) {
  const parsedFromBrief = parseBriefPanelLines(brief);
  if (explicitBrief && parsedFromBrief.length > 0) {
    return parsedFromBrief;
  }
  if (Array.isArray(plannedSeg?.panels) && plannedSeg.panels.length > 0) {
    return plannedSeg.panels
      .filter((p) => p && typeof p === "object" && (p.visual || p.action || p.summary || p.dialogue))
      .map((p, idx) => ({
        order: Number(p.panel_index) || (idx + 1),
        shot_type: String(p.shot_type || "").trim(),
        camera_move: String(p.camera || p.camera_move || "").trim(),
        visual: String(p.visual || p.action || p.summary || "").trim(),
        dialogue: String(p.dialogue || "").trim(),
        speaker: String(p.speaker || "").trim(),
        ...(Number.isFinite(Number(p.duration_sec)) && Number(p.duration_sec) > 0
          ? { duration_sec: Number(p.duration_sec) }
          : {}),
      }));
  }
  return parsedFromBrief;
}

export function computePanelDurations(totalSeconds, panelCount) {
  const count = Math.max(1, panelCount);
  const minTotal = count * 3;
  const target = Math.max(minTotal, Math.min(30, Math.round(Number(totalSeconds) || minTotal)));
  const base = Math.floor(target / count);
  const rem = target - base * count;
  const durations = [];
  for (let i = 0; i < count; i++) {
    durations.push(base + (i >= count - rem ? 1 : 0));
  }
  return durations;
}

export function extractPanelBriefLine(beat, idx) {
  const bits = [
    beat?.shot_type ? String(beat.shot_type).trim() : "",
    beat?.camera_move || beat?.camera ? `机位/运镜：${String(beat.camera_move || beat.camera).trim()}` : "",
    beat?.visual || beat?.action || beat?.summary ? String(beat.visual || beat.action || beat.summary).trim() : "",
    beat?.dialogue ? `台词：${beat.speaker ? `${beat.speaker}：` : ""}${String(beat.dialogue).trim()}` : "",
  ].filter(Boolean);
  return `${idx + 1}｜${bits.join("｜")}`;
}

export function filterVoiceEntriesForPanel(voiceEntries, panelText, speakerName) {
  if (!Array.isArray(voiceEntries) || !voiceEntries.length) return [];
  const haystack = `${speakerName || ""}\n${panelText || ""}`;
  const matched = voiceEntries.filter((entry) => {
    const cleanName = String(entry?.name || "")
      .replace(/[（(][^）)]*[）)]/g, "")
      .replace(/·.*$/, "")
      .trim();
    if (!cleanName) return false;
    return haystack.includes(cleanName) || (speakerName && (speakerName.includes(cleanName) || cleanName.includes(speakerName)));
  });
  return matched.length ? matched : voiceEntries;
}

export function normalizeBriefPanelRecords(parsedBeats, segment) {
  return parsedBeats.map((b, idx) => ({
    panel_index: idx + 1,
    panel_no: `${segment.toUpperCase()}-${idx + 1}`,
    shot_type: b.shot_type || "",
    camera: b.camera_move || "",
    visual: b.visual || "",
    speaker: b.speaker || "",
    dialogue: b.dialogue || "",
  }));
}

export function summarizeBriefWithoutPanelLines(brief) {
  const lines = String(brief || "").replace(/\r\n/g, "\n").split("\n");
  const kept = lines.filter((raw) => {
    const t = raw.trim();
    if (!t) return false;
    if (/^(?:S?\d+-)?\d+｜/i.test(t)) return false;
    return true;
  });
  return kept.join("\n").trim();
}

export function stripInlineDialogueFromBrief(brief) {
  return String(brief || "")
    .replace(/\r\n/g, "\n")
    .split("\n")
    .map((line) => {
      const trimmed = line.trim();
      if (!trimmed) return "";
      if (/^(?:S?\d+-)?\d+｜/i.test(trimmed)) {
        return trimmed
          .split("｜")
          .filter((col) => !/^(?:台词|对白)[：:]/.test(col.trim()))
          .join("｜")
          .trim();
      }
      return line;
    })
    .filter((line) => line !== "")
    .join("\n")
    .trim();
}

export function distributeEntriesToPanels(entries, panelCount) {
  const buckets = Array.from({ length: panelCount }, () => []);
  const m = Array.isArray(entries) ? entries.length : 0;
  if (!m || panelCount <= 0) return buckets;
  if (m <= panelCount) {
    for (let k = 0; k < m; k++) buckets[k].push(entries[k]);
    return buckets;
  }
  for (let i = 0; i < panelCount; i++) {
    const start = Math.floor((i * m) / panelCount);
    const end = Math.floor(((i + 1) * m) / panelCount);
    for (let k = start; k < end; k++) buckets[i].push(entries[k]);
  }
  return buckets;
}

export const CROSS_SCENE_CUT_RE = /切上测灵高台|切上高台|转场|切换至|切到另一|闪回|回忆/;
export const SAME_SCENE_CONTINUITY_RE = /紧接上一段尾帧|延续上一段|同一排队区|原地延续/;

export function detectCrossSceneCutReason(epBefore, plannedSeg, prevSegmentId, brief) {
  const cutIn = String(plannedSeg?.director?.cut_in || "").trim();
  const sample = `${cutIn}\n${String(brief || "").slice(0, 260)}`;
  if (CROSS_SCENE_CUT_RE.test(sample) && !SAME_SCENE_CONTINUITY_RE.test(sample)) {
    return `本段存在明显跨空间硬切线索（${cutIn ? cutIn.slice(0, 36) : "转场/切上高台"}），已自动跳过上一段（${prevSegmentId}）尾帧防止旧构图污染`;
  }
  const prevLoc = Array.isArray(epBefore?.segments?.[prevSegmentId]?.asset_manifest?.location)
    ? epBefore.segments[prevSegmentId].asset_manifest.location.map((s) => String(s || "").trim()).filter(Boolean)
    : [];
  const curLoc = Array.isArray(plannedSeg?.asset_manifest?.location)
    ? plannedSeg.asset_manifest.location.map((s) => String(s || "").trim()).filter(Boolean)
    : [];
  if (prevLoc.length > 0 && curLoc.length > 0) {
    const prevSet = new Set(prevLoc);
    const hasOverlap = curLoc.some((loc) => prevSet.has(loc));
    if (!hasOverlap) {
      return `本段场景（${curLoc.join("/")}）与上一段（${prevSegmentId}：${prevLoc.join("/")}）无重叠，已自动跳过尾帧衔接`;
    }
  }
  return null;
}

