import { formatDirectorTreatmentBlock } from "../director.mjs";
import { assertContentGate, auditEpisodeContent, formatStandardPromptBlock, resolveFormatPreset } from "../format_standards.mjs";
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

export async function designPlan({ framework, inputs, log }) {
  const series = safeId(inputs.series, "剧集名");
  const episodeNo = safeId(inputs.episode_no || "1", "集号");
  const { value: seriesDoc } = await loadDoc(framework, seriesStoreKey(series), () => createEmptySeries(series));
  const { value: epBefore } = await loadDoc(framework, episodeStoreKey(series, episodeNo), () => createEmptyEpisode(series, episodeNo));
  const inherited = resolveInheritedContext(inputs, epBefore, seriesDoc);

  const idea = String(inputs.idea || inputs.brief || epBefore.idea || epBefore.story?.downstream_story || "").trim();
  const formatPreset = resolveFormatPreset(inherited.format_preset, inherited.format_overrides);
  const targetSecRaw = Number(inputs.target_seconds);
  const targetSeconds = Number.isFinite(targetSecRaw) && targetSecRaw >= 15 && targetSecRaw <= 600
    ? Math.round(targetSecRaw)
    : formatPreset.recommendedEpisodeSeconds;

  const targetBeatsRaw = Number(inputs.target_beats);
  const targetBeats = Number.isFinite(targetBeatsRaw) && targetBeatsRaw >= 2 && targetBeatsRaw <= 60
    ? Math.round(targetBeatsRaw)
    : formatPreset.recommendedBeatsCount;
  const standardBlock = formatStandardPromptBlock(formatPreset.key, "plan", inherited.format_overrides, {
    customPrompt: inherited.custom_prompt,
    promptMode: inherited.prompt_mode,
    payoffStyles: inherited.payoff_styles,
  });
  const constraintParts = standardBlock ? [standardBlock] : [];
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

  const sceneInputs = {
    idea,
    genre: inputs.genre || inherited.genre || "强反转短剧 / 漫剧",
    target_seconds: targetSeconds,
    ...(targetBeats ? { target_beats: targetBeats } : {}),
    ratio: inherited.ratio,
    ...(inherited.style ? { style: inherited.style } : {}),
    ...(mergedConstraints ? { constraints: mergedConstraints } : {}),
  };
  log("info", "开始短视频节奏与视觉冲击策划", { series, episodeNo, targetSeconds });
  const res = await runBoundScene(framework, {
    scene: "plan",
    inputValues: sceneInputs,
    title: episodeLabel(series, episodeNo) + " 短视频策划",
  });

  const planMarkdown = String(res.get("plan_markdown") || "").trim();
  const storyboardStory = String(res.get("storyboard_story") || "").trim();
  const styleBrief = String(res.get("style_brief") || inherited.style || "").trim();
  const planJson = res.get("plan_json") || null;
  const directorTreatment = String(
    (planJson && typeof planJson === "object" ? planJson.director_treatment : "")
      || inherited.director_treatment
      || "",
  ).trim();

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
      ep.plan = {
        sceneRunId: res.runId,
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
      sceneRunId: res.runId,
      formatPreset: formatPreset.key,
      plan_markdown: planMarkdown,
      storyboard_story: storyboardStory,
      style_brief: styleBrief,
      director_treatment: directorTreatment,
      plan_json: planJson,
      contentAudit,
      nextActionHint: `节奏策划已完成，建议先调用 review_story(series="${series}", episode_no="${episodeNo}") 审查剧情与台词质量并确认通过，再进入定妆与分镜。`,
    },
  };
}
