import { spawn } from "node:child_process";
import { HttpError } from "../errors.js";
import { cancellationError, throwIfAborted } from "./cancellation.js";

export interface QwenTtsRunnerInput {
  text: string; mode: string; model: string; modelPath: string; device: string; outputPath: string;
  language?: string; voice?: string; instruct?: string; referenceAudioPath?: string; referenceText?: string;
  seed?: number; topK?: number; topP?: number; temperature?: number; repetitionPenalty?: number; maxNewTokens?: number;
}
export interface QwenTtsCommandOptions { signal?: AbortSignal; timeoutMs: number }
export type QwenTtsCommand = (pythonPath: string, runnerPath: string, input: QwenTtsRunnerInput, options: QwenTtsCommandOptions) => Promise<{ code: number | null; stdout: string; stderr: string }>;

export const runQwenTtsCommand: QwenTtsCommand = async (pythonPath, runnerPath, input, options) => {
  throwIfAborted(options.signal);
  const envKeys = new Set(["PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "USERPROFILE", "HOME", "LANG", "LC_ALL", "CUDA_VISIBLE_DEVICES"]);
  // The runner exchanges JSON with Chinese text over stdio. Without an explicit
  // UTF-8 setting, Windows Python decodes stdin with the ANSI code page and the
  // leaked non-UTF-8 bytes surface later as `TextEncodeInput must be Union[...]`.
  // These are forced rather than merely allowlisted so a parent shell that has
  // PYTHONIOENCODING set to a legacy code page cannot reintroduce the bug.
  // Case variants are dropped first so the child never receives both `key` and
  // `KEY` on Windows, where duplicate spellings are ambiguous.
  const forcedEnv = { PYTHONUTF8: "1", PYTHONIOENCODING: "utf-8" };
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => envKeys.has(key.toUpperCase()) && !(key.toUpperCase() in forcedEnv)));
  Object.assign(env, forcedEnv);
  const child = spawn(pythonPath, [runnerPath], { cwd: process.cwd(), windowsHide: true, shell: false, env, stdio: ["pipe", "pipe", "pipe"] });
  let stdout = Buffer.alloc(0);
  let stderr = Buffer.alloc(0);
  let failure: Error | undefined;
  let forced: NodeJS.Timeout | undefined;
  const stop = (error: Error) => {
    failure ??= error;
    child.kill("SIGTERM");
    forced ??= setTimeout(() => child.kill("SIGKILL"), 2000);
  };
  const fail = (error: Error) => { failure ??= error; };
  child.stdout.on("data", (chunk: Buffer) => { stdout = Buffer.concat([stdout, chunk]).subarray(-256_000); });
  child.stderr.on("data", (chunk: Buffer) => { stderr = Buffer.concat([stderr, chunk]).subarray(-8192); });
  // A runner that exits before draining stdin (wrong interpreter, missing
  // dependency, immediate crash) emits EPIPE/EOF on the stdin stream. Without
  // this listener that becomes an uncaught exception and takes down the whole
  // workbench process, including unrelated in-flight runs.
  child.stdin.on("error", () => fail(new HttpError(503, "Qwen3-TTS runner 未能接收输入（进程可能已退出）", "QWEN_TTS_PROCESS_FAILED")));
  child.once("error", () => fail(new HttpError(503, "无法启动 Qwen3-TTS runner", "QWEN_TTS_PROCESS_FAILED")));
  // Attach the exit watcher before writing so a runner that dies immediately
  // cannot emit `close` before anyone is listening.
  const exited = new Promise<number | null>(resolve => {
    child.once("close", resolve);
    child.once("exit", exitCode => { if (failure) resolve(exitCode); });
  });
  const abort = () => stop(cancellationError());
  const timer = setTimeout(() => stop(new HttpError(504, "Qwen3-TTS runner 执行超时", "QWEN_TTS_PROCESS_TIMEOUT")), options.timeoutMs);
  options.signal?.addEventListener("abort", abort, { once: true });
  if (options.signal?.aborted) abort();
  try {
    try {
      if (!child.stdin.destroyed) child.stdin.write(JSON.stringify(input), () => {});
      if (!child.stdin.destroyed) child.stdin.end();
    } catch {
      // A destroyed stream throws synchronously instead of emitting `error`;
      // normalise it to the same failure the async EPIPE path produces.
      fail(new HttpError(503, "Qwen3-TTS runner 未能接收输入（进程可能已退出）", "QWEN_TTS_PROCESS_FAILED"));
    }
    const code = await exited;
    if (failure) throw failure;
    return { code, stdout: stdout.toString("utf8"), stderr: stderr.toString("utf8") };
  } finally {
    clearTimeout(timer);
    if (forced) clearTimeout(forced);
    options.signal?.removeEventListener("abort", abort);
  }
};
