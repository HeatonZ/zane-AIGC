/**
 * 故事工坊语义级「剧情逻辑与常识质检」调用器与结果归一化/合并模块（v3.6.0）。
 *
 * 复用平台底层已发布的 `story_logic_review` 场景（可选执行器 `story_review`）：
 * - 专查纯正则质检看不见的硬伤：物理/生活常识错误、反派降智、赌注未兑现、
 *   因果时间线断裂、金句缺铺垫、无文字场景过度依赖文字编号铁证、违反额外约束。
 * - fail-closed：只要 defects 中存在任意 severity === "blocker"，强制 passed = false。
 * - 优雅降级：测试或未发布环境下若未绑定 story_review，或调用/解析失败，
 *   记录告警日志并跳过，不中断旧流程。
 */
import { runBoundScene } from "./sdk.mjs";
import { normalizeBool } from "./state.mjs";

const VALID_SEVERITIES = new Set(["blocker", "major", "minor"]);

function parseJsonObject(raw) {
  if (!raw) return null;
  if (typeof raw === "object" && !Array.isArray(raw)) return raw;
  if (typeof raw !== "string") return null;
  const cleaned = raw
    .trim()
    .replace(/^```(?:json)?\s*/i, "")
    .replace(/\s*```$/i, "")
    .trim();
  if (!cleaned) return null;
  try {
    const parsed = JSON.parse(cleaned);
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

function clampScore(value, fallback = 0) {
  if (value === null || value === undefined || value === "") return fallback;
  const num = Number(value);
  if (!Number.isFinite(num)) return fallback;
  return Math.max(0, Math.min(100, Math.round(num)));
}

export function normalizeLogicReview(raw) {
  const obj = parseJsonObject(raw);
  if (!obj) return null;
  const inner = obj.review && typeof obj.review === "object" && !Array.isArray(obj.review)
    ? obj.review
    : obj;
  if (!inner || typeof inner !== "object" || Array.isArray(inner)) return null;
  if (!Array.isArray(inner.defects)) return null;

  const summary = String(inner.summary ?? "").trim();
  const score = clampScore(inner.score, -1);
  if (score < 0) return null;

  const defects = [];
  for (const item of inner.defects) {
    if (!item || typeof item !== "object" || Array.isArray(item)) continue;
    const rawSev = String(item.severity ?? "minor").trim().toLowerCase();
    const severity = VALID_SEVERITIES.has(rawSev) ? rawSev : "minor";
    const category = String(item.category ?? item.type ?? "logic").trim() || "logic";
    const rawEvidence = item.evidence;
    const evidence = Array.isArray(rawEvidence)
      ? rawEvidence.map((e) => String(e ?? "").trim()).filter(Boolean).join(" / ")
      : String(rawEvidence ?? "").trim();
    const detail = String(item.detail ?? item.finding ?? item.message ?? "").trim();
    const fix = String(item.fix ?? item.suggestion ?? item.remediation ?? "").trim();
    // 极致 fail-closed：非 blocker 无内容可跳过，blocker 即使 detail/evidence 为空也必须保留
    if (!detail && !evidence && severity !== "blocker") continue;
    defects.push({ severity, category, evidence, detail, fix });
  }

  const blockerCount = defects.filter((d) => d.severity === "blocker").length;
  const majorCount = defects.filter((d) => d.severity === "major").length;
  const minorCount = defects.filter((d) => d.severity === "minor").length;
  // fail-closed：只要存在任意 blocker，无条件判定未通过，忽略模型可能误报的 passed: true
  const rawPassed = typeof inner.passed === "boolean" ? inner.passed : blockerCount === 0;
  const passed = blockerCount > 0 ? false : rawPassed;
  const rewriteBrief = passed ? "" : String(inner.rewrite_brief ?? "").trim();

  const factAudit = {};
  if (inner.fact_audit && typeof inner.fact_audit === "object" && !Array.isArray(inner.fact_audit)) {
    for (const [k, v] of Object.entries(inner.fact_audit)) {
      if (v !== undefined && v !== null) {
        factAudit[k] = String(v).trim();
      }
    }
  }

  return {
    passed,
    score,
    summary,
    defects,
    blockerCount,
    majorCount,
    minorCount,
    rewrite_brief: rewriteBrief,
    fact_audit: factAudit,
  };
}

function hasBoundScene(framework, sceneKey) {
  try {
    const list = framework?.scenes?.list?.();
    if (!Array.isArray(list)) return false;
    return list.some((item) => item && (item.key === sceneKey || item === sceneKey));
  } catch {
    return false;
  }
}

export async function runStoryLogicReview({
  framework,
  series = "",
  episodeNo = "",
  title = "",
  story = "",
  storyLines = [],
  hookLine = "",
  twistOrInsight = "",
  payoffLine = "",
  takeaway = "",
  storyTrack = "",
  constraints = "",
  seriesBible = "",
  symbolicPropMode = false,
  log,
} = {}) {
  const fullStory = String(story ?? "").trim()
    || (Array.isArray(storyLines) ? storyLines.join("\n").trim() : "");
  if (!fullStory) {
    return { ok: false, skipped: true, reason: "empty_story", review: null, runId: null };
  }

  if (!hasBoundScene(framework, "story_review")) {
    log?.("warn", "未绑定 story_review 场景，跳过剧情逻辑与常识审查（降级继续）", { series, episodeNo });
    return { ok: false, skipped: true, reason: "story_review_scene_unavailable", review: null, runId: null };
  }

  const briefParts = [];
  if (String(hookLine ?? "").trim()) briefParts.push(`hook_line: ${String(hookLine).trim()}`);
  if (String(twistOrInsight ?? "").trim()) briefParts.push(`twist_or_insight: ${String(twistOrInsight).trim()}`);
  if (String(payoffLine ?? "").trim()) briefParts.push(`payoff_line: ${String(payoffLine).trim()}`);
  if (String(takeaway ?? "").trim()) briefParts.push(`takeaway: ${String(takeaway).trim()}`);

  const inputValues = {
    story: fullStory,
    title: String(title ?? "").trim(),
    story_track: String(storyTrack ?? "freeform").trim() || "freeform",
    brief: briefParts.join("\n"),
    constraints: String(constraints ?? "").trim(),
    series_bible: String(seriesBible ?? "").trim(),
    symbolic_prop_mode: normalizeBool(symbolicPropMode, false) ? "true" : "false",
  };

  try {
    const res = await runBoundScene(framework, {
      scene: "story_review",
      inputValues,
      title: `${series ? `${series} ` : ""}${episodeNo ? `#${episodeNo} ` : ""}剧情逻辑审稿`,
      log,
    });
    const rawReview = res.get("review");
    const review = normalizeLogicReview(rawReview);
    if (!review) {
      log?.("warn", "story_review 返回格式无效，跳过逻辑审稿结果（降级继续）", {
        series,
        episodeNo,
        sceneRunId: res.runId,
      });
      return {
        ok: false,
        skipped: true,
        reason: "invalid_logic_review_output",
        review: null,
        runId: res.runId || null,
      };
    }
    return {
      ok: true,
      skipped: false,
      reason: "",
      review,
      runId: res.runId || null,
    };
  } catch (error) {
    const reason = String(error?.message ?? error ?? "story_review_failed").slice(0, 240);
    log?.("warn", "story_review 执行失败，已降级跳过", { series, episodeNo, reason });
    return { ok: false, skipped: true, reason, review: null, runId: null };
  }
}

export function mergeLogicReviewIntoAudit(baseAudit, reviewResult) {
  if (!baseAudit || typeof baseAudit !== "object") return baseAudit;
  if (!reviewResult || !reviewResult.ok || !reviewResult.review) {
    return {
      ...baseAudit,
      logicReview: reviewResult
        ? {
            skipped: true,
            reason: reviewResult.reason || "story_review_skipped",
            runId: reviewResult.runId || null,
          }
        : null,
    };
  }

  const review = reviewResult.review;
  const nextIssues = Array.isArray(baseAudit.issues) ? [...baseAudit.issues] : [];
  let penalty = 0;

  for (const defect of review.defects || []) {
    if (defect.severity === "minor") continue;
    const isBlocker = defect.severity === "blocker";
    penalty += isBlocker ? 20 : 8;
    const cat = String(defect.category || "logic")
      .toUpperCase()
      .replace(/[^A-Z0-9_]/g, "_")
      .slice(0, 40) || "LOGIC";
    const evidenceText = defect.evidence ? `（原文：「${defect.evidence.slice(0, 60)}」）` : "";
    nextIssues.push({
      code: `LOGIC_${cat}`,
      severity: isBlocker ? "error" : "warn",
      source: "story_logic_review",
      evidence: defect.evidence || "",
      message: `${defect.detail || "剧情存在逻辑硬伤"}${evidenceText}`,
      suggestion: defect.fix || review.rewrite_brief || "请修复该逻辑/常识漏洞后重新提交。",
    });
  }

  const baseScore = Number.isFinite(Number(baseAudit.score)) ? Number(baseAudit.score) : 100;
  const score = Math.max(0, Math.min(100, baseScore - penalty));
  const blockingCount = nextIssues.filter((it) => it.severity === "error").length;
  const passed = score >= 70 && blockingCount === 0 && review.passed !== false;
  const rawGrade = score >= 88 ? "S" : score >= 78 ? "A" : score >= 70 ? "B" : "C";
  const grade = passed ? rawGrade : "C";

  return {
    ...baseAudit,
    score,
    grade,
    passed,
    blockingCount,
    issues: nextIssues,
    logicReview: {
      skipped: false,
      runId: reviewResult.runId || null,
      passed: review.passed,
      score: review.score,
      summary: review.summary,
      blockerCount: review.blockerCount,
      majorCount: review.majorCount,
      minorCount: review.minorCount,
      rewrite_brief: review.rewrite_brief,
      defects: review.defects,
    },
  };
}
