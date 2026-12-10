import assert from "node:assert/strict";
import { getEventListeners, once } from "node:events";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer, type AddressInfo, type Socket } from "node:net";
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

test("video accepts exactly 256 KiB, rejects the next byte, and keeps a 16 KiB stderr tail", async t => {
  const root = await mkdtemp(path.join(os.tmpdir(), "zane-video-bounds-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const runner = path.join(root, "runner.cjs");
  await writeFile(runner, "let data = ''; process.stdin.on('data', c => data += c); process.stdin.on('end', () => { process.stdout.write('x'.repeat(JSON.parse(data).trimStartFrames)); process.stderr.write('y'.repeat(20000) + 'ERR'); process.exitCode = 7; });");
  const input = { ...runnerInput(root), trimStartFrames: 256 * 1024 };
  const controller = new AbortController();
  const result = await runVideoPostprocCommand(process.execPath, runner, input, { signal: controller.signal, timeoutMs: 5000 });
  assert.deepEqual(result, { code: 7, stdout: "x".repeat(256 * 1024), stderr: "y".repeat(16 * 1024 - 3) + "ERR" });
  assert.equal(getEventListeners(controller.signal, "abort").length, 0);
  await assert.rejects(runVideoPostprocCommand(process.execPath, runner, { ...input, trimStartFrames: input.trimStartFrames + 1 }, { timeoutMs: 5000 }), { status: 502, code: "VIDEO_POSTPROC_OUTPUT_INVALID" });
  controller.abort();
  await assert.rejects(runVideoPostprocCommand("invalid\0exe", runner, input, { signal: controller.signal, timeoutMs: 1000 }), { name: "AbortError" });
});

test("video reports its public deadline and stdin failure codes without replaying the runner", async t => {
  const root = await mkdtemp(path.join(os.tmpdir(), "zane-video-fail-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const runner = path.join(root, "runner.cjs");
  await writeFile(runner, "require('node:fs').appendFileSync('starts', '1'); process.exit(0);");
  await assert.rejects(runVideoPostprocCommand(process.execPath, runner, { ...runnerInput(root), inputPath: "x".repeat(2_000_000) }, { timeoutMs: 5000 }), { status: 503, code: "VIDEO_POSTPROC_PROCESS_FAILED" });
  assert.equal(await readFile(path.join(root, "starts"), "utf8"), "1");
  await writeFile(runner, "process.stdin.resume(); setInterval(() => {}, 1000);");
  const controller = new AbortController();
  await assert.rejects(runVideoPostprocCommand(process.execPath, runner, runnerInput(root), { signal: controller.signal, timeoutMs: 100 }), { status: 504, code: "VIDEO_POSTPROC_PROCESS_TIMEOUT" });
  assert.equal(getEventListeners(controller.signal, "abort").length, 0);
  controller.abort();
});

test("video cancellation tears down a live grandchild, not just its parent", { timeout: 10_000 }, async t => {
  const root = await mkdtemp(path.join(os.tmpdir(), "zane-video-tree-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const server = createServer().listen(0, "127.0.0.1");
  await once(server, "listening");
  const { port } = server.address() as AddressInfo;
  const connection = once(server, "connection");
  // Only the descendant holds this connection. It also exits if a failed test closes its peer.
  const grandchild = `const s = require('node:net').connect(${port}, '127.0.0.1'); s.on('error', () => process.exit(1)); s.on('close', () => process.exit()); setTimeout(() => process.exit(2), 6000).unref();`;
  const runner = path.join(root, "runner.cjs");
  await writeFile(runner, `require('node:child_process').spawn(process.execPath, ['-e', ${JSON.stringify(grandchild)}], { stdio: 'ignore' }); setTimeout(() => {}, 6000);`);
  const controller = new AbortController();
  const cancelled = assert.rejects(runVideoPostprocCommand(process.execPath, runner, runnerInput(root), { signal: controller.signal, timeoutMs: 5000 }), { name: "AbortError" });
  t.after(() => { controller.abort(); server.close(); });
  const [socket] = await connection as [Socket];
  t.after(() => socket.destroy());
  const closed = new Promise<void>((resolve, reject) => {
    socket.once("error", error => { if ((error as NodeJS.ErrnoException).code !== "ECONNRESET") reject(error); });
    socket.setTimeout(3500, () => reject(new Error("descendant still owns the socket")));
    socket.once("close", () => resolve());
  });
  controller.abort();
  await Promise.all([cancelled, closed]);
  assert.equal(getEventListeners(controller.signal, "abort").length, 0);
});
