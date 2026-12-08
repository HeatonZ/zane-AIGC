import assert from "node:assert/strict";
import test from "node:test";
import { createServer } from "node:http";
import { mkdir, readFile, readdir, writeFile } from "node:fs/promises";
import type { AddressInfo } from "node:net";
import path from "node:path";
import sharp from "sharp";
import { createRuntimeMediaValue } from "../runtimeValue.js";
import { temporaryDirectory, workflow, submission, id } from "../testing/testSupport.js";
import { productionHarness } from "../testing/productionSupport.js";
import { fakeMcpServer } from "../testing/mcpSupport.js";
import type { JsonValue } from "../domain/types.js";
import { HttpError } from "../errors.js";
import { runMcpToolStep, validateMcpToolStep } from "./mcpStep.js";
import type { StepExecutionContext } from "./workflowExecutor.js";

async function png(): Promise<Buffer> {
  return sharp({ create: { width: 4, height: 4, channels: 3, background: { r: 10, g: 20, b: 30 } } }).png().toBuffer();
}

async function imageSource(t: Parameters<typeof temporaryDirectory>[0], images: Record<string, Buffer>): Promise<string> {
  const server = createServer((req, res) => {
    const image = images[req.url ?? ""];
    if (!image) { res.writeHead(404); res.end(); return; }
    res.writeHead(200, { "Content-Type": "image/png" });
    res.end(image);
  });
  server.listen(0, "127.0.0.1");
  await new Promise<void>(resolve => server.once("listening", resolve));
  t.after(() => new Promise<void>(resolve => { server.close(() => resolve()); server.closeAllConnections(); }));
  return `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
}

async function context(t: Parameters<typeof temporaryDirectory>[0], step: Record<string, unknown>, inputValues: Record<string, JsonValue> = {}, signal?: AbortSignal, warnings: string[] = []) {
  const root = await temporaryDirectory(t);
  const directory = path.join(root, "run-1");
  await mkdir(path.join(directory, "outputs", "media"), { recursive: true });
  await mkdir(path.join(directory, "inputs"), { recursive: true });
  const ctx: StepExecutionContext = {
    runId: "run-1",
    artifacts: { directory, inputs: path.join(directory, "inputs"), workflow: path.join(directory, "workflow.json"), runtime: path.join(directory, "runtime.json"), output: path.join(directory, "outputs", "result.json") },
    step: step as unknown as StepExecutionContext["step"],
    inputValues,
    runInputValues: inputValues,
    stepValues: new Map(),
    types: new Map(),
    settings: { projectDirectory: root, comfyuiBaseUrl: "", workflowTimeoutMinutes: 5 },
    inputFields: [],
    signal: signal ?? new AbortController().signal,
    warn: async (message: string) => { warnings.push(message); },
  };
  return { ctx, directory };
}

const step = (config: Record<string, unknown>) => ({ id: "mcp-step", name: "MCP 生图", kind: "capability", capabilityId: "core.mcp_tool", capabilityConfig: config, inputs: [], outputs: [{ key: "images", type: "image_list" }] });
const runtime = (url: string) => ({ connection: () => ({ serverId: "magpie-image", url, token: "", enabled: true, tools: ["generate_image", "generation_result"] }) });

test("MCP 步骤配置：缺少服务或工具在访问网络前失败，路径与映射语法就地校验", () => {
  for (const config of [{}, { connectionId: "s" }, { toolName: "t" }, { connectionId: "s", toolName: "t", referenceImages: [{ inputKey: "bad-key", argument: "a" }] }, { connectionId: "s", toolName: "t", imagePaths: [""] }, { connectionId: "s", toolName: "t", pollIntervalSeconds: 0 }]) {
    assert.throws(() => validateMcpToolStep(step(config) as never), (error: HttpError) => error.status === 400);
  }
  assert.doesNotThrow(() => validateMcpToolStep(step({ connectionId: "s", toolName: "t" }) as never));
});

test("MCP 步骤：generate_video 明确失败，因为通用执行器尚未归档视频结果", async t => {
  const fake = await fakeMcpServer(t, { call: () => ({ content: [{ type: "text", text: "should not run" }] }) });
  const { ctx } = await context(t, step({ connectionId: "magpie-image", toolName: "generate_video" }));
  await assert.rejects(() => runMcpToolStep(ctx, runtime(fake.url)), { code: "MCP_VIDEO_UNSUPPORTED" });
  assert.equal(fake.calls, 0);
});

test("MCP 步骤：arguments 模板、嵌入文本与参考图 data URL 映射", async t => {
  const image = await png();
  let seen: Record<string, unknown> = {};
  const fake = await fakeMcpServer(t, { call: (name, args) => { seen = { name, args }; return { content: [{ type: "text", text: "已提交" }], structuredContent: { ok: true } }; } });
  const { ctx, directory } = await context(t, step({
    connectionId: "magpie-image", toolName: "generate_image",
    arguments: { prompt: "{{prompt}}", n: "{{count}}", note: "风格：{{style}}" },
    referenceImages: [{ inputKey: "reference", argument: "reference_images", mode: "data_url" }],
  }), { prompt: "一只猫", count: 2, style: "写实" });
  const file = path.join(directory, "outputs", "media", "ref.png");
  await writeFile(file, image);
  ctx.inputValues = { ...ctx.inputValues, reference: createRuntimeMediaValue("image", [{ path: file }]) };
  const outputs = await runMcpToolStep(ctx, runtime(fake.url));
  assert.equal(seen.name, "generate_image");
  const args = seen.args as Record<string, unknown>;
  assert.equal(args.prompt, "一只猫");
  assert.equal(args.n, 2, "独占占位符保留数字类型");
  assert.equal(args.note, "风格：写实");
  const references = args.reference_images as string[];
  assert.equal(references.length, 1);
  assert.match(references[0]!, /^data:image\/png;base64,/);
  assert.deepEqual(outputs.result, { ok: true });
  assert.equal(outputs.text, "已提交");
  assert.equal(fake.calls, 1);
});

test("MCP 步骤：工具参数模板可读取声明输入绑定的前序步骤输出", async t => {
  let seen: Record<string, unknown> = {};
  const fake = await fakeMcpServer(t, { call: (name, args) => { seen = { name, args }; return { content: [{ type: "text", text: "已提交" }] }; } });
  const { ctx } = await context(t, step({
    connectionId: "magpie-image", toolName: "generate_image",
    arguments: { size: "{{size}}" },
  }));
  ctx.step.inputs = [{ key: "size", sourceRef: "step.gpt_size.outputs.size" }];
  ctx.stepValues.set("gpt_size", { size: "1920x1088" });

  await runMcpToolStep(ctx, runtime(fake.url));

  assert.equal(seen.name, "generate_image");
  assert.deepEqual(seen.args, { size: "1920x1088" });
});

test("MCP 步骤：声明输入不会把可直接发送的媒体引用带入工具参数", async t => {
  const fake = await fakeMcpServer(t, { call: () => ({ content: [{ type: "text", text: "已提交" }] }) });
  const { ctx, directory } = await context(t, step({
    connectionId: "magpie-image", toolName: "generate_image",
    arguments: { image: "{{product_images}}" },
  }));
  const file = path.join(directory, "outputs", "media", "ref.png");
  await writeFile(file, await png());
  ctx.step.inputs = [{ key: "product_images", sourceRef: "input.product_images" }];
  ctx.inputValues = { product_images: createRuntimeMediaValue("image", [{ path: file }]) };

  await assert.rejects(() => runMcpToolStep(ctx, runtime(fake.url)), { code: "INVALID_MCP_STEP_INPUT" });
  assert.equal(fake.calls, 0);
});

test("MCP 步骤：图片内容块归档到本次运行并返回本运行媒体 URL", async t => {
  const image = await png();
  const fake = await fakeMcpServer(t, { call: () => ({ content: [{ type: "text", text: "done" }, { type: "image", data: image.toString("base64"), mimeType: "image/png" }] }) });
  const { ctx, directory } = await context(t, step({ connectionId: "magpie-image", toolName: "generate_image" }));
  const outputs = await runMcpToolStep(ctx, runtime(fake.url));
  const media = outputs.images as unknown as { items: Array<{ locator: { type: string; value?: string } }> };
  assert.equal(media.items.length, 1);
  assert.equal(media.items[0]!.locator.type, "url");
  assert.match(String(media.items[0]!.locator.value), /^\/api\/v1\/runs\/run-1\/media\//);
  const files = await readdir(path.join(directory, "outputs", "media"));
  assert.equal(files.length, 1);
  assert.deepEqual(await readFile(path.join(directory, "outputs", "media", files[0]!)), image);
});

test("MCP 异步（Magpie）：完成结果的内联图片与文本 URL 内容相同时只归档一次", async t => {
  const image = await png();
  const imageUrl = await imageSource(t, { "/image.png": image }) + "/image.png";
  const fake = await fakeMcpServer(t, {
    call: name => name === "generate_image"
      ? { content: [{ type: "text", text: JSON.stringify({ id: "task-duplicate-image" }) }] }
      : { content: [{ type: "image", data: image.toString("base64"), mimeType: "image/png" }, { type: "text", text: `Done: ${imageUrl}` }] },
  });
  const { ctx, directory } = await context(t, step({ connectionId: "magpie-image", toolName: "generate_image", pollIntervalSeconds: 1, imageHosts: ["127.0.0.1"] }));

  const outputs = await runMcpToolStep(ctx, runtime(fake.url));

  const media = outputs.images as unknown as { items: Array<{ locator: { type: string; value?: string } }> };
  assert.equal(media.items.length, 1, "同一张图片的内联内容和 URL 只能返回一个媒体引用");
  assert.equal(media.items[0]!.locator.type, "url");
  assert.match(String(media.items[0]!.locator.value), /^\/api\/v1\/runs\/run-1\/media\//);
  const files = await readdir(path.join(directory, "outputs", "media"));
  assert.equal(files.length, 1, "不能留下未返回的重复归档文件");
  assert.deepEqual(await readFile(path.join(directory, "outputs", "media", files[0]!)), image);
});

test("MCP 步骤：重复 resource_link 只返回一张已归档图片", async t => {
  const image = await png();
  const imageUrl = await imageSource(t, { "/image.png": image }) + "/image.png";
  const fake = await fakeMcpServer(t, { call: () => ({ content: [{ type: "resource_link", uri: imageUrl }, { type: "resource_link", uri: imageUrl }] }) });
  const { ctx, directory } = await context(t, step({ connectionId: "magpie-image", toolName: "generate_image", imageHosts: ["127.0.0.1"] }));

  const outputs = await runMcpToolStep(ctx, runtime(fake.url));

  const media = outputs.images as unknown as { items: unknown[] };
  assert.equal(media.items.length, 1);
  const files = await readdir(path.join(directory, "outputs", "media"));
  assert.equal(files.length, 1);
  assert.deepEqual(await readFile(path.join(directory, "outputs", "media", files[0]!)), image);
});

test("MCP 步骤：去重保留不同图片及其首次出现顺序", async t => {
  const first = await png();
  const second = await sharp({ create: { width: 4, height: 4, channels: 3, background: { r: 200, g: 40, b: 60 } } }).png().toBuffer();
  const base = await imageSource(t, { "/first.png": first, "/second.png": second });
  const fake = await fakeMcpServer(t, { call: () => ({
    content: [{ type: "image", data: first.toString("base64"), mimeType: "image/png" }, { type: "text", text: `Done: ${base}/second.png ${base}/first.png` }],
  }) });
  const { ctx, directory } = await context(t, step({ connectionId: "magpie-image", toolName: "generate_image", imageHosts: ["127.0.0.1"] }));

  const outputs = await runMcpToolStep(ctx, runtime(fake.url));

  const media = outputs.images as unknown as { items: Array<{ locator: { value: string } }> };
  assert.equal(media.items.length, 2);
  const archived = await Promise.all(media.items.map(item => readFile(path.join(directory, "outputs", "media", path.basename(item.locator.value)))));
  assert.deepEqual(archived, [first, second]);
  assert.equal((await readdir(path.join(directory, "outputs", "media"))).length, 2);
});

test("MCP 步骤：已有内联图片时仍拒绝未授权的结果 URL", async t => {
  const image = await png();
  const fake = await fakeMcpServer(t, { call: () => ({ content: [{ type: "image", data: image.toString("base64"), mimeType: "image/png" }, { type: "text", text: "Done: http://198.51.100.7/image.png" }] }) });
  const { ctx, directory } = await context(t, step({ connectionId: "magpie-image", toolName: "generate_image" }));

  await assert.rejects(() => runMcpToolStep(ctx, runtime(fake.url)), { code: "MCP_IMAGE_HOST_NOT_ALLOWED" });

  assert.deepEqual(await readdir(path.join(directory, "outputs", "media")), []);
});

test("MCP 步骤：重复图片去重不绕过结果总大小上限", async t => {
  const image = Buffer.concat([await png(), Buffer.alloc(17 * 1024 * 1024)]);
  const base = await imageSource(t, { "/a.png": image, "/b.png": image, "/c.png": image, "/d.png": image });
  const fake = await fakeMcpServer(t, { call: () => ({ structuredContent: { images: ["/a.png", "/b.png", "/c.png", "/d.png"].map(file => base + file) }, content: [] }) });
  const { ctx, directory } = await context(t, step({ connectionId: "magpie-image", toolName: "generate_image", imagePaths: ["images"], imageHosts: ["127.0.0.1"] }));

  await assert.rejects(() => runMcpToolStep(ctx, runtime(fake.url)), { code: "MCP_IMAGE_RESULT_INVALID" });

  assert.deepEqual(await readdir(path.join(directory, "outputs", "media")), []);
});

test("MCP 异步（Magpie）：先记任务 id 再轮询同一任务，续跑不重复生成", async t => {
  const image = await png();
  const fake = await fakeMcpServer(t, {
    call: (name, args, index) => {
      if (name === "generate_image") return { content: [{ type: "text", text: JSON.stringify({ id: "task-1", status: "queued" }) }] };
      if (name === "generation_result") {
        assert.equal(args.id, "task-1", "轮询必须使用首次提交的同一个任务 id");
        return index < 2
          ? { content: [{ type: "text", text: "still processing" }], isError: true }
          : { structuredContent: { status: "done" }, content: [{ type: "image", data: image.toString("base64"), mimeType: "image/png" }] };
      }
      return { content: [{ type: "text", text: "unexpected" }] };
    },
  });
  const { ctx } = await context(t, step({ connectionId: "magpie-image", toolName: "generate_image", pollIntervalSeconds: 1 }));
  const outputs = await runMcpToolStep(ctx, runtime(fake.url));
  const task = outputs.task as unknown as Record<string, unknown>;
  assert.equal(task.taskId, "task-1");
  assert.equal(task.resultTool, "generation_result");
  assert.equal(task.source, "new");
  assert.ok(Number(task.polls) >= 1);
  assert.ok(outputs.images);

  // 续跑同一运行：只查任务，不再调用生成工具。
  const generateCalls = fake.requests.filter(request => request.rpc?.method === "tools/call" && (request.rpc.params as { name?: string })?.name === "generate_image").length;
  assert.equal(generateCalls, 1);
  ctx.inputValues = {};
  const resumed = await runMcpToolStep(ctx, runtime(fake.url));
  const afterGenerate = fake.requests.filter(request => request.rpc?.method === "tools/call" && (request.rpc.params as { name?: string })?.name === "generate_image").length;
  assert.equal(afterGenerate, 1, "续跑绝不再次调用生成工具");
  assert.ok(resumed.result !== undefined);
  assert.equal((resumed.task as unknown as Record<string, unknown> | undefined)?.taskId, "task-1");
});

test("MCP 异步（Magpie）：带图片的完成结果即使回显提示词含 still 也不误判为 pending", async t => {
  const image = await png();
  const completedText = "Generated with magpie-ipv6-2/chatgpt2api/gpt-image-2.6-sunburst. The model drew from this prompt: Lu Zhi-bai is still looking at the open blue-lit watch in his hand.";
  const fake = await fakeMcpServer(t, {
    call: name => name === "generate_image"
      ? { content: [{ type: "text", text: JSON.stringify({ id: "img_b0e3f7bd1c9f7d616a4e7666" }) }] }
      : { content: [{ type: "text", text: completedText }, { type: "image", data: image.toString("base64"), mimeType: "image/png" }] },
  });
  const { ctx } = await context(t, step({ connectionId: "magpie-image", toolName: "generate_image", pollIntervalSeconds: 1, pollTimeoutSeconds: 30 }));

  const outputs = await runMcpToolStep(ctx, runtime(fake.url));

  assert.ok(outputs.images);
  const calls = fake.requests.filter(request => request.rpc?.method === "tools/call").map(request => (request.rpc!.params as { name: string }).name);
  assert.equal(calls.filter(name => name === "generation_result").length, 1);
});

test("MCP 步骤：Magpie 自然语言的 pending 任务 id 可提取，queued/running 不误判完成", async t => {
  const image = await png();
  const fake = await fakeMcpServer(t, {
    call: (name, args, index) => {
      if (name === "generate_image") return { content: [{ type: "text", text: 'call generation_result with id "img_f1db75307db56d73f9920183"' }] };
      assert.equal(args.id, "img_f1db75307db56d73f9920183");
      if (index < 2) return { structuredContent: { status: index === 1 ? "running" : "queued" }, content: [{ type: "text", text: "queued" }] };
      return { structuredContent: { status: "completed" }, content: [{ type: "image", data: image.toString("base64"), mimeType: "image/png" }] };
    },
  });
  const { ctx } = await context(t, step({ connectionId: "magpie-image", toolName: "generate_image", pollIntervalSeconds: 1 }));
  const outputs = await runMcpToolStep(ctx, runtime(fake.url));
  assert.ok(outputs.images);
  assert.equal((outputs.task as unknown as Record<string, unknown>).taskId, "img_f1db75307db56d73f9920183");
  const calls = fake.requests.filter(request => request.rpc?.method === "tools/call").map(request => (request.rpc!.params as { name: string }).name);
  assert.equal(calls.filter(name => name === "generate_image").length, 1);
  assert.equal(calls.filter(name => name === "generation_result").length, 2, "queued/running 必须继续轮询而不是当作完成");
});

test("MCP 步骤：结果图片 URL 不在服务同源或白名单时拒绝下载", async t => {
  const fake = await fakeMcpServer(t, { call: () => ({ content: [{ type: "resource_link", uri: "http://198.51.100.7:8080/image.png" }] }) });
  const { ctx } = await context(t, step({ connectionId: "magpie-image", toolName: "generate_image" }));
  await assert.rejects(() => runMcpToolStep(ctx, runtime(fake.url)), (error: HttpError) => {
    assert.equal(error.code, "MCP_IMAGE_HOST_NOT_ALLOWED");
    return true;
  });
});

test("MCP 步骤：步骤钉住的连接 revision 与服务当前 revision 不同时明确失败", async t => {
  const fake = await fakeMcpServer(t, { call: () => ({ content: [{ type: "text", text: "ok" }] }) });
  const { ctx } = await context(t, step({ connectionId: "magpie-image", toolName: "generate_image", connectionRevision: 2 }));
  const pinnedRuntime = { connection: () => ({ serverId: "magpie-image", url: fake.url, token: "", enabled: true, tools: ["generate_image", "generation_result"], revision: 3 }) };
  await assert.rejects(() => runMcpToolStep(ctx, pinnedRuntime), { code: "MCP_CONNECTION_REVISION_CHANGED" });
  assert.equal(fake.calls, 0);
});

test("MCP 步骤：提交标记无法落盘时不发送请求，避免结果未知的重复付费", async t => {
  const fake = await fakeMcpServer(t, { call: () => ({ content: [{ type: "text", text: "ok" }] }) });
  const { ctx, directory } = await context(t, step({ connectionId: "magpie-image", toolName: "generate_image" }));
  // A file where the marker directory belongs makes every marker write fail.
  await writeFile(path.join(directory, "mcp"), "blocked");
  await assert.rejects(() => runMcpToolStep(ctx, runtime(fake.url)), { code: "MCP_MARKER_WRITE_FAILED" });
  assert.equal(fake.calls, 0, "没有持久化提交状态就不允许发送");
});

test("MCP 步骤：跨 runId 续跑读取来源运行的标记，不重复调用生成工具", async t => {
  const image = await png();
  const fake = await fakeMcpServer(t, {
    call: name => name === "generate_image"
      ? { structuredContent: { id: "task-cross-run" }, content: [{ type: "text", text: "submitted" }] }
      : { structuredContent: { status: "completed" }, content: [{ type: "image", data: image.toString("base64"), mimeType: "image/png" }] },
  });
  const mcpRuntime = { connection: () => ({ serverId: "magpie-image", url: fake.url, token: "", enabled: true, tools: ["generate_image", "generation_result"], revision: 1 }) };
  const h = await productionHarness(t, { kind: "fake-mcp", async execute(stepContext) { return runMcpToolStep(stepContext, mcpRuntime); } });
  await h.service.start();
  const definition = { ...workflow([{ id: "mcp-step", name: "MCP 生图", kind: "fake-mcp", capabilityConfig: { connectionId: "magpie-image", toolName: "generate_image", pollIntervalSeconds: 1 }, inputs: [], outputs: [] }]), outputs: [] } as unknown as ReturnType<typeof workflow>;
  const first = await h.service.submit(submission(id("mcp-cross-source"), definition));
  const completed = await h.service.wait(h.settings.projectDirectory, first.runId);
  assert.equal(completed.status, "completed", completed.error);
  // Simulate the step failing after the paid call succeeded but before the run finished.
  const completedStep = completed.steps[0]!;
  h.store.saveRun(h.settings.projectDirectory, { ...completed, status: "failed", finishedAt: new Date().toISOString(), error: "模拟中断", outputs: [], steps: [{ ...completedStep, status: "failed", message: "模拟中断" }] }, []);
  const resumedId = id("mcp-cross-resume");
  await h.service.submit({ workflow: definition, inputValues: completed.inputValues, runId: resumedId, resumeFromRunId: completed.runId });
  const resumed = await h.service.wait(h.settings.projectDirectory, resumedId);
  assert.equal(resumed.status, "completed", resumed.error);
  const generateCalls = fake.requests.filter(request => request.rpc?.method === "tools/call" && (request.rpc.params as { name: string }).name === "generate_image").length;
  assert.equal(generateCalls, 1, "新 runId 必须复用来源运行的完成标记，绝不再发一次生成请求");
});

test("MCP 步骤：跨 runId 续跑遇到“提交未知”标记时阻止重发", async t => {
  const image = await png();
  const fake = await fakeMcpServer(t, { call: name => name === "generate_image" ? { structuredContent: { id: "task-unknown" }, content: [{ type: "text", text: "submitted" }] } : { structuredContent: { status: "completed" }, content: [{ type: "image", data: image.toString("base64"), mimeType: "image/png" }] } });
  const mcpRuntime = { connection: () => ({ serverId: "magpie-image", url: fake.url, token: "", enabled: true, tools: ["generate_image", "generation_result"], revision: 1 }) };
  const h = await productionHarness(t, { kind: "fake-mcp", async execute(stepContext) { return runMcpToolStep(stepContext, mcpRuntime); } });
  await h.service.start();
  const definition = { ...workflow([{ id: "mcp-step", name: "MCP 生图", kind: "fake-mcp", capabilityConfig: { connectionId: "magpie-image", toolName: "generate_image", pollIntervalSeconds: 1 }, inputs: [], outputs: [] }]), outputs: [] } as unknown as ReturnType<typeof workflow>;
  const first = await h.service.submit(submission(id("mcp-uncertain-source"), definition));
  const completed = await h.service.wait(h.settings.projectDirectory, first.runId);
  assert.equal(completed.status, "completed", completed.error);
  const markerFile = path.join(completed.artifacts.directory, "mcp", "mcp-step.json");
  const marker = JSON.parse(await readFile(markerFile, "utf8")) as Record<string, unknown>;
  await writeFile(markerFile, JSON.stringify({ version: 1, requestHash: marker.requestHash, connectionId: "magpie-image", toolName: "generate_image", status: "submitting", createdAt: new Date().toISOString(), updatedAt: new Date().toISOString() }));
  h.store.saveRun(h.settings.projectDirectory, { ...completed, status: "failed", finishedAt: new Date().toISOString(), error: "模拟中断", outputs: [], steps: [{ ...completed.steps[0]!, status: "failed", message: "模拟中断" }] }, []);
  const resumedId = id("mcp-uncertain-resume");
  await h.service.submit({ workflow: definition, inputValues: completed.inputValues, runId: resumedId, resumeFromRunId: completed.runId });
  const resumed = await h.service.wait(h.settings.projectDirectory, resumedId);
  assert.equal(resumed.status, "failed");
  assert.match(String(resumed.error), /提交结果未知/);
  const generateCalls = fake.requests.filter(request => request.rpc?.method === "tools/call" && (request.rpc.params as { name: string }).name === "generate_image").length;
  assert.equal(generateCalls, 1, "结果未知时绝不盲重发");
});

test("MCP 异步：任务结果过期默认失败且不重新生成；显式 regenerate 才重新提交", async t => {
  let generation = 0;
  const fake = await fakeMcpServer(t, {
    call: (name) => {
      if (name === "generate_image") { generation += 1; return { content: [{ type: "text", text: JSON.stringify({ id: "task-" + generation }) }] }; }
      return { content: [{ type: "text", text: "生成任务不存在，已过期，请重新生成" }], isError: true };
    },
  });
  const config = { connectionId: "magpie-image", toolName: "generate_image", pollIntervalSeconds: 1 };
  const { ctx } = await context(t, step(config));
  await assert.rejects(() => runMcpToolStep(ctx, runtime(fake.url)), (error: HttpError) => {
    assert.equal(error.code, "MCP_TASK_RESULT_UNAVAILABLE");
    return true;
  });
  assert.equal(generation, 1, "默认 onTaskUnavailable=fail：不重新生成");

  const retryContext = await context(t, step({ ...config, onTaskUnavailable: "regenerate" }));
  await assert.rejects(() => runMcpToolStep(retryContext.ctx, runtime(fake.url)), { code: "MCP_TASK_RESULT_UNAVAILABLE" });
  assert.equal(generation, 2, "显式 regenerate 才重新提交生成任务");
});

test("MCP 步骤：取消运行会中断轮询等待", async t => {
  const controller = new AbortController();
  const fake = await fakeMcpServer(t, {
    call: (name) => name === "generate_image"
      ? { content: [{ type: "text", text: JSON.stringify({ id: "task-cancel" }) }] }
      : { content: [{ type: "text", text: "still processing" }], isError: true },
  });
  const { ctx } = await context(t, step({ connectionId: "magpie-image", toolName: "generate_image", pollIntervalSeconds: 1 }), {}, controller.signal);
  setTimeout(() => controller.abort(new Error("已取消")), 30);
  await assert.rejects(() => runMcpToolStep(ctx, runtime(fake.url)), /已取消/);
});

test("MCP 步骤：服务未启用与服务不存在是明确的前置失败", async t => {
  const { ctx } = await context(t, step({ connectionId: "missing", toolName: "generate_image" }));
  await assert.rejects(() => runMcpToolStep(ctx, { connection: () => { throw new HttpError(400, "MCP 服务不存在", "MCP_SERVER_NOT_FOUND"); } }), { code: "MCP_SERVER_NOT_FOUND" });
  await assert.rejects(() => runMcpToolStep(ctx, { connection: () => { throw new HttpError(400, "MCP 服务未启用", "MCP_SERVER_DISABLED"); } }), { code: "MCP_SERVER_DISABLED" });
});
