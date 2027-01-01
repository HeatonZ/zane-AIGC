/**
 * 30 秒内带货视频合片与零渲染剪辑工程导出（assemble_video / export_editing_plan）。
 *
 * 复用宿主 episode-video Concat 导出器（支持压屏字幕、B-roll 外轨画外音、轻 BGM、.otio 工程导出）。
 */
import { parseJsonArray, resolveStandardResolution, runBoundScene } from "../sdk.mjs";
import {
  creatorStoreKey,
  loadDoc,
  normalizeId,
  normalizeVideoNo,
  productStoreKey,
  resolveActiveBgmTake,
  resolveActiveClipTake,
  saveDocCas,
  summarizeVideo,
  updateSummary,
  videoStoreKey,
} from "../state.mjs";

const SUBTITLE_SIZE_BASE_768 = {
  small: 38,
  medium: 48,
  large: 54,
  xlarge: 64,
};

function formatSrtTime(sec) {
  const totalMs = Math.max(0, Math.round(Number(sec || 0) * 1000));
  const hrs = Math.floor(totalMs / 3600000);
  const mins = Math.floor((totalMs % 3600000) / 60000);
  const secs = Math.floor((totalMs % 60000) / 1000);
  const ms = totalMs % 1000;
  return `${String(hrs).padStart(2, "0")}:${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")},${String(ms).padStart(3, "0")}`;
}

function buildSrtFromCues(cues) {
  return cues
    .map((c, idx) => `${idx + 1}\n${formatSrtTime(c.startSec)} --> ${formatSrtTime(c.endSec)}\n${c.text}`)
    .join("\n\n");
}

function clampNum(val, min, max, fallback) {
  const n = Number(val);
  if (!Number.isFinite(n)) return fallback;
  return Math.max(min, Math.min(max, n));
}

function resolveSubtitleStyle(inputs, clipsMeta, savedConfig = {}, targetWidth = 0) {
  const probedWidth = clipsMeta.find((c) => Number(c.width) > 0)?.width || 768;
  const refWidth = Number(targetWidth) > 0 ? Number(targetWidth) : probedWidth;
  const scale = Math.max(0.55, Math.min(2.2, refWidth / 768));
  const rawSize = String(inputs.subtitle_size ?? savedConfig.size ?? "large").trim().toLowerCase();
  const numericPx = Number(rawSize);
  let fontSize;
  let sizePreset = "large";
  if (Number.isFinite(numericPx) && numericPx >= 20 && numericPx <= 140) {
    fontSize = Math.round(numericPx);
    sizePreset = `${fontSize}px`;
  } else {
    sizePreset = SUBTITLE_SIZE_BASE_768[rawSize] ? rawSize : "large";
    fontSize = Math.round(SUBTITLE_SIZE_BASE_768[sizePreset] * scale);
  }
  const rawPos = String(inputs.subtitle_position ?? savedConfig.position ?? "bottom").trim().toLowerCase();
  const position = ["bottom", "lower_third", "center", "top", "custom"].includes(rawPos) ? rawPos : "bottom";
  const rawY = inputs.subtitle_y_percent ?? savedConfig.yPercent;
  const yPercent = rawY !== undefined && rawY !== null && rawY !== "" ? Math.round(clampNum(rawY, 5, 95, 84)) : null;
  const rawAlign = String(inputs.subtitle_align ?? savedConfig.align ?? "center").trim().toLowerCase();
  const align = ["center", "left", "right"].includes(rawAlign) ? rawAlign : "center";
  const lineHeight = Math.round(clampNum(inputs.subtitle_line_height ?? savedConfig.lineHeight ?? 1.06, 0.9, 2.0, 1.06) * 100) / 100;
  const maxLines = Math.round(clampNum(inputs.subtitle_max_lines ?? savedConfig.maxLines ?? 2, 1, 3, 2));
  const maxChars = Math.round(clampNum(inputs.subtitle_max_chars ?? savedConfig.maxChars ?? 16, 8, 36, 16));
  const rawStyle = String(inputs.subtitle_style ?? savedConfig.style ?? "bold_outline").trim().toLowerCase();
  const style = ["bold_outline", "yellow_outline", "box", "custom"].includes(rawStyle) ? rawStyle : "bold_outline";
  const rawColor = String(inputs.subtitle_color ?? savedConfig.color ?? "").trim();
  const color = /^#[0-9a-fA-F]{6}$/.test(rawColor) ? rawColor : (style === "yellow_outline" ? "#FFE44D" : "#FFFFFF");
  const borderW = Math.round(clampNum(inputs.subtitle_border_w ?? savedConfig.borderW ?? 4, 0, 10, 4));
  const rawBox = inputs.subtitle_box ?? savedConfig.box;
  const box = typeof rawBox === "boolean" ? rawBox : style === "box";
  return {
    sizePreset,
    fontSize,
    position,
    yPercent,
    align,
    lineHeight,
    maxLines,
    maxChars,
    style,
    color,
    bold: true,
    borderW,
    box,
  };
}

function subtitleDisplayUnits(text) {
  let units = 0;
  for (const ch of String(text || "")) {
    if (/\s/.test(ch)) units += 0.35;
    else if (ch.charCodeAt(0) < 128) units += 0.56;
    else units += 1.0;
  }
  return units;
}

const CJK_CHAR_RE = /[一-鿿]/;
// 英文句号 `.` 后需为空白或结尾才断句，避免把 1.5L / v1.2.3 从小数点处切开。
const SUBTITLE_BREAK_RE = /(?<=[。！？!?；;，,])|(?<=[.])(?=\s|$)/;
export const SUBTITLE_DEFAULT_MAX_WORDS = 7;

function countWords(text) {
  const trimmed = String(text || "").trim();
  return trimmed ? trimmed.split(/\s+/).length : 0;
}

function joinSubtitleChunks(left, right) {
  if (!left) return right;
  if (!right) return left;
  // 中文片段直接拼接，其余（英文/拉丁）相邻片段补空格防粘词
  if (CJK_CHAR_RE.test(left) || CJK_CHAR_RE.test(right)) {
    const needSpace = /[A-Za-z0-9]$/.test(left) && /^[A-Za-z0-9]/.test(right);
    return needSpace ? `${left} ${right}` : `${left}${right}`;
  }
  return `${left} ${right}`;
}

function packWordsWithinBudget(text, maxWords, maxUnits) {
  const words = text.split(/\s+/).filter(Boolean);
  const chunks = [];
  let cur = "";
  for (const word of words) {
    const candidate = cur ? `${cur} ${word}` : word;
    if (cur && (countWords(candidate) > maxWords || subtitleDisplayUnits(candidate) > maxUnits)) {
      chunks.push(cur);
      cur = word;
    } else {
      cur = candidate;
    }
  }
  if (cur) chunks.push(cur);
  return chunks;
}

/**
 * 将较长的口播句按自然标点与语言预算拆成短字幕条：
 * - 中文：沿用 maxCueUnits（显示宽度字数预算）；
 * - 英文：每条默认 ≤ 7 个单词且显示宽度合理，优先标点/空格边界，绝不从单词中间劈开。
 */
export function splitSubtitleSegments(rawText, maxCueUnits = 16, maxWords = SUBTITLE_DEFAULT_MAX_WORDS) {
  const cleaned = String(rawText || "").replace(/\s+/g, " ").trim();
  if (!cleaned) return [];
  const hasCjk = CJK_CHAR_RE.test(cleaned);
  const wordBudget = Math.max(1, Math.round(Number(maxWords) || SUBTITLE_DEFAULT_MAX_WORDS));
  // 英文显示宽度上限：7 个常规英文单词约 20-30 显示单位，放宽到 ≥40 避免长词频繁碎片化
  const latinUnitBudget = Math.max(40, maxCueUnits * 2.6);

  if (hasCjk) {
    if (subtitleDisplayUnits(cleaned) <= maxCueUnits) return [cleaned];
  } else if (countWords(cleaned) <= wordBudget && subtitleDisplayUnits(cleaned) <= latinUnitBudget) {
    return [cleaned];
  }

  const rawParts = cleaned
    .split(SUBTITLE_BREAK_RE)
    .map((s) => s.trim())
    .filter(Boolean);

  // 先把超长片段拆到预算内（英文按词装箱，中文按显示单位拆词/字兜底）
  const atomic = [];
  for (const part of rawParts) {
    if (hasCjk) {
      if (subtitleDisplayUnits(part) <= maxCueUnits) {
        atomic.push(part);
      } else {
        // 中文无标点超长片段按字符单位预算切分
        let buf = "";
        let bufUnits = 0;
        for (const ch of part) {
          const w = subtitleDisplayUnits(ch);
          if (buf && bufUnits + w > maxCueUnits) {
            atomic.push(buf);
            buf = ch;
            bufUnits = w;
          } else {
            buf += ch;
            bufUnits += w;
          }
        }
        if (buf) atomic.push(buf);
      }
    } else if (countWords(part) > wordBudget || subtitleDisplayUnits(part) > latinUnitBudget) {
      atomic.push(...packWordsWithinBudget(part, wordBudget, latinUnitBudget));
    } else {
      atomic.push(part);
    }
  }

  const merged = [];
  for (const part of atomic) {
    const prev = merged[merged.length - 1];
    if (!prev) {
      merged.push(part);
      continue;
    }
    const candidate = joinSubtitleChunks(prev, part);
    const fits = hasCjk
      ? subtitleDisplayUnits(candidate) <= maxCueUnits
      : (countWords(candidate) <= wordBudget && subtitleDisplayUnits(candidate) <= latinUnitBudget);
    const tinyTail = hasCjk && subtitleDisplayUnits(part) <= 4 && subtitleDisplayUnits(candidate) <= maxCueUnits + 4;
    if (fits || tinyTail) {
      merged[merged.length - 1] = candidate;
    } else {
      merged.push(part);
    }
  }
  return merged.length ? merged : [cleaned];
}
function buildSubtitleCues(clipsMeta, maxCueUnits = 16) {
  const cues = [];
  let cursor = 0;
  for (const item of clipsMeta) {
    const dur = Number(item.durationSeconds || 5);
    const text = String(item.subtitleText ?? item.spokenLine ?? "").trim();
    if (text) {
      const parts = splitSubtitleSegments(text, maxCueUnits);
      const weights = parts.map((p) => Math.max(1, subtitleDisplayUnits(p)));
      const totalW = weights.reduce((a, b) => a + b, 0);
      let subCursor = cursor;
      for (let i = 0; i < parts.length; i += 1) {
        const isLast = i === parts.length - 1;
        const sliceDur = isLast ? cursor + dur - subCursor : (dur * weights[i]) / totalW;
        const endSec = isLast ? cursor + dur : subCursor + sliceDur;
        cues.push({
          clipId: item.clipId,
          text: parts[i],
          startSec: Math.round(subCursor * 100) / 100,
          endSec: Math.round(Math.max(subCursor + 0.15, endSec) * 100) / 100,
        });
        subCursor = endSec;
      }
    }
    cursor += dur;
  }
  return cues;
}

function buildAutoOverlays(clipsMeta, subStyle) {
  return buildSubtitleCues(clipsMeta, subStyle.maxChars || 16).map((cue) => ({
    type: "ugc_caption",
    text: cue.text,
    segment: cue.clipId,
    autoSegmentSubtitle: true,
    startSec: cue.startSec,
    endSec: cue.endSec,
    position: subStyle.position === "custom" ? "bottom" : subStyle.position,
    ...(subStyle.yPercent !== null && subStyle.yPercent !== undefined ? { yPercent: subStyle.yPercent } : {}),
    xAlign: subStyle.align || "center",
    lineHeightRatio: subStyle.lineHeight || 1.06,
    maxLines: subStyle.maxLines || 2,
    fontSize: subStyle.fontSize,
    color: subStyle.color,
    bold: subStyle.bold,
    borderW: subStyle.borderW,
    box: subStyle.box,
  }));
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
      ...(active.audioModeUsed === "native" ? { audioMode: "native" } : {}),
    });
    clipsMeta.push({
      clipId: cid,
      durationSeconds: dur,
      width: Number(active.qc?.probe?.width || 0),
      spokenLine: clip.spokenLine || "",
      subtitleText: clip.subtitleText !== undefined && clip.subtitleText !== "" ? clip.subtitleText : (clip.spokenLine || ""),
      audioModeUsed: active.audioModeUsed || "native",
    });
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
  const resolutionSpec = resolveStandardResolution(
    inputs.video_resolution || video.outputResolution,
    video.ratio || "9:16",
    inputs.video_mp,
  );
  const savedSubCfg = video.subtitleConfig && typeof video.subtitleConfig === "object" ? video.subtitleConfig : {};
  const explicitOverlays = inputs.overlays !== undefined ? parseJsonArray(inputs.overlays, "overlays") : [];
  const autoSubtitles =
    typeof inputs.auto_subtitles === "boolean"
      ? inputs.auto_subtitles
      : (savedSubCfg.enabled !== false);
  const subtitleStyle = resolveSubtitleStyle(inputs, clipsMeta, savedSubCfg, resolutionSpec.width);
  const subtitleCues = buildSubtitleCues(clipsMeta, subtitleStyle.maxChars || 16);
  const srt = buildSrtFromCues(subtitleCues);
  const overlays = explicitOverlays.length
    ? explicitOverlays
    : (autoSubtitles ? buildAutoOverlays(clipsMeta, subtitleStyle) : []);

  const activeBgm = inputs.use_bgm === false ? null : resolveActiveBgmTake(video);
  const rawBgmVol = Number(inputs.bgm_volume ?? video.bgmVolume ?? 0.2);
  const bgmVolume = Number.isFinite(rawBgmVol) && rawBgmVol >= 0.05 && rawBgmVol <= 0.6 ? Math.round(rawBgmVol * 100) / 100 : 0.2;
  const hasBgm = Boolean(activeBgm?.audio);

  const plan = {
    kind: "episode-video",
    title: `${video.title || productId} ${videoNo}`,
    targetWidth: resolutionSpec.width,
    targetHeight: resolutionSpec.height,
    scaleMode: "cover",
    segments,
    ...(overlays.length ? { overlays } : {}),
    ...(dubTracks.length ? { dubTracks } : {}),
    ...(hasBgm ? { bgmAudio: activeBgm.audio, bgmVolume } : {}),
  };

  return {
    productId,
    videoNo,
    vKey,
    vLoaded,
    video,
    order,
    segments,
    clipsMeta,
    resolutionSpec,
    subtitleStyle: { ...subtitleStyle, enabled: autoSubtitles },
    srt,
    bgmInfo: {
      applied: hasBgm,
      takeId: activeBgm?.takeId || null,
      audio: activeBgm?.audio || null,
      volume: hasBgm ? bgmVolume : 0,
    },
    plan,
  };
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

  const wantInterpolate = inputs.postproc_interpolate === true;
  const wantUpscale = inputs.postproc_upscale === true;

  const result = await framework.localExport.writePlan(exportPlan);
  let mergedUrl = result.url || result.file || null;
  let effectiveResolution = prep.resolutionSpec;
  const postprocApplied = {
    interpolate60fps: false,
    upscale2k: false,
  };

  if (mergedUrl && wantInterpolate) {
    const interpRes = await runBoundScene(framework, {
      scene: "interpolate",
      inputValues: {
        video: [mergedUrl],
        target_fps: 60,
        trim_frames: 0,
        keep_audio: true,
      },
      expectType: "video_list",
      log,
    });
    if (interpRes.media?.[0]) {
      mergedUrl = interpRes.media[0];
      postprocApplied.interpolate60fps = true;
    }
  }

  if (mergedUrl && wantUpscale) {
    const target2k = resolveStandardResolution("2k", prep.video.ratio || "9:16");
    const upRes = await runBoundScene(framework, {
      scene: "upscale",
      inputValues: {
        video: [mergedUrl],
        target_width: target2k.width,
        target_height: target2k.height,
        keep_audio: true,
      },
      expectType: "video_list",
      log,
    });
    if (upRes.media?.[0]) {
      mergedUrl = upRes.media[0];
      effectiveResolution = target2k;
      postprocApplied.upscale2k = true;
    }
  }

  const current = await loadDoc(framework, prep.vKey);
  if (current.revision !== prep.vLoaded.revision) {
    throw new Error("合片期间视频账本发生变化，请按当前选片重新合片");
  }

  current.value.mergedFile = mergedUrl;
  current.value.mergedAt = new Date().toISOString();
  current.value.mergedClips = prep.order;
  current.value.outputResolution = effectiveResolution.resolution;
  current.value.mergedResolution = {
    resolution: effectiveResolution.resolution,
    label: effectiveResolution.label,
    width: effectiveResolution.width,
    height: effectiveResolution.height,
  };
  current.value.mergedPostproc = postprocApplied;
  if (result.qc) current.value.mergedQc = result.qc;
  const probedSumSec = Math.round(prep.clipsMeta.reduce((s, c) => s + Number(c.durationSeconds || 0), 0) * 10) / 10;
  const actualMergedSec = Number(result.qc?.probe?.durationSec || 0) > 0
    ? Math.round(Number(result.qc.probe.durationSec) * 10) / 10
    : probedSumSec;

  current.value.mergedFile = mergedUrl;
  current.value.mergedAt = new Date().toISOString();
  current.value.mergedClips = prep.order;
  current.value.mergedDurationSeconds = actualMergedSec;
  current.value.outputResolution = effectiveResolution.resolution;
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
    postproc: postprocApplied,
  });

  return {
    outputs: {
      action: "assemble_video",
      productId: prep.productId,
      file: mergedUrl,
      videos: mergedUrl ? [mergedUrl] : [],
      clipCount: prep.order.length,
      clipCount: prep.order.length,
      durationSeconds: actualMergedSec,
      resolution: effectiveResolution,
      postproc: postprocApplied,
      bgm: prep.bgmInfo,
      subtitleStyle: prep.subtitleStyle,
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
export async function manageSubtitles({ framework, inputs }) {
  const productId = normalizeId(inputs.product_id || inputs.product, "product_id");
  const videoNo = normalizeVideoNo(inputs.video_no || "v01");
  const vKey = videoStoreKey(productId, videoNo);
  const vLoaded = await loadDoc(framework, vKey);
  if (!vLoaded.exists || !vLoaded.value) {
    throw new Error(`未找到带货视频：${productId} / ${videoNo}`);
  }
  const video = vLoaded.value;
  const prevCfg = video.subtitleConfig && typeof video.subtitleConfig === "object"
    ? video.subtitleConfig
    : { enabled: true, size: "large", position: "bottom", style: "bold_outline" };

  const nextCfg = {
    enabled: typeof inputs.auto_subtitles === "boolean" ? inputs.auto_subtitles : prevCfg.enabled !== false,
    size: inputs.subtitle_size !== undefined && inputs.subtitle_size !== "" ? String(inputs.subtitle_size).trim().toLowerCase() : (prevCfg.size || "large"),
    position: inputs.subtitle_position ? String(inputs.subtitle_position).trim().toLowerCase() : (prevCfg.position || "bottom"),
    yPercent: inputs.subtitle_y_percent !== undefined && inputs.subtitle_y_percent !== "" ? Math.round(clampNum(inputs.subtitle_y_percent, 5, 95, 84)) : (prevCfg.yPercent ?? null),
    align: inputs.subtitle_align ? String(inputs.subtitle_align).trim().toLowerCase() : (prevCfg.align || "center"),
    lineHeight: inputs.subtitle_line_height !== undefined && inputs.subtitle_line_height !== "" ? Math.round(clampNum(inputs.subtitle_line_height, 0.9, 2.0, 1.06) * 100) / 100 : (prevCfg.lineHeight ?? 1.06),
    maxLines: inputs.subtitle_max_lines !== undefined && inputs.subtitle_max_lines !== "" ? Math.round(clampNum(inputs.subtitle_max_lines, 1, 3, 2)) : (prevCfg.maxLines ?? 2),
    maxChars: inputs.subtitle_max_chars !== undefined && inputs.subtitle_max_chars !== "" ? Math.round(clampNum(inputs.subtitle_max_chars, 8, 36, 16)) : (prevCfg.maxChars ?? 16),
    style: inputs.subtitle_style ? String(inputs.subtitle_style).trim().toLowerCase() : (prevCfg.style || "bold_outline"),
    color: inputs.subtitle_color !== undefined ? String(inputs.subtitle_color || "").trim() : (prevCfg.color || ""),
    borderW: inputs.subtitle_border_w !== undefined && inputs.subtitle_border_w !== "" ? Math.round(clampNum(inputs.subtitle_border_w, 0, 10, 4)) : (prevCfg.borderW ?? 4),
    box: typeof inputs.subtitle_box === "boolean" ? inputs.subtitle_box : (prevCfg.box ?? undefined),
  };
  video.subtitleConfig = nextCfg;

  if (inputs.clip_subtitles !== undefined && inputs.clip_subtitles !== null && inputs.clip_subtitles !== "") {
    let parsed = inputs.clip_subtitles;
    if (typeof parsed === "string") {
      try {
        parsed = JSON.parse(parsed);
      } catch {
        throw new Error("clip_subtitles 必须是合法 JSON 对象或数组");
      }
    }
    if (Array.isArray(parsed)) {
      for (const item of parsed) {
        const cid = String(item?.clip_id || item?.clipId || "").trim();
        if (cid && video.clips?.[cid]) {
          video.clips[cid].subtitleText = String(item.text ?? item.subtitleText ?? "").trim();
        }
      }
    } else if (parsed && typeof parsed === "object") {
      for (const [cid, text] of Object.entries(parsed)) {
        if (video.clips?.[cid]) {
          video.clips[cid].subtitleText = String(text ?? "").trim();
        }
      }
    }
  } else if (inputs.clip_id && inputs.subtitle_text !== undefined) {
    const cid = normalizeId(inputs.clip_id, "clip_id");
    if (!video.clips?.[cid]) {
      throw new Error(`视频 ${productId}/${videoNo} 不存在镜头：${cid}`);
    }
    video.clips[cid].subtitleText = String(inputs.subtitle_text ?? "").trim();
  }

  await saveDocCas(framework, vKey, video, vLoaded.revision);
  const order = Array.isArray(video.clipOrder) ? video.clipOrder : Object.keys(video.clips || {});
  const clipsMeta = order
    .map((cid) => {
      const clip = video.clips?.[cid];
      if (!clip) return null;
      const active = resolveActiveClipTake(clip);
      const dur = Number(active?.qc?.probe?.durationSec || active?.durationSeconds || clip.durationSeconds || 5);
      return {
        clipId: cid,
        durationSeconds: dur,
        spokenLine: clip.spokenLine || "",
        subtitleText: clip.subtitleText !== undefined && clip.subtitleText !== "" ? clip.subtitleText : (clip.spokenLine || ""),
      };
    })
    .filter(Boolean);
  const cues = buildSubtitleCues(clipsMeta, nextCfg.maxChars || 16);
  const srt = buildSrtFromCues(cues);
  const clipSubtitles = Object.fromEntries(clipsMeta.map((c) => [c.clipId, c.subtitleText]));

  const pLoaded = await loadDoc(framework, productStoreKey(productId));
  const cLoaded = video.creatorId
    ? await loadDoc(framework, creatorStoreKey(video.creatorId))
    : { exists: false, value: null };
  const videoSummary = summarizeVideo(video, {
    productName: pLoaded.value?.name || productId,
    creatorName: cLoaded.value?.name || video.creatorId,
  });
  await updateSummary(framework, (summary) => {
    summary.videos[vKey] = videoSummary;
  });

  return {
    outputs: {
      action: "manage_subtitles",
      productId,
      videoNo,
      subtitleConfig: nextCfg,
      clipSubtitles,
      cues,
      srt,
      videoSummary,
    },
  };
}
