import assert from "node:assert/strict";
import path from "node:path";
import { test } from "node:test";
import { normalizeTelaStoryboard, telaConfig, telaStoryboard } from "./telaContracts.js";

test("Tela storyboard accepts only whitelisted shots and bounded durations", () => {
  const shots = [{ prompt: "镜头一", seconds: 15 }, { prompt: "镜头二", seconds: 18 }];
  assert.deepEqual(telaStoryboard.parse(shots), shots);
  assert.deepEqual(normalizeTelaStoryboard(shots), shots);
  assert.equal(normalizeTelaStoryboard([]), undefined);
  assert.equal(normalizeTelaStoryboard(undefined), undefined);
  assert.throws(() => telaStoryboard.parse([{ prompt: "镜头", seconds: 31 }]));
  assert.throws(() => telaStoryboard.parse([{ prompt: "镜头", seconds: 10, seed: 1 }]));
  assert.throws(() => telaStoryboard.parse(Array.from({ length: 61 }, () => ({ prompt: "镜头", seconds: 1 }))));
  assert.throws(() => telaStoryboard.parse(Array.from({ length: 11 }, () => ({ prompt: "镜头", seconds: 30 }))));
});

test("Tela config defaults the step timeout to 120 minutes and allows up to 24 hours", () => {
  const base = {
    enabled: false,
    executablePath: path.resolve("test-fixtures", "tela.exe"),
    modelsPath: path.resolve("test-fixtures", "models"),
    checkpoints: {},
    textEncoder: "text.safetensors",
    videoVae: "video.safetensors",
    audioVae: "audio.safetensors",
  };
  assert.equal(telaConfig.parse(base).timeoutMinutes, 120);
  assert.equal(telaConfig.parse({ ...base, timeoutMinutes: 720 }).timeoutMinutes, 720);
  assert.throws(() => telaConfig.parse({ ...base, timeoutMinutes: 1441 }));
});
