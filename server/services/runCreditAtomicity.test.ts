import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { readFile } from "node:fs/promises";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import test from "node:test";
import { CreditService } from "./creditService.js";
import { SqliteStore } from "../storage/sqliteStore.js";
import { productionHarness } from "../testing/productionSupport.js";
import { id, submission, until } from "../testing/testSupport.js";

const owner = "atomic-credit-test";
const plan = { pricingVersion: 1, base: 0, total: 7, steps: {
  first: { unit: "per_call" as const, credits: 4, units: 1 },
  absent: { unit: "per_call" as const, credits: 3, units: 1 },
} };
const access = { ownerUserId: owner, authorize() {}, credit: { userId: owner, plan } };
const fund = (store: SqliteStore) => store.applyCreditDelta({ userId: owner, delta: 20, kind: "admin_grant", idempotencyKey: "fixture-funding" });
const ledger = (store: SqliteStore, runId: string) => store.listCreditEntries(owner, { limit: 20 }).entries.filter(e => e.refId === runId);
type Harness = Awaited<ReturnType<typeof productionHarness>>;
async function reopen(h: Harness) {
  await h.restart(false);
  h.useCredits(new CreditService(h.store));
}

for (const boundary of ["reserve", "create"]) test("paid admission rolls back both writes after " + boundary, async t => {
  const h = await productionHarness(t);
  const project = h.settings.projectDirectory, runId = id("admission-" + boundary);
  const reader = new SqliteStore(h.store.filename);
  try {
    h.useCredits(new CreditService(h.store)); fund(h.store);
    const afterNestedWrite = () => {
      // Separate WAL connection must not see a released inner savepoint.
      assert.equal(reader.getRun(project, runId), undefined);
      assert.equal(reader.creditAccount(owner)?.balance, 20);
      assert.deepEqual(ledger(reader, runId), []);
      throw new Error("injected admission failure");
    };
    if (boundary === "reserve") {
      const delta = h.store.applyCreditDelta.bind(h.store);
      h.store.applyCreditDelta = input => { const result = delta(input); if (input.kind === "run_reserve") afterNestedWrite(); return result; };
    } else {
      const create = h.store.createRun.bind(h.store);
      h.store.createRun = (...args) => { const events = create(...args); afterNestedWrite(); return events; };
    }
    await assert.rejects(h.service.submit(submission(runId), access), /injected admission failure/);
    assert.equal(reader.getRun(project, runId), undefined);
    assert.deepEqual(reader.events(project, runId), []);
    assert.equal(reader.creditAccount(owner)?.balance, 20);
    assert.deepEqual(ledger(reader, runId), []);
    await reopen(h);
    assert.equal((await h.service.submit(submission(runId), access)).status, "queued");
    assert.equal(reader.creditAccount(owner)?.balance, 13);
    assert.equal(ledger(reader, runId).length, 1);
    await h.service.cancel(project, runId);
    assert.equal(reader.getRun(project, runId)?.status, "cancelled");
    assert.equal(reader.getRun(project, runId)?.credit?.settlement?.refunded, 7);
    assert.equal(reader.creditAccount(owner)?.balance, 20);
  } finally { reader.close(); }
});

for (const boundary of ["ledger", "terminal"]) test("paid completion recovers the original result after " + boundary + " failure without generating twice", async t => {
  let generated = 0;
  const h = await productionHarness(t, { kind: "fake", async execute() { generated++; return { value: "finished media" }; } });
  const project = h.settings.projectDirectory, runId = id("settlement-" + boundary);
  const reader = new SqliteStore(h.store.filename);
  try {
    h.useCredits(new CreditService(h.store)); fund(h.store);
    const afterNestedWrite = () => {
      assert.equal(reader.getRun(project, runId)?.status, "running");
      assert.equal(reader.creditAccount(owner)?.balance, 13);
      assert.equal(reader.creditEntryByKey("run_settle:" + runId), undefined);
      throw new Error("injected terminal failure");
    };
    if (boundary === "ledger") {
      const delta = h.store.applyCreditDelta.bind(h.store);
      h.store.applyCreditDelta = input => { const result = delta(input); if (input.kind === "run_settle") afterNestedWrite(); return result; };
    } else {
      const save = h.store.saveRun.bind(h.store);
      h.store.saveRun = (...args) => { const events = save(...args); if (args[1].status === "completed") afterNestedWrite(); return events; };
    }
    await h.service.start();
    await h.service.submit(submission(runId), access);
    await assert.rejects(h.service.wait(project, runId), /等待积分结算/);
    await until(() => generated === 1 && h.service.metrics().activeRuns === 0, 15000);
    assert.equal(reader.getRun(project, runId)?.status, "running");
    assert.equal(reader.getRun(project, runId)?.credit?.settlement, undefined);
    assert.equal(reader.creditEntryByKey("run_settle:" + runId), undefined);
    assert.equal(reader.creditAccount(owner)?.balance, 13);
    assert.equal(reader.reservedCredits(owner).total, 7);
    assert.ok(!reader.events(project, runId).some(e => ["run.completed", "run.failed"].includes(e.type)));
    await assert.rejects(h.service.cancel(project, runId), /等待积分结算/);
    await reopen(h); await h.service.start();
    const result = await h.service.wait(project, runId);
    assert.equal(result.status, "completed");
    assert.equal(result.outputs[0]?.value, "finished media");
    assert.equal(result.credit?.settlement?.charged, 4);
    assert.equal(result.credit?.settlement?.refunded, 3);
    assert.equal(reader.creditAccount(owner)?.balance, 16);
    assert.equal(reader.reservedCredits(owner).total, 0);
    await reopen(h); await h.service.start();
    assert.equal(generated, 1);
    assert.equal(ledger(reader, runId).length, 2);
    assert.equal(reader.events(project, runId).filter(e => e.type === "run.completed").length, 1);
    assert.equal(reader.getRun(project, runId)?.credit?.settlement?.settledAt, result.credit?.settlement?.settledAt);
    assert.deepEqual(reader.creditIntegrity().mismatches, []);
  } finally { reader.close(); }
});

test("a failed paid executor is settled once and leaves no held balance", async t => {
  const h = await productionHarness(t, { kind: "fake", async execute() { throw new Error("fake failure"); } });
  h.useCredits(new CreditService(h.store)); fund(h.store);
  await h.service.start();
  const run = await h.service.submit(submission(id("atomic-failed-execution")), access);
  const done = await h.service.wait(h.settings.projectDirectory, run.runId);
  assert.equal(done.status, "failed");
  assert.equal(done.credit?.settlement?.charged, 0);
  assert.equal(done.credit?.settlement?.refunded, 7);
  assert.equal(h.store.creditAccount(owner)?.balance, 20);
  assert.equal(h.store.reservedCredits(owner).total, 0);
  assert.equal(ledger(h.store, run.runId).length, 2);
});

test("a different ledger connection is rejected before a run or reservation is accepted", async t => {
  const h = await productionHarness(t);
  const other = new SqliteStore(h.store.filename);
  try {
    fund(other); h.useCredits(new CreditService(other));
    const runId = id("atomic-wrong-connection");
    await assert.rejects(h.service.submit(submission(runId), access), /同一个 SQLite 连接/);
    assert.equal(h.store.getRun(h.settings.projectDirectory, runId), undefined);
    assert.deepEqual(ledger(other, runId), []);
  } finally { other.close(); }
});

test("storage refusing the first intent keeps the exact paid result for graceful shutdown", async t => {
  let generated = 0;
  const h = await productionHarness(t, { kind: "fake", async execute() { generated++; return { value: "original result" }; } });
  const project = h.settings.projectDirectory, runId = id("stage-write-failure");
  h.useCredits(new CreditService(h.store)); fund(h.store);
  const db = new DatabaseSync(h.store.filename);
  try {
    db.exec("CREATE TRIGGER fail_intent BEFORE INSERT ON production_documents WHEN NEW.collection='pendingSceneCreditFinalizations' BEGIN SELECT RAISE(ABORT, 'injected intent write failure'); END");
    await h.service.start(); await h.service.submit(submission(runId), access);
    await assert.rejects(h.service.wait(project, runId), /等待积分结算/);
    assert.equal(h.store.getRun(project, runId)?.status, "running");
    assert.equal(h.store.creditEntryByKey("run_settle:" + runId), undefined);
    db.exec("DROP TRIGGER fail_intent");
  } finally { db.close(); }
  await reopen(h); await h.service.start();
  const done = await h.service.wait(project, runId);
  assert.equal(done.status, "completed"); assert.equal(done.outputs[0]?.value, "original result");
  assert.equal(done.credit?.settlement?.charged, 4);
  assert.equal(generated, 1);
  assert.equal(ledger(h.store, runId).length, 2);
});

test("abrupt process exit after paid writes but before admission commit leaves no accepted run or debit", async t => {
  const h = await productionHarness(t);
  fund(h.store);
  const runId = id("atomic-abrupt-exit");
  // Exit the child inside the real admission transaction: no finally blocks, JS rollback or shutdown.
  const program = `
    import { SqliteStore } from "./server/storage/sqliteStore.ts";
    import { CreditService } from "./server/services/creditService.ts";
    import { RunService } from "./server/services/runService.ts";
    import { ExecutorRegistry } from "./server/execution/executorRegistry.ts";
    import { submission } from "./server/testing/testSupport.ts";
    const [filename, projectDirectory, runId, owner, plan] = process.argv.slice(1);
    const store = new SqliteStore(filename);
    const service = new RunService({ store, credits: new CreditService(store),
      executors: new ExecutorRegistry().register({ kind: "fake", async execute() { throw new Error("must not execute"); } }),
      loadSettings: async () => ({ projectDirectory, comfyuiBaseUrl: "http://127.0.0.1:1", workflowTimeoutMinutes: 1 }) });
    const create = store.createRun.bind(store);
    store.createRun = (...args) => { create(...args); process.exit(37); };
    await service.submit(submission(runId), { ownerUserId: owner, authorize() {}, credit: { userId: owner, plan: JSON.parse(plan) } });
  `;
  const child = spawnSync(process.execPath, ["--import", "tsx", "--input-type=module", "-e", program, h.store.filename, h.settings.projectDirectory, runId, owner, JSON.stringify(plan)], {
    cwd: new URL("../../", import.meta.url), encoding: "utf8", timeout: 30000,
  });
  assert.equal(child.status, 37, child.error?.message ?? child.stderr);
  await reopen(h); await h.service.start();
  assert.equal(h.store.getRun(h.settings.projectDirectory, runId), undefined);
  assert.deepEqual(ledger(h.store, runId), []);
  assert.equal(h.store.creditAccount(owner)?.balance, 20);
  assert.equal(h.store.reservedCredits(owner).total, 0);
});

test("paid cancellation distinguishes a committed lost reply from rollback or unverified storage", async t => {
  for (const fault of ["after", "before", "unreadable", "foreign-entry", "preexisting", "extra-ref-kind", "conflicting-terminal", "event-clock"] as const) await t.test(fault, async t => {
    let executions = 0, settles = 0;
    const h = await productionHarness(t, { kind: "fake", async execute() { executions++; return {}; } });
    const project = h.settings.projectDirectory, runId = id("cancel-receipt-" + fault), filename = h.store.filename;
    const missing = path.join(h.root, "no-such-receipt.sqlite");
    const credits = new CreditService(h.store), settle = credits.settle.bind(credits);
    credits.settle = (run, onNewEntry) => {
      if (run.runId === runId) settles++;
      // Model an otherwise indistinguishable foreign commit by giving this call a different attempted entry ID.
      return settle(run, entryId => onNewEntry?.(fault === "foreign-entry" ? id("other-writer-receipt") : entryId));
    };
    h.useCredits(credits); fund(h.store);
    await h.service.submit(submission(runId), access);
    if (fault === "preexisting") h.store.applyCreditDelta({
      userId: owner, delta: 7, kind: "run_settle", idempotencyKey: "run_settle:" + runId, refType: "run", refId: runId,
    });
    if (fault === "extra-ref-kind") h.store.applyCreditDelta({
      userId: owner, delta: 0, kind: "admin_grant", idempotencyKey: "fixture-extra-ref", refType: "run", refId: runId,
    });
    if (fault === "conflicting-terminal") h.store.saveRun(project, h.store.getRun(project, runId)!, [{ type: "run.failed" }]);
    const tx = h.store.transaction.bind(h.store);
    h.store.transaction = <T>(operation: () => T): T => {
      let terminal = false;
      const result = tx(() => {
        const value = operation();
        terminal = (value as { snapshot?: { runId?: string } } | undefined)?.snapshot?.runId === runId;
        if (terminal && fault === "before") throw new Error("fixture: roll back before COMMIT");
        return value;
      });
      if (terminal) {
        if (fault === "event-clock") {
          const fixture = new DatabaseSync(filename);
          try { fixture.prepare("UPDATE run_events SET created_at=? WHERE project_directory=? AND run_id=? AND type='run.cancelled'").run("2000-01-01T00:00:00.000Z", project, runId); }
          finally { fixture.close(); }
        }
        if (fault === "unreadable") Object.defineProperty(h.store, "filename", { value: missing, configurable: true });
        throw new Error("fixture: lost return after COMMIT");
      }
      return result;
    };
    try {
      if (fault === "after") {
        assert.equal((await h.service.cancel(project, runId)).status, "cancelled");
        const done = await h.service.wait(project, runId);
        assert.equal(done.credit?.settlement?.refunded, 7);
        for (const file of [done.artifacts.runtime, done.artifacts.output]) {
          assert.equal(JSON.parse(await readFile(file, "utf8")).status, "cancelled");
        }
      } else {
        const pending = (error: unknown) => (error as { code?: string })?.code === "RUN_CREDIT_FINALIZATION_PENDING";
        await assert.rejects(h.service.cancel(project, runId), pending);
        await assert.rejects(h.service.wait(project, runId), pending);
      }
    } finally { Object.defineProperty(h.store, "filename", { value: filename, configurable: true }); }
    assert.equal(existsSync(missing), false, "readback must not create a second database");
    const rolledBack = fault === "before";
    assert.equal(h.store.getRun(project, runId)?.status, rolledBack ? "queued" : "cancelled");
    assert.equal(!!h.store.getDocument(project, "pendingSceneCreditFinalizations", runId), rolledBack);
    assert.equal(h.store.creditAccount(owner)?.balance, rolledBack ? 13 : 20);
    assert.equal(ledger(h.store, runId).length, rolledBack ? 1 : fault === "extra-ref-kind" ? 3 : 2);
    assert.equal(h.store.events(project, runId).filter(e => e.type === "run.cancelled").length, rolledBack ? 0 : 1);
    assert.equal(settles, 1, "no second settlement"); assert.equal(executions, 0);
    if (rolledBack) {
      const other = id("independent-zero-price");
      await h.service.submit(submission(other), { ...access, credit: { userId: owner, plan: { ...plan, total: 0 } } });
      assert.equal((await h.service.cancel(project, other)).status, "cancelled");
      assert.deepEqual(ledger(h.store, other), []);
    }
  });
});
