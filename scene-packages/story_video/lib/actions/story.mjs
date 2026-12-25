/**
 * 故事/分篇管理动作：create_story / update_story / delete_story。
 * 自动继承所属系列的画风、音色、字幕、画幅与定妆资产，并自动拆句与初始化静帧队列（f01..fNN）。
 */
import { buildFramePlan, resolveImageStyle, splitStoryIntoLines } from "../script.mjs";
import {
  evaluateStoryCraft,
  formatStrictGateError,
  normalizeNarrativeGate,
  resolveStoryTrack,
} from "../narrative.mjs";
import { normalizeMediaList } from "../sdk.mjs";
import { mergeLogicReviewIntoAudit, runStoryLogicReview } from "../storyReview.mjs";
import {
  createEmptySeries,
  createEmptyStory,
  loadDoc,
  mergeAssetList,
  normalizeBool,
  normalizeMpOption,
  normalizeRatioOption,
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
    const seriesGate = normalizeNarrativeGate(seriesDoc?.narrative_gate, "strict");
    const requestedGate = normalizeNarrativeGate(inputs.narrative_gate, doc.narrative_gate || seriesGate);
    // 若所属系列为 strict，禁止单篇故事通过传 warn/off 降级绕过门禁
    doc.narrative_gate = seriesGate === "strict" ? "strict" : requestedGate;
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
  if (inputs.ratio !== undefined && String(inputs.ratio).trim()) {
    doc.ratio = normalizeRatioOption(inputs.ratio);
  }
  if (inputs.image_mp !== undefined && String(inputs.image_mp).trim()) {
    doc.image_mp = normalizeMpOption(inputs.image_mp);
  }
  if (inputs.voice !== undefined && String(inputs.voice).trim()) doc.voice = String(inputs.voice).trim();
  if (inputs.voice_instruct !== undefined && String(inputs.voice_instruct).trim()) {
    doc.voice_instruct = String(inputs.voice_instruct).trim();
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
  if (hasNewStory) {
    const rawStory = String(inputs.story).trim();
    const lines = splitStoryIntoLines(rawStory);
    if (doc.story && doc.story !== rawStory && doc.narration?.source === "tts") {
      doc.narration.stale = true;
    }
    doc.story = rawStory;
    doc.storyLines = lines;
  }

  if (hasNewStory || hasNewPrompts || !Array.isArray(doc.frames) || !doc.frames.length) {
    const planned = buildFramePlan(inputs.image_prompts, doc.storyLines || [], effectiveStyle, ctx.story_track);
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
        prompt: "用户上传静帧",
        selectedTakeId: takeId,
        takes: [{ takeId, image: img, runId: null, prompt: "upload", createdAt: now }],
      };
    });
  }

  const inheritedSeriesGate = normalizeNarrativeGate(seriesDoc?.narrative_gate, "strict");
  const effectiveGate = inheritedSeriesGate === "strict" ? "strict" : normalizeNarrativeGate(ctx.narrative_gate, "strict");
  if (doc.story || doc.hook_line || doc.twist_or_insight || doc.takeaway || doc.payoff_line) {
    const audit = evaluateStoryCraft({
      story: doc.story,
      storyLines: doc.storyLines || [],
      hookLine: doc.hook_line,
      twistOrInsight: doc.twist_or_insight,
      takeaway: doc.takeaway,
      payoffLine: doc.payoff_line,
      storyTrack: ctx.story_track,
      frameCount: doc.frames?.length || 6,
    });
    if (effectiveGate === "strict" && !audit.passed) {
      throw new Error(formatStrictGateError(audit));
    }
    doc.narrativeAudit = audit;
  }

  doc.deleted = false;
  doc.deletedAt = null;
  doc.updatedAt = now;
}

async function runOptionalCreateUpdateReview({ framework, series, episodeNo, storyDoc, seriesDoc, inputs, log }) {
  if (!normalizeBool(inputs.auto_story_review, false)) return null;
  if (!storyDoc.story) return null;
  const ctx = resolveInheritedContext(seriesDoc, storyDoc, inputs);
  const res = await runStoryLogicReview({
    framework,
    series,
    episodeNo,
    title: storyDoc.title || "",
    story: storyDoc.story,
    storyLines: storyDoc.storyLines || [],
    hookLine: storyDoc.hook_line || "",
    twistOrInsight: storyDoc.twist_or_insight || "",
    payoffLine: storyDoc.payoff_line || "",
    takeaway: storyDoc.takeaway || "",
    storyTrack: ctx.story_track,
    constraints: String(inputs.constraints ?? "").trim(),
    seriesBible: ctx.series_bible || "",
    symbolicPropMode: ctx.symbolic_prop_mode,
    log,
  });
  return res;
}

export async function createStory({ framework, inputs = {}, log }) {
  const series = safeId(inputs.series, "系列名");
  const episodeNo = safeId(inputs.episode_no ?? "1", "篇号/集号");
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

  const { value: prevStory } = await loadDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
  );
  const candidate = structuredClone(prevStory);
  applyStoryFields(candidate, seriesDoc, inputs);

  const reviewRes = await runOptionalCreateUpdateReview({
    framework,
    series,
    episodeNo,
    storyDoc: candidate,
    seriesDoc,
    inputs,
    log,
  });
  const inheritedSeriesGate = normalizeNarrativeGate(seriesDoc?.narrative_gate, "strict");
  const effectiveGate = inheritedSeriesGate === "strict"
    ? "strict"
    : normalizeNarrativeGate(inputs.narrative_gate || candidate.narrative_gate, "strict");
  if (reviewRes && candidate.narrativeAudit) {
    candidate.narrativeAudit = mergeLogicReviewIntoAudit(candidate.narrativeAudit, reviewRes);
    candidate.logicReview = candidate.narrativeAudit.logicReview || null;
    if (effectiveGate === "strict" && !candidate.narrativeAudit.passed) {
      throw new Error(formatStrictGateError(candidate.narrativeAudit));
    }
  }

  const { value: storyDoc } = await updateDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
    (current) => {
      applyStoryFields(current, seriesDoc, inputs);
      if (reviewRes && current.narrativeAudit) {
        current.narrativeAudit = mergeLogicReviewIntoAudit(current.narrativeAudit, reviewRes);
        current.logicReview = current.narrativeAudit.logicReview || null;
        if (effectiveGate === "strict" && !current.narrativeAudit.passed) {
          throw new Error(formatStrictGateError(current.narrativeAudit));
        }
      }
    },
    log,
  );
  await syncStorySummary(framework, storyDoc, log);

  const label = storyLabel(series, episodeNo);
  const audit = storyDoc.narrativeAudit || null;
  const auditSuffix = audit
    ? `；叙事质检 ${audit.grade}（${audit.score}/100${audit.issues.length ? `，${audit.issues.length} 条改进建议` : "，已通过"}）`
    : "";
  log?.("info", "故事分篇已初始化", { series, episodeNo, frameCount: storyDoc.frames.length, narrativeScore: audit?.score ?? null });
  return {
    outputs: {
      action: "create_story",
      series,
      episodeNo,
      storyId: storyKey(series, episodeNo),
      title: storyDoc.title || label,
      storyTrack: audit?.track?.id || storyDoc.story_track || "freeform",
      narrativeAudit: audit,
      logicReview: storyDoc.logicReview || null,
      lineCount: storyDoc.storyLines.length,
      frameCount: storyDoc.frames.length,
      frames: storyDoc.frames.map((f) => ({
        frameId: f.frameId,
        beatRole: f.beatRole || "",
        beatLabel: f.beatLabel || "",
        text: f.text,
        prompt: f.prompt,
        takeCount: f.takes.length,
      })),
      message: `已创建「${label}」，共拆出 ${storyDoc.storyLines.length} 句字幕与 ${storyDoc.frames.length} 个待出静帧（${storyDoc.frames.map((f) => f.frameId).join(", ")}）${auditSuffix}。`,
    },
  };
}

export async function updateStory({ framework, inputs = {}, log }) {
  const series = safeId(inputs.series, "系列名");
  const episodeNo = safeId(inputs.episode_no ?? "1", "篇号/集号");
  const { value: seriesDoc } = await loadDoc(
    framework,
    seriesStoreKey(series),
    () => createEmptySeries(series),
  );
  const { value: prevStory } = await loadDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
  );
  const candidate = structuredClone(prevStory);
  applyStoryFields(candidate, seriesDoc, inputs);

  const reviewRes = await runOptionalCreateUpdateReview({
    framework,
    series,
    episodeNo,
    storyDoc: candidate,
    seriesDoc,
    inputs,
    log,
  });
  const inheritedSeriesGate = normalizeNarrativeGate(seriesDoc?.narrative_gate, "strict");
  const effectiveGate = inheritedSeriesGate === "strict"
    ? "strict"
    : normalizeNarrativeGate(inputs.narrative_gate || candidate.narrative_gate, "strict");
  if (reviewRes && candidate.narrativeAudit) {
    candidate.narrativeAudit = mergeLogicReviewIntoAudit(candidate.narrativeAudit, reviewRes);
    candidate.logicReview = candidate.narrativeAudit.logicReview || null;
    if (effectiveGate === "strict" && !candidate.narrativeAudit.passed) {
      throw new Error(formatStrictGateError(candidate.narrativeAudit));
    }
  }

  const hasNewStory = inputs.story !== undefined && String(inputs.story).trim() !== "";
  const { value: storyDoc } = await updateDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
    (current) => {
      applyStoryFields(current, seriesDoc, inputs);
      if (reviewRes && current.narrativeAudit) {
        current.narrativeAudit = mergeLogicReviewIntoAudit(current.narrativeAudit, reviewRes);
        current.logicReview = current.narrativeAudit.logicReview || null;
        if (effectiveGate === "strict" && !current.narrativeAudit.passed) {
          throw new Error(formatStrictGateError(current.narrativeAudit));
        }
      } else if (hasNewStory) {
        // 正文已更新且本次未执行语义审稿时，清空旧正文遗留的审稿结论
        current.logicReview = null;
      }
    },
    log,
  );
  await syncStorySummary(framework, storyDoc, log);
  const audit = storyDoc.narrativeAudit || null;
  const auditSuffix = audit
    ? `；叙事质检 ${audit.grade}（${audit.score}/100${audit.issues.length ? `，${audit.issues.length} 条改进建议` : "，已通过"}）`
    : "";
  return {
    outputs: {
      action: "update_story",
      series,
      episodeNo,
      storyId: storyKey(series, episodeNo),
      storyTrack: audit?.track?.id || storyDoc.story_track || "freeform",
      narrativeAudit: audit,
      logicReview: storyDoc.logicReview || null,
      lineCount: storyDoc.storyLines.length,
      frameCount: storyDoc.frames.length,
      narrationStale: Boolean(storyDoc.narration?.stale),
      message: `已更新「${storyLabel(series, episodeNo)}」文案与分镜规划${auditSuffix}。`,
    },
  };
}

/**
 * 独立剧情逻辑与常识复审动作（review_story）：
 * - 对已入库故事或直接传入的 story 文案运行规则质检 + story_logic_review 语义审稿；
 * - 对已入库故事仅更新 logicReview、narrativeAudit、updatedAt，不改动 story、frames 或 narration.stale。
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
  const constraints = String(inputs.constraints ?? "").trim();
  const frameCount = Array.isArray(storyDoc.frames) && storyDoc.frames.length ? storyDoc.frames.length : Math.max(1, effectiveLines.length);

  const baseAudit = evaluateStoryCraft({
    story: effectiveStory,
    storyLines: effectiveLines,
    hookLine,
    twistOrInsight,
    takeaway,
    payoffLine,
    storyTrack: ctx.story_track,
    frameCount,
  });

  const reviewRes = await runStoryLogicReview({
    framework,
    series,
    episodeNo,
    title,
    story: effectiveStory,
    storyLines: effectiveLines,
    hookLine,
    twistOrInsight,
    payoffLine,
    takeaway,
    storyTrack: ctx.story_track,
    constraints,
    seriesBible: ctx.series_bible || "",
    symbolicPropMode: ctx.symbolic_prop_mode,
    log,
  });

  const mergedAudit = mergeLogicReviewIntoAudit(baseAudit, reviewRes);
  const logicReview = mergedAudit.logicReview || null;
  const hasExistingValidLogicReview = Boolean(
    storyDoc.logicReview && storyDoc.logicReview.skipped !== true,
  );
  // 瞬时故障/格式错误跳过时，若已有持久化审稿结论则保留旧记录，避免“洗白”既有未通过状态
  const shouldPersist = Boolean(
    existingStoryDoc
    && !storyDoc.deleted
    && !inlineStory
    && (!reviewRes.skipped || !hasExistingValidLogicReview),
  );

  if (shouldPersist) {
    const now = new Date().toISOString();
    const { value: updated } = await updateDoc(
      framework,
      storyStoreKey(series, episodeNo),
      () => createEmptyStory(series, episodeNo),
      (current) => {
        if (reviewRes.skipped && current.logicReview && current.logicReview.skipped !== true) {
          return;
        }
        current.narrativeAudit = mergedAudit;
        current.logicReview = logicReview;
        current.updatedAt = now;
      },
      log,
    );
    await syncStorySummary(framework, updated, log);
  }

  const label = storyLabel(series, episodeNo);
  const logicMsg = logicReview && !logicReview.skipped
    ? `逻辑审稿${logicReview.passed ? "通过" : "未通过"}（${logicReview.score}/100，blocker ${logicReview.blockerCount ?? 0} / major ${logicReview.majorCount ?? 0}）`
    : `逻辑审稿已跳过（${logicReview?.reason || "unavailable"}）`;
  const preserveNote = (!shouldPersist && reviewRes.skipped && hasExistingValidLogicReview)
    ? "（本次审稿跳过，已保留既有审稿记录）"
    : "";

  return {
    outputs: {
      action: "review_story",
      series,
      episodeNo,
      storyId: storyKey(series, episodeNo),
      title: title || label,
      persisted: shouldPersist,
      passed: mergedAudit.passed,
      storyTrack: mergedAudit.track?.id || ctx.story_track || "freeform",
      narrativeAudit: mergedAudit,
      logicReview,
      message: `已完成「${label}」剧情逻辑与常识审稿：综合评级 ${mergedAudit.grade}（${mergedAudit.score}/100），${logicMsg}${shouldPersist ? "（已写回审稿记录，未改动正文、静帧与旁白缓存）" : preserveNote}。`,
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
