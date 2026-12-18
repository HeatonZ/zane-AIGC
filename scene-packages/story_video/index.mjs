/**
 * 故事视频（story_video v2.0.0）入口：极简单页直出 MP4。
 * 核心：配音 + 多图片 + 居中大字幕（可配置）+ 配套音乐 → MP4。
 */
import { createStoryVideo } from "./lib/compose.mjs";
import {
  buildDefaultBgmCaption,
  estimateBgmSeconds,
  parseImagePrompts,
  splitStoryIntoLines,
} from "./lib/script.mjs";

export default function createPackage(framework) {
  return {
    async run({ inputs = {}, log = framework.log, runId } = {}) {
      return createStoryVideo({ framework, inputs, log, runId });
    },
  };
}

export const __test = {
  splitStoryIntoLines,
  parseImagePrompts,
  estimateBgmSeconds,
  buildDefaultBgmCaption,
};
