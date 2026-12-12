"""M5 tests: frontend-server decoupling, live Bun source-direct serving, and headless browser E2E."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from urllib import error as urllib_error
from urllib import request as urllib_request

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.core.config import BackendSettings
from backend.domains.auth.repo import MemoryAuthRepo
from backend.domains.auth.service import AuthService
from backend.domains.credits.models import CreateRedeemBatchRequest
from backend.domains.credits.repo import MemoryCreditRepo
from backend.domains.credits.service import CreditService


def _resolve_bun() -> Path:
    candidates = [
        os.environ.get("ZANE_SOURCE_BUN", "").strip(),
        shutil.which("bun") or "",
        str(Path.home() / ".bun" / "bin" / ("bun.exe" if os.name == "nt" else "bun")),
    ]
    for raw in candidates:
        if raw and Path(raw).is_file():
            return Path(raw)
    raise AssertionError("Bun executable not found for M5 source-direct tests")


def _resolve_browser() -> Path:
    candidates = [
        os.environ.get("ZANE_SOURCE_BROWSER", "").strip(),
        shutil.which("msedge") or "",
        shutil.which("chrome") or "",
        shutil.which("chromium") or "",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ]
    for raw in candidates:
        if raw and Path(raw).is_file():
            return Path(raw)
    raise AssertionError("Headless Edge/Chrome executable not found for M5 browser E2E test")


def _http_get(url: str) -> tuple[int, dict[str, str], bytes]:
    req = urllib_request.Request(url, method="GET")
    try:
        with urllib_request.urlopen(req, timeout=10) as resp:
            headers = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.status), headers, resp.read()
    except urllib_error.HTTPError as exc:
        headers = {k.lower(): v for k, v in exc.headers.items()}
        return int(exc.code), headers, exc.read()


def _http_post_json(url: str, payload: dict[str, object]) -> tuple[int, dict[str, str], dict[str, object]]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib_request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib_request.urlopen(req, timeout=10) as resp:
            headers = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.status), headers, json.loads(resp.read().decode("utf-8"))
    except urllib_error.HTTPError as exc:
        headers = {k.lower(): v for k, v in exc.headers.items()}
        return int(exc.code), headers, json.loads(exc.read().decode("utf-8"))


def _start_launcher(bun_path: Path, data_dir: Path) -> tuple[subprocess.Popen[str], int]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("PG", "ZANE_QWEN_", "ZANE_SOURCE_SMOKE_", "ZANE_ADMIN_", "HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"))
    }
    env["ZANE_SOURCE_BUN"] = str(bun_path)
    env["PYTHONUTF8"] = "1"
    proc = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(ROOT / "scripts" / "start.py"),
            "--backend-v2-preview",
            "--with-frontend",
            "--data-dir",
            str(data_dir),
            "--control-stdin",
        ],
        cwd=str(ROOT),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    assert proc.stdout is not None
    listening: dict[str, object] | None = None
    for _ in range(40):
        line = proc.stdout.readline()
        if not line:
            break
        line = line.strip()
        if not line.startswith("{"):
            continue
        payload = json.loads(line)
        if payload.get("event") == "backend-v2-listening":
            listening = payload
            break
    if listening is None:
        stderr_out = proc.stderr.read() if proc.stderr else ""
        proc.kill()
        raise AssertionError(f"start.py failed to emit backend-v2-listening; stderr={stderr_out}")
    assert listening.get("frontendReady") is True, listening
    return proc, int(listening["port"])


def _stop_launcher(proc: subprocess.Popen[str]) -> None:
    try:
        if proc.stdin and not proc.stdin.closed:
            proc.stdin.write("stop\n")
            proc.stdin.flush()
        rc = proc.wait(timeout=15)
        stderr_tail = proc.stderr.read() if proc.stderr else ""
        assert rc == 0, f"expected clean exit code 0, got {rc}; stderr={stderr_tail}"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe is not None and not pipe.closed:
                pipe.close()


class TestM5FrontendSourceDirect(unittest.TestCase):
    def test_static_src_server_decoupling_and_single_http_client(self) -> None:
        src_root = ROOT / "src"
        non_test_files = [
            p
            for p in src_root.rglob("*")
            if p.is_file() and p.suffix in (".ts", ".tsx") and not p.name.endswith(".test.ts") and not p.name.endswith(".test.tsx")
        ]
        self.assertGreater(len(non_test_files), 20)

        server_import_hits: list[str] = []
        zod_import_hits: list[str] = []
        raw_fetch_hits: list[str] = []
        server_re = re.compile(r"""(?:from\s+["'][^"']*server/|import\s*\(\s*["'][^"']*server/)""")
        zod_re = re.compile(r"""(?:from\s+["']zod["']|require\s*\(\s*["']zod["']\s*\))""")

        for path in non_test_files:
            rel = path.relative_to(ROOT).as_posix()
            text = path.read_text(encoding="utf-8")
            if server_re.search(text):
                server_import_hits.append(rel)
            if zod_re.search(text):
                zod_import_hits.append(rel)
            if rel != "src/lib/httpClient.ts" and "fetch(" in text:
                raw_fetch_hits.append(rel)

        self.assertEqual(server_import_hits, [], f"Non-test src files still reference server/: {server_import_hits}")
        self.assertEqual(zod_import_hits, [], f"Non-test src files import runtime zod: {zod_import_hits}")
        self.assertEqual(raw_fetch_hits, [], f"Non-test src files bypass httpClient with raw fetch(): {raw_fetch_hits}")

    def test_auth_setup_public_port_guard_and_cdk_login_user_projection(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zane-m5-auth-") as tmp:
            settings = BackendSettings(
                host="127.0.0.1",
                port=0,
                source_root=ROOT,
                data_dir=Path(tmp),
                release_id="m5-test",
                bun_executable=str(_resolve_bun()),
            )
            auth_repo = MemoryAuthRepo()
            credit_repo = MemoryCreditRepo()
            auth_svc = AuthService(auth_repo)
            credit_svc = CreditService(credit_repo, identity_hook=auth_svc)
            auth_svc.bind_credits(credit_svc)

            # Public port rejects /api/auth/setup cleanly
            public_app = create_app(settings, auth_service=auth_svc, credit_service=credit_svc, public_user_only=True)
            with TestClient(public_app) as pub_client:
                resp = pub_client.post(
                    "/api/auth/setup",
                    json={"username": "admin1", "displayName": "Admin One", "password": "StrongPassword123!"},
                )
                self.assertEqual(resp.status_code, 404)
                self.assertEqual(resp.json()["code"], "PUBLIC_ENDPOINT_UNAVAILABLE")

            # Private port allows initial setup once and blocks duplicate 409, and CDK login includes user projection
            priv_app = create_app(settings, auth_service=auth_svc, credit_service=credit_svc, public_user_only=False)
            with TestClient(priv_app) as client:
                setup_resp = client.post(
                    "/api/auth/setup",
                    json={"username": "admin1", "displayName": "Admin One", "password": "StrongPassword123!"},
                )
                self.assertEqual(setup_resp.status_code, 200, setup_resp.text)
                self.assertEqual(setup_resp.json()["user"]["username"], "admin1")
                self.assertEqual(setup_resp.json()["user"]["role"], "admin")
                self.assertIn("zane_v2_session", client.cookies)

                dup_resp = client.post(
                    "/api/auth/setup",
                    json={"username": "admin2", "displayName": "Admin Two", "password": "StrongPassword123!"},
                )
                self.assertEqual(dup_resp.status_code, 409)
                self.assertEqual(dup_resp.json()["code"], "ALREADY_INITIALIZED")

                batch_resp = client.post(
                    "/api/v1/redeem-batches",
                    json=CreateRedeemBatchRequest(
                        batchId="m5-batch-1",
                        name="M5 Test Batch",
                        count=1,
                        faceValue=10.0,
                    ).model_dump(),
                )
                self.assertEqual(batch_resp.status_code, 200, batch_resp.text)
                plain_code = batch_resp.json()["codes"][0]

            with TestClient(public_app) as pub_client:
                cdk_resp = pub_client.post("/api/auth/cdk/login", json={"code": plain_code, "displayName": "CDK Tester"})
                self.assertEqual(cdk_resp.status_code, 200, cdk_resp.text)
                payload = cdk_resp.json()
                self.assertIsInstance(payload.get("user"), dict)
                self.assertEqual(payload["user"]["id"], payload["userId"])
                self.assertEqual(payload["user"]["role"], "user")
                self.assertEqual(payload["user"]["displayName"], "CDK Tester")

    def test_live_bun_source_direct_full_site_headers_and_no_build_artifacts(self) -> None:
        bun_path = _resolve_bun()
        for build_dir in ("dist", "dist-server", ".vite"):
            self.assertFalse((ROOT / build_dir).exists(), f"Pre-existing build dir found before test: {build_dir}")

        with tempfile.TemporaryDirectory(prefix="zane-m5-live-http-") as tmp:
            proc, port = _start_launcher(bun_path, Path(tmp))
            try:
                base = f"http://127.0.0.1:{port}"
                st, hdrs, status_body = _http_get(f"{base}/api/auth/status")
                self.assertEqual(st, 200)
                status_json = json.loads(status_body.decode("utf-8"))
                self.assertEqual(status_json, {"initialized": False, "entryMode": "full", "selfSignup": False})

                asset_urls: set[str] = set()
                for route in ("/", "/app", "/admin"):
                    code, r_hdrs, body = _http_get(f"{base}{route}")
                    self.assertEqual(code, 200, f"Route {route} failed with HTTP {code}")
                    html = body.decode("utf-8")
                    self.assertIn("text/html", r_hdrs.get("content-type", ""))
                    self.assertIn("content-security-policy", r_hdrs)
                    self.assertEqual(r_hdrs.get("x-content-type-options"), "nosniff")
                    self.assertNotIn("/@vite/client", html)
                    self.assertNotIn("sourceMappingURL", html)
                    found = re.findall(r"""(?:src|href)=["'](/assets/[^"']+\.(?:js|css))["']""", html)
                    self.assertGreaterEqual(len(found), 2, f"Expected JS+CSS asset links in {route}: {html[:400]}")
                    asset_urls.update(found)

                self.assertTrue(any(u.endswith(".js") for u in asset_urls))
                self.assertTrue(any(u.endswith(".css") for u in asset_urls))
                for asset in sorted(asset_urls):
                    a_code, a_hdrs, a_body = _http_get(f"{base}{asset}")
                    self.assertEqual(a_code, 200, f"Missing asset {asset}")
                    self.assertGreater(len(a_body), 50)
                    self.assertNotIn(b"sourceMappingURL", a_body)
                    map_code, _, _ = _http_get(f"{base}{asset}.map")
                    self.assertEqual(map_code, 404, f"Unexpected sourcemap exposed at {asset}.map")

                # Verify initial admin setup HTTP path directly too
                s_code, s_hdrs, s_json = _http_post_json(
                    f"{base}/api/auth/setup",
                    {"username": "livehttpadmin", "displayName": "HTTP Admin", "password": "HttpPassword123!"},
                )
                self.assertEqual(s_code, 200, s_json)
                self.assertEqual(s_json["user"]["username"], "livehttpadmin")  # type: ignore[index]
                self.assertIn("zane_v2_session=", s_hdrs.get("set-cookie", ""))
            finally:
                _stop_launcher(proc)

        for build_dir in ("dist", "dist-server", ".vite"):
            self.assertFalse((ROOT / build_dir).exists(), f"Source-direct launcher left build dir: {build_dir}")

    def test_real_browser_cdp_full_site_e2e(self) -> None:
        bun_path = _resolve_bun()
        browser_path = _resolve_browser()
        node_path = shutil.which("node") or "node"

        cdp_driver = r"""
import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

const [browserExe, baseUrl, profileDir] = process.argv.slice(2);

function sleep(ms) { return new Promise((r) => setTimeout(r, ms)); }

async function waitForDevToolsPort(dir) {
  const file = path.join(dir, "DevToolsActivePort");
  for (let i = 0; i < 100; i += 1) {
    if (fs.existsSync(file)) {
      const lines = fs.readFileSync(file, "utf8").trim().split(/\r?\n/);
      if (lines.length >= 2 && Number(lines[0]) > 0) {
        return { port: Number(lines[0]), browserWsPath: lines[1].trim() };
      }
    }
    await sleep(100);
  }
  throw new Error("Timed out waiting for DevToolsActivePort");
}

class CdpSession {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl);
    this.nextId = 1;
    this.pending = new Map();
    this.events = [];
    this.ws.addEventListener("message", (ev) => {
      const msg = JSON.parse(String(ev.data));
      if (msg.id) {
        const entry = this.pending.get(msg.id);
        if (entry) {
          this.pending.delete(msg.id);
          if (msg.error) entry.reject(new Error(`${entry.method}: ${JSON.stringify(msg.error)}`));
          else entry.resolve(msg.result);
        }
      } else if (msg.method) {
        this.events.push(msg);
      }
    });
  }
  async connect() {
    await new Promise((resolve, reject) => {
      this.ws.addEventListener("open", resolve, { once: true });
      this.ws.addEventListener("error", (e) => reject(new Error(`WS error: ${e?.message || e}`)), { once: true });
    });
  }
  send(method, params = {}) {
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject, method });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  async evalAsync(expr) {
    const res = await this.send("Runtime.evaluate", {
      expression: `(async () => { ${expr} })()`,
      awaitPromise: true,
      returnByValue: true,
    });
    if (res.exceptionDetails) {
      throw new Error(`Runtime exception: ${JSON.stringify(res.exceptionDetails)}`);
    }
    return res.result?.value;
  }
  close() {
    try { this.ws.close(); } catch {}
  }
}

async function waitUntil(session, jsPredicateExpr, label, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const val = await session.evalAsync(`return (${jsPredicateExpr});`);
    if (val) return val;
    await sleep(100);
  }
  const diag = await session.evalAsync(`return { url: location.href, h1: document.querySelector("h1")?.textContent || "", bodyText: (document.body?.innerText || "").slice(0, 300) };`);
  throw new Error(`Timeout waiting for ${label}: ${JSON.stringify(diag)}`);
}

// Edge/Chrome on Windows may relaunch itself and let the spawned stub exit immediately,
// so killing the spawned PID does not stop the real browser. Close through DevTools instead.
async function closeBrowser(port) {
  if (!port) return;
  try {
    const version = await (await fetch(`http://127.0.0.1:${port}/json/version`)).json();
    if (!version.webSocketDebuggerUrl) return;
    const ws = new WebSocket(version.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => {
      ws.addEventListener("open", resolve, { once: true });
      ws.addEventListener("error", reject, { once: true });
    });
    const closed = new Promise((resolve) => ws.addEventListener("close", resolve, { once: true }));
    ws.send(JSON.stringify({ id: 1, method: "Browser.close", params: {} }));
    await Promise.race([closed, sleep(5000)]);
  } catch {
    // Browser may already be gone; the bounded profile release wait is the source of truth.
  }
}

async function waitForProfileRelease(dir, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    try {
      fs.rmSync(dir, { recursive: true, force: true, maxRetries: 0 });
      return;
    } catch (err) {
      if (Date.now() >= deadline) {
        throw new Error(`Browser profile still locked after ${timeoutMs}ms: ${err?.message || err}`);
      }
      await sleep(100);
    }
  }
}

const proc = spawn(browserExe, [
  "--headless=new",
  "--remote-debugging-port=0",
  "--remote-debugging-address=127.0.0.1",
  `--user-data-dir=${profileDir}`,
  "--no-first-run",
  "--no-default-browser-check",
  "--disable-gpu",
  "--no-proxy-server",
  "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
  "about:blank",
], { stdio: "ignore" });

let session;
let devtoolsPort;
try {
  const { port } = await waitForDevToolsPort(profileDir);
  devtoolsPort = port;
  const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  const pageTarget = targets.find((t) => t.type === "page");
  if (!pageTarget?.webSocketDebuggerUrl) throw new Error("No page target found");

  session = new CdpSession(pageTarget.webSocketDebuggerUrl);
  await session.connect();
  await session.send("Page.enable");
  await session.send("Runtime.enable");
  await session.send("Network.enable");

  // 1. Cold load /
  await session.send("Page.navigate", { url: `${baseUrl}/` });
  await waitUntil(session, `document.querySelector("h1")?.textContent === "初始化管理员" && document.styleSheets.length > 0`, "initial setup page");

  // 2. Fill setup form via React-compatible setter and submit
  await session.evalAsync(`
    const inputs = Array.from(document.querySelectorAll("input.svc-input"));
    if (inputs.length < 3) throw new Error("Expected 3 setup inputs, got " + inputs.length);
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
    const vals = ["m5admin", "M5 Admin", "AdminPass123!"];
    inputs.forEach((el, idx) => {
      setter.call(el, vals[idx]);
      el.dispatchEvent(new Event("input", { bubbles: true }));
    });
    const btn = document.querySelector("button.svc-cta");
    if (!btn) throw new Error("Missing submit button");
    btn.click();
    return true;
  `);

  // 3. Transition to /admin & initialize workspace via UI
  await waitUntil(session, `location.pathname === "/admin" && document.querySelector("h1")?.textContent === "管理配置尚未初始化"`, "missing workspace bootstrap");
  const initClicked = await session.evalAsync(`
    const btn = Array.from(document.querySelectorAll("button.button-dark")).find((b) => (b.textContent || "").includes("初始化场景目录"));
    if (btn) { btn.click(); return true; }
    return false;
  `);
  if (!initClicked) throw new Error("Expected workspace initialize button on empty backend-v2");
  await waitUntil(session, `location.pathname === "/admin" && Array.from(document.querySelectorAll("button.button-outline")).some((b) => (b.textContent || "").includes("退出 M5 Admin"))`, "initialized admin shell");

  // Check /api/v1/capabilities is readable from authenticated admin browser session
  const capCount = await session.evalAsync(`
    const res = await fetch("/api/v1/capabilities", { credentials: "same-origin" });
    if (!res.ok) throw new Error("capabilities failed: " + res.status);
    const data = await res.json();
    return Array.isArray(data.capabilities) ? data.capabilities.length : -1;
  `);
  if (capCount !== 7) throw new Error("Expected 7 capabilities, got " + capCount);

  // 4. Warm reload /admin preserves session
  await session.send("Page.reload", { ignoreCache: true });
  await waitUntil(session, `location.pathname === "/admin" && Array.from(document.querySelectorAll("button.button-outline")).some((b) => (b.textContent || "").includes("退出 M5 Admin"))`, "reloaded authenticated admin shell");

  // 5. Submit run -> waiting review -> approve -> completed
  const runOutcome = await session.evalAsync(`
    const runId = crypto.randomUUID();
    const submitRes = await fetch("/api/v1/runs", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        runId,
        projectKey: "default",
        sceneId: "m5-browser-scene",
        workflow: { steps: [{ id: "step-review", kind: "review", reviewId: "rev-browser-1" }] },
        inputValues: {}
      })
    });
    if (!submitRes.ok) throw new Error("submit run failed: " + submitRes.status + " " + await submitRes.text());

    let detail = await submitRes.json();
    const waitDeadline = Date.now() + 10000;
    while (detail.status !== "waiting" && Date.now() < waitDeadline) {
      await new Promise((r) => setTimeout(r, 80));
      detail = await (await fetch("/api/v1/runs/" + runId, { credentials: "same-origin" })).json();
    }
    if (detail.status !== "waiting" || detail.reviewId !== "rev-browser-1") {
      throw new Error("Expected waiting review state, got " + JSON.stringify(detail));
    }

    const revRes = await fetch("/api/v1/runs/" + runId + "/review", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reviewId: "rev-browser-1", action: "approve", note: "browser-e2e" })
    });
    if (!revRes.ok) throw new Error("review failed: " + revRes.status + " " + await revRes.text());

    let finalDetail = await revRes.json();
    const doneDeadline = Date.now() + 10000;
    while (finalDetail.status !== "completed" && Date.now() < doneDeadline) {
      await new Promise((r) => setTimeout(r, 80));
      finalDetail = await (await fetch("/api/v1/runs/" + runId, { credentials: "same-origin" })).json();
    }
    if (finalDetail.status !== "completed") {
      throw new Error("Expected completed run, got " + JSON.stringify(finalDetail));
    }
    return { runId, status: finalDetail.status };
  `);

  // 6. Click logout in UI and confirm login gate + 401
  await session.evalAsync(`
    const outBtn = Array.from(document.querySelectorAll("button.button-outline")).find((b) => (b.textContent || "").includes("退出 M5 Admin"));
    if (!outBtn) throw new Error("Missing logout button");
    outBtn.click();
    return true;
  `);
  await waitUntil(session, `document.querySelector("h1")?.textContent === "登录"`, "login screen after logout");

  const accountStatus = await session.evalAsync(`
    const res = await fetch("/api/v1/self/account", { credentials: "same-origin" });
    return res.status;
  `);
  if (accountStatus !== 401) throw new Error("Expected 401 after logout, got " + accountStatus);

  // Verify browser telemetry invariants
  const exceptions = session.events.filter((e) => e.method === "Runtime.exceptionThrown");
  if (exceptions.length > 0) {
    throw new Error("Browser Runtime.exceptionThrown: " + JSON.stringify(exceptions));
  }
  const externalResponses = session.events
    .filter((e) => e.method === "Network.responseReceived")
    .map((e) => e.params?.response?.url || "")
    .filter((u) => u.startsWith("http") && !u.startsWith(baseUrl + "/") && u !== baseUrl);
  if (externalResponses.length > 0) {
    throw new Error("External network response succeeded: " + JSON.stringify(externalResponses));
  }
  const unexpectedExternalReqs = session.events
    .filter((e) => e.method === "Network.requestWillBeSent")
    .map((e) => e.params?.request?.url || "")
    .filter((u) => u.startsWith("http") && !u.startsWith(baseUrl + "/") && u !== baseUrl && !u.startsWith("https://fonts.googleapis.com/"));
  if (unexpectedExternalReqs.length > 0) {
    throw new Error("Unexpected external network request detected: " + JSON.stringify(unexpectedExternalReqs));
  }
  const failedAssets = session.events
    .filter((e) => e.method === "Network.responseReceived")
    .map((e) => ({ url: e.params?.response?.url || "", status: e.params?.response?.status || 0 }))
    .filter((r) => r.url.includes("/assets/") && r.status >= 400);
  if (failedAssets.length > 0) {
    throw new Error("Failed asset responses: " + JSON.stringify(failedAssets));
  }

  console.log(JSON.stringify({ ok: true, initClicked, capCount, runOutcome, accountStatus }));
} finally {
  session?.close();
  await closeBrowser(devtoolsPort);
  try { proc.kill("SIGKILL"); } catch {}
  await waitForProfileRelease(profileDir);
}
"""

        with tempfile.TemporaryDirectory(prefix="zane-m5-browser-e2e-") as tmp:
            tmp_path = Path(tmp)
            data_dir = tmp_path / "data"
            data_dir.mkdir()
            profile_dir = tmp_path / "browser-profile"
            profile_dir.mkdir()
            driver_path = tmp_path / "cdp_driver.mjs"
            driver_path.write_text(cdp_driver, encoding="utf-8")

            proc, port = _start_launcher(bun_path, data_dir)
            try:
                base_url = f"http://127.0.0.1:{port}"
                result = subprocess.run(
                    [node_path, str(driver_path), str(browser_path), base_url, str(profile_dir)],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=60,
                )
                self.assertEqual(
                    result.returncode,
                    0,
                    f"Headless browser E2E failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}",
                )
                summary = json.loads(result.stdout.strip().splitlines()[-1])
                self.assertTrue(summary.get("ok"), summary)
                self.assertEqual(summary.get("capCount"), 7)
                self.assertEqual(summary.get("accountStatus"), 401)
            finally:
                _stop_launcher(proc)

        for build_dir in ("dist", "dist-server", ".vite"):
            self.assertFalse((ROOT / build_dir).exists(), f"Browser E2E left build dir: {build_dir}")


if __name__ == "__main__":
    unittest.main()
