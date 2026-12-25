import { classifyUpstreamFailure } from "../director.mjs";
import {
  formatStandardPromptBlock,
  parseEpisodeSeconds,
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
  safeId,
  seriesStoreKey,
  syncSummary,
  updateDoc,
} from "../state.mjs";

export async function ideateTopics({ framework, inputs, log }) {
  const niche = String(inputs.niche || inputs.idea || "").trim();
  if (!niche) throw new Error("请填写赛道方向或灵感关键词（idea / niche）");
  const mergedTopicConstraints = [
    typeof inputs.custom_prompt === "string" ? inputs.custom_prompt.trim() : "",
    typeof inputs.constraints === "string" ? inputs.constraints.trim() : "",
  ].filter(Boolean).join("\n\n");
  const sceneInputs = {
    niche,
    emotion_tone: inputs.emotion_tone || "强反转 / 爽感",
    ...(inputs.audience ? { audience: String(inputs.audience).trim() } : {}),
    ...(inputs.count ? { count: Number(inputs.count) } : { count: 6 }),
    ...(mergedTopicConstraints ? { constraints: mergedTopicConstraints } : {}),
  };
  const res = await runBoundScene(framework, {
    scene: "topic",
    inputValues: sceneInputs,
    title: "选题孵化：" + niche.slice(0, 24),
  });
  return {
    outputs: {
      action: "ideate_topics",
      sceneRunId: res.runId,
      topics_markdown: res.get("topics_markdown") || "",
      top_idea: res.get("top_idea") || "",
      topics_json: res.get("topics_json") || [],
    },
  };
}

export async function createStory({ framework, inputs, log }) {
  const series = safeId(inputs.series, "剧集名");
  const episodeNo = safeId(inputs.episode_no || "1", "集号");
  const premise = String(inputs.premise || inputs.idea || "").trim();
  if (!premise) throw new Error("请填写故事灵感或本集方向（idea / premise）");
  const { value: existingSeries } = await loadDoc(framework, seriesStoreKey(series), () => createEmptySeries(series));
  const existingBible = String(inputs.existing_bible || inputs.series_bible || existingSeries.series_bible || "").trim();
  const formatPreset = resolveFormatPreset(inputs.format_preset || existingSeries.format_preset);
  const customPrompt = (typeof inputs.custom_prompt === "string" && inputs.custom_prompt.trim())
    || (typeof existingSeries.custom_prompt === "string" && existingSeries.custom_prompt.trim())
    || "";
  const rawPromptMode = (typeof inputs.prompt_mode === "string" && inputs.prompt_mode.trim())
    || (typeof existingSeries.prompt_mode === "string" && existingSeries.prompt_mode.trim())
    || "append";
  const promptMode = rawPromptMode.toLowerCase() === "replace" ? "replace" : "append";
  const payoffStyles = Array.isArray(inputs.payoff_styles)
    ? inputs.payoff_styles.map((s) => String(s || "").trim()).filter(Boolean).join(",")
    : String(inputs.payoff_styles || existingSeries.payoff_styles || "").trim();
  const storyStandard = formatStandardPromptBlock(
    formatPreset.key,
    "story",
    inputs.format_overrides || existingSeries.format_overrides || null,
    { customPrompt, promptMode, payoffStyles },
  );
  const baseStyleTone = String(inputs.style || existingSeries.style || formatPreset.defaultStyle).trim();

  const targetEpisodeSeconds = inputs.episode_seconds !== undefined && inputs.episode_seconds !== null && inputs.episode_seconds !== ""
    ? parseEpisodeSeconds(inputs.episode_seconds, { strict: true })
    : (inputs.target_seconds !== undefined && inputs.target_seconds !== null && inputs.target_seconds !== ""
      ? parseEpisodeSeconds(inputs.target_seconds, { strict: true })
      : parseEpisodeSeconds(existingSeries.episode_seconds, { strict: false }));
  const longEpisodeHint = targetEpisodeSeconds && targetEpisodeSeconds > 90
    ? `【单集目标时长与篇幅】本集目标约 ${targetEpisodeSeconds} 秒（${Math.round((targetEpisodeSeconds / 60) * 10) / 10} 分钟），请按多幕递进结构展开足够饱满的冲突回合与细节交锋，建议正文约 ${Math.round(targetEpisodeSeconds * 5.5)}–${Math.round(targetEpisodeSeconds * 8.5)} 字，避免压缩成 600–1200 字短梗概。`
    : "";
  const storyPremiseParts = [premise, longEpisodeHint, storyStandard].filter(Boolean);
  const sceneInputs = {
    premise: storyPremiseParts.join("\n\n"),
    mode: inputs.mode || (existingBible ? "续写下一集（基于已有设定与前情）" : "系列剧 / 漫剧（世界观 + 分集大纲 + 首集正文）"),
    genre: inputs.genre || "悬疑反转",
    ...(inputs.episode_count ? { episode_count: Number(inputs.episode_count) } : { episode_count: 3 }),
    ...(baseStyleTone ? { style_tone: baseStyleTone } : {}),
    ...(existingBible ? { existing_bible: existingBible } : {}),
  };

  log("info", "开始创作故事与分集档案", { series, episodeNo });
  let res;
  try {
    res = await runBoundScene(framework, {
      scene: "story",
      inputValues: sceneInputs,
      title: episodeLabel(series, episodeNo) + " 故事创作",
    });
  } catch (error) {
    const msg = String(error?.message ?? error);
    const diag = classifyUpstreamFailure(msg);
    throw new Error(
      `${msg}\n【失败分类：${diag.category}】${diag.advice}\n【降级路径】可直接调用 create_episode（传入 series、episode_no、series_bible 与 idea）跳过故事正文生成，随后继续 design_plan / generate_assets / run_segment。`,
    );
  }

  const seriesBible = String(res.get("series_bible") || existingBible || "").trim();
  const downstreamStory = String(res.get("downstream_story") || "").trim();
  const storyMarkdown = String(res.get("story_markdown") || "").trim();
  const storyJson = res.get("story_json") || null;
  await updateDoc(framework, seriesStoreKey(series), () => createEmptySeries(series), (sDoc) => {
    if (seriesBible) sDoc.series_bible = seriesBible;
    sDoc.format_preset = formatPreset.key;
    if (inputs.style) sDoc.style = String(inputs.style).trim();
    else if (!sDoc.style) sDoc.style = formatPreset.defaultStyle;
    if (payoffStyles) sDoc.payoff_styles = payoffStyles;
    if (!sDoc.director_style) sDoc.director_style = formatPreset.defaultDirectorStyle;
    const outlines = storyJson?.blueprint?.episode_outlines;
    if (Array.isArray(outlines) && outlines.length) sDoc.outlines = outlines;
    sDoc.updatedAt = new Date().toISOString();
  }, log);

  const { value: epDoc } = await updateDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
    (ep) => {
      if (seriesBible) {
        ep.series_bible = seriesBible;
        ep.bible = seriesBible;
      }
      ep.format_preset = formatPreset.key;
      if (payoffStyles) ep.payoff_styles = payoffStyles;
      if (inputs.style) ep.style = String(inputs.style).trim();
      else if (!ep.style) ep.style = formatPreset.defaultStyle;
      if (!ep.director_style) ep.director_style = formatPreset.defaultDirectorStyle;
      if (inputs.ratio) ep.ratio = inputs.ratio;
      if (inputs.mp) ep.mp = inputs.mp;
      if (targetEpisodeSeconds != null) ep.episode_seconds = targetEpisodeSeconds;
      ep.story = {
        sceneRunId: res.runId,
        downstream_story: downstreamStory,
        story_markdown: storyMarkdown,
        at: new Date().toISOString(),
      };
    },
    log,
  );
  await syncSummary(framework, epDoc, log);

  return {
    outputs: {
      action: "create_story",
      episode: episodeLabel(series, episodeNo),
      episodeKey: episodeKey(series, episodeNo),
      sceneRunId: res.runId,
      story_markdown: storyMarkdown,
      downstream_story: downstreamStory,
      series_bible: seriesBible,
      formatPreset: formatPreset.key,
      ...(targetEpisodeSeconds != null ? { targetEpisodeSeconds } : {}),
      story_json: storyJson,
      nextActionHint: `剧情已生成，建议先调用 review_story(series="${series}", episode_no="${episodeNo}") 审查剧情与台词质量并确认通过，再进入定妆与分镜。`,
    },
  };
}

export async function adaptSource({ framework, inputs, log }) {
  const series = safeId(inputs.series, "剧集名");
  const episodeNo = safeId(inputs.episode_no || "1", "集号");
  const sourceText = String(inputs.source_text || inputs.idea || "").trim();
  if (!sourceText) throw new Error("请粘贴需要改编的原始长文或小说内容（idea / source_text）");
  const { value: existingSeriesForAdapt } = await loadDoc(framework, seriesStoreKey(series), () => createEmptySeries(series));
  const formatPreset = resolveFormatPreset(inputs.format_preset || existingSeriesForAdapt.format_preset);
  const rawAdaptSeconds = (inputs.episode_seconds !== undefined && inputs.episode_seconds !== null && inputs.episode_seconds !== "")
    ? inputs.episode_seconds
    : (inputs.target_seconds !== undefined && inputs.target_seconds !== null && inputs.target_seconds !== "")
      ? inputs.target_seconds
      : existingSeriesForAdapt.episode_seconds;
  const targetEpisodeSeconds = rawAdaptSeconds !== undefined && rawAdaptSeconds !== null && rawAdaptSeconds !== ""
    ? parseEpisodeSeconds(rawAdaptSeconds, { strict: true })
    : formatPreset.recommendedEpisodeSeconds;
  const customPrompt = typeof inputs.custom_prompt === "string" ? inputs.custom_prompt.trim() : "";
  const promptMode = String(inputs.prompt_mode || "append").trim().toLowerCase() === "replace" ? "replace" : "append";
  const adaptPayoffStyles = Array.isArray(inputs.payoff_styles)
    ? inputs.payoff_styles.map((s) => String(s || "").trim()).filter(Boolean).join(",")
    : String(inputs.payoff_styles || "").trim();
  const adaptDurationHint = targetEpisodeSeconds > 120
    ? `【长集目标时长要求】每集实际剧情体量必须支撑约 ${targetEpisodeSeconds} 秒（${Math.round((targetEpisodeSeconds / 60) * 10) / 10} 分钟），建议每集保留约 ${Math.round(targetEpisodeSeconds * 5.5)}–${Math.round(targetEpisodeSeconds * 8.5)} 字的有效对白与动作交锋（按单拍 12 秒约 ${Math.round(targetEpisodeSeconds / 12)} 拍编排多幕冲突）。`
    : "";
  const keepParts = [
    formatStandardPromptBlock(formatPreset.key, "story", inputs.format_overrides || existingSeriesForAdapt.format_overrides || null, { customPrompt, promptMode, payoffStyles: adaptPayoffStyles }),
    adaptDurationHint,
    typeof inputs.keep_requirements === "string" && inputs.keep_requirements.trim() ? inputs.keep_requirements.trim() : "",
  ].filter(Boolean);
  const sceneInputs = {
    source_text: sourceText,
    target_episodes: Number(inputs.target_episodes || 3),
    episode_seconds: targetEpisodeSeconds,
    adaptation_style: inputs.adaptation_style || `${formatPreset.label}改编`,
    ...(keepParts.length ? { keep_requirements: keepParts.join("\n\n") } : {}),
  };

  log("info", "开始长文改编拆集", { series, targetEpisodes: sceneInputs.target_episodes, episodeSeconds: targetEpisodeSeconds });
  let sceneLimitNote = null;
  let res;
  try {
    res = await runBoundScene(framework, {
      scene: "adapt",
      inputValues: sceneInputs,
      title: series + " 长文改编拆集",
    });
  } catch (err) {
    const msg = String(err?.message ?? err);
    if (targetEpisodeSeconds > 120 && /120|maximum|不能大于|episode_seconds/i.test(msg)) {
      sceneLimitNote = `上游长文改编场景单次 episode_seconds 上限为 120 秒，已按 120 秒参数重试并在 keep_requirements 中保留完整 ${targetEpisodeSeconds} 秒篇幅要求。`;
      log("warn", sceneLimitNote, { series, targetEpisodeSeconds });
      res = await runBoundScene(framework, {
        scene: "adapt",
        inputValues: { ...sceneInputs, episode_seconds: 120 },
        title: series + " 长文改编拆集",
      });
    } else {
      throw err;
    }
  }

  const adaptationMarkdown = String(res.get("adaptation_markdown") || "").trim();
  const episode1Ready = String(res.get("episode_1_ready") || "").trim();
  const episodesJson = res.get("episodes_json") || null;
  const styleSuggestion = String(episodesJson?.style_suggestion || inputs.style || "").trim();

  await updateDoc(framework, seriesStoreKey(series), () => createEmptySeries(series), (sDoc) => {
    if (styleSuggestion) sDoc.style = styleSuggestion;
    if (Array.isArray(episodesJson?.episodes)) {
      sDoc.outlines = episodesJson.episodes.map(e => ({
        episode_no: e.episode_no,
        episode_title: e.episode_title,
        opening_hook: e.opening_hook,
        cliffhanger: e.cliffhanger,
      }));
    }
    if (Array.isArray(episodesJson?.shared_assets) && episodesJson.shared_assets.length && !sDoc.series_bible) {
      sDoc.series_bible = episodesJson.shared_assets
        .map(a => `${a.name}：${a.visual_anchors || ""}`)
        .join("\n");
    }
    sDoc.updatedAt = new Date().toISOString();
  }, log);

  const { value: epDoc } = await updateDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
    (ep) => {
      if (styleSuggestion) ep.style = styleSuggestion;
      if (inputs.ratio) ep.ratio = inputs.ratio;
      if (inputs.mp) ep.mp = inputs.mp;
      ep.episode_seconds = targetEpisodeSeconds;
      ep.story = {
        sceneRunId: res.runId,
        downstream_story: episode1Ready,
        story_markdown: adaptationMarkdown,
        at: new Date().toISOString(),
      };
    },
    log,
  );
  await syncSummary(framework, epDoc, log);

  return {
    outputs: {
      action: "adapt_source",
      episode: episodeLabel(series, episodeNo),
      episodeKey: episodeKey(series, episodeNo),
      sceneRunId: res.runId,
      adaptation_markdown: adaptationMarkdown,
      episode_1_ready: episode1Ready,
      episodes_json: episodesJson,
      targetEpisodeSeconds,
      ...(sceneLimitNote ? { sceneLimitNote } : {}),
      nextActionHint: `改编剧情已生成，建议先调用 review_story(series="${series}", episode_no="${episodeNo}") 审查剧情与台词质量并确认通过，再进入定妆与分镜。`,
    },
  };
}
