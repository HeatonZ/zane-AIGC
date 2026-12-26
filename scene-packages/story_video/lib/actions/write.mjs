/**
 * 故事工坊内置编剧/起稿动作：ideate_topics / write_story / adapt_source。
 * 直接复用平台底层写作场景（topic_ideation / story_creation / long_text_adaptation），
 * 注入故事工坊 v3.4+ 高密钩子/爽点/温情纪实硬规范，并在 write_story / adapt_source 落库前
 * 执行 strict 叙事质检 + 自动重写自愈（最多 2 轮）。
 */
import {
  buildAntiRepetitionBlock,
  buildStoryWriterPromptBlock,
  evaluateStoryCraft,
  formatStrictGateError,
  normalizeNarrativeGate,
  resolveStoryTrack,
} from "../narrative.mjs";
import { buildFramePlan, resolveImageStyle, splitStoryIntoLines } from "../script.mjs";
import { runBoundScene } from "../sdk.mjs";
import { mergeLogicReviewIntoAudit, runStoryLogicReview } from "../storyReview.mjs";
import {
  SUMMARY_KEY,
  createEmptySeries,
  createEmptyStory,
  createEmptySummary,
  hasStore,
  loadDoc,
  normalizeBool,
  resolveInheritedContext,
  safeId,
  seriesStoreKey,
  storyKey,
  storyLabel,
  storyStoreKey,
  syncSeriesSummary,
  syncStorySummary,
  updateDoc,
} from "../state.mjs";
import { isDefaultOrPresetStyle } from "../style_presets.mjs";

const TRACK_TO_EMOTION_TONE = {
  suspense_twist: "悬疑猎奇 / 细思极恐",
  modern_fable: "信息差 / 颠覆认知",
  hidden_history: "信息差 / 颠覆认知",
  counter_intuitive: "信息差 / 颠覆认知",
  silver_wisdom: "强反转 / 爽感",
  warm_chronicle: "情绪共鸣 / 扎心",
  freeform: "强反转 / 爽感",
};

const TRACK_TO_STORY_GENRE = {
  suspense_twist: "悬疑反转",
  modern_fable: "怪谈 / 暗黑童话",
  hidden_history: "古风权谋 / 武侠",
  counter_intuitive: "都市情感 / 现实成长",
  silver_wisdom: "都市情感 / 现实成长",
  warm_chronicle: "都市情感 / 现实成长",
  freeform: "悬疑反转",
};

const TRACK_TO_ADAPT_STYLE = {
  suspense_twist: "悬疑解说 / 故事推文",
  modern_fable: "悬疑解说 / 故事推文",
  hidden_history: "悬疑解说 / 故事推文",
  counter_intuitive: "高能干货 / 信息差提炼",
  silver_wisdom: "强反转短剧 / 漫剧改编",
  warm_chronicle: "情绪共鸣 / 情感叙事",
  freeform: "悬疑解说 / 故事推文",
};

const WRAPPER_TAG_LINE_RE = /^【(?:作品名|作品与本集|本集标题|分集大纲|核心卖点|改编系列与本集|前3秒抓手|统一视觉资产锚点|核心人物与场景固定视觉设定|本集改编剧情|本集完整剧情正文|视觉冲击重点|集尾断章钩子|重点视觉画面提示)】/;
const TRAILING_SECTION_RE = /\n?【(?:视觉冲击重点|集尾断章钩子|重点视觉画面提示)】[\s\S]*$/;

function cleanStoryBody(raw) {
  let text = String(raw || "").trim();
  if (!text) return "";
  // 去掉可能混入的 Markdown 标题或代码块围栏
  text = text.replace(/^```(?:markdown|text|md)?\s*/i, "").replace(/\s*```$/i, "").trim();
  // 若传入的是 episode_1_ready / downstream_story 这类包装稿，只截取正文段落
  for (const marker of ["【本集改编剧情】", "【本集完整剧情正文】"]) {
    const idx = text.indexOf(marker);
    if (idx >= 0) {
      text = text.slice(idx + marker.length).replace(TRAILING_SECTION_RE, "").trim();
      break;
    }
  }
  const lines = text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  const filtered = lines.filter((l) => !/^#{1,4}\s+/.test(l) && !WRAPPER_TAG_LINE_RE.test(l));
  return (filtered.length ? filtered : lines).join("\n").trim();
}

function extractStoryTextFromCreation(res) {
  const storyJson = res.get("story_json") || null;
  const fromJson = storyJson?.written_episode?.story_body;
  if (typeof fromJson === "string" && fromJson.trim()) {
    return { storyText: cleanStoryBody(fromJson), storyJson };
  }
  const downstream = res.get("downstream_story");
  if (typeof downstream === "string" && downstream.trim()) {
    return { storyText: cleanStoryBody(downstream), storyJson };
  }
  const markdown = res.get("story_markdown");
  return { storyText: cleanStoryBody(markdown), storyJson };
}

function deriveBriefFields({ storyText, storyLines, storyJson, episodesJson, inputs, episodeNo }) {
  const bp = storyJson?.blueprint || {};
  const ep = storyJson?.written_episode || {};
  const epList = Array.isArray(episodesJson?.episodes) ? episodesJson.episodes : [];
  const epIdx = Math.max(0, (Number(episodeNo) || 1) - 1);
  const matchedEp = epList[epIdx] || epList[0] || {};
  const outlines = Array.isArray(bp.episode_outlines) ? bp.episode_outlines : [];
  const outline = outlines[epIdx] || outlines[0] || {};

  const firstLine = storyLines[0] || "";
  const lastLine = storyLines[storyLines.length - 1] || "";

  const hookLine = String(
    inputs.hook_line
    || outline.opening_hook
    || matchedEp.opening_hook
    || firstLine
    || "",
  ).trim().slice(0, 120);

  const twistOrInsight = String(
    inputs.twist_or_insight
    || bp.core_twist
    || outline.twist
    || outline.cliffhanger_or_ending
    || matchedEp.cliffhanger
    || outline.plot_beats
    || bp.logline
    || (storyLines.length >= 4 ? storyLines[Math.floor(storyLines.length * 0.7)] : "")
    || "",
  ).trim().slice(0, 160);

  const payoffLine = String(
    inputs.payoff_line
    || outline.payoff
    || outline.cliffhanger_or_ending
    || ep.ending_state_for_next
    || (storyLines.length >= 3 ? storyLines[Math.max(0, storyLines.length - 2)] : "")
    || "",
  ).trim().slice(0, 160);

  const takeaway = String(
    inputs.takeaway
    || bp.logline
    || lastLine
    || "",
  ).trim().slice(0, 120);

  const title = String(
    inputs.title
    || ep.episode_title
    || matchedEp.episode_title
    || bp.series_title
    || "",
  ).trim().slice(0, 80);

  return { hookLine, twistOrInsight, payoffLine, takeaway, title };
}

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

async function loadRecentStorySnapshots(
  framework,
  { excludeSeries = "", excludeEpisodeNo = "", limit = 6, log } = {},
) {
  if (!hasStore(framework)) return [];
  try {
    const { value: summary } = await loadDoc(framework, SUMMARY_KEY, createEmptySummary);
    const storiesMap = summary?.stories && typeof summary.stories === "object" ? summary.stories : {};
    const excludeKey = excludeSeries && excludeEpisodeNo ? storyKey(excludeSeries, excludeEpisodeNo) : "";
    const entries = Object.values(storiesMap)
      .filter((item) => item && typeof item === "object" && !item.deleted && item.series && item.episode_no)
      .filter((item) => !excludeKey || storyKey(item.series, item.episode_no) !== excludeKey)
      .sort((a, b) => String(b.updatedAt || "").localeCompare(String(a.updatedAt || "")))
      .slice(0, Math.max(1, Math.min(12, Number(limit) || 6)));

    if (!entries.length) return [];

    const docs = await Promise.all(
      entries.map(async (item) => {
        try {
          const { doc, value } = await loadDoc(
            framework,
            storyStoreKey(item.series, item.episode_no),
            () => createEmptyStory(item.series, item.episode_no),
          );
          if (!doc || !value || value.deleted) return null;
          return value;
        } catch {
          return null;
        }
      }),
    );
    return docs.filter((d) => d && (d.story || d.title || d.hook_line));
  } catch (error) {
    log?.("warn", "读取近期故事结构指纹失败，已跳过防同质化上下文", {
      reason: String(error?.message || error || "").slice(0, 160),
    });
    return [];
  }
}

export async function ideateTopics({ framework, inputs = {}, log }) {
  const niche = String(inputs.idea || inputs.niche || inputs.series || "").trim();
  if (!niche) throw new Error("请填写选题方向、关键词或脑洞（idea）");

  const track = resolveStoryTrack(inputs.story_track);
  const recentStories = await loadRecentStorySnapshots(framework, { limit: 6, log });
  const antiRepetition = buildAntiRepetitionBlock(recentStories, { currentTrack: track.id });
  const trackSpec = buildStoryWriterPromptBlock(track.id, {
    audience: typeof inputs.audience === "string" ? inputs.audience.trim() : "",
    antiRepetitionBlock: antiRepetition.block,
  });
  const mergedConstraints = [
    trackSpec,
    typeof inputs.constraints === "string" ? inputs.constraints.trim() : "",
  ].filter(Boolean).join("\n\n");

  const sceneInputs = {
    niche,
    emotion_tone: inputs.emotion_tone || TRACK_TO_EMOTION_TONE[track.id] || "强反转 / 爽感",
    ...(inputs.audience ? { audience: String(inputs.audience).trim() } : {}),
    count: Math.max(1, Math.min(12, Number(inputs.count) || 6)),
    constraints: mergedConstraints,
  };

  log?.("info", "开始孵化故事工坊选题", {
    niche: niche.slice(0, 32),
    storyTrack: track.id,
    recentStoriesAnalyzed: antiRepetition.analyzedCount,
    overloadedPatterns: antiRepetition.overloadedPatterns,
  });
  const res = await runBoundScene(framework, {
    scene: "topic",
    inputValues: sceneInputs,
    title: `故事选题孵化：${niche.slice(0, 24)}`,
    log,
  });

  return {
    outputs: {
      action: "ideate_topics",
      storyTrack: track.id,
      sceneRunId: res.runId,
      topics_markdown: String(res.get("topics_markdown") || ""),
      top_idea: String(res.get("top_idea") || ""),
      topics_json: res.get("topics_json") || [],
      antiRepetition: {
        analyzedCount: antiRepetition.analyzedCount,
        overloadedPatterns: antiRepetition.overloadedPatterns,
        recurringNames: antiRepetition.recurringNames,
        recentTitles: antiRepetition.recentTitles,
      },
      message: `已完成「${track.label}」赛道选题孵化，可直接选用 top_idea 调用 write_story 成稿。`,
    },
  };
}
export async function writeStory({ framework, inputs = {}, log }) {
  const series = safeId(inputs.series, "系列名");
  const episodeNo = safeId(inputs.episode_no ?? "1", "篇号/集号");

  const { doc: existingSeriesExists, value: seriesDoc } = await loadDoc(
    framework,
    seriesStoreKey(series),
    () => createEmptySeries(series),
  );
  const { value: existingStory } = await loadDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
  );

  const track = resolveStoryTrack(inputs.story_track || existingStory.story_track || seriesDoc.story_track);
  const existingBible = String(inputs.series_bible || seriesDoc.series_bible || "").trim();
  const existingDraft = String(inputs.story || existingStory.story || "").trim();
  const rewriteInstructions = String(inputs.rewrite_instructions || "").trim();
  const premise = String(inputs.idea || inputs.premise || inputs.title || "").trim()
    || (existingDraft ? `基于现有初稿重写《${series} 第${episodeNo}篇》` : "");

  if (!premise) {
    throw new Error("请填写故事灵感/梗概（idea），或在已有初稿上提供改稿要求（rewrite_instructions）");
  }

  const maxRewriteRounds = Math.max(0, Math.min(2, Number(inputs.max_rewrite_rounds ?? 2)));
  const autoStoryReview = normalizeBool(inputs.auto_story_review, true);
  const inheritedSeriesGate = normalizeNarrativeGate(seriesDoc?.narrative_gate, "strict");
  const effectiveGate = inheritedSeriesGate === "strict" ? "strict" : normalizeNarrativeGate(inputs.narrative_gate, "strict");
  const callerConstraints = String(inputs.constraints ?? "").trim();
  const callerAudience = String(inputs.audience ?? "").trim();

  const mode = inputs.mode
    || (Number(episodeNo) > 1 && existingBible
      ? "续写下一集（基于已有设定与前情）"
      : (Number(inputs.episode_count) > 1 ? "系列剧 / 漫剧（世界观 + 分集大纲 + 首集正文）" : "单集完整短故事"));
  const genre = inputs.genre || TRACK_TO_STORY_GENRE[track.id] || "悬疑反转";

  let lastRes = null;
  let storyText = "";
  let storyLines = [];
  let storyJson = null;
  let brief = null;
  let audit = null;
  let lastLogicReview = null;
  let logicRewriteBrief = "";
  let plannedFrames = [];
  let rewriteRoundsUsed = 0;

  const previewCtx = resolveInheritedContext(seriesDoc, existingStory, inputs);
  const previewStyle = resolveImageStyle(previewCtx.image_style, previewCtx.style_preset, previewCtx.style_lock);
  const recentStories = await loadRecentStorySnapshots(framework, {
    excludeSeries: series,
    excludeEpisodeNo: episodeNo,
    limit: 6,
    log,
  });
  const antiRepetition = buildAntiRepetitionBlock(recentStories, { currentTrack: track.id });

  for (let attempt = 0; attempt <= maxRewriteRounds; attempt++) {
    const promptBlock = buildStoryWriterPromptBlock(track.id, {
      rewriteInstructions,
      rewriteIssues: attempt > 0 && audit ? audit.issues : [],
      existingDraft: attempt > 0 ? storyText : existingDraft,
      constraints: callerConstraints,
      audience: callerAudience,
      symbolicPropMode: previewCtx.symbolic_prop_mode,
      logicRewriteBrief: attempt > 0 ? logicRewriteBrief : "",
      antiRepetitionBlock: antiRepetition.block,
    });
    const fullPremise = `${premise}\n\n${promptBlock}`;
    // story_creation 的第二步 story_writer 仅接收 blueprint / mode / style_tone（不接收 premise），
    // 因此必须把字数/句式硬覆盖、调用方 constraints/audience 与全部说书人规范/改稿意见同步写入 style_tone。
    const baseTone = String(inputs.style_tone || `${track.label}；第三人称说书人口吻`).trim();
    const fullStyleTone = [
      baseTone,
      "【硬覆盖】默认单集完整讲完（1 集），忽略默认 600–1200 字剧本要求：story_body 目标成片 2 分钟（严格控制在 360–460 字、约 20–32 句，最高严禁超过 3 分钟 / 576 字），全程第三人称说书人口吻、长短句自然错落（平均每句 12–24 字），严禁写成「角色名：“台词”」剧本对话体，严禁空镜/环境慢抒情开场。",
      promptBlock,
    ].join("\n\n");
    const sceneInputs = {
      premise: fullPremise,
      mode,
      genre,
      episode_count: Math.max(1, Math.min(12, Number(inputs.episode_count) || 1)),
      style_tone: fullStyleTone,
      ...(existingBible ? { existing_bible: existingBible } : {}),
    };

    log?.("info", attempt === 0 ? "调用底层编剧场景创作故事" : `叙事/逻辑质检未通过，启动第 ${attempt} 轮自动重写`, {
      series,
      episodeNo,
      storyTrack: track.id,
      attempt,
    });

    lastRes = await runBoundScene(framework, {
      scene: "story_writer",
      inputValues: sceneInputs,
      title: `${storyLabel(series, episodeNo)} ${attempt === 0 ? "故事创作" : `自动改稿#${attempt}`}`,
      log,
    });

    const extracted = extractStoryTextFromCreation(lastRes);
    storyText = extracted.storyText;
    storyJson = extracted.storyJson;
    storyLines = splitStoryIntoLines(storyText);
    brief = deriveBriefFields({ storyText, storyLines, storyJson, inputs, episodeNo });
    plannedFrames = buildFramePlan(inputs.image_prompts, storyLines, previewStyle, track.id);

    audit = evaluateStoryCraft({
      story: storyText,
      storyLines,
      hookLine: brief.hookLine,
      twistOrInsight: brief.twistOrInsight,
      takeaway: brief.takeaway,
      payoffLine: brief.payoffLine,
      storyTrack: track.id,
      frameCount: plannedFrames.length || Math.max(1, storyLines.length),
    });

    lastLogicReview = null;
    logicRewriteBrief = "";
    if (audit.blockingCount === 0 && autoStoryReview) {
      const reviewRes = await runStoryLogicReview({
        framework,
        series,
        episodeNo,
        title: brief.title || existingStory.title || "",
        story: storyText,
        storyLines,
        hookLine: brief.hookLine,
        twistOrInsight: brief.twistOrInsight,
        payoffLine: brief.payoffLine,
        takeaway: brief.takeaway,
        storyTrack: track.id,
        constraints: callerConstraints,
        seriesBible: String(lastRes.get("series_bible") || existingBible || "").trim(),
        symbolicPropMode: previewCtx.symbolic_prop_mode,
        log,
      });
      audit = mergeLogicReviewIntoAudit(audit, reviewRes);
      lastLogicReview = audit.logicReview || null;
      if (!audit.passed && lastLogicReview?.rewrite_brief) {
        logicRewriteBrief = lastLogicReview.rewrite_brief;
      }
    }

    rewriteRoundsUsed = attempt;
    if (audit.passed) break;
  }

  if (effectiveGate === "strict" && !audit.passed) {
    throw new Error(formatStrictGateError(audit));
  }

  const generatedBible = String(lastRes.get("series_bible") || existingBible || "").trim();
  const now = new Date().toISOString();

  const { value: updatedSeries } = await updateDoc(
    framework,
    seriesStoreKey(series),
    () => createEmptySeries(series),
    (s) => {
      if (generatedBible && (!existingSeriesExists || !s.series_bible || inputs.series_bible)) {
        s.series_bible = generatedBible;
      }
      if (!s.story_track || s.story_track === "freeform" || inputs.story_track) {
        s.story_track = track.id;
      }
      if (inputs.style_preset && String(inputs.style_preset).trim() && (!existingSeriesExists || !s.style_preset)) {
        s.style_preset = String(inputs.style_preset).trim();
      }
      if (inputs.image_style && String(inputs.image_style).trim() && (!existingSeriesExists || isDefaultOrPresetStyle(s.image_style))) {
        s.image_style = resolveImageStyle(inputs.image_style, inputs.style_preset || s.style_preset, inputs.style_lock ?? s.style_lock);
      } else if (inputs.style_preset && (!existingSeriesExists || isDefaultOrPresetStyle(s.image_style))) {
        s.image_style = resolveImageStyle("", inputs.style_preset, "");
      }
      if (inputs.style_lock !== undefined && (!existingSeriesExists || !s.style_lock)) {
        s.style_lock = String(inputs.style_lock ?? "").trim();
      }
      s.updatedAt = now;
    },
    log,
  );
  await syncSeriesSummary(framework, updatedSeries, log);

  const { value: storyDoc } = await updateDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
    (doc) => {
      doc.title = brief.title || doc.title || storyLabel(series, episodeNo);
      doc.story_track = track.id;
      doc.narrative_gate = effectiveGate;
      doc.hook_line = brief.hookLine;
      doc.twist_or_insight = brief.twistOrInsight;
      doc.takeaway = brief.takeaway;
      doc.payoff_line = brief.payoffLine;
      if (inputs.style_preset !== undefined && String(inputs.style_preset).trim()) {
        doc.style_preset = String(inputs.style_preset).trim();
      }
      if (inputs.image_style !== undefined && String(inputs.image_style).trim()) {
        doc.image_style = String(inputs.image_style).trim();
      } else if (inputs.style_preset && String(inputs.style_preset).trim()) {
        doc.image_style = resolveImageStyle("", String(inputs.style_preset).trim(), "");
      }
      if (inputs.style_lock !== undefined) {
        doc.style_lock = String(inputs.style_lock ?? "").trim();
      }
      if (doc.story && doc.story !== storyText && doc.narration?.source === "tts") {
        doc.narration.stale = true;
      }
      doc.story = storyText;
      doc.storyLines = storyLines;
      const ctx = resolveInheritedContext(updatedSeries, doc, inputs);
      const effectiveStyle = resolveImageStyle(ctx.image_style, ctx.style_preset, ctx.style_lock);
      const planned = buildFramePlan(inputs.image_prompts, storyLines, effectiveStyle, track.id);
      if (planned.length) {
        doc.frames = reconcileFrames(doc.frames, planned);
      }
      doc.narrativeAudit = audit;
      doc.logicReview = lastLogicReview;
      doc.writerMeta = {
        sceneRunId: lastRes.runId,
        rewriteRounds: rewriteRoundsUsed,
        updatedAt: now,
      };
      doc.deleted = false;
      doc.deletedAt = null;
      doc.updatedAt = now;
    },
    log,
  );
  await syncStorySummary(framework, storyDoc, log);

  const label = storyLabel(series, episodeNo);
  return {
    outputs: {
      action: "write_story",
      series,
      episodeNo,
      storyId: storyKey(series, episodeNo),
      title: storyDoc.title,
      storyTrack: track.id,
      sceneRunId: lastRes.runId,
      rewriteRounds: rewriteRoundsUsed,
      series_bible: updatedSeries.series_bible || generatedBible,
      hook_line: brief.hookLine,
      twist_or_insight: brief.twistOrInsight,
      payoff_line: brief.payoffLine,
      takeaway: brief.takeaway,
      story: storyText,
      story_markdown: String(lastRes.get("story_markdown") || ""),
      narrativeAudit: audit,
      logicReview: lastLogicReview,
      antiRepetition: {
        analyzedCount: antiRepetition.analyzedCount,
        overloadedPatterns: antiRepetition.overloadedPatterns,
        recurringNames: antiRepetition.recurringNames,
        recentTitles: antiRepetition.recentTitles,
      },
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
      message: `已由内置编剧生成「${label}」（${track.label}，自动改稿 ${rewriteRoundsUsed} 轮，叙事质检 ${audit.grade} ${audit.score}/100${lastLogicReview && !lastLogicReview.skipped ? `，逻辑审稿${lastLogicReview.passed ? "通过" : "未过"}` : ""}），共拆出 ${storyDoc.storyLines.length} 句与 ${storyDoc.frames.length} 镜，可直接进入定妆或逐镜出图。`,
    },
  };
}

export async function adaptSource({ framework, inputs = {}, log }) {
  const series = safeId(inputs.series, "系列名");
  const episodeNo = safeId(inputs.episode_no ?? "1", "篇号/集号");
  const sourceText = String(inputs.source_text || inputs.idea || "").trim();
  if (!sourceText) {
    throw new Error("请粘贴需要改编的原始长文或小说（source_text / idea）");
  }

  const { doc: existingSeriesExists, value: seriesDoc } = await loadDoc(
    framework,
    seriesStoreKey(series),
    () => createEmptySeries(series),
  );
  const { value: existingStory } = await loadDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
  );
  const track = resolveStoryTrack(inputs.story_track || existingStory.story_track || seriesDoc.story_track);
  const maxRewriteRounds = Math.max(0, Math.min(2, Number(inputs.max_rewrite_rounds ?? 2)));
  const autoStoryReview = normalizeBool(inputs.auto_story_review, true);
  const callerConstraints = String(inputs.constraints ?? "").trim();
  const callerAudience = String(inputs.audience ?? "").trim();
  const inheritedSeriesGate = normalizeNarrativeGate(seriesDoc?.narrative_gate, "strict");
  const effectiveGate = inheritedSeriesGate === "strict" ? "strict" : normalizeNarrativeGate(inputs.narrative_gate, "strict");
  const previewCtx = resolveInheritedContext(seriesDoc, existingStory, inputs);
  const previewStyle = resolveImageStyle(previewCtx.image_style, previewCtx.style_preset, previewCtx.style_lock);

  let res = null;
  let episodesJson = null;
  let adaptationMarkdown = "";
  let storyText = "";
  let storyLines = [];
  let brief = null;
  let audit = null;
  let lastLogicReview = null;
  let logicRewriteBrief = "";
  let plannedFrames = [];
  let rewriteRoundsUsed = 0;

  for (let attempt = 0; attempt <= maxRewriteRounds; attempt++) {
    const trackSpec = buildStoryWriterPromptBlock(track.id, {
      rewriteInstructions: inputs.rewrite_instructions,
      rewriteIssues: attempt > 0 && audit ? audit.issues : [],
      existingDraft: attempt > 0 ? storyText : "",
      constraints: callerConstraints,
      audience: callerAudience,
      symbolicPropMode: previewCtx.symbolic_prop_mode,
      logicRewriteBrief: attempt > 0 ? logicRewriteBrief : "",
    });
    const keepRequirements = trackSpec;

    const sceneInputs = {
      source_text: sourceText,
      target_episodes: Math.max(1, Math.min(12, Number(inputs.target_episodes || inputs.episode_count) || 1)),
      episode_seconds: Math.max(60, Math.min(180, Number(inputs.episode_seconds) || 120)),
      adaptation_style: inputs.adaptation_style || TRACK_TO_ADAPT_STYLE[track.id] || "悬疑解说 / 故事推文",
      keep_requirements: keepRequirements,
    };

    log?.("info", attempt === 0 ? "调用底层长文改编场景拆集" : `长文改编质检未通过，启动第 ${attempt} 轮自动重写`, {
      series,
      episodeNo,
      storyTrack: track.id,
      attempt,
    });
    res = await runBoundScene(framework, {
      scene: "adapt",
      inputValues: sceneInputs,
      title: `${series} 长文改编${attempt === 0 ? "" : ` 自动改稿#${attempt}`}`,
      log,
    });

    episodesJson = res.get("episodes_json") || null;
    adaptationMarkdown = String(res.get("adaptation_markdown") || "").trim();
    const episode1Ready = String(res.get("episode_1_ready") || "").trim();
    const epList = Array.isArray(episodesJson?.episodes) ? episodesJson.episodes : [];
    const epIdx = Math.max(0, (Number(episodeNo) || 1) - 1);
    const targetEp = epList[epIdx] || epList[0] || null;
    // 线上 long_text_adaptation 的实际输出字段名为 adapted_story
    const rawBody = targetEp?.adapted_story || targetEp?.story_body || targetEp?.script || episode1Ready || adaptationMarkdown;
    storyText = cleanStoryBody(rawBody);
    storyLines = splitStoryIntoLines(storyText);
    brief = deriveBriefFields({ storyText, storyLines, episodesJson, inputs, episodeNo });
    plannedFrames = buildFramePlan(inputs.image_prompts, storyLines, previewStyle, track.id);

    audit = evaluateStoryCraft({
      story: storyText,
      storyLines,
      hookLine: brief.hookLine,
      twistOrInsight: brief.twistOrInsight,
      takeaway: brief.takeaway,
      payoffLine: brief.payoffLine,
      storyTrack: track.id,
      frameCount: plannedFrames.length || Math.max(1, storyLines.length),
    });

    lastLogicReview = null;
    logicRewriteBrief = "";
    if (audit.blockingCount === 0 && autoStoryReview) {
      const reviewRes = await runStoryLogicReview({
        framework,
        series,
        episodeNo,
        title: brief.title || existingStory.title || "",
        story: storyText,
        storyLines,
        hookLine: brief.hookLine,
        twistOrInsight: brief.twistOrInsight,
        payoffLine: brief.payoffLine,
        takeaway: brief.takeaway,
        storyTrack: track.id,
        constraints: callerConstraints,
        seriesBible: String(seriesDoc.series_bible || "").trim(),
        symbolicPropMode: previewCtx.symbolic_prop_mode,
        log,
      });
      audit = mergeLogicReviewIntoAudit(audit, reviewRes);
      lastLogicReview = audit.logicReview || null;
      if (!audit.passed && lastLogicReview?.rewrite_brief) {
        logicRewriteBrief = lastLogicReview.rewrite_brief;
      }
    }

    rewriteRoundsUsed = attempt;
    if (audit.passed) break;
  }

  if (effectiveGate === "strict" && !audit.passed) {
    throw new Error(formatStrictGateError(audit));
  }

  const sharedAssets = Array.isArray(episodesJson?.shared_assets) ? episodesJson.shared_assets : [];
  const derivedBible = sharedAssets.length
    ? sharedAssets.map((a) => `${a.name || "角色"}：${a.visual_anchors || ""}`).join("\n")
    : "";
  const now = new Date().toISOString();

  const { value: updatedSeries } = await updateDoc(
    framework,
    seriesStoreKey(series),
    () => createEmptySeries(series),
    (s) => {
      if (derivedBible && !s.series_bible) s.series_bible = derivedBible;
      if (!s.story_track || s.story_track === "freeform" || inputs.story_track) s.story_track = track.id;
      if (inputs.style_preset && String(inputs.style_preset).trim() && (!existingSeriesExists || !s.style_preset)) {
        s.style_preset = String(inputs.style_preset).trim();
      }
      if (inputs.image_style && String(inputs.image_style).trim() && (!existingSeriesExists || isDefaultOrPresetStyle(s.image_style))) {
        s.image_style = resolveImageStyle(inputs.image_style, inputs.style_preset || s.style_preset, inputs.style_lock ?? s.style_lock);
      } else if (inputs.style_preset && (!existingSeriesExists || isDefaultOrPresetStyle(s.image_style))) {
        s.image_style = resolveImageStyle("", inputs.style_preset, "");
      }
      if (inputs.style_lock !== undefined && (!existingSeriesExists || !s.style_lock)) {
        s.style_lock = String(inputs.style_lock ?? "").trim();
      }
      s.updatedAt = now;
    },
    log,
  );
  await syncSeriesSummary(framework, updatedSeries, log);

  const { value: storyDoc } = await updateDoc(
    framework,
    storyStoreKey(series, episodeNo),
    () => createEmptyStory(series, episodeNo),
    (doc) => {
      doc.title = brief.title || doc.title || storyLabel(series, episodeNo);
      doc.story_track = track.id;
      doc.narrative_gate = effectiveGate;
      doc.hook_line = brief.hookLine;
      doc.twist_or_insight = brief.twistOrInsight;
      doc.takeaway = brief.takeaway;
      doc.payoff_line = brief.payoffLine;
      if (inputs.style_preset !== undefined && String(inputs.style_preset).trim()) {
        doc.style_preset = String(inputs.style_preset).trim();
      }
      if (inputs.image_style !== undefined && String(inputs.image_style).trim()) {
        doc.image_style = String(inputs.image_style).trim();
      } else if (inputs.style_preset && String(inputs.style_preset).trim()) {
        doc.image_style = resolveImageStyle("", String(inputs.style_preset).trim(), "");
      }
      if (inputs.style_lock !== undefined) {
        doc.style_lock = String(inputs.style_lock ?? "").trim();
      }
      if (doc.story && doc.story !== storyText && doc.narration?.source === "tts") {
        doc.narration.stale = true;
      }
      doc.story = storyText;
      doc.storyLines = storyLines;
      const ctx = resolveInheritedContext(updatedSeries, doc, inputs);
      const effectiveStyle = resolveImageStyle(ctx.image_style, ctx.style_preset, ctx.style_lock);
      const planned = buildFramePlan(inputs.image_prompts, storyLines, effectiveStyle, track.id);
      if (planned.length) {
        doc.frames = reconcileFrames(doc.frames, planned);
      }
      doc.narrativeAudit = audit;
      doc.logicReview = lastLogicReview;
      doc.writerMeta = {
        sceneRunId: res.runId,
        adaptedFromLongText: true,
        rewriteRounds: rewriteRoundsUsed,
        updatedAt: now,
      };
      doc.deleted = false;
      doc.deletedAt = null;
      doc.updatedAt = now;
    },
    log,
  );
  await syncStorySummary(framework, storyDoc, log);

  return {
    outputs: {
      action: "adapt_source",
      series,
      episodeNo,
      storyId: storyKey(series, episodeNo),
      title: storyDoc.title,
      storyTrack: track.id,
      sceneRunId: res.runId,
      rewriteRounds: rewriteRoundsUsed,
      story: storyText,
      adaptation_markdown: adaptationMarkdown,
      episodes_json: episodesJson,
      narrativeAudit: audit,
      logicReview: lastLogicReview,
      lineCount: storyDoc.storyLines.length,
      frameCount: storyDoc.frames.length,
      message: `已完成长文改编并写入「${storyLabel(series, episodeNo)}」（自动改稿 ${rewriteRoundsUsed} 轮，叙事质检 ${audit.grade} ${audit.score}/100${lastLogicReview && !lastLogicReview.skipped ? `，逻辑审稿${lastLogicReview.passed ? "通过" : "未过"}` : ""}，${storyDoc.frames.length} 镜）。`,
    },
  };
}
