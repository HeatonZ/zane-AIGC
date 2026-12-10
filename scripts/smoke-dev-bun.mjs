// Optional integration gate: run with Node 24+, the locked npm install and Bun on PATH.
// Only the disposable source copy is instrumented; neither server exposes a diagnostic endpoint.
import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { randomBytes } from "node:crypto";
import { appendFile, cp, mkdir, mkdtemp, readFile, rename, rm, stat, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import path from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../", import.meta.url));
const temp = await mkdtemp(path.join(tmpdir(), "zane-dev-bun-"));
const at = name => path.join(temp, name);
const win = process.platform === "win32";
const openPipe = process.argv.includes("--open-stdin");
let child, log = "";
let ports = [];
const portsFree = async () => (await Promise.all(ports.map(port => new Promise(resolve => {
  const probe = createServer().once("error", () => resolve(false));
  probe.listen(port, "127.0.0.1", () => probe.close(() => resolve(true)));
})))).every(Boolean);
async function stop() {
  if (!child?.pid || child.exitCode !== null || child.signalCode !== null) return;
  const proc = child;
  const exited = new Promise(resolve => proc.once("exit", resolve));
  if (win) spawnSync("taskkill", ["/PID", String(proc.pid), "/T", "/F"], { windowsHide: true, stdio: "ignore" });
  else process.kill(-proc.pid, "SIGTERM");
  if (!await Promise.race([exited.then(() => true), delay(5000, false, { ref: false })])) {
    if (!win) process.kill(-proc.pid, "SIGKILL");
    throw new Error("The disposable process did not stop normally.");
  }
}
async function freePort() {
  const server = createServer();
  await new Promise((resolve, reject) => server.once("error", reject).listen(0, "127.0.0.1", resolve));
  const port = server.address().port;
  await new Promise(resolve => server.close(resolve));
  return port;
}
async function waitFor(label, check) {
  const end = Date.now() + 25000;
  let error;
  while (Date.now() < end) {
    if (child && child.exitCode !== null) throw new Error("dev exited: " + log.slice(-1500));
    try { const value = await check(); if (value) return value; } catch (err) { error = err; }
    await delay(50);
  }
  const seen = await Promise.all(["node-marks", "bun-marks"].map(async name => name + ":" + await readFile(at(name), "utf8").then(s => s.trim().split("\n").length, () => 0)));
  throw new Error(label + ": " + (error?.message ?? "not observed") + " (" + seen.join(", ") + ")\n" + log.slice(-2500));
}
async function edit(name, old, replacement) {
  const file = at(name), source = await readFile(file, "utf8");
  assert.equal(source.split(old).length, 2, "fixture must match exactly once: " + name);
  await writeFile(file, source.replace(old, replacement));
}
const readMarks = async name => (await readFile(at(name), "utf8")).trim().split("\n").map(line => JSON.parse(line));
try {
  for (const name of ["server", "src", "skills", "public", "examples", "package.json", "vite.config.ts", "tsconfig.json", "index.html"]) {
    await cp(path.join(root, name), at(name), { recursive: true });
  }
  await mkdir(at("scripts")); await cp(path.join(root, "scripts/dev-bun.mjs"), at("scripts/dev-bun.mjs"));
  // Vite writes optimizer/config caches beside its install. Never share those with a working checkout.
  await cp(path.join(root, "node_modules"), at("node_modules"), { recursive: true,
    filter: file => ![".cache", ".vite", ".vite-temp"].includes(path.basename(file)) });
  await mkdir(at("project"));
  const mark = (name, extra) => `import { appendFileSync as mark, existsSync as stopping } from "node:fs";
const stopGuard = setInterval(() => { if (stopping(${JSON.stringify(at("stop-fixture"))})) process.exit(90); }, 100); stopGuard.unref();
setTimeout(() => process.exit(91), 120000).unref();
mark(${JSON.stringify(at(name))}, JSON.stringify({pid:process.pid,exe:process.execPath,bun:process.versions.bun??null,${extra}})+"\\n");\n`;
  await edit("server/index.ts", "const operationId =", mark("node-marks", 'sqlite:typeof (await import("node:sqlite")).DatabaseSync') + "const operationId =");
  await edit("vite.config.ts", "const projectTemp =", mark("bun-marks", "") + "const projectTemp =");
  await edit("vite.config.ts", "server: {", "server: { strictPort: true,");
  const entered = at("entered"), release = at("release");
  await edit("server/services/bottleneckService.ts", "const projectDirectory = await this.deps.loadProject();",
    `if (query.windowHours === 13) {
      const fs = await import("node:fs/promises"); await fs.writeFile(${JSON.stringify(entered)}, "1");
      const deadline = Date.now() + 30000;
      while (!await fs.stat(${JSON.stringify(release)}).then(() => true, () => false)) {
        if (Date.now() > deadline) throw new Error("fixture gate timed out");
        await new Promise(resolve => setTimeout(resolve, 25));
      }
    }\n    const projectDirectory = await this.deps.loadProject();`);
  const leaf = at("server/api/bottleneckReportHandler.ts"), original = await readFile(leaf, "utf8");
  const version = n => original.replace("export function handle", "export async function handle")
    .replace("return read(query);", 'return { ...await read(query), generatedAt: "2000-01-01T00:00:0' + n + '.000Z" };');
  const save = async code => { await writeFile(leaf + ".new", code); await rename(leaf + ".new", leaf); };
  await save(openPipe ? version(8).replace("abiVersion = 1", "abiVersion = 2") : "export const =");
  const api = await freePort(); let web = await freePort(); while (web === api) web = await freePort();
  ports = [api, web];
  const apiBase = "http://127.0.0.1:" + api, webBase = "http://127.0.0.1:" + web;
  const token = randomBytes(32).toString("hex");
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => /^(path|pathext|systemroot|windir|comspec|home|userprofile|appdata|localappdata|temp|tmp|lang)$/i.test(key)));
  Object.assign(env, { NODE_ENV: "development", API_HOST: "127.0.0.1", API_PORT: String(api), VITE_DEV_HOST: "127.0.0.1",
    VITE_DEV_PORT: String(web), VITE_API_PROXY_TARGET: apiBase, APP_DATA_DIR: at("data"), ZANE_PROJECT_DIR: at("project"),
    ZANE_MANAGEMENT_AUTH: "required", ZANE_ADMIN_TOKEN: token, COMFYUI_BASE_URL: "http://127.0.0.1:1",
    ZANE_MCP_RELOAD_FILE: at("fixture-mcp-marker.json"), ZANE_SHUTDOWN_TIMEOUT_MS: "1000" });
  function logs(proc) {
    for (const stream of [proc.stdout, proc.stderr]) stream.on("data", chunk => { log = (log + chunk).slice(-12000); });
    return proc;
  }
  const launchDev = () => logs(spawn(win ? "cmd.exe" : "npm", win ? ["/d", "/s", "/c", "npm run dev:bun"] : ["run", "dev:bun"],
    { cwd: temp, env, detached: !win, windowsHide: true, stdio: [openPipe ? "pipe" : "ignore", "pipe", "pipe"] }));
  child = launchDev();
  const report = (params = "", auth = true) => fetch(apiBase + "/api/v1/maintenance/bottleneck-report" + params,
    { headers: auth ? { Authorization: "Bearer " + token } : {}, signal: AbortSignal.timeout(35000) });
  const isVersion = async n => { const r = await report(); return r.ok && (await r.json()).generatedAt === "2000-01-01T00:00:0" + n + ".000Z"; };
  await waitFor("cold rejected leaf serves original authorized report, never unvalidated code", async () => {
    if (!log.includes("rejected bottleneck handler")) return false;
    const r = await report(); if (!r.ok) return false;
    const body = await r.json(); return body.window && !body.generatedAt.startsWith("2000-01-01T00:00:");
  });
  await save(version(1));
  await waitFor("report v1", () => isVersion(1));
  const [node] = await readMarks("node-marks"), [bun] = await waitFor("Vite started", () => readMarks("bun-marks"));
  assert.match(path.basename(node.exe), /^node(?:\.exe)?$/i); assert.equal(node.bun, null); assert.equal(node.sqlite, "function");
  assert.match(path.basename(bun.exe), /^bun(?:\.exe)?$/i); assert.ok(bun.bun);
  await waitFor("locked Vite serves HMR client", async () => (await (await fetch(webBase + "/@vite/client")).text()).includes("vite:beforeUpdate"));
  assert.equal((await (await fetch(webBase + "/api/health", { headers: { Authorization: "Bearer " + token } })).json()).storage, "sqlite");
  assert.ok((await stat(at("data/zane.db"))).size > 0);
  assert.equal((await report("", false)).status, 401);
  const bad = await report("?windowHours=169"); assert.equal(bad.status, 400); assert.equal((await bad.json()).code, "INVALID_BOTTLENECK_QUERY");
  const pending = report("?windowHours=13").then(async r => { assert.equal(r.status, 200); return r.json(); });
  pending.catch(() => {}); // the finally block also handles failures before the gate is released
  await waitFor("v1 entered", () => stat(entered));
  await save(version(2)); await waitFor("v2 while v1 still running", () => isVersion(2));
  await writeFile(release, "1"); assert.equal((await pending).generatedAt, "2000-01-01T00:00:01.000Z");
  for (const broken of ["export const =", version(3).replace("abiVersion = 1", "abiVersion = 2")]) {
    const count = log.split("rejected bottleneck handler").length;
    await save(broken);
    await waitFor("candidate rejection", () => log.split("rejected bottleneck handler").length > count);
    assert.ok(await isVersion(2));
  }
  await save(version(3)); await waitFor("good edit after rejection", () => isVersion(3));
  assert.deepEqual((await readMarks("node-marks")).map(m => m.pid), [node.pid]);
  const ok = await report(); assert.equal(ok.headers.get("cache-control"), "no-store"); await ok.arrayBuffer();
  await appendFile(at("server/domain/bottleneckContracts.ts"), "\n// ordinary fixture edit\n");
  await waitFor("ordinary backend edit restarts Node", async () => (await readMarks("node-marks")).at(-1).pid !== node.pid && await isVersion(3));
  const now = (await readMarks("node-marks")).at(-1);
  await stop();
  log = "";
  await writeFile(at("server/runtime/devBottleneckHot.ts"), 'throw new Error("Production must not import the dev loader");');
  child = logs(spawn(process.execPath, ["--import", "tsx", "server/index.ts", "--production", "--dev-hot-bottleneck"],
    { cwd: temp, env: { ...env, NODE_ENV: "production", APP_DATA_DIR: at("production-fixture") }, detached: !win, windowsHide: true, stdio: ["ignore", "pipe", "pipe"] }));
  await waitFor("isolated production mode ignores the dev flag and never imports its loader", async () =>
    log.includes("Production server listening on " + apiBase) && (await readMarks("node-marks")).at(-1).pid === child.pid && await isVersion(3));
  assert.ok((await stat(at("production-fixture/zane.db"))).size > 0);
  if (openPipe) {
    await stop(); log = "";
    await cp(path.join(root, "server/runtime/devBottleneckHot.ts"), at("server/runtime/devBottleneckHot.ts"));
    await writeFile(at("vite.config.ts"), `export default async () => {
      for (let n = 0; n < 150; n++) {
        if (await fetch(${JSON.stringify(apiBase + "/api/health")}).then(r => r.ok, () => false)) throw Error("fixture: Vite failed after API listened");
        await new Promise(r => setTimeout(r, 50));
      }
      throw Error("fixture: API never started");
    };`);
    child = launchDev();
    const exit = await Promise.race([new Promise(resolve => child.once("exit", code => resolve({ code }))), delay(25000, null, { ref: false })]);
    assert.ok(exit && exit.code !== 0 && log.includes("fixture: Vite failed after API listened"), "expected child failure must stop its sibling");
    child = undefined;
    await waitFor("failed launch releases both ports", portsFree);
    // Exercise the TTY decision without claiming a real terminal: observe the locked supervisor's actual spawn stdio.
    const records = at("stdio.jsonl"), hook = at("probe-stdio.cjs");
    await writeFile(hook, `const cp=require("node:child_process"), fs=require("node:fs"), real=cp.spawn;
      Object.defineProperty(process.stdin,"isTTY",{value:true});
      const record=(s)=>fs.appendFileSync(${JSON.stringify(records)},s+"\\n");
      cp.spawn=(bin,args,options)=>{
        const cmd=args.join(" "), name=cmd.includes("tsx watch")?"api":cmd.includes("vite/bin/vite.js")?"web":"";
        if(!name)return real(bin,args,options); record(name+":"+options.stdio[0]);
        const p=real(process.execPath,["-e","setTimeout(()=>{},150)"],{...options,windowsVerbatimArguments:false});
        if(p.stdin){const end=p.stdin.end.bind(p.stdin);p.stdin.end=(...a)=>{record(name+":end");return end(...a);};}
        return p;
      };`);
    const modeled = spawnSync(process.execPath, ["--require", hook, "scripts/dev-bun.mjs"], { cwd: temp, env, timeout: 8000, windowsHide: true });
    assert.ifError(modeled.error);
    assert.deepEqual([...new Set((await readFile(records, "utf8")).trim().split("\n"))].sort(), ["api:end", "api:pipe", "web:inherit"]);
  }
  console.log(`dev:bun OK: Bun ${bun.bun} Vite; Node+SQLite PID ${node.pid} stayed through v1/v2/rejections/v3 on ${api}, ordinary edit restarted as ${now.pid}.`);
} finally {
  await writeFile(at("stop-fixture"), "1");
  await stop();
  child = undefined;
  await waitFor("fixture-owned children released their loopback ports", portsFree);
  await rm(temp, { recursive: true, force: true, maxRetries: 5, retryDelay: 150 });
}
