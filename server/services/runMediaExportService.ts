import { lstat, mkdir, readFile, realpath, rename, rm, writeFile } from "node:fs/promises";
import { createHash, randomUUID } from "node:crypto";
import path from "node:path";
import sharp from "sharp";
import { isRunId, runArtifactPaths } from "../artifacts/runArtifacts.js";
import type { ZipEntry } from "../artifacts/zip.js";
import { contentRevision } from "../domain/sceneContent.js";
import { asRecord, normalizeMediaList } from "../domain/workflowValues.js";
import { mediaKindFromWorkflowType } from "../runtimeValue.js";
import type { RunRecord, SavedSettings } from "../domain/types.js";
import type { RunMediaExportQuery, RunMediaExport, RunMediaImageQuery, RunMediaFileQuery, RunMediaLandingRequest } from "../domain/runMediaExportContracts.js";
import { resolveLocalExportTarget, MAX_LOCAL_EXPORT_FILE_BYTES } from "../domain/localExport.js";
import { HttpError } from "../errors.js";

const IMAGE_MIME: Record<string, string> = { jpeg: "image/jpeg", png: "image/png", webp: "image/webp", gif: "image/gif" };
const AUDIO_MIME: Record<string, string> = { ".mp3": "audio/mpeg", ".wav": "audio/wav", ".flac": "audio/flac", ".ogg": "audio/ogg", ".m4a": "audio/mp4", ".aac": "audio/aac", ".opus": "audio/opus" };

// ADTS frames carry their own byte lengths. A sync word alone also occurs in other audio formats.
function hasCompleteAdtsFrames(bytes: Buffer): boolean {
  if (!bytes.length) return false;
  for (let offset = 0; offset < bytes.length;) {
    const remaining = bytes.length - offset;
    if (remaining < 7 || bytes[offset] !== 0xff || (bytes[offset + 1] & 0xf6) !== 0xf0) return false;
    const frequencyIndex = (bytes[offset + 2] >> 2) & 0x0f;
    if (frequencyIndex > 12) return false;
    const frameBytes = ((bytes[offset + 3] & 3) << 11) | (bytes[offset + 4] << 3) | (bytes[offset + 5] >> 5);
    const headerBytes = bytes[offset + 1] & 1 ? 7 : 9 + 2 * (bytes[offset + 6] & 3);
    if (frameBytes <= headerBytes || frameBytes > remaining) return false;
    offset += frameBytes;
  }
  return true;
}

/** Controlled access to already archived run media. Does not fetch remote media or invoke models. */
export class RunMediaExportService {
  constructor(private readonly settings: () => Promise<SavedSettings>, private readonly getRun: (project: string, id: string) => Promise<RunRecord | undefined>, private readonly localExport?: { root(): string }) {}
  async prepare(runId: string, query: RunMediaExportQuery, authorize: (run: RunRecord) => void = () => {}, self = false) {
    if (!isRunId(runId)) throw new HttpError(400, "运行编号无效", "INVALID_MEDIA_EXPORT");
    const settings = await this.settings();
    const run = await this.getRun(settings.projectDirectory, runId);
    if (!run) throw new HttpError(404, "运行不存在", "OBJECT_NOT_FOUND");
    authorize(run);
    const authorizationRecords = [run];
    if (!["completed", "failed", "cancelled", "stale"].includes(run.status)) throw new HttpError(409, "仅可导出终态运行", "RUN_NOT_TERMINAL");
    let value: unknown, type: string | undefined;
    if (query.stepId) {
      const step = run.steps.find(item => item.stepId === query.stepId);
      if (!step) throw new HttpError(404, "步骤不存在", "OUTPUT_NOT_AVAILABLE");
      type = step.outputTypes?.[query.outputKey] ?? run.workflow.steps.find(item => item.id === query.stepId)?.outputs?.find(item => item.key === query.outputKey)?.type;
      if (query.itemIndex !== undefined) value = step.items?.find(item => item.index === query.itemIndex && item.status === "completed")?.outputs?.[query.outputKey];
      else if (step.items) value = step.items.filter(item => item.status === "completed").flatMap(item => normalizeMediaList(item.outputs?.[query.outputKey]));
      else if (["completed", "completed_with_errors"].includes(step.status)) value = step.outputs?.[query.outputKey];
    } else {
      if (query.itemIndex !== undefined) throw new HttpError(400, "逐项序号需要stepId", "INVALID_MEDIA_EXPORT");
      const output = run.outputs.find(item => item.key === query.outputKey); value = output?.value; type = output?.type;
    }
    const mediaKind = mediaKindFromWorkflowType(type);
    if (!mediaKind) throw new HttpError(400, "只能导出媒体输出", "INVALID_MEDIA_EXPORT");
    const media = normalizeMediaList(value);
    if (!media.length) throw new HttpError(404, "此输出没有已完成的归档媒体", "OUTPUT_NOT_AVAILABLE");
    if (media.length > 144) throw new HttpError(413, "一次最多导出144项媒体", "MEDIA_EXPORT_TOO_LARGE");
    const allowed = new Set([runId]); let ancestor = run.resumedFromRunId ?? run.rerunFromRunId;
    for (let index = 0; ancestor && index < 50; index++) {
      if (!isRunId(ancestor) || allowed.has(ancestor)) throw new HttpError(400, "运行来源链无效", "INVALID_MEDIA_EXPORT_SOURCE");
      const source = await this.getRun(settings.projectDirectory, ancestor);
      if (!source) throw new HttpError(404, "来源运行不存在", "OBJECT_NOT_FOUND");
      authorize(source); authorizationRecords.push(source); allowed.add(ancestor); ancestor = source.resumedFromRunId ?? source.rerunFromRunId;
    }
    if (ancestor) throw new HttpError(400, "运行来源链超过50层", "INVALID_MEDIA_EXPORT_SOURCE");
    const entries: ZipEntry[] = []; const manifest: Array<Record<string, unknown>> = []; let totalBytes = 0;
    for (const [index, item] of media.entries()) {
      const record = asRecord(item); const url = typeof item === "string" ? item : record?.url;
      const match = typeof url === "string" ? /^\/api\/(?:v1|workflows)\/runs\/([a-f0-9-]{36})\/media\/([^/?]+)$/i.exec(url) : undefined;
      if (!match || !allowed.has(match[1])) throw new HttpError(400, "仅导出本运行或授权祖先的归档媒体", "INVALID_MEDIA_EXPORT_SOURCE");
      let filename: string; try { filename = decodeURIComponent(match[2]); } catch { throw new HttpError(400, "媒体文件名无效", "INVALID_MEDIA_EXPORT_SOURCE"); }
      // oxlint-disable-next-line no-control-regex -- reject control characters in file names
      if (!filename || filename === "." || filename === ".." || /[\\/\x00]/.test(filename) || path.basename(filename) !== filename) throw new HttpError(400, "媒体文件名无效", "INVALID_MEDIA_EXPORT_SOURCE");
      const file = path.join(runArtifactPaths(settings.projectDirectory, match[1]).directory, "outputs", "media", filename);
      const info = await lstat(file).catch(() => undefined); const resolved = await realpath(file).catch(() => "");
      const normalize = (name: string) => process.platform === "win32" ? name.toLowerCase() : name;
      if (!info?.isFile() || info.isSymbolicLink() || normalize(resolved) !== normalize(path.resolve(file))) throw new HttpError(404, "归档文件不存在或不安全", "MEDIA_EXPORT_FILE_UNAVAILABLE");
      totalBytes += info.size;
      if (info.size > MAX_LOCAL_EXPORT_FILE_BYTES || totalBytes > 512 * 1024 * 1024) throw new HttpError(413, "归档媒体超过导出大小限制", "MEDIA_EXPORT_TOO_LARGE");
      const extension = path.extname(filename).toLowerCase();
      if (!/^\.[a-z0-9]{1,8}$/.test(extension)) throw new HttpError(400, "媒体扩展名无效", "INVALID_MEDIA_EXPORT_SOURCE");
      const name = String(index + 1).padStart(3, "0") + "-" + query.outputKey + extension;
      entries.push({ name, file }); manifest.push({ mediaIndex: index, name, bytes: info.size, sourceRunId: match[1], url, modifiedAt: info.mtimeMs });
    }
    const revision = contentRevision({ runId, query, status: run.status, media: manifest });
    const params = new URLSearchParams({ outputKey: query.outputKey, revision, ...(query.stepId ? { stepId: query.stepId } : {}), ...(query.itemIndex !== undefined ? { itemIndex: String(query.itemIndex) } : {}) });
    const data: RunMediaExport = { schemaVersion: 1, runId, ...query, revision, incomplete: run.status !== "completed", fileCount: media.length, totalBytes, downloadUrl: "/api/v1/" + (self ? "self/" : "") + "runs/" + runId + "/media.zip?" + params, nextAction: "download_archive" };
    entries.push({ name: "manifest.json", data: Buffer.from(JSON.stringify({ format: "zane-run-media-export/v1", ...data, files: manifest }, null, 2)) });
    for (const record of authorizationRecords) authorize(record);
    return { data, entries, mediaKind, authorizationRecords, manifest };
  }

  /** Resolve exactly one archived item and return its bytes plus the manifest entry. */
  private async selectedBytes(runId: string, query: RunMediaFileQuery, authorize: (run: RunRecord) => void, self: boolean) {
    const { revision, mediaIndex, ...selection } = query;
    const current = await this.prepare(runId, selection, authorize, self);
    if (revision !== current.data.revision) throw new HttpError(409, "媒体内容已变化，请重读导出信息", "MEDIA_EXPORT_CHANGED", { currentRevision: current.data.revision, nextAction: self ? "get_own_run_media_export" : "get_run_media_export" });
    const manifest = current.manifest[mediaIndex] as { name?: string; bytes?: number; modifiedAt?: number } | undefined;
    const entry = current.entries[mediaIndex];
    if (!manifest || !entry?.file) throw new HttpError(404, "所选媒体不存在", "MEDIA_NOT_FOUND");
    const before = await lstat(entry.file).catch(() => undefined);
    if (!before?.isFile() || before.isSymbolicLink() || before.size !== manifest.bytes || before.mtimeMs !== manifest.modifiedAt) throw new HttpError(409, "媒体在读取前已变化", "MEDIA_EXPORT_CHANGED");
    if (before.size > MAX_LOCAL_EXPORT_FILE_BYTES) throw new HttpError(413, "媒体超过32MB上限", "MEDIA_EXPORT_TOO_LARGE");
    const bytes = await readFile(entry.file);
    const after = await lstat(entry.file).catch(() => undefined);
    if (bytes.byteLength !== before.size || after?.size !== before.size || after?.mtimeMs !== before.mtimeMs) throw new HttpError(409, "媒体在读取期间已变化", "MEDIA_EXPORT_CHANGED");
    for (const record of current.authorizationRecords) authorize(record);
    return { current, manifest, bytes };
  }

  private async imageMime(bytes: Buffer) {
    let format: string | undefined;
    try { format = (await sharp(bytes, { limitInputPixels: 268_402_688, failOn: "error" }).metadata()).format; }
    catch { throw new HttpError(415, "归档文件不是受支持的图片", "INVALID_IMAGE_CONTENT"); }
    const mime = format ? IMAGE_MIME[format] : undefined;
    if (!mime) throw new HttpError(415, "归档图片格式不受支持", "UNSUPPORTED_IMAGE_FORMAT");
    return mime;
  }

  private audioMime(bytes: Buffer, name: string) {
    const ext = path.extname(name).toLowerCase();
    const mime = AUDIO_MIME[ext];
    if (!mime) throw new HttpError(415, "音频扩展名不受支持", "UNSUPPORTED_AUDIO_FORMAT");
    const ok = ext === ".wav" ? bytes.subarray(0, 4).toString("latin1") === "RIFF" && bytes.subarray(8, 12).toString("latin1") === "WAVE"
      : ext === ".flac" ? bytes.subarray(0, 4).toString("latin1") === "fLaC"
      : ext === ".ogg" || ext === ".opus" ? bytes.subarray(0, 4).toString("latin1") === "OggS"
      : ext === ".mp3" ? (bytes.subarray(0, 3).toString("latin1") === "ID3" || (bytes.length > 1 && bytes[0] === 0xff && (bytes[1] & 0xe0) === 0xe0))
      : (bytes.length > 8 && bytes.subarray(4, 8).toString("latin1") === "ftyp") || (ext === ".aac" && hasCompleteAdtsFrames(bytes));
    if (!ok) throw new HttpError(415, "归档文件不是有效的音频内容", "INVALID_AUDIO_CONTENT");
    return mime;
  }

  /** Return exact archived image/audio bytes for a trusted caller to save. */
  async readMediaFile(runId: string, query: RunMediaFileQuery, authorize: (run: RunRecord) => void = () => {}, self = false) {
    const { current, manifest, bytes } = await this.selectedBytes(runId, query, authorize, self);
    if (current.mediaKind === "video") throw new HttpError(400, "单文件读取仅支持图片和音频；视频请用媒体导出ZIP", "INVALID_MEDIA_FILE");
    if (current.mediaKind !== "image" && current.mediaKind !== "audio") throw new HttpError(400, "只能读取图片或音频", "INVALID_MEDIA_FILE");
    const mimeType = current.mediaKind === "image" ? await this.imageMime(bytes) : this.audioMime(bytes, manifest.name ?? "");
    return { bytes, mimeType, extension: path.extname(manifest.name ?? "").toLowerCase() || ".bin", runId, outputKey: query.outputKey, mediaIndex: query.mediaIndex, ...(query.stepId ? { stepId: query.stepId } : {}), ...(query.itemIndex !== undefined ? { itemIndex: query.itemIndex } : {}), sourceBytes: bytes.byteLength, revision: current.data.revision, sha256: createHash("sha256").update(bytes).digest("hex") };
  }

  /** Save a selected image/audio item under the administrator configured root. */
  async landMedia(runId: string, request: RunMediaLandingRequest, authorize: (run: RunRecord) => void = () => {}) {
    if (!this.localExport) throw new HttpError(503, "本地导出根目录未配置", "LOCAL_EXPORT_DISABLED");
    const { revision, mediaIndex, target: requestedTarget, onConflict, ...selection } = request;
    const { current, manifest, bytes } = await this.selectedBytes(runId, { ...selection, revision, mediaIndex }, authorize, false);
    if (current.mediaKind === "video") throw new HttpError(400, "单文件落盘仅支持图片和音频；视频请用媒体导出ZIP", "INVALID_MEDIA_FILE");
    if (current.mediaKind !== "image" && current.mediaKind !== "audio") throw new HttpError(400, "只能落盘图片或音频", "INVALID_MEDIA_FILE");
    const sourceName = manifest.name ?? "";
    const sourceExt = path.extname(sourceName).toLowerCase();
    const targetExt = path.extname(requestedTarget).toLowerCase();
    const sameExt = sourceExt === targetExt || (sourceExt === ".jpeg" && targetExt === ".jpg") || (sourceExt === ".jpg" && targetExt === ".jpeg");
    if (!sameExt) throw new HttpError(400, "落盘目标扩展名必须与归档媒体一致：" + sourceExt, "INVALID_LOCAL_MEDIA_TARGET");
    const mimeType = current.mediaKind === "image" ? await this.imageMime(bytes) : this.audioMime(bytes, sourceName);
    const root = this.localExport.root();
    const target = resolveLocalExportTarget(root, requestedTarget);
    const rootReal = await realpath(root).catch(() => undefined);
    if (!rootReal) throw new HttpError(400, "本地导出目录不可用", "LOCAL_EXPORT_DISABLED");
    const rootRelative = path.relative(rootReal, target);
    if (!rootRelative || rootRelative.startsWith("..") || path.isAbsolute(rootRelative)) throw new HttpError(400, "落盘目标越出配置根目录", "LOCAL_EXPORT_OUTSIDE_ROOT");
    const digest = createHash("sha256").update(bytes).digest("hex");
    for (const record of current.authorizationRecords) authorize(record);
    const existing = await lstat(target).catch(() => undefined);
    if (existing?.isSymbolicLink() || existing && !existing.isFile()) throw new HttpError(400, "落盘目标不是普通文件", "INVALID_LOCAL_MEDIA_TARGET");
    const base = { schemaVersion: 1 as const, runId, outputKey: request.outputKey, ...(request.stepId ? { stepId: request.stepId } : {}), ...(request.itemIndex !== undefined ? { itemIndex: request.itemIndex } : {}), mediaIndex, revision, mediaKind: current.mediaKind, mimeType, root: rootReal, path: target, mediaBytes: bytes.byteLength, sha256: digest, nextAction: "verify_saved_file" as const };
    if (existing) {
      const saved = await readFile(target);
      const savedSha = createHash("sha256").update(saved).digest("hex");
      if (savedSha === digest) return { ...base, bytes: saved.byteLength, fileSha256: savedSha, status: "skipped_identical" as const };
      if (onConflict === "fail") throw new HttpError(409, "落盘目标已存在且内容不同", "LOCAL_EXPORT_TARGET_EXISTS", { path: target, fileSha256: savedSha });
      if (onConflict === "skip") return { ...base, bytes: saved.byteLength, fileSha256: savedSha, status: "skipped_existing" as const };
    }
    const parent = path.dirname(target);
    await mkdir(parent, { recursive: true });
    const parentReal = await realpath(parent).catch(() => undefined);
    if (!parentReal) throw new HttpError(400, "落盘目录不可用", "LOCAL_EXPORT_FAILED");
    const parentRelative = path.relative(rootReal, parentReal);
    if (parentRelative.startsWith("..") || path.isAbsolute(parentRelative)) throw new HttpError(400, "落盘目录经链接越出配置根目录", "LOCAL_EXPORT_OUTSIDE_ROOT");
    for (const record of current.authorizationRecords) authorize(record);
    const finalPath = path.join(parentReal, path.basename(target));
    const temp = path.join(parentReal, ".zane-media-" + randomUUID() + ".tmp");
    try { await writeFile(temp, bytes, { flag: "wx" }); await rename(temp, finalPath); }
    finally { await rm(temp, { force: true }).catch(() => undefined); }
    return { ...base, path: finalPath, bytes: bytes.byteLength, fileSha256: digest, status: existing ? "overwritten" as const : "written" as const };
  }

  /** Resolve and read one image for legacy MCP image-block viewers. */
  async prepareImage(runId: string, query: RunMediaImageQuery, authorize: (run: RunRecord) => void = () => {}, self = false) {
    const { current, bytes: original } = await this.selectedBytes(runId, query, authorize, self);
    if (current.mediaKind !== "image") throw new HttpError(400, "只能读取图片输出", "INVALID_RUN_IMAGE");
    if (original.byteLength > 20 * 1024 * 1024) throw new HttpError(413, "图片超过MCP读取上限", "MEDIA_EXPORT_TOO_LARGE");
    let format: string | undefined;
    try { format = (await sharp(original, { limitInputPixels: 268_402_688, failOn: "error" }).metadata()).format; }
    catch { throw new HttpError(415, "归档文件不是可识别的图片", "INVALID_IMAGE_CONTENT"); }
    let bytes = original;
    let mimeType = format ? IMAGE_MIME[format] : undefined;
    // Normalize less commonly supported raster/vector formats to a display-safe raster image.
    if (!mimeType) {
      try {
        bytes = await sharp(original, { limitInputPixels: 268_402_688, failOn: "error" }).rotate().resize({ width: 2048, fit: "inside", withoutEnlargement: true }).webp({ quality: 88 }).toBuffer();
        mimeType = "image/webp";
      } catch { throw new HttpError(415, "此归档图片格式无法转换为 MCP 图片内容", "UNSUPPORTED_IMAGE_FORMAT"); }
    }
    if (bytes.byteLength > 20 * 1024 * 1024) throw new HttpError(413, "图片内容超过 MCP 读取上限", "MEDIA_EXPORT_TOO_LARGE");
    return { bytes, mimeType, runId, outputKey: query.outputKey, mediaIndex: query.mediaIndex, ...(query.stepId ? { stepId: query.stepId } : {}), ...(query.itemIndex !== undefined ? { itemIndex: query.itemIndex } : {}), sourceBytes: original.byteLength, contentBytes: bytes.byteLength, revision: current.data.revision };
  }
}
