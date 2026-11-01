#!/usr/bin/env node
import "./smoke-auth.mjs";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createHmac, randomBytes, randomUUID, timingSafeEqual } from "node:crypto";
import { mkdtemp, mkdir, rm } from "node:fs/promises";
import { createServer } from "node:http";
import os from "node:os";
import path from "node:path";
import { Client } from "@modelcontextprotocol/client";
import { StdioClientTransport } from "@modelcontextprotocol/client/stdio";
import { root } from "./production-runtime.mjs";

const temporary = await mkdtemp(path.join(os.tmpdir(), "zane-mcp-subscription-"));
const project = path.join(temporary, "project");
await mkdir(project);
const secret = randomBytes(32).toString("hex");
let received, acceptedRequests = 0;
const receiver = createServer((request, response) => {
  const chunks = [];
  request.on("data", chunk => chunks.push(chunk));
  request.on("end", () => {
    const bytes = Buffer.concat(chunks);
    const timestamp = request.headers["x-webhook-timestamp"];
    const signature = request.headers["x-webhook-signature-v2"];
    const id = request.headers["x-request-id"];
    const expected = typeof timestamp === "string" ? createHmac("sha256", secret).update(`${timestamp}.`).update(bytes).digest("hex") : "";
    const valid = request.method === "POST" && request.url === "/hook" && typeof signature === "string" && /^[0-9a-f]{64}$/.test(signature) && expected.length === signature.length && timingSafeEqual(Buffer.from(signature), Buffer.from(expected)) && typeof id === "string";
    if (!valid) return response.writeHead(401).end();
    try { received = { id, payload: JSON.parse(bytes.toString("utf8")) }; }
    catch { return response.writeHead(400).end(); }
    acceptedRequests++;
    response.writeHead(202, { "content-type": "application/json" }).end(JSON.stringify({ status: "accepted", delivery_id: id }));
  });
});
let backend, logs = "", mcpLogs = "";
const client = new Client({ name: "mcp-run-subscription-smoke", version: "1" });
const timeout = (promise, ms = 30000) => {
  let timer;
  return Promise.race([promise, new Promise((_, reject) => { timer = setTimeout(() => reject(new Error("smoke timeout\n" + logs.slice(-2000) + mcpLogs.slice(-2000))), ms); })]).finally(() => clearTimeout(timer));
};
try {
  await new Promise((resolve, reject) => { receiver.once("error", reject); receiver.listen(0, "127.0.0.1", resolve); });
  const receiverUrl = `http://127.0.0.1:${receiver.address().port}/hook`;
  const forged = await fetch(receiverUrl, { method: "POST", headers: { "content-type": "application/json", "x-webhook-timestamp": String(Date.now()), "x-webhook-signature-v2": "0".repeat(64), "x-request-id": randomUUID() }, body: "{}" });
  assert.equal(forged.status, 401);
  assert.equal(acceptedRequests, 0);
  const env = { ...process.env, API_HOST: "127.0.0.1", API_PORT: "0", APP_DATA_DIR: path.join(temporary, "data"), ZANE_PROJECT_DIR: project, ZANE_MCP_RELOAD_FILE: path.join(temporary, "mcp-generation.json"), HERMES_HOME: path.join(temporary, "no-hermes"), COMFYUI_BASE_URL: "http://127.0.0.1:1", ZANE_RUN_SUBSCRIPTION_ROUTES: JSON.stringify({ "@operator": { url: receiverUrl, secret, timeoutMs: 2000 } }) };
  backend = spawn(process.execPath, [path.join(root, "dist-server/index.js"), "--production"], { cwd: root, env, windowsHide: true, stdio: ["ignore", "pipe", "pipe"] });
  const base = await timeout(new Promise((resolve, reject) => {
    backend.once("error", reject);
    backend.once("exit", code => reject(new Error(`backend exited ${code}\n${logs}`)));
    const observe = chunk => { logs += chunk; const match = /server listening on (http:\/\/127\.0\.0\.1:\d+)/.exec(logs); if (match) resolve(match[1]); };
    backend.stdout.on("data", observe); backend.stderr.on("data", observe);
  }));
  const transport = new StdioClientTransport({ command: process.execPath, args: [path.join(root, "dist-server/mcp/index.js")], cwd: root, env: { ...env, ZANE_BASE_URL: base }, stderr: "pipe" });
  transport.stderr?.on("data", chunk => mcpLogs += chunk);
  await timeout(client.connect(transport));
  const call = async (name, args = {}) => {
    const result = await timeout(client.callTool({ name, arguments: args }));
    assert.ok(!result.isError && result.structuredContent?.ok, `${name}: ${JSON.stringify(result)}`);
    return result.structuredContent.data;
  };
  await call("initialize_workspace", { format: "zane-studio.workspace/v1", scenes: [], workflows: {}, optionPresets: [], drafts: [], sceneVersions: {} });
  const sceneId = "mcp-subscription-proof";
  const condition = { id: "local-check", name: "Local check", kind: "control", review: { enabled: true, instruction: "Local isolated check" }, outputs: [{ key: "result", type: "boolean" }], control: { type: "condition", match: "all", rules: [{ id: "rule", leftRef: "input.flag", operator: "equals", valueSource: "literal", rightValue: "true", rightRef: "" }] } };
  const workflow = { inputs: [{ key: "flag", type: "boolean", required: true, defaultValue: true }], steps: [condition], outputs: [{ key: "result", type: "boolean", sourceRef: "step.local-check.outputs.result" }] };
  const draft = await call("create_scene", { scene: { id: sceneId, title: "Subscription smoke" }, workflow });
  const publication = await call("publish_scene", { sceneId, revision: draft.revision, publicationId: randomUUID() });
  const runId = randomUUID();
  await call("submit_scene", { sceneId, versionId: publication.versionId, runId, inputValues: {} });
  const waiting = await call("wait_run", { runId, timeoutSeconds: 2 });
  assert.equal(waiting.status, "waiting");
  const subscriptionId = randomUUID();
  const subscriptionRequest = { subscriptionId, runKind: "scene_run", runId, statuses: ["completed"], context: { proof: "local" } };
  const created = await call("create_own_run_subscription", subscriptionRequest);
  assert.equal(created.created, true);
  assert.equal(created.subscription.id, subscriptionId);
  const before = await call("get_own_run_subscription", { subscriptionId });
  assert.equal(before.delivery.total, 0);
  await call("review_run", { runId, reviewId: waiting.pendingReview.id, action: "approve" });
  assert.equal((await call("wait_run", { runId, timeoutSeconds: 2 })).status, "completed");
  let detail;
  const deadline = Date.now() + 20000;
  do {
    detail = await call("get_own_run_subscription", { subscriptionId });
    if (detail.delivery.accepted > 0) break;
    await new Promise(resolve => setTimeout(resolve, 100));
  } while (Date.now() < deadline);
  assert.equal(detail.subscription.id, subscriptionId);
  assert.equal(detail.delivery.total, 1);
  assert.equal(detail.delivery.accepted, 1);
  assert.ok(detail.delivery.lastAcceptedAt);
  assert.equal(detail.delivery.events[0].eventStatus, "completed");
  assert.equal(detail.delivery.events[0].status, "accepted");
  assert.ok(detail.delivery.events[0].attempts >= 1);
  assert.ok(received, "receiver accepted a verified HMAC");
  assert.equal(received.id, detail.delivery.events[0].outboxId);
  assert.equal(received.payload.event_type, "agent.run");
  assert.equal(received.payload.context.runId, runId);
  assert.equal(received.payload.context.subscriptionId, subscriptionId);
  assert.equal(received.payload.context.status, "completed");
  assert.equal(received.payload.context.session, "new");
  assert.match(received.payload.context.instruction, /reread this same runId through the authenticated workbench API before acting/i);
  assert.deepEqual(received.payload.context.context, { proof: "local" });
  assert.equal(acceptedRequests, 1);
  const repeated = await call("create_own_run_subscription", subscriptionRequest);
  assert.equal(repeated.created, false);
  assert.equal(repeated.subscription.id, subscriptionId);
  await new Promise(resolve => setTimeout(resolve, 2500));
  const reconciled = await call("get_own_run_subscription", { subscriptionId });
  assert.equal(reconciled.subscription.id, subscriptionId);
  assert.equal(reconciled.delivery.total, 1);
  assert.equal(reconciled.delivery.accepted, 1);
  assert.equal(reconciled.delivery.events[0].outboxId, received.id);
  assert.equal(acceptedRequests, 1, "repeated creation must not cause a second delivery");
  console.log(JSON.stringify({ status: "passed", realStdioMcp: true, isolatedBackendAndProject: true, modelCalls: 0, transition: "waiting -> completed", hmacVerified: true, delivery: detail.delivery, runId, subscriptionId }, null, 2));
} catch (error) {
  console.error(logs.slice(-2500) + "\n" + mcpLogs.slice(-2500));
  throw error;
} finally {
  await client.close().catch(() => {});
  if (backend && backend.exitCode === null && backend.signalCode === null) {
    const exited = new Promise(resolve => backend.once("exit", resolve));
    backend.kill("SIGTERM");
    await Promise.race([exited, new Promise(resolve => setTimeout(resolve, 3000))]);
    if (backend.exitCode === null && backend.signalCode === null) backend.kill("SIGKILL");
  }
  await new Promise(resolve => { receiver.close(resolve); receiver.closeAllConnections(); });
  await rm(temporary, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
}
