import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdir, readdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { test } from "node:test";
import { parseVideoPostprocPlan, VIDEO_POSTPROC_CHECKPOINTS } from "../domain/videoPostprocContracts.js";
import { createRuntimeMediaValue, runtimeMediaItems } from "../runtimeValue.js";
import { harness } from "../testing/testSupport.js";
import { VideoPostprocService, type VideoPostprocServiceOptions } from "./videoPostprocService.js";
import type { VideoProbeResult } from "../execution/videoPostprocProcess.js";
import type { StepExecutionContext } from "../execution/workflowExecutor.js";
import { executeCodeStep, validateCodeStep } from "../execution/codeSandbox.js";

function code(error: unknown) {
  return (error as { code?: string }).code;
}

async function setup(t: Parameters<typeof harness>[0]) {
  const h = await harness(t);
  const root = h.root;
  const project = h.settings.projectDirectory;
  const runRoot = path.join(project, ".zane", "runs", "00000000-0000-4000-8000-000000000001");
  const sourcePath = path.join(runRoot, "inputs", "files", "source.mp4");
  await mkdir(path.dirname(sourcePath), { recursive: true });
  await writeFile(sourcePath, "source-video");
  const files = {
    pythonPath: path.join(root, "python.exe"),
    runnerPath: path.join(root, "runner.py"),
    seedvr2CliPath: path.join(root, "seedvr2", "inference_cli.py"),
    ffprobePath: path.join(root, "ffprobe.exe"),
    rifeRoot: path.join(root, "rife"),
    rifeModelPath: path.join(root, "rife", "flownet.pkl"),
    modelPath: path.join(root, "models"),
  };
  await writeFile(files.pythonPath, "python");
  await writeFile(files.runnerPath, "runner");
  await writeFile(path.join(root, "seedvr2_cli_wrapper.py"), "wrapper");
  await mkdir(path.dirname(files.seedvr2CliPath));
  await writeFile(files.seedvr2CliPath, "cli");
  await writeFile(files.ffprobePath, "ffprobe");
  await mkdir(files.rifeRoot);
  await writeFile(files.rifeModelPath, "rife");
  await mkdir(files.modelPath);
  await writeFile(path.join(files.modelPath, VIDEO_POSTPROC_CHECKPOINTS.dit.name), "dit");
  await writeFile(path.join(files.modelPath, VIDEO_POSTPROC_CHECKPOINTS.vae.name), "vae");
  const checkpoint = (name: string, content: string) => ({ name, bytes: content.length, sha256: createHash("sha256").update(content).digest("hex") });
  const checkpoints = { dit: checkpoint(VIDEO_POSTPROC_CHECKPOINTS.dit.name, "dit"), vae: checkpoint(VIDEO_POSTPROC_CHECKPOINTS.vae.name, "vae") };
  const probe = async (_ffprobe: string, file: string): Promise<VideoProbeResult> => {
    const name = path.basename(file);
    if (name === "input.mp4") return { video: { codecName: "h264", width: 540, height: 960, fps: 24, frameCount: 48, durationSeconds: 2 }, hasAudio: true, audioDurationSeconds: 2 };
    if (name === "interpolated.mp4") return { video: { codecName: "h264", width: 540, height: 960, fps: 30, frameCount: 60, durationSeconds: 2 }, hasAudio: true, audioDurationSeconds: 1.99 };
    if (name === "upscaled.mp4") return { video: { codecName: "h264", width: 1080, height: 1920, fps: 30, frameCount: 60, durationSeconds: 2 }, hasAudio: true, audioDurationSeconds: 1.99 };
    throw new Error("unexpected probe " + name);
  };
  let lastCommandInput: Record<string, unknown> | undefined;
  const command = async (_python: string, _runner: string, input: { workDirectory: string }) => {
    lastCommandInput = input;
    await writeFile(path.join(input.workDirectory, "interpolated.mp4"), "interpolated");
    await writeFile(path.join(input.workDirectory, "upscaled.mp4"), "upscaled");
    return { code: 0, stdout: JSON.stringify({ ok: true, interpolated: "interpolated.mp4", upscaled: "upscaled.mp4" }), stderr: "" };
  };
  const context = {
    runId: "00000000-0000-4000-8000-000000000001",
    artifacts: { directory: runRoot, inputs: "", workflow: "", runtime: "", output: "" },
    step: { id: "postproc", name: "视频后处理", kind: "capability", capabilityId: "core.code", capabilityVersion: "1", capabilityConfig: {}, inputs: [], outputs: [] },
    inputValues: {},
    stepValues: new Map(),
    types: new Map(),
    inputFields: [],
    settings: h.settings,
    signal: new AbortController().signal,
    runInputValues: {},
  } as unknown as StepExecutionContext;
  const source = { id: "source", kind: "video" as const, filename: "source.mp4", locator: { type: "path" as const, value: sourcePath } };
  const plan = parseVideoPostprocPlan({ schemaVersion: 2, operation: "video_postprocess", source: "video", trimStartFrames: 0, targetFps: 30, output: { width: 1080, height: 1920, keepAudio: true } });
  return { h, root, project, runRoot, sourcePath, files, checkpoints, probe, command, context, source, plan, get lastCommandInput() { return lastCommandInput; } };
}

function service(h: Awaited<ReturnType<typeof setup>>, options: VideoPostprocServiceOptions = {}) {
  return new VideoPostprocService(h.h.store, h.command, h.probe, { ...options, checkpoints: h.checkpoints });
}

function enable(service: VideoPostprocService, h: Awaited<ReturnType<typeof setup>>) {
  return service.update({
    revision: 0,
    enabled: true,
    pythonPath: h.files.pythonPath,
    runnerPath: h.files.runnerPath,
    seedvr2CliPath: h.files.seedvr2CliPath,
    modelPath: h.files.modelPath,
    rifeRoot: h.files.rifeRoot,
    rifeModelPath: h.files.rifeModelPath,
    ffprobePath: h.files.ffprobePath,
    seedvr2BatchSize: 1,
    timeoutSeconds: 120,
  });
}

test("video postprocess settings use revision protection and verify SeedVR2 checkpoints", async (t) => {
  const h = await setup(t);
  const subject = service(h);
  assert.equal(subject.read().revision, 0);
  const saved = enable(subject, h);
  assert.equal(saved.revision, 1);
  assert.equal(saved.configured, true);
  assert.throws(() => enable(subject, h), (error) => code(error) === "RESOURCE_REVISION_CONFLICT");
  const readiness = await subject.check();
  assert.equal(readiness.ready, true, JSON.stringify(readiness));
  assert.equal(readiness.checks.find((item) => item.code === "VIDEO_POSTPROC_MODEL_OK")?.status, "pass");
  const vae = path.join(h.files.modelPath, h.checkpoints.vae.name);
  await writeFile(vae, "shorter length");
  await assert.rejects(subject.execute(h.context, h.plan, h.source), { code: "VIDEO_POSTPROC_MODEL_SIZE_INVALID" });
  await writeFile(vae, "bad");
  await assert.rejects(subject.execute(h.context, h.plan, h.source), { code: "VIDEO_POSTPROC_MODEL_HASH_INVALID" });
});

test("legacy RelayVSR v1 plans stay blocked and never start the SeedVR2 runner", async (t) => {
  const h = await setup(t);
  const subject = service(h);
  enable(subject, h);
  const legacy = parseVideoPostprocPlan({ schemaVersion: 1, operation: "video_postprocess", source: "video", targetFps: 30 });
  await assert.rejects(subject.execute(h.context, legacy, h.source), (error) => code(error) === "VIDEO_POSTPROC_VALIDATION_BLOCKED");
  assert.equal(h.lastCommandInput, undefined);
});

test("video postprocess creates two archived video outputs through the fake runner", async (t) => {
  const h = await setup(t);
  const subject = service(h);
  enable(subject, h);
  const result = await subject.execute(h.context, h.plan, h.source);
  const interpolated = runtimeMediaItems(result.interpolated, "video");
  const upscaled = runtimeMediaItems(result.upscaled, "video");
  assert.equal(interpolated.length, 1);
  assert.equal(upscaled.length, 1);
  assert.match(interpolated[0]!.filename ?? "", /^video-postproc-postproc-[a-f0-9]{24}-interpolated\.mp4$/);
  assert.match(upscaled[0]!.filename ?? "", /^video-postproc-postproc-[a-f0-9]{24}-upscaled\.mp4$/);
  const files = await readdir(path.join(h.runRoot, "outputs", "media"));
  assert.deepEqual(files.sort(), [interpolated[0]!.filename, upscaled[0]!.filename].sort());
  assert.deepEqual(await readdir(path.join(h.runRoot, "video-postproc")), []);
  assert.equal(h.lastCommandInput?.schemaVersion, 2);
  assert.equal(h.lastCommandInput?.seedvr2CliPath, h.files.seedvr2CliPath);
  assert.equal(h.lastCommandInput?.seedvr2BatchSize, 1);
});

test("video postprocess defaults a 756x1344 source to 1080p instead of 2x", async (t) => {
  const h = await setup(t);
  const hdProbe: typeof h.probe = async (_ffprobe, file) => {
    const name = path.basename(file);
    if (name === "input.mp4") return { video: { codecName: "h264", width: 756, height: 1344, fps: 24, frameCount: 48, durationSeconds: 2 }, hasAudio: true, audioDurationSeconds: 2 };
    if (name === "interpolated.mp4") return { video: { codecName: "h264", width: 756, height: 1344, fps: 30, frameCount: 60, durationSeconds: 2 }, hasAudio: true, audioDurationSeconds: 1.99 };
    if (name === "upscaled.mp4") return { video: { codecName: "h264", width: 1080, height: 1920, fps: 30, frameCount: 60, durationSeconds: 2 }, hasAudio: true, audioDurationSeconds: 1.99 };
    throw new Error("unexpected probe " + name);
  };
  const subject = new VideoPostprocService(h.h.store, h.command, hdProbe, { checkpoints: h.checkpoints });
  enable(subject, h);
  const plan = parseVideoPostprocPlan({ schemaVersion: 2, operation: "video_postprocess", source: "video", trimStartFrames: 0, targetFps: 30 });
  await subject.execute(h.context, plan, h.source);
  assert.deepEqual(h.lastCommandInput?.output, { width: 1080, height: 1920, keepAudio: true });
});

test("video postprocess accepts an explicit 1080p target that keeps the source aspect ratio", async (t) => {
  const h = await setup(t);
  const hdProbe: typeof h.probe = async (_ffprobe, file) => {
    const name = path.basename(file);
    if (name === "input.mp4") return { video: { codecName: "h264", width: 756, height: 1344, fps: 24, frameCount: 48, durationSeconds: 2 }, hasAudio: true, audioDurationSeconds: 2 };
    if (name === "interpolated.mp4") return { video: { codecName: "h264", width: 756, height: 1344, fps: 30, frameCount: 60, durationSeconds: 2 }, hasAudio: true, audioDurationSeconds: 1.99 };
    if (name === "upscaled.mp4") return { video: { codecName: "h264", width: 1080, height: 1920, fps: 30, frameCount: 60, durationSeconds: 2 }, hasAudio: true, audioDurationSeconds: 1.99 };
    throw new Error("unexpected probe " + name);
  };
  const subject = new VideoPostprocService(h.h.store, h.command, hdProbe, { checkpoints: h.checkpoints });
  enable(subject, h);
  const plan = parseVideoPostprocPlan({
    schemaVersion: 2,
    operation: "video_postprocess",
    source: "video",
    trimStartFrames: 0,
    targetFps: 30,
    output: { width: 1080, height: 1920, keepAudio: true },
  });
  await subject.execute(h.context, plan, h.source);
  assert.deepEqual(h.lastCommandInput?.output, { width: 1080, height: 1920, keepAudio: true });
});

test("video postprocess rejects probe-invalid output and leaves no media", async (t) => {
  const h = await setup(t);
  const subject = service(h);
  enable(subject, h);
  const badProbe: typeof h.probe = async (_ffprobe, file) => {
    if (path.basename(file) === "upscaled.mp4") return { video: { codecName: "h264", width: 1079, height: 1920, fps: 30, frameCount: 60, durationSeconds: 2 }, hasAudio: true };
    return h.probe(_ffprobe, file);
  };
  const subjectWithBadProbe = new VideoPostprocService(h.h.store, h.command, badProbe, { checkpoints: h.checkpoints });
  await assert.rejects(subjectWithBadProbe.execute(h.context, h.plan, h.source), (error) => code(error) === "VIDEO_POSTPROC_OUTPUT_INVALID");
  const files = await readdir(path.join(h.runRoot, "outputs", "media")).catch(() => []);
  assert.deepEqual(files, []);
});

test("video postprocess rejects a truncated output frame count", async (t) => {
  const h = await setup(t);
  const subject = service(h);
  enable(subject, h);
  const truncatedProbe: typeof h.probe = async (_ffprobe, file) => {
    if (path.basename(file) === "upscaled.mp4") return { video: { codecName: "h264", width: 1080, height: 1920, fps: 30, frameCount: 58, durationSeconds: 1.9333 }, hasAudio: true };
    return h.probe(_ffprobe, file);
  };
  const subjectWithBadProbe = new VideoPostprocService(h.h.store, h.command, truncatedProbe, { checkpoints: h.checkpoints });
  await assert.rejects(subjectWithBadProbe.execute(h.context, h.plan, h.source), (error) => code(error) === "VIDEO_POSTPROC_OUTPUT_INVALID");
  assert.deepEqual(await readdir(path.join(h.runRoot, "outputs", "media")).catch(() => []), []);
});

test("video postprocess rejects a truncated output audio track", async (t) => {
  const h = await setup(t);
  const subject = service(h);
  enable(subject, h);
  const truncatedAudioProbe: typeof h.probe = async (_ffprobe, file) => {
    if (path.basename(file) === "upscaled.mp4") return { video: { codecName: "h264", width: 1080, height: 1920, fps: 30, frameCount: 60, durationSeconds: 2 }, hasAudio: true, audioDurationSeconds: 0.2 };
    return h.probe(_ffprobe, file);
  };
  const subjectWithBadProbe = new VideoPostprocService(h.h.store, h.command, truncatedAudioProbe, { checkpoints: h.checkpoints });
  await assert.rejects(subjectWithBadProbe.execute(h.context, h.plan, h.source), (error) => code(error) === "VIDEO_POSTPROC_OUTPUT_INVALID");
  assert.deepEqual(await readdir(path.join(h.runRoot, "outputs", "media")).catch(() => []), []);
});

test("video postprocess accepts only current or authorized run archives", async (t) => {
  const h = await setup(t);
  const subject = service(h);
  enable(subject, h);
  const { runId } = h.context;
  for (const value of [
    `/api/v1/runs/${runId}/media/%ZZ.mp4`,
    `/api/v1/runs/${runId}/media/..%2F..%2Finputs%2Ffiles%2Fsource.mp4`,
    `/api/v1/runs/${runId}/media/source.mp4/preview`,
    "/api/v1/runs/00000000-0000-4000-8000-000000000002/media/source.mp4",
    "https://example.test/source.mp4",
  ]) {
    await assert.rejects(subject.execute(h.context, h.plan, { ...h.source, locator: { type: "url", value } }), { code: "VIDEO_POSTPROC_INPUT_INVALID" });
  }
  assert.deepEqual(await readdir(path.join(h.runRoot, "video-postproc")), []);
});

test("core.code submits a plan and only the host fills the video outputs", async (t) => {
  const h = await setup(t);
  const subject = service(h);
  enable(subject, h);
  const context: StepExecutionContext = {
    ...h.context,
    inputValues: { source: createRuntimeMediaValue("video", [h.source]) },
    step: {
      ...h.context.step,
      inputs: [{ key: "video", sourceRef: "input.source", referenceType: "video_list" }],
      outputs: [{ key: "plan", type: "json" }, { key: "interpolated", type: "video_list" }, { key: "upscaled", type: "video_list" }],
      capabilityConfig: {
        code: 'if (Object.keys(inputs.video[0]).join() !== "filename" || typeof process !== "undefined") throw Error("unexpected sandbox access"); return {plan:' + JSON.stringify(h.plan) + '};',
        videoPostprocess: { type: "video_postprocess", version: 2 },
      },
    },
  };
  assert.throws(() => validateCodeStep({ ...context.step, inputs: [] }), { code: "INVALID_CODE_CONFIG" });
  assert.throws(() => validateCodeStep({ ...context.step, outputs: context.step.outputs!.slice(0, 2) }), { code: "INVALID_CODE_CONFIG" });
  let calls = 0;
  const execute: VideoPostprocService["execute"] = (...args) => { calls++; return subject.execute(...args); };
  for (const returned of [{ plan: h.plan, upscaled: [] }, { plan: { ...h.plan, modelPath: h.files.modelPath } }]) {
    const step = { ...context.step, capabilityConfig: { ...context.step.capabilityConfig, code: "return " + JSON.stringify(returned) } };
    await assert.rejects(executeCodeStep({ ...context, step }, execute), { code: "INVALID_CODE_OUTPUT" });
  }
  await assert.rejects(executeCodeStep({ ...context, inputValues: { source: [] } }, execute), { code: "INVALID_CODE_INPUT" });
  const mismatched = {
    ...context,
    step: { ...context.step, capabilityConfig: { ...context.step.capabilityConfig, videoPostprocess: { type: "video_postprocess", version: 1 } } },
  };
  await assert.rejects(executeCodeStep(mismatched, execute), { code: "INVALID_CODE_OUTPUT" });
  assert.equal(calls, 0);
  const result = await executeCodeStep(context, execute);
  assert.deepEqual(result.plan, h.plan);
  assert.equal(runtimeMediaItems(result.interpolated, "video").length, 1);
  assert.equal(runtimeMediaItems(result.upscaled, "video").length, 1);
  assert.equal(calls, 1);
});
