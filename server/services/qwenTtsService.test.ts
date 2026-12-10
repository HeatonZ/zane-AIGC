import assert from "node:assert/strict";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import { test } from "node:test";
import { createRuntimeMediaValue, runtimeMediaItems } from "../runtimeValue.js";
import { QwenTtsService, type QwenTtsCommand } from "./qwenTtsService.js";
import { taskConcurrencyHarness } from "../testing/taskConcurrencySupport.js";

function wavBytes() {
  const bytes = Buffer.alloc(44);
  bytes.write("RIFF", 0, "ascii");
  bytes.writeUInt32LE(36, 4);
  bytes.write("WAVE", 8, "ascii");
  bytes.write("fmt ", 12, "ascii");
  bytes.writeUInt32LE(16, 16);
  bytes.writeUInt16LE(1, 20);
  bytes.writeUInt16LE(1, 22);
  bytes.writeUInt32LE(24_000, 24);
  bytes.writeUInt32LE(48_000, 28);
  bytes.writeUInt16LE(2, 32);
  bytes.writeUInt16LE(16, 34);
  bytes.write("data", 36, "ascii");
  return bytes;
}

function context(root: string, mode: "custom_voice" | "voice_design" | "voice_clone" = "voice_clone", reference?: { type: "path" | "url"; value: string }) {
  const runRoot = path.join(root, "run");
  const referenceLocator = reference ?? { type: "path" as const, value: path.join(runRoot, "inputs", "files", "reference.wav") };
  return {
    runId: "run-qwen",
    artifacts: { directory: runRoot, inputs: "", workflow: "", runtime: "", output: "" },
    step: {
      id: "tts", name: "Qwen3-TTS", kind: "capability", capabilityId: "core.qwen_tts", capabilityVersion: "1",
      capabilityConfig: { mode, model: "Qwen/Qwen3-TTS-12Hz-1.7B-Base", voice: "Vivian" },
      inputs: [{ key: "text", sourceRef: "input.text" }, ...(mode === "voice_clone" ? [{ key: "reference_audio", sourceRef: "input.reference_audio", referenceType: "audio_list" }] : [])],
      outputs: [{ key: "audio", type: "audio_list" }],
    },
    inputValues: {
      text: "你好，工作台。",
      ...(mode === "voice_clone" ? { reference_audio: createRuntimeMediaValue("audio", [{ id: "reference", locator: referenceLocator, kind: "audio", filename: "reference.wav" }]) } : {}),
    },
    stepValues: new Map(), types: new Map(), inputFields: [], signal: new AbortController().signal,
    settings: { projectDirectory: root, comfyuiBaseUrl: "http://127.0.0.1:8188", workflowTimeoutMinutes: 1 },
  } as never;
}

test("Qwen3-TTS settings use revision protection and report readiness without starting the runner", async t => {
  const h = await taskConcurrencyHarness(t);
  const command: QwenTtsCommand = async () => { throw new Error("不应启动 runner"); };
  const service = new QwenTtsService(h.store, command);
  const initial = service.read();
  assert.equal(initial.revision, 0);
  assert.equal(initial.enabled, false);
  const update = service.update({ revision: 0, enabled: true, pythonPath: path.join(h.root, "python.exe"), runnerPath: path.join(h.root, "runner.py"), modelPath: path.join(h.root, "model"), device: "cuda:0", timeoutSeconds: 120 });
  assert.equal(update.revision, 1);
  assert.throws(() => service.update({ revision: 0, enabled: true, pythonPath: update.pythonPath, runnerPath: update.runnerPath, modelPath: update.modelPath, device: update.device, timeoutSeconds: update.timeoutSeconds }), error => (error as { code?: string }).code === "RESOURCE_REVISION_CONFLICT");
});

test("Qwen3-TTS copies a valid runner WAV into the current run archive", async t => {
  const h = await taskConcurrencyHarness(t);
  const root = h.root;
  const runRoot = path.join(root, "run");
  await mkdir(path.join(runRoot, "inputs", "files"), { recursive: true });
  await writeFile(path.join(runRoot, "inputs", "files", "reference.wav"), wavBytes());
  const runnerPath = path.join(root, "json-runner.cjs");
  await writeFile(runnerPath, [
    'const fs = require("node:fs");',
    'const input = JSON.parse(fs.readFileSync(0, "utf8"));',
    'if (input.mode !== "voice_clone" || input.text !== "你好，工作台。") process.exit(2);',
    'fs.copyFileSync(input.referenceAudioPath, input.outputPath);',
    'process.stdout.write(JSON.stringify({ audioPath: input.outputPath }));',
  ].join("\n"));
  const service = new QwenTtsService(h.store);
  service.update({ revision: 0, enabled: true, pythonPath: process.execPath, runnerPath, modelPath: path.join(root, "model"), device: "cpu", timeoutSeconds: 120 });
  const result = await service.execute(context(root));
  const items = runtimeMediaItems(result.audio, "audio");
  assert.equal(items.length, 1);
  assert.match(items[0]?.filename ?? "", /^qwen-tts-tts-[a-f0-9]{24}\.wav$/);
  assert.equal(items[0]?.locator.type, "url");
  assert.deepEqual(await readFile(path.join(runRoot, "outputs", "media", items[0]?.filename ?? "")), wavBytes());
});

test("Qwen3-TTS rejects runner output outside its workspace and invalid WAV data", async t => {
  const h = await taskConcurrencyHarness(t);
  await mkdir(path.join(h.root, "run", "inputs", "files"), { recursive: true });
  await writeFile(path.join(h.root, "run", "inputs", "files", "reference.wav"), wavBytes());
  const service = new QwenTtsService(h.store, async () => ({ code: 0, stdout: JSON.stringify({ audioPath: path.join(h.root, "outside.wav") }), stderr: "" }));
  service.update({ revision: 0, enabled: true, pythonPath: path.join(h.root, "python.exe"), runnerPath: path.join(h.root, "runner.py"), modelPath: path.join(h.root, "model"), device: "cuda:0", timeoutSeconds: 120 });
  await assert.rejects(service.execute(context(h.root, "custom_voice")), error => (error as { code?: string }).code === "QWEN_TTS_OUTPUT_INVALID");
});

test("Qwen3-TTS accepts a same-run archived URL reference from a previous step", async t => {
  const h = await taskConcurrencyHarness(t);
  const runRoot = path.join(h.root, "run");
  await mkdir(path.join(runRoot, "outputs", "media"), { recursive: true });
  await writeFile(path.join(runRoot, "outputs", "media", "reference.wav"), wavBytes());
  const command: QwenTtsCommand = async (_python, _runner, input) => {
    assert.equal(input.referenceAudioPath, path.join(runRoot, "outputs", "media", "reference.wav"));
    await mkdir(path.dirname(input.outputPath), { recursive: true });
    await writeFile(input.outputPath, wavBytes());
    return { code: 0, stdout: JSON.stringify({ audioPath: input.outputPath }), stderr: "" };
  };
  const service = new QwenTtsService(h.store, command);
  service.update({ revision: 0, enabled: true, pythonPath: path.join(h.root, "python.exe"), runnerPath: path.join(h.root, "runner.py"), modelPath: path.join(h.root, "model"), device: "cuda:0", timeoutSeconds: 120 });
  const result = await service.execute(context(h.root, "voice_clone", { type: "url", value: "/api/v1/runs/run-qwen/media/reference.wav" }));
  assert.equal(runtimeMediaItems(result.audio, "audio").length, 1);
});

test("Qwen3-TTS keeps an unsafe step id inside the archived media directory", async t => {
  const h = await taskConcurrencyHarness(t);
  const command: QwenTtsCommand = async (_python, _runner, input) => {
    await mkdir(path.dirname(input.outputPath), { recursive: true });
    await writeFile(input.outputPath, wavBytes());
    return { code: 0, stdout: JSON.stringify({ audioPath: input.outputPath }), stderr: "" };
  };
  const service = new QwenTtsService(h.store, command);
  service.update({ revision: 0, enabled: true, pythonPath: path.join(h.root, "python.exe"), runnerPath: path.join(h.root, "runner.py"), modelPath: path.join(h.root, "model"), device: "cuda:0", timeoutSeconds: 120 });
  const unsafe = context(h.root, "custom_voice") as { step: { id: string } };
  unsafe.step.id = "../escape";
  const result = await service.execute(unsafe as never);
  const filename = runtimeMediaItems(result.audio, "audio")[0]?.filename ?? "";
  assert.match(filename, /^[A-Za-z0-9_.-]+\.wav$/);
  assert.ok(await import("node:fs/promises").then(fs => fs.stat(path.join(h.root, "run", "outputs", "media", filename)).then(() => true, () => false)));
});

test("Qwen3-TTS caps the runner timeout by the workflow timeout", async t => {
  const h = await taskConcurrencyHarness(t);
  let timeoutMs = 0;
  const command: QwenTtsCommand = async (_python, _runner, input, options) => {
    timeoutMs = options.timeoutMs;
    await mkdir(path.dirname(input.outputPath), { recursive: true });
    await writeFile(input.outputPath, wavBytes());
    return { code: 0, stdout: JSON.stringify({ audioPath: input.outputPath }), stderr: "" };
  };
  const service = new QwenTtsService(h.store, command);
  service.update({ revision: 0, enabled: true, pythonPath: path.join(h.root, "python.exe"), runnerPath: path.join(h.root, "runner.py"), modelPath: path.join(h.root, "model"), device: "cuda:0", timeoutSeconds: 600 });
  const input = context(h.root, "custom_voice") as { settings: { workflowTimeoutMinutes: number } };
  input.settings.workflowTimeoutMinutes = 1;
  await service.execute(input as never);
  assert.equal(timeoutMs, 60_000);
});

test("Qwen3-TTS forwards scene sampling inputs to the runner", async t => {
  const h = await taskConcurrencyHarness(t);
  let received: Record<string, unknown> = {};
  const command: QwenTtsCommand = async (_python, _runner, input) => {
    received = input as unknown as Record<string, unknown>;
    await mkdir(path.dirname(input.outputPath), { recursive: true });
    await writeFile(input.outputPath, wavBytes());
    return { code: 0, stdout: JSON.stringify({ audioPath: input.outputPath }), stderr: "" };
  };
  const service = new QwenTtsService(h.store, command);
  service.update({ revision: 0, enabled: true, pythonPath: path.join(h.root, "python.exe"), runnerPath: path.join(h.root, "runner.py"), modelPath: path.join(h.root, "model"), device: "cuda:0", timeoutSeconds: 120 });
  const input = context(h.root, "custom_voice") as unknown as { inputValues: Record<string, unknown>; step: { inputs: Array<{ key: string; sourceRef: string }> } };
  Object.assign(input.inputValues, { seed: 42, top_k: 20, top_p: 0.95, temperature: 0.7, repetition_penalty: 1.05, max_new_tokens: 4096 });
  input.step.inputs.push(...["seed", "top_k", "top_p", "temperature", "repetition_penalty", "max_new_tokens"].map(key => ({ key, sourceRef: `input.${key}` })));
  await service.execute(input as never);
  assert.deepEqual(
    { seed: received.seed, topK: received.topK, topP: received.topP, temperature: received.temperature, repetitionPenalty: received.repetitionPenalty, maxNewTokens: received.maxNewTokens },
    { seed: 42, topK: 20, topP: 0.95, temperature: 0.7, repetitionPenalty: 1.05, maxNewTokens: 4096 },
  );
});

test("Qwen3-TTS tolerates library noise before the runner JSON receipt", async t => {
  const h = await taskConcurrencyHarness(t);
  const command: QwenTtsCommand = async (_python, _runner, input) => {
    await mkdir(path.dirname(input.outputPath), { recursive: true });
    await writeFile(input.outputPath, wavBytes());
    return { code: 0, stdout: `********\nWarning: flash-attn is not installed.\n${JSON.stringify({ audioPath: input.outputPath })}\n`, stderr: "" };
  };
  const service = new QwenTtsService(h.store, command);
  service.update({ revision: 0, enabled: true, pythonPath: path.join(h.root, "python.exe"), runnerPath: path.join(h.root, "runner.py"), modelPath: path.join(h.root, "model"), device: "cuda:0", timeoutSeconds: 120 });
  const result = await service.execute(context(h.root, "custom_voice"));
  assert.equal(runtimeMediaItems(result.audio, "audio").length, 1);
});

test("Qwen3-TTS auto mode prefers reference audio, then voice description, then preset speaker", async t => {
  const h = await taskConcurrencyHarness(t);
  const runRoot = path.join(h.root, "run");
  await mkdir(path.join(runRoot, "outputs", "media"), { recursive: true });
  await writeFile(path.join(runRoot, "outputs", "media", "reference.wav"), wavBytes());
  let received: Record<string, unknown> = {};
  const command: QwenTtsCommand = async (_python, _runner, input) => {
    received = input as unknown as Record<string, unknown>;
    await mkdir(path.dirname(input.outputPath), { recursive: true });
    await writeFile(input.outputPath, wavBytes());
    return { code: 0, stdout: JSON.stringify({ audioPath: input.outputPath }), stderr: "" };
  };
  const service = new QwenTtsService(h.store, command);
  service.update({ revision: 0, enabled: true, pythonPath: path.join(h.root, "python.exe"), runnerPath: path.join(h.root, "runner.py"), modelPath: path.join(h.root, "model"), device: "cuda:0", timeoutSeconds: 120 });

  const withReference = context(h.root, "custom_voice") as unknown as { step: { inputs: Array<{ key: string; sourceRef: string; referenceType?: string }> }; inputValues: Record<string, unknown> };
  withReference.step.inputs.push(
    { key: "mode", sourceRef: "input.mode" },
    { key: "voice_description", sourceRef: "input.voice_description" },
    { key: "voice", sourceRef: "input.voice" },
    { key: "reference_audio", sourceRef: "input.reference_audio", referenceType: "audio_list" },
  );
  Object.assign(withReference.inputValues, {
    mode: "auto",
    voice_description: "温柔的女声",
    voice: "dylan",
    reference_audio: createRuntimeMediaValue("audio", [{ id: "reference", locator: { type: "url", value: "/api/v1/runs/run-qwen/media/reference.wav" }, kind: "audio", filename: "reference.wav" }]),
  });
  await service.execute(withReference as never);
  assert.equal(received.mode, "voice_clone");
  assert.equal(received.voice, "dylan");
  assert.ok(received.referenceAudioPath);

  withReference.inputValues.reference_audio = undefined;
  await service.execute(withReference as never);
  assert.equal(received.mode, "voice_design");
  assert.equal(received.instruct, "温柔的女声");

  withReference.inputValues.voice_description = "";
  await service.execute(withReference as never);
  assert.equal(received.mode, "custom_voice");
  assert.equal(received.voice, "dylan");
});

test("Qwen3-TTS explicit mode overrides auto inference", async t => {
  const h = await taskConcurrencyHarness(t);
  let received: Record<string, unknown> = {};
  const command: QwenTtsCommand = async (_python, _runner, input) => {
    received = input as unknown as Record<string, unknown>;
    await mkdir(path.dirname(input.outputPath), { recursive: true });
    await writeFile(input.outputPath, wavBytes());
    return { code: 0, stdout: JSON.stringify({ audioPath: input.outputPath }), stderr: "" };
  };
  const service = new QwenTtsService(h.store, command);
  service.update({ revision: 0, enabled: true, pythonPath: path.join(h.root, "python.exe"), runnerPath: path.join(h.root, "runner.py"), modelPath: path.join(h.root, "model"), device: "cuda:0", timeoutSeconds: 120 });
  const input = context(h.root, "custom_voice") as unknown as { step: { inputs: Array<{ key: string; sourceRef: string }> }; inputValues: Record<string, unknown> };
  input.step.inputs.push({ key: "mode", sourceRef: "input.mode" }, { key: "voice_description", sourceRef: "input.voice_description" }, { key: "voice", sourceRef: "input.voice" });
  Object.assign(input.inputValues, { mode: "custom_voice", voice_description: "温柔的女声", voice: "serena" });
  await service.execute(input as never);
  assert.equal(received.mode, "custom_voice");
  assert.equal(received.voice, "serena");
  assert.equal(received.instruct, undefined);
});
