import assert from "node:assert/strict";
import { createServer } from "node:http";
import { test, type TestContext } from "node:test";
import { HttpError } from "../errors.js";
import { TelaServeManager, TelaServeUnavailableError, fetchTelaJson, type TelaServeProcess, type TelaServeRequest } from "./telaServe.js";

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
