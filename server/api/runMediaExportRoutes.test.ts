import assert from "node:assert/strict";
import test, { type TestContext } from "node:test";
import express from "express";
import { mkdir, readFile, stat, writeFile, truncate } from "node:fs/promises";
import { createHash } from "node:crypto";
import path from "node:path";
import sharp from "sharp";
import { createRunMediaExportRouter } from "./runMediaExportRoutes.js";
import { RunMediaExportService } from "../services/runMediaExportService.js";
import { harness, id, submission } from "../testing/testSupport.js";
import { runArtifactPaths } from "../artifacts/runArtifacts.js";
import { HttpError } from "../errors.js";
import { runMediaExportSchema } from "../domain/runMediaExportContracts.js";
import type { JsonValue, RunRecord } from "../domain/types.js";
async function fixture(t: TestContext) {
  const h = await harness(t); const runId = id(t.name); const seed = await h.service.submit(submission(runId));
  const run: RunRecord = { ...seed, status: "completed", steps: [], outputs: [] }; const runs = new Map([[runId, run]]);
  const exportRoot = path.join(h.root, "export-root"); await mkdir(exportRoot, { recursive: true });
  const service = new RunMediaExportService(async () => h.settings, async (_project, key) => runs.get(key), { root: () => exportRoot });
  const app = express(); app.use(express.json());
  app.use((req, res, next) => {
    res.locals.authorizeRunMedia = () => {};
    res.locals.authorizeAdmin = () => { if (req.get("x-deny-admin")) throw new HttpError(403, "需要管理员权限", "ADMIN_REQUIRED"); };
    next();
  });
  app.use(createRunMediaExportRouter(service));
  app.use((error: unknown, _req: express.Request, res: express.Response, _next: express.NextFunction) => { if (res.headersSent) { res.destroy(); return; } res.status(error instanceof HttpError ? error.status : 500).json({ error: String(error), code: error instanceof HttpError ? error.code : "INTERNAL_ERROR" }); });
  const server = app.listen(0, "127.0.0.1"); await new Promise<void>(resolve => server.once("listening", resolve));
  t.after(() => new Promise<void>(resolve => { server.close(() => resolve()); server.closeAllConnections(); }));
  const base = "http://127.0.0.1:" + (server.address() as { port: number }).port;
  async function image(source = runId, name = "fixture.png") { const dir = path.join(runArtifactPaths(h.settings.projectDirectory, source).directory, "outputs", "media"); await mkdir(dir, { recursive: true }); const file = path.join(dir, name); await writeFile(file, Buffer.from("isolated image fixture")); return { file, value: { filename: name, url: "/api/workflows/runs/" + source + "/media/" + encodeURIComponent(name) } }; }
  const output = (value: JsonValue, key = "images", type = "image_list") => { run.outputs = [{ key, label: key, type, value }]; };
  const metadata = () => fetch(base + "/api/v1/runs/" + runId + "/media-export?outputKey=images");
  return { ...h, runId, run, runs, base, service, image, output, metadata, exportRoot };
}
test("通用媒体导出：明确元数据、ZIP清单、HEAD、旧revision与无副作用读取", async t => {
  const h = await fixture(t); const a = await h.image(); const b = await h.image(h.runId, "second.jpg"); h.output([a.value, b.value]);
  const response = await h.metadata(); assert.equal(response.status, 200); const data = runMediaExportSchema.parse(await response.json());
  assert.equal(data.fileCount, 2); assert.equal(data.incomplete, false); assert.equal(data.schemaVersion, 1); assert.ok(!("files" in data));
  assert.equal((await fetch(h.base + data.downloadUrl, { method: "HEAD" })).status, 200);
  const zip = await fetch(h.base + data.downloadUrl); assert.equal(zip.status, 200); const bytes = Buffer.from(await zip.arrayBuffer());
  assert.equal(bytes.readUInt32LE(0), 0x04034b50); assert.ok(bytes.includes(Buffer.from("001-images.png"))); assert.ok(bytes.includes(Buffer.from("002-images.jpg"))); assert.ok(bytes.includes(Buffer.from("manifest.json")));
  assert.equal((await fetch(h.base + data.downloadUrl.replace(data.revision, "0".repeat(64)))).status, 409);
  await writeFile(b.file, Buffer.from("updated local fixture contents")); assert.equal((await fetch(h.base + data.downloadUrl)).status, 409);
  assert.equal((await fetch(h.base + "/api/v1/runs/" + h.runId + "/media-export?outputKey=images&path=secret")).status, 400);
  assert.equal((await fetch(h.base + "/api/v1/runs/" + h.runId + "/media.zip?outputKey=images")).status, 400);
});
test("通用媒体导出：待审核拒绝，失败步骤仅导出已完成项并标记不完整", async t => {
  const h = await fixture(t); const a = await h.image(); h.output([a.value]); h.run.status = "waiting"; assert.equal((await h.metadata()).status, 409);
  h.run.status = "failed"; h.run.steps = [{ stepId: "generate", name: "generate", status: "failed", outputTypes: { images: "image_list" }, items: [{ index: 0, status: "completed", value: { id: "first" }, outputs: { images: [a.value] } }, { index: 1, status: "failed", value: { id: "second" }, error: "mock failure" }] }];
  const result = await h.service.prepare(h.runId, { outputKey: "images", stepId: "generate" }); assert.equal(result.data.fileCount, 1); assert.equal(result.data.incomplete, true);
  await assert.rejects(h.service.prepare(h.runId, { outputKey: "images", stepId: "generate", itemIndex: 1 }), /没有已完成/);
  await assert.rejects(h.service.prepare(h.runId, { outputKey: "images", itemIndex: 0 }), /需要stepId/);
});
test("通用媒体导出：拒绝路径、远程URL、未知来源、越界文件和过大媒体；授权祖先可复用", async t => {
  const h = await fixture(t); const ancestorId = id("media-ancestor"); const ancestor = { ...h.run, runId: ancestorId }; h.runs.set(ancestorId, ancestor);
  const a = await h.image(ancestorId); h.output([a.value]); assert.equal((await h.metadata()).status, 400);
  h.run.rerunFromRunId = ancestorId; const authorizations: string[] = [];
  const allowed = await h.service.prepare(h.runId, { outputKey: "images" }, run => authorizations.push(run.runId)); assert.equal(allowed.data.fileCount, 1); assert.ok(authorizations.includes(ancestorId));
  await assert.rejects(h.service.prepare(h.runId, { outputKey: "images" }, run => { if (run.runId === ancestorId) throw new HttpError(404, "禁止祖先访问"); }), /禁止祖先访问/);
  for (const value of ["C:/private/key.txt", "https://example.invalid/image.png", { ...a.value, url: "/api/workflows/runs/" + ancestorId + "/media/..%2Fsecret.png" }]) { h.output([value]); assert.equal((await h.metadata()).status, 400); }
  h.output([a.value]); await truncate(a.file, 33 * 1024 * 1024); assert.equal((await h.metadata()).status, 413);
});


test("通用媒体导出在异步文件核对后重验所有祖先授权，不只校验当前运行", async t => {
  const h = await fixture(t); const ancestorId = id(t.name + "ancestor"); const ancestor = { ...h.run, runId: ancestorId, sceneId: "other-scene" }; h.runs.set(ancestorId, ancestor); h.run.rerunFromRunId = ancestorId;
  const media = await h.image(ancestorId); h.output([media.value]); let reads = 0;
  await assert.rejects(h.service.prepare(h.runId, { outputKey: "images" }, run => { if (run.runId === ancestorId && ++reads === 2) throw new HttpError(403, "祖先场景授权已撤销", "SCENE_ACCESS_DENIED"); }), /祖先场景授权已撤销/);
  assert.equal(reads, 2);
});

test("MCP image endpoint returns only revision-pinned archived image bytes", async t => {
  const h = await fixture(t);
  const png = await sharp({ create: { width: 8, height: 6, channels: 3, background: "teal" } }).png().toBuffer();
  const media = await h.image(h.runId, "valid.png"); await writeFile(media.file, png); h.output([media.value]);
  const metadata = await h.metadata(); const revision = (await metadata.json() as { revision: string }).revision;
  const route = `/api/v1/runs/${h.runId}/media-image?outputKey=images&mediaIndex=0&revision=${revision}`;
  const imageResponse = await fetch(h.base + route);
  assert.equal(imageResponse.status, 200); assert.equal(imageResponse.headers.get("content-type"), "image/png");
  assert.equal(imageResponse.headers.get("cache-control"), "no-store"); assert.equal(imageResponse.headers.get("x-content-type-options"), "nosniff");
  assert.deepEqual(Buffer.from(await imageResponse.arrayBuffer()), png);
  assert.equal((await fetch(h.base + route.replace(revision, "0".repeat(64)))).status, 409);
  assert.equal((await fetch(h.base + route.replace("mediaIndex=0", "mediaIndex=1"))).status, 404);
  h.run.status = "waiting";
  assert.equal((await fetch(h.base + route)).status, 409);
});

test("MCP image endpoint rechecks caller authorization on every request", async t => {
  const h = await fixture(t);
  const png = await sharp({ create: { width: 4, height: 4, channels: 3, background: "purple" } }).png().toBuffer();
  const media = await h.image(h.runId, "private.png"); await writeFile(media.file, png); h.output([media.value]);
  const metadata = await h.metadata(); const revision = (await metadata.json() as { revision: string }).revision;
  const app = express();
  app.use((req, res, next) => {
    res.locals.authorizeRunMedia = () => { if (req.get("x-denied")) throw new HttpError(404, "运行不存在", "OBJECT_NOT_FOUND"); };
    next();
  });
  app.use(createRunMediaExportRouter(h.service));
  app.use((error: unknown, _req: express.Request, res: express.Response, _next: express.NextFunction) => res.status(error instanceof HttpError ? error.status : 500).json({ code: error instanceof HttpError ? error.code : "INTERNAL_ERROR" }));
  const server = app.listen(0, "127.0.0.1"); await new Promise<void>(resolve => server.once("listening", resolve));
  t.after(() => new Promise<void>(resolve => { server.close(() => resolve()); server.closeAllConnections(); }));
  const base = "http://127.0.0.1:" + (server.address() as { port: number }).port;
  const route = `/api/v1/self/runs/${h.runId}/media-image?outputKey=images&revision=${revision}`;
  assert.equal((await fetch(base + route)).status, 200);
  const denied = await fetch(base + route, { headers: { "x-denied": "true" } });
  assert.equal(denied.status, 404); assert.equal((await denied.json() as { code: string }).code, "OBJECT_NOT_FOUND");
});

test("MCP image tool returns an image content block over stdio", async t => {
  const h = await fixture(t);
  const png = await sharp({ create: { width: 10, height: 7, channels: 3, background: "orange" } }).png().toBuffer();
  const media = await h.image(h.runId, "mcp.png"); await writeFile(media.file, png); h.output([media.value]);
  const { runId } = h;
  const { StdioClientTransport } = await import("@modelcontextprotocol/client/stdio");
  const { Client } = await import("@modelcontextprotocol/client");
  const transport = new StdioClientTransport({ command: process.execPath, args: ["--import", "tsx", path.resolve("server/mcp/index.ts")], cwd: process.cwd(), env: { ...process.env, ZANE_BASE_URL: h.base, ZANE_API_TOKEN: "test-admin-token-not-used-by-harness" }, stderr: "pipe" });
  const client = new Client({ name: "mcp-image-route-test", version: "1" }); t.after(() => client.close()); await client.connect(transport);
  const metadata = await client.callTool({ name: "get_run_media_export", arguments: { runId: h.runId, outputKey: "images" } });
  const revision = (metadata.structuredContent as { data: { revision: string } }).data.revision;
  const image = await client.callTool({ name: "get_run_image", arguments: { runId, outputKey: "images", revision } });
  assert.equal(image.isError, undefined);
  const block = image.content.find(item => item.type === "image");
  assert.ok(block && block.type === "image");
  assert.equal(block.mimeType, "image/png"); assert.deepEqual(Buffer.from(block.data, "base64"), png);
});

test("media-file returns exact image or audio bytes with a saveable attachment name", async t => {
  const h = await fixture(t);
  const png = await sharp({ create: { width: 9, height: 5, channels: 3, background: "navy" } }).png().toBuffer();
  const image = await h.image(h.runId, "single.png"); await writeFile(image.file, png); h.output([image.value]);
  const meta = await h.metadata(); const revision = (await meta.json() as { revision: string }).revision;
  const saved = await fetch(h.base + `/api/v1/runs/${h.runId}/media-file?outputKey=images&mediaIndex=0&revision=${revision}`);
  assert.equal(saved.status, 200); assert.equal(saved.headers.get("content-type"), "image/png");
  assert.match(saved.headers.get("content-disposition") ?? "", /attachment; filename="images-0\.png"/);
  const expectedSha = createHash("sha256").update(png).digest("hex");
  assert.equal(saved.headers.get("x-media-sha256"), expectedSha);
  assert.deepEqual(Buffer.from(await saved.arrayBuffer()), png);

  const wav = Buffer.concat([Buffer.from("RIFF"), Buffer.from([0x24, 0, 0, 0]), Buffer.from("WAVEfmt "), Buffer.alloc(32, 1)]);
  const audio = await h.image(h.runId, "narration.wav"); await writeFile(audio.file, wav);
  h.output([{ filename: "narration.wav", url: "/api/workflows/runs/" + h.runId + "/media/narration.wav" }], "narration", "audio_list");
  const audioMeta = await fetch(h.base + `/api/v1/runs/${h.runId}/media-export?outputKey=narration`);
  const audioRevision = (await audioMeta.json() as { revision: string }).revision;
  const audioFile = await fetch(h.base + `/api/v1/runs/${h.runId}/media-file?outputKey=narration&mediaIndex=0&revision=${audioRevision}`);
  assert.equal(audioFile.status, 200); assert.equal(audioFile.headers.get("content-type"), "audio/wav");
  assert.deepEqual(Buffer.from(await audioFile.arrayBuffer()), wav);
  assert.equal((await fetch(h.base + `/api/v1/runs/${h.runId}/media-file?outputKey=narration&mediaIndex=0&revision=${"0".repeat(64)}`)).status, 409);
});

test("AAC exports preserve ADTS bytes through admin/self download and local landing", async t => {
  const h = await fixture(t);
  // Two AAC-LC silence frames muxed by FFmpeg (-bitexact -f adts), not a fabricated sync word.
  const adts = Buffer.from("fff15040017ffc01182007fff15040017ffc01182007", "hex");
  const media = await h.image(h.runId, "sound.aac");
  await writeFile(media.file, adts); h.output([media.value], "voice", "audio_list");
  const { revision } = (await h.service.prepare(h.runId, { outputKey: "voice" })).data;
  for (const scope of ["", "self/"]) {
    const result = await fetch(h.base + `/api/v1/${scope}runs/${h.runId}/media-file?outputKey=voice&revision=${revision}`);
    assert.equal(result.status, 200); assert.equal(result.headers.get("content-type"), "audio/aac");
    assert.deepEqual(Buffer.from(await result.arrayBuffer()), adts);
  }
  const landed = await fetch(h.base + `/api/v1/runs/${h.runId}/media-landing`, { method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ outputKey: "voice", revision, mediaIndex: 0, target: "voice.aac", onConflict: "fail" }) });
  assert.equal(landed.status, 200);
  assert.deepEqual(await readFile(path.join(h.exportRoot, "voice.aac")), adts);

  const check = async (file: string, bytes: Buffer) => {
    const sample = await h.image(h.runId, file); await writeFile(sample.file, bytes); h.output([sample.value], "voice", "audio_list");
    const current = (await h.service.prepare(h.runId, { outputKey: "voice" })).data.revision;
    return fetch(h.base + `/api/v1/runs/${h.runId}/media-file?outputKey=voice&revision=${current}`);
  };
  for (const invalid of [adts.subarray(0, 6), adts.subarray(0, -1), Buffer.from("fff1504000fffc", "hex"), Buffer.from("fff17c40017ffc01182007", "hex"), Buffer.from("ID3 not AAC")]) {
    const result = await check("bad.aac", invalid);
    assert.equal(result.status, 415); assert.equal((await result.json() as { code: string }).code, "INVALID_AUDIO_CONTENT");
  }
  assert.equal((await check("wrong.m4a", adts)).status, 415);
  const ftyp = Buffer.from("00000014667479704d344120000000004d344120", "hex");
  for (const [file, mime] of [["container.m4a", "audio/mp4"], ["legacy.aac", "audio/aac"]]) {
    const previous = await check(file, ftyp);
    assert.equal(previous.status, 200); assert.equal(previous.headers.get("content-type"), mime);
    assert.deepEqual(Buffer.from(await previous.arrayBuffer()), ftyp);
  }
});

test("media-landing writes one file under the root and is idempotent", async t => {
  const h = await fixture(t);
  const png = await sharp({ create: { width: 6, height: 4, channels: 3, background: "green" } }).png().toBuffer();
  const media = await h.image(h.runId, "land.png"); await writeFile(media.file, png); h.output([media.value]);
  const revision = (await (await h.metadata()).json() as { revision: string }).revision;
  const body = { outputKey: "images", mediaIndex: 0, revision, target: path.join("stories", "shot-1.png"), onConflict: "skip" };
  const post = (extra: Record<string, unknown> = {}, headers: Record<string, string> = {}) => fetch(h.base + `/api/v1/runs/${h.runId}/media-landing`, { method: "POST", headers: { "content-type": "application/json", ...headers }, body: JSON.stringify({ ...body, ...extra }) });
  assert.equal((await post({}, { "x-deny-admin": "true" })).status, 403);
  const first = await post(); assert.equal(first.status, 200);
  const receipt = await first.json() as { status: string; path: string; sha256: string; bytes: number; mediaBytes: number; root: string };
  assert.equal(receipt.status, "written"); assert.equal(receipt.bytes, png.byteLength); assert.equal(receipt.mediaBytes, png.byteLength);
  assert.equal(receipt.sha256, createHash("sha256").update(png).digest("hex"));
  assert.deepEqual(await readFile(receipt.path), png);
  const second = await post(); assert.equal(second.status, 200); assert.equal((await second.json() as { status: string }).status, "skipped_identical");
  await writeFile(receipt.path, Buffer.from("different"));
  const skipped = await post(); assert.equal((await skipped.json() as { status: string }).status, "skipped_existing");
  assert.equal((await post({ onConflict: "fail" })).status, 409);
  const overwritten = await post({ onConflict: "overwrite" }); assert.equal((await overwritten.json() as { status: string }).status, "overwritten");
  assert.deepEqual(await readFile(receipt.path), png);
  assert.equal((await post({ target: path.join("..", "escape.png") })).status, 400);
  assert.equal((await post({ target: path.join("stories", "wrong.jpg") })).status, 400);
  assert.equal((await stat(receipt.path)).size, png.byteLength);
});
