import { prepareComfyOutputCounts, validateComfyOutputCounts } from "../../services/comfyOutputContractService.js";
import { builtinCapabilities } from "../definitions.js";
import type { CapabilityFactory } from "../package.js";
import { resolveStepInputs, toJsonValue } from "../../domain/workflowValues.js";
import { runCommercePackStep } from "../../commerce/adapter.js";
import { runLongTextVideoStep } from "../../execution/longTextVideo.js";
import { runVideoConcatStep } from "../../execution/videoConcat.js";
import { executeThirdPartyJsonRequest, validateThirdPartyRequestStep } from "../../execution/thirdPartyJsonRequest.js";
import { runH3SceneAdapter } from "../../h3SceneAdapter.js";
import { runH3TalkingSceneAdapter } from "../../h3TalkingSceneAdapter.js";
import { runMcpToolStep, validateMcpToolStep } from "../../execution/mcpStep.js";
import { validateTelaStep } from "../../execution/telaStep.js";
const factory: CapabilityFactory = (runtime) => {
  const implementations = {
    "core.comfyui": async (context: Parameters<typeof runtime.comfyui>[0]) => { prepareComfyOutputCounts(context.step); return validateComfyOutputCounts(context.step, await runtime.comfyui(context)); },
    "core.http_request": runtime.thirdPartyRequest ?? executeThirdPartyJsonRequest,
    "core.mcp_tool": (context: Parameters<typeof runtime.comfyui>[0]) => runMcpToolStep(context, runtime.mcpConnection ?? { connection: () => { throw new Error("MCP 运行期未配置服务注册表"); } }),
    "core.tela": runtime.tela ?? (async () => { throw new Error("Tela 运行期未配置服务"); }),
    "core.condition": runtime.condition,
    "core.manual": async (context: Parameters<typeof runtime.comfyui>[0]) => {
      const inputs = resolveStepInputs(context.step, context.inputValues, context.stepValues);
      return Object.fromEntries((context.step.outputs ?? []).map((output) => [output.key, toJsonValue(inputs[output.key] ?? null)]));
    },
    "comfyui.commerce_pack": (context: Parameters<typeof runtime.comfyui>[0]) => runCommercePackStep(context, (next) => runtime.comfyui(next)),
    "comfyui.long_text_video": (context: Parameters<typeof runtime.comfyui>[0]) => runLongTextVideoStep(context, (next) => runtime.comfyui(next)),
    "media.video_concat": runVideoConcatStep,
    "comfyui.h3_long_video": (context: Parameters<typeof runtime.comfyui>[0]) => runtime.comfyui(context, async ({ graph, workflow, baseUrl, timeoutMs, request }) => ({ outputs: await runH3SceneAdapter(context.step, graph, workflow, context.inputValues, context.stepValues, baseUrl, timeoutMs, context.signal, request) })),
    "comfyui.h3_talking_video": (context: Parameters<typeof runtime.comfyui>[0]) => runtime.comfyui(context, async ({ timeoutMs, request }) => ({ outputs: await runH3TalkingSceneAdapter(context.step, context.inputValues, context.stepValues, timeoutMs, context.signal, request) })),
  };
  return builtinCapabilities.map((definition) => ({ definition: { ...definition, dependencyMode: ["comfyui.commerce_pack", "comfyui.long_text_video"].includes(definition.id) ? "all-prior" : "declared" }, ...(definition.id === "core.comfyui" ? { validate: prepareComfyOutputCounts } : {}), ...(definition.id === "core.http_request" ? { validate: validateThirdPartyRequestStep } : {}), ...(definition.id === "core.mcp_tool" ? { validate: validateMcpToolStep } : {}), ...(definition.id === "core.tela" ? { validate: validateTelaStep } : {}), execute: implementations[definition.id as keyof typeof implementations] }));
};
export default factory;
