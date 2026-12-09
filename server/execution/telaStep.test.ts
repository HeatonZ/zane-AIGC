import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdir, readFile, readdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { test } from "node:test";
import { runArtifactPaths } from "../artifacts/runArtifacts.js";
import { TelaService } from "../services/telaService.js";
import { harness, id } from "../testing/testSupport.js";
import { createRuntimeMediaValue, runtimeMediaItems } from "../runtimeValue.js";
import type { JsonValue, RunStep } from "../domain/types.js";
import { executeTelaStep, validateTelaStep } from "./telaStep.js";
import { TelaServeUnavailableError, type TelaServeRequest } from "./telaServe.js";
import type { StepExecutionContext } from "./workflowExecutor.js";

test("Tela renders storyboard shots via CLI and never reuses changed shots", async t => {
  const h = await harness(t);
  const modelsPath = path.join(h.root, "models");
  const executablePath = path.join(h.root, "tela.exe");
  await writeFile(executablePath, "fixture");
  for (const directory of ["diffusion_models", "text_encoders", "vae", "loras/h3"]) {
    await mkdir(path.join(modelsPath, directory), { recursive: true });
    await writeFile(path.join(modelsPath, directory, "test.safetensors"), "fixture");
  }
  const calls: string[][] = [];
  let storyboardContent: unknown;
  const service = new TelaService(h.store, async (_file, args, options) => {
    calls.push(args);
    await options.onSpawn?.(1234);
    const storyboardArg = args[args.indexOf("--shots") + 1];
    if (storyboardArg) storyboardContent ??= JSON.parse(await readFile(storyboardArg.replace(/^@/, ""), "utf8"));
    await writeFile(args[args.indexOf("-o") + 1]!, Buffer.from("000000186674797069736f6d", "hex"));
    return { code: 0, stdout: "", stderr: "" };
  });
  service.update({ revision: 0, enabled: true, executablePath, modelsPath, checkpoints: { fl2va: "test.safetensors" }, textEncoder: "test.safetensors", videoVae: "test.safetensors", audioVae: "test.safetensors", serveEnabled: true });
  const runId = id("tela-storyboard-fixture");
  const artifacts = runArtifactPaths(h.settings.projectDirectory, runId);
  await mkdir(artifacts.directory, { recursive: true });
  const shots = [{ prompt: "镜头一", seconds: 15 }, { prompt: "镜头二", seconds: 18 }];
  const context: StepExecutionContext = {
    runId, artifacts, settings: h.settings, inputFields: [], inputValues: { shots }, runInputValues: {}, stepValues: new Map(), types: new Map(), signal: new AbortController().signal,
    step: { id: "storyboard", name: "Tela", kind: "capability", capabilityId: "core.tela", capabilityConfig: { role: "fl2va", attnQuant: "fp4" }, inputs: [
      { key: "shots", sourceRef: "input.shots" },
    ], outputs: [{ key: "result", type: "video_list" }] },
  };
  const mustUseCli = { render: async () => { assert.fail("storyboards must bypass the warm renderer"); } };
  await executeTelaStep(context, service, mustUseCli);
  const args = calls[0]!;
  assert.equal(args.includes("--prompt"), false);
  assert.ok(args.includes("--shots"));
  const storyboardArg = args[args.indexOf("--shots") + 1];
  assert.ok(storyboardArg?.startsWith("@"));
  assert.deepEqual(storyboardContent, { shots });
  await assert.rejects(executeTelaStep({ ...context, inputValues: { shots: [{ prompt: "changed", seconds: 15 }] } }, service), { code: "TELA_OUTCOME_UNKNOWN" });
  const sizedShots = [{ prompt: "尺寸受控的镜头", seconds: 5 }];
  const sizedRunId = id("tela-storyboard-size");
  const sizedArtifacts = runArtifactPaths(h.settings.projectDirectory, sizedRunId);
  await mkdir(sizedArtifacts.directory, { recursive: true });
  const sizedContext = { ...context, runId: sizedRunId, artifacts: sizedArtifacts, inputValues: { shots: sizedShots, size: "864x480" }, step: { ...context.step, inputs: [
    { key: "shots", sourceRef: "input.shots" }, { key: "size", sourceRef: "input.size" },
  ] } };
  await executeTelaStep(sizedContext, service, mustUseCli);
  assert.ok(calls[1]?.includes("--size"));
  assert.equal(calls[1]?.[calls[1]?.indexOf("--size") + 1], "864x480");
  for (const unsupported of [{ prompt_neg: "负面" }, { seed: 7 }, { frames: 30 }, { audio: "none" as const }]) {
    const [key, value] = Object.entries(unsupported)[0]!;
    const unsupportedContext = { ...context, inputValues: { shots, [key]: value }, step: { ...context.step, inputs: [
      { key: "shots", sourceRef: "input.shots" }, { key, sourceRef: `input.${key}` },
    ] } };
    await assert.rejects(executeTelaStep(unsupportedContext, service), { code: "TELA_INVALID_INPUT" });
  }
  assert.equal(calls.length, 2);
});

test("Tela validates role and output before execution; recovery reuses the recorded output", async t => {
  const h = await harness(t);
  const modelsPath = path.join(h.root, "models");
  const executablePath = path.join(h.root, "tela.exe");
  await writeFile(executablePath, "fixture");
  for (const directory of ["diffusion_models", "text_encoders", "vae", "loras/h3"]) {
    await mkdir(path.join(modelsPath, directory), { recursive: true });
    await writeFile(path.join(modelsPath, directory, "test.safetensors"), "fixture");
  }
  const calls: string[][] = [];
  const service = new TelaService(h.store, async (_file, args, options) => {
    calls.push(args);
    await options.onSpawn?.(1234);
    await writeFile(args[args.indexOf("-o") + 1], Buffer.from("000000186674797069736f6d", "hex"));
    return { code: 0, stdout: "", stderr: "" };
  });
  const settings = { revision: 0, enabled: true, executablePath, modelsPath, checkpoints: { fl2va: "test.safetensors" }, textEncoder: "test.safetensors", videoVae: "test.safetensors", audioVae: "test.safetensors" };
  assert.throws(() => service.update({ ...settings, loras: { fl2va: { file: "../test.safetensors" } } }), { code: "TELA_INVALID_SETTINGS" });
  service.update({ ...settings, loras: { fl2va: { file: "h3/test.safetensors" } } });
  const runId = id("tela-cli-fixture");
  const artifacts = runArtifactPaths(h.settings.projectDirectory, runId);
  await mkdir(artifacts.directory, { recursive: true });
  const context: StepExecutionContext = {
    runId, artifacts, settings: h.settings, inputFields: [], inputValues: { narration: "@prompt text", frameCount: 9 }, runInputValues: {}, stepValues: new Map(), types: new Map(), signal: new AbortController().signal,
    step: { id: "generate", name: "Tela", kind: "capability", capabilityId: "core.tela", capabilityConfig: { role: "fl2va", spark: false, knots: [1, 0.972973, 0.923077, 0.8, 0.571429, 0.333333, 0], steps: 6 }, inputs: [{ key: "prompt", sourceRef: "input.narration" }, { key: "frames", sourceRef: "input.frameCount" }, { key: "first_frame", sourceRef: "input.still", referenceType: "image_list" }], outputs: [{ key: "result", type: "video_list" }] },
  };
  assert.throws(() => validateTelaStep({ ...context.step, capabilityConfig: { role: "image" } }), { code: "TELA_INVALID_OUTPUT" });
  assert.throws(() => validateTelaStep({ ...context.step, capabilityConfig: { role: "fl2va", knots: [1, 0.5, 0.6, 0] } }), { code: "TELA_INVALID_CONFIG" });
  await assert.rejects(executeTelaStep({ ...context, inputValues: { ...context.inputValues, still: [executablePath] } }, service), { code: "TELA_INVALID_INPUT" });
  const result = await executeTelaStep(context, service);
  assert.match(runtimeMediaItems(result.result, "video")[0]!.previewUrl!, /\/media\/tela-.*\.mp4$/);
  assert.equal(calls[0]?.[0], "render");
  assert.equal(calls[0]?.[calls[0]?.indexOf("--spark") + 1], "off");
  assert.deepEqual(calls[0]?.flatMap((value, index, args) => value === "--lora" ? [args[index + 1]] : []), ["none", `${path.join(modelsPath, "loras", "h3", "test.safetensors")}:1`]);
  assert.equal(calls[0]?.[calls[0]?.indexOf("--knots") + 1], "1,0.972973,0.923077,0.8,0.571429,0.333333,0");
  assert.ok(calls[0]!.indexOf("--knots") > calls[0]!.indexOf("--steps"));
  assert.match(calls[0]?.[calls[0]?.indexOf("--prompt") + 1] ?? "", /^@.*prompt\.txt$/);
  const digest = (fields: unknown[]) => createHash("sha256").update(JSON.stringify(fields)).digest("hex");
  const args = [service.read().revision, validateTelaStep(context.step), { prompt: "@prompt text", frames: 9 }];
  const media = Array.from({ length: 6 }, () => []);
  const [slot] = await readdir(path.join(artifacts.directory, "tela"));
  const receiptPath = path.join(artifacts.directory, "tela", slot!, "receipt.json");
  const receipt = JSON.parse(await readFile(receiptPath, "utf8"));
  assert.equal(receipt.request, digest([...args, media]));
  assert.deepEqual(await executeTelaStep(context, service), result);
  await writeFile(receiptPath, JSON.stringify({ ...receipt, request: digest([...args, null, media]) }));
  const nextId = id("tela-resume-compat"), next = runArtifactPaths(h.settings.projectDirectory, nextId);
  await mkdir(next.directory, { recursive: true });
  const recovered = await executeTelaStep({ ...context, runId: nextId, artifacts: next, resumeSourceDirectory: artifacts.directory }, service);
  assert.ok(runtimeMediaItems(recovered.result, "video")[0]?.previewUrl?.includes(nextId));
  await assert.rejects(executeTelaStep({ ...context, inputValues: { ...context.inputValues, narration: "different" } }, service), { code: "TELA_OUTCOME_UNKNOWN" });
  const output = path.join(artifacts.directory, "outputs", "media", `tela-${slot}.mp4`);
  await writeFile(output, Buffer.from("000000186674797069736f32", "hex"));
  await assert.rejects(executeTelaStep(context, service), { code: "TELA_OUTCOME_UNKNOWN" });
  for (const marker of [{ version: 1, state: "submitting", request: receipt.request }, { version: 1, state: "running", request: receipt.request, pid: 1234 }]) {
    await writeFile(receiptPath, JSON.stringify(marker));
    await assert.rejects(executeTelaStep(context, service), { code: "TELA_OUTCOME_UNKNOWN" });
  }
  assert.equal(calls.length, 1);
});

test("Tela defaults reference images to one megapixel and allows overriding it without resizing the guide video", async t => {
  const h = await harness(t);
  const modelsPath = path.join(h.root, "models");
  const executablePath = path.join(h.root, "tela.exe");
  await writeFile(executablePath, "fixture");
  for (const directory of ["diffusion_models", "text_encoders", "vae"]) {
    await mkdir(path.join(modelsPath, directory), { recursive: true });
    await writeFile(path.join(modelsPath, directory, "test.safetensors"), "fixture");
  }
  const calls: string[][] = [];
  const service = new TelaService(h.store, async (_file, args, options) => {
    calls.push(args);
    await options.onSpawn?.(1234);
    await writeFile(args[args.indexOf("-o") + 1], Buffer.from("000000186674797069736f6d", "hex"));
    return { code: 0, stdout: "", stderr: "" };
  });
  const settings = { revision: 0, enabled: true, executablePath, modelsPath, checkpoints: { ref2va: "test.safetensors" }, textEncoder: "test.safetensors", videoVae: "test.safetensors", audioVae: "test.safetensors" };
  service.update(settings);
  const runId = id("tela-reference-mp-fixture");
  const artifacts = runArtifactPaths(h.settings.projectDirectory, runId);
  const files = path.join(artifacts.directory, "inputs", "files");
  await mkdir(files, { recursive: true });
  const first = path.join(files, "first.png");
  const second = path.join(files, "second.jpg");
  const guide = path.join(files, "guide.mp4");
  await Promise.all([writeFile(first, "fixture"), writeFile(second, "fixture"), writeFile(guide, "fixture")]);
  const image = (value: string | string[]) => createRuntimeMediaValue("image", value);
  const video = (value: string) => createRuntimeMediaValue("video", value);
  const context: StepExecutionContext = {
    runId, artifacts, settings: h.settings, inputFields: [], inputValues: { references: [first, second], guide }, runInputValues: {}, stepValues: new Map(), types: new Map(), signal: new AbortController().signal,
    step: { id: "generate", name: "Tela", kind: "capability", capabilityId: "core.tela", capabilityConfig: { role: "ref2va", referenceMegapixels: 0.5 }, inputs: [{ key: "prompt", sourceRef: "input.prompt" }, { key: "references", sourceRef: "input.references", referenceType: "image_list" }, { key: "guide", sourceRef: "input.guide", referenceType: "video_list" }], outputs: [{ key: "result", type: "video_list" }] },
  };
  assert.throws(() => validateTelaStep({ ...context.step, capabilityConfig: { role: "ref2va", referenceMegapixels: 0.04 } }), { code: "TELA_INVALID_CONFIG" });
  assert.equal(validateTelaStep({ ...context.step, capabilityConfig: { role: "ref2va", referenceMegapixels: 4 } }).referenceMegapixels, 4);
  assert.throws(() => validateTelaStep({ ...context.step, capabilityConfig: { role: "ref2va", referenceMegapixels: 4.01 } }), { code: "TELA_INVALID_CONFIG" });
  await executeTelaStep({ ...context, inputValues: { ...context.inputValues, prompt: "reference prompt", references: image([first, second]), guide: video(guide) } }, service);
  assert.deepEqual(calls[0]?.flatMap((value, index, args) => value === "--ref" ? [args[index + 1]] : []), [`${first}:0.5mp`, `${second}:0.5mp`, guide]);

  calls.length = 0;
  const defaultRunId = id("tela-reference-mp-default");
  const defaultArtifacts = runArtifactPaths(h.settings.projectDirectory, defaultRunId);
  const defaultFiles = path.join(defaultArtifacts.directory, "inputs", "files");
  await mkdir(defaultFiles, { recursive: true });
  const defaultReference = path.join(defaultFiles, "first.png");
  await writeFile(defaultReference, "fixture");
  await executeTelaStep({
    ...context, runId: defaultRunId, artifacts: defaultArtifacts,
    step: { ...context.step, id: "defaulted", capabilityConfig: { role: "ref2va" } },
    inputValues: { ...context.inputValues, prompt: "reference prompt", references: image(defaultReference), guide: [] },
  }, service);
  assert.deepEqual(calls[0]?.flatMap((value, index, args) => value === "--ref" ? [args[index + 1]] : []), [`${defaultReference}:1mp`]);
});

test("Tela passes audio references as --ref and keeps forced audio on --audio", async t => {
  const h = await harness(t);
  const modelsPath = path.join(h.root, "models");
  const executablePath = path.join(h.root, "tela.exe");
  await writeFile(executablePath, "fixture");
  for (const directory of ["diffusion_models", "text_encoders", "vae"]) {
    await mkdir(path.join(modelsPath, directory), { recursive: true });
    await writeFile(path.join(modelsPath, directory, "test.safetensors"), "fixture");
  }
  const calls: string[][] = [];
  const service = new TelaService(h.store, async (_file, args, options) => {
    calls.push(args);
    await options.onSpawn?.(1234);
    await writeFile(args[args.indexOf("-o") + 1], Buffer.from("000000186674797069736f6d", "hex"));
    return { code: 0, stdout: "", stderr: "" };
  });
  const settings = { revision: 0, enabled: true, executablePath, modelsPath, checkpoints: { ref2va: "test.safetensors" }, textEncoder: "test.safetensors", videoVae: "test.safetensors", audioVae: "test.safetensors" };
  service.update(settings);
  const runId = id("tela-reference-audio-fixture");
  const artifacts = runArtifactPaths(h.settings.projectDirectory, runId);
  const files = path.join(artifacts.directory, "inputs", "files");
  await mkdir(files, { recursive: true });
  const image = path.join(files, "first.png");
  const guide = path.join(files, "guide.mp4");
  const voice = path.join(files, "voice.wav");
  const secondVoice = path.join(files, "voice-2.wav");
  await Promise.all([image, guide, voice, secondVoice].map(file => writeFile(file, "fixture")));
  const context: StepExecutionContext = {
    runId, artifacts, settings: h.settings, inputFields: [], inputValues: { references: [image], guide, audio_reference: voice }, runInputValues: {}, stepValues: new Map(), types: new Map(), signal: new AbortController().signal,
    step: { id: "generate", name: "Tela", kind: "capability", capabilityId: "core.tela", capabilityConfig: { role: "ref2va", referenceMegapixels: 0.5 }, inputs: [
      { key: "prompt", sourceRef: "input.prompt" },
      { key: "references", sourceRef: "input.references", referenceType: "image_list" },
      { key: "guide", sourceRef: "input.guide", referenceType: "video_list" },
      { key: "audio_reference", sourceRef: "input.audio_reference", referenceType: "audio_list" },
      { key: "audio", valueSource: "literal", literalValue: "generate", literalType: "text" },
    ], outputs: [{ key: "result", type: "video_list" }] },
  };
  await executeTelaStep({ ...context, inputValues: { ...context.inputValues, prompt: "reference prompt" } }, service);
  assert.deepEqual(calls[0]?.flatMap((value, index, args) => value === "--ref" ? [args[index + 1]] : []), [`${image}:0.5mp`, guide, voice]);
  assert.equal(calls[0]?.[calls[0]?.indexOf("--audio") + 1], "generate");
  assert.equal(calls[0]?.filter(value => value === "--audio").length, 1);

  const imageStep = { ...context.step, capabilityConfig: { role: "image" }, outputs: [{ key: "result", type: "image_list" }] };
  await assert.rejects(executeTelaStep({ ...context, step: imageStep, inputValues: { ...context.inputValues, prompt: "reference prompt" } }, service), { code: "TELA_INVALID_INPUT" });

  await assert.rejects(executeTelaStep({ ...context, inputValues: { ...context.inputValues, prompt: "reference prompt", audio_reference: [voice, secondVoice] } }, service), { code: "TELA_INVALID_INPUT" });

  calls.length = 0;
  const forcedRunId = id("tela-forced-audio-fixture");
  const forcedArtifacts = runArtifactPaths(h.settings.projectDirectory, forcedRunId);
  const forcedFiles = path.join(forcedArtifacts.directory, "inputs", "files");
  await mkdir(forcedFiles, { recursive: true });
  const forcedGuide = path.join(forcedFiles, "guide.mp4");
  const forcedVoice = path.join(forcedFiles, "voice.wav");
  await Promise.all([forcedGuide, forcedVoice].map(file => writeFile(file, "fixture")));
  const forcedStep = { ...context.step, inputs: [
    { key: "prompt", sourceRef: "input.prompt" },
    { key: "guide", sourceRef: "input.guide", referenceType: "video_list" as const },
    { key: "audio_input", sourceRef: "input.audio_input", referenceType: "audio_list" as const },
    { key: "audio", valueSource: "literal" as const, literalValue: "forced", literalType: "text" as const },
  ] };
  await executeTelaStep({ ...context, runId: forcedRunId, artifacts: forcedArtifacts, step: forcedStep, inputValues: { prompt: "forced prompt", guide: createRuntimeMediaValue("video", forcedGuide), audio_input: createRuntimeMediaValue("audio", forcedVoice) } }, service);
  assert.deepEqual(calls[0]?.flatMap((value, index, args) => value === "--ref" ? [args[index + 1]] : []), [forcedGuide]);
  assert.equal(calls[0]?.[calls[0]?.indexOf("--audio") + 1], forcedVoice);
  assert.equal(calls[0]?.filter(value => value === "--audio").length, 1);
});

test("Tela forwards DnA reference cache and attention quantization only when configured", async t => {
  const h = await harness(t);
  const modelsPath = path.join(h.root, "models");
  const executablePath = path.join(h.root, "tela.exe");
  await writeFile(executablePath, "fixture");
  for (const directory of ["diffusion_models", "text_encoders", "vae"]) {
    await mkdir(path.join(modelsPath, directory), { recursive: true });
    await writeFile(path.join(modelsPath, directory, "test.safetensors"), "fixture");
  }
  const calls: string[][] = [];
  const service = new TelaService(h.store, async (_file, args, options) => {
    calls.push(args);
    await options.onSpawn?.(1234);
    await writeFile(args[args.indexOf("-o") + 1], Buffer.from("000000186674797069736f6d", "hex"));
    return { code: 0, stdout: "", stderr: "" };
  });
  const settings = { revision: 0, enabled: true, executablePath, modelsPath, checkpoints: { ref2va: "test.safetensors" }, textEncoder: "test.safetensors", videoVae: "test.safetensors", audioVae: "test.safetensors" };
  service.update(settings);
  const runId = id("tela-cache-attention-fixture");
  const artifacts = runArtifactPaths(h.settings.projectDirectory, runId);
  await mkdir(artifacts.directory, { recursive: true });
  const context: StepExecutionContext = {
    runId, artifacts, settings: h.settings, inputFields: [], inputValues: { prompt: "cache prompt" }, runInputValues: {}, stepValues: new Map(), types: new Map(), signal: new AbortController().signal,
    step: { id: "generate", name: "Tela", kind: "capability", capabilityId: "core.tela", capabilityConfig: { role: "ref2va", refCache: "auto", attnQuant: "fp4" }, inputs: [{ key: "prompt", sourceRef: "input.prompt" }], outputs: [{ key: "result", type: "video_list" }] },
  };
  assert.throws(() => validateTelaStep({ ...context.step, capabilityConfig: { role: "fl2va", refCache: "auto" } }), { code: "TELA_INVALID_CONFIG" });
  assert.throws(() => validateTelaStep({ ...context.step, capabilityConfig: { role: "ref2va", attnQuant: "bf16" } }), { code: "TELA_INVALID_CONFIG" });
  assert.throws(() => validateTelaStep({ ...context.step, capabilityConfig: { role: "ref2va", refCache: "dna:4" } }), { code: "TELA_INVALID_CONFIG" });
  await executeTelaStep(context, service);
  assert.equal(calls[0]?.[calls[0]?.indexOf("--ref-cache") + 1], "auto");
  assert.deepEqual(calls[0]?.flatMap((value, index, args) => value === "--quant" ? [args[index + 1]] : []), ["attn=fp4"]);

  calls.length = 0;
  const plainRunId = id("tela-cache-attention-default");
  const plainArtifacts = runArtifactPaths(h.settings.projectDirectory, plainRunId);
  await mkdir(plainArtifacts.directory, { recursive: true });
  await executeTelaStep({
    ...context, runId: plainRunId, artifacts: plainArtifacts,
    step: { ...context.step, capabilityConfig: { role: "ref2va" } },
  }, service);
  assert.equal(calls[0]?.includes("--ref-cache"), false);
  assert.equal(calls[0]?.includes("--quant"), false);
});

test("Tela serve 覆盖三个角色并保留 marker 端口", async t => {
  const h = await harness(t);
  const modelsPath = path.join(h.root, "models");
  const executablePath = path.join(h.root, "tela.exe");
  await writeFile(executablePath, "fixture");
  for (const directory of ["diffusion_models", "text_encoders", "vae"]) {
    await mkdir(path.join(modelsPath, directory), { recursive: true });
    await writeFile(path.join(modelsPath, directory, "test.safetensors"), "fixture");
  }
  const service = new TelaService(h.store, async () => { throw new Error("unexpected CLI invocation"); });
  service.update({
    revision: 0, enabled: true, executablePath, modelsPath,
    checkpoints: { ref2va: "test.safetensors", fl2va: "test.safetensors", image: "test.safetensors" },
    textEncoder: "test.safetensors", videoVae: "test.safetensors", audioVae: "test.safetensors",
    serveEnabled: true, serveIdleFreeSeconds: 0,
  });
  const runId = id("tela-serve-fixture");
  const artifacts = runArtifactPaths(h.settings.projectDirectory, runId);
  const files = path.join(artifacts.directory, "inputs", "files");
  await mkdir(files, { recursive: true });
  const reference = path.join(files, "reference.png");
  const guide = path.join(files, "guide.mp4");
  const voice = path.join(files, "voice.wav");
  const firstFrame = path.join(files, "first.png");
  await Promise.all([reference, guide, voice, firstFrame].map(file => writeFile(file, "fixture")));
  const image = (value: string | string[]) => createRuntimeMediaValue("image", value);
  const video = (value: string) => createRuntimeMediaValue("video", value);
  const audio = (value: string) => createRuntimeMediaValue("audio", value);
  const context = (step: RunStep, inputValues: Record<string, JsonValue>): StepExecutionContext => ({
    runId, artifacts, settings: h.settings, inputFields: [], inputValues, runInputValues: {}, stepValues: new Map(), types: new Map(), signal: new AbortController().signal, step,
  });
  const ref2vaStep: RunStep = {
    id: "ref2va", name: "Tela", kind: "capability", capabilityId: "core.tela", capabilityConfig: { role: "ref2va", cfg: 5, sampler: "euler" },
    inputs: [
      { key: "prompt", sourceRef: "input.prompt" },
      { key: "references", sourceRef: "input.references", referenceType: "image_list" },
      { key: "guide", sourceRef: "input.guide", referenceType: "video_list" },
      { key: "audio_reference", sourceRef: "input.audio_reference", referenceType: "audio_list" },
    ],
    outputs: [{ key: "result", type: "video_list" }],
  };
  const imageStep: RunStep = {
    id: "image", name: "Tela", kind: "capability", capabilityId: "core.tela", capabilityConfig: { role: "image" },
    inputs: [{ key: "prompt", sourceRef: "input.prompt" }, { key: "references", sourceRef: "input.references", referenceType: "image_list" }],
    outputs: [{ key: "result", type: "image_list" }],
  };
  const fl2vaStep: RunStep = {
    id: "fl2va", name: "Tela", kind: "capability", capabilityId: "core.tela", capabilityConfig: { role: "fl2va" },
    inputs: [{ key: "prompt", sourceRef: "input.prompt" }, { key: "first_frame", sourceRef: "input.first_frame", referenceType: "image_list" }],
    outputs: [{ key: "result", type: "video_list" }],
  };
  const bodies: TelaServeRequest[] = [];
  let runningPort: number | undefined;
  const runner = {
    render: async (request: TelaServeRequest) => {
      bodies.push(request);
      await request.onSpawn?.({ pid: 999, port: 32123 });
      runningPort = (JSON.parse(await readFile(path.join(path.dirname(request.out), "receipt.json"), "utf8")) as { port?: number }).port;
      await writeFile(request.out, request.out.endsWith(".png") ? Buffer.from("89504e470d0a1a0a", "hex") : Buffer.from("000000186674797069736f6d", "hex"));
    },
  };
  await executeTelaStep(context(ref2vaStep, { prompt: "reference", references: image(reference), guide: video(guide), audio_reference: audio(voice) }), service, runner);
  await executeTelaStep(context(imageStep, { prompt: "image", references: image(reference) }), service, runner);
  await executeTelaStep(context(fl2vaStep, { prompt: "fl2va", first_frame: image(firstFrame) }), service, runner);

  assert.equal(bodies.length, 3);
  assert.equal(bodies[0]?.role, "ref2va");
  assert.deepEqual(bodies[0]?.refs, [`${reference}:1mp`, guide, voice]);
  assert.ok(bodies[0]?.options.some(option => option.startsWith("checkpoint=")));
  assert.deepEqual(bodies[0]?.startupOptions, bodies[0]?.options.filter(option => !option.startsWith("step-cache") && !option.startsWith("sampler")));
  assert.equal(bodies[0]?.cfg, 5);
  assert.ok(bodies[0]?.options.includes("sampler=euler"));
  assert.ok(bodies[0]?.options.every(option => !option.startsWith("cfg=")));
  assert.equal(bodies[0]?.modelSignature, JSON.stringify(["ref2va", bodies[0]?.options, "auto", null, null, null, null]));
  assert.equal(bodies[0]?.frames, undefined);
  assert.equal(bodies[0]?.audio, undefined);
  assert.equal(bodies[1]?.role, "image");
  assert.equal(bodies[1]?.frames, 1);
  assert.equal(bodies[1]?.audio, "none");
  assert.ok(bodies[1]?.options.includes("image-vae=off"));
  assert.equal(bodies[2]?.role, "fl2va");
  assert.equal(bodies[2]?.firstFrame, firstFrame);
  assert.ok(bodies[2]?.options.every(option => !option.startsWith("image-vae=")));
  assert.equal(runningPort, 32123);
});

test("Tela serve 启动失败回退 one-shot，发送后失败保持未知结果", async t => {
  const h = await harness(t);
  const modelsPath = path.join(h.root, "models");
  const executablePath = path.join(h.root, "tela.exe");
  await writeFile(executablePath, "fixture");
  for (const directory of ["diffusion_models", "text_encoders", "vae"]) {
    await mkdir(path.join(modelsPath, directory), { recursive: true });
    await writeFile(path.join(modelsPath, directory, "test.safetensors"), "fixture");
  }
  const calls: string[][] = [];
  const service = new TelaService(h.store, async (_file, args, options) => {
    calls.push(args);
    await options.onSpawn?.(1234);
    await writeFile(args[args.indexOf("-o") + 1], Buffer.from("000000186674797069736f6d", "hex"));
    return { code: 0, stdout: "", stderr: "" };
  });
  service.update({
    revision: 0, enabled: true, executablePath, modelsPath,
    checkpoints: { ref2va: "test.safetensors" }, textEncoder: "test.safetensors", videoVae: "test.safetensors", audioVae: "test.safetensors",
    serveEnabled: true, serveIdleFreeSeconds: 0,
  });
  const runId = id("tela-serve-fallback-fixture");
  const artifacts = runArtifactPaths(h.settings.projectDirectory, runId);
  const files = path.join(artifacts.directory, "inputs", "files");
  await mkdir(files, { recursive: true });
  const reference = path.join(files, "reference.png");
  await writeFile(reference, "fixture");
  const step: RunStep = {
    id: "fallback", name: "Tela", kind: "capability", capabilityId: "core.tela", capabilityConfig: { role: "ref2va" },
    inputs: [{ key: "prompt", sourceRef: "input.prompt" }, { key: "references", sourceRef: "input.references", referenceType: "image_list" }],
    outputs: [{ key: "result", type: "video_list" }],
  };
  const context: StepExecutionContext = {
    runId, artifacts, settings: h.settings, inputFields: [], inputValues: { prompt: "fallback", references: createRuntimeMediaValue("image", reference) },
    runInputValues: {}, stepValues: new Map(), types: new Map(), signal: new AbortController().signal, step,
  };
  await executeTelaStep(context, service, { render: async () => { throw new TelaServeUnavailableError("down"); } });
  assert.equal(calls.length, 1);

  const failedRunId = id("tela-serve-failed-fixture");
  const failedArtifacts = runArtifactPaths(h.settings.projectDirectory, failedRunId);
  const failedFiles = path.join(failedArtifacts.directory, "inputs", "files");
  await mkdir(failedFiles, { recursive: true });
  const failedReference = path.join(failedFiles, "reference.png");
  await writeFile(failedReference, "fixture");
  const failedContext: StepExecutionContext = {
    ...context, runId: failedRunId, artifacts: failedArtifacts,
    inputValues: { prompt: "failed", references: createRuntimeMediaValue("image", failedReference) },
  };
  await assert.rejects(
    executeTelaStep(failedContext, service, { render: async request => {
      await request.onSpawn?.({ pid: 1234, port: 32123 });
      throw new TelaServeUnavailableError("lost connection after submission");
    } }), { code: "TELA_SERVE_UNAVAILABLE" },
  );
  assert.equal(calls.length, 1);
  await assert.rejects(executeTelaStep(failedContext, service), { code: "TELA_OUTCOME_UNKNOWN" });
});
