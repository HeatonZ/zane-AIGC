import type { DirectLlmTarget } from "../domain/directLlm.js";
import type { JsonValue, RunStep, SavedSettings } from "../domain/types.js";
import { canonicalWorkflowType, parseWorkflowLiteral, resolvePromptTemplate, resolveWorkflowValue, toJsonValue, workflowMediaValueKind, workflowReferenceRoot } from "../domain/workflowValues.js";
import { createRuntimeMediaValue, mediaKindFromWorkflowType } from "../runtimeValue.js";
import { workflowTimeoutLabel, workflowTimeoutMs } from "../config.js";
import { cancellationError, throwIfAborted } from "./cancellation.js";
import { DirectLlmHttpError, requestDirectLlmCompletion } from "./directLlmRequest.js";
import { messageContent, type LlmMessage } from "./llmMessage.js";
import { parseLlmJson, parseLlmOutput } from "./llmOutput.js";

class EmptyTextOutputError extends Error {
  constructor() {
    super("大模型返回空文本");
    this.name = "EmptyTextOutputError";
  }
}

export interface LlmStepOptions {
  systemPrompt?: string;
  outputMode?: "json" | "text";
  direct?: DirectLlmTarget;
  captureRawReply?: boolean;
  retries?: number;
  warn?: (message: string) => Promise<void> | void;
}

export function parseLlmRetries(value: unknown): number {
  if (value === undefined) return 0;
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0 || value > 2) {
    throw new Error("重试次数必须是 0 到 2 的整数");
  }
  return value;
}

function validateDirectTarget(direct: DirectLlmTarget, stepName: string) {
  if (!direct.enabled) throw new Error(`${stepName} 的直连模型提供商未启用；请在「集成连接 → 直连模型提供商」启用该提供商并填写服务地址与 API 密钥`);
  if (!direct.baseUrl) throw new Error(`${stepName} 的直连模型提供商未配置服务地址`);
  if (!direct.apiKey && (!direct.apiKeyEnv || !process.env[direct.apiKeyEnv])) {
    const source = direct.apiKeyEnv ? `环境变量 ${direct.apiKeyEnv}` : "明文密钥或环境变量";
    throw new Error(`${stepName} 的直连模型提供商未配置 API 密钥（缺少${source}）`);
  }
  if (!direct.model) throw new Error(`${stepName} 的直连模型提供商未配置模型名；请在提供商里填写模型，或在步骤里选择模型`);
  return direct;
}

function coerceLlmOutput(value: unknown, type: string, label = "大模型"): JsonValue {
  if (type === "text") return typeof value === "string" ? value : JSON.stringify(value) ?? String(value);
  if (type === "number") {
    const parsed = typeof value === "number" ? value : typeof value === "string" && value.trim() ? Number(value) : NaN;
    if (!Number.isFinite(parsed)) throw new Error(`${label} 输出不是有效数字`);
    return parsed;
  }
  if (type === "boolean") {
    if (typeof value === "boolean") return value;
    if (typeof value === "string" && /^(true|false)$/i.test(value.trim())) return value.trim().toLowerCase() === "true";
    throw new Error(`${label} 输出不是有效布尔值`);
  }
  if (type === "json") return toJsonValue(typeof value === "string" ? parseLlmJson(value) : value);
  const mediaKind = mediaKindFromWorkflowType(type);
  return mediaKind ? createRuntimeMediaValue(mediaKind, value) : toJsonValue(value);
}

export async function runLlmStep(
  step: RunStep,
  inputs: Record<string, JsonValue>,
  stepValues: Map<string, Record<string, JsonValue>>,
  types: Map<string, string>,
  settings: SavedSettings,
  signal?: AbortSignal,
  captureAgentPrompt?: (prompt: string) => Promise<void>,
  captureAgentResponse?: (response: string) => Promise<void>,
  options: LlmStepOptions = {},
) {
  throwIfAborted(signal);
  const direct = validateDirectTarget(options.direct ?? { enabled: false, providerId: "", protocol: "openai-chat", baseUrl: "", apiKey: "", apiKeyEnv: "", model: "" }, step.name);
  const retries = parseLlmRetries(options.retries);
  const outputs = step.outputs ?? [];
  if (!outputs.length) throw new Error(`${step.name} 至少需要定义一个步骤输出`);
  const outputKeys = outputs.map((item) => item.key.trim());
  if (outputKeys.some((key) => !/^[a-zA-Z0-9_]+$/.test(key))) throw new Error(`${step.name} 的输出 key 无效`);
  if (new Set(outputKeys).size !== outputKeys.length) throw new Error(`${step.name} 的输出 key 不能重复`);
  const textMode = options.outputMode === "text";
  if (textMode && (outputs.length !== 1 || canonicalWorkflowType(outputs[0]!.type) !== "text")) throw new Error(`${step.name} 的纯文本输出模式只支持恰好一个 text 输出`);
  const promptTypes = new Map(types);
  for (const input of step.inputs ?? []) if (input.valueSource !== "literal" && input.referenceType && input.sourceRef) promptTypes.set(input.sourceRef, input.referenceType);
  const templatePrompt = resolvePromptTemplate(step.promptTemplate ?? "", inputs, stepValues, promptTypes);
  const stepInputLines = (step.inputs ?? []).flatMap((input) => {
    const type = input.valueSource === "literal" ? input.literalType ?? "text" : types.get(workflowReferenceRoot(input.sourceRef ?? ""));
    const rawValue = input.valueSource === "literal" ? parseWorkflowLiteral(input.literalValue, type, input.label ?? input.key) : resolveWorkflowValue(input, inputs, stepValues);
    if (mediaKindFromWorkflowType(type) || rawValue === undefined || workflowMediaValueKind(rawValue, input.referenceType ?? type)) return [];
    return [`${input.label?.trim() || input.key}: ${typeof rawValue === "string" ? rawValue : JSON.stringify(rawValue) ?? String(rawValue)}`];
  });
  const prompt = stepInputLines.length ? `${templatePrompt}\n\n步骤输入：\n${stepInputLines.join("\n")}` : templatePrompt;
  if (!prompt.trim()) throw new Error(`${step.name} 的提示词为空`);
  const outputInstructions = outputs.map((item, index) => `${index + 1}. ${item.key}（${item.label ?? item.key}，类型：${item.type}）${item.description?.trim() ? `；说明：${item.description.trim()}` : ""}`).join("\n");
  const executionPrompt = textMode ? prompt : `${prompt}\n\n输出要求：\n只输出一个 JSON 对象，不要使用 Markdown 代码围栏，不要附加说明。\n对象必须包含以下字段，字段名必须完全一致：\n${outputInstructions}\n不得输出未声明的字段。`;
  await captureAgentPrompt?.(executionPrompt);
  const content = await messageContent(step, inputs, stepValues, types, executionPrompt, settings, signal, "大模型");
  const messages: LlmMessage[] = [
    ...(options.systemPrompt?.trim() ? [{ role: "system" as const, content: options.systemPrompt.trim() }] : []),
    { role: "user" as const, content },
  ];
  const timeoutMs = workflowTimeoutMs(settings.workflowTimeoutMinutes);
  const deadline = Date.now() + timeoutMs;
  let rawResponse = "";
  for (let attempt = 0; ; attempt += 1) {
    try {
      const remainingMs = deadline - Date.now();
      if (remainingMs <= 0) throw new Error(`直连模型提供商请求超时（单步上限 ${workflowTimeoutLabel(timeoutMs / 60 / 1000)}）`);
      rawResponse = await requestDirectLlmCompletion(direct, messages, remainingMs, signal);
      if (textMode && !rawResponse.trim()) throw new EmptyTextOutputError();
      break;
    } catch (error) {
      if (signal?.aborted) throw cancellationError();
      const emptyText = error instanceof EmptyTextOutputError;
      const httpRetryable = error instanceof DirectLlmHttpError && error.retryable;
      if ((!emptyText && !httpRetryable) || attempt >= retries) throw error;
      const delayMs = 250 * (2 ** attempt);
      const remainingMs = deadline - Date.now();
      if (remainingMs <= delayMs) throw error;
      const reason = emptyText ? "大模型返回空文本" : `HTTP ${(error as DirectLlmHttpError).status}`;
      await options.warn?.(`${step.name} 第${attempt + 1}次请求失败（${reason}），${delayMs} 毫秒后重试第${attempt + 2}次；将再次调用模型并可能再次计费`);
      await delayWithAbort(delayMs, signal);
    }
  }
  try {
    if (textMode) {
      const values = { [outputKeys[0]!]: rawResponse };
      return options.captureRawReply ? { raw: rawResponse, outputs: values } : values;
    }
    const result = parseLlmOutput(rawResponse, outputKeys, "大模型").value;
    const values = Object.fromEntries(outputs.map((item) => {
      const value = result[item.key];
      if (value === undefined) throw new Error(`大模型输出缺少字段：${item.key}`);
      return [item.key, coerceLlmOutput(value, item.type)];
    }));
    return options.captureRawReply ? { raw: rawResponse, outputs: values } : values;
  } catch (error) {
    try { await captureAgentResponse?.(rawResponse); } catch { /* response capture is best effort */ }
    throw error;
  }
}

export { coerceLlmOutput };

function delayWithAbort(delayMs: number, signal?: AbortSignal): Promise<void> {
  throwIfAborted(signal);
  return new Promise((resolve, reject) => {
    const finish = () => {
      clearTimeout(timer);
      signal?.removeEventListener("abort", abort);
    };
    const timer = setTimeout(() => {
      finish();
      resolve();
    }, delayMs);
    const abort = () => {
      finish();
      reject(cancellationError());
    };
    signal?.addEventListener("abort", abort, { once: true });
  });
}
