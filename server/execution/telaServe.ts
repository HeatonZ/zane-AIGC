import { spawn } from "node:child_process";
import { mkdir, readFile, rm, writeFile } from "node:fs/promises";
import { request as httpRequest } from "node:http";
import { createServer } from "node:net";
import path from "node:path";
import type { TelaRole } from "../domain/telaContracts.js";
import { HttpError } from "../errors.js";
import { log, type LogLevel } from "../observability/logger.js";
import { cancellationError, delayWithAbort, throwIfAborted, waitForAbortable } from "./cancellation.js";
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
  method: "GET" | "POST";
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
  timeoutMs: number;
  idleFreeSeconds: number;
  signal?: AbortSignal;
  onSpawn?: (receipt: TelaServeReceipt) => Promise<void>;
};

export type TelaServeManagerOptions = {
  launch?: TelaServeLauncher;
  fetchJson?: TelaFetchJson;
  startTimeoutMs?: number;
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

const defaultStartTimeoutMs = 120_000;
const freeTimeoutMs = 30_000;
const allowedEnv = new Set(["PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "USERPROFILE", "HOME", "LANG", "LC_ALL"]);

function baseSignature(executable: string, modelsPath: string, device: number) {
  return JSON.stringify([executable, modelsPath, device]);
}

function messageOf(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

function boundedTail(text: string, limit = 4000) {
  return text.length <= limit ? text : text.slice(-limit);
}

function renderFailureFields(serve: TelaServeProcess, request: TelaServeRequest, error: unknown) {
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

/** Starts one long-lived `tela serve` child on an ephemeral loopback port. */
export const launchTelaServe: TelaServeLauncher = async config => {
  const reserved = createServer();
  await new Promise<void>((resolve, reject) => { reserved.once("error", reject); reserved.listen(0, "127.0.0.1", resolve); });
  const port = (reserved.address() as { port: number }).port;
  await new Promise<void>((resolve, reject) => reserved.close(error => error ? reject(error) : resolve()));

  const env = Object.fromEntries(Object.entries(globalThis.process.env).filter(([key]) => allowedEnv.has(key.toUpperCase())));
  const child = spawn(config.executable, [
    "serve", "--models", config.modelsPath, "--device", String(config.device),
    "--listen", `127.0.0.1:${port}`, "--preview", "off",
    ...config.startupOptions.flatMap(option => {
      const separator = option.indexOf("=");
      return [`--${option.slice(0, separator)}`, option.slice(separator + 1)];
    }),
  ], {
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
export const fetchTelaJson: TelaFetchJson = async (url, init) => {
  throwIfAborted(init.signal);
  const payload = init.body === undefined ? undefined : JSON.stringify(init.body);
  return await new Promise((resolve, reject) => {
    let settled = false;
    let req: ReturnType<typeof httpRequest> | undefined;
    const finish = (action: () => void) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      init.signal?.removeEventListener("abort", onAbort);
      action();
    };
    const fail = (error: unknown) => finish(() => reject(error));
    const onAbort = () => {
      req?.destroy();
      fail(cancellationError());
    };
    const timer = setTimeout(() => {
      req?.destroy();
      fail(new HttpError(504, "Tela serve 请求超时", "TELA_PROCESS_TIMEOUT"));
    }, init.timeoutMs);
    try {
      req = httpRequest(url, {
        method: init.method,
        headers: payload === undefined ? undefined : {
          "content-type": "application/json",
          "content-length": Buffer.byteLength(payload),
        },
      }, response => {
        const chunks: Buffer[] = [];
        response.on("data", (chunk: Buffer) => chunks.push(chunk));
        response.on("error", () => fail(new HttpError(502, "无法连接 Tela serve", "TELA_SERVE_FAILED")));
        response.on("end", () => {
          const text = Buffer.concat(chunks).toString("utf8");
          let body: Record<string, unknown>;
          try { body = text ? JSON.parse(text) as Record<string, unknown> : {}; }
          catch { fail(new HttpError(502, "Tela serve 返回无效 JSON", "TELA_SERVE_INVALID_RESPONSE")); return; }
          finish(() => resolve({ status: response.statusCode ?? 0, body }));
        });
      });
    } catch {
      fail(new HttpError(502, "无法连接 Tela serve", "TELA_SERVE_FAILED"));
      return;
    }
    req.on("error", () => {
      if (settled) return;
      fail(init.signal?.aborted ? cancellationError() : new HttpError(502, "无法连接 Tela serve", "TELA_SERVE_FAILED"));
    });
    init.signal?.addEventListener("abort", onAbort, { once: true });
    if (init.signal?.aborted) { onAbort(); return; }
    req.end(payload);
  });
};

/**
 * Owns the one warm serve process. Tela runs are already serialized by TelaGpuQueue;
 * this queue only protects lazy start, /free and /render transitions from each other.
 */
export class TelaServeManager {
  private readonly launch: TelaServeLauncher;
  private readonly fetchJson: TelaFetchJson;
  private readonly startTimeoutMs: number;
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
  private startPromise?: Promise<void>;
  private generation = 0;
  private stopRequested = false;

  constructor(options: TelaServeManagerOptions = {}) {
    this.launch = options.launch ?? launchTelaServe;
    this.fetchJson = options.fetchJson ?? fetchTelaJson;
    this.startTimeoutMs = options.startTimeoutMs ?? defaultStartTimeoutMs;
    this.markerFile = options.markerFile;
    this.log = options.log ?? log;
    this.isRunActive = options.isRunActive;
  }

  async render(request: TelaServeRequest): Promise<void> {
    throwIfAborted(request.signal);
    if (this.stopRequested) throw new TelaServeUnavailableError("Tela serve 正在停止");
    await this.ensureStarted(request);
    await this.queue.run(async () => {
      if (this.stopRequested) throw new TelaServeUnavailableError("Tela serve 正在停止");
      return this.renderLocked(request);
    }, request.signal);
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

  private async ensureStarted(request: TelaServeRequest): Promise<void> {
    if (this.stopRequested) throw new TelaServeUnavailableError("Tela serve 正在停止");
    const signature = baseSignature(request.executable, request.modelsPath, request.device);
    for (;;) {
      if (this.serve && this.baseSignature === signature && this.state !== "stopped") return;
      if (this.startPromise) {
        await waitForAbortable(this.startPromise, request.signal);
        continue;
      }
      const starting = this.start(request);
      this.startPromise = starting;
      try { await waitForAbortable(starting, request.signal); }
      finally { if (this.startPromise === starting) this.startPromise = undefined; }
      return;
    }
  }

  private async start(request: TelaServeRequest): Promise<void> {
    if (this.serve) await this.stop();
    await this.cleanupStale();
    const generation = ++this.generation;
    let serve: TelaServeProcess;
    try {
      serve = await this.launch({
        executable: request.executable, modelsPath: request.modelsPath,
        device: request.device, startupOptions: request.startupOptions, startTimeoutMs: this.startTimeoutMs,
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
    this.baseSignature = baseSignature(request.executable, request.modelsPath, request.device);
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
      await this.waitForHealth(serve, request.signal);
      if (generation !== this.generation) throw new TelaServeUnavailableError("Tela serve 启动已取消");
      this.state = "ready";
      await this.writeMarker(serve);
    } catch (error) {
      await this.stopInternal();
      throw error;
    }
  }

  private async waitForHealth(serve: TelaServeProcess, signal?: AbortSignal): Promise<void> {
    const deadline = Date.now() + this.startTimeoutMs;
    while (Date.now() < deadline) {
      throwIfAborted(signal);
      try {
        const response = await this.fetchJson(`http://127.0.0.1:${serve.port}/health`, {
          method: "GET", timeoutMs: Math.max(1, Math.min(2000, deadline - Date.now())), signal,
        });
        if (response.status === 200 && response.body.ok === true) return;
      } catch (error) {
        if (signal?.aborted) throw error;
      }
      await delayWithAbort(100, signal);
    }
    throw new TelaServeUnavailableError("Tela serve 启动超时");
  }

  private async renderLocked(request: TelaServeRequest): Promise<void> {
    throwIfAborted(request.signal);
    this.cancelIdle();
    const serve = this.serve;
    if (!serve) throw new TelaServeUnavailableError("Tela serve 未启动");
    if (this.lastSignature !== undefined && this.lastSignature !== request.modelSignature) {
      try { await this.free(serve); }
      catch { await this.stopInternal(); throw new HttpError(502, "Tela serve 释放显存失败", "TELA_SERVE_FREE_FAILED"); }
    }
    try { await request.onSpawn?.({ pid: serve.pid, port: serve.port }); }
    catch (error) { await this.stopInternal(); throw error; }

    this.activeRender += 1;
    this.state = "busy";
    try {
      let response: { status: number; body: Record<string, unknown> };
      try {
        response = await this.fetchJson(`http://127.0.0.1:${serve.port}/render`, {
          method: "POST", body: renderBody(request), timeoutMs: request.timeoutMs, signal: request.signal,
        });
      } catch (error) {
        if (request.signal?.aborted) { await this.stopInternal(); throw cancellationError(); }
        if (error instanceof HttpError && error.code === "TELA_PROCESS_TIMEOUT") {
          this.log("warn", "tela.serve.render_timeout", renderFailureFields(serve, request, error));
          await this.stopInternal();
          throw error;
        }
        this.log("warn", "tela.serve.render_failed", renderFailureFields(serve, request, error));
        await this.stopInternal();
        throw error instanceof HttpError ? error : new HttpError(502, "Tela serve render 失败", "TELA_SERVE_FAILED");
      }
      if (response.status !== 200 || response.body.ok !== true) {
        const error = new HttpError(502, "Tela serve render 失败", "TELA_SERVE_FAILED", { status: response.status, body: response.body });
        this.log("warn", "tela.serve.render_failed", renderFailureFields(serve, request, error));
        throw error;
      }
      this.lastSignature = request.modelSignature;
    } finally {
      this.activeRender -= 1;
      if (this.stopRequested) await this.stopInternal();
      else {
        if (this.serve) this.state = "ready";
        this.scheduleIdle(request.idleFreeSeconds);
      }
    }
  }

  private async free(serve: TelaServeProcess): Promise<void> {
    const response = await this.fetchJson(`http://127.0.0.1:${serve.port}/free`, { method: "POST", timeoutMs: freeTimeoutMs });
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
