/**
 * 短故事文案拆句、自动配图提示词与默认配乐描述推导。
 */
import {
  DEFAULT_IMAGE_STYLE,
  composeShotPrompt,
  resolveEffectiveStyle,
  resolveStylePreset,
} from "./style_presets.mjs";

const MAX_AUTO_IMAGES = 8;
export { DEFAULT_IMAGE_STYLE };

export function resolveImageStyle(rawStyle, stylePreset = "", styleLock = "") {
  return resolveEffectiveStyle({ stylePreset, imageStyle: rawStyle, styleLock });
}

export function buildCharacterReferencePrompt(characterPrompt, style, { stylePreset = "", styleLock = "", styleNegative = "" } = {}) {
  const clean = String(characterPrompt ?? "").trim();
  const styleText = resolveImageStyle(style, stylePreset, styleLock);
  const neg = String(styleNegative ?? "").trim();
  const base = `角色与画风基准参考图，干净简约纯色背景，人物正面半身定妆照，五官清晰、服装完整，光线柔和自然，用于锁定全片角色外貌与画风一致性：${clean}，统一画风：${styleText}，满幅构图无黑边，画面无文字`;
  return neg ? `${base}；画面规避：${neg}` : base;
}

export function buildSceneReferencePrompt(scenePrompt, style, { stylePreset = "", styleLock = "", styleNegative = "", symbolicPropMode = false } = {}) {
  const clean = String(scenePrompt ?? "").trim();
  const styleText = resolveImageStyle(style, stylePreset, styleLock);
  const neg = String(styleNegative ?? "").trim();
  const parts = [
    `场景与光影基准参考图，空镜大场景建立镜头，空间结构与色调稳定统一，用于锁定全片环境与氛围一致性：${clean}，统一画风：${styleText}，满幅构图无黑边，画面无文字`,
  ];
  if (symbolicPropMode) {
    parts.push("；招牌与标牌改用无字图标或色块，严禁清晰中文或数字");
  }
  if (neg) {
    parts.push(`；画面规避：${neg}`);
  }
  return parts.join("");
}

export function buildAnchoredShotPrompt(shotPrompt, style, options = {}) {
  const {
    hasCharacterRef = false,
    hasAnchorRef = true,
    stylePreset = "",
    styleLock = "",
    styleNegative = "",
    symbolicPropMode = false,
    shotIndex = 0,
    totalShots = 1,
  } = options;
  return composeShotPrompt({
    basePrompt: shotPrompt,
    imageStyle: style,
    stylePreset,
    styleLock,
    styleNegative,
    hasCharacterRef,
    hasAnchorRef,
    symbolicPropMode,
    shotIndex,
    totalShots,
  });
}

export function splitStoryIntoLines(rawStory) {
  const text = String(rawStory ?? "").replace(/\r\n/g, "\n").replace(/\r/g, "\n").trim();
  if (!text) return [];
  const rawLines = text.split("\n").map((line) => line.trim()).filter(Boolean);
  const result = [];
  for (const line of rawLines) {
    const parts = line
      .split(/(?<=[。！？；!?])/)
      .map((part) => part.trim())
      .filter(Boolean);
    if (parts.length <= 1) {
      result.push(line);
    } else {
      result.push(...parts);
    }
  }
  return result;
}

export function parseImagePrompts(rawPrompts, storyLines, style) {
  const styleText = resolveImageStyle(style);
  const explicit = String(rawPrompts ?? "")
    .replace(/\r\n/g, "\n")
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);

  if (explicit.length) {
    return explicit
      .slice(0, 24)
      .map((prompt) => (prompt.includes(styleText) ? prompt : `${prompt}，${styleText}`));
  }
  if (!storyLines.length) return [];

  const targetCount = Math.min(MAX_AUTO_IMAGES, Math.max(1, storyLines.length));
  const step = storyLines.length / targetCount;
  const prompts = [];
  for (let i = 0; i < targetCount; i++) {
    const start = Math.floor(i * step);
    const end = Math.max(start + 1, Math.floor((i + 1) * step));
    const excerpt = storyLines.slice(start, end).join(" ");
    const base = `第三人称叙事静帧画面，故事插画场景：${excerpt}`;
    prompts.push(`${base}，${styleText}`);
  }
  return prompts;
}

export function buildFramePlan(rawPrompts, storyLines, style) {
  const prompts = parseImagePrompts(rawPrompts, storyLines, style);
  const total = prompts.length;
  return prompts.map((prompt, idx) => {
    const frameId = `f${String(idx + 1).padStart(2, "0")}`;
    const start = total > 0 ? Math.floor((idx * storyLines.length) / total) : 0;
    const end = total > 0 ? Math.max(start + 1, Math.floor(((idx + 1) * storyLines.length) / total)) : 0;
    const excerpt = storyLines.slice(start, end).join(" ");
    return {
      frameId,
      index: idx + 1,
      text: excerpt,
      prompt,
      selectedTakeId: null,
      takes: [],
    };
  });
}

export function estimateBgmSeconds(storyLines) {
  const totalChars = storyLines.reduce((sum, line) => sum + line.replace(/\s+/g, "").length, 0);
  const estimated = Math.ceil(totalChars / 3.8) + 4;
  return Math.max(18, Math.min(60, estimated || 24));
}

export function buildDefaultBgmCaption(rawPrompt, storyLines, stylePreset = "") {
  const custom = String(rawPrompt ?? "").trim();
  if (custom) return custom;
  const preset = resolveStylePreset(stylePreset);
  const preview = storyLines.slice(0, 2).join(" ").slice(0, 60);
  if (preset?.bgmCaption) {
    return preview ? `${preset.bgmCaption}；故事氛围参考：${preview}` : preset.bgmCaption;
  }
  if (!preview) {
    return "温暖舒缓的叙事背景纯音乐，轻钢琴与柔和弦乐，情绪克制不喧宾夺主";
  }
  return `适配以下第三人称说书人短故事氛围的背景纯音乐，情绪克制流畅、不压人声：${preview}`;
}
