"""Compatibility gates for admin/public API contracts across generations."""
from __future__ import annotations

import json
from typing import Any

from backend.hotupdate.snapshot import HotUpdateError

_AUDIENCES = (("admin_app", "admin"), ("public_app", "user-only"))


class _OpenAPIApp:
    def __init__(self, app: Any, audience: str) -> None:
        self._app = app
        self._audience = audience

    def openapi(self) -> dict[str, Any]:
        from backend.contracts.openapi import export_openapi

        return export_openapi(self._app, self._app.state.registry, audience=self._audience)  # type: ignore[arg-type]


def _canonical(value: Any) -> str:
    from fastapi.encoders import jsonable_encoder

    return json.dumps(jsonable_encoder(value), sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _contract(bundle: Any, attribute: str) -> dict[tuple[str, str, str], str]:
    app = getattr(bundle, attribute)
    document = _OpenAPIApp(app, "admin" if attribute == "admin_app" else "user-only").openapi()
    paths = document.get("paths", {})
    operations: dict[tuple[str, str, str], str] = {}
    for path, methods in paths.items():
        for method, fragment in methods.items():
            if method.lower() not in ("get", "post", "put", "patch", "delete", "head", "options"):
                continue
            op_id = str(fragment.get("operationId", ""))
            operations[(method.upper(), path, op_id)] = _canonical(fragment)
    return operations


def validate_contracts(current: Any, candidate: Any) -> None:
    """Reject removal or mutation of existing operations in either audience."""
    for attribute, _audience in _AUDIENCES:
        candidate_app = getattr(candidate, attribute)
        registry = candidate_app.state.registry
        allowed = registry.public_allowed_routes()
        for operation in registry.operations:
            if getattr(candidate_app.state, "public_user_only", False) and operation.access == "admin":
                raise HotUpdateError(
                    code="HOT_UPDATE_CONTRACT_CHANGED",
                    message=f"public app exposes admin operation: {operation.op_id}",
                    stage="contracts",
                )
            if (operation.method, operation.path) not in allowed:
                raise HotUpdateError(
                    code="HOT_UPDATE_CONTRACT_CHANGED",
                    message=f"public app operation is not allowed: {operation.op_id}",
                    stage="contracts",
                )

        current_ops = _contract(current, attribute)
        candidate_ops = _contract(candidate, attribute)
        for key, value in current_ops.items():
            if key not in candidate_ops or candidate_ops[key] != value:
                raise HotUpdateError(
                    code="HOT_UPDATE_CONTRACT_CHANGED",
                    message=f"operation contract changed: {key[1]} {key[0]} {key[2]}",
                    stage="contracts",
                )
