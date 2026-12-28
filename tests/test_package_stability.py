"""Unit tests for P0 code package stability: orphan recovery, asyncMode, decoupled execution, and cancel_run."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from typing import Any

from backend.core.security import Principal
from backend.domains.credits.repo import MemoryCreditRepo
from backend.domains.packages.models import StartPackageRunRequest
from backend.domains.packages.repo import MemoryPackageRepo
from backend.domains.packages.service import CodePackageService


class _FakeWorker:
    def __init__(self, *, delay_seconds: float = 0.05) -> None:
        self.delay_seconds = delay_seconds
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.completed_calls = 0

    async def invoke(
        self,
        method: str,
        payload: dict[str, Any],
        *,
        timeout_seconds: float,
        callbacks: Any,
    ) -> dict[str, Any]:
        self.started.set()
        if self.delay_seconds > 0:
            await asyncio.sleep(self.delay_seconds)
        else:
            await self.release.wait()
        self.completed_calls += 1
        return {"result": {"outputs": {"ok": True, "method": method}}}


def _make_package_dir(root: Path) -> Path:
    pkg_dir = root / "demo_pkg"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / "index.mjs").write_text("export default function() { return { async run() { return { outputs: {} }; } }; }\n", encoding="utf-8")
    (pkg_dir / "package.json").write_text(
        json.dumps(
            {
                "name": "demo_pkg",
                "zaneScenePackage": {
                    "id": "demo_pkg",
                    "title": "Demo Package",
                    "version": "1.0.0",
                    "entry": "index.mjs",
                    "pricing": {"base": 10},
                    "inputs": [{"key": "prompt", "type": "text"}],
                },
            }
        ),
        encoding="utf-8",
    )
    return root


class PackageStabilityTests(unittest.IsolatedAsyncioTestCase):
    async def _make_env(self, worker: _FakeWorker) -> tuple[CodePackageService, MemoryPackageRepo, MemoryCreditRepo, Principal]:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        packages_root = _make_package_dir(Path(self._tmp.name))
        credit_repo = MemoryCreditRepo()
        principal = Principal(user_id="u1", username="alice", role="user", enabled=True, package_ids=("demo_pkg",))
        await credit_repo.apply_delta(
            user_id="u1",
            delta_units=10000,
            kind="grant",
            ref_type="test",
            ref_id="init",
            idempotency_key="init:u1",
            actor_user_id="u1",
            note="init",
        )
        pkg_repo = MemoryPackageRepo(credit_repo=credit_repo)
        svc = CodePackageService(pkg_repo, packages_root=packages_root, js_worker=worker)  # type: ignore[arg-type]
        return svc, pkg_repo, credit_repo, principal

    async def test_recover_orphaned_runs_marks_failed_and_refunds_credits(self) -> None:
        svc, pkg_repo, credit_repo, principal = await self._make_env(_FakeWorker(delay_seconds=0.01))
        await pkg_repo.create_package_run(
            package_run_id="orphan-1",
            package_id="demo_pkg",
            owner_user_id=principal.user_id,
            billable=True,
            max_reserved_credits=1000,
            snapshot={"title": "orphan", "inputs": {}},
        )
        bal_before, _, _ = await credit_repo.get_balance_summary("u1")
        self.assertEqual(bal_before, 9000)

        recovered = await svc.recover_orphaned_runs()
        self.assertEqual(recovered, 1)

        row = await pkg_repo.get_package_run("orphan-1")
        self.assertIsNotNone(row)
        assert row is not None
        self.assertEqual(row.status, "failed")
        self.assertEqual(row.snapshot["error"]["code"], "PACKAGE_INTERRUPTED_ON_RESTART")
        bal_after, _, _ = await credit_repo.get_balance_summary("u1")
        self.assertEqual(bal_after, 10000)

    async def test_async_mode_returns_running_immediately_then_completes(self) -> None:
        worker = _FakeWorker(delay_seconds=0.0)
        svc, _, _, principal = await self._make_env(worker)
        started = await svc.start_run(
            "demo_pkg",
            StartPackageRunRequest(packageRunId="async-1", inputs={"prompt": "hi"}, asyncMode=True),
            principal=principal,
            enforce_package_acl=True,
        )
        self.assertEqual(started.status, "running")
        self.assertEqual(started.packageRunId, "async-1")

        await asyncio.wait_for(worker.started.wait(), timeout=2.0)
        worker.release.set()
        await asyncio.sleep(0.05)

        final = await svc.get_run("demo_pkg", "async-1", principal=principal, owner_scope=principal.user_id)
        self.assertEqual(final.status, "completed")
        self.assertEqual(worker.completed_calls, 1)

    async def test_cancel_run_stops_active_task_and_refunds_credits(self) -> None:
        worker = _FakeWorker(delay_seconds=0.0)
        svc, _, credit_repo, principal = await self._make_env(worker)
        await svc.start_run(
            "demo_pkg",
            StartPackageRunRequest(packageRunId="cancel-1", inputs={"prompt": "hi"}, asyncMode=True),
            principal=principal,
            enforce_package_acl=True,
        )
        await asyncio.wait_for(worker.started.wait(), timeout=2.0)
        bal_mid, _, _ = await credit_repo.get_balance_summary("u1")
        self.assertLess(bal_mid, 10000)

        cancelled = await svc.cancel_run(
            "demo_pkg",
            "cancel-1",
            principal=principal,
            owner_scope=principal.user_id,
            reason="manual_abort",
        )
        self.assertEqual(cancelled.status, "failed")
        self.assertEqual(cancelled.snapshot["error"]["code"], "PACKAGE_RUN_CANCELLED")
        bal_after, _, _ = await credit_repo.get_balance_summary("u1")
        self.assertEqual(bal_after, 10000)

    async def test_caller_disconnect_does_not_kill_background_package_run(self) -> None:
        worker = _FakeWorker(delay_seconds=0.0)
        svc, _, _, principal = await self._make_env(worker)
        caller_task = asyncio.create_task(
            svc.start_run(
                "demo_pkg",
                StartPackageRunRequest(packageRunId="shield-1", inputs={"prompt": "hi"}, asyncMode=False),
                principal=principal,
                enforce_package_acl=True,
            )
        )
        await asyncio.wait_for(worker.started.wait(), timeout=2.0)
        caller_task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await caller_task

        worker.release.set()
        await asyncio.sleep(0.05)
        final = await svc.get_run("demo_pkg", "shield-1", principal=principal, owner_scope=principal.user_id)
        self.assertEqual(final.status, "completed")
        self.assertEqual(worker.completed_calls, 1)


if __name__ == "__main__":
    unittest.main()
