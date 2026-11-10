import type { RunStep, RunWorkflowDefinition } from "./types.js";

/** 运行级并发池：含 ComfyUI 生成步骤的运行单独成池，避免 GPU 受限的运行占满纯本地/模型流程的名额。 */
export type RunPool = "comfyui" | "general";

/** 分类判据只看执行工作流本身，不看场景名或运行标题：
 *  - kind === "comfyui"（历史 ComfyUI 步骤以及 comfyui.* 兼容能力的 legacy.kind）；
 *  - capabilityId === "core.comfyui" 或 comfyui.* 前缀（H3、电商图包等兼容能力）；
 *  - 步骤显式带 comfyui 工作流配置。
 *  for_each 不改变判据：只要这一步遍历时每项都会走 ComfyUI，整步即按 ComfyUI 计。
 *  core.code 里自己请求 8188 不计入——那不是调度器能看到的外部生成步骤。 */
export function isComfyUiStep(step: RunStep): boolean {
  if (step.kind === "comfyui") return true;
  const capabilityId = step.capabilityId;
  if (capabilityId === "core.comfyui") return true;
  if (typeof capabilityId === "string" && capabilityId.startsWith("comfyui.")) return true;
  const comfyui = step.comfyui;
  return Boolean(comfyui && typeof comfyui === "object" && Object.keys(comfyui).length > 0);
}

export function classifyRunPool(workflow: Pick<RunWorkflowDefinition, "steps"> | undefined | null): RunPool {
  return workflow?.steps?.some(isComfyUiStep) ? "comfyui" : "general";
}
