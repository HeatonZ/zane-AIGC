/**
 * 短剧工坊分片状态账本（基于 framework.store 乐观锁）。
 *
 * 文档分片策略：
 * - episode-state：轻量总览投影（兼容多轮工作台 stateSummary 与旧读法，控制在几十 KB 内）。
 * - series:<series>：剧集级档案（世界观圣经、画风、系列分集大纲、跨集继承的定妆资产与音色）。
 * - episode:<series>#<epNo>：单集详细档案（故事、策划、分镜结构、分段与 takes 历史）。
 */
import { parseEpisodeSeconds, parseTargetBeats, resolveFormatPreset } from "./format_standards.mjs";
import { hashStoreToken, assetRefIdentity, assetRefVersionKey, mergeAssetRefsWithOverride } from "./state_assets.mjs";
export { MAX_ASSET_VERSIONS, ASSET_TYPE_FIELD_MAP, getAssetFieldFromType, assetRefIdentity, assetRefVersionKey, deriveStableEntityId, toCompactAssetRef, archiveAssetVersions, findEntityHistory, extractAssetEntityKey, filterPropsForContext, auditEpisodeAssetCoverage, stripNegatedAssetMentions, extractExplicitlyNegatedText, resolveSegmentAssetBindings, mergeAssetRefsWithOverride } from "./state_assets.mjs";
export const CANONICAL_RATIO_MAP = {
  "1:1": "1:1 (Square)",
  "2:3": "2:3 (Portrait Photo)",
  "3:2": "3:2 (Photo)",
  "3:4": "3:4 (Portrait Standard)",
  "4:3": "4:3 (Standard)",
  "9:16": "9:16 (Portrait Widescreen)",
  "16:9": "16:9 (Widescreen)",
  "21:9": "21:9 (Ultrawide)",
};

export function normalizeRatioOption(value, fallback = "9:16 (Portrait Widescreen)") {
  const raw = String(value ?? "").trim();
  if (!raw) return fallback;
  const token = raw.split(/\s+/)[0];
  if (CANONICAL_RATIO_MAP[token]) return CANONICAL_RATIO_MAP[token];
  for (const [k, canonical] of Object.entries(CANONICAL_RATIO_MAP)) {
    if (raw.toLowerCase() === canonical.toLowerCase() || raw.startsWith(k + " ")) {
      return canonical;
    }
  }
  return raw;
}

export function normalizeMpOption(value, fallback = "0.98") {
  if (value === undefined || value === null || value === "") return fallback;
  const raw = String(value).trim();
  return raw || fallback;
}

export const SUMMARY_KEY = "episode-state";
const MAX_TAKES_PER_SEGMENT = 20;

export function safeId(value, label) {
  const text = String(value ?? "").trim();
  if (!text) throw new Error(label + "不能为空");
  if (text.length > 40) throw new Error(label + "最多 40 个字符");
  if (/[\\/\x00-\x1f:*?"<>|]/.test(text) || text.includes("..") || /^\./.test(text) || /\.$/.test(text)) {
    throw new Error(label + "里不能有斜杠、冒号、问号、星号、竖线、引号或连续的点");
  }
  return text;
}

export function episodeKey(series, episodeNo) {
  return series + " #" + episodeNo;
}

export function episodeLabel(series, episodeNo) {
  return series + " 第" + episodeNo + "集";
}

export function seriesStoreKey(series) {
  return "series_" + hashStoreToken(series);
}

export function episodeStoreKey(series, episodeNo) {
  return "ep_" + hashStoreToken(series + "\0" + episodeNo);
}

export async function loadDoc(framework, key, fallbackFactory) {
  const doc = await framework.store.get(key);
  const value = doc && doc.value && typeof doc.value === "object"
    ? structuredClone(doc.value)
    : fallbackFactory();
  return { doc, value, revision: doc?.revision ?? 0 };
}

export async function updateDoc(framework, key, fallbackFactory, mutate, log) {
  for (let attempt = 0; attempt < 3; attempt++) {
    const { value, revision } = await loadDoc(framework, key, fallbackFactory);
    const result = await mutate(value, revision);
    if (typeof key === "string" && key.startsWith("ep_") && value && typeof value === "object") {
      compactEpisodeSegmentsInPlace(value);
    }
    try {
      await framework.store.set(key, value, { expectedRevision: revision });
      return { value, result };
    } catch (error) {
      const conflict = /CONFLICT|409|已被修改/.test(String(error && error.message ? error.message : error));
      if (!conflict || attempt === 2) throw error;
      log?.("warn", "账本写入遇到并发冲突，重读最新 revision 后重试", { key, attempt: attempt + 1 });
    }
  }
  throw new Error("账本写入失败：" + key);
}

export function createEmptySummary() {
  return { schemaVersion: 3, seriesList: [], series: {}, episodes: {} };
}

export function createEmptySeries(series) {
  return {
    series,
    format_preset: "3d_manju",
    format_overrides: null,
    genre: "",
    style: "",
    director_style: "",
    director_treatment: "",
    custom_prompt: "",
    prompt_mode: "append",
    payoff_styles: "",
    ratio: "9:16 (Portrait Widescreen)",
    mp: "0.98",
    episode_seconds: null,
    target_beats: null,
    symbolic_prop_mode: true,
    character_masters: [],
    prop_assets: [],
    voice_reference_audio: [],
    generated_assets: [],
    createdAt: new Date().toISOString(),
  };
}

function compactSeriesRecord(sDoc) {
  return {
    series: sDoc.series,
    format_preset: sDoc.format_preset || "3d_manju",
    ...(sDoc.format_overrides ? { format_overrides: sDoc.format_overrides } : {}),
    series_bible: String(sDoc.series_bible || "").slice(0, 1200),
    style: sDoc.style || "",
    director_style: sDoc.director_style || "",
    director_treatment: String(sDoc.director_treatment || "").slice(0, 600),
    ...(sDoc.custom_prompt ? { custom_prompt: String(sDoc.custom_prompt).slice(0, 600) } : {}),
    ...(sDoc.prompt_mode && sDoc.prompt_mode !== "append" ? { prompt_mode: sDoc.prompt_mode } : {}),
    ratio: sDoc.ratio || "9:16 (Portrait Widescreen)",
    mp: sDoc.mp || "0.98",
    ...(sDoc.episode_seconds != null ? { episode_seconds: sDoc.episode_seconds } : {}),
    ...(sDoc.target_beats != null ? { target_beats: sDoc.target_beats } : {}),
    symbolic_prop_mode: sDoc.symbolic_prop_mode !== false,
    character_masters: Array.isArray(sDoc.character_masters) ? sDoc.character_masters : [],
    character_assets: Array.isArray(sDoc.character_assets) ? sDoc.character_assets : [],
    scene_assets: Array.isArray(sDoc.scene_assets) ? sDoc.scene_assets : [],
    prop_assets: Array.isArray(sDoc.prop_assets) ? sDoc.prop_assets : [],
    voice_reference_audio: Array.isArray(sDoc.voice_reference_audio) ? sDoc.voice_reference_audio : [],
    outlinesCount: Array.isArray(sDoc.outlines) ? sDoc.outlines.length : 0,
    createdAt: sDoc.createdAt || null,
    updatedAt: sDoc.updatedAt || new Date().toISOString(),
  };
}

/**
 * 将剧集级档案同步到轻量总览 episode-state（建剧/修改全局设定后立即可见，无需等建集）。
 */
export async function syncSeriesSummary(framework, seriesDoc, log) {
  await updateDoc(framework, SUMMARY_KEY, createEmptySummary, (summary) => {
    if (!summary.episodes || typeof summary.episodes !== "object") summary.episodes = {};
    if (!summary.series || typeof summary.series !== "object") summary.series = {};
    if (!Array.isArray(summary.seriesList)) summary.seriesList = [];
    if (seriesDoc.series && !summary.seriesList.includes(seriesDoc.series)) {
      summary.seriesList.push(seriesDoc.series);
    }
    summary.series[seriesDoc.series] = compactSeriesRecord(seriesDoc);
    summary.activeSeries = seriesDoc.series;
  }, log);
}

export function createEmptyEpisode(series, episodeNo) {
  return {
    schemaVersion: 3,
    key: episodeKey(series, episodeNo),
    series,
    episode_no: episodeNo,
    format_preset: "3d_manju",
    format_overrides: null,
    series_bible: "",
    bible: "",
    director_style: "",
    director_treatment: "",
    custom_prompt: "",
    prompt_mode: "",
    style_negative: "",
    ratio: "9:16 (Portrait Widescreen)",
    mp: "0.98",
    episode_seconds: null,
    target_beats: null,
    symbolic_prop_mode: true,
    plan: null,
    storyboard: null,
    segments: {},
    mergedAt: null,
    mergedFile: null,
    mergedSegments: [],
    createdAt: new Date().toISOString(),
  };
}

export function pruneTakes(takes, keepTakeId = null) {
  while (takes.length > MAX_TAKES_PER_SEGMENT) {
    const index = takes.findIndex(take => take.status === "completed" && (keepTakeId === null || take.takeId !== keepTakeId));
    if (index < 0) break;
    takes.splice(index, 1);
  }
}

const INTERNAL_NOISY_OUTPUT_KEYS = /^(size|mode|action|plan|skill|params|audio|request|parameters|meta|seed|frames)$/i;

export function sanitizeSegmentOutputs(outputs) {
  if (!Array.isArray(outputs) || !outputs.length) return [];
  const kept = [];
  for (const item of outputs) {
    if (!item || typeof item !== "object") continue;
    const keyName = String(item.key || "");
    if (INTERNAL_NOISY_OUTPUT_KEYS.test(keyName)) continue;
    if (item.type === "text" || typeof item.value === "string") {
      const text = String(item.value ?? "").trim();
      if (!text) continue;
      if (/^---\s*\r?\nname:/i.test(text)) continue;
      if ((text.startsWith("{") && text.endsWith("}")) || (text.startsWith("[") && text.endsWith("]"))) {
        if (text.length > 800) continue;
      }
      kept.push({ ...item, value: text.length > 4000 ? text.slice(0, 4000) : text });
    } else {
      kept.push(item);
    }
  }
  return kept;
}

export function compactEpisodeSegmentsInPlace(ep) {
  if (!ep || typeof ep !== "object" || !ep.segments || typeof ep.segments !== "object") return;
  for (const seg of Object.values(ep.segments)) {
    if (!seg || typeof seg !== "object") continue;
    if ("outputs" in seg) delete seg.outputs;
    if (Array.isArray(seg.takes)) {
      for (const take of seg.takes) {
        if (take && typeof take === "object" && Array.isArray(take.outputs)) {
          take.outputs = sanitizeSegmentOutputs(take.outputs);
        }
      }
    }
  }
}

export function snapshotTake(segmentRecord, take) {
  segmentRecord.activeTakeId = take.takeId;
  if (Array.isArray(take.outputs)) {
    take.outputs = sanitizeSegmentOutputs(take.outputs);
  }
  for (const field of ["status", "packageRunId", "sceneRunId", "files", "error", "wroteScript", "upscaledFile", "previewFrames", "lastFrame", "contactSheet", "openingSheet", "qc", "visualReview", "audioReview", "trim", "trimmedFile", "subClips", "productionRoute", "panelSplitMode", "audioMode", "audioReceipt", "dialogueFingerprint", "at"]) {
    if (take[field] !== undefined) segmentRecord[field] = take[field];
    else if (["upscaledFile", "previewFrames", "lastFrame", "contactSheet", "openingSheet", "qc", "visualReview", "audioReview", "trim", "trimmedFile", "subClips", "productionRoute", "panelSplitMode", "audioMode", "audioReceipt", "dialogueFingerprint"].includes(field)) delete segmentRecord[field];
  }
  if ("outputs" in segmentRecord) delete segmentRecord.outputs;
}
export function legacyTakes(record) {
  if (Array.isArray(record.takes)) return record.takes;
  if (!Array.isArray(record.files)) return [];
  return [{
    takeId: record.packageRunId || "legacy",
    at: record.at || record.startedAt || new Date(0).toISOString(),
    status: record.status || "completed",
    packageRunId: record.packageRunId,
    sceneRunId: record.sceneRunId,
    files: record.files,
    outputs: record.outputs || [],
    ...Object.fromEntries(["upscaledFile", "previewFrames", "lastFrame", "contactSheet", "openingSheet", "qc", "trim", "trimmedFile"]
      .filter(key => record[key] !== undefined).map(key => [key, record[key]])),
    error: record.error || null,
    wroteScript: Boolean(record.wroteScript),
  }];
}

export function takeEndEvidence(take) {
  if (take?.status !== "completed" || !take.lastFrame || take.trim || !Array.isArray(take.previewFrames)) return null;
  const ref = take.lastFrame;
  const match = take.previewFrames.find(frame => frame?.position === "end" && frame.ref
    && assetRefIdentity(frame.ref) === assetRefIdentity(ref)
    && (frame.ref.assetVersion ?? null) === (ref.assetVersion ?? null));
  return match ? { lastFrame: ref, exactEnd: match.exactEnd === true } : null;
}

export function resolvePreviousSegmentLastFrame(episodeDoc, currentSegment) {
  const segments = episodeDoc?.segments || {};
  const ordered = sortSegmentIds({ ...segments, [currentSegment]: { segment: currentSegment } });
  const prevSegment = ordered[ordered.indexOf(currentSegment) - 1];
  const prev = segments[prevSegment];
  if (!prevSegment || prev?.status !== "completed") return null;
  const from = /^s(\d+)$/i.exec(prevSegment), to = /^s(\d+)$/i.exec(currentSegment);
  if (from && to && Number(to[1]) !== Number(from[1]) + 1) return null;
  const active = Array.isArray(prev.takes) && prev.activeTakeId
    ? prev.takes.find(take => take.takeId === prev.activeTakeId) : prev;
  const evidence = takeEndEvidence(active);
  return evidence ? { prevSegment, ...evidence } : null;
}

export function sortSegmentIds(segmentsObj) {
  return Object.values(segmentsObj || {})
    .filter(s => s && typeof s.segment === "string")
    .sort((a, b) => a.segment.localeCompare(b.segment, "en", { numeric: true }))
    .map(s => s.segment);
}
const SUMMARY_SOFT_BUDGET_BYTES = 700_000;

function compactFileEntry(file) {
  if (!file || typeof file !== "object") return file;
  return {
    ...(file.url ? { url: file.url } : {}),
    ...(file.kind ? { kind: file.kind } : {}),
    ...(file.name ? { name: file.name } : {}),
    ...(file.size != null ? { size: file.size } : {}),
    ...(file.ref ? { ref: file.ref } : {}),
  };
}

function compactPreviewFrame(frame) {
  if (!frame || typeof frame !== "object") return frame;
  return {
    ...(frame.position ? { position: frame.position } : {}),
    ...(frame.timestampSec != null ? { timestampSec: frame.timestampSec } : {}),
    ...(frame.exactEnd === true ? { exactEnd: true } : {}),
    ...(frame.previewUrl ? { previewUrl: frame.previewUrl } : {}),
    ...(frame.ref ? { ref: frame.ref } : {}),
  };
}

function compactQcSummary(qc) {
  if (!qc || typeof qc !== "object") return null;
  return {
    passed: Boolean(qc.passed),
    warningCount: Number(qc.warningCount || 0),
    warnings: Array.isArray(qc.warnings) ? qc.warnings.slice(0, 5) : [],
    durationSec: qc.probe?.durationSec ?? null,
    clippingRisk: Boolean(qc.audio?.clippingRisk),
  };
}

export function compactVisualReview(vr) {
  if (!vr || typeof vr !== "object") return null;
  const allDefects = Array.isArray(vr.defects) ? vr.defects : [];
  const blockerCount = allDefects.filter((d) => String(d?.severity || "").toLowerCase() === "blocker").length;
  const defects = [
    ...allDefects.filter((d) => String(d?.severity || "").toLowerCase() === "blocker"),
    ...allDefects.filter((d) => String(d?.severity || "").toLowerCase() !== "blocker"),
  ].slice(0, 8);
  const rawScore = vr.score;
  const validScore = rawScore !== null && rawScore !== undefined && rawScore !== "" && typeof rawScore !== "boolean"
    && Number.isFinite(Number(rawScore));
  return {
    passed: vr.passed === true && blockerCount === 0,
    ...(validScore ? { score: Math.max(0, Math.min(100, Math.round(Number(rawScore)))) } : {}),
    ...(vr.summary ? { summary: String(vr.summary).slice(0, 400) } : {}),
    defectCount: allDefects.length,
    blockerCount,
    defects,
    ...(vr.suggestedDirectorNotes ? { suggestedDirectorNotes: String(vr.suggestedDirectorNotes).slice(0, 600) } : {}),
    ...(vr.sceneRunId ? { sceneRunId: vr.sceneRunId } : {}),
    ...(vr.at ? { at: vr.at } : {}),
  };
}

export function compactAudioReview(ar) {
  const base = compactVisualReview(ar);
  if (!base) return null;
  const cov = ar.dialogueCoverage;
  const hasCoverage = cov !== null && cov !== undefined && cov !== "" && typeof cov !== "boolean"
    && Number.isFinite(Number(cov));
  return {
    ...base,
    ...(hasCoverage ? { dialogueCoverage: Number(Number(cov).toFixed(2)) } : {}),
    voiceVerified: false,
    bgmVerified: false,
  };
}

function compactDirectorReview(rev) {
  if (!rev || typeof rev !== "object") return null;
  return {
    ...(rev.verdict ? { verdict: rev.verdict } : {}),
    ...(rev.director_notes ? { director_notes: String(rev.director_notes).slice(0, 400) } : {}),
    ...(rev.source ? { source: rev.source } : {}),
    pendingRetake: Boolean(rev.pendingRetake),
    ...(rev.consumedByTakeId ? { consumedByTakeId: rev.consumedByTakeId } : {}),
    ...(rev.takeId ? { takeId: rev.takeId } : {}),
    ...(rev.at ? { at: rev.at } : {}),
  };
}

function pruneSummaryToBudget(summary, activeKey = null) {
  if (!summary || typeof summary !== "object" || !summary.episodes || typeof summary.episodes !== "object") {
    return;
  }
  // 1) 顺手清理旧版遗留在历史分集中的大体积 outputs 字段
  for (const ep of Object.values(summary.episodes)) {
    if (!ep || typeof ep !== "object" || !ep.segments || typeof ep.segments !== "object") continue;
    for (const seg of Object.values(ep.segments)) {
      if (seg && typeof seg === "object" && "outputs" in seg) {
        delete seg.outputs;
      }
    }
  }
  const byteSize = () => Buffer.byteLength(JSON.stringify(summary), "utf8");
  if (byteSize() <= SUMMARY_SOFT_BUDGET_BYTES) return;

  // 2) 若仍超出软上限，按更新时间从旧到新将非当前活跃分集的 segments 明细归档精简（保留阶段状态与合片链接）
  const entries = Object.entries(summary.episodes)
    .filter(([k]) => k !== activeKey)
    .sort((a, b) => String(a[1]?.updatedAt || "").localeCompare(String(b[1]?.updatedAt || "")));
  for (const [, ep] of entries) {
    if (byteSize() <= SUMMARY_SOFT_BUDGET_BYTES) break;
    if (ep && typeof ep === "object" && ep.segments && Object.keys(ep.segments).length > 0) {
      ep.segments = {};
      ep.segmentsArchived = true;
    }
  }
}

export function computeStoryFingerprint(episodeDoc) {
  const text = String(
    episodeDoc?.script
      || episodeDoc?.plan?.storyboard_story
      || episodeDoc?.story?.downstream_story
      || episodeDoc?.idea
      || "",
  ).trim();
  if (!text) return "";
  return hashStoreToken(text);
}

export function resolveStoryReviewStatus(episodeDoc) {
  const review = episodeDoc?.story_review;
  const currentFp = computeStoryFingerprint(episodeDoc);
  if (!review || typeof review !== "object" || !review.verdict) {
    return {
      status: "pending",
      stale: false,
      verdict: null,
      score: null,
      level: null,
      failedCheckCount: 0,
      directorNotes: "",
      at: null,
    };
  }
  const verdict = String(review.verdict || "").toLowerCase();
  const storedFp = String(review.storyFingerprint || "");
  const stale = Boolean(verdict === "pass" && currentFp && storedFp && currentFp !== storedFp);
  const status = stale ? "stale" : (verdict === "pass" ? "passed" : "revise");
  return {
    status,
    stale,
    verdict,
    score: review.score ?? null,
    level: review.level || null,
    failedCheckCount: Number(review.failedCheckCount || 0),
    directorNotes: String(review.director_notes || ""),
    at: review.at || null,
  };
}

export function resolveSegmentReviewStatus(segRecord) {
  if (!segRecord || typeof segRecord !== "object") return "draft";
  const status = String(segRecord.status || "draft").toLowerCase();
  const rev = segRecord.director_review;
  const takeMatches = !segRecord.activeTakeId || !rev?.takeId || rev.takeId === segRecord.activeTakeId;
  if (rev && takeMatches && (rev.pendingRetake || rev.verdict === "retake")) return "retake";
  if (status === "completed") {
    if (rev?.verdict === "pass" && takeMatches) {
      if (rev.reviewScope === "agent_auto" || rev.humanAudioVerified === false) {
        return "agent_passed";
      }
      return "passed";
    }
    return "pending";
  }
  return status === "running" ? "running" : (status === "failed" ? "failed" : "draft");
}

export function resolveSegmentReviewBreakdown(segRecord) {
  const overall = resolveSegmentReviewStatus(segRecord);
  const rev = segRecord?.director_review;
  const takeMatches = !segRecord?.activeTakeId || !rev?.takeId || rev.takeId === segRecord.activeTakeId;
  const activeTake = Array.isArray(segRecord?.takes) && segRecord?.activeTakeId
    ? segRecord.takes.find((t) => t?.takeId === segRecord.activeTakeId)
    : null;
  const vr = activeTake?.visualReview || segRecord?.visualReview || segRecord?.visual_review || null;
  const ar = activeTake?.audioReview || segRecord?.audioReview || null;
  const autoStatus = (r) => {
    if (!r || typeof r !== "object") return "pending";
    if (r.ok === false) return "skipped";
    if (r.passed === true) return "passed";
    if (r.passed === false) return "failed";
    return "pending";
  };
  return {
    overall,
    autoVisual: autoStatus(vr),
    autoAudioAsr: autoStatus(ar),
    agentVerified: overall === "passed" || overall === "agent_passed",
    humanAudioVerified: overall === "passed",
    pendingHumanAudio: overall === "agent_passed",
    reviewScope: rev && takeMatches ? (rev.reviewScope || (rev.verdict === "pass" ? "full" : null)) : null,
  };
}

function compactStoryReview(review) {
  if (!review || typeof review !== "object") return null;
  return {
    verdict: review.verdict || null,
    score: review.score ?? null,
    level: review.level || null,
    failedCheckCount: Number(review.failedCheckCount || 0),
    director_notes: review.director_notes ? String(review.director_notes).slice(0, 300) : "",
    storyFingerprint: review.storyFingerprint || "",
    at: review.at || null,
  };
}

export async function syncSummary(framework, episodeDoc, log, seriesDoc = null) {
  const key = episodeDoc.key;
  const segments = sortSegmentIds(episodeDoc.segments);
  const compactSegments = {};
  for (const segId of segments) {
    const rec = episodeDoc.segments[segId];
    compactSegments[segId] = {
      segment: rec.segment,
      status: rec.status || "draft",
      activeTakeId: rec.activeTakeId || null,
      takes: Array.isArray(rec.takes)
        ? rec.takes.slice(-10).map(t => ({
            takeId: t.takeId,
            at: t.at || null,
            status: t.status || "completed",
            error: t.error ? String(t.error).slice(0, 200) : null,
            packageRunId: t.packageRunId || null,
          }))
        : [],
      sceneRunId: rec.sceneRunId || null,
      brief: typeof rec.brief === "string" ? rec.brief.slice(0, 240) : "",
      files: Array.isArray(rec.files) ? rec.files.map(compactFileEntry) : [],
      upscaledFile: rec.upscaledFile ? compactFileEntry(rec.upscaledFile) : null,
      trim: rec.trim || null,
      trimmedFile: rec.trimmedFile ? compactFileEntry(rec.trimmedFile) : null,
      previewFrames: Array.isArray(rec.previewFrames) ? rec.previewFrames.slice(0, 6).map(compactPreviewFrame) : [],
      lastFrame: rec.lastFrame || null,
      contactSheet: rec.contactSheet ? { ref: rec.contactSheet.ref || null, previewUrl: rec.contactSheet.previewUrl || null } : null,
      openingSheet: rec.openingSheet ? { ref: rec.openingSheet.ref || null, previewUrl: rec.openingSheet.previewUrl || null } : null,
      qc: compactQcSummary(rec.qc),
      visualReview: compactVisualReview(rec.visualReview || rec.visual_review),
      audioReview: compactAudioReview(rec.audioReview),
      storyboard_image: rec.storyboard_image || null,
      keyframe_image: rec.keyframe_image || null,
      director_review: compactDirectorReview(rec.director_review),
      reviewStatus: resolveSegmentReviewStatus(rec),
      target_seconds: rec.target_seconds ?? null,
      error: rec.error ? String(rec.error).slice(0, 300) : null,
      at: rec.at || null,
    };
  }
  const storyReviewState = resolveStoryReviewStatus(episodeDoc);
  const stages = {
    story: Boolean(episodeDoc.story || episodeDoc.script || episodeDoc.idea),
    storyReviewed: storyReviewState.status === "passed",
    plan: Boolean(episodeDoc.plan),
    assets: Boolean(
      episodeDoc.visual_assets
      || (Array.isArray(episodeDoc.character_assets) && episodeDoc.character_assets.length > 0)
      || (Array.isArray(episodeDoc.scene_assets) && episodeDoc.scene_assets.length > 0)
    ),
    storyboard: Boolean(episodeDoc.storyboard),
    segmentsTotal: segments.length,
    segmentsCompleted: segments.filter(id => episodeDoc.segments[id]?.status === "completed").length,
    segmentsReviewed: segments.filter(id => resolveSegmentReviewStatus(episodeDoc.segments[id]) === "passed").length,
    merged: Boolean(episodeDoc.mergedAt),
  };

  await updateDoc(framework, SUMMARY_KEY, createEmptySummary, (summary) => {
    if (!summary.episodes || typeof summary.episodes !== "object") summary.episodes = {};
    if (!summary.series || typeof summary.series !== "object") summary.series = {};
    if (!Array.isArray(summary.seriesList)) summary.seriesList = [];
    if (episodeDoc.series && !summary.seriesList.includes(episodeDoc.series)) {
      summary.seriesList.push(episodeDoc.series);
    }
    if (seriesDoc && seriesDoc.series) {
      summary.series[seriesDoc.series] = compactSeriesRecord(seriesDoc);
    } else if (episodeDoc.series && !summary.series[episodeDoc.series]) {
      summary.series[episodeDoc.series] = compactSeriesRecord({
        series: episodeDoc.series,
        series_bible: episodeDoc.series_bible || episodeDoc.bible || "",
        genre: episodeDoc.genre || "",
        style: episodeDoc.style || "",
        ratio: episodeDoc.ratio,
        mp: episodeDoc.mp,
        character_assets: episodeDoc.character_assets || [],
        scene_assets: episodeDoc.scene_assets || [],
        prop_assets: episodeDoc.prop_assets || [],
        voice_reference_audio: episodeDoc.voice_reference_audio || [],
        createdAt: episodeDoc.createdAt,
      });
    }
    summary.episodes[key] = {
      key,
      label: episodeDoc.label,
      series: episodeDoc.series,
      episode_no: episodeDoc.episode_no,
      format_preset: episodeDoc.format_preset || "3d_manju",
      ...(episodeDoc.format_overrides ? { format_overrides: episodeDoc.format_overrides } : {}),
      genre: episodeDoc.genre || "",
      director_style: episodeDoc.director_style || "",
      director_treatment: String(episodeDoc.director_treatment || "").slice(0, 600),
      series_bible: (episodeDoc.series_bible || episodeDoc.bible || "").slice(0, 1200),
      idea: typeof episodeDoc.idea === "string" ? episodeDoc.idea.slice(0, 400) : "",
      ratio: episodeDoc.ratio,
      mp: episodeDoc.mp,
      ...(episodeDoc.episode_seconds != null ? { episode_seconds: episodeDoc.episode_seconds } : {}),
      ...(episodeDoc.target_beats != null ? { target_beats: episodeDoc.target_beats } : {}),
      symbolic_prop_mode: episodeDoc.symbolic_prop_mode !== false,
      character_assets: Array.isArray(episodeDoc.character_assets) ? episodeDoc.character_assets : [],
      scene_assets: Array.isArray(episodeDoc.scene_assets) ? episodeDoc.scene_assets : [],
      prop_assets: Array.isArray(episodeDoc.prop_assets) ? episodeDoc.prop_assets : [],
      voice_reference_audio: Array.isArray(episodeDoc.voice_reference_audio) ? episodeDoc.voice_reference_audio : [],
      stages,
      story_review: compactStoryReview(episodeDoc.story_review),
      segments: compactSegments,
      mergedAt: episodeDoc.mergedAt || null,
      mergedFile: episodeDoc.mergedFile || null,
      mergedSegments: episodeDoc.mergedSegments || [],
      updatedAt: new Date().toISOString(),
    };
    summary.activeSeries = episodeDoc.series;
    summary.activeEpisode = key;
    summary.activeEpisodeLabel = episodeDoc.label;
    summary.segments = segments;
    summary.stages = stages;
    summary.mergedAt = episodeDoc.mergedAt || null;
    pruneSummaryToBudget(summary, key);
  }, log);
}

export async function removeEpisodeFromSummary(framework, key, series, log) {
  let remainingEpisodesCount = 0;
  let nextActiveEpisode = null;
  await updateDoc(framework, SUMMARY_KEY, createEmptySummary, (summary) => {
    if (!summary.episodes || typeof summary.episodes !== "object") summary.episodes = {};
    if (key in summary.episodes) {
      delete summary.episodes[key];
    }
    const allEntries = Object.entries(summary.episodes);
    remainingEpisodesCount = allEntries.length;
    if (summary.activeEpisode === key) {
      const sameSeries = allEntries
        .filter(([, ep]) => ep && ep.series === series)
        .sort((a, b) => String(b[1]?.updatedAt || "").localeCompare(String(a[1]?.updatedAt || "")));
      const fallback = sameSeries[0]
        || allEntries.sort((a, b) => String(b[1]?.updatedAt || "").localeCompare(String(a[1]?.updatedAt || "")))[0]
        || null;
      if (fallback) {
        const [nextKey, nextEp] = fallback;
        summary.activeEpisode = nextKey;
        summary.activeEpisodeLabel = nextEp?.label || nextKey;
        summary.activeSeries = nextEp?.series || series;
        summary.segments = nextEp?.segments ? Object.keys(nextEp.segments) : [];
        summary.stages = nextEp?.stages || {};
        summary.mergedAt = nextEp?.mergedAt || null;
        nextActiveEpisode = nextKey;
      } else {
        summary.activeEpisode = null;
        summary.activeEpisodeLabel = null;
        summary.segments = [];
        summary.stages = {};
        summary.mergedAt = null;
        nextActiveEpisode = null;
      }
    } else {
      nextActiveEpisode = summary.activeEpisode || null;
    }
  }, log);
  return { remainingEpisodesCount, activeEpisode: nextActiveEpisode };
}

export async function removeSeriesFromSummary(framework, series, log) {
  const deletedEpisodes = [];
  let remainingSeriesCount = 0;
  let remainingEpisodesCount = 0;
  let nextActiveSeries = null;
  let nextActiveEpisode = null;
  await updateDoc(framework, SUMMARY_KEY, createEmptySummary, (summary) => {
    if (summary.series && typeof summary.series === "object" && series in summary.series) {
      delete summary.series[series];
    }
    if (Array.isArray(summary.seriesList)) {
      summary.seriesList = summary.seriesList.filter((name) => name !== series);
    }
    if (!summary.episodes || typeof summary.episodes !== "object") summary.episodes = {};
    const prefix = `${series} #`;
    for (const [k, ep] of Object.entries(summary.episodes)) {
      if ((ep && ep.series === series) || k.startsWith(prefix)) {
        const epNo = ep?.episode_no ?? ep?.episodeNo ?? (k.startsWith(prefix) ? k.slice(prefix.length).trim() : "");
        deletedEpisodes.push({ key: k, episodeNo: String(epNo || "").trim() });
        delete summary.episodes[k];
      }
    }
    const allEntries = Object.entries(summary.episodes);
    remainingEpisodesCount = allEntries.length;
    const seriesKeys = summary.series && typeof summary.series === "object" ? Object.keys(summary.series) : [];
    const listKeys = Array.isArray(summary.seriesList) ? summary.seriesList : [];
    remainingSeriesCount = new Set([...seriesKeys, ...listKeys]).size;

    const activeEpRemoved = summary.activeEpisode && deletedEpisodes.some((d) => d.key === summary.activeEpisode);
    if (summary.activeSeries === series || activeEpRemoved) {
      const fallback = allEntries
        .sort((a, b) => String(b[1]?.updatedAt || "").localeCompare(String(a[1]?.updatedAt || "")))[0]
        || null;
      if (fallback) {
        const [nextKey, nextEp] = fallback;
        summary.activeEpisode = nextKey;
        summary.activeEpisodeLabel = nextEp?.label || nextKey;
        summary.activeSeries = nextEp?.series || null;
        summary.segments = nextEp?.segments ? Object.keys(nextEp.segments) : [];
        summary.stages = nextEp?.stages || {};
        summary.mergedAt = nextEp?.mergedAt || null;
        nextActiveSeries = summary.activeSeries;
        nextActiveEpisode = nextKey;
      } else {
        const fallbackSeries = listKeys[0] || seriesKeys[0] || null;
        summary.activeSeries = fallbackSeries;
        summary.activeEpisode = null;
        summary.activeEpisodeLabel = null;
        summary.segments = [];
        summary.stages = {};
        summary.mergedAt = null;
        nextActiveSeries = fallbackSeries;
        nextActiveEpisode = null;
      }
    } else {
      nextActiveSeries = summary.activeSeries || null;
      nextActiveEpisode = summary.activeEpisode || null;
    }
  }, log);
  return {
    deletedEpisodes,
    remainingSeriesCount,
    remainingEpisodesCount,
    activeSeries: nextActiveSeries,
    activeEpisode: nextActiveEpisode,
  };
}
/**
 * 解析当前生效的全局设定与资产（优先级：本次显式入参 > 本集记录 > 剧集级档案）。
 */
export function resolveInheritedContext(inputs, episodeDoc, seriesDoc) {
  const inputBible = typeof inputs.series_bible === "string" ? inputs.series_bible.trim() : "";
  const epBible = typeof episodeDoc?.series_bible === "string" ? episodeDoc.series_bible.trim() : (typeof episodeDoc?.bible === "string" ? episodeDoc.bible.trim() : "");
  const seriesBible = typeof seriesDoc?.series_bible === "string" ? seriesDoc.series_bible.trim() : "";

  const pickList = (field) => {
    if (Array.isArray(inputs[field]) && inputs[field].length) return inputs[field];
    if (Array.isArray(episodeDoc?.[field]) && episodeDoc[field].length) return episodeDoc[field];
    if (Array.isArray(seriesDoc?.[field]) && seriesDoc[field].length) return seriesDoc[field];
    return [];
  };
  const formatPreset = (typeof inputs.format_preset === "string" && inputs.format_preset.trim())
    || (typeof episodeDoc?.format_preset === "string" && episodeDoc.format_preset.trim())
    || (typeof seriesDoc?.format_preset === "string" && seriesDoc.format_preset.trim())
    || "3d_manju";

  const formatOverrides = (inputs.format_overrides !== undefined && inputs.format_overrides !== null && inputs.format_overrides !== "")
    ? inputs.format_overrides
    : (episodeDoc?.format_overrides || seriesDoc?.format_overrides || null);

  const style = (typeof inputs.style === "string" && inputs.style.trim())
    || (typeof episodeDoc?.style === "string" && episodeDoc.style.trim())
    || (typeof seriesDoc?.style === "string" && seriesDoc.style.trim())
    || "";

  const genre = (typeof inputs.genre === "string" && inputs.genre.trim())
    || (typeof episodeDoc?.genre === "string" && episodeDoc.genre.trim())
    || (typeof seriesDoc?.genre === "string" && seriesDoc.genre.trim())
    || "";

  const directorStyle = (typeof inputs.director_style === "string" && inputs.director_style.trim())
    || (typeof episodeDoc?.director_style === "string" && episodeDoc.director_style.trim())
    || (typeof seriesDoc?.director_style === "string" && seriesDoc.director_style.trim())
    || "";

  const directorTreatment = (typeof inputs.director_treatment === "string" && inputs.director_treatment.trim())
    || (typeof episodeDoc?.director_treatment === "string" && episodeDoc.director_treatment.trim())
    || (typeof episodeDoc?.plan?.plan_json?.director_treatment === "string" && episodeDoc.plan.plan_json.director_treatment.trim())
    || (typeof seriesDoc?.director_treatment === "string" && seriesDoc.director_treatment.trim())
    || "";

  const symbolicPropMode = typeof inputs.symbolic_prop_mode === "boolean"
    ? inputs.symbolic_prop_mode
    : typeof episodeDoc?.symbolic_prop_mode === "boolean"
      ? episodeDoc.symbolic_prop_mode
      : seriesDoc?.symbolic_prop_mode !== false;
  const styleLock = typeof inputs.style_lock === "boolean"
    ? inputs.style_lock
    : typeof episodeDoc?.style_lock === "boolean"
      ? episodeDoc.style_lock
      : seriesDoc?.style_lock !== false;

  const styleNegative = (typeof inputs.style_negative === "string" && inputs.style_negative.trim())
    || (typeof episodeDoc?.style_negative === "string" && episodeDoc.style_negative.trim())
    || (typeof seriesDoc?.style_negative === "string" && seriesDoc.style_negative.trim())
    || "";

  const presetDefaultRatio = resolveFormatPreset(formatPreset, formatOverrides).defaultRatio || "9:16 (Portrait Widescreen)";
  const ratio = normalizeRatioOption(
    inputs.ratio || episodeDoc?.ratio || seriesDoc?.ratio,
    presetDefaultRatio,
  );
  const mp = normalizeMpOption(
    inputs.mp ?? episodeDoc?.mp ?? seriesDoc?.mp,
    "0.98",
  );
  const episodeSeconds = parseEpisodeSeconds(
    inputs.episode_seconds ?? episodeDoc?.episode_seconds ?? seriesDoc?.episode_seconds,
    { strict: false },
  );
  const targetBeats = parseTargetBeats(
    inputs.target_beats ?? episodeDoc?.target_beats ?? seriesDoc?.target_beats,
    { strict: false },
  );

  const customPrompt = (typeof inputs.custom_prompt === "string" && inputs.custom_prompt.trim())
    || (typeof episodeDoc?.custom_prompt === "string" && episodeDoc.custom_prompt.trim())
    || (typeof seriesDoc?.custom_prompt === "string" && seriesDoc.custom_prompt.trim())
    || "";

  const rawPromptMode = (typeof inputs.prompt_mode === "string" && inputs.prompt_mode.trim())
    || (typeof episodeDoc?.prompt_mode === "string" && episodeDoc.prompt_mode.trim())
    || (typeof seriesDoc?.prompt_mode === "string" && seriesDoc.prompt_mode.trim())
    || "append";
  const promptMode = rawPromptMode.toLowerCase() === "replace" ? "replace" : "append";
  const rawPrompt = typeof inputs.raw_prompt === "string" ? inputs.raw_prompt.trim() : "";
  const payoffStyles = (typeof inputs.payoff_styles === "string" && inputs.payoff_styles.trim())
    || (Array.isArray(inputs.payoff_styles) && inputs.payoff_styles.length ? inputs.payoff_styles.join(", ") : "")
    || (typeof episodeDoc?.payoff_styles === "string" && episodeDoc.payoff_styles.trim())
    || (typeof seriesDoc?.payoff_styles === "string" && seriesDoc.payoff_styles.trim())
    || "";
  const seriesName = seriesDoc?.series || episodeDoc?.series || inputs.series || "";
  const inputChars = Array.isArray(inputs.character_assets) ? inputs.character_assets.filter(Boolean) : [];
  const epChars = Array.isArray(episodeDoc?.character_assets) ? episodeDoc.character_assets.filter(Boolean) : [];
  const seriesChars = Array.isArray(seriesDoc?.character_assets) ? seriesDoc.character_assets.filter(Boolean) : [];

  let resolvedCharacterAssets = [];
  let characterAssetsSource = "none";
  if (inputChars.length) {
    resolvedCharacterAssets = inputChars;
    characterAssetsSource = "input";
  } else {
    const hasExplicitEpOverride = episodeDoc?.character_assets_override === true
      || (episodeDoc?.character_assets_override !== false
        && epChars.length > 0
        && JSON.stringify(epChars) !== JSON.stringify(seriesChars));
    if (hasExplicitEpOverride && epChars.length) {
      resolvedCharacterAssets = mergeAssetRefsWithOverride(epChars, seriesChars, seriesName);
      characterAssetsSource = resolvedCharacterAssets.length > epChars.length ? "episode+series" : "episode";
    } else if (seriesChars.length) {
      resolvedCharacterAssets = seriesChars;
      characterAssetsSource = "series";
    } else if (epChars.length) {
      resolvedCharacterAssets = epChars;
      characterAssetsSource = "episode";
    } else {
      const masters = pickList("character_masters");
      resolvedCharacterAssets = masters;
      characterAssetsSource = masters.length ? "masters" : "none";
    }
  }

  return {
    bible: inputBible || epBible || seriesBible,
    format_preset: formatPreset,
    format_overrides: formatOverrides,
    genre,
    style,
    style_lock: styleLock,
    style_negative: styleNegative,
    director_style: directorStyle,
    director_treatment: directorTreatment,
    custom_prompt: customPrompt,
    prompt_mode: promptMode,
    raw_prompt: rawPrompt,
    payoff_styles: payoffStyles,
    ratio,
    mp,
    episode_seconds: episodeSeconds,
    target_beats: targetBeats,
    symbolic_prop_mode: symbolicPropMode,
    character_masters: pickList("character_masters"),
    character_assets: resolvedCharacterAssets,
    character_assets_source: characterAssetsSource,
    scene_assets: pickList("scene_assets"),
    prop_assets: pickList("prop_assets"),
    voice_reference_audio: pickList("voice_reference_audio"),
  };
}