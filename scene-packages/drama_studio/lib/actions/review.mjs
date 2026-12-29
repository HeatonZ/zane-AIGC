import {
  buildReviewAuditChecklist,
  buildSegmentDirectorContext,
  buildStoryReviewChecklist,
  buildStyleLockBlock,
  formatDirectorTreatmentBlock,
} from "../director.mjs";
import { assertContentGate, auditEpisodeContent } from "../format_standards.mjs";
import { runBoundScene } from "../sdk.mjs";
import {
  compactAudioReview,
  compactVisualReview,
  computeStoryFingerprint,
  createEmptyEpisode,
  createEmptySeries,
  episodeKey,
  episodeLabel,
  episodeStoreKey,
  extractAssetEntityKey,
  legacyTakes,
  loadDoc,
  resolveInheritedContext,
  resolvePreviousSegmentLastFrame,
  resolveSegmentReviewBreakdown,
  resolveSegmentReviewStatus,
  resolveStoryReviewStatus,
  takeEndEvidence,
  safeId,
  seriesStoreKey,
  sortSegmentIds,
  syncSummary,
  updateDoc,
} from "../state.mjs";

function buildAuditBoardsFromEpisode(epDoc, segIds) {
  if (Array.isArray(epDoc.storyboard?.boards) && epDoc.storyboard.boards.length) {
    return epDoc.storyboard.boards;
  }
  return segIds.map((segId, idx) => {
    const rec = epDoc.segments?.[segId] || {};
    return {
      segment: segId,
      sheet_index: idx + 1,
      duration_sec: rec.target_seconds,
      panel_count: rec.panel_count,
      speakers: Array.isArray(rec.speakers) ? rec.speakers : [],
      summary: rec.brief || "",
      beat_role: rec.director?.beat_role || "",
      cut_out: rec.director?.cut_out || "",
      dialogue_lines: Array.isArray(rec.dialogue_lines) ? rec.dialogue_lines : [],
      panels: Array.isArray(rec.panels) && rec.panels.length
        ? rec.panels
        : (Array.isArray(rec.dialogue_lines) ? rec.dialogue_lines.map((line) => ({ dialogue: line })) : []),
    };
  });
}

/**
 * 剧情与剧本审查闸门（review_story）：
 * 1. 对当前剧本/梗概/分镜策划运行自动内容审计并输出 6 维结构化剧情审查清单；
 * 2. 传入 review_verdict（pass / revise）或 director_notes 可持久化记录剧情审查意见与文本指纹；
 *    后续若修改剧本导致指纹变化，inspect_episode 会自动将审查状态标记为 stale 提示复审。
 */
export async function reviewStory({ framework, inputs, log }) {
  const series = safeId(inputs.series, "剧名");
  const episodeNo = safeId(inputs.episode_no || "1", "集号");
  const key = episodeKey(series, episodeNo);
  const label = episodeLabel(series, episodeNo);

  const { doc: existingEpDoc, value: epBefore } = await loadDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
  );
  if (!existingEpDoc || !existingEpDoc.value || epBefore.deleted) {
    throw new Error("未找到这一集，请先建集或创作故事");
  }
  const { value: seriesDoc } = await loadDoc(framework, seriesStoreKey(series), () => createEmptySeries(series));
  const inherited = resolveInheritedContext(inputs, epBefore, seriesDoc);

  const scriptText = String(
    epBefore.script
      || epBefore.plan?.storyboard_story
      || epBefore.story?.downstream_story
      || epBefore.idea
      || "",
  ).trim();
  if (!scriptText) {
    throw new Error("当前分集尚无剧本或故事内容，请先调用 create_episode / update_episode 写入剧情");
  }

  const segIds = sortSegmentIds(epBefore.segments || {});
  const auditBoards = buildAuditBoardsFromEpisode(epBefore, segIds);
  const contentAudit = auditEpisodeContent({
    formatPreset: inherited.format_preset,
    formatOverrides: inherited.format_overrides,
    storyText: scriptText,
    planJson: epBefore.plan?.plan_json || null,
    boards: auditBoards,
    segments: epBefore.segments || {},
  });
  const failedChecks = (contentAudit.checks || []).filter((c) => !c.passed);
  const storyChecklist = buildStoryReviewChecklist(contentAudit);
  const fingerprint = computeStoryFingerprint(epBefore);

  const notes = typeof inputs.director_notes === "string" ? inputs.director_notes.trim() : "";
  const rawVerdict = typeof inputs.review_verdict === "string" ? inputs.review_verdict.trim().toLowerCase() : "";
  const verdict = rawVerdict === "pass" || rawVerdict === "approved"
    ? "pass"
    : (rawVerdict === "revise" || rawVerdict === "retake" || rawVerdict === "reject" || notes ? "revise" : "");

  if (verdict === "pass" && inputs.strict_content_gate === true) {
    assertContentGate(contentAudit, true);
  }

  let savedEp = epBefore;
  if (verdict || notes) {
    const entry = {
      verdict: verdict || "revise",
      director_notes: notes,
      score: contentAudit.score,
      level: contentAudit.level,
      failedCheckCount: failedChecks.length,
      storyFingerprint: fingerprint,
      at: new Date().toISOString(),
    };
    const { value: updatedEp } = await updateDoc(
      framework,
      episodeStoreKey(series, episodeNo),
      () => createEmptyEpisode(series, episodeNo),
      (ep) => {
        ep.story_review = entry;
        ep.updatedAt = new Date().toISOString();
      },
      log,
    );
    await syncSummary(framework, updatedEp, log, seriesDoc);
    savedEp = updatedEp;
    log?.("info", "已记录剧情审查结论", { episode: label, verdict: entry.verdict, score: entry.score });
  }

  const storyReview = resolveStoryReviewStatus(savedEp);
  const passed = storyReview.status === "passed";
  return {
    outputs: {
      action: "review_story",
      episode: label,
      episodeKey: key,
      scriptLength: scriptText.length,
      scriptPreview: scriptText.slice(0, 600),
      contentAudit: {
        score: contentAudit.score,
        level: contentAudit.level,
        warnings: contentAudit.warnings,
        recommendations: contentAudit.recommendations,
        failedChecks,
      },
      storyChecklist,
      storyReview,
      passed,
      nextActionHint: passed
        ? "剧情审查已通过；可进入 design_visual_assets（视觉定妆与锁音色）或 generate_storyboard（分镜拆段）。"
        : storyReview.status === "revise"
          ? `剧情审查未通过（待修订）：请按审查意见调用 update_episode 修改本集剧本（script），再重新调用 review_story 复审。`
          : "请逐项核对 storyChecklist 与 contentAudit，确认无误后调用 review_story(review_verdict='pass') 放行，或传 review_verdict='revise' + director_notes 退回修订。",
    },
  };
}

function extractVisualReviewPayload(res) {
  const candidates = [];
  const byReview = res.get("review");
  if (byReview !== undefined) candidates.push(byReview);
  const byStep = res.get("visual_auditor");
  if (byStep && typeof byStep === "object") candidates.push(byStep.review ?? byStep);
  for (const out of res.outputs || []) {
    if (!out) continue;
    if (out.type === "json" && out.value !== undefined) candidates.push(out.value);
    if ((out.type === "text" || typeof out.value === "string") && out.value) candidates.push(out.value);
  }
  for (const rawItem of candidates) {
    let parsed = rawItem;
    if (typeof parsed === "string") {
      const cleaned = parsed.trim().replace(/^```(?:json)?\s*/i, "").replace(/\s*```$/i, "").trim();
      if (!cleaned) continue;
      try {
        parsed = JSON.parse(cleaned);
      } catch {
        continue;
      }
    }
    if (parsed && typeof parsed === "object") {
      const obj = (parsed.review && typeof parsed.review === "object") ? parsed.review : parsed;
      if ("passed" in obj || Array.isArray(obj.defects) || "score" in obj) return obj;
    }
  }
  return null;
}

function buildVisualReviewBrief(segment, segRec) {
  const lines = [];
  const dur = segRec?.target_seconds != null ? `${segRec.target_seconds}s` : "";
  lines.push(`分段：${segment}${dur ? `（目标时长 ${dur}）` : ""}`);
  const speakers = Array.isArray(segRec?.speakers) ? segRec.speakers.filter(Boolean) : [];
  if (speakers.length) lines.push(`出场说话人：${speakers.join("、")}`);
  const panels = Array.isArray(segRec?.panels) ? segRec.panels : [];
  if (panels.length) {
    lines.push("分镜：");
    for (let i = 0; i < panels.length; i++) {
      const p = panels[i] || {};
      const idx = p.panel_index || i + 1;
      const parts = [p.shot_type, p.visual].filter(Boolean).join("｜");
      const dlg = p.dialogue ? `｜台词：${p.speaker ? `${p.speaker}：` : ""}${p.dialogue}` : "";
      lines.push(`${idx}｜${parts}${dlg}`);
    }
  } else if (segRec?.brief) {
    lines.push(`拍摄简报：\n${String(segRec.brief).trim()}`);
  }
  return lines.join("\n").slice(0, 3500);
}

/**
 * 调用 video_visual_review 多模态视觉审查场景：
 * 只传入视频自身证据（opening_sheet + contact_sheet + preview_frames 全幅单帧），
 * 避免混入多格角色四视图导致视觉注意分散。任何不可用/超时均优雅降级，不阻断主流程。
 */
export async function runAutoVisualReview({ framework, series, episodeNo, segment, take, segRec, log, signal }) {
  try {
    if (!framework?.scenes || typeof framework.scenes.run !== "function") {
      return { ok: false, skippedReason: "visual_review_scene_unavailable" };
    }
    const openingRef = take?.openingSheet?.ref || (take?.openingSheet?.assetId ? take.openingSheet : null);
    const contactRef = take?.contactSheet?.ref || (take?.contactSheet?.assetId ? take.contactSheet : null);
    const previewFrames = Array.isArray(take?.previewFrames)
      ? take.previewFrames.filter((f) => f && f.ref).slice(0, 4)
      : [];

    if (!openingRef && !contactRef && !previewFrames.length) {
      return { ok: false, skippedReason: "no_visual_evidence" };
    }

    const inputValues = {};
    const guideLines = [];
    let imgIdx = 1;
    if (openingRef) {
      inputValues.opening_sheet = [openingRef];
      const cols = take.openingSheet?.columns || 4;
      const rows = take.openingSheet?.rows || 3;
      const fps = take.openingSheet?.fps || 4;
      const win = take.openingSheet?.windowSec || 3;
      guideLines.push(`图${imgIdx}：opening_sheet，视频前 ${win} 秒 ${fps}fps 密集帧拼图（${cols}列×${rows}行，按行从左到右排列）`);
      imgIdx += 1;
    }
    if (contactRef) {
      inputValues.contact_sheet = [contactRef];
      const cols = take.contactSheet?.columns || 5;
      const rows = take.contactSheet?.rows || 3;
      const fps = take.contactSheet?.fps || 1;
      guideLines.push(`图${imgIdx}：contact_sheet，全段 ${fps}fps 联系表拼图（${cols}列×${rows}行，按行从左到右对应每秒；末尾纯黑填充格属排版占位忽略）`);
      imgIdx += 1;
    }
    if (previewFrames.length) {
      inputValues.preview_frames = previewFrames.map((f) => f.ref);
      for (const f of previewFrames) {
        const pos = f.position || "frame";
        const ts = f.timestampSec != null ? `${f.timestampSec}s` : (f.exactEnd ? "尾帧" : "");
        guideLines.push(`图${imgIdx}：preview_frames，全幅高清单帧 ${pos}${ts ? `（${ts}）` : ""}`);
        imgIdx += 1;
      }
    }
    inputValues.brief = buildVisualReviewBrief(segment, segRec);
    inputValues.image_guide = guideLines.join("\n");

    const res = await runBoundScene(framework, {
      scene: "visual_review",
      inputValues,
      title: `${episodeLabel(series, episodeNo)} ${segment} 自动视觉审片`,
      signal,
    });
    const raw = extractVisualReviewPayload(res);
    if (!raw) {
      log?.("warn", "自动视觉审片未返回可解析的 JSON 结果", { segment, sceneRunId: res.runId });
      return { ok: false, skippedReason: "invalid_visual_review_output" };
    }

    const defects = Array.isArray(raw.defects)
      ? raw.defects
        .filter((d) => d && typeof d === "object")
        .map((d) => ({
          shot: String(d.shot || "").trim(),
          timestamp: String(d.timestamp || "").trim(),
          severity: ["blocker", "major", "minor"].includes(String(d.severity || "").toLowerCase())
            ? String(d.severity).toLowerCase()
            : "major",
          type: String(d.type || "visual_defect").trim(),
          detail: String(d.detail || "").trim(),
        }))
      : [];
    const blockerCount = defects.filter((d) => d.severity === "blocker").length;
    const passed = raw.passed === true && blockerCount === 0;
    const rawScore = raw.score;
    const validScore = rawScore !== null && rawScore !== undefined && rawScore !== "" && typeof rawScore !== "boolean"
      && Number.isFinite(Number(rawScore));
    const score = validScore ? Math.max(0, Math.min(100, Math.round(Number(rawScore)))) : (passed ? 85 : 40);
    const shotAudit = Array.isArray(raw.shot_audit || raw.shotAudit)
      ? (raw.shot_audit || raw.shotAudit).filter((s) => s && typeof s === "object").slice(0, 12)
      : [];
    const summary = String(raw.summary || "").trim();
    const suggestedDirectorNotes = String(raw.suggested_director_notes || raw.suggestedDirectorNotes || "").trim();

    return {
      ok: true,
      passed,
      score,
      summary,
      defectCount: defects.length,
      blockerCount,
      defects,
      shotAudit,
      suggestedDirectorNotes,
      sceneRunId: res.runId || null,
      at: new Date().toISOString(),
    };
  } catch (err) {
    if (signal?.aborted) throw err;
    const reason = String(err?.message ?? err).slice(0, 240);
    log?.("warn", "自动视觉审片已优雅跳过（不影响视频交付）", { segment, reason });
    return { ok: false, skippedReason: reason };
  }
}

const AUDIO_REVIEW_VERIFICATION_NOTE = "仅核对对白文字；音色一致性、情绪与是否混入 BGM 未验证，需人工实听";
const AUDIO_UNVERIFIED_DEFECT_RE = /(?<![a-z])(?:voice|timbre|gender|age|speaker|bgm|music|emotion|tone)(?![a-z])|音色|声线|变声|性别|年龄|配乐|背景音乐|BGM|情绪|语气/i;
const AUDIO_ALLOWED_BLOCKER_TYPES = new Set(["no_speech", "missing_line", "replaced_line", "garbled"]);

export function isAutoReviewSource(src) {
  return src === "auto_visual_review" || src === "auto_audio_review" || src === "auto_av_review";
}

export function buildAutoReviewEntry({ takeId, visual, audio }) {
  const vFail = Boolean(visual?.ok && !visual.passed);
  const aFail = Boolean(audio?.ok && !audio.passed);
  if (!vFail && !aFail) return null;
  const source = vFail && aFail ? "auto_av_review" : (vFail ? "auto_visual_review" : "auto_audio_review");
  const noteParts = [];
  if (vFail) {
    const vNote = String(visual.suggestedDirectorNotes || visual.summary || "").trim();
    if (vNote) noteParts.push(`【画面】${vNote}`);
  }
  if (aFail) {
    const aNote = String(audio.suggestedDirectorNotes || audio.summary || "").trim();
    if (aNote) noteParts.push(`【声音】${aNote}`);
  }
  const scores = [];
  if (vFail && Number.isFinite(Number(visual.score))) scores.push(Number(visual.score));
  if (aFail && Number.isFinite(Number(audio.score))) scores.push(Number(audio.score));
  const defectCount = (vFail ? (Array.isArray(visual.defects) ? visual.defects.length : 0) : 0)
    + (aFail ? (Array.isArray(audio.defects) ? audio.defects.length : 0) : 0);
  return {
    takeId,
    verdict: "retake",
    director_notes: noteParts.join("\n"),
    pendingRetake: true,
    consumedByTakeId: null,
    source,
    ...(scores.length ? { score: Math.min(...scores) } : {}),
    defectCount,
    at: new Date().toISOString(),
  };
}

function extractAudioReviewPayload(res) {
  const candidates = [];
  const byReview = res.get("review");
  if (byReview !== undefined) candidates.push(byReview);
  const byStep = res.get("audio_auditor");
  if (byStep && typeof byStep === "object") candidates.push(byStep.review ?? byStep);
  for (const out of res.outputs || []) {
    if (!out) continue;
    if (out.type === "json" && out.value !== undefined) candidates.push(out.value);
    if ((out.type === "text" || typeof out.value === "string") && out.value) candidates.push(out.value);
  }
  for (const rawItem of candidates) {
    let parsed = rawItem;
    if (typeof parsed === "string") {
      const cleaned = parsed.trim().replace(/^```(?:json)?\s*/i, "").replace(/\s*```$/i, "").trim();
      if (!cleaned) continue;
      try {
        parsed = JSON.parse(cleaned);
      } catch {
        continue;
      }
    }
    if (parsed && typeof parsed === "object") {
      const obj = (parsed.review && typeof parsed.review === "object") ? parsed.review : parsed;
      if ("passed" in obj || Array.isArray(obj.defects) || Array.isArray(obj.transcript) || "score" in obj) return obj;
    }
  }
  // 纯 ASR 场景输出（core.audiocpp_asr）：直接取转写文本，由本地确定性逻辑做无声/覆盖率核对
  const byText = res.get("text");
  if (typeof byText === "string") {
    const clean = byText.trim();
    return { _pureAsr: true, transcript: clean ? [{ text: clean }] : [], defects: [], passed: true };
  }
  const byTranscribe = res.get("transcribe");
  if (byTranscribe && typeof byTranscribe === "object" && typeof byTranscribe.text === "string") {
    const clean = byTranscribe.text.trim();
    return { _pureAsr: true, transcript: clean ? [{ text: clean }] : [], defects: [], passed: true };
  }
  for (const out of res.outputs || []) {
    if (!out) continue;
    if (out.type === "text" && typeof out.value === "string") {
      const clean = out.value.trim();
      return { _pureAsr: true, transcript: clean ? [{ text: clean }] : [], defects: [], passed: true };
    }
  }
  return null;
}

function buildAudioReviewBrief(segment, segRec) {
  const lines = [];
  const dur = segRec?.target_seconds != null ? `${segRec.target_seconds}s` : "";
  lines.push(`分段：${segment}${dur ? `（目标时长 ${dur}）` : ""}`);
  const expectedLines = [];
  if (Array.isArray(segRec?.dialogue_entries) && segRec.dialogue_entries.length) {
    for (const entry of segRec.dialogue_entries) {
      if (!entry || typeof entry !== "object") continue;
      const dlg = String(entry.line ?? entry.text ?? entry.dialogue ?? "").trim();
      if (!dlg) continue;
      expectedLines.push({
        speaker: String(entry.speaker ?? entry.role ?? entry.character ?? "").trim(),
        text: dlg,
      });
    }
  } else if (Array.isArray(segRec?.dialogue_lines) && segRec.dialogue_lines.length) {
    for (const rawLine of segRec.dialogue_lines) {
      const clean = String(rawLine || "").trim();
      if (!clean) continue;
      const match = clean.match(/^([^：:]{1,20})[：:]\s*(.+)$/);
      if (match) {
        expectedLines.push({ speaker: match[1].trim(), text: match[2].trim() });
      } else {
        expectedLines.push({ speaker: "", text: clean });
      }
    }
  } else {
    const panels = Array.isArray(segRec?.panels) ? segRec.panels : [];
    for (const p of panels) {
      if (!p || typeof p !== "object") continue;
      const dlg = String(p.dialogue || "").trim();
      if (!dlg) continue;
      expectedLines.push({
        speaker: String(p.speaker || "").trim(),
        text: dlg,
      });
    }
  }
  if (expectedLines.length) {
    lines.push("期望台词（按顺序）：");
    expectedLines.forEach((entry, idx) => {
      lines.push(`${idx + 1}. ${entry.speaker ? `${entry.speaker}：` : ""}${entry.text}`);
    });
  } else {
    lines.push("期望台词：无显式台词（若存在对白请如实转写）。");
  }
  return {
    text: lines.join("\n").slice(0, 3500),
    expectedLineCount: expectedLines.length,
    expectedText: expectedLines.map((entry) => entry.text).join(""),
  };
}

function normalizeDialogueForCoverage(text) {
  return String(text || "")
    .normalize("NFKC")
    .toLowerCase()
    .replace(/[\p{P}\p{S}\s]+/gu, "")
    .slice(0, 600);
}

function computeDialogueCoverage(expectedText, heardText) {
  const a = normalizeDialogueForCoverage(expectedText);
  const b = normalizeDialogueForCoverage(heardText);
  if (!a.length) return null;
  if (!b.length) return 0;
  const m = a.length;
  const n = b.length;
  let prev = new Uint16Array(n + 1);
  let curr = new Uint16Array(n + 1);
  for (let i = 1; i <= m; i++) {
    const ch = a.charCodeAt(i - 1);
    for (let j = 1; j <= n; j++) {
      if (ch === b.charCodeAt(j - 1)) curr[j] = prev[j - 1] + 1;
      else curr[j] = prev[j] >= curr[j - 1] ? prev[j] : curr[j - 1];
    }
    const tmp = prev;
    prev = curr;
    curr = tmp;
    curr.fill(0);
  }
  return Number(Math.max(0, Math.min(1, prev[n] / m)).toFixed(2));
}

function buildAudioSignalMeta(qc) {
  if (!qc || typeof qc !== "object") return {};
  return {
    ...(Array.isArray(qc.silenceGaps) ? { silenceGaps: qc.silenceGaps } : {}),
    ...(qc.probe?.hasAudio !== undefined ? { hasAudio: qc.probe.hasAudio } : {}),
  };
}

/**
 * 调用 video_audio_review 场景进行音轨信号预检 + ASR 对白逐句转写核对：
 * 当前网关会将 input_audio 预处理为文本转写，因此仅可靠核对对白内容，
 * 不验证音色一致性、情绪或 BGM。任何不可用/超时均优雅降级，不阻断主流程。
 */
export async function runAutoAudioReview({ framework, series, episodeNo, segment, take, segRec, log, signal: abortSignal }) {
  try {
    if (!framework?.scenes || typeof framework.scenes.run !== "function") {
      return { ok: false, skippedReason: "audio_review_scene_unavailable" };
    }
    const videoFile = take?.trim ? take.trimmedFile : (Array.isArray(take?.files) ? take.files[0] : null);
    if (!videoFile) {
      return { ok: false, skippedReason: "no_video_file" };
    }

    const briefInfo = buildAudioReviewBrief(segment, segRec);
    const qc = take?.qc || null;
    const hasAudioFlag = qc?.probe?.hasAudio ?? qc?.audio?.hasAudio;
    const meanVolumeDb = qc?.audio?.meanVolumeDb;
    const isMissingTrack = hasAudioFlag === false;
    const isEffectivelySilent = typeof meanVolumeDb === "number" && Number.isFinite(meanVolumeDb) && meanVolumeDb <= -55;
    const signal = buildAudioSignalMeta(qc);

    if (briefInfo.expectedLineCount > 0 && (isMissingTrack || isEffectivelySilent)) {
      const defectType = isMissingTrack ? "no_audio_track" : "silent_audio";
      const detail = isMissingTrack ? "成片未检测到音轨，但本段包含期望对白" : `成片音轨近似静音（meanVolumeDb=${meanVolumeDb} dB），但本段包含期望对白`;
      return {
        ok: true,
        passed: false,
        score: 0,
        summary: detail,
        defectCount: 1,
        blockerCount: 1,
        defects: [{ timestamp: "0s–end", severity: "blocker", type: defectType, detail }],
        transcript: [],
        lineAudit: [],
        dialogueCoverage: 0,
        suggestedDirectorNotes: "成片缺少对白音轨，重拍时必须生成角色原声对白",
        signal,
        voiceVerified: false,
        bgmVerified: false,
        verificationNote: AUDIO_REVIEW_VERIFICATION_NOTE,
        sceneRunId: null,
        at: new Date().toISOString(),
      };
    }

    if (briefInfo.expectedLineCount === 0 && isMissingTrack) {
      const detail = "成片未检测到音轨（本段无显式台词）";
      return {
        ok: true,
        passed: true,
        score: 75,
        summary: detail,
        defectCount: 1,
        blockerCount: 0,
        defects: [{ timestamp: "0s–end", severity: "major", type: "no_audio_track", detail }],
        transcript: [],
        lineAudit: [],
        suggestedDirectorNotes: "",
        signal,
        voiceVerified: false,
        bgmVerified: false,
        verificationNote: AUDIO_REVIEW_VERIFICATION_NOTE,
        sceneRunId: null,
        at: new Date().toISOString(),
      };
    }

    const res = await runBoundScene(framework, {
      scene: "audio_review",
      inputValues: {
        video: [videoFile],
      },
      title: `${episodeLabel(series, episodeNo)} ${segment} 自动语音转写`,
      signal: abortSignal,
    });
    const raw = extractAudioReviewPayload(res);
    if (!raw) {
      log?.("warn", "自动语音转写未返回可解析的文本或 JSON 结果", { segment, sceneRunId: res.runId });
      return { ok: false, skippedReason: "invalid_audio_review_output" };
    }
    const transcript = Array.isArray(raw.transcript)
      ? raw.transcript
        .filter((item) => item && typeof item === "object" && String(item.text || "").trim())
        .slice(0, 20)
        .map((item) => ({
          ...(item.start != null ? { start: item.start } : {}),
          ...(item.end != null ? { end: item.end } : {}),
          text: String(item.text || "").trim(),
        }))
      : [];
    const lineAudit = Array.isArray(raw.line_audit || raw.lineAudit)
      ? (raw.line_audit || raw.lineAudit).filter((item) => item && typeof item === "object").slice(0, 20)
      : [];

    const defects = Array.isArray(raw.defects)
      ? raw.defects
        .filter((d) => d && typeof d === "object")
        .map((d) => {
          const type = String(d.type || "audio_defect").trim();
          const detail = String(d.detail || "").trim();
          const rawSev = String(d.severity || "major").toLowerCase();
          let severity = ["blocker", "major", "minor"].includes(rawSev) ? rawSev : "major";
          let unverified = false;
          const lowerType = type.toLowerCase();
          const isAllowedBlockerType = AUDIO_ALLOWED_BLOCKER_TYPES.has(lowerType);
          if (AUDIO_UNVERIFIED_DEFECT_RE.test(type) || (!isAllowedBlockerType && AUDIO_UNVERIFIED_DEFECT_RE.test(detail))) {
            severity = "minor";
            unverified = true;
          } else if (severity === "blocker" && !isAllowedBlockerType) {
            severity = "major";
          }
          return {
            timestamp: String(d.timestamp || "").trim(),
            severity,
            type,
            detail,
            ...(unverified ? { unverified: true } : {}),
          };
        })
      : [];

    const rawHadUnverifiedDowngrade = defects.some((d) => d.unverified === true);

    if (
      briefInfo.expectedLineCount > 0
      && transcript.length === 0
      && !defects.some((d) => String(d.type || "").toLowerCase() === "no_speech")
    ) {
      defects.push({
        timestamp: "0s–end",
        severity: "blocker",
        type: "no_speech",
        detail: "本段存在期望台词，但音频转写未识别到任何人声对白",
      });
    }

    const heardText = transcript.map((item) => item.text).join("");
    const dialogueCoverage = computeDialogueCoverage(briefInfo.expectedText, heardText);
    const normalizedExpectedLen = normalizeDialogueForCoverage(briefInfo.expectedText).length;
    const preCoverageBlockers = defects.filter((d) => d.severity === "blocker").length;
    if (
      normalizedExpectedLen >= 8
      && dialogueCoverage !== null
      && dialogueCoverage < 0.35
      && preCoverageBlockers === 0
    ) {
      defects.push({
        timestamp: "0s–end",
        severity: "major",
        type: "dialogue_coverage_low",
        detail: `对白转写覆盖率偏低（${Math.round(dialogueCoverage * 100)}%），请复核是否漏句或识别偏差`,
      });
    }

    const hasVerifiedNonMinor = defects.some((d) => !d.unverified && d.severity !== "minor");
    const blockerCount = defects.filter((d) => d.severity === "blocker").length;
    const passed = blockerCount === 0 && (raw.passed === true || (rawHadUnverifiedDowngrade && !hasVerifiedNonMinor));
    const rawScore = raw.score;
    const validScore = rawScore !== null && rawScore !== undefined && rawScore !== "" && typeof rawScore !== "boolean"
      && Number.isFinite(Number(rawScore));
    const score = validScore
      ? Math.max(0, Math.min(100, Math.round(Number(rawScore))))
      : (raw._pureAsr
        ? (blockerCount > 0 ? 0 : (dialogueCoverage !== null ? Math.max(40, Math.min(100, Math.round(dialogueCoverage * 100))) : 90))
        : (passed ? 85 : 40));
    const defaultPureAsrSummary = blockerCount > 0
      ? "本段存在期望台词，但 ASR 未识别到人声对白"
      : (dialogueCoverage !== null
        ? `ASR 转写完成，对白覆盖率 ${Math.round(dialogueCoverage * 100)}%`
        : (transcript.length > 0 ? "ASR 转写完成（本段无显式台词）" : "ASR 未检测到人声（本段无显式台词）"));
    const summary = String(raw.summary || "").trim() || (raw._pureAsr ? defaultPureAsrSummary : "");
    const suggestedDirectorNotes = passed
      ? ""
      : (String(raw.suggested_director_notes || raw.suggestedDirectorNotes || "").trim()
        || (defects.find((d) => d.severity === "blocker")?.detail || ""));

    return {
      ok: true,
      passed,
      score,
      summary,
      defectCount: defects.length,
      blockerCount,
      defects,
      transcript,
      lineAudit,
      ...(dialogueCoverage !== null ? { dialogueCoverage } : {}),
      suggestedDirectorNotes,
      signal,
      voiceVerified: false,
      bgmVerified: false,
      verificationNote: AUDIO_REVIEW_VERIFICATION_NOTE,
      sceneRunId: res.runId || null,
      at: new Date().toISOString(),
    };
  } catch (err) {
    if (abortSignal?.aborted) throw err;
    const reason = String(err?.message ?? err).slice(0, 240);
    log?.("warn", "自动声音审片已优雅跳过（不影响视频交付）", { segment, reason });
    return { ok: false, skippedReason: reason };
  }
}

function hasManualReviewForTake(review, takeId) {
  if (!review || typeof review !== "object") return false;
  if (isAutoReviewSource(review.source)) return false;
  if (takeId && review.takeId && review.takeId !== takeId) return false;
  const v = String(review.verdict || "").toLowerCase();
  return v === "pass" || v === "retake" || Boolean(String(review.director_notes || "").trim());
}

/**
 * 导演审片回放与返工讲戏（review_segment）：
 * 1. 回传指定分段（或 take_id）的开场密集帧 openingSheet、1fps 联系表 contactSheet、
 *    首/中/尾关键帧、分镜图与本段角色音色摘要、上一段尾帧对比、导演调度意图与审片核验清单；
 * 2. 若传入 director_notes（导演现场讲戏/返工修改指令）或 review_verdict，则持久化记录到该分段，
 *    下一次调用 run_segment 时将自动带入该返工指令，形成「拍 → 看片（含密集帧+实听） → 讲戏重拍」闭环。
 */
export async function reviewSegment({ framework, inputs, log }) {
  const series = safeId(inputs.series, "剧名");
  const episodeNo = safeId(inputs.episode_no || "1", "集号");
  const segment = safeId(inputs.segment, "段号");
  const key = episodeKey(series, episodeNo);
  const label = episodeLabel(series, episodeNo);

  const { doc: existingEpDoc, value: epBefore } = await loadDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
  );
  if (!existingEpDoc || !existingEpDoc.value) {
    throw new Error("未找到这一集，请先建集并出片");
  }
  const { value: seriesDoc } = await loadDoc(framework, seriesStoreKey(series), () => createEmptySeries(series));
  const inherited = resolveInheritedContext(inputs, epBefore, seriesDoc);

  const segRec = epBefore.segments?.[segment];
  if (!segRec) {
    throw new Error(`未找到分段 ${segment}，请先运行分镜拆段或出这一段`);
  }

  const takes = legacyTakes(segRec);
  const requestedTakeId = typeof inputs.take_id === "string" ? inputs.take_id.trim() : "";
  const targetTake = requestedTakeId
    ? takes.find((t) => t.takeId === requestedTakeId)
    : (takes.find((t) => t.takeId === segRec.activeTakeId) || takes.slice().reverse().find((t) => t.status === "completed") || null);

  if (requestedTakeId && !targetTake) {
    throw new Error(`未找到分段 ${segment} 的版本 ${requestedTakeId}`);
  }

  const dirCtx = buildSegmentDirectorContext(epBefore, segment, sortSegmentIds);
  const prevEvidence = resolvePreviousSegmentLastFrame(epBefore, segment);
  const prevRec = prevEvidence ? { ...epBefore.segments[prevEvidence.prevSegment], lastFrame: prevEvidence.lastFrame } : null;
  const treatmentBlock = formatDirectorTreatmentBlock({
    directorStyle: inherited.director_style,
    directorTreatment: inherited.director_treatment,
  });

  const notes = typeof inputs.director_notes === "string" ? inputs.director_notes.trim() : "";
  const rawVerdict = typeof inputs.review_verdict === "string" ? inputs.review_verdict.trim().toLowerCase() : "";
  const verdict = rawVerdict === "pass" || rawVerdict === "approved"
    ? "pass"
    : (rawVerdict === "retake" || rawVerdict === "revise" || notes ? "retake" : "");
  const rawScope = typeof inputs.review_scope === "string" ? inputs.review_scope.trim().toLowerCase() : "";
  const requestedScope = (rawScope === "agent_auto" || rawScope === "human_audio" || rawScope === "full")
    ? rawScope
    : "full";

  let savedReview = segRec.director_review || null;
  const reviewingTakeId = targetTake?.takeId || segRec.activeTakeId || null;
  const isReviewingActiveTake = !segRec.activeTakeId || !reviewingTakeId || reviewingTakeId === segRec.activeTakeId;
  let storedVisualReview = targetTake?.visualReview
    || (isReviewingActiveTake ? (segRec.visualReview || segRec.visual_review || null) : null);
  let visualReviewSkippedReason = null;
  let storedAudioReview = targetTake?.audioReview
    || (isReviewingActiveTake ? (segRec.audioReview || null) : null);
  let audioReviewSkippedReason = null;

  if (inputs.auto_review === true && targetTake) {
    const [vr, ar] = await Promise.all([
      runAutoVisualReview({
        framework,
        series,
        episodeNo,
        segment,
        take: targetTake,
        segRec,
        log,
      }),
      runAutoAudioReview({
        framework,
        series,
        episodeNo,
        segment,
        take: targetTake,
        segRec,
        log,
      }),
    ]);
    if (vr.ok) storedVisualReview = vr;
    else if (vr.skippedReason) visualReviewSkippedReason = vr.skippedReason;
    if (ar.ok) storedAudioReview = ar;
    else if (ar.skippedReason) audioReviewSkippedReason = ar.skippedReason;

    if (vr.ok || ar.ok) {
      const autoEntry = (!notes && !verdict)
        ? buildAutoReviewEntry({ takeId: reviewingTakeId, visual: vr, audio: ar })
        : null;
      let stampedAutoReview = false;
      const { value: vrEp } = await updateDoc(
        framework,
        episodeStoreKey(series, episodeNo),
        () => createEmptyEpisode(series, episodeNo),
        (ep) => {
          const targetRec = ep.segments?.[segment];
          if (!targetRec) return;
          const histTake = Array.isArray(targetRec.takes)
            ? targetRec.takes.find((item) => item.takeId === reviewingTakeId)
            : null;
          if (vr.ok) {
            if (histTake) histTake.visualReview = vr;
            if (isReviewingActiveTake) targetRec.visualReview = vr;
          }
          if (ar.ok) {
            if (histTake) histTake.audioReview = ar;
            if (isReviewingActiveTake) targetRec.audioReview = ar;
          }
          if (isReviewingActiveTake) {
            if (autoEntry && !hasManualReviewForTake(targetRec.director_review, reviewingTakeId)) {
              targetRec.director_review = autoEntry;
              stampedAutoReview = true;
            }
          } else if (autoEntry && histTake && !hasManualReviewForTake(histTake.director_review, reviewingTakeId)) {
            histTake.director_review = autoEntry;
            stampedAutoReview = true;
          }
        },
        log,
      );
      await syncSummary(framework, vrEp, log, seriesDoc);
      if (stampedAutoReview && autoEntry) savedReview = autoEntry;
      log?.("info", "自动视听审片完成", {
        episode: label,
        segment,
        takeId: reviewingTakeId,
        visualPassed: vr.ok ? vr.passed : null,
        audioPassed: ar.ok ? ar.passed : null,
        stampedAutoReview,
      });
    }
  }

  if (notes || verdict) {
    const effectiveVerdict = verdict || "retake";
    const nowIso = new Date().toISOString();
    const effectiveScope = effectiveVerdict === "pass"
      ? (requestedScope === "agent_auto" ? "agent_auto" : "full")
      : requestedScope;
    const reviewEntry = {
      takeId: reviewingTakeId,
      verdict: effectiveVerdict,
      reviewScope: effectiveScope,
      agentVerified: effectiveVerdict === "pass",
      humanAudioVerified: effectiveVerdict === "pass" && effectiveScope === "full",
      ...(effectiveVerdict === "pass" && requestedScope === "human_audio" ? { humanAudioSignedOffAt: nowIso } : {}),
      director_notes: notes,
      pendingRetake: effectiveVerdict === "retake" && Boolean(notes),
      consumedByTakeId: null,
      at: nowIso,
    };
    const { value: updatedEp } = await updateDoc(
      framework,
      episodeStoreKey(series, episodeNo),
      () => createEmptyEpisode(series, episodeNo),
      (ep) => {
        if (!ep.segments || typeof ep.segments !== "object") ep.segments = {};
        if (!ep.segments[segment]) return;
        const targetRec = ep.segments[segment];
        if (isReviewingActiveTake) {
          targetRec.director_review = reviewEntry;
        } else if (Array.isArray(targetRec.takes)) {
          const histTake = targetRec.takes.find((t) => t.takeId === reviewingTakeId);
          if (histTake) histTake.director_review = reviewEntry;
        }
      },
      log,
    );
    await syncSummary(framework, updatedEp, log, seriesDoc);
    savedReview = reviewEntry;
    log?.("info", "已记录导演审片与讲戏意见", { episode: label, segment, verdict: reviewEntry.verdict });
  }

  const evidence = targetTake ?? segRec;
  // Never borrow another take's frames. Legacy trim records may contain source frames.
  const previewFrames = !evidence.trim && Array.isArray(evidence.previewFrames) ? evidence.previewFrames : [];
  const endEvidence = takeEndEvidence(evidence);
  const lastFrame = endEvidence?.lastFrame || null;
  const contactSheet = evidence.trim ? null : (evidence.contactSheet || null);
  const openingSheet = evidence.trim ? null : (evidence.openingSheet || null);
  const qc = evidence.trim && !evidence.trim.qcFromEditedFile ? null : (evidence.qc || null);
  const videoFiles = evidence.trim ? (evidence.trimmedFile ? [evidence.trimmedFile] : [])
    : (Array.isArray(evidence.files) ? evidence.files : []);
  const storyboardImage = segRec.storyboard_image || segRec.keyframe_image || null;
  const speakers = Array.isArray(segRec.speakers) ? segRec.speakers : [];
  const seriesPrefix = `${series}-`;
  const audioRefSummary = (Array.isArray(inherited.character_assets) ? inherited.character_assets : [])
    .filter((c) => {
      if (!c || typeof c !== "object") return false;
      if (!speakers.length) return true;
      const keyName = extractAssetEntityKey(c, series);
      const baseName = keyName.includes("::") ? keyName.split("::")[0] : keyName;
      if (!baseName) return false;
      return speakers.some((sp) => {
        const spLow = String(sp || "").trim().toLowerCase();
        return spLow && (spLow === baseName || spLow.includes(baseName) || baseName.includes(spLow));
      });
    })
    .map((c) => {
      const rawName = String(c.assetName || c.name || "");
      return {
        name: rawName.startsWith(seriesPrefix) ? rawName.slice(seriesPrefix.length) : rawName,
        hasVoice: Boolean(c.voiceRef),
        ...(c.voiceRef ? { voiceRef: c.voiceRef } : {}),
        ...(c.voiceNote ? { voiceNote: c.voiceNote } : {}),
      };
    });
  const effectiveTakeId = targetTake?.takeId || segRec.activeTakeId || null;
  const reviewCandidate = {
    ...segRec,
    activeTakeId: effectiveTakeId,
    status: targetTake?.status || segRec.status || "draft",
    director_review: savedReview,
    ...(storedVisualReview ? { visualReview: storedVisualReview } : {}),
    ...(storedAudioReview ? { audioReview: storedAudioReview } : {}),
  };
  const reviewStatus = resolveSegmentReviewStatus(reviewCandidate);
  const reviewBreakdown = resolveSegmentReviewBreakdown(reviewCandidate);
  const styleLockInfo = buildStyleLockBlock({
    style: inherited.style,
    styleLock: inherited.style_lock,
    styleNegative: inherited.style_negative,
  });
  const auditChecklist = buildReviewAuditChecklist(segRec, prevRec, qc, styleLockInfo);

  return {
    outputs: {
      action: "review_segment",
      episode: label,
      episodeKey: key,
      segment,
      takeId: effectiveTakeId,
      status: targetTake?.status || segRec.status || "draft",
      reviewStatus,
      reviewBreakdown,
      position: dirCtx.position,
      directorStyle: inherited.director_style || "",
      directorTreatment: treatmentBlock,
      directorMeta: segRec.director || null,
      brief: segRec.brief || "",
      videoFiles,
      ...(storyboardImage ? { storyboardImage } : {}),
      ...(audioRefSummary.length ? { audioRefSummary } : {}),
      ...(evidence.trim ? { frameNote: "裁切版未重新抽取关键帧，请以裁后视频审片，不使用原版尾帧续拍。" } : {}),
      previewFrames,
      lastFrame,
      ...(openingSheet ? { openingSheet } : {}),
      ...(contactSheet ? { contactSheet } : {}),
      ...(qc ? { qc } : {}),
      prevSegment: dirCtx.prevSegment,
      prevLastFrame: prevEvidence?.lastFrame || null,
      ...(prevEvidence ? { prevFrameEvidence: prevEvidence.exactEnd ? "decoded_final" : "legacy_near_end_sample" } : {}),
      ...(endEvidence ? { endFrameEvidence: endEvidence.exactEnd ? "decoded_final" : "legacy_near_end_sample" } : {}),
      auditChecklist,
      directorReview: savedReview,
      ...(storedVisualReview ? { visualReview: storedVisualReview, visualReviewSummary: compactVisualReview(storedVisualReview) } : {}),
      ...(visualReviewSkippedReason ? { visualReviewSkippedReason } : {}),
      ...(storedAudioReview ? { audioReview: storedAudioReview, audioReviewSummary: compactAudioReview(storedAudioReview) } : {}),
      ...(audioReviewSkippedReason ? { audioReviewSkippedReason } : {}),
      nextActionHint: reviewStatus === "passed"
        ? `分段 ${segment} 当前版本已完成全部审片签收；可调用 inspect_episode 查看下一步分段或整集合片。`
        : reviewStatus === "agent_passed"
          ? `分段 ${segment} 已通过 Agent 自动核验（agent_auto），音色/情绪/BGM 仍待可选人工实听（voiceVerified=false / bgmVerified=false）；可直接调用 assemble_episode(review_gate='agent_auto') 合片，或人工实听后调用 review_segment(review_verdict='pass', review_scope='human_audio') 升级为完整签收。`
          : savedReview?.pendingRetake
            ? `已保存返工讲戏指令；直接调用 produce_segment（segment="${segment}"）即可自动带入该指令重拍。`
            : reviewStatus === "retake"
              ? `分段 ${segment} 已标记为待重拍；请调整参数或补充 director_notes 后调用 produce_segment（segment="${segment}"）重拍。`
              : "请查看 openingSheet（前 3 秒 4fps 密集帧）、contactSheet、对照 storyboardImage，结合自动视觉与声音审片结果（声音审片仅核对音轨信号与对白文字）。纯 MCP Agent 完成画面/ASR/信号 QC 核验后可传 review_verdict='pass' + review_scope='agent_auto'；人工实听确认音色一致性、情绪与无配乐后传 review_verdict='pass'（或 review_scope='human_audio'）；发现缺陷传 review_verdict='retake' + director_notes。",
    },
  };
}
