import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { createWriteStream, type WriteStream } from "node:fs";
import { mkdir, readFile, rename, rm, writeFile } from "node:fs/promises";
import { request as httpRequest, type IncomingMessage } from "node:http";
import { createServer } from "node:net";
import path from "node:path";
import { pipeline } from "node:stream/promises";
import type { TelaRole } from "../domain/telaContracts.js";
import { HttpError } from "../errors.js";
import { log, type LogLevel } from "../observability/logger.js";
import { cancellationError, delayWithAbort, throwIfAborted } from "./cancellation.js";
import { SerialTaskQueue } from "./resourceQueue.js";

export type TelaServeLog = (level: LogLevel, event: string, fields?: Record<string, unknown>) => void;

export type TelaServeReceipt = { pid: number; port: number };

export type TelaServeProcess = {
  pid: number;
  port: number;
  closed: Promise<void>;
  stop: () => Promise<void>;
  logs: () => { stdout: string; stderr: string };
};

export type TelaServeLauncher = (config: {
  executable: string;
  modelsPath: string;
  device: number;
  startupOptions: string[];
  startTimeoutMs: number;
}) => Promise<TelaServeProcess>;

export type TelaFetchJson = (url: string, init: {
  method: "GET" | "POST" | "DELETE";
  maxBytes?: number;
  allowPlainUpscaleError?: boolean;
  body?: unknown;
  timeoutMs: number;
  signal?: AbortSignal;
}) => Promise<{ status: number; body: Record<string, unknown> }>;

export type TelaServeRequest = {
  role: TelaRole;
  executable: string;
  modelsPath: string;
  device: number;
  prompt: string;
  promptNeg?: string;
  out: string;
  refs: string[];
  firstFrame?: string;
  lastFrame?: string;
  size?: string;
  frames?: number;
  seed?: number;
  cfg?: number;
  audio?: "generate" | "forced" | "none";
  options: string[];
  startupOptions: string[];
  modelSignature: string;
  vramBudget: string;
  maxVideoBytes?: number;
  timeoutMs: number;
  idleFreeSeconds: number;
  signal?: AbortSignal;
  onSpawn?: (receipt: TelaServeReceipt) => Promise<void>;
};

export type TelaServeUpscaleRequest = Pick<TelaServeRequest,
  "executable" | "modelsPath" | "device" | "out" | "maxVideoBytes" | "timeoutMs" | "idleFreeSeconds" | "signal"
> & {
  refs: readonly [string];
  options: readonly ["upscaler=relayvsr:x2"];
};

type ServeOperation = (TelaServeRequest & { kind: "render" }) |
  (TelaServeUpscaleRequest & { kind: "upscale"; role: "relayvsr"; startupOptions: []; modelSignature: "relayvsr:x2" });

export type TelaServeManagerOptions = {
  launch?: TelaServeLauncher;
  fetchJson?: TelaFetchJson;
  startTimeoutMs?: number;
  maxImageBytes?: number;
  maxVideoBytes?: number;
  markerFile?: string;
  log?: TelaServeLog;
  /** True while any workflow run is active or queued; gates the idle VRAM release timer. */
  isRunActive?: () => boolean;
};

export interface TelaServeRunner {
  render(request: TelaServeRequest): Promise<void>;
}

export class TelaServeUnavailableError extends HttpError {
  constructor(message: string) { super(503, message, "TELA_SERVE_UNAVAILABLE"); }
}

type ServeState = "stopped" | "starting" | "ready" | "busy" | "parked";

const defaultStartTimeoutMs = 240_000;
const controlBytes = 256 * 1024;
const imageLimit = 64 * 1024 * 1024;
const videoLimit = 512 * 1024 * 1024;
const cleanupMs = 5000;
const freeTimeoutMs = 30_000;
const allowedEnv = new Set(["PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "USERPROFILE", "HOME", "LANG", "LC_ALL"]);

function baseSignature(request: ServeOperation) {
  // Only startup arguments can select these models on the v1 media routes.
  return JSON.stringify([request.executable, request.modelsPath, request.device, request.startupOptions]);
}

function remaining(deadline: number) {
  const ms = Math.ceil(deadline - performance.now());
  if (ms <= 0) throw new HttpError(504, "Tela serve 请求超时", "TELA_PROCESS_TIMEOUT");
  return ms;
}

function messageOf(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

function boundedTail(text: string, limit = 4000) {
  return text.length <= limit ? text : text.slice(-limit);
}

function renderFailureFields(serve: TelaServeProcess, request: ServeOperation, error: unknown) {
  let stdout = "";
  let stderr = "";
  try {
    const logs = serve.logs();
    stdout = boundedTail(logs.stdout ?? "");
    stderr = boundedTail(logs.stderr ?? "");
  } catch (logError) {
    stdout = "";
    stderr = `读取 serve 日志失败：${messageOf(logError)}`;
  }
  return {
    pid: serve.pid,
    port: serve.port,
    role: request.role,
    code: error instanceof HttpError ? error.code : "TELA_SERVE_FAILED",
    error: messageOf(error),
    stdout,
    stderr,
  };
}

export function serveStartupArgs(config: { modelsPath: string; device: number; port: number; startupOptions: string[] }) {
  return [
    "serve", "--models", config.modelsPath, "--device", String(config.device),
    "--allow-local-paths", "--allow-legacy-render", "--listen", `127.0.0.1:${config.port}`, "--preview", "off",
    ...config.startupOptions.flatMap(option => {
      const separator = option.indexOf("=");
      return separator < 0 ? [`--${option}`] : [`--${option.slice(0, separator)}`, option.slice(separator + 1)];
    }),
  ];
}

/** Starts one long-lived `tela serve` child on an ephemeral loopback port. */
export const launchTelaServe: TelaServeLauncher = async config => {
  const reserved = createServer();
  await new Promise<void>((resolve, reject) => { reserved.once("error", reject); reserved.listen(0, "127.0.0.1", resolve); });
  const port = (reserved.address() as { port: number }).port;
  await new Promise<void>((resolve, reject) => reserved.close(error => error ? reject(error) : resolve()));

  const env = Object.fromEntries(Object.entries(globalThis.process.env).filter(([key]) => allowedEnv.has(key.toUpperCase())));
  const child = spawn(config.executable, serveStartupArgs({ ...config, port }), {
    cwd: path.dirname(config.executable), windowsHide: true, shell: false,
    env: { ...env, TELA_MODELS: config.modelsPath }, stdio: ["ignore", "pipe", "pipe"],
  });
  let stdout = "";
  let stderr = "";
  child.stdout?.on("data", (chunk: Buffer) => { stdout = (stdout + chunk.toString("utf8")).slice(-256_000); });
  child.stderr?.on("data", (chunk: Buffer) => { stderr = (stderr + chunk.toString("utf8")).slice(-8192); });
  let closeResolve!: () => void;
  const closed = new Promise<void>(resolve => { closeResolve = resolve; });
  child.once("close", closeResolve);
  child.once("error", closeResolve);
  try {
    await new Promise<void>((resolve, reject) => { child.once("spawn", resolve); child.once("error", reject); });
  } catch (error) {
    throw new TelaServeUnavailableError(`无法启动 Tela serve：${messageOf(error)}`);
  }
  if (!child.pid) throw new TelaServeUnavailableError("Tela serve 未返回进程 ID");
  return {
    pid: child.pid,
    port,
    closed,
    stop: async () => {
      if (child.exitCode !== null || child.signalCode !== null) return;
      child.kill("SIGTERM");
      const forced = setTimeout(() => { try { child.kill("SIGKILL"); } catch { /* already gone */ } }, 2000);
      await closed;
      clearTimeout(forced);
    },
    logs: () => ({ stdout, stderr }),
  };
};

/**
 * Minimal JSON client over node:http. Global fetch carries undici's hidden
 * headersTimeout/bodyTimeout defaults (300s), which abort long renders that
 * send no response headers until they finish; here only init.timeoutMs applies.
 */
function requestTelaBytes(url: string, init: Parameters<TelaFetchJson>[1], maxBytes: number, outputPart?: string) {
  throwIfAborted(init.signal);
  const payload = init.body === undefined ? undefined : JSON.stringify(init.body);
  return new Promise<{ status: number; bytes: Buffer }>((resolve, reject) => {
    const req = httpRequest(url, {
      method: init.method,
      headers: payload === undefined ? undefined : {
        "content-type": "application/json", "content-length": Buffer.byteLength(payload),
      },
    });
    let settled = false;
    let writing: Promise<Buffer> | undefined;
    let writeClose: Promise<void> | undefined;
    const writeAbort = outputPart === undefined ? undefined : new AbortController();
    const finish = () => {
      if (settled) return false;
      settled = true;
      clearTimeout(timer);
      init.signal?.removeEventListener("abort", abort);
      return true;
    };
    const fail = (error: unknown) => {
      if (!finish()) return;
      req.destroy();
      if (writing) {
        writeAbort?.abort();
        // The write stream may settle before its fd is closed; wait for both so
        // the caller cannot remove the part while a handle is still open.
        void Promise.allSettled([writing, writeClose]).then(() => reject(error));
      } else reject(error);
    };
    const abort = () => fail(cancellationError());
    const timer = setTimeout(() => fail(new HttpError(504, "Tela serve 请求超时", "TELA_PROCESS_TIMEOUT")), init.timeoutMs);
    const disconnected = () => fail(new HttpError(502, "无法连接 Tela serve", "TELA_SERVE_FAILED"));
    req.once("error", () => { if (!writing) disconnected(); });
    req.once("response", response => {
      const status = response.statusCode ?? 0;
      const cap = status >= 400 || outputPart !== undefined && status !== 200 ? Math.min(maxBytes, controlBytes) : maxBytes;
      const large = () => new HttpError(413, "Tela serve 响应超过大小上限", "TELA_SERVE_TOO_LARGE");
      if (Number(response.headers["content-length"]) > cap) {
        response.on("error", disconnected);
        fail(large());
        return;
      }
      if (outputPart !== undefined && status === 200) {
        const writeStream = createWriteStream(outputPart, { flags: "wx" });
        writeClose = new Promise<void>(resolve => {
          writeStream.once("close", () => resolve());
          writeStream.once("error", () => resolve());
        });
        writing = streamVideoPart(response, outputPart, cap, large, writeAbort?.signal, writeStream);
        void writing.then(bytes => {
          if (finish()) {
            // Even a successful pipeline can resolve before the fd is closed.
            void writeClose!.then(() => resolve({ status, bytes }));
          }
        }, error => {
          if (response.aborted && !(error instanceof HttpError)) disconnected();
          else fail(error);
        });
        return;
      }
      response.on("error", disconnected);
      response.once("aborted", disconnected);
      let size = 0;
      const chunks: Buffer[] = [];
      response.on("data", (chunk: Buffer) => {
        if (settled) return;
        size += chunk.length;
        if (size > cap) { fail(large()); return; }
        chunks.push(chunk);
      });
      response.once("end", () => { if (finish()) resolve({ status, bytes: Buffer.concat(chunks, size) }); });
    });
    init.signal?.addEventListener("abort", abort, { once: true });
    if (init.signal?.aborted) { abort(); return; }
    req.end(payload);
  });
}

async function streamVideoPart(response: IncomingMessage, part: string, cap: number, tooLarge: () => HttpError, signal?: AbortSignal, writeStream: WriteStream = createWriteStream(part, { flags: "wx" })) {
  let size = 0;
  let prefix = Buffer.alloc(0);
  await pipeline(response, async function* (source) {
    for await (const chunk of source as AsyncIterable<Buffer>) {
      size += chunk.length;
      if (size > cap) throw tooLarge();
      if (prefix.length < 12) prefix = Buffer.concat([prefix, chunk.subarray(0, 12 - prefix.length)]);
      yield chunk;
    }
  }, writeStream, { signal });
  return prefix;
}

export const fetchTelaJson: TelaFetchJson = async (url, init) => {
  const { status, bytes } = await requestTelaBytes(url, init, init.maxBytes ?? controlBytes);
  const text = bytes.toString("utf8");
  try {
    const value: unknown = text ? JSON.parse(text) : {};
    if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error();
    return { status, body: value as Record<string, unknown> };
  } catch {
    // Old routers may return plain text or HTML instead of JSON for missing routes.
    const body = { message: text.slice(0, 2048) };
    if (status === 404 || status === 405 || init.allowPlainUpscaleError && unsupportedUpscaleSubmit(status, body)) return { status, body };
    throw new HttpError(502, "Tela serve 返回无效 JSON", "TELA_SERVE_INVALID_RESPONSE");
  }
};

export class TelaServeStatusError extends HttpError {
  constructor(public readonly body: unknown, status: number) {
    super(status >= 400 && status <= 599 ? status : 502, `Tela serve 返回 HTTP ${status}`, "TELA_SERVE_STATUS");
  }
}

/** With outputPart, stream the body to disk and return only the MP4 header for validation. */
export async function fetchTelaBinary(url: string, init: { timeoutMs: number; maxBytes?: number; signal?: AbortSignal; outputPart?: string }) {
  const { status, bytes } = await requestTelaBytes(url, { ...init, method: "GET" }, init.maxBytes ?? videoLimit, init.outputPart);
  if (status !== 200) {
    const text = bytes.subarray(0, controlBytes).toString("utf8");
    let body: unknown = text;
    try { body = JSON.parse(text); } catch { /* non-JSON errors keep their bounded text */ }
    throw new TelaServeStatusError(body, status);
  }
  return bytes;
}

/**
 * Owns the one warm serve process. Tela runs are already serialized by TelaGpuQueue;
 * this queue only protects lazy start, /free and /render transitions from each other.
 */
export class TelaServeManager {
  private readonly launch: TelaServeLauncher;
  private readonly fetchJson: TelaFetchJson;
  private readonly startTimeoutMs: number;
  private readonly maxImageBytes: number;
  private readonly maxVideoBytes: number;
  private readonly markerFile?: string;
  private readonly log: TelaServeLog;
  private readonly isRunActive?: () => boolean;
  private readonly queue = new SerialTaskQueue();
  private serve?: TelaServeProcess;
  private baseSignature?: string;
  private lastSignature?: string;
  private state: ServeState = "stopped";
  private activeRender = 0;
  private idleTimer?: NodeJS.Timeout;
  private generation = 0;
  private stopRequested = false;

  constructor(options: TelaServeManagerOptions = {}) {
    this.launch = options.launch ?? launchTelaServe;
    this.fetchJson = options.fetchJson ?? fetchTelaJson;
    this.startTimeoutMs = options.startTimeoutMs ?? defaultStartTimeoutMs;
    this.maxImageBytes = options.maxImageBytes ?? imageLimit;
    this.maxVideoBytes = options.maxVideoBytes ?? videoLimit;
    this.markerFile = options.markerFile;
    this.log = options.log ?? log;
    this.isRunActive = options.isRunActive;
  }

  render(request: TelaServeRequest): Promise<void> {
    return this.run({ ...request, kind: "render" });
  }

  /** The standalone payload is fixed: a local reference and the RelayVSR option only. */
  upscale(request: TelaServeUpscaleRequest): Promise<void> {
    return this.run({ ...request, kind: "upscale", role: "relayvsr", startupOptions: [], modelSignature: "relayvsr:x2" });
  }

  private async run(request: ServeOperation): Promise<void> {
    throwIfAborted(request.signal);
    if (this.stopRequested) throw new TelaServeUnavailableError("Tela serve 正在停止");
    const deadline = performance.now() + request.timeoutMs;
    const waiting = new AbortController();
    const queueSignal = request.signal ? AbortSignal.any([request.signal, waiting.signal]) : waiting.signal;
    const timer = setTimeout(() => waiting.abort(), request.timeoutMs);
    try {
      await this.queue.run(async () => {
        // Stop this waiter's timer at acquisition. It must never interrupt
        // another render or its post-accept cleanup.
        clearTimeout(timer);
        if (this.stopRequested) throw new TelaServeUnavailableError("Tela serve 正在停止");
        remaining(deadline);
        await this.ensureStarted(request, deadline);
        await this.renderLocked(request, deadline);
      }, queueSignal);
    } catch (error) {
      if (waiting.signal.aborted && !request.signal?.aborted) throw new HttpError(504, "Tela serve 请求超时", "TELA_PROCESS_TIMEOUT");
      throw error;
    } finally { clearTimeout(timer); }
  }

  /** Stops immediately when idle; with a render in flight, lets it finish and blocks new serve renders. */
  async stopWhenIdle(): Promise<void> {
    this.cancelIdle();
    if (this.activeRender === 0) { await this.stop(); return; }
    this.stopRequested = true;
  }

  /** Called before other GPU work; never throws and never starts a stopped serve. */
  async freeIfIdle(): Promise<void> {
    if (!this.serve || this.activeRender > 0 || this.stopRequested || this.state !== "ready") return;
    try {
      await this.queue.run(async () => {
        if (!this.serve || this.activeRender > 0 || this.stopRequested || this.state !== "ready") return;
        this.cancelIdle();
        await this.free(this.serve);
      });
    } catch (error) {
      this.log("warn", "tela.serve.free_failed", { error: messageOf(error) });
      await this.stopInternal();
    }
  }

  /** Called when the admin re-enables serve; does not start a process by itself. */
  resume(): void { this.stopRequested = false; }

  async stop(): Promise<void> {
    this.stopRequested = false;
    await this.stopInternal();
  }

  private async stopInternal(): Promise<void> {
    this.cancelIdle();
    this.generation += 1;
    const serve = this.serve;
    this.serve = undefined;
    this.baseSignature = undefined;
    this.lastSignature = undefined;
    this.state = "stopped";
    if (serve) {
      try { await serve.stop(); }
      catch (error) { this.log("warn", "tela.serve.stop_failed", { error: messageOf(error), pid: serve.pid, port: serve.port }); }
    }
    await this.deleteMarker();
  }

  private async ensureStarted(request: ServeOperation, deadline: number): Promise<void> {
    if (!this.serve || this.state === "stopped" || this.baseSignature !== baseSignature(request)) {
      await this.start(request, deadline);
    }
  }

  private async start(request: ServeOperation, deadline: number): Promise<void> {
    if (this.serve) await this.stop();
    await this.cleanupStale();
    const generation = ++this.generation;
    let serve: TelaServeProcess;
    const startTimeoutMs = Math.min(this.startTimeoutMs, remaining(deadline));
    try {
      serve = await this.launch({
        executable: request.executable, modelsPath: request.modelsPath,
        device: request.device, startupOptions: request.startupOptions, startTimeoutMs,
      });
    } catch (error) {
      throw error instanceof TelaServeUnavailableError ? error : new TelaServeUnavailableError(`Tela serve 启动失败：${messageOf(error)}`);
    }
    if (generation !== this.generation || request.signal?.aborted) {
      await serve.stop().catch(() => undefined);
      throwIfAborted(request.signal);
      throw new TelaServeUnavailableError("Tela serve 启动已取消");
    }
    this.serve = serve;
    this.baseSignature = baseSignature(request);
    this.state = "starting";
    void serve.closed.then(() => {
      if (this.serve !== serve) return;
      this.serve = undefined;
      this.baseSignature = undefined;
      this.lastSignature = undefined;
      this.state = "stopped";
      this.cancelIdle();
      this.log("warn", "tela.serve.exited", { pid: serve.pid, port: serve.port });
    }).catch(() => undefined);
    try {
      await this.waitForHealth(serve, deadline, request.signal);
      if (generation !== this.generation) throw new TelaServeUnavailableError("Tela serve 启动已取消");
      this.state = "ready";
      await this.writeMarker(serve);
    } catch (error) {
      await this.stopInternal();
      throw error;
    }
  }

  private async waitForHealth(serve: TelaServeProcess, deadline: number, signal?: AbortSignal): Promise<void> {
    const healthDeadline = Math.min(performance.now() + this.startTimeoutMs, deadline);
    while (performance.now() < healthDeadline) {
      throwIfAborted(signal);
      try {
        const response = await this.fetchJson(`http://127.0.0.1:${serve.port}/health`, {
          method: "GET", timeoutMs: Math.min(2000, remaining(healthDeadline)), signal,
        });
        if (response.status === 200 && response.body.ok === true && (response.body.ready === undefined || response.body.ready === true)) return;
      } catch (error) {
        if (signal?.aborted) throw error;
      }
      await delayWithAbort(Math.min(100, Math.max(0, healthDeadline - performance.now())), signal);
    }
    remaining(deadline);
    throw new TelaServeUnavailableError("Tela serve 启动超时");
  }

  private async renderLocked(request: ServeOperation, deadline: number): Promise<void> {
    throwIfAborted(request.signal);
    this.cancelIdle();
    const serve = this.serve;
    if (!serve) throw new TelaServeUnavailableError("Tela serve 未启动");
    if (this.lastSignature !== undefined && this.lastSignature !== request.modelSignature) {
      try { await this.free(serve, Math.min(freeTimeoutMs, remaining(deadline)), request.signal); }
      catch (error) {
        await this.stopInternal();
        if (request.signal?.aborted || error instanceof HttpError && error.code === "TELA_PROCESS_TIMEOUT") throw error;
        throw new HttpError(502, "Tela serve 释放显存失败", "TELA_SERVE_FREE_FAILED");
      }
    }
    try { if (request.kind === "render") await request.onSpawn?.({ pid: serve.pid, port: serve.port }); }
    catch (error) { await this.stopInternal(); throw error; }

    this.activeRender += 1;
    this.state = "busy";
    try {
      const base = `http://127.0.0.1:${serve.port}`;
      if (request.kind === "upscale") await this.renderUpscaleMedia(base, request, deadline);
      else {
        const payload = mediaRequest(request);
        if (!payload || !await this.renderMedia(base, request, payload, deadline)) {
          const reply = await this.fetchJson(`${base}/render`, {
            method: "POST", body: renderBody(request), timeoutMs: remaining(deadline), signal: request.signal,
          });
          if (reply.status !== 200 || reply.body.ok !== true) throw new HttpError(502, "Tela serve render 失败", "TELA_SERVE_FAILED", { status: reply.status });
        }
      }
      if (this.serve === serve) this.lastSignature = request.modelSignature;
    } catch (error) {
      const timedOut = error instanceof HttpError && error.code === "TELA_PROCESS_TIMEOUT";
      if (!request.signal?.aborted) this.log("warn", timedOut ? "tela.serve.render_timeout" : "tela.serve.render_failed", renderFailureFields(serve, request, error));
      await this.stopInternal();
      if (request.signal?.aborted) throw cancellationError();
      throw error instanceof HttpError && !(error instanceof TelaServeUnavailableError) ? error : new HttpError(502, "Tela serve render 失败", "TELA_SERVE_FAILED");
    } finally {
      this.activeRender -= 1;
      if (this.stopRequested) await this.stopInternal();
      else {
        if (this.serve) this.state = "ready";
        this.scheduleIdle(request.idleFreeSeconds);
      }
    }
  }

  /** False means the initial endpoint was definitively absent before acceptance. */
  private async renderMedia(base: string, request: TelaServeRequest, payload: MediaRequest, deadline: number): Promise<boolean> {
    const endpoint = base + payload.path;
    const video = payload.path === "/v1/videos";
    const signal = request.signal;
    const submit = await this.fetchJson(endpoint, {
      method: "POST", body: payload.body, timeoutMs: remaining(deadline), signal,
      maxBytes: video ? controlBytes : Math.ceil(this.maxImageBytes / 3) * 4 + controlBytes,
    });
    if (missingSubmitRoute(submit.status, submit.body)) return false;
    if (submit.status !== (video ? 202 : 200)) throw new TelaServeStatusError(submit.body, submit.status);
    if (!video) {
      const bytes = imageBytes(submit.body, this.maxImageBytes);
      remaining(deadline);
      await publishOutput(request.out, bytes, signal, deadline);
    } else {
      await this.completeVideo(endpoint, submit.body.id, request, deadline);
    }
    return true;
  }

  private async renderUpscaleMedia(base: string, request: TelaServeUpscaleRequest, deadline: number): Promise<void> {
    const endpoint = `${base}/v1/videos`;
    const submit = await this.fetchJson(endpoint, {
      method: "POST",
      body: { refs: [path.resolve(request.refs[0])], options: ["upscaler=relayvsr:x2"] },
      timeoutMs: remaining(deadline), signal: request.signal, maxBytes: controlBytes, allowPlainUpscaleError: true,
    });
    if (unsupportedUpscaleSubmit(submit.status, submit.body)) {
      throw new HttpError(submit.status, "Tela serve 不支持独立视频超分", "TELA_SERVE_UNSUPPORTED");
    }
    if (submit.status !== 202) throw new TelaServeStatusError(submit.body, submit.status);
    await this.completeVideo(endpoint, submit.body.id, request, deadline);
  }

  private async completeVideo(endpoint: string, id: unknown, request: Pick<TelaServeRequest, "out" | "maxVideoBytes" | "signal">, deadline: number): Promise<void> {
    const { signal } = request;
    if (typeof id !== "string" || !id.trim() || id.length > 512 || id === "." || id === "..") throw invalidResponse();
    const url = endpoint + "/" + encodeURIComponent(id);
    try {
      for (let waitMs = 100;; waitMs = Math.min(1000, waitMs * 2)) {
        throwIfAborted(signal);
        const poll = await this.fetchJson(url, { method: "GET", timeoutMs: remaining(deadline), signal });
        if (poll.status !== 200) throw new TelaServeStatusError(poll.body, poll.status);
        if (poll.body.status === "completed") break;
        if (poll.body.status === "failed") throw new HttpError(502, "Tela 视频任务失败", "TELA_SERVE_FAILED");
        if (poll.body.status !== "queued" && poll.body.status !== "in_progress") throw invalidResponse();
        await delayWithAbort(Math.min(waitMs, remaining(deadline)), signal);
      }
      const part = `${request.out}.${randomUUID()}.part`;
      try {
        // Large postproc videos cannot be accumulated in a single Buffer.
        const header = await fetchTelaBinary(url + "/content", {
          timeoutMs: remaining(deadline), maxBytes: request.maxVideoBytes ?? this.maxVideoBytes, signal, outputPart: part,
        });
        if (header.length < 12 || header.toString("ascii", 4, 8) !== "ftyp") throw invalidResponse();
        throwIfAborted(signal);
        remaining(deadline);
        await rename(part, request.out);
      } finally { await rm(part, { force: true }).catch(() => undefined); }
    } finally {
      // An accepted job is never resubmitted, even if polling/download/cleanup fails.
      // Cleanup has its own small budget and must still run after caller cancellation.
      try {
        const cleanup = await this.fetchJson(url, { method: "DELETE", timeoutMs: cleanupMs });
        if (cleanup.status < 200 || cleanup.status >= 300) throw new TelaServeStatusError(cleanup.body, cleanup.status);
      } catch {
        this.log("warn", "tela.serve.video_cleanup_failed", {});
        await this.stopInternal();
      }
    }
  }

  private async free(serve: TelaServeProcess, timeoutMs = freeTimeoutMs, signal?: AbortSignal): Promise<void> {
    const response = await this.fetchJson(`http://127.0.0.1:${serve.port}/free`, { method: "POST", timeoutMs, signal });
    if (response.status !== 200 || response.body.ok !== true) throw new Error("Tela serve /free 失败");
    this.state = "parked";
    this.log("info", "tela.serve.freed", { pid: serve.pid, port: serve.port, vramFreeMb: response.body.vram_free_mb });
  }

  private scheduleIdle(seconds: number): void {
    this.cancelIdle();
    if (seconds <= 0 || !this.serve) return;
    const arm = () => {
      this.idleTimer = setTimeout(() => {
        this.idleTimer = undefined;
        if (this.isRunActive?.()) { arm(); return; }
        void this.freeIfIdle();
      }, seconds * 1000);
      this.idleTimer.unref();
    };
    arm();
  }

  private cancelIdle(): void {
    if (this.idleTimer) clearTimeout(this.idleTimer);
    this.idleTimer = undefined;
  }

  private async writeMarker(serve: TelaServeProcess): Promise<void> {
    if (!this.markerFile) return;
    try {
      await mkdir(path.dirname(this.markerFile), { recursive: true });
      await writeFile(this.markerFile, JSON.stringify({ version: 1, pid: serve.pid, port: serve.port, startedAt: new Date().toISOString() }), { flush: true });
    } catch (error) {
      this.log("warn", "tela.serve.marker_failed", { error: messageOf(error) });
    }
  }

  private async deleteMarker(): Promise<void> {
    if (this.markerFile) await rm(this.markerFile, { force: true }).catch(() => undefined);
  }

  private async cleanupStale(): Promise<void> {
    if (!this.markerFile) return;
    let raw: string;
    try { raw = await readFile(this.markerFile, "utf8"); }
    catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ENOENT") this.log("warn", "tela.serve.marker_read_failed", { error: messageOf(error) });
      return;
    }
    try {
      const marker = JSON.parse(raw) as { version?: unknown; pid?: unknown; port?: unknown };
      if (marker.version !== 1 || !Number.isInteger(marker.pid) || !Number.isInteger(marker.port)) return;
      const pid = marker.pid as number;
      const port = marker.port as number;
      if (pid <= 0 || port <= 0 || port > 65_535 || pid === globalThis.process.pid) return;
      try { globalThis.process.kill(pid, 0); } catch { return; }
      try {
        const response = await this.fetchJson(`http://127.0.0.1:${port}/health`, { method: "GET", timeoutMs: 1000 });
        if (response.status !== 200 || response.body.ok !== true) return;
        try { globalThis.process.kill(pid, "SIGTERM"); } catch { return; }
        await new Promise(resolve => setTimeout(resolve, 500));
        try { globalThis.process.kill(pid, "SIGKILL"); } catch { /* exited after SIGTERM */ }
        this.log("warn", "tela.serve.stale_stopped", { pid, port });
      } catch { /* unverified process is never killed */ }
    } catch {
      // Invalid marker is removed below; it has no trustworthy identity to act on.
    } finally {
      await rm(this.markerFile, { force: true }).catch(() => undefined);
    }
  }
}

type MediaRequest = { path: string; body: Record<string, unknown> };
const startupOnly = new Set([
  "reset", "preset", "models", "checkpoint", "text-encoder", "tokenizer", "act-scales", "hessians",
  "capture-hessians", "lora", "format", "hadamard", "device", "encode-cache", "preload-codecs",
  "one-shot", "oneshot", "vram-budget", "refmod", "quant",
]);
function normalizedOption(option: string) {
  const i = option.indexOf("=");
  const key = (i < 0 ? option : option.slice(0, i)).toLowerCase().replaceAll("_", "-");
  return { key, value: key + (i < 0 ? "" : option.slice(i)) };
}

function mediaRequest(request: TelaServeRequest): MediaRequest | undefined {
  const image = request.role === "image";
  // Do not silently drop settings with no verified v1 representation. Choose
  // the full /render payload *before* making any request to the media endpoint.
  if (request.promptNeg || request.vramBudget !== "auto" ||
      image && (request.cfg !== undefined || request.frames !== undefined && request.frames !== 1 ||
        request.audio !== undefined && request.audio !== "none" || request.firstFrame || request.lastFrame)) return;
  const startup = request.startupOptions.map(normalizedOption);
  const startupKeys = new Set(startup.map(x => x.key));
  const options: string[] = [];
  for (const option of request.options) {
    const { key, value } = normalizedOption(option);
    if (!startupKeys.has(key) && !startupOnly.has(key)) { options.push(option); continue; }
    const loaded = startup.findIndex(x => x.value === value);
    if (loaded === -1) return;
    startup.splice(loaded, 1);
  }
  const body: Record<string, unknown> = { prompt: request.prompt };
  if (request.size !== undefined) body.size = request.size;
  if (request.seed !== undefined) body.seed = request.seed;
  if (options.length) body.options = options;
  if (image) {
    Object.assign(body, { response_format: "b64_json", output_format: "png" });
    if (request.refs.length) body.image = request.refs;
    return { path: request.refs.length ? "/v1/images/edits" : "/v1/images/generations", body };
  }
  Object.assign(body, { refs: request.refs, first_frame: request.firstFrame, last_frame: request.lastFrame,
    frames: request.frames, cfg: request.cfg, audio: request.audio });
  return { path: "/v1/videos", body };
}

function missingSubmitRoute(status: number, body: Record<string, unknown>) {
  if (status !== 404 && status !== 405) return false;
  if (body.id !== undefined || body.job_id !== undefined || body.status !== undefined) return false;
  if (Object.keys(body).length === 0) return true;
  const detail = body.message ?? body.error ?? body.detail;
  if (typeof detail !== "string") return false;
  // A resource-specific "model/file not found" is not an unsupported route.
  const text = detail.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim();
  return /^(?:(?:404|405)\s*[:-]?\s*)?(?:not found|method not allowed|page not found|unsupported|route not found|unsupported route)[.!]?$/i.test(text) ||
    /^(?:error\s+)?cannot post \/v1\/(?:videos|images\/(?:edits|generations))[.!]?$/i.test(text);
}

const upscaleFeature = "(?:standalone(?: (?:video )?upscal(?:er|e|ing))?|(?:video )?upscal(?:er|e|ing))(?: ['\"`]?relayvsr:x2['\"`]?)?";
const unsupportedUpscale = new RegExp(
  `^(?:(?:unsupported|not supported) (?:the )?${upscaleFeature}|${upscaleFeature} (?:is )?(?:not supported|unsupported))[.!]?$`, "i",
);

function unsupportedUpscaleSubmit(status: number, body: Record<string, unknown>) {
  if (status !== 400 && status !== 404 && status !== 405) return false;
  if (body.id !== undefined || body.job_id !== undefined || body.status !== undefined) return false;
  const detail = body.error ?? body.message ?? body.detail;
  const message: unknown = detail && typeof detail === "object" && "message" in detail ? detail.message : detail;
  return typeof message === "string" && unsupportedUpscale.test(message.trim().replace(/\s+/g, " "));
}

function invalidResponse() { return new HttpError(502, "Tela serve 返回无效的媒体响应", "TELA_SERVE_INVALID_RESPONSE"); }
function imageBytes(body: Record<string, unknown>, limit: number) {
  if (!Array.isArray(body.data) || body.output_format !== undefined && body.output_format !== "png") throw invalidResponse();
  const value: unknown = body.data[0]?.b64_json;
  if (typeof value !== "string" || !value || value.length % 4) throw invalidResponse();
  const decodedLength = value.length / 4 * 3 - (value.endsWith("==") ? 2 : value.endsWith("=") ? 1 : 0);
  if (decodedLength > limit) throw new HttpError(413, "Tela 图片响应超过大小上限", "TELA_SERVE_TOO_LARGE");
  const bytes = Buffer.from(value, "base64");
  if (bytes.length !== decodedLength || bytes.toString("base64") !== value ||
      !bytes.subarray(0, 8).equals(Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]))) throw invalidResponse();
  return bytes;
}

async function publishOutput(out: string, bytes: Buffer, signal: AbortSignal | undefined, deadline: number) {
  throwIfAborted(signal);
  const part = `${out}.${randomUUID()}.part`;
  try {
    await writeFile(part, bytes, { flag: "wx", signal });
    throwIfAborted(signal);
    remaining(deadline);
    await rename(part, out);
  } finally { await rm(part, { force: true }).catch(() => undefined); }
}

function renderBody(request: TelaServeRequest) {
  const body: Record<string, unknown> = {
    prompt: request.prompt,
    out: request.out,
    refs: request.refs,
    options: request.options,
    vram_budget: request.vramBudget,
  };
  if (request.promptNeg !== undefined) body.prompt_neg = request.promptNeg;
  if (request.firstFrame !== undefined) body.first_frame = request.firstFrame;
  if (request.lastFrame !== undefined) body.last_frame = request.lastFrame;
  if (request.size !== undefined) body.size = request.size;
  if (request.frames !== undefined) body.frames = request.frames;
  if (request.seed !== undefined) body.seed = request.seed;
  if (request.cfg !== undefined) body.cfg = request.cfg;
  if (request.audio !== undefined) body.audio = request.audio;
  return body;
}
