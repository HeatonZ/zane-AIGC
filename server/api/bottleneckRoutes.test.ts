import assert from "node:assert/strict";
import test from "node:test";
import path from "node:path";
import express from "express";
import { randomUUID } from "node:crypto";
import { harness } from "../testing/testSupport.js";
import { atOffset, directStep, lifecycle, logSnapshot, makeRun, seedRun } from "../testing/bottleneckFixtures.js";
import { WorkspaceService } from "../services/workspaceService.js";
import { AccessService } from "../services/accessService.js";
import { BottleneckService } from "../services/bottleneckService.js";
import { createBottleneckRouter } from "../api/bottleneckRoutes.js";
import { handleBottleneckReport } from "../api/bottleneckReportHandler.js";
import { HttpError } from "../errors.js";
import { bottleneckReportSchema } from "../domain/bottleneckContracts.js";
import { seedTimingBenchmark, assertTimingBenchmark } from "../testing/bottleneckStepFixtures.js";

function errorHandler(error: unknown, _req: express.Request, res: express.Response, _next: express.NextFunction) {
  res.status(error instanceof HttpError ? error.status : 500).json({ error: (error as Error).message, code: error instanceof HttpError ? error.code : "INTERNAL_ERROR", ...(error instanceof HttpError && error.details ? { details: error.details } : {}) });
}

test("真实HTTP router：管理员只读报告，401/403/400与fail-closed，响应不含内容或路径", async t => {
  const h = await harness(t);
  const workspace = new WorkspaceService(h.store, path.join(h.root, "workspace.json"));
  t.after(() => workspace.shutdown());
  const access = new AccessService(h.store, workspace, "");
  async function createUser(username: string, role: "admin" | "user") {
    const user = (await access.create({ userId: randomUUID(), username, displayName: username, password: "isolated-bottleneck-password", role })).user;
    return { ...(await access.login(username, "isolated-bottleneck-password")), user };
  }
  const admin = await createUser("bottleneck-admin", "admin");
  const member = await createUser("bottleneck-user", "user");
  const run = makeRun(randomUUID(), { workflowSteps: [directStep("private-provider")], createdAt: atOffset(-30), startedAt: atOffset(-20), finishedAt: atOffset(-10) });
  seedRun(h.store, h.settings.projectDirectory, run, lifecycle(-20, -10, -30));
  const service = new BottleneckService({ store: h.store, loadProject: async () => h.settings.projectDirectory, now: () => new Date(atOffset(0)), metrics: () => ({}), logSnapshot: () => logSnapshot() });

  const app = express();
  app.use(express.json());
  app.use(access.middleware(async () => h.settings.projectDirectory));
  app.use(createBottleneckRouter(service, () => handleBottleneckReport));
  app.use(errorHandler);
  const server = app.listen(0, "127.0.0.1");
  await new Promise<void>(resolve => server.once("listening", resolve));
  t.after(() => new Promise<void>(resolve => { server.close(() => resolve()); server.closeAllConnections(); }));
  const base = "http://127.0.0.1:" + (server.address() as { port: number }).port;

  async function get(query = "", token?: string) {
    const response = await fetch(base + "/api/v1/maintenance/bottleneck-report" + query, { headers: token ? { authorization: "Bearer " + token } : {} });
    return { status: response.status, body: await response.json() as { error?: string; code?: string; data?: unknown }, cache: response.headers.get("cache-control") };
  }

  const anonymous = await get();
  assert.equal(anonymous.status, 401);
  assert.equal(anonymous.body.code, "AUTH_REQUIRED");
  const forbidden = await get("", member.token);
  assert.equal(forbidden.status, 403);
  assert.equal(forbidden.body.code, "ADMIN_REQUIRED");
  const invalid = await get("?windowHours=169", admin.token);
  assert.equal(invalid.status, 400);
  assert.equal(invalid.body.code, "INVALID_BOTTLENECK_QUERY");
  const ok = await get("?windowHours=24", admin.token);
  assert.equal(ok.status, 200);
  assert.equal(ok.cache, "no-store");
  const report = bottleneckReportSchema.parse(ok.body);
  assert.equal(report.totals.runsObserved, 1);
  assert.equal(report.groups[0]?.provider, "direct:private-provider");
  const json = JSON.stringify(report);
  assert.doesNotMatch(json, /SECRET_PROMPT_VALUE|SECRET_API_KEY_VALUE|SECRET\/PROJECT\/PATH|workflow\.json/);

  assert.equal(Object.hasOwn(report, "stepTimings"), false);
  seedTimingBenchmark(h.store, h.settings.projectDirectory);
  const measured = await get("?view=steps", admin.token);
  assert.equal(measured.status, 200);
  assertTimingBenchmark(bottleneckReportSchema.parse(measured.body));
  assert.equal((await get("?view=steps", member.token)).status, 403);
  assert.equal((await get("?view=unsupported", admin.token)).body.code, "INVALID_BOTTLENECK_QUERY");

  // Defense in depth: mounting the router without the shared identity middleware must fail closed.
  const bare = express();
  bare.use(express.json());
  bare.use(createBottleneckRouter(service, () => handleBottleneckReport));
  bare.use(errorHandler);
  const bareServer = bare.listen(0, "127.0.0.1");
  await new Promise<void>(resolve => bareServer.once("listening", resolve));
  t.after(() => new Promise<void>(resolve => { bareServer.close(() => resolve()); bareServer.closeAllConnections(); }));
  const bareResponse = await fetch("http://127.0.0.1:" + (bareServer.address() as { port: number }).port + "/api/v1/maintenance/bottleneck-report");
  assert.equal(bareResponse.status, 403);
  assert.equal((await bareResponse.json() as { code: string }).code, "ADMIN_REQUIRED");
});
