"""Regression tests: transient connect failures must retry safely (request never sent)."""
from __future__ import annotations

import unittest
from unittest import mock

import httpx

from backend.engine.http_client import ExternalTransportError, SafeHttpClient

_RESOLVER = lambda *_a: ["93.184.216.34"]  # noqa: E731


class HttpConnectRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_connect_error_retries_then_succeeds(self) -> None:
        calls = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] <= 2:
                raise httpx.ConnectError("connection reset", request=request)
            return httpx.Response(200, json={"ok": True})

        client = SafeHttpClient(transport=httpx.MockTransport(handler), resolver=_RESOLVER)
        try:
            with mock.patch("backend.engine.http_client.asyncio.sleep", new=mock.AsyncMock()):
                resp = await client.request(
                    "POST", "https://images.example.test/v1/images/generations",
                    json_body={"prompt": "x"}, timeout_seconds=5, connect_retries=2,
                )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json(), {"ok": True})
            self.assertEqual(calls["n"], 3)  # initial + 2 retries
        finally:
            await client.aclose()

    async def test_connect_retry_exhausted_reports_connect_error(self) -> None:
        calls = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            raise httpx.ConnectError("still down", request=request)

        client = SafeHttpClient(transport=httpx.MockTransport(handler), resolver=_RESOLVER)
        try:
            with mock.patch("backend.engine.http_client.asyncio.sleep", new=mock.AsyncMock()):
                with self.assertRaises(ExternalTransportError) as caught:
                    await client.request(
                        "POST", "https://images.example.test/v1/images/generations",
                        json_body={"prompt": "x"}, timeout_seconds=5, connect_retries=1,
                    )
            self.assertEqual(caught.exception.code, "EXTERNAL_CONNECT_ERROR")
            self.assertFalse(caught.exception.outcome_unknown)
            self.assertEqual(calls["n"], 2)  # initial + 1 retry
        finally:
            await client.aclose()

    async def test_read_timeout_with_empty_message_includes_exception_type(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("", request=request)

        client = SafeHttpClient(transport=httpx.MockTransport(handler), resolver=_RESOLVER)
        try:
            with self.assertRaises(ExternalTransportError) as caught:
                await client.request(
                    "POST", "https://llm.example.test/v1/chat/completions",
                    json_body={"model": "x"}, timeout_seconds=5,
                )
            self.assertEqual(caught.exception.code, "EXTERNAL_OUTCOME_UNKNOWN")
            self.assertTrue(caught.exception.outcome_unknown)
            self.assertIn("ReadTimeout", str(caught.exception))
            self.assertFalse(str(caught.exception).rstrip().endswith(":"))
        finally:
            await client.aclose()


if __name__ == "__main__":
    unittest.main()
