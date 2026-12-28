/**
 * 短剧工坊（drama_studio v3.0.0）入口与动作路由器。
 *
 * 100% 基于 AIGC 工作台 SDK（framework.*）运行的纯 ESM 独立代码子工程：
 * - 建集/写稿：create_series / create_episode / update_episode（剧本由外部提供）
 * - 定妆：generate_assets
 * - 分镜与分段出片：generate_storyboard / run_segment / render_episode / select_take / upscale_segment
 * - 整轨 TTS：render_voice_tracks
 * - 整集拼片：assemble_episode（含 editing_plan 导入）
 */
import { generateAssets } from "./lib/actions/assets.mjs";
import { rebuildEpisode } from "./lib/actions/assemble.mjs";
import { createEpisode, deleteEpisode, updateEpisode } from "./lib/actions/episode.mjs";
import { manageAssets } from "./lib/actions/manage_assets.mjs";
import { presentDramaAdminRun } from "./lib/adminRuns.mjs";
import { adaptSource, createStory, ideateTopics } from "./lib/actions/ideate.mjs";
import { inspectEpisode, resetStaleSegments } from "./lib/actions/inspect.mjs";
import { designPlan } from "./lib/actions/plan.mjs";
import { runSegment, selectTake, trimTake, upscaleSegment } from "./lib/actions/produce.mjs";
import { renderEpisodeBatch } from "./lib/actions/render_batch.mjs";
import { reviewSegment, reviewStory } from "./lib/actions/review.mjs";
import { createSeries, deleteSeries, updateSeries } from "./lib/actions/series.mjs";
import { generateStoryboard } from "./lib/actions/storyboard.mjs";
import { renderVoiceTracks } from "./lib/actions/voice_batch.mjs";

export default function createPackage(framework) {
  const handlers = {
    create_series: (ctx) => createSeries(ctx),
    update_series: (ctx) => updateSeries(ctx),
    delete_series: (ctx) => deleteSeries(ctx),
    ideate_topics: (ctx) => ideateTopics(ctx),
    create_story: (ctx) => createStory(ctx),
    adapt_source: (ctx) => adaptSource(ctx),
    adapt_long_text: (ctx) => adaptSource(ctx),
    create_episode: (ctx) => createEpisode(ctx),
    update_episode: (ctx) => updateEpisode(ctx),
    delete_episode: (ctx) => deleteEpisode(ctx),
    inspect_episode: (ctx) => inspectEpisode(ctx),
    reset_stale_segments: (ctx) => resetStaleSegments(ctx),
    manage_assets: (ctx) => manageAssets(ctx),
    design_plan: (ctx) => designPlan(ctx),
    design_short_video: (ctx) => designPlan(ctx),
    generate_assets: (ctx) => generateAssets(ctx),
    design_visual_assets: (ctx) => generateAssets(ctx),
    generate_storyboard: (ctx) => generateStoryboard(ctx),
    review_story: (ctx) => reviewStory(ctx),
    audit_story: (ctx) => reviewStory(ctx),
    review_segment: (ctx) => reviewSegment(ctx),
    run_segment: (ctx) => runSegment(ctx),
    produce_segment: (ctx) => runSegment(ctx),
    render_episode: (ctx) => renderEpisodeBatch(ctx),
    select_take: (ctx) => selectTake(ctx),
    trim_take: (ctx) => trimTake(ctx),
    render_voice_tracks: (ctx) => renderVoiceTracks(ctx),
    upscale_segment: (ctx) => upscaleSegment(ctx),
    rebuild_episode: (ctx) => rebuildEpisode(ctx),
    assemble_episode: (ctx) => rebuildEpisode(ctx),
  };
  return {
    async run({ inputs = {}, log = framework.log, runId, action, signal } = {}) {
      const effectiveAction = action || inputs.action || "run_segment";
      const handler = handlers[effectiveAction];
      if (!handler) {
        throw new Error("不支持的短剧工坊操作：" + String(effectiveAction));
      }
      return handler({ framework, inputs, log, runId, action: effectiveAction, signal });
    },
    adminRuns: {
      presentRun: (ctx) => presentDramaAdminRun(ctx),
    },
  };
}
