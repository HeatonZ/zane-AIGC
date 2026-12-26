"""Package worker fileAccess root: build_services wiring + real-Bun mediated reads.

Covers the audit finding (sandbox-foundation-audit 6.3): the package worker was built
without ``file_access_root`` so ``framework.fileAccess.{list,stat,readText}`` always
raised ``FILE_ACCESS_DISABLED``. The fix wires ``context.packages_root`` into the
package worker; reads must succeed inside that root and be rejected outside it, with
the guard unchanged (fail-closed when no root is configured).
"""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from backend.core.config import BackendSettings
from backend.core.security import Principal
from backend.domains.credits.repo import MemoryCreditRepo
from backend.domains.packages.models import StartPackageRunRequest
from backend.domains.packages.repo import MemoryPackageRepo
from backend.domains.packages.service import CodePackageService
from backend.engine.queue import MemoryRunStore
from backend.engine.scheduler import ResourceScheduler
from backend.js_worker.client import BunJsWorkerClient, resolve_bun_executable
from backend.runtime.build import GenerationBuildContext, _resolve_packages_root, build_services

ROOT = Path(__file__).resolve().parents[1]

# Minimal package entry: reads one file through the mediated fileAccess bridge.
_FACTORY_JS = (
    "export default function (framework) {\n"
    "  return {\n"
    "    async run({ inputs = {} }) {\n"
    "      const rel = String(inputs.target || 'in.txt');\n"
    "      const text = await framework.fileAccess.readText(rel);\n"
    "      return { outputs: { rel, text } };\n"
    "    },\n"
    "  };\n"
    "}\n"
)


def _bun_available() -> bool:
    try:
        resolve_bun_executable()
    except Exception:
        return False
    return True


def _make_file_access_package(packages_root: Path) -> Path:
    pkg = packages_root / "fa_pkg"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "in.txt").write_text("inside-content", encoding="utf-8")
    (pkg / "index.mjs").write_text(_FACTORY_JS, encoding="utf-8")
    (pkg / "package.json").write_text(
        json.dumps(
            {
                "name": "fa_pkg",
                "zaneScenePackage": {
                    "id": "fa_pkg",
                    "title": "File Access Package",
                    "version": "1.0.0",
                    "entry": "index.mjs",
                    "pricing": {"base": 10},
                    "inputs": [{"key": "target", "type": "text"}],
                },
            }
        ),
        encoding="utf-8",
    )
    return packages_root


class PackageFileAccessRootWiringTests(unittest.IsolatedAsyncioTestCase):
    """build_services must hand the package worker the scene-packages root."""

    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.packages = self.root / "packages"
        self.packages.mkdir()
        self.data = self.root / "data"
        self.data.mkdir()
        self.settings = BackendSettings(source_root=ROOT, data_dir=self.data, release_id="fa-root")

    def _context(self) -> GenerationBuildContext:
        return GenerationBuildContext(
            settings=self.settings, generation_settings=self.settings, db=None,
            run_store=MemoryRunStore(), scheduler=ResourceScheduler(), cancel_registry=None,
            data_dir=self.data, packages_root=self.packages, assets_root=None,
            bun_executable=None, static_proxy=None, frontend_ready=True,
            secure_cookies=False, trusted_origin=None,
        )

    async def test_build_services_wires_packages_root_as_package_worker_file_access_root(self):
        context = self._context()
        services = build_services(context)
        svc = services["package_service"]
        self.addAsyncCleanup(svc.shutdown)
        worker = svc._worker
        self.assertIsInstance(worker, BunJsWorkerClient)
        self.assertIsNotNone(
            worker._file_access_root,
            "package worker must receive a non-empty file_access_root (was FILE_ACCESS_DISABLED)",
        )
        # Must match the same root the service loads packages from (snapshot-aware),
        # so fileAccess sees the tree the package actually runs against.
        self.assertEqual(worker._file_access_root, _resolve_packages_root(context))


@unittest.skipUnless(_bun_available(), "bun runtime not available")
class PackageFileAccessRootBunTests(unittest.IsolatedAsyncioTestCase):
    """Real Bun end-to-end: mediated fileAccess reads inside root, rejects outside."""

    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.packages = _make_file_access_package(self.root / "packages")
        # A file that lives outside the package root, to prove escape rejection.
        (self.root / "outside.txt").write_text("outside-content", encoding="utf-8")
        self.credits = MemoryCreditRepo()
        self.principal = Principal(
            user_id="u1", username="alice", role="user", enabled=True, package_ids=("fa_pkg",),
        )
        await self.credits.apply_delta(
            user_id=self.principal.user_id, delta_units=10000, kind="grant",
            ref_type="test", ref_id="init", idempotency_key="init:u1",
            actor_user_id=self.principal.user_id, note="init",
        )

    def _service(self, file_access_root: Path | None) -> CodePackageService:
        repo = MemoryPackageRepo(credit_repo=self.credits)
        worker = BunJsWorkerClient(file_access_root=file_access_root)
        svc = CodePackageService(repo, packages_root=self.packages, js_worker=worker)
        self.addAsyncCleanup(svc.shutdown)
        return svc

    async def _run(self, svc: CodePackageService, target: str):
        return await svc.start_run(
            "fa_pkg",
            StartPackageRunRequest(inputs={"target": target}),
            principal=self.principal,
            enforce_package_acl=True,
        )

    async def test_read_inside_root_succeeds(self):
        svc = self._service(file_access_root=self.packages)
        result = await self._run(svc, "fa_pkg/in.txt")
        self.assertEqual(result.status, "completed", result.snapshot)
        outputs = result.snapshot["result"]["outputs"]
        self.assertEqual(outputs["rel"], "fa_pkg/in.txt")
        self.assertEqual(outputs["text"], "inside-content")

    async def test_read_outside_root_rejected_not_disabled(self):
        svc = self._service(file_access_root=self.packages)
        result = await self._run(svc, "../outside.txt")
        self.assertEqual(result.status, "failed", result.snapshot)
        self.assertEqual(
            result.snapshot["error"]["code"], "FILE_OUTSIDE_ROOT",
            "escape must be rejected as out-of-root, not reported as disabled",
        )

    async def test_no_root_still_fails_closed_as_disabled(self):
        svc = self._service(file_access_root=None)
        result = await self._run(svc, "in.txt")
        self.assertEqual(result.status, "failed", result.snapshot)
        self.assertEqual(result.snapshot["error"]["code"], "FILE_ACCESS_DISABLED")


@unittest.skipUnless(_bun_available(), "bun runtime not available")
class PackageFileAccessRootWiredE2ETests(unittest.IsolatedAsyncioTestCase):
    """End-to-end through the real build_services wiring, not a hand-built worker.

    Proves the package worker produced by build_services confines fileAccess reads to
    the scene-packages root: inside reads succeed, escapes are rejected as
    FILE_OUTSIDE_ROOT (and would be FILE_ACCESS_DISABLED if the root were still unset).
    """

    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.packages = _make_file_access_package(self.root / "packages")
        (self.root / "outside.txt").write_text("outside-content", encoding="utf-8")
        self.data = self.root / "data"
        self.data.mkdir()
        self.settings = BackendSettings(source_root=ROOT, data_dir=self.data, release_id="fa-wired")
        # Admin bypasses package ACL and billing, so no credit fixture is needed.
        self.principal = Principal(user_id="admin", username="admin", role="admin", enabled=True)

    def _context(self) -> GenerationBuildContext:
        return GenerationBuildContext(
            settings=self.settings, generation_settings=self.settings, db=None,
            run_store=MemoryRunStore(), scheduler=ResourceScheduler(), cancel_registry=None,
            data_dir=self.data, packages_root=self.packages, assets_root=None,
            bun_executable=None, static_proxy=None, frontend_ready=True,
            secure_cookies=False, trusted_origin=None,
        )

    async def _run(self, target: str):
        services = build_services(self._context())
        svc = services["package_service"]
        self.addAsyncCleanup(svc.shutdown)
        return await svc.start_run(
            "fa_pkg",
            StartPackageRunRequest(inputs={"target": target}),
            principal=self.principal,
            enforce_package_acl=True,
        )

    async def test_wired_worker_reads_inside_root(self):
        result = await self._run("fa_pkg/in.txt")
        self.assertEqual(result.status, "completed", result.snapshot)
        self.assertEqual(result.snapshot["result"]["outputs"]["text"], "inside-content")

    async def test_wired_worker_rejects_outside_root(self):
        result = await self._run("../outside.txt")
        self.assertEqual(result.status, "failed", result.snapshot)
        self.assertEqual(
            result.snapshot["error"]["code"], "FILE_OUTSIDE_ROOT",
            "wired package worker must reject escapes, not report them as disabled",
        )


if __name__ == "__main__":
    unittest.main()
