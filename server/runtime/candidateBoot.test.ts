import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { once } from "node:events";
import { mkdir, mkdtemp, readFile, readdir, rm, writeFile } from "node:fs/promises";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import { setTimeout as delay } from "node:timers/promises";
import test, { type TestContext } from "node:test";
import { fileURLToPath } from "node:url";
import { SqliteStore } from "../storage/sqliteStore.js";
import type { ProductionLease } from "./productionLifecycle.js";

async function candidate(t: TestContext, seed?: (file: string) => void, loseStagedMarker = false) {
  const dir = await mkdtemp(path.join(os.tmpdir(), "workbench-fenced-test-"));
  const file = path.join(dir, "zane.db"), marker = path.join(dir, "mcp-generation.json");
  const id = randomUUID();
  const extension = path.join(dir, "empty-project", "scene-packages", "fixture");
  const activationFile = path.join(extension, "activated.txt");
  await mkdir(extension, {recursive:true});
  await writeFile(path.join(extension, "package.json"), JSON.stringify({ zaneScenePackage:{ title:"fixture", version:"1.0.0", executor:{ sceneId:"scene", versionId:"v1" }, entry:"index.mjs" } }));
  const fixtureFailure = loseStagedMarker ? "const file=process.env.ZANE_MCP_RELOAD_FILE; for(const item of readdirSync(dirname(file))) if(item.startsWith(basename(file)+'.') && item.endsWith('.tmp')) unlinkSync(join(dirname(file),item));" : "";
  await writeFile(path.join(extension, "index.mjs"), "import { appendFileSync,readdirSync,unlinkSync } from 'node:fs'; import {basename,dirname,join} from 'node:path'; appendFileSync(new URL('./activated.txt', import.meta.url), '1'); " + fixtureFailure + " export default () => ({run: async () => ({})});");
  seed?.(file);
  const before = await readFile(file).catch(() => undefined);
  const env: NodeJS.ProcessEnv = {};
  for (const name of ["PATH", "SystemRoot", "ComSpec", "TMP", "TEMP", "TMPDIR", "HOME", "USERPROFILE"]) if (process.env[name]) env[name] = process.env[name];
  Object.assign(env, { NODE_ENV: "production", APP_DATA_DIR: dir, API_HOST: "127.0.0.1", API_PORT: "0",
    ZANE_PROJECT_DIR: path.join(dir, "empty-project"), DIST_DIR: path.join(dir, "empty-dist"),
    ZANE_PUBLIC_USER_PORT: "", ZANE_MANAGEMENT_AUTH: "required", ZANE_UPGRADE_OPERATION_ID: id, ZANE_RELEASE_ID: "fixture",
    ZANE_MCP_RELOAD_FILE: marker, ZANE_SHUTDOWN_TIMEOUT_MS: "1000" });
  const source = import.meta.url.endsWith(".ts");
  const entry = fileURLToPath(new URL(source ? "../index.ts" : "../index.js", import.meta.url));
  const child = spawn(process.execPath, [...(source ? ["--import", import.meta.resolve("tsx")] : []), entry, "--production"], { cwd: dir, env, windowsHide: true, stdio: ["ignore", "ignore", "pipe"] });
  let stderr = ""; child.stderr.on("data", value => { stderr = (stderr + value).slice(-2000); });
  const exited = once(child, "exit");
  t.after(async () => { if (child.exitCode === null && child.signalCode === null) child.kill(); await exited; await rm(dir, { recursive: true, force: true }); });
  const limit = Date.now() + 14000;
  let lease: ProductionLease | undefined;
  while (Date.now() < limit && child.exitCode === null && !lease) {
    try { lease = JSON.parse(await readFile(path.join(dir, "production-runtime.json"), "utf8")) as ProductionLease; } catch { await delay(40); }
  }
  assert.ok(lease, "candidate did not publish its control lease: " + stderr);
  const current = lease;
  const control = (action: string, operationId = id, key = current.key): Promise<Record<string, unknown>> => new Promise((resolve, reject) => {
    const socket = net.connect(current.socket); let data = "";
    socket.setTimeout(16000, () => { void (async () => {
      const files = await readdir(path.join(dir,"backups","restart-"+operationId)).catch(() => []);
      socket.destroy(new Error("fixture control timeout: " + action + "; backup=" + files.join(",") + "; response=" + data + "; " + stderr));
    })(); });
    socket.on("error", reject); socket.on("data", chunk => { data += chunk.toString(); });
    socket.on("end", () => { try { resolve(JSON.parse(data)); } catch (error) { reject(error); } });
    socket.on("connect", () => socket.write(JSON.stringify({ action, operationId, key, pid: current.pid, instanceId: current.instanceId }) + "\n"));
  });
  return { file, marker, activationFile, before, id, control, exited, get: (url: string) => fetch(`http://127.0.0.1:${current.port}${url}`, { signal: AbortSignal.timeout(5000) }) };
}

test("fenced probes and rejected activation leave queued work, the database and MCP untouched", async t => {
  const h = await candidate(t, file => {
    const db = new DatabaseSync(file);
    try { db.exec("CREATE TABLE runs (status TEXT); INSERT INTO runs VALUES ('queued')"); } finally { db.close(); }
  });
  assert.equal((await h.get("/api/ready")).status, 200);
  assert.equal((await h.get("/api/v1/runs")).status, 503);
  assert.equal((await h.control("inspect")).serving, false);
  assert.equal((await h.control("activate", h.id, "wrong-fixture-key")).code, "PROCESS_IDENTITY_CHANGED");
  assert.equal((await h.control("activate", randomUUID())).code, "INVALID_ACTIVATION");
  assert.equal((await h.control("activate")).code, "WORKBENCH_BUSY");
  assert.deepEqual(await readFile(h.file), h.before);
  await assert.rejects(readFile(h.marker), { code: "ENOENT" });
});

test("an empty install stays read-only until one matching activation; repeated activation keeps the same worker and marker", async t => {
  const h = await candidate(t);
  assert.equal((await h.get("/api/ready")).status, 200);
  await assert.rejects(readFile(h.file), { code: "ENOENT" });
  await assert.rejects(readFile(h.activationFile), { code:"ENOENT" });
  await assert.rejects(readFile(h.marker), { code: "ENOENT" });
  const both = await Promise.all([h.control("activate"), h.control("activate")]);
  assert.ok(both.every(reply => reply.serving === true));
  const receipt = await readFile(h.marker, "utf8");
  assert.equal(await readFile(h.activationFile, "utf8"), "1");
  assert.equal((await h.control("activate")).serving, true);
  assert.equal(await readFile(h.marker, "utf8"), receipt);
  assert.equal(await readFile(h.activationFile, "utf8"), "1");
  assert.equal((await (await h.get("/api/ready")).json()).worker.ready, true);
  assert.equal((await h.get("/api/v1/runs")).status, 401);
  assert.equal((await h.control("shutdown", randomUUID())).ok, true);
  await h.exited;
});

function seedOutbox(file: string) {
  const store = new SqliteStore(file);
  try {
    store.putDocument("fixture", "packageRuns", { id:"job", revision:0, ownerUserId:"owner", status:"completed" }, 0);
    store.createRunSubscription({ id:"sub", ownerUserId:"owner", projectDirectory:"fixture", runKind:"package_run", runId:"job", statuses:["completed"] });
    assert.equal(store.listRunOutbox("sub")[0]?.status, "pending");
  } finally { store.close(); }
}
function assertNoDelivery(file: string) {
  const db = new DatabaseSync(file, {readOnly:true});
  try { const row = db.prepare("SELECT status, attempts FROM run_wake_outbox").get(); assert.equal(row?.status,"pending"); assert.equal(row?.attempts,0); } finally { db.close(); }
}

test("shutdown of a dormant candidate, including after failed activation, never delivers its outbox", async t => {
  for (const failMarker of [false, true]) {
    const h = await candidate(t, seedOutbox);
    if (failMarker) {
      await mkdir(h.marker);
      const attempts = await Promise.all([h.control("activate"), h.control("activate")]);
      assert.ok(attempts.every(result => result.code === "ACTIVATION_FAILED"));
      assert.equal((await h.control("inspect")).serving,false);
      assert.equal((await h.control("activate")).code,"ACTIVATION_FAILED");
      await delay(1150); assertNoDelivery(h.file);
      await assert.rejects(readFile(h.activationFile), {code:"ENOENT"});
    }
    const receipt = await h.control("shutdown",randomUUID());
    assert.equal(receipt.ok,true);
    assertNoDelivery(path.join(String(receipt.backupDirectory), "zane.db"));
    await h.exited;
    assertNoDelivery(h.file);
    assert.deepEqual(await readFile(h.file),h.before);
    if (!failMarker) await assert.rejects(readFile(h.marker),{code:"ENOENT"});
  }
});

async function priorGeneration(h: Awaited<ReturnType<typeof candidate>>) {
  const old = JSON.stringify({schemaVersion:1,generation:randomUUID(),baseUrl:new URL((await h.get("/api/ready")).url).origin,
    contractVersion:"fixture",pid:123,startedAt:"2000-01-01T00:00:00Z"}) + "\n";
  await writeFile(h.marker,old); return old;
}

test("failed database assembly preserves the prior MCP generation and pending outbox", async t => {
  const h = await candidate(t, file => {
    seedOutbox(file);
    const db = new DatabaseSync(file);
    try { db.exec("PRAGMA user_version = 999"); } finally { db.close(); }
  });
  const old = await priorGeneration(h);
  assert.equal((await h.control("activate")).code,"ACTIVATION_FAILED");
  assert.equal((await h.control("inspect")).serving,false);
  assert.equal(await readFile(h.marker,"utf8"), old);
  assert.deepEqual((await readdir(path.dirname(h.marker))).filter(name => name.startsWith(path.basename(h.marker))), [path.basename(h.marker)]);
  await assert.rejects(readFile(h.activationFile), {code:"ENOENT"});
  assertNoDelivery(h.file);
});

test("late marker replacement failure abandons initialized workers without publishing or delivering", async t => {
  const h = await candidate(t, seedOutbox, true), old = await priorGeneration(h);
  assert.equal((await h.control("activate")).code,"ACTIVATION_FAILED");
  assert.equal(await readFile(h.activationFile,"utf8"),"1"); // preparation actually reached package startup
  assert.equal((await h.control("activate")).code,"ACTIVATION_FAILED");
  assert.equal((await h.control("inspect")).serving,false);
  await delay(1150);
  assert.equal(await readFile(h.marker,"utf8"),old);
  assertNoDelivery(h.file);
  const stopped=await h.control("shutdown",randomUUID()); assert.equal(stopped.ok,true);
  await h.exited; assertNoDelivery(path.join(String(stopped.backupDirectory),"zane.db"));
});
