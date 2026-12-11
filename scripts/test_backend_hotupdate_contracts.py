"""Tests for canonical admin/public contract compatibility during hot updates."""
from __future__ import annotations

from typing import Any
import unittest

from fastapi import FastAPI
from pydantic import BaseModel, create_model

from backend.contracts.registry import OperationRegistry
from backend.hotupdate.contracts import validate_contracts
from backend.hotupdate.snapshot import HotUpdateError


class _Empty(BaseModel):
    pass


class _Value(BaseModel):
    value: str


_SAME_V1 = create_model("SamePayload", value=(str, ...))
_SAME_V2 = create_model("SamePayload", value=(int, ...))


class _LeakyRegistry(OperationRegistry):
    """A broken allowlist that exposes every registered operation publicly."""

    def public_allowed_routes(self) -> set[tuple[str, str]]:
        allowed = super().public_allowed_routes()
        for op in self.operations:
            allowed.add((op.method, op.path))
        return allowed


class _App:
    """A real FastAPI app with a full OperationRegistry, mirroring create_app."""

    def __init__(
        self,
        *,
        public: bool = False,
        operations: list[tuple[str, str, str, str, type[BaseModel], str | None]] | None = None,
        registry_factory: type[OperationRegistry] = OperationRegistry,
    ) -> None:
        self.app = FastAPI(openapi_url=None)
        self.app.state.public_user_only = public
        registry = registry_factory()
        self.app.state.registry = registry
        for op_id, method, path, access, model, mcp_tool in operations or []:
            async def handler() -> Any:
                return None

            registry.operation(
                op_id=op_id,
                method=method,
                path=path,
                access=access,  # type: ignore[arg-type]
                summary=op_id,
                response_model=model,
                mcp_tool=mcp_tool,
            )(handler)
            self.app.add_api_route(
                path,
                handler,
                methods=[method],
                response_model=model,
                operation_id=op_id,
                summary=op_id,
                include_in_schema=True,
            )

    @property
    def state(self) -> Any:
        return self.app.state


def _bundle(
    *,
    admin_ops: list[tuple[str, str, str, str, type[BaseModel], str | None]] | None = None,
    public_ops: list[tuple[str, str, str, str, type[BaseModel], str | None]] | None = None,
    public_registry_factory: type[OperationRegistry] = OperationRegistry,
) -> Any:
    """Two apps sharing a full admin registry; public app mirrors real dual-port setup."""
    operations = admin_ops if admin_ops is not None else []
    bundle = type("Bundle", (), {})()
    bundle.admin_app = _App(public=False, operations=operations).app
    bundle.public_app = _App(
        public=True,
        operations=operations if public_ops is None else public_ops,
        registry_factory=public_registry_factory,
    ).app
    return bundle


_BASE: list[tuple[str, str, str, str, type[BaseModel], str | None]] = [
    ("read", "GET", "/api/read", "authenticated", _Empty, None),
]
_ADMIN_OP: tuple[str, str, str, str, type[BaseModel], str | None] = (
    "list_runs", "GET", "/api/runs", "admin", _Empty, None,
)


class TestBackendHotupdateContracts(unittest.TestCase):
    def test_new_operation_is_allowed(self) -> None:
        current = _bundle(admin_ops=[*_BASE, _ADMIN_OP])
        candidate = _bundle(admin_ops=[
            *_BASE,
            _ADMIN_OP,
            ("new", "GET", "/api/new", "authenticated", _Empty, None),
        ])
        validate_contracts(current, candidate)

    def test_changed_response_schema_is_rejected(self) -> None:
        current = _bundle(admin_ops=_BASE)
        candidate = _bundle(admin_ops=[("read", "GET", "/api/read", "authenticated", _Value, None)])
        with self.assertRaises(HotUpdateError) as ctx:
            validate_contracts(current, candidate)
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_CONTRACT_CHANGED")

    def test_same_named_response_schema_change_is_rejected(self) -> None:
        current = _bundle(admin_ops=_BASE)
        candidate = _bundle(admin_ops=[
            ("read", "GET", "/api/read", "authenticated", _SAME_V2, None),
        ])
        with self.assertRaises(HotUpdateError) as ctx:
            validate_contracts(current, candidate)
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_CONTRACT_CHANGED")

    def test_access_or_mcp_change_is_rejected(self) -> None:
        current = _bundle(admin_ops=[
            ("read", "GET", "/api/read", "authenticated", _Empty, "tool_v1"),
        ])
        candidate = _bundle(admin_ops=[
            ("read", "GET", "/api/read", "admin", _Empty, "tool_v1"),
        ])
        with self.assertRaises(HotUpdateError) as ctx:
            validate_contracts(current, candidate)
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_CONTRACT_CHANGED")

    def test_admin_operation_in_public_registry_is_allowed_when_not_exposed(self) -> None:
        current = _bundle(admin_ops=[*_BASE, _ADMIN_OP])
        candidate = _bundle(admin_ops=[*_BASE, _ADMIN_OP])
        validate_contracts(current, candidate)

    def test_public_admin_operation_is_rejected(self) -> None:
        current = _bundle(admin_ops=[_ADMIN_OP])
        candidate = _bundle(admin_ops=[_ADMIN_OP], public_registry_factory=_LeakyRegistry)
        with self.assertRaises(HotUpdateError) as ctx:
            validate_contracts(current, candidate)
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_CONTRACT_CHANGED")


if __name__ == "__main__":
    unittest.main()
