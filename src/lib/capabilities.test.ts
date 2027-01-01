import assert from "node:assert/strict";
import { test } from "bun:test";
import { builtinCapabilities, type CapabilityDefinition } from "./contracts/capabilities";
import { withBuiltinCapabilityUsage } from "./capabilities";

const CORE_CAPABILITY_IDS = [
  "core.comfyui",
  "core.llm",
  "core.http_request",
  "core.mcp_tool",
  "core.tela",
  "core.music",
  "core.audiocpp_tts",
  "core.audiocpp_asr",
  "core.video_interpolate",
  "core.code",
  "core.scene",
] as const;
const SCHEMA_IDS = ["core.llm", "core.tela", "core.music", "core.audiocpp_tts", "core.audiocpp_asr", "core.video_interpolate", "core.code", "core.scene"] as const;

function backendCatalog(): CapabilityDefinition[] {
  return builtinCapabilities
    .filter((item) => CORE_CAPABILITY_IDS.includes(item.id as (typeof CORE_CAPABILITY_IDS)[number]))
    .map((item) => ({
      ...item,
      usage: undefined,
      inputs: [],
      outputs: [],
      config: [],
      editor: { inputs: "ports", outputs: "ports" },
      result: { renderer: "auto" },
    }));
}

test("retired Qwen capability is absent and audio.cpp has optional reference and mode inputs", () => {
  assert.ok(builtinCapabilities.every((cap) => !cap.id.includes("qwen")));
  const audio = builtinCapabilities.find((cap) => cap.id === "core.audiocpp_tts");
  assert.ok(audio);
  const ports = new Map(audio.inputs?.map((port) => [port.key, port]));
  for (const key of ["text", "mode", "reference_audio", "reference_text", "voice_description", "instruct", "emotion", "voice_id", "seed"]) assert.ok(ports.has(key), key);
  assert.equal(ports.get("text")?.required, true);
  assert.notEqual(ports.get("reference_audio")?.required, true);
  const familyField = audio.config?.find((field) => field.key === "family");
  assert.deepEqual(familyField?.options, ["auto", "voxcpm2", "ming3_tts", "qwen3_tts"]);
  assert.equal(familyField?.defaultValue, "auto");

  const tela = builtinCapabilities.find((cap) => cap.id === "core.tela");
  assert.ok(tela);
  const roleField = tela.config?.find((field) => field.key === "role");
  assert.ok(roleField?.options?.includes("upscale"));
  for (const key of ["maxSourcePixels", "maxTargetPixels", "maxDurationSeconds", "maxFrames"]) {
    assert.ok(tela.config?.some((field) => field.key === key), `missing core.tela GPU guard config: ${key}`);
  }
  for (const key of ["video", "target_width", "target_height", "keep_audio"]) {
    assert.ok(tela.inputs?.some((port) => port.key === key), `missing core.tela upscale input: ${key}`);
  }
});

test("first-paint builtin catalog covers every core execution capability", () => {
  const ids = new Set(builtinCapabilities.map((item) => item.id));
  for (const id of CORE_CAPABILITY_IDS) assert.ok(ids.has(id), `missing builtin definition: ${id}`);
});

test("loaded backend catalog keeps first-paint edit schema for known capabilities", () => {
  const loaded = withBuiltinCapabilityUsage(backendCatalog());
  assert.deepEqual(loaded.map((item) => item.id), backendCatalog().map((item) => item.id));
  for (const id of SCHEMA_IDS) {
    const remote = backendCatalog().find((item) => item.id === id)!;
    const builtin = builtinCapabilities.find((item) => item.id === id)!;
    const merged = loaded.find((item) => item.id === id);
    assert.ok(merged, `missing loaded definition: ${id}`);
    assert.ok(merged.usage?.whenToUse, `usage missing: ${id}`);
    assert.deepEqual(merged.inputs, builtin.inputs, `inputs lost after load: ${id}`);
    assert.deepEqual(merged.outputs, builtin.outputs, `outputs lost after load: ${id}`);
    assert.deepEqual(merged.config, builtin.config, `config controls lost after load: ${id}`);
    assert.deepEqual(merged.editor, builtin.editor, `editor lost after load: ${id}`);
    assert.deepEqual(merged.result, builtin.result, `result renderer lost after load: ${id}`);
    assert.deepEqual(merged.dependencyMode, builtin.dependencyMode, `dependencyMode lost after load: ${id}`);
    assert.deepEqual(remote.config, [], `fixture must reproduce backend empty config: ${id}`);
  }
});

test("loaded catalog keeps backend authority for visibility, metadata, and unknown capabilities", () => {
  const unknown: CapabilityDefinition = {
    id: "extension.custom", version: "3", label: "Remote label", description: "Remote description",
    category: "Remote", usage: { whenToUse: "remote usage" }, legacy: { kind: "capability" },
    inputs: [{ key: "remoteIn", label: "Remote in", type: "text" }],
    outputs: [{ key: "remoteOut", label: "Remote out", type: "json" }],
    config: [{ key: "remoteConfig", label: "Remote config", type: "text" }],
    editor: { inputs: "ports", outputs: "ports" }, result: { renderer: "text" },
  };
  const remoteLlm = backendCatalog().find((item) => item.id === "core.llm")!;
  remoteLlm.label = "Backend label";
  remoteLlm.description = "Backend description";
  remoteLlm.category = "Backend category";
  const merged = withBuiltinCapabilityUsage([remoteLlm, unknown]);
  assert.deepEqual(merged.map((item) => item.id), ["core.llm", "extension.custom"]);
  assert.equal(merged[0].label, "Backend label");
  assert.equal(merged[0].description, "Backend description");
  assert.equal(merged[0].category, "Backend category");
  assert.deepEqual(merged[0].config, builtinCapabilities.find((item) => item.id === "core.llm")!.config);
  assert.deepEqual(merged[1], unknown);
});