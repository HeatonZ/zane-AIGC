import {
  buildDirectorBriefFromBoard,
  classifyUpstreamFailure,
  extractBoardDirectorMeta,
  formatDirectorTreatmentBlock,
} from "../director.mjs";
import {
  assertContentGate,
  auditEpisodeContent,
  deriveAutoOverlaysFromEpisode,
  formatStandardPromptBlock,
  resolveFormatPreset,
} from "../format_standards.mjs";
import { runBoundScene, saveMediaAsset } from "../sdk.mjs";
import {
  createEmptyEpisode,
  createEmptySeries,
  episodeKey,
  episodeLabel,
  episodeStoreKey,
  loadDoc,
  normalizeRatioOption,
  resolveInheritedContext,
  safeId,
  seriesStoreKey,
  sortSegmentIds,
  syncSummary,
  updateDoc,
} from "../state.mjs";

function formatSegmentId(index) {
  return "s" + String(index).padStart(2, "0");
}
function buildBriefFromBoard(board) {
  return buildDirectorBriefFromBoard(board);
}

function parseStoryboardShotsInput(raw) {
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

function splitStoryIntoBeats(baseStory, maxSheets) {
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
  formatPreset,
  style,
  ratio,
  bible,
  customPrompt = "",
  promptMode = "append",
}) {
  const limit = Math.min(60, Math.max(1, Number(maxSheets || 6)));
  const defaultSec = Math.max(3, Math.min(15, Math.round(Number(formatPreset?.recommendedSegmentSeconds || 5))));
  const explicit = parseStoryboardShotsInput(storyboardShots);

  if (explicit.length) {
    return explicit.slice(0, limit).map((shot, idx) => {
      const sheetIndex = Number(shot.sheet_index) || idx + 1;
      const summary = String(shot.summary || shot.action || shot.brief || `第 ${sheetIndex} 镜`).trim();
      const action = String(shot.action || shot.summary || shot.brief || summary).trim();
      const shotType = String(shot.shot_type || shot.shotType || shot.camera || "中近景/特写").trim();
      const cameraMove = String(shot.camera_move || shot.cameraMove || "缓推/压迫低机位").trim();
      const dialogue = String(shot.dialogue || "").trim();
      const speaker = String(shot.speaker || "").trim();
      const speakers = Array.isArray(shot.speakers)
        ? shot.speakers.map((s) => String(s || "").trim()).filter(Boolean).slice(0, 2)
        : (speaker ? [speaker] : []);
      const durationSec = Math.max(3, Math.min(15, Math.round(Number(shot.duration_sec || shot.target_seconds || defaultSec))));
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
    return planBeats.slice(0, limit).map((beat, idx) => {
      const sheetIndex = idx + 1;
      const summary = String(beat.summary || beat.visual || beat.action || beat.beat || `第 ${sheetIndex} 镜`).trim();
      const action = String(beat.visual || beat.action || summary).trim();
      const shotType = String(beat.shot_type || beat.camera || "近景/特写").trim();
      const cameraMove = String(beat.camera_move || "电影感推进").trim();
      const dialogue = String(beat.dialogue || beat.line || "").trim();
      const speaker = String(beat.speaker || "").trim();
      const speakers = speaker ? [speaker] : [];
      const durationSec = Math.max(3, Math.min(15, Math.round(Number(beat.duration_sec || beat.seconds || defaultSec))));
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
    return existingSegIds.slice(0, limit).map((segId, idx) => {
      const rec = episodeDoc.segments[segId];
      const summary = String(rec.brief || "").trim();
      const dialogue = Array.isArray(rec.dialogue_lines) ? rec.dialogue_lines.join(" / ") : "";
      const speakers = Array.isArray(rec.speakers) ? rec.speakers.slice(0, 2) : [];
      const durationSec = Math.max(3, Math.min(15, Math.round(Number(rec.target_seconds || defaultSec))));
      return {
        sheet_index: idx + 1,
        segment: segId,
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
    const sheetIndex = idx + 1;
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

function formatStoryboardMarkdown(boards, episodeTitle, mode) {
  const header = `# ${episodeTitle} 分镜脚本（${mode === "single_frame" ? "单格全画幅关键帧模式" : "多格分镜表模式"}）`;
  const sections = boards.map((board, idx) => {
    const segId = board.segment || formatSegmentId(board.sheet_index || idx + 1);
    const panel = Array.isArray(board.panels) && board.panels[0] ? board.panels[0] : {};
    const lines = [
      `## ${segId}（${board.duration_sec || 5}s｜${board.layout || "单格全画幅关键帧"}）`,
      `- 剧情概述：${board.summary || ""}`,
      panel.shot_type ? `- 景别/运镜：${panel.shot_type}${panel.camera_move ? ` / ${panel.camera_move}` : ""}` : "",
      panel.dialogue ? `- 对白/内心戏：${panel.speaker ? `${panel.speaker}：` : ""}${panel.dialogue}` : "",
    ].filter(Boolean);
    return lines.join("\n");
  });
  return [header, ...sections].join("\n\n");
}

async function renderDirectSingleFrameBoards({
  framework,
  series,
  episodeNo,
  boards,
  referenceImages,
  ratio,
  seed,
  log,
}) {
  const images = [];
  const rawImages = [];
  const runIds = [];
  for (let idx = 0; idx < boards.length; idx++) {
    const board = boards[idx];
    const segId = board.segment || formatSegmentId(board.sheet_index || idx + 1);
    const imgInputs = {
      provider: "auto",
      prompt: board.image_prompt,
      ratio,
      mp: "1",
      skip_crop: "true",
      ...(referenceImages.length ? { images: referenceImages.slice(0, 16) } : {}),
      ...(seed !== undefined ? { seed } : {}),
    };
    const imgRes = await runBoundScene(framework, {
      scene: "image",
      inputValues: imgInputs,
      title: `${episodeLabel(series, episodeNo)} ${segId} 分镜关键帧`,
    });
    runIds.push(imgRes.runId);
    const rawImage = imgRes.images[0] || null;
    rawImages.push(rawImage);
    if (rawImage) {
      const saved = await saveMediaAsset(framework, {
        name: `${series}-ep${episodeNo}-${segId}-分镜图`,
        runId: imgRes.runId,
        outputKey: "result",
        mediaIndex: 0,
        mediaValue: rawImage,
        log,
      });
      images.push(saved);
    } else {
      images.push(null);
    }
  }
  return { images, rawImages, runIds };
}

export async function generateStoryboard({ framework, inputs, log }) {
  const series = safeId(inputs.series, "剧集名");
  const episodeNo = safeId(inputs.episode_no || "1", "集号");
  const { value: seriesDoc } = await loadDoc(framework, seriesStoreKey(series), () => createEmptySeries(series));
  const { value: epBefore } = await loadDoc(framework, episodeStoreKey(series, episodeNo), () => createEmptyEpisode(series, episodeNo));
  const inherited = resolveInheritedContext(inputs, epBefore, seriesDoc);
  const formatPreset = resolveFormatPreset(inherited.format_preset, inherited.format_overrides);
  const effectiveRatio = normalizeRatioOption(
    inherited.ratio,
    formatPreset.defaultRatio || "9:16 (Portrait Widescreen)",
  );
  const effectiveStyle = String(inherited.style || formatPreset.defaultStyle || "").trim();

  const requestedMode = String(inputs.storyboard_mode || "auto").trim().toLowerCase();
  const storyboardMode = (requestedMode === "single_frame" || requestedMode === "sheet")
    ? requestedMode
    : "sheet";

  const explicitShots = parseStoryboardShotsInput(inputs.storyboard_shots);
  const baseStory = String(
    inputs.story
      || inputs.script
      || inputs.idea
      || epBefore.script
      || epBefore.plan?.storyboard_story
      || epBefore.story?.downstream_story
      || epBefore.idea
      || (explicitShots.length ? explicitShots.map((s) => s.summary || s.action || "").filter(Boolean).join("\n") : "")
      || "",
  ).trim();
  if (!baseStory && !explicitShots.length) {
    throw new Error("请提供本集剧本/剧情内容或 storyboard_shots，或先运行故事创作 / 长文改编");
  }
  const isReplacePromptMode = inherited.prompt_mode === "replace";
  const useDefaultDirector = !isReplacePromptMode
    || Boolean(typeof inputs.director_style === "string" && inputs.director_style.trim())
    || Boolean(typeof inputs.director_treatment === "string" && inputs.director_treatment.trim());
  const directorBlock = useDefaultDirector
    ? formatDirectorTreatmentBlock({
        directorStyle: inherited.director_style || (isReplacePromptMode ? "" : formatPreset.defaultDirectorStyle),
        directorTreatment: inherited.director_treatment,
      })
    : "";
  const storyboardStandard = formatStandardPromptBlock(formatPreset.key, "storyboard", inherited.format_overrides, {
    customPrompt: inherited.custom_prompt,
    promptMode: inherited.prompt_mode,
    payoffStyles: inherited.payoff_styles,
  });
  const prefixBlocks = [];
  if (storyboardStandard && !baseStory.includes("【内容制作标准")) {
    prefixBlocks.push(storyboardStandard);
  }
  if (directorBlock && !baseStory.includes("【导演阐述与视听语言")) {
    prefixBlocks.push(`【导演阐述与视听语言（分镜景别、运镜、表演与剪辑点必须严格体现）】\n${directorBlock}`);
  }
  if (!isReplacePromptMode) {
    if (storyboardMode === "single_frame") {
      prefixBlocks.push(
        `【单格全画幅关键帧分镜约束】每张分镜图严格只画 1 格完整全画幅电影画面（panel_count 必须为 1，严禁多格拼图/分栏/漫画边框/文字气泡），画幅严格按 ${effectiveRatio} 构图；每张的 image_prompt 精炼控制在 120 字以内以防截断。`,
      );
    } else {
      prefixBlocks.push(
        `【每段 1–4 镜 + 1 张分镜图标准】默认每段视频 ${formatPreset.recommendedSegmentSeconds} 秒（上限 ${formatPreset.maxRecommendedSegmentSeconds} 秒），按剧情松紧灵活规划为 1–4 格（panel_count=1..4，最多 4 格，不硬凑）完整分镜图，1 张分镜图对应本段 1–4 个干净硬切镜头，画幅严格按 ${effectiveRatio} 构图。`,
      );
    }
  }
  const story = prefixBlocks.length ? `${prefixBlocks.join("\n\n")}\n\n${baseStory}` : baseStory;

  const referenceImages = [
    ...(Array.isArray(inputs.reference_images) ? inputs.reference_images : []),
    ...inherited.character_assets,
    ...inherited.scene_assets,
    ...inherited.prop_assets,
  ].slice(0, 16);
  const recommendedSheets = epBefore.plan?.plan_json?.recommended_max_sheets;
  const maxSheets = Math.min(60, Math.max(1, Number(inputs.max_sheets || explicitShots.length || recommendedSheets || 6)));
  const seed = (inputs.seed !== undefined && inputs.seed !== null && inputs.seed !== "")
    ? Number(inputs.seed)
    : undefined;

  let sceneRunId = null;
  let storyboardText = "";
  let boards = [];
  let rawImages = [];
  let savedImages = [];
  let fallbackUsed = false;
  let fallbackReason = null;

  const useDirectShotRender = explicitShots.length > 0 || inputs.direct_keyframe_mode === true;

  if (useDirectShotRender) {
    boards = buildBoardsFromContext({
      storyboardShots: explicitShots,
      episodeDoc: epBefore,
      baseStory,
      maxSheets,
      formatPreset,
      style: effectiveStyle,
      ratio: effectiveRatio,
      bible: inherited.bible,
      customPrompt: inherited.custom_prompt,
      promptMode: inherited.prompt_mode,
    });
    if (!boards.length) {
      throw new Error("未能解析出任何有效分镜镜头，请检查 storyboard_shots 或剧情内容");
    }
    storyboardText = formatStoryboardMarkdown(boards, episodeLabel(series, episodeNo), "single_frame");
    log?.("info", "开始按镜头表逐段直出单格全画幅分镜图", {
      episode: episodeLabel(series, episodeNo),
      count: boards.length,
      ratio: effectiveRatio,
    });
    const rendered = await renderDirectSingleFrameBoards({
      framework,
      series,
      episodeNo,
      boards,
      referenceImages,
      ratio: effectiveRatio,
      seed,
      log,
    });
    rawImages = rendered.rawImages;
    savedImages = rendered.images;
    sceneRunId = rendered.runIds[0] || null;
  } else {
    const sceneInputs = {
      story,
      ...(effectiveStyle ? { style: effectiveStyle } : {}),
      ...(referenceImages.length ? { reference_images: referenceImages } : {}),
      ratio: effectiveRatio,
      max_sheets: maxSheets,
      show_labels: inputs.show_labels || "纯画面（无文字气泡）",
      ...(seed !== undefined ? { seed } : {}),
    };

    try {
      const res = await runBoundScene(framework, {
        scene: "storyboard",
        inputValues: sceneInputs,
        title: `${episodeLabel(series, episodeNo)} 分镜设计`,
      });
      sceneRunId = res.runId;
      storyboardText = String(res.get("storyboard") || "").trim();
      boards = Array.isArray(res.get("boards")) ? res.get("boards") : [];
      rawImages = Array.isArray(res.images) ? res.images : [];
      savedImages = [];
      for (let idx = 0; idx < rawImages.length; idx++) {
        const segId = formatSegmentId(boards[idx]?.sheet_index || idx + 1);
        const saved = await saveMediaAsset(framework, {
          name: `${series}-ep${episodeNo}-${segId}-分镜图`,
          runId: res.runId,
          outputKey: "result",
          mediaIndex: idx,
          mediaValue: rawImages[idx],
          log,
        });
        savedImages.push(saved);
      }
    } catch (error) {
      const msg = String(error?.message ?? error);
      const diag = classifyUpstreamFailure(msg);
      const allowFallback = inputs.allow_fallback !== false;
      const fallbackBoards = allowFallback
        ? buildBoardsFromContext({
            storyboardShots: [],
            episodeDoc: epBefore,
            baseStory,
            maxSheets,
            formatPreset,
            style: effectiveStyle,
            ratio: effectiveRatio,
            bible: inherited.bible,
            customPrompt: inherited.custom_prompt,
            promptMode: inherited.prompt_mode,
          })
        : [];
      if (allowFallback && fallbackBoards.length) {
        log?.("warn", "story_storyboard 上游失败，自动降级为单格全画幅分镜图逐段直出", {
          episode: episodeLabel(series, episodeNo),
          category: diag.category,
          error: msg.slice(0, 240),
          fallbackCount: fallbackBoards.length,
        });
        try {
          const rendered = await renderDirectSingleFrameBoards({
            framework,
            series,
            episodeNo,
            boards: fallbackBoards,
            referenceImages,
            ratio: effectiveRatio,
            seed,
            log,
          });
          boards = fallbackBoards;
          storyboardText = formatStoryboardMarkdown(boards, episodeLabel(series, episodeNo), "single_frame");
          rawImages = rendered.rawImages;
          savedImages = rendered.images;
          sceneRunId = rendered.runIds[0] || null;
          fallbackUsed = true;
          fallbackReason = `${diag.category}: ${msg.slice(0, 200)}`;
        } catch (fallbackErr) {
          log?.("warn", "单格分镜直出降级同样失败，返回原始分镜诊断", {
            error: String(fallbackErr?.message ?? fallbackErr).slice(0, 200),
          });
          const hasPlanStory = Boolean(epBefore.plan?.storyboard_story);
          const planHint = hasPlanStory ? "（可复用本集已生成的 plan.storyboard_story 拆分每段 1–3 个有序 beats）" : "";
          throw new Error(
            `${msg}\n【失败分类：${diag.category}】${diag.advice}\n【降级路径】可直接调用 run_segment（MCP 工具名 produce_segment），传入 series、episode_no、segment 与有序 beats（或 brief）逐段出片${planHint}。`,
          );
        }
      } else {
        const hasPlanStory = Boolean(epBefore.plan?.storyboard_story);
        const planHint = hasPlanStory ? "（可复用本集已生成的 plan.storyboard_story 拆分每段 1–3 个有序 beats）" : "";
        throw new Error(
          `${msg}\n【失败分类：${diag.category}】${diag.advice}\n【降级路径】可直接调用 run_segment（MCP 工具名 produce_segment），传入 series、episode_no、segment 与有序 beats（或 brief）逐段出片${planHint}。`,
        );
      }
    }
  }

  const effectiveMode = (useDirectShotRender || fallbackUsed) ? "single_frame" : storyboardMode;

  const { value: epDoc } = await updateDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
    (ep) => {
      if (!ep.series_bible && inherited.bible) {
        ep.series_bible = inherited.bible;
        ep.bible = inherited.bible;
      }
      ep.ratio = effectiveRatio;
      ep.mp = inherited.mp;
      ep.storyboard = {
        sceneRunId,
        mode: effectiveMode,
        fallbackUsed,
        ...(fallbackReason ? { fallbackReason } : {}),
        storyboard: storyboardText,
        boards,
        images: savedImages,
        at: new Date().toISOString(),
      };
      ep.segments = ep.segments || {};
      boards.forEach((board, idx) => {
        const segId = board.segment || formatSegmentId(board.sheet_index || idx + 1);
        const existing = ep.segments[segId];
        const dialogueLines = Array.isArray(board.panels)
          ? board.panels.map((p) => String(p?.dialogue || "").trim()).filter(Boolean)
          : [];
        const boardImage = savedImages[idx] || existing?.storyboard_image || null;
        const isSingleFrame = effectiveMode === "single_frame" || Number(board.panel_count) === 1;
        ep.segments[segId] = {
          ...(existing || { segment: segId, status: "draft", takes: [] }),
          segment: segId,
          brief: existing?.brief || buildBriefFromBoard(board),
          director: extractBoardDirectorMeta(board) || existing?.director || null,
          target_seconds: existing?.target_seconds || board.duration_sec || formatPreset.recommendedSegmentSeconds,
          panel_count: board.panel_count || (Array.isArray(board.panels) && board.panels.length ? board.panels.length : (isSingleFrame ? 1 : null)),
          storyboard_mode: effectiveMode,
          speakers: Array.isArray(board.speakers) ? board.speakers : [],
          ...(dialogueLines.length ? { dialogue_lines: dialogueLines } : {}),
          storyboard_image: boardImage,
          ...(isSingleFrame && boardImage ? { keyframe_image: boardImage } : {}),
        };
      });
    },
    log,
  );
  await syncSummary(framework, epDoc, log);
  const segmentsPlanned = boards.map((b, i) => b.segment || formatSegmentId(b.sheet_index || i + 1));
  const contentAudit = auditEpisodeContent({
    formatPreset: formatPreset.key,
    formatOverrides: inherited.format_overrides,
    storyText: storyboardText || baseStory,
    planJson: epDoc.plan?.plan_json || null,
    boards,
    segments: epDoc.segments,
  });
  assertContentGate(contentAudit, inputs.strict_content_gate === true);
  const suggestedOverlays = deriveAutoOverlaysFromEpisode(epDoc, segmentsPlanned, [], {
    formatPreset: formatPreset.key,
    formatOverrides: inherited.format_overrides,
  });

  return {
    outputs: {
      action: "generate_storyboard",
      episode: episodeLabel(series, episodeNo),
      episodeKey: episodeKey(series, episodeNo),
      sceneRunId,
      ratio: effectiveRatio,
      storyboardMode: effectiveMode,
      fallbackUsed,
      ...(fallbackReason ? { fallbackReason } : {}),
      formatPreset: formatPreset.key,
      storyboard: storyboardText,
      boards,
      images: rawImages,
      savedImages,
      segmentsPlanned,
      contentAudit,
      ...(suggestedOverlays.length ? { suggestedOverlays } : {}),
    },
  };
}
