import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { randomUUID } from "node:crypto";
import { once } from "node:events";
import { copyFile, mkdtemp, mkdir, readFile, rm, writeFile } from "node:fs/promises";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { promisify } from "node:util";

const exec = promisify(execFile);
async function fixture(t) {
  const root = await mkdtemp(path.join(os.tmpdir(), "zane-watchdog-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const scripts = path.join(root, "scripts");
  await mkdir(scripts);
  for (const name of ["watch-production.mjs", "production-runtime.mjs", "watch-upgrade-hold.mjs"]) {
    await copyFile(new URL(name, import.meta.url), path.join(scripts, name));
  }
  const data = path.join(root, "data");
  const run = (args, host, port, flags = []) =>
    exec(process.execPath, [...flags, path.join(scripts, "watch-production.mjs"), ...args], {
      cwd: root, windowsHide: true, timeout: 10000,
      env: { ...process.env, APP_DATA_DIR: data, API_HOST: host, API_PORT: String(port) },
    });
  return { root, data, run };
}

test("watchdog refreshes the latest outcome after readiness recovers, without noisy healthy history", async t => {
  const { data, run } = await fixture(t);
  let ready = false;
  const server = http.createServer((req, res) => {
    res.writeHead(req.url === "/api/health" || (req.url === "/api/ready" && ready) ? 200 : 503);
    res.end();
  });
  server.listen(0, "127.0.0.1"); await once(server, "listening");
  t.after(() => new Promise(resolve => { server.close(resolve); server.closeAllConnections(); }));
  const check = () => run(["--fail-on-degraded"], "127.0.0.1", server.address().port);
  const latest = async () => JSON.parse(await readFile(path.join(data, "watchdog-status.json"), "utf8"));
  const history = () => readFile(path.join(data, "watchdog.log"), "utf8");
  await assert.rejects(check(), e => e.code === 1);
  assert.equal((await latest()).event, "backend_degraded");
  const degradedHistory = await history();
  ready = true; await check();
  const recovered = await latest();
  assert.equal(recovered.event, "backend_healthy"); assert.equal(recovered.port, server.address().port);
  await check(); assert.ok(Date.parse((await latest()).time) > Date.parse(recovered.time));
  assert.equal(await history(), degradedHistory);
});

test("watchdog probes locally but passes an explicit bind to the backend; default restart stays loopback", async t => {
  // Intercept process/socket creation in the disposable CLI, never launch a backend or bind a wildcard.
  const preload = `import child from "node:child_process"; import net from "node:net"; import {EventEmitter} from "node:events"; import {syncBuiltinESMExports} from "node:module";
    let launch;
    globalThis.fetch = async url => { console.log("probe " + url); return { ok: Boolean(launch) }; };
    net.createConnection = () => { const socket = Object.assign(new EventEmitter(), { destroy(){}, setTimeout(){} }); queueMicrotask(() => socket.emit("error", new Error("fixture: closed"))); return socket; };
    child.spawn = (_node, _args, options) => { launch = options.env.API_HOST; console.log("bind " + launch); const fake = Object.assign(new EventEmitter(), { pid: 123, unref(){} }); queueMicrotask(() => fake.emit("spawn")); return fake; };
    syncBuiltinESMExports();`;
  for (const [host, fileHost, bind, probe] of [
    ["", "", "127.0.0.1", "127.0.0.1"],
    ["0.0.0.0", "::", "0.0.0.0", "127.0.0.1"],
    [undefined, "::", "::", "[::1]"],
    ["127.0.0.42", "", "127.0.0.42", "127.0.0.42"],
  ]) {
    const { root, data, run } = await fixture(t);
    if (fileHost) await writeFile(path.join(root, ".env.production.local"), "API_HOST=" + fileHost + "\n");
    const invoke = () => run([], host, 43111, ["--import", "data:text/javascript;base64," + Buffer.from(preload).toString("base64")]);
    if (host === "0.0.0.0") {
      const id = randomUUID(), dir = path.join(data, "maintenance", "upgrades");
      const receipt = { schemaVersion:1, revision:1, operationId:id, releaseId:id, shutdownConfirmed:true };
      await mkdir(dir, {recursive:true});
      await writeFile(path.join(dir,"latest.json"), JSON.stringify({operationId:id}));
      await writeFile(path.join(dir,"handoff.json"), JSON.stringify({operationId:id}));
      await writeFile(path.join(dir,id+".json"), JSON.stringify({...receipt,state:"needs_attention"}));
      const held = await invoke();
      assert.equal(held.stdout.trim(), "probe http://127.0.0.1:43111/api/health"); // no spawn while release is unresolved
      const status = JSON.parse(await readFile(path.join(data,"watchdog-status.json"),"utf8"));
      assert.equal(status.event,"upgrade_in_progress_skip"); assert.equal(status.state,"needs_attention");
      await writeFile(path.join(dir,id+".json"), JSON.stringify({...receipt,revision:2,state:"completed",servingConfirmed:true}));
    }
    const { stdout } = await invoke();
    const lines = stdout.trim().split(/\r?\n/);
    assert.deepEqual(lines, [`probe http://${probe}:43111/api/health`, "bind " + bind,
      `probe http://${probe}:43111/api/health`, `probe http://${probe}:43111/api/ready`]);
  }
});
