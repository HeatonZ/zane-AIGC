import assert from "node:assert/strict";
import express from "express";
import { test } from "node:test";
import { createVideoPostprocRouter } from "./videoPostprocRoutes.js";
import { VideoPostprocService } from "../services/videoPostprocService.js";
import { taskConcurrencyHarness } from "../testing/taskConcurrencySupport.js";
import { HttpError } from "../errors.js";

test("video postprocess settings routes require admin and protect revision", async (t) => {
  const h = await taskConcurrencyHarness(t);
  const service = new VideoPostprocService(h.store, async () => { throw new Error("不应启动 runner"); }, async () => { throw new Error("不应调用 ffprobe"); });
  const app = express();
  app.use(express.json());
  app.use(h.access.middleware(async () => h.settings.projectDirectory));
  app.use(createVideoPostprocRouter(service));
  app.use((error: unknown, _req: express.Request, res: express.Response, _next: express.NextFunction) => {
    res.status(error instanceof HttpError ? error.status : 500).json({ code: error instanceof HttpError ? error.code : "INTERNAL_ERROR", error: error instanceof Error ? error.message : "error" });
  });
  const server = app.listen(0, "127.0.0.1");
  await new Promise<void>((resolve) => server.once("listening", resolve));
  t.after(() => new Promise<void>((resolve) => { server.close(() => resolve()); server.closeAllConnections(); }));
  const base = "http://127.0.0.1:" + (server.address() as { port: number }).port;
  const headers = { Authorization: "Bearer " + h.admin.token, "Content-Type": "application/json" };
  const initial = await fetch(base + "/api/v1/settings/video-postproc", { headers });
  assert.equal(initial.status, 200);
  const current = await initial.json() as Record<string, unknown>;
  const update = {
    revision: current.revision,
    enabled: true,
    pythonPath: "C:/Python/python.exe",
    runnerPath: "C:/Zane/video_runner.py",
    seedvr2CliPath: "C:/SeedVR2/inference_cli.py",
    modelPath: "C:/models/seedvr2",
    rifeRoot: "C:/Zane/rife",
    rifeModelPath: "C:/Zane/rife/flownet.pkl",
    ffprobePath: "C:/ffmpeg/ffprobe.exe",
    seedvr2BatchSize: 1,
    timeoutSeconds: 600,
  };
  const saved = await fetch(base + "/api/v1/settings/video-postproc", { method: "PATCH", headers, body: JSON.stringify(update) });
  assert.equal(saved.status, 200);
  assert.equal((await saved.json() as { revision: number }).revision, 1);
  const stale = await fetch(base + "/api/v1/settings/video-postproc", { method: "PATCH", headers, body: JSON.stringify(update) });
  assert.equal(stale.status, 409);
  assert.equal((await stale.json() as { code: string }).code, "RESOURCE_REVISION_CONFLICT");
  const forbidden = await fetch(base + "/api/v1/settings/video-postproc", { headers: { Authorization: "Bearer " + h.user.token } });
  assert.equal(forbidden.status, 403);
  const checked = await fetch(base + "/api/v1/settings/video-postproc/check", { method: "POST", headers, body: "{}" });
  assert.equal(checked.status, 200);
  assert.equal((await checked.json() as { ready: boolean }).ready, false);
});
