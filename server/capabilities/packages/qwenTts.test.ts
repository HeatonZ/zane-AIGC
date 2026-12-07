import assert from "node:assert/strict";
import { test } from "node:test";
import { loadCapabilityPackages } from "../loadPackages.js";
import type { CapabilityRuntime } from "../package.js";
import { validateQwenTtsStep } from "../../services/qwenTtsService.js";
import type { RunStep } from "../../domain/types.js";

const runtime: CapabilityRuntime = {
  async llm() { throw new Error("不应调用模型"); },
  async comfyui() { throw new Error("不应调用 ComfyUI"); },
  async condition() { throw new Error("不应调用条件"); },
  async qwenTts() { return { audio: null }; },
};

test("能力目录登记 core.qwen_tts 并声明 audio 输出", async () => {
  const definition = (await loadCapabilityPackages(runtime)).definitions().find(item => item.id === "core.qwen_tts");
  assert.ok(definition);
  assert.equal(definition.version, "1");
  assert.deepEqual(definition.outputs.map(output => [output.key, output.type]), [["audio", "audio_list"]]);
  assert.ok(definition.inputs.some(input => input.key === "text" && input.required));
});

test("Qwen3-TTS step validation requires one audio output and clone reference", () => {
  const base: RunStep = { id: "tts", name: "配音", kind: "capability", capabilityId: "core.qwen_tts", capabilityVersion: "1", capabilityConfig: { mode: "voice_clone" }, inputs: [{ key: "text", sourceRef: "input.text" }], outputs: [{ key: "audio", type: "audio_list" }] };
  assert.throws(() => validateQwenTtsStep(base), error => (error as { code?: string }).code === "QWEN_TTS_REFERENCE_INVALID");
  const valid: RunStep = { ...base, inputs: [...(base.inputs ?? []), { key: "reference_audio", sourceRef: "input.voice", referenceType: "audio_list" }] };
  assert.equal(validateQwenTtsStep(valid).mode, "voice_clone");
  assert.throws(() => validateQwenTtsStep({ ...valid, outputs: [{ key: "audio", type: "text" }] }), error => (error as { code?: string }).code === "QWEN_TTS_INVALID_OUTPUT");
});

test("Qwen3-TTS rejects model identifiers that can escape the configured model root", () => {
  const base: RunStep = { id: "tts", name: "配音", kind: "capability", capabilityId: "core.qwen_tts", capabilityVersion: "1", capabilityConfig: { mode: "custom_voice" }, inputs: [{ key: "text", sourceRef: "input.text" }], outputs: [{ key: "audio", type: "audio_list" }] };
  for (const model of ["../../secret", "C:/secret", "/abs/model", "..\\secret"]) {
    assert.throws(() => validateQwenTtsStep({ ...base, capabilityConfig: { mode: "custom_voice", model } }), error => (error as { code?: string }).code === "QWEN_TTS_INVALID_CONFIG");
  }
  assert.equal(validateQwenTtsStep({ ...base, capabilityConfig: { mode: "custom_voice", model: "Qwen/Qwen3-TTS-12Hz-1.7B-Base" } }).model, "Qwen/Qwen3-TTS-12Hz-1.7B-Base");
  assert.equal(validateQwenTtsStep({ ...base, capabilityConfig: { mode: "custom_voice", model: "local/base" } }).model, "local/base");
});
