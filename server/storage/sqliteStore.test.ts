import test from "node:test";
import assert from "node:assert/strict";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import { SqliteStore } from "./sqliteStore.js";
import { temporaryDirectory, id, workflow } from "../testing/testSupport.js";
import { runArtifactPaths } from "../artifacts/runArtifacts.js";
import type { RunRecord } from "../domain/types.js";

test("SQLite v1 升级保留工作区、运行、步骤、事件与提交快照，新增文档具备版本冲突保护", async t => {
  let store: SqliteStore | undefined;
  const root = await temporaryDirectory(t, () => store?.close());
  const filename = path.join(root, "metadata.db");
  const project = path.join(root, "project");
  store = new SqliteStore(filename);
  const definition = workflow();
  const run: RunRecord = { runId: id("migration"), sceneId: definition.sceneId!, workflowName: definition.name!,
    status: "completed", createdAt: "2026-01-01T00:00:00.000Z", startedAt: "2026-01-01T00:00:00.000Z",
    steps: [{stepId: "first", name: "第一步", status: "completed", outputs: {value: "旧数据"}}],
    outputs: [{key: "result", label: "结果", type: "text", value: "旧数据"}], inputValues: {}, workflow: definition,
    artifacts: runArtifactPaths(project, id("migration")) };
  const workspace = store.saveWorkspace({scenes: [{id: "old-scene"}]});
  const submission = {workflow: definition, inputValues: {story: "旧提交"}};
  store.createRun(project, run, submission);
  store.markImported(project);
  const events = store.events(project, run.runId);
  store.close(); store = undefined;
  const legacy = new DatabaseSync(filename);
  legacy.exec("DROP TABLE production_documents; PRAGMA user_version = 1;");
  legacy.close();
  store = new SqliteStore(filename);
  assert.deepEqual(store.getWorkspace(), workspace);
  assert.deepEqual(store.getRun(project, run.runId), run);
  assert.deepEqual(store.getSubmission(project, run.runId), submission);
  assert.deepEqual(store.events(project, run.runId), events);
  assert.ok(store.hasImported(project));
  const saved = store.putDocument(project, "assets", {id: "asset", revision: 0, name: "素材"}, 0);
  assert.equal(saved.revision, 1);
  assert.deepEqual(store.getDocument(project, "assets", "asset"), saved);
  assert.throws(() => store!.putDocument(project, "assets", saved, 0), /DOCUMENT_CONFLICT/);
  const inspect = new DatabaseSync(filename);
  assert.equal(inspect.prepare("PRAGMA user_version").get()!.user_version, 6);
  assert.equal(inspect.prepare("SELECT COUNT(*) n FROM run_steps").get()!.n, 1);
  inspect.close();
});

test("运行转移日志与来源写入同事务回滚，重复等待和终态各按序号记录", async t => {
  let store: SqliteStore | undefined;
  const root = await temporaryDirectory(t, () => store?.close());
  const project = path.join(root, "project");
  store = new SqliteStore(path.join(root, "metadata.db"));
  const definition = workflow();
  const run: RunRecord = { runId: id("journal"), sceneId: definition.sceneId!, workflowName: definition.name!, status: "queued", createdAt: new Date().toISOString(), startedAt: new Date().toISOString(), steps: [], outputs: [], inputValues: {}, workflow: definition, artifacts: runArtifactPaths(project, id("journal")) };
  store.createRun(project, run, {});
  const initialCount = store.listRunTransitions(project).length;
  assert.throws(() => store.saveRun(project, { ...run, status: "waiting", unsupported: 1n } as unknown as RunRecord, [{ type: "run.waiting" }]), /BigInt/);
  assert.equal(store.getRun(project, run.runId)?.status, "queued");
  assert.equal(store.listRunTransitions(project).length, initialCount);
  store.saveRun(project, { ...run, status: "running" }, [{ type: "run.started" }]);
  store.saveRun(project, { ...run, status: "waiting" }, [{ type: "run.waiting" }]);
  store.saveRun(project, { ...run, status: "waiting" }, [{ type: "run.waiting" }]);
  store.saveRun(project, { ...run, status: "completed" }, [{ type: "run.completed" }]);
  store.saveRun(project, { ...run, status: "completed" }, [{ type: "run.completed" }]);
  const scene = store.listRunTransitions(project).filter(row => row.sourceId === run.runId);
  assert.deepEqual(scene.map(row => [row.sourceRevision, row.status]), [[1, "queued"], [2, "running"], [3, "waiting"], [4, "waiting"], [5, "completed"], [6, "completed"]]);
});

test("包运行日志按集合隔离、waiting_confirm 归一化且重启后保留", async t => {
  let store: SqliteStore | undefined;
  const root = await temporaryDirectory(t, () => store?.close());
  const filename = path.join(root, "metadata.db");
  const project = path.join(root, "project");
  store = new SqliteStore(filename);
  store.putDocument(project, "packageRuns", { id: "config-run", revision: 0, status: "waiting_confirm" }, 0);
  store.putDocument(project, "packageRuns", { id: "config-run", revision: 1, status: "waiting_confirm" }, 1);
  store.putDocument(project, "packageRuns", { id: "config-run", revision: 2, status: "running" }, 2);
  store.putDocument(project, "packageRuns", { id: "config-run", revision: 3, status: "waiting_confirm" }, 3);
  store.putDocument(project, "packageRuns", { id: "config-run", revision: 4, status: "completed" }, 4);
  store.putDocument(project, "packageRuns", { id: "config-run", revision: 5, status: "completed" }, 5);
  store.putDocument(project, "codeScenePackageRuns", { id: "code-run", revision: 0, status: "running" }, 0);
  store.putDocument(project, "unrelated", { id: "other", revision: 0, status: "completed" }, 0);
  store.putDocument(project, "packageRuns", { id: "invalid", revision: 0, status: "pending" }, 0);
  const before = store.listRunTransitions(project);
  assert.deepEqual(before.map(row => [row.sourceCollection, row.sourceId, row.sourceRevision, row.status]), [
    ["packageRuns", "config-run", 1, "waiting"], ["packageRuns", "config-run", 3, "running"], ["packageRuns", "config-run", 4, "waiting"], ["packageRuns", "config-run", 5, "completed"], ["codeScenePackageRuns", "code-run", 1, "running"],
  ]);
  store.close(); store = undefined;
  store = new SqliteStore(filename);
  assert.deepEqual(store.listRunTransitions(project), before);
});

test("数据库版本高于当前支持版本时拒绝打开", async t => {
  const root = await temporaryDirectory(t);
  const filename = path.join(root, "future.db");
  const future = new DatabaseSync(filename);
  future.exec("PRAGMA user_version = 7;");
  future.close();
  assert.throws(() => new SqliteStore(filename), /高于当前应用支持的版本 6/);
});


test("订阅在事务内读取权威运行：调用方状态/快照被忽略，outbox 不落业务字段", async t => {
  let store: SqliteStore | undefined;
  const root = await temporaryDirectory(t, () => store?.close());
  const filename = path.join(root, "metadata.db"), project = path.join(root, "project");
  store = new SqliteStore(filename);
  const definition = workflow();
  const secret = "PROMPT-SECRET-9f3c";
  const run: RunRecord = { runId: id("scene-sub"), sceneId: definition.sceneId!, workflowName: definition.name!, ownerUserId: "owner-a", status: "running", createdAt: "2026-01-01T00:00:00.000Z", startedAt: "2026-01-01T00:00:00.000Z", steps: [], outputs: [], inputValues: { story: secret, credential: "credential-secret" }, workflow: definition, artifacts: runArtifactPaths(project, id("scene-sub")) };
  store.createRun(project, run, {});
  // 调用方先读到的仍是 running；随后转移在 create 之前提交，create 必须在同一事务内看到 waiting。
  assert.equal(store.getRun(project, run.runId)?.status, "running");
  store.saveRun(project, { ...run, status: "waiting" }, [{ type: "run.waiting" }]);
  const request = { id: "sub-scene", ownerUserId: "owner-a", projectDirectory: project, runKind: "scene_run" as const, runId: run.runId, statuses: ["waiting", "completed"] as Array<"waiting" | "completed">, context: { label: "safe" } };
  type CreateInput = Parameters<SqliteStore["createRunSubscription"]>[0];
  const created = store.createRunSubscription({ ...request, status: "failed", snapshot: { story: secret }, identity: "current" } as unknown as CreateInput);
  assert.equal(created.created, true);
  assert.deepEqual(store.listRunOutbox(request.id).map(item => [item.eventStatus, item.transitionIdentity]), [["waiting", "journal:2"]]);
  assert.ok(!("snapshot" in store.listRunOutbox(request.id)[0]));
  const inspect = new DatabaseSync(filename);
  const columns = (inspect.prepare("PRAGMA table_info(run_wake_outbox)").all() as unknown as Array<{ name: string }>).map(column => column.name);
  assert.ok(!columns.includes("snapshot_json"));
  const raw = JSON.stringify(inspect.prepare("SELECT * FROM run_wake_outbox").all());
  assert.ok(!raw.includes(secret));
  assert.ok(!raw.includes("credential-secret"));
  inspect.close();
  // 重复创建不重新读取运行，也不接受伪造状态。
  assert.equal(store.createRunSubscription({ ...request, status: "failed" } as unknown as CreateInput).created, false);
  assert.equal(store.listRunOutbox(request.id).length, 1);
  assert.throws(() => store!.createRunSubscription({ ...request, id: "sub-forged", ownerUserId: "owner-b" }), /SUBSCRIPTION_FORBIDDEN/);
  assert.throws(() => store!.createRunSubscription({ ...request, id: "sub-missing", runId: "missing-run" }), /SUBSCRIPTION_RUN_NOT_FOUND/);
  assert.throws(() => store!.createRunSubscription({ ...request, id: "sub-bad-status", statuses: ["bogus"] } as unknown as CreateInput), /INVALID_SUBSCRIPTION_STATUS/);
  store.saveRun(project, { ...run, status: "completed" }, [{ type: "run.completed" }]);
  assert.deepEqual(store.listRunOutbox(request.id).map(item => [item.eventStatus, item.transitionIdentity]), [["waiting", "journal:2"], ["completed", "journal:3"]]);
});

test("包订阅读取两个集合的权威状态并校验 owner，同状态不重发", async t => {
  t.mock.timers.enable({ apis: ["Date"], now: Date.UTC(2026, 0, 1) });
  let store: SqliteStore | undefined;
  const root = await temporaryDirectory(t, () => store?.close());
  const project = path.join(root, "project");
  store = new SqliteStore(path.join(root, "metadata.db"));
  store.putDocument(project, "packageRuns", { id: "pkg-race", revision: 0, status: "running", ownerUserId: "owner-a", inputValues: { prompt: "pkg-secret" } }, 0);
  // 外部读取已过期；等待转移发生在 create 之前，create 仍要入队 waiting。
  assert.equal(store.getDocument<{ status: string }>(project, "packageRuns", "pkg-race")?.status, "running");
  store.putDocument(project, "packageRuns", { id: "pkg-race", revision: 1, status: "waiting_confirm", ownerUserId: "owner-a", inputValues: { prompt: "pkg-secret" } }, 1);
  const request = { id: "sub-pkg", ownerUserId: "owner-a", projectDirectory: project, runKind: "package_run" as const, runId: "pkg-race", statuses: ["waiting", "completed"] as Array<"waiting" | "completed">, context: {} };
  store.createRunSubscription(request);
  assert.deepEqual(store.listRunOutbox(request.id).map(item => [item.eventStatus, item.transitionIdentity]), [["waiting", "journal:2"]]);
  store.putDocument(project, "packageRuns", { id: "pkg-race", revision: 2, status: "waiting_confirm", ownerUserId: "owner-a" }, 2);
  t.mock.timers.tick(1); // This case asserts chronological order between distinct instants.
  store.putDocument(project, "packageRuns", { id: "pkg-race", revision: 3, status: "completed", ownerUserId: "owner-a" }, 3);
  assert.deepEqual(store.listRunOutbox(request.id).map(item => [item.eventStatus, item.transitionIdentity]), [["waiting", "journal:2"], ["completed", "journal:3"]]);
  assert.ok(!JSON.stringify(store.listRunOutbox(request.id)).includes("pkg-secret"));
  assert.throws(() => store!.createRunSubscription({ ...request, id: "sub-pkg-forbidden", ownerUserId: "owner-b" }), /SUBSCRIPTION_FORBIDDEN/);
  store.putDocument(project, "codeScenePackageRuns", { id: "code-done", revision: 0, status: "completed", ownerUserId: "owner-a" }, 0);
  const code = store.createRunSubscription({ ...request, id: "sub-code", runId: "code-done" });
  assert.equal(code.created, true);
  assert.equal(store.listRunOutbox("sub-code")[0].transitionIdentity, "journal:4");
  store.putDocument(project, "codeScenePackageRuns", { id: "pkg-race", revision: 0, status: "running", ownerUserId: "owner-a" }, 0);
  assert.throws(() => store!.createRunSubscription({ ...request, id: "sub-ambiguous" }), /SUBSCRIPTION_RUN_AMBIGUOUS/);
});

test("同毫秒包运行唤醒不重复、不丢失；因果顺序来自权威 journal", t => {
  const now = Date.UTC(2026, 0, 1);
  t.mock.timers.enable({ apis: ["Date"], now });
  const store = new SqliteStore(":memory:");
  t.after(() => store.close());
  const project = "same-ms-project", runId = "same-ms-run", ownerUserId = "owner-a";
  const save = (revision: number, status: string) =>
    store.putDocument(project, "packageRuns", { id: runId, revision, status, ownerUserId }, revision);
  save(0, "running");
  save(1, "waiting_confirm");
  store.createRunSubscription({ id: "sub-pkg", ownerUserId, projectDirectory: project, runKind: "package_run", runId, statuses: ["waiting", "completed"] });
  save(2, "waiting_confirm");
  save(3, "completed");

  const outbox = store.listRunOutbox("sub-pkg");
  assert.equal(outbox.length, 2);
  assert.equal(new Set(outbox.map(item => item.outboxId)).size, 2);
  assert.deepEqual(new Set(outbox.map(item => item.createdAt)), new Set([new Date(now).toISOString()]));
  // Two durable identities are required; relative arrival at the same instant is not promised.
  assert.deepEqual(new Map(outbox.map(item => [item.transitionIdentity, item.eventStatus])),
    new Map([["journal:2", "waiting"], ["journal:3", "completed"]]));
  assert.deepEqual(store.listRunTransitions(project).filter(row => row.sourceId === runId).map(row => [row.journalId, row.status]),
    [[1, "running"], [2, "waiting"], [3, "completed"]]);
});

test("两连接租约：未过期不重领，过期换令牌，旧令牌完成被拒，终态不可变", async t => {
  let storeA: SqliteStore | undefined, storeB: SqliteStore | undefined;
  const root = await temporaryDirectory(t, () => { storeA?.close(); storeB?.close(); });
  const filename = path.join(root, "metadata.db"), project = path.join(root, "project");
  storeA = new SqliteStore(filename);
  storeA.putDocument(project, "packageRuns", { id: "lease-run", revision: 0, status: "running", ownerUserId: "u1" }, 0);
  const request = { id: "sub-lease", ownerUserId: "u1", projectDirectory: project, runKind: "package_run" as const, runId: "lease-run", statuses: ["waiting", "completed"] as Array<"waiting" | "completed"> };
  storeA.createRunSubscription(request);
  storeA.putDocument(project, "packageRuns", { id: "lease-run", revision: 1, status: "waiting_confirm", ownerUserId: "u1" }, 1);
  storeB = new SqliteStore(filename);
  const t0 = "9999-01-01T00:00:00.000Z";
  const first = storeA.claimRunOutbox(10, t0, 60_000);
  assert.equal(first.length, 1);
  assert.equal(first[0].attempts, 1);
  assert.ok(first[0].claimToken);
  assert.equal(first[0].leaseExpiresAt, "9999-01-01T00:01:00.000Z");
  // 另一连接与同连接在租约内都不能重复领取（不会立刻回收 claimed）。
  assert.deepEqual(storeB.claimRunOutbox(10, "9999-01-01T00:00:30.000Z", 60_000), []);
  assert.deepEqual(storeA.claimRunOutbox(10, t0, 60_000), []);
  // 重启后租约仍在，不会把进行中的投递当成可重领。
  storeA.close(); storeA = undefined; storeA = new SqliteStore(filename);
  assert.deepEqual(storeA.claimRunOutbox(10, "9999-01-01T00:00:30.000Z", 60_000), []);
  const second = storeB.claimRunOutbox(10, "9999-01-01T00:01:01.000Z", 60_000);
  assert.equal(second.length, 1);
  assert.notEqual(second[0].claimToken, first[0].claimToken);
  assert.equal(second[0].attempts, 2);
  assert.throws(() => storeA!.recordRunOutboxAttempt(first[0].outboxId, first[0].claimToken!, { outcome: "accepted" }, "9999-01-01T00:01:02.000Z"), /OUTBOX_LEASE_LOST/);
  const accepted = storeB.recordRunOutboxAttempt(second[0].outboxId, second[0].claimToken!, { outcome: "accepted" }, "9999-01-01T00:01:02.000Z");
  assert.equal(accepted.status, "accepted");
  assert.equal(accepted.claimToken, undefined);
  assert.throws(() => storeA!.recordRunOutboxAttempt(first[0].outboxId, first[0].claimToken!, { outcome: "retry", error: "late", nextAt: "9999-01-02T00:00:00.000Z" }, "9999-01-01T00:01:03.000Z"), /OUTBOX_TERMINAL/);
  assert.throws(() => storeB!.recordRunOutboxAttempt(second[0].outboxId, second[0].claimToken!, { outcome: "failed", error: "late" }, "9999-01-01T00:01:03.000Z"), /OUTBOX_TERMINAL/);
  assert.throws(() => storeB!.recordRunOutboxAttempt(second[0].outboxId, "", { outcome: "accepted" }), /OUTBOX_CLAIM_TOKEN_REQUIRED/);
  assert.deepEqual(storeA.listRunOutbox(request.id).map(item => [item.status, item.attempts]), [["accepted", 2]]);
});

test("取消竞争：取消后旧令牌不能复活；accepted 保持不可变", async t => {
  let store: SqliteStore | undefined;
  const root = await temporaryDirectory(t, () => store?.close());
  const filename = path.join(root, "metadata.db"), project = path.join(root, "project");
  store = new SqliteStore(filename);
  store.putDocument(project, "packageRuns", { id: "cancel-run", revision: 0, status: "running", ownerUserId: "u1" }, 0);
  const request = { id: "sub-cancel", ownerUserId: "u1", projectDirectory: project, runKind: "package_run" as const, runId: "cancel-run", statuses: ["waiting", "completed"] as Array<"waiting" | "completed"> };
  store.createRunSubscription(request);
  store.putDocument(project, "packageRuns", { id: "cancel-run", revision: 1, status: "waiting_confirm", ownerUserId: "u1" }, 1);
  const claimed = store.claimRunOutbox(10, "9999-01-01T00:00:00.000Z", 60_000);
  assert.equal(claimed.length, 1);
  assert.throws(() => store!.cancelRunSubscription(request.id, "u1", 0), /SUBSCRIPTION_CONFLICT/);
  const cancelled = store.cancelRunSubscription(request.id, "u1", 1);
  assert.equal(cancelled.revision, 2);
  assert.equal(cancelled.status, "cancelled");
  assert.throws(() => store!.recordRunOutboxAttempt(claimed[0].outboxId, claimed[0].claimToken!, { outcome: "accepted" }, "9999-01-01T00:00:10.000Z"), /OUTBOX_CANCELLED/);
  assert.equal(store.listRunOutbox(request.id)[0].status, "cancelled");
  assert.deepEqual(store.claimRunOutbox(10, "9999-01-02T00:00:00.000Z", 60_000), []);
  store.putDocument(project, "packageRuns", { id: "accept-run", revision: 0, status: "running", ownerUserId: "u1" }, 0);
  const request2 = { ...request, id: "sub-accept", runId: "accept-run" };
  store.createRunSubscription(request2);
  store.putDocument(project, "packageRuns", { id: "accept-run", revision: 1, status: "waiting_confirm", ownerUserId: "u1" }, 1);
  const claim2 = store.claimRunOutbox(10, "9999-01-03T00:00:00.000Z", 60_000);
  assert.equal(claim2.length, 1);
  const accepted = store.recordRunOutboxAttempt(claim2[0].outboxId, claim2[0].claimToken!, { outcome: "accepted" }, "9999-01-03T00:00:01.000Z");
  assert.equal(accepted.status, "accepted");
  const cancelled2 = store.cancelRunSubscription(request2.id, "u1", 1);
  assert.equal(cancelled2.status, "cancelled");
  assert.equal(store.listRunOutbox(request2.id)[0].status, "accepted");
  assert.throws(() => store!.recordRunOutboxAttempt(claim2[0].outboxId, claim2[0].claimToken!, { outcome: "failed", error: "late" }, "9999-01-03T00:00:02.000Z"), /OUTBOX_TERMINAL/);
  store.close(); store = undefined; store = new SqliteStore(filename);
  assert.equal(store.getRunSubscription(request.id, "u1")?.status, "cancelled");
  assert.equal(store.listRunOutbox(request2.id)[0].status, "accepted");
});

test("v5 outbox 迁移丢弃业务快照，只保留转移元数据", async t => {
  let store: SqliteStore | undefined;
  const root = await temporaryDirectory(t, () => store?.close());
  const filename = path.join(root, "metadata.db"), project = path.join(root, "project");
  store = new SqliteStore(filename);
  store.putDocument(project, "packageRuns", { id: "legacy-run", revision: 0, status: "running", ownerUserId: "u1" }, 0);
  const request = { id: "sub-legacy", ownerUserId: "u1", projectDirectory: project, runKind: "package_run" as const, runId: "legacy-run", statuses: ["waiting", "completed"] as Array<"waiting" | "completed"> };
  store.createRunSubscription(request);
  store.close(); store = undefined;
  const legacy = new DatabaseSync(filename);
  legacy.exec(`DROP TABLE run_wake_outbox;
    CREATE TABLE run_wake_outbox (
      outbox_id TEXT PRIMARY KEY, subscription_id TEXT NOT NULL REFERENCES run_subscriptions(subscription_id),
      transition_identity TEXT NOT NULL, project_directory TEXT NOT NULL, run_kind TEXT NOT NULL, run_id TEXT NOT NULL,
      event_status TEXT NOT NULL, snapshot_json TEXT NOT NULL,
      status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT, next_at TEXT NOT NULL, created_at TEXT NOT NULL,
      claimed_at TEXT, accepted_at TEXT, UNIQUE(subscription_id,transition_identity)
    );
    CREATE INDEX run_wake_outbox_ready ON run_wake_outbox(status,next_at,created_at);`);
  legacy.prepare("INSERT INTO run_wake_outbox VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)").run("legacy-row", request.id, "snapshot:waiting", project, "package_run", "legacy-run", "waiting", JSON.stringify({ prompt: "legacy-secret", token: "legacy-token" }), "claimed", 4, "boom", "9999-01-01T00:00:00.000Z", "2026-01-01T00:00:00.000Z", "2026-01-01T00:00:00.000Z", null);
  legacy.exec("PRAGMA user_version = 5;");
  legacy.close();
  store = new SqliteStore(filename);
  const inspect = new DatabaseSync(filename);
  assert.equal(inspect.prepare("PRAGMA user_version").get()!.user_version, 6);
  const columns = (inspect.prepare("PRAGMA table_info(run_wake_outbox)").all() as unknown as Array<{ name: string }>).map(column => column.name);
  assert.ok(!columns.includes("snapshot_json"));
  assert.ok(columns.includes("claim_token"));
  assert.ok(columns.includes("lease_expires_at"));
  const rows = inspect.prepare("SELECT * FROM run_wake_outbox").all() as unknown as Array<Record<string, unknown>>;
  assert.equal(rows.length, 1);
  assert.equal(rows[0].status, "pending");
  assert.equal(rows[0].attempts, 4);
  assert.ok(!JSON.stringify(rows).includes("legacy-secret"));
  assert.ok(!JSON.stringify(rows).includes("legacy-token"));
  inspect.close();
  const claimed = store.claimRunOutbox(10, "9999-01-02T00:00:00.000Z", 60_000);
  assert.equal(claimed.length, 1);
  assert.equal(claimed[0].eventStatus, "waiting");
});

test("租约到期拒绝完成，重试按 nextAt 领取，failed 不可覆盖", async t => {
  let a: SqliteStore | undefined, b: SqliteStore | undefined;
  const root = await temporaryDirectory(t, () => { a?.close(); b?.close(); });
  const project = path.join(root, "project"), filename = path.join(root, "metadata.db");
  a = new SqliteStore(filename); b = new SqliteStore(filename);
  a.putDocument(project, "packageRuns", { id: "retry", revision: 0, status: "completed", ownerUserId: "owner" }, 0);
  a.createRunSubscription({ id: "retry-sub", ownerUserId: "owner", projectDirectory: project, runKind: "package_run", runId: "retry", statuses: ["completed"] });
  const first = a.claimRunOutbox(1, "9999-01-01T00:00:00.000Z", 1000)[0];
  assert.throws(() => a!.recordRunOutboxAttempt(first.outboxId, first.claimToken!, { outcome: "accepted" }, "9999-01-01T00:00:01.000Z"), /OUTBOX_LEASE_EXPIRED/);
  const second = b.claimRunOutbox(1, "9999-01-01T00:00:01.000Z", 1000)[0];
  b.recordRunOutboxAttempt(second.outboxId, second.claimToken!, { outcome: "retry", error: "temporary", nextAt: "9999-01-01T00:00:05.000Z" }, "9999-01-01T00:00:01.500Z");
  assert.deepEqual(a.claimRunOutbox(1, "9999-01-01T00:00:04.000Z", 1000), []);
  const third = a.claimRunOutbox(1, "9999-01-01T00:00:05.000Z", 1000)[0];
  assert.equal(third.attempts, 3);
  assert.equal(a.recordRunOutboxAttempt(third.outboxId, third.claimToken!, { outcome: "failed", error: "permanent" }, "9999-01-01T00:00:05.500Z").status, "failed");
  assert.throws(() => b!.recordRunOutboxAttempt(third.outboxId, third.claimToken!, { outcome: "accepted" }, "9999-01-01T00:00:05.600Z"), /OUTBOX_TERMINAL/);
});
