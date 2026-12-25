import {
  buildReviewAuditChecklist,
  buildSegmentDirectorContext,
  buildStyleLockBlock,
  formatDirectorTreatmentBlock,
} from "../director.mjs";
import {
  createEmptyEpisode,
  createEmptySeries,
  episodeKey,
  episodeLabel,
  episodeStoreKey,
  legacyTakes,
  loadDoc,
  resolveInheritedContext,
  resolvePreviousSegmentLastFrame,
  takeEndEvidence,
  safeId,
  seriesStoreKey,
  sortSegmentIds,
  syncSummary,
  updateDoc,
} from "../state.mjs";

/**
 * 导演审片回放与返工讲戏（review_segment）：
 * 1. 回传指定分段（或 take_id）的首/中/尾关键帧、上一段尾帧对比、本段导演调度意图与审片核验清单；
 * 2. 若传入 director_notes（导演现场讲戏/返工修改指令）或 review_verdict，则持久化记录到该分段，
 *    下一次调用 run_segment 时将自动带入该返工指令，形成「拍 → 看片 → 讲戏重拍」闭环。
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

  let savedReview = segRec.director_review || null;
  if (notes || verdict) {
    const reviewEntry = {
      takeId: targetTake?.takeId || segRec.activeTakeId || null,
      verdict: verdict || "retake",
      director_notes: notes,
      pendingRetake: (verdict || "retake") === "retake" && Boolean(notes),
      consumedByTakeId: null,
      at: new Date().toISOString(),
    };
    const { value: updatedEp } = await updateDoc(
      framework,
      episodeStoreKey(series, episodeNo),
      () => createEmptyEpisode(series, episodeNo),
      (ep) => {
        if (!ep.segments || typeof ep.segments !== "object") ep.segments = {};
        if (!ep.segments[segment]) return;
        ep.segments[segment].director_review = reviewEntry;
      },
      log,
    );
    await syncSummary(framework, updatedEp, log);
    savedReview = reviewEntry;
    log?.("info", "已记录导演审片与讲戏意见", { episode: label, segment, verdict: reviewEntry.verdict });
  }

  const evidence = targetTake ?? segRec;
  // Never borrow another take's frames. Legacy trim records may contain source frames.
  const previewFrames = !evidence.trim && Array.isArray(evidence.previewFrames) ? evidence.previewFrames : [];
  const endEvidence = takeEndEvidence(evidence);
  const lastFrame = endEvidence?.lastFrame || null;
  const contactSheet = evidence.trim ? null : (evidence.contactSheet || null);
  const qc = evidence.trim && !evidence.trim.qcFromEditedFile ? null : (evidence.qc || null);
  const videoFiles = evidence.trim ? (evidence.trimmedFile ? [evidence.trimmedFile] : [])
    : (Array.isArray(evidence.files) ? evidence.files : []);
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
      takeId: targetTake?.takeId || segRec.activeTakeId || null,
      status: targetTake?.status || segRec.status || "draft",
      position: dirCtx.position,
      directorStyle: inherited.director_style || "",
      directorTreatment: treatmentBlock,
      directorMeta: segRec.director || null,
      brief: segRec.brief || "",
      videoFiles,
      ...(evidence.trim ? { frameNote: "裁切版未重新抽取关键帧，请以裁后视频审片，不使用原版尾帧续拍。" } : {}),
      previewFrames,
      lastFrame,
      ...(contactSheet ? { contactSheet } : {}),
      ...(qc ? { qc } : {}),
      prevSegment: dirCtx.prevSegment,
      prevLastFrame: prevEvidence?.lastFrame || null,
      ...(prevEvidence ? { prevFrameEvidence: prevEvidence.exactEnd ? "decoded_final" : "legacy_near_end_sample" } : {}),
      ...(endEvidence ? { endFrameEvidence: endEvidence.exactEnd ? "decoded_final" : "legacy_near_end_sample" } : {}),
      auditChecklist,
      directorReview: savedReview,
      nextActionHint: savedReview?.pendingRetake
        ? `已保存返工讲戏指令；直接调用 produce_segment（segment="${segment}"）即可自动带入该指令重拍。`
        : "请查看 previewFrames（首/中/尾帧）与视频核验以上审片项；如需重拍，可传入 director_notes 调用 review_segment 记录意见，或直接带 director_notes 调用 produce_segment 重拍。",
    },
  };
}
