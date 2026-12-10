import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";
import {
  AccessApiError,
  ApiError,
  HttpClientError,
  currentActorId,
  requestBlob,
  requestJson,
  setCurrentActor,
} from "./httpClient.js";

const originalFetch = globalThis.fetch;
const originalWindow = globalThis.window;

beforeEach(() => {
  setCurrentActor("");
});

afterEach(() => {
  globalThis.fetch = originalFetch;
  if (originalWindow === undefined) {
    delete (globalThis as { window?: unknown }).window;
  } else {
    globalThis.window = originalWindow;
  }
  setCurrentActor("");
});

test("exports ApiError and AccessApiError as aliases of HttpClientError", () => {
  assert.equal(ApiError, HttpClientError);
  assert.equal(AccessApiError, HttpClientError);
  const err = new HttpClientError("boom", 429, "RATE_LIMIT", {
    routeUnavailable: false,
    requestId: "req-1",
    retryAfterSeconds: 12,
  });
  assert.equal(err instanceof ApiError, true);
  assert.equal(err instanceof AccessApiError, true);
  assert.equal(err.requestId, "req-1");
  assert.equal(err.retryAfterSeconds, 12);
  assert.equal(err.routeUnavailable, false);
});

test("omits Content-Type on GET/bodyless requests, attaches plain-object actor headers, and honors explicit actorId: ''", async () => {
  const calls: Array<{ url: string; init: RequestInit | undefined }> = [];
  globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
    calls.push({ url: String(input), init });
    return new Response(JSON.stringify({ ok: true }), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  }) as typeof fetch;

  setCurrentActor("user-admin");
  assert.equal(currentActorId, "user-admin");

  await requestJson<{ ok: boolean }>("/api/v1/runs");
  const firstInit = calls[0]!.init!;
  assert.equal(firstInit.credentials, "same-origin");
  assert.equal(firstInit.headers instanceof Headers, false);
  assert.deepEqual(firstInit.headers, { "X-Zane-Actor": "user-admin" });

  await requestJson<{ ok: boolean }>("/api/v1/self/account", { actorId: "" });
  const secondInit = calls[1]!.init!;
  assert.deepEqual(secondInit.headers, {});

  await requestJson<{ ok: boolean }>("/api/v1/runs", {
    method: "POST",
    body: JSON.stringify({ step: 1 }),
  });
  const thirdInit = calls[2]!.init!;
  assert.deepEqual(thirdInit.headers, {
    "Content-Type": "application/json",
    "X-Zane-Actor": "user-admin",
  });
});

test("emits zane-auth-required on 401 unless request was aborted", async () => {
  const events: string[] = [];
  (globalThis as { window?: unknown }).window = {
    dispatchEvent(ev: Event) {
      events.push(ev.type);
      return true;
    },
  };
  globalThis.fetch = (async () =>
    new Response(JSON.stringify({ error: "未登录", code: "AUTH_REQUIRED" }), {
      status: 401,
      headers: { "content-type": "application/json" },
    })) as typeof fetch;

  await assert.rejects(
    requestJson("/api/v1/self/account"),
    (err: unknown) => err instanceof HttpClientError && err.status === 401 && err.code === "AUTH_REQUIRED",
  );
  assert.deepEqual(events, ["zane-auth-required"]);

  const controller = new AbortController();
  controller.abort();
  await assert.rejects(
    requestJson("/api/v1/self/account", { signal: controller.signal }),
    (err: unknown) => err instanceof HttpClientError && err.status === 401,
  );
  assert.deepEqual(events, ["zane-auth-required"]);
});

test("extracts Retry-After, X-Request-ID, and HTML-404 routeUnavailable", async () => {
  globalThis.fetch = (async (input: string | URL | Request) => {
    const url = String(input);
    if (url === "/rate-limited") {
      return new Response(JSON.stringify({ error: "请求过于频繁", code: "RATE_LIMIT" }), {
        status: 429,
        headers: {
          "content-type": "application/json",
          "Retry-After": "7.2",
          "X-Request-ID": "req-429",
        },
      });
    }
    if (url === "/server-error") {
      return new Response(JSON.stringify({ error: "内部异常", code: "INTERNAL" }), {
        status: 500,
        headers: {
          "content-type": "application/json",
          "X-Request-ID": "req-500",
        },
      });
    }
    return new Response("<html>404</html>", {
      status: 404,
      headers: { "content-type": "text/html" },
    });
  }) as typeof fetch;

  await assert.rejects(
    requestJson("/rate-limited"),
    (err: unknown) =>
      err instanceof HttpClientError
      && err.status === 429
      && err.code === "RATE_LIMIT"
      && err.requestId === "req-429"
      && err.retryAfterSeconds === 7.2
      && err.message === "请求过于频繁（请在8秒后重试）"
      && err.routeUnavailable === false,
  );

  await assert.rejects(
    requestJson("/server-error"),
    (err: unknown) =>
      err instanceof HttpClientError
      && err.status === 500
      && err.requestId === "req-500"
      && err.message === "内部异常（请求ID：req-500）",
  );

  await assert.rejects(
    requestJson("/missing-route"),
    (err: unknown) =>
      err instanceof HttpClientError
      && err.status === 404
      && err.routeUnavailable === true,
  );
});

test("supports unknown transportErrorMode and requestBlob same-origin requests", async () => {
  globalThis.fetch = (async () => {
    throw new TypeError("network reset");
  }) as typeof fetch;

  await assert.rejects(
    requestJson("/api/v1/scenes", { transportErrorMode: "unknown" }),
    (err: unknown) => err instanceof HttpClientError && err.status === 0 && err.code === "RESPONSE_UNKNOWN",
  );

  await assert.rejects(
    requestBlob("/api/v1/assets/1/content"),
    (err: unknown) => err instanceof HttpClientError && err.status === 0 && err.code === "MEDIA_REQUEST_FAILED",
  );

  globalThis.fetch = (async () =>
    new Response(new Blob(["abc"], { type: "text/plain" }), { status: 200 })) as typeof fetch;
  const blob = await requestBlob("/api/v1/assets/1/content");
  assert.equal(await blob.text(), "abc");
});
