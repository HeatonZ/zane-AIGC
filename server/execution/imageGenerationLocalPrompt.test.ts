import assert from "node:assert/strict";
import test from "node:test";
import { readFile } from "node:fs/promises";
import path from "node:path";
import sharp from "sharp";
import { HttpError } from "../errors.js";
import type { JsonValue, RunWorkflowDefinition, RunStep } from "../domain/types.js";
import { loadCapabilityPackages } from "../capabilities/loadPackages.js";
import { runLlmStep } from "./llmStep.js";
import { harness, id } from "../testing/testSupport.js";

type ImageSceneFixture = {
  scene: { id: string };
  workflow: RunWorkflowDefinition;
};

async function readImageScene(): Promise<ImageSceneFixture> {
  const source = await readFile(path.resolve("examples/scenes/image-generation.json"), "utf8");
  return JSON.parse(source) as ImageSceneFixture;
}

function genericWorkflow(source: RunWorkflowDefinition): RunWorkflowDefinition {
  return structuredClone(source);
}

test("生图工作流在 GPT 成功、本地选择和明确回退时正确路由本地提示词技能", async t => {
  const scene = await readImageScene();
  const workflow = genericWorkflow(scene.workflow);
  const calls: Array<{ id: string; inputs: Record<string, unknown> }> = [];
  let gptFails = false;
  const h = await harness(t, { executor: { kind: "image_fixture", async execute({ step, inputValues }): Promise<Record<string, JsonValue>> {
    calls.push({ id: step.id, inputs: inputValues });
    if (step.id === "gpt_generate" && gptFails) throw new HttpError(502, "测试用的明确 GPT 失败", "THIRD_PARTY_HTTP_ERROR");
    if (step.id === "load_local_prompt_skill") return { text: "H3 Image 提示词技能" };
    if (step.id === "local_prompt") return { prompt: "H3 改写后的提示词" };
    if (step.id === "local_image") return { result: ["local.png"] };
    if (step.id === "gpt_generate") return { images: ["gpt.png"] };
    if (step.id === "result") return { images: inputValues.edited ?? inputValues.generated ?? inputValues.local ?? [] };
    return {};
  } } });
  workflow.steps = workflow.steps.map((step: RunStep) => ({ ...step, kind: "image_fixture", capabilityId: undefined, capabilityVersion: undefined }));
  await h.service.start();

  const submit = async (runName: string, inputValues: Record<string, unknown>, expectCalls: string[], failGpt = false) => {
    gptFails = failGpt;
    calls.length = 0;
    await h.service.submit({ runId: id(runName), workflow: structuredClone(workflow), inputValues });
    const completed = await h.service.wait(h.settings.projectDirectory, id(runName));
    assert.equal(completed.status, "completed", completed.error);
    assert.deepEqual(calls.map(call => call.id), expectCalls);
    return calls;
  };
  const input = { provider: "local", prompt: "角色坐在雨后的车站", images: [], mp: "1", ratio: "1:1 (Square)", model: "gpt-image-2.6-sunburst" };
  const gpt = await submit("image-prompt-gpt", { ...input, provider: "auto" }, ["gpt_generate", "result"]);
  assert.equal(gpt.some(call => call.id === "local_prompt"), false);
  await submit("image-prompt-local", input, ["load_local_prompt_skill", "local_size", "local_prompt", "local_image", "result"]);
  const large = await submit("image-prompt-large", { ...input, provider: "gpt", mp: "2" }, ["load_local_prompt_skill", "local_size", "local_prompt", "local_image", "result"]);
  assert.equal(large.some(call => call.id.startsWith("gpt_")), false);
  await submit("image-prompt-fallback", { ...input, provider: "auto" }, ["gpt_generate", "load_local_prompt_skill", "local_size", "local_prompt", "local_image", "result"], true);
});

test("本地提示词技能或 core.llm 失败时，Tela 不会收到原始提示词", async t => {
  const scene = await readImageScene();
  const workflow = genericWorkflow(scene.workflow);
  const calls: string[] = [];
  const h = await harness(t, { executor: { kind: "image_fixture", async execute({ step }) {
    calls.push(step.id);
    if (step.id === "load_local_prompt_skill") throw new Error("技能文件不存在");
    if (step.id === "local_prompt") throw new Error("LLM 提示词生成失败");
    if (step.id === "local_image") throw new Error("Tela 不应执行");
    return {};
  } } });
  workflow.steps = workflow.steps.map((step: RunStep) => ({ ...step, kind: "image_fixture", capabilityId: undefined, capabilityVersion: undefined }));
  await h.service.start();
  await h.service.submit({ runId: id("image-prompt-failure"), workflow, inputValues: { provider: "local", prompt: "私密原始提示词", images: [], mp: "1", ratio: "1:1 (Square)", model: "gpt-image-2.6-sunburst" } });
  const failed = await h.service.wait(h.settings.projectDirectory, id("image-prompt-failure"));
  assert.equal(failed.status, "failed");
  assert.equal(calls.includes("local_image"), false);
});

test("发布配置让 GPT fallback、图片附件与 Tela 都使用本地 H3 改写提示词", async () => {
  const { workflow } = await readImageScene();
  const steps = workflow.steps as unknown as Array<Record<string, unknown>>;
  const byId = new Map(steps.map(step => [step.id as string, step]));
  const skill = byId.get("load_local_prompt_skill")!;
  const prompt = byId.get("local_prompt")!;
  const tela = byId.get("local_image")!;
  assert.equal((skill.capabilityConfig as Record<string, unknown>).fileAccess && ((skill.capabilityConfig as Record<string, Record<string, unknown>>).fileAccess.enabled), true);
  assert.equal((prompt.capabilityConfig as Record<string, unknown>).model, "group/my-chat");
  assert.equal((prompt.capabilityConfig as Record<string, unknown>).skillRef, "step.load_local_prompt_skill.outputs.text");
  assert.equal(((prompt.inputs as Array<Record<string, unknown>>).find(input => input.key === "images")?.referenceType), "image_list");
  assert.deepEqual(steps.filter(step => step.id === "gpt_edit" || step.id === "gpt_generate").map(step => (step.fallback as Record<string, unknown>).stepId), ["load_local_prompt_skill", "load_local_prompt_skill"]);
  assert.equal((tela.inputs as Array<Record<string, unknown>>).find(input => input.key === "prompt")?.sourceRef, "step.local_prompt.outputs.prompt");
});

test("core.llm 运行级闭环：H3 技能进入 system 消息，参考图按原始顺序进入 user 消息", async t => {
  const scene = await readImageScene();
  const definition = genericWorkflow(scene.workflow);
  definition.steps = definition.steps.filter(step => step.id !== "local_image" && step.id !== "result");
  definition.outputs = [{ key: "prompt", label: "改写提示词", type: "text", sourceRef: "step.local_prompt.outputs.prompt" }];
  const executors = await loadCapabilityPackages({
    llm: (context, options) => runLlmStep(context.step, context.inputValues, context.stepValues, context.types, context.settings, context.signal, context.captureAgentPrompt, context.captureAgentResponse, options),
    directLlm: selection => ({ providerId: selection.providerId ?? "fixture", enabled: true, protocol: "openai-chat", baseUrl: "http://127.0.0.1:1/v1", model: selection.model ?? "fixture", apiKey: "fixture-key", apiKeyEnv: "" }),
    async condition() { return { result: true }; },
    async comfyui() { throw new Error("本测试不调用 ComfyUI"); },
  });
  const h = await harness(t, { executors, getLocalExportRoot: () => path.resolve("skills/..") });
  const skillPath = path.resolve("skills/h3-image-prompt/SKILL.md");
  const skillBody = await readFile(skillPath, "utf8");
  const referencePaths = ["reference-1.png", "reference-2.png"].map(name => path.join(h.root, name));
  await Promise.all(referencePaths.map((filename, index) => sharp({ create: { width: index + 1, height: 1, channels: 3, background: { r: index * 80, g: 10, b: 20 } } }).png().toFile(filename)));
  const runId = id("image-prompt-llm-attachments");
  const originalFetch = globalThis.fetch;
  let requestBody: Record<string, unknown> | undefined;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    assert.equal(String(input), "http://127.0.0.1:1/v1/chat/completions");
    requestBody = JSON.parse(String(init?.body)) as Record<string, unknown>;
    return Response.json({ choices: [{ message: { content: "完整的 H3 图片提示词" } }] });
  }) as typeof fetch;
  try {
    await h.service.start();
    await h.service.submit({ runId, workflow: definition, inputValues: { provider: "local", prompt: "穿红衣服的女孩站在上海外滩", images: referencePaths, mp: "1", ratio: "1:1 (Square)", model: "gpt-image-2.6-sunburst" } });
    const completed = await h.service.wait(h.settings.projectDirectory, runId);
    assert.equal(completed.status, "completed", completed.error);
    assert.equal(completed.outputs[0]?.value, "完整的 H3 图片提示词");
    const messages = requestBody?.messages as Array<{ role: string; content: string | Array<{ type: string; text?: string; image_url?: { url: string } }> }>;
    assert.equal(messages[0]?.role, "system");
    assert.equal(messages[0]?.content, skillBody.trim());
    const parts = messages[1]!.content as Array<{ type: string; text?: string; image_url?: { url: string } }>;
    assert.match(parts[0]?.text ?? "", /穿红衣服的女孩/);
    const images = parts.filter(part => part.type === "image_url");
    assert.equal(images.length, 2);
    assert.deepEqual(images.map(part => Buffer.from((part.image_url?.url ?? "").split(",")[1] ?? "", "base64").length), await Promise.all(referencePaths.map(async filename => (await readFile(filename)).length)));
  } finally {
    globalThis.fetch = originalFetch;
  }
});
