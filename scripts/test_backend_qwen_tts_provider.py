"""Unit tests for QwenTtsProvider (core.qwen_tts) runner execution, mode routing, and fail-closed guards."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from uuid import uuid4

from backend.core.errors import ApiError
from backend.domains.settings.repo import MemorySettingsRepo
from backend.engine.archived_media import media_collection
from backend.engine.contracts import ProviderContext
from backend.engine.providers.core import QwenTtsProvider


def _make_wav_bytes(num_samples: int = 160, sample_rate: int = 16000) -> bytes:
    data = b"\x00\x00" * num_samples
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(data),
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        sample_rate,
        sample_rate * 2,
        2,
        16,
        b"data",
        len(data),
    )
    return header + data


FAKE_RUNNER_CODE = """\
import json
import os
import struct
import sys
from pathlib import Path

req = json.loads(sys.stdin.buffer.read().decode("utf-8"))
capture = os.environ.get("FAKE_CAPTURE_PATH")
mode = req.get("text", "")
if mode == "__EXIT_FAIL__":
    sys.stderr.write("simulated runner crash\\n")
    raise SystemExit(2)
if mode == "__BAD_JSON__":
    sys.stdout.write("not-json\\n")
    raise SystemExit(0)
if mode == "__WRONG_PATH__":
    sys.stdout.write(json.dumps({"audioPath": str(Path(req["outputPath"]).with_name("other.wav"))}) + "\\n")
    raise SystemExit(0)
out = Path(req["outputPath"])
out.parent.mkdir(parents=True, exist_ok=True)
if mode == "__BAD_WAV__":
    out.write_bytes(b"not-a-wav-file")
else:
    data = b"\\x00\\x00" * 160
    header = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(data), b"WAVE", b"fmt ", 16, 1, 1, 16000, 32000, 2, 16, b"data", len(data))
    out.write_bytes(header + data)
if "capture.json" in str(out.parent.parent):
    pass
# Echo request next to runner for test inspection
Path(sys.argv[0]).with_suffix(".last_request.json").write_text(json.dumps(req, ensure_ascii=False), encoding="utf-8")
sys.stdout.write(json.dumps({"audioPath": str(out)}, ensure_ascii=False) + "\\n")
"""


class QwenTtsProviderTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.artifacts_root = self.root / "artifacts"
        self.artifacts_root.mkdir(parents=True, exist_ok=True)
        self.model_dir = self.root / "models" / "Qwen3-TTS-12Hz-1.7B-CustomVoice"
        self.model_dir.mkdir(parents=True, exist_ok=True)
        self.runner_path = self.root / "fake_qwen_runner.py"
        self.runner_path.write_text(FAKE_RUNNER_CODE, encoding="utf-8")
        self.settings_repo = MemorySettingsRepo()
        await self.settings_repo.put_checked(
            "qwen-tts",
            0,
            {
                "enabled": True,
                "pythonPath": sys.executable,
                "runnerPath": str(self.runner_path),
                "modelPath": str(self.model_dir),
                "device": "cpu",
                "timeoutSeconds": 30,
            },
        )
        self.provider = QwenTtsProvider(settings_repo=self.settings_repo, artifacts_root=self.artifacts_root)

    async def asyncTearDown(self) -> None:
        self._tmp.cleanup()

    def _last_request(self) -> dict:
        return json.loads(self.runner_path.with_suffix(".last_request.json").read_text(encoding="utf-8"))

    def _ctx(
        self,
        *,
        run_id=None,
        inputs=None,
        config=None,
        output_ports=({"key": "audio", "type": "audio_list"},),
    ) -> ProviderContext:
        return ProviderContext(
            run_id=run_id or uuid4(),
            step_id="tts_step",
            item_key="single",
            inputs=inputs or {},
            config=config or {},
            cancel_event=asyncio.Event(),
            output_ports=output_ports,
        )

    async def test_unconfigured_and_disabled_fail_closed(self) -> None:
        bare = QwenTtsProvider()
        res = await bare.execute(self._ctx(inputs={"text": "你好"}))
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.error_code, "QWEN_TTS_NOT_CONFIGURED")

        await self.settings_repo.put_checked(
            "qwen-tts",
            1,
            {
                "enabled": False,
                "pythonPath": sys.executable,
                "runnerPath": str(self.runner_path),
                "modelPath": str(self.model_dir),
                "device": "cpu",
                "timeoutSeconds": 30,
            },
        )
        disabled = await self.provider.execute(self._ctx(inputs={"text": "你好"}))
        self.assertEqual(disabled.status, "failed")
        self.assertEqual(disabled.error_code, "QWEN_TTS_DISABLED")

    async def test_validate_config_rejects_out_of_bounds_values(self) -> None:
        for bad in (
            {"mode": "invalid"},
            {"seed": True},
            {"topK": 0},
            {"topP": 1.5},
            {"temperature": 0.05},
            {"repetitionPenalty": 0.5},
            {"maxNewTokens": 128},
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ApiError) as caught:
                    await self.provider.validate_config(bad)
                self.assertEqual(caught.exception.code, "QWEN_TTS_INVALID_CONFIG")

    async def test_custom_voice_executes_runner_and_archives_wav(self) -> None:
        run_id = uuid4()
        outcome = await self.provider.execute(
            self._ctx(
                run_id=run_id,
                inputs={"text": "雨夜里，黑猫推开了窗。", "voice": "vivian"},
                config={
                    "mode": "custom_voice",
                    "language": "Chinese",
                    "instruct": "低沉缓慢",
                    "seed": 42,
                    "topK": 20,
                    "topP": 0.8,
                    "temperature": 0.7,
                    "repetitionPenalty": 1.1,
                    "maxNewTokens": 1024,
                },
            )
        )
        self.assertEqual(outcome.status, "completed", outcome.error_message)
        self.assertIn("audio", outcome.outputs)
        items = outcome.outputs["audio"]["items"]
        self.assertEqual(len(items), 1)
        filename = items[0]["filename"]
        archived = self.artifacts_root / str(run_id) / "outputs" / "media" / filename
        self.assertTrue(archived.is_file())
        self.assertTrue(archived.read_bytes().startswith(b"RIFF"))

        req = self._last_request()
        self.assertEqual(req["text"], "雨夜里，黑猫推开了窗。")
        self.assertEqual(req["mode"], "custom_voice")
        self.assertEqual(req["voice"], "vivian")
        self.assertEqual(req["language"], "Chinese")
        self.assertEqual(req["instruct"], "低沉缓慢")
        self.assertEqual(req["seed"], 42)
        self.assertEqual(req["topK"], 20)
        self.assertEqual(req["topP"], 0.8)
        self.assertEqual(req["temperature"], 0.7)
        self.assertEqual(req["repetitionPenalty"], 1.1)
        self.assertEqual(req["maxNewTokens"], 1024)

    async def test_auto_mode_routes_voice_clone_and_voice_design_and_blocks_escape(self) -> None:
        run_id = uuid4()
        ref_dir = self.artifacts_root / str(run_id) / "inputs" / "files"
        ref_dir.mkdir(parents=True, exist_ok=True)
        ref_file = ref_dir / "ref.wav"
        ref_file.write_bytes(_make_wav_bytes())

        # auto + reference_audio -> voice_clone
        res_clone = await self.provider.execute(
            self._ctx(
                run_id=run_id,
                inputs={
                    "text": "克隆测试",
                    "mode": "auto",
                    "reference_audio": [str(ref_file)],
                    "reference_text": "参考原句",
                    "voice_description": "这段描述在有参考音频时不抢占 clone",
                },
                output_ports=({"key": "result", "type": "audio_list"},),
            )
        )
        self.assertEqual(res_clone.status, "completed", res_clone.error_message)
        self.assertIn("result", res_clone.outputs)
        req_clone = self._last_request()
        self.assertEqual(req_clone["mode"], "voice_clone")
        self.assertEqual(Path(req_clone["referenceAudioPath"]).resolve(), ref_file.resolve())
        self.assertEqual(req_clone["referenceText"], "参考原句")

        # auto + voice_description (no ref audio) -> voice_design
        res_design = await self.provider.execute(
            self._ctx(
                run_id=run_id,
                inputs={"text": "设计音色测试", "mode": "auto", "voice_description": "清脆明亮的女声"},
            )
        )
        self.assertEqual(res_design.status, "completed", res_design.error_message)
        req_design = self._last_request()
        self.assertEqual(req_design["mode"], "voice_design")
        self.assertEqual(req_design["instruct"], "清脆明亮的女声")

        # voice_clone without reference_audio fails closed
        missing_ref = await self.provider.execute(
            self._ctx(run_id=run_id, inputs={"text": "缺参考音频", "mode": "voice_clone"})
        )
        self.assertEqual(missing_ref.status, "failed")
        self.assertEqual(missing_ref.error_code, "QWEN_TTS_INVALID_INPUT")

        # reference_audio outside current run archive fails closed
        outside = self.root / "outside.wav"
        outside.write_bytes(_make_wav_bytes())
        escaped = await self.provider.execute(
            self._ctx(
                run_id=run_id,
                inputs={"text": "越界参考音频", "mode": "voice_clone", "reference_audio": [str(outside)]},
            )
        )
        self.assertEqual(escaped.status, "failed")
        self.assertEqual(escaped.error_code, "QWEN_TTS_INVALID_INPUT")

        # archived media collection reference from same run succeeds
        same_run_media = media_collection("audio", [res_design.outputs["audio"]["items"][0]["filename"]], run_id)
        res_archived_ref = await self.provider.execute(
            self._ctx(
                run_id=run_id,
                inputs={"text": "引用同运行输出音频", "mode": "voice_clone", "reference_audio": same_run_media},
            )
        )
        self.assertEqual(res_archived_ref.status, "completed", res_archived_ref.error_message)

    async def test_runner_errors_and_invalid_outputs_fail_closed(self) -> None:
        run_id = uuid4()
        media_dir = self.artifacts_root / str(run_id) / "outputs" / "media"

        for marker, expected_code in (
            ("__EXIT_FAIL__", "QWEN_TTS_PROCESS_FAILED"),
            ("__BAD_JSON__", "QWEN_TTS_INVALID_OUTPUT"),
            ("__WRONG_PATH__", "QWEN_TTS_INVALID_OUTPUT"),
            ("__BAD_WAV__", "QWEN_TTS_INVALID_OUTPUT"),
        ):
            with self.subTest(marker=marker):
                res = await self.provider.execute(self._ctx(run_id=run_id, inputs={"text": marker}))
                self.assertEqual(res.status, "failed")
                self.assertEqual(res.error_code, expected_code)

        # No corrupt WAV should remain in outputs/media
        leftovers = list(media_dir.glob("*.wav")) if media_dir.exists() else []
        self.assertEqual(leftovers, [])

    async def test_inputs_forward_instruct_and_sampling_params_over_config(self) -> None:
        run_id = uuid4()
        res = await self.provider.execute(
            self._ctx(
                run_id=run_id,
                config={"mode": "custom_voice", "temperature": 1.2, "instruct": "旧配置语气"},
                inputs={
                    "text": "整段自然旁白测试。",
                    "voice": "dylan",
                    "instruct": "像跟身边人聊天一样自然地说，语速稍慢，不播音腔",
                    "seed": 20261108,
                    "top_k": 20,
                    "top_p": 0.95,
                    "temperature": 0.7,
                    "repetition_penalty": 1.05,
                    "max_new_tokens": 4096,
                },
            )
        )
        self.assertEqual(res.status, "completed", res.error_message)
        req = self._last_request()
        self.assertEqual(req["instruct"], "像跟身边人聊天一样自然地说，语速稍慢，不播音腔")
        self.assertEqual(req["seed"], 20261108)
        self.assertEqual(req["topK"], 20)
        self.assertEqual(req["topP"], 0.95)
        self.assertEqual(req["temperature"], 0.7)
        self.assertEqual(req["repetitionPenalty"], 1.05)
        self.assertEqual(req["maxNewTokens"], 4096)


if __name__ == "__main__":
    unittest.main()
