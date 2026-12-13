import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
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
const COMPATIBILITY_CORE_IDS = new Set(["core.manual", "core.condition"]);

const routesSource = readFileSync(new URL("../../backend/domains/ops/routes.py", import.meta.url), "utf8");

test("frontend builtin core IDs are either executable core capabilities or declared compatibility entries", () => {
  const backendIds = new Set<string>(CORE_CAPABILITY_IDS);
  for (const item of builtinCapabilities.filter((item) => item.id.startsWith("core."))) {
    assert.ok(backendIds.has(item.id) || COMPATIBILITY_CORE_IDS.has(item.id), `unknown core builtin: ${item.id}`);
  }
});

test("loaded backend catalog keeps empty edit schema and gets builtin usage only", () => {
  const loaded = builtinCapabilities
    .filter((item) => CORE_CAPABILITY_IDS.includes(item.id as (typeof CORE_CAPABILITY_IDS)[number]))
    .map((item) => ({ ...item, usage: undefined, inputs: [], outputs: [], config: [] }));
  const merged = withBuiltinCapabilityUsage(loaded);
  assert.equal(merged.length, loaded.length);
  for (const item of merged) {
    assert.ok(item.usage?.whenToUse, `usage was not restored: ${item.id}`);
    assert.deepEqual(item.inputs, []);
    assert.deepEqual(item.outputs, []);
    assert.deepEqual(item.config, []);
  }
});

test("backend catalog assembly derives the seven capabilities from one ID source", () => {
  assert.match(routesSource, /for cap_id in CORE_CAPABILITY_IDS:/);
  assert.match(routesSource, /"inputs": \[\],\s*"outputs": \[\],\s*"config": \[\],/);
});