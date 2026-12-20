/**
 * 短故事文案拆句、自动配图提示词与默认配乐描述推导。
 */

const MAX_AUTO_IMAGES = 8;
export const DEFAULT_IMAGE_STYLE = "电影感插画，柔和光影，细腻构图，画面无文字";

export function resolveImageStyle(rawStyle) {
  return String(rawStyle ?? "").trim() || DEFAULT_IMAGE_STYLE;
}

export function buildCharacterReferencePrompt(characterPrompt, style) {
  const clean = String(characterPrompt ?? "").trim();
  const styleText = resolveImageStyle(style);
  return `角色与画风基准参考图，干净简约纯色背景，人物正面半身定妆照，五官清晰、服装完整，光线柔和自然，用于锁定全片角色外貌与画风一致性：${clean}，统一画风：${styleText}，满幅构图无黑边，画面无文字`;
}

export function buildAnchoredShotPrompt(shotPrompt, style, { hasCharacterRef = false } = {}) {
  const styleText = resolveImageStyle(style);
  const lockScope = hasCharacterRef
    ? "以参考图为唯一人物与画风基准，严格保持同一主角的五官、发型、服装与相同画风色调，不要照搬参考图的构图与背景"
    : "以参考图为画风与色调基准，严格保持完全相同的绘画媒介、笔触、光影与色彩氛围，不要照搬参考图的构图与背景";
  const base = String(shotPrompt ?? "").trim();
  const withStyle = base.includes(styleText) ? base : `${base}，统一画风：${styleText}`;
  return `${lockScope}。${withStyle}`;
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

export function estimateBgmSeconds(storyLines) {
  const totalChars = storyLines.reduce((sum, line) => sum + line.replace(/\s+/g, "").length, 0);
  const estimated = Math.ceil(totalChars / 3.8) + 4;
  return Math.max(18, Math.min(60, estimated || 24));
}

export function buildDefaultBgmCaption(rawPrompt, storyLines) {
  const custom = String(rawPrompt ?? "").trim();
  if (custom) return custom;
  const preview = storyLines.slice(0, 2).join(" ").slice(0, 60);
  if (!preview) {
    return "温暖舒缓的叙事背景纯音乐，轻钢琴与柔和弦乐，情绪克制不喧宾夺主";
  }
  return `适配以下第三人称说书人短故事氛围的背景纯音乐，情绪克制流畅、不压人声：${preview}`;
}
