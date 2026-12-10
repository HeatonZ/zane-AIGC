import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import type { Writable } from "node:stream";
import { HttpError } from "../errors.js";
import { cancellationError, throwIfAborted } from "./cancellation.js";

interface PythonRunnerPolicy {
  label: string; code: "QWEN_TTS" | "VIDEO_POSTPROC"; launchError: string;
  stdoutBytes: number; stderrBytes: number;
  cwd?: () => string; extraEnv?: readonly string[];
  onOverflow?: () => Error;
  stopTree?: (child: ChildProcessWithoutNullStreams) => Promise<void>;
  send?: (stdin: Writable, json: string) => void;
}

export function appendTail(current: Buffer, chunk: Buffer, limit: number) {
  return Buffer.concat([current, chunk]).subarray(-limit);
}

export async function runPythonJsonProcess(
  pythonPath: string, runnerPath: string, input: unknown,
  { signal, timeoutMs }: { signal?: AbortSignal; timeoutMs: number }, policy: PythonRunnerPolicy,
) {
  throwIfAborted(signal);
  const allowed = new Set([
    "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "USERPROFILE", "HOME",
    "LANG", "LC_ALL", "CUDA_VISIBLE_DEVICES", ...(policy.extraEnv ?? []),
  ]);
  // Force one UTF-8 spelling; inherited legacy encodings break Chinese JSON on Windows.
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => allowed.has(key.toUpperCase())));
  const child = spawn(pythonPath, [runnerPath], {
    cwd: policy.cwd ? policy.cwd() : process.cwd(), detached: !!policy.stopTree && process.platform !== "win32",
    windowsHide: true, shell: false, stdio: "pipe", env: { ...env, PYTHONUTF8: "1", PYTHONIOENCODING: "utf-8" },
  });
  let stdout = Buffer.alloc(0), stderr = Buffer.alloc(0);
  let failure: Error | undefined, stopping: Promise<void> | undefined, forced: NodeJS.Timeout | undefined;
  const fail = (error: Error) => { failure ??= error; };
  const failInput = () => fail(new HttpError(503, `${policy.label} 未能接收输入（进程可能已退出）`, `${policy.code}_PROCESS_FAILED`));
  const stop = (error: Error) => {
    fail(error);
    if (policy.stopTree) stopping ??= policy.stopTree(child);
    else {
      child.kill("SIGTERM");
      forced ??= setTimeout(() => child.kill("SIGKILL"), 2000);
    }
  };
  child.stdout.on("data", (chunk: Buffer) => {
    if (policy.onOverflow && stdout.length + chunk.length > policy.stdoutBytes) stop(policy.onOverflow());
    else stdout = appendTail(stdout, chunk, policy.stdoutBytes);
  });
  child.stderr.on("data", (chunk: Buffer) => { stderr = appendTail(stderr, chunk, policy.stderrBytes); });
  // Subscribe before sending: an immediate exit can cause both EPIPE and close.
  child.stdin.on("error", failInput);
  child.once("error", () => fail(new HttpError(503, policy.launchError, `${policy.code}_PROCESS_FAILED`)));
  const exited = new Promise<number | null>(resolve => {
    child.once("close", resolve);
    // A failed single child may exit while descendants still hold stdio; video must drain the tree.
    if (!policy.stopTree) child.once("exit", code => { if (failure) resolve(code); });
  });
  const abort = () => stop(cancellationError());
  const timer = setTimeout(() => stop(new HttpError(504, `${policy.label} 执行超时`, `${policy.code}_PROCESS_TIMEOUT`)), timeoutMs);
  signal?.addEventListener("abort", abort, { once: true });
  if (signal?.aborted) abort();
  try {
    try {
      if (!child.stdin.destroyed) {
        const json = JSON.stringify(input);
        if (policy.send) policy.send(child.stdin, json); else child.stdin.end(json);
      }
    } catch { failInput(); }
    const code = await exited;
    if (policy.stopTree) await stopping;
    if (failure) throw failure;
    return { code, stdout: stdout.toString("utf8"), stderr: stderr.toString("utf8") };
  } finally {
    clearTimeout(timer);
    if (forced) clearTimeout(forced);
    signal?.removeEventListener("abort", abort);
  }
}
