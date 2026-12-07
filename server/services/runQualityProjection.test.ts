import assert from "node:assert/strict";
import test from "node:test";
import path from "node:path";
import { randomUUID } from "node:crypto";
import type { RunRecord } from "../domain/types.js";
import { harness, id } from "../testing/testSupport.js";
import { WorkspaceService } from "./workspaceService.js";
import { AccessService } from "./accessService.js";
import { RunQualityService } from "./runQualityService.js";
import { businessRun, runReceipt } from "./runDetailService.js";
import { latestCritiqueByScope, projectRunQuality, runQualityProjectionSchema } from "../domain/runQualityProjection.js";
import type { RunCritique } from "../domain/runQualityContracts.js";

function fixtureRun(overrides: Partial<RunRecord> = {}): RunRecord {
  return {
    runId: id("projection-run"), sceneId: "demo", workflowName: "分层投影场景", runTitle: "第三批",
    status: "completed", createdAt: "2026-10-10T01:00:00.000Z", startedAt: "2026-10-10T01:00:03.000Z", finishedAt: "2026-10-10T01:02:03.000Z",
    ownerUserId: "owner-1", submitter: { userId: "owner-1", username: "alice", displayName: "Alice" },
    workflow: {
      inputs: [{ key: "brief", type: "text", required: true }],
      steps: [{ id: "writer", name: "写分镜", kind: "capability", capabilityId: "core.llm", outputs: [{ key: "storyboard", type: "json" }] }],
      outputs: [{ key: "final", type: "json", sourceRef: "step.writer.outputs.storyboard" }],
    },
    inputValues: { brief: "一句话" },
    steps: [{ stepId: "writer", name: "写分镜", status: "completed", outputs: { storyboard: { shots: 1 } }, outputTypes: { storyboard: "json" } }],
    outputs: [{ key: "final", label: "清单", type: "json", value: { shots: 1 } }],
    artifacts: { directory: "F:/private/run-directory", inputs: "", workflow: "", runtime: "", output: "" },
    ...overrides,
  };
}

function critique(scope: RunCritique["scope"], verdict: RunCritique["verdict"], createdAt: string, idValue = randomUUID()): RunCritique {
  return {
    id: idValue, revision: 1, runId: "projection-run", ...(scope ? { scope } : {}), verdict,
    summary: "这段正文不应出现在回执里", findings: [{ id: "f1", severity: "major", message: "这条问题不应内联" }],
    recommendations: ["这条建议不应内联"], reviewer: "qa", source: "manual", status: "open", createdAt, updatedAt: createdAt,
  };
}

test("质检投影：旧记录按 content；每层取最新；overall 保守且不含正文", () => {
  const run = fixtureRun();
  const legacy = critique(undefined, "pass", "2026-10-10T02:00:00.000Z");
  const contentNewer = critique("content", "warn", "2026-10-10T03:00:00.000Z");
  const projection = projectRunQuality(run, [legacy, contentNewer]);
  assert.equal(runQualityProjectionSchema.safeParse(projection).success, true, "投影必须符合自己的机器契约：" + JSON.stringify(runQualityProjectionSchema.safeParse(projection).error?.issues));
  assert.equal(projection.content.state, "warn");
  assert.equal(projection.content.critiqueId, contentNewer.id, "按 createdAt 倒序取最新一条");
  assert.equal(projection.spec.state, "unverified", "没有 spec 记录就是未验证，不继承 content 的 pass");
  assert.equal(projection.delivery.state, "not_applicable", "没有媒体输出时交付不适用");
  assert.deepEqual(projection.applicable, ["spec", "content"]);
  assert.equal(projection.overall, "warn", "warn 优先于缺失层；不得因为缺 spec 就降成 unverified 或升成 pass");
  assert.doesNotMatch(JSON.stringify(projection), /不应出现在回执|不应内联|不应内联/, "投影不得内联 summary/findings/建议");

  // 同 createdAt 用 ID 破同序：ID 更大者视为更新。
  const low = critique("spec", "pass", "2026-10-10T04:00:00.000Z", "11111111-1111-4111-8111-111111111111");
  const high = critique("spec", "fail", "2026-10-10T04:00:00.000Z", "99999999-9999-4999-8999-999999999999");
  assert.equal(latestCritiqueByScope([low, high]).spec?.id, high.id);
  assert.equal(projectRunQuality(run, [low, high]).spec.state, "fail");
});

test("质检投影：fail > warn > unverified > pass；有媒体输出时 delivery 才适用", () => {
  const run = fixtureRun({ outputs: [{ key: "final", label: "清单", type: "json", value: {} }, { key: "clip", label: "片段", type: "video", value: "clip.mp4" }] });
  const base = [critique("spec", "pass", "2026-10-10T02:00:00.000Z"), critique("content", "pass", "2026-10-10T02:01:00.000Z"), critique("delivery", "pass", "2026-10-10T02:02:00.000Z")];
  assert.deepEqual(projectRunQuality(run, base).applicable, ["spec", "content", "delivery"]);
  assert.equal(projectRunQuality(run, base).overall, "pass");
  assert.equal(projectRunQuality(run, [...base, critique("spec", "warn", "2026-10-10T03:00:00.000Z")]).overall, "warn");
  assert.equal(projectRunQuality(run, [...base, critique("spec", "warn", "2026-10-10T03:00:00.000Z"), critique("delivery", "fail", "2026-10-10T03:01:00.000Z")]).overall, "fail");
  assert.equal(projectRunQuality(run, [base[0]!, base[1]!]).overall, "unverified", "delivery 适用但缺记录时 overall 必须 unverified");
  // 运行未终止：即使有输出也不评审。
  const running = projectRunQuality(fixtureRun({ status: "running" }), base);
  assert.deepEqual(running.applicable, []);
  assert.equal(running.spec.state, "not_applicable");
  assert.equal(running.overall, "not_applicable");
  // 终止但没有输出：规格/内容没有可评审产物。
  const noOutput = projectRunQuality(fixtureRun({ outputs: [], steps: [] }), base);
  assert.deepEqual(noOutput.applicable, []);
  assert.equal(noOutput.overall, "not_applicable");
});

test("回执接入：receipt.quality 始终存在；不传依赖时是 unverified/not_applicable，不抛错", () => {
  const run = fixtureRun();
  const withoutDependency = runReceipt(run, "owner");
  assert.equal(withoutDependency.quality.source, "run_critiques");
  assert.equal(withoutDependency.quality.spec.state, "unverified");
  assert.equal(withoutDependency.quality.delivery.state, "not_applicable");
  assert.equal(withoutDependency.quality.overall, "unverified");
  const withQuality = runReceipt(run, "owner", undefined, projectRunQuality(run, [critique("spec", "pass", "2026-10-10T02:00:00.000Z")]));
  assert.equal(withQuality.quality.spec.state, "pass");
  assert.equal(withQuality.quality.overall, "unverified");
  assert.notEqual(withQuality.revision, withoutDependency.revision, "质检结论变化必须改变回执 revision");
  assert.equal(businessRun(run).receipt.quality.overall, "unverified");
  assert.equal(businessRun(run, undefined, withQuality.quality).receipt.quality.spec.state, "pass");
});

async function projectionHarness(t: Parameters<typeof harness>[0]) {
  const h = await harness(t);
  const workspace = new WorkspaceService(h.store, path.join(h.root, "workspace.json"));
  t.after(() => workspace.shutdown());
  const access = new AccessService(h.store, workspace, "");
  const password = "projection-password";
  const create = async (username: string, role: "admin" | "user") => {
    const user = (await access.create({ userId: randomUUID(), username, displayName: username, password, role })).user;
    const session = await access.login(username, password);
    return { user, identity: access.authenticate(session.token) };
  };
  const admin = await create("projection-admin", "admin");
  const member = await create("projection-user", "user");
  const run = fixtureRun();
  h.store.importRun(h.settings.projectDirectory, run);
  const service = new RunQualityService(access, async () => h.settings, async (project, runId) => h.store.getRun(project, runId), () => false);
  return { ...h, access, admin, member, run, service };
}

test("质检服务：分层写入持久化，默认 content，读取投影不写库", async t => {
  const h = await projectionHarness(t);
  const project = h.settings.projectDirectory;
  const created = await h.service.createCritique(h.admin.identity, {
    runId: h.run.runId, critiqueId: randomUUID(), verdict: "warn", summary: "正文不应外泄",
    reviewer: "qa", source: "manual", findings: [{ severity: "major", message: "问题不应外泄" }], recommendations: ["建议不应外泄"],
  });
  assert.equal(created.critique.scope, "content", "省略 scope 默认 content");
  const spec = await h.service.createCritique(h.admin.identity, {
    runId: h.run.runId, critiqueId: randomUUID(), scope: "spec", verdict: "fail", summary: "规格正文",
    reviewer: "qa", source: "manual",
  });
  assert.equal(spec.critique.scope, "spec");
  await assert.rejects(() => h.service.createCritique(h.admin.identity, {
    runId: h.run.runId, critiqueId: randomUUID(), scope: "unknown", verdict: "pass", summary: "x", reviewer: "qa", source: "manual",
  }), (error: { code?: string }) => error.code === "INVALID_RUN_QUALITY_REQUEST");
  const denied: { code?: string } = await h.service.createCritique(h.member.identity, {
    runId: h.run.runId, critiqueId: randomUUID(), scope: "spec", verdict: "pass", summary: "越权", reviewer: "u", source: "manual",
  }).then(() => ({}), (error: { code?: string }) => error);
  assert.equal(denied.code, "ADMIN_REQUIRED");

  const before = JSON.stringify(h.access.store.listDocuments<RunCritique>(project, "run-critiques"));
  const quality = h.service.qualityFor(project, h.run);
  assert.equal(quality.spec.state, "fail");
  assert.equal(quality.content.state, "warn");
  assert.equal(quality.overall, "fail");
  assert.doesNotMatch(JSON.stringify(quality), /正文不应外泄|问题不应外泄|建议不应外泄|规格正文/);
  const latest = await h.service.latestForRun(project, h.run.runId);
  assert.deepEqual(latest, quality, "latestForRun 与 qualityFor 同一口径");
  assert.equal(await h.service.latestForRun(project, id("missing-run")), undefined);
  assert.equal(JSON.stringify(h.access.store.listDocuments<RunCritique>(project, "run-critiques")), before, "读取投影不得写库或补写旧记录");

  const receipt = runReceipt(h.run, "owner", undefined, quality);
  assert.equal(receipt.quality.spec.critiqueId, spec.critique.id);
  assert.equal(receipt.quality.spec.updatedAt, spec.critique.updatedAt);
});

test("质检服务：旧记录缺 scope 按 content 解释且不回写", async t => {
  const h = await projectionHarness(t);
  const project = h.settings.projectDirectory;
  const legacyId = randomUUID();
  h.store.putDocument<RunCritique>(project, "run-critiques", {
    id: legacyId, revision: 1, runId: h.run.runId, verdict: "pass", summary: "旧记录",
    findings: [], recommendations: [], reviewer: "legacy", source: "manual", status: "open",
    createdAt: "2026-10-10T02:00:00.000Z", updatedAt: "2026-10-10T02:00:00.000Z",
  }, 0);
  const quality = h.service.qualityFor(project, h.run);
  assert.equal(quality.content.state, "pass");
  assert.equal(quality.content.critiqueId, legacyId);
  const stored = h.store.getDocument<RunCritique>(project, "run-critiques", legacyId);
  assert.equal(stored && "scope" in stored, false, "读取不得回写历史记录的 scope");
});
