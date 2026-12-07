import sharp from "sharp";
import { randomUUID } from "node:crypto";
import assert from "node:assert/strict";
import test from "node:test";
import path from "node:path";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { Client } from "@modelcontextprotocol/client";
import { StdioClientTransport } from "@modelcontextprotocol/client/stdio";
import { aiHarness } from "../testing/aiSupport.js";
import { createThirdPartyJsonRequester } from "../execution/thirdPartyJsonRequest.js";
import { normalizeMediaList, resolveStepInputs } from "../domain/workflowValues.js";
import type { RunWorkflowDefinition } from "../domain/types.js";
import { id } from "../testing/testSupport.js";
import { aiOperations } from "../ai/operations.js";
import { AI_MCP_EXCLUDED_OPERATION_NAMES } from "../ai/features.js";
import { AI_GUIDE_SECTIONS, aiGuideSection } from "../ai/guide.js";
import { MCP_IMAGE_TOOL_NAMES } from "./server.js";
import type { ApiResult } from "./httpClient.js";
import type { AssetRecord, AssetReference } from "../domain/productionContracts.js";

async function connect(t: Parameters<typeof aiHarness>[0], base: string) {
  const transport = new StdioClientTransport({ command: process.execPath, args: ["--import", "tsx", path.resolve("server/mcp/index.ts")], cwd: process.cwd(), env: { ...Object.fromEntries(Object.entries(process.env).filter((item): item is [string, string] => typeof item[1] === "string")), ZANE_BASE_URL: base }, stderr: "pipe" });
  let errors = ""; transport.stderr?.on("data", chunk => { errors += chunk; });
  const client = new Client({ name: "zane-mcp-test", version: "1.0.0" });
  t.after(async () => { await client.close(); });
  try { await client.connect(transport); } catch (error) { throw new Error(String(error) + "\n" + errors); }
  const call = async (name: string, args: Record<string, unknown> = {}) => {
    const result = await client.callTool({ name, arguments: args });
    assert.ok("content" in result);
    return { result, payload: result.structuredContent as ApiResult };
  };
  return { client, call };
}

test("真实 stdio MCP：统一生图按 MP 和参考图路由，明确拒绝才回退", async t => {
  const fixturePath = path.resolve("examples/scenes/image-generation.json");
  const { scene, workflow } = JSON.parse(await readFile(fixturePath, "utf8")) as { scene: { id: string; title: string }; workflow: RunWorkflowDefinition };
  const image = await sharp({ create: { width: 8, height: 8, channels: 3, background: "blue" } }).png().toBuffer();
  const key = "ZANE_TEST_UNIFIED_IMAGE_KEY";
  process.env[key] = "isolated-test-key";
  t.after(() => { delete process.env[key]; });
  for (const step of workflow.steps.filter(step => step.capabilityId === "core.http_request")) {
    step.capabilityConfig = { ...step.capabilityConfig, apiKeyEnv: key, url: "https://images.example.net" + new URL(String(step.capabilityConfig?.url)).pathname };
  }
  const calls: string[] = [];
  let httpStatus = 200;
  const setup = await aiHarness(t, {
    getLocalExportRoot: () => path.resolve("skills/.."),
    thirdPartyRequest: createThirdPartyJsonRequester({
      async resolve() { return [{ address: "93.184.216.34", family: 4 }]; },
      async send({ url, body }) {
        const edit = url.pathname.endsWith("/edits");
        calls.push(edit ? "gpt:edit" : "gpt:generate");
        if (edit) assert.match(body?.toString() ?? "", /name="image\[\]"/);
        return { status: httpStatus, contentType: "application/json", body: Buffer.from(JSON.stringify({ data: [{ b64_json: image.toString("base64") }] })) };
      },
    }),
    async tela(context) {
      const inputs = resolveStepInputs(context.step, context.inputValues, context.stepValues);
      calls.push(`local:${normalizeMediaList(inputs.references).length}:${inputs.size}`);
      const directory = path.join(context.artifacts.directory, "outputs", "media");
      await mkdir(directory, { recursive: true });
      await writeFile(path.join(directory, "fixture.png"), image);
      return { result: [{ url: `/api/v1/runs/${context.runId}/media/fixture.png` }] };
    },
    async llm(context) {
      const inputs = resolveStepInputs(context.step, context.inputValues, context.stepValues);
      calls.push(`llm:${normalizeMediaList(inputs.images).length}`);
      return { prompt: "H3 fixture prompt" };
    },
  });
  const { call } = await connect(t, setup.base);
  const invoke = async <Result>(name: string, args: Record<string, unknown>) => {
    const { payload } = await call(name, args);
    assert.equal(payload.ok, true, JSON.stringify(payload.error));
    return payload.data as Result;
  };
  const sceneId = scene.id;
  const draft = await invoke<{ revision: string }>("create_scene", { scene, workflow });
  await invoke("validate_scene_draft", { sceneId, revision: draft.revision });
  const versionId = randomUUID();
  await invoke("publish_scene", { sceneId, revision: draft.revision, publicationId: versionId });
  const published = await invoke<{ inputDefaults: Record<string, unknown>; workflow: RunWorkflowDefinition }>("get_scene", { sceneId, versionId });
  assert.equal(published.inputDefaults.mp, "1");
  assert.equal(published.inputDefaults.provider, "auto");
  assert.deepEqual(published.workflow.inputs.find(field => field.key === "mp")?.options, ["1", "2", "4"]);
  const gptStep = published.workflow.steps.find(step => step.id === "gpt_edit" || step.id === "gpt_generate")!;
  assert.equal(gptStep.fallback?.stepId, "load_local_prompt_skill");
  const invalid = await call("prepare_scene", { sceneId, versionId, inputValues: { prompt: "测试", mp: "0.5" } });
  assert.equal(invalid.payload.ok, false);
  const filename = path.join(setup.root, "image.png");
  await writeFile(filename, image);
  const asset = await invoke<{ reference: AssetReference }>("upload_asset", { createId: randomUUID(), filePath: filename, kind: "image", name: "参考" });
  for (const [provider, mp, hasImage, upstream, expectedCalls, status] of [
    ["auto", "1", false, 200, ["gpt:generate"], "completed"],
    ["gpt", "1", true, 200, ["gpt:edit"], "completed"],
    ["auto", "1", true, 429, ["gpt:edit", "llm:1", "local:1:1024x1024"], "completed"],
    ["auto", "1", false, 503, ["gpt:generate", "llm:0", "local:0:1024x1024"], "completed"],
    ["gpt", "1", false, 429, ["gpt:generate"], "failed"],
    ["auto", "1", false, 524, ["gpt:generate"], "failed"],
    ["local", "1", true, 200, ["llm:1", "local:1:1024x1024"], "completed"],
    ["gpt", "2", false, 200, ["llm:0", "local:0:1440x1440"], "completed"],
    ["auto", "4", true, 200, ["llm:1", "local:1:2048x2048"], "completed"],
  ] as const) {
    calls.length = 0;
    httpStatus = upstream;
    const runId = randomUUID();
    const inputValues = { provider, mp, prompt: "测试提示词", ...(hasImage ? { images: [asset.reference] } : {}) };
    await invoke("prepare_scene", { sceneId, versionId, inputValues });
    assert.deepEqual(calls, []);
    await invoke("submit_scene", { sceneId, versionId, runId, inputValues });
    const done = await invoke<{ status: string }>("wait_run", { runId, timeoutSeconds: 6 });
    assert.equal(done.status, status, JSON.stringify(done));
    assert.deepEqual(calls, expectedCalls);
    const duplicate = await call("submit_scene", { sceneId, versionId, runId, inputValues });
    assert.equal(duplicate.payload.error?.code, "RUN_ALREADY_EXISTS");
    if (status === "completed") {
      const output = await invoke<{ outputs: Array<{ value: unknown[] }> }>("get_run_outputs", { runId });
      assert.equal(output.outputs[0]?.value.length, 1);
    }
    if (upstream === 429 && provider === "auto") {
      const step = await invoke<{ status: string; fallbackStepId: string }>("get_step_result", { runId, stepId: "gpt_edit" });
      assert.equal(step.status, "failed");
      assert.equal(step.fallbackStepId, "load_local_prompt_skill");
      const revised = randomUUID();
      await invoke("rerun", { sourceRunId: runId, runId: revised, changes: { rerunSteps: [{ stepId: "result" }] } });
      const redone = await invoke<{ status: string }>("wait_run", { runId: revised, timeoutSeconds: 6 });
      assert.equal(redone.status, "completed", JSON.stringify(redone));
      assert.deepEqual(calls, expectedCalls);
    }
    if (upstream === 524) {
      const step = await invoke<{ outcomeUnknown: boolean; fallbackStepId?: string }>("get_step_result", { runId, stepId: "gpt_generate" });
      assert.equal(step.outcomeUnknown, true);
      assert.equal(step.fallbackStepId, undefined);
    }
  }
});

test("真实stdio MCP：工具schema/资源/提示词发现，发布场景→预检→审核→完成→局部重做", async t => {
  const calls: string[] = [];
  const h = await aiHarness(t, { review: true, executor: { kind: "fake", async execute({ step }) { calls.push(step.id); return { value: "MCP " + step.id }; } } });
  const { client, call } = await connect(t, h.base);
  const tools = await client.listTools();
  const toolNames = tools.tools.map(tool => tool.name);
  assert.deepEqual(toolNames.sort(), [...aiOperations.map(operation => operation.name).filter(name => !AI_MCP_EXCLUDED_OPERATION_NAMES.has(name)), ...MCP_IMAGE_TOOL_NAMES].sort());
  for (const name of AI_MCP_EXCLUDED_OPERATION_NAMES) assert.ok(!toolNames.includes(name), `${name} is scene-package-only and must not be registered as an MCP tool`);
  for (const name of ["list_own_runs", "get_own_run", "get_run_image", "get_own_run_image"]) assert.ok(toolNames.includes(name), `${name} must be registered on the MCP surface`);
  // 工具元数据每次会话固定下发，因此按字节设预算：说明只写调用前必须知道的事实
  // （字段语义在各工具自己的 inputSchema 里，长篇理由在手册分节）。超预算先去重，不要加长说明。
  const toolsBytes = Buffer.byteLength(JSON.stringify(tools.tools), "utf8");
  const longest = tools.tools.map(tool => ({ name: tool.name, bytes: Buffer.byteLength(tool.description ?? "", "utf8") })).reduce((a, b) => a.bytes >= b.bytes ? a : b);
  // 1.6.0 新增积分/卡密 7 个工具、1.7.0 新增场景包 14 个工具：说明与长文放在手册 §12/§13 与
  // x-credits/x-packages 契约，这里只为新增工具本身放宽；后续仍应先拆 schema/说明而不是继续抬高上限。
  // 1.7.3 新增 list_redeem_codes / void_redeem_batch 两个卡密管理工具（各约 300 字节 schema+说明），
  // 按同一口径只放宽这两个工具的实际体积，单条说明 1000 字节上限不变。
  // 1.7.7 新增 get/update/test_notification_webhook 三个工具（约 3.3KB schema+说明）：事件白名单、
  // 聚合与投递语义写在手册 §10.4 与 x-notification-webhook，这里按实际增量放宽；单条说明上限不变。
  // 1.7.11 服务页面：presentation 仍是自由 JSON 对象（schema 体积不变），增量来自
  // create/update/publish_package 三条说明各补一句「服务页面」指针（合计约 0.5KB）；
  // 区块字段、长度与校验口径都写在手册 §13，说明里不再复制。按实际增量放宽 1KB。
  assert.ok(toolsBytes <= 227_000, `tools/list 共 ${toolsBytes} 字节，超过 227000 预算：先在说明里指向手册节，不要再复制字段语义`);
  assert.ok(longest.bytes <= 1_000, `工具说明 ${longest.name} 为 ${longest.bytes} 字节，超过 1000 预算：把它拆到手册分节并在说明里引用节号`);
  const submitSchema = tools.tools.find(tool => tool.name === "submit_scene")!.inputSchema; assert.ok(submitSchema.required?.includes("versionId")); assert.ok(submitSchema.required?.includes("runId"));
  assert.equal(tools.tools.find(tool => tool.name === "prepare_scene")!.annotations?.readOnlyHint, true); assert.equal(tools.tools.find(tool => tool.name === "submit_scene")!.annotations?.idempotentHint, false);
  const resources = await client.listResources(); assert.deepEqual(resources.resources.map(resource => resource.uri).sort(), ["zane://capabilities", "zane://guide", "zane://guide/changelog", "zane://openapi", "zane://openapi/index", "zane://scenes", ...AI_GUIDE_SECTIONS.map(section => section.uri)].sort());
  // 伞式目录：会话级 zane://guide 只回目录，正文按 zane://guide/<节号> 读取；分节资源在 resources/list 里可见。
  const guide = await client.readResource({ uri: "zane://guide" }); assert.ok("text" in guide.contents[0]);
  const index = String(guide.contents[0].text); assert.match(index, /伞式目录/); assert.match(index, /响应丢失/);
  assert.doesNotMatch(index, /\n## [0-9]/, "会话级资源不得夹带手册正文");
  assert.ok(Buffer.byteLength(index, "utf8") < 12_000, "默认读取必须只是目录，不能再是整本手册");
  const section = await client.readResource({ uri: "zane://guide/9" }); assert.ok("text" in section.contents[0]);
  assert.equal(String(section.contents[0].text), aiGuideSection("9")!.text); assert.match(String(section.contents[0].text), /^## 9\. 响应丢失与冲突恢复/);
  await assert.rejects(() => client.readResource({ uri: "zane://guide/99" }), "未知节号必须是明确的资源不存在，不静默返回目录或空内容");
  // 历史版本小节已拆出会话级手册：默认读取不再付整部版本历史的成本，按需再读 changelog。
  assert.doesNotMatch(index, /## 局域网管理入口（1\.5\.34）/);
  const changelog = await client.readResource({ uri: "zane://guide/changelog" }); assert.ok("text" in changelog.contents[0]); assert.match(String(changelog.contents[0].text), /## 局域网管理入口（1\.5\.34）/);
  const openapi = await client.readResource({ uri: "zane://openapi" }); assert.ok("text" in openapi.contents[0]); assert.equal(JSON.parse(String(openapi.contents[0].text)).openapi, "3.1.0");
  // 完整契约设体积上限：把重复的错误矩阵或重复 schema 重新内联回来，这里会先失败。
  // 1.7.22 瓶颈观测新增操作与完整契约组件（约 11.5KB）。按实际增量放宽至 720000。
  assert.ok(Buffer.byteLength(String(openapi.contents[0].text), "utf8") <= 720_000, "OpenAPI 完整文档超过 720000 字节：把重复的错误矩阵/schema 收回 components 复用");
  // 导航索引：不整份载入也能看懂契约面（契约版本、x-* 键、逐路径操作事实）。
  const openapiIndex = await client.readResource({ uri: "zane://openapi/index" }); assert.ok("text" in openapiIndex.contents[0]);
  const navigator = JSON.parse(String(openapiIndex.contents[0].text)) as { contractKeys: string[]; full: { resource: string }; operations: Array<{ operationId: string; effect: string; access: string; mcpTool?: string }> };
  assert.deepEqual(navigator.full.resource, "zane://openapi");
  for (const key of ["x-direct-llm", "x-run-quality", "x-code-step", "x-local-export"]) assert.ok(navigator.contractKeys.includes(key), "导航索引缺少契约键：" + key);
  assert.ok(navigator.operations.length >= aiOperations.length, "导航索引必须覆盖全部操作");
  assert.ok(navigator.operations.every(item => item.operationId), "导航索引的每条操作都必须有 operationId");
  // 只有 MCP 工具才声明副作用与权限：纯 HTTP 端点（媒体 HEAD、openapi.json 等）本来就没有。
  assert.ok(navigator.operations.filter(item => item.mcpTool).every(item => item.effect && item.access), "MCP 工具必须在导航索引里声明副作用与权限");
  assert.equal(navigator.operations.find(item => item.mcpTool === "submit_scene")?.effect, "execute");
  assert.equal(navigator.operations.find(item => item.operationId === "list_available_packages")?.mcpTool, undefined);
  assert.equal(navigator.operations.find(item => item.operationId === "publish_package")?.mcpTool, undefined);
  assert.equal(navigator.operations.find(item => item.operationId === "get_own_run")?.mcpTool, "get_own_run");
  assert.ok(Buffer.byteLength(String(openapiIndex.contents[0].text), "utf8") < 40_000, "导航索引必须显著小于完整文档，否则按需读取没有意义");
  const prompt = await client.getPrompt({ name: "operate-workbench", arguments: { goal: "测试接管" } }); assert.match(JSON.stringify(prompt), /测试接管/);
  assert.equal((await call("get_workbench")).payload.ok, true); assert.equal((await call("list_scenes")).payload.ok, true); assert.equal((await call("list_capabilities")).payload.ok, true);
  assert.equal((await call("prepare_scene", { sceneId: "demo", versionId: "version-a", inputValues: {} })).payload.ok, true);
  const bad = await call("submit_scene", { sceneId: "demo", inputValues: {} }); assert.equal(bad.result.isError, true); assert.equal(h.store.listRuns(h.settings.projectDirectory).runs.length, 0);
  const runId = id("mcp-approved-run");
  assert.equal((await call("submit_scene", { sceneId: "demo", versionId: "version-a", inputValues: {}, runId })).payload.ok, true);
  const waiting = (await call("wait_run", { runId, timeoutSeconds: 2 })).payload.data as { status: string; pendingReview: { id: string } }; assert.equal(waiting.status, "waiting"); assert.deepEqual(calls, ["first"]);
  assert.equal((await call("review_run", { runId, reviewId: waiting.pendingReview.id, action: "approve" })).payload.ok, true);
  await call("wait_run", { runId, timeoutSeconds: 2 });
  const stale = await call("review_run", { runId, reviewId: waiting.pendingReview.id, action: "approve" }); assert.equal(stale.result.isError, true); assert.equal(stale.payload.error?.code, "REVIEW_CONFLICT"); assert.equal(stale.payload.requestId, "ai-test-request");
  const done = (await call("get_run", { runId })).payload.data as { status: string; outputs: Array<{ value: string }> }; assert.equal(done.status, "completed"); assert.equal(done.outputs[0].value, "MCP last");
  const changes = { rerunSteps: [{ stepId: "last" }] };
  const preview = await call("preview_rerun", { sourceRunId: runId, changes }); assert.equal(preview.payload.ok, true); assert.equal(h.store.listRuns(h.settings.projectDirectory).runs.length, 1);
  const newId = id("mcp-rerun"); assert.equal((await call("rerun", { sourceRunId: runId, runId: newId, changes })).payload.ok, true); await call("wait_run", { runId: newId, timeoutSeconds: 2 });
  assert.deepEqual(calls, ["first", "last", "last"]);
  const events = (await call("get_run_events", { runId: newId, after: 0, limit: 1 })).payload.data as { events: unknown[]; hasMore: boolean }; assert.equal(events.events.length, 1); assert.equal(events.hasMore, true);
});

test("真实stdio MCP：目标导航按真实目录匹配，只返回有界effect/access且不执行", async t => {
  const h = await aiHarness(t);
  const { call, client } = await connect(t, h.base);
  const before = h.store.listRuns(h.settings.projectDirectory).runs.length;
  const tool = (await client.listTools()).tools.find(item => item.name === "navigate_workbench")!;
  assert.equal(tool.annotations?.readOnlyHint, true);
  assert.equal(tool.annotations?.openWorldHint, false);
  for (const [intent, expected] of [["发现能力", "discover_capabilities"], ["找场景", "find_scene"], ["准备提交场景", "prepare_submission"], ["查询运行状态", "query_run"], ["读取媒体", "read_media"], ["质检运行", "quality_check"], ["交付结果", "deliver_output"]] as const) {
    const result = await call("navigate_workbench", { intent });
    assert.equal(result.payload.ok, true);
    const data = result.payload.data as { intent: string; tools: Array<{ name: string; effect: string; access: string }> };
    assert.equal(data.intent, expected);
    assert.ok(data.tools.length > 0 && data.tools.length <= 8);
    for (const recommendation of data.tools) {
      const operation = aiOperations.find(item => item.name === recommendation.name);
      if (recommendation.name === "get_run_image" || recommendation.name === "get_own_run_image") {
        assert.ok(MCP_IMAGE_TOOL_NAMES.includes(recommendation.name));
        assert.equal(recommendation.effect, "read");
      } else {
        assert.ok(operation, "只推荐真实操作：" + recommendation.name);
        assert.equal(recommendation.effect, operation!.effect);
        assert.equal(recommendation.access, operation!.access ?? "admin");
      }
    }
  }
  assert.equal(h.store.listRuns(h.settings.projectDirectory).runs.length, before, "只读导航不能创建运行");
  const unknown = await call("navigate_workbench", { intent: "天气如何" });
  assert.deepEqual(unknown.payload.data, { intent: "unknown", nextAction: "意图未匹配。可描述为发现能力、找场景、准备提交、查询运行、读取媒体、质检或交付；完整目录用 get_workbench?detail=full。", tools: [] });
});

test("真实stdio MCP：本地流式上传、固定版本、metadata revision冲突，媒体Range", async t => {
  const h = await aiHarness(t); const { call } = await connect(t, h.base);
  const file = path.join(h.root, "参考素材.png"); await writeFile(file, "0123456789");
  const uploaded = await call("upload_asset", { createId: randomUUID(), filePath: file, name: "角色", kind: "image", category: "character" }); assert.equal(uploaded.payload.ok, true);
  const { asset, reference } = uploaded.payload.data as { asset: AssetRecord; reference: AssetReference };
  assert.equal(reference.assetVersion, 1);
  assert.equal(((await call("get_asset_version", { assetId: asset.id, version: 1 })).payload.data as { version: { bytes: number } }).version.bytes, 10);
  const range = await fetch(h.base + reference.previewUrl!, { headers: { Range: "bytes=2-5" } }); assert.equal(range.status, 206); assert.equal(await range.text(), "2345");
  const updated = await call("update_asset", { assetId: asset.id, revision: asset.revision, name: "角色新版" }); assert.equal(updated.payload.ok, true);
  const conflict = await call("update_asset", { assetId: asset.id, revision: asset.revision, name: "不能覆盖" }); assert.equal(conflict.payload.error?.status, 409); assert.equal(conflict.result.isError, true);
  const reread = (await call("get_asset", { assetId: asset.id })).payload.data as { asset: AssetRecord }; assert.equal(reread.asset.name, "角色新版"); assert.equal(reread.asset.currentVersion, 1);
  const missing = await call("upload_asset", { createId: randomUUID(), filePath: path.join(h.root, "missing.png"), kind: "image" }); assert.equal(missing.payload.error?.outcome, "rejected"); assert.equal(missing.payload.error?.code, "LOCAL_INPUT_ERROR");
});


test("真实stdio MCP：单场景创建编辑校验发布、输入契约和指定结果完整闭环", async t => {
  const h = await aiHarness(t); const { client, call } = await connect(t, h.base);
  const tools = await client.listTools(); assert.equal(tools.tools.find(tool => tool.name === "validate_scene_draft")?.annotations?.readOnlyHint, true);
  const created = await call("create_scene", { scene: { id: "mcp-foundation", title: "通用新业务" }, workflow: { name: "通用新业务", inputs: [{ key: "text", type: "text", required: true, defaultValue: "默认输入" }, { key: "internal_mode", type: "text", required: true, hidden: true }, { key: "quantity", type: "number", required: false, minimum: 2, maximum: 8 }], steps: [{ id: "first", name: "本地步骤", kind: "fake", outputs: [{ key: "value", type: "text" }] }], outputs: [{ key: "result", label: "结果", type: "text", sourceRef: "step.first.outputs.value" }] } });
  assert.equal(created.payload.ok, true); let draft = created.payload.data as Record<string, any>;
  const invalidDefault = await call("update_scene_draft", { sceneId: draft.sceneId, revision: draft.revision, workflow: { ...draft.workflow, inputs: draft.workflow.inputs.map((field: any, index: number) => index === 0 ? { ...field, defaultValue: 42 } : field) } }); assert.equal(invalidDefault.payload.ok, true); draft = invalidDefault.payload.data as Record<string, any>;
  const rejectedDefault = await call("validate_scene_draft", { sceneId: draft.sceneId, revision: draft.revision }); assert.equal(rejectedDefault.payload.error?.code, "INPUT_TYPE_MISMATCH");
  const correctedDefault = await call("update_scene_draft", { sceneId: draft.sceneId, revision: draft.revision, workflow: { ...draft.workflow, inputs: draft.workflow.inputs.map((field: any, index: number) => index === 0 ? { ...field, defaultValue: "更新默认" } : field) } }); assert.equal(correctedDefault.payload.ok, true); draft = correctedDefault.payload.data as Record<string, any>;
  const missingHiddenDefault = await call("validate_scene_draft", { sceneId: draft.sceneId, revision: draft.revision }); assert.equal(missingHiddenDefault.payload.error?.code, "HIDDEN_REQUIRED_INPUT_DEFAULT_MISSING");
  const correctedHiddenDefault = await call("update_scene_draft", { sceneId: draft.sceneId, revision: draft.revision, workflow: { ...draft.workflow, inputs: draft.workflow.inputs.map((field: any) => field.key === "internal_mode" ? { ...field, defaultValue: "safe" } : field) } }); assert.equal(correctedHiddenDefault.payload.ok, true); draft = correctedHiddenDefault.payload.data as Record<string, any>;
  const updated = await call("update_scene_draft", { sceneId: draft.sceneId, revision: draft.revision, scene: { ...draft.scene, title: "修改后的业务" } }); assert.equal(updated.payload.ok, true); draft = updated.payload.data as Record<string, any>;
  const stale = await call("update_scene_draft", { sceneId: draft.sceneId, revision: (created.payload.data as any).revision, scene: draft.scene }); assert.equal(stale.payload.error?.code, "RESOURCE_REVISION_CONFLICT"); assert.ok(stale.payload.error?.details?.currentRevision);
  assert.equal((await call("validate_scene_draft", { sceneId: draft.sceneId, revision: draft.revision })).payload.ok, true);
  const publicationId = randomUUID(); const published = await call("publish_scene", { sceneId: draft.sceneId, revision: draft.revision, publicationId }); assert.equal(published.payload.ok, true);
  const replay = await call("publish_scene", { sceneId: draft.sceneId, revision: draft.revision, publicationId }); assert.equal((replay.payload.data as any).created, false);
  const selected = await call("get_scene", { sceneId: draft.sceneId, versionId: publicationId }); const selectedData = selected.payload.data as any; assert.ok(selectedData.inputSchema); assert.ok(selectedData.inputExamples); assert.equal(selectedData.inputDefaults.text, "更新默认"); assert.equal(selectedData.inputDefaults.internal_mode, "safe"); assert.equal(selectedData.inputSchema.properties.internal_mode["x-hidden"], true); assert.equal(selectedData.inputRequirements.find((field: any) => field.key === "internal_mode").hidden, true); assert.equal(selectedData.inputSchema.properties.quantity.anyOf[1].minimum, 2); assert.equal(selectedData.inputSchema.properties.quantity.anyOf[1].maximum, 8); assert.equal(selectedData.inputRequirements.find((field: any) => field.key === "quantity").required, false);
  const prepared = await call("prepare_scene", { sceneId: draft.sceneId, versionId: publicationId, inputValues: {} }); assert.equal(prepared.payload.ok, true); assert.equal((prepared.payload.data as any).inputValues.text, "更新默认"); assert.equal((prepared.payload.data as any).inputValues.internal_mode, "safe");
  for (const quantity of [2, 8]) assert.equal((await call("prepare_scene", { sceneId: draft.sceneId, versionId: publicationId, inputValues: { quantity } })).payload.ok, true);
  for (const quantity of [1, 9]) { const rejected = await call("prepare_scene", { sceneId: draft.sceneId, versionId: publicationId, inputValues: { quantity } }); assert.equal(rejected.payload.error?.code, "INPUT_OUT_OF_RANGE"); }
  const runId = randomUUID(); assert.equal((await call("submit_scene", { sceneId: draft.sceneId, versionId: publicationId, runId, inputValues: {} })).payload.ok, true); await call("wait_run", { runId, timeoutSeconds: 2 });
  assert.equal((await call("get_run_outputs", { runId, outputKey: "result" })).payload.ok, true); assert.equal((await call("get_step_result", { runId, stepId: "first", outputKey: "value" })).payload.ok, true);
  assert.equal((await call("save_option_preset", { preset: { id: "mcp-options", name: "新选项", options: ["一", "二"] } })).payload.ok, true);
  const page = (await call("list_option_presets", { q: "mcp-options" })).payload.data as any; assert.equal(page.presets[0].id, "mcp-options");
  assert.equal((await call("delete_option_preset", { presetId: "mcp-options", revision: page.presets[0].revision })).payload.ok, true);
  assert.equal(h.store.listRuns(h.settings.projectDirectory).runs.length, 1);
});

test("真实stdio MCP：第三方请求分页发现、固定发布、冲突保护和原ID对账", async t => {
  const received: Array<{ url: string; method: string; authorization?: string; body: unknown }> = [];
  const previousKey = process.env.TEST_MCP_IMAGE_KEY;
  process.env.TEST_MCP_IMAGE_KEY = "mcp-only-fixture-key";
  t.after(() => { if (previousKey === undefined) delete process.env.TEST_MCP_IMAGE_KEY; else process.env.TEST_MCP_IMAGE_KEY = previousKey; });
  const h = await aiHarness(t, { thirdPartyRequest: createThirdPartyJsonRequester({
    async resolve() { return [{ address: "93.184.216.34", family: 4 }]; },
    async send(request) {
      received.push({ url: request.url.href, method: request.method, authorization: request.headers.Authorization, body: JSON.parse(request.body!.toString()) });
      return { status: 202, contentType: "application/json", body: Buffer.from('{"task_id":"third-party-job-1","status":"queued"}') };
    },
  }) });
  const { call } = await connect(t, h.base);
  const catalog: any[] = []; let cursor: string | undefined;
  do {
    const page = (await call("list_capabilities", { limit: 2, ...(cursor ? { cursor } : {}) })).payload.data as any;
    assert.ok(page.capabilities.length <= 2); catalog.push(...page.capabilities);
    cursor = page.hasMore ? page.nextCursor : undefined;
    if (page.hasMore) assert.ok(cursor);
  } while (cursor);
  assert.equal(new Set(catalog.map(item => item.id)).size, catalog.length);
  const capability = catalog.find(item => item.id === "core.http_request");
  assert.ok(capability); assert.equal(capability.legacy.kind, "capability"); assert.ok(capability.config.some((field: any) => field.key === "apiKeyEnv"));
  const original = (await call("get_scene_draft", { sceneId: "demo" })).payload.data as any;
  const workflow = {
    name: "第三方请求闭环",
    inputs: [{ key: "prompt", label: "提示词", type: "text", required: true }],
    steps: [{ id: "submit_image", name: "提交生图", kind: "capability", capabilityId: "core.http_request", capabilityVersion: capability.version,
      capabilityConfig: { url: "https://images.example.net/v1/generations", method: "POST", apiKeyEnv: "TEST_MCP_IMAGE_KEY", bodyTemplate: { prompt: "{{prompt}}", size: "1024x1024" }, timeoutSeconds: 60 },
      inputs: [{ key: "prompt", label: "提示词", sourceRef: "input.prompt" }],
      outputs: [{ key: "response", label: "第三方任务", type: "json" }, { key: "status", label: "HTTP状态", type: "number" }] }],
    outputs: [{ key: "job", label: "任务回执", type: "json", sourceRef: "step.submit_image.outputs.response" }],
  };
  const invalid = structuredClone(workflow); invalid.steps[0]!.capabilityConfig.url = "http://127.0.0.1/private";
  const invalidSaved = await call("update_scene_draft", { sceneId: "demo", revision: original.revision, workflow: invalid });
  assert.equal(invalidSaved.payload.ok, true);
  const invalidRevision = (invalidSaved.payload.data as any).revision;
  const validation = (await call("validate_scene_draft", { sceneId: "demo", revision: invalidRevision })).payload;
  assert.equal(validation.ok, false); assert.equal(validation.error?.code, "INVALID_HTTP_REQUEST_CONFIG");
  assert.equal((await call("publish_scene", { sceneId: "demo", revision: invalidRevision, publicationId: randomUUID() })).payload.ok, false);
  const updated = await call("update_scene_draft", { sceneId: "demo", revision: invalidRevision, workflow });
  assert.equal(updated.payload.ok, true); const draft = updated.payload.data as any;
  const stale = await call("update_scene_draft", { sceneId: "demo", revision: invalidRevision, workflow: invalid });
  assert.equal(stale.payload.error?.status, 409);
  const validated = await call("validate_scene_draft", { sceneId: "demo", revision: draft.revision });
  assert.equal(validated.payload.ok, true); assert.equal((validated.payload.data as any).valid, true);
  // Discard publication acknowledgement and reconcile only the preselected ID.
  const publicationId = randomUUID(); await call("publish_scene", { sceneId: "demo", revision: draft.revision, publicationId });
  const published = await call("get_scene", { sceneId: "demo", versionId: publicationId }); assert.equal(published.payload.ok, true);
  const prepared = await call("prepare_scene", { sceneId: "demo", versionId: publicationId, inputValues: { prompt: "A red fox in watercolor" } });
  assert.equal(prepared.payload.ok, true); assert.equal(received.length, 0);
  assert.ok(((published.payload.data as any).boundaries.externalSteps as any[]).some(step => step.capabilityId === "core.http_request" && step.mayCostMoney));
  const edited = structuredClone(workflow); edited.steps[0]!.capabilityConfig.url = "https://edited.example.net/never-called";
  const current = (await call("get_scene_draft", { sceneId: "demo" })).payload.data as any;
  assert.equal((await call("update_scene_draft", { sceneId: "demo", revision: current.revision, workflow: edited })).payload.ok, true);
  // Simulate an unavailable submit acknowledgement: no new ID and no automatic resubmission.
  const runId = randomUUID(); const submission = { sceneId: "demo", versionId: publicationId, runId, inputValues: { prompt: "A red fox in watercolor" } };
  await call("submit_scene", submission);
  assert.equal((await call("get_run", { runId })).payload.ok, true);
  const done = (await call("wait_run", { runId, timeoutSeconds: 2 })).payload.data as any; assert.equal(done.status, "completed");
  const duplicate = await call("submit_scene", submission); assert.equal(duplicate.payload.error?.status, 409);
  const stepResult = await call("get_step_result", { runId, stepId: "submit_image" }); assert.equal(stepResult.payload.ok, true);
  assert.match(JSON.stringify(stepResult.payload.data), /third-party-job-1/);
  assert.doesNotMatch(JSON.stringify((await call("get_run", { runId })).payload.data), /mcp-only-fixture-key/);
  assert.deepEqual(received, [{ url: "https://images.example.net/v1/generations", method: "POST", authorization: "Bearer mcp-only-fixture-key", body: { prompt: "A red fox in watercolor", size: "1024x1024" } }]);
  assert.equal(h.store.listRuns(h.settings.projectDirectory).runs.length, 1);
});


test("真实stdio MCP：第三方请求重试字段经草稿/发布到真实执行器生效", async t => {
  const received: Array<{ authorization?: string; body: unknown }> = [];
  const variable = "TEST_MCP_RETRY_KEY"; const previousKey = process.env[variable];
  process.env[variable] = "mcp-only-retry-key";
  t.after(() => { if (previousKey === undefined) delete process.env[variable]; else process.env[variable] = previousKey; });
  let attempts = 0;
  const h = await aiHarness(t, { thirdPartyRequest: createThirdPartyJsonRequester({
    async resolve() { return [{ address: "93.184.216.34", family: 4 }]; },
    async send(request) {
      attempts += 1;
      received.push({ authorization: request.headers.Authorization, body: JSON.parse(request.body!.toString()) });
      if (attempts === 1) return { status: 503, contentType: "application/json", body: Buffer.from('{"error":"busy"}') };
      return { status: 200, contentType: "application/json", body: Buffer.from('{"task_id":"third-party-retry-job-1"}') };
    },
  }) });
  const { call } = await connect(t, h.base);
  const catalog = (await call("list_capabilities", { limit: 100 })).payload.data as any;
  const capability = catalog.capabilities.find((item: any) => item.id === "core.http_request");
  assert.ok(capability); assert.ok(capability.config.some((field: any) => field.key === "retries"));
  assert.ok(capability.config.some((field: any) => field.key === "retryDelaySeconds"));
  const config: Record<string, unknown> = { url: "https://images.example.net/v1/generations", method: "POST", apiKeyEnv: variable, bodyTemplate: { prompt: "{{prompt}}", size: "1024x1024" }, timeoutSeconds: 30, retries: 2, retryDelaySeconds: 0 };
  const workflow = { name: "第三方请求重试闭环", inputs: [{ key: "prompt", label: "提示词", type: "text", required: true }], steps: [{ id: "submit", name: "提交生图", kind: "capability", capabilityId: "core.http_request", capabilityVersion: capability.version, capabilityConfig: config, inputs: [{ key: "prompt", label: "提示词", sourceRef: "input.prompt" }], outputs: [{ key: "response", label: "第三方任务", type: "json" }, { key: "status", label: "HTTP状态", type: "number" }] }], outputs: [{ key: "job", label: "任务回执", type: "json", sourceRef: "step.submit.outputs.response" }] };
  const created = await call("create_scene", { scene: { id: "mcp-http-retry", title: "重试夹具" }, workflow }); assert.equal(created.payload.ok, true);
  const draft = (created.payload.data as any).revision;
  assert.equal((await call("validate_scene_draft", { sceneId: "mcp-http-retry", revision: draft })).payload.ok, true);
  const retryPublication = randomUUID();
  assert.equal((await call("publish_scene", { sceneId: "mcp-http-retry", revision: draft, publicationId: retryPublication })).payload.ok, true);
  assert.equal((await call("prepare_scene", { sceneId: "mcp-http-retry", versionId: retryPublication, inputValues: { prompt: "A red fox in watercolor" } })).payload.ok, true);
  const runId = randomUUID();
  assert.equal((await call("submit_scene", { sceneId: "mcp-http-retry", versionId: retryPublication, runId, inputValues: { prompt: "A red fox in watercolor" } })).payload.ok, true);
  assert.equal(((await call("wait_run", { runId, timeoutSeconds: 5 })).payload.data as any).status, "completed");
  assert.equal(received.length, 2); assert.deepEqual(received[0], received[1]);
  assert.equal(received[0]!.authorization, "Bearer mcp-only-retry-key");
  assert.deepEqual(received[0]!.body, { prompt: "A red fox in watercolor", size: "1024x1024" });
  assert.match(JSON.stringify((await call("get_step_result", { runId, stepId: "submit" })).payload.data), /third-party-retry-job-1/);
  // The same published flow without the retry fields keeps exactly one request.
  const current = (await call("get_scene_draft", { sceneId: "mcp-http-retry" })).payload.data as any;
  const single = structuredClone(workflow); delete (single.steps[0]!.capabilityConfig as Record<string, unknown>).retries; delete (single.steps[0]!.capabilityConfig as Record<string, unknown>).retryDelaySeconds;
  assert.equal((await call("update_scene_draft", { sceneId: "mcp-http-retry", revision: current.revision, workflow: single })).payload.ok, true);
  const singleDraft = ((await call("get_scene_draft", { sceneId: "mcp-http-retry" })).payload.data as any).revision;
  assert.equal((await call("validate_scene_draft", { sceneId: "mcp-http-retry", revision: singleDraft })).payload.ok, true);
  const singlePublication = randomUUID();
  assert.equal((await call("publish_scene", { sceneId: "mcp-http-retry", revision: singleDraft, publicationId: singlePublication })).payload.ok, true);
  const singleRun = randomUUID();
  assert.equal((await call("submit_scene", { sceneId: "mcp-http-retry", versionId: singlePublication, runId: singleRun, inputValues: { prompt: "A blue owl" } })).payload.ok, true);
  assert.equal(((await call("wait_run", { runId: singleRun, timeoutSeconds: 5 })).payload.data as any).status, "completed");
  assert.equal(received.length, 3);
  assert.equal(h.store.listRuns(h.settings.projectDirectory).runs.length, 2);
});


test("真实stdio MCP：第三方multipart图片从固定素材到真实执行器、图片分页与原ID对账", async t => {
  const source = await sharp({ create: { width: 8, height: 8, channels: 3, background: "blue" } }).png().toBuffer();
  const output = await sharp({ create: { width: 12, height: 12, channels: 3, background: "green" } }).png().toBuffer();
  let sends = 0;
  const h = await aiHarness(t, { thirdPartyRequest: createThirdPartyJsonRequester({
    async resolve() { return [{ address: "93.184.216.34", family: 4 }]; },
    async send(request) {
      sends++; const form = await new Response(new Uint8Array(request.body!), { headers: { "content-type": request.headers["content-type"]! } }).formData();
      assert.equal(form.get("model"), "test-image-model"); assert.equal(form.get("prompt"), "preserve product");
      const upload = form.get("image[]") as File; assert.deepEqual(Buffer.from(await upload.arrayBuffer()), source);
      assert.equal(request.headers.cookie, undefined);
      return { status: 200, contentType: "application/json", body: Buffer.from(JSON.stringify({ data: [{ b64_json: output.toString("base64") }, { b64_json: output.toString("base64") }] })) };
    },
  }) });
  const { call } = await connect(t, h.base); const filename = path.join(h.root, "product.png"); await writeFile(filename, source);
  const upload = await call("upload_asset", { createId: randomUUID(), filePath: filename, kind: "image", name: "product fixture" }); assert.equal(upload.payload.ok, true);
  const reference = (upload.payload.data as any).reference;
  const sceneId = "mcp-http-images";
  const workflow = { name: "multipart image fixture", inputs: [{ key: "product_images", type: "image_list", required: true }, { key: "prompt", type: "text", required: true }], steps: [{ id: "image", name: "第三方图片", kind: "capability", capabilityId: "core.http_request", capabilityVersion: "2", capabilityConfig: { url: "https://images.example.net/v1/images/edits", bodyFormat: "multipart", bodyTemplate: { model: "test-image-model", prompt: "{{prompt}}" }, multipartImages: [{ inputKey: "product_images", fieldName: "image[]" }], responseImages: { path: "data", base64Field: "b64_json", expectedCount: 2 } }, inputs: [{ key: "product_images", sourceRef: "input.product_images" }, { key: "prompt", sourceRef: "input.prompt" }], outputs: [{ key: "response", type: "json" }, { key: "status", type: "number" }, { key: "images", type: "image_list" }] }], outputs: [{ key: "images", label: "结果", type: "image_list", sourceRef: "step.image.outputs.images" }] };
  const created = await call("create_scene", { scene: { id: sceneId, title: "multipart fixture" }, workflow }); assert.equal(created.payload.ok, true);
  const draft = created.payload.data as any;
  assert.equal((await call("validate_scene_draft", { sceneId, revision: draft.revision })).payload.ok, true);
  // Plain HTTP public endpoints (any port, public IP literal) validate; loopback stays rejected.
  const http = structuredClone(workflow); http.steps[0]!.capabilityConfig.url = "http://93.184.216.34:3001/v1/images/edits";
  const httpBase = (await call("get_scene_draft", { sceneId })).payload.data as any;
  assert.equal((await call("update_scene_draft", { sceneId, revision: httpBase.revision, workflow: http })).payload.ok, true);
  const httpRevision = ((await call("get_scene_draft", { sceneId })).payload.data as any).revision;
  assert.equal((await call("validate_scene_draft", { sceneId, revision: httpRevision })).payload.ok, true);
  const loopback = structuredClone(http); loopback.steps[0]!.capabilityConfig.url = "http://127.0.0.1:3001/v1/images/edits";
  assert.equal((await call("update_scene_draft", { sceneId, revision: httpRevision, workflow: loopback })).payload.ok, true);
  const loopbackRevision = ((await call("get_scene_draft", { sceneId })).payload.data as any).revision;
  const loopbackValidation = (await call("validate_scene_draft", { sceneId, revision: loopbackRevision })).payload;
  assert.equal(loopbackValidation.ok, false); assert.equal(loopbackValidation.error?.code, "INVALID_HTTP_REQUEST_CONFIG");
  assert.equal((await call("update_scene_draft", { sceneId, revision: loopbackRevision, workflow })).payload.ok, true);
  const versionId = randomUUID(); await call("publish_scene", { sceneId, revision: draft.revision, publicationId: versionId });
  const inputValues = { product_images: [reference], prompt: "preserve product" };
  const preflight = await call("prepare_scene", { sceneId, versionId, inputValues }); assert.equal(preflight.payload.ok, true); assert.equal(sends, 0);
  const changed = structuredClone(workflow); changed.steps[0]!.capabilityConfig.bodyTemplate.model = "draft-not-published";
  const current = (await call("get_scene_draft", { sceneId })).payload.data as any;
  assert.equal((await call("update_scene_draft", { sceneId, revision: current.revision, workflow: changed })).payload.ok, true);
  assert.equal((await call("update_scene_draft", { sceneId, revision: current.revision, workflow })).payload.error?.status, 409);
  const runId = randomUUID(); await call("submit_scene", { sceneId, versionId, runId, inputValues });
  assert.equal((await call("get_run", { runId })).payload.ok, true);
  const done = (await call("wait_run", { runId, timeoutSeconds: 2 })).payload.data as any; assert.equal(done.status, "completed", JSON.stringify(done));
  assert.equal((await call("submit_scene", { sceneId, versionId, runId, inputValues })).payload.error?.status, 409); assert.equal(sends, 1);
  const details = await call("get_step_result", { runId, stepId: "image", outputKey: "response" }); assert.match(JSON.stringify(details.payload.data), /decoded_to_images/); assert.doesNotMatch(JSON.stringify(details.payload.data), new RegExp(output.toString("base64")));
  const first = (await call("get_step_result", { runId, stepId: "image", outputKey: "images", valueLimit: 1 })).payload; assert.equal(first.ok, true);
  assert.equal((first.data as any).outputs[0].value.length, 1);
  assert.equal((first.data as any).outputs[0].valuePage.complete, false);
  const second = (await call("get_step_result", { runId, stepId: "image", outputKey: "images", valueLimit: 1, valueOffset: 1 })).payload.data as any;
  assert.equal(second.outputs[0].value.length, 1); assert.equal(second.outputs[0].valuePage.hasMore, false);
  assert.notDeepEqual(second.outputs[0].value, (first.data as any).outputs[0].value);
  const mediaUrl = (first.data as any).outputs[0].mediaReferences[0].url;
  const head = await fetch(h.base + mediaUrl, { method: "HEAD" }); assert.equal(head.status, 200);
  const range = await fetch(h.base + mediaUrl, { headers: { Range: "bytes=0-7" } }); assert.equal(range.status, 206); assert.deepEqual(Buffer.from(await range.arrayBuffer()), output.subarray(0, 8));
  const mediaExport = await call("get_run_media_export", { runId, outputKey: "images" }); assert.equal(mediaExport.payload.ok, true);
  assert.equal((mediaExport.payload.data as any).fileCount, 2);
  const run = (await call("get_run", { runId })).payload.data as any;
  assert.equal(run.outputs[0].value.length, 2);
});

test("真实stdio MCP：第三方生图归档URL经core.code按文件名选择（回归闭环）", async t => {
  // End-to-end reproduction of the recorded failing run: a third-party image
  // request publishes its archived result as a canonical RELATIVE workbench
  // URL, and a core.code step downstream selects that media by file name. The
  // sandbox only ever sees {filename}, so an unparsed relative URL leaves the
  // list empty and the step fails its output validation.
  const output = await sharp({ create: { width: 12, height: 12, channels: 3, background: "green" } }).png().toBuffer();
  const variable = "TEST_MCP_IMAGE_ARCHIVE_KEY"; const previousKey = process.env[variable];
  process.env[variable] = "mcp-only-image-archive-key";
  t.after(() => { if (previousKey === undefined) delete process.env[variable]; else process.env[variable] = previousKey; });
  let sends = 0;
  const h = await aiHarness(t, { thirdPartyRequest: createThirdPartyJsonRequester({
    async resolve() { return [{ address: "93.184.216.34", family: 4 }]; },
    async send() { sends += 1; return { status: 200, contentType: "application/json", body: Buffer.from(JSON.stringify({ data: [{ b64_json: output.toString("base64") }] })) }; },
  }) });
  const { call } = await connect(t, h.base);
  const sceneId = "mcp-http-archive-url";
  const workflow = {
    name: "第三方生图归档URL闭环",
    inputs: [{ key: "prompt", label: "提示词", type: "textarea", required: true }, { key: "images", label: "图", type: "image_list", required: false }, { key: "model", label: "模型", type: "select", required: true, options: ["gpt-image-2.5-sunburst", "gpt-image-2"], defaultValue: "gpt-image-2.5-sunburst" }],
    steps: [
      // 图编辑：仅在提供了参考图时执行，否则跳过且不调用外部服务。
      { id: "generate", name: "图编辑", kind: "capability", capabilityId: "core.http_request", capabilityVersion: "2",
        capabilityConfig: { url: "https://images.example.net/v1/images/edits", method: "POST", apiKeyEnv: variable, apiKeyHeader: "Authorization", apiKeyPrefix: "Bearer ", bodyFormat: "multipart", timeoutSeconds: 60, retries: 0, multipartImages: [{ inputKey: "input_images", fieldName: "image[]" }], responseImages: { path: "data", base64Field: "b64_json", expectedCount: 1 }, bodyTemplate: { model: "{{model}}", prompt: "{{prompt}}" } },
        inputs: [{ key: "input_images", sourceRef: "input.images", selection: { mode: "all" } }, { key: "prompt", sourceRef: "input.prompt" }, { key: "model", sourceRef: "input.model" }],
        outputs: [{ key: "response", type: "json" }, { key: "status", type: "number" }, { key: "images", type: "image_list" }],
        startCondition: { match: "all", rules: [{ id: "rule_edit", leftRef: "input.images", operator: "is_not_empty", valueSource: "literal", rightValue: "", rightRef: "" }] } },
      // 图生成：没有参考图时执行，返回归档后的相对URL。
      { id: "step_mv1pefbo_2", name: "图生成", kind: "capability", capabilityId: "core.http_request", capabilityVersion: "2",
        capabilityConfig: { url: "https://images.example.net/v1/images/generations", method: "POST", apiKeyEnv: variable, apiKeyHeader: "Authorization", apiKeyPrefix: "Bearer ", bodyFormat: "json", timeoutSeconds: 60, retries: 0, responseImages: { path: "data", base64Field: "b64_json", expectedCount: 1 }, bodyTemplate: { model: "{{model}}", prompt: "{{prompt}}", n: 1, response_format: "b64_json" } },
        inputs: [{ key: "prompt", sourceRef: "input.prompt" }, { key: "model", sourceRef: "input.model" }],
        outputs: [{ key: "response", type: "json" }, { key: "status", type: "number" }, { key: "images", type: "image_list" }],
        startCondition: { match: "all", rules: [{ id: "rule_gen", leftRef: "input.images", operator: "is_empty", valueSource: "literal", rightValue: "", rightRef: "" }] } },
      // 合并结果图片：按filename选择，空列表回退到生成结果。
      { id: "merge_images", name: "合并结果图片", kind: "capability", capabilityId: "core.code", capabilityVersion: "1",
        capabilityConfig: { code: 'const edited = (inputs.edit_images ?? []).map((item) => item.filename);\nconst generated = (inputs.gen_images ?? []).map((item) => item.filename);\nreturn { images: edited.length ? edited : generated };', timeoutMs: 5000 },
        inputs: [{ key: "edit_images", sourceRef: "step.generate.outputs.images", referenceType: "image_list" }, { key: "gen_images", sourceRef: "step.step_mv1pefbo_2.outputs.images", referenceType: "image_list" }],
        outputs: [{ key: "images", type: "image_list" }] },
    ],
    outputs: [{ key: "result", label: "生成结果", type: "image_list", sourceRef: "step.merge_images.outputs.images", selection: { mode: "all" } }, { key: "generated", label: "文生图结果", type: "image_list", sourceRef: "step.step_mv1pefbo_2.outputs.images", selection: { mode: "all" } }],
  };
  const created = await call("create_scene", { scene: { id: sceneId, title: "归档URL闭环" }, workflow }); assert.equal(created.payload.ok, true);
  const draft = (created.payload.data as any).revision;
  const validation = (await call("validate_scene_draft", { sceneId, revision: draft })).payload; assert.equal(validation.ok, true, JSON.stringify(validation));
  const versionId = randomUUID();
  assert.equal((await call("publish_scene", { sceneId, revision: draft, publicationId: versionId })).payload.ok, true);
  // 空图片列表：图编辑跳过，图生成执行，合并步骤必须能按文件名选中归档图片。
  const inputValues = { prompt: "两个人", images: [], model: "gpt-image-2.5-sunburst" };
  assert.equal((await call("prepare_scene", { sceneId, versionId, inputValues })).payload.ok, true);
  assert.equal(sends, 0, "预检不得调用第三方接口");
  const runId = randomUUID();
  assert.equal((await call("submit_scene", { sceneId, versionId, runId, inputValues })).payload.ok, true);
  const done = (await call("wait_run", { runId, timeoutSeconds: 20 })).payload.data as any;
  assert.equal(done.status, "completed", JSON.stringify(done));
  assert.equal(sends, 1, "只有图生成步骤调用一次第三方接口");
  const run = (await call("get_run", { runId })).payload.data as any;
  const status = Object.fromEntries(run.steps.map((step: any) => [step.stepId, step.status]));
  assert.equal(status.generate, "skipped"); assert.equal(status.step_mv1pefbo_2, "completed"); assert.equal(status.merge_images, "completed");
  // 归档URL必须保留可用文件名：合并步骤选中同一张图，而不是空列表。
  const generated = (await call("get_step_result", { runId, stepId: "step_mv1pefbo_2", outputKey: "images" })).payload.data as any;
  const archivedUrl = generated.outputs[0].value[0];
  assert.match(archivedUrl, new RegExp("^/api/v1/runs/" + runId + "/media/[A-Za-z0-9._-]+\\.png$"));
  // 选中项保留原URL定位符，因此对外仍是同一归档地址；关键是列表非空，即按文件名选择成功。
  const merged = (await call("get_step_result", { runId, stepId: "merge_images", outputKey: "images" })).payload.data as any;
  assert.equal(merged.outputs[0].value.length, 1);
  assert.deepEqual(merged.outputs[0].value, [archivedUrl]);
  // 最终输出同时暴露合并结果与文生图结果，且指向同一归档媒体。
  assert.equal(run.outputs.length, 2);
  assert.deepEqual(run.outputs.map((item: any) => item.key), ["result", "generated"]);
  assert.equal(run.outputs[0].value.length, 1); assert.equal(run.outputs[1].value.length, 1);
  assert.deepEqual(run.outputs[0].value, [archivedUrl]); assert.deepEqual(run.outputs[1].value, [archivedUrl]);
  // 归档媒体可经鉴权地址读取：HEAD与Range走同一固定版本来源。
  const mediaUrl = generated.outputs[0].mediaReferences[0].url;
  const head = await fetch(h.base + mediaUrl, { method: "HEAD" }); assert.equal(head.status, 200);
  const range = await fetch(h.base + mediaUrl, { headers: { Range: "bytes=0-7" } }); assert.equal(range.status, 206);
  assert.deepEqual(Buffer.from(await range.arrayBuffer()), output.subarray(0, 8));
  const mediaExport = await call("get_run_media_export", { runId, outputKey: "result" });
  assert.equal(mediaExport.payload.ok, true);
  assert.equal((mediaExport.payload.data as any).fileCount, 1);
  // 响应丢失对账：同一runId重复提交被拒绝，不重复计费。
  assert.equal((await call("submit_scene", { sceneId, versionId, runId, inputValues })).payload.error?.status, 409);
  assert.equal(sends, 1);
});

test("stdio MCP 显式删除场景：revision 冲突拒绝、版本随工作区移除、历史运行与媒体保留", async t => {
  const h = await aiHarness(t); const { client, call } = await connect(t, h.base);
  const deletion = (await client.listTools()).tools.find(tool => tool.name === "delete_scene");
  assert.ok(deletion, "delete_scene 必须在 MCP 工具目录中注册"); assert.equal(deletion!.annotations?.destructiveHint, true); assert.equal(deletion!.annotations?.readOnlyHint, false); assert.equal(deletion!.annotations?.idempotentHint, false);
  assert.deepEqual((deletion!.inputSchema as any).required?.slice().sort(), ["revision", "sceneId"]);
  const created = await call("create_scene", { scene: { id: "mcp-delete", title: "待删除场景" }, workflow: { name: "待删除场景", inputs: [], steps: [{ id: "only", name: "only", kind: "fake", outputs: [{ key: "value", type: "text" }] }], outputs: [{ key: "result", type: "text", sourceRef: "step.only.outputs.value" }] } });
  assert.equal(created.payload.ok, true); const draft = created.payload.data as Record<string, any>;
  const publicationId = randomUUID();
  assert.equal((await call("publish_scene", { sceneId: "mcp-delete", revision: draft.revision, publicationId })).payload.ok, true);
  const runId = randomUUID();
  assert.equal((await call("submit_scene", { sceneId: "mcp-delete", versionId: publicationId, runId, inputValues: {} })).payload.ok, true);
  await call("wait_run", { runId, timeoutSeconds: 5 });
  // 发布写入版本后草稿 revision 已前进，旧 revision 必须被拒绝，且不能顺手删掉别的东西
  const current = (await call("get_scene_draft", { sceneId: "mcp-delete" })).payload.data as Record<string, any>;
  assert.notEqual(current.revision, draft.revision);
  const stale = await call("delete_scene", { sceneId: "mcp-delete", revision: draft.revision });
  assert.equal(stale.payload.ok, false); assert.equal(stale.payload.error?.code, "RESOURCE_REVISION_CONFLICT"); assert.equal(stale.payload.error?.details?.currentRevision, current.revision);
  assert.equal((await call("get_scene_draft", { sceneId: "mcp-delete" })).payload.ok, true);
  // 不存在的场景给明确 404，而不是静默成功
  const missing = await call("delete_scene", { sceneId: "no-such-scene", revision: draft.revision });
  assert.equal(missing.payload.ok, false); assert.equal(missing.payload.error?.code, "SCENE_NOT_FOUND"); assert.equal(missing.payload.error?.status, 404);
  const deleted = await call("delete_scene", { sceneId: "mcp-delete", revision: current.revision });
  assert.equal(deleted.payload.ok, true);
  const receipt = deleted.payload.data as Record<string, any>;
  assert.equal(receipt.deleted, true); assert.deepEqual(receipt.deletedVersionIds, [publicationId]); assert.equal(receipt.preservedRuns, true); assert.equal(receipt.preservedAssets, true); assert.equal(receipt.nextAction, "list_scenes"); assert.equal(typeof receipt.workspaceRevision, "number");
  assert.equal((await call("get_scene_draft", { sceneId: "mcp-delete" })).payload.error?.status, 404);
  assert.equal((await call("get_scene", { sceneId: "mcp-delete" })).payload.error?.status, 404);
  const catalog = (await call("list_scenes", { limit: 200 })).payload.data as any;
  assert.ok(!catalog.scenes.some((item: any) => item.sceneId === "mcp-delete"));
  // 历史运行、产出与素材不随场景删除消失，其他场景（含已发布版）不受影响
  const runs = h.store.listRuns(h.settings.projectDirectory, { sceneId: "mcp-delete" }).runs; assert.equal(runs.length, 1); assert.equal(runs[0]!.status, "completed");
  assert.equal((await call("get_run", { runId })).payload.ok, true); assert.equal((await call("get_run_outputs", { runId, outputKey: "result" })).payload.ok, true);
  assert.equal((await call("get_scene", { sceneId: "demo", versionId: "version-a" })).payload.ok, true);
  assert.equal(h.store.listRuns(h.settings.projectDirectory).runs.length, 1);
});
