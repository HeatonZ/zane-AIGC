import assert from "node:assert/strict";
import { getEventListeners } from "node:events";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";
import { runQwenTtsCommand } from "./qwenTtsProcess.js";

test("Qwen3-TTS runner receives forced UTF-8 settings", async t => {
  const directory = path.join(process.cwd(), ".tmp-qwen-test-utf8");
  await mkdir(directory, { recursive: true });
  const script = path.join(directory, "runner.mjs");
  await writeFile(script, "process.stdout.write(JSON.stringify({ py: process.env.PYTHONUTF8, io: process.env.PYTHONIOENCODING }));");
  t.after(async () => { await import("node:fs/promises").then(fs => fs.rm(directory, { recursive: true, force: true })); });
  const result = await runQwenTtsCommand(process.execPath, script, { text: "中文", mode: "custom_voice", model: "m", modelPath: "m", device: "cpu", outputPath: path.join(directory, "out.wav") }, { timeoutMs: 5000 });
  assert.deepEqual(JSON.parse(result.stdout), { py: "1", io: "utf-8" });
});

test("a parent legacy Python encoding does not leak into the runner", async t => {
  const directory = path.join(process.cwd(), ".tmp-qwen-test-encoding");
  await mkdir(directory, { recursive: true });
  const script = path.join(directory, "runner.mjs");
  await writeFile(script, "process.stdout.write(JSON.stringify({ py: process.env.PYTHONUTF8, io: process.env.PYTHONIOENCODING }));");
  t.after(async () => { await import("node:fs/promises").then(fs => fs.rm(directory, { recursive: true, force: true })); });
  const previousIo = process.env.PYTHONIOENCODING;
  const previousUtf8 = process.env.PYTHONUTF8;
  process.env.PYTHONIOENCODING = "gbk";
  process.env.PYTHONUTF8 = "0";
  try {
    const result = await runQwenTtsCommand(process.execPath, script, { text: "中文", mode: "custom_voice", model: "m", modelPath: "m", device: "cpu", outputPath: path.join(directory, "out.wav") }, { timeoutMs: 5000 });
    assert.deepEqual(JSON.parse(result.stdout), { py: "1", io: "utf-8" });
  } finally {
    if (previousIo === undefined) delete process.env.PYTHONIOENCODING; else process.env.PYTHONIOENCODING = previousIo;
    if (previousUtf8 === undefined) delete process.env.PYTHONUTF8; else process.env.PYTHONUTF8 = previousUtf8;
  }
});

test("Qwen3-TTS runner timeout returns a stable timeout error", async t => {
  const root = t.mock?.timers;
  void root;
  const directory = path.join(process.cwd(), ".tmp-qwen-test-timeout");
  await mkdir(directory, { recursive: true });
  const script = path.join(directory, "runner.mjs");
  await writeFile(script, "process.stdin.resume(); setInterval(() => {}, 1000);");
  t.after(async () => { await import("node:fs/promises").then(fs => fs.rm(directory, { recursive: true, force: true })); });
  await assert.rejects(runQwenTtsCommand(process.execPath, script, { text: "x", mode: "custom_voice", model: "m", modelPath: "m", device: "cpu", outputPath: path.join(directory, "out.wav") }, { timeoutMs: 50 }), error => (error as { code?: string }).code === "QWEN_TTS_PROCESS_TIMEOUT");
});

test("aborting a running Qwen3-TTS runner stops the child process", async t => {
  const directory = path.join(process.cwd(), ".tmp-qwen-test-abort");
  await mkdir(directory, { recursive: true });
  const script = path.join(directory, "runner.mjs");
  await writeFile(script, "process.stdin.resume(); setInterval(() => {}, 1000);");
  t.after(async () => { await import("node:fs/promises").then(fs => fs.rm(directory, { recursive: true, force: true })); });
  const controller = new AbortController();
  const promise = runQwenTtsCommand(process.execPath, script, { text: "x", mode: "custom_voice", model: "m", modelPath: "m", device: "cpu", outputPath: path.join(directory, "out.wav") }, { timeoutMs: 5000, signal: controller.signal });
  setTimeout(() => controller.abort(), 50);
  await assert.rejects(promise, error => (error as Error).name === "AbortError");
});

test("a runner that exits before reading stdin fails without an uncaught stream error", async t => {
  const directory = path.join(process.cwd(), ".tmp-qwen-test-stdin");
  await mkdir(directory, { recursive: true });
  const script = path.join(directory, "runner.mjs");
  await writeFile(script, "process.exit(0);");
  t.after(async () => { await import("node:fs/promises").then(fs => fs.rm(directory, { recursive: true, force: true })); });
  await assert.rejects(
    runQwenTtsCommand(process.execPath, script, { text: "x".repeat(200_000), mode: "custom_voice", model: "m", modelPath: "m", device: "cpu", outputPath: path.join(directory, "out.wav") }, { timeoutMs: 5000 }),
    error => (error as { code?: string }).code === "QWEN_TTS_PROCESS_FAILED",
  );
});

test("Qwen3-TTS keeps byte tails, preserves nonzero exit and removes its abort listener", async t => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "zane-qwen-tails-"));
  t.after(() => rm(directory, { recursive: true, force: true }));
  const runner = path.join(directory, "runner.cjs");
  await writeFile(runner, "process.stdin.resume(); process.stdin.on('end', () => { process.stdout.write('x'.repeat(300000) + 'END'); process.stderr.write('y'.repeat(20000) + 'ERR'); process.exitCode = 7; });");
  const input = { text: "中文", mode: "custom_voice", model: "m", modelPath: "m", device: "cpu", outputPath: directory };
  const controller = new AbortController();
  const result = await runQwenTtsCommand(process.execPath, runner, input, { signal: controller.signal, timeoutMs: 5000 });
  assert.deepEqual(result, { code: 7, stdout: "x".repeat(256_000 - 3) + "END", stderr: "y".repeat(8192 - 3) + "ERR" });
  assert.equal(getEventListeners(controller.signal, "abort").length, 0);
  controller.abort();
  await assert.rejects(runQwenTtsCommand("invalid\0exe", runner, input, { signal: controller.signal, timeoutMs: 1000 }), { name: "AbortError" });
});
