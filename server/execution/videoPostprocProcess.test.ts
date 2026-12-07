import assert from "node:assert/strict";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";
import { parseVideoProbeJson, runVideoPostprocCommand, type VideoPostprocRunnerInput } from "./videoPostprocProcess.js";

function runnerInput(root: string): VideoPostprocRunnerInput {
  return {
    schemaVersion: 2,
    inputPath: path.join(root, "input.mp4"),
    workDirectory: root,
    seedvr2CliPath: path.join(root, "seedvr2", "inference_cli.py"),
    modelPath: path.join(root, "models"),
    rifeRoot: path.join(root, "rife"),
    rifeModelPath: path.join(root, "flownet.pkl"),
    ffprobePath: path.join(root, "ffprobe.exe"),
    seedvr2BatchSize: 1,
    trimStartFrames: 2,
    targetFps: 30,
    output: { width: 1080, height: 1920, keepAudio: true },
  };
}

function code(error: unknown) {
  return (error as { code?: string }).code;
}

test("video postprocess runner receives one JSON request and returns bounded stdout", async (t) => {
  const root = await mkdtemp(path.join(os.tmpdir(), "zane-video-runner-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const runner = path.join(root, "runner.js");
  await writeFile(runner, [
    "let data = '';",
    "process.stdin.setEncoding('utf8');",
    "process.stdin.on('data', chunk => { data += chunk; });",
    "process.stdin.on('end', () => {",
    "  const input = JSON.parse(data);",
    "  process.stdout.write(JSON.stringify({ trimStartFrames: input.trimStartFrames, targetFps: input.targetFps }));",
    "});",
  ].join("\n"));
  const result = await runVideoPostprocCommand(process.execPath, runner, runnerInput(root), { timeoutMs: 5000 });
  assert.equal(result.code, 0);
  assert.deepEqual(JSON.parse(result.stdout), { trimStartFrames: 2, targetFps: 30 });
});

test("video postprocess runner rejects a missing executable with a stable code", async (t) => {
  const root = await mkdtemp(path.join(os.tmpdir(), "zane-video-runner-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  await assert.rejects(
    runVideoPostprocCommand(path.join(root, "missing-python.exe"), path.join(root, "runner.js"), runnerInput(root), { timeoutMs: 5000 }),
    (error) => code(error) === "VIDEO_POSTPROC_PROCESS_FAILED",
  );
});

test("video postprocess runner aborts and terminates a long-running process", async (t) => {
  const root = await mkdtemp(path.join(os.tmpdir(), "zane-video-runner-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const runner = path.join(root, "runner.js");
  await writeFile(runner, "setInterval(() => {}, 1000);");
  const controller = new AbortController();
  setTimeout(() => controller.abort(new Error("cancelled")), 100);
  const started = Date.now();
  await assert.rejects(
    runVideoPostprocCommand(process.execPath, runner, runnerInput(root), { timeoutMs: 10_000, signal: controller.signal }),
    (error) => (error as Error).name === "AbortError",
  );
  assert.ok(Date.now() - started < 5000);
});

test("video postprocess probe derives a frame count and detects audio", () => {
  const result = parseVideoProbeJson({ streams: [
    { codec_type: "video", codec_name: "h264", width: 1080, height: 1920, avg_frame_rate: "30/1", duration: "2.000000" },
    { codec_type: "audio", codec_name: "aac", duration: "1.990000" },
  ] });
  assert.deepEqual(result.video, { codecName: "h264", width: 1080, height: 1920, fps: 30, frameCount: 60, durationSeconds: 2 });
  assert.equal(result.hasAudio, true);
  assert.equal(result.audioDurationSeconds, 1.99);
});

test("video postprocess probe rejects a file without a video stream", () => {
  assert.throws(() => parseVideoProbeJson({ streams: [{ codec_type: "audio", codec_name: "aac" }] }), (error) => code(error) === "VIDEO_POSTPROC_PROBE_FAILED");
});
