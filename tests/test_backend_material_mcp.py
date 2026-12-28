"""In-process HTTP/MCP round trips; no production data, ports or credentials."""
from __future__ import annotations

import base64
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
import httpx

from backend.contracts.mcp import create_mcp_router
from backend.contracts.registry import OperationRegistry
from backend.core.errors import install_error_handlers
from backend.core.security import Principal, RequestContext, UploadQuotaLimiter
from backend.domains.assets.repo import MemoryAssetRepo
from backend.domains.assets.routes import register_asset_routes
from backend.domains.assets.service import AssetService


def encoded(content: bytes) -> str:
    return base64.b64encode(content).decode("ascii")


FILE = {"fileName": "clip.wav", "contentBase64": encoded(b"sample-1")}
CREATE = {**FILE, "createId": "clip-1", "kind": "audio", "name": "配音", "tags": ["voice"]}


class MaterialMcpTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.registry = OperationRegistry()
        self.principal = Principal("a", "Alice", "admin", True)
        self.public = False
        self.quota = UploadQuotaLimiter(max_bytes=12)
        service = AssetService(MemoryAssetRepo(), blob_root=self.root, upload_quota=self.quota)
        register_asset_routes(self.registry, service)

        async def resolve(_request):
            return RequestContext("test", public_user_only=self.public, principal=self.principal)

        app = FastAPI()
        install_error_handlers(app, redact_errors=False)
        self.registry.mount_fastapi(app, resolve)
        app.include_router(create_mcp_router(self.registry, resolve, release_id="test"))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ))

    async def rpc(self, method, **params):
        response = await self.client.post(
            "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        )
        self.assertEqual(response.status_code, 200)
        return response.json()["result"]

    async def call(self, name, arguments, error=None):
        result = await self.rpc("tools/call", name=name, arguments=arguments)
        payload = result["structuredContent"]
        self.assertEqual(result["isError"], error is not None, payload.get("error"))
        if error:
            self.assertEqual(payload["error"]["code"], error)
            if arguments.get("contentBase64"):
                self.assertNotIn(arguments["contentBase64"], str(result))
            return
        return payload["data"]

    async def test_create_reconcile_append_and_http_parity(self):
        tools = {t["name"]: t for t in (await self.rpc("tools/list"))["tools"]}
        for name in ("upload_asset", "upload_own_asset"):
            schema = tools[name]["inputSchema"]
            self.assertFalse(tools[name]["annotations"]["readOnlyHint"])
            self.assertFalse(schema["additionalProperties"])
            self.assertIn("contentBase64", schema["required"])
            self.assertIn("maxLength", schema["properties"]["contentBase64"])
        first = await self.call("upload_asset", CREATE)
        self.assertEqual(first["ownerUserId"], "a")
        self.assertEqual(first["reference"]["assetVersion"], 1)
        self.assertEqual(first["versions"][0]["sha256"], hashlib.sha256(b"sample-1").hexdigest())
        self.assertEqual((await self.client.get(first["previewUrl"])).content, b"sample-1")
        self.assertEqual((await self.call("list_assets", {}))["items"][0]["assetId"], "clip-1")
        await self.call("upload_asset", CREATE, "ASSET_REVISION_CONFLICT")
        self.assertEqual(await self.call("get_asset", {"asset_id": "clip-1"}), first)
        append = {**FILE, "contentBase64": encoded(b"sample-2"), "assetId": "clip-1", "revision": 1}
        second = await self.call("upload_asset", append)
        self.assertEqual((second["revision"], second["currentVersion"]), (2, 2))
        self.assertEqual((second["name"], second["tags"]), ("配音", ["voice"]))
        await self.call("upload_asset", append, "ASSET_REVISION_CONFLICT")
        await self.call("upload_asset", {**append, "assetId": "absent"}, "OBJECT_NOT_FOUND")
        self.assertEqual((await self.client.get("/api/v1/assets/clip-1")).json(), second)
        self.assertEqual((await self.client.get(first["previewUrl"])).content, b"sample-1")
        self.assertEqual((await self.client.get(second["previewUrl"])).content, b"sample-2")
        self.assertEqual(len([p for p in self.root.rglob("*") if p.is_file()]), 2)

    async def test_own_access_quota_and_raw_compatibility(self):
        self.principal = Principal("b", "Bob", "user", True)
        await self.call("upload_asset", CREATE, "ADMIN_REQUIRED")
        self.public = True
        names = {t["name"] for t in (await self.rpc("tools/list"))["tools"]}
        self.assertIn("upload_own_asset", names)
        self.assertNotIn("upload_asset", names)
        await self.call("upload_asset", CREATE, "TOOL_UNAVAILABLE")
        own = await self.call("upload_own_asset", CREATE)
        self.assertEqual(own["ownerUserId"], "b")
        self.assertEqual(await self.call("get_own_asset", {"asset_id": "clip-1"}), own)
        self.assertEqual((await self.call("list_own_assets", {}))["total"], 1)
        raw = await self.client.post("/api/v1/self/assets/upload?createId=raw",
                                     headers={"X-File-Name": "a.txt"}, content=b"1234")
        self.assertEqual(raw.status_code, 200)
        self.assertEqual(raw.json()["ownerUserId"], "b")
        await self.call("upload_own_asset", {**CREATE, "createId": "quota"}, "UPLOAD_QUOTA_EXCEEDED")
        self.principal = Principal("c", "Carol", "user", True)
        self.assertEqual((await self.call("list_own_assets", {}))["total"], 0)
        await self.call("upload_own_asset", {**FILE, "assetId": "clip-1", "revision": 1}, "OBJECT_NOT_FOUND")
        await self.call("upload_own_asset", CREATE, "ASSET_ALREADY_EXISTS")
        await self.call("get_own_asset", {"asset_id": "clip-1"}, "OBJECT_NOT_FOUND")
        self.assertEqual(len([p for p in self.root.rglob("*") if p.is_file()]), 2)

    async def test_own_retry_reconciles_before_spending_quota(self):
        self.principal = Principal("b", "Bob", "user", True)
        self.public = True
        first = await self.call("upload_own_asset", CREATE)
        await self.call("upload_own_asset", CREATE, "ASSET_REVISION_CONFLICT")
        recovered = await self.call("get_own_asset", {"asset_id": "clip-1"})
        self.assertEqual(recovered, first)
        self.assertEqual((await self.call("list_own_assets", {}))["total"], 1)
        self.assertEqual(recovered["versionCount"], 1)
        self.assertEqual((await self.client.get(recovered["previewUrl"])).content, b"sample-1")
        # Exactly 12 bytes of quota: 8 initial, 2 appended, 2 new. No failed retry can spend it.
        append = {**FILE, "assetId": "clip-1", "revision": 1, "contentBase64": encoded(b"v2")}
        await self.call("upload_own_asset", append)
        await self.call("upload_own_asset", append, "ASSET_REVISION_CONFLICT")
        last = {**CREATE, "createId": "clip-2", "contentBase64": encoded(b"v1")}
        await self.call("upload_own_asset", last)
        await self.call("upload_own_asset", {**last, "createId": "over"}, "UPLOAD_QUOTA_EXCEEDED")

    async def test_unicode_file_keeps_extension_mime_and_own_versions(self):
        self.principal = Principal("b", "Bob", "user", True)
        self.public = True
        first = await self.call("upload_own_asset", {
            "createId": "local", "kind": "image", "fileName": "风景.png", "contentBase64": encoded(b"png"),
        })
        self.assertEqual(first["name"], "风景.png")
        self.assertEqual(first["versions"][0]["mimeType"], "image/png")
        self.assertTrue(first["versions"][0]["filename"].endswith(".png"))
        second = await self.call("upload_own_asset", {
            "assetId": "local", "revision": 1, "fileName": "风景二.png", "contentBase64": encoded(b"png-v2"),
        })
        self.assertEqual(second["reference"]["assetVersion"], 2)
        self.assertEqual(second["name"], first["name"])

    async def test_unauthenticated_or_disabled_never_writes(self):
        for principal in (None, Principal("a", "Alice", "admin", False)):
            self.principal = principal
            result = await self.client.post("/mcp", json={
                "jsonrpc": "2.0", "id": 9, "method": "tools/call",
                "params": {"name": "upload_asset", "arguments": CREATE},
            })
            self.assertEqual(result.status_code, 401)
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_invalid_inputs_no_write_or_payload_echo(self):
        for args in (
            FILE, {**FILE, "assetId": "id"}, {**FILE, "assetId": "id", "revision": True},
            {**CREATE, "revision": 1}, {**CREATE, "assetId": "id"}, {**CREATE, "createId": " "},
            {**CREATE, "filePath": "C:/x"}, {**CREATE, "url": "https://example.org"},
            {**CREATE, "createId": "CON.txt"}, {**CREATE, "createId": "ab."},
            {**CREATE, "tags": ["\0"]}, {**CREATE, "description": "a\0b"},
            {**CREATE, "ownerUserId": "other"}, {**CREATE, "fileName": "../x"},
            {**CREATE, "contentBase64": ""}, {**CREATE, "contentBase64": "Zm9v$$$"},
            {**CREATE, "contentBase64": "data:image/png;base64,YQ=="},
            {**CREATE, "contentBase64": "YR=="},
        ):
            await self.call("upload_asset", args, "INVALID_REQUEST")
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_encoded_and_decoded_limits(self):
        limit = 8 * 1024 * 1024
        for size in (limit + 1, limit + 2):
            await self.call("upload_asset", {**CREATE, "contentBase64": encoded(bytes(size))}, "INVALID_REQUEST")
        self.assertEqual(list(self.root.iterdir()), [])
        exact = await self.call("upload_asset", {**CREATE, "contentBase64": encoded(bytes(limit))})
        self.assertEqual(exact["versions"][0]["sizeBytes"], limit)

    async def test_reject_stream_before_json_even_without_content_length(self):
        async def chunks():
            yield b"[" * 7
            yield b"[" * 7
            self.fail("must stop reading on overflow")

        with patch("backend.contracts.mcp.MAX_MCP_BODY_BYTES", 10):
            for content in (b"{" * 11, chunks()):
                response = await self.client.post("/mcp", content=content)
                self.assertEqual(response.status_code, 413)
                self.assertEqual(response.json()["code"], "PAYLOAD_TOO_LARGE")
