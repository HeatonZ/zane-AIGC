"""Unit and real-Blender integration tests for BlenderProvider (core.blender) and settings."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.core.errors import ApiError
from backend.domains.settings.models import BlenderUpdateRequest
from backend.domains.settings.system_service import SystemSettingsService
from backend.engine.contracts import ProviderContext
from backend.engine.providers.blender import BlenderProvider, validate_previs_spec
from backend.engine.providers.core import build_default_provider_registry

_REAL_BLENDER_EXE = Path(r"D:\soft\blender\blender.exe")
_EXAMPLE_SPEC_PATH = ROOT / "backend" / "engine" / "blender_templates" / "examples" / "corridor_duel_6s.json"

_FAKE_MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
_FAKE_PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + b"\x00" * 16


def _sample_spec() -> dict:
    return json.loads(_EXAMPLE_SPEC_PATH.read_text(encoding="utf-8"))


@dataclass
class _Row:
    value: dict
    revision: int


class _FakeSettingsRepo:
    def __init__(self, initial: dict | None = None, revision: int = 1) -> None:
        self._store: dict[str, _Row] = {}
        if initial is not None:
            self._store["blender"] = _Row(dict(initial), revision)

    async def get(self, key: str) -> _Row | None:
        return self._store.get(key)

    async def put_checked(self, key: str, expected_revision: int, value: dict) -> _Row:
        cur = self._store.get(key)
        cur_rev = cur.revision if cur else 0
        if cur_rev != expected_revision:
            raise ApiError(409, "REVISION_CONFLICT", "revision conflict")
        row = _Row(dict(value), cur_rev + 1)
        self._store[key] = row
        return row


class BlenderProviderTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.exe = self.root / "blender.exe"
        self.exe.write_bytes(b"fake-blender")
        self.artifacts = self.root / "artifacts"
        self.artifacts.mkdir()
        self.repo = _FakeSettingsRepo(
            {
                "enabled": True,
                "executablePath": str(self.exe),
                "templateDir": "",
                "assetsDir": "",
                "timeoutSeconds": 90,
                "maxDurationSeconds": 15,
                "maxFps": 30,
            }
        )
        self.provider = BlenderProvider(settings_repo=self.repo, artifacts_root=self.artifacts)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _ctx(self, inputs: dict, config: dict | None = None) -> ProviderContext:
        return ProviderContext(
            run_id=uuid4(),
            step_id="previs_step",
            item_key="shot_01",
            config=config or {},
            inputs=inputs,
            output_ports=(),
            cancel_event=asyncio.Event(),
        )

    def test_registered_in_default_registry_with_cpu_gpu_mode(self) -> None:
        reg = build_default_provider_registry(settings_repo=self.repo, artifacts_root=self.artifacts)
        provider = reg.get("core.blender")
        self.assertEqual(provider.gpu_mode, "none")
        self.assertFalse(provider.external_receipt_required)

    async def test_validate_config_rejects_non_workbench_engine(self) -> None:
        await self.provider.validate_config({"renderEngine": "WORKBENCH", "generateContactSheet": True, "timeoutSeconds": 60})
        with self.assertRaises(ApiError) as ctx:
            await self.provider.validate_config({"renderEngine": "CYCLES"})
        self.assertEqual(ctx.exception.code, "BLENDER_INVALID_CONFIG")
        with self.assertRaises(ApiError) as ctx2:
            await self.provider.validate_config({"timeoutSeconds": 5})
        self.assertEqual(ctx2.exception.code, "BLENDER_INVALID_CONFIG")

    def test_validate_previs_spec_accepts_valid_and_rejects_broken_timeline(self) -> None:
        normalized = validate_previs_spec(json.dumps(_sample_spec()))
        self.assertEqual(normalized["aspectRatio"], "9:16")
        self.assertEqual(len(normalized["shots"]), 2)

        bad_gap = _sample_spec()
        bad_gap["shots"][1]["startSec"] = 3.5
        with self.assertRaises(ApiError) as ctx:
            validate_previs_spec(bad_gap)
        self.assertEqual(ctx.exception.code, "BLENDER_INVALID_SPEC")

        bad_ots = _sample_spec()
        del bad_ots["shots"][1]["secondaryActorId"]
        with self.assertRaises(ApiError) as ctx2:
            validate_previs_spec(bad_ots)
        self.assertEqual(ctx2.exception.code, "BLENDER_INVALID_SPEC")

        bad_actor = _sample_spec()
        bad_actor["shots"][0]["targetActorId"] = "ghost"
        with self.assertRaises(ApiError) as ctx3:
            validate_previs_spec(bad_actor)
        self.assertEqual(ctx3.exception.code, "BLENDER_INVALID_SPEC")

    async def test_execute_disabled_returns_failed_outcome(self) -> None:
        self.repo._store["blender"].value["enabled"] = False
        outcome = await self.provider.execute(self._ctx({"spec": _sample_spec()}))
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.error_code, "BLENDER_DISABLED")

    async def test_execute_mocked_process_archives_outputs(self) -> None:
        async def _fake_run(argv: list[str], *, cwd: Path, timeout_seconds: float, cancel_event: asyncio.Event):
            if "--out-dir" in argv:
                out_dir = Path(argv[argv.index("--out-dir") + 1])
                (out_dir / "previs.mp4").write_bytes(_FAKE_MP4)
                kf_dir = out_dir / "keyframes"
                kf_dir.mkdir(parents=True, exist_ok=True)
                (kf_dir / "shot_01.png").write_bytes(_FAKE_PNG)
                (kf_dir / "shot_02.png").write_bytes(_FAKE_PNG)
                (out_dir / "meta.json").write_text(
                    json.dumps({"referenceMapping": "测试映射", "shotCount": 2}, ensure_ascii=False),
                    encoding="utf-8",
                )
                return 0, b"", b""
            # ffmpeg contact sheet call
            out_png = Path(argv[-3])
            out_png.write_bytes(_FAKE_PNG)
            return 0, b"", b""

        with (
            patch("backend.engine.providers.blender.run_process", new=AsyncMock(side_effect=_fake_run)),
            patch("backend.engine.providers.blender.shutil.which", return_value="ffmpeg.exe"),
        ):
            ctx = self._ctx({"spec": _sample_spec(), "slot": "duel_v1"})
            outcome = await self.provider.execute(ctx)

        self.assertEqual(outcome.status, "completed")
        self.assertEqual(len(outcome.outputs["video"]["items"]), 1)
        self.assertEqual(len(outcome.outputs["keyframes"]["items"]), 2)
        self.assertEqual(len(outcome.outputs["contactSheet"]["items"]), 1)
        self.assertEqual(outcome.outputs["referenceMapping"], "测试映射")
        self.assertTrue((self.artifacts / str(ctx.run_id) / "outputs" / "media" / "previs_duel_v1.mp4").is_file())
        self.assertTrue((self.artifacts / str(ctx.run_id) / "blender" / "duel_v1" / "meta.json").is_file())

    async def test_execute_timeout_maps_to_blender_render_timeout(self) -> None:
        with patch(
            "backend.engine.providers.blender.run_process",
            new=AsyncMock(side_effect=ApiError(504, "VIDEO_POSTPROC_PROCESS_TIMEOUT", "timeout")),
        ):
            outcome = await self.provider.execute(self._ctx({"spec": _sample_spec()}))
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.error_code, "BLENDER_RENDER_TIMEOUT")

    async def test_settings_service_update_and_check(self) -> None:
        svc = SystemSettingsService(self.repo)
        initial = await svc.get_blender()
        self.assertEqual(initial["id"], "blender")
        updated = await svc.update_blender(
            BlenderUpdateRequest(
                revision=initial["revision"],
                enabled=True,
                executablePath=str(_REAL_BLENDER_EXE if _REAL_BLENDER_EXE.is_file() else self.exe),
            )
        )
        self.assertEqual(updated["revision"], initial["revision"] + 1)
        if _REAL_BLENDER_EXE.is_file():
            checked = await svc.check_blender()
            self.assertTrue(checked["ready"])
            self.assertIn("Blender", checked["version"])

    @unittest.skipUnless(_REAL_BLENDER_EXE.is_file(), "Local Blender not installed at D:\\soft\\blender\\blender.exe")
    async def test_real_blender_end_to_end_render(self) -> None:
        self.repo._store["blender"].value["executablePath"] = str(_REAL_BLENDER_EXE)
        ctx = self._ctx({"spec": _sample_spec(), "slot": "e2e_corridor"})
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "completed", outcome.error_message)
        self.assertEqual(len(outcome.outputs["video"]["items"]), 1)
        self.assertEqual(len(outcome.outputs["keyframes"]["items"]), 2)
        self.assertEqual(len(outcome.outputs["contactSheet"]["items"]), 1)
        self.assertIn("白色人偶对应", outcome.outputs["referenceMapping"])
        self.assertEqual(outcome.outputs["meta"]["shotCount"], 2)


if __name__ == "__main__":
    unittest.main()
