"""Focused ASGI tests for the stable hot-update control plane."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from backend.hotupdate.control import create_control_app, write_control_file
from backend.hotupdate.host import GenerationBundle, RuntimeHost
from backend.hotupdate.snapshot import HotUpdateError

ROOT = Path(__file__).resolve().parents[1]


class ControlPlaneTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.token = "control-test-token"
        self.host = RuntimeHost(
            settings=None, db=None, run_store=None, scheduler=None, cancel_registry=None,
        )
        self.host._current = self._bundle("gen-a")
        self.addAsyncCleanup(self.host.close)
        self.app = create_control_app(self.host, token=self.token)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://control.local",
        )
        self.addAsyncCleanup(self.client.aclose)
        self.headers = {"Authorization": f"Bearer {self.token}"}

    def _bundle(self, generation_id: str) -> GenerationBundle:
        return GenerationBundle(
            generation_id=generation_id, release_id="release-a", source_sha="sha-a",
            snapshot_root=self.root / "snapshots" / generation_id,
            admin_app=None, public_app=None, executor=None,
        )

    async def test_status_requires_bearer_token(self) -> None:
        invalid_headers = (
            {},
            {"Authorization": "Bearer wrong-token"},
            {"Authorization": self.token},
            {"Authorization": f"Basic {self.token}"},
            {"Authorization": f"bearer {self.token}"},
            {"Authorization": f"Bearer  {self.token}"},
            {"Authorization": f"Bearer {self.token} "},
            {"Authorization": "Bearer"},
            [("Authorization", f"Bearer {self.token}"), ("Authorization", "Bearer wrong")],
        )
        with (
            patch.object(self.host, "status", wraps=self.host.status) as status,
            patch.object(self.host, "hot_update", new_callable=AsyncMock) as update,
            patch.object(self.host, "rollback", new_callable=AsyncMock) as rollback,
        ):
            for method, path in (("GET", "/status"), ("POST", "/update"), ("POST", "/rollback")):
                for headers in invalid_headers:
                    with self.subTest(method=method, path=path, headers=headers):
                        # Malformed JSON must not bypass auth or disclose validation errors.
                        response = await self.client.request(
                            method, path, headers=headers, content="{",
                        )
                        self.assertEqual(response.status_code, 401)
                        self.assertEqual(response.json(), {"detail": "HOT_UPDATE_UNAUTHORIZED"})
                        self.assertNotIn(self.token, response.text)
            for path in ("/docs", "/redoc", "/openapi.json", "/unknown"):
                with self.subTest(path=path):
                    response = await self.client.get(path)
                    self.assertEqual(response.status_code, 401)
            response = await self.client.get("/status", params={"token": self.token})
            self.assertEqual(response.status_code, 401)
            status.assert_not_called()
            update.assert_not_awaited()
            rollback.assert_not_awaited()
        with self.assertRaises(ValueError):
            create_control_app(self.host, token="")

    async def test_status_returns_current_generation(self) -> None:
        response = await self.client.get("/status", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["current"]["generationId"], "gen-a")
        self.assertEqual(response.json(), self.host.status())
        self.assertNotIn(self.token, response.text)
        self.host._current = self._bundle("gen-b")
        response = await self.client.get("/status", headers=self.headers)
        self.assertEqual(response.json()["current"]["generationId"], "gen-b")
        for path in ("/docs", "/redoc", "/openapi.json"):
            with self.subTest(path=path):
                response = await self.client.get(path, headers=self.headers)
                self.assertEqual(response.status_code, 404)

    async def test_update_endpoint_calls_host_hot_update(self) -> None:
        snapshot = self.root / "snapshots" / "candidate"
        body = {"snapshotPath": str(snapshot), "releaseId": "release-b", "expectedSha": "sha-b"}
        result = {"current": {"generationId": "gen-b"}, "retainedCount": 1}
        # Snapshot building is covered by the host suite; here pin the wire-to-host adapter.
        with patch.object(self.host, "hot_update", new_callable=AsyncMock) as update:
            update.return_value = result
            for validate_only in (None, False, True):
                with self.subTest(validate_only=validate_only):
                    request_body = dict(body)
                    if validate_only is not None:
                        request_body["validateOnly"] = validate_only
                    update.reset_mock()
                    response = await self.client.post("/update", json=request_body, headers=self.headers)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json(), result)
                    update.assert_awaited_once_with(
                        snapshot, release_id="release-b", expected_sha="sha-b",
                        validate_only=validate_only is True,
                    )
            invalid_bodies = [
                {key: value for key, value in body.items() if key != missing}
                for missing in body
            ] + [dict(body, validateOnly="false"), dict(body, snapshotPath=42)]
            for invalid in invalid_bodies:
                with self.subTest(invalid_body=invalid):
                    update.reset_mock()
                    response = await self.client.post("/update", json=invalid, headers=self.headers)
                    self.assertEqual(response.status_code, 422)
                    update.assert_not_awaited()
            update.side_effect = HotUpdateError(
                code="HOT_UPDATE_SNAPSHOT_OUTSIDE_ROOT", message="outside configured root", stage="snapshot",
            )
            response = await self.client.post("/update", json=body, headers=self.headers)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json(), {"detail": {
                "code": "HOT_UPDATE_SNAPSHOT_OUTSIDE_ROOT",
                "message": "outside configured root", "stage": "snapshot",
            }})
            self.assertEqual(self.host.current.generation_id, "gen-a")

    async def test_rollback_endpoint_calls_host_rollback(self) -> None:
        previous = self._bundle("gen-old")
        self.host._retained.append(previous)
        with patch.object(self.host, "rollback", wraps=self.host.rollback) as rollback:
            response = await self.client.post(
                "/rollback", json={"generationId": "gen-old"}, headers=self.headers,
            )
            self.assertEqual(response.status_code, 200)
            rollback.assert_awaited_once_with("gen-old")
            self.assertIs(self.host.current, previous)
            self.assertEqual(response.json()["current"]["generationId"], "gen-old")
            self.assertEqual(response.json()["previous"]["generationId"], "gen-a")
            for invalid in ({}, {"generationId": 7}):
                with self.subTest(invalid_body=invalid):
                    rollback.reset_mock()
                    response = await self.client.post("/rollback", json=invalid, headers=self.headers)
                    self.assertEqual(response.status_code, 422)
                    rollback.assert_not_awaited()
            response = await self.client.post(
                "/rollback", json={"generationId": "missing"}, headers=self.headers,
            )
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()["detail"]["code"], "HOT_UPDATE_GENERATION_UNAVAILABLE")
            self.assertIs(self.host.current, previous)

    async def test_control_file_is_created_outside_source_tree(self) -> None:
        source_root = self.root / "source"
        source_root.mkdir()
        data_dir = self.root / "data"
        # No output or logs may carry the credential; only the control file stores it.
        with self.assertNoLogs(level="DEBUG"):
            path = write_control_file(data_dir, port=41234, token=self.token)
        self.assertEqual(path, data_dir / "runtime" / "control.json")
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {
            "port": 41234, "token": self.token,
        })
        self.assertFalse(path.is_relative_to(source_root))
        self.assertEqual(list(source_root.rglob("*")), [])
        write_control_file(data_dir, port=41235, token="replacement-test-token")
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {
            "port": 41235, "token": "replacement-test-token",
        })
        for forbidden in (ROOT, ROOT / "control-test-data-must-not-exist"):
            with self.subTest(forbidden=forbidden):
                with self.assertRaises(ValueError):
                    write_control_file(forbidden, port=41234, token=self.token)
        self.assertFalse((ROOT / "control-test-data-must-not-exist").exists())


if __name__ == "__main__":
    unittest.main()
