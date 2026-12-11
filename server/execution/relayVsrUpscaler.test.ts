import assert from "node:assert/strict";
import childProcess from "node:child_process";
import { mkdtemp, readFile, readdir, rm, writeFile } from "node:fs/promises";
import { syncBuiltinESMExports } from "node:module";
import os from "node:os";
import path from "node:path";
import { test, type TestContext } from "node:test";
import type { TelaSettings } from "../domain/telaContracts.js";
import { HttpError } from "../errors.js";
import type { RelayVsrUpscaleInput } from "../services/videoPostprocService.js";
import { createRelayVsrUpscaler } from "./relayVsrUpscaler.js";
import { runTelaCommand, type TelaCommand } from "./telaProcess.js";
import type { TelaServeUpscaleRequest } from "./telaServe.js";

const standalone = JSON.stringify({ streams: [{ codec_type: "video", codec_name: "h264", width: 1280, height: 720,
  avg_frame_rate: "24/1", nb_frames: "24", duration: "1" }] });
const standaloneWithAudio = JSON.stringify({ streams: [
  { codec_type: "video", codec_name: "h264", width: 1280, height: 720, avg_frame_rate: "24/1", nb_frames: "24", duration: "1" },
  { codec_type: "audio", codec_name: "aac", duration: "1" },
] });
const fakeRender = `const fs = require('node:fs'); const args = process.argv.slice(1);
  fs.writeFileSync(args.at(-1), ${JSON.stringify(standalone)});
  process.stdout.write(JSON.stringify({ args, models: process.env.TELA_MODELS }));`;

async function fixture(t: TestContext, overrides: {
  serveEnabled?: boolean; serveError?: HttpError; cliExitCode?: number; resizeExitCode?: number; audio?: boolean;
} = {}) {
  const workDirectory = await mkdtemp(path.join(os.tmpdir(), "relay-vsr-test-"));
  t.after(() => rm(workDirectory, { recursive: true, force: true }));
  const exe = (name: string) => path.join(workDirectory, name + (process.platform === "win32" ? ".exe" : ""));
  const input: RelayVsrUpscaleInput = {
    inputPath: path.join(workDirectory, "input.mp4"), outputPath: path.join(workDirectory, "upscaled.mp4"),
    workDirectory, selector: "relayvsr:x2", targetWidth: 1280, targetHeight: 720, timeoutMs: 5000,
  };
  await writeFile(input.inputPath, '{"width":640,"height":360}');
  const settings: TelaSettings = {
    id: "tela", format: "zane-studio.tela/v1", revision: 0, enabled: true, configured: false, nextAction: "check_tela",
    executablePath: exe("tela"), modelsPath: path.join(workDirectory, "settings models"), device: 2, checkpoints: {},
    textEncoder: "unused", videoVae: "unused", audioVae: "unused", timeoutMinutes: 120, vramBudget: "auto",
    serveEnabled: overrides.serveEnabled ?? true, serveIdleFreeSeconds: 1200,
  };
  const serveCalls: TelaServeUpscaleRequest[] = [];
  const cliCalls: { executable: string; args: string[]; models: string }[] = [];
  const mediaCalls: { file: string; args: string[] }[] = [];
  const command: TelaCommand = async (file, args, options) => {
    const script = `${fakeRender} process.exitCode = ${overrides.cliExitCode ?? 0};`;
    const result = await runTelaCommand(process.execPath, ["-e", script, "--", ...args], options);
    cliCalls.push({ executable: file, ...JSON.parse(result.stdout) });
    return result;
  };
  const outputJson = overrides.audio ? standaloneWithAudio : standalone;
  const ffmpegScript = `const fs = require('node:fs'); const [output, muxed, final] = process.argv.slice(1);
    if (fs.readFileSync(final, 'utf8') !== 'previous') process.exit(6);
    // The resize pass writes a different file from the mux pass, so a wrong
    // mux command cannot accidentally produce the expected final content.
    fs.writeFileSync(output, output.includes('muxed.mp4') ? 'muxed 1440x810' : 'scaled 1440x810');
    process.exitCode = ${overrides.resizeExitCode ?? 0};`;
  const probeScript = "process.stdout.write(require('node:fs').readFileSync(process.argv[1]));";
  // Replace only the external media binaries; the adapter still launches, times
  // and parses subprocesses normally on both Windows and POSIX.
  const spawn = childProcess.spawn;
  const patched = t.mock.method(childProcess, "spawn", (file: string, args: string[], options: childProcess.SpawnOptions) => {
    if (file === exe("ffprobe") || file === exe("ffmpeg")) {
      mediaCalls.push({ file, args });
      const script = file === exe("ffprobe") ? probeScript : ffmpegScript;
      const output = file === exe("ffprobe") ? args.at(-1)! : args.at(-1)!;
      return spawn(process.execPath, ["-e", script, "--", output,
        path.join(path.dirname(output), "muxed.mp4"), input.outputPath], options);
    }
    return spawn(file, args, options);
  });
  syncBuiltinESMExports();
  t.after(() => { patched.mock.restore(); syncBuiltinESMExports(); });
  const upscaler = createRelayVsrUpscaler({
    telaServe: { async upscale(request) {
      serveCalls.push(request);
      if (overrides.serveError) throw overrides.serveError;
      await writeFile(request.out, outputJson);
    } },
    telaService: { read: () => settings, command }, ffprobePath: exe("ffprobe"),
  });
  return { input, settings, upscaler, serveCalls, cliCalls, mediaCalls, ffmpegPath: exe("ffmpeg"), outputJson };
}

test("serve receives an absolute reference and only the fixed RelayVSR option and postproc cap", async t => {
  const { input, upscaler, serveCalls, cliCalls, mediaCalls, outputJson } = await fixture(t);
  // Type assertions are validated separately by tsc; the runtime call also
  // proves that a forged selector and extra fields are never forwarded.
  void (() => {
    // @ts-expect-error: selector is a literal, not scene input.
    void upscaler.upscale({ ...input, selector: "untrusted" });
    // @ts-expect-error: backend settings are not adapter input fields.
    void upscaler.upscale({ ...input, options: ["steps=1"] });
    // @ts-expect-error: backend settings are not adapter input fields.
    void upscaler.upscale({ ...input, model: "untrusted" });
  });
  const unchecked = { ...input, selector: "wrong", options: ["steps=1"], model: "wrong", prompt: "wrong" };
  await upscaler.upscale(unchecked as unknown as RelayVsrUpscaleInput);
  assert.equal(serveCalls.length, 1);
  const [request] = serveCalls;
  assert.deepEqual(request.refs, [input.inputPath]);
  assert.ok(path.isAbsolute(request.refs[0]));
  assert.deepEqual(request.options, ["upscaler=relayvsr:x2"]);
  assert.equal("prompt" in request, false);
  assert.equal("model" in request, false);
  assert.equal(request.maxVideoBytes, 8 * 1024 ** 3);
  assert.notEqual(request.out, input.outputPath);
  assert.equal(cliCalls.length, 0);
  assert.equal(mediaCalls.length, 1, "already matching dimensions need only ffprobe");
  assert.equal(await readFile(input.outputPath, "utf8"), outputJson);
});

test("an explicit unsupported reply falls back once to fixed CLI argv with TELA_MODELS", async t => {
  const { input, settings, upscaler, serveCalls, cliCalls, outputJson } = await fixture(t, {
    serveError: new HttpError(400, "unsupported standalone upscaler", "TELA_SERVE_UNSUPPORTED"),
  });
  const modelsPath = path.join(input.workDirectory, "validated models");
  await upscaler.upscale({ ...input, modelsPath });
  assert.equal(serveCalls.length, 1);
  const tempOutput = serveCalls[0].out;
  assert.notEqual(tempOutput, input.outputPath);
  assert.deepEqual(cliCalls, [{ executable: settings.executablePath, models: modelsPath,
    args: ["render", "--models", modelsPath, "--device", "2", "--input", input.inputPath, "--upscaler", "relayvsr:x2", "--output", tempOutput] }]);
  assert.equal(await readFile(input.outputPath, "utf8"), outputJson);
});

test("a serve failure that is not explicitly unsupported does not retry with CLI", async t => {
  const failure = new HttpError(502, "job failed", "TELA_SERVE_FAILED");
  const { input, upscaler, cliCalls } = await fixture(t, { serveError: failure });
  await assert.rejects(upscaler.upscale(input), error => error === failure);
  assert.equal(cliCalls.length, 0);
  assert.deepEqual(await readdir(input.workDirectory), ["input.mp4"]);
});

test("serve disabled uses the CLI and maps its nonzero exit to postproc process failure", async t => {
  const { input, settings, upscaler, serveCalls, cliCalls } = await fixture(t, { serveEnabled: false, cliExitCode: 2 });
  await assert.rejects(upscaler.upscale(input), { code: "VIDEO_POSTPROC_PROCESS_FAILED" });
  assert.equal(serveCalls.length, 0);
  assert.equal(cliCalls.length, 1);
  assert.equal(cliCalls[0].models, settings.modelsPath);
  assert.deepEqual(await readdir(input.workDirectory), ["input.mp4"]);
});

test("a serve timeout maps to postproc process failure without a CLI retry", async t => {
  const { input, upscaler, cliCalls } = await fixture(t, { serveError: new HttpError(504, "timeout", "TELA_PROCESS_TIMEOUT") });
  await assert.rejects(upscaler.upscale(input), { code: "VIDEO_POSTPROC_PROCESS_FAILED" });
  assert.equal(cliCalls.length, 0);
});

test("a serve startup timeout maps to postproc process failure without a CLI retry", async t => {
  const { input, upscaler, cliCalls } = await fixture(t, { serveError: new HttpError(503, "Tela serve 启动超时", "TELA_SERVE_UNAVAILABLE") });
  await assert.rejects(upscaler.upscale(input), { code: "VIDEO_POSTPROC_PROCESS_FAILED" });
  assert.equal(cliCalls.length, 0);
  assert.deepEqual(await readdir(input.workDirectory), ["input.mp4"]);
});

test("non-target 2x output without audio is resized by the sibling ffmpeg before replacing the final file", async t => {
  const { input, upscaler, serveCalls, mediaCalls, ffmpegPath } = await fixture(t, { audio: false });
  await writeFile(input.outputPath, "previous");
  await upscaler.upscale({ ...input, targetWidth: 1440, targetHeight: 810 });
  assert.equal(mediaCalls.length, 2);
  const { file, args } = mediaCalls[1];
  assert.equal(file, ffmpegPath);
  assert.equal(args[args.indexOf("-i") + 1], serveCalls[0].out);
  assert.deepEqual(args.slice(args.indexOf("-vf"), args.indexOf("-vf") + 8), ["-vf", "scale=1440:810", "-c:v", "libx264", "-crf", "14", "-preset", "slow"]);
  assert.deepEqual(args.slice(args.indexOf("-map"), args.indexOf("-map") + 3), ["-map", "0:v:0", "-an"]);
  assert.notEqual(args.at(-1), input.outputPath);
  assert.notEqual(args.at(-1), serveCalls[0].out);
  assert.equal(await readFile(input.outputPath, "utf8"), "scaled 1440x810");
  assert.deepEqual(await readdir(input.workDirectory), ["input.mp4", "upscaled.mp4"]);
});

test("audio on the RelayVSR output is muxed into the resized final file", async t => {
  const { input, upscaler, serveCalls, mediaCalls, ffmpegPath } = await fixture(t, { audio: true });
  await writeFile(input.outputPath, "previous");
  await upscaler.upscale({ ...input, targetWidth: 1440, targetHeight: 810 });
  assert.equal(mediaCalls.length, 3);
  const [resize, mux] = mediaCalls.slice(1).map(call => call.args);
  assert.deepEqual(resize.slice(resize.indexOf("-vf"), resize.indexOf("-vf") + 8),
    ["-vf", "scale=1440:810", "-c:v", "libx264", "-crf", "14", "-preset", "slow"]);
  assert.deepEqual(resize.slice(resize.indexOf("-map"), resize.indexOf("-map") + 3), ["-map", "0:v:0", "-an"]);
  assert.deepEqual(mux.slice(mux.indexOf("-map"), mux.indexOf("-map") + 6),
    ["-map", "0:v:0", "-map", "1:a:0?", "-c", "copy"]);
  assert.deepEqual(mux.slice(mux.lastIndexOf("-i") + 1, mux.lastIndexOf("-i") + 2), [serveCalls[0].out]);
  assert.equal(mediaCalls[2].file, ffmpegPath);
  assert.equal(await readFile(input.outputPath, "utf8"), "muxed 1440x810");
});

test("only numeric plan dimensions can reach the scale filter", async t => {
  const { input, upscaler, serveCalls, cliCalls } = await fixture(t);
  const unchecked = { ...input, targetWidth: "1440:810,another-filter" };
  await assert.rejects(upscaler.upscale(unchecked as unknown as RelayVsrUpscaleInput), { code: "VIDEO_POSTPROC_INPUT_INVALID" });
  assert.equal(serveCalls.length + cliCalls.length, 0);
});

test("failed resize preserves the previous final file and removes staged artifacts", async t => {
  const { input, upscaler } = await fixture(t, { resizeExitCode: 1, audio: false });
  await writeFile(input.outputPath, "previous");
  await assert.rejects(upscaler.upscale({ ...input, targetWidth: 1440, targetHeight: 810 }), { code: "VIDEO_POSTPROC_PROCESS_FAILED" });
  assert.equal(await readFile(input.outputPath, "utf8"), "previous");
  assert.deepEqual(await readdir(input.workDirectory), ["input.mp4", "upscaled.mp4"]);
});
