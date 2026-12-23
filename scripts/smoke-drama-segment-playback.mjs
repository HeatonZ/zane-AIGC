// Run with Bun, ffmpeg and Chromium installed. Everything (including session and videos) is synthetic.
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { createRequire } from "node:module";
import specFile from "../scene-packages/drama_studio/package.json";
import { syncSummary } from "../scene-packages/drama_studio/lib/state.mjs";
import { createMockFramework } from "../scene-packages/drama_studio/test/mock-framework.mjs";

const root = resolve(import.meta.dir, ".."), require = createRequire(import.meta.url);
const chrome = [process.env.CHROME_BIN, "C:/Program Files/Google/Chrome/Application/chrome.exe",
  "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe", "/usr/bin/chromium", "/usr/bin/google-chrome"].find(p => p && existsSync(p));
if (!chrome) throw Error("Set CHROME_BIN to Chromium.");
const id = "drama_studio", spec = specFile.zaneScenePackage, base = "/api/v1/self/packages/" + id;
const { framework } = createMockFramework();
const take = (takeId, packageRunId) => ({ takeId, packageRunId, status: "completed" });
const s = (segment, activeTakeId, takes) => ({ segment, activeTakeId, takes, status: "completed" });
await syncSummary(framework, { key: "样片 #1", series: "样片", episode_no: "1", segments: {
  s01: s("s01", "v1", [take("v1", "one"), take("v2", "one-alt")]),
  s02: s("s02", "v1", [take("v1", "two"), take("v2", "two-alt")]),
  s03: s("s03", "evicted", [take("v2", "never")]),
  s04: s("s04", "v1", [take("v1", "denied")]),
}}, () => {});
const state = await framework.store.get("episode-state");
const segments = state.value.episodes["样片 #1"].segments;
if (segments.s02.packageRunId || segments.s02.takes[0].packageRunId !== "two") throw Error("Bad compact-summary fixture");
segments.s03.packageRunId = "never"; // mixed legacy/new shape: conflicting pointer must not win
segments.s05 = { status: "completed", packageRunId: "legacy" }; // take-less legacy record
const detail = { packageId: id, title: spec.title, fields: spec.inputs, presentation: spec.presentation,
  steps: [], inputDefaults: Object.fromEntries(spec.inputs.filter(f => f.defaultValue !== undefined).map(f => [f.key, f.defaultValue])) };
const done = Promise.withResolvers(), reads = [], media = [], rejected = [];
const tmp = await mkdtemp(join(tmpdir(), "zane-segment-playback-"));
let browser, server;

// Browser side: real UserPortal, no private browser state and no production address.
async function checkPage() {
  const wait = async (find, label) => {
    const deadline = Date.now() + 6500;
    while (Date.now() < deadline) {
      const value = find(); if (value) return value;
      await new Promise(r => setTimeout(r, 40));
    }
    throw Error("Timed out: " + label + "; " + (document.querySelector(".mtw-result")?.textContent || document.body.textContent.slice(0, 450)));
  };
  const click = async selector => (await wait(() => document.querySelector(selector), selector)).click();
  const seg = k => click('button[data-segment-key="' + k + '"]');
  const play = async expected => {
    const v = await wait(() => {
      const v = document.querySelector(".mtw-result video");
      return v?.controls && v.readyState >= 1 && v.videoWidth === expected ? v : null;
    }, "playable video width " + expected);
    v.muted = true; // scripted playback has no trusted user gesture in headless Chromium
    await v.play();
    await wait(() => v.currentTime > 0, "playhead movement");
    v.pause();
  };
  try {
    await click("button[data-episode-key]");
    if (!location.search) {
      await seg("s01"); await play(48);
      const alt = await wait(() => document.querySelectorAll(".mtw-take-item .mtw-mini-btn")[1], "alternate take");
      alt.click(); await play(64);
    }
    await seg("s02"); await play(80); // same take IDs, different segment; active is not last
    if (!location.search) { location.replace("/?restored=1"); return; }
    await seg("s03");
    await wait(() => document.querySelector('[data-selected-segment="s03"] .mtw-result')?.textContent.includes("记录"), "missing take");
    if (document.querySelector(".mtw-result video")) throw Error("Displayed a different take for an orphan pointer");
    await seg("s04");
    await wait(() => document.querySelector(".mtw-result")?.textContent.includes("读取不到"), "denied output");
    await seg("s05"); await play(96);
    await fetch("/report", { method: "POST", body: JSON.stringify({ ok: true }) });
  } catch (e) { await fetch("/report", { method: "POST", body: JSON.stringify({ error: String(e) }) }); }
}
try {
  const widths = { one: 48, "one-alt": 64, two: 80, legacy: 96 };
  for (const [name, w] of Object.entries(widths)) {
    const p = Bun.spawnSync(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=s=" + w + "x32:r=10:d=1",
      "-c:v", "libvpx", "-an", join(tmp, name + ".webm")]);
    if (p.exitCode !== 0) throw Error(p.stderr.toString());
  }
  const entry = join(tmp, "ui.mjs");
  await Bun.write(entry, "import React from " + JSON.stringify(require.resolve("react")) +
    ";import {createRoot} from " + JSON.stringify(require.resolve("react-dom/client")) +
    ";import Portal from " + JSON.stringify(join(root, "src/features/UserPortal.tsx")) +
    ";createRoot(document.querySelector('#root')).render(React.createElement(Portal,{user:{id:'fixture',role:'user',enabled:true,packageIds:['drama_studio']},entryPackageId:'drama_studio',onLogout(){}}));(" + checkPage.toString() + ")();");
  const build = await Bun.build({ entrypoints: [entry], target: "browser", minify: true, env: "disable",
    define: { "process.env.NODE_ENV": '"production"', "__APP_VERSION__": '"fixture"', "__WORKBENCH_RELEASE__": '"fixture"' } });
  if (!build.success) throw Error(build.logs.map(String).join("\n"));
  const js = build.outputs.find(o => o.path.endsWith(".js")), json = x => Response.json(x);
  server = Bun.serve({ hostname: "127.0.0.1", port: 0, async fetch(req) {
    const path = new URL(req.url).pathname;
    if (path === "/") return new Response("<meta charset=utf-8><div id=root></div><script>onerror=(m)=>fetch('/report',{method:'POST',body:JSON.stringify({error:String(m)})})</script><script type=module src='/app.js'></script>",
      { headers: { "Content-Type": "text/html", "Set-Cookie": "fixture_user=own; Path=/; HttpOnly" } });
    if (path === "/app.js") return new Response(js, { headers: { "Content-Type": "application/javascript" } });
    if (path === "/report") { done.resolve(await req.json()); return json({}); }
    if (!req.headers.get("cookie")?.includes("fixture_user=own")) return new Response(null, { status: 401 });
    if (path === base) return json(detail);
    if (path === base + "/state") return json(state);
    if (path === base + "/prepare") return json({ costPlan: { total: 0 } });
    if (path === "/api/v1/self/credits") return json({ balance: 1, reserved: 0, available: 1, unlimited: false });
    if (path === "/api/v1/self/package-runs") return json({ items: [] });
    const m = /^\/api\/v1\/self\/package-runs\/([^/]+)(?:\/(outputs|media))?$/.exec(path);
    if (m) {
      const [, run, route] = m;
      if (route === "outputs") reads.push(run);
      if (!Object.hasOwn(widths, run)) { rejected.push(run); return new Response(null, { status: 404 }); }
      if (route === "media") { media.push(run); return new Response(Bun.file(join(tmp, run + ".webm")), { headers: { "Content-Type": "video/webm" } }); }
      if (route === "outputs") return json({ items: [{ index: 0, media: [{ url: path.replace(/outputs$/, "media"), kind: "video" }] }] });
      return json({ packageRunId: run, packageId: id, status: "completed", stage: "completed" });
    }
    return new Response(null, { status: 404 });
  }});
  browser = spawn(chrome, ["--headless=new", "--disable-gpu", "--no-first-run", "--disable-extensions", "--disable-sync", "--disable-background-networking",
    "--user-data-dir=" + join(tmp, "profile"), server.url.href], { stdio: "ignore", windowsHide: true });
  const report = await Promise.race([done.promise, new Promise((_, fail) => setTimeout(() => fail(Error("Browser timeout")), 45000).unref())]);
  if (!report.ok) throw Error(report.error);
  if (reads.join(",") !== "one,one-alt,two,two,denied,legacy" || media.join(",") !== "one,one-alt,two,two,legacy" || rejected.join(",") !== "denied")
    throw Error(JSON.stringify({ reads, media, rejected }));
  console.log("PASS: ordinary-user selection, explicit version, adjacent identical take IDs, page reload, orphan, forbidden media, legacy run; exact owner outputs and decoded videos played.");
} finally {
  browser?.kill(); server?.stop(true);
  await rm(tmp, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 }).catch(() => {});
}