"""Stable ASGI routing that pins each invocation to one runtime generation."""
from __future__ import annotations

from typing import Any, Literal

from backend.hotupdate.host import RuntimeHost


class GenerationRouter:
    """Route one listener audience without owning generation lifecycles."""

    def __init__(self, host: RuntimeHost, *, audience: Literal["admin", "public"]) -> None:
        if audience not in ("admin", "public"):
            raise ValueError(f"invalid hot-update router audience: {audience!r}")
        self._host = host
        self._audience = audience

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return

        # No await between capturing the generation and registering this invocation.
        gen = self._host.current
        app = gen.admin_app if self._audience == "admin" else gen.public_app
        gen.active_requests += 1
        try:
            await app(scope, receive, send)
        finally:
            gen.active_requests -= 1
