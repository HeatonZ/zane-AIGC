import assert from "node:assert/strict";
import { afterEach, jest, test } from "bun:test";
import { installClientErrorReporter, scrubClientMessage, type ReporterTarget } from "./clientErrorReporter";

const originalFetch = globalThis.fetch;
afterEach(() => {
  globalThis.fetch = originalFetch;
  jest.useRealTimers();
});

interface CapturedCall {
  path: string;
  init: RequestInit | undefined;
}

function fakeTarget() {
  const listeners = new Map<string, Array<(event: never) => void>>();
  return {
    listeners,
    addEventListener(type: string, listener: (event: never) => void) {
      const list = listeners.get(type) ?? [];
      list.push(listener);
      listeners.set(type, list);
    },
    removeEventListener(type: string, listener: (event: never) => void) {
      const list = listeners.get(type) ?? [];
      listeners.set(type, list.filter(item => item !== listener));
    },
    emit(type: string, event: unknown) {
      for (const listener of listeners.get(type) ?? []) (listener as (value: unknown) => void)(event);
    },
  };
}

function captureFetch(calls: CapturedCall[]) {
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ path: String(input), init });
    return new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } });
  }) as typeof fetch;
}

async function settled() {
  await Promise.resolve();
  await Promise.resolve();
}

function bodyEvents(init: RequestInit | undefined): Array<{ level: string; event: string; fields: Record<string, unknown> }> {
  assert.ok(init?.body, "expected a JSON body");
  return (JSON.parse(String(init.body)) as { events: Array<{ level: string; event: string; fields: Record<string, unknown> }> }).events;
}

test("全局异常上报只带诊断字段，不带身份头、URL、正文或栈", async () => {
  jest.useFakeTimers();
  const calls: CapturedCall[] = [];
  captureFetch(calls);
  const target = fakeTarget();
  const dispose = installClientErrorReporter({ target: target as unknown as ReporterTarget, flushIntervalMs: 10, minSendIntervalMs: 0 });

  target.emit("error", {
    message: "TypeError: token=abc123 at https://admin.example/api?token=xyz",
    error: Object.assign(new TypeError("token=abc123"), { stack: "stack /home/u/secret" }),
    filename: "https://admin.example/app.js?token=xyz",
  });

  jest.advanceTimersByTime(10);
  await settled();

  assert.equal(calls.length, 1);
  assert.equal(calls[0]?.path, "/api/v1/client/logs");
  assert.equal(calls[0]?.init?.credentials, "same-origin");
  assert.equal(calls[0]?.init?.method, "POST");
  const headers = new Headers(calls[0]?.init?.headers);
  assert.equal(headers.get("x-zane-actor"), null);
  assert.equal(headers.get("authorization"), null);
  const [event] = bodyEvents(calls[0]?.init);
  assert.equal(event?.event, "client.window_error");
  assert.equal(event?.level, "error");
  assert.deepEqual(Object.keys(event?.fields ?? {}).sort(), ["message", "name"]);
  const message = String(event?.fields.message);
  assert.ok(!message.includes("https://"), message);
  assert.ok(!message.includes("abc123"), message);
  assert.ok(!message.includes("/home/"), message);
  dispose();
});

test("非 Error 的 Promise 拒绝不读取不可信对象的 toString", async () => {
  jest.useFakeTimers();
  const calls: CapturedCall[] = [];
  captureFetch(calls);
  const target = fakeTarget();
  const dispose = installClientErrorReporter({ target: target as unknown as ReporterTarget, flushIntervalMs: 10, minSendIntervalMs: 0 });

  target.emit("unhandledrejection", {
    reason: {
      toString() { throw new Error("untrusted toString"); },
    },
  });

  jest.advanceTimersByTime(10);
  await settled();

  const [event] = bodyEvents(calls[0]?.init);
  assert.equal(event?.event, "client.unhandled_rejection");
  assert.deepEqual(event?.fields, { reasonType: "object" });
  dispose();
});

test("队列和批次都有上限，最小发送间隔阻止错误风暴", async () => {
  jest.useFakeTimers();
  const calls: CapturedCall[] = [];
  captureFetch(calls);
  const target = fakeTarget();
  const dispose = installClientErrorReporter({
    target: target as unknown as ReporterTarget,
    flushIntervalMs: 10,
    minSendIntervalMs: 1_000,
    queueLimit: 3,
    batchSize: 2,
  });

  for (let i = 0; i < 6; i += 1) target.emit("error", { message: `failure ${i}`, error: new Error(`failure ${i}`) });
  jest.advanceTimersByTime(10);
  await settled();

  assert.equal(calls.length, 1);
  assert.equal(bodyEvents(calls[0]?.init).length, 2);

  for (let i = 0; i < 2; i += 1) target.emit("error", { message: `later ${i}`, error: new Error(`later ${i}`) });
  jest.advanceTimersByTime(10);
  await settled();
  assert.equal(calls.length, 1);

  jest.advanceTimersByTime(1_000);
  await settled();
  assert.equal(calls.length, 2);
  assert.equal(bodyEvents(calls[1]?.init).length, 2);
  dispose();
});

test("卸载后移除监听且不再发送", async () => {
  jest.useFakeTimers();
  const calls: CapturedCall[] = [];
  captureFetch(calls);
  const target = fakeTarget();
  const dispose = installClientErrorReporter({ target: target as unknown as ReporterTarget, flushIntervalMs: 10, minSendIntervalMs: 0 });

  dispose();
  dispose();
  target.emit("error", { message: "after dispose", error: new Error("after dispose") });
  jest.advanceTimersByTime(50);
  await settled();

  assert.equal(calls.length, 0);
  assert.equal(target.listeners.get("error")?.length, 0);
  assert.equal(target.listeners.get("unhandledrejection")?.length, 0);
});

test("脱敏保留可读文本但移除 URL、Bearer、密钥赋值和路径", () => {
  const cleaned = scrubClientMessage('failed api_key=supersecret Bearer abc.def POST /Users/me/secret.json https://x.test/?token=zzz');
  assert.ok(cleaned.includes("failed"));
  assert.ok(!cleaned.includes("supersecret"));
  assert.ok(!cleaned.includes("abc.def"));
  assert.ok(!cleaned.includes("https://"));
  assert.ok(!cleaned.includes("/Users/"));
  assert.ok(cleaned.length <= 161);
});
