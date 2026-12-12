import assert from "node:assert/strict";
import childProcess from "node:child_process";
import { mkdir, readdir, readFile, rename, writeFile } from "node:fs/promises";
import { syncBuiltinESMExports } from "node:module";
import path from "node:path";
import { test } from "node:test";
import { parseVideoPostprocPlan } from "../domain/videoPostprocContracts.js";
import type { TelaSettings } from "../domain/telaContracts.js";
import type { TelaCommand } from "../execution/telaProcess.js";
import { VideoPostprocService, type RelayVsrUpscaleInput, type VideoPostprocServiceOptions } from "./videoPostprocService.js";
import { createRuntimeMediaValue, runtimeMediaItems } from "../runtimeValue.js";
import { harness } from "../testing/testSupport.js";
import type { VideoProbeResult } from "../execution/videoPostprocProcess.js";
import type { StepExecutionContext } from "../execution/workflowExecutor.js";
import { executeCodeStep, validateCodeStep } from "../execution/codeSandbox.js";
import { createVideoPostprocService } from "../workbenchServer.js";
import { TelaService } from "./telaService.js";

function code(error: unknown) {
  return (error as { code?: string }).code;
}

const RELAY_DIT = "relayvsr_x2_lightx2v_int8_convrot.safetensors";
const RELAY_DIT_BF16 = "relayvsr_x2_lightx2v_bf16.safetensors";
const RELAY_DIT_FP16 = "relayvsr_x2_lightx2v_fp16.safetensors";
const RELAY_VAE = "relayvsr_flash_vae_x2_fp32.safetensors";
const RELAY_VAE_BF16 = "relayvsr_flash_vae_x2_bf16.safetensors";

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
    ffprobePath: path.join(root, "ffprobe.exe"),
    rifeRoot: path.join(root, "rife"),
    rifeModelPath: path.join(root, "rife", "flownet.pkl"),
    telaExecutablePath: path.join(root, "tela.exe"),
    telaModelsPath: path.join(root, "models"),
    ditPath: path.join(root, "models", "diffusion_models", RELAY_DIT),
    vaePath: path.join(root, "models", "vae", RELAY_VAE),
  };
  await writeFile(files.pythonPath, "python");
  await writeFile(files.runnerPath, "runner");
  await writeFile(files.ffprobePath, "ffprobe");
  await mkdir(files.rifeRoot);
  await writeFile(files.rifeModelPath, "rife");
  const workDirectories: string[] = [];
  await writeFile(files.telaExecutablePath, "tela");
  await mkdir(path.dirname(files.ditPath), { recursive: true });
  await mkdir(path.dirname(files.vaePath), { recursive: true });
  await writeFile(files.ditPath, "dit");
  await writeFile(files.vaePath, "vae");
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
    return { code: 0, stdout: JSON.stringify({ ok: true, interpolated: "interpolated.mp4" }), stderr: "" };
  };
  const telaSettings: TelaSettings = {
    id: "tela",
    format: "zane-studio.tela/v1",
    revision: 0,
    configured: true,
    enabled: false,
    executablePath: files.telaExecutablePath,
    modelsPath: files.telaModelsPath,
    checkpoints: {},
    textEncoder: "text.safetensors",
    videoVae: "video-vae.safetensors",
    audioVae: "audio-vae.safetensors",
    device: 0,
    vramBudget: "auto",
    timeoutMinutes: 120,
    serveEnabled: false,
    serveIdleFreeSeconds: 180,
    nextAction: "check_tela",
  };
  const telaCalls: Array<{ file: string; args: string[]; options: Record<string, unknown> }> = [];
  let version = "sfumato tela 0.5.19 (abi v5)";
  const read = () => telaSettings;
  const telaCommand: TelaCommand = async (file, args, options) => {
    telaCalls.push({ file, args, options });
    return { code: 0, stdout: version, stderr: "" };
  };
  const telaService = { read, command: telaCommand };
  const upscaleCalls: RelayVsrUpscaleInput[] = [];
  const upscaler = {
    async upscale(input: RelayVsrUpscaleInput) {
      upscaleCalls.push(input);
      workDirectories.push(input.workDirectory);
      await writeFile(input.outputPath, "upscaled");
    },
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
  return {
    h, root, project, runRoot, sourcePath, files, probe, command, context, source, plan,
    telaService, telaCalls, upscaler, upscaleCalls, workDirectories,
    setVersion(value: string) { version = value; },
    get lastCommandInput() { return lastCommandInput; },
  };
}

type Fixture = Awaited<ReturnType<typeof setup>>;

function service(h: Fixture, options: VideoPostprocServiceOptions = {}) {
  return new VideoPostprocService(h.h.store, h.command, h.probe, {
    tela: h.telaService,
    upscaler: h.upscaler,
    ...options,
  });
}

function enable(service: VideoPostprocService, h: Fixture) {
  return service.update({
    revision: 0,
    enabled: true,
    pythonPath: h.files.pythonPath,
    runnerPath: h.files.runnerPath,
    rifeRoot: h.files.rifeRoot,
    rifeModelPath: h.files.rifeModelPath,
    ffprobePath: h.files.ffprobePath,
    timeoutSeconds: 120,
  });
}

test("video postprocess settings use revision protection and check RelayVSR readiness", async (t) => {
  const h = await setup(t);
  const subject = service(h);
  assert.equal(subject.read().revision, 0);
  const saved = enable(subject, h);
  assert.equal(saved.revision, 1);
  assert.equal(saved.configured, true);
  assert.throws(() => enable(subject, h), (error) => code(error) === "RESOURCE_REVISION_CONFLICT");
  const readiness = await subject.check();
  assert.equal(readiness.ready, true, JSON.stringify(readiness));
  assert.deepEqual(readiness.relayVsr, { ditFound: true, vaeFound: true, executableExists: true, versionSupported: true }, JSON.stringify(readiness.checks));
});

test("workbench postprocess checks saved Tela settings and archives the RelayVSR serve output", async (t) => {
  const h = await setup(t);
  const telaService = new TelaService(h.h.store, async (file, args) => {
    assert.equal(file, h.files.telaExecutablePath);
    assert.deepEqual(args, ["--version"], "serve enabled must not start the CLI renderer");
    return { code: 0, stdout: "sfumato tela 0.5.19 (abi v5)", stderr: "" };
  });
  telaService.update({
    revision: 0, enabled: false, checkpoints: {}, executablePath: h.files.telaExecutablePath,
    modelsPath: h.files.telaModelsPath, serveEnabled: true,
    textEncoder: "text.safetensors", videoVae: "video-vae.safetensors", audioVae: "audio-vae.safetensors",
  });
  const servedOutput = JSON.stringify({ streams: [
    { codec_type: "video", codec_name: "h264", width: 1080, height: 1920, avg_frame_rate: "30/1", nb_frames: "60", duration: "2" },
    { codec_type: "audio", codec_name: "aac", duration: "1.99" },
  ] });
  const spawn = childProcess.spawn;
  const patched = t.mock.method(childProcess, "spawn", (file: string, args: string[], options: childProcess.SpawnOptions) => {
    assert.equal(file, h.files.ffprobePath, "stage 2 must use the configured postproc ffprobe");
    return spawn(process.execPath, ["-e", "process.stdout.write(require('node:fs').readFileSync(process.argv[1]));", "--", args.at(-1)!], options);
  });
  syncBuiltinESMExports();
  t.after(() => { patched.mock.restore(); syncBuiltinESMExports(); });

  const subject = createVideoPostprocService(h.h.store, {
    telaService,
    telaServe: { async upscale(request) {
      assert.deepEqual(request.options, ["upscaler=relayvsr:x2"]);
      assert.equal(await readFile(request.refs[0]!, "utf8"), "interpolated");
      await writeFile(request.out, servedOutput);
    } },
  }, h.command, h.probe);
  enable(subject, h);
  const readiness = await subject.check();
  assert.equal(readiness.ready, true, JSON.stringify(readiness.checks));
  const result = await subject.execute(h.context, h.plan, h.source);
  const [output] = runtimeMediaItems(result.upscaled, "video");
  assert.ok(output?.filename);
  assert.equal(await readFile(path.join(h.runRoot, "outputs", "media", output.filename), "utf8"), servedOutput);
});

test("relayVSR readiness reports each missing weight, executable or unsupported version", async (t) => {
  const h = await setup(t);
  const subject = service(h);
  enable(subject, h);
  for (const file of [h.files.ditPath, h.files.vaePath, h.files.telaExecutablePath]) {
    const backup = file + ".bak";
    await rename(file, backup);
    const readiness = await subject.check();
    assert.equal(readiness.ready, false, file);
    if (file === h.files.ditPath) assert.equal(readiness.relayVsr.ditFound, false, JSON.stringify(readiness.checks));
    if (file === h.files.vaePath) assert.equal(readiness.relayVsr.vaeFound, false, JSON.stringify(readiness.checks));
    if (file === h.files.telaExecutablePath) assert.equal(readiness.relayVsr.executableExists, false, JSON.stringify(readiness.checks));
    await rename(backup, file);
  }
  h.setVersion("sfumato tela 0.5.18 (abi v5)");
  const old = await subject.check();
  assert.equal(old.relayVsr.versionSupported, false, JSON.stringify(old.checks));
  assert.equal(old.ready, false);
  h.setVersion("sfumato tela 0.5.19 (abi v5)");
  assert.equal((await subject.check()).ready, true);
  assert.equal(h.telaCalls.at(-1)?.file, h.files.telaExecutablePath);
  assert.deepEqual(h.telaCalls.at(-1)?.args, ["--version"]);
  assert.equal(h.telaCalls.at(-1)?.options.modelsPath, h.files.telaModelsPath);
});

test("relayVSR readiness accepts supported Tela model layouts and bf16/fp16 variants", async (t) => {
  const h = await setup(t);
  const subject = service(h);
  enable(subject, h);
  const upscaleDir = path.join(h.files.telaModelsPath, "upscale_models");
  await mkdir(upscaleDir, { recursive: true });
  await rename(h.files.ditPath, path.join(path.dirname(h.files.ditPath), RELAY_DIT_BF16));
  let readiness = await subject.check();
  assert.equal(readiness.relayVsr.ditFound, true, JSON.stringify(readiness.checks));
  await rename(path.join(path.dirname(h.files.ditPath), RELAY_DIT_BF16), path.join(upscaleDir, RELAY_DIT_FP16));
  readiness = await subject.check();
  assert.equal(readiness.relayVsr.ditFound, true, JSON.stringify(readiness.checks));
  await rename(h.files.vaePath, path.join(h.files.telaModelsPath, RELAY_VAE_BF16));
  readiness = await subject.check();
  assert.equal(readiness.relayVsr.vaeFound, true, JSON.stringify(readiness.checks));
});

test("version parser rejects prerelease and accepts newer Tela releases", async (t) => {
  const h = await setup(t);
  const subject = service(h);
  enable(subject, h);
  h.setVersion("sfumato tela 0.5.19-rc.1 (abi v5)");
  const prerelease = await subject.check();
  assert.equal(prerelease.relayVsr.versionSupported, false, JSON.stringify(prerelease.checks));
  h.setVersion("sfumato tela0.5.20 (abi v5)");
  assert.equal((await subject.check()).relayVsr.versionSupported, false);
  h.setVersion("sfumato tela 0.5.19+build.1 (abi v5)");
  assert.equal((await subject.check()).relayVsr.versionSupported, true);
  h.setVersion("sfumato tela 0.5.20 (abi v5)");
  assert.equal((await subject.check()).relayVsr.versionSupported, true);
});

test("commandOptions bridge preserves both workflow and bridge cancellation signals", async (t) => {
  const h = await setup(t);
  const calls: Array<{ timeoutMs: number; signal?: AbortSignal }> = [];
  const subject = service(h, {
    tela: {
      read: () => h.telaService.read(),
      command: h.telaService.command,
      commandOptions(input, timeoutMs) {
        calls.push({ timeoutMs, signal: input.signal });
        return { modelsPath: h.files.telaModelsPath, timeoutMs: timeoutMs + 1, signal: bridgeController.signal };
      },
    },
  });
  enable(subject, h);
  const bridgeController = new AbortController();
  const workflowController = new AbortController();
  const context = { ...h.context, signal: workflowController.signal } as StepExecutionContext;
  await subject.execute(context, h.plan, h.source);
  assert.equal(calls.length, 1);
  assert.equal(calls[0]?.timeoutMs, 60_000);
  assert.equal(calls[0]?.signal, workflowController.signal);
  assert.equal(h.upscaleCalls[0]?.timeoutMs, 60_000);
  assert.equal(h.upscaleCalls[0]?.modelsPath, h.files.telaModelsPath);
  assert.notEqual(h.upscaleCalls[0]?.signal, workflowController.signal);
  assert.notEqual(h.upscaleCalls[0]?.signal, bridgeController.signal);
  assert.equal(h.upscaleCalls[0]?.signal?.aborted, false);

  const workflowOnly = await setup(t);
  const workflowSubject = service(workflowOnly, {
    tela: {
      read: () => workflowOnly.telaService.read(),
      command: workflowOnly.telaService.command,
    },
  });
  enable(workflowSubject, workflowOnly);
  const cancelled = new AbortController();
  cancelled.abort();
  await assert.rejects(
    workflowSubject.execute({ ...workflowOnly.context, signal: cancelled.signal } as StepExecutionContext, workflowOnly.plan, workflowOnly.source),
    (error) => (error as Error).name === "AbortError",
  );
  bridgeController.abort();
  assert.equal(h.upscaleCalls[0]?.signal?.aborted, true);
});

test("legacy saved postproc settings are read with removed SeedVR2 fields omitted", async (t) => {
  const h = await setup(t);
  h.h.store.putDocument("@zane-system", "settings", {
    id: "video-postproc",
    revision: 3,
    enabled: true,
    pythonPath: h.files.pythonPath,
    runnerPath: h.files.runnerPath,
    seedvr2CliPath: "C:/legacy/inference_cli.py",
    modelPath: "C:/legacy/models",
    rifeRoot: h.files.rifeRoot,
    rifeModelPath: h.files.rifeModelPath,
    ffprobePath: h.files.ffprobePath,
    seedvr2BatchSize: 4,
    timeoutSeconds: 120,
  }, 0);
  const current = service(h).read();
  assert.equal(current.revision, 1);
  assert.equal(current.enabled, true);
  assert.equal(current.timeoutSeconds, 120);
  assert.deepEqual(Object.keys(current).sort(), [
    "configured", "enabled", "ffprobePath", "format", "id", "nextAction", "pythonPath",
    "revision", "rifeModelPath", "rifeRoot", "runnerPath", "timeoutSeconds",
  ]);
});

test("legacy RelayVSR v1 plans stay blocked and never start either stage", async (t) => {
  const h = await setup(t);
  const subject = service(h);
  enable(subject, h);
  const legacy = parseVideoPostprocPlan({ schemaVersion: 1, operation: "video_postprocess", source: "video", targetFps: 30 });
  await assert.rejects(subject.execute(h.context, legacy, h.source), (error) => code(error) === "VIDEO_POSTPROC_VALIDATION_BLOCKED");
  assert.equal(h.lastCommandInput, undefined);
  assert.equal(h.upscaleCalls.length, 0);
});

test("video postprocess runs RIFE then RelayVSR and creates two archived video outputs", async (t) => {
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
  const media = await readdir(path.join(h.runRoot, "outputs", "media"));
  assert.deepEqual(media.sort(), [interpolated[0]!.filename, upscaled[0]!.filename].sort());
  assert.deepEqual(await readdir(path.join(h.runRoot, "video-postproc")), []);
  assert.equal(h.lastCommandInput?.schemaVersion, 2);
  for (const field of ["seedvr2CliPath", "modelPath", "seedvr2BatchSize"]) {
    assert.equal(Object.hasOwn(h.lastCommandInput ?? {}, field), false, field);
  }
  assert.equal(h.upscaleCalls.length, 1);
  const input = h.upscaleCalls[0]!;
  assert.equal(input.selector, "relayvsr:x2");
  assert.equal(path.basename(input.outputPath), "upscaled.mp4");
  assert.equal(typeof input.workDirectory, "string");
  assert.equal(input.workDirectory, h.workDirectories[0]);
  assert.match(h.workDirectories[0] ?? "", /[\\/]\.zane[\\/]runs[\\/][a-f0-9-]+[\\/]video-postproc[\\/]/);
  assert.equal(path.dirname(input.inputPath), input.workDirectory);
  assert.equal(path.dirname(input.outputPath), input.workDirectory);
  assert.equal(input.targetWidth, 1080);
  assert.equal(input.targetHeight, 1920);
  assert.equal(input.timeoutMs, 60_000);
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
  const subject = new VideoPostprocService(h.h.store, h.command, hdProbe, { tela: h.telaService, upscaler: h.upscaler });
  enable(subject, h);
  const plan = parseVideoPostprocPlan({ schemaVersion: 2, operation: "video_postprocess", source: "video", trimStartFrames: 0, targetFps: 30 });
  await subject.execute(h.context, plan, h.source);
  assert.deepEqual(h.lastCommandInput?.output, { width: 1080, height: 1920, keepAudio: true });
  assert.equal(h.upscaleCalls[0]?.targetWidth, 1080);
  assert.equal(h.upscaleCalls[0]?.targetHeight, 1920);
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
  const subject = new VideoPostprocService(h.h.store, h.command, hdProbe, { tela: h.telaService, upscaler: h.upscaler });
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
  assert.deepEqual(h.upscaleCalls.map(({ targetWidth, targetHeight }) => ({ targetWidth, targetHeight })), [{ targetWidth: 1080, targetHeight: 1920 }]);
});

test("video postprocess rejects probe-invalid output and leaves no media", async (t) => {
  const h = await setup(t);
  const subject = service(h);
  enable(subject, h);
  const badProbe: typeof h.probe = async (_ffprobe, file) => {
    if (path.basename(file) === "upscaled.mp4") return { video: { codecName: "h264", width: 1079, height: 1920, fps: 30, frameCount: 60, durationSeconds: 2 }, hasAudio: true };
    return h.probe(_ffprobe, file);
  };
  const subjectWithBadProbe = new VideoPostprocService(h.h.store, h.command, badProbe, { tela: h.telaService, upscaler: h.upscaler });
  await assert.rejects(subjectWithBadProbe.execute(h.context, h.plan, h.source), (error) => code(error) === "VIDEO_POSTPROC_OUTPUT_INVALID");
  assert.deepEqual(await readdir(path.join(h.runRoot, "outputs", "media")).catch(() => []), []);
});

test("video postprocess rejects a truncated output frame count", async (t) => {
  const h = await setup(t);
  const subject = service(h);
  enable(subject, h);
  const truncatedProbe: typeof h.probe = async (_ffprobe, file) => {
    if (path.basename(file) === "upscaled.mp4") return { video: { codecName: "h264", width: 1080, height: 1920, fps: 30, frameCount: 58, durationSeconds: 1.9333 }, hasAudio: true };
    return h.probe(_ffprobe, file);
  };
  const subjectWithBadProbe = new VideoPostprocService(h.h.store, h.command, truncatedProbe, { tela: h.telaService, upscaler: h.upscaler });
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
  const subjectWithBadProbe = new VideoPostprocService(h.h.store, h.command, truncatedAudioProbe, { tela: h.telaService, upscaler: h.upscaler });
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
  for (const returned of [{ plan: h.plan, upscaled: [] }, { plan: { ...h.plan, modelPath: h.files.telaModelsPath } }]) {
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
