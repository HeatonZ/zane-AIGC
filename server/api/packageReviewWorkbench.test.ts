import assert from "node:assert/strict";
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { randomUUID } from "node:crypto";
import test, { type TestContext } from "node:test";

import express from "express";
import { aiHarness } from "../testing/aiSupport.js";
import { AccessService } from "../services/accessService.js";
import { UserPortalService } from "../services/userPortalService.js";
import { PackageService } from "../services/packageService.js";
import { PackageCatalogueService } from "../services/packageCatalogueService.js";
import { CodeScenePackageService, isScenePackageBillableIdentity } from "../services/codeScenePackageService.js";
import { PackageReviewWorkbenchService } from "../services/packageReviewWorkbenchService.js";
import { CreditService } from "../services/creditService.js";
import { createAccessRouter, createAuthRouter } from "./accessRoutes.js";
import { HttpError } from "../errors.js";
import { validatePresentation } from "../domain/packageContracts.js";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import PackageReviewWorkbench from "../../src/components/PackageReviewWorkbench.js";

const password = "review-workbench-password-2026";
const stateKey = "review-state";

async function waitFor(check: () => Promise<boolean>) {
  for (let attempt = 0; attempt < 100; attempt += 1) {
    if (await check()) return;
    await new Promise(resolve => setTimeout(resolve, 20));
  }
  throw new Error("condition not met");
}

const manifest = {
  title: "审查工作台",
  version: "1.0.0",
  executor: { sceneId: "review-scene", versionId: "review-v1" },
  entry: "index.mjs",
  inputs: [
    { key: "review_action", type: "text", required: true },
    { key: "item_id", type: "text", required: false },
    { key: "note", type: "textarea", required: false, maximum: 500 },
    { key: "rules", type: "textarea", required: false, maximum: 20000 },
  ],
  presentation: {
    layout: "workspace",
    workspace: {
      title: "X 审查台",
      stateKey,
      reviewWorkbench: {
        stateKey,
        private: true,
        listPath: "queue",
        itemFields: { id: "id", title: "title", status: "status", body: "body", context: "context", url: "url", candidates: "candidates" },
        task: { path: "task", statusField: "status", fields: ["lastRun"] , lifecycle: { actionId: "task.tick", intervalMs: 1000, maxRounds: 2 } },
        rules: { path: "rules", inputKey: "rules", valueField: "text" },
        actions: [
          { id: "review.approve", label: "通过", runAction: "review_action", fixed: { review_action: "approve" }, fields: [{ key: "item_id", source: "item", from: "id" }] },
          { id: "review.reject", label: "拒绝", runAction: "review_action", fixed: { review_action: "reject" }, fields: [{ key: "item_id", source: "item", from: "id" }, { key: "note", source: "user", type: "textarea", required: true, maxLength: 500 }] },
          { id: "rules.save", label: "保存规则", runAction: "review_action", fixed: { review_action: "rules" }, fields: [{ key: "rules", source: "user", type: "textarea", required: true }] },
          { id: "task.start", label: "启动", runAction: "review_action", fixed: { review_action: "start" } },
        ],
      },
    },
  },
};

const CODE = `export default function create(framework) {
  return {
    async run({ inputs, action }) {
      const key = inputs.action === "task.tick" ? "${stateKey}" : "action-log";
      if (key === "${stateKey}") {
        const current = await framework.store.get(key);
        await framework.store.set(key, { ...current.value, lastAction: inputs.review_action ?? inputs.action, lastInput: inputs }, { expectedRevision: current.revision });
      } else {
        await framework.store.set(key, { lastAction: inputs.review_action, lastInput: inputs });
      }
      return { ok: true };
    },
    task: { async tick({ signal }) {
      if (signal.aborted) throw signal.reason;
      const current = await framework.store.get("${stateKey}");
      await framework.store.set("${stateKey}", { ...current.value, tickCount: (current.value.tickCount ?? 0) + 1 }, { expectedRevision: current.revision });
      return { tickCount: (current.value.tickCount ?? 0) + 1 };
    } },
  };
}`;

const STATE_CODE = `export default function create(framework) {
  return {
    async run({ inputs, action }) {
      const current = await framework.store.get("${stateKey}");
      const base = current?.value ?? { queue: [], task: { status: "idle" }, rules: { text: "旧规则" } };
      const next = (action === "seed" || inputs.review_action === "seed") ? { queue: [{ id: "a", title: "第一条 <img src=x>", status: "pending", body: "正文 <script>bad</script>", context: "上下文", url: "https://example.test/post", candidates: ["回复一", "回复二"] }], ownerScope: framework.env.ownerScope, task: { status: "idle", lastRun: "ok", secret: "no leak" }, rules: { text: "旧规则" } } : { ...base, lastAction: inputs.review_action ?? action };
      await framework.store.set("${stateKey}", next, { expectedRevision: current?.revision ?? 0 });
    },
    task: { async tick({ signal }) {
      if (signal.aborted) throw signal.reason;
      const current = await framework.store.get("${stateKey}");
      const next = { ...current?.value, tickCount: (current?.value?.tickCount ?? 0) + 1 };
      await framework.store.set("${stateKey}", next, { expectedRevision: current?.revision ?? 0 });
      return next;
    } },
  };
}`;

async function harness(t: TestContext, options: { enforceCreditAccount?: boolean } = {}) {
  const h = await aiHarness(t);
  const credits = new CreditService(h.store);
  h.useCredits(credits);
  const access = new AccessService(h.store, h.workspace, "");
  const portal = new UserPortalService(access, h.scenes, h.service, credits);
  const config = new PackageService(h.store, h.scenes, h.service, access, credits);
  const packages = new CodeScenePackageService({
    store: h.store, scenes: h.scenes, runs: h.service, assets: h.assets, credits, access,
    authorizeTaskRound: async (identity, packageId) => {
      const current = access.refresh(identity);
      access.authorizePackage(current, packageId);
      // 与宿主 index.ts 一致：管理员没有积分账户也照常运行场景包审核任务。
      if (options.enforceCreditAccount && current.role !== "admin" && !h.store.creditAccount(current.id)) throw new Error("账号不存在");
    },
    loadSettings: async () => h.settings,
  });
  const catalogue = new PackageCatalogueService(config, packages);
  const workbench = new PackageReviewWorkbenchService(packages);
  const app = express();
  app.use(express.json());
  app.use(createAuthRouter(access));
  app.use(access.middleware(async () => h.settings.projectDirectory));
  app.use(createAccessRouter(access, portal, credits, catalogue, undefined, workbench));
  app.use((error: unknown, _req: express.Request, res: express.Response, _next: express.NextFunction) =>
    res.status(error instanceof HttpError ? error.status : 500).json({ error: (error as Error).message, code: error instanceof HttpError ? error.code : "INTERNAL_ERROR" }));
  const server = app.listen(0, "127.0.0.1");
  await new Promise<void>(resolve => server.once("listening", resolve));
  t.after(() => new Promise<void>(resolve => { server.close(() => resolve()); server.closeAllConnections(); }));
  const base = "http://127.0.0.1:" + (server.address() as { port: number }).port;
  const api = async (route: string, token: string, body?: unknown) => {
    const response = await fetch(base + route, {
      method: body === undefined ? "GET" : "POST",
      headers: { "Content-Type": "application/json", ...(token ? { Authorization: "Bearer " + token } : {}) },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    return { response, data: await response.json() as Record<string, any> };
  };
  const create = async (name: string, grant: string[]) => {
    const created = await access.create({ userId: randomUUID(), username: name, displayName: name, password, role: "user" });
    if (grant.length) await access.setPackages({ userId: created.user.id, revision: created.user.revision ?? 0, packageIds: grant }, new Set(grant));
    const session = await access.login(name, password);
    // 宿主任务必须拿到登录签发的真实 Identity（authVersion/credentialId），不能拿 UserAccount cast。
    return { id: created.user.id, token: session.token, identity: access.authenticate(session.token) };
  };
  const createAdmin = async (name: string) => {
    const created = await access.create({ userId: randomUUID(), username: name, displayName: name, password, role: "admin" });
    const session = await access.login(name, password);
    return { id: created.user.id, token: session.token, identity: access.authenticate(session.token) };
  };
  return { h, access, packages, api, create, createAdmin, base };
}

async function writePackage(h: { h: { settings: { projectDirectory: string } }; packages: CodeScenePackageService }, packageId: string, code = CODE, overrideManifest?: Record<string, unknown>) {
  const dir = path.join(h.h.settings.projectDirectory, "scene-packages", packageId);
  await mkdir(dir, { recursive: true });
  await writeFile(path.join(dir, "package.json"), JSON.stringify({ zaneScenePackage: overrideManifest ?? manifest }));
  await writeFile(path.join(dir, "index.mjs"), code);
  await h.packages.loadAll();
}

test("review workbench: permission, bounded actions, optimistic concurrency, old packages, no store writes", async (t) => {
  const h = await harness(t);
  await writePackage(h, "review_pkg", STATE_CODE);
  await writePackage(h, "legacy_pkg", CODE, { title: "旧包", version: "1.0.0", executor: manifest.executor, entry: "index.mjs", inputs: [] });
  const owner = await h.create("review_owner", ["review_pkg", "legacy_pkg"]);
  const stranger = await h.create("review_stranger", []);
  const run = async (token: string, body: unknown) => h.api("/api/v1/self/packages/review_pkg/workbench/actions", token, body);
  const get = async (token: string) => h.api("/api/v1/self/packages/review_pkg/workbench", token);

  const initial = await h.api("/api/v1/self/packages/review_pkg/runs", owner.token, { packageRunId: randomUUID(), inputValues: { review_action: "seed" } });
  assert.equal(initial.response.status, 202);
  await waitFor(async () => {
    const s = await h.api("/api/v1/self/packages/review_pkg/state?key=" + stateKey, owner.token);
    return s.response.status === 200;
  });

  const view = await get(owner.token);
  assert.equal(view.response.status, 200);
  assert.deepEqual(view.data.items.map((item: { key: string }) => item.key), ["a"]);
  assert.equal(view.data.items[0].title, "第一条 <img src=x>");
  assert.equal(view.data.task.status, "idle");
  assert.equal(view.data.rules, "旧规则");
  assert.equal(view.data.items[0].detail.body, "正文 <script>bad</script>");
  assert.equal(view.data.items[0].detail.candidates.length, 2);
  assert.deepEqual(view.data.task.fields, { lastRun: "ok" });
  assert.equal(view.data.task.fields.secret, undefined);
  assert.equal((await get(stranger.token)).response.status, 403);
  assert.equal((await run(stranger.token, { actionId: "review.approve", itemKey: "a" })).response.status, 403);

  const denied = await run(owner.token, { actionId: "review.approve", itemKey: "a", values: { store: { anything: true } } });
  assert.equal(denied.response.status, 400);
  assert.equal(denied.data.code, "PACKAGE_WORKBENCH_INPUT_DENIED");
  const unknownAction = await run(owner.token, { actionId: "store.write", itemKey: "a" });
  assert.equal(unknownAction.response.status, 400);
  assert.equal(unknownAction.data.code, "PACKAGE_WORKBENCH_ACTION_DENIED");
  const tooLong = await run(owner.token, { actionId: "review.reject", itemKey: "a", values: { note: "x".repeat(501) } });
  assert.equal(tooLong.response.status, 400);
  assert.equal(tooLong.data.code, "PACKAGE_WORKBENCH_INPUT_INVALID");
  const conflict = await run(owner.token, { actionId: "review.approve", itemKey: "a", expectedRevision: view.data.revision + 1 });
  assert.equal(conflict.response.status, 409);
  assert.equal(conflict.data.code, "PACKAGE_WORKBENCH_CONFLICT");

  const approved = await run(owner.token, { actionId: "review.approve", itemKey: "a", expectedRevision: view.data.revision });
  assert.equal(approved.response.status, 202);
  assert.equal(approved.data.actionId, "review.approve");
  const other = await h.create("review_other", ["review_pkg"]);
  const otherState = await h.api("/api/v1/self/packages/review_pkg/state?key=" + stateKey, other.token);
  assert.equal(otherState.response.status, 404, "同包用户不应读到另一用户的私有状态");
  const forged = await h.api("/api/v1/self/packages/review_pkg/workbench/actions", owner.token, { actionId: "rules.save", values: { rules: "x", userId: "review_other" } });
  assert.equal(forged.response.status, 400);
  await waitFor(async () => {
    const detail = await h.api("/api/v1/self/package-runs", owner.token);
    return Array.isArray(detail.data.items);
  });
  const scopedAfter = await h.api("/api/v1/self/packages/review_pkg/state?key=" + stateKey, owner.token);
  assert.equal(scopedAfter.response.status, 200);
  assert.equal(scopedAfter.data.value.lastAction, "approve");
  const started = await h.api("/api/v1/self/packages/review_pkg/workbench/actions", owner.token, { actionId: "task.start", expectedRevision: scopedAfter.data.revision });
  assert.equal(started.response.status, 202);
  await waitFor(async () => {
    const result = await get(owner.token);
    return result.data.task?.lifecycle?.rounds === 2;
  });
  assert.equal((await get(owner.token)).data.task?.lifecycle?.active, false);
  await h.api("/api/v1/self/packages/review_pkg/runs", other.token, { packageRunId: randomUUID(), inputValues: { review_action: "seed" } });
  await waitFor(async () => {
    const state = await h.api("/api/v1/self/packages/review_pkg/state?key=" + stateKey, other.token);
    return state.response.status === 200;
  });
  const otherStateValue = await h.api("/api/v1/self/packages/review_pkg/state?key=" + stateKey, other.token);
  const ownerStateValue = await h.api("/api/v1/self/packages/review_pkg/state?key=" + stateKey, owner.token);
  assert.notEqual(otherStateValue.data.value.ownerScope, ownerStateValue.data.value.ownerScope);
  // 旧全局 store 文档不能借私有工作台泄漏给没有本人 scoped 账的用户。
  h.h.store.putDocument(h.h.settings.projectDirectory, "codeScenePackageStore", {
    id: `review_pkg/${stateKey}`, packageId: "review_pkg", key: stateKey, revision: 0,
    value: { ownerScope: "global", secret: "leak" }, updatedAt: new Date().toISOString(),
  }, 0);
  const fresh = await h.create("review_fresh", ["review_pkg"]);
  assert.equal((await get(fresh.token)).response.status, 404);
  const privateForOther = await get(other.token);
  assert.equal(privateForOther.response.status, 200);
  assert.equal(privateForOther.data.items.length, 1);
  await h.packages.dispose(1000);
  assert.ok([404, 409].includes((await h.api("/api/v1/self/packages/legacy_pkg/workbench", owner.token)).response.status));
  assert.equal(h.packages.get("legacy_pkg")?.status, "ok");
});

test("review workbench accepts feedback actions while preserving the original action IDs", async () => {
  const ids = ["review.approve", "review.reject", "review.skip", "review.edit", "rules.save", "task.start", "task.pause", "task.once"];
  const feedbackIds = ["feedback.import", "feedback.evaluate"];
  const base = structuredClone(manifest);
  base.presentation.workspace.reviewWorkbench.actions = ids.map(id => ({ id, label: id, runAction: "review_action", fixed: { review_action: id } }));
  const original = validatePresentation(base.presentation);
  assert.deepEqual(original?.workspace?.reviewWorkbench?.actions.map(action => action.id), ids);
  const withFeedback = structuredClone(base);
  withFeedback.presentation.workspace.reviewWorkbench.actions.push(...feedbackIds.map(id => ({ id, label: id, runAction: "review_action", fixed: { review_action: id } })));
  const validated = validatePresentation(withFeedback.presentation);
  assert.deepEqual(validated?.workspace?.reviewWorkbench?.actions.slice(-2).map(action => action.id), feedbackIds);

  const duplicate = structuredClone(withFeedback);
  duplicate.presentation.workspace.reviewWorkbench.actions.push({ id: "feedback.import", label: "重复", runAction: "review_action", fixed: { review_action: "feedback.import" } });
  assert.throws(() => validatePresentation(duplicate.presentation), (error: unknown) => error instanceof HttpError && error.code === "INVALID_PACKAGE_WORKBENCH");

  const unknown = structuredClone(base);
  unknown.presentation.workspace.reviewWorkbench.actions.push({ id: "feedback.execute", label: "未知", runAction: "review_action", fixed: { review_action: "feedback.execute" } });
  assert.throws(() => validatePresentation(unknown.presentation), (error: unknown) => error instanceof HttpError && error.code === "INVALID_PACKAGE_WORKBENCH");
});

test("review workbench contract rejects unsupported action names and unbounded payloads", async () => {
  const bad = structuredClone(manifest);
  bad.presentation.workspace.reviewWorkbench.actions[0].id = "eval";
  assert.throws(() => validatePresentation(bad.presentation), (error: unknown) => error instanceof HttpError && error.code === "INVALID_PACKAGE_WORKBENCH");
});

test("feedback workbench actions use only manifest-declared inputs through the existing run path", async (t) => {
  const h = await harness(t);
  const feedbackManifest = structuredClone(manifest) as any;
  delete feedbackManifest.executor;
  feedbackManifest.executionPolicy = { mode: "local", actions: ["review"] };
  feedbackManifest.inputs = [
    { key: "action", type: "text", required: true },
    { key: "review_action", type: "text", required: true },
    { key: "feedback_text", type: "textarea", required: true, maximum: 2000 },
  ];
  feedbackManifest.presentation.workspace.reviewWorkbench.actions = ["feedback.import", "feedback.evaluate"].map(id => ({
    id, label: id, runAction: "review", fixed: { review_action: id },
    fields: [{ key: "feedback_text", source: "user", type: "textarea", required: true, maxLength: 2000 }],
  }));
  const feedbackCode = `export default function create(framework) {
    return { async run({ inputs }) {
      if (inputs.review_action === "seed") {
        const current = await framework.store.get("${stateKey}");
        await framework.store.set("${stateKey}", { queue: [], task: { status: "idle" }, rules: { text: "" } }, { expectedRevision: current?.revision ?? 0 });
        return { ok: true };
      }
      const actionLog = await framework.store.get("action-log");
      await framework.store.set("action-log", { lastAction: inputs.review_action, lastInput: inputs }, { expectedRevision: actionLog?.revision ?? 0 });
      return { ok: true };
    } };
  }`;
  await writePackage(h, "feedback_actions", feedbackCode, feedbackManifest);
  const owner = await h.create("feedback_action_owner", ["feedback_actions"]);
  await h.packages.startForUser(owner.identity, "feedback_actions", { action: "review", inputValues: { review_action: "seed", feedback_text: "seed" } });
  await waitFor(async () => {
    const seeded = await h.api("/api/v1/self/packages/feedback_actions/state?key=" + stateKey, owner.token);
    return seeded.response.status === 200;
  });
  for (const actionId of ["feedback.import", "feedback.evaluate"]) {
    const denied = await h.api("/api/v1/self/packages/feedback_actions/workbench/actions", owner.token, {
      actionId, values: { feedback_text: "只传声明字段", injected: "不应通过" },
    });
    assert.equal(denied.response.status, 400);
    assert.equal(denied.data.code, "PACKAGE_WORKBENCH_INPUT_DENIED");
    const accepted = await h.api("/api/v1/self/packages/feedback_actions/workbench/actions", owner.token, {
      actionId, values: { feedback_text: "声明值" },
    });
    assert.equal(accepted.response.status, 202);
    assert.equal(accepted.data.actionId, actionId);
    await waitFor(async () => {
      const mapped = await h.api("/api/v1/self/packages/feedback_actions/state?key=action-log", owner.token);
      return mapped.response.status === 200 && mapped.data.value.lastAction === actionId;
    });
    const mapped = await h.api("/api/v1/self/packages/feedback_actions/state?key=action-log", owner.token);
    assert.deepEqual(mapped.data.value.lastInput, { action: "review", review_action: actionId, feedback_text: "声明值" });
  }
  await assert.rejects(
    () => h.packages.startForUser(owner.identity, "feedback_actions", { action: "store.write", inputValues: { feedback_text: "x", review_action: "store.write" } }),
    (error: unknown) => error instanceof HttpError && error.code === "PACKAGE_LOCAL_ACTION_DENIED",
  );
});

test("local execution policy is explicit and does not weaken legacy executor requirement", async (t) => {
  const h = await harness(t);
  await writePackage(h, "local_pkg", CODE, {
    title: "本地导入", version: "1.0.0", entry: "index.mjs", inputs: manifest.inputs,
    executionPolicy: { mode: "local", actions: ["bootstrap", "import", "rules", "review"] },
  });
  await writePackage(h, "legacy_no_executor", CODE, { title: "旧包", version: "1.0.0", entry: "index.mjs", inputs: [] });
  assert.equal(h.packages.get("local_pkg")?.status, "ok");
  assert.equal(h.packages.get("legacy_no_executor")?.status, "error");
  assert.equal(h.packages.get("legacy_no_executor")?.error?.includes("执行场景"), true);
});

test("review workbench renders bounded detail as text and disables undeclared auto lifecycle", () => {
  const html = renderToStaticMarkup(createElement(PackageReviewWorkbench, {
    packageId: "pkg",
    contract: { stateKey, actions: [{ id: "task.start", label: "自动启动", runAction: "start" }] },
    api: async () => ({}) as never,
    onBack: () => undefined,
    initialView: {
      stateKey, revision: 1, items: [{ key: "x", title: "标题", detail: { body: "<script>bad</script>", candidates: ["回复"] } }],
      task: { status: "idle" },
      actions: [{ id: "task.start", label: "自动启动", needsItem: false, fields: [] }],
    },
  }));
  assert.match(html, /&lt;script&gt;bad&lt;\/script&gt;/);
  assert.match(html, /disabled=""[^>]*title="服务未声明宿主可管理的周期任务"|title="服务未声明宿主可管理的周期任务"[^>]*disabled=""/);
  assert.doesNotMatch(html, /<script>bad<\/script>/);
});

test("host lifecycle: two serial rounds, restart after pause, auth revoke stops, missing account blocked", async (t) => {
  const h = await harness(t);
  const lifecycleCode = `export default function create(framework) {
    let active = 0, maxActive = 0;
    const stateKey = "life-state";
    return {
      async run() { return { ok: true }; },
      task: { async tick({ signal }) {
        if (signal.aborted) throw signal.reason;
        active += 1; maxActive = Math.max(maxActive, active);
        await new Promise(resolve => setTimeout(resolve, 10));
        const current = await framework.store.get(stateKey);
        const count = (current?.value?.count ?? 0) + 1;
        await framework.store.set(stateKey, { count, maxActive }, { expectedRevision: current?.revision ?? 0 });
        active -= 1;
        return { count };
      } },
    };
  }`;
  await writePackage(h, "life_pkg", lifecycleCode, {
    title: "生命周期", version: "1.0.0", entry: "index.mjs", inputs: [],
    executionPolicy: { mode: "local", actions: ["bootstrap", "import", "rules", "review", "task.tick"] },
    presentation: { layout: "workspace", workspace: { title: "生命周期", reviewWorkbench: {
      stateKey: "life-state", actions: [{ id: "task.start", label: "启动", runAction: "task.tick" }],
      task: { path: "task", statusField: "status", lifecycle: { actionId: "task.tick", intervalMs: 1000, maxRounds: 2 } },
    } } },
  });
  const owner = await h.create("life_owner", ["life_pkg"]);
  await h.packages.startTask(owner.identity, "life_pkg", { intervalMs: 1000, maxRounds: 2 });
  await waitFor(async () => {
    const state = await h.api("/api/v1/self/packages/life_pkg/state?key=life-state", owner.token);
    return state.response.status === 200 && state.data.value.count === 2;
  });
  const state = await h.api("/api/v1/self/packages/life_pkg/state?key=life-state", owner.token);
  assert.equal(state.data.value.maxActive, 1);
  assert.equal(h.packages.taskStatus(owner.identity, "life_pkg").active, false);
  await h.packages.startTask(owner.identity, "life_pkg", { intervalMs: 1000, maxRounds: 4 });
  await waitFor(() => Promise.resolve(h.packages.taskStatus(owner.identity, "life_pkg").rounds === 3));
  await h.packages.pauseTask(owner.identity, "life_pkg");
  assert.equal(h.packages.taskStatus(owner.identity, "life_pkg").active, false);
  await h.packages.startTask(owner.identity, "life_pkg", { intervalMs: 1000, maxRounds: 4 });
  await waitFor(() => Promise.resolve(h.packages.taskStatus(owner.identity, "life_pkg").rounds === 4));
  await h.packages.dispose(1000);
  assert.equal(h.packages.taskStatus(owner.identity, "life_pkg").active, false);
  await assert.rejects(() => h.packages.startTask({ id: "no_such_account", username: "x", displayName: "x", role: "user" } as never, "life_pkg", { intervalMs: 1000 }));
  assert.throws(() => h.packages.pauseTask({ id: "no_such_account", username: "x", displayName: "x", role: "user" } as never, "life_pkg"), (error: unknown) => error instanceof HttpError && error.status === 404);
});

test("paused task failure settles its own run without stopping replacement task", async (t) => {
  const h = await harness(t);
  let releaseFirst!: () => void;
  let firstEntered!: () => void;
  const entered = new Promise<void>(resolve => { firstEntered = resolve; });
  const gate = new Promise<void>(resolve => { releaseFirst = resolve; });
  const tickRunIds: string[] = [];
  let tickCalls = 0;
  const lifecycleCode = `export default function create() {
    return { async run() { return {}; }, task: { async tick({ runId }) {
      const call = globalThis.__nextTickCall();
      globalThis.__tickRunIds.push(runId);
      if (call === 1) { globalThis.__firstEntered(); await globalThis.__gate; throw new Error("old round failed"); }
      return { ok: true };
    } } };
  }`;
  // 暂停/重启会重建包模块；用宿主测试桩跨模块计数，确保只有旧轮被阻断。
  const globals = globalThis as unknown as Record<string, unknown>;
  globals.__nextTickCall = () => ++tickCalls;
  globals.__tickRunIds = tickRunIds;
  globals.__firstEntered = firstEntered;
  globals.__gate = gate;
  await writePackage(h, "restart_race_pkg", lifecycleCode, {
    title: "重启竞态", version: "1.0.0", entry: "index.mjs", inputs: [],
    pricing: { version: 1, base: 1 },
    executionPolicy: { mode: "local", actions: ["task.tick"] },
    presentation: { layout: "workspace", workspace: { title: "重启竞态", reviewWorkbench: { stateKey: "race", actions: [{ id: "task.start", label: "启动", runAction: "task.tick" }], task: { path: "task", statusField: "status", lifecycle: { actionId: "task.tick", intervalMs: 1000 } } } } },
  });
  const owner = await h.create("restart_race_owner", ["restart_race_pkg"]);
  const credits = new CreditService(h.h.store);
  credits.adjust({ userId: owner.id, revision: 0, delta: 100, note: "测试充值" });
  const before = h.h.store.creditAccount(owner.id)?.balance ?? 0;
  try {
    await h.packages.startTask(owner.identity, "restart_race_pkg", { intervalMs: 1000 });
    await entered;
    await h.packages.pauseTask(owner.identity, "restart_race_pkg");
    await h.packages.startTask(owner.identity, "restart_race_pkg", { intervalMs: 1000, maxRounds: 1 });
    releaseFirst();
    await waitFor(() => Promise.resolve(h.packages.taskStatus(owner.identity, "restart_race_pkg").rounds === 1));
    assert.equal(tickRunIds.length, 2);
    const [oldRunId, newRunId] = tickRunIds;
    const oldRun = await h.packages.getRunDetail("restart_race_pkg", oldRunId);
    const newRun = await h.packages.getRunDetail("restart_race_pkg", newRunId);
    // 旧轮只结算自己的预扣；barrier 后的新轮不受旧 catch 影响，仍成功且只扣一次。
    assert.equal(oldRun.status, "failed");
    assert.ok(oldRun.credit);
    assert.equal(oldRun.credit?.settlement?.refunded, oldRun.credit.total);
    assert.equal(newRun.status, "completed");
    assert.ok(newRun.credit);
    assert.equal(newRun.credit?.settlement?.charged, newRun.credit.total);
    assert.equal(h.packages.taskStatus(owner.identity, "restart_race_pkg").error, undefined);
    assert.equal(h.h.store.creditAccount(owner.id)?.balance, before - newRun.credit.total);
  } finally {
    releaseFirst();
    delete globals.__nextTickCall;
    delete globals.__tickRunIds;
    delete globals.__firstEntered;
    delete globals.__gate;
    await h.packages.dispose(1000);
  }
});

test("revoked session cannot resume host lifecycle", async (t) => {
  const h = await harness(t);
  await writePackage(h, "revoke_pkg", `export default function create() { return { async run() { return {}; }, task: { async tick() { return {}; } } }; }`, {
    title: "撤销测试", version: "1.0.0", entry: "index.mjs", inputs: [],
    executionPolicy: { mode: "local", actions: ["task.tick"] },
    presentation: { layout: "workspace", workspace: { reviewWorkbench: { stateKey: "revoke-state", actions: [{ id: "task.start", label: "启动", runAction: "start" }], task: { path: "task", statusField: "status", lifecycle: { actionId: "task.tick", intervalMs: 1000 } } } } },
  });
  const owner = await h.create("revoke_owner", ["revoke_pkg"]);
  h.access.logout(owner.identity);
  await assert.rejects(() => h.packages.startTask(owner.identity, "revoke_pkg", { intervalMs: 1000 }), (error: unknown) => error instanceof HttpError && error.code === "AUTH_REQUIRED");
});

test("local opt-in never bypasses fixed paid model executors", async (t) => {
  const h = await harness(t);
  const attemptedScenes: string[] = [];
  h.h.scenes.prepare = async (sceneId: string) => { attemptedScenes.push(sceneId); throw new Error("must not reach model prepare"); };
  const escapeCode = `export default function create(framework) { return { async run() { return framework.scenes.run({ sceneId: "arbitrary", versionId: "arbitrary" }); } }; }`;
  await writePackage(h, "model_escape", escapeCode, {
    title: "模型越权尝试", version: "1.0.0", entry: "index.mjs", inputs: [{ key: "action", type: "text" }],
    executionPolicy: { mode: "local", actions: ["review"] },
  });
  const owner = await h.create("model_escape_owner", ["model_escape"]);
  const submitted = await h.packages.startForUser(owner.identity, "model_escape", { action: "review", inputValues: {} });
  await waitFor(async () => {
    const runs = await h.api("/api/v1/self/package-runs", owner.token);
    return runs.data.items?.some((run: { packageRunId: string; status: string }) => run.packageRunId === submitted.packageRun.packageRunId && run.status === "failed") === true;
  });
  const detail = await h.packages.getRunDetail("model_escape", submitted.packageRun.packageRunId);
  assert.equal(detail.errorCode, "PACKAGE_LOCAL_MODEL_ACTION_DENIED");
  assert.deepEqual(attemptedScenes, []);
});

test("failed task round refunds its reserved credits", async (t) => {
  const h = await harness(t);
  const credits = new CreditService(h.h.store);
  const failCode = `export default function create() { return { async run() { return {}; }, task: { async tick() { throw new Error("round failed"); } } }; }`;
  await writePackage(h, "refund_pkg", failCode, {
    title: "退款测试", version: "1.0.0", entry: "index.mjs", inputs: [],
    pricing: { version: 1, base: 1 },
    executionPolicy: { mode: "local", actions: ["task.tick"] },
    presentation: { layout: "workspace", workspace: { reviewWorkbench: { stateKey: "refund-state", actions: [{ id: "task.start", label: "启动", runAction: "start" }], task: { path: "task", statusField: "status", lifecycle: { actionId: "task.tick", intervalMs: 1000 } } } } },
  });
  const owner = await h.create("refund_owner", ["refund_pkg"]);
  credits.adjust({ userId: owner.id, revision: 0, delta: 100, note: "测试充值" });
  const before = h.h.store.creditAccount(owner.id)?.balance ?? 0;
  await h.packages.startTask(owner.identity, "refund_pkg", { intervalMs: 1000 });
  await waitFor(() => Promise.resolve(Boolean(h.packages.taskStatus(owner.identity, "refund_pkg").error)));
  assert.equal(h.h.store.creditAccount(owner.id)?.balance ?? 0, before);
  await h.packages.dispose(1000);
});

test("accepted package action still checks expected revision at execution time", async (t) => {
  const h = await harness(t);
  const raceCode = `export default function create(framework) {
    return { async run() {
      const current = await framework.store.get("race-state");
      const next = { count: (current?.value?.count ?? 0) + 1 };
      await framework.store.set("race-state", next, { expectedRevision: current?.revision ?? 0 });
      return next;
    } };
  }`;
  await writePackage(h, "race_pkg", raceCode, {
    title: "并发revision测试", version: "1.0.0", entry: "index.mjs", inputs: [{ key: "action", type: "text" }],
    executionPolicy: { mode: "local", actions: ["review"] },
  });
  const owner = await h.create("race_owner", ["race_pkg"]);
  const waitRun = async (packageRunId: string, status: string) => waitFor(async () => {
    const runs = await h.api("/api/v1/self/package-runs", owner.token);
    return runs.data.items?.some((run: { packageRunId: string; status: string }) => run.packageRunId === packageRunId && run.status === status) === true;
  });
  const first = await h.packages.startForUser(owner.identity, "race_pkg", { action: "review", inputValues: {} });
  await waitRun(first.packageRun.packageRunId, "completed");
  // 受理时的 revision 来自读取快照；到真正 commit 时旧 revision 必须被宿主再次拒绝。
  const stale = await h.packages.startForUser(owner.identity, "race_pkg", { action: "review", inputValues: {} }, { expectedStore: { key: "race-state", revision: 0 } });
  await waitRun(stale.packageRun.packageRunId, "failed");
  const detail = await h.packages.getRunDetail("race_pkg", stale.packageRun.packageRunId);
  assert.equal(detail.errorCode, "PACKAGE_STORE_CONFLICT");
});

test("admin scene-review entry uses only the server session and rejects forged client admin flags", async (t) => {
  const h = await harness(t);
  const admin = await h.createAdmin("scene_review_admin");
  const user = await h.create("scene_review_user", []);

  const adminView = await h.api("/api/v1/admin/scene-review/access", admin.token);
  assert.equal(adminView.response.status, 200);
  assert.equal(adminView.data.allowed, true);
  assert.equal(adminView.data.user.role, "admin");

  const forgedQuery = await h.api("/api/v1/admin/scene-review/access?isAdmin=true&admin=true&role=admin", user.token);
  assert.equal(forgedQuery.response.status, 403);
  const forgedBody = await h.api("/api/v1/admin/scene-review/access", user.token, { isAdmin: true, admin: true, role: "admin" });
  assert.equal(forgedBody.response.status, 403);
  const anonymous = await h.api("/api/v1/admin/scene-review/access", "");
  assert.equal(anonymous.response.status, 401);
});

test("admin scene package workbench runs without credits while users still reserve and settle", async (t) => {
  const h = await harness(t, { enforceCreditAccount: true });
  const priced = structuredClone(manifest) as any;
  delete priced.executor;
  priced.pricing = { version: 1, base: 3 };
  priced.executionPolicy = { mode: "local", actions: ["bootstrap", "review", "task.tick"] };
  priced.inputs = [{ key: "action", type: "text" }, ...priced.inputs.filter((field: { key: string }) => field.key !== "action")];
  priced.presentation.workspace.reviewWorkbench.actions = [
    { id: "review.approve", label: "通过", runAction: "review", fixed: { review_action: "approve" }, fields: [{ key: "item_id", source: "item", from: "id" }] },
  ];
  await writePackage(h, "credit_admin_pkg", STATE_CODE, priced);

  const admin = await h.createAdmin("credit_free_admin");
  const adminBalanceBefore = h.h.store.creditAccount(admin.id)?.balance ?? 0;
  assert.equal(adminBalanceBefore, 0);

  const seeded = await h.api("/api/v1/self/packages/credit_admin_pkg/runs", admin.token, {
    packageRunId: randomUUID(), action: "bootstrap", inputValues: { review_action: "seed" },
  });
  assert.equal(seeded.response.status, 202);
  await waitFor(async () => {
    const state = await h.api("/api/v1/self/packages/credit_admin_pkg/state?key=" + stateKey, admin.token);
    return state.response.status === 200;
  });
  const seedDetail = await h.packages.getRunDetail("credit_admin_pkg", seeded.data.packageRun.packageRunId);
  assert.equal(seedDetail.credit, undefined);

  const view = await h.api("/api/v1/self/packages/credit_admin_pkg/workbench", admin.token);
  assert.equal(view.response.status, 200);
  const forgedAction = await h.api("/api/v1/self/packages/credit_admin_pkg/workbench/actions", admin.token, {
    actionId: "review.approve", itemKey: "a", expectedRevision: view.data.revision, isAdmin: false, role: "user",
  });
  assert.equal(forgedAction.response.status, 400);
  assert.equal(forgedAction.data.code, "INVALID_PACKAGE_WORKBENCH_REQUEST");
  const approved = await h.api("/api/v1/self/packages/credit_admin_pkg/workbench/actions", admin.token, {
    actionId: "review.approve", itemKey: "a", expectedRevision: view.data.revision,
  });
  assert.equal(approved.response.status, 202);
  await waitFor(async () => {
    const state = await h.api("/api/v1/self/packages/credit_admin_pkg/state?key=" + stateKey, admin.token);
    return state.response.status === 200 && state.data.value.lastAction === "approve";
  });
  const adminRun = await h.packages.getRunDetail("credit_admin_pkg", approved.data.packageRun.packageRunId);
  assert.equal(adminRun.status, "completed");
  assert.equal(adminRun.credit, undefined);
  assert.equal(h.h.store.creditAccount(admin.id)?.balance ?? 0, adminBalanceBefore);

  await h.packages.startTask(admin.identity, "credit_admin_pkg", { intervalMs: 1000, maxRounds: 1 });
  await waitFor(() => Promise.resolve(h.packages.taskStatus(admin.identity, "credit_admin_pkg").rounds === 1));
  assert.equal(h.packages.taskStatus(admin.identity, "credit_admin_pkg").error, undefined);
  assert.equal(h.h.store.creditAccount(admin.id)?.balance ?? 0, adminBalanceBefore);

  const user = await h.create("credit_user", ["credit_admin_pkg"]);
  await assert.rejects(
    () => h.packages.startForUser(user.identity, "credit_admin_pkg", { packageRunId: randomUUID(), action: "bootstrap", inputValues: { review_action: "seed" } }),
    (error: unknown) => error instanceof HttpError && error.code === "CREDIT_INSUFFICIENT",
  );
  const ledger = new CreditService(h.h.store);
  ledger.adjust({ userId: user.id, revision: 0, delta: 100, note: "测试充值" });
  const before = h.h.store.creditAccount(user.id)?.balance ?? 0;
  const submitted = await h.packages.startForUser(user.identity, "credit_admin_pkg", {
    packageRunId: randomUUID(), action: "bootstrap", inputValues: { review_action: "seed" },
  });
  let userRun = await h.packages.getRunDetail("credit_admin_pkg", submitted.packageRun.packageRunId);
  for (let attempt = 0; attempt < 200 && !["completed", "failed"].includes(userRun.status); attempt += 1) {
    await new Promise(resolve => setTimeout(resolve, 20));
    userRun = await h.packages.getRunDetail("credit_admin_pkg", submitted.packageRun.packageRunId);
  }
  assert.equal(userRun.status, "completed", JSON.stringify(userRun));
  assert.equal(userRun.credit?.settlement?.charged, 3);
  assert.equal(h.h.store.creditAccount(user.id)?.balance ?? 0, before - 3);

  assert.equal(isScenePackageBillableIdentity(admin.identity), false);
  assert.equal(isScenePackageBillableIdentity(user.identity), true);
  assert.equal(isScenePackageBillableIdentity(undefined), false);
  await h.packages.dispose(1000);
});
