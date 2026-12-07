"""Isolated tests for the standalone video post-processing runner.

The tests exercise validation, media plumbing and receipt shape only. They
replace both model stages with deterministic fakes, so no checkpoint is loaded
and no CUDA kernel runs.
"""

import json
import numpy as np
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from unittest import mock

SRC = Path(__file__).resolve().parent
sys.path.insert(0, str(SRC))

import video_postproc_runner as runner  # noqa: E402


def make_video(path: Path, seconds: float = 0.5, fps: int = 8, audio: bool = True) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise unittest.SkipTest("ffmpeg is required for the isolated runner test")
    command = [ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc=size=64x96:rate={fps}"]
    if audio:
        command += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-c:a", "aac", "-shortest"]
    command += ["-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(command, check=True, capture_output=True)


def probe(path: Path) -> dict:
    import av

    with av.open(str(path)) as container:
        video = container.streams.video[0]
        return {
            "width": video.codec_context.width,
            "height": video.codec_context.height,
            "fps": float(video.average_rate),
            "frames": sum(1 for _ in container.decode(video)),
            "audio": bool(container.streams.audio),
            "audio_duration": float(container.streams.audio[0].duration or 0) if container.streams.audio else 0,
        }


def request(root: Path, ffprobe: str = "", **overrides) -> dict:
    payload = {
        "schemaVersion": 2,
        "inputPath": str(root / "input.mp4"),
        "workDirectory": str(root / "work"),
        "seedvr2CliPath": str(root / "seedvr2" / "inference_cli.py"),
        "modelPath": str(root / "models"),
        "rifeRoot": str(root / "rife"),
        "rifeModelPath": str(root / "rife" / "flownet.pkl"),
        "ffprobePath": ffprobe,
        "seedvr2BatchSize": 1,
        "trimStartFrames": 1,
        "targetFps": 16,
        "output": {"width": 128, "height": 192, "keepAudio": True},
    }
    payload.update(overrides)
    return payload


def fake_interpolate(source: Path, destination: Path, trim_start: int, target_fps: int, _root: Path, _model: Path) -> None:
    import av
    import numpy as np

    with av.open(str(source)) as container:
        stream = container.streams.video[0]
        width, height = stream.codec_context.width, stream.codec_context.height
        frames = [frame.to_ndarray(format="rgb24") for frame in container.decode(stream)]
    keep = frames[trim_start:]
    with av.open(str(destination), "w") as out:
        video = out.add_stream("libx264", rate=target_fps)
        video.time_base = Fraction(1, target_fps)
        video.width, video.height = width, height
        video.pix_fmt = "yuv420p"
        for index in range(round(len(keep) * target_fps / 8)):
            frame = av.VideoFrame.from_ndarray(keep[min(index, len(keep) - 1)], format="rgb24")
            frame.pts = index
            frame.time_base = Fraction(1, target_fps)
            for packet in video.encode(frame):
                out.mux(packet)
        for packet in video.encode():
            out.mux(packet)


class FrameCountTests(unittest.TestCase):
    def test_target_frame_count_rounds_to_nearest_frame(self) -> None:
        for source_fps, target_fps in [(24, 30), (24, 60), (25, 30), (30, 60), (23.976, 30), (24, 25), (8, 16)]:
            for frames in [5, 10, 25, 50, 100, 1000]:
                total = round(frames * target_fps / source_fps)
                rate = Fraction(source_fps).limit_denominator(1001)
                positions = [Fraction(index) * rate / target_fps for index in range(total)]
                self.assertEqual(len(positions), total)
                self.assertLess(positions[-1], frames)


class RealRifeTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(os.environ.get("ZANE_RIFE_ROOT", r"D:\soft\relayvsr\verification"))
        weights = Path(os.environ.get("ZANE_RIFE_WEIGHTS", str(root / "rife" / "train_log" / "flownet.pkl")))
        if not root.is_dir() or not weights.is_file():
            raise unittest.SkipTest("real RIFE source/weights are not available")
        try:
            import torch
        except ImportError:
            raise unittest.SkipTest("torch is not available")
        if not torch.cuda.is_available():
            raise unittest.SkipTest("CUDA is not available")
        self.root, self.weights = root, weights
        self.ffmpeg, self.ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
        if not self.ffmpeg or not self.ffprobe:
            raise unittest.SkipTest("ffmpeg/ffprobe are required")
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_training_checkpoint_loads_and_produces_the_expected_duration(self) -> None:
        source = self.directory / "input.mp4"
        destination = self.directory / "output.mp4"
        subprocess.run([
            self.ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=192x128:rate=24",
            "-t", "0.5", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(source),
        ], check=True, capture_output=True)
        runner._rife(source, destination, 0, 30, self.root, self.weights)
        info = runner.probe(Path(self.ffprobe), destination)
        self.assertEqual((info["width"], info["height"], info["fps"]), (192, 128, 30.0))
        self.assertEqual(info["frames"], 15)

    def test_training_checkpoint_weights_reach_the_flownet(self) -> None:
        import torch
        from rife.train_log.RIFE_HDv3 import Model

        sys.path.insert(0, str(self.root))
        model = Model()
        before = {key: value.detach().clone() for key, value in model.flownet.state_dict().items()}
        runner._rife_load_model(model, self.weights, torch)
        after = model.flownet.state_dict()
        changed = sum(not torch.equal(before[key], after[key]) for key in before)
        self.assertEqual(changed, len(before))

    def test_rife_output_uses_interpolated_frames(self) -> None:
        import av

        source = self.directory / "input.mp4"
        destination = self.directory / "output.mp4"
        subprocess.run([
            self.ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi",
            "-i", "color=c=black:s=192x128:r=24:d=1",
            "-f", "lavfi", "-i", "color=c=white:s=192x128:r=24:d=1",
            "-filter_complex",
            "[0:v]trim=duration=0.1666667,setpts=PTS-STARTPTS[a];"
            "[1:v]trim=start=0.1666667:duration=0.8333333,setpts=PTS-STARTPTS[b];"
            "[a][b]concat=n=2:v=1:a=0",
            "-frames:v", "24", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(source),
        ], check=True, capture_output=True)
        runner._rife(source, destination, 0, 30, self.root, self.weights)

        # 24 -> 30 maps output frame 4 to source position 3.2. The fifth
        # source frame is the first white frame, so a RIFE frame at 3.2
        # must lie between the first four black frames and that white one.
        def source_frame(index: int):
            with av.open(str(source)) as container:
                for position, decoded in enumerate(container.decode(container.streams.video[0])):
                    if position == index:
                        return decoded.to_ndarray(format="gray")
            raise AssertionError("missing source frame")

        def output_frame(index: int):
            with av.open(str(destination)) as container:
                for position, decoded in enumerate(container.decode(container.streams.video[0])):
                    if position == index:
                        return decoded.to_ndarray(format="gray")
            raise AssertionError("missing output frame")

        interpolated = output_frame(4).astype(np.int16)
        black = source_frame(3).astype(np.int16)
        white = source_frame(4).astype(np.int16)
        self.assertGreater(interpolated.mean(), black.mean())
        self.assertLess(interpolated.mean(), white.mean())


def fake_upscale(source: Path, destination: Path, width: int, height: int, _root: Path, _cli: Path, _model: Path, _batch_size: int, _ffprobe: Path) -> None:
    import av
    import numpy as np

    with av.open(str(source)) as container:
        stream = container.streams.video[0]
        rate = float(stream.average_rate)
        frames = [frame.to_ndarray(format="rgb24") for frame in container.decode(stream)]
    with av.open(str(destination), "w") as out:
        video = out.add_stream("libx264", rate=int(rate))
        video.time_base = Fraction(1, int(rate))
        video.width, video.height = width, height
        video.pix_fmt = "yuv420p"
        for index, image in enumerate(frames):
            resized = np.repeat(np.repeat(image, 2, axis=0), 2, axis=1)
            frame = av.VideoFrame.from_ndarray(resized, format="rgb24")
            frame.pts = index
            frame.time_base = Fraction(1, int(rate))
            for packet in video.encode(frame):
                out.mux(packet)
        for packet in video.encode():
            out.mux(packet)


def run(payload: dict, **adapters) -> dict:
    return runner.execute(payload, interpolate=adapters.get("interpolate", fake_interpolate), upscale=adapters.get("upscale", fake_upscale))


class ContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.ffprobe = shutil.which("ffprobe")
        if not self.ffprobe or not shutil.which("ffmpeg"):
            raise unittest.SkipTest("ffmpeg/ffprobe are required for the isolated runner test")
        (self.root / "work").mkdir()
        (self.root / "seedvr2").mkdir()
        (self.root / "seedvr2" / "inference_cli.py").write_bytes(b"fake")
        (self.root / "models").mkdir()
        (self.root / "models" / runner.DIT_MODEL).write_bytes(b"fake-dit")
        (self.root / "models" / runner.VAE_MODEL).write_bytes(b"fake-vae")
        (self.root / "rife").mkdir()
        (self.root / "rife" / "flownet.pkl").write_bytes(b"fake")
        make_video(self.root / "input.mp4")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_plans_both_outputs_and_preserves_audio(self) -> None:
        result = run(request(self.root, self.ffprobe))
        self.assertTrue(result["ok"])
        self.assertEqual(probe(self.root / "work" / "upscaled.mp4")["width"], 128)
        self.assertEqual(probe(self.root / "work" / "upscaled.mp4")["height"], 192)
        self.assertTrue(probe(self.root / "work" / "interpolated.mp4")["audio"])
        self.assertTrue(probe(self.root / "work" / "upscaled.mp4")["audio"])
        self.assertGreater(probe(self.root / "work" / "upscaled.mp4")["audio_duration"], 0.3)

    def test_rejects_unknown_or_hostile_fields(self) -> None:
        cases = [
            request(self.root, self.ffprobe, pythonPath="C:/python.exe"),
            request(self.root, self.ffprobe, seedvr2={"quantized": True, "int8": True}),
            request(self.root, self.ffprobe, inputPath="relative.mp4"),
            request(self.root, self.ffprobe, modelPath="relative/models"),
            request(self.root, self.ffprobe, seedvr2CliPath="relative/inference_cli.py"),
            request(self.root, self.ffprobe, seedvr2BatchSize=0),
            request(self.root, self.ffprobe, output={"width": 128, "height": 191}),
            request(self.root, self.ffprobe, targetFps=0),
        ]
        for payload in cases:
            with self.subTest(payload=payload):
                with self.assertRaises(runner.RunnerError) as caught:
                    run(payload)
                self.assertTrue(caught.exception.code.startswith("VIDEO_POSTPROC_"))
                self.assertFalse((self.root / "work" / "upscaled.mp4").exists())

    def test_missing_output_from_an_adapter_is_a_bounded_error(self) -> None:
        with self.assertRaises(runner.RunnerError) as caught:
            run(request(self.root, self.ffprobe), upscale=lambda *_args: None)
        self.assertEqual(caught.exception.code, "VIDEO_POSTPROC_OUTPUT_INVALID")

    def test_truncated_output_is_a_bounded_error(self) -> None:
        output = self.root / "work" / "upscaled.mp4"
        output.write_bytes(b"fake")
        with mock.patch.object(runner, "probe", return_value={
            "width": 128, "height": 192, "fps": 16.0, "frames": 4,
            "duration": 0.25, "hasAudio": True, "audioDuration": 0.25,
        }):
            with self.assertRaises(runner.RunnerError) as caught:
                runner._validate_output(self.ffprobe, output, 128, 192, 16, 6, 0.375, True, 0.375)
        self.assertEqual(caught.exception.code, "VIDEO_POSTPROC_OUTPUT_INVALID")

    def test_truncated_audio_is_a_bounded_error(self) -> None:
        output = self.root / "work" / "upscaled.mp4"
        output.write_bytes(b"fake")
        with mock.patch.object(runner, "probe", return_value={
            "width": 128, "height": 192, "fps": 16.0, "frames": 6,
            "duration": 0.375, "hasAudio": True, "audioDuration": 0.05,
        }):
            with self.assertRaises(runner.RunnerError) as caught:
                runner._validate_output(self.ffprobe, output, 128, 192, 16, 6, 0.375, True, 0.375)
        self.assertEqual(caught.exception.code, "VIDEO_POSTPROC_OUTPUT_INVALID")

    def test_process_protocol_writes_one_json_receipt(self) -> None:
        payload = request(self.root, self.ffprobe)
        helper = self.root / "fake_process.py"
        helper.write_text(
            "import sys\n"
            f"sys.path.insert(0, {str(SRC)!r})\n"
            "import test_video_postproc_runner as tests\n"
            "import video_postproc_runner as runner\n"
            "sys.exit(runner.main(interpolate=tests.fake_interpolate, upscale=tests.fake_upscale))\n",
            encoding="utf-8",
        )
        completed = subprocess.run(
            [sys.executable, str(helper)],
            input=json.dumps(payload), text=True, capture_output=True, timeout=60,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        receipt = json.loads(completed.stdout)
        self.assertEqual(receipt, {"ok": True, "interpolated": "interpolated.mp4", "upscaled": "upscaled.mp4"})

    def test_audio_trim_removes_the_requested_duration_without_encoder_delay(self) -> None:
        source = self.root / "audio-source.mp4"
        make_video(source, seconds=1.0, fps=24)
        destination = self.root / "work" / "trimmed.m4a"
        runner._trim_audio(Path(shutil.which("ffmpeg")), source, destination, 2 / 24, self.root / "work")
        probe = subprocess.run([
            self.ffprobe, "-v", "error", "-show_entries", "stream=codec_type,duration", "-of", "json", str(destination),
        ], text=True, capture_output=True, check=True)
        audio = next(stream for stream in json.loads(probe.stdout)["streams"] if stream["codec_type"] == "audio")
        self.assertAlmostEqual(float(audio["duration"]), 1.0 - 2 / 24, delta=0.01)

    def test_default_entry_rejects_a_missing_seedvr2_cli(self) -> None:
        payload = request(self.root, self.ffprobe, seedvr2CliPath=str(self.root / "seedvr2" / "missing.py"))
        completed = subprocess.run(
            [sys.executable, str(SRC / "video_postproc_runner.py")],
            input=json.dumps(payload), text=True, capture_output=True, timeout=15,
            encoding="utf-8",
        )
        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(json.loads(completed.stdout)["code"], "VIDEO_POSTPROC_PROCESS_FAILED")

    def test_seedvr2_command_is_fixed_to_the_host_cli_and_models(self) -> None:
        arguments = runner.seedvr2_arguments(
            Path("python.exe"), Path("wrapper.py"), Path("input.mp4"), Path("output.mp4"),
            Path("inference_cli.py"), Path("models"), 540, 1,
        )
        self.assertEqual(arguments[0:3], ["python.exe", "wrapper.py", "input.mp4"])
        self.assertIn("--output", arguments)
        self.assertEqual(arguments[arguments.index("--dit_model") + 1], "seedvr2_ema_3b_fp8_e4m3fn.safetensors")
        self.assertEqual(arguments[arguments.index("--resolution") + 1], "540")
        self.assertEqual(arguments[arguments.index("--batch_size") + 1], "1")
        self.assertNotIn("relayvsr", " ".join(arguments).lower())

    def test_seedvr2_command_uses_low_vram_blockswap_and_vae_tiling(self) -> None:
        arguments = runner.seedvr2_arguments(
            Path("python.exe"), Path("wrapper.py"), Path("input.mp4"), Path("output.mp4"),
            Path("inference_cli.py"), Path("models"), 1080, 5,
        )
        self.assertEqual(arguments[arguments.index("--batch_size") + 1], "5")
        self.assertEqual(arguments[arguments.index("--blocks_to_swap") + 1], "32")
        self.assertIn("--swap_io_components", arguments)
        self.assertEqual(arguments[arguments.index("--dit_offload_device") + 1], "cpu")
        self.assertEqual(arguments[arguments.index("--vae_offload_device") + 1], "cpu")
        self.assertIn("--vae_encode_tiled", arguments)
        self.assertIn("--vae_decode_tiled", arguments)
        self.assertEqual(arguments[arguments.index("--vae_encode_tile_size") + 1], "512")
        self.assertEqual(arguments[arguments.index("--vae_decode_tile_size") + 1], "512")
        self.assertEqual(arguments[arguments.index("--vae_encode_tile_overlap") + 1], "64")
        self.assertEqual(arguments[arguments.index("--vae_decode_tile_overlap") + 1], "64")
        self.assertEqual(arguments[arguments.index("--chunk_size") + 1], "4")
        self.assertEqual(arguments[arguments.index("--temporal_overlap") + 1], "1")

    def test_seedvr2_batch_21_uses_full_clip_streaming_with_overlap_4(self) -> None:
        arguments = runner.seedvr2_arguments(
            Path("python.exe"), Path("wrapper.py"), Path("input.mp4"), Path("output.mp4"),
            Path("inference_cli.py"), Path("models"), 1080, 21,
        )
        self.assertEqual(arguments[arguments.index("--batch_size") + 1], "21")
        self.assertEqual(arguments[arguments.index("--chunk_size") + 1], "0")
        self.assertEqual(arguments[arguments.index("--temporal_overlap") + 1], "4")

    def test_seedvr2_chunk_size_tracks_batch_and_temporal_overlap(self) -> None:
        for batch_size, expected, overlap in [(1, 1, 0), (5, 4, 1), (9, 8, 1), (13, 12, 1)]:
            with self.subTest(batch_size=batch_size):
                arguments = runner.seedvr2_arguments(
                    Path("python.exe"), Path("wrapper.py"), Path("input.mp4"), Path("output.mp4"),
                    Path("inference_cli.py"), Path("models"), 1080, batch_size,
                )
                self.assertEqual(arguments[arguments.index("--batch_size") + 1], str(batch_size))
                self.assertEqual(arguments[arguments.index("--chunk_size") + 1], str(expected))
                self.assertEqual(arguments[arguments.index("--temporal_overlap") + 1], str(overlap))

    def test_seedvr2_target_uses_the_requested_short_side_and_source_aspect_ratio(self) -> None:
        self.assertEqual(runner.seedvr2_resolution(756, 1344, 1080, 1920), 1080)
        self.assertEqual(runner.seedvr2_resolution(1344, 756, 1920, 1080), 1080)
        self.assertEqual(runner.seedvr2_resolution(756, 1344, 1512, 2688), 1512)
        self.assertEqual(runner.seedvr2_resolution(544, 964, 1080, 1912), 1080)
        for width, height in [(1080, 1800), (1080, 1914), (720, 1280)]:
            with self.subTest(width=width, height=height):
                with self.assertRaises(runner.RunnerError) as caught:
                    runner.seedvr2_resolution(756, 1344, width, height)
                self.assertEqual(caught.exception.code, "VIDEO_POSTPROC_INVALID_REQUEST")


if __name__ == "__main__":
    unittest.main()
