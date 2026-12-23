/**
 * 短故事文案拆句、自动配图提示词与默认配乐描述推导。
 */
import {
  DEFAULT_IMAGE_STYLE,
  composeShotPrompt,
  resolveEffectiveStyle,
  resolveStylePreset,
} from "./style_presets.mjs";
import { assignFrameBeats } from "./narrative.mjs";

const MAX_AUTO_IMAGES = 24;
const CHARS_PER_AUTO_FRAME = 22;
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

export function buildCoverPrompt(options = {}) {
  const {
    coverPrompt = "",
    coverTitle = "",
    storyLines = [],
    seriesBible = "",
    characterPrompt = "",
    style = "",
    stylePreset = "",
    styleLock = "",
    styleNegative = "",
    symbolicPropMode = false,
    hasCharacterRef = false,
    hasAnchorRef = false,
  } = options;
  const custom = String(coverPrompt ?? "").trim();
  const titleHint = String(coverTitle ?? "").trim();
  const excerpt = Array.isArray(storyLines) ? storyLines.slice(0, 3).join(" ").slice(0, 120) : "";
  const bibleHint = String(seriesBible ?? "").trim().slice(0, 100);
  const charHint = String(characterPrompt ?? "").trim().slice(0, 100);

  let core = custom;
  if (!core) {
    const cues = [];
    if (titleHint) cues.push(`故事主题意象「${titleHint}」`);
    if (excerpt) cues.push(`核心情节画面：${excerpt}`);
    if (!excerpt && bibleHint) cues.push(`世界观氛围：${bibleHint}`);
    if (charHint) cues.push(`主角特征：${charHint}`);
    core = cues.length
      ? `电影海报级静帧故事视频封面主视觉，${cues.join("；")}`
      : "电影海报级静帧故事视频封面主视觉，强情绪焦点与叙事张力";
  }

  const basePrompt = `${core}，强视觉中心主体突出，电影海报级光影与景深层次，顶部与底部保留干净留白构图以便后续叠加标题，画面纯净无任何文字、无水印、无边框`;
  return composeShotPrompt({
    basePrompt,
    imageStyle: style,
    stylePreset,
    styleLock,
    styleNegative,
    hasCharacterRef,
    hasAnchorRef,
    symbolicPropMode,
    shotIndex: 0,
    totalShots: 1,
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
      .slice(0, MAX_AUTO_IMAGES)
      .map((prompt) => {
        if (prompt.includes(styleText)) return prompt;
        const cleanPrompt = styleText.includes("画面无文字")
          ? prompt.replace(/[，,\s]*画面无文字[。.\s]*$/, "")
          : prompt;
        return `${cleanPrompt}，${styleText}`;
      });
  }
  if (!storyLines.length) return [];

  const totalChars = storyLines.reduce((sum, line) => sum + line.replace(/\s+/g, "").length, 0);
  // 说书人连环画标准：每 5–8 秒（约 18–24 字）切一镜；短句多时允许高达 24 帧
  const byLines = Math.min(MAX_AUTO_IMAGES, Math.max(1, storyLines.length));
  const byChars = Math.min(MAX_AUTO_IMAGES, Math.max(1, Math.round(totalChars / CHARS_PER_AUTO_FRAME)));
  const targetCount = storyLines.length <= 8
    ? Math.max(byLines, Math.min(MAX_AUTO_IMAGES, byChars))
    : Math.min(byLines, Math.max(Math.min(12, byLines), byChars));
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
  const beats = assignFrameBeats(total);
  return prompts.map((prompt, idx) => {
    const frameId = `f${String(idx + 1).padStart(2, "0")}`;
    const start = total > 0 ? Math.floor((idx * storyLines.length) / total) : 0;
    const end = total > 0 ? Math.max(start + 1, Math.floor(((idx + 1) * storyLines.length) / total)) : 0;
    const excerpt = storyLines.slice(start, end).join(" ");
    const beat = beats[idx] || null;
    return {
      frameId,
      index: idx + 1,
      beatRole: beat?.role || "",
      beatLabel: beat?.label || "",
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

export function splitSubtitleCues(storyLines, maxChars = 22) {
  const lines = Array.isArray(storyLines) ? storyLines : [];
  const cues = [];
  const limit = Math.max(10, Number(maxChars) || 22);
  for (const raw of lines) {
    const line = String(raw ?? "").trim();
    if (!line) continue;
    if (line.length <= limit) {
      cues.push(line);
      continue;
    }
    const clauses = line
      .split(/(?<=[，、；：,;:。！？!?])/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (clauses.length <= 1) {
      cues.push(line);
      continue;
    }
    const grouped = [];
    for (const clause of clauses) {
      const prev = grouped[grouped.length - 1];
      if (prev && prev.length + clause.length <= limit) {
        grouped[grouped.length - 1] = prev + clause;
      } else if (prev && clause.length <= 4 && prev.length + clause.length <= limit + 4) {
        grouped[grouped.length - 1] = prev + clause;
      } else {
        grouped.push(clause);
      }
    }
    for (let i = 0; i < grouped.length; i += 1) {
      const cleaned = i < grouped.length - 1 ? grouped[i].replace(/[，、,;]+$/, "") : grouped[i];
      if (cleaned) cues.push(cleaned);
    }
  }
  return cues;
}
