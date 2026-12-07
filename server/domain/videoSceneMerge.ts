import type { RunInputField, RunStep, RunWorkflowDefinition } from "./types.js";
import { validateWorkflowShape, validateStartConditionReferences } from "./workflowValidation.js";

export const MERGED_VIDEO_SCENE_ID = "scene_3a95a9cb-ed5e-468f-aac9-59b670b1f979";
export const MERGED_VIDEO_SCENE_TITLE = "AI视频生成";
export const MERGED_VIDEO_PARAMETERS_STEP_ID = "tela_video_parameters";
export const MERGED_VIDEO_FL2VA_STEP_ID = "tela_first_last_video";
export const MERGED_VIDEO_REF2VA_STEP_ID = "tela_reference_video";
export const MERGED_VIDEO_COMFY_STEP_ID = "step_mul09e0j_3";
export const MERGED_VIDEO_OUTPUT_STEP_ID = "select_video_output";

const OUTPUT_CODE = "return { result: [...(inputs.tela ?? []), ...(inputs.comfy ?? []), ...(inputs.firstLast ?? [])] };";

const PARAMETERS_CODE = `const media = (value) => Array.isArray(value) ? value : value && typeof value === 'object' && Array.isArray(value.items) ? value.items : [];
const scale = Math.sqrt(Number(inputs.mp ?? 0.4) * 1024 * 1024);
const [wide, high] = (inputs.ratio ?? '16:9').split(' ')[0].split(':').map(Number);
const width = Math.round(scale * Math.sqrt(wide / high) / 32) * 32;
const height = Math.round(scale * Math.sqrt(high / wide) / 32) * 32;
const frames = 5 + Math.ceil((Math.ceil(inputs.time * 24) - 5) / 17) * 17;
const audioCount = media(inputs.audio_references).length;
const videoCount = media(inputs.video_references).length;
const referenceCount = media(inputs.references).length + videoCount + audioCount;
const frameCount = media(inputs.first_frame).length + media(inputs.last_frame).length;
if (videoCount > 1) throw new Error("参考视频最多 1 段");
if (audioCount > 1 && videoCount > 0) throw new Error("2 条及以上参考音频使用 ComfyUI 多音频流程，不能同时带参考视频");
if (frameCount > 0 && referenceCount > 0) throw new Error("首帧/尾帧不能与参考图、参考视频或参考音频同时使用");
return { size: width + 'x' + height, frames, audio_count: audioCount, video_count: videoCount, reference_count: referenceCount, frame_count: frameCount };`;

function ensureFrameInput(inputs: RunInputField[], key: "first_frame" | "last_frame", label: string): void {
  const existing = inputs.find(field => field.key === key);
  const field = {
    key,
    label,
    type: "image_list",
    required: false,
    maximum: 1,
    placeholder: key === "first_frame"
      ? "可选首帧；与参考图、参考视频、参考音频互斥。单独使用走 FL2VA，可只传尾帧。"
      : "可选尾帧；与参考图、参考视频、参考音频互斥。单独使用走 FL2VA，可只传首帧。",
  } as RunInputField;
  if (existing) Object.assign(existing, field);
  else inputs.push(field);
}

function telaInput(step: RunStep, key: string): boolean {
  return (step.inputs ?? []).some(item => item.key === key);
}

function addTelaInput(step: RunStep, key: string, sourceRef: string, referenceType?: "image_list"): void {
  step.inputs ??= [];
  if (!telaInput(step, key)) step.inputs.push({ key, label: key, sourceRef, ...(referenceType ? { referenceType } : {}) });
}

function ensureOutput(step: RunStep, key: string, type: string): void {
  step.outputs ??= [];
  if (!step.outputs.some(port => port.key === key)) step.outputs.push({ key, label: key, type });
}

export function mergeVideoScenes(workflow: RunWorkflowDefinition): RunWorkflowDefinition {
  const merged = structuredClone(workflow);
  merged.sceneId = MERGED_VIDEO_SCENE_ID;
  merged.name = "AI视频生成流程";
  delete (merged as { publishedScene?: unknown }).publishedScene;

  const references = merged.inputs.find(field => field.key === "references");
  if (references) references.required = false;
  const inputsBeforeFrames = merged.inputs.length;
  ensureFrameInput(merged.inputs, "first_frame", "首帧（可选）");
  ensureFrameInput(merged.inputs, "last_frame", "尾帧（可选）");
  if (merged.inputs.length > inputsBeforeFrames && merged.inputs.find(field => field.key === "first_frame")?.key !== "first_frame") {
    // Keep frame fields appended after all existing inputs, in first/last order.
    const first = merged.inputs.pop()!;
    const last = merged.inputs.pop()!;
    merged.inputs.push(last, first);
  }

  const params = merged.steps.find(step => step.id === MERGED_VIDEO_PARAMETERS_STEP_ID);
  if (!params) throw new Error("merged video source is missing tela_video_parameters");
  params.capabilityConfig = { ...(params.capabilityConfig ?? {}), code: PARAMETERS_CODE, timeoutMs: 5000 };
  addTelaInput(params, "references", "input.references", "image_list");
  addTelaInput(params, "first_frame", "input.first_frame", "image_list");
  addTelaInput(params, "last_frame", "input.last_frame", "image_list");
  ensureOutput(params, "reference_count", "number");
  ensureOutput(params, "frame_count", "number");

  const ref2va = merged.steps.find(step => step.id === MERGED_VIDEO_REF2VA_STEP_ID);
  if (!ref2va) throw new Error("merged video source is missing tela_reference_video");
  ref2va.startCondition = {
    match: "all",
    rules: [
      { id: "reference_count_tela", leftRef: `step.${MERGED_VIDEO_PARAMETERS_STEP_ID}.outputs.reference_count`, operator: "greater_than", valueSource: "literal", rightValue: "0" },
      { id: "audio_count_tela", leftRef: `step.${MERGED_VIDEO_PARAMETERS_STEP_ID}.outputs.audio_count`, operator: "less_or_equal", valueSource: "literal", rightValue: "1" },
    ],
  };

  let firstLast = merged.steps.find(step => step.id === MERGED_VIDEO_FL2VA_STEP_ID);
  if (!firstLast) {
    firstLast = {
      id: MERGED_VIDEO_FL2VA_STEP_ID,
      name: "Tela 首尾帧视频生成",
      kind: "capability",
      capabilityId: "core.tela",
      capabilityVersion: "1",
      capabilityConfig: structuredClone(ref2va.capabilityConfig ?? {}),
      inputs: [],
      outputs: [{ key: "result", label: "视频", type: "video_list" }],
      startCondition: {
        match: "all",
        rules: [{ id: "reference_count_fl2va", leftRef: `step.${MERGED_VIDEO_PARAMETERS_STEP_ID}.outputs.reference_count`, operator: "equals", valueSource: "literal", rightValue: "0" }],
      },
    };
    const insertAt = merged.steps.findIndex(step => step.id === MERGED_VIDEO_REF2VA_STEP_ID);
    merged.steps.splice(insertAt < 0 ? merged.steps.length : insertAt, 0, firstLast);
  }
  firstLast.capabilityConfig = {
    role: "fl2va",
    sampler: "lcm",
    spark: true,
    knots: [1, 0.972973, 0.923077, 0.8, 0.571429, 0.333333, 0],
    referenceMegapixels: 1,
    attnQuant: "fp4",
  };
  firstLast.inputs = [
    { key: "prompt", label: "prompt", sourceRef: "input.prompt" },
    { key: "size", label: "size", sourceRef: `step.${MERGED_VIDEO_PARAMETERS_STEP_ID}.outputs.size` },
    { key: "frames", label: "frames", sourceRef: `step.${MERGED_VIDEO_PARAMETERS_STEP_ID}.outputs.frames` },
    { key: "audio", label: "audio", sourceRef: "", valueSource: "literal", literalValue: "generate", literalType: "text" },
    { key: "seed", label: "seed", sourceRef: "", valueSource: "literal", literalValue: "-1", literalType: "number" },
    { key: "first_frame", label: "首帧", sourceRef: "input.first_frame", referenceType: "image_list" },
    { key: "last_frame", label: "尾帧", sourceRef: "input.last_frame", referenceType: "image_list" },
  ];
  firstLast.outputs = [{ key: "result", label: "视频", type: "video_list" }];
  firstLast.startCondition = {
    match: "all",
    rules: [{ id: "reference_count_fl2va", leftRef: `step.${MERGED_VIDEO_PARAMETERS_STEP_ID}.outputs.reference_count`, operator: "equals", valueSource: "literal", rightValue: "0" }],
  };

  const output = merged.steps.find(step => step.id === MERGED_VIDEO_OUTPUT_STEP_ID);
  if (!output) throw new Error("merged video source is missing select_video_output");
  output.capabilityConfig = { ...(output.capabilityConfig ?? {}), code: OUTPUT_CODE, timeoutMs: 5000 };
  output.inputs = [
    { key: "tela", label: "tela", sourceRef: `step.${MERGED_VIDEO_REF2VA_STEP_ID}.outputs.result`, referenceType: "video_list" },
    { key: "comfy", label: "comfy", sourceRef: `step.${MERGED_VIDEO_COMFY_STEP_ID}.outputs.result`, referenceType: "video_list" },
    { key: "firstLast", label: "firstLast", sourceRef: `step.${MERGED_VIDEO_FL2VA_STEP_ID}.outputs.result`, referenceType: "video_list" },
  ];

  validateWorkflowShape(merged as unknown as Record<string, unknown>);
  validateStartConditionReferences(merged);
  return merged;
}
