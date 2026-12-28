import {
  buildSegmentDirectorContext,
  buildStyleLockBlock,
  buildSubjectStateBlock,
  buildTemporalBeatsBlock,
  formatDirectorTreatmentBlock,
  normalizeOrderedBeats,
} from "../director.mjs";
import {
  MAX_SPEAKERS_PER_SEGMENT,
  MAX_VOICES_PER_SEGMENT,
  buildAudioConstraintBlock,
  buildCharacterDialogueBlock,
  formatStandardPromptBlock,
  isCalmNonBurstShot,
  matchSpeakerToIndexedRef,
  normalizeDialogueEntries,
  resolveFormatPreset,
  sanitizeStyleForNonBurstShot,
} from "../format_standards.mjs";
import { buildH3StructuredPromptBlock } from "../h3_prompt_compiler.mjs";
import { PreflightError, resolveSelectedAssets, validateSegmentPreflight } from "../preflight.mjs";
import { extractFinalByType, extractTexts, runBoundScene, saveMediaAsset } from "../sdk.mjs";
import { audioMode, dialogueVoiceBindings, frameDuration, mixDialogue, prepareDialogue, rejectAutomaticSfx, silentH3Prompt } from "../segment_audio.mjs";
import { buildAutoReviewEntry, isAutoReviewSource, runAutoAudioReview, runAutoVisualReview } from "./review.mjs";
import { buildSingleFrameImagePrompt } from "./storyboard.mjs";
import {
  assetRefIdentity,
  auditEpisodeAssetCoverage,
  compactAudioReview,
  compactVisualReview,
  filterPropsForContext,
  resolveSegmentAssetBindings,
  createEmptyEpisode,
  createEmptySeries,
  episodeKey,
  episodeLabel,
  episodeStoreKey,
  legacyTakes,
  loadDoc,
  normalizeMpOption,
  normalizeRatioOption,
  pruneTakes,
  resolveInheritedContext,
  resolvePreviousSegmentLastFrame,
  safeId,
  seriesStoreKey,
  snapshotTake,
  sortSegmentIds,
  syncSummary,
  updateDoc,
} from "../state.mjs";

function isExplicitEmptyDialogueInput(raw) {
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

function extractGenerationMode(outputs) {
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

function resolveRefDisplayName(ref, fallbackLabel, series, generatedAssets) {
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


function sameImageSource(left, right) {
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

function pickRetakeAssets(available, pinned, role) {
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

function parseBriefPanelLines(brief) {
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

function deriveBeatsFromSegment(plannedSeg, brief, { explicitBrief = false } = {}) {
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

function computePanelDurations(totalSeconds, panelCount) {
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

function extractPanelBriefLine(beat, idx) {
  const bits = [
    beat?.shot_type ? String(beat.shot_type).trim() : "",
    beat?.camera_move || beat?.camera ? `机位/运镜：${String(beat.camera_move || beat.camera).trim()}` : "",
    beat?.visual || beat?.action || beat?.summary ? String(beat.visual || beat.action || beat.summary).trim() : "",
    beat?.dialogue ? `台词：${beat.speaker ? `${beat.speaker}：` : ""}${String(beat.dialogue).trim()}` : "",
  ].filter(Boolean);
  return `${idx + 1}｜${bits.join("｜")}`;
}

function filterVoiceEntriesForPanel(voiceEntries, panelText, speakerName) {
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

function normalizeBriefPanelRecords(parsedBeats, segment) {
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

function summarizeBriefWithoutPanelLines(brief) {
  const lines = String(brief || "").replace(/\r\n/g, "\n").split("\n");
  const kept = lines.filter((raw) => {
    const t = raw.trim();
    if (!t) return false;
    if (/^(?:S?\d+-)?\d+｜/i.test(t)) return false;
    return true;
  });
  return kept.join("\n").trim();
}

function stripInlineDialogueFromBrief(brief) {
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

function distributeEntriesToPanels(entries, panelCount) {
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

const CROSS_SCENE_CUT_RE = /切上测灵高台|切上高台|转场|切换至|切到另一|闪回|回忆/;
const SAME_SCENE_CONTINUITY_RE = /紧接上一段尾帧|延续上一段|同一排队区|原地延续/;

function detectCrossSceneCutReason(epBefore, plannedSeg, prevSegmentId, brief) {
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

export async function runSegment({ framework, inputs, log, runId, signal }) {
  rejectAutomaticSfx(inputs);
  if (signal?.aborted) throw new Error("RUN_CANCELLED: 本次分段已取消");
  const retake = inputs._operator_retake_refs;
  const candidateOnly = Boolean(retake && typeof retake === "object" && !Array.isArray(retake));
  const series = safeId(inputs.series, "剧集名");
  const episodeNo = safeId(inputs.episode_no, "集号");
  const segment = safeId(inputs.segment, "段号");
  if (inputs.shots !== undefined && inputs.shots !== null && inputs.shots !== "") {
    validateSegmentPreflight({ inputs });
  }
  const key = episodeKey(series, episodeNo);
  const label = episodeLabel(series, episodeNo);

  if (inputs.shots !== undefined && inputs.shots !== null && inputs.shots !== "") {
    throw new Error("Tela 不支持 shots/storyboard；请用 brief 提交每段剧情描述");
  }

  const { doc: existingEpDoc, value: epBefore } = await loadDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
  );
  if (!existingEpDoc || !existingEpDoc.value) {
    throw new Error("请先在工作台创建这一集，再提交分段");
  }
  const { value: seriesDoc } = await loadDoc(framework, seriesStoreKey(series), () => createEmptySeries(series));
  const inherited = resolveInheritedContext(inputs, epBefore, seriesDoc);
  const formatPreset = resolveFormatPreset(inherited.format_preset, inherited.format_overrides);
  const plannedSeg = epBefore.segments?.[segment];
  const orderedBeats = normalizeOrderedBeats(inputs.beats);
  const inputBriefRaw = typeof inputs.brief === "string" ? inputs.brief.trim() : "";
  const storedBriefRaw = typeof plannedSeg?.brief === "string" ? plannedSeg.brief.trim() : "";
  const explicitBriefChanged = Boolean(inputBriefRaw && inputBriefRaw !== storedBriefRaw);
  const rawBrief = inputBriefRaw || storedBriefRaw;
  const rawRoute = String(inputs.production_route || "").trim().toLowerCase();
  const productionRoute = (rawRoute === "first_frame_refs" || rawRoute === "i2va_refs") ? "first_frame_refs" : "ref2va";
  const rawSplitMode = String(inputs.panel_split_mode || "").trim().toLowerCase();
  const panelSplitMode = productionRoute === "first_frame_refs"
    ? (rawSplitMode === "per_panel" ? "per_panel" : "first_panel")
    : "none";
  const isFirstFrameRefsRoute = productionRoute === "first_frame_refs";
  const isPerPanelRoute = isFirstFrameRefsRoute && panelSplitMode === "per_panel";
  const prelimSeconds = Number(inputs.target_seconds ?? plannedSeg?.target_seconds) || formatPreset.recommendedSegmentSeconds;
  const beatsInfo = buildTemporalBeatsBlock(orderedBeats, rawBrief, prelimSeconds);
  const brief = rawBrief || beatsInfo.derivedBrief;
  const effectiveRatio = normalizeRatioOption(
    inherited.ratio,
    formatPreset.defaultRatio || "9:16 (Portrait Widescreen)",
  );
  const effectiveMp = normalizeMpOption(inherited.mp, "0.98");
  validateSegmentPreflight({
    inputs,
    effectiveRatio,
    effectiveMp,
    formatPreset,
    brief,
  });
  if (!inherited.bible) {
    throw new Error("这一集还没有全局设定：请先在工作台创建这一集。");
  }
  const generatedAssets = Array.isArray(seriesDoc?.generated_assets) ? seriesDoc.generated_assets : [];
  const castSelection = pickRetakeAssets(inherited.character_assets, retake?.cast, "角色")
    || resolveSelectedAssets(inherited.character_assets, inputs.cast, {
      fieldLabel: "角色资产（cast）", inputKey: "cast", seriesName: series,
    });
  const locationSelection = pickRetakeAssets(inherited.scene_assets, retake?.location, "场景")
    || resolveSelectedAssets(inherited.scene_assets, inputs.location ?? inputs.scene_ids, {
      fieldLabel: "场景资产（location）", inputKey: "location", seriesName: series,
    });
  const propSelection = pickRetakeAssets(inherited.prop_assets, retake?.props, "道具")
    || resolveSelectedAssets(inherited.prop_assets, inputs.props ?? inputs.prop_ids, {
      fieldLabel: "道具资产（props）", inputKey: "props", seriesName: series,
    });
  const hasExplicitCastSelection = Boolean(retake?.cast) || inputs.cast !== undefined || (Array.isArray(inputs.character_assets) && inputs.character_assets.length > 0);
  const hasExplicitLocationSelection = Boolean(retake?.location) || inputs.location !== undefined || inputs.scene_ids !== undefined || (Array.isArray(inputs.scene_assets) && inputs.scene_assets.length > 0);
  const hasExplicitPropSelection = Boolean(retake?.props) || inputs.props !== undefined || inputs.prop_ids !== undefined || (Array.isArray(inputs.prop_assets) && inputs.prop_assets.length > 0);
  const hasExplicitDialogue = inputs.dialogue != null && inputs.dialogue !== "";
  const explicitEmptyDialogue = hasExplicitDialogue && isExplicitEmptyDialogueInput(inputs.dialogue);
  const earlyExplicitDialogueEntries = hasExplicitDialogue ? normalizeDialogueEntries(inputs.dialogue) : [];
  const earlyExplicitSpeakers = Array.from(
    new Set(earlyExplicitDialogueEntries.map((entry) => entry.speaker).filter(Boolean)),
  );
  const earlyExplicitDialogueText = earlyExplicitDialogueEntries
    .map((entry) => (entry.speaker ? `${entry.speaker}：${entry.line}` : entry.line))
    .join("\n");
  const segContextText = `${brief || ""}
${Array.isArray(plannedSeg?.dialogue_lines) ? plannedSeg.dialogue_lines.join("\n") : ""}
${earlyExplicitDialogueText}
${typeof inputs.director_notes === "string" ? inputs.director_notes : ""}
${plannedSeg?.director_review?.director_notes || ""}`;
  const segmentBinding = resolveSegmentAssetBindings({
    characterAssets: castSelection.filtered,
    sceneAssets: locationSelection.filtered,
    propAssets: propSelection.filtered,
    contextText: segContextText,
    speakers: Array.from(new Set([...(Array.isArray(plannedSeg?.speakers) ? plannedSeg.speakers : []), ...earlyExplicitSpeakers])),
    seriesName: series,
    savedManifest: plannedSeg?.asset_manifest || null,
    explicitCast: hasExplicitCastSelection,
    explicitLocation: hasExplicitLocationSelection,
    explicitProps: hasExplicitPropSelection,
  });
  const activeCharacterAssets = segmentBinding.characterAssets;
  const activeSceneAssets = segmentBinding.sceneAssets;
  const activePropAssets = segmentBinding.propAssets;
  const autoExcludedProps = segmentBinding.excludedProps;
  const autoExcludedAssets = segmentBinding.excludedAssets;


  const explicitContinuity = typeof inputs.continuity_note === "string" ? inputs.continuity_note.trim() : "";
  const dirCtx = buildSegmentDirectorContext(epBefore, segment, sortSegmentIds);
  const continuity = explicitContinuity || dirCtx.autoContinuity;
  const directorBlock = formatDirectorTreatmentBlock({
    directorStyle: inherited.director_style || formatPreset.defaultDirectorStyle,
    directorTreatment: inherited.director_treatment,
  });
  const explicitDirectorNotes = typeof inputs.director_notes === "string" ? inputs.director_notes.trim() : "";
  const pendingReviewNotes = plannedSeg?.director_review?.pendingRetake
    ? String(plannedSeg.director_review.director_notes || "").trim()
    : "";
  const directorNotes = explicitDirectorNotes || pendingReviewNotes;
  const usedPendingReviewNotes = !explicitDirectorNotes && Boolean(pendingReviewNotes);
  const sceneInputs = {
    ratio: effectiveRatio,
    mp: effectiveMp,
  };
  const requestedPrevFrameMode = typeof inputs.prev_frame_mode === "string"
    ? inputs.prev_frame_mode.trim().toLowerCase()
    : "reference";
  const explicitInheritPrev = inputs.inherit_prev_last_frame === true;
  const inheritPrevLastFrame = inputs.inherit_prev_last_frame === false
    ? false
    : (explicitInheritPrev || requestedPrevFrameMode === "first_frame");
  const availablePreviousFrame = resolvePreviousSegmentLastFrame(epBefore, segment);
  const rawPreviousFrame = inheritPrevLastFrame ? availablePreviousFrame : null;
  const prevFrameSkippedReason = !inheritPrevLastFrame && availablePreviousFrame
    ? `默认不承接上一段（${availablePreviousFrame.prevSegment}）尾帧（短剧快切以角色定妆、场景与本段分镜图为主锚；如需连续单镜头尾帧衔接，请显式传入 inherit_prev_last_frame=true）`
    : ((rawPreviousFrame && !explicitInheritPrev && requestedPrevFrameMode === "reference")
      ? detectCrossSceneCutReason(epBefore, plannedSeg, rawPreviousFrame.prevSegment, brief)
      : null);
  const previousFrame = prevFrameSkippedReason ? null : rawPreviousFrame;
  const explicitStoryboardInput = inputs.storyboard_image ?? null;
  const explicitStoryboardRef = Array.isArray(explicitStoryboardInput)
    ? (explicitStoryboardInput[0] || null)
    : (explicitStoryboardInput || null);
  const explicitKeyframeInput = inputs.keyframe_image ?? inputs.first_frame_image ?? null;
  const explicitKeyframeRef = Array.isArray(explicitKeyframeInput)
    ? (explicitKeyframeInput[0] || null)
    : (explicitKeyframeInput || null);

  let segmentStoryboardImage = explicitStoryboardRef || plannedSeg?.storyboard_image || null;
  let segmentKeyframeImage = plannedSeg?.keyframe_image || null;
  let autoGeneratedStoryboardImage = false;
  if (!segmentStoryboardImage && !segmentKeyframeImage && !explicitKeyframeRef) {
    if (inputs.auto_generate_storyboard_image === true) {
      const effectiveStyleForSb = String(inherited.style || formatPreset.defaultStyle || "").trim();
      const sbPrompt = buildSingleFrameImagePrompt({
        summary: brief,
        action: brief,
        shotType: plannedSeg?.director?.shot_type || "电影感近景/特写",
        cameraMove: plannedSeg?.director?.camera_move || "节奏推进",
        style: effectiveStyleForSb,
        ratio: effectiveRatio,
        bible: inherited.bible,
        customPrompt: inherited.custom_prompt,
        promptMode: inherited.prompt_mode,
      });
      const sbRefs = [
        ...activeCharacterAssets,
        ...activeSceneAssets,
        ...activePropAssets,
      ].slice(0, 16);
      log?.("info", "当前分段缺少分镜图，自动补绘 9:16 单格全画幅分镜关键帧", {
        episode: label,
        segment,
        ratio: effectiveRatio,
        refCount: sbRefs.length,
      });
      let sbImgRes;
      try {
        sbImgRes = await runBoundScene(framework, {
          scene: "image",
          inputValues: {
            provider: "auto",
            prompt: sbPrompt,
            ratio: effectiveRatio,
            mp: "1",
            skip_crop: "true",
            ...(sbRefs.length ? { images: sbRefs } : {}),
          },
          title: `${label} ${segment} 自动补分镜图`,
        });
      } catch (sbErr) {
        const sbErrMsg = String(sbErr?.message ?? sbErr);
        const isTelaRefBlocked = sbRefs.length > 0 && (
          /TELA_MEDIA_UNVERIFIED/i.test(sbErrMsg)
          || (/Tela\s*serve/i.test(sbErrMsg) && /references/i.test(sbErrMsg))
        );
        if (!isTelaRefBlocked) throw sbErr;
        log?.("warn", "自动补分镜图带参考图回退 Tela 被拒，自动改用无参考图直出重绘单格分镜", {
          episode: label,
          segment,
          error: sbErrMsg.slice(0, 200),
        });
        sbImgRes = await runBoundScene(framework, {
          scene: "image",
          inputValues: {
            provider: "auto",
            prompt: sbPrompt,
            ratio: effectiveRatio,
            mp: "1",
            skip_crop: "true",
          },
          title: `${label} ${segment} 自动补分镜图（纯文本回退）`,
        });
      }
      const rawSbImg = sbImgRes.images?.[0] || null;
      if (!rawSbImg) {
        throw new Error(`自动补绘分镜图失败（${segment}）：图像场景未返回有效图片`);
      }
      const savedSbImg = await saveMediaAsset(framework, {
        name: `${series}-ep${episodeNo}-${segment}-分镜图`,
        runId: sbImgRes.runId,
        outputKey: "result",
        mediaIndex: 0,
        mediaValue: rawSbImg,
        log,
      });
      segmentStoryboardImage = savedSbImg;
      segmentKeyframeImage = savedSbImg;
      autoGeneratedStoryboardImage = true;
    } else if (inputs.require_storyboard_image === true) {
      throw new Error(
        `当前分段（${segment}）缺少分镜图：I2V 与 Ref2V 均应以分镜图为视觉主锚。请先运行 generate_storyboard 生成本集分镜图，或在 run_segment 中设置 auto_generate_storyboard_image=true 自动补图。`,
      );
    }
  }

  // 分镜图（含 1–4 格分镜表与单格分镜图）默认作为 Ref2VA 构图与分镜节奏主锚传入视频模型；
  // 仅在 I2VA 首帧硬锁定（first_frame）时禁止把多格分镜表直接锁作第 0 帧。
  const panelCount = Number(plannedSeg?.panel_count);
  const boardMode = plannedSeg?.storyboard_mode || epBefore.storyboard?.mode;
  const isMultiPanelSheet = Boolean(segmentStoryboardImage) && !autoGeneratedStoryboardImage && !explicitStoryboardRef
    && (panelCount > 1 || (panelCount !== 1 && boardMode === "sheet"));
  const isMultiPanelAlias = (ref) => isMultiPanelSheet && sameImageSource(ref, segmentStoryboardImage);
  const videoStoryboardImage = segmentStoryboardImage;
  const plannedKeyframeRef = requestedPrevFrameMode === "keyframe"
    ? ([segmentKeyframeImage, isMultiPanelSheet ? null : videoStoryboardImage].find(ref => ref && !isMultiPanelAlias(ref)) || null)
    : null;
  const activeKeyframeRef = explicitKeyframeRef && !isMultiPanelAlias(explicitKeyframeRef) ? explicitKeyframeRef : plannedKeyframeRef;
  const prevLastFrame = previousFrame && !isMultiPanelAlias(previousFrame.lastFrame) ? previousFrame : null;
  const wantsFirstFrameLock = requestedPrevFrameMode === "first_frame";
  const wantsKeyframeLock = Boolean(explicitKeyframeRef) || requestedPrevFrameMode === "keyframe";
  const useFirstFrameRefsFirstPanel = isFirstFrameRefsRoute && !isPerPanelRoute;
  const useKeyframeFirstFrame = Boolean(activeKeyframeRef) || (useFirstFrameRefsFirstPanel && Boolean(segmentKeyframeImage || (!isMultiPanelSheet && videoStoryboardImage) || isMultiPanelSheet));
  const usePrevLastFirstFrame = !useKeyframeFirstFrame && wantsFirstFrameLock && prevLastFrame?.exactEnd === true;
  const useFirstFrameLock = useKeyframeFirstFrame || usePrevLastFirstFrame || isPerPanelRoute;
  const firstFrameSource = isPerPanelRoute
    ? "storyboard_panels"
    : (useFirstFrameRefsFirstPanel
      ? (explicitKeyframeRef ? "keyframe" : (isMultiPanelSheet ? "storyboard_panel_1_crop" : "storyboard_single_frame"))
      : (useKeyframeFirstFrame ? "keyframe" : (usePrevLastFirstFrame ? "prev_last_frame" : null)));
  const prevFrameModeUsed = isFirstFrameRefsRoute
    ? (isPerPanelRoute ? "per_panel_first_frame" : "first_frame_refs")
    : (useKeyframeFirstFrame ? "keyframe" : (usePrevLastFirstFrame ? "first_frame" : "reference"));
  const prevFrameModeFallback = isFirstFrameRefsRoute
    ? null
    : (wantsKeyframeLock && !activeKeyframeRef
      ? (isMultiPanelSheet
        ? "本段为多格分镜表，不能作为 I2VA 首帧硬锁；已自动改用 Ref2VA 模式并以分镜图作为构图主锚发送。"
        : "未找到本段关键帧/分镜参考图，已自动回退为 reference 模式。")
      : (wantsFirstFrameLock && !prevLastFrame
        ? "未找到上一段尾帧（例如首段 s01），已自动回退为 reference 模式。"
        : (wantsFirstFrameLock && !useKeyframeFirstFrame && prevLastFrame && !prevLastFrame.exactEnd
          ? "上一段仅有旧版近尾采样，已降为参考图，不做精确首帧锁定。" : null)));
  const keepRefsWithFirstFrame = isFirstFrameRefsRoute;
  const headRefEntries = (useFirstFrameLock && !keepRefsWithFirstFrame)
    ? []
    : [
        ...activeCharacterAssets.map((ref, idx) => {
          const displayName = resolveRefDisplayName(ref, `角色${idx + 1}`, series, generatedAssets);
          return {
            ref,
            role: "character",
            name: displayName,
            label: `角色定妆参考图（${displayName}）`,
          };
        }),
        ...activeSceneAssets.map((ref, idx) => {
          const displayName = resolveRefDisplayName(ref, `场景${idx + 1}`, series, generatedAssets);
          return {
            ref,
            role: "scene",
            name: displayName,
            label: `场景参考图（${displayName}）`,
          };
        }),
        ...activePropAssets.map((ref, idx) => {
          const displayName = resolveRefDisplayName(ref, `道具${idx + 1}`, series, generatedAssets);
          return {
            ref,
            role: "prop",
            name: displayName,
            label: `核心道具参考图（${displayName}）`,
          };
        }),
      ];
  const hasSequentialKeyframes = plannedSeg?.panel_keyframes_source === "sequential_keyframes"
    && Array.isArray(plannedSeg?.panel_keyframes)
    && plannedSeg.panel_keyframes.length > 0
    && plannedSeg.panel_keyframes.every((kf) => Boolean(kf?.ref));
  const availPanelRefSlots = Math.max(0, 9 - headRefEntries.length - (prevLastFrame ? 1 : 0));
  const useSequentialPanelsInRef2va = !isFirstFrameRefsRoute
    && !useFirstFrameLock
    && !explicitStoryboardRef
    && hasSequentialKeyframes
    && plannedSeg.panel_keyframes.length <= 4
    && plannedSeg.panel_keyframes.length <= availPanelRefSlots;
  const tailRefEntries = (useFirstFrameLock && !keepRefsWithFirstFrame)
    ? []
    : [
        ...(useSequentialPanelsInRef2va
          ? plannedSeg.panel_keyframes.map((kf, idx) => ({
              ref: kf.ref,
              role: "storyboard_panel",
              panelIndex: Number(kf.panelIndex) || (idx + 1),
              name: `${segment}-镜${Number(kf.panelIndex) || (idx + 1)}`,
              label: `第 ${Number(kf.panelIndex) || (idx + 1)} 镜全画幅构图参考图（${segment} 镜${Number(kf.panelIndex) || (idx + 1)}）`,
            }))
          : (videoStoryboardImage && !isPerPanelRoute
            ? [{ ref: videoStoryboardImage, role: "storyboard", name: segment, label: `本段分镜参考图（${segment}）` }]
            : [])),
        ...(prevLastFrame && !isPerPanelRoute
          ? [{
              ref: prevLastFrame.lastFrame,
              role: "prev_last_frame",
              name: prevLastFrame.prevSegment,
              label: `上一段（${prevLastFrame.prevSegment}）${prevLastFrame.exactEnd ? "尾帧" : "近尾采样"}衔接参考图（延续该帧的主体结构、服装、姿态与场景光影）`,
            }]
          : []),
      ];
  const headBudget = Math.max(0, 9 - tailRefEntries.length);
  const explicitRefs = candidateOnly ? [...(retake.cast || []), ...(retake.location || []), ...(retake.props || [])] : [];
  const isExplicit = (ref) => explicitRefs.some(item => item.assetId === ref?.assetId && item.assetVersion === ref?.assetVersion);
  const allowedHeads = headRefEntries.filter(entry => !(videoStoryboardImage && sameImageSource(entry.ref, videoStoryboardImage)));
  if (explicitRefs.length) allowedHeads.sort((a, b) => Number(isExplicit(b.ref)) - Number(isExplicit(a.ref)));
  const refEntries = (useFirstFrameLock && !keepRefsWithFirstFrame) ? [] : [...allowedHeads.slice(0, headBudget), ...tailRefEntries];
  // The same pinned image may also exist in an inherited slot or the prior tail.
  // Canonicalize every occurrence before delivery to the child asset resolver.
  const assetRefs = refEntries.map(({ ref }) =>
    isExplicit(ref) ? { assetId: ref.assetId, assetVersion: ref.assetVersion } : ref);
  if (explicitRefs.some(item => !assetRefs.some(ref => ref?.assetId === item.assetId && ref?.assetVersion === item.assetVersion))) {
    throw new PreflightError("RETAKE_REFERENCE_UNAVAILABLE", "本段当前模式不能采用全部指定参考图，请核对参考素材");
  }
  const prevFrameUsed = usePrevLastFirstFrame || refEntries.some(entry => entry.role === "prev_last_frame");
  let autoSplitPanelKeyframes = null;
  let autoSplitPanelKeyframesSource = null;
  if (useFirstFrameRefsFirstPanel && !isPerPanelRoute) {
    let resolvedFirst = explicitKeyframeRef || (hasSequentialKeyframes ? plannedSeg.panel_keyframes[0].ref : (!isMultiPanelSheet ? (segmentKeyframeImage || videoStoryboardImage) : null));
    if (hasSequentialKeyframes && !explicitKeyframeRef) {
      autoSplitPanelKeyframes = plannedSeg.panel_keyframes;
      autoSplitPanelKeyframesSource = "sequential_keyframes";
    }
    if (!resolvedFirst && isMultiPanelSheet && inputs.dry_run !== true) {
      const cachedPanels = Array.isArray(plannedSeg?.panel_keyframes) ? plannedSeg.panel_keyframes : [];
      const cacheMatchesSheet = cachedPanels.length > 0 && cachedPanels[0]?.ref
        && (!plannedSeg?.panel_keyframes_source || plannedSeg.panel_keyframes_source === "sequential_keyframes" || sameImageSource(plannedSeg.panel_keyframes_source, segmentStoryboardImage));
      if (cacheMatchesSheet) {
        resolvedFirst = cachedPanels[0].ref;
        autoSplitPanelKeyframes = cachedPanels;
        autoSplitPanelKeyframesSource = plannedSeg?.panel_keyframes_source || segmentStoryboardImage || null;
      } else if (typeof framework?.localExport?.writePlan === "function") {
        const splitRes = await framework.localExport.writePlan({
          kind: "split-storyboard-panels",
          image: segmentStoryboardImage,
          expectedCount: Number.isFinite(panelCount) && panelCount >= 1 ? panelCount : 3,
          ratio: sceneInputs.ratio,
          title: `${label}-${segment}`,
        });
        if (Array.isArray(splitRes?.panels) && splitRes.panels[0]?.ref) {
          resolvedFirst = splitRes.panels[0].ref;
          autoSplitPanelKeyframes = splitRes.panels;
          autoSplitPanelKeyframesSource = segmentStoryboardImage || null;
        }
      }
    }
    if (resolvedFirst) sceneInputs.first_frame = [resolvedFirst];
    if (assetRefs.length) sceneInputs.references = assetRefs;
  } else if (useKeyframeFirstFrame && activeKeyframeRef && !isPerPanelRoute) {
    sceneInputs.first_frame = [activeKeyframeRef];
  } else if (usePrevLastFirstFrame && prevLastFrame) {
    sceneInputs.first_frame = [prevLastFrame.lastFrame];
  } else if (assetRefs.length && !isPerPanelRoute) {
    sceneInputs.references = assetRefs;
  }
  const explicitInputVoices = Array.isArray(inputs.voice_reference_audio) && inputs.voice_reference_audio.length
    ? inputs.voice_reference_audio
    : [];
  const boundCharacterVoiceEntries = [];
  for (let idx = 0; idx < activeCharacterAssets.length; idx++) {
    const charRef = activeCharacterAssets[idx];
    if (charRef && typeof charRef === "object" && charRef.voiceRef) {
      const displayName = resolveRefDisplayName(charRef, `角色${idx + 1}`, series, generatedAssets);
      boundCharacterVoiceEntries.push({
        ref: charRef.voiceRef,
        name: displayName,
        label: `角色绑定音色（${displayName}${charRef.voiceNote ? `｜${charRef.voiceNote}` : ""}）`,
        source: "character_bound",
      });
    }
  }
  const mergedVoiceEntries = [];
  const seenVoiceIds = new Set();
  const pushVoiceEntry = (entry) => {
    const vid = assetRefIdentity(entry?.ref);
    if (!vid || seenVoiceIds.has(vid)) return;
    seenVoiceIds.add(vid);
    mergedVoiceEntries.push(entry);
  };
  for (let idx = 0; idx < explicitInputVoices.length; idx++) {
    const ref = explicitInputVoices[idx];
    const displayName = resolveRefDisplayName(ref, `音色${idx + 1}`, series, generatedAssets);
    pushVoiceEntry({ ref, name: displayName, label: `角色参考音色（${displayName}）`, source: "input" });
  }
  for (const boundEntry of boundCharacterVoiceEntries) {
    pushVoiceEntry(boundEntry);
  }
  if (!explicitInputVoices.length) {
    for (let idx = 0; idx < inherited.voice_reference_audio.length; idx++) {
      const ref = inherited.voice_reference_audio[idx];
      const displayName = resolveRefDisplayName(ref, `音色${idx + 1}`, series, generatedAssets);
      pushVoiceEntry({ ref, name: displayName, label: `角色参考音色（${displayName}）`, source: "inherited" });
    }
  }
  const parsedBriefPanelBeats = parseBriefPanelLines(brief);
  const derivedPanelBeats = orderedBeats.length ? [] : deriveBeatsFromSegment(plannedSeg, brief, { explicitBrief: explicitBriefChanged });
  const effectiveH3BeatsRaw = orderedBeats.length
    ? (Array.isArray(inputs.beats) && inputs.beats.length ? inputs.beats : orderedBeats)
    : derivedPanelBeats;
  const effectiveH3Beats = explicitEmptyDialogue
    ? effectiveH3BeatsRaw.map((beat) => ({ ...beat, dialogue: "", speaker: "" }))
    : effectiveH3BeatsRaw;
  const derivedDialogueLines = [];
  const derivedSpeakers = [];
  for (const beat of effectiveH3Beats) {
    const rawLine = beat?.dialogue ? String(beat.dialogue).trim() : "";
    const sp = beat?.speaker ? String(beat.speaker).trim() : "";
    if (sp && !derivedSpeakers.includes(sp)) derivedSpeakers.push(sp);
    if (!rawLine) continue;
    let clean = rawLine;
    if (sp) {
      const bareSp = sp.replace(/[（(][^）)]*[）)]/g, "").trim();
      const candidates = [sp, ...(bareSp && bareSp !== sp ? [bareSp] : [])];
      for (const cand of candidates) {
        const esc = cand.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
        const m = rawLine.match(new RegExp(`^${esc}(?:\\s*[（(][^）)]*[）)])?\\s*[：:]\\s*(.+)$`));
        if (m && m[1]) {
          clean = m[1].trim();
          break;
        }
      }
      derivedDialogueLines.push(`${sp}：${clean}`);
    } else {
      derivedDialogueLines.push(clean);
    }
  }
  const activeSegmentSpeakers = Array.from(
    new Set([
      ...earlyExplicitSpeakers,
      ...derivedSpeakers,
      ...(Array.isArray(plannedSeg?.speakers) ? plannedSeg.speakers : []),
    ]),
  );
  let prioritizedVoices = mergedVoiceEntries;
  if (mergedVoiceEntries.length > MAX_VOICES_PER_SEGMENT && activeSegmentSpeakers.length > 0) {
    const explicitEntries = mergedVoiceEntries.filter((entry) => entry.source === "input");
    const nonExplicit = mergedVoiceEntries.filter((entry) => entry.source !== "input");
    const speakingMatched = [];
    const otherEntries = [];
    for (const entry of nonExplicit) {
      const matched = activeSegmentSpeakers.some((sp) => matchSpeakerToIndexedRef(sp, [entry]) !== null);
      if (matched) speakingMatched.push(entry);
      else otherEntries.push(entry);
    }
    prioritizedVoices = [...explicitEntries, ...speakingMatched, ...otherEntries];
  }
  const voiceRefEntries = prioritizedVoices.slice(0, MAX_VOICES_PER_SEGMENT);
  const boundVoicesUsed = voiceRefEntries
    .filter((entry) => entry.source === "character_bound")
    .map((entry) => entry.name);
  // Timbre references belong exclusively to the audio.cpp voice executor.
  const audioRefsForPrompt = [];
  const characterRefEntries = refEntries.filter((entry) => entry.role === "character");
  const hasStoredDialogueEntries = Array.isArray(plannedSeg?.dialogue_entries) && plannedSeg.dialogue_entries.length > 0;
  const storedDialogueEntries = hasStoredDialogueEntries ? plannedSeg.dialogue_entries : [];
  const storedEntrySpeakers = Array.from(
    new Set(storedDialogueEntries.map((entry) => String(entry?.speaker || "").trim()).filter(Boolean)),
  );
  const storedDialogueSource = (explicitBriefChanged && derivedDialogueLines.length)
    ? derivedDialogueLines
    : (hasStoredDialogueEntries
      ? storedDialogueEntries
      : (derivedDialogueLines.length ? derivedDialogueLines : plannedSeg?.dialogue_lines));
  const storedSpeakersSource = (explicitBriefChanged && derivedSpeakers.length)
    ? derivedSpeakers
    : (hasStoredDialogueEntries
      ? (storedEntrySpeakers.length ? storedEntrySpeakers : plannedSeg?.speakers)
      : (derivedSpeakers.length ? derivedSpeakers : plannedSeg?.speakers));
  const dialogueInfo = buildCharacterDialogueBlock({
    dialogueInput: inputs.dialogue,
    plannedDialogueLines: explicitEmptyDialogue ? [] : storedDialogueSource,
    plannedSpeakers: explicitEmptyDialogue ? [] : storedSpeakersSource,
    voiceRefEntries: audioRefsForPrompt,
    characterRefEntries,
    allowNarration: formatPreset.allowNarration === true,
    allowInnerMonologue: formatPreset.allowInnerMonologue !== false,
  });
  const segmentAudioMode = audioMode(inputs, dialogueInfo.entries);
  const voiceBindings = dialogueVoiceBindings(dialogueInfo.entries, voiceRefEntries);
  const missingVoiceSpeakers = [...new Set(voiceBindings.filter(b => !b.reference && b.speaker).map(b => b.speaker))];
  const voiceAlignmentWarnings = segmentAudioMode === "external" && missingVoiceSpeakers.length
    ? [`角色（${missingVoiceSpeakers.join("、")}）未匹配到本人参考音色；audio.cpp 使用 voice_design，跨段音色尚未锁定。`]
    : [];
  if (inputs.bgm_audio) throw new Error("BGM_NOT_IN_SEGMENT: BGM 请通过整集 audio.cpp/core.music 音轨入口提供，短剧默认禁BGM");
  const explicitDialogueOverride = hasExplicitDialogue
    || Boolean(!explicitBriefChanged && hasStoredDialogueEntries);
  const briefForPrompt = (explicitDialogueOverride && !explicitBriefChanged)
    ? stripInlineDialogueFromBrief(brief)
    : brief;
  if (hasExplicitDialogue && dialogueInfo.entries.length) {
    const explicitSpeakers = Array.from(
      new Set(dialogueInfo.entries.map((entry) => entry.speaker).filter(Boolean)),
    );
    if (explicitSpeakers.length > MAX_SPEAKERS_PER_SEGMENT) {
      validateSegmentPreflight({ inputs, effectiveRatio, effectiveMp, formatPreset, brief, explicitDialogueSpeakers: explicitSpeakers });
    }
  }
  const wanted = Number(inputs.target_seconds ?? beatsInfo.plannedDurationSec ?? plannedSeg?.target_seconds);
  const seconds = Number.isFinite(wanted) && wanted >= 1 && wanted <= 120
    ? Math.round(wanted)
    : formatPreset.recommendedSegmentSeconds;
  sceneInputs.time = Math.min(30, Math.max(2, seconds));
  const maxRecommendedSec = Number(formatPreset.maxRecommendedSegmentSeconds || 0);
  const durationWarning = (maxRecommendedSec > 0 && sceneInputs.time > maxRecommendedSec)
    ? `本段目标时长 ${sceneInputs.time}s 超出当前体裁（${formatPreset.key}）推荐上限（≤${maxRecommendedSec}s），过长单段容易导致人物/画风漂移与拖沓，建议控制在 ${formatPreset.recommendedSegmentSeconds}s 左右（每段 1–4 镜硬切，单段不超过 ${maxRecommendedSec}s）。`
    : null;
  if (durationWarning) {
    log("warn", "单段时长超出体裁推荐快切上限", { episode: label, segment, seconds: sceneInputs.time, maxRecommendedSec });
  }
  const requestedShotMode = typeof inputs.shot_mode === "string" ? inputs.shot_mode.trim().toLowerCase() : "";
  const shotMode = (requestedShotMode === "fast_cut" || requestedShotMode === "single_shot" || sceneInputs.time <= 3)
    ? "fast_cut"
    : "standard";

  const segmentVisualContext = [
    brief,
    ...effectiveH3Beats.map((b) => [b?.shot_type, b?.visual, b?.action].filter(Boolean).join(" ")),
  ].join("\n");
  const effectiveSegmentStyle = sanitizeStyleForNonBurstShot(
    inherited.style || formatPreset.defaultStyle || "",
    segmentVisualContext,
  );
  const styleLockInfo = buildStyleLockBlock({
    style: effectiveSegmentStyle,
    styleLock: inherited.style_lock,
    styleNegative: inherited.style_negative || formatPreset.styleLockNegative,
  });
  const subjectStateInfo = buildSubjectStateBlock(inputs.subject_state ?? plannedSeg?.subject_state);
  const audioConstraintBlock = buildAudioConstraintBlock({
    allowBackgroundMusic: formatPreset.allowBackgroundMusic === true,
  });

  // 画面与表演最优先：先给导演返工指令、本段核心画面与多镜头硬切结构，再给台词与参考图锚定，最后附精简全局约束
  const parts = [];
  const isReplacePromptMode = inherited.prompt_mode === "replace";
  const useH3StructuredPrompt = inputs.h3_structured_prompt !== false && !inherited.raw_prompt && !isReplacePromptMode;
  const h3Compiled = useH3StructuredPrompt
    ? buildH3StructuredPromptBlock({
        useFirstFrameLock,
        hasLastFrame: Boolean(inputs.last_frame_image || inputs.last_frame),
        durationSec: sceneInputs.time,
        brief: briefForPrompt,
        orderedBeats: effectiveH3Beats,
        dialogueLines: dialogueInfo.entries.length
          ? dialogueInfo.entries.map((entry) => (entry.speaker ? `${entry.speaker}：${entry.line}` : entry.line))
          : (hasExplicitDialogue ? [] : (Array.isArray(plannedSeg?.dialogue_lines) ? plannedSeg.dialogue_lines : [])),
        dialogueEntries: dialogueInfo.entries,
        speakerBindings: dialogueInfo.speakerBindings,
        refEntries,
        voiceRefEntries: audioRefsForPrompt,
        style: effectiveSegmentStyle,
        allowBackgroundMusic: formatPreset.allowBackgroundMusic === true,
        allowInnerMonologue: formatPreset.allowInnerMonologue !== false,
        shotMode,
        allowHybridMode: isFirstFrameRefsRoute,
        explicitDialogueOverride,
      })
    : null;

  const lockedShotCount = beatsInfo.beatTimeline?.length > 0
    ? beatsInfo.beatTimeline.length
    : (derivedPanelBeats.length > 0
      ? derivedPanelBeats.length
      : (Number.isFinite(panelCount) && panelCount >= 1 && panelCount <= 4 && videoStoryboardImage
        ? Math.round(panelCount)
        : 0));

  const sanitizeBareMediaTags = (raw) => String(raw || "").replace(/<(Audio|Picture|Video|Image)\s*>/gi, (_, tag) => {
    const lower = String(tag).toLowerCase();
    if (lower === "audio") return "对应音频参考";
    if (lower === "video") return "对应视频参考";
    return "对应图片参考";
  });
  const safeDirectorNotes = directorNotes ? sanitizeBareMediaTags(directorNotes) : "";
  const safeCustomPrompt = inherited.custom_prompt ? sanitizeBareMediaTags(inherited.custom_prompt) : "";
  if (inherited.raw_prompt) {
    const rawParts = [inherited.raw_prompt];
    if (refEntries.length && !inherited.raw_prompt.includes("<Picture ")) {
      const mappingLines = refEntries.map((entry, idx) => `<Picture ${idx + 1}>：${entry.label}`);
      rawParts.push("【参考图编号对照】\n" + mappingLines.join("\n"));
    }
    sceneInputs.prompt = rawParts.join("\n\n");
  } else {
    // 画面与表演最优先：先给导演返工指令/外部自定义提示词、本段核心画面与多镜头硬切结构，再给台词与参考图锚定，最后附精简全局约束
    const parts = [];
    if (safeDirectorNotes) {
      parts.push("【导演现场讲戏与返工指令（本条最高优先执行）】\n" + safeDirectorNotes);
    }
    if (safeCustomPrompt) {
      parts.push(
        (isReplacePromptMode
          ? "【外部自定义提示词（完全接管内置默认标准）】\n"
          : "【外部自定义提示词（高于默认标准，冲突时以本段为准）】\n")
        + safeCustomPrompt,
      );
    }
    const slimBrief = (useH3StructuredPrompt && derivedPanelBeats.length > 0)
      ? summarizeBriefWithoutPanelLines(briefForPrompt)
      : briefForPrompt;
    parts.push(
      (useH3StructuredPrompt && derivedPanelBeats.length > 0)
        ? "【本段导演调度摘要】\n" + (slimBrief || briefForPrompt)
        : "【这一段要拍什么】\n" + briefForPrompt,
    );
    if (continuity) parts.push("【上一段结束时的画面状态】\n" + continuity);

    if (!isReplacePromptMode) {
      if (shotMode === "fast_cut") {
        parts.push(
          `【${sceneInputs.time} 秒单镜头快切纪律】本段为高频正反打/爽点快切单镜头：严格只拍 1 个高冲击单一景别与 1 个利落情绪/动作爆点，起手即进入高张力表演，严禁在 ${sceneInputs.time} 秒内自行多切镜导致人物瞬移或崩脸。`,
        );
      } else if (lockedShotCount > 0) {
        parts.push(
          `【镜头数与分镜严格 1:1 锁定（必须恰好 ${lockedShotCount} 个 [Shot]）】本段已给定 ${lockedShotCount} 格分镜/节拍，最终视频提示词必须输出恰好 ${lockedShotCount} 个硬切镜头（[Shot 1] 到 [Shot ${lockedShotCount}]），严格按顺序一一对应分镜图第 1..${lockedShotCount} 格与下方对应 Beat；严禁把单个 Beat 或单格分镜再拆成多个 [Shot]（绝对不要多出 [Shot ${lockedShotCount + 1}]），也严禁合并少于 ${lockedShotCount} 个；同一 Beat 内的主体衔接与情绪推进请在同一 [Shot] 内连续描述，每个镜头只聚焦清晰视觉主体、具体物理动作与面部微表情变化。`,
        );
      } else {
        parts.push(
          "【多镜头硬切结构（单段最多 4 镜，严禁强揉一镜到底）】本段可按戏剧节拍拆为 1–4 个干净硬切镜头（[Shot 1]、[Shot 2]…，最多 4 镜）；凡涉及景别大跳、正反打或切换主体，必须使用独立硬切镜头呈现，严禁靠推拉绕肩甩镜强行揉成一镜到底；每个镜头只聚焦 1 个清晰视觉主体、具体物理动作与面部微表情变化，避免抽象不可拍概念。",
        );
      }
    }

    if (beatsInfo.block) {
      parts.push(beatsInfo.block);
    }
    if (dialogueInfo.block) {
      if (hasExplicitDialogue && dialogueInfo.entries.length > 0) {
        parts.push("【台词优先级声明】以下显式传入的 dialogue 数组为本段唯一权威台词，覆盖 brief 或分镜格中的任何冲突台词。");
      }
      parts.push(dialogueInfo.block);
    }
    if (subjectStateInfo.block) {
      parts.push(subjectStateInfo.block);
    }

    if (useFirstFrameRefsFirstPanel) {
      parts.push(
        "【首帧硬锁定 + 参考图/音色混合模式（I2VA+Ref2VA 新路线）】本段 [Shot 1] 的 0.00s 起帧已硬锁定为 first_frame（不占参考图编号）；请 100% 顺应首帧构图、光影、角色五官与纹理自然起势微动，同时严格按已提供的参考图编号保持角色/场景/道具一致性，按已提供的参考音色编号锁定对应角色原声对白音色，严禁开场扭身、穿模或跳切重构。",
      );
    } else if (useKeyframeFirstFrame) {
      parts.push(
        "【单镜头关键帧首帧硬锁定（I2V 高精度保脸模式）】本段首帧已严格锁定为本镜头专属高清关键帧图；请直接从该帧构图、人物精致五官建模与光影自然起势运动，严禁开场跳切、重构背景、换人或脸部降级漂移。",
      );
    } else if (usePrevLastFirstFrame && prevLastFrame) {
      parts.push(
        `【首帧硬锁定衔接】本段首帧已严格锁定为上一段（${prevLastFrame.prevSegment}）的尾帧画面；请直接从该定格姿态、构图与光影自然延续动作，严禁开场跳切、重构场景或退回前置状态。`,
      );
    } else if (refEntries.length) {
      const mappingLines = refEntries.map((entry, idx) => `<Picture ${idx + 1}>：${entry.label}`);
      parts.push(
        "【参考图编号对照（严格按编号引用对应角色、场景、道具与分镜，不得错配或调换）】\n"
        + mappingLines.join("\n"),
      );
      const storyboardIdx = refEntries.findIndex((entry) => entry.role === "storyboard");
      const panelRefMappings = refEntries
        .map((entry, idx) => (entry.role === "storyboard_panel" ? `[Shot ${entry.panelIndex || 1}]=<Picture ${idx + 1}>` : null))
        .filter(Boolean);
      if (panelRefMappings.length > 0 && storyboardIdx < 0) {
        parts.push(
          `【Ref2V 多张全画幅逐镜锚定（单次整段生成，声画一体连贯）】\n`
          + `- 逐镜全画幅构图锁定：${panelRefMappings.join("，")}；请严格按顺序一次性连续生成整段 ${sceneInputs.time}s 视频，每个 [Shot] 从对应参考图的机位角度、站位、光影与道具孔槽几何起势运动，整段共享同一环境底噪、流畅运动惯性与自然 J-cut 声画过渡，严禁停顿真空、分格线或白边。\n`
          + `- 肢体与状态约束：手部必须自然连着手臂与躯干（严禁浮空断手）；道具发光点位严格固定（如仅最底孔亮光，严禁漂移到顶部）；围观群演保持自然差异化微动，避免泥土灰团粒子。\n`
          + "- 颜值与场景锁：人物五官骨相、发型与服饰细节严格对齐角色定妆参考图，空间材质与道具外观严格对齐场景/道具参考图。",
        );
      } else if (storyboardIdx >= 0) {
        parts.push(
          `【Ref2V 分镜构图主锚与参考图分工（必须严格执行）】\n`
          + `- 构图与机位主锚：严格以 <Picture ${storyboardIdx + 1}>（本段分镜参考图）作为本镜头的画面构图、景别、机位角度、人物站位、光影氛围与动作起势基准，从该分镜构图自然起势运动，严禁无视分镜图随意更改景别或站位。\n`
          + `- 起帧朝向与站位硬锁定（防前 2 秒扭身穿模）：[Shot 1] 的 0.00s 起帧机位、角色朝向（正面/侧面/背面）、左右站位与手部姿态必须 100% 顺应 <Picture ${storyboardIdx + 1}> 分镜第 1 格画面并自然起势微动；严禁写与分镜第 1 格相反的机位（如分镜为正面低机位跟拍却写反打背影），严禁在开场 1 秒内要求角色原地 180° 扭身或垂直下沉出画，严禁让静止围观群演同步做镜像克隆抬袖捂嘴等夸张起手动作。\n`
          + (isMultiPanelSheet
            ? `- 严禁多格分屏：虽然 <Picture ${storyboardIdx + 1}> 为多格分镜表，但成片必须是连续无边框的全画幅视频；请按分镜格顺序依次硬切呈现每个镜头，每一时刻只呈现一幅完整画面，严禁在视频中出现分格线、白边、漫画框或同时拼屏展示多格。\n`
            : "")
          + (lockedShotCount > 0
            ? `- 镜头数严格对齐：本段共 ${lockedShotCount} 格分镜，提示词必须严格输出恰好 ${lockedShotCount} 个 [Shot]（[Shot 1]..[Shot ${lockedShotCount}]），逐格一一对应，严禁私自多拆或合并镜头。\n`
            : "")
          + "- 颜值与场景锁：人物五官骨相、发型与服饰细节严格对齐角色定妆参考图，空间材质与道具外观严格对齐场景/道具参考图。",
        );
      }
    }

    if (useH3StructuredPrompt) {
      if (dirCtx.position) {
        parts.push(`【本段节奏位置】${dirCtx.position}${dirCtx.nextCutHint ? `｜${dirCtx.nextCutHint}` : ""}`);
      }
      if (inherited.bible) {
        parts.push("【这一集的全局设定】\n" + inherited.bible.slice(0, 320));
      }
    } else {
      const rhythmLines = [
        `全集位置：${dirCtx.position}`,
        dirCtx.beatRole ? `本段戏剧功能：${dirCtx.beatRole}` : "",
        dirCtx.emotionArc ? `情绪曲线：${dirCtx.emotionArc}` : "",
        dirCtx.nextCutHint ? `下段衔接预留：${dirCtx.nextCutHint}` : "",
      ].filter(Boolean);
      if (rhythmLines.length) {
        parts.push("【本段在全集中的节奏定位】\n" + rhythmLines.join("\n"));
      }
      if (inherited.bible) {
        parts.push("【这一集的全局设定】\n" + inherited.bible);
      }
    }
    if (!isReplacePromptMode) {
      if (styleLockInfo.applied && styleLockInfo.block) {
        parts.push(styleLockInfo.block);
      }
      if (directorBlock) {
        parts.push(
          useH3StructuredPrompt
            ? "【导演阐述与视听语言】" + (inherited.director_style || formatPreset.defaultDirectorStyle || "") + (inherited.director_treatment ? `｜${inherited.director_treatment.slice(0, 220)}` : "")
            : "【导演阐述与视听语言（严格统一摄影、光影、表演与声画调性）】\n" + directorBlock,
        );
      }
      if (inherited.symbolic_prop_mode) {
        parts.push(
          "【文字道具符号化保底（默认开启）】严禁在画面中渲染任何可读中英文文字、悬浮文字光幕/全息契约面板、具体金额或复杂印文；若剧情提及此类元素，请直接编译改写为无字发光几何符文、醒目色块或留白实体道具本体，文字交由后期 overlays 叠加，勿将禁令本身照抄进视频提示词。",
        );
      }
      if (useH3StructuredPrompt) {
        parts.push(
          `【内容制作标准】${formatPreset.label}（单段推荐 ${formatPreset.recommendedSegmentSeconds}s；拒绝静音 MV 感，`
          + (formatPreset.allowBackgroundMusic === false ? "全程无背景音乐/配乐，仅保留角色原声对白与音效；" : "")
          + "【人物建模与精致颜值跨镜锁定】严格保持定妆图五官、发型、服饰与材质）。",
        );
      } else {
        parts.push(formatStandardPromptBlock(formatPreset.key, "segment", inherited.format_overrides));
      }
      if (audioConstraintBlock) {
        parts.push(audioConstraintBlock);
      }
      if (h3Compiled?.block) {
        parts.push(h3Compiled.block);
      }
      const h3PreserveNote = h3Compiled?.block
        ? "；若目标引擎为 Tela/MiniMax-H3，请严格保留上方 MiniMax-H3 Official Structured Prompt 的标准英文字段头（subject_definitions/detailed_description/overall_soundscape/non_diegetic_music 或 integrated_multimodal_description）、[Shot N] At MM:SS.mmm 时间轴与 <d>[Chinese] ...</d> 对白标签；且 <d>[Chinese] ...</d> 标签内的中文台词必须逐字保留原中文汉字，严禁翻译成英文。"
        : "。";
      const shotConvergenceRule = lockedShotCount > 0
        ? `严格锁定恰好 ${lockedShotCount} 个 [Shot]（[Shot 1]..[Shot ${lockedShotCount}]）与分镜格一一对应、严禁在单个 Beat 内再拆新镜头或合并少于 ${lockedShotCount} 个`
        : "1–4 镜硬切、每镜聚焦单一清晰主体与动作";
      parts.push(
        `【提示词编译收敛原则】以上包含大量上下文与约束，请先消化、去重并裁决冲突，只提炼本段镜头真正可见/可听的正向拍摄语言（${shotConvergenceRule}），严禁将【…】元标题、未出镜背景科普或负向禁令清单照抄进最终视频提示词${h3PreserveNote}`,
      );
    }
    sceneInputs.prompt = parts.join("\n\n");
  }

  sceneInputs.audio = "none";
  sceneInputs.prompt = silentH3Prompt(sceneInputs.prompt);
  if (inputs.dry_run === true) {
    const segAssetCoverage = auditEpisodeAssetCoverage({
      segments: plannedSeg ? { [segment]: { ...plannedSeg, storyboard_image: segmentStoryboardImage || plannedSeg.storyboard_image || null } } : {},
      characterAssets: activeCharacterAssets,
      seriesName: series,
    });
    const assetWarnings = [...segAssetCoverage.warnings];
    if (!segmentStoryboardImage && !segmentKeyframeImage && !explicitKeyframeRef && !assetWarnings.some((w) => w.includes("缺少分镜图"))) {
      assetWarnings.unshift(`当前分段 ${segment} 缺少分镜图锚定，画面构图与连贯性可能漂移。`);
    }
    const hasFirstFrame = Boolean(sceneInputs.first_frame?.length)
      || (isFirstFrameRefsRoute && Boolean(hasSequentialKeyframes || segmentStoryboardImage || explicitKeyframeRef));
    const mode = isFirstFrameRefsRoute && hasFirstFrame
      ? "I2VA_Ref2VA"
      : (useFirstFrameLock ? "I2VA" : (assetRefs.length ? "Ref2VA" : "T2VA"));
    let panelPlans = null;
    if (isPerPanelRoute && effectiveH3Beats.length > 0) {
      const pDurations = computePanelDurations(sceneInputs.time, effectiveH3Beats.length);
      panelPlans = effectiveH3Beats.slice(0, 4).map((beat, idx) => {
        const panelLine = extractPanelBriefLine(beat, idx);
        const pVoices = filterVoiceEntriesForPanel(voiceRefEntries, panelLine, beat?.speaker || "");
        return {
          panelIndex: idx + 1,
          durationSec: pDurations[idx],
          speaker: beat?.speaker || "",
          line: panelLine,
          audioRefs: pVoices.map((v, vi) => ({ audio: `<Audio ${vi + 1}>`, name: v.name })),
        };
      });
    }
    const dryPayload = {
      action: "run_segment",
      dryRun: true,
      episode: label,
      episodeKey: key,
      segment,
      productionRoute,
      panelSplitMode,
      ...(panelPlans ? { panelPlans } : {}),
      audioMode: segmentAudioMode,
      sceneInputsPreview: {
        audio: "none",
        time: sceneInputs.time,
        ratio: sceneInputs.ratio,
        mp: sceneInputs.mp,
        mode,
        hasFirstFrame,
        refCount: assetRefs.length,
        audioRefCount: 0,
        promptLength: sceneInputs.prompt.length,
        prompt: sceneInputs.prompt,
      },
      refMapping: refEntries.map((entry, idx) => ({
        picture: `<Picture ${idx + 1}>`,
        role: entry.role,
        label: entry.label,
      })),
      voiceRefs: voiceRefEntries.map((entry, idx) => ({ index: idx + 1, name: entry.name, label: entry.label })),
      voiceBindings,
      speakerBindings: dialogueInfo.speakerBindings || [],
      excludedAssets: autoExcludedAssets,
      excludedProps: autoExcludedProps,
      assetWarnings,
      voiceAlignmentWarnings,
      narrationViolations: dialogueInfo.narrationViolations || [],
      prevFrameDecision: {
        used: prevFrameUsed,
        prevSegment: prevFrameUsed ? prevLastFrame.prevSegment : (availablePreviousFrame?.prevSegment || null),
        mode: prevFrameModeUsed,
        ...(firstFrameSource ? { firstFrameSource } : {}),
        ...(prevFrameSkippedReason ? { skippedReason: prevFrameSkippedReason } : {}),
        ...(prevFrameModeFallback ? { fallback: prevFrameModeFallback } : {}),
      },
      h3ShotCount: h3Compiled ? h3Compiled.shotCount : null,
      lockedShotCount,
      assetManifest: segmentBinding.manifest,
    };
    return { ...dryPayload, outputs: dryPayload };
  }

  log("info", "开始出这一段", { episode: label, segment, productionRoute, panelSplitMode, seconds: sceneInputs.time, ratio: sceneInputs.ratio, mp: sceneInputs.mp, refCount: assetRefs.length });
  const takeId = crypto.randomUUID();
  const { value: runningEp } = await updateDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
    (ep) => {
      if (!ep.segments || typeof ep.segments !== "object") ep.segments = {};
      const record = ep.segments[segment] ?? { segment };
      const takes = legacyTakes(record);
      const take = {
        takeId,
        at: new Date().toISOString(),
        status: "running",
        packageRunId: runId,
        sceneRunId: null,
        audioMode: segmentAudioMode,
        audioReceipt: null,
        dialogueFingerprint: null,
        productionRoute,
        panelSplitMode,
        files: [],
        outputs: [],
        wroteScript: true,
        ...(directorNotes ? { directorNotes } : {}),
        ...(candidateOnly ? { brief } : {}),
      };
      takes.push(take);
      pruneTakes(takes, candidateOnly ? record.activeTakeId : null);
      record.takes = takes;
      ep.segments[segment] = record;
      if (candidateOnly) return;
      record.brief = brief;
      if (explicitBriefChanged && parsedBriefPanelBeats.length > 0) {
        record.panels = normalizeBriefPanelRecords(parsedBriefPanelBeats, segment);
      }
      if (autoSplitPanelKeyframes && autoSplitPanelKeyframes.length > 0) {
        record.panel_keyframes = autoSplitPanelKeyframes;
        if (autoSplitPanelKeyframesSource) record.panel_keyframes_source = autoSplitPanelKeyframesSource;
      }
      if (hasExplicitDialogue && dialogueInfo.entries.length) {
        record.dialogue_lines = dialogueInfo.entries.map((entry) => (entry.speaker ? `${entry.speaker}：${entry.line}` : entry.line));
        record.dialogue_entries = dialogueInfo.entries;
        const spokenSpeakers = Array.from(new Set(dialogueInfo.entries.map((entry) => entry.speaker).filter(Boolean)));
        if (spokenSpeakers.length) record.speakers = spokenSpeakers;
        if (Array.isArray(record.panels) && record.panels.length && !explicitBriefChanged) {
          record.panels = record.panels.map((p) => ({ ...p, dialogue: "", speaker: "" }));
        }
      } else if (explicitEmptyDialogue) {
        record.dialogue_lines = [];
        record.dialogue_entries = [];
        record.brief = stripInlineDialogueFromBrief(brief);
        record.speakers = [];
        if (Array.isArray(record.panels) && record.panels.length) {
          record.panels = record.panels.map((p) => ({ ...p, dialogue: "", speaker: "" }));
        }
      }
      record.audioMode = segmentAudioMode;
      record.audioReceipt = null;
      record.dialogueFingerprint = null;
      record.target_seconds = sceneInputs.time;
      if (subjectStateInfo.text) record.subject_state = subjectStateInfo.text;
      if (explicitStoryboardRef) {
        record.storyboard_image = explicitStoryboardRef;
      }
      if (autoGeneratedStoryboardImage && segmentStoryboardImage) {
        record.storyboard_image = segmentStoryboardImage;
        record.keyframe_image = segmentKeyframeImage || segmentStoryboardImage;
        record.storyboard_mode = "single_frame";
        record.panel_count = 1;
      }
      snapshotTake(record, take);
    },
    log,
  );
  await syncSummary(framework, runningEp, log);

  let finishedRunId = null;
  let outputs = [];
  let files = [];
  let subClips = null;
  let splitPanelKeyframesUsed = autoSplitPanelKeyframes;
  let splitPanelKeyframesSourceUsed = autoSplitPanelKeyframesSource;
  let concatKfBundle = null;
  let segmentAudioReceipt = null;
  let prepared = null;
  let mixedDone = false;
  try {
    const plannedDurations = isPerPanelRoute
      ? computePanelDurations(sceneInputs.time, effectiveH3Beats.slice(0, 4).length)
      : [sceneInputs.time];
    if (segmentAudioMode !== "script") {
      prepared = await prepareDialogue({ framework, inputs, entries: dialogueInfo.entries, voiceEntries: voiceRefEntries,
        duration: plannedDurations.reduce((sum, sec) => sum + frameDuration(sec), 0), title: `${label} ${segment}`, signal });
    }
    if (isPerPanelRoute) {
      const panelBeats = effectiveH3Beats.slice(0, 4);
      if (!panelBeats.length) {
        throw new Error("per_panel 首帧路线需要至少 1–4 格分镜节拍（请在 brief 写明分镜行或先运行 generate_storyboard）");
      }
      const explicitPanelKfs = Array.isArray(inputs.panel_keyframes) ? inputs.panel_keyframes.filter(Boolean) : [];
      const cachedPanelsForPer = Array.isArray(plannedSeg?.panel_keyframes) ? plannedSeg.panel_keyframes : [];
      const perCacheValid = cachedPanelsForPer.length >= panelBeats.length
        && (!plannedSeg?.panel_keyframes_source || plannedSeg.panel_keyframes_source === "sequential_keyframes" || sameImageSource(plannedSeg.panel_keyframes_source, segmentStoryboardImage));
      let panelKeyframes = explicitPanelKfs.length
        ? explicitPanelKfs.map((ref, idx) => ({ panelIndex: idx + 1, ref }))
        : (perCacheValid ? cachedPanelsForPer : []);
      let resolvedPerSource = explicitPanelKfs.length
        ? "explicit"
        : (perCacheValid ? (plannedSeg?.panel_keyframes_source || segmentStoryboardImage || null) : null);
      if (panelKeyframes.length < panelBeats.length) {
        if (!segmentStoryboardImage || typeof framework?.localExport?.writePlan !== "function") {
          throw new Error("per_panel 模式缺少分镜图或 panel_keyframes，无法拆分单格首帧");
        }
        const splitRes = await framework.localExport.writePlan({
          kind: "split-storyboard-panels",
          image: segmentStoryboardImage,
          expectedCount: panelBeats.length,
          ratio: sceneInputs.ratio,
          title: `${label}-${segment}`,
        });
        panelKeyframes = Array.isArray(splitRes?.panels) ? splitRes.panels : [];
        resolvedPerSource = segmentStoryboardImage || null;
      }
      if (panelKeyframes.length < panelBeats.length) {
        throw new Error(`分镜拆格数量不足：需要 ${panelBeats.length} 格，实际获得 ${panelKeyframes.length} 格`);
      }
      splitPanelKeyframesUsed = panelKeyframes;
      splitPanelKeyframesSourceUsed = resolvedPerSource;
      const panelDurations = computePanelDurations(sceneInputs.time, panelBeats.length);
      const collectedSubClips = [];
      const collectedOutputs = [];
      const baseRefEntries = refEntries.filter((entry) => entry.role !== "storyboard" && entry.role !== "prev_last_frame");
      const panelBeatsHaveDialogue = panelBeats.some((b) => Boolean(b?.dialogue && String(b.dialogue).trim()));
      const perPanelUseEntries = dialogueInfo.entries.length > 0 && (explicitDialogueOverride || !panelBeatsHaveDialogue);
      const panelEntryBuckets = perPanelUseEntries
        ? distributeEntriesToPanels(dialogueInfo.entries, panelBeats.length)
        : null;

      for (let pIdx = 0; pIdx < panelBeats.length; pIdx++) {
        const beat = panelBeats[pIdx];
        const kfRef = panelKeyframes[pIdx]?.ref || panelKeyframes[pIdx];
        const pDur = panelDurations[pIdx];
        let panelLine;
        let pText;
        let pVoices;
        let pDialogueItems;
        let pDialogueEntries;
        let pOrderedBeat;
        if (panelEntryBuckets) {
          const pAssignedEntries = panelEntryBuckets[pIdx];
          panelLine = extractPanelBriefLine({ ...beat, dialogue: "", speaker: "" }, pIdx);
          pDialogueItems = pAssignedEntries.map((e) => (e.speaker ? `${e.speaker}：${e.line}` : e.line));
          pDialogueEntries = pAssignedEntries;
          const pSpeakerNames = Array.from(new Set(pAssignedEntries.map((e) => e.speaker).filter(Boolean))).join("、");
          pText = `${beat?.visual || ""}\n${pDialogueItems.join("\n")}\n${pSpeakerNames}`;
          pVoices = filterVoiceEntriesForPanel(voiceRefEntries, pText, pAssignedEntries[0]?.speaker || "");
          pOrderedBeat = { ...beat, duration_sec: pDur, dialogue: "", speaker: "" };
        } else {
          panelLine = extractPanelBriefLine(beat, pIdx);
          pText = `${beat?.visual || ""}\n${beat?.dialogue || ""}\n${beat?.speaker || ""}`;
          pVoices = filterVoiceEntriesForPanel(voiceRefEntries, pText, beat?.speaker || "");
          const rawSpoken = beat?.dialogue ? String(beat.dialogue).trim() : "";
          const stripSpeakerPrefix = (text, speaker) => {
            const sp = String(speaker || "").trim();
            if (sp) {
              const escaped = sp.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
              const spRe = new RegExp(`^${escaped}(?:\\s*[（(][^）)]*[）)])?\\s*[：:]\\s*(.+)$`);
              const sm = text.match(spRe);
              return sm && sm[1] ? sm[1].trim() : text;
            }
            return text;
          };
          const cleanSpoken = rawSpoken ? stripSpeakerPrefix(rawSpoken, beat?.speaker) : "";
          pDialogueItems = cleanSpoken
            ? [beat.speaker ? `${beat.speaker}：${cleanSpoken}` : cleanSpoken]
            : [];
          pDialogueEntries = cleanSpoken
            ? [{ speaker: beat?.speaker || "", line: cleanSpoken, mode: /(?:内心|OS|心声)/i.test(`${beat?.speaker || ""} ${rawSpoken}`) ? "inner_monologue" : "dialogue" }]
            : [];
          pOrderedBeat = { ...beat, duration_sec: pDur, ...(cleanSpoken ? { dialogue: cleanSpoken } : {}) };
        }
        const rawPanelStyle = inherited.style || formatPreset.defaultStyle || "";
        const panelStyle = sanitizeStyleForNonBurstShot(rawPanelStyle, pText);
        const panelStyleLockInfo = buildStyleLockBlock({
          style: panelStyle,
          styleLock: inherited.style_lock,
          styleNegative: inherited.style_negative || formatPreset.styleLockNegative,
        });
        const panelIsCalm = isCalmNonBurstShot(pText);
        pVoices = []; // Never condition H3 on audio timbre; voice refs were consumed by audio.cpp.
        const pH3 = buildH3StructuredPromptBlock({
          useFirstFrameLock: true,
          hasLastFrame: false,
          durationSec: pDur,
          brief: panelLine,
          orderedBeats: [pOrderedBeat],
          dialogueLines: pDialogueItems,
          dialogueEntries: pDialogueEntries,
          speakerBindings: pVoices.map((v, vi) => ({ speaker: v.name, audio: `<Audio ${vi + 1}>` })),
          refEntries: baseRefEntries,
          voiceRefEntries: pVoices,
          style: panelStyle,
          allowBackgroundMusic: formatPreset.allowBackgroundMusic === true,
          allowInnerMonologue: formatPreset.allowInnerMonologue !== false,
          shotMode: "fast_cut",
          allowHybridMode: true,
          explicitDialogueOverride: Boolean(panelEntryBuckets),
        });
        const panelPromptParts = [];
        if (safeDirectorNotes) panelPromptParts.push("【导演现场讲戏与返工指令（本条最高优先执行）】\n" + safeDirectorNotes);
        panelPromptParts.push("【本镜首帧硬锁定 + 参考图/音色混合模式（I2VA+Ref2VA）】本镜 0.00s 起帧已硬锁定为本分镜格 16:9 独立高清图（first_frame，不占参考图编号）；严格保留首帧构图、光影、角色五官、道具激活位置与纹理自然微动，严禁跳切或变形。");
        panelPromptParts.push(`【第 ${pIdx + 1}/${panelBeats.length} 镜拍摄简报（时长 ${pDur}s）】\n${panelLine}`);
        if (panelIsCalm) {
          panelPromptParts.push("【本镜状态克制锁】本镜严格保持当前光线色温与道具未激活状态直到镜头结束，严禁提前出现闪电、雷光、爆炸或剧烈色温跳变，以确保自然衔接到下一镜起帧。");
        }
        if (baseRefEntries.length) {
          panelPromptParts.push("【参考图编号对照】\n" + baseRefEntries.map((entry, ri) => `<Picture ${ri + 1}>：${entry.label}`).join("\n"));
        }
        if (pVoices.length) {
          panelPromptParts.push("【参考音色编号对照】\n" + pVoices.map((entry, vi) => `<Audio ${vi + 1}>：${entry.label}`).join("\n"));
        }
        if (panelStyleLockInfo.applied && panelStyleLockInfo.block) panelPromptParts.push(panelStyleLockInfo.block);
        if (audioConstraintBlock) panelPromptParts.push(audioConstraintBlock);
        panelPromptParts.push(pH3.block);
        panelPromptParts.push("【提示词编译收敛原则】只提炼本镜单一连续画面真正可见/可听的正向拍摄语言（严格 1 个 [Shot 1]），严禁抄入【…】元标题或负向禁令清单；保留 <d>[Chinese] ...</d> 原中文对白逐字不变。");

        const panelInputs = {
          time: pDur,
          ratio: sceneInputs.ratio,
          mp: sceneInputs.mp,
          target_fps: sceneInputs.target_fps,
          first_frame: [kfRef],
          ...(baseRefEntries.length ? { references: baseRefEntries.map((e) => e.ref) } : {}),
          audio: "none",
          prompt: silentH3Prompt(panelPromptParts.join("\n\n")),
        };
        const pRes = await runBoundScene(framework, {
          scene: "video",
          inputValues: panelInputs,
          title: `${label} ${segment} 镜${pIdx + 1}`,
          signal,
        });
        const pFiles = extractFinalByType(pRes.outputs, "video_list");
        if (!pFiles.length) throw new Error(`第 ${pIdx + 1} 镜跑完了但没有已归档视频`);
        collectedSubClips.push({
          panelIndex: pIdx + 1,
          runId: pRes.runId,
          files: pFiles,
          durationSec: pDur,
        });
        collectedOutputs.push(...(pRes.outputs || []));
      }

      subClips = collectedSubClips;
      finishedRunId = collectedSubClips[0].runId;
      outputs = collectedOutputs;
      files = collectedSubClips[0].files;
    } else {
      const res = await runBoundScene(framework, {
        scene: "video",
        inputValues: sceneInputs,
        title: label + " " + segment,
        signal,
      });
      finishedRunId = res.runId;
      outputs = res.outputs;
      files = extractFinalByType(outputs, "video_list");
      if (!files.length) throw new Error("这一段跑完了但没有已归档视频");
    }
    if (segmentAudioMode === "script") {
      segmentAudioReceipt = { mode: "script", dialogueFingerprint: null, sources: [] };
    } else {
      const mixed = await mixDialogue({ framework, prepared,
        clips: subClips ? subClips.map(c => ({ runId: c.runId, files: [c.files[0]] })) : [{ runId: finishedRunId, files: [files[0]] }],
        title: `${label} ${segment}`, signal });
      files = [mixed.file];
      outputs = [
        ...outputs.filter(item => !(item?.type === "video_list" && item?.key === "result")),
        { key: "result", type: "video_list", value: files },
      ];
      segmentAudioReceipt = mixed.audioReceipt;
      if (!dialogueInfo.entries.length) segmentAudioReceipt = { ...segmentAudioReceipt, dialogueFingerprint: null, sources: [] };
      segmentAudioReceipt = { ...segmentAudioReceipt, ticket: mixed.ticket || prepared.ticket };
      mixedDone = true;
      concatKfBundle = mixed;
    }
  } catch (error) {
    if (prepared?.ticket && !mixedDone && typeof framework?.localExport?.writePlan === "function") {
      await framework.localExport.writePlan({ kind: "segment-audio", phase: "cleanup", ticket: prepared.ticket })
        .catch((cleanupError) => log?.("warn", "本次失败音轨票据回收失败，保留供核查", {
          segment, ticket: prepared.ticket, error: String(cleanupError?.message ?? cleanupError).slice(0, 200),
        }));
    }
    const failedRes = await updateDoc(
      framework,
      episodeStoreKey(series, episodeNo),
      () => createEmptyEpisode(series, episodeNo),
      (ep) => {
        if (!ep.segments || typeof ep.segments !== "object") ep.segments = {};
        const record = ep.segments[segment];
        const take = record?.takes?.find(item => item.takeId === takeId);
        if (take) {
          Object.assign(take, {
            status: "failed",
            sceneRunId: finishedRunId,
            error: String(error?.message ?? error).slice(0, 500),
            at: new Date().toISOString(),
          });
          if (record.activeTakeId === takeId) {
            const prevCompleted = [...(record.takes || [])].reverse().find(
              (item) => item && item.takeId !== takeId && item.status === "completed",
            );
            if (prevCompleted && !explicitEmptyDialogue) {
              snapshotTake(record, prevCompleted);
              record.lastError = take.error;
            } else {
              snapshotTake(record, take);
            }
          }
        }
      },
      log,
    ).catch(writeError => {
      log("error", "分段失败且状态写账失败", { segment, error: String(writeError) });
      return null;
    });
    if (failedRes?.value) {
      await syncSummary(framework, failedRes.value, log).catch(() => {});
    }
    throw error;
  }

  let previewFrames = [];
  let lastFrame = null;
  let contactSheet = null;
  let openingSheet = null;
  let qcReport = null;
  if (concatKfBundle) {
    if (Array.isArray(concatKfBundle.frames)) previewFrames = concatKfBundle.frames;
    if (concatKfBundle.lastFrame) lastFrame = concatKfBundle.lastFrame;
    if (concatKfBundle.contactSheet) contactSheet = concatKfBundle.contactSheet;
    if (concatKfBundle.openingSheet) openingSheet = concatKfBundle.openingSheet;
    if (concatKfBundle.qc) qcReport = concatKfBundle.qc;
  } else if (typeof framework?.localExport?.writePlan === "function") {
    try {
      const kf = await framework.localExport.writePlan({
        kind: "video-keyframes",
        runId: finishedRunId,
        files,
        title: label + " " + segment,
      });
      if (kf && Array.isArray(kf.frames)) previewFrames = kf.frames;
      if (kf && kf.lastFrame) lastFrame = kf.lastFrame;
      if (kf && kf.contactSheet) contactSheet = kf.contactSheet;
      if (kf && kf.openingSheet) openingSheet = kf.openingSheet;
      if (kf && kf.qc) qcReport = kf.qc;
    } catch (kfError) {
      log?.("warn", "成片抽帧预览失败（不影响主视频交付）", {
        segment,
        error: String(kfError?.message ?? kfError).slice(0, 240),
      });
    }
  }
  const inputBible = typeof inputs.series_bible === "string" ? inputs.series_bible.trim() : "";
  const updated = await updateDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
    (ep) => {
      if (!ep.segments || typeof ep.segments !== "object") ep.segments = {};
      if (inputBible) {
        ep.series_bible = inputBible;
        ep.bible = inputBible;
      }
      const record = ep.segments[segment] ?? { segment, takes: [] };
      if (!Array.isArray(record.takes)) record.takes = [];
      ep.segments[segment] = record;
      if (splitPanelKeyframesUsed && splitPanelKeyframesUsed.length > 0 && !candidateOnly) {
        record.panel_keyframes = splitPanelKeyframesUsed;
        if (splitPanelKeyframesSourceUsed) record.panel_keyframes_source = splitPanelKeyframesSourceUsed;
      }
      const take = record.takes.find(item => item.takeId === takeId);
      if (!take) return;
      Object.assign(take, {
        status: "running",
        packageRunId: runId,
        sceneRunId: finishedRunId,
        audioMode: segmentAudioMode,
        audioReceipt: segmentAudioReceipt,
        dialogueFingerprint: segmentAudioReceipt?.dialogueFingerprint ?? null,
        productionRoute,
        panelSplitMode,
        ...(subClips ? { subClips } : {}),
        files,
        outputs,
        previewFrames,
        lastFrame,
        ...(contactSheet ? { contactSheet } : {}),
        ...(openingSheet ? { openingSheet } : {}),
        ...(qcReport ? { qc: qcReport } : {}),
        error: null,
      });
      if (record.activeTakeId === takeId) snapshotTake(record, take);
      if (!candidateOnly && (usedPendingReviewNotes || explicitDirectorNotes) && record.director_review?.pendingRetake) {
        record.director_review = {
          ...record.director_review,
          pendingRetake: false,
          consumedByTakeId: takeId,
        };
      }
    },
    log,
  ).catch((error) => {
    log("warn", "段已出片，但没记进工程账（下次合集会找不到这一段）", { segment, error: String(error?.message ?? error) });
    return null;
  });

  if (updated?.value) {
    await syncSummary(framework, updated.value, log).catch(() => {});
  }

  let autoVisualReview = null;
  let autoAudioReview = null;
  if (inputs.auto_review !== false && updated?.value) {
    const updatedSegRec = updated.value.segments?.[segment] || null;
    const completedTake = updatedSegRec?.takes?.find((item) => item.takeId === takeId) || {
      takeId,
      files,
      openingSheet,
      contactSheet,
      previewFrames,
      qc: qcReport,
    };
    const shouldRunVisual = Boolean(openingSheet || contactSheet || previewFrames.length);
    const shouldRunAudio = segmentAudioMode !== "script"
      && Boolean(Array.isArray(completedTake.files) && completedTake.files.length);
    if (shouldRunVisual || shouldRunAudio) {
      const [vr, ar] = await Promise.all([
        shouldRunVisual
          ? runAutoVisualReview({
              framework,
              series,
              episodeNo,
              segment,
              take: completedTake,
              segRec: updatedSegRec,
              log,
              signal,
            })
          : Promise.resolve(null),
        shouldRunAudio
          ? runAutoAudioReview({
              framework,
              series,
              episodeNo,
              segment,
              take: completedTake,
              segRec: updatedSegRec,
              log,
              signal,
            })
          : Promise.resolve(null),
      ]);
      autoVisualReview = vr;
      autoAudioReview = ar;
      if (vr?.ok || ar?.ok) {
        const autoEntry = buildAutoReviewEntry({ takeId, visual: vr, audio: ar });
        const vrSaved = await updateDoc(
          framework,
          episodeStoreKey(series, episodeNo),
          () => createEmptyEpisode(series, episodeNo),
          (ep) => {
            const rec = ep.segments?.[segment];
            if (!rec) return;
            const tk = Array.isArray(rec.takes) ? rec.takes.find((item) => item.takeId === takeId) : null;
            if (vr?.ok) {
              if (tk) tk.visualReview = vr;
              if (rec.activeTakeId === takeId) rec.visualReview = vr;
            }
            if (ar?.ok) {
              if (tk) tk.audioReview = ar;
              if (rec.activeTakeId === takeId) rec.audioReview = ar;
            }
            if (tk && autoEntry && candidateOnly) tk.director_review = autoEntry;
            const isActiveTake = rec.activeTakeId === takeId;
            if (autoEntry && !candidateOnly && isActiveTake) {
              const existing = rec.director_review;
              const hasManual = existing && !isAutoReviewSource(existing.source)
                && (!existing.takeId || existing.takeId === takeId)
                && (existing.verdict === "pass" || existing.verdict === "retake" || Boolean(String(existing.director_notes || "").trim()));
              if (!hasManual) {
                rec.director_review = autoEntry;
              }
            }
          },
          log,
        ).catch((err) => {
          log?.("warn", "自动视听审片结果落账失败（不影响视频交付）", {
            segment,
            error: String(err?.message ?? err).slice(0, 200),
          });
          return null;
        });
        if (vrSaved?.value) {
          await syncSummary(framework, vrSaved.value, log).catch(() => {});
        }
        log?.("info", "出片后自动视听审片完成", {
          episode: label,
          segment,
          takeId,
          visualPassed: vr?.ok ? vr.passed : null,
          audioPassed: ar?.ok ? ar.passed : null,
        });
      }
    }
  }

  if (signal?.aborted) {
    const cancelled = new Error("RUN_CANCELLED: 本次分段在审片期间已取消");
    cancelled.code = "RUN_CANCELLED";
    throw cancelled;
  }
  const finalUpdated = await updateDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
    (ep) => {
      const rec = ep.segments?.[segment];
      const tk = Array.isArray(rec?.takes) ? rec.takes.find((item) => item.takeId === takeId) : null;
      if (!tk) return;
      Object.assign(tk, {
        status: "completed",
        finishedAt: new Date().toISOString(),
        error: null,
        ...(autoVisualReview?.ok ? { visualReview: autoVisualReview } : {}),
        ...(autoAudioReview?.ok ? { audioReview: autoAudioReview } : {}),
      });
      const autoEntry = (autoVisualReview?.ok || autoAudioReview?.ok)
        ? buildAutoReviewEntry({ takeId, visual: autoVisualReview, audio: autoAudioReview })
        : null;
      if (autoEntry && candidateOnly) tk.director_review = autoEntry;
      if (rec.activeTakeId === takeId || !candidateOnly) snapshotTake(rec, tk);
      const isActiveTake = rec.activeTakeId === takeId;
      if (autoEntry && !candidateOnly && isActiveTake) {
        const existing = rec.director_review;
        const hasManual = existing && !isAutoReviewSource(existing.source)
          && (!existing.takeId || existing.takeId === takeId)
          && (existing.verdict === "pass" || existing.verdict === "retake" || Boolean(String(existing.director_notes || "").trim()));
        if (!hasManual) rec.director_review = autoEntry;
      }
    },
    log,
  ).catch((error) => {
    log("warn", "成片已完成但最终选片落账失败，保留 running take 供核查", { segment, error: String(error?.message ?? error) });
    return null;
  });
  if (finalUpdated?.value) {
    await syncSummary(framework, finalUpdated.value, log).catch(() => {});
  }

  const texts = extractTexts(outputs).filter((item) => {
    const keyName = String(item.key || "");
    const trimmed = String(item.text || "").trim();
    if (/^(size|mode|action|plan|skill|params|audio|request|parameters|meta|seed|frames)$/i.test(keyName)) return false;
    if (/^---\s*\r?\nname:/i.test(trimmed)) return false;
    if ((trimmed.startsWith("{") && trimmed.endsWith("}")) || (trimmed.startsWith("[") && trimmed.endsWith("]"))) {
      return false;
    }
    return true;
  });
  const segmentsSoFar = sortSegmentIds(finalUpdated?.value?.segments || { [segment]: { segment } });
  const receipt = {
    audioMode: segmentAudioMode,
    audioRefCount: 0,
    audioReceipt: segmentAudioReceipt,
    mode: isFirstFrameRefsRoute ? "I2VA_Ref2VA" : (extractGenerationMode(outputs) || (useFirstFrameLock ? "I2VA" : (assetRefs.length ? "Ref2VA" : "T2VA"))),
    productionRoute,
    panelSplitMode,
    ...(subClips ? { subClipCount: subClips.length } : {}),
    ratio: sceneInputs.ratio,
    mp: sceneInputs.mp,
    targetSeconds: sceneInputs.time,
    ...(durationWarning ? { durationWarning } : {}),
    fileCount: files.length,
    symbolicPropMode: Boolean(inherited.symbolic_prop_mode),
    refCount: refEntries.length,
    hasCharacterRef: refEntries.some((entry) => entry.role === "character"),
    hasSceneRef: refEntries.some((entry) => entry.role === "scene"),
    hasPropRef: refEntries.some((entry) => entry.role === "prop"),
    hasStoryboardRef: refEntries.some((entry) => entry.role === "storyboard"),
    hasStoryboardImage: Boolean(segmentStoryboardImage || segmentKeyframeImage || activeKeyframeRef),
    autoGeneratedStoryboardImage,
    ...(!segmentStoryboardImage && !segmentKeyframeImage && !activeKeyframeRef
      ? { storyboardWarning: "本段未绑定分镜图：建议先运行 generate_storyboard 或开启 auto_generate_storyboard_image=true，以保证 I2V/Ref2V 构图与机位精准受控。" }
      : {}),
    hasPrevLastFrameRef: prevFrameUsed,
    prevLastFrameSegment: prevFrameUsed ? prevLastFrame.prevSegment : null,
    ...(prevFrameSkippedReason ? { prevFrameSkippedReason } : {}),
    ...(prevFrameUsed ? { prevFrameEvidence: prevLastFrame.exactEnd ? "decoded_final" : "legacy_near_end_sample" } : {}),
    prevFrameMode: prevFrameModeUsed,
    ...(firstFrameSource ? { firstFrameSource } : {}),
    shotMode,
    ...(prevFrameModeFallback ? { prevFrameModeFallback } : {}),
    previewFrameCount: previewFrames.length,
    hasContactSheet: Boolean(contactSheet),
    hasOpeningSheet: Boolean(openingSheet),
    reviewStatus: (autoVisualReview?.ok && !autoVisualReview.passed) || (autoAudioReview?.ok && !autoAudioReview.passed) ? "retake" : "pending",
    ...(autoVisualReview?.ok ? { visualReview: compactVisualReview(autoVisualReview) } : {}),
    ...(autoVisualReview && !autoVisualReview.ok && autoVisualReview.skippedReason
      ? { visualReviewSkippedReason: autoVisualReview.skippedReason }
      : {}),
    ...(autoAudioReview?.ok ? { audioReview: compactAudioReview(autoAudioReview) } : {}),
    ...(autoAudioReview && !autoAudioReview.ok && autoAudioReview.skippedReason
      ? { audioReviewSkippedReason: autoAudioReview.skippedReason }
      : {}),
    ...(beatsInfo.beatTimeline.length ? { beatTimeline: beatsInfo.beatTimeline } : {}),
    ...(beatsInfo.warnings.length ? { temporalWarnings: beatsInfo.warnings } : {}),
    ...(hasExplicitDialogue && dialogueInfo.entries.length ? { dialogueLineCount: dialogueInfo.entries.length } : {}),
    ...(dialogueInfo.speakerBindings?.length ? { speakerBindings: dialogueInfo.speakerBindings } : {}),
    ...(voiceAlignmentWarnings.length ? { voiceAlignmentWarnings } : {}),
    ...(dialogueInfo.narrationViolations?.length ? { narrationViolations: dialogueInfo.narrationViolations } : {}),
    ...(castSelection.applied ? { castFilter: castSelection.matchedSelectors } : {}),
    ...(boundVoicesUsed.length ? { boundVoicesUsed } : {}),
    ...(voiceRefEntries.length ? {
      voiceRefCount: voiceRefEntries.length,
      voiceRefs: voiceRefEntries.map((entry, idx) => ({ index: idx + 1, name: entry.name, label: entry.label })),
    } : {}),
    ...(voiceBindings.length ? {
      voiceBindings: voiceBindings.map((binding, idx) => ({ index: idx + 1, speaker: binding.speaker, mode: binding.mode, reference: binding.reference })),
    } : {}),
    ...(styleLockInfo.applied ? { styleLock: { applied: true, profile: styleLockInfo.profile } } : {}),
    ...(subjectStateInfo.text ? { subjectState: subjectStateInfo.text } : {}),
    ...(h3Compiled ? { h3StructuredPrompt: true, h3PromptMode: h3Compiled.mode, h3ShotCount: h3Compiled.shotCount } : { h3StructuredPrompt: false }),
    visualVerified: Boolean(autoVisualReview?.ok),
    audioVerified: Boolean(autoAudioReview?.ok),
    directorContext: {
      position: dirCtx.position,
      beatRole: dirCtx.beatRole || null,
      directorStyle: inherited.director_style || null,
      hasDirectorTreatment: Boolean(inherited.director_style || inherited.director_treatment),
      usedDirectorNotes: Boolean(directorNotes),
      autoContinuityUsed: !explicitContinuity && Boolean(dirCtx.autoContinuity),
    },
    verificationNote: "script/prompt 仅为生成前改写指令，不代表实际成片画面；验收请查看实际视频、previewFrames 或 contactSheet 联系表。",
    refMapping: refEntries.map((entry, idx) => ({
      picture: `<Picture ${idx + 1}>`,
      role: entry.role,
      label: entry.label,
    })),
    ...(autoExcludedProps.length ? { excludedProps: autoExcludedProps } : {}),
    ...(autoExcludedAssets.length ? { excludedAssets: autoExcludedAssets } : {}),
    assetManifest: segmentBinding.manifest,
  };
  const segAssetCoverage = auditEpisodeAssetCoverage({
    segments: plannedSeg ? { [segment]: { ...plannedSeg, storyboard_image: segmentStoryboardImage || plannedSeg.storyboard_image || null } } : {},
    characterAssets: activeCharacterAssets,
    seriesName: series,
  });
  const assetWarnings = [...segAssetCoverage.warnings];
  if (!segmentStoryboardImage && !segmentKeyframeImage && !explicitKeyframeRef && !assetWarnings.some((w) => w.includes("缺少分镜图"))) {
    assetWarnings.unshift(`当前分段 ${segment} 缺少分镜图锚定，画面构图与连贯性可能漂移。`);
  }
  if (assetWarnings.length) {
    receipt.assetWarnings = assetWarnings;
  }

  return {
    outputs: {
      action: "run_segment",
      episode: label,
      segment,
      takeId,
      result: files,
      sceneRunId: finishedRunId,
      packageRunId: runId,
      receipt,
      ...(previewFrames.length ? { previewFrames } : {}),
      ...(lastFrame ? { lastFrame } : {}),
      ...(contactSheet ? { contactSheet } : {}),
      ...(openingSheet ? { openingSheet } : {}),
      ...(qcReport ? { qc: qcReport } : {}),
      ...(autoVisualReview?.ok ? { visualReview: autoVisualReview } : {}),
      ...(autoAudioReview?.ok ? { audioReview: autoAudioReview } : {}),
      ...(autoExcludedProps.length ? { excludedProps: autoExcludedProps } : {}),
      ...(assetWarnings.length ? { assetWarnings } : {}),
      ...(texts.length ? { script: texts.map(t => t.text).join("\n\n") } : {}),
      nextActionHint: (() => {
        const vFail = Boolean(autoVisualReview?.ok && !autoVisualReview.passed);
        const aFail = Boolean(autoAudioReview?.ok && !autoAudioReview.passed);
        if (vFail || aFail) {
          const parts = [];
          if (vFail) parts.push(`画面 ${autoVisualReview.blockerCount} 处 blocker（${autoVisualReview.score}/100）`);
          if (aFail) parts.push(`声音 ${autoAudioReview.blockerCount} 处 blocker（${autoAudioReview.score}/100）`);
          return `自动视听审片检测到 ${parts.join("、")}，已自动标记待重拍并写入返工 director_notes；请直接调用 produce_segment(series="${series}", episode_no="${episodeNo}", segment="${segment}") 带入修正指令重拍，或先调用 review_segment 查看详情。`;
        }
        if (autoVisualReview?.ok && autoAudioReview?.ok) {
          return `自动视听审片通过（画面 ${autoVisualReview.score}/100，声音对白核对 ${autoAudioReview.score}/100）；音色一致性、情绪与是否混入 BGM 仍需人工实听确认后，调用 review_segment(series="${series}", episode_no="${episodeNo}", segment="${segment}", review_verdict="pass") 正式放行。`;
        }
        if (autoVisualReview?.ok) {
          return `自动视觉审片通过（评分 ${autoVisualReview.score}/100，零 blocker 穿帮）；仍请实听真实视频音轨核对对白、音色一致性、情绪与无 BGM 后，调用 review_segment(series="${series}", episode_no="${episodeNo}", segment="${segment}", review_verdict="pass") 正式放行。`;
        }
        if (autoAudioReview?.ok) {
          return `自动声音对白核对通过（评分 ${autoAudioReview.score}/100）；仍请查看 openingSheet/contactSheet 并实听确认音色一致性、情绪与是否混入 BGM 后，调用 review_segment(series="${series}", episode_no="${episodeNo}", segment="${segment}", review_verdict="pass") 正式放行。`;
        }
        return `分段 ${segment} 已出片但尚未完成视频审查；请立即调用 review_segment(series="${series}", episode_no="${episodeNo}", segment="${segment}") 查看 openingSheet（前 3 秒 4fps 密集帧）、contactSheet 并实听实际音轨核验无穿模无变声后，再给 review_verdict="pass" 或 "retake"。`;
      })(),
      segmentsSoFar,
    },
  };
}

export async function selectTake({ framework, inputs, log }) {
  const series = safeId(inputs.series, "剧集名");
  const episodeNo = safeId(inputs.episode_no, "集号");
  const segment = safeId(inputs.segment, "段号");

  const { value: epDoc, result } = await updateDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
    (ep) => {
      const record = ep.segments?.[segment];
      if (!record) throw new Error("分段不存在：" + segment);
      const takes = legacyTakes(record);
      const take = takes.find(item => item.takeId === inputs.take_id);
      if (!take) throw new Error("历史版本不存在：" + inputs.take_id);
      if (take.status !== "completed") throw new Error("只能选择已完成的历史版本");
      record.takes = takes;
      snapshotTake(record, take);
      record.error = null;
      return { action: "select_take", takeId: take.takeId };
    },
    log,
  );
  await syncSummary(framework, epDoc, log);
  return result;
}

export async function upscaleSegment({ framework, inputs, log, runId }) {
  const series = safeId(inputs.series, "剧集名");
  const episodeNo = safeId(inputs.episode_no, "集号");
  const segment = safeId(inputs.segment, "段号");
  const label = episodeLabel(series, episodeNo);

  const { value: epBefore } = await loadDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
  );
  const record = epBefore.segments?.[segment];
  if (!record || record.status !== "completed" || !Array.isArray(record.files) || !record.files.length) {
    throw new Error("请先完成该分段的视频生成，再执行后处理超分：" + segment);
  }

  log("info", "开始分段视频补帧超分", { episode: label, segment });
  const res = await runBoundScene(framework, {
    scene: "postproc",
    inputValues: {
      video: [record.files[0]],
      ...(inputs.target_fps ? { target_fps: Number(inputs.target_fps) } : {}),
    },
    title: label + " " + segment + " 超分补帧",
  });

  const upscaled = res.get("upscaled") || res.videos;
  const upscaledList = Array.isArray(upscaled) ? upscaled : upscaled ? [upscaled] : [];
  if (!upscaledList.length) throw new Error("视频后处理完成但未返回超分视频");

  const { value: epDoc } = await updateDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
    (ep) => {
      if (!ep.segments || typeof ep.segments !== "object") ep.segments = {};
      const seg = ep.segments[segment];
      if (!seg) return;
      const takeId = crypto.randomUUID();
      const takes = legacyTakes(seg);
      const take = {
        takeId,
        at: new Date().toISOString(),
        status: "completed",
        packageRunId: runId,
        sceneRunId: res.runId,
        files: upscaledList,
        outputs: res.outputs,
        upscaledFile: upscaledList[0],
        error: null,
        ...(seg.productionRoute ? { productionRoute: seg.productionRoute } : {}),
        ...(seg.panelSplitMode ? { panelSplitMode: seg.panelSplitMode } : {}),
        wroteScript: false,
      };
      takes.push(take);
      pruneTakes(takes);
      seg.takes = takes;
      snapshotTake(seg, take);
    },
    log,
  );
  await syncSummary(framework, epDoc, log);

  return {
    outputs: {
      action: "upscale_segment",
      episode: label,
      episodeKey: episodeKey(series, episodeNo),
      segment,
      sceneRunId: res.runId,
      result: upscaledList,
    },
  };
}

export async function trimTake({ framework, inputs, log, runId }) {
  const series = safeId(inputs.series, "剧集名");
  const episodeNo = safeId(inputs.episode_no, "集号");
  const segment = safeId(inputs.segment, "段号");
  const label = episodeLabel(series, episodeNo);

  const { doc, value: epBefore } = await loadDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
  );
  if (!doc || !doc.value || doc.value.deleted) {
    throw new PreflightError("EPISODE_NOT_FOUND", `未找到分集档案：${label}`, {
      fixHint: "请先创建该分集并完成分段出片后再执行裁切。",
    });
  }
  const record = epBefore.segments?.[segment];
  if (!record) {
    throw new PreflightError("SEGMENT_NOT_FOUND", `分段不存在：${segment}`, {
      fixHint: "请先运行 produce_segment 生成该分段视频。",
    });
  }
  const takes = legacyTakes(record);
  const targetTakeId = inputs.take_id ? String(inputs.take_id).trim() : (record.activeTakeId || "");
  const sourceTake = takes.find((item) => item.takeId === targetTakeId)
    || takes.slice().reverse().find((item) => item.status === "completed");
  if (!sourceTake || sourceTake.status !== "completed" || !sourceTake.sceneRunId || !Array.isArray(sourceTake.files) || !sourceTake.files.length) {
    throw new PreflightError("TAKE_NOT_READY", `分段 ${segment} 没有可裁切的已完成版本`, {
      fixHint: "请先完成该分段的视频生成，或传入一个 status=completed 的 take_id。",
    });
  }

  const rawTrimStart = inputs.trim_start ?? inputs.in_sec;
  const rawTrimEnd = inputs.trim_end ?? inputs.out_sec;
  const rawTrimTail = inputs.trim_tail_sec;
  const rawDuration = inputs.duration_sec;

  const trimStart = rawTrimStart !== undefined && rawTrimStart !== null && rawTrimStart !== ""
    ? Number(rawTrimStart)
    : 0;
  if (!Number.isFinite(trimStart) || trimStart < 0) {
    throw new PreflightError("INVALID_TRIM_RANGE", `无效的起始裁切时间 trim_start=${rawTrimStart}`, {
      fixHint: "trim_start 必须为 >= 0 的数字（秒）。",
      suggestedInputs: { trim_start: 0 },
    });
  }

  const baseDuration = Number(
    sourceTake.qc?.probe?.durationSec
    ?? sourceTake.qc?.durationSec
    ?? record.qc?.probe?.durationSec
    ?? record.qc?.durationSec
    ?? record.target_seconds,
  );
  const hasKnownDuration = Number.isFinite(baseDuration) && baseDuration > 0;

  let trimEnd = null;
  let durationSec = null;
  let trimTailSec = null;

  if (rawTrimEnd !== undefined && rawTrimEnd !== null && rawTrimEnd !== "") {
    trimEnd = Number(rawTrimEnd);
    if (!Number.isFinite(trimEnd) || trimEnd <= trimStart) {
      throw new PreflightError(
        "INVALID_TRIM_RANGE",
        `无效的结束裁切时间 trim_end=${rawTrimEnd}（必须大于 trim_start=${trimStart}）`,
        {
          fixHint: `请设置 trim_end > ${trimStart}（例如切掉尾部崩坏帧可传 trim_tail_sec=1.5）。`,
        },
      );
    }
  } else if (rawTrimTail !== undefined && rawTrimTail !== null && rawTrimTail !== "") {
    trimTailSec = Number(rawTrimTail);
    if (!Number.isFinite(trimTailSec) || trimTailSec <= 0) {
      throw new PreflightError("INVALID_TRIM_RANGE", `无效的切尾秒数 trim_tail_sec=${rawTrimTail}`, {
        fixHint: "trim_tail_sec 必须为正数（例如 1.5 表示切掉最后 1.5 秒）。",
        suggestedInputs: { trim_tail_sec: 1.5 },
      });
    }
    if (!hasKnownDuration) {
      throw new PreflightError(
        "UNKNOWN_SOURCE_DURATION",
        `无法自动计算切尾时间：分段 ${segment} 缺少源视频时长元数据`,
        {
          fixHint: "请改传明确的 trim_end 或 duration_sec（秒）。",
        },
      );
    }
    trimEnd = Number((baseDuration - trimTailSec).toFixed(3));
    if (trimEnd <= trimStart + 0.1) {
      throw new PreflightError(
        "INVALID_TRIM_RANGE",
        `切尾 ${trimTailSec}s 后剩余时长过短（原时长 ${baseDuration}s，trim_start=${trimStart}s）`,
        {
          fixHint: `请减小 trim_tail_sec（需小于 ${Math.max(0.2, Number((baseDuration - trimStart - 0.2).toFixed(2)))} 秒）。`,
        },
      );
    }
  } else if (rawDuration !== undefined && rawDuration !== null && rawDuration !== "") {
    durationSec = Number(rawDuration);
    if (!Number.isFinite(durationSec) || durationSec <= 0) {
      throw new PreflightError("INVALID_TRIM_RANGE", `无效的保留时长 duration_sec=${rawDuration}`, {
        fixHint: "duration_sec 必须为正数（秒）。",
      });
    }
    trimEnd = Number((trimStart + durationSec).toFixed(3));
  }

  if (trimStart === 0 && trimEnd == null && durationSec == null) {
    throw new PreflightError(
      "MISSING_TRIM_RANGE",
      "trim_take 至少需要提供 trim_start、trim_end、trim_tail_sec 或 duration_sec 之一",
      {
        fixHint: "例如切掉尾部 1.5 秒可传 trim_tail_sec=1.5，或精确保留 0.5–8.0 秒传 trim_start=0.5, trim_end=8.0。",
        suggestedInputs: { trim_tail_sec: 1.5 },
      },
    );
  }

  const effectiveDurationSec = trimEnd != null
    ? Number((trimEnd - trimStart).toFixed(3))
    : (hasKnownDuration ? Number(Math.max(0.1, baseDuration - trimStart).toFixed(3)) : null);

  let exportResult = null;
  if (typeof framework?.localExport?.writePlan === "function") {
    exportResult = await framework.localExport.writePlan({
      kind: "episode-video",
      title: `${label} ${segment} 裁切`,
      segments: [
        {
          runId: sourceTake.sceneRunId,
          files: sourceTake.files,
          ...(trimStart > 0 ? { trimStart } : {}),
          ...(trimEnd != null ? { trimEnd } : {}),
          ...(durationSec != null ? { durationSec } : {}),
        },
      ],
      audioLimiter: false,
    });
  }

  const trimmedFile = exportResult?.url ? { url: exportResult.url, kind: "video" } : null;
  const trimSpec = {
    trimStart,
    ...(trimEnd != null ? { trimEnd } : {}),
    ...(effectiveDurationSec != null ? { durationSec: effectiveDurationSec } : {}),
    ...(trimTailSec != null ? { trimTailSec } : {}),
    sourceTakeId: sourceTake.takeId,
    ...(exportResult?.qc ? { qcFromEditedFile: true } : {}),
    trimmedAt: new Date().toISOString(),
    ...(typeof inputs.note === "string" && inputs.note.trim() ? { note: inputs.note.trim().slice(0, 200) } : {}),
  };

  const newTakeId = crypto.randomUUID();
  const { value: updatedEp } = await updateDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
    (ep) => {
      const seg = ep.segments?.[segment];
      if (!seg) return;
      const segTakes = legacyTakes(seg);
      const nextTake = {
        takeId: newTakeId,
        at: new Date().toISOString(),
        status: "completed",
        packageRunId: runId || sourceTake.packageRunId,
        sceneRunId: sourceTake.sceneRunId,
        files: sourceTake.files,
        outputs: sourceTake.outputs || [],
        // Source keyframes, contact sheet and QC describe another edit.
        previewFrames: [],
        lastFrame: null,
        ...(exportResult?.qc ? { qc: exportResult.qc } : {}),
        trim: trimSpec,
        ...(trimmedFile ? { trimmedFile } : {}),
        trimmedFromTakeId: sourceTake.takeId,
        ...(sourceTake.productionRoute ? { productionRoute: sourceTake.productionRoute } : {}),
        ...(sourceTake.panelSplitMode ? { panelSplitMode: sourceTake.panelSplitMode } : {}),
        wroteScript: false,
        error: null,
      };
      segTakes.push(nextTake);
      pruneTakes(segTakes);
      seg.takes = segTakes;
      snapshotTake(seg, nextTake);
    },
    log,
  );
  await syncSummary(framework, updatedEp, log);

  log?.("info", "分段已完成本地零算力裁切", {
    episode: label,
    segment,
    sourceTakeId: sourceTake.takeId,
    takeId: newTakeId,
    trim: trimSpec,
  });

  const payload = {
    action: "trim_take",
    episode: label,
    episodeKey: episodeKey(series, episodeNo),
    segment,
    takeId: newTakeId,
    sourceTakeId: sourceTake.takeId,
    trim: trimSpec,
    ...(trimmedFile ? { trimmedFile } : {}),
    ...(exportResult?.url ? { trimmedUrl: exportResult.url } : {}),
    ...(exportResult?.qc ? { qc: exportResult.qc } : {}),
  };
  return { ...payload, outputs: payload };
}
