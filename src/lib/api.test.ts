import { applyRunWire, diffRunWire } from "./contracts/runStreamDelta";
import { audioCppTtsReadinessSchema, audioCppTtsSettingsSchema } from "./contracts/audiocppTts";
import assert from "node:assert/strict";
import { afterEach, jest, test } from "bun:test";
import { loadWorkspaceStatus, loadWorkflowCapabilities, ApiError, cancelWorkflowRun, loadWorkflowRun, loadWorkflowRuns, runWorkflow, subscribeWorkflowRun, previewWorkflowRerun, submitWorkflowRerun, waitForWorkflowRun } from "./api";
import type { WorkflowDefinition, WorkflowRunRecord } from "../types";

const originalFetch = globalThis.fetch;
const originalEventSource = globalThis.EventSource;
const cleanups: Array<() => void> = [];
afterEach(() => {
  globalThis.fetch = originalFetch;
  globalThis.EventSource = originalEventSource;
  jest.useRealTimers();
  for (const fn of cleanups.splice(0)) fn();
});

const runId = "12345678-1234-4234-8234-123456789abc";
const record: WorkflowRunRecord = {
  runId,
  sceneId: "legacy-scene",
  workflowName: "旧版本工作流",
  status: "completed",
  inputValues: {},
  steps: [],
  outputs: [],
  artifacts: { directory: "", inputs: "", workflow: "", runtime: "", output: "" },
};
const workflowDefinition: WorkflowDefinition = { sceneId: record.sceneId, name: record.workflowName, inputs: [], steps: [], outputs: [] };
const legacy404 = () => new Response("<!doctype html><title>Cannot GET</title>", {
  status: 404,
  headers: { "Content-Type": "text/html; charset=utf-8" },
});
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), {
  status,
  headers: { "Content-Type": "application/json; charset=utf-8" },
});

test("运行列表、详情和取消只使用 v1 路由，不回退已删除的兼容路径", async () => {
  const paths: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => { paths.push(String(input)); return legacy404(); }) as unknown as typeof fetch;

  await assert.rejects(loadWorkflowRuns("next cursor"), error => error instanceof ApiError && error.routeUnavailable);
  await assert.rejects(loadWorkflowRun(runId), error => error instanceof ApiError && error.routeUnavailable);
  await assert.rejects(cancelWorkflowRun(runId), error => error instanceof ApiError && error.routeUnavailable);
  assert.deepEqual(paths, [
    "/api/v1/runs?limit=50&cursor=next%20cursor",
    `/api/v1/runs/${runId}`,
    `/api/v1/runs/${runId}/cancel`,
  ]);
});

test("取消运行会携带 JSON 请求体与 Content-Type，避免后端参数校验失败", async () => {
  const requests: Array<{ url: string; method?: string; contentType?: string; body?: BodyInit | null }> = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const headers = init?.headers as Record<string, string> | undefined;
    requests.push({
      url: String(input),
      method: init?.method,
      contentType: headers?.["Content-Type"],
      body: init?.body,
    });
    return json({ runId, status: "cancelling" });
  }) as unknown as typeof fetch;

  await cancelWorkflowRun(runId);
  await cancelWorkflowRun(runId, "admin_cancelled");
  assert.deepEqual(requests, [
    { url: `/api/v1/runs/${runId}/cancel`, method: "POST", contentType: "application/json", body: "{}" },
    { url: `/api/v1/runs/${runId}/cancel`, method: "POST", contentType: "application/json", body: "{\"reason\":\"admin_cancelled\"}" },
  ]);
});

test("JSON 404 表示运行记录不存在，不应伪装成旧路由回退", async () => {
  let calls = 0;
  globalThis.fetch = (async () => { calls += 1; return json({ error: "没有找到这条运行记录", code: "REQUEST_FAILED" }, 404); }) as unknown as typeof fetch;

  await assert.rejects(loadWorkflowRun(runId), (error: unknown) => error instanceof ApiError && error.status === 404 && !error.routeUnavailable);
  assert.equal(calls, 1);
});

test("运行详情订阅按当前 v1 路由读取，不回退已删除的兼容路径", async () => {
  const paths: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => { paths.push(String(input)); return json(record); }) as unknown as typeof fetch;
  class UnexpectedEventSource {
    onmessage: ((event: MessageEvent) => void) | null = null;
    onopen: (() => void) | null = null;
    onerror: (() => void) | null = null;
    close() {}
  }
  globalThis.EventSource = UnexpectedEventSource as unknown as typeof EventSource;
  let seen: WorkflowRunRecord | undefined;
  const stop = subscribeWorkflowRun(runId, (run) => { seen = run; });
  for (let index = 0; index < 20 && !seen; index += 1) await new Promise((resolve) => setImmediate(resolve));
  stop();
  assert.deepEqual(seen, record);
  assert.deepEqual(paths, [`/api/v1/runs/${runId}`]);
});

test("新异步提交路由缺失时直接报错，不回退旧同步接口", async () => {
  const paths: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => { paths.push(String(input)); return legacy404(); }) as unknown as typeof fetch;

  const workflow: WorkflowDefinition = { sceneId: "legacy-scene", name: "兼容测试", inputs: [], steps: [], outputs: [] };
  await assert.rejects(runWorkflow(workflow, {}, undefined, runId), error => error instanceof ApiError && error.routeUnavailable);
  assert.deepEqual(paths, ["/api/v1/runs"]);
});


test("旧服务缺少局部重做路由时明确要求重启，绝不回退为整流程运行", async () => {
  const paths: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => { paths.push(String(input)); return legacy404(); }) as unknown as typeof fetch;
  const changes = { rerunSteps: [{ stepId: "selected" }] };
  for (const submit of [() => previewWorkflowRerun(runId, changes), () => submitWorkflowRerun(runId, changes)]) {
    await assert.rejects(submit(), (error: unknown) => error instanceof ApiError && error.code === "RERUN_UNAVAILABLE" && /重启/.test(error.message));
  }
  assert.deepEqual(paths, [
    "/api/v1/runs/" + runId + "/rerun/plan",
    "/api/v1/runs/" + runId + "/rerun",
  ]);
});

test("局部重做的 JSON 404 保留真实错误，不误报旧服务", async () => {
  globalThis.fetch = (async () => json({ error: "没有找到局部重做来源运行记录" }, 404)) as unknown as typeof fetch;
  await assert.rejects(previewWorkflowRerun(runId, { rerunSteps: [{ stepId: "selected" }] }), (error: unknown) => error instanceof ApiError && !error.routeUnavailable && /来源运行记录/.test(error.message));
});

class TestEventSource {
  static instances: TestEventSource[] = [];
  onmessage: ((event: MessageEvent) => void) | null = null;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  closed = false;
  constructor(readonly url: string) { TestEventSource.instances.push(this); }
  close() { this.closed = true; }
  frame(run: WorkflowRunRecord, sequence: number) { this.onmessage?.(new MessageEvent("message", { data: JSON.stringify({ run }), lastEventId: String(sequence) })); }
}
async function flushRequests() { for (let index = 0; index < 5; index++) await new Promise(resolve => setImmediate(resolve)); }
function useTestEventSource() { TestEventSource.instances = []; globalThis.EventSource = TestEventSource as unknown as typeof EventSource; }

test("提交响应丢失后只按原运行 ID 查询，不重复 POST 生成", async () => {
  const paths: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    paths.push(String(input));
    if (init?.method === "POST") throw new TypeError("response connection lost after commit");
    return json(record);
  }) as unknown as typeof fetch;
  const result = await runWorkflow(workflowDefinition, {}, undefined, runId);
  assert.equal(result.status, "completed");
  assert.deepEqual(paths, ["/api/v1/runs", "/api/v1/runs/" + runId]);
});

test("已读到运行后，长时间网络断开不会误判成永久失败", async () => {
  jest.useFakeTimers(); useTestEventSource();
  let offline = false; const seen: string[] = [], permanent: boolean[] = [];
  globalThis.fetch = (async () => { if (offline) throw new TypeError("offline"); return json({ ...record, status: seen.length ? "completed" : "running" }); }) as unknown as typeof fetch;
  const stop = subscribeWorkflowRun(runId, run => seen.push(run.status), (_error, terminal) => permanent.push(Boolean(terminal)));
  cleanups.push(stop); await flushRequests(); offline = true;
  TestEventSource.instances[0].onerror?.();
  for (let index = 0; index < 70; index++) { jest.advanceTimersByTime(10000); await flushRequests(); }
  assert.equal(permanent.some(Boolean), false);
  offline = false; jest.advanceTimersByTime(10000); await flushRequests();
  assert.equal(seen.at(-1), "completed"); stop();
});

test("SSE 手动重连携带事件游标，忽略旧连接和倒序消息", async () => {
  jest.useFakeTimers(); useTestEventSource();
  const seen: string[] = [];
  globalThis.fetch = (async () => json({ ...record, status: "running" })) as unknown as typeof fetch;
  const stop = subscribeWorkflowRun(runId, run => seen.push(run.status)); cleanups.push(stop);
  await flushRequests(); const first = TestEventSource.instances[0];
  first.frame({ ...record, status: "running" }, 5); first.onerror?.();
  first.frame(record, 7);
  assert.equal(seen.at(-1), "running");
  jest.advanceTimersByTime(10000); await flushRequests(); const second = TestEventSource.instances[1];
  assert.equal(second.url, "/api/v1/runs/" + runId + "/events?format=delta-v1&after=5");
  second.frame(record, 4); assert.equal(seen.at(-1), "running");
  second.frame(record, 6); assert.equal(seen.at(-1), "completed");
  assert.equal(first.closed, true); assert.equal(second.closed, true);
});

test("取消等待前已中断的信号不再发起详情请求", async () => {
  let calls = 0; globalThis.fetch = (async () => { ++calls; return json(record); }) as unknown as typeof fetch;
  const controller = new AbortController(); controller.abort(new Error("page already closed"));
  await assert.rejects(waitForWorkflowRun(runId, controller.signal), /page already closed/);
  assert.equal(calls, 0);
});

test("正常提交得到确认后才开始读取详情，并通知界面解除准备状态", async () => {
  const paths: string[] = []; let accept!: (response: Response) => void; let acknowledged = false;
  const response = new Promise<Response>(resolve => { accept = resolve; });
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => { paths.push(String(input)); return init?.method === "POST" ? response : json(record); }) as unknown as typeof fetch;
  const running = runWorkflow(workflowDefinition, {}, undefined, runId, undefined, undefined, () => { acknowledged = true; });
  await flushRequests(); assert.equal(acknowledged, false); assert.deepEqual(paths, ["/api/v1/runs"]);
  accept(json({ runId, status: "queued" }, 202));
  assert.equal((await running).status, "completed"); assert.equal(acknowledged, true);
  assert.deepEqual(paths, ["/api/v1/runs", "/api/v1/runs/" + runId]);
});

test("确定的提交校验错误不启动结果查询或重新提交", async () => {
  let calls = 0; let acknowledged = false;
  globalThis.fetch = (async () => { ++calls; return json({ error: "输入类型错误", code: "INVALID_INPUT" }, 400); }) as unknown as typeof fetch;
  await assert.rejects(runWorkflow(workflowDefinition, {}, undefined, runId, undefined, undefined, () => { acknowledged = true; }),
    error => error instanceof ApiError && error.code === "INVALID_INPUT");
  assert.equal(calls, 1); assert.equal(acknowledged, false);
});

test("提交响应异常且记录仍在准备时等待原 ID，读到记录后再解除准备状态", async () => {
  jest.useFakeTimers();
  let posts = 0, reads = 0; let acknowledged = false;
  globalThis.fetch = (async (_input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === "POST") { ++posts; return json({ error: "response failed" }, 502); }
    if (++reads === 1) return json({ error: "素材准备中", code: "RUN_PREPARING" }, 409);
    return json(record);
  }) as unknown as typeof fetch;
  const controller = new AbortController(); cleanups.push(() => controller.abort());
  const running = runWorkflow(workflowDefinition, {}, controller.signal, runId, undefined, undefined, () => { acknowledged = true; });
  await flushRequests(); assert.equal(acknowledged, false); jest.advanceTimersByTime(1000); await flushRequests();
  assert.equal((await running).status, "completed"); assert.equal(acknowledged, true); assert.equal(posts, 1); assert.equal(reads, 2);
});

test("一直查不到未确认提交时给出不确定状态，绝不自动再次生成", async () => {
  jest.useFakeTimers(); let posts = 0;
  globalThis.fetch = (async (_input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === "POST") { ++posts; throw new TypeError("response lost"); }
    return json({ error: "not found" }, 404);
  }) as unknown as typeof fetch;
  const controller = new AbortController(); cleanups.push(() => controller.abort());
  const rejected = assert.rejects(runWorkflow(workflowDefinition, {}, controller.signal, runId), error =>
    error instanceof ApiError && error.code === "RUN_SUBMISSION_UNCONFIRMED" && error.message.includes(runId) && /不要重复提交/.test(error.message));
  await flushRequests(); for (let index = 0; index < 60; index++) { jest.advanceTimersByTime(10000); await flushRequests(); }
  await rejected; assert.equal(posts, 1);
});

test("详情请求无响应会超时并重连，停止订阅会释放所有读取", async () => {
  jest.useFakeTimers(); useTestEventSource();
  let reads = 0, aborted = 0; const seen: string[] = [], errors: boolean[] = [];
  globalThis.fetch = (async (_input: RequestInfo | URL, init?: RequestInit) => {
    if (++reads === 1) return json({ ...record, status: "running" });
    if (reads === 2) return new Promise<Response>((_resolve, reject) => {
      init!.signal!.addEventListener("abort", () => { ++aborted; reject(init!.signal!.reason); }, { once: true });
    });
    return json(record);
  }) as unknown as typeof fetch;
  const stop = subscribeWorkflowRun(runId, run => seen.push(run.status), (_error, permanent) => errors.push(Boolean(permanent)));
  cleanups.push(stop); await flushRequests(); TestEventSource.instances[0].onerror?.();
  jest.advanceTimersByTime(10000); await flushRequests(); jest.advanceTimersByTime(15000); await flushRequests();
  assert.equal(aborted, 1); assert.equal(errors.some(Boolean), false);
  jest.advanceTimersByTime(1000); await flushRequests(); assert.equal(seen.at(-1), "completed");
  stop(); jest.advanceTimersByTime(100000); await flushRequests(); assert.equal(reads, 3);
});


test("能力目录客户端读完分页才提交完整目录，快照变化/坏游标不能静默截断", async () => {
  const { loadWorkflowCapabilities } = await import("./api");
  const paths: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => { const path = String(input); paths.push(path); return json({ schemaVersion: 1, revision: "stable", capabilities: [{ id: path.includes("cursor=") ? "second" : "first" }], hasMore: !path.includes("cursor="), ...(path.includes("cursor=") ? {} : { nextCursor: "next" }) }); }) as unknown as typeof fetch;
  const all = await loadWorkflowCapabilities(); assert.deepEqual(all.capabilities.map((item) => item.id), ["first", "second"]); assert.equal(all.hasMore, false); assert.equal(paths.length, 2); assert.match(paths[1], /cursor=next/);
  globalThis.fetch = (async (input: RequestInfo | URL) => json({ revision: String(input).includes("cursor=") ? "new" : "old", capabilities: [], hasMore: true, nextCursor: "next" })) as unknown as typeof fetch;
  await assert.rejects(loadWorkflowCapabilities(), (error: unknown) => error instanceof ApiError && error.code === "CAPABILITY_PAGE_CHANGED");
  globalThis.fetch = (async () => json({ revision: "stable", capabilities: [], hasMore: true, nextCursor: "same" })) as unknown as typeof fetch;
  await assert.rejects(loadWorkflowCapabilities(), (error: unknown) => error instanceof ApiError && error.code === "INVALID_CAPABILITY_PAGE");
});


const invalidCapabilityPageFlags: Array<{ label: string; fields: Record<string, unknown> }> = [
  { label: "缺失 hasMore 且仍有 cursor", fields: { nextCursor: "next" } },
  { label: "缺失 hasMore 且无 cursor", fields: {} },
  { label: "hasMore 非 boolean 且无 cursor", fields: { hasMore: "true" } },
  ...[null, 0, 1, "", "false", "true", [], {}].map(value => ({ label: `hasMore 非 boolean ${JSON.stringify(value)}`, fields: { hasMore: value, nextCursor: "next" } })),
  { label: "false 仍带剩余 cursor", fields: { hasMore: false, nextCursor: "next" } },
  { label: "true 缺失 cursor", fields: { hasMore: true } },
  { label: "true 非字符串 cursor", fields: { hasMore: true, nextCursor: 1 } },
  { label: "true 空数组 cursor", fields: { hasMore: true, nextCursor: [] } },
  { label: "false 非字符串剩余 cursor", fields: { hasMore: false, nextCursor: 0 } },
];
for (const { label, fields } of invalidCapabilityPageFlags) {
  test(`能力目录不完整分页 ${label} 明确拒绝，不提交伪终页`, async () => {
    globalThis.fetch = (async () => json({ schemaVersion: 1, revision: "stable", capabilities: [{ id: "core.audiocpp_tts" }], ...fields })) as unknown as typeof fetch;
    await assert.rejects(loadWorkflowCapabilities(), (error: unknown) => error instanceof ApiError && error.code === "INVALID_CAPABILITY_PAGE" && error.status === 502);
  });
}
for (const crossPage of [false, true]) {
  test(`能力目录${crossPage ? "跨页" : "同页"}精确重复 ID 的 200 回执必须拒绝而非去重`, async () => {
    let requests = 0;
    globalThis.fetch = (async (input: RequestInfo | URL) => {
      requests++;
      const second = String(input).includes("cursor=");
      return json({ schemaVersion: 1, revision: "stable", capabilities: crossPage ? [{ id: "core.llm" }] : [{ id: "core.llm" }, { id: "core.llm" }], hasMore: crossPage && !second, ...(crossPage && !second ? { nextCursor: "next" } : {}) });
    }) as unknown as typeof fetch;
    await assert.rejects(loadWorkflowCapabilities(), (error: unknown) => error instanceof ApiError && error.code === "INVALID_CAPABILITY_PAGE" && error.status === 502);
    assert.equal(requests, crossPage ? 2 : 1);
  });
}
test("能力目录 ID 大小写精确匹配，core.llm 和 CORE.LLM 是两个不同 ID", async () => {
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const second = String(input).includes("cursor=");
    return json({ schemaVersion: 1, revision: "stable", capabilities: [{ id: second ? "CORE.LLM" : "core.llm" }], hasMore: !second, ...(second ? {} : { nextCursor: "next" }) });
  }) as unknown as typeof fetch;
  const result = await loadWorkflowCapabilities();
  assert.deepEqual(result.capabilities.map(item => item.id), ["core.llm", "CORE.LLM"]);
  assert.equal(result.hasMore, false); assert.equal(result.nextCursor, undefined);
});
test("能力目录只有显式 false 且无剩余 cursor 的终页才完成", async () => {
  for (const nextCursor of [undefined, null, ""]) {
    globalThis.fetch = (async () => json({ schemaVersion: 1, revision: "stable", capabilities: [{ id: "core.llm" }], hasMore: false, nextCursor })) as unknown as typeof fetch;
    const result = await loadWorkflowCapabilities();
    assert.deepEqual(result.capabilities.map(item => item.id), ["core.llm"]); assert.equal(result.hasMore, false);
  }
});

test("元数据端点缺失时直接报错，不回退到旧后台快照", async () => {
  const paths: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => { paths.push(String(input)); assert.equal(init?.cache, "no-store"); return legacy404(); }) as unknown as typeof fetch;
  await assert.rejects(loadWorkspaceStatus(), error => error instanceof ApiError && error.status === 404);
  assert.deepEqual(paths, ["/api/workspace/status"]);
});

test("新版元数据直接读取；503不伪装成旧后台", async () => {
  const status = { authority: "postgresql", initialized: true, workspaceRevision: 7, catalogView: "draft", executionView: "published" }; let calls = 0;
  globalThis.fetch = (async () => { calls++; return json(status); }) as unknown as typeof fetch;
  assert.deepEqual(await loadWorkspaceStatus(), { ...status, readMode: "metadata" }); assert.equal(calls, 1);
  globalThis.fetch = (async () => json({ error: "服务正在停止", code: "NOT_READY" }, 503)) as unknown as typeof fetch;
  await assert.rejects(loadWorkspaceStatus(), error => error instanceof ApiError && error.status === 503);
});

test("delta-v1 reanchors per connection, applies contiguous diffs immutably and rejects a mismatched base", async () => {
  jest.useFakeTimers(); useTestEventSource();
  const current = { ...record, status: "running" as const, steps: [{ stepId: "a", name: "A", status: "running" as const }] };
  globalThis.fetch = (async () => json(current)) as unknown as typeof fetch;
  const seen: WorkflowRunRecord[] = [], errors: string[] = []; const stop = subscribeWorkflowRun(runId, r => seen.push(r), e => errors.push(e.message)); cleanups.push(stop);
  const frame = (stream: TestEventSource, seq: number, body: object) => stream.onmessage?.(new MessageEvent("message", { lastEventId: String(seq), data: JSON.stringify({ format: "delta-v1", event: { runId, type: "run.snapshot" }, ...body }) }));
  await flushRequests(); const one = TestEventSource.instances[0]; assert.match(one.url, /format=delta-v1/);
  frame(one, 25, { run: current }); frame(one, 30, { base: 25, changes: [[["steps",0,"message"],"set","first"]] });
  assert.equal(seen.at(-1)?.steps[0].message, "first"); assert.equal(seen.at(-2)?.steps[0].message, undefined);
  const count = seen.length; frame(one, 30, { base: 25, changes: [] }); assert.equal(seen.length, count);
  frame(one, 34, { base: 26, changes: [[["steps",0,"message"],"set","wrong"]] }); assert.equal(one.closed, true); assert.equal(seen.length, count); assert.equal(errors.length, 1);
  jest.advanceTimersByTime(1000); await flushRequests(); const two = TestEventSource.instances[1]; assert.match(two.url, /after=30/);
  // No SSE base on the new stream, regardless of whether the detail GET finished.
  frame(two, 35, { base: 30, changes: [] }); assert.equal(two.closed, true);
  jest.advanceTimersByTime(1000); await flushRequests(); const three = TestEventSource.instances[2];
  frame(three, 2, { run: current }); frame(three, 5, { base: 2, changes: [[["steps",0,"message"],"set","fresh"]] });
  assert.equal(seen.at(-1)?.steps[0].message, "fresh");
  frame(one, 36, { run: record }); assert.equal(seen.at(-1)?.status, "running");
  frame(three, 6, { run: record }); assert.equal(seen.at(-1)?.status, "completed"); assert.equal(three.closed, true);
});
test("run deltas handle deleted reviews, reordered steps and truncated items without creating array holes", () => {
  const a = { runId, pendingReview: { id: "one" }, steps: [{ stepId: "a", items: [{ index: 1, status: "running" }, { index: 2, status: "running" }] }, { stepId: "b" }] };
  const b = { runId, steps: [{ stepId: "a", items: [{ index: 1, status: "completed" }] }, { stepId: "c" }] };
  assert.deepEqual(applyRunWire(a, diffRunWire(a, b)), b); assert.equal(a.steps[0].items?.length, 2); assert.ok(a.pendingReview);
  assert.equal(applyRunWire(a, [[["steps",1000000000],"set",{ stepId: "hole" }]]), undefined);
  assert.equal(applyRunWire(a, [[["runId"],"set","other"]]), undefined);
  assert.equal(applyRunWire(a, [[["steps",0,"items"],"trim",40]]), undefined);
});

test("audioCppTts schema validates valid responses and rejects malformed payloads", () => {
  const settings = {
    id: "audiocpp-tts",
    format: "zane-studio.audiocpp-tts/v1",
    revision: 2,
    enabled: true,
    executablePath: "D:/soft/audio-cpp/audiocpp_cli.exe",
    voxcpm2ModelPath: "D:/soft/audio-cpp/models/VoxCPM2-GGUF/voxcpm2-q8_0.gguf",
    ming3TtsModelPath: "",
    defaultFamily: "",
    activeFamily: "voxcpm2",
    backend: "cuda",
    device: 0,
    timeoutSeconds: 900,
    configured: true,
    nextAction: "check_audiocpp_tts_settings",
  };
  assert.deepEqual(audioCppTtsSettingsSchema.parse(settings), settings);
  assert.throws(() => audioCppTtsSettingsSchema.parse({ ...settings, format: "wrong" }));

  const readiness = {
    revision: 2,
    configured: true,
    enabled: true,
    ready: true,
    executableExists: true,
    voxcpm2ModelExists: true,
    ming3TtsModelExists: false,
    defaultFamily: "",
    activeFamily: "voxcpm2",
    version: "audio.cpp 0.9.8",
    checks: [{ code: "voxcpm2_model", status: "pass", message: "VoxCPM2 模型存在" }],
  };
  assert.deepEqual(audioCppTtsReadinessSchema.parse(readiness), readiness);
  assert.throws(() => audioCppTtsReadinessSchema.parse({ ...readiness, checks: "bad" }));
});
