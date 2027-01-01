/**
 * AI 真人 UGC 带货（ugc_commerce v1.0.0）入口与动作路由器。
 *
 * 100% 基于 AIGC 工作台 SDK（framework.*）运行的纯 ESM 独立代码子工程：
 * - 包内全局人物库：upsert_creator / generate_creator_anchor / select_creator_anchor / delete_creator / list_creators
 * - 商品库与多条 30 秒视频：upsert_product / delete_product / list_products / inspect_product /
 *   create_video / update_video / delete_video / inspect_video
 * - 首帧 + 参考 I2V 主路线：generate_keyframe / generate_keyframes / select_keyframe_take /
 *   produce_clip / render_video / select_take / upscale_clip / upscale_video
 * - 音色/配乐与合片交付：synthesize_voice / generate_bgm / assemble_video / export_editing_plan
 */
import { assembleVideo, exportEditingPlan, manageSubtitles } from "./lib/actions/assemble.mjs";
import { generateBgm, manageBgm, synthesizeVoice } from "./lib/actions/audio.mjs";
import {
  deleteCreator,
  generateCreatorAnchor,
  listCreators,
  selectCreatorAnchor,
  upsertCreator,
} from "./lib/actions/creators.mjs";
import {
  generateKeyframe,
  generateKeyframesBatch,
  selectKeyframeTake,
} from "./lib/actions/keyframes.mjs";
import { produceClip, renderVideoBatch, selectTake, upscaleClip, upscaleVideo } from "./lib/actions/produce.mjs";
import {
  deleteProduct,
  generateProductAnchor,
  inspectProduct,
  listProducts,
  lockProductImage,
  upsertProduct,
} from "./lib/actions/products.mjs";
import { createVideo, deleteVideo, inspectVideo, updateVideo } from "./lib/actions/videos.mjs";
import { presentUgcAdminRun } from "./lib/adminRuns.mjs";
import { buildI2vRefPrompt, buildKeyframePrompt, resolveClipAudioPlan } from "./lib/prompts.mjs";

export default function createPackage(framework) {
  const handlers = {
    upsert_creator: (ctx) => upsertCreator(ctx),
    generate_creator_anchor: (ctx) => generateCreatorAnchor(ctx),
    select_creator_anchor: (ctx) => selectCreatorAnchor(ctx),
    delete_creator: (ctx) => deleteCreator(ctx),
    list_creators: (ctx) => listCreators(ctx),
    upsert_product: (ctx) => upsertProduct(ctx),
    generate_product_anchor: (ctx) => generateProductAnchor(ctx),
    lock_product_image: (ctx) => lockProductImage(ctx),
    delete_product: (ctx) => deleteProduct(ctx),
    inspect_product: (ctx) => inspectProduct(ctx),
    create_video: (ctx) => createVideo(ctx),
    update_video: (ctx) => updateVideo(ctx),
    delete_video: (ctx) => deleteVideo(ctx),
    inspect_video: (ctx) => inspectVideo(ctx),
    generate_keyframe: (ctx) => generateKeyframe(ctx),
    generate_keyframes: (ctx) => generateKeyframesBatch(ctx),
    select_keyframe_take: (ctx) => selectKeyframeTake(ctx),
    produce_clip: (ctx) => produceClip(ctx),
    render_video: (ctx) => renderVideoBatch(ctx),
    select_take: (ctx) => selectTake(ctx),
    upscale_clip: (ctx) => upscaleClip(ctx),
    upscale_video: (ctx) => upscaleVideo(ctx),
    synthesize_voice: (ctx) => synthesizeVoice(ctx),
    generate_bgm: (ctx) => generateBgm(ctx),
    manage_bgm: (ctx) => manageBgm(ctx),
    manage_subtitles: (ctx) => manageSubtitles(ctx),
    assemble_video: (ctx) => assembleVideo(ctx),
    export_editing_plan: (ctx) => exportEditingPlan(ctx),
  };

  return {
    async run({ inputs = {}, log = framework.log, runId, action, signal } = {}) {
      const effectiveAction = action || inputs.action || "produce_clip";
      const handler = handlers[effectiveAction];
      if (!handler) {
        throw new Error(`不支持的 AI 真人 UGC 带货操作：${String(effectiveAction)}`);
      }
      return handler({ framework, inputs, log, runId, action: effectiveAction, signal });
    },
    adminRuns: {
      presentRun: (ctx) => presentUgcAdminRun(ctx),
    },
  };
}

export const __test = {
  resolveClipAudioPlan,
  buildKeyframePrompt,
  buildI2vRefPrompt,
};
