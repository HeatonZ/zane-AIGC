import assert from "node:assert/strict";
import test from "node:test";
import express from "express";
import path from "node:path";
import { randomUUID } from "node:crypto";
import { harness } from "../testing/testSupport.js";
import { WorkspaceService } from "../services/workspaceService.js";
import { AccessService } from "../services/accessService.js";
import { NotificationWebhookService } from "../services/notificationWebhookService.js";
import { createNotificationWebhookRouter } from "./notificationWebhookRoutes.js";
import { notificationWebhookSettingsSchema, notificationWebhookTestResultSchema } from "../domain/notificationWebhook.js";
import { HttpError } from "../errors.js";
import { createServer } from "node:http";

async function notificationHarness(t: Parameters<typeof harness>[0]) {
  const h = await harness(t);
  const workspace = new WorkspaceService(h.store, path.join(h.root, "workspace.json"));
  t.after(() => workspace.shutdown());
  const access = new AccessService(h.store, workspace, "");
  async function createUser(username: string, role: "admin" | "user") {
    const user = (await access.create({ userId: randomUUID(), username, displayName: username, password: "isolated-notification-password", role })).user;
    const session = await access.login(username, "isolated-notification-password");
    return { ...session, user };
  }
  const admin = await createUser("admin", "admin");
  const user = await createUser("user", "user");
  const notifications = new NotificationWebhookService(h.store);
  t.after(() => notifications.shutdown());
  const app = express();
  app.use(express.json());
  app.use(access.middleware(async () => h.settings.projectDirectory));
  app.use(createNotificationWebhookRouter(notifications));
  app.use((error: unknown, _req: express.Request, res: express.Response, _next: express.NextFunction) => {
    res.status(error instanceof HttpError ? error.status : 500).json({ error: (error as Error).message, code: error instanceof HttpError ? error.code : "INTERNAL_ERROR" });
  });
  const server = app.listen(0, "127.0.0.1");
  await new Promise<void>(resolve => server.once("listening", resolve));
  t.after(() => new Promise<void>(resolve => { server.close(() => resolve()); server.closeAllConnections(); }));
  const base = "http://127.0.0.1:" + (server.address() as { port: number }).port;
  async function request(token = admin.token, body?: unknown, suffix = "", method?: string) {
    return fetch(base + "/api/v1/settings/notification-webhook" + suffix, { method: method ?? (body === undefined ? "GET" : "PATCH"), headers: { "Content-Type": "application/json", ...(token ? { Authorization: "Bearer " + token } : {}) }, body: body === undefined ? undefined : JSON.stringify(body) });
  }
  return { ...h, base, access, admin, user, notifications, request };
}

test("通知HTTP：管理员读写、普通用户/匿名拒绝、单例不接受查询参数、不生成", async t => {
  const h = await notificationHarness(t);
  const read = await h.request();
  assert.equal(read.status, 200);
  assert.equal(read.headers.get("cache-control"), "no-store");
  const initial = notificationWebhookSettingsSchema.parse(await read.json());
  assert.equal(initial.revision, 0);
  assert.equal(initial.enabled, false);
  for (const token of ["", h.user.token]) {
    assert.equal((await h.request(token)).status, token ? 403 : 401);
    assert.equal((await h.request(token, { revision: 0, url: "https://example.com/hook" })).status, token ? 403 : 401);
    assert.equal((await h.request(token, undefined, "/test", "POST")).status, token ? 403 : 401);
  }
  for (const suffix of ["?limit=1", "?userId=admin", "?scope=user"]) assert.equal((await h.request(h.admin.token, undefined, suffix)).status, 400);
  for (const body of [{ revision: 0, url: "ftp://example.com/hook" }, { revision: 0, aggregateSeconds: 2 }, { revision: 0, events: ["run.checkpoint"] }, { revision: 0, url: "https://example.com/hook", ownerUserId: "spoof" }]) {
    assert.equal((await h.request(h.admin.token, body)).status, 400);
  }
  const writes = await Promise.all([1, 2].map(() => h.request(h.admin.token, { revision: 0, enabled: false, url: "https://example.com/hook/secret-token", events: ["run.completed"] })));
  assert.deepEqual(writes.map(response => response.status).sort(), [200, 409]);
  // 回执丢失：读回同一单例对账，不重放写入。
  const current = notificationWebhookSettingsSchema.parse(await (await h.request()).json());
  assert.equal(current.revision, 1);
  assert.equal(current.hasUrl, true);
  assert.ok(!JSON.stringify(current).includes("secret-token"));
  assert.equal(h.store.listRuns(h.settings.projectDirectory).runs.length, 0);
});

test("通知HTTP测试：未配置返回400，配置后真实发送并返回具名回执", async t => {
  const h = await notificationHarness(t);
  assert.equal((await h.request(h.admin.token, undefined, "/test", "POST")).status, 400);
  const received: unknown[] = [];
  const receiver = createServer((request, response) => {
    const chunks: Buffer[] = [];
    request.on("data", (chunk: Buffer) => chunks.push(chunk));
    request.on("end", () => { received.push(JSON.parse(Buffer.concat(chunks).toString("utf8"))); response.writeHead(204).end(); });
  });
  receiver.listen(0, "127.0.0.1");
  await new Promise<void>(resolve => receiver.once("listening", resolve));
  t.after(() => new Promise<void>(resolve => { receiver.close(() => resolve()); receiver.closeAllConnections(); }));
  const base = "http://127.0.0.1:" + (receiver.address() as { port: number }).port;
  assert.equal((await h.request(h.admin.token, { revision: 0, url: base + "/hook", enabled: true })).status, 200);
  const tested = await h.request(h.admin.token, undefined, "/test", "POST");
  assert.equal(tested.status, 200);
  const result = notificationWebhookTestResultSchema.parse(await tested.json());
  assert.equal(result.sent, true);
  assert.equal(result.status, 204);
  assert.ok(result.urlMasked.endsWith("hook"));
  assert.equal(received.length, 1);
  assert.match((received[0] as { content: string }).content, /工作台通知测试/);
});

test("通知HTTP：旧转发入口已退役，已有运行事件配置仍可读写", async t => {
  const h = await notificationHarness(t);
  const token = "legacy-relay-token-abcdefghijklmnop";
  h.store.putDocumentChecked("@zane-system", "settings", {
    id: "notification-webhook", revision: 0, enabled: true, url: h.base + "/hook",
    webhookFormat: "slack", events: ["run.failed"], aggregateSeconds: 45, relayEnabled: true, relayToken: token,
  }, 0, () => {});
  for (const path of ["/api/v1/hooks/relay", "/api/v1/settings/notification-webhook/relay"]) {
    const response = await fetch(h.base + path, {
      method: "POST", headers: { "Content-Type": "application/json", Authorization: "Bearer " + h.admin.token }, body: JSON.stringify({ text: "旧入口" }),
    });
    assert.equal(response.status, 404, path);
  }
  const current = notificationWebhookSettingsSchema.parse(await (await h.request()).json());
  assert.ok(!Object.hasOwn(current, "relay"));
  assert.ok(!Object.hasOwn(current.delivery, "relayedMessages"));
  assert.deepEqual(current.events, ["run.failed"]);
  assert.equal(current.enabled, true);
  assert.equal(current.webhookFormat, "slack");
  assert.equal(current.aggregateSeconds, 45);
  for (const retired of [{ relayEnabled: true }, { relayToken: token }]) {
    assert.equal((await h.request(h.admin.token, { revision: current.revision, ...retired })).status, 400);
  }
  const updated = await h.request(h.admin.token, { revision: current.revision, aggregateSeconds: 60 });
  assert.equal(updated.status, 200);
  assert.equal((await updated.json()).hasUrl, true);
  const saved = h.store.getDocument("@zane-system", "settings", "notification-webhook");
  assert.ok(saved && !Object.hasOwn(saved, "relayToken") && !Object.hasOwn(saved, "relayEnabled"));
});
