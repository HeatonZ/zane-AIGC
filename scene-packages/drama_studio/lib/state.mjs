/**
 * 短剧工坊分片状态账本（基于 framework.store 乐观锁）。
 *
 * 文档分片策略：
 * - episode-state：轻量总览投影（兼容多轮工作台 stateSummary 与旧读法，控制在几十 KB 内）。
 * - series:<series>：剧集级档案（世界观圣经、画风、系列分集大纲、跨集继承的定妆资产与音色）。
 * - episode:<series>#<epNo>：单集详细档案（故事、策划、分镜结构、分段与 takes 历史）。
 */
import { parseEpisodeSeconds, parseTargetBeats, resolveFormatPreset } from "./format_standards.mjs";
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

function hashStoreToken(input) {
  const bytes = new TextEncoder().encode(String(input ?? ""));
  let h1 = 0x811c9dc5;
  let h2 = 0x9e3779b9;
  for (let i = 0; i < bytes.length; i++) {
    const b = bytes[i];
    h1 = Math.imul(h1 ^ b, 0x01000193) >>> 0;
    h2 = Math.imul(h2 ^ (b + i), 0x85ebca6b) >>> 0;
  }
  return h1.toString(16).padStart(8, "0") + h2.toString(16).padStart(8, "0");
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
    if (rev?.verdict === "pass" && takeMatches) return "passed";
    return "pending";
  }
  return status === "running" ? "running" : (status === "failed" ? "failed" : "draft");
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
export const MAX_ASSET_VERSIONS = 12;

export const ASSET_TYPE_FIELD_MAP = {
  character: "character_assets",
  characters: "character_assets",
  character_assets: "character_assets",
  scene: "scene_assets",
  scenes: "scene_assets",
  scene_assets: "scene_assets",
  prop: "prop_assets",
  props: "prop_assets",
  prop_assets: "prop_assets",
  voice: "voice_reference_audio",
  audio: "voice_reference_audio",
  voice_reference_audio: "voice_reference_audio",
};

export function getAssetFieldFromType(rawType) {
  const key = String(rawType || "character").trim().toLowerCase();
  const field = ASSET_TYPE_FIELD_MAP[key];
  if (!field) {
    throw new Error(`不支持的资产类型：${rawType}（可选：character / scene / prop / voice）`);
  }
  return field;
}

const ASSET_URL_ID_RE = /\/api\/v1\/assets\/([A-Za-z0-9_-]+)\/versions\/([0-9]+)\//;

function extractAssetIdFromUrl(value) {
  if (typeof value !== "string" || !value) return "";
  const match = value.match(ASSET_URL_ID_RE);
  return match ? match[1] : "";
}

function extractAssetVersionFromUrl(value) {
  if (typeof value !== "string" || !value) return null;
  const match = value.match(ASSET_URL_ID_RE);
  return match ? Number(match[2]) : null;
}

export function assetRefIdentity(ref) {
  if (!ref) return "";
  if (typeof ref === "object") {
    if (ref.assetId) return String(ref.assetId);
    const urlId = extractAssetIdFromUrl(ref.url) || extractAssetIdFromUrl(ref.previewUrl);
    if (urlId) return urlId;
    return String(ref.url || JSON.stringify(ref));
  }
  const text = String(ref);
  return extractAssetIdFromUrl(text) || text;
}

export function assetRefVersionKey(ref) {
  if (!ref) return null;
  if (typeof ref === "object") {
    if (ref.assetVersion !== undefined && ref.assetVersion !== null) return ref.assetVersion;
    const urlVer = extractAssetVersionFromUrl(ref.url) ?? extractAssetVersionFromUrl(ref.previewUrl);
    if (urlVer !== null) return urlVer;
    return null;
  }
  return extractAssetVersionFromUrl(String(ref));
}

const ENTITY_ID_PREFIX_MAP = {
  character_assets: "char",
  scene_assets: "scene",
  prop_assets: "prop",
  voice_reference_audio: "voice",
};

export function deriveStableEntityId(ref, field = "character_assets", seriesName = "") {
  if (ref && typeof ref === "object" && typeof ref.entityId === "string" && ref.entityId.trim()) {
    return ref.entityId.trim();
  }
  const prefix = ENTITY_ID_PREFIX_MAP[field] || "asset";
  const entityKey = extractAssetEntityKey(ref, seriesName);
  const basis = entityKey || assetRefIdentity(ref);
  if (!basis) return "";
  return `${prefix}_${hashStoreToken(basis).slice(0, 8)}`;
}

export function toCompactAssetRef(ref, fallbackName = "", options = {}) {
  if (!ref) return null;
  const { field = "", seriesName = "", voiceRef, voiceNote } = options || {};
  let out = null;
  if (typeof ref === "string") {
    const trimmed = ref.trim();
    if (!trimmed) return null;
    if (fallbackName || field || voiceRef !== undefined || voiceNote !== undefined) {
      out = { url: trimmed, ...(fallbackName ? { assetName: fallbackName } : {}) };
    } else {
      return trimmed;
    }
  } else if (typeof ref === "object") {
    out = { ...ref };
    if (fallbackName && !out.assetName && !out.name) out.assetName = fallbackName;
  } else {
    return null;
  }
  if (field && !out.entityId) {
    const derived = deriveStableEntityId(out, field, seriesName);
    if (derived) out.entityId = derived;
  }
  if (voiceRef !== undefined) {
    if (voiceRef === null || voiceRef === "") {
      delete out.voiceRef;
    } else {
      out.voiceRef = typeof voiceRef === "string" ? voiceRef.trim() : { ...voiceRef };
    }
  }
  if (voiceNote !== undefined) {
    const noteText = String(voiceNote ?? "").trim();
    if (noteText) out.voiceNote = noteText.slice(0, 200);
    else delete out.voiceNote;
  }
  return out;
}

export function archiveAssetVersions(doc, field, refs = [], { seriesName = "", source = "manual", note = "" } = {}) {
  if (!doc || typeof doc !== "object" || !field) return;
  const list = Array.isArray(refs) ? refs.filter(Boolean) : [];
  if (!list.length) return;
  if (!doc.asset_history || typeof doc.asset_history !== "object") doc.asset_history = {};
  if (!doc.asset_history[field] || typeof doc.asset_history[field] !== "object") doc.asset_history[field] = {};
  const bucket = doc.asset_history[field];

  for (const ref of list) {
    const id = assetRefIdentity(ref);
    if (!id) continue;
    const entityKey = extractAssetEntityKey(ref, seriesName) || id;
    if (!Array.isArray(bucket[entityKey])) bucket[entityKey] = [];
    const history = bucket[entityKey];
    const latest = history[history.length - 1];
    const latestRef = latest?.ref ?? latest;
    const sameId = latest && assetRefIdentity(latestRef) === id;
    const sameVersion = sameId && assetRefVersionKey(latestRef) === assetRefVersionKey(ref);
    const nextVer = history.length ? Math.max(...history.map(h => Number(h.version || 0))) + 1 : 1;
    const refObj = typeof ref === "object" ? ref : { url: String(ref) };
    const latestVoice = latestRef && typeof latestRef === "object" ? JSON.stringify(latestRef.voiceRef ?? null) : "null";
    const curVoice = typeof refObj.voiceRef !== "undefined" ? JSON.stringify(refObj.voiceRef ?? null) : "null";
    const latestNote = latestRef && typeof latestRef === "object" ? String(latestRef.voiceNote || "") : "";
    const curNote = String(refObj.voiceNote || "");
    if (sameVersion && latestVoice === curVoice && latestNote === curNote) continue;
    history.push({
      version: nextVer,
      assetId: refObj.assetId || null,
      assetVersion: refObj.assetVersion ?? null,
      assetName: refObj.assetName || refObj.name || null,
      url: refObj.url || null,
      ref,
      source,
      ...(note ? { note: String(note).slice(0, 200) } : {}),
      at: new Date().toISOString(),
    });
    if (history.length > MAX_ASSET_VERSIONS) {
      history.splice(0, history.length - MAX_ASSET_VERSIONS);
    }
  }
}

export function findEntityHistory(doc, field, nameOrKey, seriesName = "") {
  const bucket = doc?.asset_history?.[field];
  if (!bucket || typeof bucket !== "object") return { entityKey: "", versions: [] };
  const raw = String(nameOrKey || "").trim();
  if (!raw) return { entityKey: "", versions: [] };
  const normalized = extractAssetEntityKey({ assetName: raw }, seriesName) || raw.toLowerCase();
  if (Array.isArray(bucket[normalized])) {
    return { entityKey: normalized, versions: bucket[normalized] };
  }
  const rawLower = raw.toLowerCase();
  if (Array.isArray(bucket[rawLower])) {
    return { entityKey: rawLower, versions: bucket[rawLower] };
  }
  for (const [k, versions] of Object.entries(bucket)) {
    if (!Array.isArray(versions)) continue;
    if (k.includes(normalized) || normalized.includes(k)) {
      return { entityKey: k, versions };
    }
    if (versions.some(v => String(v.assetName || "").toLowerCase().includes(rawLower))) {
      return { entityKey: k, versions };
    }
  }
  return { entityKey: normalized, versions: [] };
}

const STATE_VARIANT_RE = /(未激活|未启动|休眠|暗淡|无光|灰白|爆发|激活|发光|雷光|觉醒|点燃|战损|黑化|破损|变装|换装)/;
const GENERIC_ASSET_SPEAKER_RE = /^(?:os|旁白|画外音|解说|众人|人群|围观.*|路人.*|群众.*|弟子[甲乙丙丁戊]?|家长[甲乙丙丁戊]?|长老[甲乙丙丁戊]?|男孩|女孩|小女孩|小男孩|孩童|村民|宾客|侍卫|家丁)$/i;
const INACTIVE_PROP_CONTEXT_RE = /(未激活|完全不发光|不发光|完全无光|灰白浑浊|严禁[^。；\n]{0,18}(?:发光|亮光|紫光|雷光|提前出现紫))/;
const ACTIVE_PROP_CONTEXT_RE = /(雷灵根爆发|紫白雷光|雷光冲出|雷光吞没|猛然爆亮|瞬间爆亮|光爆压迫|冲击波扫开|球心紫光骤缩后猛冲|全面激活)/;
const ACTIVE_PROP_NAME_RE = /(爆发|激活|发光|雷光|觉醒|点燃|充能)/;
const INACTIVE_PROP_NAME_RE = /(未激活|未启动|无光|灰白|休眠|暗淡|熄灭)/;

export function extractAssetEntityKey(ref, seriesName = "") {
  if (!ref || typeof ref !== "object") return "";
  let raw = String(ref.assetName || ref.name || "").trim();
  if (!raw) return "";
  const seriesText = String(seriesName || "").trim();
  if (seriesText && raw.startsWith(seriesText)) {
    raw = raw.slice(seriesText.length).replace(/^[\s\-—_：:]+/, "").trim();
  }
  const head = raw.split(/[\-—_（(：:·・\s]/)[0].trim();
  if (!head) return "";
  const parenMatch = raw.match(/[（(]([^）)]+)[）)]/);
  const qualifier = parenMatch ? parenMatch[1].trim() : "";
  if (qualifier && STATE_VARIANT_RE.test(qualifier)) {
    return `${head}::${qualifier}`.toLowerCase();
  }
  return head.toLowerCase();
}

export function filterPropsForContext(propAssets = [], contextText = "") {
  const list = Array.isArray(propAssets) ? propAssets.filter(Boolean) : [];
  const text = String(contextText || "");
  if (!list.length || !text.trim()) {
    return { filtered: list, excluded: [], mode: "none" };
  }
  const wantsInactive = INACTIVE_PROP_CONTEXT_RE.test(text);
  const wantsActive = !wantsInactive && ACTIVE_PROP_CONTEXT_RE.test(text);
  if (!wantsInactive && !wantsActive) {
    return { filtered: list, excluded: [], mode: "none" };
  }
  const propName = (ref) => (typeof ref === "object" ? String(ref.assetName || ref.name || "") : String(ref || ""));
  const hasInactiveVariant = list.some((ref) => INACTIVE_PROP_NAME_RE.test(propName(ref)));
  const hasActiveVariant = list.some((ref) => ACTIVE_PROP_NAME_RE.test(propName(ref)) && !INACTIVE_PROP_NAME_RE.test(propName(ref)));

  if (wantsInactive) {
    const filtered = [];
    const excluded = [];
    for (const ref of list) {
      const name = propName(ref);
      const isInactive = INACTIVE_PROP_NAME_RE.test(name);
      const isActive = !isInactive && ACTIVE_PROP_NAME_RE.test(name);
      if (isActive) {
        excluded.push({ name: name || assetRefIdentity(ref), reason: "本段要求道具未激活/不发光，自动排除爆发发光版参考图" });
      } else {
        filtered.push(ref);
      }
    }
    return { filtered, excluded, mode: excluded.length ? "prefer_inactive" : "none" };
  }

  if (wantsActive && hasActiveVariant && hasInactiveVariant) {
    const filtered = [];
    const excluded = [];
    for (const ref of list) {
      const name = propName(ref);
      if (INACTIVE_PROP_NAME_RE.test(name)) {
        excluded.push({ name: name || assetRefIdentity(ref), reason: "本段为道具爆发高潮，自动排除未激活版参考图" });
      } else {
        filtered.push(ref);
      }
    }
    return { filtered, excluded, mode: excluded.length ? "prefer_active" : "none" };
  }
  return { filtered: list, excluded: [], mode: "none" };
}

export function auditEpisodeAssetCoverage({ segments = {}, characterAssets = [], seriesName = "" } = {}) {
  const segList = Array.isArray(segments)
    ? segments.filter(Boolean)
    : Object.values(segments || {}).filter((s) => s && typeof s === "object");
  const chars = Array.isArray(characterAssets) ? characterAssets.filter(Boolean) : [];
  const charMeta = chars.map((ref) => {
    const rawName = typeof ref === "object" ? String(ref.assetName || ref.name || "") : "";
    const key = extractAssetEntityKey(ref, seriesName);
    const baseKey = key.includes("::") ? key.split("::")[0] : key;
    const hasVoice = Boolean(typeof ref === "object" && ref.voiceRef);
    return { rawName, key, baseKey, hasVoice };
  });

  const matchSpeaker = (speaker) => {
    const sp = String(speaker || "").trim();
    const spLow = sp.toLowerCase();
    if (!spLow) return null;
    return charMeta.find((c) => (
      (c.key && (c.key === spLow || c.baseKey === spLow))
      || (c.rawName && c.rawName.toLowerCase().includes(spLow))
      || (c.baseKey && c.baseKey.length >= 2 && spLow.includes(c.baseKey))
    )) || null;
  };

  const speakerCounts = new Map();
  const missingImageSegments = [];
  for (const seg of segList) {
    const segId = String(seg.segment || "").trim();
    if (segId && !seg.storyboard_image && !seg.keyframe_image) {
      missingImageSegments.push(segId);
    }
    const speakers = Array.isArray(seg.speakers) ? seg.speakers : [];
    for (const rawSp of speakers) {
      const sp = String(rawSp || "").trim();
      if (!sp || GENERIC_ASSET_SPEAKER_RE.test(sp)) continue;
      speakerCounts.set(sp, (speakerCounts.get(sp) || 0) + 1);
    }
  }

  const missingCharacterAssets = [];
  const missingVoiceCharacters = [];
  for (const [speaker, count] of speakerCounts.entries()) {
    const matched = matchSpeaker(speaker);
    if (!matched) {
      missingCharacterAssets.push({ speaker, segmentCount: count });
    } else if (!matched.hasVoice) {
      missingVoiceCharacters.push({ speaker, assetName: matched.rawName || matched.baseKey, segmentCount: count });
    }
  }
  missingCharacterAssets.sort((a, b) => b.segmentCount - a.segmentCount);
  missingVoiceCharacters.sort((a, b) => b.segmentCount - a.segmentCount);

  const warnings = [];
  if (missingImageSegments.length) {
    warnings.push(`以下分段缺少分镜图锚定（建议先补绘分镜图再出片）：${missingImageSegments.join("、")}`);
  }
  if (missingCharacterAssets.length) {
    warnings.push(`以下高频/具名角色缺少定妆参考图（易导致分镜与视频换脸）：${missingCharacterAssets.map((x) => `${x.speaker}(${x.segmentCount}段)`).join("、")}`);
  }
  if (missingVoiceCharacters.length) {
    warnings.push(`以下角色已定妆但尚未绑定专属音色（建议 generate_assets(asset_scope='仅角色音色') 补绑）：${missingVoiceCharacters.map((x) => x.speaker).join("、")}`);
  }
  return { missingImageSegments, missingCharacterAssets, missingVoiceCharacters, warnings };
}

function assetDisplayName(ref, seriesName = "") {
  if (!ref || typeof ref !== "object") return "";
  let raw = String(ref.assetName || ref.name || "").trim();
  const seriesText = String(seriesName || "").trim();
  if (seriesText && raw.startsWith(seriesText)) {
    raw = raw.slice(seriesText.length).replace(/^[\s\-—_：:]+/, "").trim();
  }
  return raw;
}

function extractMatchTokens(ref, seriesName = "") {
  const key = extractAssetEntityKey(ref, seriesName);
  const baseKey = key.includes("::") ? key.split("::")[0] : key;
  const display = assetDisplayName(ref, seriesName);
  const tokens = new Set();
  if (baseKey && baseKey.length >= 2) tokens.add(baseKey);
  // Split compound names like "玄冥宗太上长老·萧毅墨" into ["玄冥宗太上长老", "萧毅墨"]
  for (const part of display.split(/[·・\-—_（(）)：:\s]+/)) {
    const t = part.trim().toLowerCase();
    if (t.length >= 2 && !/^(定妆|四视图|设定页|三视图|参考图|未激活版|爆发版|雷灵根爆发版|暗青铜三足底座)$/.test(t)) {
      tokens.add(t);
    }
  }
  return { key, baseKey, display, tokens: Array.from(tokens) };
}
function matchesExplicitList(meta, explicitList) {
  if (!Array.isArray(explicitList) || !explicitList.length) return false;
  const wanted = explicitList.map((s) => String(s || "").trim().toLowerCase()).filter(Boolean);
  return wanted.some((w) => (
    (meta.key && (meta.key === w || meta.baseKey === w))
    || (meta.display && meta.display.toLowerCase().includes(w))
    || meta.tokens.some((t) => t === w || w.includes(t))
  ));
}

function matchesTextOrSelectors(meta, textLower, speakerSet, explicitList = null) {
  if (!meta.tokens.length) return true; // unnamed fixture ref: keep for backwards compatibility
  if (matchesExplicitList(meta, explicitList)) return true;
  for (const tok of meta.tokens) {
    if (speakerSet.has(tok) || textLower.includes(tok)) return true;
  }
  return false;
}

const NEGATED_ASSET_CLAUSE_RE = /(?:画面中|本段|本镜|镜头中|场景中|全程|台上|台下)?(?:无|没有|未出现|不出现|不见|不含|严禁出现|禁止出现|不要出现|不得出现|未携带)[^。！？!\n；;]{0,36}/g;

export function stripNegatedAssetMentions(text) {
  return String(text || "").replace(NEGATED_ASSET_CLAUSE_RE, " ");
}

export function extractExplicitlyNegatedText(text) {
  const matches = String(text || "").match(NEGATED_ASSET_CLAUSE_RE);
  return matches ? matches.join("\n") : "";
}

export function resolveSegmentAssetBindings({
  characterAssets = [],
  sceneAssets = [],
  propAssets = [],
  contextText = "",
  speakers = [],
  seriesName = "",
  savedManifest = null,
  explicitCast = false,
  explicitLocation = false,
  explicitProps = false,
} = {}) {
  const chars = Array.isArray(characterAssets) ? characterAssets.filter(Boolean) : [];
  const scenes = Array.isArray(sceneAssets) ? sceneAssets.filter(Boolean) : [];
  const props = Array.isArray(propAssets) ? propAssets.filter(Boolean) : [];
  const rawContext = String(contextText || "");
  const positiveTextLower = stripNegatedAssetMentions(rawContext).toLowerCase();
  const negatedTextLower = extractExplicitlyNegatedText(rawContext).toLowerCase();
  const speakerSet = new Set((Array.isArray(speakers) ? speakers : []).map((s) => String(s || "").trim().toLowerCase()).filter(Boolean));
  const hasContext = Boolean(positiveTextLower.trim() || speakerSet.size);
  const manifestObj = savedManifest && typeof savedManifest === "object" ? savedManifest : null;

  const isNegatedOnly = (meta) => {
    if (!negatedTextLower || !meta.tokens.length) return false;
    const hitNegated = meta.tokens.some((tok) => negatedTextLower.includes(tok));
    if (!hitNegated) return false;
    const hitPositive = meta.tokens.some((tok) => speakerSet.has(tok) || positiveTextLower.includes(tok));
    return !hitPositive;
  };

  const excludedAssets = [];

  // 1. Characters: in multi-character episodes, bind only characters mentioned in savedManifest.cast or segment text/speakers
  // (fall back to keeping all when 0 characters match so generic/establishing briefs never drop protagonist refs)
  let boundChars = chars;
  if (!explicitCast && chars.length > 1) {
    const namedCount = chars.filter((r) => extractMatchTokens(r, seriesName).tokens.length > 0).length;
    if (namedCount > 0 && (Array.isArray(manifestObj?.cast) || hasContext)) {
      const kept = [];
      const dropped = [];
      for (const ref of chars) {
        const meta = extractMatchTokens(ref, seriesName);
        if (!meta.tokens.length || matchesTextOrSelectors(meta, positiveTextLower, speakerSet, Array.isArray(manifestObj?.cast) ? manifestObj.cast : null)) {
          kept.push(ref);
        } else {
          dropped.push({ type: "character", name: meta.display || assetRefIdentity(ref), reason: "本段剧情与说话人未出现该角色，自动省略" });
        }
      }
      if (kept.length > 0) {
        boundChars = kept;
        excludedAssets.push(...dropped);
      }
    }
  }

  // 2. Scenes: bind only matching scene(s); if none explicitly named in text, keep first scene as lighting anchor
  let boundScenes = scenes;
  if (!explicitLocation && scenes.length > 1) {
    const namedCount = scenes.filter((r) => extractMatchTokens(r, seriesName).tokens.length > 0).length;
    if (namedCount > 0 && (Array.isArray(manifestObj?.location) || hasContext)) {
      const kept = [];
      const dropped = [];
      for (const ref of scenes) {
        const meta = extractMatchTokens(ref, seriesName);
        if (!meta.tokens.length || matchesTextOrSelectors(meta, positiveTextLower, speakerSet, Array.isArray(manifestObj?.location) ? manifestObj.location : null)) {
          kept.push(ref);
        } else {
          dropped.push({ type: "scene", name: meta.display || assetRefIdentity(ref), reason: "本段未切换到该场景，自动省略" });
        }
      }
      if (kept.length) {
        boundScenes = kept;
        excludedAssets.push(...dropped);
      } else {
        boundScenes = [scenes[0]];
        for (const ref of scenes.slice(1)) {
          const meta = extractMatchTokens(ref, seriesName);
          excludedAssets.push({ type: "scene", name: meta.display || assetRefIdentity(ref), reason: "本段未点名场景，保留主场景并省略其余场景" });
        }
      }
    }
  }

  // 3. Props: reject explicitly negated props even if props.length === 1 or stale savedManifest listed them,
  // then in multi-prop episodes prune named props not mentioned positively in segment text (or savedManifest.props),
  // then apply state conflict filter using the FULL raw contextText (so "未激活/不发光" still works!)
  let candidateProps = props;
  if (!explicitProps && props.length > 0) {
    const afterNegation = [];
    for (const ref of candidateProps) {
      const meta = extractMatchTokens(ref, seriesName);
      if (isNegatedOnly(meta)) {
        excludedAssets.push({ type: "prop", name: meta.display || assetRefIdentity(ref), reason: "本段脚本明确声明画面中无该道具，已自动排除" });
      } else {
        afterNegation.push(ref);
      }
    }
    candidateProps = afterNegation;
  }
  if (!explicitProps && candidateProps.length > 1) {
    const namedCount = candidateProps.filter((r) => extractMatchTokens(r, seriesName).tokens.length > 0).length;
    if (namedCount > 0 && (Array.isArray(manifestObj?.props) || hasContext)) {
      const kept = [];
      for (const ref of candidateProps) {
        const meta = extractMatchTokens(ref, seriesName);
        if (!meta.tokens.length || matchesTextOrSelectors(meta, positiveTextLower, speakerSet, Array.isArray(manifestObj?.props) ? manifestObj.props : null)) {
          kept.push(ref);
        } else {
          excludedAssets.push({ type: "prop", name: meta.display || assetRefIdentity(ref), reason: "本段剧情未出现该道具，自动省略" });
        }
      }
      candidateProps = kept;
    }
  }
  const propStateFilter = explicitProps
    ? { filtered: candidateProps, excluded: [], mode: "none" }
    : filterPropsForContext(candidateProps, rawContext);
  const boundProps = propStateFilter.filtered;

  const toLabel = (ref) => assetDisplayName(ref, seriesName) || extractAssetEntityKey(ref, seriesName) || assetRefIdentity(ref);
  return {
    characterAssets: boundChars,
    sceneAssets: boundScenes,
    propAssets: boundProps,
    excludedProps: propStateFilter.excluded,
    excludedAssets,
    manifest: {
      cast: boundChars.map(toLabel).filter(Boolean),
      location: boundScenes.map(toLabel).filter(Boolean),
      props: boundProps.map(toLabel).filter(Boolean),
    },
  };
}

export function mergeAssetRefsWithOverride(overrideList = [], fallbackList = [], seriesName = "") {
  const overrides = Array.isArray(overrideList) ? overrideList.filter(Boolean) : [];
  const fallbacks = Array.isArray(fallbackList) ? fallbackList.filter(Boolean) : [];
  if (!overrides.length) return fallbacks;

  const dedupeList = (list) => {
    const seen = new Map();
    const out = [];
    for (const ref of list) {
      const id = assetRefIdentity(ref);
      if (id && seen.has(id)) {
        const prevIdx = seen.get(id);
        const prevRef = out[prevIdx];
        const prevHasAssetId = Boolean(prevRef && typeof prevRef === "object" && prevRef.assetId);
        const curHasAssetId = Boolean(ref && typeof ref === "object" && ref.assetId);
        const prevVer = assetRefVersionKey(prevRef);
        const curVer = assetRefVersionKey(ref);
        if ((!prevHasAssetId && curHasAssetId) || (prevHasAssetId && curHasAssetId && curVer !== null && prevVer !== null && Number(curVer) > Number(prevVer))) {
          out[prevIdx] = ref;
        }
        continue;
      }
      if (id) seen.set(id, out.length);
      out.push(ref);
    }
    return out;
  };

  if (!fallbacks.length) return dedupeList(overrides);

  const hasNamedOverride = overrides.some((ref) => Boolean(extractAssetEntityKey(ref, seriesName)));
  if (!hasNamedOverride) return dedupeList(overrides);

  const seenIds = new Map();
  const overriddenKeys = new Set();
  const out = [];
  for (const ref of dedupeList(overrides)) {
    const id = assetRefIdentity(ref);
    if (id) seenIds.set(id, out.length);
    const key = extractAssetEntityKey(ref, seriesName);
    if (key) overriddenKeys.add(key);
    out.push(ref);
  }
  for (const ref of dedupeList(fallbacks)) {
    const id = assetRefIdentity(ref);
    if (id && seenIds.has(id)) continue;
    const key = extractAssetEntityKey(ref, seriesName);
    if (key && overriddenKeys.has(key)) continue;
    if (id) seenIds.set(id, out.length);
    out.push(ref);
  }
  return out;
}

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