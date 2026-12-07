import { spawn } from "node:child_process";
import path from "node:path";
import { HttpError } from "../errors.js";
import { cancellationError, throwIfAborted } from "./cancellation.js";

export type TelaCommand = (file: string, args: string[], options: {
  modelsPath: string; timeoutMs: number; signal?: AbortSignal; onSpawn?: (pid: number) => Promise<void>;
}) => Promise<{ code: number | null; stdout: string; stderr: string }>;

export const runTelaCommand: TelaCommand = async (file, args, options) => {
  throwIfAborted(options.signal);
  const allowed = new Set(["PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "USERPROFILE", "HOME", "LANG", "LC_ALL"]);
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => allowed.has(key.toUpperCase())));
  const child = spawn(file, args, { cwd: path.dirname(file), windowsHide: true, shell: false, env: { ...env, TELA_MODELS: options.modelsPath }, stdio: ["ignore", "pipe", "pipe"] });
  let stdout = Buffer.alloc(0);
  let stderr = Buffer.alloc(0);
  child.stdout.on("data", (chunk: Buffer) => { stdout = Buffer.concat([stdout, chunk.subarray(0, Math.max(0, 256_000 - stdout.length))]); });
  child.stderr.on("data", (chunk: Buffer) => { stderr = Buffer.concat([stderr, chunk]).subarray(-8192); });
  let failure: Error | undefined;
  let forced: NodeJS.Timeout | undefined;
  let receipt: Promise<void> | undefined;
  const stop = (error: Error) => {
    failure ??= error;
    child.kill("SIGTERM");
    forced ??= setTimeout(() => child.kill("SIGKILL"), 2000);
  };
  child.once("spawn", () => {
    if (options.onSpawn && child.pid) receipt = options.onSpawn(child.pid).catch(error => stop(error));
  });
  child.on("error", () => { failure ??= new HttpError(503, "无法启动或控制 Tela CLI", "TELA_PROCESS_FAILED"); });
  const abort = () => stop(cancellationError());
  const timer = setTimeout(() => stop(new HttpError(504, "Tela CLI 执行超时", "TELA_PROCESS_TIMEOUT")), options.timeoutMs);
  options.signal?.addEventListener("abort", abort, { once: true });
  if (options.signal?.aborted) abort();
  try {
    const code = await new Promise<number | null>(resolve => child.once("close", resolve));
    await receipt;
    if (failure) throw failure;
    return { code, stdout: stdout.toString("utf8"), stderr: stderr.toString("utf8") };
  } finally {
    clearTimeout(timer);
    if (forced) clearTimeout(forced);
    options.signal?.removeEventListener("abort", abort);
  }
};
