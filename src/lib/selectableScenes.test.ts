import assert from "node:assert/strict";
import { test } from "bun:test";
import { filterSelectableScenes } from "./selectableScenes";
import { builtinCapabilities } from "./contracts/capabilities";
import type { SceneModule, WorkflowDefinition, WorkflowStepDefinition } from "../types";

const scene = (id: string): SceneModule => ({ id, title: id, shortTitle: id, summary: "", description: "", cover: "", accent: "green", stages: [] });
const step = (capabilityId: string): WorkflowStepDefinition => ({ id: capabilityId, name: capabilityId, kind: "capability", capabilityId, inputs: [], outputs: [], promptTemplate: "" });
const flow = (id: string, steps: WorkflowStepDefinition[], extra = {}): WorkflowDefinition => ({ sceneId: id, name: id, inputs: [], outputs: [], steps, ...extra });
const catalog = builtinCapabilities.filter(item => item.id === "core.llm" || item.id === "core.code");
const ids = (scenes: SceneModule[]) => scenes.map(item => item.id);

test("任一必需能力缺失则过滤：不按场景名，且不改原数据", () => {
  const scenes = [scene("arbitrary-old"), scene("voice_qwen3_tts"), scene("mixed")];
  const workflows = { "arbitrary-old": flow("arbitrary-old", [step("retired.vendor")]), voice_qwen3_tts: flow("voice_qwen3_tts", [step("core.llm")]), mixed: flow("mixed", [step("core.llm"), step("retired.vendor")]) };
  const before = JSON.stringify({ scenes, workflows });
  assert.deepEqual(ids(filterSelectableScenes(scenes, workflows, catalog)), ["voice_qwen3_tts"]);
  assert.equal(JSON.stringify({ scenes, workflows }), before);
});
test("兼容 capabilitySystem 声明也属于必需能力", () => {
  const scenes = [scene("root"), scene("step")];
  const oldStep = { ...step(""), capabilitySystem: "removed.system" };
  assert.deepEqual(filterSelectableScenes(scenes, { root: flow("root", [], { capabilitySystem: "removed.system" }), step: flow("step", [oldStep]) }, catalog), []);
});
test("空目录/缺失工作流不可执行；空步骤与 manual/control 保留", () => {
  const scenes = [scene("llm"), scene("empty"), scene("manual"), scene("missing")];
  const workflows = { llm: flow("llm", [step("core.llm")]), empty: flow("empty", []), manual: flow("manual", [{ ...step(""), kind: "manual" }, { ...step(""), kind: "control" }]) };
  assert.deepEqual(ids(filterSelectableScenes(scenes, workflows, [])), ["empty", "manual"]);
});
test("嵌套场景依赖缺失/退役/循环被过滤，合法父子仍可选", () => {
  const nested = (id: string) => ({ ...step(""), kind: "scene" as const, scene: { sceneId: id } });
  const workflows = { good: flow("good", [step("core.llm")]), parent: flow("parent", [nested("good")]), retired: flow("retired", [step("unknown")]), badParent: flow("badParent", [nested("retired")]), missing: flow("missing", [nested("absent")]), loop: flow("loop", [nested("loop")]) };
  assert.deepEqual(ids(filterSelectableScenes(Object.keys(workflows).map(scene), workflows, catalog)), ["good", "parent"]);
});
test("draft 父场景依赖发布子场景，不能拿子场景未发布的 draft 判退役", () => {
  const nested = { ...step(""), kind: "scene" as const, scene: { sceneId: "child" } };
  const drafts = { parent: flow("parent", [nested]), child: flow("child", [step("removed.vendor")]) };
  const published = { ...drafts, child: flow("child", [step("core.llm")]) };
  assert.deepEqual(ids(filterSelectableScenes([scene("parent"), scene("child")], drafts, catalog, published)), ["parent"]);
});
test("capability kind 的 core.scene 同样检查合法、缺失与循环引用", () => {
  const nested = (id: string) => ({ ...step("core.scene"), capabilityConfig: { sceneId: id } });
  const workflows = { good: flow("good", []), parent: flow("parent", [nested("good")]), missing: flow("missing", [nested("absent")]), cycle: flow("cycle", [nested("cycle")]) };
  assert.deepEqual(ids(filterSelectableScenes(Object.keys(workflows).map(scene), workflows, builtinCapabilities)), ["good", "parent"]);
});
test("manual/control 和纯本地空场景不依赖目录，声明缺失能力仍要过滤", () => {
  const workflows = { local: flow("local", []), manual: flow("manual", [{ ...step(""), kind: "manual" }]), control: flow("control", [{ ...step(""), kind: "control" }]), explicit: flow("explicit", [{ ...step("removed.vendor"), kind: "manual" }]) };
  assert.deepEqual(ids(filterSelectableScenes(Object.keys(workflows).map(scene), workflows, [])), ["local", "manual", "control"]);
});
test("能力 ID 大小写精确匹配，未知的大写 ID 不被小写目录误认", () => {
  const scenes = [scene("lower"), scene("upper")];
  const workflows = { lower: flow("lower", [step("core.llm")]), upper: flow("upper", [step("CORE.LLM")]) };
  const lower = builtinCapabilities.find(item => item.id === "core.llm");
  assert.ok(lower);
  assert.deepEqual(ids(filterSelectableScenes(scenes, workflows, [lower])), ["lower"]);
  assert.deepEqual(ids(filterSelectableScenes(scenes, workflows, [{ ...lower, id: "CORE.LLM" }])), ["upper"]);
  assert.deepEqual(ids(filterSelectableScenes(scenes, workflows, [lower, { ...lower, id: "CORE.LLM" }])), ["lower", "upper"]);
});
test("旧 comfyui 步骤按当前目录解析，而不是因为未写 capabilityId 就通过", () => {
  const scenes = [scene("legacy")];
  const workflows = { legacy: flow("legacy", [{ ...step(""), kind: "comfyui" }]) };
  assert.deepEqual(filterSelectableScenes(scenes, workflows, catalog), []);
  assert.deepEqual(ids(filterSelectableScenes(scenes, workflows, builtinCapabilities)), ["legacy"]);
});
