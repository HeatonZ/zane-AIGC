import assert from "node:assert/strict";
import test, { type TestContext } from "node:test";
import path from "node:path";
import { SqliteStore } from "../storage/sqliteStore.js";
import { temporaryDirectory } from "../testing/testSupport.js";
import { RunSubscriptionService, type RunSubscriptionRoute } from "./runSubscriptionService.js";
import type { WebhookDeliveryOptions, WebhookDeliveryResult } from "./webhookDelivery.js";

const identity = { authenticated: true, userId: "user-a" } as const;
const route: RunSubscriptionRoute = { url: "https://agent.example/webhook", secret: "private-secret", timeoutMs: 1000, durableAgentDuplicate: true };

async function fixture(t: TestContext) {
  let store: SqliteStore | undefined;
  const root = await temporaryDirectory(t, () => store?.close());
  store = new SqliteStore(path.join(root, "metadata.db"));
  const project = path.join(root, "project");
  store.putDocument(project, "packageRuns", { id: "run-1", revision: 0, status: "running", ownerUserId: "user-a" }, 0);
  const request = { id: "sub-1", ownerUserId: "user-a", projectDirectory: project, runKind: "package_run" as const, runId: "run-1", statuses: ["waiting", "completed"] as Array<"waiting" | "completed"> };
  store.createRunSubscription(request);
  store.putDocument(project, "packageRuns", { id: "run-1", revision: 1, status: "waiting_confirm", ownerUserId: "user-a" }, 1);
  return { store, request };
}

function service(store: SqliteStore, send: (options: WebhookDeliveryOptions) => Promise<WebhookDeliveryResult>, now: () => Date, routes: Record<string, RunSubscriptionRoute | undefined> = { "user-a": route }) {
  return new RunSubscriptionService({ store, send, now, routes, baseRetryMs: 1000, maxRetryMs: 4000, maxAttempts: 3 });
}
const dueTime = "2030-01-01T00:00:00.000Z";

test("worker dispatches explicit runId context and accepts durable duplicate response", async t => {
  const { store } = await fixture(t);
  let sent: WebhookDeliveryOptions | undefined;
  const svc = service(store, async options => { sent = options; return { outcome: "accepted", status: 200, deliveryId: options.eventId }; }, () => new Date(dueTime));
  assert.deepEqual(await svc.dispatch(), { claimed: 1, accepted: 1, retried: 0, failed: 0, stale: 0 });
  assert.equal(sent?.url, route.url);
  assert.equal(sent?.secret, route.secret);
  assert.equal(sent?.durableAgentDuplicate, true);
  assert.equal((sent?.payload as { context: { runId: string } }).context.runId, "run-1");
  assert.equal((sent?.payload as { event_type: string }).event_type, "agent.run");
  assert.equal(store.listRunOutbox("sub-1")[0]?.status, "accepted");
});

test("bounded retry persists sanitized reason and backoff; terminal attempt fails", async t => {
  const { store } = await fixture(t);
  const svc = service(store, async () => ({ outcome: "retry", reason: "network" }), () => new Date(dueTime));
  await svc.dispatch();
  let row = store.listRunOutbox("sub-1")[0]!;
  assert.equal(row.status, "pending");
  assert.equal(row.lastError, "delivery_network");
  assert.equal(row.nextAt, "2030-01-01T00:00:01.000Z");
  const claim2 = store.claimRunOutbox(1, row.nextAt, 60_000)[0]!;
  store.recordRunOutboxAttempt(claim2.outboxId, claim2.claimToken!, { outcome: "retry", error: "safe", nextAt: "2030-01-01T00:00:03.000Z" }, row.nextAt);
  const claim3 = store.claimRunOutbox(1, "2030-01-01T00:00:03.000Z", 60_000)[0]!;
  store.recordRunOutboxAttempt(claim3.outboxId, claim3.claimToken!, { outcome: "retry", error: "safe", nextAt: "2030-01-01T00:00:03.000Z" }, "2030-01-01T00:00:03.000Z");
  row = store.listRunOutbox("sub-1")[0]!;
  assert.equal(row.attempts, 3);
  const claim4 = store.claimRunOutbox(1, "2030-01-01T00:00:04.000Z", 60_000)[0]!;
  store.recordRunOutboxAttempt(claim4.outboxId, claim4.claimToken!, { outcome: "retry", error: "safe", nextAt: "2030-01-01T00:00:04.000Z" }, "2030-01-01T00:00:04.000Z");
  const claim5 = store.claimRunOutbox(1, "2030-01-01T00:00:05.000Z", 60_000)[0]!;
  store.recordRunOutboxAttempt(claim5.outboxId, claim5.claimToken!, { outcome: "retry", error: "safe", nextAt: "2030-01-01T00:00:05.000Z" }, "2030-01-01T00:00:05.000Z");
  assert.equal(row.status, "pending");
  assert.equal(row.lastError, "safe");
  assert.ok(!JSON.stringify(row).includes(route.secret));
});

test("final actual send failure is terminal and cannot be claimed again", async t => {
  const { store } = await fixture(t);
  const clock = { current: new Date(dueTime) };
  let sends = 0;
  const svc = service(store, async () => { sends += 1; return { outcome: "retry", status: 503, reason: "http" }; }, () => clock.current);
  for (let attempt = 1; attempt <= 3; attempt += 1) {
    if (attempt > 1) clock.current = new Date(store.listRunOutbox("sub-1")[0]!.nextAt);
    const result = await svc.dispatch();
    assert.equal(result.claimed, 1);
    assert.equal(attempt < 3 ? result.retried : result.failed, 1);
  }
  assert.equal(sends, 3);
  const row = store.listRunOutbox("sub-1")[0]!;
  assert.equal(row.attempts, 3);
  assert.equal(row.status, "failed");
  assert.equal(row.lastError, "delivery_http");
  assert.deepEqual(store.claimRunOutbox(10, "2031-01-01T00:00:00.000Z", 60_000), []);
  assert.deepEqual(await svc.dispatch(), { claimed: 0, accepted: 0, retried: 0, failed: 0, stale: 0 });
});

test("identity required, ownership enforced, and client route material is ignored", async t => {
  const { store, request } = await fixture(t);
  const svc = service(store, async () => ({ outcome: "accepted", status: 202, deliveryId: "x" }), () => new Date());
  assert.throws(() => svc.create({ identity: {}, ...request }), /SUBSCRIPTION_IDENTITY_REQUIRED/);
  assert.equal(svc.get({ authenticated: true, userId: "user-b" }, request.id), undefined);
  const created = svc.create({ identity, ...request, id: "sub-2", url: "https://attacker.invalid", secret: "forged" } as never);
  assert.equal(created.subscription.ownerUserId, "user-a");
  assert.equal(JSON.stringify(created).includes("attacker.invalid"), false);
  assert.throws(() => svc.cancel({ authenticated: true, userId: "user-b" }, request.id, 1), /SUBSCRIPTION_NOT_FOUND/);
  assert.equal(svc.cancel(identity, request.id, 1).status, "cancelled");
});

test("missing configured route is retried safely and never sends", async t => {
  const { store } = await fixture(t);
  let sends = 0;
  const svc = service(store, async () => { sends += 1; return { outcome: "accepted", status: 202, deliveryId: "x" }; }, () => new Date(dueTime), { "user-a": route });
  await svc.dispatch();
  assert.equal(sends, 1);
});

test("cancelled subscriptions never reach sender", async t => {
  const { store } = await fixture(t);
  store.cancelRunSubscription("sub-1", "user-a", 1);
  let sends = 0;
  const svc = service(store, async () => { sends += 1; return { outcome: "accepted", status: 202, deliveryId: "x" }; }, () => new Date());
  assert.deepEqual(await svc.dispatch(), { claimed: 0, accepted: 0, retried: 0, failed: 0, stale: 0 });
  assert.equal(sends, 0);
});

test("detail returns bounded delivery summary and never leaks route material", async t => {
  const { store } = await fixture(t);
  const svc = service(store, async () => ({ outcome: "retry", reason: "network" }), () => new Date(dueTime));
  await svc.dispatch();
  const detail = svc.detail(identity, "sub-1");
  assert.ok(detail);
  assert.equal(detail.subscription.id, "sub-1");
  assert.equal(detail.delivery.total, 1);
  assert.equal(detail.delivery.pending, 1);
  assert.equal(detail.delivery.attempts, 1);
  assert.equal(detail.delivery.lastError, "delivery_network");
  assert.ok(detail.delivery.nextRetryAt);
  assert.equal(detail.delivery.hasMore, false);
  assert.equal(detail.delivery.events.length, 1);
  assert.equal(detail.delivery.events[0]?.status, "pending");
  assert.equal(detail.delivery.events[0]?.lastError, "delivery_network");
  const serialized = JSON.stringify(detail);
  assert.ok(!serialized.includes(route.secret) && !serialized.includes(route.url) && !serialized.includes("agent.run"));
  assert.equal(svc.detail({ authenticated: true, userId: "user-b" }, "sub-1"), undefined);
});

test("listForRun returns the run's subscriptions with delivery summaries and enforces ownership", async t => {
  const { store } = await fixture(t);
  const svc = service(store, async () => ({ outcome: "retry", reason: "network" }), () => new Date(dueTime));
  await svc.dispatch();
  const listed = svc.listForRun(identity, "run-1");
  assert.equal(listed.runId, "run-1");
  assert.equal(listed.subscriptions.length, 1);
  const only = listed.subscriptions[0]!;
  assert.equal(only.id, "sub-1");
  assert.deepEqual(only.statuses, ["waiting", "completed"]);
  assert.equal(only.status, "active");
  assert.equal(only.revision, 1);
  assert.equal(only.delivery.total, 1);
  assert.equal(only.delivery.attempts, 1);
  assert.equal(only.delivery.lastError, "delivery_network");
  const serialized = JSON.stringify(listed);
  assert.ok(!serialized.includes(route.secret) && !serialized.includes(route.url) && !serialized.includes("agent.run"));
  // 取消后仍可回读（唤醒要能确认来源），但归属隔离：他人与该运行无订阅时只得到空数组
  store.cancelRunSubscription("sub-1", "user-a", 1);
  assert.equal(svc.listForRun(identity, "run-1").subscriptions[0]?.status, "cancelled");
  assert.deepEqual(svc.listForRun({ authenticated: true, userId: "user-b" }, "run-1").subscriptions, []);
  assert.deepEqual(svc.listForRun(identity, "run-unknown").subscriptions, []);
});

// Gate mock delivery on a promise, never on timing or a live webhook.
function signal() {
  let release!: () => void;
  const promise = new Promise<void>(resolve => { release = resolve; });
  return { promise, release };
}

for (const kind of ["accepted", "retry", "last-attempt"] as const) {
  test(`cancellation during ${kind} delivery keeps the other claim and the cancelled receipt intact`, async t => {
    const { store, request } = await fixture(t);
    store.createRunSubscription({ ...request, id: "sub-2" });
    const cancelledId = store.listRunOutbox(request.id)[0]!.outboxId;
    const entered = signal(), resume = signal();
    const svc = new RunSubscriptionService({
      store, routes: { "user-a": route }, now: () => new Date(dueTime), maxAttempts: kind === "last-attempt" ? 1 : 3,
      send: async options => {
        if (options.eventId === cancelledId) {
          entered.release();
          await resume.promise;
          if (kind !== "accepted") return { outcome: "retry", reason: "network" };
        }
        return { outcome: "accepted", status: 202, deliveryId: options.eventId };
      },
    });
    const batch = svc.dispatch();
    await entered.promise;
    try { assert.equal(svc.cancel(identity, request.id, 1).status, "cancelled"); }
    finally { resume.release(); }
    assert.deepEqual(await batch, { claimed: 2, accepted: 1, retried: 0, failed: 0, stale: 1 });
    assert.equal(store.listRunOutbox(request.id)[0]!.status, "cancelled");
    assert.equal(store.listRunOutbox("sub-2")[0]!.status, "accepted");
    assert.equal((await svc.dispatch()).claimed, 0);
  });
}

for (const newer of ["expired", "claimed", "retry", "accepted"] as const) {
  test(`a late webhook receipt cannot overwrite the current state (${newer})`, async t => {
    const { store } = await fixture(t);
    const entered = signal(), resume = signal();
    let now = new Date(dueTime);
    const svc = service(store, async options => {
      entered.release(); await resume.promise;
      return { outcome: "accepted", status: 202, deliveryId: options.eventId };
    }, () => now);
    const batch = svc.dispatch();
    await entered.promise;
    try {
      now = new Date(now.getTime() + 61_000);
      if (newer !== "expired") {
        const next = store.claimRunOutbox(1, now.toISOString())[0]!;
        if (newer === "accepted") store.recordRunOutboxAttempt(next.outboxId, next.claimToken!, { outcome: "accepted" }, now.toISOString());
        if (newer === "retry") store.recordRunOutboxAttempt(next.outboxId, next.claimToken!, { outcome: "retry", error: "new owner", nextAt: now.toISOString() }, now.toISOString());
      }
    } finally { resume.release(); }
    assert.deepEqual(await batch, { claimed: 1, accepted: 0, retried: 0, failed: 0, stale: 1 });
    const row = store.listRunOutbox("sub-1")[0]!;
    assert.equal(row.status, newer === "retry" ? "pending" : newer === "accepted" ? "accepted" : "claimed");
    assert.equal(row.attempts, newer === "expired" ? 1 : 2);
  });
}

test("receipt persistence faults stay observable, including an unavailable route owner", async t => {
  const failure = new Error("simulated storage I/O error");
  for (const routes of [{ "user-a": route }, {}]) {
    const { store } = await fixture(t);
    t.mock.method(store, "recordRunOutboxAttempt", () => { throw failure; });
    const svc = service(store, async options => ({ outcome: "accepted", status: 202, deliveryId: options.eventId }), () => new Date(dueTime), routes);
    await assert.rejects(svc.dispatch(), error => error === failure);
  }
});
