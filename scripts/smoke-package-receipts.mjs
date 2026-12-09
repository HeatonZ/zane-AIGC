// Opt-in real-workbench test: node scripts/smoke-package-receipts.mjs
// All /api requests are intercepted by the synthetic fixture, not a backend.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import http from "node:http";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { build } from "vite";

const root = fileURLToPath(new URL("../", import.meta.url));
const browser = [
  process.env.BROWSER_BIN,
  ...[process.env.ProgramFiles, process.env["ProgramFiles(x86)"]].filter(Boolean).flatMap(dir =>
    [path.join(dir, "Microsoft/Edge/Application/msedge.exe"), path.join(dir, "Google/Chrome/Application/chrome.exe")]),
  "/usr/bin/chromium", "/usr/bin/google-chrome", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
].find(file => file && existsSync(file));
if (!browser) throw new Error("Set BROWSER_BIN to a Chrome or Edge executable for the isolated UI smoke.");

const assets = new Map();
const output = await build({ configFile: false, envFile: false, root, publicDir: false, logLevel: "error",
  esbuild: { jsx: "automatic" }, define: { __WORKBENCH_RELEASE__: JSON.stringify("fixture") },
  build: { write: false, minify: false, reportCompressedSize: false, target: "esnext",
    rollupOptions: { input: { workbench: path.join(root, "src/main.tsx") }, output: { entryFileNames: "assets/[name].js" } } } });
for (const item of output.output) assets.set("/" + item.fileName, item.type === "chunk" ? item.code : item.source);
const fixture = await readFile(new URL("./fixtures/package-receipts-browser.mjs", import.meta.url), "utf8");
const app = '<!doctype html><meta charset="utf-8"><div id="root"></div><script>window.fetch=(...args)=>parent.mockApi(...args)</script><script type="module" src="/assets/workbench.js"></script>';
const runner = '<!doctype html><meta charset="utf-8"><iframe title="workbench"></iframe><script type="module" src="/fixture.js"></script>';
const finished = Promise.withResolvers();
const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, "http://127.0.0.1");
  if (url.pathname === "/report" && req.method === "POST") {
    let raw = ""; for await (const chunk of req) raw += chunk;
    res.end(); finished.resolve(JSON.parse(raw)); return;
  }
  const data = url.pathname === "/" ? runner : url.pathname === "/app" ? app : url.pathname === "/fixture.js" ? fixture : assets.get(url.pathname);
  res.writeHead(data === undefined ? 404 : 200, { "Content-Type": url.pathname.endsWith(".js") ? "text/javascript" : url.pathname.endsWith(".css") ? "text/css" : "text/html", "Cache-Control": "no-store" });
  res.end(data);
});
const profile = await mkdtemp(path.join(tmpdir(), "zane-receipts-ui-"));
let child, timeout;
try {
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  const base = "http://127.0.0.1:" + server.address().port;
  child = spawn(browser, ["--headless=new", "--disable-gpu", "--disable-background-networking", "--disable-component-update",
    "--disable-sync", "--no-first-run", "--no-default-browser-check", "--user-data-dir=" + profile, base], { stdio: "ignore", windowsHide: true });
  child.once("error", finished.reject);
  child.once("exit", code => finished.reject(new Error("Test browser exited: " + code)));
  timeout = setTimeout(() => finished.reject(new Error("Mocked workbench test timed out")), 90_000);
  const report = await finished.promise;
  assert.equal(report.ok, true, report.error);
  console.log("Mocked workbench: " + report.passed.join("; "));
} finally {
  clearTimeout(timeout);
  if (child && child.exitCode === null) {
    const exited = new Promise(resolve => child.once("exit", resolve));
    child.kill();
    await exited;
  }
  server.closeAllConnections(); await new Promise(resolve => server.close(resolve));
  await rm(profile, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
}
