import { spawn } from "node:child_process";
import { HttpError } from "../errors.js";
import { cancellationError, throwIfAborted } from "./cancellation.js";
import { appendTail, runPythonJsonProcess } from "./pythonJsonProcess.js";

export interface VideoPostprocRunnerInput {
  schemaVersion: 2;
  inputPath: string;
  workDirectory: string;
  seedvr2CliPath: string;
  modelPath: string;
  rifeRoot: string;
  rifeModelPath: string;
  ffprobePath: string;
  seedvr2BatchSize: number;
  trimStartFrames: number;
  targetFps: number;
  output: { width: number; height: number; keepAudio: boolean };
}
export interface VideoPostprocCommandOptions {
  signal?: AbortSignal;
  timeoutMs: number;
}
export interface VideoPostprocCommandResult {
  code: number | null;
  stdout: string;
  stderr: string;
}
export type VideoPostprocCommand = (
  pythonPath: string,
  runnerPath: string,
  input: VideoPostprocRunnerInput,
  options: VideoPostprocCommandOptions,
) => Promise<VideoPostprocCommandResult>;

export interface VideoProbeStream {
  codecName: string;
  width: number;
  height: number;
  fps: number;
  frameCount: number;
  durationSeconds: number;
}
export interface VideoProbeResult {
  video: VideoProbeStream;
  hasAudio: boolean;
  audioDurationSeconds?: number;
}
export type VideoProbe = (ffprobePath: string, filePath: string, options?: { signal?: AbortSignal }) => Promise<VideoProbeResult>;

const MAX_STDERR_BYTES = 16 * 1024;
const MAX_PROBE_STDOUT_BYTES = 1024 * 1024;

function killProcessTree(child: ReturnType<typeof spawn>): Promise<void> {
  if (!child.pid) return Promise.resolve();
  if (process.platform !== "win32") {
    try { process.kill(-child.pid, "SIGKILL"); } catch { child.kill("SIGKILL"); }
    return Promise.resolve();
  }
  if (child.exitCode !== null || child.signalCode !== null) return Promise.resolve();
  return new Promise((resolve) => {
    const killer = spawn("taskkill.exe", ["/PID", String(child.pid), "/T", "/F"], { windowsHide: true, shell: false, stdio: "ignore" });
    killer.once("error", () => { child.kill(); resolve(); });
    killer.once("close", (code) => { if (code !== 0) child.kill(); resolve(); });
  });
}

export const runVideoPostprocCommand: VideoPostprocCommand = (python, runner, input, options) =>
  runPythonJsonProcess(python, runner, input, options, {
    label: "视频后处理 runner", code: "VIDEO_POSTPROC", launchError: "无法启动视频后处理 runner",
    cwd: () => input.workDirectory, extraEnv: ["CUDA_PATH", "CUDA_HOME", "NVIDIA_VISIBLE_DEVICES", "LD_LIBRARY_PATH"],
    stdoutBytes: 256 * 1024, stderrBytes: MAX_STDERR_BYTES, stopTree: killProcessTree,
    onOverflow: () => new HttpError(502, "视频后处理 runner 回执过大", "VIDEO_POSTPROC_OUTPUT_INVALID"),
  });

function runProbe(ffprobePath: string, filePath: string, signal?: AbortSignal) {
  return new Promise<string>((resolve, reject) => {
    throwIfAborted(signal);
    const child = spawn(ffprobePath, [
      "-v", "error",
      "-protocol_whitelist", "file",
      "-format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpegts,mpeg,flv",
      "-show_entries", "stream=index,codec_type,codec_name,width,height,avg_frame_rate,nb_frames,duration",
      "-of", "json",
      filePath,
    ], { windowsHide: true, shell: false, stdio: ["ignore", "pipe", "pipe"] });
    let stdout = Buffer.alloc(0);
    let stderr = Buffer.alloc(0);
    const abort = () => {
      child.kill("SIGTERM");
      reject(cancellationError());
    };
    signal?.addEventListener("abort", abort, { once: true });
    child.stdout.on("data", (chunk: Buffer) => { stdout = appendTail(stdout, chunk, MAX_PROBE_STDOUT_BYTES); });
    child.stderr.on("data", (chunk: Buffer) => { stderr = appendTail(stderr, chunk, MAX_STDERR_BYTES); });
    child.once("error", () => reject(new HttpError(503, "无法启动 ffprobe", "VIDEO_POSTPROC_PROBE_FAILED")));
    child.once("close", (code) => {
      signal?.removeEventListener("abort", abort);
      if (signal?.aborted) return reject(cancellationError());
      if (code !== 0) return reject(new HttpError(502, "ffprobe 无法读取视频：" + stderr.toString("utf8").slice(-500), "VIDEO_POSTPROC_PROBE_FAILED"));
      resolve(stdout.toString("utf8"));
    });
  });
}

function parseRate(value: unknown) {
  if (typeof value !== "string") return 0;
  const [numerator, denominator] = value.split("/").map(Number);
  if (Number.isFinite(numerator) && Number.isFinite(denominator) && denominator !== 0) return numerator / denominator;
  const direct = Number(value);
  return Number.isFinite(direct) ? direct : 0;
}

export function parseVideoProbeJson(value: unknown): VideoProbeResult {
  const payload = value as { streams?: Array<Record<string, unknown>> } | null;
  const streams = Array.isArray(payload?.streams) ? payload.streams.filter(stream => stream && typeof stream === "object") : [];
  const video = streams.find((stream) => stream.codec_type === "video");
  if (!video) throw new HttpError(422, "视频没有视频流", "VIDEO_POSTPROC_PROBE_FAILED");
  const fps = parseRate(video.avg_frame_rate);
  const durationSeconds = Number(video.duration);
  const rawFrames = Number(video.nb_frames);
  const frameCount = Number.isSafeInteger(rawFrames) && rawFrames > 0
    ? rawFrames
    : Number.isFinite(durationSeconds) && fps > 0 ? Math.round(durationSeconds * fps) : 0;
  const width = Number(video.width);
  const height = Number(video.height);
  if (![width, height, fps, frameCount].every((value) => Number.isFinite(value) && value > 0)) {
    throw new HttpError(422, "视频流缺少宽高、帧率或帧数", "VIDEO_POSTPROC_PROBE_FAILED");
  }
  return {
    video: { codecName: String(video.codec_name ?? ""), width, height, fps, frameCount, durationSeconds: Number.isFinite(durationSeconds) ? durationSeconds : frameCount / fps },
    hasAudio: streams.some((stream) => stream.codec_type === "audio"),
    audioDurationSeconds: (() => {
      const audio = streams.find((stream) => stream.codec_type === "audio");
      const value = Number(audio?.duration);
      return Number.isFinite(value) && value > 0 ? value : undefined;
    })(),
  };
}

export const probeVideoFile: VideoProbe = async (ffprobePath, filePath, options) => {
  let payload: unknown;
  try {
    payload = JSON.parse(await runProbe(ffprobePath, filePath, options?.signal));
  } catch (error) {
    if (error instanceof HttpError) throw error;
    throw new HttpError(502, "ffprobe 返回了无法解析的 JSON", "VIDEO_POSTPROC_PROBE_FAILED");
  }
  return parseVideoProbeJson(payload);
};
