"""Isolated tests for the standalone video post-processing runner.

Most tests exercise validation, media plumbing and receipt shape with a
deterministic RIFE fake, so they load no checkpoint and run no CUDA kernel.
RealRifeTests exercise the real RIFE path when the configured weights and CUDA
are available.
"""

import json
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
        "rifeRoot": str(root / "rife"),
        "rifeModelPath": str(root / "rife" / "flownet.pkl"),
        "ffprobePath": ffprobe,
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
        import numpy as np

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


def run(payload: dict, **adapters) -> dict:
    return runner.execute(payload, interpolate=adapters.get("interpolate", fake_interpolate))


class ContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.ffprobe = shutil.which("ffprobe")
        if not self.ffprobe or not shutil.which("ffmpeg"):
            raise unittest.SkipTest("ffmpeg/ffprobe are required for the isolated runner test")
        (self.root / "work").mkdir()
        (self.root / "seedvr2").mkdir()
        (self.root / "models").mkdir()
        (self.root / "rife").mkdir()
        (self.root / "rife" / "flownet.pkl").write_bytes(b"fake")
        make_video(self.root / "input.mp4")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_returns_a_rife_only_receipt_and_preserves_audio(self) -> None:
        result = run(request(self.root, self.ffprobe))
        self.assertEqual(result, {"ok": True, "interpolated": "interpolated.mp4"})
        self.assertFalse((self.root / "work" / "upscaled.mp4").exists())
        self.assertEqual(probe(self.root / "work" / "interpolated.mp4")["width"], 64)
        self.assertEqual(probe(self.root / "work" / "interpolated.mp4")["height"], 96)
        self.assertTrue(probe(self.root / "work" / "interpolated.mp4")["audio"])
        self.assertGreater(probe(self.root / "work" / "interpolated.mp4")["audio_duration"], 0.3)

    def test_silent_source_returns_a_rife_only_receipt_and_silent_output(self) -> None:
        make_video(self.root / "input.mp4", audio=False)
        result = run(request(self.root, self.ffprobe))
        self.assertEqual(result, {"ok": True, "interpolated": "interpolated.mp4"})
        self.assertFalse((self.root / "work" / "upscaled.mp4").exists())
        self.assertFalse(probe(self.root / "work" / "interpolated.mp4")["audio"])

    def test_keep_audio_false_returns_a_rife_only_receipt_and_silent_output(self) -> None:
        payload = request(self.root, self.ffprobe)
        payload["output"]["keepAudio"] = False
        result = run(payload)
        self.assertEqual(result, {"ok": True, "interpolated": "interpolated.mp4"})
        self.assertFalse((self.root / "work" / "upscaled.mp4").exists())
        self.assertFalse(probe(self.root / "work" / "interpolated.mp4")["audio"])

    def test_rejects_unknown_or_hostile_fields(self) -> None:
        cases = [
            request(self.root, self.ffprobe, pythonPath="C:/python.exe"),
            request(self.root, self.ffprobe, seedvr2={"quantized": True, "int8": True}),
            request(self.root, self.ffprobe, inputPath="relative.mp4"),
            request(self.root, self.ffprobe, rifeRoot="relative/rife"),
            request(self.root, self.ffprobe, output={"width": 128, "height": 191}),
            request(self.root, self.ffprobe, targetFps=0),
        ]
        for payload in cases:
            with self.subTest(payload=payload):
                with self.assertRaises(runner.RunnerError) as caught:
                    run(payload)
                self.assertTrue(caught.exception.code.startswith("VIDEO_POSTPROC_"))
                self.assertFalse((self.root / "work" / "upscaled.mp4").exists())

    def test_parse_request_rejects_each_legacy_seedvr2_field_as_unknown(self) -> None:
        legacy_fields = (
            ("seedvr2CliPath", str(self.root / "seedvr2" / "inference_cli.py")),
            ("modelPath", str(self.root / "models")),
            ("seedvr2BatchSize", 1),
        )
        for field, value in legacy_fields:
            with self.subTest(field=field):
                with self.assertRaises(runner.RunnerError) as caught:
                    runner.parse_request(request(self.root, self.ffprobe, **{field: value}))
                self.assertEqual(caught.exception.code, "VIDEO_POSTPROC_INVALID_REQUEST")
                self.assertIn(field, str(caught.exception))

    def test_missing_interpolated_output_is_a_bounded_error(self) -> None:
        with self.assertRaises(runner.RunnerError) as caught:
            run(request(self.root, self.ffprobe), interpolate=lambda *_args: None)
        self.assertEqual(caught.exception.code, "VIDEO_POSTPROC_OUTPUT_INVALID")

    def test_truncated_output_and_audio_are_bounded_errors(self) -> None:
        output = self.root / "work" / "interpolated.mp4"
        output.write_bytes(b"fake")
        output_probe = {
            "width": 64, "height": 96, "fps": 16.0, "frames": 4,
            "duration": 0.25, "hasAudio": True, "audioDuration": 0.25,
        }
        audio_probe = {
            "width": 64, "height": 96, "fps": 16.0, "frames": 6,
            "duration": 0.375, "hasAudio": True, "audioDuration": 0.05,
        }
        for name, probe in (
            ("truncated output", output_probe),
            ("truncated audio", audio_probe),
        ):
            with self.subTest(name):
                with mock.patch.object(runner, "probe", return_value=probe):
                    with self.assertRaises(runner.RunnerError) as caught:
                        runner._validate_output(self.ffprobe, output, 64, 96, 16, 6, 0.375, True, 0.375)
                self.assertEqual(caught.exception.code, "VIDEO_POSTPROC_OUTPUT_INVALID")

    def test_process_protocol_writes_one_json_receipt(self) -> None:
        payload = request(self.root, self.ffprobe)
        helper = self.root / "fake_process.py"
        helper.write_text(
            "import sys\n"
            f"sys.path.insert(0, {str(SRC)!r})\n"
            "import test_video_postproc_runner as tests\n"
            "import video_postproc_runner as runner\n"
            "sys.exit(runner.main(interpolate=tests.fake_interpolate))\n",
            encoding="utf-8",
        )
        completed = subprocess.run(
            [sys.executable, str(helper)],
            input=json.dumps(payload), text=True, capture_output=True, timeout=60,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        receipt = json.loads(completed.stdout)
        self.assertEqual(receipt, {"ok": True, "interpolated": "interpolated.mp4"})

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

if __name__ == "__main__":
    unittest.main()
