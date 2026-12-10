"""Single-source @operation decorator and registry driving HTTP, public allowlists, OpenAPI, and MCP."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import inspect
from typing import Any, Literal

from fastapi import Depends, FastAPI, Request
from pydantic import BaseModel

from backend.core.errors import ApiError, request_id_from
from backend.core.security import RequestContext, validate_actor_header

AccessLevel = Literal["public", "authenticated", "admin"]
IdempotencyKind = Literal["none", "client_id", "revision_cas"]


@dataclass(frozen=True, slots=True)
class OperationSpec:
    """Single canonical definition for one backend operation."""

    op_id: str
    method: str
    path: str
    access: AccessLevel
    summary: str
    response_model: type[BaseModel]
    handler: Callable[..., Awaitable[Any]]
    request_model: type[BaseModel] | None = None
    mcp_tool: str | None = None
    idempotency: IdempotencyKind = "none"
    tags: tuple[str, ...] = ()


async def enforce_access(op: OperationSpec, ctx: RequestContext) -> None:
    """Enforce role, public-port boundary, and X-Zane-Actor consistency before running a handler."""
    if ctx.public_user_only:
        if op.access == "admin":
            raise ApiError(404, "PUBLIC_ENDPOINT_UNAVAILABLE", "公共入口不提供此接口")
        if ctx.principal is not None and ctx.principal.role == "admin":
            raise ApiError(403, "PUBLIC_USER_ONLY", "公共用户入口禁止使用管理员凭证")

    if op.access in ("authenticated", "admin"):
        if ctx.principal is None:
            raise ApiError(401, "AUTH_REQUIRED", "请先登录或提供有效凭证")
        if not ctx.principal.enabled:
            raise ApiError(401, "ACCOUNT_DISABLED", "账号已停用")
        if op.access == "admin" and ctx.principal.role != "admin":
            raise ApiError(403, "ADMIN_REQUIRED", "需要管理员权限")

    validate_actor_header(ctx.actor_header, ctx.principal)


class OperationRegistry:
    """Central registry preventing duplicate route/operation/MCP declarations."""

    def __init__(self) -> None:
        self._ops: list[OperationSpec] = []
        self._by_id: dict[str, OperationSpec] = {}
        self._by_mcp: dict[str, OperationSpec] = {}
        self._by_route: dict[tuple[str, str], OperationSpec] = {}

    @property
    def operations(self) -> tuple[OperationSpec, ...]:
        return tuple(self._ops)

    def get_by_id(self, op_id: str) -> OperationSpec | None:
        return self._by_id.get(op_id)

    def get_by_mcp(self, tool_name: str) -> OperationSpec | None:
        return self._by_mcp.get(tool_name)

    def operation(
        self,
        *,
        op_id: str,
        method: str,
        path: str,
        access: AccessLevel,
        summary: str,
        response_model: type[BaseModel],
        request_model: type[BaseModel] | None = None,
        mcp_tool: str | None = None,
        idempotency: IdempotencyKind = "none",
        tags: tuple[str, ...] = (),
    ) -> Callable[[Callable[..., Awaitable[Any]]], Callable[..., Awaitable[Any]]]:
        """Register an async operation handler as the single source of HTTP + OpenAPI + MCP."""
        normalized_method = method.upper()
        if not path.startswith("/"):
            raise ValueError(f"Operation path must start with '/': {path}")
        if op_id in self._by_id:
            raise ValueError(f"Duplicate op_id: {op_id}")
        route_key = (normalized_method, path)
        if route_key in self._by_route:
            raise ValueError(f"Duplicate HTTP route: {normalized_method} {path}")
        if mcp_tool is not None and mcp_tool in self._by_mcp:
            raise ValueError(f"Duplicate mcp_tool: {mcp_tool}")

        def decorator(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
            if not inspect.iscoroutinefunction(fn):
                raise TypeError(f"Operation handler {op_id} must be async")
            spec = OperationSpec(
                op_id=op_id,
                method=normalized_method,
                path=path,
                access=access,
                summary=summary,
                response_model=response_model,
                handler=fn,
                request_model=request_model,
                mcp_tool=mcp_tool,
                idempotency=idempotency,
                tags=tags,
            )
            self._ops.append(spec)
            self._by_id[op_id] = spec
            self._by_route[route_key] = spec
            if mcp_tool is not None:
                self._by_mcp[mcp_tool] = spec
            return fn

        return decorator

    def public_allowed_routes(self) -> set[tuple[str, str]]:
        """Derive the fail-closed public listener allowlist directly from registered metadata."""
        return {
            (op.method, op.path)
            for op in self._ops
            if op.access in ("public", "authenticated")
        }

    def mcp_tool_definitions(self, *, public_user_only: bool = False) -> list[dict[str, Any]]:
        """Generate MCP tool descriptors and JSON Schemas from registered Pydantic models."""
        tools: list[dict[str, Any]] = []
        for op in self._ops:
            if op.mcp_tool is None:
                continue
            if public_user_only and op.access == "admin":
                continue
            schema = (
                op.request_model.model_json_schema()
                if op.request_model is not None
                else {"type": "object", "properties": {}, "additionalProperties": False}
            )
            tools.append(
                {
                    "name": op.mcp_tool,
                    "description": op.summary,
                    "inputSchema": schema,
                    "annotations": {
                        "readOnlyHint": op.method in ("GET", "HEAD"),
                        "idempotentHint": op.idempotency != "none" or op.method in ("GET", "HEAD", "PUT", "DELETE"),
                    },
                }
            )
        return tools

    def mount_fastapi(
        self,
        app: FastAPI,
        resolve_context: Callable[[Request], Awaitable[RequestContext]],
    ) -> None:
        """Bind all registered operations to FastAPI routes with unified access & schema validation."""
        for op in self._ops:
            self._mount_single(app, op, resolve_context)

    def _mount_single(
        self,
        app: FastAPI,
        op: OperationSpec,
        resolve_context: Callable[[Request], Awaitable[RequestContext]],
    ) -> None:
        async def _context_dep(request: Request) -> RequestContext:
            request_id_from(request)
            ctx = await resolve_context(request)
            await enforce_access(op, ctx)
            return ctx

        if op.request_model is not None:
            req_model = op.request_model

            async def endpoint_with_body(
                body,
                ctx: RequestContext = Depends(_context_dep),
            ):
                return await op.handler(ctx, body)

            # Resolve annotations eagerly so `from __future__ import annotations` never leaves a local ForwardRef.
            endpoint_with_body.__annotations__ = {
                "body": req_model,
                "ctx": RequestContext,
                "return": Any,
            }
            endpoint = endpoint_with_body
        else:

            async def endpoint_no_body(
                ctx: RequestContext = Depends(_context_dep),
            ):
                return await op.handler(ctx)

            endpoint_no_body.__annotations__ = {
                "ctx": RequestContext,
                "return": Any,
            }
            endpoint = endpoint_no_body

        endpoint.__name__ = f"op_{op.op_id}"
        app.add_api_route(
            op.path,
            endpoint,
            methods=[op.method],
            response_model=op.response_model,
            operation_id=op.op_id,
            summary=op.summary,
            tags=list(op.tags) if op.tags else None,
        )
