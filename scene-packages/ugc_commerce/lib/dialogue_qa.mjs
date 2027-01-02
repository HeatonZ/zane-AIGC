/**
 * native 原声口播 ASR 台词质检（纯函数、零外部依赖）。
 *
 * 通过 LCS 对齐剧本 token（英文单词 / 中文单字）与 ASR 转写 token，衡量：
 * - coverage：剧本被覆盖比例 matched / scriptTokenCount
 * - extraRatio：ASR 多出的未匹配 token 比例 (asrTokenCount - matched) / max(1, asrTokenCount)
 * - maxInsertionRun：相邻匹配之间连续未匹配 ASR token 的最大段长（捕捉幻觉长段乱语）
 */

export const DIALOGUE_QA_MIN_COVERAGE = 0.8;
export const DIALOGUE_QA_MAX_INSERTION_RUN = 3;
export const DIALOGUE_QA_MAX_EXTRA_RATIO = 0.25;
export const DIALOGUE_QA_MAX_TOKENS = 1500;
/** 整段重复判定：连续未匹配 ASR token 达到剧本 token 数的这一比例即判整段重复。 */
export const DIALOGUE_QA_WHOLE_REPEAT_RUN_RATIO = 0.5;

/**
 * 归一化并切分 token：小写、英文按单词、中文（CJK 统一表意文字）按单字。
 */
export function tokenizeDialogue(text, maxTokens = DIALOGUE_QA_MAX_TOKENS) {
  const raw = String(text || "").toLowerCase();
  const matches = raw.match(/[a-z0-9]+(?:['’][a-z]+)*|[㐀-鿿豈-﫿]/g) || [];
  const tokens = matches
    .map((t) => t.replace(/[’]/g, "'"))
    .filter(Boolean);
  return tokens.length > maxTokens ? tokens.slice(0, maxTokens) : tokens;
}

function lcsBacktrack(a, b) {
  const n = a.length;
  const m = b.length;
  const width = m + 1;
  const dp = new Uint32Array((n + 1) * width);
  for (let i = n - 1; i >= 0; i -= 1) {
    for (let j = m - 1; j >= 0; j -= 1) {
      const idx = i * width + j;
      if (a[i] === b[j]) {
        dp[idx] = dp[(i + 1) * width + (j + 1)] + 1;
      } else {
        dp[idx] = Math.max(dp[(i + 1) * width + j], dp[i * width + (j + 1)]);
      }
    }
  }

  const scriptIdx = new Int32Array(n + 1).fill(-1);
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) {
      scriptIdx[i] = j;
      i += 1;
      j += 1;
    } else if (dp[(i + 1) * width + j] >= dp[i * width + (j + 1)]) {
      i += 1;
    } else {
      j += 1;
    }
  }

  let matched = 0;
  const missing = [];
  const matchedPositions = [];
  for (let si = 0; si < n; si += 1) {
    const ai = scriptIdx[si];
    if (ai >= 0) {
      matched += 1;
      matchedPositions.push(ai);
    } else if (missing.length < 16) {
      missing.push(a[si]);
    }
  }

  let maxInsertionRun = 0;
  let prevPos = -1;
  for (const pos of matchedPositions) {
    const gap = pos - prevPos - 1;
    if (gap > maxInsertionRun) maxInsertionRun = gap;
    prevPos = pos;
  }
  const tailGap = m - 1 - prevPos;
  if (tailGap > maxInsertionRun) maxInsertionRun = tailGap;

  // 收集插入样例：不在 LCS 匹配位置上的 ASR token（按原顺序前若干）
  const isMatchedAsr = new Uint8Array(m);
  for (const pos of matchedPositions) isMatchedAsr[pos] = 1;
  const extra = [];
  for (let bj = 0; bj < m && extra.length < 16; bj += 1) {
    if (!isMatchedAsr[bj]) extra.push(b[bj]);
  }
  return { matched, maxInsertionRun, missing, extra };
}

/**
 * 评估一次 ASR 转写相对剧本台词是否合格。
 */
export function evaluateDialogue(scriptText, transcriptText, thresholds = {}) {
  const minCoverage = Number.isFinite(Number(thresholds.minCoverage))
    ? Number(thresholds.minCoverage)
    : DIALOGUE_QA_MIN_COVERAGE;
  const maxInsertionRunLimit = Number.isFinite(Number(thresholds.maxInsertionRun))
    ? Number(thresholds.maxInsertionRun)
    : DIALOGUE_QA_MAX_INSERTION_RUN;
  const maxExtraRatio = Number.isFinite(Number(thresholds.maxExtraRatio))
    ? Number(thresholds.maxExtraRatio)
    : DIALOGUE_QA_MAX_EXTRA_RATIO;

  const scriptTokens = tokenizeDialogue(scriptText);
  const asrTokens = tokenizeDialogue(transcriptText);
  const scriptTokenCount = scriptTokens.length;
  const asrTokenCount = asrTokens.length;
  const { matched, maxInsertionRun, missing, extra } = lcsBacktrack(scriptTokens, asrTokens);
  const coverage = scriptTokenCount > 0
    ? Math.round((matched / scriptTokenCount) * 10000) / 10000
    : 0;
  const extraRatio = Math.round(((asrTokenCount - matched) / Math.max(1, asrTokenCount)) * 10000) / 10000;
  // 整段重复（whole_repeat）：主判据是插入段长度达到剧本 token 数的一半。
  // 生产 run f2595377：剧本 57 token、asr 约 121 token，maxInsertionRun 63 —— 台词被完整说了两遍，
  // 这种情况必须直接判失败，不允许当作「轻微超出阈值」择优交付。
  const wholeRepeatRunThreshold = Math.ceil(scriptTokenCount * DIALOGUE_QA_WHOLE_REPEAT_RUN_RATIO);
  const wholeRepeat = scriptTokenCount > 0 &&
    maxInsertionRun >= wholeRepeatRunThreshold &&
    maxInsertionRun > maxInsertionRunLimit;
  const passed = scriptTokenCount > 0 &&
    !wholeRepeat &&
    coverage >= minCoverage &&
    maxInsertionRun <= maxInsertionRunLimit &&
    extraRatio <= maxExtraRatio;

  return {
    passed,
    wholeRepeat,
    coverage,
    extraRatio,
    maxInsertionRun,
    scriptTokenCount,
    asrTokenCount,
    missingSample: missing.slice(0, 16).join(" "),
    extraSample: extra.slice(0, 16).join(" "),
  };
}

function valueToTranscriptText(value) {
  if (typeof value === "string") return value.trim();
  if (value && typeof value === "object" && typeof value.text === "string") {
    return value.text.trim();
  }
  return "";
}

/**
 * 兼容提取 video_audio_review 场景的转写文本：
 * 优先 key === "transcribe"（value 为字符串或 value.text），其次 key === "text"（value 字符串），
 * 再兜底任意 value.text 字符串。取不到非空文本返回 null。
 */
export function extractTranscriptText(outputs) {
  if (!Array.isArray(outputs)) return null;
  for (const item of outputs) {
    if (item?.key === "transcribe") {
      const txt = valueToTranscriptText(item.value);
      if (txt) return txt;
    }
  }
  for (const item of outputs) {
    if (item?.key === "text" && typeof item.value === "string" && item.value.trim()) {
      return item.value.trim();
    }
  }
  for (const item of outputs) {
    if (item?.value && typeof item.value === "object" && typeof item.value.text === "string" && item.value.text.trim()) {
      return item.value.text.trim();
    }
  }
  return null;
}
