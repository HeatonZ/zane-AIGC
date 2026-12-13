import assert from "node:assert/strict";
import { test } from "bun:test";
import { builtinCapabilities } from "./contracts/capabilities";
import { withBuiltinCapabilityUsage } from "./capabilities";

const CORE_CAPABILITY_IDS = [
  "core.comfyui",
  "core.llm",
  "core.http_request",
  "core.mcp_tool",
  "core.tela",
  "core.qwen_tts",
  "core.code",
] as const;

test("first-paint builtin catalog covers every core execution capability", () => {
  const ids = new Set(builtinCapabilities.map((item) => item.id));
  for (const id of CORE_CAPABILITY_IDS) assert.ok(ids.has(id), `missing builtin definition: ${id}`);
});

test("first-paint catalog survives usage hydration with edit schema intact", () => {
  const hydrated = withBuiltinCapabilityUsage(builtinCapabilities.map((item) => ({ ...item })));
  assert.equal(hydrated.length, builtinCapabilities.length);
  for (const id of ["core.llm", "core.tela", "core.code"]) {
    const item = hydrated.find((entry) => entry.id === id);
    assert.ok(item, `missing hydrated definition: ${id}`);
    assert.ok(item.usage?.whenToUse, `usage missing: ${id}`);
    assert.ok(item.config.length > 0, `config must survive hydration: ${id}`);
    assert.equal(item.editor.inputs, "ports");
    assert.equal(item.editor.outputs, "ports");
  }
  const llm = hydrated.find((item) => item.id === "core.llm")!;
  assert.ok(llm.editor.prompt);
  assert.deepEqual(llm.config.map((field) => field.key), [
    "systemPrompt", "skillRef", "outputMode", "retries", "providerId", "model",
  ]);
  const code = hydrated.find((item) => item.id === "core.code")!;
  assert.deepEqual(code.config.map((field) => field.key), [
    "videoPostprocess", "code", "timeoutMs", "localExport", "fileAccess",
  ]);
  assert.equal(code.editor.editableOutputs, true);
  const tela = hydrated.find((item) => item.id === "core.tela")!;
  assert.deepEqual(tela.config.map((field) => field.key), [
    "role", "sampler", "steps", "cfg", "shift", "spark", "stepCache", "stepCacheThreshold",
    "windowFrames", "windowOverlap", "windowBlend", "refTokens", "refCache", "attnQuant",
    "referenceMegapixels", "vramBudget", "knots",
  ]);
});