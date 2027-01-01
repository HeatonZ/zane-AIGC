/**
 * 故事分镜工坊（story_video v3.11.0）入口与动作路由器。
 *
 * 面向 Agent 的纯工具化故事分镜与资产底座（既可一键合片，也可交付外部 Remotion / 剪辑 Agent）：
 * 1. 一键直出模式（默认 action="create_story_video"）：传入文案（或配音）与分镜图/镜头卡即可直出 MP4。
 * 2. 分阶段工作坊模式：
 *    - 系列与故事：create_series / update_series / delete_series / create_story / update_story / inspect_story / review_story / delete_story
 *    - 角色/场景/道具资产库：generate_assets / manage_assets
 *    - 旁白与配乐缓存：synthesize_voice / generate_bgm
 *    - 分镜逐镜抽卡与选片：produce_frame / select_frame_take
 *    - 故事封面出图与选片：generate_cover / select_cover_take
 *    - 复用缓存合片：assemble_story
 */
import { assembleStory } from "./lib/actions/assemble.mjs";
import { generateAssets, manageAssets } from "./lib/actions/assets.mjs";
import { generateBgm, synthesizeVoice } from "./lib/actions/audio.mjs";
import { generateCover, selectCoverTake } from "./lib/actions/cover.mjs";
import { produceFrame, selectFrameTake } from "./lib/actions/frames.mjs";
import { inspectStory } from "./lib/actions/inspect.mjs";
import { deleteNarrator, listNarrators, upsertNarrator } from "./lib/actions/narrators.mjs";
import { createSeries, deleteSeries, updateSeries } from "./lib/actions/series.mjs";
import { createStory, deleteStory, reviewStory, updateStory } from "./lib/actions/story.mjs";
import { presentStoryAdminRun } from "./lib/adminRuns.mjs";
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
  evaluateStoryCraft,
  resolveStoryTrack,
} from "./lib/narrative.mjs";

export default function createPackage(framework) {
  const handlers = {
    create_story_video: (ctx) => createStoryVideo(ctx),
    upsert_narrator: (ctx) => upsertNarrator(ctx),
    list_narrators: (ctx) => listNarrators(ctx),
    delete_narrator: (ctx) => deleteNarrator(ctx),
    create_series: (ctx) => createSeries(ctx),
    update_series: (ctx) => updateSeries(ctx),
    delete_series: (ctx) => deleteSeries(ctx),
    create_story: (ctx) => createStory(ctx),
    update_story: (ctx) => updateStory(ctx),
    inspect_story: (ctx) => inspectStory(ctx),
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
};
