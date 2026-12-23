"""Stable control app; the launcher must bind its listener to 127.0.0.1."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
import json
from pathlib import Path
import secrets
from typing import Any
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from backend.core.errors import ApiError
from backend.hotupdate.host import RuntimeHost
from backend.hotupdate.snapshot import HotUpdateError


class _UpdateRequest(BaseModel):
    model_config = ConfigDict(strict=True)

    snapshot_path: str = Field(alias="snapshotPath")
    release_id: str = Field(alias="releaseId")
    expected_sha: str = Field(alias="expectedSha")
    validate_only: bool = Field(default=False, alias="validateOnly")


class _RollbackRequest(BaseModel):
    model_config = ConfigDict(strict=True)

    generation_id: str = Field(alias="generationId")


class _AdmissionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: UUID = Field(alias="operationId")
    expected_epoch: int = Field(alias="expectedEpoch", strict=True, ge=0, le=(1 << 63) - 1)


def create_control_app(host: RuntimeHost, *, token: str) -> FastAPI:
    """Expose host operations behind an exact, constant-time Bearer token check."""
    if not token:
        raise ValueError("control token must not be empty")
    expected_authorization = f"Bearer {token}".encode("utf-8")
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)

    @app.middleware("http")
    async def authorize(
        request: Request, call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        authorization = request.headers.getlist("authorization")
        if len(authorization) != 1 or not secrets.compare_digest(
            authorization[0].encode("utf-8"), expected_authorization,
        ):
            return JSONResponse(status_code=401, content={"detail": "HOT_UPDATE_UNAUTHORIZED"})
        return await call_next(request)

    @app.exception_handler(HotUpdateError)
    async def hot_update_error(_request: Request, exc: HotUpdateError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": {
            "code": exc.code, "message": exc.message, "stage": exc.stage,
        }})

    @app.get("/status")
    async def status() -> dict[str, Any]:
        return host.status()

    @app.post("/update")
    async def update(body: _UpdateRequest) -> dict[str, Any]:
        return await host.hot_update(
            Path(body.snapshot_path), release_id=body.release_id,
            expected_sha=body.expected_sha, validate_only=body.validate_only,
        )

    @app.post("/rollback")
    async def rollback(body: _RollbackRequest) -> dict[str, Any]:
        return await host.rollback(body.generation_id)

    admission = getattr(host, "admission_gate", None)
    if admission is not None:
        @app.exception_handler(ApiError)
        async def admission_error(_request: Request, exc: ApiError) -> JSONResponse:
            return JSONResponse(status_code=exc.status_code, content={"detail": {
                "code": exc.code, "message": exc.message, "stage": "admission",
            }})

        @app.get("/admission/status")
        async def admission_status() -> dict[str, Any]:
            return await admission.status()

        @app.post("/admission/drain")
        async def admission_drain(body: _AdmissionRequest) -> dict[str, Any]:
            return await admission.begin(body.operation_id, body.expected_epoch)

        @app.post("/admission/seal")
        async def admission_seal(body: _AdmissionRequest) -> dict[str, Any]:
            return await admission.seal(body.operation_id, body.expected_epoch, workers=host.admission_worker_count)

        @app.post("/admission/reopen")
        async def admission_reopen(body: _AdmissionRequest) -> dict[str, Any]:
            return await admission.reopen(body.operation_id, body.expected_epoch)

    return app


def write_control_file(data_dir: Path, *, port: int, token: str) -> Path:
    """Reject writes into this checkout, then persist discovery data only.

    BackendSettings validates the caller-configured source_root; this check is
    independent and uses the installed module's checkout as the boundary.
    Resolve destinations before creating directories to catch source-tree links.
    """
    source_root = Path(__file__).resolve().parents[2]
    data_root = data_dir.resolve()
    path = data_root / "runtime" / "control.json"
    if any(candidate.is_relative_to(source_root) for candidate in (
        data_root, path.parent.resolve(), path.resolve(),
    )):
        raise ValueError("control data must reside outside source_root")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"port": port, "token": token}), encoding="utf-8")
    return path
