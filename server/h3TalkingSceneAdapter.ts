import { runH3TalkingVideo } from "./h3TalkingVideo.js";
import { createRuntimeMediaValue } from "./runtimeValue.js";
import { canonicalWorkflowType, resolveWorkflowReference } from "./domain/workflowValues.js";
import { delayWithAbort } from "./execution/cancellation.js";
import type { JsonValue, RunStep } from "./domain/types.js";

function configText(step: RunStep, key: string): string | undefined {
  const value = step.capabilityConfig?.[key];
  if (value === undefined || value === null || value === "") return undefined;
  if (typeof value !== "string") throw new Error(step.name + " 的" + key + "必须是引用字符串");
  return value;
}

/**
 * H3 口播数字人步骤：分段计划与提示词表由引用提供，生成全部交给插件口播 API。
 * 输出端口按声明类型填充：video/video_list 拿成片，applied_prompts 拿写入的创意正文。
 */
export async function runH3TalkingSceneAdapter(
  step: RunStep,
  inputs: Record<string, JsonValue>,
  stepValues: Map<string, Record<string, JsonValue>>,
  timeoutMs: number,
  signal: AbortSignal | undefined,
  request: (route: string, init?: RequestInit, signal?: AbortSignal) => Promise<unknown>,
): Promise<Record<string, JsonValue>> {
  const projectRef = configText(step, "projectRef");
  const promptRowsRef = configText(step, "promptRowsRef");
  if (!projectRef || !promptRowsRef) throw new Error(step.name + " 缺少口播分段计划或提示词表");
  const plan = resolveWorkflowReference(projectRef, inputs, stepValues);
  const promptRows = resolveWorkflowReference(promptRowsRef, inputs, stepValues);
  const result = await runH3TalkingVideo(plan, promptRows, {
    request,
    delay: delayWithAbort,
    progress: async (message) => { console.info("[H3 口播] " + message); },
  }, timeoutMs, signal);
  const video = createRuntimeMediaValue("video", {
    ...result.video,
    url: "/api/comfyui/view?" + new URLSearchParams({ filename: result.video.filename, subfolder: result.video.subfolder, type: result.video.type }),
  });
  const outputs: Record<string, JsonValue> = {};
  for (const output of step.outputs ?? []) {
    const type = canonicalWorkflowType(output.type);
    if (type === "video_list") outputs[output.key] = video;
    else if (type === "json" && output.key === "applied_prompts") outputs[output.key] = result.prompts;
    else throw new Error(step.name + " 的输出端口 " + output.key + " 无法由 H3 口播数字人填充（只支持视频与 applied_prompts）");
  }
  if (!step.outputs?.length) {
    outputs.video = video;
    outputs.applied_prompts = result.prompts;
  }
  return outputs;
}
