import assert from "node:assert/strict";
import test from "node:test";
import type { TestContext } from "node:test";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";
import { temporaryDirectory } from "../testing/testSupport.js";
import { systemLogBuffer } from "../observability/logger.js";
import { runComfyUIStep } from "./comfyStep.js";
import type { StepExecutionContext } from "./workflowExecutor.js";
import type { JsonValue, RunStep } from "../domain/types.js";

/** 真实失败报文：2026-11-03 本机 8188 探针实取（坏图 LoadImage → OSError），原字节拷贝，非手写样例。 */
const fixtureFile = path.join(path.dirname(fileURLToPath(import.meta.url)), "__fixtures__", "comfy-execution-error.json");
const realFailureEntry = JSON.parse(await readFile(fixtureFile, "utf8")) as Record<string, unknown>;
const realPromptId = "49d3018b-1819-4a40-b9eb-47a99dce5568";
const realMessages = (realFailureEntry as any).status.messages as unknown[][];

async function rejectionMessage(run: () => Promise<unknown>) {
  try {
    await run();
  } catch (error) {
    return error instanceof Error ? error.message : String(error);
  }
  assert.fail("预期 ComfyUI 步骤失败，但调用成功返回");
}

/** 替身 8188：只实现工作流读取、提交与 history 轮询，历史报文由各用例给真实形态。 */
async function comfyFetchStub(t: TestContext, options: { promptId?: string; history?: (promptId: string) => unknown; promptStatus?: number; promptBody?: unknown } = {}) {
  const promptId = options.promptId ?? "prompt-under-test";
  const workflow = (realFailureEntry as any).prompt[2] as Record<string, unknown>;
  const server = createServer((request, response) => {
    const url = request.url ?? "";
    const reply = (status: number, body: unknown) => {
      response.writeHead(status, { "content-type": "application/json" });
      response.end(JSON.stringify(body));
    };
    if (url.includes("/userdata/")) {
      reply(200, workflow);
      return;
    }
    if (url === "/prompt") {
      request.resume();
      request.on("end", () => {
        if (options.promptStatus && options.promptStatus >= 400) {
          reply(options.promptStatus, options.promptBody ?? {});
          return;
        }
        reply(200, { prompt_id: promptId });
      });
      return;
    }
    if (url.startsWith("/history/")) {
      const requested = decodeURIComponent(url.slice("/history/".length));
      reply(200, options.history ? options.history(requested) : { [requested]: realFailureEntry });
      return;
    }
    reply(404, {});
  });
  server.listen(0, "127.0.0.1");
  await new Promise<void>((resolve) => server.once("listening", resolve));
  t.after(() => new Promise<void>((resolve) => { server.close(() => resolve()); server.closeAllConnections(); }));
  return { baseUrl: `http://127.0.0.1:${(server.address() as AddressInfo).port}`, promptId };
}

async function failureContext(t: TestContext) {
  const root = await temporaryDirectory(t);
  const directory = path.join(root, "run");
  await mkdir(directory, { recursive: true });
  const step: RunStep = { id: "comfy", name: "生图", kind: "comfyui", inputs: [], outputs: [], comfyui: { workflowFile: "Zane/fidelity-probe.json", bindings: [] } };
  const context: StepExecutionContext = {
    runInputValues: {},
    runId: "test-run",
    artifacts: { directory, inputs: path.join(directory, "inputs", "input.json"), workflow: path.join(directory, "workflow.json"), runtime: path.join(directory, "runtime.json"), output: path.join(directory, "outputs", "result.json") },
    step,
    inputValues: {} as Record<string, JsonValue>,
    stepValues: new Map(),
    types: new Map(),
    settings: { projectDirectory: root, comfyuiBaseUrl: "", workflowTimeoutMinutes: 1 },
    inputFields: [],
    signal: new AbortController().signal,
    warn: async () => undefined,
  };
  return { root, directory, context };
}

function runFailure(baseUrl: string, context: StepExecutionContext, timeoutMs = 60_000) {
  return runComfyUIStep(context.step, context.inputValues, context.stepValues, baseUrl, context.signal, context.inputFields, context.types, timeoutMs, context);
}

test("ComfyUI失败报错保真：execution_error 带节点/异常/prompt_id，原始报文原样落盘", async (t) => {
  const stub = await comfyFetchStub(t, { promptId: realPromptId });
  const { directory, context } = await failureContext(t);
  assert.equal((realFailureEntry as any).prompt[1], realPromptId, "样例自述的 prompt_id 必须与断言一致");

  const message = await rejectionMessage(() => runFailure(stub.baseUrl, context));
  assert.equal(message, `ComfyUI 执行失败（节点 1 LoadImage，OSError）：Truncated File Read；prompt_id=${realPromptId}`);

  const report = JSON.parse(await readFile(path.join(directory, `comfy-failure-${realPromptId}.json`), "utf8"));
  assert.ok(!Number.isNaN(Date.parse(report.capturedAt)), "capturedAt 必须是可解析的 ISO 时间");
  assert.equal(report.baseUrl, stub.baseUrl);
  assert.equal(report.workflowFile, "Zane/fidelity-probe.json");
  assert.equal(report.stepName, "生图");
  assert.equal(report.promptId, realPromptId);
  assert.deepEqual(report.historyEntry, realFailureEntry, "完整 history entry 必须原样落盘");
  const traceback = (report.historyEntry as any).status.messages[2][1].traceback;
  assert.ok(Array.isArray(traceback), "traceback 字符串数组必须保留为数组");
  assert.equal(traceback.length, (realMessages[2][1] as any).traceback.length, "traceback 帧不得丢失");
});

test("ComfyUI失败文案：多行超长异常单行长度不超过 600", async (t) => {
  const promptId = "prompt-multiline-limit-0001";
  const entry = JSON.parse(JSON.stringify(realFailureEntry)) as any;
  entry.status.messages[2][1].prompt_id = "history-detail-id-mismatch";
  entry.status.messages[2][1].exception_message = `${"错误内容\n".repeat(200)}`;
  const stub = await comfyFetchStub(t, { promptId, history: (id) => ({ [id]: entry }) });
  const { directory, context } = await failureContext(t);
  const message = await rejectionMessage(() => runFailure(stub.baseUrl, context));
  assert.ok(message.length <= 600, `单行异常超长：${message.length}`);
  assert.ok(message.includes(`prompt_id=${promptId}`));
  assert.equal(message.includes("\n"), false);
  const report = JSON.parse(await readFile(path.join(directory, `comfy-failure-${promptId}.json`), "utf8"));
  assert.equal(report.promptId, promptId, "台账文件名和 envelope 使用提交返回的 ID");
});

test("ComfyUI失败报错保真：执行中断标注中断事实，不混用节点执行失败", async (t) => {
  const promptId = "prompt-interrupted-0001";
  const stub = await comfyFetchStub(t, {
    promptId,
    history: (id) => ({ [id]: {
      prompt: [141, id, {}, {}, []],
      outputs: {},
      status: { status_str: "error", completed: false, messages: [
        ["execution_start", { prompt_id: id, timestamp: 1 }],
        ["execution_interrupted", { prompt_id: id, node_id: "3", node_type: "KSampler", executed: ["1"] }],
      ] },
      meta: {},
    } }),
  });
  const { directory, context } = await failureContext(t);
  const message = await rejectionMessage(() => runFailure(stub.baseUrl, context));
  for (const expected of ["中断", "InterruptProcessingException", "节点 3 KSampler", `prompt_id=${promptId}`]) {
    assert.ok(message.includes(expected), `${message} 应包含 ${expected}`);
  }
  assert.ok(!message.includes("节点执行失败"), "中断与节点执行异常是两种事实，不能混用");
  const report = JSON.parse(await readFile(path.join(directory, `comfy-failure-${promptId}.json`), "utf8"));
  assert.equal((report.historyEntry as any).status.messages[1][1].node_id, "3");
});

test("ComfyUI失败报错保真：无错误报文时文案带 status_str 与消息类型列表", async (t) => {
  const promptId = "prompt-empty-error-0001";
  const stub = await comfyFetchStub(t, {
    promptId,
    history: (id) => ({ [id]: {
      prompt: [141, id, {}, {}, []],
      outputs: {},
      status: { status_str: "error", completed: false, messages: [
        ["execution_start", { prompt_id: id }],
        ["execution_cached", { nodes: [], prompt_id: id }],
      ] },
      meta: {},
    } }),
  });
  const { directory, context } = await failureContext(t);
  const message = await rejectionMessage(() => runFailure(stub.baseUrl, context));
  for (const expected of ["status_str=error", "execution_start、execution_cached", `prompt_id=${promptId}`]) {
    assert.ok(message.includes(expected), `${message} 应包含 ${expected}`);
  }
  const report = JSON.parse(await readFile(path.join(directory, `comfy-failure-${promptId}.json`), "utf8"));
  assert.deepEqual((report.historyEntry as any).status.messages.map((item: unknown[]) => item[0]), ["execution_start", "execution_cached"]);
});

test("ComfyUI失败报错保真：traceback 字符串形态不崩且原样落盘", async (t) => {
  const promptId = "prompt-string-traceback-0001";
  const stringEntry = JSON.parse(JSON.stringify(realFailureEntry)) as any;
  stringEntry.status.messages[2][1].traceback = (stringEntry.status.messages[2][1].traceback as string[]).join("");
  assert.equal(typeof stringEntry.status.messages[2][1].traceback, "string");
  const stub = await comfyFetchStub(t, { promptId, history: (id) => ({ [id]: stringEntry }) });
  const { directory, context } = await failureContext(t);
  const message = await rejectionMessage(() => runFailure(stub.baseUrl, context));
  assert.ok(message.includes("节点 1 LoadImage") && message.includes("OSError"), message);
  const report = JSON.parse(await readFile(path.join(directory, `comfy-failure-${promptId}.json`), "utf8"));
  assert.equal(typeof (report.historyEntry as any).status.messages[2][1].traceback, "string", "字符串 traceback 不得被丢弃");
  assert.equal((report.historyEntry as any).status.messages[2][1].traceback, stringEntry.status.messages[2][1].traceback);
});

test("ComfyUI失败报错保真：报文降级仍落盘且不超过 1MB", async (t) => {
  const promptId = "prompt-oversize-0001";
  const oversized = JSON.parse(JSON.stringify(realFailureEntry)) as any;
  oversized.status.messages[2][1].traceback = Array.from({ length: 120 }, (_, index) => `frame ${index}: ${"x".repeat(1200)}`);
  oversized.status.messages[2][1].current_inputs = { image: ["y".repeat(400_000)] };
  oversized.meta = { huge: "z".repeat(1_500_000), pathological: Object.fromEntries(Array.from({ length: 40_000 }, (_, index) => [`key-${index}`, "v"])) };
  const stub = await comfyFetchStub(t, { promptId, history: (id) => ({ [id]: oversized }) });
  const { directory, context } = await failureContext(t);
  const message = await rejectionMessage(() => runFailure(stub.baseUrl, context));
  assert.ok(message.includes("节点 1 LoadImage"), "体积降级不得影响台账文案");

  const raw = await readFile(path.join(directory, `comfy-failure-${promptId}.json`), "utf8");
  assert.ok(Buffer.byteLength(raw, "utf8") <= 1024 * 1024, `落盘文件必须 ≤ 1MB，实际 ${Buffer.byteLength(raw, "utf8")} 字节`);
  const report = JSON.parse(raw);
  const detail = (report.historyEntry as any).status.messages[2][1];
  assert.ok(Array.isArray(detail.traceback), "traceback 仍必须是数组");
  assert.ok(detail.traceback.length < 120, "traceback 必须按帧截断");
  assert.deepEqual(detail.current_inputs, { _truncated: true, keys: ["image"] });
  assert.equal(detail.node_id, "1", "降级不得丢失节点身份");
  assert.ok(String((report.historyEntry as any).meta.huge).length <= 2050, "超长字符串必须被硬截断");
  assert.equal(report.promptId, promptId);
  assert.ok(report.historyEntry.status, "极端 metadata 降级后仍保留有效 status 对象");
});

test("ComfyUI失败报错保真：落盘失败只告警，不覆盖原始失败原因", async (t) => {
  const promptId = "prompt-write-fail-0001";
  const stub = await comfyFetchStub(t, { promptId });
  const { root, context } = await failureContext(t);
  const blocked = path.join(root, "blocked-run-directory");
  await writeFile(blocked, "not a directory");
  context.artifacts.directory = blocked;
  const seenBefore = systemLogBuffer.snapshot().entries.length;

  const message = await rejectionMessage(() => runFailure(stub.baseUrl, context));
  assert.ok(message.includes("节点 1 LoadImage") && message.includes("OSError"), "落盘失败必须保留 R1 原始错误");
  assert.ok(!/EACCES|ENOSPC|EEXIST|ENOTDIR|EPERM|EISDIR|not a directory/.test(message), `文件系统错误不得替换原始失败原因：${message}`);
  const warnings = systemLogBuffer.snapshot().entries.slice(seenBefore).filter((entry) => entry.event === "comfy.failure_capture_failed");
  assert.equal(warnings.length, 1, "落盘失败必须留下告警日志");
  assert.equal(typeof warnings[0]?.fields.error, "string");
});

test("ComfyUI失败报错保真：超时文案带 prompt_id", async (t) => {
  const promptId = "prompt-timeout-0001";
  const stub = await comfyFetchStub(t, { promptId, history: () => ({}) });
  const { context } = await failureContext(t);
  const message = await rejectionMessage(() => runFailure(stub.baseUrl, context, 2500));
  assert.match(message, /^等待 ComfyUI 任务完成超时（单步上限 /);
  assert.ok(message.includes(`；prompt_id=${promptId}`), message);
});

test("ComfyUI 历史读取失败保留传输错误类型及原因", async (t) => {
  const stub = await comfyFetchStub(t);
  const { directory, context } = await failureContext(t);
  const originalFetch = globalThis.fetch;
  const transportError = new TypeError("upstream disk timeout\ntransport disconnected", { cause: new Error("socket closed") });
  t.mock.method(globalThis, "fetch", (input: RequestInfo | URL, init?: RequestInit) => {
    const url = input instanceof Request ? input.url : String(input);
    if (url.startsWith(`${stub.baseUrl}/history/`)) return Promise.reject(transportError);
    return originalFetch(input, init);
  });

  await assert.rejects(runFailure(stub.baseUrl, context), error => error === transportError);
  await assert.rejects(readFile(path.join(directory, `comfy-failure-${stub.promptId}.json`)), { code: "ENOENT" });
});

test("ComfyUI提交期400：node_errors 对象数组逐条展开，结构异常退回 JSON", async (t) => {
  const stub = await comfyFetchStub(t, {
    promptStatus: 400,
    promptBody: {
      error: { type: "prompt_outputs_failed_validation", message: "Prompt outputs failed validation", details: "" },
      node_errors: {
        "42": { class_type: "KSampler", errors: [
          { type: "value_not_in_list", message: "Value not in list", details: "image: 'missing.png'" },
          { type: "required_input_missing", message: "Required input is missing", details: "mask" },
        ] },
        "7": { errors: 42 },
      },
    },
  });
  const { context } = await failureContext(t);
  const message = await rejectionMessage(() => runFailure(stub.baseUrl, context));
  for (const expected of ["Prompt outputs failed validation", "节点 42：Value not in list", "value_not_in_list", "image: 'missing.png'", "Required input is missing", "mask", '{"errors":42}']) {
    assert.ok(message.includes(expected), `${message} 应包含 ${expected}`);
  }
  assert.ok(!message.includes('"errors":[{"type"'), "对象数组不得再以整段 JSON 转义出现");
});
