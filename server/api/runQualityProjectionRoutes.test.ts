import assert from "node:assert/strict";
import test, { type TestContext } from "node:test";
import express from "express";
import { randomUUID } from "node:crypto";
import { aiHarness } from "../testing/aiSupport.js";
import { AccessService } from "../services/accessService.js";
import { RunQualityService } from "../services/runQualityService.js";
import { UserPortalService } from "../services/userPortalService.js";
import { createQualityRouter } from "./qualityRoutes.js";
import { createRunRouter } from "./runRoutes.js";
import { createAccessRouter, createAuthRouter } from "./accessRoutes.js";
import { HttpError } from "../errors.js";

const password = "quality-projection-password";

async function httpHarness(t: TestContext) {
  const h = await aiHarness(t);
  const access = new AccessService(h.store, h.workspace, "");
  const quality = new RunQualityService(access, async () => h.settings, async (project, id) => h.service.getRun(project, id), () => false);
  const portal = new UserPortalService(access, h.scenes, h.service, undefined, quality);
  const resolveSubmitter = (userId: string) => { const user = access.find(userId); return user ? { userId: user.id, username: user.username, displayName: user.displayName } : undefined; };
  const app = express();
  app.use(express.json());
  app.use(createAuthRouter(access));
  app.use(access.middleware(async () => h.settings.projectDirectory));
  app.use(createQualityRouter(quality));
  app.use(createAccessRouter(access, portal));
  app.use(createRunRouter(h.service, async () => h.settings, resolveSubmitter, quality));
  app.use((error: unknown, _req: express.Request, res: express.Response, _next: express.NextFunction) => res.status(error instanceof HttpError ? error.status : 500).json({ code: error instanceof HttpError ? error.code : "INTERNAL_ERROR" }));
  const server = app.listen(0, "127.0.0.1");
  await new Promise<void>(resolve => server.once("listening", resolve));
  t.after(() => new Promise<void>(resolve => { server.close(() => resolve()); server.closeAllConnections(); }));
  const base = "http://127.0.0.1:" + (server.address() as { port: number }).port;
  const api = async (route: string, token = "", body?: unknown) => {
    const response = await fetch(base + route, { method: body === undefined ? "GET" : "POST", headers: { ...(token ? { Authorization: "Bearer " + token } : {}), ...(body === undefined ? {} : { "Content-Type": "application/json" }) }, body: body === undefined ? undefined : JSON.stringify(body) });
    return { response, data: await response.json() as Record<string, any> };
  };
  const create = async (name: string, role: "admin" | "user") => {
    const user = (await access.create({ userId: randomUUID(), username: name, displayName: name, password, role })).user;
    const session = await access.login(name, password);
    return { user, token: session.token };
  };
  return { ...h, access, quality, portal, api, create };
}

test("HTTP 闭环：管理员与本人各自读到同一 quality 投影，越权与未登录被拒，且不泄露正文", async t => {
  const h = await httpHarness(t);
  const admin = await h.create("quality-http-admin", "admin");
  const owner = await h.create("quality-http-owner", "user");
  const other = await h.create("quality-http-other", "user");
  const project = h.settings.projectDirectory;
  const runId = randomUUID();
  const version = ((await h.workspace.get()) as any).sceneVersions.demo.versions[0];
  await h.service.submit({ runId, workflow: version.workflow as any, inputValues: { flag: true } }, { ownerUserId: owner.user.id, authorize: () => undefined });
  const run = await h.service.wait(project, runId);
  assert.equal(run.status, "completed");
  assert.equal(run.outputs.length > 0, true, "闭环运行必须有输出，规格/内容层才适用");

  const created = await h.api("/api/v1/runs/" + runId + "/critiques", admin.token, {
    critiqueId: randomUUID(), scope: "spec", verdict: "pass", summary: "规格正文不应泄露", reviewer: "qa", source: "manual",
  });
  assert.equal(created.response.status, 201);
  assert.equal(created.data.critique.scope, "spec");
  const content = await h.api("/api/v1/runs/" + runId + "/critiques", admin.token, {
    critiqueId: randomUUID(), verdict: "warn", summary: "内容正文不应泄露", reviewer: "qa", source: "manual",
    findings: [{ severity: "major", message: "问题正文不应泄露" }],
  });
  assert.equal(content.response.status, 201);
  assert.equal(content.data.critique.scope, "content", "HTTP 省略 scope 默认 content");

  const adminRead = await h.api("/api/v1/runs/" + runId, admin.token);
  assert.equal(adminRead.response.status, 200);
  assert.equal(adminRead.data.receipt.quality.spec.state, "pass");
  assert.equal(adminRead.data.receipt.quality.content.state, "warn");
  assert.equal(adminRead.data.receipt.quality.delivery.state, "not_applicable");
  assert.equal(adminRead.data.receipt.quality.overall, "warn");
  assert.doesNotMatch(JSON.stringify(adminRead.data.receipt.quality), /不应泄露/);

  const ownRead = await h.api("/api/v1/self/runs/" + runId, owner.token);
  assert.equal(ownRead.response.status, 200);
  assert.deepEqual(ownRead.data.receipt.quality, adminRead.data.receipt.quality, "本人详情与管理员详情同一投影口径");
  assert.doesNotMatch(JSON.stringify(ownRead.data), /不应泄露/);
  assert.equal((await h.api("/api/v1/self/runs/" + runId, other.token)).response.status, 404, "他人运行不可见");
  assert.equal((await h.api("/api/v1/self/runs/" + runId, "")).response.status, 401);
  assert.equal((await h.api("/api/v1/runs/" + runId, "")).response.status, 401);
  assert.equal((await h.api("/api/v1/runs/" + runId, owner.token)).response.status, 403, "管理员运行详情不接受普通用户凭证");
  assert.equal((await h.api("/api/v1/runs/" + runId + "/critiques", owner.token, { critiqueId: randomUUID(), scope: "spec", verdict: "pass", summary: "越权", reviewer: "u", source: "manual" })).response.status, 403);

  // 读取不生成也不改写：同一 run 再读仍是同一投影。
  const again = await h.api("/api/v1/runs/" + runId, admin.token);
  assert.deepEqual(again.data.receipt.quality, adminRead.data.receipt.quality);
  assert.equal((await h.api("/api/v1/runs/" + runId + "/audit", admin.token)).response.status, 200);
});
