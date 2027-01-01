"""Unit tests for native Vox backend (vox_audio, vox_assets, vox_backend, sidechain compose)."""
from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import wave

import numpy as np
from PIL import Image

from backend.core.errors import ApiError
from backend.domains.packages.story_video_compose import build_story_ffmpeg_args
from backend.domains.packages.vox_assets import (
    extract_alpha_cutout,
    make_depth_pair,
    make_grain_tile,
    prepare_full_frame,
)
from backend.domains.packages.vox_audio import (
    generate_vox_sfx_pack,
    mix_vox_master_audio,
    parse_ebur128_stats,
    prepare_vox_narration,
)
from backend.domains.packages.vox_backend import (
    VOX_TEMPLATE_VERSION,
    build_auto_vox_spec,
    collect_vox_spec_warnings,
    render_vox_video,
    resolve_spec_assets,
)


def _write_test_wav(path: Path, sr: int = 48000) -> None:
    """Create a 3-sentence WAV with generous silence gaps."""
    tone = lambda freq, sec: (0.4 * np.sin(2.0 * np.pi * freq * np.arange(int(sec * sr)) / sr)).astype(np.float32)
    sil = lambda sec: np.zeros(int(sec * sr), dtype=np.float32)
    audio = np.concatenate([tone(320.0, 0.4), sil(0.9), tone(400.0, 0.4), sil(0.9), tone(480.0, 0.4)])
    pcm = np.clip(audio * 32767.0, -32768, 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


class StoryVideoVoxBackendTests(unittest.IsolatedAsyncioTestCase):
    def test_generate_vox_sfx_pack_produces_12_clean_wavs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sfx_dir = Path(tmp) / "sfx"
            paths = generate_vox_sfx_pack(sfx_dir)
            self.assertEqual(len(paths), 12)
            for name, p in paths.items():
                self.assertTrue(p.is_file() and p.stat().st_size > 1000, name)
                with wave.open(str(p), "rb") as wf:
                    self.assertEqual(wf.getframerate(), 48000)
                    raw = wf.readframes(wf.getnframes())
                    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                    self.assertFalse(np.isnan(samples).any(), name)
                    self.assertGreater(float(np.max(np.abs(samples))), 0.05, name)

    def test_prepare_vox_narration_tightens_dead_air_and_keeps_elderly_pauses(self) -> None:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("ffmpeg not installed in PATH")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "raw.wav"
            dst = root / "paced.wav"
            _write_test_wav(src)
            timings = prepare_vox_narration(ffmpeg, src, dst, fps=25, max_gap=0.48, dramatic_sentences={2}, dramatic_gap=0.65)
            self.assertTrue(dst.is_file())
            self.assertEqual(timings["segmentCount"], 3)
            # 0.9s gaps tightened to ~0.65s (dramatic sentence 2) and ~0.48s (normal sentence 3)
            self.assertAlmostEqual(timings["segments"][0]["gapAfterSec"], 0.65, delta=0.05)
            self.assertAlmostEqual(timings["segments"][1]["gapAfterSec"], 0.48, delta=0.05)
            self.assertGreater(timings["totalFrames"], 25)

    def test_parse_ebur128_stats(self) -> None:
        sample = """
        [Parsed_ebur128_0] Summary:
          Integrated loudness:
            I:         -16.2 LUFS
          True peak:
            Peak:       -1.3 dBFS
        """
        lufs, tp = parse_ebur128_stats(sample)
        self.assertEqual(lufs, -16.2)
        self.assertEqual(tp, -1.3)

    def test_ffmpeg_compose_supports_optional_bgm_sidechain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script_no_sc = root / "no_sc.ffscript"
            build_story_ffmpeg_args(
                ffmpeg="ffmpeg",
                image_paths=[root / "f1.png"],
                image_durations=[2.0],
                narration_paths=[root / "v.wav"],
                bgm_path=root / "bgm.wav",
                bgm_volume=0.25,
                total_duration=2.0,
                width=720,
                height=1280,
                fps=25,
                motion="cinematic",
                transition="cut",
                ass_filename=None,
                output_path=root / "a.mp4",
                filter_script_path=script_no_sc,
                bgm_sidechain=False,
            )
            self.assertNotIn("sidechaincompress", script_no_sc.read_text(encoding="utf-8"))

            script_sc = root / "sc.ffscript"
            build_story_ffmpeg_args(
                ffmpeg="ffmpeg",
                image_paths=[root / "f1.png"],
                image_durations=[2.0],
                narration_paths=[root / "v.wav"],
                bgm_path=root / "bgm.wav",
                bgm_volume=0.25,
                total_duration=2.0,
                width=720,
                height=1280,
                fps=25,
                motion="cinematic",
                transition="cut",
                ass_filename=None,
                output_path=root / "b.mp4",
                filter_script_path=script_sc,
                bgm_sidechain=True,
            )
            self.assertIn("sidechaincompress=threshold=0.025:ratio=7.5:attack=15:release=420:makeup=1", script_sc.read_text(encoding="utf-8"))

    def test_vox_assets_pure_pil_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Studio light backdrop with centered dark square prop
            arr = np.full((300, 300, 3), [244, 241, 234], dtype=np.uint8)
            arr[80:220, 90:210] = [180, 120, 40]
            src = root / "prop.png"
            Image.fromarray(arr, mode="RGB").save(src)

            grain = make_grain_tile(root / "grain.png", width=64, height=96)
            self.assertTrue(grain.is_file())

            full = prepare_full_frame(src, root / "full.png", width=180, height=320)
            with Image.open(full) as full_im:
                self.assertEqual(full_im.size, (180, 320))

            cutout = extract_alpha_cutout(src, root / "cutout.png", target_h=120)
            with Image.open(cutout) as cut_im:
                self.assertEqual(cut_im.mode, "RGBA")
                self.assertEqual(cut_im.height, 120)

            # Pre-transparent RGBA PNGs must keep their alpha channel untouched
            rgba_arr = np.zeros((160, 160, 4), dtype=np.uint8)
            rgba_arr[30:130, 40:120] = [210, 160, 50, 255]
            rgba_src = root / "rgba_prop.png"
            Image.fromarray(rgba_arr, mode="RGBA").save(rgba_src)
            rgba_out = extract_alpha_cutout(rgba_src, root / "rgba_cutout.png", target_h=100)
            with Image.open(rgba_out) as rc:
                self.assertEqual(rc.mode, "RGBA")
                self.assertEqual(rc.getpixel((0, 0))[3], 255)  # tightly cropped
                self.assertEqual(rc.size, (80, 100))

            fg, bg = make_depth_pair(src, root / "fg.png", root / "bg.png", width=180, height=320)
            with Image.open(fg) as fg_im:
                self.assertEqual(fg_im.mode, "RGBA")
            with Image.open(bg) as bg_im:
                self.assertEqual(bg_im.size, (180, 320))

    def test_make_depth_pair_without_rembg_stays_sharp_and_transparent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # High-contrast alternating vertical stripes at the top band so blur/darkening is caught immediately
            arr = np.zeros((320, 180, 3), dtype=np.uint8)
            arr[:, ::2] = [240, 235, 220]
            arr[:, 1::2] = [25, 30, 40]
            src = root / "striped.png"
            Image.fromarray(arr, mode="RGB").save(src)
            import os
            with patch.dict(os.environ, {"VOX_REMBG_CMD": ""}, clear=False):
                fg, bg = make_depth_pair(src, root / "fg.png", root / "bg.png", width=180, height=320)
            with Image.open(fg) as fg_im:
                self.assertEqual(fg_im.mode, "RGBA")
                fg_alpha = np.asarray(fg_im.split()[3], dtype=np.uint8)
                self.assertEqual(int(fg_alpha.max()), 0)
            with Image.open(bg) as bg_im:
                bg_arr = np.asarray(bg_im, dtype=np.uint8)
                self.assertTrue(np.array_equal(bg_arr, arr))

    def test_build_auto_vox_spec_is_eye_friendly_and_complete(self) -> None:
        spec = build_auto_vox_spec(
            title="测试拆局",
            fps=25,
            total_frames=250,
            width=1080,
            height=1920,
            frame_ids=["f01", "f02", "f03", "f04"],
            frame_texts=["第一句", "第二句", "第三句", "第四句"],
            prop_names=["brass_weight"],
            cue_texts=["第一句", "第二句", "第三句", "第四句"],
            has_bgm=True,
            bgm_volume=0.30,
            bgm_sidechain=True,
            style_preset="Vox报刊拼贴",
        )
        self.assertEqual(spec["confetti"]["enabled"], False)
        self.assertTrue(spec["bgmSidechain"])
        self.assertEqual(spec["shots"][0]["kind"], "hook_25d")
        self.assertEqual(spec["shots"][-1]["kind"], "scrapbook_ending")
        self.assertEqual(sum(s["dur"] for s in spec["shots"]), 250)
        for s in spec["shots"]:
            self.assertNotIn("shakeAt", s)
        self.assertTrue(any(s.get("props") for s in spec["shots"]))

    def test_resolve_spec_assets_expands_logical_refs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_img = root / "src.png"
            Image.new("RGB", (200, 300), (120, 60, 40)).save(src_img)
            active = root / "active"
            active.mkdir()
            spec = {
                "shots": [
                    {"id": "s1", "src": "frame:f01", "props": [{"src": "prop:weight"}]},
                ],
            }
            resolved = resolve_spec_assets(
                spec,
                frame_map={"f01": src_img},
                prop_map={"weight": src_img},
                active_dir=active,
                width=180,
                height=320,
            )
            self.assertEqual(resolved["shots"][0]["src"], "full/f01.png")
            self.assertEqual(resolved["shots"][0]["props"][0]["src"], "props/weight.png")
            self.assertTrue((active / "full/f01.png").is_file())
            self.assertTrue((active / "props/weight.png").is_file())

    async def test_render_vox_video_fails_closed_when_remotion_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch("backend.domains.packages.vox_backend.resolve_vox_remotion_dir", return_value=None):
                with self.assertRaises(ApiError) as ctx:
                    await render_vox_video(
                        ffmpeg="ffmpeg",
                        image_paths=[],
                        frame_ids=[],
                        frame_texts=[],
                        narration_paths=[root / "n.wav"],
                        bgm_path=None,
                        prop_paths={},
                        cue_texts=[],
                        output_path=root / "out.mp4",
                        work_dir=root,
                    )
            self.assertEqual(ctx.exception.code, "VOX_BACKEND_UNAVAILABLE")

    async def test_render_vox_video_invokes_remotion_with_isolated_props_and_public_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_rem = root / "remotion"
            (fake_rem / "node_modules" / ".bin").mkdir(parents=True)
            (fake_rem / "node_modules" / ".bin" / "remotion.cmd").write_text("@echo off\n", encoding="utf-8")
            img = root / "f01.png"
            Image.new("RGB", (200, 300), (200, 180, 150)).save(img)
            narr = root / "n.wav"
            _write_test_wav(narr)
            captured_cmds: list[list[str]] = []

            async def fake_run_process(cmd, cwd=None, timeout_seconds=None):
                captured_cmds.append(list(cmd))
                # Write fake wav for ffmpeg transcode and fake mp4 for remotion render
                if cmd and cmd[-1].endswith("narration.wav"):
                    Path(cmd[-1]).write_bytes(narr.read_bytes())
                for token in cmd:
                    if token.endswith("vox_raw.mp4"):
                        Path(token).write_bytes(b"\x00\x00\x00\x18ftypmp42fake")
                return 0, b"", b""

            async def fake_mix(*args, **kwargs):
                Path(args[4]).write_bytes(b"\x00\x00\x00\x18ftypmp42final")
                return {"integratedLufs": -16.1, "truePeakDbfs": -1.4, "blackFrameCount": 0}

            with patch("backend.domains.packages.vox_backend.resolve_vox_remotion_dir", return_value=fake_rem), \
                 patch("backend.domains.packages.vox_backend.run_process", side_effect=fake_run_process), \
                 patch("backend.domains.packages.vox_backend.mix_vox_master_audio", side_effect=fake_mix):
                result = await render_vox_video(
                    ffmpeg="ffmpeg",
                    image_paths=[img],
                    frame_ids=["f01"],
                    frame_texts=["第一句文案"],
                    narration_paths=[narr],
                    bgm_path=None,
                    prop_paths={},
                    cue_texts=["第一句文案"],
                    output_path=root / "final.mp4",
                    work_dir=root / "work",
                    width=180,
                    height=320,
                    fps=25,
                    vox_narration_pacing=False,
                    title="单镜测试",
                    style_preset="Vox报刊拼贴",
                )
            # Verify remotion was called with isolated --props and --public-dir
            rem_cmd = [c for c in captured_cmds if "vox_entry.ts" in " ".join(c)][0]
            self.assertTrue(any(t.startswith("--props=") for t in rem_cmd))
            self.assertTrue(any(t.startswith("--public-dir=") for t in rem_cmd))
            props_path = Path([t.split("=", 1)[1] for t in rem_cmd if t.startswith("--props=")][0])
            props_data = json.loads(props_path.read_text(encoding="utf-8"))
            self.assertEqual(props_data["spec"]["shots"][0]["kind"], "hook_25d")
            self.assertEqual(result["exportBackend"], "vox")
            self.assertEqual(result["templateVersion"], VOX_TEMPLATE_VERSION)
            self.assertEqual(result["integratedLufs"], -16.1)

    def test_collect_vox_spec_warnings_flags_silently_ignored_fields(self) -> None:
        clean = {
            "shots": [
                {"id": "s01", "kind": "hook_25d", "layerMotion": {}, "tilt3d": {}},
                {"id": "s02", "kind": "depth_title", "layerMotion": {}, "tilt3d": {}},
            ],
        }
        self.assertEqual(collect_vox_spec_warnings(clean), [])
        self.assertEqual(collect_vox_spec_warnings(None), [])

        spec = {
            "chrome": "inline",
            "shots": [
                {"id": "s01", "kind": "full_callout", "layerMotion": {}, "tilt3d": {}},
                {"id": "s02", "kind": "bar_compare", "layerMotion": {}},
                {"id": "s03", "kind": "hook_25d", "tilt3d": {}},
            ],
        }
        warnings = collect_vox_spec_warnings(spec)
        self.assertEqual(
            [(w["code"], w.get("shotId")) for w in warnings],
            [
                ("invalid_chrome", None),
                ("ignored_layer_motion", "s01"),
                ("ignored_tilt3d", "s01"),
                ("ignored_layer_motion", "s02"),
            ],
        )
        for w in warnings[1:]:
            self.assertIn("kind", w)
            self.assertTrue(w["message"])

    def test_build_auto_vox_spec_stays_chrome_free(self) -> None:
        spec = build_auto_vox_spec(
            title="无 chrome",
            fps=25,
            total_frames=75,
            width=1080,
            height=1920,
            frame_ids=["f01"],
            frame_texts=["第一句"],
            prop_names=[],
            cue_texts=["第一句"],
            has_bgm=False,
            bgm_volume=0.3,
            bgm_sidechain=False,
            style_preset="Vox报刊拼贴",
        )
        self.assertNotIn("chrome", spec)

    async def test_render_vox_video_honours_explicit_chrome_and_reports_warnings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_rem = root / "remotion"
            (fake_rem / "node_modules" / ".bin").mkdir(parents=True)
            (fake_rem / "node_modules" / ".bin" / "remotion.cmd").write_text("@echo off\n", encoding="utf-8")
            img = root / "f01.png"
            Image.new("RGB", (200, 300), (200, 180, 150)).save(img)
            narr = root / "n.wav"
            _write_test_wav(narr)
            captured_cmds: list[list[str]] = []

            async def fake_run_process(cmd, cwd=None, timeout_seconds=None):
                captured_cmds.append(list(cmd))
                if cmd and cmd[-1].endswith("narration.wav"):
                    Path(cmd[-1]).write_bytes(narr.read_bytes())
                for token in cmd:
                    if token.endswith("vox_raw.mp4"):
                        Path(token).write_bytes(b"\x00\x00\x00\x18ftypmp42fake")
                return 0, b"", b""

            async def fake_mix(*args, **kwargs):
                Path(args[4]).write_bytes(b"\x00\x00\x00\x18ftypmp42final")
                return {"integratedLufs": -16.0, "truePeakDbfs": -1.5, "blackFrameCount": 0}

            chrome = {"header": False, "footer": False, "badge": "corner"}
            vox_spec = {
                "title": "chrome 显式测试",
                "chrome": chrome,
                "shots": [
                    {
                        "id": "s01",
                        "kind": "full_callout",
                        "from": 0,
                        "dur": 25,
                        "headerLabel": "开场",
                        "src": "frame:f01",
                        "layerMotion": {},
                    }
                ],
            }

            with patch("backend.domains.packages.vox_backend.resolve_vox_remotion_dir", return_value=fake_rem), \
                 patch("backend.domains.packages.vox_backend.run_process", side_effect=fake_run_process), \
                 patch("backend.domains.packages.vox_backend.mix_vox_master_audio", side_effect=fake_mix):
                result = await render_vox_video(
                    ffmpeg="ffmpeg",
                    image_paths=[img],
                    frame_ids=["f01"],
                    frame_texts=["第一句文案"],
                    narration_paths=[narr],
                    bgm_path=None,
                    prop_paths={},
                    cue_texts=["第一句文案"],
                    output_path=root / "final.mp4",
                    work_dir=root / "work",
                    width=180,
                    height=320,
                    fps=25,
                    vox_narration_pacing=False,
                    vox_spec=vox_spec,
                )

            rem_cmd = [c for c in captured_cmds if "vox_entry.ts" in " ".join(c)][0]
            props_path = Path([t.split("=", 1)[1] for t in rem_cmd if t.startswith("--props=")][0])
            props_spec = json.loads(props_path.read_text(encoding="utf-8"))["spec"]
            self.assertEqual(props_spec["chrome"], chrome)
            self.assertEqual(
                [w["code"] for w in result["specWarnings"]],
                ["ignored_layer_motion"],
            )

    async def test_render_vox_video_passes_chrome_into_auto_spec(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_rem = root / "remotion"
            (fake_rem / "node_modules" / ".bin").mkdir(parents=True)
            (fake_rem / "node_modules" / ".bin" / "remotion.cmd").write_text("@echo off\n", encoding="utf-8")
            img = root / "f01.png"
            Image.new("RGB", (200, 300), (200, 180, 150)).save(img)
            narr = root / "n.wav"
            _write_test_wav(narr)
            captured_cmds: list[list[str]] = []

            async def fake_run_process(cmd, cwd=None, timeout_seconds=None):
                captured_cmds.append(list(cmd))
                if cmd and cmd[-1].endswith("narration.wav"):
                    Path(cmd[-1]).write_bytes(narr.read_bytes())
                for token in cmd:
                    if token.endswith("vox_raw.mp4"):
                        Path(token).write_bytes(b"\x00\x00\x00\x18ftypmp42fake")
                return 0, b"", b""

            async def fake_mix(*args, **kwargs):
                Path(args[4]).write_bytes(b"\x00\x00\x00\x18ftypmp42final")
                return {"integratedLufs": -16.0, "truePeakDbfs": -1.5, "blackFrameCount": 0}

            chrome = {"header": False, "badge": "corner"}
            with patch("backend.domains.packages.vox_backend.resolve_vox_remotion_dir", return_value=fake_rem), \
                 patch("backend.domains.packages.vox_backend.run_process", side_effect=fake_run_process), \
                 patch("backend.domains.packages.vox_backend.mix_vox_master_audio", side_effect=fake_mix):
                result = await render_vox_video(
                    ffmpeg="ffmpeg",
                    image_paths=[img],
                    frame_ids=["f01"],
                    frame_texts=["第一句文案"],
                    narration_paths=[narr],
                    bgm_path=None,
                    prop_paths={},
                    cue_texts=["第一句文案"],
                    output_path=root / "final.mp4",
                    work_dir=root / "work",
                    width=180,
                    height=320,
                    fps=25,
                    vox_narration_pacing=False,
                    vox_spec={"chrome": chrome},
                )

            rem_cmd = [c for c in captured_cmds if "vox_entry.ts" in " ".join(c)][0]
            props_path = Path([t.split("=", 1)[1] for t in rem_cmd if t.startswith("--props=")][0])
            props_spec = json.loads(props_path.read_text(encoding="utf-8"))["spec"]
            self.assertEqual(props_spec["chrome"], chrome)
            self.assertEqual(props_spec["shots"][0]["kind"], "hook_25d")
            self.assertEqual(result["specWarnings"], [])

    async def test_mix_vox_master_audio_declares_mp4_container_before_output(self) -> None:
        """The mux step writes into ``<target>.mp4.part``; ffmpeg cannot infer the container."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / "vox_raw.mp4"
            raw.write_bytes(b"\x00\x00\x00\x18ftypmp42fake")
            narr = root / "n.wav"
            _write_test_wav(narr)
            out = root / "story.mp4.part"
            captured: list[list[str]] = []

            async def fake_run_process(cmd, cwd=None, timeout_seconds=None):
                captured.append(list(cmd))
                if cmd[0] == "ffmpeg" and "ebur128=peak=true" not in cmd:
                    Path(cmd[-1]).write_bytes(b"\x00\x00\x00\x18ftypmp42mixed")
                return 0, b"", b""

            with patch("backend.domains.packages.vox_audio.run_process", side_effect=fake_run_process):
                await mix_vox_master_audio(
                    "ffmpeg", raw, narr, None, out, duration_sec=2.0,
                )

            mux_cmd = [c for c in captured if "ebur128=peak=true" not in c][0]
            self.assertEqual(mux_cmd[-1], str(out))
            self.assertEqual(mux_cmd[-3:], ["-f", "mp4", str(out)])

    async def test_mix_vox_master_audio_writes_partial_named_target_with_real_ffmpeg(self) -> None:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("ffmpeg not installed in PATH")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / "vox_raw.mp4"
            code = subprocess.run(
                [
                    ffmpeg, "-nostdin", "-v", "error", "-y",
                    "-f", "lavfi", "-i", "color=c=black:s=160x240:r=25",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
                    "-t", "1.5", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", str(raw),
                ],
                capture_output=True,
            ).returncode
            self.assertEqual(code, 0)
            narr = root / "n.wav"
            _write_test_wav(narr)
            out = root / "story.mp4.part"
            stats = await mix_vox_master_audio(
                ffmpeg, raw, narr, None, out, duration_sec=1.5,
            )
            self.assertTrue(out.is_file() and out.stat().st_size > 0)
            self.assertIn(b"ftyp", out.read_bytes()[:64])
            self.assertIsInstance(stats["blackFrameCount"], int)

    def test_kinetic_story_caption_zindex_above_all_transitions(self) -> None:
        """Caption overlay must stay above every transition overlay so cuts never slice subtitles."""
        import re

        vox_kit_path = Path(__file__).resolve().parents[1] / "backend/domains/packages/vox_templates/VoxKit.tsx"
        source = vox_kit_path.read_text(encoding="utf-8")

        def extract_zindex(component_name: str) -> int:
            marker = f"export const {component_name}:"
            start = source.index(marker)
            next_export = source.find("\nexport ", start + len(marker))
            body = source[start:next_export if next_export != -1 else len(source)]
            m = re.search(r"\bzIndex\s*:\s*(\d+)\b", body)
            self.assertIsNotNone(m, f"zIndex missing for {component_name}")
            return int(m.group(1))

        caption_z = extract_zindex("KineticStoryCaption")
        for transition in (
            "FlashCut",
            "TearWipeTransition",
            "WhipTransition",
            "PaperSlideTransition",
            "PaperMaskWipe",
        ):
            self.assertGreater(
                caption_z,
                extract_zindex(transition),
                f"KineticStoryCaption zIndex ({caption_z}) must exceed {transition}",
            )

    def test_resolve_spec_assets_keeps_distinct_chinese_prop_names(self) -> None:
        """Non-ASCII prop names must not collapse onto the same ``props/prop.png`` file."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p1 = root / "fusing.png"
            p2 = root / "redsilk.png"
            Image.new("RGB", (80, 80), (220, 220, 220)).save(p1)
            Image.new("RGB", (80, 80), (170, 30, 30)).save(p2)
            spec = {
                "shots": [
                    {
                        "id": "s07",
                        "kind": "evidence_desk",
                        "evidenceDesk": {
                            "left": {"propSrc": "prop:无纺热胶衬"},
                            "right": {"propSrc": "prop:红绸里衬"},
                        },
                    }
                ]
            }
            resolved = resolve_spec_assets(
                spec,
                frame_map={},
                prop_map={"无纺热胶衬": p1, "红绸里衬": p2},
                active_dir=root / "active",
                width=180,
                height=320,
            )
            left_rel = resolved["shots"][0]["evidenceDesk"]["left"]["propSrc"]
            right_rel = resolved["shots"][0]["evidenceDesk"]["right"]["propSrc"]
            self.assertNotEqual(left_rel, right_rel)
            left_img = Image.open(root / "active" / left_rel).convert("RGB")
            right_img = Image.open(root / "active" / right_rel).convert("RGB")
            # Left is light gray, right is red — they must not overwrite each other
            self.assertGreater(left_img.getpixel((40, 40))[2], 150)
            self.assertLess(right_img.getpixel((40, 40))[2], 80)

    async def test_upload_mcp_media_allows_20mib_and_rejects_over_limit(self) -> None:
        """2-minute 48 kHz mono WAV (~11.5 MiB) must upload; >20 MiB must fail cleanly."""
        import base64
        from types import SimpleNamespace
        from backend.contracts.package_mcp_helpers import _MAX_MCP_UPLOAD_BYTES, _upload_mcp_media
        from backend.core.security import Principal

        self.assertEqual(_MAX_MCP_UPLOAD_BYTES, 20 * 1024 * 1024)
        principal = Principal(user_id="u1", username="u1", role="user", enabled=True, package_ids=("story_video",))

        captured = {}

        class FakeAssetService:
            async def upload_asset(self, **kwargs):
                captured["size"] = len(kwargs["raw_bytes"])
                return SimpleNamespace(model_dump=lambda mode="json": {"assetId": kwargs["asset_id"], "size": captured["size"]})

        # 12 MiB WAV-sized payload succeeds
        payload_12m = base64.b64encode(b"\x00" * (12 * 1024 * 1024)).decode("ascii")
        out = await _upload_mcp_media(
            arguments={"fileName": "narr.wav", "contentBase64": payload_12m, "kind": "audio"},
            project="default",
            principal=principal,
            asset_service=FakeAssetService(),
        )
        self.assertEqual(out["size"], 12 * 1024 * 1024)

        # 20 MiB + 1 byte fails with INVALID_REQUEST mentioning 20 MiB
        payload_over = base64.b64encode(b"\x00" * (_MAX_MCP_UPLOAD_BYTES + 1)).decode("ascii")
        with self.assertRaises(ApiError) as ctx:
            await _upload_mcp_media(
                arguments={"fileName": "huge.wav", "contentBase64": payload_over, "kind": "audio"},
                project="default",
                principal=principal,
                asset_service=FakeAssetService(),
            )
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("20 MiB", ctx.exception.message)

    async def test_render_vox_video_offloads_auto_preprocessing_off_event_loop(self) -> None:
        """Auto-mode asset/audio preprocessing must run in worker threads so run lease heartbeats keep ticking."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_rem = root / "remotion"
            (fake_rem / "node_modules" / ".bin").mkdir(parents=True)
            (fake_rem / "node_modules" / ".bin" / "remotion.cmd").write_text("@echo off\n", encoding="utf-8")
            img = root / "f01.png"
            Image.new("RGB", (64, 64), (180, 160, 140)).save(img)
            prop = root / "prop.png"
            Image.new("RGB", (64, 64), (100, 80, 60)).save(prop)
            narr = root / "n.wav"
            _write_test_wav(narr)
            bgm = root / "bgm.wav"
            _write_test_wav(bgm)

            main_tid = threading.get_ident()
            observed_tids: dict[str, int] = {}

            def _slow_sync(name: str, ret):
                def _fn(*args, **kwargs):
                    observed_tids[name] = threading.get_ident()
                    time.sleep(0.06)
                    return ret
                return _fn

            async def fake_run_process(cmd, cwd=None, timeout_seconds=None):
                for token in cmd:
                    if token.endswith("vox_raw.mp4"):
                        Path(token).write_bytes(b"\x00\x00\x00\x18ftypmp42fake")
                return 0, b"", b""

            async def fake_mix(*args, **kwargs):
                Path(args[4]).write_bytes(b"\x00\x00\x00\x18ftypmp42final")
                return {"integratedLufs": -16.0, "truePeakDbfs": -1.2, "blackFrameCount": 0}

            ticks = 0
            stop_heartbeat = asyncio.Event()

            async def _heartbeat() -> None:
                nonlocal ticks
                while not stop_heartbeat.is_set():
                    await asyncio.sleep(0.01)
                    ticks += 1

            hb_task = asyncio.create_task(_heartbeat())
            try:
                with patch("backend.domains.packages.vox_backend.resolve_vox_remotion_dir", return_value=fake_rem), \
                     patch("backend.domains.packages.vox_backend.sync_vox_templates", side_effect=_slow_sync("sync_vox_templates", [])), \
                     patch("backend.domains.packages.vox_backend.make_grain_tile", side_effect=_slow_sync("make_grain_tile", root / "g.png")), \
                     patch("backend.domains.packages.vox_backend.generate_vox_sfx_pack", side_effect=_slow_sync("generate_vox_sfx_pack", {})), \
                     patch("backend.domains.packages.vox_backend.prepare_vox_narration", side_effect=_slow_sync("prepare_vox_narration", {"totalFrames": 75, "segments": []})), \
                     patch("backend.domains.packages.vox_backend.prepare_full_frame", side_effect=_slow_sync("prepare_full_frame", root / "full.png")), \
                     patch("backend.domains.packages.vox_backend.make_depth_pair", side_effect=_slow_sync("make_depth_pair", (root / "fg.png", root / "bg.png"))), \
                     patch("backend.domains.packages.vox_backend.extract_alpha_cutout", side_effect=_slow_sync("extract_alpha_cutout", root / "p.png")), \
                     patch("backend.domains.packages.vox_backend.run_process", side_effect=fake_run_process), \
                     patch("backend.domains.packages.vox_backend.mix_vox_master_audio", side_effect=fake_mix):
                    await render_vox_video(
                        ffmpeg="ffmpeg",
                        image_paths=[img],
                        frame_ids=["f01"],
                        frame_texts=["第一句"],
                        narration_paths=[narr],
                        bgm_path=bgm,
                        prop_paths={"prop1": prop},
                        cue_texts=["第一句"],
                        output_path=root / "final.mp4",
                        work_dir=root / "work",
                        width=180,
                        height=320,
                        fps=25,
                        vox_narration_pacing=True,
                        title="防阻塞测试",
                    )
            finally:
                stop_heartbeat.set()
                await hb_task

            self.assertEqual(
                set(observed_tids.keys()),
                {
                    "sync_vox_templates",
                    "make_grain_tile",
                    "generate_vox_sfx_pack",
                    "prepare_vox_narration",
                    "prepare_full_frame",
                    "make_depth_pair",
                    "extract_alpha_cutout",
                },
            )
            for name, tid in observed_tids.items():
                self.assertNotEqual(tid, main_tid, f"{name} ran on the main event loop thread")
            self.assertGreaterEqual(ticks, 5, "event loop was blocked during Vox preprocessing")

    async def test_render_vox_video_offloads_explicit_vox_spec_asset_resolution(self) -> None:
        """Explicit vox_spec asset resolution (resolve_spec_assets) must not block the event loop."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_rem = root / "remotion"
            (fake_rem / "node_modules" / ".bin").mkdir(parents=True)
            (fake_rem / "node_modules" / ".bin" / "remotion.cmd").write_text("@echo off\n", encoding="utf-8")
            img = root / "f01.png"
            Image.new("RGB", (64, 64), (180, 160, 140)).save(img)
            narr = root / "n.wav"
            _write_test_wav(narr)

            main_tid = threading.get_ident()
            resolve_tid: int | None = None

            def fake_resolve(spec, **kwargs):
                nonlocal resolve_tid
                resolve_tid = threading.get_ident()
                time.sleep(0.12)
                return dict(spec)

            async def fake_run_process(cmd, cwd=None, timeout_seconds=None):
                if cmd and cmd[-1].endswith("narration.wav"):
                    Path(cmd[-1]).write_bytes(narr.read_bytes())
                for token in cmd:
                    if token.endswith("vox_raw.mp4"):
                        Path(token).write_bytes(b"\x00\x00\x00\x18ftypmp42fake")
                return 0, b"", b""

            async def fake_mix(*args, **kwargs):
                Path(args[4]).write_bytes(b"\x00\x00\x00\x18ftypmp42final")
                return {"integratedLufs": -16.0, "truePeakDbfs": -1.2, "blackFrameCount": 0}

            ticks = 0
            stop_heartbeat = asyncio.Event()

            async def _heartbeat() -> None:
                nonlocal ticks
                while not stop_heartbeat.is_set():
                    await asyncio.sleep(0.01)
                    ticks += 1

            hb_task = asyncio.create_task(_heartbeat())
            try:
                with patch("backend.domains.packages.vox_backend.resolve_vox_remotion_dir", return_value=fake_rem), \
                     patch("backend.domains.packages.vox_backend.sync_vox_templates", return_value=[]), \
                     patch("backend.domains.packages.vox_backend.make_grain_tile", return_value=root / "g.png"), \
                     patch("backend.domains.packages.vox_backend.generate_vox_sfx_pack", return_value={}), \
                     patch("backend.domains.packages.vox_backend.resolve_spec_assets", side_effect=fake_resolve), \
                     patch("backend.domains.packages.vox_backend.run_process", side_effect=fake_run_process), \
                     patch("backend.domains.packages.vox_backend.mix_vox_master_audio", side_effect=fake_mix):
                    await render_vox_video(
                        ffmpeg="ffmpeg",
                        image_paths=[img],
                        frame_ids=["f01"],
                        frame_texts=["第一句"],
                        narration_paths=[narr],
                        bgm_path=None,
                        prop_paths={},
                        cue_texts=["第一句"],
                        output_path=root / "final.mp4",
                        work_dir=root / "work",
                        width=180,
                        height=320,
                        fps=25,
                        vox_narration_pacing=False,
                        vox_spec={"shots": [{"id": "s1", "from": 0, "dur": 50, "src": "frame:f01"}]},
                    )
            finally:
                stop_heartbeat.set()
                await hb_task

            self.assertIsNotNone(resolve_tid)
            self.assertNotEqual(resolve_tid, main_tid)
            self.assertGreaterEqual(ticks, 5, "event loop was blocked during resolve_spec_assets")


if __name__ == "__main__":
    unittest.main()
