/**
 * Isolated run-subscription acceptance test.
 *
 * This script starts the compiled workbench from THIS worktree with temporary
 * data/project/port, connects through the real stdio MCP entry, and uses real
 * local HTTP receivers:
 *   - receiver A verifies the Hermes wake HMAC and only accepts valid signatures;
 *   - receiver B intentionally expects a different secret, so the service's
 *     valid signature is rejected with 401 and the outbox must retry, not accept;
 *   - a notification receiver records generic webhook/relay payloads.
 *
 * It also performs a real workbench process restart with a pending outbox and a
 * previously accepted outbox, proving the accepted event is not replayed.
 *
 * Only local condition scenes are used. No Hermes gateway, ComfyUI, external
 * model, production data, production port, commit, or push is involved.
 */
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createHmac, randomBytes, randomUUID, timingSafeEqual } from "node:crypto";
import { existsSync } from "node:fs";
import { mkdir, mkdtemp, readFile, rm } from "node:fs/promises";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { Client } from "@modelcontextprotocol/client";
import { StdioClientTransport } from "@modelcontextprotocol/client/stdio";
import { controlRequest } from "./production-runtime.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const compiledBackend = path.join(root, "dist-server", "index.js");
const compiledMcp = path.join(root, "dist-server", "mcp", "index.js");
if (!existsSync(compiledBackend) || !existsSync(compiledMcp)) {
  throw new Error("Missing isolated build. Run `npm run build:server` in this worktree first.");
}

const outputRoot = process.env.ZANE_SMOKE_OUTPUT_ROOT
  || (existsSync("F:/temp/hermes/2026-11-01") ? "F:/temp/hermes/2026-11-01" : os.tmpdir());
await mkdir(outputRoot, { recursive: true });
const temporary = await mkdtemp(path.join(outputRoot, "zane-subscriptions-smoke-"));
const project = path.join(temporary, "project");
const dataDirectory = path.join(temporary, "data");
await mkdir(project);

const secrets = new Set();
const adminToken = randomBytes(24).toString("base64url");
const password = "isolated-subscription-" + randomBytes(6).toString("hex");
const relayToken = randomBytes(24).toString("base64url");
const routeSecretA = randomBytes(32).toString("base64url");
const routeSecretB = randomBytes(32).toString("base64url");
const receiverBExpectedSecret = randomBytes(32).toString("base64url");
for (const secret of [adminToken, password, relayToken, routeSecretA, routeSecretB, receiverBExpectedSecret]) secrets.add(secret);
const suffix = randomBytes(4).toString("hex");
const userA = { id: randomUUID(), username: "subsmoke-a-" + suffix, displayName: "Subscription A", password, token: undefined };
const userB = { id: randomUUID(), username: "subsmoke-b-" + suffix, displayName: "Subscription B", password, token: undefined };

const clients = [];
const receivers = [];
let workbench;
let workbenchExit;
let workbenchLogs = "";
let base = "";
const observed = { phases: [], raceTransitionKinds: [] };
const defects = [];

const sleep = milliseconds => new Promise(resolve => { const timer = setTimeout(resolve, milliseconds); timer.unref?.(); });
const redact = value => {
  let text = String(value);
  for (const secret of secrets) if (secret) text = text.split(secret).join("[redacted]");
  return text;
};
const appendLog = chunk => {
  workbenchLogs += String(chunk);
  if (workbenchLogs.length > 200_000) workbenchLogs = workbenchLogs.slice(-200_000);
};
const bounded = async (promise, milliseconds, label) => {
  let timer;
  try {
    return await Promise.race([
      promise,
      new Promise((_, reject) => { timer = setTimeout(() => reject(new Error(label + " timed out after " + milliseconds + "ms\n" + redact(workbenchLogs.slice(-4000)))), milliseconds); timer.unref?.(); }),
    ]);
  } finally { clearTimeout(timer); }
};
const phase = name => {
  observed.phases.push(name);
  console.log("\n[subscriptions] " + name);
};
const note = message => console.log("[subscriptions] " + redact(message));

async function waitFor(label, predicate, timeoutMs = 20_000, intervalMs = 75) {
  const deadline = Date.now() + timeoutMs;
  let lastError;
  while (Date.now() < deadline) {
    try {
      const value = await predicate();
      if (value) return value;
    } catch (error) { lastError = error; }
    await sleep(intervalMs);
  }
  throw new Error(label + " timed out" + (lastError ? ": " + redact(lastError.message ?? lastError) : "") + "\n" + redact(workbenchLogs.slice(-4000)));
}

function workbenchEnvironment(port) {
  const environment = { ...process.env };
  for (const key of [
    "ZANE_ADMIN_TOKEN", "ZANE_API_TOKEN", "ZANE_RUN_SUBSCRIPTION_ROUTES", "APP_DATA_DIR",
    "ZANE_PROJECT_DIR", "API_HOST", "API_PORT", "ZANE_PUBLIC_USER_PORT", "ZANE_PUBLIC_USER_HOST",
    "ZANE_MCP_RELOAD_FILE", "ZANE_UPGRADE_OPERATION_ID", "HERMES_HOME", "COMFYUI_BASE_URL",
  ]) delete environment[key];
  const routes = {
    [userA.id]: { url: receiverA.url, secret: routeSecretA, timeoutMs: 5000 },
    [userB.id]: { url: receiverB.url, secret: routeSecretB, timeoutMs: 5000 },
  };
  return {
    ...environment,
    NODE_ENV: "production",
    API_HOST: "127.0.0.1",
    API_PORT: String(port),
    APP_DATA_DIR: dataDirectory,
    ZANE_PROJECT_DIR: project,
    HERMES_HOME: path.join(temporary, "no-hermes"),
    COMFYUI_BASE_URL: "http://127.0.0.1:1",
    ZANE_SHUTDOWN_TIMEOUT_MS: "1000",
    ZANE_ADMIN_TOKEN: adminToken,
    ZANE_RUN_SUBSCRIPTION_ROUTES: JSON.stringify(routes),
  };
}

async function startWorkbench(port, label) {
  let logs = "";
  const child = spawn(process.execPath, [compiledBackend, "--production"], {
    cwd: root, windowsHide: true, stdio: ["ignore", "pipe", "pipe"],
    env: workbenchEnvironment(port),
  });
  const exit = new Promise(resolve => child.once("exit", (code, signal) => resolve({ code, signal })));
  const observe = chunk => { const text = String(chunk); logs += text; appendLog(text); };
  child.stdout.on("data", observe);
  child.stderr.on("data", observe);
  try {
    const listening = await bounded(new Promise((resolve, reject) => {
      child.once("error", reject);
      child.once("exit", code => reject(new Error(label + " exited before listening: " + code + "\n" + redact(logs))));
      const inspect = () => {
        const match = /server listening on (http:\/\/127\.0\.0\.1:\d+)/.exec(logs);
        if (match) resolve(match[1]);
      };
      child.stdout.on("data", inspect);
      child.stderr.on("data", inspect);
    }), 25_000, label + " listen");
    const ready = await waitFor(label + " ready", async () => {
      const response = await fetch(listening + "/api/ready", { signal: AbortSignal.timeout(1000) }).catch(() => undefined);
      return response?.ok ? true : undefined;
    }, 20_000, 100);
    assert.equal(ready, true);
    workbench = child;
    workbenchExit = exit;
    base = listening;
    note(label + " listening at " + listening + " (temporary port/data)");
    return listening;
  } catch (error) {
    if (child.exitCode === null && child.signalCode === null) child.kill("SIGTERM");
    await bounded(exit, 5000, label + " cleanup").catch(() => undefined);
    throw error;
  }
}

async function stopWorkbench(label) {
  const child = workbench;
  if (!child) return;
  // Use the real production control channel, not a forceful Windows signal. This
  // exercises the same normal shutdown path as an operator restart.
  const lease = JSON.parse(await readFile(path.join(dataDirectory, "production-runtime.json"), "utf8"));
  const operationId = randomUUID();
  const receipt = await bounded(controlRequest(lease, "shutdown", operationId), 20_000, label + " control shutdown");
  assert.equal(receipt.ok, true, label + " shutdown rejected: " + redact(JSON.stringify(receipt)));
  const result = await bounded(workbenchExit, 20_000, label + " shutdown");
  assert.equal(result.code, 0, label + " must shut down gracefully; got " + JSON.stringify(result) + "\n" + redact(workbenchLogs.slice(-4000)));
  workbench = undefined;
  workbenchExit = undefined;
}

async function connectMcp(baseUrl, token, label) {
  const transport = new StdioClientTransport({
    command: process.execPath,
    args: [compiledMcp],
    cwd: root,
    env: { ...process.env, ZANE_BASE_URL: baseUrl, ZANE_API_TOKEN: token },
    stderr: "pipe",
  });
  const client = new Client({ name: "subscriptions-smoke-" + label, version: "1" });
  transport.stderr?.on("data", chunk => appendLog("[mcp:" + label + "] " + String(chunk)));
  clients.push(client);
  await bounded(client.connect(transport), 20_000, "MCP connect " + label);
  return client;
}

async function closeClient(client) {
  try { await client.close(); } catch { /* already closed */ }
}

async function mcpCall(client, name, args = {}) {
  const result = await client.callTool({ name, arguments: args });
  assert.ok(!result.isError && result.structuredContent?.ok, name + ": " + redact(JSON.stringify(result.structuredContent ?? result)).slice(0, 2500));
  return result.structuredContent.data;
}

async function mcpError(client, name, args = {}) {
  const result = await client.callTool({ name, arguments: args });
  assert.equal(result.isError, true, name + " must fail: " + redact(JSON.stringify(result.structuredContent ?? result)).slice(0, 2500));
  assert.ok(result.structuredContent?.error, name + " must return a structured error");
  return result.structuredContent.error;
}

async function request(baseUrl, route, token, options = {}) {
  const headers = new Headers(options.headers ?? {});
  if (token) headers.set("Authorization", "Bearer " + token);
  let body;
  if (options.rawBody !== undefined) {
    body = options.rawBody;
    headers.set("Content-Type", options.contentType ?? "text/plain");
  } else if (options.body !== undefined) {
    body = JSON.stringify(options.body);
    headers.set("Content-Type", "application/json");
  }
  const response = await fetch(baseUrl + route, {
    method: options.method ?? (body === undefined ? "GET" : "POST"),
    headers,
    body,
    signal: AbortSignal.timeout(15_000),
  });
  const text = await response.text();
  let data;
  try { data = JSON.parse(text); } catch { data = text; }
  return { status: response.status, headers: response.headers, data, text };
}

/** Send a real mutation but discard the response after headers arrive: a lost receipt. */
function lostResponsePost(url, token, body) {
  const target = new URL(url);
  const payload = JSON.stringify(body);
  return new Promise((resolve, reject) => {
    let settled = false;
    const finish = error => {
      if (settled) return;
      settled = true;
      if (error) reject(error); else resolve();
    };
    const req = http.request({
      hostname: target.hostname,
      port: target.port,
      path: target.pathname + target.search,
      method: "POST",
      headers: {
        Authorization: "Bearer " + token,
        "Content-Type": "application/json",
        "Content-Length": Buffer.byteLength(payload),
      },
    }, response => {
      response.destroy();
      req.destroy();
      finish();
    });
    req.once("error", error => finish(error.code === "ECONNRESET" || error.code === "EPIPE" ? undefined : error));
    req.setTimeout(10_000, () => { req.destroy(); finish(); });
    req.end(payload);
  });
}

function createHmacReceiver({ label, pathName, expectedSecret }) {
  const events = [];
  const rejects = [];
  let server;
  let port;
  let holdNext = false;
  let held;
  const receiver = {
    label, pathName, events, rejects,
    get url() { return "http://127.0.0.1:" + port + pathName; },
    get port() { return port; },
    get held() { return held; },
    holdNext() { holdNext = true; },
    releaseHold() {
      if (!held) throw new Error(label + " receiver has no held request");
      const current = held;
      held = undefined;
      current.response.writeHead(202, { "content-type": "application/json", connection: "close" });
      current.response.end(JSON.stringify({ status: "accepted", delivery_id: current.record.eventId }));
    },
    async start(listenPort = 0) {
      server = http.createServer((req, res) => {
        if (new URL(req.url ?? "/", "http://127.0.0.1").pathname !== pathName) {
          res.writeHead(404, { "content-type": "application/json", connection: "close" });
          res.end(JSON.stringify({ error: "not found" }));
          return;
        }
        const chunks = [];
        let total = 0;
        req.on("data", chunk => {
          total += chunk.length;
          if (total > 1024 * 1024) { res.writeHead(413, { connection: "close" }); res.end(); req.destroy(); return; }
          chunks.push(chunk);
        });
        req.on("end", () => {
          const rawBody = Buffer.concat(chunks).toString("utf8");
          const timestamp = req.headers["x-webhook-timestamp"];
          const signature = req.headers["x-webhook-signature-v2"];
          const eventId = String(req.headers["x-request-id"] ?? "");
          const expected = typeof timestamp === "string"
            ? createHmac("sha256", expectedSecret).update(timestamp + "." + rawBody, "utf8").digest("hex")
            : "";
          const valid = typeof timestamp === "string"
            && typeof signature === "string"
            && signature.length === expected.length
            && expected.length > 0
            && timingSafeEqual(Buffer.from(signature, "utf8"), Buffer.from(expected, "utf8"));
          let body;
          try { body = JSON.parse(rawBody); } catch { body = undefined; }
          const record = { label, eventId, timestamp, signatureValid: valid, body, rawBody, at: new Date().toISOString() };
          if (!valid) {
            rejects.push(record);
            res.writeHead(401, { "content-type": "application/json", connection: "close" });
            res.end(JSON.stringify({ status: "rejected", error: "invalid_signature" }));
            return;
          }
          events.push(record);
          if (holdNext) {
            holdNext = false;
            held = { response: res, record };
            return;
          }
          res.writeHead(202, { "content-type": "application/json", connection: "close" });
          res.end(JSON.stringify({ status: "accepted", delivery_id: eventId }));
        });
      });
      await new Promise((resolve, reject) => {
        server.once("error", reject);
        server.listen(listenPort, "127.0.0.1", () => { server.off("error", reject); resolve(); });
      });
      port = server.address().port;
      return port;
    },
    async stop() {
      if (!server) return;
      const current = server;
      server = undefined;
      await new Promise(resolve => { current.close(() => resolve()); current.closeAllConnections?.(); });
    },
  };
  receivers.push(receiver);
  return receiver;
}

function createPlainReceiver({ label, pathName }) {
  const events = [];
  let server;
  let port;
  const receiver = {
    label, pathName, events,
    get url() { return "http://127.0.0.1:" + port + pathName; },
    async start(listenPort = 0) {
      server = http.createServer((req, res) => {
        if (new URL(req.url ?? "/", "http://127.0.0.1").pathname !== pathName) {
          res.writeHead(404, { connection: "close" }); res.end(); return;
        }
        const chunks = [];
        req.on("data", chunk => chunks.push(chunk));
        req.on("end", () => {
          const rawBody = Buffer.concat(chunks).toString("utf8");
          let body;
          try { body = JSON.parse(rawBody); } catch { body = rawBody; }
          events.push({ label, body, rawBody, at: new Date().toISOString() });
          res.writeHead(200, { "content-type": "application/json", connection: "close" });
          res.end(JSON.stringify({ ok: true }));
        });
      });
      await new Promise((resolve, reject) => {
        server.once("error", reject);
        server.listen(listenPort, "127.0.0.1", () => { server.off("error", reject); resolve(); });
      });
      port = server.address().port;
      return port;
    },
    async stop() {
      if (!server) return;
      const current = server;
      server = undefined;
      await new Promise(resolve => { current.close(() => resolve()); current.closeAllConnections?.(); });
    },
  };
  receivers.push(receiver);
  return receiver;
}

const receiverA = createHmacReceiver({ label: "A", pathName: "/hook-a", expectedSecret: routeSecretA });
const receiverB = createHmacReceiver({ label: "B", pathName: "/hook-b", expectedSecret: receiverBExpectedSecret });
const receiverNotify = createPlainReceiver({ label: "notify", pathName: "/notify" });
await receiverA.start(0);
await receiverB.start(0);
await receiverNotify.start(0);

const conditionStep = (id, review) => ({
  id, name: id, kind: "control",
  review: { enabled: review, instruction: "确认隔离本地条件结果" },
  outputs: [{ key: "result", type: "boolean" }],
  control: { type: "condition", match: "all", rules: [{ id: "rule", leftRef: "input.flag", operator: "equals", valueSource: "literal", rightValue: "true", rightRef: "" }] },
});
const sceneReview = { id: "subscription-review-" + suffix, title: "订阅审核隔离场景", summary: "仅本地条件节点，无外部服务" };
const sceneFast = { id: "subscription-fast-" + suffix, title: "订阅快速隔离场景", summary: "仅本地条件节点，无外部服务" };
const reviewWorkflow = {
  sceneId: sceneReview.id, name: sceneReview.title,
  inputs: [{ key: "flag", type: "boolean", required: true, defaultValue: true }],
  steps: [conditionStep("review-check", true)],
  outputs: [{ key: "result", type: "boolean", sourceRef: "step.review-check.outputs.result" }],
};
const fastWorkflow = {
  sceneId: sceneFast.id, name: sceneFast.title,
  inputs: [{ key: "flag", type: "boolean", required: true, defaultValue: true }],
  steps: [conditionStep("fast-check", false)],
  outputs: [{ key: "result", type: "boolean", sourceRef: "step.fast-check.outputs.result" }],
};

let admin;
let mcpA;
let mcpB;
let publishedReview;
let publishedFast;

async function loginAndMintToken(user) {
  const login = await request(base, "/api/auth/login", "", { method: "POST", body: { username: user.username, password: user.password } });
  assert.equal(login.status, 200, "login " + user.username + ": " + redact(JSON.stringify(login.data)));
  const cookie = login.headers.get("set-cookie");
  assert.ok(cookie, "login must issue a session cookie");
  const session = /zane_session=([^;]+)/.exec(cookie)?.[1];
  assert.ok(session, "session cookie must contain zane_session");
  secrets.add(session);
  const minted = await request(base, "/api/v1/self/tokens", session, { method: "POST", body: { tokenId: randomUUID(), name: "subscription acceptance" } });
  assert.equal(minted.status, 201, "mint token: " + redact(JSON.stringify(minted.data)));
  assert.ok(minted.data?.token, "minted token missing");
  secrets.add(minted.data.token);
  user.token = minted.data.token;
}

async function submitRun(client, sceneId, versionId, label) {
  const runId = randomUUID();
  await mcpCall(client, "submit_own_scene", {
    sceneId, versionId, runId, inputValues: { flag: true }, runTitle: label,
  });
  return runId;
}

async function waitRun(client, runId, statuses, timeoutMs = 30_000) {
  return waitFor("run " + runId + " status " + statuses.join("/"), async () => {
    const run = await mcpCall(client, "get_own_run", { runId });
    return statuses.includes(run.status) ? run : undefined;
  }, timeoutMs, 100);
}

async function waitDelivery(baseUrl, token, subscriptionId, predicate, timeoutMs = 20_000) {
  return waitFor("subscription " + subscriptionId + " delivery", async () => {
    const response = await request(baseUrl, "/api/v1/self/run-subscriptions/" + encodeURIComponent(subscriptionId), token);
    if (response.status !== 200) return undefined;
    return predicate(response.data) ? response.data : undefined;
  }, timeoutMs, 100);
}

async function createSubscription(client, subscriptionId, runId, statuses, context) {
  return mcpCall(client, "create_own_run_subscription", {
    subscriptionId, runKind: "scene_run", runId, statuses, ...(context ? { context } : {}),
  });
}

try {
  phase("0. isolated workbench + real stdio MCP + local condition scenes");
  await startWorkbench(0, "workbench");
  admin = await connectMcp(base, adminToken, "admin");
  const createdReview = await mcpCall(admin, "create_scene", { scene: sceneReview, workflow: reviewWorkflow });
  publishedReview = (await mcpCall(admin, "publish_scene", {
    sceneId: sceneReview.id, revision: createdReview.revision, publicationId: randomUUID(),
  })).versionId;
  const createdFast = await mcpCall(admin, "create_scene", { scene: sceneFast, workflow: fastWorkflow });
  publishedFast = (await mcpCall(admin, "publish_scene", {
    sceneId: sceneFast.id, revision: createdFast.revision, publicationId: randomUUID(),
  })).versionId;
  for (const user of [userA, userB]) {
    const created = await mcpCall(admin, "create_user", {
      userId: user.id, username: user.username, displayName: user.displayName, password: user.password, role: "user",
    });
    assert.equal(created.user.id, user.id);
    const access = await mcpCall(admin, "set_user_scene_access", {
      userId: user.id, revision: created.user.revision, sceneIds: [sceneReview.id, sceneFast.id],
    });
    assert.deepEqual(access.user.sceneIds.sort(), [sceneReview.id, sceneFast.id].sort());
  }
  await loginAndMintToken(userA);
  await loginAndMintToken(userB);
  mcpA = await connectMcp(base, userA.token, "userA");
  mcpB = await connectMcp(base, userB.token, "userB");
  note("two users created with distinct route configs; condition scenes published; no external generation");

  phase("1. create/get subscription + valid HMAC + new-session same-run reread + user isolation");
  const basicRun = await submitRun(mcpA, sceneFast.id, publishedFast, "basic-completed");
  await waitRun(mcpA, basicRun, ["completed"]);
  const basicSubscriptionId = randomUUID();
  const createdBasic = await createSubscription(mcpA, basicSubscriptionId, basicRun, ["completed"], { purpose: "basic" });
  assert.equal(createdBasic.created, true);
  assert.equal(createdBasic.subscription.id, basicSubscriptionId);
  assert.equal(createdBasic.subscription.status, "active");
  assert.equal(createdBasic.subscription.revision, 1);
  const basicEvent = await waitFor("valid HMAC subscription event", () => receiverA.events.find(event => event.body?.context?.subscriptionId === basicSubscriptionId));
  assert.equal(basicEvent.signatureValid, true, "receiver A must verify the service HMAC");
  assert.equal(basicEvent.body.event_type, "agent.run");
  assert.equal(basicEvent.body.context.runId, basicRun);
  assert.equal(basicEvent.body.context.status, "completed");
  assert.equal(basicEvent.body.context.session, "new");
  assert.match(basicEvent.body.context.instruction, /new session/i);
  assert.match(basicEvent.body.context.instruction, /same runId/i);
  assert.equal(basicEvent.body.context.outboxId, basicEvent.eventId);
  const basicDelivery = await waitDelivery(base, userA.token, basicSubscriptionId, data => data.delivery.accepted === 1);
  assert.equal(basicDelivery.subscription.id, basicSubscriptionId);
  assert.equal(basicDelivery.delivery.total, 1);
  assert.equal(basicDelivery.delivery.events[0].eventStatus, "completed");
  assert.ok(basicDelivery.delivery.events[0].acceptedAt);
  assert.ok(!JSON.stringify(basicDelivery.delivery).includes("/hook-a"), "delivery summary must not expose receiver URL");
  assert.ok(!JSON.stringify(basicDelivery.delivery).includes(routeSecretA), "delivery summary must not expose secret");
  const basicViaMcp = await mcpCall(mcpA, "get_own_run_subscription", { subscriptionId: basicSubscriptionId });
  assert.equal(basicViaMcp.subscription.revision, 1);
  assert.equal(basicViaMcp.delivery.accepted, 1);
  const basicViaHttp = await request(base, "/api/v1/self/run-subscriptions/" + basicSubscriptionId, userA.token);
  assert.equal(basicViaHttp.status, 200);
  assert.deepEqual(basicViaHttp.data.subscription, basicDelivery.subscription);
  // The notification explicitly asks for a NEW session that rereads the SAME run.
  const freshA = await connectMcp(base, userA.token, "fresh-session-basic");
  const reread = await mcpCall(freshA, "get_own_run", { runId: basicRun });
  assert.equal(reread.runId, basicRun);
  assert.equal(reread.status, "completed");
  await closeClient(freshA);
  // Isolation: another authenticated user cannot see/cancel this subscription or create one for this run.
  const crossGet = await request(base, "/api/v1/self/run-subscriptions/" + basicSubscriptionId, userB.token);
  assert.equal(crossGet.status, 404);
  assert.equal(crossGet.data.code, "SUBSCRIPTION_NOT_FOUND");
  const crossCancel = await request(base, "/api/v1/self/run-subscriptions/" + basicSubscriptionId + "/cancel", userB.token, { method: "POST", body: { revision: 1 } });
  if (crossCancel.status === 404 && crossCancel.data.code === "SUBSCRIPTION_NOT_FOUND") {
    assert.equal(crossCancel.data.code, "SUBSCRIPTION_NOT_FOUND");
  } else {
    // Defect observed in this worktree: the cancel route maps SUBSCRIPTION_NOT_FOUND
    // to 500 instead of the documented 404. Record it and keep exercising later phases.
    defects.push({
      phase: "user isolation",
      operation: "cross-user cancel_own_run_subscription",
      expected: "404 SUBSCRIPTION_NOT_FOUND",
      actual: crossCancel.status + " " + String(crossCancel.data?.code ?? ""),
      detail: "cancel route only maps SUBSCRIPTION_CONFLICT; SUBSCRIPTION_NOT_FOUND escapes as INTERNAL_ERROR",
    });
    note("DEFECT: cross-user cancel returned " + crossCancel.status + " " + String(crossCancel.data?.code ?? "") + " (expected 404 SUBSCRIPTION_NOT_FOUND)");
  }
  const stillActive = await request(base, "/api/v1/self/run-subscriptions/" + basicSubscriptionId, userA.token);
  assert.equal(stillActive.status, 200);
  assert.equal(stillActive.data.subscription.status, "active", "cross-user cancel must not mutate the owner's subscription");
  const crossCreate = await mcpError(mcpB, "create_own_run_subscription", {
    subscriptionId: randomUUID(), runKind: "scene_run", runId: basicRun, statuses: ["completed"],
  });
  assert.equal(crossCreate.code, "SUBSCRIPTION_RUN_NOT_FOUND");
  const crossRun = await mcpError(mcpB, "get_own_run", { runId: basicRun });
  assert.equal(crossRun.code, "OBJECT_NOT_FOUND");
  assert.equal(receiverB.events.length, 0, "user B route must not receive user A events");
  note("subscription created/read via MCP+HTTP; HMAC valid; fresh MCP session reread same run; cross-user access denied");

  phase("2. incorrect HMAC signature is rejected by the real receiver");
  const timestamp = Math.floor(Date.now() / 1000).toString();
  const wrongSignature = await fetch(receiverA.url, {
    method: "POST",
    headers: { "content-type": "application/json", "X-Webhook-Timestamp": timestamp, "X-Webhook-Signature-V2": "0".repeat(64), "X-Request-ID": randomUUID() },
    body: JSON.stringify({ event_type: "agent.run", context: { runId: basicRun, status: "completed" } }),
  });
  assert.equal(wrongSignature.status, 401);
  const signedBody = JSON.stringify({ event_type: "agent.run", context: { runId: basicRun, status: "completed" } });
  const tamperedBody = JSON.stringify({ event_type: "agent.run", context: { runId: basicRun, status: "failed" } });
  const validForOtherBody = createHmac("sha256", routeSecretA).update(timestamp + "." + signedBody, "utf8").digest("hex");
  const tampered = await fetch(receiverA.url, {
    method: "POST",
    headers: { "content-type": "application/json", "X-Webhook-Timestamp": timestamp, "X-Webhook-Signature-V2": validForOtherBody, "X-Request-ID": randomUUID() },
    body: tamperedBody,
  });
  assert.equal(tampered.status, 401);
  assert.ok(receiverA.rejects.length >= 2);
  assert.equal(receiverA.events.filter(event => event.body?.context?.runId === basicRun).length, 1, "rejected requests must not be recorded as accepted");
  note("receiver rejected wrong signature and valid-signature-for-other-body tampering");

  phase("3. lost create response + original-ID idempotency");
  const lostRun = await submitRun(mcpA, sceneFast.id, publishedFast, "lost-response");
  await waitRun(mcpA, lostRun, ["completed"]);
  const lostSubscriptionId = randomUUID();
  const lostBody = { subscriptionId: lostSubscriptionId, runKind: "scene_run", runId: lostRun, statuses: ["completed"], context: { purpose: "lost-response" } };
  await lostResponsePost(base + "/api/v1/self/run-subscriptions", userA.token, lostBody);
  const lostRead = await waitFor("lost subscription readback", async () => {
    const response = await request(base, "/api/v1/self/run-subscriptions/" + lostSubscriptionId, userA.token);
    return response.status === 200 ? response.data : undefined;
  }, 10_000, 100);
  assert.equal(lostRead.subscription.id, lostSubscriptionId);
  assert.equal(lostRead.subscription.revision, 1);
  const replay = await request(base, "/api/v1/self/run-subscriptions", userA.token, { method: "POST", body: lostBody });
  assert.equal(replay.status, 200);
  assert.equal(replay.data.created, false);
  assert.equal(replay.data.subscription.revision, 1);
  const mcpReplay = await createSubscription(mcpA, lostSubscriptionId, lostRun, ["completed"], { purpose: "lost-response" });
  assert.equal(mcpReplay.created, false);
  assert.equal(mcpReplay.subscription.revision, 1);
  const lostEvent = await waitFor("lost-response event", () => receiverA.events.find(event => event.body?.context?.subscriptionId === lostSubscriptionId));
  assert.equal(lostEvent.signatureValid, true);
  const lostDelivery = await waitDelivery(base, userA.token, lostSubscriptionId, data => data.delivery.accepted === 1);
  assert.equal(lostDelivery.delivery.total, 1, "idempotent create must not enqueue a second outbox item");
  assert.equal(receiverA.events.filter(event => event.body?.context?.subscriptionId === lostSubscriptionId).length, 1);
  note("lost response reconciled by saved original ID; re-POST and MCP replay returned created=false; one event only");

  phase("4. creation/transition races: active waiting -> completed, after-terminal, immediate terminal");
  const raceReviewRun = await submitRun(mcpA, sceneReview.id, publishedReview, "race-active-review");
  const activeSubscriptionId = randomUUID();
  const activeCreated = await createSubscription(mcpA, activeSubscriptionId, raceReviewRun, ["waiting", "completed"], { purpose: "race-active" });
  assert.equal(activeCreated.created, true);
  const waitingEvent = await waitFor("race waiting event", () => receiverA.events.find(event => event.body?.context?.subscriptionId === activeSubscriptionId && event.body.context.status === "waiting"));
  assert.ok(waitingEvent.body.context.transitionId);
  observed.raceTransitionKinds.push({ case: "active-waiting", transitionId: waitingEvent.body.context.transitionId });
  const waitingRun = await waitRun(mcpA, raceReviewRun, ["waiting"]);
  assert.ok(waitingRun.pendingReview?.id, "review scene must expose pendingReview");
  await mcpCall(mcpA, "review_own_run", { runId: raceReviewRun, reviewId: waitingRun.pendingReview.id, action: "approve" });
  await waitRun(mcpA, raceReviewRun, ["completed"]);
  const completedEvent = await waitFor("race completed event", () => receiverA.events.find(event => event.body?.context?.subscriptionId === activeSubscriptionId && event.body.context.status === "completed"));
  assert.ok(completedEvent.body.context.transitionId);
  observed.raceTransitionKinds.push({ case: "active-completed", transitionId: completedEvent.body.context.transitionId });
  const activeDelivery = await waitDelivery(base, userA.token, activeSubscriptionId, data => data.delivery.accepted === 2);
  assert.deepEqual(activeDelivery.delivery.events.map(event => event.eventStatus), ["waiting", "completed"]);
  const freshRace = await connectMcp(base, userA.token, "fresh-session-race");
  assert.equal((await mcpCall(freshRace, "get_own_run", { runId: raceReviewRun })).status, "completed");
  await closeClient(freshRace);
  // After the terminal state already exists: creation must enqueue the snapshot event exactly once.
  const terminalRun = await submitRun(mcpA, sceneFast.id, publishedFast, "race-after-terminal");
  await waitRun(mcpA, terminalRun, ["completed"]);
  const terminalSubscriptionId = randomUUID();
  await createSubscription(mcpA, terminalSubscriptionId, terminalRun, ["completed"], { purpose: "race-after-terminal" });
  const terminalEvent = await waitFor("terminal event", () => receiverA.events.find(event => event.body?.context?.subscriptionId === terminalSubscriptionId));
  // A completed run may be represented by its already-journaled terminal transition
  // (preferred) or by the snapshot fallback. Both must deliver exactly once.
  assert.match(terminalEvent.body.context.transitionId, /^(journal|snapshot):/);
  observed.raceTransitionKinds.push({ case: "after-terminal", transitionId: terminalEvent.body.context.transitionId });
  await waitDelivery(base, userA.token, terminalSubscriptionId, data => data.delivery.accepted === 1);
  // Immediate creation after submit: whichever side wins, the terminal event must still arrive once.
  const immediateRun = await submitRun(mcpA, sceneFast.id, publishedFast, "race-immediate-terminal");
  const immediateSubscriptionId = randomUUID();
  await createSubscription(mcpA, immediateSubscriptionId, immediateRun, ["completed"], { purpose: "race-immediate" });
  const immediateEvent = await waitFor("immediate terminal event", () => receiverA.events.find(event => event.body?.context?.subscriptionId === immediateSubscriptionId));
  assert.equal(immediateEvent.body.context.status, "completed");
  observed.raceTransitionKinds.push({ case: "immediate-terminal", transitionId: immediateEvent.body.context.transitionId });
  await waitDelivery(base, userA.token, immediateSubscriptionId, data => data.delivery.accepted === 1);
  note("race outcomes: " + observed.raceTransitionKinds.map(item => item.case + "=" + item.transitionId).join(", "));

  phase("5. cancellation while a delivery request is in flight");
  const cancelRun = await submitRun(mcpA, sceneFast.id, publishedFast, "cancel-in-flight");
  await waitRun(mcpA, cancelRun, ["completed"]);
  const cancelSubscriptionId = randomUUID();
  receiverA.holdNext();
  const cancelCreated = await createSubscription(mcpA, cancelSubscriptionId, cancelRun, ["completed"], { purpose: "cancel-in-flight" });
  const held = await waitFor("receiver A held request", () => receiverA.held, 15_000, 50);
  assert.equal(held.record.body?.context?.subscriptionId, cancelSubscriptionId);
  const cancelled = await request(base, "/api/v1/self/run-subscriptions/" + cancelSubscriptionId + "/cancel", userA.token, { method: "POST", body: { revision: cancelCreated.subscription.revision } });
  assert.equal(cancelled.status, 200, redact(JSON.stringify(cancelled.data)));
  assert.equal(cancelled.data.subscription.status, "cancelled");
  assert.equal(cancelled.data.subscription.revision, 2);
  const staleCancel = await request(base, "/api/v1/self/run-subscriptions/" + cancelSubscriptionId + "/cancel", userA.token, { method: "POST", body: { revision: 1 } });
  assert.equal(staleCancel.status, 409);
  assert.equal(staleCancel.data.code, "SUBSCRIPTION_CONFLICT");
  receiverA.releaseHold();
  const cancelledDelivery = await waitDelivery(base, userA.token, cancelSubscriptionId, data => data.subscription.status === "cancelled" && data.delivery.cancelled >= 1);
  assert.equal(cancelledDelivery.delivery.accepted, 0, "in-flight accepted reply must not win over cancellation");
  assert.equal(cancelledDelivery.delivery.events[0].status, "cancelled");
  await sleep(1500);
  assert.equal(receiverA.events.filter(event => event.body?.context?.subscriptionId === cancelSubscriptionId).length, 1, "cancelled subscription must not retry");
  note("held request released after cancellation; outbox stayed cancelled, accepted=0, no retry");

  phase("6. wrong-secret route: service HMAC rejected, outbox retries instead of accepting");
  const bRun = await submitRun(mcpB, sceneFast.id, publishedFast, "wrong-secret");
  await waitRun(mcpB, bRun, ["completed"]);
  const bSubscriptionId = randomUUID();
  const bCreated = await createSubscription(mcpB, bSubscriptionId, bRun, ["completed"], { purpose: "wrong-secret" });
  const bDelivery = await waitDelivery(base, userB.token, bSubscriptionId, data => data.delivery.attempts >= 1 && data.delivery.pending >= 1);
  assert.equal(bDelivery.delivery.accepted, 0);
  assert.match(bDelivery.delivery.lastError ?? "", /^delivery_rejected_http_401$/);
  const bRejected = receiverB.rejects.find(record => record.body?.context?.subscriptionId === bSubscriptionId);
  assert.ok(bRejected, "receiver B must record the rejected signature attempt");
  assert.equal(bRejected.signatureValid, false);
  assert.equal(receiverB.events.length, 0);
  const bCancelled = await request(base, "/api/v1/self/run-subscriptions/" + bSubscriptionId + "/cancel", userB.token, { method: "POST", body: { revision: bCreated.subscription.revision } });
  assert.equal(bCancelled.status, 200);
  note("receiver B rejected the service signature with 401; delivery stayed pending/retry and was cancelled by owner");

  phase("7. real process restart: pending outbox delivered once, accepted outbox not replayed");
  const acceptedRun = await submitRun(mcpA, sceneFast.id, publishedFast, "restart-accepted");
  await waitRun(mcpA, acceptedRun, ["completed"]);
  const acceptedSubscriptionId = randomUUID();
  await createSubscription(mcpA, acceptedSubscriptionId, acceptedRun, ["completed"], { purpose: "restart-accepted" });
  const acceptedEvent = await waitFor("pre-restart accepted event", () => receiverA.events.find(event => event.body?.context?.subscriptionId === acceptedSubscriptionId));
  await waitDelivery(base, userA.token, acceptedSubscriptionId, data => data.delivery.accepted === 1);
  const acceptedOutboxId = acceptedEvent.body.context.outboxId;
  assert.equal(receiverA.events.filter(event => event.eventId === acceptedOutboxId).length, 1);
  await receiverA.stop();
  const pendingRun = await submitRun(mcpA, sceneFast.id, publishedFast, "restart-pending");
  await waitRun(mcpA, pendingRun, ["completed"]);
  const pendingSubscriptionId = randomUUID();
  await createSubscription(mcpA, pendingSubscriptionId, pendingRun, ["completed"], { purpose: "restart-pending" });
  const pendingBefore = await waitDelivery(base, userA.token, pendingSubscriptionId, data => data.delivery.pending >= 1 && data.delivery.attempts >= 1 && data.delivery.accepted === 0);
  assert.equal(pendingBefore.delivery.events[0].status, "pending");
  assert.match(pendingBefore.delivery.lastError ?? "", /^delivery_/);
  const oldBase = base;
  const oldPort = new URL(oldBase).port;
  const oldPid = workbench.pid;
  await closeClient(mcpA); await closeClient(mcpB); await closeClient(admin);
  await stopWorkbench("restart-stop");
  await receiverA.start(Number(oldPort));
  await startWorkbench(0, "workbench-restart");
  admin = await connectMcp(base, adminToken, "admin-restart");
  mcpA = await connectMcp(base, userA.token, "userA-restart");
  const pendingEvent = await waitFor("post-restart pending delivery", () => receiverA.events.find(event => event.body?.context?.subscriptionId === pendingSubscriptionId), 25_000, 100);
  assert.equal(pendingEvent.signatureValid, true);
  const pendingAfter = await waitDelivery(base, userA.token, pendingSubscriptionId, data => data.delivery.accepted === 1);
  assert.equal(pendingAfter.delivery.total, 1);
  assert.equal(receiverA.events.filter(event => event.eventId === pendingEvent.body.context.outboxId).length, 1);
  assert.equal(receiverA.events.filter(event => event.eventId === acceptedOutboxId).length, 1, "previously accepted outbox must not be replayed after restart");
  const acceptedAfter = await request(base, "/api/v1/self/run-subscriptions/" + acceptedSubscriptionId, userA.token);
  assert.equal(acceptedAfter.status, 200);
  assert.equal(acceptedAfter.data.delivery.total, 1);
  assert.equal(acceptedAfter.data.delivery.accepted, 1);
  assert.equal((await mcpCall(mcpA, "get_own_run", { runId: pendingRun })).status, "completed");
  observed.restart = { oldBase, newBase: base, oldPort, oldPid, newPid: workbench.pid, pendingOutboxId: pendingEvent.body.context.outboxId, acceptedOutboxId };
  assert.notEqual(workbench.pid, oldPid, "restart must use a new OS process");
  note("workbench process restarted (" + oldBase + " -> " + base + "); pending outbox delivered once; accepted outbox count stayed 1");

  phase("8. notification webhook + relay regression over real HTTP");
  const initialWebhook = await mcpCall(admin, "get_notification_webhook");
  assert.equal(initialWebhook.revision, 0);
  const updatedWebhook = await mcpCall(admin, "update_notification_webhook", {
    revision: initialWebhook.revision,
    url: receiverNotify.url,
    webhookFormat: "generic",
    events: ["run.completed"],
    aggregateSeconds: 5,
    enabled: true,
    relayEnabled: true,
    relayToken,
  });
  assert.equal(updatedWebhook.enabled, true);
  assert.equal(updatedWebhook.hasUrl, true);
  assert.ok(!JSON.stringify(updatedWebhook).includes(receiverNotify.url), "read model must mask the webhook URL");
  assert.ok(!JSON.stringify(updatedWebhook).includes(relayToken), "read model must mask the relay token");
  const tested = await mcpCall(admin, "test_notification_webhook", {});
  assert.equal(tested.sent, true);
  assert.equal(tested.status, 200);
  const testPayload = await waitFor("notification test payload", () => receiverNotify.events.find(event => Array.isArray(event.body?.events) && event.body.events.some(item => item.type === "notification.test")));
  assert.match(testPayload.body.text, /工作台通知测试/);
  const adminRelay = await mcpCall(admin, "relay_notification", { text: "管理员转发回归", title: "验收" });
  assert.equal(adminRelay.relayed, true);
  assert.equal(adminRelay.status, 200);
  await waitFor("admin relay payload", () => receiverNotify.events.find(event => Array.isArray(event.body?.events) && event.body.events.some(item => item.type === "relay.message") && String(event.body.text).includes("管理员转发回归")));
  const inboundRelay = await request(base, "/api/v1/hooks/relay", relayToken, { method: "POST", rawBody: "入站转发回归\n第二行", contentType: "text/plain" });
  assert.equal(inboundRelay.status, 200, redact(JSON.stringify(inboundRelay.data)));
  assert.equal(inboundRelay.data.relayed, true);
  assert.equal(inboundRelay.data.status, 200);
  await waitFor("inbound relay payload", () => receiverNotify.events.find(event => Array.isArray(event.body?.events) && event.body.events.some(item => item.type === "relay.message") && String(event.body.text).includes("入站转发回归")));
  const badRelay = await request(base, "/api/v1/hooks/relay", "wrong-relay-token", { method: "POST", body: { text: "x" } });
  assert.equal(badRelay.status, 401);
  assert.equal(badRelay.data.code, "RELAY_TOKEN_INVALID");
  const notifyRun = await submitRun(mcpA, sceneFast.id, publishedFast, "notification-run-completed");
  await waitRun(mcpA, notifyRun, ["completed"]);
  const runPayload = await waitFor("run.completed notification payload", () => receiverNotify.events.find(event => Array.isArray(event.body?.events) && event.body.events.some(item => item.type === "run.completed" && item.runId === notifyRun)), 20_000, 100);
  assert.ok(runPayload.body.events.some(item => item.type === "run.completed" && item.runId === notifyRun));
  note("notification test, admin relay, inbound relay token, bad-token 401 and real run.completed webhook all passed");

  const summary = {
    status: defects.length ? "failed" : "passed",
    defects,
    isolatedWorktreeBuild: true,
    temporaryDataDirectory: temporary,
    temporaryProject: project,
    realStdioMcp: true,
    actualHttpHmacReceiver: true,
    externalGeneration: false,
    hermesGatewayStarted: false,
    comfyUiStarted: false,
    productionTouched: false,
    phases: observed.phases,
    raceTransitionKinds: observed.raceTransitionKinds,
    restart: observed.restart,
  };
  console.log("\n[subscriptions] " + JSON.stringify(summary, null, 2));
  if (defects.length) process.exitCode = 1;
} catch (error) {
  console.error("\n[subscriptions] FAILED: " + redact(error instanceof Error ? error.stack ?? error.message : String(error)));
  if (workbenchLogs) console.error(redact(workbenchLogs.slice(-8000)));
  process.exitCode = 1;
} finally {
  for (const client of clients) await closeClient(client);
  for (const receiver of receivers) await receiver.stop().catch(() => undefined);
  if (workbench) {
    if (workbench.exitCode === null && workbench.signalCode === null) workbench.kill("SIGTERM");
    await bounded(workbenchExit, 10_000, "final workbench shutdown").catch(() => { if (workbench.exitCode === null) workbench.kill("SIGKILL"); });
  }
  const resolved = path.resolve(temporary);
  if (path.dirname(resolved) !== path.resolve(outputRoot) || !path.basename(resolved).startsWith("zane-subscriptions-smoke-")) {
    throw new Error("Refusing to remove unexpected smoke directory: " + resolved);
  }
  await rm(resolved, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
}
