import { formatDirectorTreatmentBlock } from "../director.mjs";
import {
  assertContentGate,
  auditEpisodeContent,
  deriveTargetBeatsForDuration,
  formatStandardPromptBlock,
  parseEpisodeSeconds,
  parseTargetBeats,
  resolveFormatPreset,
} from "../format_standards.mjs";
import { runBoundScene } from "../sdk.mjs";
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
  syncSummary,
  updateDoc,
} from "../state.mjs";

export const SAFE_PLAN_BATCH_SECONDS = 180;
export const SAFE_PLAN_BATCH_BEATS = 15;

function distributeInteger(total, parts, minPerPart = 1) {
  const safeParts = Math.max(1, Math.floor(parts));
  const base = Math.floor(total / safeParts);
  const rem = total - base * safeParts;
  return Array.from({ length: safeParts }, (_, idx) => Math.max(minPerPart, base + (idx < rem ? 1 : 0)));
}

function buildActRole(actIndex, actCount) {
  if (actCount <= 1) return "完整单集";
  if (actIndex === 0) return "第一幕（开篇强钩子、立赌注规则与首轮蓄压反转）";
  if (actIndex === actCount - 1) return "终幕（总高潮爆发、阶梯变脸破防、核心收束与追更断章钩子）";
  return `第 ${actIndex + 1} 幕（承接上幕钩子、升级冲突筹码、中段反转与微爽点拉扯）`;
}

function mergeActPlans(actResults, { targetSeconds, targetBeats, fallbackStyle, fallbackTreatment }) {
  const mergedBeats = [];
  const mergedImpacts = [];
  const mergedAssets = [];
  const seenAssets = new Set();
  const actBatches = [];
  let hook = null;
  let title = "";
  let logline = "";
  let genre = "";
  let ratio = "";
  let styleBrief = "";
  let directorTreatment = "";
  let firstConflict = {};
  let lastEndingHook = "";

  for (const act of actResults) {
    const planJson = act.planJson && typeof act.planJson === "object" ? act.planJson : {};
    if (!title && planJson.title) title = String(planJson.title).trim();
    if (!logline && planJson.logline) logline = String(planJson.logline).trim();
    if (!genre && planJson.genre) genre = String(planJson.genre).trim();
    if (!ratio && planJson.ratio) ratio = String(planJson.ratio).trim();
    if (!styleBrief && (act.styleBrief || planJson.style_bible)) {
      styleBrief = String(act.styleBrief || planJson.style_bible || "").trim();
    }
    if (!directorTreatment && (planJson.director_treatment || act.directorTreatment)) {
      directorTreatment = String(planJson.director_treatment || act.directorTreatment || "").trim();
    }
    if (!hook && planJson.hook && typeof planJson.hook === "object") hook = planJson.hook;
    if (planJson.conflict_arc && typeof planJson.conflict_arc === "object") {
      if (!Object.keys(firstConflict).length) firstConflict = { ...planJson.conflict_arc };
      if (planJson.conflict_arc.ending_hook) lastEndingHook = String(planJson.conflict_arc.ending_hook).trim();
    }

    const beatOffset = mergedBeats.length;
    const rawBeats = Array.isArray(planJson.beats) ? planJson.beats : [];
    const normalizedActBeats = rawBeats.map((beat, idx) => ({
      ...beat,
      beat_index: beatOffset + idx + 1,
    }));
    mergedBeats.push(...normalizedActBeats);

    const rawImpacts = Array.isArray(planJson.visual_impacts) ? planJson.visual_impacts : [];
    for (const impact of rawImpacts) {
      if (!impact || typeof impact !== "object") continue;
      const localIdx = Number(impact.beat_index);
      mergedImpacts.push({
        ...impact,
        beat_index: Number.isFinite(localIdx) && localIdx >= 1 ? beatOffset + Math.round(localIdx) : impact.beat_index,
      });
    }

    const rawAssets = Array.isArray(planJson.assets) ? planJson.assets : [];
    for (const asset of rawAssets) {
      if (!asset || typeof asset !== "object") continue;
      const nameKey = String(asset.name || "").trim().toLowerCase();
      if (nameKey && seenAssets.has(nameKey)) continue;
      if (nameKey) seenAssets.add(nameKey);
      mergedAssets.push(asset);
    }

    actBatches.push({
      act_index: act.actIndex + 1,
      run_id: act.runId,
      target_seconds: act.actSeconds,
      target_beats: act.actBeats,
      actual_beats: normalizedActBeats.length,
      start_beat: beatOffset + 1,
      end_beat: beatOffset + normalizedActBeats.length,
      total_seconds: normalizedActBeats.reduce((sum, b) => sum + (Number(b?.duration_sec) || 0), 0),
    });
  }

  const totalSeconds = mergedBeats.reduce((sum, b) => sum + (Number(b?.duration_sec) || 0), 0);
  const conflictArc = {
    ...firstConflict,
    ...(lastEndingHook ? { ending_hook: lastEndingHook } : {}),
  };
  const finalStyle = styleBrief || fallbackStyle || "";
  const finalTreatment = directorTreatment || fallbackTreatment || "";
  const mergedPlanJson = {
    title: title || "长集分幕策划",
    logline,
    genre,
    ratio,
    total_seconds: totalSeconds,
    target_seconds: targetSeconds,
    target_beats: targetBeats,
    recommended_max_sheets: mergedBeats.length,
    batched: true,
    act_batches: actBatches,
    ...(hook ? { hook } : {}),
    conflict_arc: conflictArc,
    visual_impacts: mergedImpacts,
    style_bible: finalStyle,
    director_treatment: finalTreatment,
    assets: mergedAssets,
    beats: mergedBeats,
  };

  const mdParts = actResults.map((act, idx) => {
    const batch = actBatches[idx];
    const header = `## 第 ${idx + 1}/${actResults.length} 幕（第 ${batch.start_beat}–${batch.end_beat} 拍｜约 ${batch.total_seconds} 秒）`;
    return [header, act.planMarkdown].filter(Boolean).join("\n\n");
  });
  const planMarkdown = [
    `# ${mergedPlanJson.title}（共 ${actResults.length} 幕｜规划 ${totalSeconds} 秒 / ${mergedBeats.length} 拍）`,
    ...mdParts,
  ].filter(Boolean).join("\n\n");

  const storyParts = actResults.map((act, idx) => {
    const batch = actBatches[idx];
    return `【第 ${idx + 1}/${actResults.length} 幕：第 ${batch.start_beat}–${batch.end_beat} 拍（约 ${batch.total_seconds} 秒）】\n${act.storyboardStory}`;
  });
  const storyboardStory = storyParts.filter(Boolean).join("\n\n");

  return {
    planJson: mergedPlanJson,
    planMarkdown,
    storyboardStory,
    styleBrief: finalStyle,
    directorTreatment: finalTreatment,
  };
}

export async function designPlan({ framework, inputs, log }) {
  const series = safeId(inputs.series, "剧集名");
  const episodeNo = safeId(inputs.episode_no || "1", "集号");
  const { value: seriesDoc } = await loadDoc(framework, seriesStoreKey(series), () => createEmptySeries(series));
  const { value: epBefore } = await loadDoc(framework, episodeStoreKey(series, episodeNo), () => createEmptyEpisode(series, episodeNo));
  const inherited = resolveInheritedContext(inputs, epBefore, seriesDoc);

  const idea = String(inputs.idea || inputs.brief || epBefore.idea || epBefore.story?.downstream_story || "").trim();
  const formatPreset = resolveFormatPreset(inherited.format_preset, inherited.format_overrides);
  const hasExplicitEpisodeSeconds = inputs.episode_seconds !== undefined && inputs.episode_seconds !== null && inputs.episode_seconds !== "";
  const hasExplicitTargetSeconds = inputs.target_seconds !== undefined && inputs.target_seconds !== null && inputs.target_seconds !== "";
  const targetSeconds = hasExplicitEpisodeSeconds
    ? parseEpisodeSeconds(inputs.episode_seconds, { strict: true })
    : hasExplicitTargetSeconds
      ? parseEpisodeSeconds(inputs.target_seconds, { strict: true })
      : (inherited.episode_seconds ?? formatPreset.recommendedEpisodeSeconds);

  const hasExplicitBeats = inputs.target_beats !== undefined && inputs.target_beats !== null && inputs.target_beats !== "";
  const targetBeats = hasExplicitBeats
    ? parseTargetBeats(inputs.target_beats, { strict: true })
    : (!hasExplicitEpisodeSeconds && !hasExplicitTargetSeconds && inherited.target_beats != null)
      ? inherited.target_beats
      : deriveTargetBeatsForDuration(targetSeconds, formatPreset);

  const warnings = [];
  const maxPerBeat = Math.max(4, Number(formatPreset.maxRecommendedSegmentSeconds || 15));
  const maxReachableSec = targetBeats * maxPerBeat;
  if (hasExplicitBeats && maxReachableSec < targetSeconds) {
    const suggestedMinBeats = Math.ceil(targetSeconds / maxPerBeat);
    warnings.push(
      `当前显式指定 target_beats=${targetBeats}，按单拍上限 ${maxPerBeat} 秒计算最高仅约 ${maxReachableSec} 秒，低于目标单集时长 ${targetSeconds} 秒；建议至少设为 ${suggestedMinBeats} 拍。`,
    );
  }

  const standardBlock = formatStandardPromptBlock(formatPreset.key, "plan", inherited.format_overrides, {
    customPrompt: inherited.custom_prompt,
    promptMode: inherited.prompt_mode,
    payoffStyles: inherited.payoff_styles,
  });
  const constraintParts = standardBlock ? [standardBlock] : [];
  const dialogueFirstEnabled = inherited.prompt_mode !== "replace" && Number(formatPreset.minDialogueRatio || 0) >= 0.6;
  if (dialogueFirstEnabled) {
    constraintParts.push(
      `【策划对白主导与逐字保留硬要求】全集至少 ${Math.round(formatPreset.minDialogueRatio * 100)}% 的节拍必须包含实质对白（dialogue_or_vo 逐字写全，禁止只写“争执/嘲讽”概述）；每个 10–12 秒节拍安排 2–4 句紧凑交锋台词/第一人称 OS（总字数约 35–60 字、单拍说话人 ≤ 2 名），并在 storyboard_story 中逐字保留全部台词，严禁删减压缩成纯动作梗概。`,
    );
  }
  if (inherited.bible) {
    constraintParts.push(
      "【全局设定（角色外观、服装、标志性特征与核心道具必须严格遵守，不得擅自更改）】\n" + inherited.bible,
    );
  }
  const useDefaultDirector = inherited.prompt_mode !== "replace"
    || Boolean(typeof inputs.director_style === "string" && inputs.director_style.trim())
    || Boolean(typeof inputs.director_treatment === "string" && inputs.director_treatment.trim());
  const effectiveDirectorStyle = inherited.director_style || (inherited.prompt_mode === "replace" ? "" : formatPreset.defaultDirectorStyle);
  const directorBlock = useDefaultDirector
    ? formatDirectorTreatmentBlock({
        directorStyle: effectiveDirectorStyle,
        directorTreatment: inherited.director_treatment,
      })
    : "";
  if (directorBlock) {
    constraintParts.push("【导演风格与视听语言要求（策划与长短句节奏必须严格体现）】\n" + directorBlock);
  }
  if (typeof inputs.constraints === "string" && inputs.constraints.trim()) {
    constraintParts.push(inputs.constraints.trim());
  }
  const mergedConstraints = constraintParts.join("\n\n");

  const allowBatch = inputs.allow_chunk_retry !== false;
  const shouldBatch = allowBatch && (targetSeconds > SAFE_PLAN_BATCH_SECONDS || targetBeats > SAFE_PLAN_BATCH_BEATS);

  let primaryRunId = null;
  let planMarkdown = "";
  let storyboardStory = "";
  let styleBrief = String(inherited.style || "").trim();
  let planJson = null;
  let directorTreatment = String(inherited.director_treatment || "").trim();
  let batched = false;
  let actCount = 1;

  if (!shouldBatch) {
    const sceneInputs = {
      idea,
      genre: inputs.genre || inherited.genre || "强反转短剧 / 漫剧",
      target_seconds: targetSeconds,
      ...(targetBeats ? { target_beats: targetBeats } : {}),
      ratio: inherited.ratio,
      ...(inherited.style ? { style: inherited.style } : {}),
      ...(mergedConstraints ? { constraints: mergedConstraints } : {}),
    };
    log("info", "开始短视频节奏与视觉冲击策划", { series, episodeNo, targetSeconds, targetBeats });
    const res = await runBoundScene(framework, {
      scene: "plan",
      inputValues: sceneInputs,
      title: episodeLabel(series, episodeNo) + " 短视频策划",
    });

    primaryRunId = res.runId;
    planMarkdown = String(res.get("plan_markdown") || "").trim();
    storyboardStory = String(res.get("storyboard_story") || "").trim();
    styleBrief = String(res.get("style_brief") || inherited.style || "").trim();
    planJson = res.get("plan_json") || null;
    directorTreatment = String(
      (planJson && typeof planJson === "object" ? planJson.director_treatment : "")
        || inherited.director_treatment
        || "",
    ).trim();
  } else {
    batched = true;
    actCount = Math.max(
      Math.ceil(targetSeconds / SAFE_PLAN_BATCH_SECONDS),
      Math.ceil(targetBeats / SAFE_PLAN_BATCH_BEATS),
    );
    const actSecondsList = distributeInteger(targetSeconds, actCount, 15);
    const actBeatsList = distributeInteger(targetBeats, actCount, 2);
    log("info", "目标单集超出单批上限，启动自动分幕策划", {
      series,
      episodeNo,
      targetSeconds,
      targetBeats,
      actCount,
      actSecondsList,
      actBeatsList,
    });

    const actResults = [];
    let globalBeatCursor = 0;
    let establishedAssets = [];
    let establishedStyle = String(inherited.style || "").trim();
    let establishedTreatment = String(inherited.director_treatment || "").trim();

    for (let actIdx = 0; actIdx < actCount; actIdx++) {
      const actSeconds = actSecondsList[actIdx];
      const actBeats = actBeatsList[actIdx];
      const startBeat = globalBeatCursor + 1;
      const endBeat = globalBeatCursor + actBeats;
      const prevAct = actResults.at(-1) || null;
      const prevJson = prevAct?.planJson && typeof prevAct.planJson === "object" ? prevAct.planJson : null;
      const prevLastBeat = Array.isArray(prevJson?.beats) && prevJson.beats.length ? prevJson.beats.at(-1) : null;
      const prevEndingHook = String(prevJson?.conflict_arc?.ending_hook || "").trim();

      const actConstraintLines = [
        `【长集自动分幕策划：第 ${actIdx + 1}/${actCount} 幕】本集总目标 ${targetSeconds} 秒 / ${targetBeats} 拍。本幕对应全局第 ${startBeat}–${endBeat} 拍，目标 ${actSeconds} 秒 / 恰好 ${actBeats} 拍。`,
        `【本幕戏剧定位】${buildActRole(actIdx, actCount)}`,
      ];
      if (dialogueFirstEnabled) {
        actConstraintLines.push("【本幕对白密度硬锁】本幕同样保持以角色对白交锋为主导（每 10–12 秒 2–4 句、逐字写入 dialogue_or_vo），不得在中后幕退化为无台词动作串烧。");
      }
      if (prevAct) {
        const handoffBits = [];
        if (prevEndingHook) handoffBits.push(`上幕结尾钩子：${prevEndingHook}`);
        if (prevLastBeat) {
          handoffBits.push(`上幕最后一拍画面：${String(prevLastBeat.visual_action || "").slice(0, 180)}`);
          if (prevLastBeat.dialogue_or_vo) {
            handoffBits.push(`上幕最后一句台词：${String(prevLastBeat.dialogue_or_vo).slice(0, 120)}`);
          }
        }
        if (handoffBits.length) {
          actConstraintLines.push(`【承接上一幕结尾（禁重复已演内容）】\n${handoffBits.join("\n")}`);
        }
        if (establishedAssets.length) {
          actConstraintLines.push(
            "【已确立视觉资产（必须沿用相同名称与外观锚点）】\n"
              + establishedAssets.map((a) => `- ${a.name || ""}：${a.visual_anchors || ""}`).join("\n"),
          );
        }
      }
      if (actIdx < actCount - 1) {
        actConstraintLines.push("【本幕收尾要求】结尾必须留出强过渡钩子，供下一幕无缝承接推进。");
      }

      const res = await runBoundScene(framework, {
        scene: "plan",
        inputValues: {
          idea,
          genre: inputs.genre || inherited.genre || "强反转短剧 / 漫剧",
          target_seconds: actSeconds,
          target_beats: actBeats,
          ratio: inherited.ratio,
          ...(establishedStyle ? { style: establishedStyle } : {}),
          constraints: [mergedConstraints, ...actConstraintLines].filter(Boolean).join("\n\n"),
        },
        title: `${episodeLabel(series, episodeNo)} 短视频策划（第 ${actIdx + 1}/${actCount} 幕）`,
      });

      const actPlanJson = res.get("plan_json") || null;
      const actStyleBrief = String(res.get("style_brief") || establishedStyle || "").trim();
      const actTreatment = String(
        (actPlanJson && typeof actPlanJson === "object" ? actPlanJson.director_treatment : "")
          || establishedTreatment
          || "",
      ).trim();

      if (actStyleBrief && !establishedStyle) establishedStyle = actStyleBrief;
      if (actTreatment && !establishedTreatment) establishedTreatment = actTreatment;
      if (Array.isArray(actPlanJson?.assets) && actPlanJson.assets.length) {
        const seen = new Set(establishedAssets.map((a) => String(a?.name || "").trim().toLowerCase()).filter(Boolean));
        for (const a of actPlanJson.assets) {
          const nameKey = String(a?.name || "").trim().toLowerCase();
          if (nameKey && !seen.has(nameKey)) {
            seen.add(nameKey);
            establishedAssets.push(a);
          }
        }
      }

      actResults.push({
        actIndex: actIdx,
        runId: res.runId,
        actSeconds,
        actBeats,
        planMarkdown: String(res.get("plan_markdown") || "").trim(),
        storyboardStory: String(res.get("storyboard_story") || "").trim(),
        styleBrief: actStyleBrief,
        directorTreatment: actTreatment,
        planJson: actPlanJson,
      });
      primaryRunId ||= res.runId;
      globalBeatCursor += actBeats;
    }

    const merged = mergeActPlans(actResults, {
      targetSeconds,
      targetBeats,
      fallbackStyle: inherited.style || "",
      fallbackTreatment: inherited.director_treatment || "",
    });
    planJson = merged.planJson;
    planMarkdown = merged.planMarkdown;
    storyboardStory = merged.storyboardStory;
    styleBrief = merged.styleBrief;
    directorTreatment = merged.directorTreatment;
  }

  const plannedBeats = Array.isArray(planJson?.beats) ? planJson.beats.length : 0;
  const plannedSeconds = Number.isFinite(Number(planJson?.total_seconds))
    ? Number(planJson.total_seconds)
    : (Array.isArray(planJson?.beats) ? planJson.beats.reduce((sum, b) => sum + (Number(b?.duration_sec) || 0), 0) : 0);

  const derivedBible = inherited.bible || styleBrief;
  if (styleBrief || derivedBible || directorTreatment || inherited.director_style) {
    await updateDoc(framework, seriesStoreKey(series), () => createEmptySeries(series), (sDoc) => {
      if (styleBrief) sDoc.style = styleBrief;
      if (!sDoc.series_bible && derivedBible) sDoc.series_bible = derivedBible;
      if (inherited.director_style && !sDoc.director_style) sDoc.director_style = inherited.director_style;
      if (directorTreatment && !sDoc.director_treatment) sDoc.director_treatment = directorTreatment;
      sDoc.updatedAt = new Date().toISOString();
    }, log);
  }

  const { value: epDoc } = await updateDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
    (ep) => {
      if (!ep.series_bible && derivedBible) {
        ep.series_bible = derivedBible;
        ep.bible = derivedBible;
      }
      if (styleBrief) ep.style = styleBrief;
      if (inherited.director_style) ep.director_style = inherited.director_style;
      if (directorTreatment) ep.director_treatment = directorTreatment;
      ep.ratio = inherited.ratio;
      ep.mp = inherited.mp;
      ep.episode_seconds = targetSeconds;
      ep.target_beats = targetBeats;
      ep.plan = {
        sceneRunId: primaryRunId,
        plan_markdown: planMarkdown,
        storyboard_story: storyboardStory,
        style_brief: styleBrief,
        plan_json: planJson,
        at: new Date().toISOString(),
      };
    },
    log,
  );
  await syncSummary(framework, epDoc, log);
  const contentAudit = auditEpisodeContent({
    formatPreset: formatPreset.key,
    formatOverrides: inherited.format_overrides,
    storyText: storyboardStory || planMarkdown,
    planJson,
  });
  assertContentGate(contentAudit, inputs.strict_content_gate === true);

  return {
    outputs: {
      action: "design_plan",
      episode: episodeLabel(series, episodeNo),
      episodeKey: episodeKey(series, episodeNo),
      sceneRunId: primaryRunId,
      formatPreset: formatPreset.key,
      targetSeconds,
      targetBeats,
      plannedSeconds,
      plannedBeats,
      ...(batched ? { batched: true, actCount } : {}),
      ...(warnings.length ? { warnings } : {}),
      plan_markdown: planMarkdown,
      storyboard_story: storyboardStory,
      style_brief: styleBrief,
      director_treatment: directorTreatment,
      plan_json: planJson,
      contentAudit,
      nextActionHint: `节奏策划已完成（目标 ${targetSeconds} 秒 / ${targetBeats} 拍），建议先调用 review_story(series="${series}", episode_no="${episodeNo}") 审查剧情与台词质量并确认通过，再进入定妆与分镜。`,
    },
  };
}
