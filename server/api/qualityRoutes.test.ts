import assert from "node:assert/strict";
import test from "node:test";
import path from "node:path";
import { randomUUID } from "node:crypto";
import express from "express";
import { harness, id } from "../testing/testSupport.js";
import { WorkspaceService } from "../services/workspaceService.js";
import { AccessService } from "../services/accessService.js";
import { RunQualityService } from "../services/runQualityService.js";
import { createQualityRouter } from "./qualityRoutes.js";
import { HttpError } from "../errors.js";
import { runAuditSchema, runCritiqueEnvelope, runCritiquePage } from "../domain/runQualityContracts.js";
import type { RunRecord } from "../domain/types.js";

function fixtureRun(): RunRecord {
  return {
    runId: id("quality-http-run"), sceneId: "demo", workflowName: "质检HTTP场景", status: "completed",
    createdAt: "2026-10-10T02:00:00.000Z", startedAt: "2026-10-10T02:00:01.000Z", finishedAt: "2026-10-10T02:01:01.000Z",
    workflow: {
      publishedScene: { versionId: "version-h", version: "feed0001", publishedAt: "2026-10-01T00:00:00.000Z" },
      inputs: [{ key: "brief", type: "text", required: true }],
      steps: [{ id: "writer", name: "写分镜", kind: "capability", capabilityId: "core.llm", outputs: [{ key: "storyboard", type: "json" }] }],
      outputs: [{ key: "final", type: "json", sourceRef: "step.writer.outputs.storyboard" }],
    },
    inputValues: { brief: "做一个三镜短片" },
    steps: [{ stepId: "writer", name: "写分镜", status: "completed", durationMs: 5000, agentPrompt: "PROMPT-HTTP", outputs: { storyboard: { shots: 3 } }, outputTypes: { storyboard: "json" } }],
    outputs: [{ key: "final", label: "分镜", type: "json", value: { shots: 3 } }],
    artifacts: { directory: "F:/private/http-run", inputs: "", workflow: "", runtime: "", output: "" },
  };
}

async function harnessWithRouter(t: Parameters<typeof harness>[0], options: { bare?: boolean } = {}) {
  const h = await harness(t);
  const workspace = new WorkspaceService(h.store, path.join(h.root, "workspace.json"));
  t.after(() => workspace.shutdown());
  const access = new AccessService(h.store, workspace, "");
  const password = "quality-http-password";
  const create = async (username: string, role: "admin" | "user") => {
    const user = (await access.create({ userId: randomUUID(), username, displayName: username, password, role })).user;
    return { user, token: (await access.login(username, password)).token };
  };
  const admin = await create("qhttp-admin", "admin");
  const member = await create("qhttp-user", "user");
  const run = fixtureRun();
  h.store.importRun(h.settings.projectDirectory, run);
  const service = new RunQualityService(access, async () => h.settings, async (project, runId) => h.store.getRun(project, runId), () => false);
  const app = express();
  app.use(express.json());
  // bare 模式刻意不挂身份中间件，用来证明路由会失败关闭而不是静默放行。
  if (!options.bare) app.use(access.middleware(async () => h.settings.projectDirectory));
  app.use(createQualityRouter(service));
  app.use((error: unknown, _req: express.Request, res: express.Response, _next: express.NextFunction) => res.status(error instanceof HttpError ? error.status : 500).json({ error: (error as Error).message, code: error instanceof HttpError ? error.code : "INTERNAL_ERROR", ...(error instanceof HttpError && error.details ? { details: error.details } : {}) }));
  const server = app.listen(0, "127.0.0.1");
  await new Promise<void>(resolve => server.once("listening", resolve));
  t.after(() => new Promise<void>(resolve => { server.close(() => resolve()); server.closeAllConnections(); }));
  const base = "http://127.0.0.1:" + (server.address() as { port: number }).port;
  async function api(route: string, token = "", body?: unknown, method = body === undefined ? "GET" : "POST") {
    const response = await fetch(base + route, { method, headers: { ...(token ? { Authorization: "Bearer " + token } : {}), ...(body === undefined ? {} : { "Content-Type": "application/json" }) }, body: body === undefined ? undefined : JSON.stringify(body) });
    return { response, data: await response.json() as Record<string, any> };
  }
  const critiqueBody = (extra: Record<string, unknown> = {}) => ({ critiqueId: randomUUID(), verdict: "warn", summary: "整体可用，逐镜失败未拦住", reviewer: "外部质检AI", source: "agent", findings: [{ severity: "major", message: "失败未拦住", stepId: "writer" }], recommendations: ["补失败处理"], ...extra });
  return { ...h, access, admin, member, run, service, api, critiqueBody };
}

test("质检HTTP：管理员可用、普通用户与匿名被拒，未挂身份中间件时失败关闭", async t => {
  const h = await harnessWithRouter(t);
  const audit = await h.api("/api/v1/runs/" + h.run.runId + "/audit", h.admin.token);
  assert.equal(audit.response.status, 200);
  assert.equal(runAuditSchema.safeParse(audit.data).success, true);
  assert.equal(audit.response.headers.get("cache-control"), "no-store");
  assert.equal((await h.api("/api/v1/runs/" + h.run.runId + "/audit", h.member.token)).response.status, 403);
  assert.equal((await h.api("/api/v1/runs/" + h.run.runId + "/audit")).response.status, 401);
  assert.equal((await h.api("/api/v1/runs/" + h.run.runId + "/audit?promptLimit=10", h.admin.token)).data.code, "INVALID_RUN_QUALITY_REQUEST");
  assert.equal((await h.api("/api/v1/runs/" + h.run.runId + "/audit?promptLimit=abc", h.admin.token)).data.code, "INVALID_RUN_QUALITY_REQUEST");
  assert.equal((await h.api("/api/v1/runs/" + id("missing-run") + "/audit", h.admin.token)).data.code, "RUN_NOT_FOUND");
  assert.equal((await h.api("/api/v1/runs/" + h.run.runId + "/audit?stepId=ghost", h.admin.token)).data.code, "RUN_AUDIT_STEP_NOT_FOUND");
  // 身份中间件缺失时必须失败关闭：不能因为路由顺序变化而变成匿名可写。
  const bare = await harnessWithRouter(t, { bare: true });
  assert.equal((await bare.api("/api/v1/runs/" + bare.run.runId + "/audit")).response.status, 403);
  assert.equal((await bare.api("/api/v1/runs/" + bare.run.runId + "/critiques", "", bare.critiqueBody())).response.status, 403);
});

test("质检HTTP：建档/列表/详情/状态收敛与409对账路径", async t => {
  const h = await harnessWithRouter(t);
  const created = await h.api("/api/v1/runs/" + h.run.runId + "/critiques", h.admin.token, h.critiqueBody());
  assert.equal(created.response.status, 201);
  const envelope = runCritiqueEnvelope.parse(created.data);
  assert.equal(envelope.critique.runId, h.run.runId);
  assert.equal(envelope.critique.findings[0]!.stepId, "writer");
  assert.equal((await h.api("/api/v1/runs/" + h.run.runId + "/critiques", h.member.token, h.critiqueBody())).response.status, 403);
  const duplicate = await h.api("/api/v1/runs/" + h.run.runId + "/critiques", h.admin.token, h.critiqueBody({ critiqueId: envelope.critique.id }));
  assert.equal(duplicate.response.status, 409);
  assert.equal(duplicate.data.code, "RUN_CRITIQUE_ALREADY_EXISTS");
  for (const body of [h.critiqueBody({ verdict: "great" }), h.critiqueBody({ score: 101 }), h.critiqueBody({ unknownKey: 1 }), h.critiqueBody({ findings: [{ severity: "blocker", message: "x" }] })]) {
    assert.equal((await h.api("/api/v1/runs/" + h.run.runId + "/critiques", h.admin.token, body)).data.code, "INVALID_RUN_QUALITY_REQUEST");
  }
  const list = runCritiquePage.parse((await h.api("/api/v1/runs/" + h.run.runId + "/critiques?limit=1", h.admin.token)).data);
  assert.equal(list.total, 1);
  assert.equal(list.items[0]!.findingsOmitted, true);
  assert.equal((await h.api("/api/v1/runs/" + h.run.runId + "/critiques?verdict=pass", h.admin.token)).data.total, 0);
  assert.equal((await h.api("/api/v1/runs/" + h.run.runId + "/critiques?cursor=not-a-cursor", h.admin.token)).data.code, "INVALID_ACCESS_CURSOR");
  assert.equal((await h.api("/api/v1/runs/" + h.run.runId + "/critiques", h.member.token)).response.status, 403);
  const detail = await h.api("/api/v1/quality/critiques/" + envelope.critique.id, h.admin.token);
  assert.equal(detail.response.status, 200);
  assert.equal(runCritiqueEnvelope.parse(detail.data).nextAction, "update_run_critique");
  assert.equal((await h.api("/api/v1/quality/critiques/" + randomUUID(), h.admin.token)).data.code, "RUN_CRITIQUE_NOT_FOUND");
  assert.equal((await h.api("/api/v1/quality/critiques/" + envelope.critique.id, h.member.token)).response.status, 403);
  // 状态收敛：非法跳转与过期revision都必须先对账。
  const illegal = await h.api("/api/v1/quality/critiques/" + envelope.critique.id, h.admin.token, { revision: envelope.critique.revision, status: "fixed" }, "PATCH");
  assert.equal(illegal.data.code, "RUN_CRITIQUE_STATE_CONFLICT");
  const stale = await h.api("/api/v1/quality/critiques/" + envelope.critique.id, h.admin.token, { revision: 99, status: "accepted" }, "PATCH");
  assert.equal(stale.data.code, "RUN_CRITIQUE_REVISION_CONFLICT");
  const accepted = await h.api("/api/v1/quality/critiques/" + envelope.critique.id, h.admin.token, { revision: envelope.critique.revision, status: "accepted", note: "确认要修" }, "PATCH");
  assert.equal(runCritiqueEnvelope.parse(accepted.data).nextAction, "preview_rerun");
  assert.equal((await h.api("/api/v1/quality/critiques/" + envelope.critique.id, h.member.token, { revision: 1, status: "accepted" }, "PATCH")).response.status, 403);
});
