import {
  buildDirectorBriefFromBoard,
  buildVisualBriefFromBoard,
  classifyUpstreamFailure,
  extractBoardDirectorMeta,
  formatDirectorTreatmentBlock,
} from "../director.mjs";
import {
  MAX_SPEAKERS_PER_SEGMENT,
  MAX_STORYBOARD_SHEETS,
  assertContentGate,
  auditEpisodeContent,
  deriveAutoOverlaysFromEpisode,
  deriveTargetBeatsForDuration,
  formatStandardPromptBlock,
  resolveFormatPreset,
  sanitizeStyleForNonBurstShot,
} from "../format_standards.mjs";
import { runBoundScene, saveMediaAsset } from "../sdk.mjs";
import { resolveSelectedAssets } from "../preflight.mjs";
import {
  assetRefIdentity,
  auditEpisodeAssetCoverage,
  createEmptyEpisode,
  filterPropsForContext,
  resolveSegmentAssetBindings,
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
// Conservative page count for detailed output, not a model limit.
import { SAFE_SHEET_BATCH_SIZE, formatSegmentId, resolveSheetOffset, isTelaImageRefRejectedError, sliceStoryForChunk, mergeStoryboardEntries, buildBriefFromBoard, formatDialogueEntryLine, extractPreservedDialogue, parseStoryboardShotsInput, splitStoryIntoBeats, buildSingleFrameImagePrompt, buildBoardsFromContext, parseBriefPanelLinesForStoryboard, buildSequentialPanelKeyframePrompt, dedupeImageRefs } from "./storyboard_helpers.mjs";
export { buildSingleFrameImagePrompt, buildBoardsFromContext, buildSequentialPanelKeyframePrompt } from "./storyboard_helpers.mjs";

async function renderSequentialPanelKeyframes({
  framework,
  series,
  episodeNo,
  segId,
  panels,
  segSummary,
  resolveBatchReferences,
  style,
  ratio,
  bible,
  lockedCharacterNames,
  lockedSceneNames,
  customPrompt,
  promptMode,
  seed,
  log,
}) {
  const keyframes = [];
  const rawImages = [];
  const runIds = [];
  let prevSavedRef = null;
  let prevPanel = null;
  for (let pIdx = 0; pIdx < panels.length; pIdx++) {
    const panel = panels[pIdx];
    const panelContextText = [
      segSummary,
      panel?.shot_type || "",
      panel?.camera || panel?.camera_move || "",
      panel?.visual || panel?.action || "",
      panel?.opening_frame_prompt || panel?.image_prompt || "",
      panel?.dialogue || "",
      panel?.speaker || "",
    ].filter(Boolean).join("\n");
    const prompt = buildSequentialPanelKeyframePrompt({
      panel,
      panelIndex: pIdx + 1,
      totalPanels: panels.length,
      prevPanel,
      segSummary,
      style,
      ratio,
      bible,
      lockedCharacterNames,
      lockedSceneNames,
      customPrompt,
      promptMode,
    });
    const baseRefs = resolveBatchReferences(panelContextText);
    const panelImages = dedupeImageRefs(prevSavedRef ? [prevSavedRef, ...baseRefs] : baseRefs).slice(0, 16);
    const baseInputs = {
      provider: "auto",
      prompt,
      ratio,
      mp: "1",
      skip_crop: "true",
      ...(seed !== undefined ? { seed } : {}),
    };
    let imgRes = null;
    try {
      imgRes = await runBoundScene(framework, {
        scene: "image",
        inputValues: {
          ...baseInputs,
          ...(panelImages.length ? { images: panelImages } : {}),
        },
        title: `${episodeLabel(series, episodeNo)} ${segId} 镜${pIdx + 1} 首帧`,
      });
    } catch (err) {
      if (panelImages.length > 0 && isTelaImageRefRejectedError(err)) {
        log?.("warn", "串行首帧图带参考图回退 Tela 被拒，改用无参考图重试该镜", {
          episode: episodeLabel(series, episodeNo),
          segment: segId,
          panelIndex: pIdx + 1,
          error: String(err?.message ?? err).slice(0, 200),
        });
        imgRes = await runBoundScene(framework, {
          scene: "image",
          inputValues: baseInputs,
          title: `${episodeLabel(series, episodeNo)} ${segId} 镜${pIdx + 1} 首帧（无参考图回退）`,
        });
      } else {
        throw err;
      }
    }
    const rawImg = imgRes.images?.[0] || null;
    if (!rawImg) {
      throw new Error(`第 ${pIdx + 1} 镜串行起帧未返回有效图片（${segId}）`);
    }
    runIds.push(imgRes.runId);
    rawImages.push(rawImg);
    const saved = await saveMediaAsset(framework, {
      name: `${series}-ep${episodeNo}-${segId}-镜${pIdx + 1}-首帧`,
      runId: imgRes.runId,
      outputKey: "result",
      mediaIndex: 0,
      mediaValue: rawImg,
      log,
    });
    const entry = {
      panelIndex: pIdx + 1,
      ref: saved,
      assetId: saved?.assetId || null,
      assetVersion: saved?.assetVersion || 1,
      previewUrl: saved?.previewUrl || null,
      source: "sequential_keyframes",
    };
    keyframes.push(entry);
    prevSavedRef = saved;
    prevPanel = panel;
  }
  return { keyframes, rawImages, runIds };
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
  allowPartial = false,
  log,
}) {
  const images = [];
  const rawImages = [];
  const runIds = [];
  const failedShots = [];
  const refFallbackSegments = [];
  for (let idx = 0; idx < boards.length; idx++) {
    const board = boards[idx];
    const segId = board.segment || formatSegmentId(board.sheet_index || idx + 1);
    const baseInputs = {
      provider: "auto",
      prompt: board.image_prompt,
      ratio,
      mp: "1",
      skip_crop: "true",
      ...(seed !== undefined ? { seed } : {}),
    };
    const imgInputs = {
      ...baseInputs,
      ...(referenceImages.length ? { images: referenceImages.slice(0, 16) } : {}),
    };
    let imgRes = null;
    try {
      imgRes = await runBoundScene(framework, {
        scene: "image",
        inputValues: imgInputs,
        title: `${episodeLabel(series, episodeNo)} ${segId} 分镜关键帧`,
      });
    } catch (shotErr) {
      if (referenceImages.length > 0 && isTelaImageRefRejectedError(shotErr)) {
        log?.("warn", "单格分镜图带参考图回退 Tela 被拒，单镜改用无参考图重试（不中断整批分镜）", {
          episode: episodeLabel(series, episodeNo),
          segment: segId,
          error: String(shotErr?.message ?? shotErr).slice(0, 200),
        });
        try {
          imgRes = await runBoundScene(framework, {
            scene: "image",
            inputValues: baseInputs,
            title: `${episodeLabel(series, episodeNo)} ${segId} 分镜关键帧（无参考图回退）`,
          });
          refFallbackSegments.push(segId);
        } catch (retryErr) {
          const errMsg = String(retryErr?.message ?? retryErr).slice(0, 300);
          log?.("warn", "单格分镜图无参考图重试仍失败，已跳过该镜继续后续分镜", {
            episode: episodeLabel(series, episodeNo),
            segment: segId,
            error: errMsg,
          });
          failedShots.push({ segment: segId, error: errMsg });
        }
      } else {
        const errMsg = String(shotErr?.message ?? shotErr).slice(0, 300);
        log?.("warn", "单格分镜图单镜渲染失败，已跳过该镜继续后续分镜", {
          episode: episodeLabel(series, episodeNo),
          segment: segId,
          error: errMsg,
        });
        failedShots.push({ segment: segId, error: errMsg });
      }
    }
    if (!imgRes) {
      rawImages.push(null);
      images.push(null);
      continue;
    }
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
  const succeededCount = images.filter(Boolean).length;
  if (boards.length > 0 && succeededCount === 0 && failedShots.length > 0 && !allowPartial) {
    throw new Error(failedShots[0].error || "单格分镜图渲染全部失败");
  }
  return { images, rawImages, runIds, failedShots, refFallbackSegments };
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
  const storyboardMode = (requestedMode === "single_frame" || requestedMode === "sheet" || requestedMode === "panel_keyframes")
    ? requestedMode
    : "sheet";

  const explicitShots = parseStoryboardShotsInput(inputs.storyboard_shots);
  const explicitBrief = typeof inputs.brief === "string" ? inputs.brief.trim() : "";
  const baseStory = String(
    inputs.story
      || inputs.script
      || inputs.idea
      || explicitBrief
      || epBefore.script
      || epBefore.plan?.storyboard_story
      || epBefore.story?.downstream_story
      || epBefore.idea
      || (explicitShots.length ? explicitShots.map((s) => s.summary || s.action || s.visual || "").filter(Boolean).join("\n") : "")
      || "",
  ).trim();
  if (!baseStory && !explicitShots.length && storyboardMode !== "panel_keyframes") {
    throw new Error("请提供本集剧本/剧情内容或 storyboard_shots，或先调用 create_episode / update_episode 写入本集剧本");
  }
  const isReplacePromptMode = inherited.prompt_mode === "replace";
  const useDefaultDirector = (!isReplacePromptMode && formatPreset.neutral !== true)
    || Boolean(typeof inputs.director_style === "string" && inputs.director_style.trim())
    || Boolean(typeof inputs.director_treatment === "string" && inputs.director_treatment.trim())
    || Boolean(formatPreset.neutral === true && (inherited.director_style || inherited.director_treatment));
  const directorBlock = useDefaultDirector
    ? formatDirectorTreatmentBlock({
        directorStyle: inherited.director_style || (isReplacePromptMode || formatPreset.neutral === true ? "" : formatPreset.defaultDirectorStyle),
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
    if (Number(formatPreset.minDialogueRatio || 0) >= 0.6) {
      prefixBlocks.push(
        `【分镜对白保留与对白驱动硬约束】必须完整承接上游剧本/策划中的全部对白与第一人称内心 OS，严禁在拆镜时删空台词或改拍静音动作戏；至少 ${Math.round(formatPreset.minDialogueRatio * 100)}% 的分镜页须含实质对白（每页优先 2–4 句紧凑交锋台词/OS、1–3 名说话人，以正反打和微表情反差承接台词节奏）。`,
      );
    }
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

  const castSelection = resolveSelectedAssets(inherited.character_assets, inputs.cast, {
    fieldLabel: "角色资产（cast）", inputKey: "cast", seriesName: series,
  });
  const locationSelection = resolveSelectedAssets(inherited.scene_assets, inputs.location ?? inputs.scene_ids, {
    fieldLabel: "场景资产（location）", inputKey: "location", seriesName: series,
  });
  const hasExplicitCast = inputs.cast !== undefined;
  const hasExplicitLocation = inputs.location !== undefined || inputs.scene_ids !== undefined;
  const hasExplicitProps = inputs.props !== undefined || inputs.prop_ids !== undefined;
  const propSelection = resolveSelectedAssets(inherited.prop_assets, inputs.props ?? inputs.prop_ids, {
    fieldLabel: "道具资产（props）", inputKey: "props", seriesName: series,
  });
  const basePropAssets = propSelection.filtered;
  const excludedProps = [];
  const resolveBatchReferences = (batchText) => {
    const bound = resolveSegmentAssetBindings({
      characterAssets: castSelection.filtered,
      sceneAssets: locationSelection.filtered,
      propAssets: basePropAssets,
      contextText: batchText,
      seriesName: series,
      explicitCast: hasExplicitCast,
      explicitLocation: hasExplicitLocation,
      explicitProps: hasExplicitProps,
    });
    for (const ex of bound.excludedProps) {
      if (!excludedProps.some((e) => e.name === ex.name && e.reason === ex.reason)) {
        excludedProps.push(ex);
      }
    }
    return [
      ...(Array.isArray(inputs.reference_images) ? inputs.reference_images : []),
      ...bound.characterAssets,
      ...bound.sceneAssets,
      ...bound.propAssets,
    ].slice(0, 16);
  };
  const referenceImages = resolveBatchReferences(story);
  const lockedCharacterNames = castSelection.filtered
    .map((r) => (typeof r === "object" ? String(r.assetName || r.name || "").trim() : ""))
    .filter(Boolean);
  const lockedSceneNames = locationSelection.filtered
    .map((r) => (typeof r === "object" ? String(r.assetName || r.name || "").trim() : ""))
    .filter(Boolean);
  const visualConsistencyLock = (lockedCharacterNames.length || lockedSceneNames.length)
    ? `【跨页视觉与服装硬锁定】全程严格保持已定妆角色的服装配色、发型与年龄感（${lockedCharacterNames.join("、") || "参考图角色"}），服装领口、袖口、花纹与配饰必须 100% 忠实于角色定妆参考图，严禁擅自增减毛领、绒边或更改主配色；主场景与昼夜光影基调统一（${lockedSceneNames.join("、") || "参考图场景"}），严禁在后半段漂移换衣或跳色温。\n【第1格文字与画面朝向一致硬锁】每页分镜第 1 格的文字描述（机位正面/反打/侧拍、角色朝向与左右站位、背景围观者姿态）必须与实际绘制出的分镜图第 1 格完全一致，严禁文字写反打机位/背影、画面却画成正面仰拍。`
    : "【第1格文字与画面朝向一致硬锁】每页分镜第 1 格的文字描述（机位正面/反打/侧拍、角色朝向与左右站位、背景围观者姿态）必须与实际绘制出的分镜图第 1 格完全一致，严禁文字写反打机位/背影、画面却画成正面仰拍。";
  const requestedSegment = typeof inputs?.segment === "string" ? inputs.segment.trim() : "";
  const hasSingleSegmentTarget = Boolean(
    requestedSegment
    && (inputs.max_sheets === undefined || inputs.max_sheets === null || inputs.max_sheets === "" || Number(inputs.max_sheets) === 1),
  );
  const hasExplicitStoryInput = Boolean(
    (typeof inputs.story === "string" && inputs.story.trim())
    || (typeof inputs.script === "string" && inputs.script.trim())
    || (typeof inputs.idea === "string" && inputs.idea.trim())
    || explicitBrief,
  );
  const planBeatsForBatch = Array.isArray(epBefore.plan?.plan_json?.beats) ? epBefore.plan.plan_json.beats : [];
  const planAssetsHeader = Array.isArray(epBefore.plan?.plan_json?.assets) && epBefore.plan.plan_json.assets.length
    ? "【固定角色与场景外观设定（全片严格保持一致）】\n"
      + epBefore.plan.plan_json.assets.map((a) => `- ${a.name || ""}（${a.asset_type === "scene" ? "场景" : a.asset_type === "prop" ? "道具" : "角色"}）：${a.visual_anchors || ""}`).join("\n")
    : "";
  const recommendedSheets = epBefore.plan?.plan_json?.recommended_max_sheets || planBeatsForBatch.length;
  const derivedEpisodeSheets = (inherited.episode_seconds || formatPreset.appliedOverrides?.recommendedEpisodeSeconds)
    ? deriveTargetBeatsForDuration(
        inherited.episode_seconds || formatPreset.appliedOverrides.recommendedEpisodeSeconds,
        formatPreset,
      )
    : 0;
  const maxSheets = hasSingleSegmentTarget
    ? 1
    : Math.min(
        MAX_STORYBOARD_SHEETS,
        Math.max(1, Number(inputs.max_sheets || explicitShots.length || recommendedSheets || inherited.target_beats || derivedEpisodeSheets || 6)),
      );
  const sheetOffset = resolveSheetOffset(inputs);
  const mergeMode = sheetOffset > 0 || hasSingleSegmentTarget || inputs.merge_storyboard === true;
  const seed = (inputs.seed !== undefined && inputs.seed !== null && inputs.seed !== "")
    ? Number(inputs.seed)
    : undefined;

  let sceneRunId = null;
  let storyboardText = "";
  let boards = [];
  let rawImages = [];
  let savedImages = [];
  const fallbackUsed = false;
  const fallbackReason = null;
  let chunkedRetry = false;
  let failedShots = [];
  let refFallbackSegments = [];

  const useDirectShotRender = storyboardMode !== "panel_keyframes" && (explicitShots.length > 0 || inputs.direct_keyframe_mode === true);
  const mayBatch = maxSheets > SAFE_SHEET_BATCH_SIZE && inputs.allow_chunk_retry !== false;
  const prebatch = mayBatch
    && (requestedMode === "auto" || (requestedMode === "sheet" && maxSheets > 20))
    && !useDirectShotRender
    && storyboardMode !== "panel_keyframes";

  const normalizeChunkIndices = (rawBoards, baseOffset) => {
    // Images are ordered with their boards. Only coherent local or global labels may
    // describe that order; silently guessing an order can overwrite another segment.
    if (rawBoards.some(board => !board || typeof board !== "object" || Array.isArray(board))) {
      throw new Error("分镜批次包含无效页；未保存本批，未重发。");
    }
    for (const [field, format] of [["sheet_index", String], ["segment", formatSegmentId]]) {
      const matches = (offset) => rawBoards.every((board, idx) => {
        const value = board[field];
        return value == null || value === "" || String(value) === format(offset + idx + 1);
      });
      if (!matches(0) && !matches(baseOffset)) {
        throw new Error(`分镜批次 ${field} 编号与页序冲突；未保存本批，未重发。`);
      }
    }
    return rawBoards.map((board, idx) => {
      const sheet_index = baseOffset + idx + 1;
      return { ...board, sheet_index, segment: formatSegmentId(sheet_index) };
    });
  };

  const normalizeBoardIndices = (rawBoards, baseOffset) => rawBoards.map((board, idx) => {
    const nextSheetIndex = baseOffset > 0
      ? (baseOffset + idx + 1)
      : (Number(board?.sheet_index) || (idx + 1));
    const anchoredSegment = (hasSingleSegmentTarget && rawBoards.length === 1)
      ? requestedSegment
      : (board?.segment ? board.segment : (baseOffset > 0 ? formatSegmentId(nextSheetIndex) : undefined));
    return {
      ...board,
      sheet_index: nextSheetIndex,
      ...(anchoredSegment ? { segment: anchoredSegment } : {}),
    };
  });

  if (storyboardMode === "panel_keyframes") {
    const requestedSegId = typeof inputs?.segment === "string" && inputs.segment.trim() ? inputs.segment.trim() : "";
    const existingSegIds = sortSegmentIds(epBefore.segments || {});
    let targetSegIds = [];
    if (requestedSegId) {
      targetSegIds = [requestedSegId];
    } else if (explicitShots.some((item) => item.segment && Array.isArray(item.panels))) {
      targetSegIds = explicitShots
        .filter((item) => item.segment && Array.isArray(item.panels))
        .map((item) => String(item.segment).trim())
        .slice(0, maxSheets);
    } else if (existingSegIds.length) {
      targetSegIds = existingSegIds.slice(sheetOffset, sheetOffset + maxSheets);
    }
    if (!targetSegIds.length) {
      throw new Error("panel_keyframes 模式需要指定 segment 或先存在已拆段的分集段落");
    }

    const panelKeyframesBySegment = {};
    const panelResultsBySeg = {};
    const allRunIds = [];
    for (const segId of targetSegIds) {
      const existingSeg = epBefore.segments?.[segId] || null;
      let resolvedPanels = [];
      let segSummary = String(existingSeg?.brief || "").trim();
      const matchedSegShot = explicitShots.find((item) => String(item.segment || "").trim() === segId && Array.isArray(item.panels));
      if (matchedSegShot) {
        resolvedPanels = matchedSegShot.panels.slice(0, 4);
        if (matchedSegShot.summary) segSummary = String(matchedSegShot.summary).trim();
      } else if (requestedSegId && explicitShots.length && !explicitShots.some((item) => Array.isArray(item.panels))) {
        resolvedPanels = explicitShots.slice(0, 4);
      } else if (explicitBrief) {
        resolvedPanels = parseBriefPanelLinesForStoryboard(explicitBrief);
        segSummary = explicitBrief;
      } else if (Array.isArray(existingSeg?.panels) && existingSeg.panels.length) {
        resolvedPanels = existingSeg.panels.slice(0, 4);
      } else if (existingSeg?.brief) {
        resolvedPanels = parseBriefPanelLinesForStoryboard(existingSeg.brief);
      }
      if (!resolvedPanels.length) {
        throw new Error(`分段 ${segId} 未解析出 1–4 镜节拍，请在 storyboard_shots / brief 传入逐镜描述`);
      }
      const normalizedPanels = resolvedPanels.map((p, pIdx) => ({
        panel_index: Number(p?.panel_index) || (pIdx + 1),
        ...(p?.panel_no ? { panel_no: String(p.panel_no).trim() } : {}),
        shot_type: String(p?.shot_type || "").trim(),
        camera: String(p?.camera || p?.camera_move || "").trim(),
        visual: String(p?.visual || p?.action || p?.summary || "").trim(),
        dialogue: String(p?.dialogue || "").trim(),
        speaker: String(p?.speaker || "").trim(),
        ...(p?.opening_frame_prompt ? { opening_frame_prompt: String(p.opening_frame_prompt).trim() } : {}),
        ...(p?.image_prompt ? { image_prompt: String(p.image_prompt).trim() } : {}),
        ...(Number.isFinite(Number(p?.duration_sec)) && Number(p.duration_sec) > 0
          ? { duration_sec: Number(p.duration_sec) }
          : {}),
      }));
      const rendered = await renderSequentialPanelKeyframes({
        framework,
        series,
        episodeNo,
        segId,
        panels: normalizedPanels,
        segSummary,
        resolveBatchReferences,
        style: effectiveStyle,
        ratio: effectiveRatio,
        bible: inherited.bible,
        lockedCharacterNames,
        lockedSceneNames,
        customPrompt: inherited.custom_prompt,
        promptMode: inherited.prompt_mode,
        seed,
        log,
      });
      panelKeyframesBySegment[segId] = rendered.keyframes;
      panelResultsBySeg[segId] = { panels: normalizedPanels, keyframes: rendered.keyframes, segSummary };
      allRunIds.push(...rendered.runIds);
      rawImages.push(...rendered.rawImages);
      savedImages.push(...rendered.keyframes.map((k) => k.ref));
    }
    sceneRunId = allRunIds[0] || null;

    const { value: seqDoc } = await updateDoc(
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
        ep.segments = (ep.segments && typeof ep.segments === "object") ? ep.segments : {};
        for (const segId of targetSegIds) {
          const existing = ep.segments[segId] || { segment: segId, status: "draft", takes: [] };
          const info = panelResultsBySeg[segId];
          const dialogueLines = info.panels
            .map((p) => {
              if (!p.dialogue) return "";
              if (p.speaker && !/^[^：:]{1,20}[：:]/.test(p.dialogue)) return `${p.speaker}：${p.dialogue}`;
              return p.dialogue;
            })
            .filter(Boolean);
          const speakers = Array.from(new Set(info.panels.map((p) => p.speaker).filter(Boolean)));
          const generatedBrief = info.panels
            .map((p, idx) => {
              const parts = [
                `${p.panel_index || (idx + 1)}`,
                p.shot_type || "",
                p.camera ? `机位/运镜：${p.camera}` : "",
                p.visual || "",
                p.dialogue ? `台词：${p.speaker ? `${p.speaker}：` : ""}${p.dialogue}` : "",
              ].filter(Boolean);
              return parts.join("｜");
            })
            .join("\n");
          const visualBrief = buildVisualBriefFromBoard({
            summary: info.segSummary,
            panels: info.panels,
          });
          const overwriteBriefRequested = inputs.overwrite_brief === true || Boolean(explicitBrief);
          const explicitShotsHaveDialogue = explicitShots.some(
            (s) => Boolean(String(s?.dialogue || "").trim())
              || (Array.isArray(s?.panels) && s.panels.some((p) => Boolean(String(p?.dialogue || "").trim()))),
          );
          const preserved = extractPreservedDialogue(existing);
          const shouldPreserveBrief = !overwriteBriefRequested && typeof existing.brief === "string" && existing.brief.trim().length > 0;
          const shouldPreserveDialogue = !overwriteBriefRequested
            && !explicitShotsHaveDialogue
            && (preserved.hasPreservedDialogue || preserved.wasAlreadyStoryboarded);
          const finalPanels = shouldPreserveDialogue
            ? info.panels.map((p) => ({ ...p, dialogue: "", speaker: "" }))
            : info.panels;
          const finalDialogueLines = shouldPreserveDialogue ? preserved.preservedDialogueLines : dialogueLines;
          const finalSpeakers = shouldPreserveDialogue
            ? (preserved.existingSpeakers.length ? preserved.existingSpeakers : (preserved.hasPreservedDialogue ? [] : speakers))
            : speakers;
          const nextSeg = {
            ...existing,
            segment: segId,
            storyboard_mode: "panel_keyframes",
            visual_brief: visualBrief,
            panels: finalPanels,
            panel_count: finalPanels.length,
            panel_keyframes: info.keyframes,
            panel_keyframes_source: "sequential_keyframes",
            // Preserve existing storyboard_image untouched for legacy Ref2VA route
            storyboard_image: existing.storyboard_image || info.keyframes[0]?.ref || null,
            ...(!shouldPreserveBrief && (overwriteBriefRequested || !existing.brief)
              ? { brief: explicitBrief || generatedBrief }
              : {}),
            speakers: finalSpeakers,
            dialogue_lines: finalDialogueLines,
          };
          if (shouldPreserveDialogue && preserved.existingDialogueEntries.length) {
            nextSeg.dialogue_entries = preserved.existingDialogueEntries;
          } else if (!shouldPreserveDialogue) {
            delete nextSeg.dialogue_entries;
          }
          ep.segments[segId] = nextSeg;
        }
      },
      log,
    );
    await syncSummary(framework, seqDoc, log);
    return {
      outputs: {
        action: "generate_storyboard",
        episode: episodeLabel(series, episodeNo),
        episodeKey: episodeKey(series, episodeNo),
        sceneRunId,
        ratio: effectiveRatio,
        storyboardMode: "panel_keyframes",
        segmentsPlanned: targetSegIds,
        panelKeyframesBySegment,
        images: rawImages,
        savedImages,
        ...(excludedProps.length ? { excludedProps } : {}),
      },
    };
  }

  if (useDirectShotRender) {
    boards = buildBoardsFromContext({
      storyboardShots: explicitShots,
      episodeDoc: epBefore,
      baseStory,
      maxSheets,
      sheetOffset,
      formatPreset,
      style: effectiveStyle,
      ratio: effectiveRatio,
      bible: inherited.bible,
      customPrompt: inherited.custom_prompt,
      promptMode: inherited.prompt_mode,
    });
    if (hasSingleSegmentTarget && boards.length === 1) {
      boards = [{ ...boards[0], segment: requestedSegment }];
    }
    if (!boards.length) {
      throw new Error("未能解析出任何有效分镜镜头，请检查 storyboard_shots 或剧情内容");
    }
    storyboardText = formatStoryboardMarkdown(boards, episodeLabel(series, episodeNo), "single_frame");
    log?.("info", "开始按镜头表逐段直出单格全画幅分镜图", {
      episode: episodeLabel(series, episodeNo),
      count: boards.length,
      sheetOffset,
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
      allowPartial: inputs.allow_partial === true,
      log,
    });
    rawImages = rendered.rawImages;
    savedImages = rendered.images;
    sceneRunId = rendered.runIds[0] || null;
    failedShots = rendered.failedShots;
    refFallbackSegments = rendered.refFallbackSegments;
  } else {
    const buildSheetSceneInputs = (storyText, sheetCount) => {
      const batchRefs = resolveBatchReferences(storyText);
      const lockedStory = visualConsistencyLock && !storyText.includes("【跨页视觉与服装硬锁定】")
        ? `${visualConsistencyLock}

${storyText}`
        : storyText;
      return {
        story: lockedStory,
        ...(effectiveStyle ? { style: effectiveStyle } : {}),
        ...(batchRefs.length ? { reference_images: batchRefs } : {}),
        ratio: effectiveRatio,
        max_sheets: sheetCount,
        show_labels: inputs.show_labels || "纯画面（无文字气泡）",
        ...(seed !== undefined ? { seed } : {}),
      };
    };

    const runAndSaveSheetBatch = async (storyText, sheetCount, batchOffset, batchTitle, alignBoards = false) => {
      const res = await runBoundScene(framework, {
        scene: "storyboard",
        inputValues: buildSheetSceneInputs(storyText, sheetCount),
        title: batchTitle,
      });
      const boardOutput = res.get("boards") ?? res.get("storyboard");
      const batchText = typeof res.get("storyboard") === "string" ? res.get("storyboard").trim() : "";
      const batchBoardsRaw = Array.isArray(boardOutput) ? boardOutput : [];
      const batchBoards = alignBoards
        ? normalizeChunkIndices(batchBoardsRaw, batchOffset)
        : normalizeBoardIndices(batchBoardsRaw, batchOffset);
      if (alignBoards && (!batchBoards.length || batchBoards.length > sheetCount)) {
        throw new Error(`分镜批次返回 ${batchBoards.length} 页，超出有效范围 1..${sheetCount}；未重发。`);
      }
      const returnedImages = Array.isArray(res.images) ? res.images : [];
      const batchRawImages = alignBoards ? returnedImages.slice(0, batchBoards.length) : returnedImages;
      const batchSavedImages = [];
      for (let idx = 0; idx < batchRawImages.length; idx++) {
        const segId = batchBoards[idx]?.segment || formatSegmentId(batchBoards[idx]?.sheet_index || (batchOffset + idx + 1));
        const saved = await saveMediaAsset(framework, {
          name: `${series}-ep${episodeNo}-${segId}-分镜图`,
          runId: res.runId,
          outputKey: "result",
          mediaIndex: idx,
          mediaValue: batchRawImages[idx],
          log,
        });
        batchSavedImages.push(saved);
      }
      return {
        runId: res.runId,
        storyboardText: batchText,
        boards: batchBoards,
        rawImages: batchRawImages,
        savedImages: batchSavedImages,
      };
    };

    // Keep references, ratio and seed across batches. Never replay a paid batch.
    const runSheetBatches = async () => {
      const texts = [];
      const count = Math.ceil(maxSheets / SAFE_SHEET_BATCH_SIZE);
      for (let c = 0; c < count; c++) {
        const limit = Math.min(SAFE_SHEET_BATCH_SIZE, maxSheets - c * SAFE_SHEET_BATCH_SIZE);
        const offset = sheetOffset + boards.length;
        const hint = `【分批第 ${c + 1}/${count} 批：生成至多 ${limit} 张，对应 ${formatSegmentId(offset + 1)}–${formatSegmentId(offset + limit)}；紧扣本批剧情】`;
        const last = boards.at(-1);
        const cut = [last?.cut_out, last?.summary].find((v) => typeof v === "string" && v.trim());
        const handoff = cut ? `【衔接上批结尾，不重演】${cut.slice(0, 180)}` : "";
        const sliceFromPlan = !hasExplicitStoryInput && planBeatsForBatch.length >= offset + 1
          ? [
              planAssetsHeader,
              ...planBeatsForBatch.slice(offset, offset + limit).map((b, idx) => {
                const beatNo = Number(b?.beat_index) || (offset + idx + 1);
                const sp = Array.isArray(b?.speakers) && b.speakers.length ? b.speakers.join("、") : "无";
                return `第 ${beatNo} 段【${b?.stage || ""}｜${b?.duration_sec || formatPreset.recommendedSegmentSeconds}秒｜说话人：${sp}】\n画面与动作：${b?.visual_action || b?.visual || b?.action || ""}\n台词/旁白：${b?.dialogue_or_vo || b?.dialogue || "无对白"}\n情绪与声音：${b?.emotion_and_sound || ""}`;
              }),
            ].filter(Boolean).join("\n\n")
          : "";
        const slice = sliceFromPlan || sliceStoryForChunk(baseStory, c, count);
        const batchStory = [...prefixBlocks, hint, handoff, slice].filter(Boolean).join("\n\n");
        const batch = await runAndSaveSheetBatch(batchStory, limit, offset,
          `${episodeLabel(series, episodeNo)} 分镜设计（第 ${c + 1}/${count} 批）`, true);
        sceneRunId ||= batch.runId;
        if (batch.storyboardText) texts.push(batch.storyboardText);
        boards.push(...batch.boards);
        // Keep an omitted image slot from shifting the next batch onto the wrong board.
        rawImages.push(...batch.boards.map((_, idx) => batch.rawImages[idx] ?? null));
        savedImages.push(...batch.boards.map((_, idx) => batch.savedImages[idx] ?? null));
        // max_sheets is an upper bound. A complete short story need not be repeated to fill it.
        if (batch.boards.length < limit && slice === baseStory.replace(/\r\n/g, "\n").trim()) break;
      }
      storyboardText = texts.join("\n\n");
    };

    try {
      if (prebatch) {
        await runSheetBatches();
      } else {
        const firstBatch = await runAndSaveSheetBatch(
          story,
          maxSheets,
          sheetOffset,
          `${episodeLabel(series, episodeNo)} 分镜设计`,
        );
        sceneRunId = firstBatch.runId;
        storyboardText = firstBatch.storyboardText;
        boards = firstBatch.boards;
        rawImages = firstBatch.rawImages;
        savedImages = firstBatch.savedImages;
      }
    } catch (error) {
      const msg = String(error?.message ?? error);
      const diag = classifyUpstreamFailure(msg);
      // Preserve the actionable upstream diagnosis; do not reissue paid or unacknowledged batches.
      if (prebatch) throw new Error(`${msg}\n【失败分类：${diag.category}】${diag.advice}`);
      const canChunkRetry = diag.category === "SCHEMA_OR_PARSE" && mayBatch;
      if (canChunkRetry) {
        log?.("warn", "分镜整批解析失败；改为分批，不重复已完成批次", { maxSheets, sheetOffset });
        await runSheetBatches();
        chunkedRetry = true;
      }

      if (!canChunkRetry) {
        log?.("warn", "story_storyboard 上游失败，已禁用单格关键帧静默降级，直接返回诊断", {
          episode: episodeLabel(series, episodeNo),
          category: diag.category,
          error: msg.slice(0, 240),
        });
        const hasPlanStory = Boolean(epBefore.plan?.storyboard_story);
        const planHint = hasPlanStory ? "（可复用本集已生成的 plan.storyboard_story 拆分每段 1–3 个有序 beats）" : "";
        throw new Error(
          `${msg}\n【失败分类：${diag.category}】${diag.advice}\n【不静默降级】分镜图生成失败不会自动降级为单格关键帧；请先排查上游分镜/生图错误后重试，或直接调用 produce_segment（兼容动作名 run_segment）传入 series、episode_no、segment 与有序 beats（或 brief）逐段出片${planHint}。`,
        );
      }
    }
  }

  const effectiveMode = (useDirectShotRender || fallbackUsed) ? "single_frame" : storyboardMode;
  let effectiveBoards = boards;
  const overwriteBriefRequested = inputs.overwrite_brief === true || Boolean(explicitBrief);
  const explicitShotsHaveDialogue = explicitShots.some((s) => Boolean(String(s?.dialogue || "").trim()));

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
      ep.segments = (ep.segments && typeof ep.segments === "object") ? ep.segments : {};
      const nextSanitizedBoards = [];
      boards.forEach((board, idx) => {
        const segId = (hasSingleSegmentTarget && boards.length === 1)
          ? requestedSegment
          : (board.segment || formatSegmentId(board.sheet_index || (sheetOffset + idx + 1)));
        const existing = ep.segments[segId];
        const normalizedPanels = Array.isArray(board.panels)
          ? board.panels.map((p, pIdx) => ({
              panel_index: Number(p?.panel_index) || (pIdx + 1),
              ...(p?.panel_no ? { panel_no: String(p.panel_no).trim() } : {}),
              shot_type: String(p?.shot_type || "").trim(),
              camera: String(p?.camera || p?.camera_move || "").trim(),
              visual: String(p?.visual || p?.action || "").trim(),
              dialogue: String(p?.dialogue || "").trim(),
              speaker: String(p?.speaker || "").trim(),
              ...(Number.isFinite(Number(p?.duration_sec)) && Number(p.duration_sec) > 0
                ? { duration_sec: Number(p.duration_sec) }
                : {}),
            }))
          : [];
        const dialogueLines = normalizedPanels
          .map((p) => {
            if (!p.dialogue) return "";
            if (p.speaker && !/^[^：:]{1,20}[：:]/.test(p.dialogue)) {
              return `${p.speaker}：${p.dialogue}`;
            }
            return p.dialogue;
          })
          .filter(Boolean);
        const boardImage = savedImages[idx] || existing?.storyboard_image || null;
        const isSingleFrame = effectiveMode === "single_frame" || Number(board.panel_count) === 1;
        const freshBrief = buildBriefFromBoard(board);
        const visualBrief = buildVisualBriefFromBoard(board);
        const segSpeakers = Array.isArray(board.speakers) ? board.speakers : [];

        const isSingleSegmentRedraw = hasSingleSegmentTarget && Boolean(existing);
        const preserved = isSingleSegmentRedraw ? extractPreservedDialogue(existing) : null;
        const shouldPreserveBrief = Boolean(
          isSingleSegmentRedraw
          && !overwriteBriefRequested
          && typeof existing?.brief === "string"
          && existing.brief.trim().length > 0,
        );
        const shouldPreserveDialogue = Boolean(
          isSingleSegmentRedraw
          && !overwriteBriefRequested
          && !explicitShotsHaveDialogue
          && (preserved.hasPreservedDialogue || preserved.wasAlreadyStoryboarded),
        );

        const segBrief = shouldPreserveBrief ? existing.brief : (explicitBrief || freshBrief || existing?.brief || "");
        const finalDialogueLines = shouldPreserveDialogue ? preserved.preservedDialogueLines : dialogueLines;
        const finalSpeakers = shouldPreserveDialogue
          ? (preserved.existingSpeakers.length ? preserved.existingSpeakers : (preserved.hasPreservedDialogue ? [] : segSpeakers))
          : segSpeakers;
        const finalPanels = shouldPreserveDialogue
          ? normalizedPanels.map((p) => ({ ...p, dialogue: "", speaker: "" }))
          : normalizedPanels;

        const segAssetBinding = resolveSegmentAssetBindings({
          characterAssets: castSelection.filtered,
          sceneAssets: locationSelection.filtered,
          propAssets: basePropAssets,
          contextText: [visualBrief, segBrief, finalDialogueLines.join("\n")].filter(Boolean).join("\n"),
          speakers: finalSpeakers,
          seriesName: series,
          explicitCast: hasExplicitCast,
          explicitLocation: hasExplicitLocation,
          explicitProps: hasExplicitProps,
        });
        const nextSeg = {
          ...(existing || { segment: segId, status: "draft", takes: [] }),
          segment: segId,
          brief: segBrief,
          visual_brief: visualBrief,
          director: extractBoardDirectorMeta(board) || null,
          target_seconds: board.duration_sec || existing?.target_seconds || formatPreset.recommendedSegmentSeconds,
          panel_count: board.panel_count || (finalPanels.length ? finalPanels.length : (isSingleFrame ? 1 : null)),
          storyboard_mode: effectiveMode,
          ...(finalPanels.length ? { panels: finalPanels } : {}),
          speakers: finalSpeakers,
          dialogue_lines: finalDialogueLines,
          asset_manifest: segAssetBinding.manifest,
          storyboard_image: boardImage,
          ...(isSingleFrame && boardImage ? { keyframe_image: boardImage } : {}),
        };
        if (shouldPreserveDialogue && preserved.existingDialogueEntries.length) {
          nextSeg.dialogue_entries = preserved.existingDialogueEntries;
        } else if (!shouldPreserveDialogue) {
          delete nextSeg.dialogue_entries;
        }
        ep.segments[segId] = nextSeg;
        nextSanitizedBoards.push(
          shouldPreserveDialogue
            ? { ...board, segment: segId, panels: finalPanels, dialogue_lines: finalDialogueLines, speakers: finalSpeakers }
            : { ...board, segment: segId },
        );
      });
      effectiveBoards = nextSanitizedBoards;
      const mergedSb = (mergeMode && ep.storyboard && Array.isArray(ep.storyboard.boards))
        ? mergeStoryboardEntries(ep.storyboard, nextSanitizedBoards, savedImages, storyboardText)
        : { boards: nextSanitizedBoards, images: savedImages, storyboard: storyboardText };
      ep.storyboard = {
        sceneRunId,
        mode: effectiveMode,
        fallbackUsed,
        ...(fallbackReason ? { fallbackReason } : {}),
        ...(chunkedRetry ? { chunkedRetry: true } : {}),
        ...(prebatch ? { prebatched: true } : {}),
        storyboard: mergedSb.storyboard,
        boards: mergedSb.boards,
        images: mergedSb.images,
        at: new Date().toISOString(),
      };
    },
    log,
  );
  await syncSummary(framework, epDoc, log);
  const segmentsPlanned = effectiveBoards.map((b, i) => b.segment || formatSegmentId(b.sheet_index || (sheetOffset + i + 1)));
  const contentAudit = auditEpisodeContent({
    formatPreset: formatPreset.key,
    formatOverrides: inherited.format_overrides,
    storyText: storyboardText || baseStory,
    planJson: epDoc.plan?.plan_json || null,
    boards: effectiveBoards,
    segments: epDoc.segments,
  });
  assertContentGate(contentAudit, inputs.strict_content_gate === true);
  const suggestedOverlays = deriveAutoOverlaysFromEpisode(epDoc, segmentsPlanned, [], {
    formatPreset: formatPreset.key,
    formatOverrides: inherited.format_overrides,
  });
  const assetCoverage = auditEpisodeAssetCoverage({
    segments: epDoc.segments,
    characterAssets: inherited.character_assets,
    seriesName: series,
  });

  return {
    outputs: {
      action: "generate_storyboard",
      episode: episodeLabel(series, episodeNo),
      episodeKey: episodeKey(series, episodeNo),
      sceneRunId,
      ratio: effectiveRatio,
      storyboardMode: effectiveMode,
      sheetOffset,
      chunkedRetry,
      ...(prebatch ? { prebatched: true } : {}),
      fallbackUsed,
      ...(fallbackReason ? { fallbackReason } : {}),
      ...(failedShots.length ? { failedShots } : {}),
      ...(refFallbackSegments.length ? { refFallbackSegments } : {}),
      formatPreset: formatPreset.key,
      storyboard: storyboardText,
      boards: effectiveBoards,
      images: rawImages,
      savedImages,
      segmentsPlanned,
      contentAudit,
      ...(assetCoverage.missingImageSegments.length ? { missingImageSegments: assetCoverage.missingImageSegments } : {}),
      ...(assetCoverage.missingCharacterAssets.length ? { missingCharacterAssets: assetCoverage.missingCharacterAssets } : {}),
      ...(assetCoverage.missingVoiceCharacters.length ? { missingVoiceCharacters: assetCoverage.missingVoiceCharacters } : {}),
      ...(excludedProps.length ? { excludedProps } : {}),
      ...(assetCoverage.warnings.length ? { assetWarnings: assetCoverage.warnings } : {}),
      ...(suggestedOverlays.length ? { suggestedOverlays } : {}),
    },
  };
}

