"""Tests for MCP error transparency, transient poll retry, and degraded fallback visibility."""
from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock
from uuid import uuid4

from backend.core.errors import ApiError
from backend.domains.packages.runtime import PackageRuntime
from backend.domains.packages.service import PackageExecution
from backend.engine.contracts import ProviderContext
from backend.engine.http_client import ExternalTransportError
from backend.engine.providers.mcp_tool import McpToolProvider, _McpCallResult


def _call_result(text: str, *, is_error: bool = False, structured: dict | None = None) -> _McpCallResult:
    return _McpCallResult(
        content=[{"type": "text", "text": text}],
        structured_content=structured,
        is_error=is_error,
    )


def _ctx(config: dict | None = None) -> ProviderContext:
    return ProviderContext(
        run_id=uuid4(),
        step_id="gpt_edit",
        item_key="single",
        inputs={"prompt": "test"},
        config={
            "serverId": "srv-1",
            "toolName": "generate_image",
            "pollIntervalSeconds": 1,
            "pollTimeoutSeconds": 30,
            **(config or {}),
        },
        cancel_event=asyncio.Event(),
    )


class _FakeMcpClient:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0

    async def call_tool(self, tool_name: str, args: dict):
        self.calls += 1
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def close(self) -> None:
        return None


class McpToolResilienceTest(unittest.IsolatedAsyncioTestCase):
    async def _make_provider(self, client: _FakeMcpClient, root: Path) -> McpToolProvider:
        provider = McpToolProvider(artifacts_root=root)
        provider.validate_config = AsyncMock(return_value=None)
        provider._connection = AsyncMock(return_value={"url": "https://mcp.example/mcp", "token": "sk-secret-token"})
        provider._client = lambda *_args, **_kwargs: client
        return provider

    async def test_immediate_content_policy_error_classified(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = _FakeMcpClient([
                _call_result("400 Bad Request: 可能违反了关于青少年与儿童形象适当描绘的防护限制 sk-secret-token", is_error=True)
            ])
            provider = await self._make_provider(client, Path(tmp))
            outcome = await provider.execute(_ctx())
            self.assertEqual(outcome.status, "failed")
            self.assertEqual(outcome.error_code, "UPSTREAM_CONTENT_POLICY_REJECTED")
            self.assertNotIn("sk-secret-token", str(outcome.error_message))

    async def test_post_poll_error_preserves_scrubbed_detail_and_classifies_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = _FakeMcpClient([
                _call_result("upstream gateway exploded sk-secret-token", is_error=True, structured={"status": "failed"}),
            ])
            provider = await self._make_provider(client, Path(tmp))
            # Bypass submit: simulate existing submitted task via direct poll returning error result.
            provider._poll_task = AsyncMock(return_value=_call_result("real upstream cause sk-secret-token", is_error=True))
            client2 = _FakeMcpClient([_call_result("call generation_result with id task_12345678")])
            provider._client = lambda *_args, **_kwargs: client2
            outcome = await provider.execute(_ctx())
            self.assertEqual(outcome.status, "failed")
            self.assertEqual(outcome.error_code, "MCP_TASK_RESULT_UNAVAILABLE")
            self.assertIn("real upstream cause", str(outcome.error_message))
            self.assertNotIn("sk-secret-token", str(outcome.error_message))

            provider._poll_task = AsyncMock(return_value=_call_result("content_policy_violation", is_error=True))
            client3 = _FakeMcpClient([_call_result("call generation_result with id task_87654321")])
            provider._client = lambda *_args, **_kwargs: client3
            outcome2 = await provider.execute(_ctx())
            self.assertEqual(outcome2.status, "failed")
            self.assertEqual(outcome2.error_code, "UPSTREAM_CONTENT_POLICY_REJECTED")

    async def test_poll_task_retries_transient_errors_up_to_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = _FakeMcpClient([
                ExternalTransportError("EXTERNAL_OUTCOME_UNKNOWN", "ReadTimeout", outcome_unknown=True),
                _call_result("502 Bad Gateway", is_error=True),
                _call_result("EOF while reading upstream", is_error=True),
                _call_result("https://mcp.example/images/final.png", is_error=False, structured={"status": "completed"}),
            ])
            provider = await self._make_provider(client, Path(tmp))
            res = await provider._poll_task(
                client,
                "task_12345678",
                _ctx(),
                task_result_tool="generation_result",
                task_id_argument="id",
                poll_timeout_seconds=30,
                poll_interval_seconds=0,
                image_paths=[],
            )
            self.assertFalse(res.is_error)
            self.assertEqual(client.calls, 4)

            failing_client = _FakeMcpClient([
                _call_result("502 Bad Gateway", is_error=True),
                _call_result("503 Service Unavailable", is_error=True),
                _call_result("504 Gateway Timeout", is_error=True),
                _call_result("502 Bad Gateway again", is_error=True),
            ])
            with self.assertRaises(ApiError) as err:
                await provider._poll_task(
                    failing_client,
                    "task_12345678",
                    _ctx(),
                    task_result_tool="generation_result",
                    task_id_argument="id",
                    poll_timeout_seconds=30,
                    poll_interval_seconds=0,
                    image_paths=[],
                )
            self.assertEqual(err.exception.code, "MCP_TASK_RESULT_UNAVAILABLE")
            self.assertIn("502 Bad Gateway again", err.exception.message)
            self.assertEqual(failing_client.calls, 4)

    async def test_package_runtime_surfaces_and_can_reject_degraded_child_run(self):
        fake_run = SimpleNamespace(
            runId="child-1",
            sceneId="image_generation",
            status="completed",
            error=None,
            snapshot={},
            workflow={},
            outputs=[],
            steps=[
                {"stepId": "gpt_edit", "status": "failed", "errorCode": "MCP_TASK_RESULT_UNAVAILABLE", "error": "502"},
                {"stepId": "local_image", "status": "completed"},
            ],
        )
        rt = PackageRuntime(
            SimpleNamespace(),
            SimpleNamespace(submit_run=AsyncMock(return_value=fake_run), get_run=AsyncMock(return_value=fake_run)),
            SimpleNamespace(),
            SimpleNamespace(),
            data_dir=Path("."),
        )
        rt._workflow = AsyncMock(return_value=(1, "pub-1", {"inputs": [], "steps": []}))
        execution = PackageExecution(
            package_id="drama_studio",
            package_run_id="pkg-1",
            owner_user_id="owner-1",
            principal=SimpleNamespace(user_id="owner-1", role="admin"),
        )
        res = await rt.run_scene({"sceneId": "image_generation"}, {"inputValues": {}}, execution)
        self.assertTrue(res.get("degraded"))
        self.assertEqual(res["degradedSteps"][0]["stepId"], "gpt_edit")
        self.assertEqual(res["degradedSteps"][0]["errorCode"], "MCP_TASK_RESULT_UNAVAILABLE")

        with self.assertRaises(ApiError) as err:
            await rt.run_scene(
                {"sceneId": "image_generation"},
                {"inputValues": {"allow_local_fallback": False}},
                execution,
            )
        self.assertEqual(err.exception.code, "UPSTREAM_DEGRADED_FALLBACK_REJECTED")


if __name__ == "__main__":
    unittest.main()
