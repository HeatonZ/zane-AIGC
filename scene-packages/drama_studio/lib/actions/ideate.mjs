import { classifyUpstreamFailure } from "../director.mjs";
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
  const sceneInputs = {
    niche,
    emotion_tone: inputs.emotion_tone || "强反转 / 爽感",
    ...(inputs.audience ? { audience: String(inputs.audience).trim() } : {}),
    ...(inputs.count ? { count: Number(inputs.count) } : { count: 6 }),
    ...(inputs.constraints ? { constraints: String(inputs.constraints).trim() } : {}),
  };
  log("info", "开始孵化爆款选题", { niche: niche.slice(0, 60) });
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

  const sceneInputs = {
    premise,
    mode: inputs.mode || (existingBible ? "续写下一集（基于已有设定与前情）" : "系列剧 / 漫剧（世界观 + 分集大纲 + 首集正文）"),
    genre: inputs.genre || "悬疑反转",
    ...(inputs.episode_count ? { episode_count: Number(inputs.episode_count) } : { episode_count: 3 }),
    ...(inputs.style ? { style_tone: String(inputs.style).trim() } : {}),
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
    if (inputs.style) sDoc.style = String(inputs.style).trim();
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
      if (inputs.style) ep.style = String(inputs.style).trim();
      if (inputs.ratio) ep.ratio = inputs.ratio;
      if (inputs.mp) ep.mp = inputs.mp;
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
      story_json: storyJson,
    },
  };
}

export async function adaptSource({ framework, inputs, log }) {
  const series = safeId(inputs.series, "剧集名");
  const episodeNo = safeId(inputs.episode_no || "1", "集号");
  const sourceText = String(inputs.source_text || inputs.idea || "").trim();
  if (!sourceText) throw new Error("请粘贴需要改编的原始长文或小说内容（idea / source_text）");

  const sceneInputs = {
    source_text: sourceText,
    target_episodes: Number(inputs.target_episodes || 3),
    episode_seconds: Number(inputs.episode_seconds || inputs.target_seconds || 60),
    adaptation_style: inputs.adaptation_style || "强反转短剧 / 漫剧改编",
    ...(inputs.keep_requirements ? { keep_requirements: String(inputs.keep_requirements).trim() } : {}),
  };

  log("info", "开始长文改编拆集", { series, targetEpisodes: sceneInputs.target_episodes });
  const res = await runBoundScene(framework, {
    scene: "adapt",
    inputValues: sceneInputs,
    title: series + " 长文改编拆集",
  });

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
    },
  };
}
