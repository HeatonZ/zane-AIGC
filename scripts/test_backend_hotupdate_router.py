"""Tests for GenerationRouter audience isolation, generation pinning, and draining."""
from __future__ import annotations

import asyncio
from contextlib import suppress
from pathlib import Path
import tempfile
from typing import Any
import unittest

from backend.hotupdate.host import GenerationBundle, RuntimeHost
from backend.hotupdate.router import GenerationRouter


class _GateApp:
    """Emit a streaming body, then hold the ASGI invocation open until released."""

    def __init__(self, body: bytes, gate: asyncio.Event | None = None) -> None:
        self.body = body
        self.gate = gate or asyncio.Event()
        if gate is None:
            self.gate.set()
        self.started = asyncio.Event()
        self.calls = 0

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        self.calls += 1
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": self.body, "more_body": True})
        self.started.set()
        await self.gate.wait()
        await send({"type": "http.response.body", "body": b"", "more_body": False})


async def _invoke(app: Any) -> bytes:
    messages: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        messages.append(message)

    await app({"type": "http", "asgi": {"version": "3.0"}}, receive, send)
    return b"".join(
        message.get("body", b"") for message in messages
        if message["type"] == "http.response.body"
    )


async def _cancel_request(task: asyncio.Task[Any]) -> None:
    if not task.done():
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


class GenerationRouterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(
            prefix="hotupdate-router-", dir=Path(__file__).resolve().parent,
        )
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.host = RuntimeHost(
            settings=None, db=None, run_store=None, scheduler=None, cancel_registry=None,
        )

    def _bundle(self, name: str, *, admin: Any, public: Any) -> GenerationBundle:
        return GenerationBundle(
            generation_id=name, release_id=name, source_sha=name,
            snapshot_root=self.root / name,
            admin_app=admin, public_app=public, executor=None,
        )

    def _start_request(self, router: GenerationRouter) -> asyncio.Task[bytes]:
        task = asyncio.create_task(_invoke(router))
        self.addAsyncCleanup(_cancel_request, task)
        return task

    async def test_router_uses_admin_app_for_admin_audience(self) -> None:
        admin = _GateApp(b"admin")
        public = _GateApp(b"public")
        generation = self._bundle("gen_admin", admin=admin, public=public)
        self.host._current = generation
        router = GenerationRouter(self.host, audience="admin")
        self.assertEqual(await _invoke(router), b"admin")
        self.assertEqual(admin.calls, 1)
        self.assertEqual(public.calls, 0)
        self.assertEqual(generation.active_requests, 0)

    async def test_router_uses_public_app_for_public_audience(self) -> None:
        admin = _GateApp(b"admin")
        public = _GateApp(b"public")
        generation = self._bundle("gen_public", admin=admin, public=public)
        self.host._current = generation
        router = GenerationRouter(self.host, audience="public")
        self.assertEqual(await _invoke(router), b"public")
        self.assertEqual(admin.calls, 0)
        self.assertEqual(public.calls, 1)
        self.assertEqual(generation.active_requests, 0)

    async def test_in_flight_request_finishes_on_old_generation_after_switch(self) -> None:
        for audience in ("admin", "public"):
            with self.subTest(audience=audience):
                gate = asyncio.Event()
                app = _GateApp(b"A", gate)
                other_app = _GateApp(b"wrong audience")
                old = self._bundle(
                    "gen_old", admin=app if audience == "admin" else other_app,
                    public=app if audience == "public" else other_app,
                )
                new = self._bundle("gen_new", admin=_GateApp(b"B"), public=_GateApp(b"B"))
                self.host._current = old
                router = GenerationRouter(self.host, audience=audience)
                pending = self._start_request(router)
                await asyncio.wait_for(app.started.wait(), timeout=2)
                self.assertEqual(old.active_requests, 1)
                self.host._current = new
                self.assertFalse(pending.done())
                self.assertEqual(old.active_requests, 1)
                self.assertEqual(new.active_requests, 0)
                gate.set()
                self.assertEqual(await asyncio.wait_for(pending, timeout=2), b"A")
                self.assertEqual(old.active_requests, 0)
                self.assertEqual(new.active_requests, 0)
                self.assertEqual(other_app.calls, 0)

    async def test_new_request_uses_new_generation(self) -> None:
        gate = asyncio.Event()
        app = _GateApp(b"A", gate)
        old = self._bundle("gen_old", admin=_GateApp(b"old admin"), public=app)
        new = self._bundle("gen_new", admin=_GateApp(b"new admin"), public=_GateApp(b"B"))
        self.host._current = old
        router = GenerationRouter(self.host, audience="public")
        pending = self._start_request(router)
        await asyncio.wait_for(app.started.wait(), timeout=2)
        self.host._current = new
        self.assertEqual(await _invoke(router), b"B")
        self.assertEqual(old.active_requests, 1)
        self.assertEqual(new.active_requests, 0)
        gate.set()
        self.assertEqual(await asyncio.wait_for(pending, timeout=2), b"A")
        self.assertEqual(old.active_requests, 0)

    async def test_router_lifespan_is_noop(self) -> None:
        admin = _GateApp(b"admin")
        public = _GateApp(b"public")
        generation = self._bundle("gen_lifespan", admin=admin, public=public)
        for audience in ("admin", "public"):
            for started in (False, True):
                with self.subTest(audience=audience, host_started=started):
                    self.host._current = generation if started else None
                    router = GenerationRouter(self.host, audience=audience)
                    incoming: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
                    events: list[dict[str, Any]] = []
                    startup_complete = asyncio.Event()

                    async def send(message: dict[str, Any]) -> None:
                        events.append(message)
                        if message["type"] == "lifespan.startup.complete":
                            startup_complete.set()

                    incoming.put_nowait({"type": "lifespan.startup"})
                    task = asyncio.create_task(router(
                        {"type": "lifespan", "asgi": {"version": "3.0"}}, incoming.get, send,
                    ))
                    self.addAsyncCleanup(_cancel_request, task)
                    await asyncio.wait_for(startup_complete.wait(), timeout=2)
                    self.assertFalse(task.done())
                    self.assertEqual(events, [{"type": "lifespan.startup.complete"}])
                    incoming.put_nowait({"type": "lifespan.shutdown"})
                    await asyncio.wait_for(task, timeout=2)
                    self.assertEqual(events, [
                        {"type": "lifespan.startup.complete"},
                        {"type": "lifespan.shutdown.complete"},
                    ])
                    self.assertEqual(admin.calls, 0)
                    self.assertEqual(public.calls, 0)
                    self.assertEqual(generation.active_requests, 0)

    async def test_router_rejects_invalid_audience(self) -> None:
        generation = self._bundle(
            "gen_invalid", admin=_GateApp(b"admin"), public=_GateApp(b"public"),
        )
        self.host._current = generation
        for invalid in ("superadmin", "", "ADMIN", None, 4):
            with self.subTest(audience=invalid):
                with self.assertRaises(ValueError):
                    GenerationRouter(self.host, audience=invalid)
        self.assertEqual(generation.active_requests, 0)

    async def test_in_flight_request_drains_on_app_error(self) -> None:
        gate = asyncio.Event()

        class _FailingApp:
            def __init__(self) -> None:
                self.started = asyncio.Event()

            async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
                self.started.set()
                await gate.wait()
                raise RuntimeError("generation failed")

        app = _FailingApp()
        generation = self._bundle("gen_failing", admin=app, public=app)
        self.host._current = generation
        router = GenerationRouter(self.host, audience="admin")
        task = self._start_request(router)
        await asyncio.wait_for(app.started.wait(), timeout=2)
        self.assertEqual(generation.active_requests, 1)
        gate.set()
        with self.assertRaises(RuntimeError):
            await asyncio.wait_for(task, timeout=2)
        self.assertEqual(generation.active_requests, 0)

    async def test_in_flight_request_drains_on_cancellation(self) -> None:
        gate = asyncio.Event()
        app = _GateApp(b"A", gate)
        generation = self._bundle("gen_cancel", admin=app, public=app)
        self.host._current = generation
        router = GenerationRouter(self.host, audience="admin")
        task = self._start_request(router)
        await asyncio.wait_for(app.started.wait(), timeout=2)
        self.assertEqual(generation.active_requests, 1)
        await _cancel_request(task)
        self.assertEqual(generation.active_requests, 0)
        self.assertTrue(task.cancelled())

    async def test_request_stays_active_until_app_returns(self) -> None:
        body_sent = asyncio.Event()
        gate = asyncio.Event()

        async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"A", "more_body": False})
            body_sent.set()
            await gate.wait()

        old = self._bundle("gen_cleanup", admin=app, public=app)
        new = self._bundle("gen_new", admin=_GateApp(b"B"), public=_GateApp(b"B"))
        self.host._current = old
        router = GenerationRouter(self.host, audience="public")
        task = self._start_request(router)
        await asyncio.wait_for(body_sent.wait(), timeout=2)
        self.host._current = new
        self.assertFalse(task.done())
        self.assertEqual(old.active_requests, 1)
        self.assertEqual(await _invoke(router), b"B")
        self.assertEqual(old.active_requests, 1)
        self.assertEqual(new.active_requests, 0)
        gate.set()
        self.assertEqual(await asyncio.wait_for(task, timeout=2), b"A")
        self.assertEqual(old.active_requests, 0)

    async def test_request_drains_on_send_error(self) -> None:
        app = _GateApp(b"A")
        old = self._bundle("gen_send", admin=app, public=app)
        new = self._bundle("gen_new", admin=_GateApp(b"B"), public=_GateApp(b"B"))
        self.host._current = old
        router = GenerationRouter(self.host, audience="public")
        failure = OSError("client disconnected")

        async def receive() -> dict[str, Any]:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: dict[str, Any]) -> None:
            self.assertEqual(old.active_requests, 1)
            self.host._current = new
            raise failure

        with self.assertRaises(OSError) as raised:
            await router({"type": "http"}, receive, send)
        self.assertIs(raised.exception, failure)
        self.assertEqual(old.active_requests, 0)
        self.assertEqual(new.active_requests, 0)

    async def test_concurrent_requests_are_accounted_independently(self) -> None:
        admin_gate = asyncio.Event()
        public_gate = asyncio.Event()
        admin = _GateApp(b"admin", admin_gate)
        public = _GateApp(b"public", public_gate)
        old = self._bundle("gen_concurrent", admin=admin, public=public)
        new = self._bundle("gen_new", admin=_GateApp(b"B"), public=_GateApp(b"B"))
        self.host._current = old
        admin_task = self._start_request(GenerationRouter(self.host, audience="admin"))
        public_router = GenerationRouter(self.host, audience="public")
        public_task = self._start_request(public_router)
        await asyncio.wait_for(admin.started.wait(), timeout=2)
        await asyncio.wait_for(public.started.wait(), timeout=2)
        self.assertEqual(old.active_requests, 2)
        self.host._current = new
        self.assertEqual(await _invoke(public_router), b"B")
        self.assertEqual(old.active_requests, 2)
        self.assertEqual(new.active_requests, 0)
        admin_task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(admin_task, timeout=2)
        self.assertEqual(old.active_requests, 1)
        public_gate.set()
        self.assertEqual(await asyncio.wait_for(public_task, timeout=2), b"public")
        self.assertEqual(old.active_requests, 0)
        self.assertEqual(new.active_requests, 0)


if __name__ == "__main__":
    unittest.main()
