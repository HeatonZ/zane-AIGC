/**
 * 故事分镜工坊工程与口播体检模块（v3.11.0）：
 * 仅保留客观的工程与口播适配检查（空文案、剧本冒号对白、字幕行长、分镜密度、预计时长），
 * 不做剧情内容评审、赛道套路约束或硬门禁拦截，创作自由度完全交给调用方 Agent。
 */

export const STORY_TRACKS = {
  suspense_twist: { id: "suspense_twist", label: "悬疑反转", recommendedStylePreset: "冷峻悬疑纪实" },
  modern_fable: { id: "modern_fable", label: "现代寓言", recommendedStylePreset: "电影级叙事分镜" },
  hidden_history: { id: "hidden_history", label: "历史切片", recommendedStylePreset: "历史评书厚涂" },
  counter_intuitive: { id: "counter_intuitive", label: "认知拆解", recommendedStylePreset: "都市情感胶片" },
  silver_wisdom: { id: "silver_wisdom", label: "现实故事", recommendedStylePreset: "年代写实电影" },
  warm_chronicle: { id: "warm_chronicle", label: "温情纪实", recommendedStylePreset: "温情绘本电影感" },
  freeform: { id: "freeform", label: "自由创作", recommendedStylePreset: "电影级叙事分镜" },
};

const TRACK_ALIAS_MAP = new Map([
  ["suspense_twist", "suspense_twist"],
  ["人性微悬疑", "suspense_twist"],
  ["悬疑反转", "suspense_twist"],
  ["人性微悬疑 / 反转故事", "suspense_twist"],
  ["modern_fable", "modern_fable"],
  ["现代暗黑寓言", "modern_fable"],
  ["暗黑寓言", "modern_fable"],
  ["现代寓言", "modern_fable"],
  ["hidden_history", "hidden_history"],
  ["冷门真实历史", "hidden_history"],
  ["真实历史", "hidden_history"],
  ["冷门真实历史 / 人物切片", "hidden_history"],
  ["历史切片", "hidden_history"],
  ["counter_intuitive", "counter_intuitive"],
  ["反常识认知拆解", "counter_intuitive"],
  ["反常识", "counter_intuitive"],
  ["认知拆解", "counter_intuitive"],
  ["silver_wisdom", "silver_wisdom"],
  ["中老年现实反转", "silver_wisdom"],
  ["晚年清醒", "silver_wisdom"],
  ["中老年现实反转 / 晚年清醒", "silver_wisdom"],
  ["现实故事", "silver_wisdom"],
  ["warm_chronicle", "warm_chronicle"],
  ["温情纪实", "warm_chronicle"],
  ["克制人间", "warm_chronicle"],
  ["温情纪实 / 克制人间", "warm_chronicle"],
  ["freeform", "freeform"],
  ["自由创作", "freeform"],
]);

const SCRIPT_COLON_QUOTED_REGEX = /^([\u4e00-\u9fa5]{1,5})(?:[（(][^）)\n]{1,10}[）)])?[：:]\s*[「『“"']/;
const SCRIPT_COLON_STAGE_REGEX = /^([\u4e00-\u9fa5]{1,5})[（(][^）)\n]{1,10}[）)][：:]\s*\S/;
const SPEECH_VERB_TAIL_REGEX = /(?:说|道|问|喊|叫|骂|笑|叹|哼|回|答|催|怒|吼|嘀咕|插话|冷笑|追问|反问|提醒|补充|开口|出声|打断|发话|摆手|抬头|低声|大声|轻声|高声|厉声|冷声|笑道|说道|问道|喊道|喝道)$/;

export function isScriptColonDialogueLine(line) {
  const s = String(line ?? "").trim();
  if (!s) return false;
  if (SCRIPT_COLON_STAGE_REGEX.test(s)) return true;
  const m = s.match(SCRIPT_COLON_QUOTED_REGEX);
  if (!m) return false;
  const speaker = m[1] || "";
  if (SPEECH_VERB_TAIL_REGEX.test(speaker)) return false;
  return true;
}

export function resolveStoryTrack(rawTrack) {
  const key = String(rawTrack ?? "").trim();
  if (!key) return STORY_TRACKS.freeform;
  const normalized = TRACK_ALIAS_MAP.get(key) || TRACK_ALIAS_MAP.get(key.toLowerCase());
  return STORY_TRACKS[normalized] || STORY_TRACKS.freeform;
}

export function normalizeNarrativeGate(rawGate, fallback = "off") {
  const s = String(rawGate ?? "").trim().toLowerCase();
  if (s === "off") return "off";
  if (s === "warn" || s === "strict") return "warn";
  return fallback === "warn" ? "warn" : "off";
}

/**
 * 纯工程与口播体检（不评判剧情好坏，不阻断创作）：
 * - 检查文案非空、剧本式冒号对白（单人 TTS 朗读易割裂）、平均字幕行长、静帧停留时长与预计总时长。
 */
export function evaluateStoryCraft({
  story = "",
  storyLines = [],
  storyTrack = "",
  frameCount = 0,
} = {}) {
  const track = resolveStoryTrack(storyTrack);
  const fullText = String(story ?? "").trim();
  const lines = Array.isArray(storyLines) && storyLines.length
    ? storyLines.map((s) => String(s ?? "").trim()).filter(Boolean)
    : fullText
      ? fullText
          .replace(/\r\n/g, "\n")
          .replace(/\r/g, "\n")
          .split("\n")
          .flatMap((line) => line.split(/(?<=[。！？；!?])/))
          .map((s) => s.trim())
          .filter(Boolean)
      : [];

  const charCount = fullText.replace(/\s+/g, "").length;
  const lineCount = lines.length;
  const avgLineChars = lineCount > 0 ? Number((charCount / lineCount).toFixed(1)) : 0;
  const estSeconds = charCount > 0 ? Math.max(1, Math.round(charCount / 3.2)) : 0;
  const effectiveFrames = Math.max(1, Number(frameCount) || lineCount || 1);
  const estSecondsPerFrame = estSeconds > 0 ? Number((estSeconds / effectiveFrames).toFixed(1)) : 0;
  const scriptColonLines = lines.filter((line) => isScriptColonDialogueLine(line));
  const scriptColonLineCount = scriptColonLines.length;

  let score = 100;
  const issues = [];

  if (charCount === 0) {
    score = 0;
    issues.push({
      code: "EMPTY_STORY",
      severity: "error",
      message: "故事文案为空。",
      suggestion: "请传入非空旁白文本。",
    });
  }

  if (scriptColonLineCount >= 2) {
    score -= 15;
    issues.push({
      code: "SCRIPT_COLON_DIALOGUE",
      severity: "warn",
      message: `检测到 ${scriptColonLineCount} 句剧本式「角色名：台词」格式（如「${scriptColonLines[0].slice(0, 20)}」），单人 TTS 旁白朗读可能生硬。`,
      suggestion: "若希望单人旁白流畅朗读，可将冒号对话改写为自然叙述句。",
    });
  }

  if (estSeconds > 180) {
    score -= 10;
    issues.push({
      code: "STORY_TOO_LONG",
      severity: "warn",
      message: `正文共 ${charCount} 字，预计口播时长约 ${estSeconds} 秒（超过 3 分钟参考范围）。`,
      suggestion: "若需控制单集在 3 分钟内，可精简文案或拆分为多篇；如需长篇可忽略此提示。",
    });
  }

  if (charCount >= 120 && avgLineChars > 28) {
    score -= 8;
    issues.push({
      code: "SUMMARY_STYLE_LINES",
      severity: "warn",
      message: `平均每句 ${avgLineChars} 字，单条字幕较长，移动端阅读可能偏密。`,
      suggestion: "建议按 12–24 字/句适度断句以提升字幕可读性。",
    });
  }

  if (charCount >= 120 && estSecondsPerFrame > 9.5) {
    score -= 8;
    issues.push({
      code: "LOW_FRAME_DENSITY",
      severity: "warn",
      message: `当前 ${effectiveFrames} 张分镜图，平均每镜预计停留 ${estSecondsPerFrame} 秒。`,
      suggestion: `若希望画面节奏更紧凑，可增加分镜数量（约 ${Math.max(effectiveFrames + 1, Math.round(estSeconds / 6.5))} 张）。`,
    });
  }

  score = Math.max(0, Math.min(100, score));
  const blockingCount = issues.filter((it) => it.severity === "error").length;
  const passed = blockingCount === 0;
  const grade = !passed ? "C" : score >= 90 ? "A" : score >= 75 ? "B" : "C";

  return {
    score,
    grade,
    passed,
    track: {
      id: track.id,
      label: track.label,
      recommendedStylePreset: track.recommendedStylePreset,
    },
    metrics: {
      scriptColonLineCount,
    },
    blockingCount,
    pacing: {
      charCount,
      lineCount,
      avgLineChars,
      estSeconds,
      frameCount: effectiveFrames,
      estSecondsPerFrame,
    },
    issues,
  };
}
