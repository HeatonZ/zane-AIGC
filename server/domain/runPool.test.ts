import assert from "node:assert/strict";
import test from "node:test";
import { classifyRunPool, classifyStepPool, isComfyUiStep, isGpuStep } from "./runPool.js";
import type { RunStep, RunWorkflowDefinition } from "./types.js";

const step = (patch: Partial<RunStep> = {}): RunStep => ({ id: "step", name: "步骤", kind: "capability", ...patch });

test("运行分池只看执行工作流步骤：kind、能力ID与显式 ComfyUI 配置任一命中即 ComfyUI", () => {
  assert.equal(classifyRunPool({ steps: [step({ kind: "comfyui" })] }), "comfyui");
  assert.equal(classifyRunPool({ steps: [step({ capabilityId: "core.comfyui" })] }), "comfyui");
  assert.equal(classifyRunPool({ steps: [step({ capabilityId: "core.tela" })] }), "comfyui");
  assert.equal(classifyRunPool({ steps: [step({ capabilityId: "comfyui.h3_long_video" })] }), "comfyui");
  assert.equal(classifyRunPool({ steps: [step({ comfyui: { workflowFile: "comfy.json" } })] }), "comfyui");
  // Empty config shells are not ComfyUI execution steps.
  assert.equal(classifyRunPool({ steps: [step({ comfyui: {} as NonNullable<RunStep["comfyui"]> })] }), "general");
  // 普通能力、显式空 comfyui 字段与“配置里自己请求 8188”的 core.code 都不算 ComfyUI 步骤。
  assert.equal(classifyRunPool({ steps: [step({ capabilityId: "core.code", capabilityConfig: { code: "fetch('http://127.0.0.1:8188/prompt')" } })] }), "general");
  assert.equal(classifyRunPool({ steps: [step({ comfyui: undefined })] }), "general");
  assert.equal(classifyRunPool({ steps: [] }), "general");
  assert.equal(classifyRunPool(undefined), "general");
});

test("分池判据与场景名无关，混合工作流按最严格的步骤计入 ComfyUI 池", () => {
  const general = step({ id: "script", capabilityId: "core.code" });
  const comfy = step({ id: "generate", kind: "comfyui" });
  assert.equal(classifyRunPool({ sceneId: "comfyui-scene", name: "名称里写着 ComfyUI", steps: [general] } as RunWorkflowDefinition), "general");
  assert.equal(classifyRunPool({ sceneId: "general-scene", name: "纯文本流程", steps: [general, comfy] } as RunWorkflowDefinition), "comfyui");
  assert.equal(classifyRunPool({ steps: [comfy, general] }), "comfyui");
});

test("for_each 包装不改变判据：遍历的步骤本身决定整条运行的分池", () => {
  assert.equal(classifyRunPool({ steps: [step({ kind: "comfyui", execution: { mode: "for_each", sourceRef: "input.shots" } })] }), "comfyui");
  assert.equal(classifyRunPool({ steps: [step({ capabilityId: "core.code", execution: { mode: "for_each", sourceRef: "input.items" } })] }), "general");
  // 步骤级 for_each 之外还有流程级 exec 包装，同样只看步骤集合。
  const iterative = { execution: { mode: "for_each" as const, sourceRef: "input.items" }, steps: [step({ kind: "comfyui" })] };
  assert.equal(classifyRunPool(iterative), "comfyui");
  assert.equal(isComfyUiStep(step({ kind: "comfyui" })), true);
  assert.equal(isComfyUiStep(step({ capabilityId: "core.code" })), false);
});

test("Tela 是独立于 ComfyUI 的 GPU 步骤，但和 ComfyUI 共用运行池", () => {
  const tela = step({ capabilityId: "core.tela" });
  const comfy = step({ capabilityId: "core.comfyui" });
  assert.equal(isComfyUiStep(tela), false);
  assert.equal(isGpuStep(tela), true);
  assert.equal(isGpuStep(comfy), true);
  assert.equal(classifyRunPool({ steps: [tela] }), "comfyui");
  assert.equal(classifyRunPool({ steps: [tela, comfy] }), "comfyui");
});

test("core.code 声明 video_postprocess 时按 GPU 池调度，未声明或声明错误时不改分池", () => {
  const video = step({ capabilityId: "core.code", capabilityConfig: { videoPostprocess: { type: "video_postprocess", version: 1 } } });
  assert.equal(isGpuStep(video), true);
  assert.equal(classifyRunPool({ steps: [video] }), "comfyui");
  assert.equal(isGpuStep(step({ capabilityId: "core.code", capabilityConfig: { videoPostprocess: { type: "video_postprocess", version: 2 } } })), true);
  assert.equal(isGpuStep(step({ capabilityId: "core.code" })), false);
});

test("步骤级分池把 Qwen3-TTS 当作 GPU，远程 core.llm 保持通用", () => {
  assert.equal(classifyStepPool(step({ capabilityId: "core.qwen_tts" })), "gpu");
  assert.equal(classifyStepPool(step({ capabilityId: "core.tela" })), "gpu");
  assert.equal(classifyStepPool(step({ capabilityId: "core.comfyui" })), "gpu");
  assert.equal(classifyStepPool(step({ capabilityId: "core.code", capabilityConfig: { videoPostprocess: { type: "video_postprocess", version: 1 } } })), "gpu");
  assert.equal(classifyStepPool(step({ capabilityId: "core.llm", capabilityConfig: { providerId: "qwen3-provider", model: "Qwen3-235B" } })), "general");
  assert.equal(classifyStepPool(step({ capabilityId: "core.code" })), "general");
});
