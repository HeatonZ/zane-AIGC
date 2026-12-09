import assert from "node:assert/strict";
import test from "node:test";
import type { TestContext } from "node:test";
import express from "express";
import http from "node:http";
import { createRunRouter } from "./runRoutes.js";
import { harness, id, submission, deferred, until, workflow } from "../testing/testSupport.js";
import type { RunService } from "../services/runService.js";
import type { RunRecord, SavedSettings } from "../domain/types.js";
import { applyRunWire } from "../domain/runStreamDelta.js";
import { HttpError } from "../errors.js";

interface SseLifecycleTrace {
  requestAborted: boolean;
  requestClosed: boolean;
  responseFinished: boolean;
  responseClosed: boolean;
  backpressured: boolean;
}
async function listen(t: TestContext, service: RunService, settings: SavedSettings, onSseTrace?: (trace: SseLifecycleTrace, res: express.Response) => void, identity?: { id: string; username: string; displayName: string }, resolveSubmitter?: (userId: string) => { userId: string; username: string; displayName: string } | undefined) {
  const app = express();
  app.use((request, response, next) => {
    if (request.path.endsWith("/events") && onSseTrace) {
      const trace: SseLifecycleTrace = { requestAborted: false, requestClosed: false, responseFinished: false, responseClosed: false, backpressured: false };
      request.once("aborted", () => { trace.requestAborted = true; });
      request.once("close", () => { trace.requestClosed = true; });
      response.once("finish", () => { trace.responseFinished = true; });
      response.once("close", () => { trace.responseClosed = true; });
      const write = response.write.bind(response);
      response.write = ((...args: Parameters<typeof response.write>) => {
        const accepted = write(...args);
        if (!accepted) trace.backpressured = true;
        return accepted;
      }) as typeof response.write;
      onSseTrace(trace, response);
    }
    next();
  });
  app.use(express.json());
  app.use((_request, response, next) => { if (identity) { response.locals.identity = identity; response.locals.authorizeAdmin = () => {}; } next(); });
  app.use(createRunRouter(service, async () => settings, resolveSubmitter));
  app.use((error: unknown, _request: express.Request, response: express.Response, _next: express.NextFunction) => {
    response.status(error instanceof HttpError ? error.status : 500).json({ error: String(error), code: error instanceof HttpError ? error.code : "INTERNAL_ERROR" });
  });
  const server = app.listen(0, "127.0.0.1");
  await new Promise<void>((resolve) => server.once("listening", resolve));
  t.after(() => new Promise<void>((resolve) => { server.close(() => resolve()); server.closeAllConnections(); }));
  return `http://127.0.0.1:${(server.address() as { port: number }).port}`;
}

function frames(text: string): Array<{ id: number; data: { event: { type: string; sequence?: number }; run?: RunRecord; format?: string; base?: number; changes?: unknown } }> {
  return text.split("\n\n").filter((part) => part.startsWith("id:")).map((part) => ({ id: Number(part.split("\n")[0].slice(4)), data: JSON.parse(part.split("\n").find((line) => line.startsWith("data:"))!.slice(6)) }));
}

test("v1 异步提交返回 202；SSE 重连按 Last-Event-ID 回放且单调有序", async (t) => {
  const gate = deferred<void>();
  const { service, store, settings } = await harness(t, { executor: { kind: "fake", async execute() { await gate.promise; return { value: "done" }; } } });
  await service.start();
  const base = await listen(t, service, settings);
  const response = await fetch(`${base}/api/v1/runs`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(submission(id("sse"))) });
  assert.equal(response.status, 202);
  assert.equal((await response.json() as { status: string }).status, "queued");
  const controller = new AbortController();
  const live = await fetch(`${base}/api/v1/runs/${id("sse")}/events`, { signal: controller.signal });
  assert.match(live.headers.get("content-type")!, /text\/event-stream/);
  const reader = live.body!.getReader();
  const first = await reader.read();
  const firstFrame = frames(new TextDecoder().decode(first.value))[0];
  assert.ok(firstFrame.data.run);
  controller.abort();
  await reader.cancel().catch(() => undefined);
  gate.resolve();
  await service.wait(settings.projectDirectory, id("sse"));
  const replay = await fetch(`${base}/api/v1/runs/${id("sse")}/events`, { headers: { "Last-Event-ID": String(firstFrame.id) } });
  const events = frames(await replay.text());
  assert.equal(events.at(-1)?.data.run?.status, "completed");
  assert.ok(events.some((event) => event.data.event.type === "run.completed"));
  assert.ok(events.every((event, index) => event.id >= firstFrame.id && (!index || event.id >= events[index - 1].id)));
  const history = await fetch(`${base}/api/v1/runs/${id("sse")}/events/history?after=${firstFrame.id}`).then((result) => result.json()) as { events: unknown[] };
  assert.deepEqual(history.events, store.events(settings.projectDirectory, id("sse"), firstFrame.id));
  await until(() => service.metrics().subscribers === 0);
});

for (const compact of [false, true]) test("人工确认后大运行快照不会因 SSE 写入背压主动断开 " + (compact ? "delta" : "legacy"), async (t) => {
  const gate = deferred<void>(); let continuationStarted = false; let lifecycle: SseLifecycleTrace | undefined;
  const h = await harness(t, { executor: { kind: "fake", async execute(context) {
    if (context.step.id === "reviewed") return { value: "x".repeat(40 * 1024) };
    continuationStarted = true; await gate.promise; return { value: "continued" };
  } } });
  await h.service.start(); const base = await listen(t, h.service, h.settings, trace => { lifecycle = trace; });
  const definition = workflow([
    { id: "reviewed", name: "待确认步骤", kind: "fake", inputs: [], outputs: [{ key: "value", type: "text" }], review: { enabled: true } },
    { id: "continuation", name: "确认后步骤", kind: "fake", inputs: [], outputs: [{ key: "value", type: "text" }] },
  ]);
  const accepted = await h.service.submit(submission(id("sse-review-large"), definition));
  const waiting = await h.service.wait(h.settings.projectDirectory, accepted.runId);
  assert.equal(waiting.status, "waiting"); assert.ok(waiting.pendingReview);
  const streamUrl = base + "/api/v1/runs/" + accepted.runId + "/events" + (compact ? "?format=delta-v1" : "");
  const beforeReview = frames(await (await fetch(streamUrl)).text());
  assert.equal(beforeReview.at(-1)?.data.run?.status, "waiting");
  const reviewed = await fetch(`${base}/api/v1/runs/${accepted.runId}/review`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ reviewId: waiting.pendingReview!.id, action: "approve" }) });
  assert.equal(reviewed.status, 202);
  await until(() => continuationStarted);

  const controller = new AbortController(); const live = await fetch(streamUrl, { signal: controller.signal, headers: { "Last-Event-ID": String(beforeReview.at(-1)!.id) } });
  const reader = live.body!.getReader();
  try {
    const first = await reader.read(); assert.ok(first.value);
    if (compact) {
      const decoder = new TextDecoder(); let frame = decoder.decode(first.value, { stream: true });
      while (!frame.includes("\n\n")) { const chunk = await reader.read(); assert.ok(chunk.value); frame += decoder.decode(chunk.value, { stream: true }); }
      const fresh = frames(frame.slice(0, frame.indexOf("\n\n") + 2))[0];
      assert.equal(fresh.data.event.type, "run.snapshot"); assert.equal(fresh.data.run?.status, "running");
      assert.equal(fresh.data.run.pendingReview, undefined); assert.ok(fresh.id > beforeReview.at(-1)!.id);
    }
    let streamEnded = false;
    const drain = (async () => { while (true) { const next = await reader.read(); if (next.done) { streamEnded = true; return; } } })();
    await new Promise(resolve => setTimeout(resolve, 50));
    assert.equal(lifecycle?.backpressured, true, "人工确认回放的大快照应覆盖 Node 响应高水位，验证 drain 路径");
    assert.equal(streamEnded, false, "活动运行的 SSE 应保持连接，而不是把 write() 返回 false 当成断线");
    assert.equal(lifecycle?.requestAborted, false);
    assert.equal(lifecycle?.responseFinished, false, "服务端不应仅因 write() 返回 false 就正常结束 SSE 响应");
    assert.equal(lifecycle?.responseClosed, false, "背压期间响应不能提前关闭");
    controller.abort(); await reader.cancel().catch(() => undefined); await drain.catch(() => undefined);
  } finally { gate.resolve(); controller.abort(); }
  await h.service.wait(h.settings.projectDirectory, accepted.runId);
});

test("旧同步接口断开 HTTP 连接也不会取消执行", async (t) => {
  const gate = deferred<void>(); let executing = false;
  const { service, settings } = await harness(t, { executor: { kind: "fake", async execute() { executing = true; await gate.promise; return { value: "done" }; } } });
  await service.start(); const base = await listen(t, service, settings);
  const request = http.request(`${base}/api/workflows/run`, { method: "POST", headers: { "Content-Type": "application/json" } });
  request.on("error", () => {});
  request.end(JSON.stringify(submission(id("http-disconnect"))));
  await until(() => executing);
  request.destroy(); gate.resolve();
  assert.equal((await service.wait(settings.projectDirectory, id("http-disconnect"))).status, "completed");
});

test("运行记录归属来自已验证身份，管理员列表和详情显示稳定提交人", async (t) => {
  const { service, store, settings } = await harness(t);
  const identity = { id: id("verified-submitter"), username: "alice", displayName: "Alice" };
  const base = await listen(t, service, settings, undefined, identity, userId => userId === identity.id ? { userId: identity.id, username: identity.username, displayName: identity.displayName } : undefined);
  const runId = id("verified-submitter-run");
  const response = await fetch(`${base}/api/v1/runs`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ...submission(runId), ownerUserId: "spoofed", submitter: { userId: "spoofed", username: "intruder", displayName: "Intruder" } }) });
  assert.equal(response.status, 202);
  const accepted = store.getRun(settings.projectDirectory, runId)!;
  assert.equal(accepted.ownerUserId, identity.id);
  assert.deepEqual(accepted.submitter, { userId: identity.id, username: identity.username, displayName: identity.displayName });
  const page = await fetch(`${base}/api/v1/runs?limit=10`).then(response => response.json()) as { runs: Array<{ runId: string; ownerUserId?: string; submitter?: unknown }> };
  assert.equal(page.runs.find(run => run.runId === runId)?.ownerUserId, identity.id);
  assert.deepEqual(page.runs.find(run => run.runId === runId)?.submitter, accepted.submitter);
  const detail = await fetch(`${base}/api/v1/runs/${runId}`).then(response => response.json()) as RunRecord;
  assert.deepEqual(detail.submitter, accepted.submitter);

  const legacy = { ...accepted, runId: id("legacy-submitter-run"), ownerUserId: identity.id, submitter: undefined, status: "completed" as const };
  store.importRun(settings.projectDirectory, legacy);
  const legacyDetail = await fetch(`${base}/api/v1/runs/${legacy.runId}`).then(response => response.json()) as RunRecord;
  assert.deepEqual(legacyDetail.submitter, accepted.submitter, "legacy owned runs resolve display name without rewriting their record");
  assert.equal(store.getRun(settings.projectDirectory, legacy.runId)?.submitter, undefined);
});

test("游标分页以时间和 ID 稳定排序，支持筛选且无重复遗漏", async (t) => {
  const { service, store, settings } = await harness(t);
  const seed = await service.submit(submission(id("seed")));
  for (let index = 0; index < 7; index++) store.importRun(settings.projectDirectory, { ...seed, runId: id(`page-${index}`), status: "completed", sceneId: "page-scene", createdAt: "2026-09-30T00:00:00.000Z" });
  const base = await listen(t, service, settings);
  const found: string[] = []; let cursor: string | undefined;
  do {
    const page: { runs: Array<{ runId: string }>; nextCursor?: string } = await fetch(`${base}/api/v1/runs?limit=2&status=completed&sceneId=page-scene${cursor ? `&cursor=${cursor}` : ""}`).then((response) => response.json()) as never;
    found.push(...page.runs.map((run) => run.runId)); cursor = page.nextCursor;
  } while (cursor);
  assert.equal(found.length, 7); assert.equal(new Set(found).size, 7);
  assert.deepEqual(found, [...found].sort().reverse());
  assert.equal((await fetch(`${base}/api/v1/runs?cursor=broken`)).status, 400);
  assert.equal((await fetch(`${base}/api/v1/runs?limit=0`)).status, 400);
  assert.equal((await fetch(`${base}/api/v1/runs?status=invalid`)).status, 400);
  assert.equal((await fetch(`${base}/api/v1/runs/${id("missing")}/events`)).status, 404);
});

test("运行记录按关键字搜索，且游标绑定筛选条件", async (t) => {
  const { service, store, settings } = await harness(t);
  const seed = await service.submit(submission(id("search-seed")));
  const rows = [
    { runId: id("search-a"), runTitle: "棕色针织衫_首帧v7", workflowName: "gpt image流程", error: undefined },
    { runId: id("search-b"), runTitle: "AZKi 抱枕 100%完成", workflowName: "二次元抱枕生图（单角色）", error: undefined },
    { runId: id("search-c"), runTitle: "失败的批次", workflowName: "gpt image流程", error: "EPERM: operation not permitted, rename" },
  ];
  for (const row of rows) store.importRun(settings.projectDirectory, { ...seed, ...row, status: "completed", sceneId: "search-scene", createdAt: "2026-09-30T00:00:00.000Z" });
  const base = await listen(t, service, settings);
  const page = async (query: string) => fetch(`${base}/api/v1/runs?limit=50&sceneId=search-scene&${query}`).then((response) => response.json() as Promise<{ runs: Array<{ runId: string }>; nextCursor?: string }>);

  assert.deepEqual((await page("q=" + encodeURIComponent("针织衫"))).runs.map((run) => run.runId), [id("search-a")], "按运行标题命中");
  assert.deepEqual((await page("q=" + encodeURIComponent("抱枕"))).runs.map((run) => run.runId), [id("search-b")], "按流程名命中");
  assert.deepEqual((await page("q=EPERM")).runs.map((run) => run.runId), [id("search-c")], "按错误命中");
  assert.deepEqual((await page("q=" + encodeURIComponent("100%"))).runs.map((run) => run.runId), [id("search-b")], "% 按字面匹配而不是通配");
  assert.deepEqual((await page("q=" + encodeURIComponent("%"))).runs.map((run) => run.runId), [id("search-b")], "单独的 % 只命中字面含 % 的记录，不匹配全部");
  assert.deepEqual((await page("q=" + encodeURIComponent(id("search-a").slice(0, 8)))).runs.map((run) => run.runId), [id("search-a")], "按运行编号前缀命中");
  assert.deepEqual((await page("q=" + encodeURIComponent("不存在"))).runs, []);
  assert.equal((await fetch(`${base}/api/v1/runs?q=${"x".repeat(201)}`)).status, 400);

  const first = await page("q=" + encodeURIComponent("gpt image"));
  assert.equal(first.runs.length, 2);
  // 游标绑定 q/status/sceneId：换关键字后沿用旧游标必须拒绝，而不是静默拼接两份结果。
  const reused = await fetch(`${base}/api/v1/runs?sceneId=search-scene&q=${encodeURIComponent("抱枕")}&cursor=${encodeURIComponent(first.nextCursor ?? "")}`);
  assert.equal(reused.status, 400);
  assert.equal((await reused.json() as { code?: string }).code, "INVALID_RUN_CURSOR");
  assert.equal((await fetch(`${base}/api/v1/runs?sceneId=search-scene&q=${encodeURIComponent("gpt")}&cursor=broken`)).status, 400);
});


test("局部重做 HTTP：预览无生成副作用，提交 202 且原版本保留", async (t) => {
  let calls = 0;
  const h = await harness(t, { executor: { kind: "fake", async execute() { calls++; return { value: "原结果" }; } } });
  await h.service.start(); const base = await listen(t, h.service, h.settings);
  const initial = await h.service.submit(submission(id("rerun-http-source")));
  const original = await h.service.wait(h.settings.projectDirectory, initial.runId); calls = 0;
  const changes = { outputOverrides: [{ stepId: "first", outputs: { value: "修订结果" } }] };
  const preview = await fetch(base + "/api/v1/runs/" + original.runId + "/rerun/preview", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ changes }) });
  assert.equal(preview.status, 200); assert.equal(calls, 0);
  assert.equal((await preview.json() as { steps: Array<{ action: string }> }).steps[0].action, "replace");
  const response = await fetch(base + "/api/v1/runs/" + original.runId + "/rerun", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ changes, runId: id("rerun-http-revised") }) });
  assert.equal(response.status, 202);
  const revised = await h.service.wait(h.settings.projectDirectory, id("rerun-http-revised"));
  assert.equal(revised.outputs[0].value, "修订结果"); assert.equal(revised.rerunFromRunId, original.runId); assert.equal(calls, 0);
  assert.equal((await h.service.getRun(h.settings.projectDirectory, original.runId))!.outputs[0].value, "原结果");
  const missing = await fetch(base + "/api/v1/runs/" + id("missing-rerun") + "/rerun/preview", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ changes }) });
  assert.equal(missing.status, 404);
});

test("读取提交准备中的运行返回可重试状态，而不是错误地报告不存在", async t => {
  const h = await harness(t); const gate = deferred<void>(); let entered = false;
  const { RunService: Service } = await import("../services/runService.js");
  const service = new Service({ store: h.store, executors: h.executors, loadSettings: async () => h.settings,
    async resolveAssets(_project, _workflow, values) { entered = true; await gate.promise; return values; } });
  t.after(() => service.shutdown(0)); const base = await listen(t, service, h.settings);
  const runId = id("reading-preparing-run"); const pending = service.submit(submission(runId));
  await until(() => entered);
  try {
    const response = await fetch(base + "/api/v1/runs/" + runId);
    assert.equal(response.status, 409); assert.equal(response.headers.get("retry-after"), "1");
    assert.match((await response.json() as { error: string }).error, /准备素材/);
  } finally { gate.resolve(); }
  await pending;
  assert.equal((await fetch(base + "/api/v1/runs/" + runId)).status, 200);
  assert.equal((await fetch(base + "/api/v1/runs/" + id("genuinely-missing"))).status, 404);
});

test("opt-in incremental SSE preserves every observed state on a 24-item serial run; old wire stays full", async t => {
  const gate = deferred<void>(); let calls = 0;
  const h = await harness(t, { executor: { kind: "fake", async execute({ inputValues }) {
    calls++; if (calls === 1) await gate.promise;
    return { value: inputValues["iteration.item"] };
  } } });
  await h.service.start(); const base = await listen(t, h.service, h.settings);
  const definition = workflow([{ id: "loop", name: "逐项", kind: "fake",
    execution: { mode: "for_each", sourceRef: "input.items", maxConcurrency: 1 }, outputs: [{ key: "value", type: "json" }] }]);
  definition.inputs = [{ key: "items", type: "json", required: true }, { key: "seed", type: "text", required: true }];
  definition.outputs[0].type = "json";
  const items = Array.from({ length: 24 }, (_, i) => i + 1), seed = "fixed-text-" + "x".repeat(16 * 1024 - 11);
  assert.equal(Buffer.byteLength(seed), 16 * 1024);
  const runId = id("stream-wire-24");
  const url = base + "/api/v1/runs/" + runId + "/events";
  await h.service.submit(submission(runId, definition, { items, seed })); await until(() => calls === 1);
  let oldBody!: string, newBody!: string;
  try {
    const [legacy, delta] = await Promise.all([fetch(url), fetch(url + "?format=delta-v1")]);
    assert.equal(delta.status, 200); gate.resolve();
    [oldBody, newBody] = await Promise.all([legacy.text(), delta.text()]);
  } finally { gate.resolve(); }
  const old = frames(oldBody), fresh = frames(newBody), bySeq = new Map(old.map(frame => [frame.id, frame.data.run]));
  assert.ok(old.length >= 24); assert.equal(old.length, fresh.length);
  assert.ok(old.every(frame => frame.data.run?.inputValues.seed === seed));
  assert.equal(fresh.filter(frame => frame.data.run).length, 2);
  assert.equal(fresh[0].data.run?.inputValues.seed, seed); assert.equal(fresh.at(-1)?.data.run?.inputValues.seed, seed);
  let previous = -1, reconstructed: RunRecord | undefined;
  for (const { id: seq, data } of fresh) {
    assert.ok(seq > previous); assert.equal(data.format, "delta-v1");
    if (data.run) reconstructed = data.run;
    else {
      assert.equal(data.base, previous); assert.ok(reconstructed); assert.ok(!JSON.stringify(data).includes(seed));
      reconstructed = applyRunWire(reconstructed, data.changes);
    }
    assert.deepEqual(reconstructed, bySeq.get(seq), "frame " + seq + " diverged from the legacy sender");
    previous = seq;
  }
  assert.equal(calls, 24); assert.equal(reconstructed?.status, "completed");
  assert.deepEqual(reconstructed.steps[0].outputs?.value, items);
  assert.ok(Buffer.byteLength(newBody) < Buffer.byteLength(oldBody) / 2);
  t.diagnostic("SSE fixture, 24×serial, fixed 16384 bytes: legacy " + old.length + " full / " + Buffer.byteLength(oldBody)
    + " bytes; delta " + fresh.length + " frames, 2 full / " + Buffer.byteLength(newBody) + " bytes");
  // Cursors do not identify historical run state. Both old and impossible future cursors re-anchor without replaying stale patches.
  for (const cursor of [fresh[0].id, previous + 10000]) {
    const resumed = frames(await (await fetch(url + "?format=delta-v1", { headers: { "Last-Event-ID": String(cursor) } })).text());
    assert.equal(resumed.length, 1); assert.equal(resumed[0].id, previous); assert.equal(resumed[0].data.event.type, "run.snapshot");
    assert.deepEqual(resumed[0].data.run, reconstructed);
  }
});

test("compact SSE bounds a stalled client; durable run remains readable on reconnect", async t => {
  const gate = deferred<void>(); let started = false, stall = true;
  const h = await harness(t, { executor: { kind: "fake", async execute() { started = true; await gate.promise; return { value: "Z".repeat(1100 * 1024) }; } } });
  await h.service.start();
  const url = await listen(t, h.service, h.settings, (_trace, res) => {
    if (!stall) return;
    const write = res.write.bind(res);
    // First frame is tiny, so the real transport has no drain scheduled. Simulate its high-water return deterministically.
    res.write = ((...args: Parameters<typeof res.write>) => { write(...args); return false; }) as typeof res.write;
  }) + "/api/v1/runs/" + id("slow-compact") + "/events?format=delta-v1";
  await h.service.submit(submission(id("slow-compact"))); await until(() => started);
  const stalled = await fetch(url); gate.resolve(); const first = frames(await stalled.text());
  assert.equal(first.length, 1); assert.equal(first[0].data.run?.status, "running");
  assert.equal((await h.service.wait(h.settings.projectDirectory, id("slow-compact"))).status, "completed");
  await until(() => h.service.metrics().subscribers === 0);
  stall = false;
  const resumed = frames(await (await fetch(url + "&after=" + first[0].id)).text());
  assert.equal(resumed.length, 1); assert.equal(resumed[0].data.run?.status, "completed");
  assert.equal((resumed[0].data.run.outputs[0].value as string).length, 1100 * 1024);
});
