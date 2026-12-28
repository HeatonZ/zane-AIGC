/**
 * 故事视频（story_video v3.8.0）入口与动作路由器。
 *
 * 兼具两种模式：
 * 1. 一键直出模式（默认 action="create_story_video"）：100% 兼容 v2.x，粘贴故事即可直出 MP4。
 * 2. 分阶段工作坊模式（借鉴短剧工坊）：
 *    - 系列与故事：create_series / update_series / delete_series / create_story / update_story / delete_story
 *    - 视觉定妆与资产库：generate_assets / manage_assets
 *    - 旁白与配乐缓存：synthesize_voice / generate_bgm
 *    - 静帧逐镜抽卡与选片：produce_frame / select_frame_take
 *    - 故事封面出图与选片：generate_cover / select_cover_take
 *    - 复用缓存合片：assemble_story
 *    - ideate_topics / write_story / adapt_source 已停用，仅保留路由以返回明确的停用提示。
 */
import { assembleStory } from "./lib/actions/assemble.mjs";
import { generateAssets, manageAssets } from "./lib/actions/assets.mjs";
import { generateBgm, synthesizeVoice } from "./lib/actions/audio.mjs";
import { generateCover, selectCoverTake } from "./lib/actions/cover.mjs";
import { produceFrame, selectFrameTake } from "./lib/actions/frames.mjs";
import { createSeries, deleteSeries, updateSeries } from "./lib/actions/series.mjs";
import { createStory, deleteStory, reviewStory, updateStory } from "./lib/actions/story.mjs";
import { presentStoryAdminRun } from "./lib/adminRuns.mjs";
import { mergeLogicReviewIntoAudit, normalizeLogicReview } from "./lib/storyReview.mjs";
import { createStoryVideo } from "./lib/compose.mjs";
import {
  buildCoverPrompt,
  buildDefaultBgmCaption,
  buildFramePlan,
  estimateBgmSeconds,
  parseImagePrompts,
  splitStoryIntoLines,
} from "./lib/script.mjs";
import {
  assignFrameBeats,
  buildAntiRepetitionBlock,
  buildStoryWriterPromptBlock,
  evaluateStoryCraft,
  extractStoryPatternProfile,
  findAiCliches,
  resolveStoryTrack,
} from "./lib/narrative.mjs";

const STORY_CREATION_RETIRED_MESSAGE = "该能力已停用：剧情由调用方传入（create_story 的 story 参数），故事工坊只负责角色资产、出图、配音与合片。";

function storyCreationRetiredError() {
  const err = new Error(STORY_CREATION_RETIRED_MESSAGE);
  err.code = "STORY_CREATION_RETIRED";
  return err;
}

export default function createPackage(framework) {
  const handlers = {
    create_story_video: (ctx) => createStoryVideo(ctx),
    ideate_topics: () => {
      throw storyCreationRetiredError();
    },
    write_story: () => {
      throw storyCreationRetiredError();
    },
    adapt_source: () => {
      throw storyCreationRetiredError();
    },
    create_series: (ctx) => createSeries(ctx),
    update_series: (ctx) => updateSeries(ctx),
    delete_series: (ctx) => deleteSeries(ctx),
    create_story: (ctx) => createStory(ctx),
    update_story: (ctx) => updateStory(ctx),
    review_story: (ctx) => reviewStory(ctx),
    delete_story: (ctx) => deleteStory(ctx),
    generate_assets: (ctx) => generateAssets(ctx),
    manage_assets: (ctx) => manageAssets(ctx),
    produce_frame: (ctx) => produceFrame(ctx),
    select_frame_take: (ctx) => selectFrameTake(ctx),
    generate_cover: (ctx) => generateCover(ctx),
    select_cover_take: (ctx) => selectCoverTake(ctx),
    synthesize_voice: (ctx) => synthesizeVoice(ctx),
    generate_bgm: (ctx) => generateBgm(ctx),
    assemble_story: (ctx) => assembleStory(ctx),
  };

  return {
    async run({ inputs = {}, log = framework.log, runId, action, signal } = {}) {
      const effectiveAction = action || inputs.action || "create_story_video";
      const handler = handlers[effectiveAction];
      if (!handler) {
        throw new Error(`不支持的故事视频操作：${String(effectiveAction)}`);
      }
      return handler({ framework, inputs, log, runId, action: effectiveAction, signal });
    },
    adminRuns: {
      presentRun: (ctx) => presentStoryAdminRun(ctx),
    },
  };
}
export const __test = {
  splitStoryIntoLines,
  parseImagePrompts,
  buildFramePlan,
  buildCoverPrompt,
  evaluateStoryCraft,
  resolveStoryTrack,
  assignFrameBeats,
  buildStoryWriterPromptBlock,
  extractStoryPatternProfile,
  buildAntiRepetitionBlock,
  findAiCliches,
  findAiCliches,
  normalizeLogicReview,
  mergeLogicReviewIntoAudit,
};
