"""Unit tests for MusicProvider (core.music) via one-shot audio.cpp CLI, GPU exclusion, and settings."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.core.errors import ApiError
from backend.domains.settings.models import MusicUpdateRequest
from backend.domains.settings.system_service import SystemSettingsService
from backend.engine.contracts import ProviderContext
from backend.engine.providers.core import MusicProvider, build_default_provider_registry


def _make_wav_bytes() -> bytes:
    """Minimal valid 48 kHz stereo PCM WAV (>44 bytes)."""
    pcm = b"\x00\x00\x00\x00" * 16
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(pcm),
        b"WAVE",
        b"fmt ",
        16,
        1,
        2,
        48000,
        48000 * 4,
        4,
        16,
        b"data",
        len(pcm),
    )
    return header + pcm


@dataclass
class _Row:
    value: dict
    revision: int


class _FakeSettingsRepo:
    def __init__(self, initial: dict | None = None, revision: int = 1) -> None:
        self._store: dict[str, _Row] = {}
        if initial is not None:
            self._store["music"] = _Row(dict(initial), revision)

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


class MusicProviderTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.exe = self.root / "audiocpp_cli.exe"
        self.exe.write_bytes(b"fake-exe")
        self.model = self.root / "ace-step-1.5-turbo-bf16.gguf"
        self.model.write_bytes(b"fake-gguf")
        self.artifacts = self.root / "artifacts"
        self.artifacts.mkdir()
        self.repo = _FakeSettingsRepo(
            {
                "enabled": True,
                "executablePath": str(self.exe),
                "modelPath": str(self.model),
                "backend": "cuda",
                "device": 0,
                "defaultDurationSeconds": 30,
                "defaultSteps": 8,
                "timeoutSeconds": 600,
            }
        )
        self.provider = MusicProvider(settings_repo=self.repo, artifacts_root=self.artifacts)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_registered_in_default_registry_with_exclusive_gpu_mode(self) -> None:
        reg = build_default_provider_registry(settings_repo=self.repo, artifacts_root=self.artifacts)
        music = reg.get("core.music")
        self.assertIsInstance(music, MusicProvider)
        self.assertEqual(music.gpu_mode, "exclusive")

    async def test_not_configured_and_disabled_guards(self) -> None:
        empty_provider = MusicProvider(settings_repo=_FakeSettingsRepo(), artifacts_root=self.artifacts)
        res = await empty_provider.execute(
            ProviderContext(run_id=uuid4(), step_id="m1", item_key="0", inputs={"prompt": "piano"}, config={}, cancel_event=asyncio.Event())
        )
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.error_code, "MUSIC_NOT_CONFIGURED")

        disabled_repo = _FakeSettingsRepo({"enabled": False, "executablePath": str(self.exe), "modelPath": str(self.model)})
        disabled_provider = MusicProvider(settings_repo=disabled_repo, artifacts_root=self.artifacts)
        res2 = await disabled_provider.execute(
            ProviderContext(run_id=uuid4(), step_id="m1", item_key="0", inputs={"prompt": "piano"}, config={}, cancel_event=asyncio.Event())
        )
        self.assertEqual(res2.status, "failed")
        self.assertEqual(res2.error_code, "MUSIC_DISABLED")

    async def test_validate_config_rejects_invalid_values(self) -> None:
        for bad in (
            {"instrumental": "yes"},
            {"durationSeconds": 2},
            {"durationSeconds": 601},
            {"steps": 0},
            {"bpm": 10},
            {"seed": -1},
            {"guidanceScale": 0},
        ):
            with self.assertRaises(ApiError) as caught:
                await self.provider.validate_config(bad)
            self.assertEqual(caught.exception.code, "MUSIC_INVALID_CONFIG")

    async def test_instrumental_default_and_wav_archival(self) -> None:
        captured_argv: list[str] = []

        async def _fake_run_process(argv, **_kwargs):
            captured_argv.extend(argv)
            out_idx = argv.index("--out") + 1
            Path(argv[out_idx]).write_bytes(_make_wav_bytes())
            return (0, b"metrics.wall_ms=1200\n", b"")

        run_id = uuid4()
        with patch("backend.engine.providers.music.run_process", side_effect=_fake_run_process):
            res = await self.provider.execute(
                ProviderContext(
                    run_id=run_id,
                    step_id="bgm",
                    item_key="0",
                    inputs={"prompt": "cinematic soft piano and strings", "duration_seconds": 15, "seed": 42, "bpm": 90},
                    config={},
                    cancel_event=asyncio.Event(),
                    output_ports=({"key": "bgm_audio", "type": "audio_list"},),
                )
            )
        self.assertEqual(res.status, "completed")
        self.assertIn("bgm_audio", res.outputs)
        self.assertIn("--lyrics", captured_argv)
        self.assertEqual(captured_argv[captured_argv.index("--lyrics") + 1], "[Instrumental]")
        self.assertEqual(captured_argv[captured_argv.index("--duration-seconds") + 1], "15")
        self.assertEqual(captured_argv[captured_argv.index("--seed") + 1], "42")
        self.assertIn("bpm=90", captured_argv)
        items = res.outputs["bgm_audio"]["items"]
        self.assertEqual(len(items), 1)
        archived = self.artifacts / str(run_id) / "outputs" / "media" / items[0]["filename"]
        self.assertTrue(archived.is_file())
    async def test_music_backend_receipt_not_client_source_is_audio_cpp_proof(self) -> None:
        import json
        from hashlib import sha256
        async def spawn(argv, **kwargs):
            Path(argv[argv.index("--out") + 1]).write_bytes(_make_wav_bytes())
            return 0, b"", b""
        run_id = uuid4()
        with patch("backend.engine.providers.music.run_process", side_effect=spawn):
            result = await self.provider.execute(ProviderContext(run_id=run_id, step_id="bgm", item_key="0",
                inputs={"prompt": "piano"}, config={}, cancel_event=asyncio.Event()))
        self.assertEqual(result.status, "completed", result.error_message)
        item = next(iter(result.outputs.values()))["items"][0]
        path = self.artifacts / str(run_id) / "outputs" / "media" / item["filename"]
        self.assertTrue(path.with_suffix(path.suffix + ".audio-source.json").exists())
        receipt = json.loads(path.with_suffix(path.suffix + ".audio-source.json").read_text())
        self.assertEqual(receipt["provider"], "core.music")
        self.assertEqual(receipt["model"], self.model.name)
        self.assertEqual(receipt["sha256"], sha256(_make_wav_bytes()).hexdigest())

    async def test_fail_closed_on_cli_error_and_invalid_wav(self) -> None:
        with patch("backend.engine.providers.music.run_process", new=AsyncMock(return_value=(1, b"", b"CUDA OOM"))):
            res = await self.provider.execute(
                ProviderContext(run_id=uuid4(), step_id="bgm", item_key="0", inputs={"prompt": "ambient"}, config={}, cancel_event=asyncio.Event())
            )
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.error_code, "MUSIC_PROCESS_FAILED")

        async def _bad_wav(argv, **_kwargs):
            Path(argv[argv.index("--out") + 1]).write_bytes(b"NOT_A_WAV")
            return (0, b"", b"")

        with patch("backend.engine.providers.music.run_process", side_effect=_bad_wav):
            res2 = await self.provider.execute(
                ProviderContext(run_id=uuid4(), step_id="bgm", item_key="0", inputs={"prompt": "ambient"}, config={}, cancel_event=asyncio.Event())
            )
        self.assertEqual(res2.error_code, "MUSIC_INVALID_OUTPUT")

    async def test_settings_service_read_update_and_check(self) -> None:
        repo = _FakeSettingsRepo()
        svc = SystemSettingsService(repo)
        initial = await svc.get_music()
        self.assertEqual(initial["id"], "music")
        self.assertEqual(initial["revision"], 0)
        self.assertFalse(initial["configured"])

        saved = await svc.update_music(
            MusicUpdateRequest(
                revision=0,
                enabled=True,
                executablePath=str(self.exe),
                modelPath=str(self.model),
                backend="cuda",
                device=0,
                defaultDurationSeconds=45,
                defaultSteps=8,
                timeoutSeconds=300,
            )
        )
        self.assertEqual(saved["revision"], 1)
        self.assertTrue(saved["configured"])
        self.assertEqual(saved["defaultDurationSeconds"], 45)


if __name__ == "__main__":
    unittest.main()
