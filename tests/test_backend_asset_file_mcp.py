"""Local MCP agent boundary. Synthetic files and isolated in-memory / loopback routes only."""
from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.parse import parse_qs, quote, urlsplit

from fastapi import FastAPI
import httpx

from backend.asset_file_mcp import Companion
from backend.contracts.registry import OperationRegistry
from backend.core.errors import install_error_handlers
from backend.core.security import Principal, RequestContext, UploadQuotaLimiter
from backend.domains.assets.repo import MemoryAssetRepo
from backend.domains.assets.routes import register_asset_routes
from backend.domains.assets.service import AssetService

PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic media" * 12000
LEAF = "镜头 01.png"
CREATE = {"filePath": "素材/" + LEAF, "createId": "scene-1", "project": "test", "tags": ["中文", "a,b"]}


def rpc(method, args, seq=1):
    return {"jsonrpc": "2.0", "method": method, "params": args, "id": seq}


class FileAgent(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.temp / "投递 目录"
        self.file = self.root / CREATE["filePath"]
        self.file.parent.mkdir(parents=True)
        self.file.write_bytes(PNG)
        self.config = {"ZANE_API_TOKEN": "fixture-not-a-key", "ZANE_ASSET_ROOT": str(self.root)}
        self.agent = Companion(self.config)
        self.repo = MemoryAssetRepo()
        service = AssetService(self.repo, blob_root=self.temp / "blobs", upload_quota=UploadQuotaLimiter(max_uploads=2))
        registry = OperationRegistry()
        register_asset_routes(registry, service)
        self.actor = Principal("alice", "Alice", "user", True)
        self.requests = []

        async def context(request):
            self.requests.append((request.method, request.url.path, request.headers.get("authorization")))
            return RequestContext("fixture", principal=self.actor, auth_source="bearer")

        app = FastAPI()
        install_error_handlers(app, redact_errors=False)
        registry.mount_fastapi(app, context)
        self.client = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.ASGITransport(app=app)))

    async def test_create_append_cas_quota_and_metadata(self):
        send = lambda req: self.agent.upload(self.client, req)
        created = await send(CREATE)
        self.assertTrue(created["ok"], created)
        self.assertEqual(created["reference"], {"assetId": "scene-1", "assetVersion": 1})
        self.assertEqual(created["sha256"], hashlib.sha256(PNG).hexdigest())
        self.assertEqual((await send(CREATE))["code"], "ASSET_REVISION_CONFLICT")
        append = {"filePath": str(self.file), "assetId": "scene-1", "revision": 1}
        self.assertEqual((await send({**append, "project": "wrong"}))["code"], "INVALID_ASSET_REQUEST")
        self.file.write_bytes(PNG + b"v2")
        second = await send(append)
        self.assertEqual((second["reference"]["assetVersion"], second["revision"]), (2, 2))
        self.assertEqual((await send(append))["code"], "ASSET_REVISION_CONFLICT")
        self.assertEqual((await send({**CREATE, "createId": "next"}))["code"], "UPLOAD_QUOTA_EXCEEDED")
        current = await self.repo.get_asset("scene-1")
        self.assertEqual((current.owner_user_id, current.project, current.kind), ("alice", "test", "image"))
        self.assertEqual((current.metadata["tags"], current.metadata["name"]), (CREATE["tags"], LEAF))
        self.assertEqual((self.temp / "blobs" / current.blob_relpath).read_bytes(), PNG + b"v2")
        self.assertTrue(all(h == "Bearer fixture-not-a-key" for _, _, h in self.requests))

    async def test_admin_scope_is_not_a_role_and_owner_is_server_bound(self):
        admin = Companion({**self.config, "ZANE_ASSET_SCOPE": "admin"})
        self.assertEqual((await admin.upload(self.client, CREATE))["code"], "ADMIN_REQUIRED")
        self.actor = Principal("aaron", "Aaron", "admin", True)
        self.assertTrue((await admin.upload(self.client, CREATE))["ok"])
        self.assertEqual(self.requests[-1][1], "/api/v1/assets/upload")
        self.actor = Principal("bob", "Bob", "user", True)
        other = await self.agent.upload(self.client, {"filePath": CREATE["filePath"], "assetId": "scene-1", "revision": 1})
        self.assertEqual(other["code"], "OBJECT_NOT_FOUND")
        self.assertEqual((await self.repo.get_asset("scene-1")).owner_user_id, "aaron")

    async def test_no_request_for_unsafe_files_or_invalid_target(self):
        (self.temp / "outside.png").write_bytes(PNG)
        (self.root / "empty.png").touch()
        (self.root / "renamed.png").write_bytes(b"not an image")
        (self.root / "hard.png").hardlink_to(self.temp / "outside.png")
        names = ["", ".env", "missing.png", "empty.png", "hard.png", "renamed.png", "../outside.png",
                 str(self.temp / "outside.png"), "https://example.invalid/a.png", r"\\server\share\x.png",
                 r"\\?\C:\x.png", "CON.png", "LPT1.png", "a.png:hidden", "a.png.", "x%2Fout.png",
                 "folder/../file.png", r"c:relative.png", ".hidden.png", "素材/./" + LEAF]
        if os.name != "nt":
            (self.root / "link").symlink_to(self.temp, target_is_directory=True)
            (self.root / "link.png").symlink_to(self.temp / "outside.png")
            os.mkfifo(self.root / "fifo.png")
            names.extend(["link/outside.png", "link.png", "fifo.png"])
        for path in names:
            result = await self.agent.upload(self.client, {**CREATE, "filePath": path})
            self.assertEqual(result["code"], "INVALID_LOCAL_ASSET", path)
            self.assertNotIn("outside", str(result))
        for bad in [{"ownerUserId": "x"}, {"revision": 1}, {"createId": None}, {"contentBase64": "AAAA"},
                    {"createId": "NUL"}, {"assetId": "other"}, {"assetId": "b", "createId": None, "revision": True}]:
            self.assertFalse((await self.agent.upload(self.client, {**CREATE, **bad}))["ok"])
        capped = Companion({**self.config, "ZANE_ASSET_MAX_BYTES": "64"})
        self.assertEqual((await capped.upload(self.client, CREATE))["code"], "PAYLOAD_TOO_LARGE")
        self.assertEqual(self.requests, [])

    async def test_refuse_unsafe_config_and_never_follow_redirects_or_replay(self):
        for origin in ("http://example.invalid", "http://127.0.0.1@outside", "file:///a", "https://host/elsewhere"):
            with self.assertRaises(ValueError):
                Companion({**self.config, "ZANE_ASSET_ORIGIN": origin})
        for value in ("0", str(251 * 1024 * 1024)):
            with self.assertRaises(ValueError):
                Companion({**self.config, "ZANE_ASSET_MAX_BYTES": value})

        async def intercept(req):
            self.requests.append(req.method)
            if req.method == "GET":
                return httpx.Response(404, json={"code": "OBJECT_NOT_FOUND"})
            return httpx.Response(307, headers={"Location": "https://other.invalid"},
                                  json={"error": "secret", "path": str(self.file)})

        async with httpx.AsyncClient(transport=httpx.MockTransport(intercept)) as client:
            outcome = await self.agent.upload(client, CREATE)
        self.assertEqual(self.requests, ["GET", "POST"])
        self.assertEqual(outcome["code"], "UPLOAD_OUTCOME_UNKNOWN")
        self.assertFalse(outcome["retryAutomatically"])
        self.assertNotIn("secret", str(outcome))
        self.assertNotIn(LEAF, str(outcome))

    async def test_unexpected_version_is_unknown_not_a_receipt(self):
        async def conflict(request):
            self.requests.append(request.method)
            if request.method == "GET":
                return httpx.Response(404, json={"code": "OBJECT_NOT_FOUND"})
            return httpx.Response(200, json={
                "assetId": "scene-1", "revision": 1, "currentVersion": 2,
                "reference": {"assetId": "scene-1", "assetVersion": 2},
                "versions": [{"version": 2, "sha256": hashlib.sha256(PNG).hexdigest(), "sizeBytes": len(PNG)}],
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(conflict)) as client:
            outcome = await self.agent.upload(client, CREATE)
        self.assertEqual(self.requests, ["GET", "POST"])
        self.assertEqual(outcome["code"], "UPLOAD_OUTCOME_UNKNOWN")
        self.assertFalse(outcome["retryAutomatically"])
        self.assertNotIn("reference", outcome)

    async def test_no_call_until_initialized_and_no_cross_scope(self):
        call = rpc("tools/call", {"name": self.agent.tool, "arguments": CREATE})
        dispatch = self.agent.dispatch
        self.assertIn("error", await dispatch(self.client, rpc("initialize", {})))
        self.assertIn("error", await dispatch(self.client, call))
        await dispatch(self.client, rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                                       "clientInfo": {"name": "fixture", "version": "1"}}))
        self.assertIn("error", await dispatch(self.client, call))
        await dispatch(self.client, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        wrong = rpc("tools/call", {"name": "upload_asset_file", "arguments": CREATE})
        self.assertIn("error", await dispatch(self.client, wrong))
        self.assertEqual(self.requests, [])

    async def test_file_changed_during_preflight_is_not_sent(self):
        async def replacement(request):
            self.requests.append(request.method)
            self.file.write_bytes(b"x" * len(PNG))  # Windows' open handle also denies writes.
            return httpx.Response(404, json={"code": "OBJECT_NOT_FOUND"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(replacement)) as client:
            self.assertFalse((await self.agent.upload(client, CREATE))["ok"])
        self.assertEqual(self.requests, ["GET"])

    async def test_directory_link_both_as_root_and_under_root_is_refused(self):
        outside = self.temp / "outside"
        outside.mkdir()
        (outside / LEAF).write_bytes(PNG)
        link = self.root / "portal"
        if os.name == "nt":
            subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", "portal", r"..\outside"],
                           cwd=self.root, check=True, capture_output=True)
            self.addCleanup(link.rmdir)
        else:
            link.symlink_to(outside, target_is_directory=True)
        for root, path in ((link, LEAF), (self.root, "portal/" + LEAF)):
            agent = Companion({**self.config, "ZANE_ASSET_ROOT": str(root)})
            self.assertFalse((await agent.upload(self.client, {**CREATE, "filePath": path}))["ok"])
        self.assertEqual(self.requests, [])

    def test_real_stdio_initialize_list_and_binary_call(self):
        requests = []

        class Sink(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self, status, payload):
                self.send_response(status)
                self.send_header("X-Request-ID", "12345678-abcd-abcd-abcd-123456789012")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())

            def do_GET(self):
                self.respond(404, {"code": "OBJECT_NOT_FOUND"})

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                requests.append((self.path, self.headers, body))
                self.respond(200, {"assetId": "scene-1", "currentVersion": 1, "revision": 1,
                                   "reference": {"assetId": "scene-1", "assetVersion": 1},
                                   "versions": [{"version": 1, "sha256": hashlib.sha256(body).hexdigest(),
                                                 "sizeBytes": len(body)}]})

        tool = {"name": "upload_own_asset_file", "arguments": CREATE}
        frames = [rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                      "clientInfo": {"name": "local-test", "version": "1"}}),
                  {"jsonrpc": "2.0", "method": "notifications/initialized"},
                  rpc("tools/list", {}, 2), {"jsonrpc": "2.0", "method": "tools/call", "params": tool},
                  rpc("tools/call", tool, 3)]
        with HTTPServer(("127.0.0.1", 0), Sink) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                env = {k: v for k, v in os.environ.items() if k.upper() in
                       ("PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "LANG", "PYTHONNOUSERSITE")}
                env.update(self.config, ZANE_ASSET_ORIGIN=f"http://127.0.0.1:{server.server_port}")
                run = subprocess.run([sys.executable, "-B", "-m", "backend.asset_file_mcp"],
                                     input=b"".join(json.dumps(frame).encode() + b"\n" for frame in frames),
                                     env=env, capture_output=True, timeout=25, check=True)
            finally:
                server.shutdown()
                thread.join(5)
        init, tools, result = [json.loads(line) for line in run.stdout.splitlines()]
        self.assertEqual(init["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(tools["result"]["tools"][0]["name"], tool["name"])
        self.assertNotIn("contentBase64", str(tools))
        self.assertFalse(result["result"]["isError"], result)
        self.assertEqual(result["result"]["structuredContent"]["requestId"], "12345678-abcd-abcd-abcd-123456789012")
        self.assertNotIn(b"fixture-not-a-key", run.stdout + run.stderr)
        self.assertEqual(len(requests), 1)
        path, headers, body = requests[0]
        self.assertEqual(urlsplit(path).path, "/api/v1/self/assets/upload")
        self.assertNotIn("filePath", parse_qs(urlsplit(path).query))
        self.assertNotIn("Transfer-Encoding", headers)
        self.assertEqual(headers["X-File-Name"], quote(LEAF))
        self.assertEqual(body, PNG)
