"""Tests for canonical admin/public contract compatibility during hot updates."""
from __future__ import annotations

from typing import Any
import unittest

from fastapi import FastAPI
from pydantic import BaseModel

from backend.contracts.openapi import export_openapi
from backend.contracts.registry import OperationRegistry
from backend.hotupdate.contracts import validate_contracts
from backend.hotupdate.snapshot import HotUpdateError


class _Empty(BaseModel):
    pass


class _Value(BaseModel):
    value: str


class _App:
    """A real FastAPI app with a canonical OperationRegistry, mirroring create_app."""

    def __init__(
        self,
        *,
        public: bool = False,
        operations: list[tuple[str, str, str, str, type[BaseModel]]] | None = None,
    ) -> None:
        self.app = FastAPI(openapi_url=None)
        self.app.state.public_user_only = public
        registry = OperationRegistry()
        self.app.state.registry = registry
        for op_id, method, path, access, response_model in operations or []:
            async def handler() -> Any:
                return None

            registry.operation(
                op_id=op_id,
                method=method,
                path=path,
                access=access,  # type: ignore[arg-type]
                summary=op_id,
                response_model=response_model,
            )(handler)
            self.app.add_api_route(
                path,
                handler,
                methods=[method],
                response_model=response_model,
                operation_id=op_id,
                summary=op_id,
                include_in_schema=True,
            )

    @property
    def state(self) -> Any:
        return self.app.state

    def openapi(self) -> dict[str, Any]:
        return export_openapi(self.app, self.app.state.registry, audience="user-only" if self.state.public_user_only else "admin")


class _Bundle:
    def __init__(
        self,
        *,
        public: bool = False,
        operations: list[tuple[str, str, str, str, type[BaseModel]]] | None = None,
    ) -> None:
        app = _App(public=public, operations=operations)
        self.admin_app = app
        self.public_app = app


_BASE = [("read", "GET", "/api/read", "authenticated", _Empty)]


class TestBackendHotupdateContracts(unittest.TestCase):
    def test_new_operation_is_allowed(self) -> None:
        current = _Bundle()
        candidate = _Bundle(operations=[
            *_BASE,
            ("new", "GET", "/api/new", "authenticated", _Empty),
        ])
        validate_contracts(current, candidate)  # type: ignore[arg-type]

    def test_changed_response_schema_is_rejected(self) -> None:
        current = _Bundle(operations=_BASE)
        candidate = _Bundle(operations=[("read", "GET", "/api/read", "authenticated", _Value)])
        with self.assertRaises(HotUpdateError) as ctx:
            validate_contracts(current, candidate)  # type: ignore[arg-type]
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_CONTRACT_CHANGED")

    def test_public_admin_operation_is_rejected(self) -> None:
        current = _Bundle(public=True)
        candidate = _Bundle(public=True, operations=[
            ("admin_only", "GET", "/api/admin", "admin", _Empty),
        ])
        with self.assertRaises(HotUpdateError) as ctx:
            validate_contracts(current, candidate)  # type: ignore[arg-type]
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_CONTRACT_CHANGED")


if __name__ == "__main__":
    unittest.main()
