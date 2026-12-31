/**
 * 30 秒内带货视频合片与零渲染剪辑工程导出（assemble_video / export_editing_plan）。
 *
 * 复用宿主 episode-video Concat 导出器（支持压屏字幕、B-roll 外轨画外音、轻 BGM、.otio 工程导出）。
 */
import { parseJsonArray } from "../sdk.mjs";
import {
  creatorStoreKey,
  loadDoc,
  normalizeId,
  normalizeVideoNo,
  productStoreKey,
  resolveActiveClipTake,
  saveDocCas,
  summarizeVideo,
  updateSummary,
  videoStoreKey,
} from "../state.mjs";

function buildAutoOverlays(clipsMeta) {
  const overlays = [];
  let cursor = 0;
  for (const item of clipsMeta) {
    const dur = Number(item.durationSeconds || 5);
    const text = String(item.spokenLine || "").trim();
    if (text) {
      overlays.push({
        text,
        segment: item.clipId,
        autoSegmentSubtitle: true,
        startSec: Math.round(cursor * 100) / 100,
        endSec: Math.round((cursor + dur) * 100) / 100,
        position: "bottom",
      });
    }
    cursor += dur;
  }
  return overlays;
}

async function prepareExport(framework, inputs) {
  const productId = normalizeId(inputs.product_id || inputs.product, "product_id");
  const videoNo = normalizeVideoNo(inputs.video_no || "v01");
  const vKey = videoStoreKey(productId, videoNo);
  const vLoaded = await loadDoc(framework, vKey);
  if (!vLoaded.exists || !vLoaded.value) {
    throw new Error(`未找到带货视频：${productId} / ${videoNo}`);
  }
  const video = vLoaded.value;
  const order = Array.isArray(video.clipOrder) ? video.clipOrder : Object.keys(video.clips || {});
  if (!order.length) {
    throw new Error(`视频 ${productId}/${videoNo} 尚未配置镜头`);
  }

  const segments = [];
  const clipsMeta = [];
  const dubTracks = [];
  const missing = [];
  let cursor = 0;

  for (const cid of order) {
    const clip = video.clips?.[cid];
    if (!clip) continue;
    const active = resolveActiveClipTake(clip);
    if (!active?.video || !active?.sceneRunId) {
      missing.push(cid);
      continue;
    }
    const dur = Number(active.qc?.probe?.durationSec || active.durationSeconds || clip.durationSeconds || 5);
    segments.push({
      segment: cid,
      runId: active.sceneRunId,
      files: [active.video],
    });
    clipsMeta.push({
      clipId: cid,
      durationSeconds: dur,
      spokenLine: clip.spokenLine || "",
      audioModeUsed: active.audioModeUsed || "native",
    });
    // 若 B-roll 静音/画外音镜配置了外轨配音，自动挂到 dubTracks 轨
    if ((active.audioModeUsed === "silent" || active.audioModeUsed === "voiceover") && clip.voiceTrack?.audio) {
      dubTracks.push({
        audio: clip.voiceTrack.audio,
        startSec: Math.round(cursor * 100) / 100,
        volume: 1.0,
        replaceMode: "mix",
      });
    }
    cursor += dur;
  }

  if (missing.length) {
    throw new Error(`以下镜头尚未出片，无法合片：${missing.join("、")}`);
  }

  const explicitOverlays = inputs.overlays !== undefined ? parseJsonArray(inputs.overlays, "overlays") : [];
  const autoSubtitles = inputs.auto_subtitles !== false;
  const overlays = explicitOverlays.length ? explicitOverlays : (autoSubtitles ? buildAutoOverlays(clipsMeta) : []);

  const plan = {
    kind: "episode-video",
    title: `${video.title || productId} ${videoNo}`,
    segments,
    ...(overlays.length ? { overlays } : {}),
    ...(dubTracks.length ? { dubTracks } : {}),
    ...(video.bgm?.audio ? { bgmAudio: video.bgm.audio, bgmVolume: 0.14 } : {}),
  };

  return { productId, videoNo, vKey, vLoaded, video, order, segments, clipsMeta, plan };
}

export async function assembleVideo({ framework, inputs, log }) {
  const prep = await prepareExport(framework, inputs);
  const exportBackend = String(inputs.export_backend || "concat").trim().toLowerCase() === "ffmpeg" ? "ffmpeg" : "concat";
  const exportPlan = {
    ...prep.plan,
    exportBackend,
    ...(exportBackend === "concat" ? { exportBackendFallback: true } : {}),
    ...(inputs.emit_editing_plan === true ? { emitEditingPlan: true } : {}),
    ...(inputs.emit_otio === true ? { emitOtio: true } : {}),
  };

  const result = await framework.localExport.writePlan(exportPlan);
  const current = await loadDoc(framework, prep.vKey);
  if (current.revision !== prep.vLoaded.revision) {
    throw new Error("合片期间视频账本发生变化，请按当前选片重新合片");
  }

  const mergedUrl = result.url || result.file || null;
  current.value.mergedFile = mergedUrl;
  current.value.mergedAt = new Date().toISOString();
  current.value.mergedClips = prep.order;
  if (result.qc) current.value.mergedQc = result.qc;
  if (result.editingPlan) {
    current.value.lastEditingPlan = result.editingPlan;
    current.value.lastEditingPlanAt = current.value.mergedAt;
  }

  await saveDocCas(framework, prep.vKey, current.value, prep.vLoaded.revision);
  const pLoaded = await loadDoc(framework, productStoreKey(prep.productId));
  const cLoaded = current.value.creatorId
    ? await loadDoc(framework, creatorStoreKey(current.value.creatorId))
    : { exists: false, value: null };
  const videoSummary = summarizeVideo(current.value, {
    productName: pLoaded.value?.name || prep.productId,
    creatorName: cLoaded.value?.name || current.value.creatorId,
  });
  await updateSummary(framework, (summary) => {
    summary.videos[prep.vKey] = videoSummary;
  });

  log?.("info", "UGC 带货成片合成完成", {
    productId: prep.productId,
    videoNo: prep.videoNo,
    clips: prep.order,
    mode: result.mode || exportBackend,
  });

  return {
    outputs: {
      action: "assemble_video",
      productId: prep.productId,
      videoNo: prep.videoNo,
      file: mergedUrl,
      videos: mergedUrl ? [mergedUrl] : [],
      clipCount: prep.order.length,
      qc: result.qc || null,
      editingPlan: result.editingPlan || null,
      videoSummary,
    },
  };
}

export async function exportEditingPlan({ framework, inputs, log }) {
  const prep = await prepareExport(framework, inputs);
  const exportPlan = {
    ...prep.plan,
    planOnly: true,
    emitEditingPlan: true,
    emitOtio: inputs.emit_otio !== false,
  };

  const result = await framework.localExport.writePlan(exportPlan);
  const current = await loadDoc(framework, prep.vKey);
  if (current.revision !== prep.vLoaded.revision) {
    throw new Error("导出剪辑工程期间视频账本发生变化，请重试");
  }
  current.value.lastEditingPlan = result.editingPlan || result;
  current.value.lastEditingPlanAt = new Date().toISOString();
  await saveDocCas(framework, prep.vKey, current.value, prep.vLoaded.revision);

  log?.("info", "UGC 零渲染剪辑工程导出完成", {
    productId: prep.productId,
    videoNo: prep.videoNo,
    clips: prep.order,
  });

  return {
    outputs: {
      action: "export_editing_plan",
      productId: prep.productId,
      videoNo: prep.videoNo,
      editingPlan: result.editingPlan || null,
      otio: result.otio || null,
    },
  };
}
