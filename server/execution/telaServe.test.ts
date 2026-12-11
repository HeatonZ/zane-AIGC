import assert from "node:assert/strict";
import { open, mkdtemp, readFile, readdir, rm, writeFile } from "node:fs/promises";
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import os from "node:os";
import path from "node:path";
import { test, type TestContext } from "node:test";
import { HttpError } from "../errors.js";
import { TelaServeManager, TelaServeUnavailableError, fetchTelaBinary, fetchTelaJson, serveStartupArgs, type TelaServeProcess, type TelaServeRequest, type TelaServeUpscaleRequest } from "./telaServe.js";

type FakeServeOptions = { freeStatus?: number; renderDelayMs?: number; healthStatus?: number };
type FakeLaunch = { calls: number; configs: { executable: string; modelsPath: string; device: number; startTimeoutMs: number; startupOptions: string[] }[] };

function request(overrides: Partial<TelaServeRequest> = {}): TelaServeRequest {
  return {
    role: "ref2va", executable: "tela.exe", modelsPath: "models", device: 0,
    prompt: "prompt", out: "out.mp4", refs: [], options: ["checkpoint=a"],
    startupOptions: ["checkpoint=startup"],
    modelSignature: "a", vramBudget: "auto", timeoutMs: 5000, idleFreeSeconds: 0,
    ...overrides,
  };
}

async function fakeServe(t: TestContext, options: FakeServeOptions = {}) {
  const requests: { path: string; body?: Record<string, unknown> }[] = [];
  let freeCalls = 0;
  let stopped = 0;
  const timers = new Set<NodeJS.Timeout>();
  const server = createServer((req, res) => {
    const chunks: Buffer[] = [];
    req.on("data", chunk => chunks.push(chunk));
    req.on("end", () => {
      const raw = Buffer.concat(chunks).toString("utf8");
      const body = raw ? JSON.parse(raw) as Record<string, unknown> : undefined;
      requests.push({ path: req.url ?? "", body });
      if (req.url === "/health") {
        res.writeHead(options.healthStatus ?? 200, { "content-type": "application/json" });
        res.end(JSON.stringify({ ok: (options.healthStatus ?? 200) === 200, ready: (options.healthStatus ?? 200) === 200 }));
        return;
      }
      if (req.url === "/free") {
        freeCalls += 1;
        res.writeHead(options.freeStatus ?? 200, { "content-type": "application/json" });
        res.end(JSON.stringify({ ok: (options.freeStatus ?? 200) === 200 }));
        return;
      }
      if (req.url === "/render") {
        const timer = setTimeout(() => {
          timers.delete(timer);
          res.writeHead(200, { "content-type": "application/json" });
          res.end(JSON.stringify({ ok: true }));
        }, options.renderDelayMs ?? 0);
        timers.add(timer);
        return;
      }
      res.writeHead(404).end("{}");
    });
  });
  await new Promise<void>(resolve => server.listen(0, "127.0.0.1", resolve));
  const port = (server.address() as { port: number }).port;
  let closed = false;
  let closeResolve!: () => void;
  const closedPromise = new Promise<void>(resolve => { closeResolve = resolve; });
  const process: TelaServeProcess = {
    pid: 4321,
    port,
    closed: closedPromise,
    stop: async () => {
      stopped += 1;
      if (closed) return;
      closed = true;
      for (const timer of timers) clearTimeout(timer);
      timers.clear();
      server.closeAllConnections();
      await new Promise<void>(resolve => server.close(() => resolve()));
      closeResolve();
    },
    logs: () => ({ stdout: "", stderr: "" }),
  };
  t.after(async () => { await process.stop(); });
  return { process, requests, get freeCalls() { return freeCalls; }, get stopped() { return stopped; } };
}

test("serve 懒启动、同角色复用，切角色先 free 再发送完整选项", async t => {
  const fake = await fakeServe(t);
  let launches = 0;
  const receipts: { pid: number; port: number }[] = [];
  const manager = new TelaServeManager({
    launch: async () => { launches += 1; return fake.process; },
    startTimeoutMs: 1000,
    log: () => {},
  });
  try {
    await manager.render(request({ onSpawn: async receipt => { receipts.push(receipt); } }));
    await manager.render(request({ onSpawn: async receipt => { receipts.push(receipt); } }));
    assert.equal(launches, 1);
    assert.equal(fake.freeCalls, 0);
    assert.deepEqual(receipts, [{ pid: 4321, port: fake.process.port }, { pid: 4321, port: fake.process.port }]);
    const renders = fake.requests.filter(item => item.path === "/render");
    assert.equal(renders.length, 2);
    assert.deepEqual(renders[0]?.body?.options, ["checkpoint=a"]);
    assert.deepEqual(renders[1]?.body?.options, ["checkpoint=a"]);

    await manager.render(request({ role: "image", modelSignature: "b", options: ["checkpoint=b", "image-vae=b"] }));
    assert.equal(fake.freeCalls, 1);
    assert.deepEqual(fake.requests.filter(item => item.path === "/render").at(-1)?.body?.options, ["checkpoint=b", "image-vae=b"]);
  } finally {
    await manager.stop();
  }
  assert.equal(fake.stopped, 1);
});

test("启动失败在发送 render 前抛出可回退错误", async () => {
  const manager = new TelaServeManager({ launch: async () => { throw new Error("spawn failed"); }, startTimeoutMs: 50, log: () => {} });
  await assert.rejects(manager.render(request()), TelaServeUnavailableError);
});

test("懒启动把当前角色模型传给 serve 启动参数，切角色时新进程使用新模型", async t => {
  const first = await fakeServe(t);
  const second = await fakeServe(t);
  const launches: FakeLaunch = { calls: 0, configs: [] };
  const manager = new TelaServeManager({
    launch: async config => {
      launches.calls += 1;
      launches.configs.push(config);
      return launches.calls === 1 ? first.process : second.process;
    },
    startTimeoutMs: 1000,
    log: () => {},
  });
  try {
    await manager.render(request({ startupOptions: ["checkpoint=video", "lora=video"] }));
    assert.equal(launches.calls, 1);
    assert.deepEqual(launches.configs[0]?.startupOptions, ["checkpoint=video", "lora=video"]);

    await manager.stop();
    manager.resume();
    await manager.render(request({ role: "image", startupOptions: ["checkpoint=image"], modelSignature: "b" }));
    assert.equal(launches.calls, 2);
    assert.deepEqual(launches.configs[1]?.startupOptions, ["checkpoint=image"]);
  } finally {
    await manager.stop();
  }
});

test("健康检查超时在发送 render 前抛出可回退错误并停止进程", async t => {
  const fake = await fakeServe(t, { healthStatus: 503 });
  const manager = new TelaServeManager({ launch: async () => fake.process, startTimeoutMs: 100, log: () => {} });
  await assert.rejects(manager.render(request()), TelaServeUnavailableError);
  assert.equal(fake.stopped, 1);
});

test("取消会停止 serve 且不把部分结果当成功", async t => {
  const fake = await fakeServe(t, { renderDelayMs: 5000 });
  const manager = new TelaServeManager({ launch: async () => fake.process, startTimeoutMs: 1000, log: () => {} });
  const controller = new AbortController();
  const pending = manager.render(request({ signal: controller.signal, timeoutMs: 10000 }));
  while (!fake.requests.some(item => item.path === "/render")) await new Promise(resolve => setTimeout(resolve, 10));
  controller.abort();
  await assert.rejects(pending, { name: "AbortError" });
  assert.equal(fake.stopped, 1);
});

test("超时会停止 serve 并返回超时错误", async t => {
  const fake = await fakeServe(t, { renderDelayMs: 5000 });
  const manager = new TelaServeManager({ launch: async () => fake.process, startTimeoutMs: 1000, log: () => {} });
  await assert.rejects(manager.render(request({ timeoutMs: 50 })), { code: "TELA_PROCESS_TIMEOUT" });
  assert.equal(fake.stopped, 1);
});

test("空闲计时器释放显存且 freeIfIdle 幂等", async t => {
  const fake = await fakeServe(t);
  const manager = new TelaServeManager({ launch: async () => fake.process, startTimeoutMs: 1000, log: () => {} });
  try {
    await manager.render(request({ idleFreeSeconds: 0.02 }));
    await new Promise(resolve => setTimeout(resolve, 80));
    assert.equal(fake.freeCalls, 1);
    await manager.freeIfIdle();
    assert.equal(fake.freeCalls, 1);
  } finally {
    await manager.stop();
  }
});

test("运行期间空闲计时器延后释放，队列清空后才 free", async t => {
  const fake = await fakeServe(t);
  let active = true;
  const manager = new TelaServeManager({ launch: async () => fake.process, startTimeoutMs: 1000, isRunActive: () => active, log: () => {} });
  try {
    await manager.render(request({ idleFreeSeconds: 0.02 }));
    await new Promise(resolve => setTimeout(resolve, 80));
    assert.equal(fake.freeCalls, 0);
    active = false;
    await new Promise(resolve => setTimeout(resolve, 80));
    assert.equal(fake.freeCalls, 1);
  } finally {
    await manager.stop();
  }
});

test("重新开启后可懒启动新的 serve", async t => {
  const fake = await fakeServe(t);
  let launches = 0;
  let process = fake.process;
  const manager = new TelaServeManager({
    launch: async () => { launches += 1; if (launches > 1) process = (await fakeServe(t)).process; return process; },
    startTimeoutMs: 1000,
    log: () => {},
  });
  try {
    await manager.render(request());
    await manager.stopWhenIdle();
    assert.equal(fake.stopped, 1);
    manager.resume();
    await manager.render(request());
    assert.equal(launches, 2);
  } finally {
    await manager.stop();
    await process.stop();
  }
});

test("freeIfIdle 忙碌时跳过，失败只告警并停止 serve", async t => {
  const fake = await fakeServe(t, { freeStatus: 500 });
  const warnings: string[] = [];
  const manager = new TelaServeManager({
    launch: async () => fake.process,
    startTimeoutMs: 1000,
    log: (level, event) => { if (level === "warn") warnings.push(event); },
  });
  await manager.render(request());
  await manager.freeIfIdle();
  assert.equal(fake.freeCalls, 1);
  assert.ok(warnings.includes("tela.serve.free_failed"));
  assert.equal(fake.stopped, 1);
});

test("freeIfIdle 在渲染进行中跳过后，渲染结束再释放", async t => {
  const fake = await fakeServe(t, { renderDelayMs: 200 });
  const manager = new TelaServeManager({ launch: async () => fake.process, startTimeoutMs: 1000, log: () => {} });
  try {
    const pending = manager.render(request());
    while (!fake.requests.some(item => item.path === "/render")) await new Promise(resolve => setTimeout(resolve, 10));
    await manager.freeIfIdle();
    assert.equal(fake.freeCalls, 0);
    await pending;
    await manager.freeIfIdle();
    assert.equal(fake.freeCalls, 1);
  } finally {
    await manager.stop();
  }
});

test("stopWhenIdle 忙碌时延后停止，阻止后续 serve 渲染", async t => {
  const fake = await fakeServe(t, { renderDelayMs: 150 });
  let launches = 0;
  const manager = new TelaServeManager({ launch: async () => { launches += 1; return fake.process; }, startTimeoutMs: 1000, log: () => {} });
  try {
    const pending = manager.render(request());
    while (!fake.requests.some(item => item.path === "/render")) await new Promise(resolve => setTimeout(resolve, 10));
    await manager.stopWhenIdle();
    assert.equal(fake.stopped, 0);
    await assert.rejects(manager.render(request()), TelaServeUnavailableError);
    await pending;
    assert.equal(fake.stopped, 1);
  } finally {
    await manager.stop();
  }
});

test("连接失败会记录 serve 日志尾部和错误码", async () => {
  const logs: { level: string; event: string; fields?: Record<string, unknown> }[] = [];
  const manager = new TelaServeManager({
    fetchJson: async url => {
      if (url.endsWith("/health")) return { status: 200, body: { ok: true, ready: true } };
      throw new Error("socket hang up");
    },
    launch: async () => ({
      pid: 9911,
      port: 52667,
      closed: new Promise(() => {}),
      stop: async () => {},
      logs: () => ({ stdout: "model loaded", stderr: "CUDA out of memory\nsecond line" }),
    }),
    startTimeoutMs: 1000,
    log: (level, event, fields) => { logs.push({ level, event, fields }); },
  });
  await assert.rejects(manager.render(request()), { code: "TELA_SERVE_FAILED" });
  const failure = logs.find(item => item.event === "tela.serve.render_failed");
  assert.equal(failure?.level, "warn");
  assert.deepEqual(failure?.fields?.pid, 9911);
  assert.deepEqual(failure?.fields?.port, 52667);
  assert.deepEqual(failure?.fields?.role, "ref2va");
  assert.deepEqual(failure?.fields?.code, "TELA_SERVE_FAILED");
  assert.match(String(failure?.fields?.error), /socket hang up/);
  assert.match(String(failure?.fields?.stderr), /CUDA out of memory/);
});

test("render 超时会记录 timeout 告警并停止 serve", async () => {
  const logs: { level: string; event: string; fields?: Record<string, unknown> }[] = [];
  let stopped = false;
  const manager = new TelaServeManager({
    fetchJson: async url => {
      if (url.endsWith("/health")) return { status: 200, body: { ok: true, ready: true } };
      throw new HttpError(504, "Tela serve 请求超时", "TELA_PROCESS_TIMEOUT");
    },
    launch: async () => ({
      pid: 9912,
      port: 52668,
      closed: new Promise(() => {}),
      stop: async () => { stopped = true; },
      logs: () => ({ stdout: "ready", stderr: "render stalled" }),
    }),
    startTimeoutMs: 1000,
    log: (level, event, fields) => { logs.push({ level, event, fields }); },
  });
  await assert.rejects(manager.render(request({ timeoutMs: 50 })), { code: "TELA_PROCESS_TIMEOUT" });
  const timeout = logs.find(item => item.event === "tela.serve.render_timeout");
  assert.equal(timeout?.level, "warn");
  assert.deepEqual(timeout?.fields?.code, "TELA_PROCESS_TIMEOUT");
  assert.match(String(timeout?.fields?.stderr), /render stalled/);
  assert.equal(stopped, true);
});

async function jsonServer(t: TestContext, handler: (req: import("node:http").IncomingMessage, res: import("node:http").ServerResponse) => void) {
  const server = createServer(handler);
  await new Promise<void>(resolve => server.listen(0, "127.0.0.1", resolve));
  const port = (server.address() as { port: number }).port;
  t.after(async () => {
    server.closeAllConnections();
    await new Promise<void>(resolve => server.close(() => resolve()));
  });
  return { url: `http://127.0.0.1:${port}`, port };
}

function readBody(req: import("node:http").IncomingMessage) {
  return new Promise<string>(resolve => {
    const chunks: Buffer[] = [];
    req.on("data", chunk => chunks.push(chunk));
    req.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
  });
}

test("Tela JSON 客户端不依赖全局 fetch 的隐藏超时", async t => {
  const server = await jsonServer(t, (req, res) => {
    void readBody(req).then(() => {
      setTimeout(() => {
        res.writeHead(200, { "content-type": "application/json" });
        res.end(JSON.stringify({ ok: true, waited: true }));
      }, 1200);
    });
  });
  const original = globalThis.fetch;
  globalThis.fetch = (async () => {
    await new Promise(resolve => setTimeout(resolve, 200));
    const error = new TypeError("fetch failed");
    (error as TypeError & { cause?: unknown }).cause = Object.assign(new Error("Headers Timeout Error"), { code: "UND_ERR_HEADERS_TIMEOUT" });
    throw error;
  }) as typeof fetch;
  t.after(() => { globalThis.fetch = original; });
  const response = await fetchTelaJson(`${server.url}/render`, { method: "POST", body: {}, timeoutMs: 20000 });
  assert.equal(response.status, 200);
  assert.equal(response.body.waited, true);
});

test("Tela JSON 客户端发送 JSON 正文和内容类型", async t => {
  let seen: { method?: string; contentType?: string; body?: string } = {};
  const server = await jsonServer(t, async (req, res) => {
    seen = { method: req.method, contentType: req.headers["content-type"], body: await readBody(req) };
    res.writeHead(200, { "content-type": "application/json" });
    res.end(JSON.stringify({ ok: true }));
  });
  await fetchTelaJson(`${server.url}/render`, { method: "POST", body: { prompt: "你好" }, timeoutMs: 5000 });
  assert.equal(seen.method, "POST");
  assert.equal(seen.contentType, "application/json");
  assert.deepEqual(JSON.parse(seen.body ?? ""), { prompt: "你好" });
});

test("Tela JSON 客户端按总时长超时返回 TELA_PROCESS_TIMEOUT", async t => {
  const server = await jsonServer(t, () => { /* never respond */ });
  const started = Date.now();
  await assert.rejects(fetchTelaJson(`${server.url}/render`, { method: "POST", body: {}, timeoutMs: 300 }), { code: "TELA_PROCESS_TIMEOUT", status: 504 });
  assert.ok(Date.now() - started < 3000);
});

test("Tela JSON 客户端按调用方取消返回 AbortError", async t => {
  const server = await jsonServer(t, () => { /* never respond */ });
  const controller = new AbortController();
  const pending = fetchTelaJson(`${server.url}/render`, { method: "POST", body: {}, timeoutMs: 20000, signal: controller.signal });
  setTimeout(() => controller.abort(), 100);
  await assert.rejects(pending, { name: "AbortError" });
});

test("Tela JSON 客户端把连接失败映射为 TELA_SERVE_FAILED", async t => {
  const server = await jsonServer(t, (_req, res) => res.end("{}"));
  const unusedPort = server.port === 65535 ? 65534 : server.port + 1;
  await assert.rejects(fetchTelaJson(`http://127.0.0.1:${unusedPort}/render`, { method: "POST", body: {}, timeoutMs: 2000 }), { code: "TELA_SERVE_FAILED" });
});

test("Tela JSON 客户端把无效 JSON 映射为 TELA_SERVE_INVALID_RESPONSE", async t => {
  const server = await jsonServer(t, (_req, res) => {
    res.writeHead(200, { "content-type": "application/json" });
    res.end("not-json");
  });
  await assert.rejects(fetchTelaJson(`${server.url}/render`, { method: "POST", body: {}, timeoutMs: 5000 }), { code: "TELA_SERVE_INVALID_RESPONSE" });
});

const png = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10, 0]);
const mp4 = Buffer.from([0, 0, 0, 16, 102, 116, 121, 112, 105, 115, 111, 109, 0, 0, 0, 1]);
const mediaRequest = (overrides: Partial<TelaServeRequest> = {}) => request({
  startupOptions: ["checkpoint=fixture", "lora=fixture-adapter"], options: ["checkpoint=fixture", "lora=fixture-adapter", "steps=4"],
  ...overrides,
});

async function mediaFixture(t: TestContext, handler: (req: IncomingMessage, res: ServerResponse, body: Record<string, unknown>) => void) {
  const calls: { method?: string; url?: string; body: Record<string, unknown> }[] = [];
  const dir = await mkdtemp(path.join(os.tmpdir(), "tela-media-test-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const server = await jsonServer(t, (req, res) => {
    void readBody(req).then(raw => {
      const body = raw ? JSON.parse(raw) as Record<string, unknown> : {};
      calls.push({ method: req.method, url: req.url, body });
      if (req.url === "/health") { res.end('{"ok":true,"ready":true}'); return; }
      handler(req, res, body);
    });
  });
  const child: TelaServeProcess = {
    pid: 12345, port: server.port, closed: new Promise(() => {}), stop: async () => {},
    logs: () => ({ stdout: "", stderr: "" }),
  };
  const manager = new TelaServeManager({ launch: async () => child, log: () => {} });
  t.after(() => manager.stop());
  return { calls, dir, out: path.join(dir, "out"), manager, child };
}

test("startup flags are loopback-only; profile changes wait for the preceding render before relaunch", async () => {
  let notify!: () => void, resume!: () => void;
  const entered = new Promise<void>(resolve => { notify = resolve; });
  const release = new Promise<void>(resolve => { resume = resolve; });
  const launches: string[][] = [];
  const events: string[] = [];
  let renders = 0;
  const manager = new TelaServeManager({
    log: () => {},
    launch: async config => {
      const index = launches.push([...config.startupOptions]);
      events.push("launch" + index);
      return { pid: 1000 + index, port: 3000 + index, closed: new Promise(() => {}),
        stop: async () => { events.push("stop" + index); }, logs: () => ({ stdout: "", stderr: "" }) };
    },
    fetchJson: async url => {
      if (url.endsWith("/render") && ++renders === 1) { notify(); await release; events.push("finished"); }
      return { status: 200, body: { ok: true } };
    },
  });
  try {
    const first = manager.render(mediaRequest({ promptNeg: "first" }));
    await entered;
    const second = manager.render(mediaRequest({ promptNeg: "second", startupOptions: ["checkpoint=fixture", "lora=other"] }));
    await Promise.resolve();
    assert.equal(launches.length, 1);
    resume();
    await Promise.all([first, second]);
    assert.deepEqual(events, ["launch1", "finished", "stop1", "launch2"]);
    assert.deepEqual(launches[1], ["checkpoint=fixture", "lora=other"]);
    const argv = serveStartupArgs({ modelsPath: "models", device: 0, port: 3000, startupOptions: ["lora=fixture=2"] });
    assert.ok(argv.includes("--allow-local-paths") && argv.includes("--allow-legacy-render"));
    assert.equal(argv[argv.indexOf("--listen") + 1], "127.0.0.1:3000");
    assert.deepEqual(argv.slice(-2), ["--lora", "fixture=2"]);
  } finally { resume(); await manager.stop(); }
});

test("v1 video submits once, honors accepted ID regardless of capabilities metadata, then polls/downloads/deletes", async t => {
  let polls = 0;
  const fixture = await mediaFixture(t, (req, res) => {
    if (req.url === "/v1/videos") { res.writeHead(202).end('{"id":"job-1","supported_apis":false}'); return; }
    if (req.method === "DELETE") { res.writeHead(204).end(); return; }
    if (req.url?.endsWith("/content")) { res.end(mp4); return; }
    res.end(JSON.stringify({ status: ++polls === 1 ? "queued" : "completed" }));
  });
  await fixture.manager.render(mediaRequest({ out: fixture.out, refs: ["ref.png"], firstFrame: "first.png",
    lastFrame: "last.png", size: "640x360", frames: 24, cfg: 2, audio: "none", seed: 1 }));
  assert.deepEqual(await readFile(fixture.out), mp4);
  assert.deepEqual(fixture.calls[1].body, { prompt: "prompt", refs: ["ref.png"], first_frame: "first.png",
    last_frame: "last.png", size: "640x360", frames: 24, cfg: 2, audio: "none", seed: 1, options: ["steps=4"] });
  assert.deepEqual(fixture.calls.slice(1).map(c => [c.method,c.url]), [
    ["POST","/v1/videos"],["GET","/v1/videos/job-1"],["GET","/v1/videos/job-1"],
    ["GET","/v1/videos/job-1/content"],["DELETE","/v1/videos/job-1"],
  ]);
});

function upscaleRequest(dir: string, out: string, overrides: Partial<TelaServeUpscaleRequest> = {}): TelaServeUpscaleRequest {
  return {
    executable: "tela.exe", modelsPath: "models", device: 0,
    refs: [path.join(dir, "source.mp4")], options: ["upscaler=relayvsr:x2"], out,
    timeoutMs: 5000, idleFreeSeconds: 0,
    ...overrides,
  };
}

test("standalone upscale uses only the local reference and fixed option, with its own video cap", async t => {
  const fixture = await mediaFixture(t, (req, res) => {
    if (req.method === "POST") res.writeHead(202).end('{"id":"relay-job"}');
    else if (req.method === "DELETE") res.writeHead(204).end();
    else if (req.url?.endsWith("/content")) res.end(mp4);
    else res.end('{"status":"completed"}');
  });
  // Scale the generation limit down so a tiny fixture exercises both sides of it.
  const manager = new TelaServeManager({ launch: async () => fixture.child, log: () => {}, maxVideoBytes: 12 });
  t.after(() => manager.stop());
  const upscale = upscaleRequest(fixture.dir, fixture.out, { maxVideoBytes: 16 });
  await manager.upscale(upscale);
  assert.deepEqual(await readFile(fixture.out), mp4);
  assert.ok(path.isAbsolute(upscale.refs[0]));
  assert.deepEqual(fixture.calls[1]?.body, { refs: [path.join(fixture.dir, "source.mp4")], options: ["upscaler=relayvsr:x2"] });
  assert.deepEqual(fixture.calls.slice(1).map(c => [c.method, c.url]), [
    ["POST", "/v1/videos"], ["GET", "/v1/videos/relay-job"],
    ["GET", "/v1/videos/relay-job/content"], ["DELETE", "/v1/videos/relay-job"],
  ]);
});

test("oversized chunked standalone content is rejected without replacing output, and its job is deleted once", async t => {
  const fixture = await mediaFixture(t, (req, res) => {
    if (req.method === "POST") res.writeHead(202).end('{"id":"relay-job"}');
    else if (req.method === "DELETE") res.writeHead(204).end();
    else if (req.url?.endsWith("/content")) { res.write(mp4); res.end("excess"); }
    else res.end('{"status":"completed"}');
  });
  await writeFile(fixture.out, "existing");
  await assert.rejects(fixture.manager.upscale(upscaleRequest(fixture.dir, fixture.out, { maxVideoBytes: 16 })), { code: "TELA_SERVE_TOO_LARGE" });
  assert.equal(await readFile(fixture.out, "utf8"), "existing");
  assert.deepEqual(await readdir(fixture.dir), ["out"]);
  assert.equal(fixture.calls.filter(c => c.method === "DELETE").length, 1);
});

test("an aborted streamed download removes its part and leaks no write handle", async t => {
  const controller = new AbortController();
  const server = await jsonServer(t, (_req, res) => {
    res.writeHead(200, { "content-type": "video/mp4" });
    res.write(mp4);
  });
  const dir = await mkdtemp(path.join(os.tmpdir(), "tela-stream-abort-test-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const part = path.join(dir, "download.part");
  const pending = fetchTelaBinary(`${server.url}/v1/videos/job-1/content`, {
    timeoutMs: 2000, maxBytes: 16, signal: controller.signal, outputPart: part,
  });
  controller.abort();
  await assert.rejects(pending, { name: "AbortError" });
  assert.deepEqual(await readdir(dir), [], "aborted part must be removed before fetch settles");
  await assert.rejects(open(part, "r"), { code: "ENOENT" });
});

test("a failed streamed download settles only after its write handle closes", async t => {
  let failRequest!: () => void;
  const failed = new Promise<void>(resolve => { failRequest = resolve; });
  const server = await jsonServer(t, (_req, res) => {
    res.writeHead(200, { "content-type": "video/mp4" });
    res.write(mp4);
    void failed.then(() => res.socket?.destroy());
  });
  const dir = await mkdtemp(path.join(os.tmpdir(), "tela-stream-abort-test-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const part = path.join(dir, "download.part");
  const pending = fetchTelaBinary(`${server.url}/v1/videos/job-1/content`, {
    timeoutMs: 2000, maxBytes: 16, outputPart: part,
  });
  while (!await readdir(dir).then(files => files.includes("download.part"))) {
    await new Promise(resolve => setTimeout(resolve, 1));
  }
  failRequest();
  await assert.rejects(pending, { code: "TELA_SERVE_FAILED" });
  await rm(part); // no lingering writer; no Windows sharing violation
});

test("standalone upscale maps only explicit unsupported submit errors to CLI fallback", async t => {
  for (const [status, body, code] of [
    [400, '{"error":{"message":"Unsupported standalone upscaler"}}', "TELA_SERVE_UNSUPPORTED"],
    [404, '{"error":"standalone upscaling is not supported"}', "TELA_SERVE_UNSUPPORTED"],
    [405, 'Unsupported standalone upscaler', "TELA_SERVE_UNSUPPORTED"],
    [400, '{"error":"standalone upscaler is unsupported."}', "TELA_SERVE_UNSUPPORTED"],
    [400, '{"error":"standalone upscaler not supported!"}', "TELA_SERVE_UNSUPPORTED"],
    [400, 'Unsupported standalone upscaler', "TELA_SERVE_UNSUPPORTED"],
    [400, '{"error":"Unsupported standalone upscaler: this input codec is unsupported"}', "TELA_SERVE_STATUS"],
    [400, '{"error":"standalone upscaler input is missing"}', "TELA_SERVE_STATUS"],
    [400, '{"error":"standalone upscaler not supported for this input codec"}', "TELA_SERVE_STATUS"],
    [404, '{"error":"codec not supported"}', "TELA_SERVE_STATUS"],
    [400, '{"id":"maybe-accepted","error":"unsupported standalone upscaler"}', "TELA_SERVE_STATUS"],
    [404, '{}', "TELA_SERVE_STATUS"],
    [405, '{"message":"method not allowed"}', "TELA_SERVE_STATUS"],
    [500, '{"error":"unsupported standalone upscaler"}', "TELA_SERVE_STATUS"],
  ] as const) {
    const fixture = await mediaFixture(t, (_req, res) => res.writeHead(status).end(body));
    await assert.rejects(fixture.manager.upscale(upscaleRequest(fixture.dir, fixture.out)), { code });
    assert.deepEqual(fixture.calls.slice(1).map(c => [c.method, c.url]), [["POST", "/v1/videos"]]);
  }
});

test("an unsupported error after accepting a standalone job is not a fallback signal", async t => {
  const fixture = await mediaFixture(t, (req, res) => {
    if (req.method === "POST") res.writeHead(202).end('{"id":"relay-job"}');
    else if (req.method === "DELETE") res.writeHead(204).end();
    else res.writeHead(400).end('{"error":"unsupported standalone upscaler"}');
  });
  await assert.rejects(fixture.manager.upscale(upscaleRequest(fixture.dir, fixture.out)), { code: "TELA_SERVE_STATUS" });
  assert.equal(fixture.calls.filter(c => c.method === "DELETE").length, 1);
});

test("image generation and edits require bounded canonical PNG data; output is atomically replaced", async t => {
  let encoded = png.toString("base64");
  const fixture = await mediaFixture(t, (_req, res) => res.end(JSON.stringify({ data: [{ b64_json: encoded }], output_format: "png" })));
  for (const refs of [[], ["ref.png"]]) {
    await fixture.manager.render(mediaRequest({ out: fixture.out, role: "image", refs, size: "64x64", seed: 0 }));
    assert.deepEqual(await readFile(fixture.out), png);
    const post = fixture.calls.at(-1)!;
    assert.equal(post.url, refs.length ? "/v1/images/edits" : "/v1/images/generations");
    assert.deepEqual(post.body, { prompt: "prompt", response_format: "b64_json", output_format: "png",
      ...(refs.length ? { image: refs } : {}), size: "64x64", seed: 0, options: ["steps=4"] });
  }
  for (const bad of ["???=", Buffer.from("no image here").toString("base64")]) {
    encoded = bad;
    await assert.rejects(fixture.manager.render(mediaRequest({ out: fixture.out, role: "image" })), { code: "TELA_SERVE_INVALID_RESPONSE" });
    assert.deepEqual(await readFile(fixture.out), png);
  }
  encoded = png.toString("base64");
  const limited = new TelaServeManager({ launch: async () => fixture.child, log: () => {}, maxImageBytes: 5 });
  await assert.rejects(limited.render(mediaRequest({ out: fixture.out, role: "image" })), { code: "TELA_SERVE_TOO_LARGE" });
  await limited.stop();
  assert.deepEqual(await readdir(fixture.dir), ["out"]);
  assert.ok(fixture.calls.every(c => c.url !== "/render"));
});

test("unknown v1 mappings choose /render before submission without losing inputs", async t => {
  const fixture = await mediaFixture(t, (_req, res) => res.end('{"ok":true}'));
  for (const config of [
    { promptNeg: "negative" }, { vramBudget: "4gb" }, { role: "image" as const, cfg: 2 },
    { options: ["checkpoint=fixture", "quant=attn=fp4"] }, { options: ["lora=not-loaded"] },
  ]) {
    const input = mediaRequest({ ...config, out: fixture.out });
    await fixture.manager.render(input);
    const post = fixture.calls.at(-1)!;
    assert.equal(post.url, "/render");
    assert.deepEqual(post.body.options, input.options);
    assert.equal(post.body.vram_budget, input.vramBudget);
    assert.equal(post.body.cfg, input.cfg);
    assert.equal(post.body.prompt_neg, input.promptNeg);
  }
  assert.ok(fixture.calls.every(c => c.url === "/health" || c.url === "/render"));
});

test("fallback only on a definitely missing submit route; never on uncertain submission or job failures", async t => {
  for (const [status, body, legacy] of [
    [404, "<html><body>Cannot POST /v1/videos</body></html>", true],
    [405, JSON.stringify({ detail: "Method Not Allowed" }), true],
    [404, JSON.stringify({ error: "model not found" }), false],
    [404, JSON.stringify({ id: "maybe", error: "not found" }), false],
    [202, JSON.stringify({ supported_apis: false }), false],
    [500, JSON.stringify({ capabilities: [] }), false],
  ] as const) {
    const fixture = await mediaFixture(t, (req, res) => {
      if (req.url === "/render") res.end('{"ok":true}');
      else res.writeHead(status).end(body);
    });
    const render = fixture.manager.render(mediaRequest({ out: fixture.out }));
    if (legacy) await render; else await assert.rejects(render);
    assert.equal(fixture.calls.filter(c => c.url === "/v1/videos").length, 1);
    assert.equal(fixture.calls.filter(c => c.url === "/render").length, legacy ? 1 : 0);
  }
  for (const failure of ["poll", "content", "failed"] as const) {
    const fixture = await mediaFixture(t, (req, res) => {
      if (req.method === "POST") res.writeHead(202).end('{"id":"job-2"}');
      else if (req.method === "DELETE") res.writeHead(204).end();
      else if (req.url?.endsWith("/content")) res.end("this is not MP4");
      else res.writeHead(failure === "poll" ? 500 : 200).end(JSON.stringify({ status: failure === "failed" ? "failed" : "completed" }));
    });
    await writeFile(fixture.out, "existing");
    await assert.rejects(fixture.manager.render(mediaRequest({ out: fixture.out })));
    assert.equal(fixture.calls.filter(c => c.method === "DELETE").length, 1);
    assert.equal(fixture.calls.filter(c => c.url === "/render").length, 0);
    if (failure === "poll") assert.ok(!fixture.calls.some(c => c.url?.endsWith("/content")));
    assert.equal(await readFile(fixture.out, "utf8"), "existing");
  }
});

test("legacy fallback receives only the remaining request budget; declared and chunked responses are capped", async t => {
  let initial = 0, legacy = 0;
  const fixture = await mediaFixture(t, (_req, res) => res.end());
  const manager = new TelaServeManager({
    launch: async () => fixture.child, log: () => {},
    fetchJson: async (url, init) => {
      if (url.endsWith("/v1/videos")) { initial = init.timeoutMs; await new Promise(r => setTimeout(r, 45)); return { status: 404, body: {} }; }
      if (url.endsWith("/render")) legacy = init.timeoutMs;
      return { status: 200, body: { ok: true } };
    },
  });
  try {
    await manager.render(mediaRequest({ out: fixture.out, timeoutMs: 2000 }));
    assert.ok(initial <= 2000 && legacy > 0 && legacy <= initial - 25);
  } finally { await manager.stop(); }
  for (const declared of [true, false]) {
    const server = await jsonServer(t, (_req, res) => {
      if (declared) res.setHeader("Content-Length", "16");
      res.write("12345678"); res.end("12345678");
    });
    await assert.rejects(fetchTelaBinary(server.url, { timeoutMs: 2000, maxBytes: 5 }), { code: "TELA_SERVE_TOO_LARGE" });
    await assert.rejects(fetchTelaJson(server.url, { method: "GET", timeoutMs: 2000, maxBytes: 5 }), { code: "TELA_SERVE_TOO_LARGE" });
  }
});

test("health requires ready=true when present, accepts old missing-ready response and keeps the cold-start allowance", async () => {
  const readiness: Array<Record<string, unknown>> = [{ ok: true, ready: "loading" }, { ok: true, ready: false }, { ok: true }];
  let polls = 0, launches = 0;
  const manager = new TelaServeManager({
    log: () => {},
    launch: async config => {
      launches++;
      assert.equal(config.startTimeoutMs, 240_000);
      return { pid: 12345, port: 23456, closed: new Promise(() => {}), stop: async () => {}, logs: () => ({ stdout: "", stderr: "" }) };
    },
    fetchJson: async url => {
      if (url.endsWith("/health")) return { status: 200, body: readiness[polls++] };
      assert.equal(polls, 3);
      return { status: 200, body: { ok: true } };
    },
  });
  try { await manager.render(mediaRequest({ promptNeg: "preserve me", timeoutMs: 300_000 })); }
  finally { await manager.stop(); }
  assert.equal(launches, 1);
});

test("after acceptance cancellation and timeout both clean up once, without an aborted signal or a second submit", async () => {
  for (const cancelled of [true, false]) {
    const controller = new AbortController();
    const calls: string[] = [];
    let stopped = 0;
    const manager = new TelaServeManager({
      log: () => {},
      launch: async () => ({ pid: 12345, port: 23456, closed: new Promise(() => {}),
        stop: async () => { stopped++; }, logs: () => ({ stdout: "", stderr: "" }) }),
      fetchJson: async (url, init) => {
        const pathname = new URL(url).pathname;
        calls.push(init.method + " " + pathname);
        if (pathname === "/health") return { status: 200, body: { ok: true } };
        if (pathname === "/v1/videos") return { status: 202, body: { id: "job-3" } };
        if (init.method === "DELETE") {
          assert.equal(init.signal?.aborted ?? false, false);
          assert.ok(init.timeoutMs <= 5000);
          return { status: 500, body: {} };
        }
        if (cancelled) controller.abort();
        throw new HttpError(504, "timeout", "TELA_PROCESS_TIMEOUT");
      },
    });
    try {
      await assert.rejects(manager.render(mediaRequest({ signal: controller.signal })),
        cancelled ? { name: "AbortError" } : { code: "TELA_PROCESS_TIMEOUT" });
      assert.deepEqual(calls, ["GET /health", "POST /v1/videos", "GET /v1/videos/job-3", "DELETE /v1/videos/job-3"]);
      assert.equal(stopped, 1);
    } finally { await manager.stop(); }
  }
});

test("queued deadlines reject before the active render ends and do not interrupt the active or next caller", async () => {
  let entered!: () => void, release!: () => void;
  const started = new Promise<void>(r => { entered = r; });
  const held = new Promise<void>(r => { release = r; });
  const submitted: unknown[] = [];
  let stopped = 0;
  const manager = new TelaServeManager({
    log: () => {}, launch: async () => ({ pid: 12345, port: 23456, closed: new Promise(() => {}),
      stop: async () => { stopped++; }, logs: () => ({ stdout: "", stderr: "" }) }),
    fetchJson: async (url, init) => {
      if (url.endsWith("/render")) {
        const { prompt } = init.body as { prompt: string };
        submitted.push(prompt);
        if (prompt === "first") { entered(); await held; }
      }
      return { status: 200, body: { ok: true } };
    },
  });
  // Prevent a failed implementation from hanging the test indefinitely.
  let guardReleased = false;
  const guard = setTimeout(() => { guardReleased = true; release(); }, 2000);
  const first = manager.render(mediaRequest({ prompt: "first", promptNeg: "legacy", timeoutMs: 5000 }));
  try {
    await started;
    const short = manager.render(mediaRequest({ prompt: "expired", promptNeg: "legacy", timeoutMs: 30 }));
    const next = manager.render(mediaRequest({ prompt: "next", promptNeg: "legacy", timeoutMs: 5000 }));
    await assert.rejects(short, { code: "TELA_PROCESS_TIMEOUT" });
    assert.equal(guardReleased, false);
    assert.deepEqual(submitted, ["first"]);
    assert.equal(stopped, 0);
    release();
    await Promise.all([first, next]);
    assert.deepEqual(submitted, ["first", "next"]);
  } finally { clearTimeout(guard); release(); await first; await manager.stop(); }
});
