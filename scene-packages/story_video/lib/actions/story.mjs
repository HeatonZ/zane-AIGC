/**
 * 故事/分篇管理动作：create_story / update_story / delete_story。
 * 自动继承所属系列的画风、音色、字幕、画幅与角色/场景/道具资产，并自动拆句与初始化分镜队列（f01..fNN）。
 */
import { buildFramePlan, resolveImageStyle, splitStoryIntoLines } from "../script.mjs";
import {
  evaluateStoryCraft,
  normalizeNarrativeGate,
  resolveStoryTrack,
} from "../narrative.mjs";
import { normalizeMediaList } from "../sdk.mjs";
import { assertNarratorExists } from "./narrators.mjs";
import packageJson from "../../package.json";
import {
  createEmptySeries,
  createEmptyStory,
  loadDoc,
  mergeAssetList,
  normalizeBool,
  normalizeExportBackend,
  normalizeExportBackendFallback,
  normalizeImageProvider,
  normalizeMpOption,
  normalizeRatioOption,
  normalizeVoxSpec,
  resolveInheritedContext,
  safeId,
  seriesStoreKey,
  storyKey,
  storyLabel,
  storyStoreKey,
  syncSeriesSummary,
  syncStorySummary,
  toCompactAssetRef,
  updateDoc,
} from "../state.mjs";

const PACKAGE_VERSION = packageJson?.zaneScenePackage?.version || "";

function reconcileFrames(existingFrames = [], plannedFrames = []) {
  const byId = new Map();
  for (const f of Array.isArray(existingFrames) ? existingFrames : []) {
    if (f && f.frameId) byId.set(f.frameId, f);
  }
  return plannedFrames.map((next) => {
    const prev = byId.get(next.frameId);
    if (!prev) return next;
    return {
      ...next,
      selectedTakeId: prev.selectedTakeId || null,
      takes: Array.isArray(prev.takes) ? prev.takes : [],
    };
  });
}

function applyStoryFields(doc, seriesDoc, inputs) {
  const now = new Date().toISOString();
  if (inputs.title !== undefined && String(inputs.title).trim()) {
    doc.title = String(inputs.title).trim();
  }
  if (inputs.story_track !== undefined && String(inputs.story_track).trim()) {
    doc.story_track = resolveStoryTrack(inputs.story_track).id;
  }
  if (inputs.narrative_gate !== undefined && String(inputs.narrative_gate).trim()) {
    doc.narrative_gate = normalizeNarrativeGate(inputs.narrative_gate, "off");
  }
  if (inputs.hook_line !== undefined) doc.hook_line = String(inputs.hook_line ?? "").trim();
  if (inputs.twist_or_insight !== undefined) doc.twist_or_insight = String(inputs.twist_or_insight ?? "").trim();
  if (inputs.takeaway !== undefined) doc.takeaway = String(inputs.takeaway ?? "").trim();
  if (inputs.payoff_line !== undefined) doc.payoff_line = String(inputs.payoff_line ?? "").trim();
  if (inputs.style_preset !== undefined && String(inputs.style_preset).trim()) {
    doc.style_preset = String(inputs.style_preset).trim();
  }
  if (inputs.image_style !== undefined && String(inputs.image_style).trim()) {
    doc.image_style = String(inputs.image_style).trim();
  }
  if (inputs.style_lock !== undefined) doc.style_lock = String(inputs.style_lock ?? "").trim();
  if (inputs.style_negative !== undefined) doc.style_negative = String(inputs.style_negative ?? "").trim();
  if (inputs.symbolic_prop_mode !== undefined && inputs.symbolic_prop_mode !== "") {
    doc.symbolic_prop_mode = normalizeBool(inputs.symbolic_prop_mode, false);
  }
  if (inputs.inherit_prev_frame !== undefined && inputs.inherit_prev_frame !== "") {
    doc.inherit_prev_frame = normalizeBool(inputs.inherit_prev_frame, false);
  }
  if (inputs.ratio !== undefined && String(inputs.ratio).trim()) {
    doc.ratio = normalizeRatioOption(inputs.ratio);
  }
  if (inputs.image_mp !== undefined && String(inputs.image_mp).trim()) {
    doc.image_mp = normalizeMpOption(inputs.image_mp);
  }
  if (inputs.image_provider !== undefined && String(inputs.image_provider).trim()) {
    doc.image_provider = normalizeImageProvider(inputs.image_provider);
  }
  if (inputs.narrator_id !== undefined) {
    const nextNarratorId = String(inputs.narrator_id ?? "").trim();
    if (doc.narrator_id !== nextNarratorId && doc.narration?.source === "tts") {
      doc.narration.stale = true;
    }
    doc.narrator_id = nextNarratorId;
  }
  if (inputs.voice !== undefined && String(inputs.voice).trim()) doc.voice = String(inputs.voice).trim();
  if (inputs.voice_instruct !== undefined && String(inputs.voice_instruct).trim()) {
    doc.voice_instruct = String(inputs.voice_instruct).trim();
  }
  if (inputs.voice_reference_text !== undefined) {
    doc.voice_reference_text = String(inputs.voice_reference_text ?? "").trim();
  }
  if (inputs.subtitle_position !== undefined && String(inputs.subtitle_position).trim()) {
    doc.subtitle_position = String(inputs.subtitle_position).trim();
  }
  if (inputs.subtitle_size !== undefined && String(inputs.subtitle_size).trim()) {
    doc.subtitle_size = String(inputs.subtitle_size).trim();
  }
  if (inputs.subtitle_color !== undefined && String(inputs.subtitle_color).trim()) {
    doc.subtitle_color = String(inputs.subtitle_color).trim();
  }
  if (inputs.bgm_mode !== undefined && String(inputs.bgm_mode).trim()) {
    doc.bgm_mode = String(inputs.bgm_mode).trim();
  }
  if (inputs.bgm_prompt !== undefined) doc.bgm_prompt = String(inputs.bgm_prompt ?? "").trim();
  if (inputs.bgm_volume !== undefined && Number.isFinite(Number(inputs.bgm_volume))) {
    doc.bgm_volume = Math.max(0.05, Math.min(0.5, Number(inputs.bgm_volume)));
  }
  if (inputs.bgm_sidechain !== undefined && inputs.bgm_sidechain !== null && inputs.bgm_sidechain !== "") {
    doc.bgm_sidechain = normalizeBool(inputs.bgm_sidechain, false);
  }
  if (inputs.export_backend !== undefined && String(inputs.export_backend).trim()) {
    doc.export_backend = normalizeExportBackend(inputs.export_backend, "ffmpeg");
  }
  if (inputs.export_backend_fallback !== undefined && String(inputs.export_backend_fallback).trim()) {
    doc.export_backend_fallback = normalizeExportBackendFallback(inputs.export_backend_fallback, "none");
  }
  if (inputs.vox_narration_pacing !== undefined && inputs.vox_narration_pacing !== null && inputs.vox_narration_pacing !== "") {
    doc.vox_narration_pacing = normalizeBool(inputs.vox_narration_pacing, true);
  }
  if (inputs.vox_spec !== undefined && inputs.vox_spec !== null && String(inputs.vox_spec).trim() !== "") {
    doc.vox_spec = normalizeVoxSpec(inputs.vox_spec);
  }
  if (inputs.motion !== undefined && String(inputs.motion).trim()) doc.motion = String(inputs.motion).trim();
  if (inputs.transition !== undefined && String(inputs.transition).trim()) {
    doc.transition = String(inputs.transition).trim();
  }
  if (inputs.character_prompt !== undefined) {
    doc.character_prompt = String(inputs.character_prompt ?? "").trim();
  }

  const uploadedRefs = normalizeMediaList(inputs.reference_images || inputs.character_assets)
    .map((item) => toCompactAssetRef(item, "主角参考图"))
    .filter(Boolean);
  if (uploadedRefs.length) {
    doc.character_assets = mergeAssetList(doc.character_assets, uploadedRefs);
  }

  const uploadedProps = normalizeMediaList(inputs.prop_assets)
    .map((item) => toCompactAssetRef(item, "道具参考图"))
    .filter(Boolean);
  if (uploadedProps.length) {
    doc.prop_assets = mergeAssetList(doc.prop_assets, uploadedProps);
  }

  const uploadedVoiceRef = normalizeMediaList(inputs.voice_reference)
    .map((item) => toCompactAssetRef(item, "说书人参考音色"))
    .filter(Boolean);
  if (uploadedVoiceRef.length) {
    doc.voice_reference = mergeAssetList(doc.voice_reference, uploadedVoiceRef);
  }

  const uploadedVoice = normalizeMediaList(inputs.voice_audio);
  if (uploadedVoice.length) {
    doc.narration = {
      audio: uploadedVoice[0],
      source: "upload",
      voice: doc.voice || seriesDoc?.voice || "upload",
      voiceInstruct: "",
      ttsRunId: null,
      updatedAt: now,
    };
  }

  const ctx = resolveInheritedContext(seriesDoc, doc, inputs);
  const effectiveStyle = resolveImageStyle(ctx.image_style, ctx.style_preset, ctx.style_lock);

  const hasNewStory = inputs.story !== undefined && String(inputs.story).trim() !== "";
  const hasNewPrompts = inputs.image_prompts !== undefined && String(inputs.image_prompts).trim() !== "";
  const hasNewStoryboard = inputs.storyboard_frames !== undefined && inputs.storyboard_frames !== null && (
    Array.isArray(inputs.storyboard_frames)
      ? inputs.storyboard_frames.length > 0
      : String(inputs.storyboard_frames).trim() !== ""
  );
  if (hasNewStory) {
    const rawStory = String(inputs.story).trim();
    const lines = splitStoryIntoLines(rawStory);
    if (doc.story && doc.story !== rawStory && doc.narration?.source === "tts") {
      doc.narration.stale = true;
    }
    doc.story = rawStory;
    doc.storyLines = lines;
  }

  if (hasNewStory || hasNewPrompts || hasNewStoryboard || !Array.isArray(doc.frames) || !doc.frames.length) {
    const planned = buildFramePlan(inputs.image_prompts, doc.storyLines || [], effectiveStyle, inputs.storyboard_frames);
    if (planned.length) {
      doc.frames = reconcileFrames(doc.frames, planned);
    }
  }

  const uploadedImages = normalizeMediaList(inputs.images);
  if (uploadedImages.length) {
    doc.frames = uploadedImages.map((img, idx) => {
      const frameId = `f${String(idx + 1).padStart(2, "0")}`;
      const takeId = "take-upload-01";
      return {
        frameId,
        index: idx + 1,
        text: (doc.storyLines || [])[idx] || "",
        prompt: "用户上传分镜图",
        selectedTakeId: takeId,
        takes: [{ takeId, image: img, runId: null, prompt: "upload", createdAt: now }],
      };
    });
  }

  if (doc.story) {
    const audit = evaluateStoryCraft({
      story: doc.story,
      storyLines: doc.storyLines || [],
      storyTrack: ctx.story_track,
      frameCount: doc.frames?.length || 1,
    });
    doc.narrativeAudit = audit;
  }

  doc.deleted = false;
  doc.deletedAt = null;
  doc.updatedAt = now;
}

function buildStoryWarnings({ audit }) {
  const warnings = [];
  if (audit && Array.isArray(audit.issues) && audit.issues.length) {
    warnings.push(
      `口播与节奏体检提示（${audit.issues.length} 条，不阻断落库）：${audit.issues.map((it) => it.message).join("；")}`,
    );
  }
  return warnings;
}

function requireCallerStory(inputs = {}) {
  const raw = inputs.story;
  if (raw === undefined || raw === null || String(raw).trim() === "") {
    const err = new Error("create_story 需要调用方传入 story（逐句旁白），工坊不再代写剧情。");
    err.code = "STORY_REQUIRED";
    throw err;
  }
}

export async function createStory({ framework, inputs = {}, log }) {
  const series = safeId(inputs.series, "系列名");
  const episodeNo = safeId(inputs.episode_no ?? "1", "篇号/集号");
  requireCallerStory(inputs);
  if (inputs.narrator_id !== undefined && String(inputs.narrator_id ?? "").trim()) {
    await assertNarratorExists(framework, inputs.narrator_id);
  }
  const { doc: existingSeries, value: seriesDoc } = await loadDoc(
    framework,
    seriesStoreKey(series),
    () => createEmptySeries(series),
  );
  if (!existingSeries) {
    await updateDoc(framework, seriesStoreKey(series), () => seriesDoc, (s) => {
      s.updatedAt = new Date().toISOString();
    }, log);
    await syncSeriesSummary(framework, seriesDoc, log);
  }

  const { value: storyDoc } = await updateDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
    (current) => {
      applyStoryFields(current, seriesDoc, inputs);
    },
    log,
  );
  await syncStorySummary(framework, storyDoc, log);

  const label = storyLabel(series, episodeNo);
  const audit = storyDoc.narrativeAudit || null;
  const warnings = buildStoryWarnings({ audit });
  const auditSuffix = audit
    ? `；叙事质检 ${audit.grade}（${audit.score}/100${audit.issues.length ? `，${audit.issues.length} 条改进建议` : "，已通过"}）`
    : "";
  log?.("info", "故事分篇已初始化", { series, episodeNo, frameCount: storyDoc.frames.length, narrativeScore: audit?.score ?? null });
  return {
    outputs: {
      action: "create_story",
      packageVersion: PACKAGE_VERSION,
      series,
      episodeNo,
      storyId: storyKey(series, episodeNo),
      title: storyDoc.title || label,
      narratorId: storyDoc.narrator_id || seriesDoc.narrator_id || "",
      storyTrack: audit?.track?.id || storyDoc.story_track || "freeform",
      narrativeAudit: audit,
      logicReview: storyDoc.logicReview || null,
      lineCount: storyDoc.storyLines.length,
      frameCount: storyDoc.frames.length,
      frames: storyDoc.frames.map((f) => ({
        frameId: f.frameId,
        text: f.text,
        prompt: f.prompt,
        ...(f.shotType ? { shotType: f.shotType } : {}),
        ...(f.cameraAngle ? { cameraAngle: f.cameraAngle } : {}),
        ...(f.lighting ? { lighting: f.lighting } : {}),
        ...(f.depthLayers ? { depthLayers: f.depthLayers } : {}),
        ...(f.action ? { action: f.action } : {}),
        ...(Array.isArray(f.characterNames) && f.characterNames.length ? { characterNames: f.characterNames } : {}),
        ...(f.sceneName ? { sceneName: f.sceneName } : {}),
        ...(Array.isArray(f.propNames) && f.propNames.length ? { propNames: f.propNames } : {}),
        ...(f.inheritPrevFrame !== null && f.inheritPrevFrame !== undefined ? { inheritPrevFrame: Boolean(f.inheritPrevFrame) } : {}),
        ...(f.motion ? { motion: f.motion } : {}),
        ...(f.durationWeight ? { durationWeight: f.durationWeight } : {}),
        takeCount: f.takes.length,
      })),
      warnings,
      message: `已创建「${label}」，共拆出 ${storyDoc.storyLines.length} 句字幕与 ${storyDoc.frames.length} 个待出分镜（${storyDoc.frames.map((f) => f.frameId).join(", ")}）${auditSuffix}。`,
    },
  };
}

export async function updateStory({ framework, inputs = {}, log }) {
  const series = safeId(inputs.series, "系列名");
  const episodeNo = safeId(inputs.episode_no ?? "1", "篇号/集号");
  if (inputs.narrator_id !== undefined && String(inputs.narrator_id ?? "").trim()) {
    await assertNarratorExists(framework, inputs.narrator_id);
  }
  const { value: seriesDoc } = await loadDoc(
    framework,
    seriesStoreKey(series),
    () => createEmptySeries(series),
  );
  const hasNewStory = inputs.story !== undefined && String(inputs.story ?? "").trim() !== "";
  const { value: storyDoc } = await updateDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
    (current) => {
      applyStoryFields(current, seriesDoc, inputs);
      if (hasNewStory) {
        // 正文已更新，清空旧正文遗留的语义审稿结论
        current.logicReview = null;
      }
    },
    log,
  );
  await syncStorySummary(framework, storyDoc, log);
  const audit = storyDoc.narrativeAudit || null;
  const warnings = buildStoryWarnings({ audit });
  const auditSuffix = audit
    ? `；叙事质检 ${audit.grade}（${audit.score}/100${audit.issues.length ? `，${audit.issues.length} 条改进建议` : "，已通过"}）`
    : "";
  return {
    outputs: {
      action: "update_story",
      series,
      episodeNo,
      storyId: storyKey(series, episodeNo),
      narratorId: storyDoc.narrator_id || seriesDoc.narrator_id || "",
      storyTrack: audit?.track?.id || storyDoc.story_track || "freeform",
      narrativeAudit: audit,
      logicReview: storyDoc.logicReview || null,
      lineCount: storyDoc.storyLines.length,
      frameCount: storyDoc.frames.length,
      narrationStale: Boolean(storyDoc.narration?.stale),
      warnings,
      message: `已更新「${storyLabel(series, episodeNo)}」文案与分镜规划${auditSuffix}。`,
    },
  };
}

/**
 * 本地规则叙事质检复审动作（review_story）：
 * - 对已入库故事或直接传入的 story 文案运行确定性规则质检（evaluateStoryCraft，不调用大模型）；
 * - 对已入库故事仅更新 narrativeAudit、updatedAt，不改动 story、frames 或 narration.stale。
 */
export async function reviewStory({ framework, inputs = {}, log }) {
  const series = safeId(inputs.series, "系列名");
  const episodeNo = safeId(inputs.episode_no ?? "1", "篇号/集号");
  const { value: seriesDoc } = await loadDoc(
    framework,
    seriesStoreKey(series),
    () => createEmptySeries(series),
  );
  const { doc: existingStoryDoc, value: storyDoc } = await loadDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
  );

  const inlineStory = inputs.story !== undefined ? String(inputs.story).trim() : "";
  const effectiveStory = inlineStory || String(storyDoc.story || "").trim();
  if (!effectiveStory) {
    throw new Error(`未找到「${storyLabel(series, episodeNo)}」的正文，请先创作故事或直接传入 story 参数`);
  }

  const effectiveLines = inlineStory ? splitStoryIntoLines(inlineStory) : (Array.isArray(storyDoc.storyLines) && storyDoc.storyLines.length ? storyDoc.storyLines : splitStoryIntoLines(effectiveStory));
  const ctx = resolveInheritedContext(seriesDoc, storyDoc, inputs);
  const title = String(inputs.title || storyDoc.title || "").trim();
  const hookLine = String(inputs.hook_line ?? storyDoc.hook_line ?? "").trim();
  const twistOrInsight = String(inputs.twist_or_insight ?? storyDoc.twist_or_insight ?? "").trim();
  const takeaway = String(inputs.takeaway ?? storyDoc.takeaway ?? "").trim();
  const payoffLine = String(inputs.payoff_line ?? storyDoc.payoff_line ?? "").trim();
  const frameCount = Array.isArray(storyDoc.frames) && storyDoc.frames.length ? storyDoc.frames.length : Math.max(1, effectiveLines.length);

  const baseAudit = evaluateStoryCraft({
    story: effectiveStory,
    storyLines: effectiveLines,
    storyTrack: ctx.story_track,
    frameCount,
  });

  const shouldPersist = Boolean(existingStoryDoc && !storyDoc.deleted && !inlineStory);

  if (shouldPersist) {
    const now = new Date().toISOString();
    const { value: updated } = await updateDoc(
      framework,
      storyStoreKey(series, episodeNo),
      () => createEmptyStory(series, episodeNo),
      (current) => {
        current.narrativeAudit = baseAudit;
        current.logicReview = null;
        current.updatedAt = now;
      },
      log,
    );
    await syncStorySummary(framework, updated, log);
  }

  const label = storyLabel(series, episodeNo);

  return {
    outputs: {
      action: "review_story",
      series,
      episodeNo,
      storyId: storyKey(series, episodeNo),
      title: title || label,
      persisted: shouldPersist,
      passed: baseAudit.passed,
      storyTrack: baseAudit.track?.id || ctx.story_track || "freeform",
      narrativeAudit: baseAudit,
      logicReview: null,
      message: `已完成「${label}」工程与口播体检：评级 ${baseAudit.grade}（${baseAudit.score}/100，${baseAudit.issues.length} 条提示）${shouldPersist ? "（已写回体检记录，未改动正文、静帧与旁白缓存）" : ""}。`,
    },
  };
}

export async function deleteStory({ framework, inputs = {}, log }) {
  const series = safeId(inputs.series, "系列名");
  const episodeNo = safeId(inputs.episode_no ?? "1", "篇号/集号");
  const now = new Date().toISOString();
  const { value: storyDoc } = await updateDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
    (current) => {
      current.deleted = true;
      current.deletedAt = now;
      current.updatedAt = now;
    },
    log,
  );
  await syncStorySummary(framework, storyDoc, log);
  return {
    outputs: {
      action: "delete_story",
      series,
      episodeNo,
      storyId: storyKey(series, episodeNo),
      deleted: true,
      message: `已软删除「${storyLabel(series, episodeNo)}」。`,
    },
  };
}
