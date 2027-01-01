import { runBoundScene } from "../sdk.mjs";
import { createEmptyEpisode, episodeKey, episodeLabel, episodeStoreKey, legacyTakes, loadDoc, pruneTakes, safeId, snapshotTake, syncSummary, updateDoc } from "../state.mjs";

export async function selectTake({ framework, inputs, log }) {
  const series = safeId(inputs.series, "剧集名");
  const episodeNo = safeId(inputs.episode_no, "集号");
  const segment = safeId(inputs.segment, "段号");

  const { value: epDoc, result } = await updateDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
    (ep) => {
      const record = ep.segments?.[segment];
      if (!record) throw new Error("分段不存在：" + segment);
      const takes = legacyTakes(record);
      const take = takes.find(item => item.takeId === inputs.take_id);
      if (!take) throw new Error("历史版本不存在：" + inputs.take_id);
      if (take.status !== "completed") throw new Error("只能选择已完成的历史版本");
      record.takes = takes;
      snapshotTake(record, take);
      record.error = null;
      return { action: "select_take", takeId: take.takeId };
    },
    log,
  );
  await syncSummary(framework, epDoc, log);
  return result;
}

export async function upscaleSegment({ framework, inputs, log, runId }) {
  const series = safeId(inputs.series, "剧集名");
  const episodeNo = safeId(inputs.episode_no, "集号");
  const segment = safeId(inputs.segment, "段号");
  const label = episodeLabel(series, episodeNo);

  const { value: epBefore } = await loadDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
  );
  const record = epBefore.segments?.[segment];
  if (!record || record.status !== "completed" || !Array.isArray(record.files) || !record.files.length) {
    throw new Error("请先完成该分段的视频生成，再执行后处理超分：" + segment);
  }

  let sourceVideo = record.files[0];
  let interpolatedRunId = null;
  if (inputs.target_fps) {
    log("info", "开始分段视频补帧", { episode: label, segment, target_fps: Number(inputs.target_fps) });
    const interpRes = await runBoundScene(framework, {
      scene: "interpolate",
      inputValues: {
        video: [sourceVideo],
        target_fps: Number(inputs.target_fps),
      },
      title: label + " " + segment + " 补帧",
    });
    const interpMedia = interpRes.get("result") || interpRes.get("interpolated") || interpRes.videos;
    const interpList = Array.isArray(interpMedia) ? interpMedia : interpMedia ? [interpMedia] : [];
    if (!interpList.length) throw new Error("视频补帧完成但未返回补帧视频");
    sourceVideo = interpList[0];
    interpolatedRunId = interpRes.runId;
  }

  log("info", "开始分段视频超分", { episode: label, segment });
  const res = await runBoundScene(framework, {
    scene: "upscale",
    inputValues: {
      video: [sourceVideo],
    },
    title: label + " " + segment + (interpolatedRunId ? " 超分补帧" : " 超分"),
  });

  const upscaled = res.get("result") || res.get("upscaled") || res.videos;
  const upscaledList = Array.isArray(upscaled) ? upscaled : upscaled ? [upscaled] : [];
  if (!upscaledList.length) throw new Error("视频后处理完成但未返回超分视频");

  const { value: epDoc } = await updateDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
    (ep) => {
      if (!ep.segments || typeof ep.segments !== "object") ep.segments = {};
      const seg = ep.segments[segment];
      if (!seg) return;
      const takeId = crypto.randomUUID();
      const takes = legacyTakes(seg);
      const take = {
        takeId,
        at: new Date().toISOString(),
        status: "completed",
        packageRunId: runId,
        sceneRunId: res.runId,
        files: upscaledList,
        outputs: res.outputs,
        upscaledFile: upscaledList[0],
        error: null,
        ...(seg.productionRoute ? { productionRoute: seg.productionRoute } : {}),
        ...(seg.panelSplitMode ? { panelSplitMode: seg.panelSplitMode } : {}),
        wroteScript: false,
      };
      takes.push(take);
      pruneTakes(takes);
      seg.takes = takes;
      snapshotTake(seg, take);
    },
    log,
  );
  await syncSummary(framework, epDoc, log);

  return {
    outputs: {
      action: "upscale_segment",
      episode: label,
      episodeKey: episodeKey(series, episodeNo),
      segment,
      sceneRunId: res.runId,
      result: upscaledList,
    },
  };
}

export async function trimTake({ framework, inputs, log, runId }) {
  const series = safeId(inputs.series, "剧集名");
  const episodeNo = safeId(inputs.episode_no, "集号");
  const segment = safeId(inputs.segment, "段号");
  const label = episodeLabel(series, episodeNo);

  const { doc, value: epBefore } = await loadDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
  );
  if (!doc || !doc.value || doc.value.deleted) {
    throw new PreflightError("EPISODE_NOT_FOUND", `未找到分集档案：${label}`, {
      fixHint: "请先创建该分集并完成分段出片后再执行裁切。",
    });
  }
  const record = epBefore.segments?.[segment];
  if (!record) {
    throw new PreflightError("SEGMENT_NOT_FOUND", `分段不存在：${segment}`, {
      fixHint: "请先运行 produce_segment 生成该分段视频。",
    });
  }
  const takes = legacyTakes(record);
  const targetTakeId = inputs.take_id ? String(inputs.take_id).trim() : (record.activeTakeId || "");
  const sourceTake = takes.find((item) => item.takeId === targetTakeId)
    || takes.slice().reverse().find((item) => item.status === "completed");
  if (!sourceTake || sourceTake.status !== "completed" || !sourceTake.sceneRunId || !Array.isArray(sourceTake.files) || !sourceTake.files.length) {
    throw new PreflightError("TAKE_NOT_READY", `分段 ${segment} 没有可裁切的已完成版本`, {
      fixHint: "请先完成该分段的视频生成，或传入一个 status=completed 的 take_id。",
    });
  }

  const rawTrimStart = inputs.trim_start ?? inputs.in_sec;
  const rawTrimEnd = inputs.trim_end ?? inputs.out_sec;
  const rawTrimTail = inputs.trim_tail_sec;
  const rawDuration = inputs.duration_sec;

  const trimStart = rawTrimStart !== undefined && rawTrimStart !== null && rawTrimStart !== ""
    ? Number(rawTrimStart)
    : 0;
  if (!Number.isFinite(trimStart) || trimStart < 0) {
    throw new PreflightError("INVALID_TRIM_RANGE", `无效的起始裁切时间 trim_start=${rawTrimStart}`, {
      fixHint: "trim_start 必须为 >= 0 的数字（秒）。",
      suggestedInputs: { trim_start: 0 },
    });
  }

  const baseDuration = Number(
    sourceTake.qc?.probe?.durationSec
    ?? sourceTake.qc?.durationSec
    ?? record.qc?.probe?.durationSec
    ?? record.qc?.durationSec
    ?? record.target_seconds,
  );
  const hasKnownDuration = Number.isFinite(baseDuration) && baseDuration > 0;

  let trimEnd = null;
  let durationSec = null;
  let trimTailSec = null;

  if (rawTrimEnd !== undefined && rawTrimEnd !== null && rawTrimEnd !== "") {
    trimEnd = Number(rawTrimEnd);
    if (!Number.isFinite(trimEnd) || trimEnd <= trimStart) {
      throw new PreflightError(
        "INVALID_TRIM_RANGE",
        `无效的结束裁切时间 trim_end=${rawTrimEnd}（必须大于 trim_start=${trimStart}）`,
        {
          fixHint: `请设置 trim_end > ${trimStart}（例如切掉尾部崩坏帧可传 trim_tail_sec=1.5）。`,
        },
      );
    }
  } else if (rawTrimTail !== undefined && rawTrimTail !== null && rawTrimTail !== "") {
    trimTailSec = Number(rawTrimTail);
    if (!Number.isFinite(trimTailSec) || trimTailSec <= 0) {
      throw new PreflightError("INVALID_TRIM_RANGE", `无效的切尾秒数 trim_tail_sec=${rawTrimTail}`, {
        fixHint: "trim_tail_sec 必须为正数（例如 1.5 表示切掉最后 1.5 秒）。",
        suggestedInputs: { trim_tail_sec: 1.5 },
      });
    }
    if (!hasKnownDuration) {
      throw new PreflightError(
        "UNKNOWN_SOURCE_DURATION",
        `无法自动计算切尾时间：分段 ${segment} 缺少源视频时长元数据`,
        {
          fixHint: "请改传明确的 trim_end 或 duration_sec（秒）。",
        },
      );
    }
    trimEnd = Number((baseDuration - trimTailSec).toFixed(3));
    if (trimEnd <= trimStart + 0.1) {
      throw new PreflightError(
        "INVALID_TRIM_RANGE",
        `切尾 ${trimTailSec}s 后剩余时长过短（原时长 ${baseDuration}s，trim_start=${trimStart}s）`,
        {
          fixHint: `请减小 trim_tail_sec（需小于 ${Math.max(0.2, Number((baseDuration - trimStart - 0.2).toFixed(2)))} 秒）。`,
        },
      );
    }
  } else if (rawDuration !== undefined && rawDuration !== null && rawDuration !== "") {
    durationSec = Number(rawDuration);
    if (!Number.isFinite(durationSec) || durationSec <= 0) {
      throw new PreflightError("INVALID_TRIM_RANGE", `无效的保留时长 duration_sec=${rawDuration}`, {
        fixHint: "duration_sec 必须为正数（秒）。",
      });
    }
    trimEnd = Number((trimStart + durationSec).toFixed(3));
  }

  if (trimStart === 0 && trimEnd == null && durationSec == null) {
    throw new PreflightError(
      "MISSING_TRIM_RANGE",
      "trim_take 至少需要提供 trim_start、trim_end、trim_tail_sec 或 duration_sec 之一",
      {
        fixHint: "例如切掉尾部 1.5 秒可传 trim_tail_sec=1.5，或精确保留 0.5–8.0 秒传 trim_start=0.5, trim_end=8.0。",
        suggestedInputs: { trim_tail_sec: 1.5 },
      },
    );
  }

  const effectiveDurationSec = trimEnd != null
    ? Number((trimEnd - trimStart).toFixed(3))
    : (hasKnownDuration ? Number(Math.max(0.1, baseDuration - trimStart).toFixed(3)) : null);

  let exportResult = null;
  if (typeof framework?.localExport?.writePlan === "function") {
    exportResult = await framework.localExport.writePlan({
      kind: "episode-video",
      title: `${label} ${segment} 裁切`,
      segments: [
        {
          runId: sourceTake.sceneRunId,
          files: sourceTake.files,
          ...(trimStart > 0 ? { trimStart } : {}),
          ...(trimEnd != null ? { trimEnd } : {}),
          ...(durationSec != null ? { durationSec } : {}),
        },
      ],
      audioLimiter: false,
    });
  }

  const trimmedFile = exportResult?.url ? { url: exportResult.url, kind: "video" } : null;
  const trimSpec = {
    trimStart,
    ...(trimEnd != null ? { trimEnd } : {}),
    ...(effectiveDurationSec != null ? { durationSec: effectiveDurationSec } : {}),
    ...(trimTailSec != null ? { trimTailSec } : {}),
    sourceTakeId: sourceTake.takeId,
    ...(exportResult?.qc ? { qcFromEditedFile: true } : {}),
    trimmedAt: new Date().toISOString(),
    ...(typeof inputs.note === "string" && inputs.note.trim() ? { note: inputs.note.trim().slice(0, 200) } : {}),
  };

  const newTakeId = crypto.randomUUID();
  const { value: updatedEp } = await updateDoc(
    framework,
    episodeStoreKey(series, episodeNo),
    () => createEmptyEpisode(series, episodeNo),
    (ep) => {
      const seg = ep.segments?.[segment];
      if (!seg) return;
      const segTakes = legacyTakes(seg);
      const nextTake = {
        takeId: newTakeId,
        at: new Date().toISOString(),
        status: "completed",
        packageRunId: runId || sourceTake.packageRunId,
        sceneRunId: sourceTake.sceneRunId,
        files: sourceTake.files,
        outputs: sourceTake.outputs || [],
        // Source keyframes, contact sheet and QC describe another edit.
        previewFrames: [],
        lastFrame: null,
        ...(exportResult?.qc ? { qc: exportResult.qc } : {}),
        trim: trimSpec,
        ...(trimmedFile ? { trimmedFile } : {}),
        trimmedFromTakeId: sourceTake.takeId,
        ...(sourceTake.productionRoute ? { productionRoute: sourceTake.productionRoute } : {}),
        ...(sourceTake.panelSplitMode ? { panelSplitMode: sourceTake.panelSplitMode } : {}),
        wroteScript: false,
        error: null,
      };
      segTakes.push(nextTake);
      pruneTakes(segTakes);
      seg.takes = segTakes;
      snapshotTake(seg, nextTake);
    },
    log,
  );
  await syncSummary(framework, updatedEp, log);

  log?.("info", "分段已完成本地零算力裁切", {
    episode: label,
    segment,
    sourceTakeId: sourceTake.takeId,
    takeId: newTakeId,
    trim: trimSpec,
  });

  const payload = {
    action: "trim_take",
    episode: label,
    episodeKey: episodeKey(series, episodeNo),
    segment,
    takeId: newTakeId,
    sourceTakeId: sourceTake.takeId,
    trim: trimSpec,
    ...(trimmedFile ? { trimmedFile } : {}),
    ...(exportResult?.url ? { trimmedUrl: exportResult.url } : {}),
    ...(exportResult?.qc ? { qc: exportResult.qc } : {}),
  };
  return { ...payload, outputs: payload };
}

