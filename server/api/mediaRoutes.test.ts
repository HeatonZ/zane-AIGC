import assert from "node:assert/strict";
import test, { type TestContext } from "node:test";
import express from "express";
import http from "node:http";
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { createMediaRouter } from "./mediaRoutes.js";
import { harness, id, until } from "../testing/testSupport.js";
import { runArtifactPaths } from "../artifacts/runArtifacts.js";

async function fixture(t: TestContext, handle: http.RequestListener) {
  const { settings } = await harness(t);
  const listen = async (handler: http.RequestListener) => {
    const server = http.createServer(handler);
    await new Promise<void>(resolve => server.listen(0, "127.0.0.1", resolve));
    t.after(() => { server.close(); server.closeAllConnections(); });
    return `http://127.0.0.1:${(server.address() as { port: number }).port}`;
  };
  const comfyuiBaseUrl = await listen(handle);
  const app = express();
  app.use(createMediaRouter(async () => ({ ...settings, comfyuiBaseUrl })));
  return { settings, base: await listen(app) };
}

test("归档视频流支持 HEAD 与 Range；上游 Range 透传", async (t) => {
  let range = "";
  const { base, settings } = await fixture(t, (request, response) => {
    range = request.headers.range ?? "";
    response.writeHead(206, { "Content-Type": "video/mp4", "Content-Range": "bytes 2-4/10", "Content-Length": "3", "Accept-Ranges": "bytes" });
    response.end("234");
  });
  const directory = path.join(runArtifactPaths(settings.projectDirectory, id("video")).directory, "outputs", "media");
  await mkdir(directory, { recursive: true });
  await writeFile(path.join(directory, "clip.mp4"), "0123456789");
  const response = await fetch(`${base}/api/v1/runs/${id("video")}/media/clip.mp4`, { headers: { Range: "bytes=2-4" } });
  assert.equal(response.status, 206); assert.equal(response.headers.get("content-range"), "bytes 2-4/10"); assert.equal(await response.text(), "234");
  const head = await fetch(`${base}/api/v1/runs/${id("video")}/media/clip.mp4`, { method: "HEAD" });
  assert.equal(head.headers.get("content-length"), "10"); assert.equal(await head.text(), "");
  const proxy = await fetch(`${base}/api/comfyui/view?filename=clip.mp4`, { headers: { Range: "bytes=2-4" } });
  assert.equal(proxy.status, 206); assert.equal(await proxy.text(), "234"); assert.equal(range, "bytes=2-4");
});

test("媒体客户端断开会释放上游流，但不涉及工作流任务", async (t) => {
  let disconnected = false;
  const { base } = await fixture(t, (_request, response) => {
    response.writeHead(200, { "Content-Type": "video/mp4" }); response.write("start");
    const interval = setInterval(() => response.write("frame"), 20);
    response.once("close", () => { disconnected = true; clearInterval(interval); });
  });
  const controller = new AbortController();
  const response = await fetch(base + "/api/comfyui/view?filename=clip.mp4", { signal: controller.signal });
  const reader = response.body!.getReader(); await reader.read(); controller.abort(); await reader.cancel().catch(() => undefined);
  await until(() => disconnected);
});

test("代理 HEAD 不读取媒体，并保留范围、条件状态及元数据", async t => {
  const payload = Buffer.alloc(128 * 1024, 0x61);
  const tag = '"fixture-v1"';
  const modified = "Mon, 01 Jun 2026 12:00:00 GMT";
  const methods: string[] = [];
  let bytes = 0;
  const { base } = await fixture(t, (req, res) => {
    methods.push(req.method!);
    res.setHeader("ETag", tag);
    res.setHeader("Last-Modified", modified);
    if (req.headers["if-none-match"] === tag && req.headers["if-modified-since"] === modified) {
      res.writeHead(304).end(); return;
    }
    const partial = req.headers.range === "bytes=2-5" && req.headers["if-range"] === tag;
    const body = partial ? payload.subarray(2, 6) : payload;
    if (partial) res.setHeader("Content-Range", `bytes 2-5/${payload.length}`);
    res.writeHead(partial ? 206 : 200, { "Content-Type": "video/mp4", "Content-Length": body.length, "Accept-Ranges": "bytes" });
    if (req.method === "HEAD") { res.end(); return; }
    bytes += body.length; res.end(body);
  });
  const url = base + "/api/comfyui/view?filename=fixture.mp4";
  const whole = await fetch(url, { method: "HEAD" });
  assert.equal(whole.status, 200); assert.equal(whole.headers.get("content-length"), String(payload.length));
  assert.equal(whole.headers.get("content-type"), "video/mp4"); assert.equal(whole.headers.get("accept-ranges"), "bytes");
  assert.equal((await whole.arrayBuffer()).byteLength, 0); assert.equal(bytes, 0);
  const headers = { Range: "bytes=2-5", "If-Range": tag };
  const range = await fetch(url, { method: "HEAD", headers });
  assert.equal(range.status, 206); assert.equal(range.headers.get("content-range"), `bytes 2-5/${payload.length}`);
  assert.equal(range.headers.get("content-length"), "4"); assert.equal((await range.arrayBuffer()).byteLength, 0);
  const validators = { "If-None-Match": tag, "If-Modified-Since": modified };
  const cached = await fetch(url, { method: "HEAD", headers: validators });
  assert.equal(cached.status, 304); assert.equal(cached.headers.get("etag"), tag);
  assert.equal(cached.headers.get("last-modified"), modified); assert.equal(bytes, 0);
  const get = await fetch(url, { headers });
  assert.equal(get.status, 206); assert.deepEqual(Buffer.from(await get.arrayBuffer()), payload.subarray(2, 6));
  assert.equal(bytes, 4);
  const cachedGet = await fetch(url, { headers: validators });
  assert.equal(cachedGet.status, 304); assert.equal((await cachedGet.arrayBuffer()).byteLength, 0);
  const fullGet = await fetch(url);
  assert.deepEqual(Buffer.from(await fullGet.arrayBuffer()), payload); assert.equal(bytes, payload.length + 4);
  assert.deepEqual(methods, ["HEAD", "HEAD", "HEAD", "GET", "GET", "GET"]);
});

test("代理 HEAD 仅在 405/501 回退，收到表头即关闭旧上游的 GET", async t => {
  const calls: string[] = [];
  const closed: string[] = [];
  const fullLength = 128 * 1024;
  let offered = 0;
  const { base } = await fixture(t, (req, res) => {
    const name = new URL(req.url!, "http://fixture.invalid").searchParams.get("filename")!;
    calls.push(`${req.method}:${name}`);
    if (name === "missing") { res.writeHead(404).end(); return; }
    if (name === "range") { res.writeHead(416, { "Content-Range": "bytes */4" }).end(); return; }
    if (name === "unavailable") { res.writeHead(req.method === "HEAD" ? 405 : 503).end(); return; }
    if (req.method === "HEAD") { res.writeHead(Number(name)).end(); return; }
    res.writeHead(200, { "Content-Type": "audio/wav", "Content-Length": fullLength });
    // Keep the remainder pending: draining it instead of canceling would hang this HEAD.
    offered += 1; res.write("a");
    res.once("close", () => { closed.push(name); });
  });
  for (const code of ["405", "501"]) {
    const response = await fetch(base + "/api/comfyui/view?filename=" + code, { method: "HEAD", signal: AbortSignal.timeout(5000) });
    assert.equal(response.status, 200); assert.equal(response.headers.get("content-length"), String(fullLength));
    assert.equal((await response.arrayBuffer()).byteLength, 0); await until(() => closed.includes(code));
  }
  const missing = await fetch(base + "/api/comfyui/view?filename=missing", { method: "HEAD" });
  assert.equal(missing.status, 404);
  const range = await fetch(base + "/api/comfyui/view?filename=range", { method: "HEAD" });
  assert.equal(range.status, 416); assert.equal(range.headers.get("content-range"), "bytes */4");
  const failure = await fetch(base + "/api/comfyui/view?filename=unavailable", { method: "HEAD" });
  assert.equal(failure.status, 503);
  assert.equal(offered, 2);
  assert.deepEqual(calls, ["HEAD:405", "GET:405", "HEAD:501", "GET:501", "HEAD:missing", "HEAD:range", "HEAD:unavailable", "GET:unavailable"]);
});
