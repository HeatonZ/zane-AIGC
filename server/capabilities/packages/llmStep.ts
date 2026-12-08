import type { CapabilityFactory } from "../package.js";
import { emptyDirectLlmTarget, normalizeDirectLlmModel } from "../../domain/directLlm.js";
import { isRuntimeMediaValue } from "../../runtimeValue.js";
import { resolveWorkflowReference, splitWorkflowReference } from "../../domain/workflowValues.js";
import type { JsonValue } from "../../domain/types.js";
import type { RunStep } from "../../domain/types.js";
import { parseLlmRetries } from "../../execution/llmStep.js";

/** 技能文本：把若干引用（input.<key> / step.<id>.outputs.<key>，可带 JSON 路径）解析成系统指令正文。
 *
 *  典型来源是 core.code 用 fileAccess 读出的 SKILL.md 正文，或本步骤的文本输入。
 *  刻意不做任何内容加工：不剥 frontmatter、不裁剪、不改写——技能正文是用户资产，要改动请在
 *  core.code 里显式做。引用不存在或指向媒体时明确失败，不静默发一段空系统指令。
 *  多个引用用换行或逗号分隔，按填写顺序拼接，引用之间空一行。 */
function skillReferenceParts(reference: unknown) {
  const text = typeof reference === "string" ? reference.trim() : "";
  return text ? text.split(/[\n,]/).map((item) => item.trim()).filter(Boolean) : [];
}

function resolveSkillText(
  stepName: string,
  reference: string,
  inputs: Record<string, JsonValue>,
  stepValues: Map<string, Record<string, JsonValue>>,
) {
  return skillReferenceParts(reference).map((part) => {
    let value: JsonValue | undefined;
    try {
      value = resolveWorkflowReference(part, inputs, stepValues) as JsonValue | undefined;
    } catch (error) {
      throw new Error(`${stepName} 的技能文本引用无效（${part}）：${error instanceof Error ? error.message : String(error)}`);
    }
    if (value === undefined || value === null) throw new Error(`${stepName} 的技能文本引用没有值：${part}；请检查上游步骤是否已执行或该字段是否为空`);
    if (isRuntimeMediaValue(value)) throw new Error(`${stepName} 的技能文本引用指向媒体，不能作为系统指令：${part}`);
    if (typeof value === "string") return value;
    if (Array.isArray(value) && value.every((item) => typeof item === "string")) return value.join("\n\n");
    return JSON.stringify(value);
  }).join("\n\n");
}

/** 草稿校验/发布预检只检查引用语法：引用的目标是否存在要等执行期才有上下文，
 *  但「写成 foo.bar 这种永远解析不了的字符串」应当在这里就失败，而不是等付费调用前才报错。 */
function validateSkillRef(step: RunStep) {
  for (const part of skillReferenceParts(step.capabilityConfig?.skillRef)) {
    if (!splitWorkflowReference(part)) throw new Error(`技能文本引用无效：${part}；应填写 input.<本步骤输入key> 或 step.<步骤id>.outputs.<输出key>`);
  }
}

/** General large-model call step: an independent system prompt plus multi-image input,
 *  returning either a raw text reply or the declared structured JSON outputs.
 *
 *  It reuses the proven attachment construction (image compression, inline-media budget,
 *  cancellation, JSON contract) instead of duplicating it, so the only additions are the
 *  system-role message, the raw-text output mode and a text reference that lets a skill body
 *  (for example a SKILL.md read by core.code) act as the system instruction.
 *
 *  The worker POSTs the selected registry provider itself, over that provider's protocol. */
const factory: CapabilityFactory = (runtime) => ({
  definition: {
    id: "core.llm", version: "1",
    usage: { whenToUse: "需要独立 system 指令（例如把某个 PE/增强器的系统提示词直接交给大模型）、需要把一段技能文本（例如 core.code 读出的 SKILL.md 正文或场景文本输入）作为系统指令传入、并可能同时传入多张参考图的大模型调用；输出可选原始文本或按声明端口返回结构化 JSON。只做一次模型调用，不生成媒体；图像生成仍用 core.comfyui。" },
    label: "大模型调用", category: "模型",
    description: "调用大模型，把「系统指令」作为独立 system 消息、把「提示词模板 + 步骤输入」作为 user 消息发送；声明为 image_list/video_list 的输入会作为多模态附件一并发送，使用有界抽帧、压缩与内联大小预算。系统指令可来自 capabilityConfig.systemPrompt 和 capabilityConfig.skillRef 引用的技能文本，按固定文本在前、技能文本在后拼接；技能文本按引用原样读取，不剥 frontmatter、不裁剪、不改写，引用无效或指向媒体时明确失败。输出模式支持严格 JSON 与原文 text。请求使用「集成连接 → 直连模型提供商」注册表中的 providerId 和可选 model，按 OpenAI Chat 或 Anthropic 协议直接请求。密钥优先使用 SQLite 中的已保存密钥，读接口只返回掩码；密钥不进入场景配置、运行记录、发布快照、日志或导出。直连允许本机/内网地址。请求可能计费且不自动重试；配置、校验、预检与查询模型不调用模型。",
    dependencyMode: "declared", legacy: { kind: "capability" },
    inputs: [], outputs: [],
    config: [
      { key: "systemPrompt", label: "系统指令（system）", type: "textarea", description: "作为独立 system 消息发送，用于承载角色设定、输出规范等长期约束（例如从旧 PE 节点迁移过来的系统提示词）。留空则不发送 system 消息。与「提示词模板」分开：系统指令放这里，本次任务的具体要求放提示词模板。Anthropic 协议下它作为顶层 system 字段发送（不是 messages 条目）。" },
      { key: "skillRef", label: "技能文本引用（可选）", type: "reference", placeholder: "例如 step.load_skill.outputs.text", description: "把一段已有文本作为系统指令正文，最典型的用法是用 core.code 的 fileAccess 读出 SKILL.md 等技能文件、再在这里引用它的 text 输出；也可以引用本步骤的文本输入。写法与提示词模板里的引用一致：input.<本步骤输入key>、step.<步骤id>.outputs.<输出key>，可带 JSON 路径（如 [0].text）；多个引用用换行或逗号分隔，按填写顺序用空行拼接。内容原样发送：不剥 frontmatter、不裁剪、不改写，需要处理请在 core.code 里先做。引用不存在或指向媒体时在发出请求前明确失败；解析结果为空时继续执行，但会在步骤警告里记录，避免悄悄丢掉技能正文。与上面的固定系统指令同时填写时，固定文本在前、技能文本在后。" },
      { key: "outputMode", label: "输出模式", type: "select", defaultValue: "json", options: ["json", "text"], description: "json：要求模型只返回一个 JSON 对象，字段与下方输出端口一一对应，缺失或多余字段都判为失败。text：把模型回复原文作为唯一 text 输出返回，适合「提示词正文」这类不需要结构化的场景；此时必须只声明一个 text 输出端口。" },
      { key: "retries", label: "重试次数", type: "number", defaultValue: 0, description: "临时失败后的额外请求次数，0–2 的整数，默认 0。仅重试 HTTP 408/429/500/502/503/504/524，以及 text 模式返回空白文本；鉴权、其他 4xx、网络故障、超时与 JSON 输出解析失败不重试。524 是边缘节点等待源站超时，重发可能取回结果，也可能重复生成并重复计费。重试共用本步骤超时预算。" },
      { key: "providerId", label: "直连提供商", type: "text", placeholder: "留空则用保留的默认提供商", description: "填写 list_direct_llm_providers 返回的 providerId（稳定 ID）。留空表示保留的默认提供商：1.5.39 单例或环境默认值 ZANE_DIRECT_LLM_BASE_URL/ZANE_DIRECT_LLM_API_KEY_ENV/ZANE_DIRECT_LLM_MODEL。" },
      { key: "model", label: "直连模型（可选）", type: "text", placeholder: "留空则用提供商的第一个模型", description: "覆盖该提供商的模型名；留空时用提供商 models 列表的第一个。提供商没有模型且这里也为空时，执行前明确失败，不会猜一个默认模型。" },
    ],
    editor: { inputs: "ports", outputs: "ports", editablePorts: true, editableInputs: true, editableOutputs: true, prompt: true },
    result: { renderer: "auto" },
  },
  validate(step) {
    validateSkillRef(step);
    parseLlmRetries(step.capabilityConfig?.retries);
  },
  async execute(context) {
    const raw = context.step.capabilityConfig?.outputMode;
    const outputMode = raw === "text" ? "text" as const : "json" as const;
    const rawSystem = context.step.capabilityConfig?.systemPrompt;
    // 原样保留固定文本（只判断是否空白），避免给历史快照带来首尾空白的差异。
    const fixedSystem = typeof rawSystem === "string" && rawSystem.trim() ? rawSystem : "";
    const rawSkill = context.step.capabilityConfig?.skillRef;
    const skillReference = typeof rawSkill === "string" ? rawSkill.trim() : "";
    // 技能文本与固定系统指令合成同一条 system 消息：固定文本在前，技能正文在后。
    // 两者都为空时不发送 system 消息，请求体与历史行为逐字节一致。
    const skillText = skillReference ? resolveSkillText(context.step.name, skillReference, context.inputValues, context.stepValues) : "";
    // 技能正文解析成空文本多半是上游漏了内容：继续执行，但留下可核对的警告，
    // 不让「系统指令实际是空的」这件事静默通过。
    if (skillReference && !skillText.trim()) {
      await context.warn?.(`${context.step.name} 的技能文本引用解析结果为空，本次请求没有携带技能正文：${skillReference}`);
    }
    const systemPrompt = [fixedSystem, skillText].filter((part) => part.trim()).join("\n\n") || undefined;
    const rawProvider = context.step.capabilityConfig?.providerId;
    const providerId = typeof rawProvider === "string" && rawProvider.trim() ? rawProvider.trim() : undefined;
    const rawModel = context.step.capabilityConfig?.model;
    // 步骤里的模型名按同一口径归一化；无效值在发出任何请求之前就失败。
    const model = typeof rawModel === "string" && rawModel.trim() ? normalizeDirectLlmModel(rawModel) : undefined;
    const retries = parseLlmRetries(context.step.capabilityConfig?.retries);
    return runtime.llm(context, { systemPrompt, outputMode, retries, warn: context.warn, direct: runtime.directLlm?.({ providerId, model }) ?? emptyDirectLlmTarget() });
  },
});
export default factory;
