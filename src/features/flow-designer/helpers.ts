import { capabilityForStep, type CapabilityDefinition } from "../../lib/capabilities";
import { builtinCapabilities } from "../../lib/contracts/capabilities";
import { canonicalWorkflowMediaType } from "../../lib/workflowMigration";
import { splitReferencePath } from "../../lib/workflowReferences";
import type {
  ComfyUIBinding,
  ComfyUIPropertyInfo,
  WorkflowDefinition,
  WorkflowInputField,
  WorkflowOptionPreset,
  WorkflowOutputField,
  WorkflowStepDefinition,
  WorkflowStepOutput,
  WorkflowValueSource,
  WorkflowVariableType,
} from "../../types";

export function newInputField(index: number): WorkflowInputField {
  return { key: `input_${index}`, label: "新输入", type: "text", required: false };
}

export function newOptionPreset(index: number): WorkflowOptionPreset {
  return {
    id: `option_preset_${Date.now().toString(36)}_${index}`,
    name: `选项预设 ${index}`,
    options: [],
  };
}

export function newOutputField(index: number): WorkflowOutputField {
  return { key: `output_${index}`, label: "新输出", type: "text", sourceRef: "" };
}

export function newStep(index: number): WorkflowStepDefinition {
  return {
    id: `step_${Date.now().toString(36)}_${index}`,
    name: `新步骤 ${index}`,
    kind: "capability",
    capabilityId: "core.llm",
    inputs: [],
    outputs: [{ key: "result", label: "结构化结果", type: "json" }],
    promptTemplate: "",
  };
}

export function newSceneStep(index: number): WorkflowStepDefinition {
  return {
    id: `scene_${Date.now().toString(36)}_${index}`,
    name: `嵌套场景 ${index}`,
    kind: "scene",
    scene: { sceneId: "" },
    inputs: [],
    outputs: [],
    promptTemplate: "",
  };
}

export function literalValueError(type: WorkflowVariableType, value: string) {
  if (type === "number") return value.trim() && Number.isFinite(Number(value)) ? "" : "固定值需要填写有效数字";
  if (type === "boolean") return value === "true" || value === "false" ? "" : "固定值需要选择真或假";
  if (type === "json" || canonicalWorkflowMediaType(type)) {
    if (!value.trim()) return "固定值需要填写有效 JSON";
    try {
      const parsed = JSON.parse(value) as unknown;
      if (canonicalWorkflowMediaType(type) && !Array.isArray(parsed)) return "媒体列表固定值需要是 JSON 数组";
    } catch {
      return "固定值 JSON 格式无效";
    }
  }
  return "";
}

export function defaultLlmOutputs(): WorkflowStepOutput[] {
  return [{ key: "result", label: "结构化结果", type: "json" }];
}

export function bindingOutputType(type: WorkflowVariableType): WorkflowStepOutput["type"] {
  return type;
}

export function inferredComfyBindings(step: WorkflowStepDefinition): ComfyUIBinding[] {
  return [
    ...step.inputs.map((input) => ({
      key: input.key,
      label: input.label,
      direction: "input" as const,
      nodeId: "",
      property: "",
      type: input.literalType ?? "text" as const,
      sourceRef: input.sourceRef,
      ...(input.selection ? { selection: input.selection } : {}),
      ...(input.valueSource ? { valueSource: input.valueSource } : {}),
      ...(input.literalValue !== undefined ? { literalValue: input.literalValue } : {}),
    })),
    ...step.outputs.map((output) => ({
      key: output.key,
      label: output.label,
      direction: "output" as const,
      nodeId: "",
      property: "",
      type: output.type,
    })),
  ];
}

export function comfyBindings(step: WorkflowStepDefinition): ComfyUIBinding[] {
  const configured = step.comfyui?.bindings;
  return configured?.length || (!step.inputs.length && !step.outputs.length)
    ? configured ?? []
    : inferredComfyBindings(step);
}

export function stepWithComfyBindings(step: WorkflowStepDefinition, bindings: ComfyUIBinding[], catalog: readonly CapabilityDefinition[] = builtinCapabilities): WorkflowStepDefinition {
  const boundOutputs = bindings.filter((binding) => binding.direction === "output").map((binding) => ({
    key: binding.key,
    label: binding.label,
    type: bindingOutputType(binding.type),
  }));
  const capability = capabilityForStep(step, catalog);
  const adapterKeys = capability?.editor.outputs === "ports" ? step.outputs.map((output) => output.key) : capability?.outputs.map((output) => output.key) ?? [];
  const adapterOutputs = step.outputs.filter((output) => adapterKeys.includes(output.key) && !boundOutputs.some((binding) => binding.key === output.key));
  return {
    ...step,
    comfyui: { ...step.comfyui, workflowFile: step.comfyui?.workflowFile ?? "", bindings },
    // Adapter contracts are separate from the underlying model-node bindings.
    inputs: capability?.editor.inputs === "ports" ? step.inputs : bindings.filter((binding) => binding.direction === "input").map((binding) => ({
      key: binding.key,
      label: binding.label,
      sourceRef: binding.sourceRef ?? "",
      ...(binding.selection ? { selection: binding.selection } : {}),
      ...(binding.valueSource ? { valueSource: binding.valueSource } : {}),
      ...(binding.literalValue !== undefined ? { literalValue: binding.literalValue } : {}),
      ...(binding.valueSource === "literal" ? { literalType: binding.type } : {}),
    })),
    outputs: [...boundOutputs, ...adapterOutputs],
  };
}

export function comfySourceOutput(sourceRef: string) {
  const parsed = splitReferencePath(sourceRef);
  if (parsed?.path) return undefined;
  const match = /^step\.([a-zA-Z0-9_-]+)\.outputs\.([a-zA-Z0-9_]+)$/.exec(parsed?.root ?? sourceRef);
  return match ? { stepId: match[1], outputKey: match[2] } : undefined;
}

export function bindingValueSource(binding: ComfyUIBinding): WorkflowValueSource {
  return binding.valueSource === "literal" ? "literal" : "reference";
}

export function restoreComfySourceOutput(workflow: WorkflowDefinition, sourceRef: string, format?: ComfyUIBinding["sourceOutputFormat"]): WorkflowDefinition {
  const source = comfySourceOutput(sourceRef);
  if (!source || !format) return workflow;
  return {
    ...workflow,
    steps: workflow.steps.map((step) => step.id !== source.stepId ? step : {
      ...step,
      outputs: step.outputs.map((output) => output.key === source.outputKey ? { ...output, type: format.type } : output),
    }),
  };
}

export function syncComfySourceFormat(
  workflow: WorkflowDefinition,
  previous: ComfyUIBinding,
  next: ComfyUIBinding,
  property?: ComfyUIPropertyInfo,
): { workflow: WorkflowDefinition; binding: ComfyUIBinding } {
  const previousOutput = bindingValueSource(previous) === "reference" ? comfySourceOutput(previous.sourceRef ?? "") : undefined;
  const nextOutput = bindingValueSource(next) === "reference" ? comfySourceOutput(next.sourceRef ?? "") : undefined;
  const sameOutput = Boolean(previousOutput && nextOutput && previousOutput.stepId === nextOutput.stepId && previousOutput.outputKey === nextOutput.outputKey);
  let updatedWorkflow = workflow;

  if (previousOutput && (!sameOutput || !property)) {
    updatedWorkflow = restoreComfySourceOutput(updatedWorkflow, previous.sourceRef ?? "", previous.sourceOutputFormat);
  }
  if (!property || !nextOutput) {
    return { workflow: updatedWorkflow, binding: { ...next, sourceInputFormat: undefined, sourceOutputFormat: undefined } };
  }

  const output = updatedWorkflow.steps.find((step) => step.id === nextOutput.stepId)?.outputs.find((item) => item.key === nextOutput.outputKey);
  if (!output) return { workflow: updatedWorkflow, binding: { ...next, sourceInputFormat: undefined, sourceOutputFormat: undefined } };
  const sourceOutputFormat = sameOutput && previous.sourceOutputFormat
    ? previous.sourceOutputFormat
    : { stepId: nextOutput.stepId, outputKey: nextOutput.outputKey, type: output.type };
  updatedWorkflow = {
    ...updatedWorkflow,
    steps: updatedWorkflow.steps.map((step) => step.id !== nextOutput.stepId ? step : {
      ...step,
      outputs: step.outputs.map((item) => item.key === nextOutput.outputKey ? { ...item, type: property.type } : item),
    }),
  };
  return { workflow: updatedWorkflow, binding: { ...next, sourceInputFormat: undefined, sourceOutputFormat } };
}
