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

function formatSegmentId(index) {
  return "s" + String(index).padStart(2, "0");
}
function buildBriefFromBoard(board) {
  return buildDirectorBriefFromBoard(board);
}

export async function generateStoryboard({ framework, inputs, log }) {
  const series = safeId(inputs.series, "剧集名");
  const episodeNo = safeId(inputs.episode_no || "1", "集号");
  const { value: seriesDoc } = await loadDoc(framework, seriesStoreKey(series), () => createEmptySeries(series));
  const { value: epBefore } = await loadDoc(framework, episodeStoreKey(series, episodeNo), () => createEmptyEpisode(series, episodeNo));
  const inherited = resolveInheritedContext(inputs, epBefore, seriesDoc);
  const baseStory = String(
    inputs.story
      || inputs.idea
      || epBefore.plan?.storyboard_story
      || epBefore.story?.downstream_story
      || epBefore.idea
      || "",
  ).trim();
  if (!baseStory) throw new Error("请提供剧情内容，或先运行故事/短视频策划步骤");
  const formatPreset = resolveFormatPreset(inherited.format_preset, inherited.format_overrides);
  const directorBlock = formatDirectorTreatmentBlock({
    directorStyle: inherited.director_style || formatPreset.defaultDirectorStyle,
    directorTreatment: inherited.director_treatment,
  });
  const storyboardStandard = formatStandardPromptBlock(formatPreset.key, "storyboard", inherited.format_overrides);
  const prefixBlocks = [];
  if (!baseStory.includes("【内容制作标准：")) {
    prefixBlocks.push(storyboardStandard);
  }
  if (directorBlock && !baseStory.includes("【导演阐述与视听语言")) {
    prefixBlocks.push(`【导演阐述与视听语言（分镜景别、运镜、表演与剪辑点必须严格体现）】\n${directorBlock}`);
  }
  const story = prefixBlocks.length ? `${prefixBlocks.join("\n\n")}\n\n${baseStory}` : baseStory;
  if (!story) throw new Error("请提供剧情内容，或先运行故事/短视频策划步骤");
  const referenceImages = [
    ...(Array.isArray(inputs.reference_images) ? inputs.reference_images : []),
    ...inherited.character_assets,
    ...inherited.scene_assets,
    ...inherited.prop_assets,
  ].slice(0, 4);
  const recommendedSheets = epBefore.plan?.plan_json?.recommended_max_sheets;
  const maxSheets = Math.min(20, Math.max(1, Number(inputs.max_sheets || recommendedSheets || 6)));

  const sceneInputs = {
    story,
    ...(inherited.style ? { style: inherited.style } : {}),
    ...(referenceImages.length ? { reference_images: referenceImages } : {}),
    ratio: inherited.ratio,
    max_sheets: maxSheets,
    show_labels: inputs.show_labels || "纯画面（无文字气泡）",
    ...(inputs.seed !== undefined && inputs.seed !== null && inputs.seed !== "" ? { seed: Number(inputs.seed) } : {}),
  };

  let res;
  try {
    res = await runBoundScene(framework, {
      scene: "storyboard",
      inputValues: sceneInputs,
      title: `${episodeLabel(series, episodeNo)} 分镜设计`,
    });
  } catch (error) {
    const msg = String(error?.message ?? error);
    const diag = classifyUpstreamFailure(msg);
    const hasPlanStory = Boolean(epBefore.plan?.storyboard_story);
    const planHint = hasPlanStory ? "（可复用本集已生成的 plan.storyboard_story 拆分每段 1–3 个有序 beats）" : "";
    throw new Error(
      `${msg}\n【失败分类：${diag.category}】${diag.advice}\n【降级路径】可直接调用 run_segment（MCP 工具名 produce_segment），传入 series、episode_no、segment 与有序 beats（或 brief）逐段出片${planHint}。`,
    );
  }

  const storyboardText = String(res.get("storyboard") || "").trim();
  const boards = Array.isArray(res.get("boards")) ? res.get("boards") : [];
  const images = res.images;

  const { value: epDoc } = await updateDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
    (ep) => {
      if (!ep.series_bible && inherited.bible) {
        ep.series_bible = inherited.bible;
        ep.bible = inherited.bible;
      }
      ep.ratio = inherited.ratio;
      ep.mp = inherited.mp;
      ep.storyboard = {
        sceneRunId: res.runId,
        storyboard: storyboardText,
        boards,
        images,
        at: new Date().toISOString(),
      };
      ep.segments = ep.segments || {};
      boards.forEach((board, idx) => {
        const segId = formatSegmentId(board.sheet_index || idx + 1);
        const existing = ep.segments[segId];
        const dialogueLines = Array.isArray(board.panels)
          ? board.panels.map((p) => String(p?.dialogue || "").trim()).filter(Boolean)
          : [];
        ep.segments[segId] = {
          ...(existing || { segment: segId, status: "draft", takes: [] }),
          segment: segId,
          brief: existing?.brief || buildBriefFromBoard(board),
          director: extractBoardDirectorMeta(board) || existing?.director || null,
          target_seconds: existing?.target_seconds || board.duration_sec || formatPreset.recommendedSegmentSeconds,
          panel_count: board.panel_count || null,
          speakers: Array.isArray(board.speakers) ? board.speakers : [],
          ...(dialogueLines.length ? { dialogue_lines: dialogueLines } : {}),
          storyboard_image: images[idx] || existing?.storyboard_image || null,
        };
      });
    },
    log,
  );
  await syncSummary(framework, epDoc, log);
  const segmentsPlanned = boards.map((b, i) => formatSegmentId(b.sheet_index || i + 1));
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
      sceneRunId: res.runId,
      formatPreset: formatPreset.key,
      storyboard: storyboardText,
      boards,
      images,
      segmentsPlanned,
      contentAudit,
      ...(suggestedOverlays.length ? { suggestedOverlays } : {}),
    },
  };
}
