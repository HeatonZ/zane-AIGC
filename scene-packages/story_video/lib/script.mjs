/**
 * 短故事文案拆句、自动配图提示词与默认配乐描述推导。
 */

const MAX_AUTO_IMAGES = 8;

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
  const styleText = String(style ?? "").trim();
  const explicit = String(rawPrompts ?? "")
    .replace(/\r\n/g, "\n")
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);

  if (explicit.length) {
    return explicit.slice(0, 24).map((prompt) => (styleText ? `${prompt}，${styleText}` : prompt));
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
    prompts.push(styleText ? `${base}，${styleText}` : base);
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
