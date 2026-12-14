"""AIGC-agent-only MCP companion: local stdio in, authenticated binary upload out."""
from __future__ import annotations

import asyncio
from hashlib import sha256
import json
import os
import re
import sys
from typing import Annotated
from urllib.parse import quote, urlsplit
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .asset_file_source import check_unchanged, drop_root, open_media
from .domains.assets.models import AssetKind, MAX_INLINE_ASSET_BYTES

_ID = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")]
_OWN = "/api/v1/self/assets"
_PROTOCOLS = ("2025-03-26", "2025-06-18", "2025-11-25")
_MAX_FRAME = 64 * 1024
_MAX_REPLY = 2 * 1024 * 1024
_CHUNK = 64 * 1024


class Upload(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    filePath: str = Field(min_length=1, max_length=1024, repr=False,
                          description="本机投递目录内的相对路径或绝对路径，只接受图片、视频、音频")
    createId: _ID | None = Field(None, description="新建时预先保存的唯一 ID，与 assetId + revision 二选一")
    assetId: _ID | None = Field(None, description="续版时的本人素材 ID")
    revision: int | None = Field(None, ge=1)
    kind: AssetKind | None = None
    project: str | None = Field(None, min_length=1, max_length=128)
    name: str | None = Field(None, min_length=1, max_length=160)
    category: str | None = Field(None, max_length=64)
    group: str | None = Field(None, max_length=128)
    description: str | None = Field(None, max_length=2000)
    tags: list[Annotated[str, Field(min_length=1, max_length=128)]] | None = Field(None, max_length=64)

    @model_validator(mode="after")
    def check_target(self):
        creating = bool(self.createId)
        if creating == bool(self.assetId) or creating == bool(self.revision):
            raise ValueError
        key = self.createId or self.assetId
        if (key.endswith(".") or key == "projects"
                or re.fullmatch(r"CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]", key.split(".")[0], re.I)):
            raise ValueError
        fields = (self.name, self.project, self.category, self.group, self.description, *(self.tags or []))
        if any(v and "\0" in v for v in fields) or any(v and not v.strip() for v in (self.name, self.project)):
            raise ValueError
        return self


class Rejected(Exception):
    """Only static, bounded categories leave the adapter."""


def _origin(value):
    parsed = urlsplit(value)
    if (not parsed.hostname or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or parsed.path not in ("", "/")
            or any(ord(c) <= 32 or c in "\\%?#" for c in value)
            or (parsed.scheme != "https" and not (
                parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "::1")))):
        raise ValueError
    if parsed.port == 0:
        raise ValueError
    return value.rstrip("/")


class Companion:
    def __init__(self, env):
        self.handshake = 'new'
        self.root = drop_root(env["ZANE_ASSET_ROOT"])
        self.origin = _origin(env.get("ZANE_ASSET_ORIGIN", "http://127.0.0.1:8799"))
        self.token = env["ZANE_API_TOKEN"]
        self.limit = int(env.get("ZANE_ASSET_MAX_BYTES", MAX_INLINE_ASSET_BYTES))
        self.mode = env.get("ZANE_ASSET_SCOPE", "own")
        if (not 0 < self.limit <= 250 * 1024 * 1024 or self.mode not in ("own", "admin")
                or not re.fullmatch(r"[!-~]{1,4096}", self.token)):
            raise ValueError
        self.tool = "upload_own_asset_file" if self.mode == "own" else "upload_asset_file"
        self.endpoint = (_OWN if self.mode == "own" else "/api/v1/assets") + "/upload"

    async def _request(self, client, method, resource, receipt, **kwargs):
        headers = {"Authorization": "Bearer " + self.token, "Accept-Encoding": "identity",
                   "X-Request-ID": receipt["requestId"], **kwargs.pop("headers", {})}
        async with client.stream(method, self.origin + resource, headers=headers, **kwargs) as response:
            remote = response.headers.get("X-Request-ID")
            if remote and re.fullmatch(r"[a-fA-F0-9-]{32,36}", remote):
                receipt["requestId"] = remote
            status = response.status_code
            if response.headers.get("content-encoding", "identity") != "identity":
                raise ValueError
            data = bytearray()
            async for part in response.aiter_bytes(_CHUNK):
                data.extend(part)
                if len(data) > _MAX_REPLY:
                    raise ValueError
            payload = json.loads(data)
            if status == 200:
                return payload
            code = payload.get("code")
            if status == 404 and method == "GET" and code == "OBJECT_NOT_FOUND":
                return None
            if status in (400, 401, 403, 404, 409, 413, 422, 429):
                known = {"OBJECT_NOT_FOUND", "ADMIN_REQUIRED", "PUBLIC_USER_ONLY", "AUTH_REQUIRED", "ACCOUNT_DISABLED",
                         "UPLOAD_QUOTA_EXCEEDED", "PAYLOAD_TOO_LARGE", "ASSET_REVISION_CONFLICT",
                         "ASSET_ALREADY_EXISTS", "INVALID_ASSET_REQUEST"}
                raise Rejected(code if code in known else "WORKBENCH_REQUEST_REJECTED")
            raise ValueError

    async def upload(self, client, arguments):
        receipt = {"ok": False, "requestId": str(uuid4())}
        failure = "INVALID_LOCAL_ASSET"
        try:
            req = Upload.model_validate(arguments)
            with open_media(self.root, req.filePath, self.limit) as (file, info, filename, media):
                if req.kind not in (None, "other", media):
                    raise ValueError
                key = req.assetId or req.createId
                receipt["assetId"] = key
                failure = "ASSET_CHECK_UNAVAILABLE"
                # Always consult self, even when uploading through the admin route.
                # The server's transactional revision and ownership checks remain authoritative.
                current = await self._request(client, "GET", _OWN + "/" + key, receipt)
                query = req.model_dump(exclude_none=True, exclude={"filePath"})
                if req.assetId:
                    if current is None:
                        raise Rejected("OBJECT_NOT_FOUND")
                    if current["assetId"] != key or current["revision"] != req.revision:
                        raise Rejected("ASSET_REVISION_CONFLICT")
                    for field in ("project", "kind"):
                        if query.get(field, current[field]) != current[field]:
                            raise Rejected("INVALID_ASSET_REQUEST")
                        query[field] = current[field]
                    if current["kind"] not in (media, "other"):
                        raise Rejected("INVALID_ASSET_REQUEST")
                    query.setdefault("name", current["name"])
                elif current is not None:
                    raise Rejected("ASSET_REVISION_CONFLICT")
                else:
                    query.setdefault("kind", media)
                    query.setdefault("name", filename)
                if req.tags is not None:
                    query["tags"] = json.dumps(req.tags, ensure_ascii=False, separators=(",", ":"))
                expected_version = current["currentVersion"] + 1 if current is not None else 1
                failure = "INVALID_LOCAL_ASSET"
                check_unchanged(file, info, recheck_header=filename)
                digest = sha256()

                async def chunks():
                    remaining = info.st_size
                    while remaining:
                        chunk = file.read(min(remaining, _CHUNK))
                        if not chunk:
                            raise ValueError
                        remaining -= len(chunk)
                        digest.update(chunk)
                        if not remaining:
                            check_unchanged(file, info)
                        yield chunk

                failure = "UPLOAD_OUTCOME_UNKNOWN"
                receipt["requestId"] = str(uuid4())
                saved = await self._request(
                    client, "POST", self.endpoint, receipt, params=query, content=chunks(),
                    headers={"Content-Length": str(info.st_size), "Content-Type": "application/octet-stream",
                             "X-File-Name": quote(filename, safe="")},
                )
                version = saved["currentVersion"]
                current_file = next(v for v in saved["versions"] if v["version"] == version)
                if (saved["assetId"] != key or type(version) is not int or version != expected_version
                        or saved["reference"]["assetId"] != key or saved["reference"]["assetVersion"] != version
                        or current_file["sha256"] != digest.hexdigest() or current_file["sizeBytes"] != info.st_size
                        or type(saved["revision"]) is not int or saved["revision"] != (req.revision or 0) + 1):
                    raise ValueError
                receipt.update(ok=True, revision=saved["revision"], sha256=digest.hexdigest(), sizeBytes=info.st_size,
                               reference={"assetId": key, "assetVersion": version})
                return receipt
        except Rejected as error:
            failure = str(error)
        except OverflowError:
            if failure == "INVALID_LOCAL_ASSET":
                failure = "PAYLOAD_TOO_LARGE"
        except Exception:
            # Never render validation input, URLs, filenames, upstream text or authentication headers.
            pass
        return {**receipt, "code": failure, "retryAutomatically": False}

    async def dispatch(self, client, message):
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return _error(None, -32600)
        if "id" not in message:  # notifications cannot dispatch a write
            if (self.handshake == "negotiated" and message.get("method") == "notifications/initialized"
                    and isinstance(message.get("params", {}), dict)):
                self.handshake = "ready"
            return None
        rpc_id = message["id"]
        if type(rpc_id) not in (int, str):
            return _error(None, -32600)
        method, args = message.get("method"), message.get("params", {})
        if not isinstance(args, dict):
            return _error(rpc_id, -32602)
        if method == "initialize":
            protocol = args.get("protocolVersion")
            if (self.handshake != "new" or not isinstance(protocol, str) or not protocol
                    or not isinstance(args.get("capabilities"), dict) or not isinstance(args.get("clientInfo"), dict)):
                return _error(rpc_id, -32602)
            self.handshake = "negotiated"
            result = {"protocolVersion": protocol if protocol in _PROTOCOLS else _PROTOCOLS[-1],
                      "capabilities": {"tools": {"listChanged": False}},
                      "serverInfo": {"name": "zane-local-media", "version": "1"}}
        elif method == "ping":
            result = {}
        elif self.handshake != "ready":
            return _error(rpc_id, -32600)
        elif method == "tools/list":
            result = {"tools": [{"name": self.tool, "inputSchema": Upload.model_json_schema(),
                                 "description": f"从本机专用素材目录上传媒体（最多 {self.limit} 字节）。新建传 createId，续版传 assetId 和 revision。结果未知先查原 ID，禁止自动重发。"}]}
        elif method == "tools/call" and args.get("name") == self.tool:
            data = await self.upload(client, args.get("arguments"))
            result = {"isError": not data["ok"], "structuredContent": data,
                      "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}]}
        else:
            return _error(rpc_id, -32602 if method == "tools/call" else -32601)
        return {"jsonrpc": "2.0", "id": rpc_id, "result": result}


def _error(rpc_id, code):
    return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": code, "message": "Invalid MCP request"}}


async def serve():
    agent = Companion(os.environ)
    stream = sys.stdin.buffer
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=60) as client:
        while line := stream.readline(_MAX_FRAME + 1):
            if len(line) > _MAX_FRAME:
                while line and not line.endswith(b"\n"):
                    line = stream.readline(_MAX_FRAME + 1)
                response = _error(None, -32600)
            else:
                try:
                    response = await agent.dispatch(client, json.loads(line.decode("utf-8")))
                except (ValueError, RecursionError):
                    response = _error(None, -32700)
            if response is not None:
                print(json.dumps(response, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    try:
        asyncio.run(serve())
    except Exception:
        sys.exit("Local media MCP unavailable. Check the agent's local configuration.")
