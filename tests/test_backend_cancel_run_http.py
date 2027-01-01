"""Regression tests for HTTP empty-body handling on cancel_run and all-default request models."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.contracts.registry import OperationRegistry
from backend.core.errors import install_error_handlers
from backend.core.security import Principal, RequestContext
from backend.domains.runs.models import CancelRunRequest, RunDetailResponse


class _RequiredPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1)


class _OkResponse(BaseModel):
    ok: bool = True


def _fake_run_detail(run_id: str) -> RunDetailResponse:
    return RunDetailResponse(
        runId=run_id,
        projectKey="default",
        sceneId="demo",
        workflowName="demo",
        status="cancelling",
        stepCount=1,
        outputCount=0,
        maxReservedCreditsUnits=0,
        settledCreditsUnits=0,
        revision=2,
        createdAt="2027-01-01T00:00:00Z",
        updatedAt="2027-01-01T00:00:01Z",
    )


class CancelRunHttpBodyTest(unittest.TestCase):
    def _build_client(self) -> tuple[TestClient, list[tuple[str, str, str | None]]]:
        calls: list[tuple[str, str, str | None]] = []
        registry = OperationRegistry()

        @registry.operation(
            op_id="cancel_run",
            method="POST",
            path="/api/v1/runs/{run_id}/cancel",
            access="admin",
            summary="取消运行",
            request_model=CancelRunRequest,
            response_model=RunDetailResponse,
            tags=("runs",),
        )
        async def cancel_run(ctx: RequestContext, body: CancelRunRequest) -> RunDetailResponse:
            run_id = ctx.path_params["run_id"]
            calls.append(("admin", run_id, body.reason))
            return _fake_run_detail(run_id)

        @registry.operation(
            op_id="cancel_own_run",
            method="POST",
            path="/api/v1/self/runs/{run_id}/cancel",
            access="authenticated",
            summary="取消自己的运行",
            request_model=CancelRunRequest,
            response_model=RunDetailResponse,
            tags=("runs",),
        )
        async def cancel_own_run(ctx: RequestContext, body: CancelRunRequest) -> RunDetailResponse:
            run_id = ctx.path_params["run_id"]
            calls.append(("self", run_id, body.reason))
            return _fake_run_detail(run_id)
        @registry.operation(
            op_id="require_body_op",
            method="POST",
            path="/api/v1/test/require-body",
            access="admin",
            summary="必填请求体测试",
            request_model=_RequiredPayload,
            response_model=_OkResponse,
            tags=("test",),
        )
        async def require_body_op(_ctx: RequestContext, _body: _RequiredPayload) -> _OkResponse:
            return _OkResponse(ok=True)
        app = FastAPI()
        install_error_handlers(app, redact_errors=False)

        async def _resolve_ctx(request):
            return RequestContext(
                request_id="req-test",
                method=request.method,
                principal=Principal(
                    user_id="admin-1",
                    username="admin",
                    role="admin",
                    enabled=True,
                ),
                path_params=dict(request.path_params),
                query_params=tuple(request.query_params.multi_items()),
            )

        registry.mount_fastapi(app, _resolve_ctx)
        return TestClient(app), calls

    def test_cancel_run_accepts_empty_body_and_json_body(self) -> None:
        client, calls = self._build_client()

        resp_empty = client.post("/api/v1/runs/run-1/cancel")
        self.assertEqual(resp_empty.status_code, 200, resp_empty.text)
        self.assertEqual(resp_empty.json()["status"], "cancelling")

        resp_json_empty = client.post("/api/v1/runs/run-2/cancel", json={})
        self.assertEqual(resp_json_empty.status_code, 200, resp_json_empty.text)

        resp_reason = client.post("/api/v1/runs/run-3/cancel", json={"reason": "admin_cancelled"})
        self.assertEqual(resp_reason.status_code, 200, resp_reason.text)

        resp_self_empty = client.post("/api/v1/self/runs/run-4/cancel")
        self.assertEqual(resp_self_empty.status_code, 200, resp_self_empty.text)

        self.assertEqual(
            calls,
            [
                ("admin", "run-1", "cancelled_by_user"),
                ("admin", "run-2", "cancelled_by_user"),
                ("admin", "run-3", "admin_cancelled"),
                ("self", "run-4", "cancelled_by_user"),
            ],
        )

    def test_cancel_run_still_rejects_invalid_payloads_and_required_body_stays_required(self) -> None:
        client, _calls = self._build_client()

        resp_blank_reason = client.post("/api/v1/runs/run-1/cancel", json={"reason": ""})
        self.assertEqual(resp_blank_reason.status_code, 400)
        self.assertEqual(resp_blank_reason.json()["code"], "INVALID_REQUEST")

        resp_extra_field = client.post("/api/v1/runs/run-1/cancel", json={"unexpected": True})
        self.assertEqual(resp_extra_field.status_code, 400)
        self.assertEqual(resp_extra_field.json()["code"], "INVALID_REQUEST")

        resp_missing_required = client.post("/api/v1/test/require-body")
        self.assertEqual(resp_missing_required.status_code, 400)
        self.assertEqual(resp_missing_required.json()["code"], "INVALID_REQUEST")


if __name__ == "__main__":
    unittest.main()
