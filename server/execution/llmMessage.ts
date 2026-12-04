import os from "node:os";
import { createHash } from "node:crypto";
import sharp from "sharp";
import { mkdtemp, readFile, rm, stat, writeFile } from "node:fs/promises";
import path from "node:path";
import { mediaContentTypeExtension } from "../artifacts/runArtifacts.js";
import { execFileAsync, ffmpegBinary, ffprobeBinary } from "../config.js";
import type { JsonValue, RunStep, SavedSettings } from "../domain/types.js";
import { asRecord, externalizeRuntimeValue, normalizeMediaList, resolveWorkflowValue, workflowMediaValueKind, workflowReferenceRoot } from "../domain/workflowValues.js";
import { cancellationError, throwIfAborted } from "./cancellation.js";
import { readLlmImageSource } from "./llmMedia.js";

export type LlmMessagePart =
  | { type: "text"; text: string }
  | { type: "image_url"; image_url: { url: string; detail: "high" } };

export type LlmMessage = { role: "system" | "user"; content: string | LlmMessagePart[] };

const imageSourceLimit = 100_000_000;
const imageTargetBytes = 5_500_000;
const imageLimit = 12;
const videoFrameCount = 6;
const inlineMediaLimit = 9_500_000;

export function mimeTypeForMediaPath(filename: string, fallback = "application/octet-stream") {
  const extension = path.extname(filename).toLowerCase();
  return ({ ".avif": "image/avif", ".bmp": "image/bmp", ".gif": "image/gif", ".heic": "image/heic", ".jpeg": "image/jpeg", ".jpg": "image/jpeg", ".mp4": "video/mp4", ".png": "image/png", ".tif": "image/tiff", ".tiff": "image/tiff", ".webm": "video/webm", ".webp": "image/webp" } as Record<string, string>)[extension] ?? fallback;
}
function mediaDataUrl(bytes: Buffer, contentType: string, label = "大模型") {
  const normalizedType = contentType.split(";")[0].trim().toLowerCase();
  if (!normalizedType.startsWith("image/")) throw new Error(`${label} 多模态输入只支持图像附件`);
  return `data:${normalizedType};base64,${bytes.toString("base64")}`;
}

/** 压缩结果缓存：同一素材在续跑/重做时不再重复编码。键含预算，避免不同预算互相污染。 */
const imageCache = new Map<string, { bytes: Buffer; contentType: string }>();
const imageCacheLimit = 64;

async function prepareLlmImage(bytes: Buffer, contentType: string, signal?: AbortSignal, maxBytes = imageTargetBytes) {
  if (bytes.length <= maxBytes) return { bytes, contentType };
  const cacheKey = createHash("sha256").update(bytes).update(`:${maxBytes}`).digest("hex");
  const cached = imageCache.get(cacheKey);
  if (cached) return cached;
  const compressed = await compressLlmImage(bytes, signal, maxBytes);
  imageCache.set(cacheKey, compressed);
  if (imageCache.size > imageCacheLimit) imageCache.delete(imageCache.keys().next().value as string);
  return compressed;
}

/** 优先用进程内 sharp（依赖已在）；不可解码或仍超限时回退 ffmpeg 阶梯。 */
async function compressLlmImage(bytes: Buffer, signal: AbortSignal | undefined, maxBytes: number) {
  throwIfAborted(signal);
  try {
    const image = sharp(bytes, { failOn: "none", limitInputPixels: 100_000_000 });
    const metadata = await image.metadata();
    const width = Number(metadata.width);
    const height = Number(metadata.height);
    if (Number.isFinite(width) && Number.isFinite(height) && width > 0 && height > 0) {
      const hasAlpha = Boolean(metadata.hasAlpha);
      const maxEdge = Math.max(width, height);
      const edgeTargets = [...new Set([3072, 2560, 2048, 1600, 1280, 1024, 768, 512].map((edge) => Math.min(edge, maxEdge)))];
      const qualityTargets = hasAlpha ? [undefined] : [60, 45, 32, 22];
      for (const edge of edgeTargets) {
        for (const quality of qualityTargets) {
          throwIfAborted(signal);
          const pipeline = sharp(bytes, { failOn: "none", limitInputPixels: 100_000_000 })
            .rotate()
            .resize({ width: edge, height: edge, fit: "inside", withoutEnlargement: true });
          const encoded = hasAlpha
            ? await pipeline.png({ compressionLevel: 9, palette: true }).toBuffer()
            : await pipeline.jpeg({ quality, mozjpeg: true }).toBuffer();
          if (encoded.length <= maxBytes) return { bytes: encoded, contentType: hasAlpha ? "image/png" : "image/jpeg" };
        }
      }
    }
  } catch {
    if (signal?.aborted) throw cancellationError();
    // sharp 无法解码时继续走 ffmpeg 兜底；两者都失败才向调用方报错。
  }
  return compressLlmImageWithFfmpeg(bytes, signal, maxBytes);
}

async function compressLlmImageWithFfmpeg(bytes: Buffer, signal: AbortSignal | undefined, maxBytes: number) {
  const directory = await mkdtemp(path.join(os.tmpdir(), "zane-大模型-image-"));
  const input = path.join(directory, "input.img");
  try {
    await writeFile(input, bytes);
    let probeResult: Record<string, unknown> | undefined;
    try {
      const probe = await execFileAsync(ffprobeBinary, [
        "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,pix_fmt", "-of", "json", input,
      ], { timeout: 30000, windowsHide: true, maxBuffer: 1024 * 1024, signal });
      probeResult = asRecord(JSON.parse(probe.stdout));
    } catch (error) {
      if (signal?.aborted) throw cancellationError();
      if (asRecord(error)?.code === "ENOENT") throw new Error("找不到 ffprobe，无法压缩 大模型 图片");
      throw new Error("无法识别超限图片，请确认文件有效且为常见图像格式");
    }
    const stream = Array.isArray(probeResult?.streams) ? asRecord(probeResult.streams[0]) : undefined;
    const width = Number(stream?.width);
    const height = Number(stream?.height);
    if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) {
      throw new Error("无法识别超限图片的尺寸");
    }
    const hasAlpha = typeof stream?.pix_fmt === "string" && /(?:rgba|bgra|argb|abgr|yuva|gbrap|ya\d)/i.test(stream.pix_fmt);
    const maxEdge = Math.max(width, height);
    const edgeTargets = [...new Set([3072, 2560, 2048, 1600, 1280, 1024, 768, 512].map((edge) => Math.min(edge, maxEdge)))];
    for (const edge of edgeTargets) {
      for (const quality of hasAlpha ? [undefined] : [4, 7, 10, 13]) {
        throwIfAborted(signal);
        const output = path.join(directory, hasAlpha ? "resized.png" : "resized.jpg");
        try {
          await execFileAsync(ffmpegBinary, [
            "-hide_banner", "-loglevel", "error", "-y", "-max_pixels", "100000000", "-i", input,
            "-frames:v", "1", "-vf", `scale=${edge}:${edge}:force_original_aspect_ratio=decrease:force_divisible_by=2`,
            ...(hasAlpha ? ["-compression_level", "9", "-pred", "mixed"] : ["-q:v", String(quality)]), output,
          ], { timeout: 60000, windowsHide: true, maxBuffer: 2 * 1024 * 1024, signal });
        } catch (error) {
          if (signal?.aborted) throw cancellationError();
          if (asRecord(error)?.code === "ENOENT") throw new Error("找不到 ffmpeg，无法压缩 大模型 图片");
          throw new Error("压缩 大模型 图片失败，请确认文件有效且为常见图像格式");
        }
        const resized = await readFile(output).catch(() => undefined);
        if (resized?.length && resized.length <= maxBytes) {
          return { bytes: resized, contentType: hasAlpha ? "image/png" : "image/jpeg" };
        }
      }
    }
    throw new Error("图片无法压缩到本次请求预算；请减少图片数量或缩小图片");
  } finally {
    await rm(directory, { recursive: true, force: true }).catch(() => undefined);
  }
}

async function imageDataUrl(bytes: Buffer, _filename: string, contentType: string, signal?: AbortSignal, maxBytes = imageTargetBytes, label = "大模型") {
  const prepared = await prepareLlmImage(bytes, contentType, signal, maxBytes);
  return mediaDataUrl(prepared.bytes, prepared.contentType || "image/jpeg", label);
}

export async function fetchMediaResponse(url: string, signal?: AbortSignal, maxBytes = 100_000_000, limitMessage = "视频附件超过 100 MB 限制") {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 120000);
  const abortFromParent = () => controller.abort();
  if (signal) {
    if (signal.aborted) controller.abort();
    else signal.addEventListener("abort", abortFromParent, { once: true });
  }
  try {
    const response = await fetch(url, { signal: controller.signal });
    if (!response.ok) throw new Error(`媒体服务返回 ${response.status}`);
    const contentLength = Number(response.headers.get("content-length"));
    if (Number.isFinite(contentLength) && contentLength > maxBytes) throw new Error(limitMessage);
    const bytes = Buffer.from(await response.arrayBuffer());
    if (bytes.length > maxBytes) throw new Error(limitMessage);
    return { bytes, contentType: response.headers.get("content-type") ?? "" };
  } finally {
    clearTimeout(timeout);
    signal?.removeEventListener("abort", abortFromParent);
  }
}

async function readComfyMediaBytes(media: Record<string, unknown>, settings: SavedSettings, signal?: AbortSignal, maxBytes = 100_000_000, limitMessage?: string) {
  if (!settings.comfyuiBaseUrl || typeof media.filename !== "string") {
    throw new Error("无法读取 ComfyUI 媒体附件，请检查 ComfyUI 连接");
  }
  const query = new URLSearchParams({
    filename: media.filename,
    subfolder: typeof media.subfolder === "string" ? media.subfolder : "",
    type: typeof media.type === "string" ? media.type : "output",
  });
  try {
    return await fetchMediaResponse(`${settings.comfyuiBaseUrl}/view?${query}`, signal, maxBytes, limitMessage);
  } catch (error) {
    if (signal?.aborted) throw cancellationError();
    throw new Error(error instanceof Error ? `无法读取 ComfyUI 媒体附件：${error.message}` : "无法读取 ComfyUI 媒体附件");
  }
}

async function imageUrl(value: unknown, settings: SavedSettings, signal?: AbortSignal, maxBytes = imageTargetBytes, label = "大模型"): Promise<string> {
  const source = await readLlmImageSource(value, {
    sourceLimitBytes: imageSourceLimit,
    signal,
    label,
    readComfy: media => readComfyMediaBytes(media, settings, signal, imageSourceLimit, `${label} 图片原文件超过 100 MB 限制`),
  });
  if (source.kind === "url") return source.url;
  return imageDataUrl(source.bytes, source.filename, mimeTypeForMediaPath(source.filename, source.contentType || "image/jpeg"), signal, maxBytes, label);
}

async function materializeVideo(value: unknown, settings: SavedSettings, directory: string, signal?: AbortSignal, label = "大模型") {
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (/^https?:\/\//i.test(trimmed)) return trimmed;
    if (/^data:/i.test(trimmed)) {
      const match = /^data:(video\/[a-z0-9.+-]+);base64,([a-z0-9+/=\s]+)$/i.exec(trimmed);
      if (!match) throw new Error("视频 data URL 格式无效");
      const bytes = Buffer.from(match[2].replace(/\s/g, ""), "base64");
      if (!bytes.length || bytes.length > 100_000_000) throw new Error("视频附件超过 100 MB 限制");
      const filename = path.join(directory, `input${mediaContentTypeExtension(match[1])}`);
      await writeFile(filename, bytes);
      return filename;
    }
    const filename = path.resolve(trimmed);
    const info = await stat(filename).catch(() => undefined);
    if (!info?.isFile()) throw new Error(`无法读取视频文件：${trimmed}`);
    return filename;
  }

  const media = asRecord(value);
  if (!media) throw new Error(`${label} 视频输入格式无效`);
  if (typeof media.filename === "string") {
    const { bytes } = await readComfyMediaBytes(media, settings, signal);
    const extension = path.extname(media.filename).replace(/[^.A-Za-z0-9]/g, "").slice(0, 12) || ".mp4";
    const filename = path.join(directory, `input${extension}`);
    await writeFile(filename, bytes);
    return filename;
  }
  if (typeof media.url === "string" && /^https?:\/\//i.test(media.url)) return media.url;
  throw new Error(`${label} 视频输入缺少可读取的文件或 URL`);
}

function formatVideoTimestamp(seconds: number) {
  const minutes = Math.floor(seconds / 60);
  const remainder = (seconds - minutes * 60).toFixed(1).padStart(4, "0");
  return `${minutes}:${remainder}`;
}

async function videoFrameParts(value: unknown, label: string, settings: SavedSettings, signal?: AbortSignal, maxImageBytes = imageTargetBytes, serviceLabel = "大模型"): Promise<LlmMessagePart[]> {
  const directory = await mkdtemp(path.join(os.tmpdir(), "zane-llm-video-"));
  try {
    const source = await materializeVideo(value, settings, directory, signal, serviceLabel);
    const inputOptions = /^https?:\/\//i.test(source)
      ? ["-protocol_whitelist", "file,http,https,tcp,tls,crypto", "-rw_timeout", "15000000"]
      : [];
    let probeOutput: string;
    try {
      const probe = await execFileAsync(ffprobeBinary, [
        "-v", "error", ...inputOptions, "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", source,
      ], { timeout: 45000, windowsHide: true, maxBuffer: 1024 * 1024, signal });
      probeOutput = probe.stdout;
    } catch (error) {
      if (signal?.aborted) throw cancellationError();
      if (asRecord(error)?.code === "ENOENT") throw new Error("找不到 ffprobe，请安装 ffmpeg 并设置 FFPROBE_BIN");
      throw new Error("无法读取视频时长，请确认视频有效且可访问");
    }
    const duration = Number(probeOutput.trim());
    if (!Number.isFinite(duration) || duration <= 0) throw new Error("视频时长无效，无法抽取代表帧");
    const frameCount = duration < 1 ? 1 : videoFrameCount;
    const parts: LlmMessagePart[] = [];
    for (let index = 0; index < frameCount; index += 1) {
      throwIfAborted(signal);
      const timestamp = duration < 1 ? duration / 2 : Math.min(duration - 0.05, duration * (index + 1) / (frameCount + 1));
      const filename = path.join(directory, `frame-${index + 1}.jpg`);
      try {
        await execFileAsync(ffmpegBinary, [
          "-hide_banner", "-loglevel", "error", "-y", "-ss", timestamp.toFixed(3), ...inputOptions,
          "-i", source, "-frames:v", "1", "-vf", "scale=1280:1280:force_original_aspect_ratio=decrease", "-q:v", "4", filename,
        ], { timeout: 60000, windowsHide: true, maxBuffer: 1024 * 1024, signal });
      } catch (error) {
        if (signal?.aborted) throw cancellationError();
        if (asRecord(error)?.code === "ENOENT") throw new Error("找不到 ffmpeg，请安装 ffmpeg 并设置 FFMPEG_BIN");
        throw new Error(`抽取视频代表帧失败（${formatVideoTimestamp(timestamp)}）`);
      }
      const bytes = await readFile(filename).catch(() => undefined);
      if (!bytes?.length) throw new Error(`无法读取视频代表帧（${formatVideoTimestamp(timestamp)}）`);
      parts.push({ type: "text", text: `${label}，${formatVideoTimestamp(timestamp)} 帧` });
      const imageUrl = await imageDataUrl(bytes, filename, "image/jpeg", signal, maxImageBytes, serviceLabel);
      parts.push({ type: "image_url", image_url: { url: imageUrl, detail: "high" } });
    }
    return parts;
  } finally {
    await rm(directory, { recursive: true, force: true }).catch(() => undefined);
  }
}

export async function messageContent(step: RunStep, inputs: Record<string, JsonValue>, stepValues: Map<string, Record<string, JsonValue>>, types: Map<string, string>, prompt: string, settings: SavedSettings, signal?: AbortSignal, serviceLabel = "大模型"): Promise<string | LlmMessagePart[]> {
  const parts: LlmMessagePart[] = [{ type: "text", text: prompt }];
  const mediaInputs = (step.inputs ?? []).flatMap((input) => {
    const type = input.valueSource === "literal" ? input.literalType ?? "text" : types.get(workflowReferenceRoot(input.sourceRef ?? ""));
    const rawValue = resolveWorkflowValue(input, inputs, stepValues);
    const mediaKind = workflowMediaValueKind(rawValue, type);
    if (mediaKind !== "image" && mediaKind !== "video") return [];
    const value = normalizeMediaList(externalizeRuntimeValue(rawValue));
    return value.length ? [{ input, mediaKind, value }] : [];
  });
  const expectedImageCount = Math.max(1, mediaInputs.reduce((total, media) => total + (
    media.mediaKind === "video" ? videoFrameCount * media.value.length : media.value.length
  ), 0));
  // 附件数量在抽帧/压缩之前就确定：必然超限时立即失败，不做注定白费的 ffmpeg 工作。
  if (expectedImageCount > imageLimit) {
    throw new Error(`${step.name} 最多支持 ${imageLimit} 张图片或视频帧（当前附件预计 ${expectedImageCount} 张）`);
  }
  const promptBytes = Buffer.byteLength(prompt, "utf8");
  const imageBudgetBytes = Math.min(
    imageTargetBytes,
    Math.floor(Math.max(0, inlineMediaLimit - promptBytes - 32_000) * 0.7 / expectedImageCount),
  );
  let imageCount = 0;
  for (const { input, mediaKind, value } of mediaInputs) {
    const label = input.label?.trim() || input.key;
    if (mediaKind === "video") {
      for (let index = 0; index < value.length; index += 1) {
        const videoLabel = value.length > 1 ? `${label}（第 ${index + 1} 个视频）` : label;
        const frames = await videoFrameParts(value[index], videoLabel, settings, signal, imageBudgetBytes, serviceLabel);
        imageCount += frames.filter((part) => part.type === "image_url").length;
        if (imageCount > imageLimit) throw new Error(`${step.name} 最多支持 ${imageLimit} 张图片或视频帧`);
        parts.push(...frames);
      }
      continue;
    }
    const imageValues = value;
    for (let index = 0; index < imageValues.length; index += 1) {
      throwIfAborted(signal);
      if (imageCount >= imageLimit) throw new Error(`${step.name} 最多支持 ${imageLimit} 张图片或视频帧`);
      const imageData = await imageUrl(imageValues[index], settings, signal, imageBudgetBytes, serviceLabel);
      imageCount += 1;
      parts.push({ type: "text", text: imageValues.length > 1 ? `${label}（第 ${index + 1} 张）` : label });
      parts.push({ type: "image_url", image_url: { url: imageData, detail: "high" } });
    }
  }
  const serializedLength = Buffer.byteLength(JSON.stringify(parts), "utf8");
  if (serializedLength > inlineMediaLimit) {
    throw new Error(`${serviceLabel === "大模型" ? "大模型 API Server" : serviceLabel} 单次请求上限为 10 MB；附件已按数量压缩后仍超限，请减少附件数量或缩短提示词`);
  }
  return parts.some((part) => part.type === "image_url") ? parts : prompt;
}

