import { createHash, randomUUID } from "node:crypto";
import { copyFile, mkdir, readFile, realpath, rename, rm, stat, writeFile } from "node:fs/promises";
import path from "node:path";
import * as z from "zod/v4";
import type { JsonValue } from "../domain/types.js";
import { asRecord, resolveStepInputs } from "../domain/workflowValues.js";
import type { McpConnectionService } from "../services/mcpConnectionService.js";
import { HttpError } from "../errors.js";
import { redactMcpText } from "./mcpClient.js";
import type { McpToolCallResult, McpStreamableHttpClient } from "./mcpClient.js";
import { McpStreamableHttpClient as Client } from "./mcpClient.js";
import type { StepExecutionContext } from "./workflowExecutor.js";
import { createRuntimeMediaValue, runtimeMediaExternalValue, isRuntimeMediaValue, runtimeMediaItems } from "../runtimeValue.js";

/** core.mcp_tool：把系统配置的 MCP 服务工具作为流程步骤执行。
 *
 *  - 输入：capabilityConfig.arguments 是 JSON 模板，{{inputKey}} 取自本步骤已声明并解析的输入；
 *    referenceImages 把已授权图片按 data_url/url/path 写进指定工具参数。
 *  - 输出：result（结构化/JSON 文本）、text、images（归档到本次运行的媒体）、task（异步任务元信息）。
 *  - 异步：工具返回任务 id 时立刻把 id 写入运行归档，之后只用 generation_result 之类的
 *    结果工具轮询同一个 id；续跑/重跑（新 runId）会跨血缘运行读同一份标记，不重复调用生成工具。
 *  - 提交未知：发送前先写 status=submitting 标记；进程在提交后中断时，续跑发现该标记且没有任务 id
 *    就明确阻止重发（仅 onTaskUnavailable=regenerate 才会重新生成），避免盲重发重复付费。
 *  - 失败：工具 isError、超时、图片无效、不支持的媒体类型都明确失败；不会自动重试生成调用。 */

const MAX_REFERENCE_IMAGES = 16;
const MAX_IMAGE_BYTES = 20 * 1024 * 1024;
const MAX_TOTAL_IMAGE_BYTES = 64 * 1024 * 1024;
const MAX_RESULT_BYTES = 1024 * 1024;
const POLL_TEXT_LIMIT = 4000;
const MAX_IMAGE_HOSTS = 16;
/** 任务仍在进行中的状态值（Magpie 用 queued/running，其他服务常见 pending/processing）。 */
const PENDING_STATUS = new Set(["queued", "pending", "running", "processing", "in_progress", "in-progress", "waiting", "submitted"]);

const referenceImageSchema = z.object({
  inputKey: z.string().min(1).max(200),
  argument: z.string().min(1).max(200),
  mode: z.enum(["data_url", "url", "path"]).default("data_url"),
  maxItems: z.number().int().min(1).max(MAX_REFERENCE_IMAGES).optional(),
}).strict();

const stepConfigSchema = z.object({
  connectionId: z.string().min(1).max(200),
  toolName: z.string().min(1).max(200),
  arguments: z.record(z.string(), z.unknown()).default({}),
  referenceImages: z.array(referenceImageSchema).max(MAX_REFERENCE_IMAGES).default([]),
  asyncMode: z.enum(["auto", "none"]).default("auto"),
  taskResultTool: z.string().min(1).max(200).default("generation_result"),
  taskIdArgument: z.string().min(1).max(200).default("id"),
  taskIdPath: z.string().max(500).optional(),
  resultPath: z.string().max(500).optional(),
  textPath: z.string().max(500).optional(),
  imagePaths: z.array(z.string().max(500)).max(16).default([]),
  pollIntervalSeconds: z.number().int().min(1).max(30).default(2),
  pollTimeoutSeconds: z.number().int().min(30).max(1800).default(600),
  onTaskUnavailable: z.enum(["fail", "regenerate"]).default("fail"),
  /** 结果图片额外允许的主机名；不填时只允许与 MCP 服务同源（防 SSRF）。 */
  imageHosts: z.array(z.string().min(1).max(255)).max(MAX_IMAGE_HOSTS).default([]),
  /** 可选：钉住配置时的服务 revision；不一致时明确失败，不静默换成另一个服务。 */
  connectionRevision: z.number().int().min(0).optional(),
}).passthrough();

export type McpToolStepConfig = z.infer<typeof stepConfigSchema>;

export function parseMcpToolStepConfig(step: { capabilityConfig?: Record<string, JsonValue> }): McpToolStepConfig {
  const parsed = stepConfigSchema.safeParse(step.capabilityConfig ?? {});
  if (!parsed.success) {
    const issue = parsed.error.issues[0];
    throw new HttpError(400, "MCP 步骤配置无效：" + (issue ? issue.path.join(".") + " " + issue.message : "请填写 connectionId 与 toolName"), "INVALID_MCP_STEP_CONFIG");
  }
  return parsed.data;
}

/** 配置校验入口：只检查语法与边界，不访问网络、不调用工具。 */
export function validateMcpToolStep(step: { capabilityConfig?: Record<string, JsonValue> }) {
  const config = parseMcpToolStepConfig(step);
  for (const mapping of config.referenceImages) {
    if (!/^[a-zA-Z][a-zA-Z0-9_]*$/.test(mapping.inputKey)) throw new HttpError(400, "MCP 参考图映射的 inputKey 只能使用字母、数字和下划线，且以字母开头", "INVALID_MCP_STEP_CONFIG");
    if (!/^[a-zA-Z_][a-zA-Z0-9_.-]*$/.test(mapping.argument)) throw new HttpError(400, "MCP 参考图映射的 argument 不是有效参数名", "INVALID_MCP_STEP_CONFIG");
  }
  if (config.imagePaths.some(value => !value.trim())) throw new HttpError(400, "MCP 图片结果路径不能为空", "INVALID_MCP_STEP_CONFIG");
  for (const host of config.imageHosts) {
    if (!/^[a-z0-9](?:[a-z0-9.-]{0,253}[a-z0-9])?$/i.test(host.trim()) || host.includes("://") || host.includes("/")) {
      throw new HttpError(400, "MCP 图片主机只写主机名（可带端口），不要写协议或路径：" + host.slice(0, 80), "INVALID_MCP_STEP_CONFIG");
    }
  }
  return config;
}

function isSafeJsonValue(value: unknown, depth = 0): value is JsonValue {
  if (depth > 32 || isRuntimeMediaValue(value)) return false;
  if (value === null || typeof value === "string" || typeof value === "boolean") return true;
  if (typeof value === "number") return Number.isFinite(value);
  if (Array.isArray(value)) return value.every(item => isSafeJsonValue(item, depth + 1));
  const object = asRecord(value);
  return Boolean(object && Object.values(object).every(item => isSafeJsonValue(item, depth + 1)));
}

/** Argument templates see declared step inputs, including values resolved from earlier steps. */
function templateInputs(context: StepExecutionContext): Record<string, JsonValue> {
  const resolved = resolveStepInputs(context.step, context.inputValues, context.stepValues) as Record<string, JsonValue>;
  return {
    ...context.inputValues,
    ...Object.fromEntries((context.step.inputs ?? []).flatMap(input => {
      const value = resolved[input.key];
      return value === undefined ? [] : [[input.key, value]];
    })),
  };
}

/** 结果图片只允许来自配置的 MCP 服务同源，或步骤显式列出的主机（防 SSRF）。 */
function hostAllowed(url: URL, origin: string, allowed: readonly string[]): boolean {
  if (origin && url.origin === origin) return true;
  const hostname = url.hostname.toLowerCase();
  return allowed.some(entry => {
    const normalized = entry.trim().toLowerCase();
    return normalized === hostname || normalized === url.host.toLowerCase();
  });
}

function renderTemplate(value: unknown, inputs: Record<string, JsonValue>, depth = 0): JsonValue {
  if (depth > 32) throw new HttpError(400, "MCP 工具参数模板嵌套过深", "INVALID_MCP_STEP_CONFIG");
  if (typeof value === "string") {
    const exact = /^\{\{\s*([a-zA-Z][a-zA-Z0-9_.]*)\s*\}\}$/.exec(value);
    if (exact) {
      const resolved = inputs[exact[1]!];
      if (resolved === undefined) throw new HttpError(400, "MCP 工具参数缺少模板输入：" + exact[1], "INVALID_MCP_STEP_INPUT");
      if (!isSafeJsonValue(resolved)) throw new HttpError(400, "MCP 工具参数不能直接发送媒体引用；请用 referenceImages 映射图片", "INVALID_MCP_STEP_INPUT");
      return structuredClone(resolved);
    }
    return value.replace(/\{\{\s*([a-zA-Z][a-zA-Z0-9_.]*)\s*\}\}/g, (_match, key: string) => {
      const resolved = inputs[key];
      if (resolved === undefined) throw new HttpError(400, "MCP 工具参数缺少模板输入：" + key, "INVALID_MCP_STEP_INPUT");
      if (resolved === null || typeof resolved === "object") throw new HttpError(400, "嵌入文本的 MCP 参数模板输入必须是文本、数字或布尔值：" + key, "INVALID_MCP_STEP_INPUT");
      return String(resolved);
    });
  }
  if (Array.isArray(value)) return value.map(item => renderTemplate(item, inputs, depth + 1));
  const object = asRecord(value);
  if (object) return Object.fromEntries(Object.entries(object).map(([key, item]) => [key, renderTemplate(item, inputs, depth + 1)]));
  if (value === undefined) return null;
  if (value === null || typeof value === "number" || typeof value === "boolean") return value;
  throw new HttpError(400, "MCP 工具参数包含不可序列化的值", "INVALID_MCP_STEP_CONFIG");
}

function imageMime(bytes: Buffer): string | undefined {
  if (bytes.length >= 8 && bytes.subarray(0, 8).equals(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]))) return "image/png";
  if (bytes.length >= 3 && bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff) return "image/jpeg";
  if (bytes.length >= 6 && (bytes.subarray(0, 6).toString("ascii") === "GIF87a" || bytes.subarray(0, 6).toString("ascii") === "GIF89a")) return "image/gif";
  if (bytes.length >= 12 && bytes.subarray(0, 4).toString("ascii") === "RIFF" && bytes.subarray(8, 12).toString("ascii") === "WEBP") return "image/webp";
  if (bytes.length >= 12 && bytes.subarray(4, 12).toString("ascii").includes("ftypavif")) return "image/avif";
  if (bytes.length >= 2 && bytes[0] === 0x42 && bytes[1] === 0x4d) return "image/bmp";
  return undefined;
}

function extensionForMime(mime: string) {
  return ({ "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif", "image/avif": ".avif", "image/bmp": ".bmp" } as Record<string, string>)[mime] ?? ".img";
}

function decodeDataUrl(value: string): { bytes: Buffer; mime: string } | undefined {
  const match = /^data:([^;,]+)?(;base64)?,(.*)$/is.exec(value);
  if (!match) return undefined;
  const mime = (match[1] ?? "").trim().toLowerCase();
  if (!mime.startsWith("image/")) throw new HttpError(400, "MCP 图片 data URL 不是图片类型", "MCP_IMAGE_INVALID");
  let bytes: Buffer;
  try { bytes = Buffer.from(match[3] ?? "", match[2] ? "base64" : "utf8"); }
  catch { throw new HttpError(400, "MCP 图片 data URL 解码失败", "MCP_IMAGE_INVALID"); }
  if (!bytes.length) throw new HttpError(400, "MCP 图片 data URL 为空", "MCP_IMAGE_INVALID");
  return { bytes, mime };
}

function validateImage(bytes: Buffer, declaredMime?: string): { bytes: Buffer; mime: string } {
  if (!bytes.length) throw new HttpError(400, "MCP 图片为空", "MCP_IMAGE_INVALID");
  if (bytes.length > MAX_IMAGE_BYTES) throw new HttpError(400, "MCP 图片超过 20MB 限制", "MCP_IMAGE_INVALID");
  const detected = imageMime(bytes);
  if (!detected) throw new HttpError(400, "MCP 图片格式不受支持（PNG/JPEG/WebP/GIF/AVIF/BMP）", "MCP_IMAGE_INVALID");
  const declared = declaredMime?.toLowerCase();
  if (declared && declared.startsWith("image/") && declared !== detected && !(declared === "image/jpg" && detected === "image/jpeg")) {
    return { bytes, mime: detected };
  }
  return { bytes, mime: detected };
}

async function readCapped(response: Response, cap: number, code: string): Promise<Buffer> {
  const reader = response.body?.getReader();
  if (!reader) return Buffer.alloc(0);
  const chunks: Buffer[] = [];
  let total = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (!value) continue;
      total += value.byteLength;
      if (total > cap) throw new HttpError(400, "MCP 图片超过 20MB 限制", code);
      chunks.push(Buffer.from(value));
    }
  } finally {
    await reader.cancel().catch(() => undefined);
  }
  return Buffer.concat(chunks);
}

interface RemoteReadOptions {
  token?: string;
  /** 同源基准（MCP 服务地址的 origin）；设置后与 restrictHosts 一起生效。 */
  origin?: string;
  allowedHosts?: readonly string[];
  /** 结果图片归档时为 true：不属于配置服务同源或白名单主机就直接拒绝。 */
  restrictHosts?: boolean;
  purpose?: string;
}

async function readRemoteBytes(url: string, signal: AbortSignal, options: RemoteReadOptions = {}): Promise<{ bytes: Buffer; mime?: string }> {
  const purpose = options.purpose ?? "MCP 图片";
  let parsed: URL;
  try { parsed = new URL(url); }
  catch { throw new HttpError(400, purpose + "地址无效", "MCP_IMAGE_INVALID"); }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") throw new HttpError(400, purpose + "地址只支持 http 或 https", "MCP_IMAGE_INVALID");
  if (parsed.username || parsed.password) throw new HttpError(400, purpose + "地址不能内嵌凭据", "MCP_IMAGE_INVALID");
  if (options.restrictHosts && !hostAllowed(parsed, options.origin ?? "", options.allowedHosts ?? [])) {
    throw new HttpError(502, `${purpose}地址不在允许范围内：${parsed.host}（只允许 MCP 服务同源或步骤里 imageHosts 显式列出的主机）`, "MCP_IMAGE_HOST_NOT_ALLOWED");
  }
  const timeout = AbortSignal.timeout(60000);
  const combined = AbortSignal.any([timeout, signal]);
  const sameOrigin = Boolean(options.token && options.origin && parsed.origin === options.origin);
  let response: Response;
  try {
    response = await fetch(parsed, { signal: combined, redirect: "error", headers: sameOrigin && options.token ? { Authorization: "Bearer " + options.token } : {} });
  } catch (error) {
    if (signal.aborted) throw error;
    throw new HttpError(502, "下载" + purpose + "失败：" + (error instanceof Error ? error.message.slice(0, 300) : "网络错误"), "MCP_IMAGE_INVALID");
  }
  if (!response.ok) {
    await response.body?.cancel().catch(() => undefined);
    throw new HttpError(502, "下载" + purpose + "失败：HTTP " + response.status, "MCP_IMAGE_INVALID");
  }
  const length = Number(response.headers.get("content-length"));
  if (Number.isFinite(length) && length > MAX_IMAGE_BYTES) {
    await response.body?.cancel().catch(() => undefined);
    throw new HttpError(400, purpose + "超过 20MB 限制", "MCP_IMAGE_INVALID");
  }
  const bytes = await readCapped(response, MAX_IMAGE_BYTES, "MCP_IMAGE_INVALID");
  return { bytes, mime: response.headers.get("content-type")?.split(";")[0].trim().toLowerCase() };
}

/** 读取本运行已归档的图片；只允许运行归档目录内部，拒绝任意本地路径与其他运行的文件。 */
async function readLocalImage(context: StepExecutionContext, filename: string, signal: AbortSignal): Promise<Buffer> {
  const runDirectory = await realpath(context.artifacts.directory).catch(() => undefined);
  if (!runDirectory) throw new HttpError(400, "MCP 图片输入不可用：本次运行没有归档目录", "MCP_IMAGE_INVALID");
  const resolved = await realpath(filename).catch(() => undefined);
  if (!resolved) throw new HttpError(400, "MCP 图片输入不存在：" + path.basename(filename), "MCP_IMAGE_INVALID");
  const relative = path.relative(runDirectory, resolved);
  if (!relative || relative === ".." || relative.startsWith(".." + path.sep) || path.isAbsolute(relative)) {
    throw new HttpError(400, "MCP 图片输入必须是本次运行归档内的文件，拒绝任意本地路径", "MCP_IMAGE_INVALID");
  }
  const info = await stat(resolved);
  if (!info.isFile() || info.size > MAX_IMAGE_BYTES) throw new HttpError(400, "MCP 图片输入无效或超过 20MB", "MCP_IMAGE_INVALID");
  const bytes = await readFile(resolved, { signal });
  if (bytes.length > MAX_IMAGE_BYTES) throw new HttpError(400, "MCP 图片输入超过 20MB", "MCP_IMAGE_INVALID");
  return bytes;
}

/** 本运行自己的鉴权媒体 URL（例如上游 MCP 步骤刚归档的图片）→ 该运行的归档文件。
 *  只认 `/api/v1/runs/<本次 runId>/media/<文件名>`，不读其他运行的文件，也接受不了任意路径。 */
async function localArchivedFile(context: StepExecutionContext, url: string): Promise<string | undefined> {
  const match = /^\/api\/v1\/runs\/([^/]+)\/media\/([^/?#]+)$/.exec(url.trim());
  if (!match) return undefined;
  let runId: string;
  let filename: string;
  try { runId = decodeURIComponent(match[1]!); filename = decodeURIComponent(match[2]!); }
  catch { return undefined; }
  if (runId !== context.runId) return undefined;
  if (!filename || filename.includes("/") || filename.includes("\\") || filename.startsWith(".")) return undefined;
  const runDirectory = await realpath(context.artifacts.directory).catch(() => undefined);
  if (!runDirectory) return undefined;
  const resolved = await realpath(path.join(runDirectory, "outputs", "media", filename)).catch(() => undefined);
  if (!resolved) return undefined;
  const relative = path.relative(runDirectory, resolved);
  if (!relative || relative === ".." || relative.startsWith(".." + path.sep) || path.isAbsolute(relative)) return undefined;
  return resolved;
}

/** 把一张已授权图片转成工具可接受的字符串。默认 data URL，因此对端不需要能读本机路径。 */
async function mediaItemValue(context: StepExecutionContext, item: { locator: { type: string; value?: string; filename?: string; subfolder?: string; location?: string } }, mode: "data_url" | "url" | "path", signal: AbortSignal): Promise<string> {
  if (mode === "url" && item.locator.type === "url" && typeof item.locator.value === "string") {
    if (/^data:image\//i.test(item.locator.value) || /^https?:\/\//i.test(item.locator.value)) return item.locator.value;
  }
  if (mode === "path" && item.locator.type === "path" && typeof item.locator.value === "string") {
    const runDirectory = await realpath(context.artifacts.directory).catch(() => undefined);
    const resolved = await realpath(item.locator.value).catch(() => undefined);
    if (runDirectory && resolved) {
      const relative = path.relative(runDirectory, resolved);
      if (relative && relative !== ".." && !relative.startsWith(".." + path.sep) && !path.isAbsolute(relative)) return resolved;
    }
  }
  if (mode === "path" && item.locator.type === "url" && typeof item.locator.value === "string") {
    const archived = await localArchivedFile(context, item.locator.value);
    if (archived) return archived;
  }
  let bytes: Buffer;
  let mime: string | undefined;
  if (item.locator.type === "path" && typeof item.locator.value === "string") {
    bytes = await readLocalImage(context, item.locator.value, signal);
    mime = imageMime(bytes);
  } else if (item.locator.type === "url" && typeof item.locator.value === "string") {
    const data = decodeDataUrl(item.locator.value);
    const archived = data ? undefined : await localArchivedFile(context, item.locator.value);
    if (archived) { bytes = await readLocalImage(context, archived, signal); mime = imageMime(bytes); }
    else if (data) { bytes = data.bytes; mime = data.mime; }
    else ({ bytes, mime } = await readRemoteBytes(item.locator.value, signal, { purpose: "MCP 参考图" }));
  } else if (item.locator.type === "comfy") {
    const base = context.settings.comfyuiBaseUrl.replace(/\/+$/, "");
    if (!base) throw new HttpError(400, "MCP 图片输入是本机 ComfyUI 附件，但工作台未配置 ComfyUI 地址", "MCP_IMAGE_INVALID");
    const query = new URLSearchParams({ filename: String(item.locator.filename ?? ""), subfolder: String(item.locator.subfolder ?? ""), type: String(item.locator.location ?? "output") });
    ({ bytes, mime } = await readRemoteBytes(base + "/view?" + query.toString(), signal, { purpose: "ComfyUI 附件" }));
  } else {
    throw new HttpError(400, "MCP 图片输入没有可读取的位置", "MCP_IMAGE_INVALID");
  }
  const valid = validateImage(bytes, mime);
  return "data:" + valid.mime + ";base64," + valid.bytes.toString("base64");
}

async function referenceImageValues(context: StepExecutionContext, config: McpToolStepConfig, signal: AbortSignal) {  const total = { bytes: 0, count: 0 };
  const resolved: Record<string, JsonValue[]> = {};
  for (const mapping of config.referenceImages) {
    const media = context.inputValues[mapping.inputKey];
    if (!isRuntimeMediaValue(media) || media.mediaKind !== "image") {
      throw new HttpError(400, `MCP 参考图输入 ${mapping.inputKey} 必须是图片列表`, "MCP_IMAGE_INVALID");
    }
    const items = runtimeMediaItems(media, "image").slice(0, mapping.maxItems ?? MAX_REFERENCE_IMAGES);
    const values: JsonValue[] = [];
    for (const item of items) {
      if (++total.count > MAX_REFERENCE_IMAGES) throw new HttpError(400, "MCP 参考图最多 16 张", "MCP_IMAGE_INVALID");
      const value = await mediaItemValue(context, item as never, mapping.mode, signal);
      const base64 = /^data:[^;]+;base64,(.*)$/s.exec(value)?.[1];
      total.bytes += base64 ? Math.floor(base64.length * 3 / 4) : 0;
      if (total.bytes > MAX_TOTAL_IMAGE_BYTES) throw new HttpError(400, "MCP 参考图总大小超过 64MB", "MCP_IMAGE_INVALID");
      values.push(value);
    }
    if (values.length) resolved[mapping.argument] = values;
  }
  return resolved;
}

function jsonPath(value: unknown, pathText: string): unknown {
  const parts = pathText.trim().replace(/^\.+/, "").split(".").filter(Boolean);
  let current = value;
  for (const part of parts) {
    const match = /^([^[\]]+)((?:\[\d+\])*)$/.exec(part);
    if (!match) return undefined;
    const key = match[1]!;
    if (current === null || current === undefined || typeof current !== "object") return undefined;
    if (Array.isArray(current)) {
      const index = Number(key);
      if (!Number.isSafeInteger(index)) return undefined;
      current = current[index];
    } else {
      const record = current as Record<string, unknown>;
      if (!Object.prototype.hasOwnProperty.call(record, key)) return undefined;
      current = record[key];
    }
    for (const indexText of match[2]!.matchAll(/\[(\d+)\]/g)) {
      if (!Array.isArray(current)) return undefined;
      current = current[Number(indexText[1])];
    }
  }
  return current;
}

function contentText(result: McpToolCallResult): string {
  return result.content
    .filter(item => item.type === "text" && typeof item.text === "string")
    .map(item => String(item.text))
    .join("\n")
    .trim();
}

function parseMaybeJson(text: string): unknown {
  const trimmed = text.trim();
  if (!trimmed || !/^[\[{]/.test(trimmed)) return undefined;
  try { return JSON.parse(trimmed); } catch { return undefined; }
}

function taskIdFrom(result: McpToolCallResult, config: McpToolStepConfig): string | undefined {
  const structured = result.structuredContent;
  const candidatePaths = [config.taskIdPath, structured?.id, structured?.taskId, structured?.generationId].filter((value): value is string => typeof value === "string" && Boolean(value.trim()));
  for (const pathText of candidatePaths) {
    if (structured && config.taskIdPath) {
      const found = jsonPath(structured, pathText);
      if (typeof found === "string" && found.trim()) return found.trim();
    } else if (!structured || pathText === structured.id || pathText === structured.taskId || pathText === structured.generationId) {
      if (pathText.trim()) return pathText.trim();
    }
  }
  const text = contentText(result);
  const parsed = parseMaybeJson(text);
  if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
    const record = parsed as Record<string, unknown>;
    for (const key of [config.taskIdPath, "id", "taskId", "generationId"].filter((value): value is string => typeof value === "string" && Boolean(value.trim()))) {
      const found = config.taskIdPath ? jsonPath(parsed, key) : record[key];
      if (typeof found === "string" && found.trim()) return found.trim();
    }
  }
  const spokenCall = /\b(?:call|invoke)\s+(?:the\s+)?[\w.-]+\s+with\s+(?:id|task\s*id)\s+["']?([A-Za-z0-9][A-Za-z0-9_.:-]{7,199})/i.exec(text);
  if (spokenCall) return spokenCall[1]!;
  const labeled = /\b(?:id|task(?:\s*id)?|generation(?:\s*id)?)\s*[:=]\s*["']?([A-Za-z0-9][A-Za-z0-9_.:-]{7,199})/i.exec(text);
  if (labeled) return labeled[1]!;
  if (/^[A-Za-z0-9][A-Za-z0-9_.:-]{7,199}$/.test(text) && !/^https?:/i.test(text)) return text;
  return undefined;
}

function isPendingText(text: string): boolean {
  return /still|pending|not ready|being (?:made|generated|prepared)|processing|in progress|正在|还在|尚未|等待|queued|running/i.test(text);
}
function isPendingResult(result: McpToolCallResult): boolean {
  const structured = result.structuredContent;
  const status = typeof structured?.status === "string" ? structured.status.toLowerCase() : "";
  const state = typeof structured?.state === "string" ? structured.state.toLowerCase() : "";
  return PENDING_STATUS.has(status) || PENDING_STATUS.has(state) || isPendingText(contentText(result));
}
function isUnavailableText(text: string): boolean {
  return /no (?:image|video|generation|task)|not found|expired|restarted|made over|generate it again|不存在|已过期|重新生成/i.test(text);
}

function boundedText(text: string, limit = POLL_TEXT_LIMIT) {
  const trimmed = text.trim();
  return trimmed.length > limit ? trimmed.slice(0, limit) + "…（已截断，仅用于状态判断）" : trimmed;
}

function sleep(ms: number, signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    if (signal.aborted) { reject(signal.reason ?? new Error("已取消")); return; }
    const timer = setTimeout(() => { signal.removeEventListener("abort", abort); resolve(); }, ms);
    const abort = () => { clearTimeout(timer); reject(signal.reason ?? new Error("已取消")); };
    signal.addEventListener("abort", abort, { once: true });
  });
}

interface ImageBytes { bytes: Buffer; mime?: string }

function collectImageBlocks(result: McpToolCallResult): ImageBytes[] {
  const images: ImageBytes[] = [];
  for (const item of result.content) {
    if (item.type === "image" && typeof item.data === "string" && item.data.length) {
      const raw = item.data as string;
      if (raw.length > Math.ceil(MAX_IMAGE_BYTES / 3) * 4) throw new HttpError(400, "MCP 图片超过 20MB 限制", "MCP_IMAGE_INVALID");
      let bytes: Buffer;
      try { bytes = Buffer.from(raw, "base64"); }
      catch { throw new HttpError(502, "MCP 返回的图片内容无法解码", "MCP_IMAGE_RESULT_INVALID"); }
      images.push({ bytes, mime: typeof item.mimeType === "string" ? item.mimeType : undefined });
      continue;
    }
    const resource = asRecord(item.resource);
    if (item.type === "resource" && resource && typeof resource.blob === "string" && resource.blob.length) {
      const raw = resource.blob as string;
      if (raw.length > Math.ceil(MAX_IMAGE_BYTES / 3) * 4) throw new HttpError(400, "MCP 图片超过 20MB 限制", "MCP_IMAGE_INVALID");
      let bytes: Buffer;
      try { bytes = Buffer.from(raw, "base64"); }
      catch { throw new HttpError(502, "MCP 返回的图片资源无法解码", "MCP_IMAGE_RESULT_INVALID"); }
      images.push({ bytes, mime: typeof resource.mimeType === "string" ? resource.mimeType : undefined });
      continue;
    }
    if (item.type === "resource_link" && typeof item.uri === "string" && /^https?:/i.test(item.uri)) images.push({ bytes: Buffer.alloc(0), mime: "url:" + item.uri });
  }
  if (images.length > MAX_REFERENCE_IMAGES) throw new HttpError(502, "MCP 返回图片数量超过限制", "MCP_IMAGE_RESULT_INVALID");
  if (images.reduce((sum, image) => sum + image.bytes.length, 0) > MAX_TOTAL_IMAGE_BYTES) throw new HttpError(502, "MCP 图片结果总大小超过 64MB", "MCP_IMAGE_RESULT_INVALID");
  return images;
}

function imageUrlsFromResult(result: McpToolCallResult, config: McpToolStepConfig, base: unknown): string[] {
  const urls = new Set<string>();
  const add = (value: unknown) => {
    if (typeof value !== "string" || !value.trim()) return;
    if (/^data:image\//i.test(value) || /^https?:\/\//i.test(value)) urls.add(value);
  };
  for (const pathText of config.imagePaths) {
    const found = jsonPath(base, pathText);
    if (Array.isArray(found)) found.forEach(add); else add(found);
  }
  for (const item of result.content) {
    if (item.type === "resource_link" && typeof item.uri === "string") add(item.uri);
  }
  const text = contentText(result);
  for (const match of text.matchAll(/https?:\/\/[^\s"'<>)}\]]+/g)) {
    const url = match[0].replace(/[.,;:]+$/, "");
    if (/\.(?:png|jpe?g|webp|gif|avif|bmp)(?:[?#]|$)/i.test(url) || /\/(?:image|images|media|files)\//i.test(url)) urls.add(url);
  }
  return [...urls];
}

async function archiveImages(context: StepExecutionContext, images: ImageBytes[], signal: AbortSignal, options: { token?: string; origin?: string; allowedHosts?: readonly string[] }): Promise<JsonValue> {
  const runDirectory = await realpath(context.artifacts.directory);
  const outputRoot = path.join(runDirectory, "outputs", "media");
  const directory = await mkdir(outputRoot, { recursive: true }).then(() => realpath(outputRoot));
  const relative = path.relative(runDirectory, directory);
  if (!relative || relative === ".." || relative.startsWith(".." + path.sep) || path.isAbsolute(relative)) throw new HttpError(500, "MCP 图片归档目录无效", "MCP_IMAGE_RESULT_INVALID");
  const files: string[] = [];
  const valid: Array<{ bytes: Buffer; mime: string }> = [];
  const seen = new Set<string>();
  let total = 0;
  for (const image of images) {
    signal.throwIfAborted();
    let validated: { bytes: Buffer; mime: string };
    if (image.mime?.startsWith("url:")) {
      const fetched = await readRemoteBytes(image.mime.slice(4), signal, { token: options.token, origin: options.origin, allowedHosts: options.allowedHosts, restrictHosts: true, purpose: "MCP 结果图片" });
      validated = validateImage(fetched.bytes, fetched.mime);
    } else validated = validateImage(image.bytes, image.mime);
    total += validated.bytes.length;
    // 完成结果可能同时回显内联图片和同一张图的下载 URL；按字节内容去重，保留首次出现的那一份。
    const digest = createHash("sha256").update(validated.bytes).digest("hex");
    if (seen.has(digest)) continue;
    seen.add(digest);
    valid.push(validated);
  }
  if (total > MAX_TOTAL_IMAGE_BYTES) throw new HttpError(400, "MCP 图片结果总大小超过 64MB", "MCP_IMAGE_RESULT_INVALID");
  try {
    for (const image of valid) {
      const filename = randomUUID() + extensionForMime(image.mime);
      const target = path.join(directory, filename);
      const temporary = target + "." + randomUUID() + ".tmp";
      try {
        await writeFile(temporary, image.bytes, { flag: "wx", signal });
        signal.throwIfAborted();
        await rename(temporary, target);
        files.push(filename);
      } finally { await rm(temporary, { force: true }); }
    }
  } catch (error) {
    await Promise.all(files.map(filename => rm(path.join(directory, filename), { force: true })));
    throw error;
  }
  return createRuntimeMediaValue("image", files.map(filename => ({ url: "/api/v1/runs/" + context.runId + "/media/" + encodeURIComponent(filename) })));
}

function outputsFromResult(result: McpToolCallResult, config: McpToolStepConfig): { result: JsonValue; text: string; taskId?: string } {
  const text = contentText(result);
  const structured = result.structuredContent;
  let base: unknown = structured ?? parseMaybeJson(text) ?? (text ? { text } : {});
  if (config.resultPath && base && typeof base === "object") {
    const selected = jsonPath(base, config.resultPath);
    if (selected !== undefined) base = selected;
  }
  const selectedText = config.textPath && base && typeof base === "object" ? jsonPath(base, config.textPath) : undefined;
  const resultValue = isSafeJsonValue(base) ? base as JsonValue : { text: boundedText(text) } as JsonValue;
  let serialized = JSON.stringify(resultValue);
  if (Buffer.byteLength(serialized, "utf8") > MAX_RESULT_BYTES) throw new HttpError(502, "MCP 工具结果超过 1MB，请配置 resultPath 只取需要的字段", "MCP_RESULT_TOO_LARGE");
  const finalText = typeof selectedText === "string" ? selectedText : text;
  return { result: resultValue, text: finalText.length > MAX_RESULT_BYTES ? finalText.slice(0, MAX_RESULT_BYTES) + "…（结果已截断）" : finalText, taskId: config.asyncMode === "auto" ? taskIdFrom(result, config) : undefined };
}

interface TaskMarker {
  version: 1;
  requestHash: string;
  connectionId: string;
  connectionRevision?: number;
  toolName: string;
  status: "submitting" | "submitted" | "completed";
  taskId?: string;
  resultTool?: string;
  taskIdArgument?: string;
  outputs?: { result?: JsonValue; text?: string; images?: JsonValue; task?: JsonValue };
  createdAt: string;
  updatedAt: string;
}

function markerPath(context: StepExecutionContext) {
  const safe = context.step.id.replace(/[^A-Za-z0-9_.-]/g, "_").slice(0, 80) || "step";
  const item = context.itemIndex === undefined ? "" : "-" + context.itemIndex;
  return path.join(context.artifacts.directory, "mcp", safe + item + ".json");
}

/** A rerun gets a new artifact directory. Copy its source marker into the new run before inspecting it,
 * so the existing paid request identity remains visible across runIds. */
async function copySourceMarker(source: string | undefined, target: string): Promise<void> {
  if (!source) return;
  const temp = target + "." + randomUUID() + ".tmp";
  try {
    await mkdir(path.dirname(target), { recursive: true });
    await copyFile(source, temp);
    await rename(temp, target);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return;
    throw new HttpError(500, "无法恢复 MCP 跨运行任务标记；为避免重复付费已阻止调用", "MCP_MARKER_RECOVERY_FAILED");
  } finally { await rm(temp, { force: true }); }
}

function markerPathForRun(directory: string, context: StepExecutionContext) {
  const safe = context.step.id.replace(/[^A-Za-z0-9_.-]/g, "_").slice(0, 80) || "step";
  const item = context.itemIndex === undefined ? "" : "-" + context.itemIndex;
  return path.join(directory, "mcp", safe + item + ".json");
}

async function readMarker(filename: string): Promise<TaskMarker | undefined> {
  try {
    const parsed = JSON.parse(await readFile(filename, "utf8")) as TaskMarker;
    return parsed && parsed.version === 1 && typeof parsed.requestHash === "string" ? parsed : undefined;
  } catch { return undefined; }
}

async function writeMarker(filename: string, marker: TaskMarker) {
  await mkdir(path.dirname(filename), { recursive: true });
  const temporary = filename + "." + randomUUID() + ".tmp";
  try {
    await writeFile(temporary, JSON.stringify(marker, null, 2), { flag: "wx" });
    await rename(temporary, filename);
  } finally { await rm(temporary, { force: true }); }
}

function markerOutputs(marker: TaskMarker): Record<string, JsonValue> {
  const outputs: Record<string, JsonValue> = {};
  if (marker.outputs?.result !== undefined) outputs.result = marker.outputs.result;
  if (typeof marker.outputs?.text === "string") outputs.text = marker.outputs.text;
  if (marker.outputs?.images !== undefined) outputs.images = createRuntimeMediaValue("image", marker.outputs.images);
  if (marker.outputs?.task !== undefined) outputs.task = marker.outputs.task;
  return outputs;
}

async function pollTask(client: McpStreamableHttpClient, config: McpToolStepConfig, taskId: string, context: StepExecutionContext, redact: (text: string) => string = text => text) {
  const deadline = Date.now() + config.pollTimeoutSeconds * 1000;
  let polls = 0;
  while (true) {
    context.signal.throwIfAborted();
    if (Date.now() > deadline) throw new HttpError(504, `MCP 异步任务等待超时（任务 ${taskId} 仍未完成）；续跑会继续查询同一任务，不会重新生成`, "MCP_TASK_TIMEOUT", { taskId, polls });
    await sleep(config.pollIntervalSeconds * 1000, context.signal);
    const result = await client.callTool(config.taskResultTool, { [config.taskIdArgument]: taskId }, context.signal);
    polls += 1;
    const text = contentText(result);
    if (result.isError) {
      if (isPendingText(text) && !isUnavailableText(text)) continue;
      if (isUnavailableText(text)) throw new HttpError(502, `MCP 异步任务结果不可用（任务 ${taskId}）：${redact(boundedText(text))}`, "MCP_TASK_RESULT_UNAVAILABLE", { taskId, polls });
      throw new HttpError(502, `MCP 异步任务查询失败（任务 ${taskId}）：${redact(boundedText(text))}`, "MCP_TOOL_ERROR", { taskId, polls });
    }
    const hasImage = collectImageBlocks(result).length > 0;
    const hasUrl = imageUrlsFromResult(result, config, result.structuredContent ?? parseMaybeJson(text) ?? {}).length > 0;
    // 完成结果可能回显提示词（例如 "still looking..."），不能让它盖过图片/URL 这类完成信号。
    if (hasImage || hasUrl) return { result, polls, taskId };
    if (isPendingResult(result)) continue;
    if (text) return { result, polls, taskId };
  }
}

export interface McpToolRuntime {
  connection(serverId: string): { serverId: string; url: string; token: string; enabled: boolean; tools?: string[]; revision?: number };
}

/** 执行一个 core.mcp_tool 步骤。 */
export async function runMcpToolStep(context: StepExecutionContext, service: McpConnectionService | McpToolRuntime): Promise<Record<string, JsonValue>> {
  const config = validateMcpToolStep(context.step);
  if (/^generate_video$/i.test(config.toolName)) throw new HttpError(400, "core.mcp_tool 当前仅完整支持文本/JSON与图片结果；generate_video 暂不支持视频归档，请勿把它当作视频生成能力", "MCP_VIDEO_UNSUPPORTED");
  const connection = service.connection(config.connectionId);
  // 工具名必须来自最近一次发现：否则打错一个字就得先发一次付费调用才发现。
  if (connection.tools?.length && !connection.tools.includes(config.toolName)) {
    throw new HttpError(400, `MCP 工具未在最近一次发现中登记：${config.toolName}；请先在集成连接重新发现工具，可选：${connection.tools.slice(0, 20).join("、")}`, "MCP_TOOL_NOT_DISCOVERED");
  }
  if (config.connectionRevision !== undefined && connection.revision !== config.connectionRevision) {
    throw new HttpError(409, `MCP 服务配置已变化（revision ${connection.revision ?? "未知"} ≠ ${config.connectionRevision}）：为避免静默换成另一个服务已停止；请重新确认步骤的服务与工具后再运行`, "MCP_CONNECTION_REVISION_CHANGED");
  }
  const redact = (text: string) => redactMcpText(text, connection.token);
  const timeoutMs = Math.max(1000, context.settings.workflowTimeoutMinutes * 60_000);
  const client = new Client({ url: connection.url, token: connection.token, timeoutMs });
  const argumentsTemplate = renderTemplate(config.arguments, templateInputs(context)) as Record<string, JsonValue>;
  const referenceArguments = await referenceImageValues(context, config, context.signal);
  const args = { ...argumentsTemplate, ...referenceArguments } as Record<string, unknown>;
  const requestHash = createHash("sha256").update(JSON.stringify({ serverId: connection.serverId, toolName: config.toolName, args })).digest("hex");
  const markerFile = markerPath(context);
  // 续跑是新的 runId：来源运行的标记必须先复制到本次归档，才能看到上次已提交的付费请求。
  await copySourceMarker(context.resumeSourceDirectory ? markerPathForRun(context.resumeSourceDirectory, context) : undefined, markerFile);
  const existing = await readMarker(markerFile);

  try {
    if (existing && existing.requestHash === requestHash) {
      if (existing.status === "completed") return markerOutputs(existing);
      if (existing.status === "submitted" && existing.taskId) {
        if (!existing.resultTool || existing.resultTool === config.taskResultTool) {
          try {
            const polled = await pollTask(client, config, existing.taskId, context, redact);
            return await finishTask(context, config, polled, markerFile, requestHash, connection, existing.taskId, "resumed");
          } catch (error) {
            if (!(error instanceof HttpError) || error.code !== "MCP_TASK_RESULT_UNAVAILABLE" || config.onTaskUnavailable !== "regenerate") throw error;
            await context.warn?.("MCP 任务 " + existing.taskId + " 的结果已不可用；按 onTaskUnavailable=regenerate 显式重新生成");
            await rm(markerFile, { force: true });
          }
        } else {
          throw new HttpError(502, "MCP 异步任务已提交，但当前配置的结果工具与任务标记不一致；为避免重复生成已停止，请恢复原 taskResultTool 或显式删除运行归档中的任务标记", "MCP_TASK_RESULT_UNAVAILABLE", { taskId: existing.taskId });
        }
      } else if (existing.status === "submitting") {
        // 上次已开始发送但没能落盘任务 id：无法确认服务是否收到，默认不重发。
        if (config.onTaskUnavailable !== "regenerate") {
          throw new HttpError(409, "MCP 上一次提交结果未知（请求可能已到达服务并计费）；为避免重复付费已停止。请先在服务端确认任务，或显式设置 onTaskUnavailable=regenerate 后重跑", "MCP_SUBMIT_UNCERTAIN");
        }
        await context.warn?.("MCP 上一次提交结果未知；按 onTaskUnavailable=regenerate 显式重新提交");
        await rm(markerFile, { force: true });
      }
    }

    // 发送前先持久化“提交中”：写不进去就不发送，避免进程中断后续跑盲重发。
    const now = new Date().toISOString();
    const submitting: TaskMarker = {
      version: 1, requestHash, connectionId: connection.serverId, toolName: config.toolName, status: "submitting",
      ...(connection.revision !== undefined ? { connectionRevision: connection.revision } : {}),
      createdAt: now, updatedAt: now,
    };
    try { await writeMarker(markerFile, submitting); }
    catch { throw new HttpError(500, "无法写入 MCP 提交标记；为避免结果未知的重复付费，本次没有发送请求", "MCP_MARKER_WRITE_FAILED"); }

    const result = await client.callTool(config.toolName, args, context.signal);
    if (result.isError) {
      const text = contentText(result);
      await rm(markerFile, { force: true });
      throw new HttpError(502, "MCP 工具执行失败：" + redact(boundedText(text || "工具返回 isError")), "MCP_TOOL_ERROR");
    }
    const parsed = outputsFromResult(result, config);
    const taskId = parsed.taskId;
    if (taskId) {
      const submitted: TaskMarker = {
        version: 1, requestHash, connectionId: connection.serverId, toolName: config.toolName, status: "submitted", taskId,
        ...(connection.revision !== undefined ? { connectionRevision: connection.revision } : {}),
        resultTool: config.taskResultTool, taskIdArgument: config.taskIdArgument, createdAt: now, updatedAt: now,
      };
      try { await writeMarker(markerFile, submitted); }
      catch { await context.warn?.("无法写入 MCP 异步任务标记；本次仍会查询同一任务，但进程中断后续跑会按“提交未知”阻止重发"); }
      const polled = await pollTask(client, config, taskId, context, redact);
      return await finishTask(context, config, polled, markerFile, requestHash, connection, taskId, "new");
    }
    const images = await collectAndArchiveImages(context, config, result, connection, context.signal);
    const outputs: Record<string, JsonValue> = { result: parsed.result, text: parsed.text, ...(images ? { images } : {}) };
    await writeCompletedMarker(markerFile, { requestHash, connectionId: connection.serverId, toolName: config.toolName, outputs }, context);
    return outputs;
  } finally {
    await client.close();
  }
}

async function collectAndArchiveImages(context: StepExecutionContext, config: McpToolStepConfig, result: McpToolCallResult, connection: { url: string; token: string }, signal: AbortSignal): Promise<JsonValue | undefined> {
  const blocks = collectImageBlocks(result);
  const base = result.structuredContent ?? parseMaybeJson(contentText(result)) ?? {};
  const urls = imageUrlsFromResult(result, config, base);
  const images: ImageBytes[] = [...blocks, ...urls.map(url => ({ bytes: Buffer.alloc(0), mime: "url:" + url }))];
  if (!images.length) return undefined;
  return archiveImages(context, images, signal, { token: connection.token, origin: new URL(connection.url).origin, allowedHosts: config.imageHosts });
}

async function finishTask(context: StepExecutionContext, config: McpToolStepConfig, polled: { result: McpToolCallResult; polls: number; taskId: string }, markerFile: string, requestHash: string, connection: { serverId: string; url: string; token: string }, taskId: string, source: "new" | "resumed") {
  const parsed = outputsFromResult(polled.result, config);
  const images = await collectAndArchiveImages(context, config, polled.result, connection, context.signal);
  const task: JsonValue = { tool: config.toolName, taskId, resultTool: config.taskResultTool, polls: polled.polls, source };
  const outputs: Record<string, JsonValue> = { result: parsed.result, text: parsed.text, task, ...(images ? { images } : {}) };
  await writeCompletedMarker(markerFile, { requestHash, connectionId: connection.serverId, toolName: config.toolName, taskId, outputs }, context);
  return outputs;
}

async function writeCompletedMarker(markerFile: string, input: { requestHash: string; connectionId: string; toolName: string; taskId?: string; outputs: Record<string, JsonValue> }, context?: StepExecutionContext) {
  const now = new Date().toISOString();
  const marker: TaskMarker = {
    version: 1,
    requestHash: input.requestHash,
    connectionId: input.connectionId,
    toolName: input.toolName,
    status: "completed",
    ...(input.taskId ? { taskId: input.taskId } : {}),
    outputs: {
      result: input.outputs.result,
      text: typeof input.outputs.text === "string" ? input.outputs.text : undefined,
      images: input.outputs.images === undefined ? undefined : runtimeMediaExternalValue(input.outputs.images),
      task: input.outputs.task,
    },
    createdAt: now,
    updatedAt: now,
  };
  await writeMarker(markerFile, marker).catch(async () => {
    // 完成标记写不进去时保留“提交中”。续跑会阻止重发而不是盲重发，需要用户显式 regenerate。
    await context?.warn?.("无法写入 MCP 完成标记；本次结果已返回，但续跑会按“提交未知”阻止重复调用");
  });
}
