"""Standalone RIFE -> SeedVR2 1080p runner for the Zane workbench.

Protocol: one strict JSON object on stdin, one JSON receipt on stdout.
Diagnostics go to stderr. This entry point never imports ComfyUI, never
chooses a program/model/URL from scene input (the host settings object is the
sole authority), and uses only the validated SeedVR2 3B FP8 DiT and FP16 VAE.
The SeedVR2 custom-node CLI is imported through a small compatibility wrapper
that preloads diffusers' lazy single-file loader; no ComfyUI server or HTTP
endpoint is used.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable


SCHEMA_VERSION = 2
DIT_MODEL = "seedvr2_ema_3b_fp8_e4m3fn.safetensors"
VAE_MODEL = "ema_vae_fp16.safetensors"
MAX_DIMENSION = 7680
MAX_FPS = 120
MAX_STDERR_CHARS = 8000
INTERPOLATED = "interpolated.mp4"
UPSCALED = "upscaled.mp4"
SEEDVR2_WRAPPER = Path(__file__).resolve().with_name("seedvr2_cli_wrapper.py")


class RunnerError(Exception):
    def __init__(self, code: str, message: str, status: int = 1) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


def _fail(code: str, message: str, status: int = 1) -> None:
    raise RunnerError(code, message, status)


def _absolute(value: Any, field: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        _fail("VIDEO_POSTPROC_INVALID_REQUEST", field + " 必须是非空绝对路径")
    if len(value) > 1024 or any(ord(char) < 32 for char in value):
        _fail("VIDEO_POSTPROC_INVALID_REQUEST", field + " 路径无效")
    path = Path(value)
    if not path.is_absolute():
        _fail("VIDEO_POSTPROC_INVALID_REQUEST", field + " 必须是绝对路径")
    return path


def _integer(value: Any, field: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        _fail("VIDEO_POSTPROC_INVALID_REQUEST", field + f" 必须是 {minimum}–{maximum} 的整数")
    return value


def _boolean(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        _fail("VIDEO_POSTPROC_INVALID_REQUEST", field + " 必须是布尔值")
    return value


def parse_request(value: Any) -> dict[str, Any]:
    """Parse the server-authored runner input. Unknown fields are rejected, so
    a scene cannot smuggle a program, model or URL into the runner."""
    allowed = {"schemaVersion", "inputPath", "workDirectory", "seedvr2CliPath", "modelPath", "rifeRoot", "rifeModelPath", "ffprobePath", "seedvr2BatchSize", "trimStartFrames", "targetFps", "output"}
    if not isinstance(value, dict):
        _fail("VIDEO_POSTPROC_INVALID_REQUEST", "runner 输入必须是 JSON 对象")
    extra = sorted(set(value) - allowed)
    if extra:
        _fail("VIDEO_POSTPROC_INVALID_REQUEST", "runner 输入包含未声明字段：" + "、".join(extra))
    if type(value.get("schemaVersion")) is not int or value["schemaVersion"] != SCHEMA_VERSION:
        _fail("VIDEO_POSTPROC_INVALID_REQUEST", "runner schemaVersion 必须为 2")
    output = value.get("output")
    if not isinstance(output, dict) or set(output) != {"width", "height", "keepAudio"}:
        _fail("VIDEO_POSTPROC_INVALID_REQUEST", "output 必须且只能是 width/height/keepAudio")
    width = _integer(output.get("width"), "output.width", 64, MAX_DIMENSION)
    height = _integer(output.get("height"), "output.height", 64, MAX_DIMENSION)
    if width % 2 or height % 2:
        _fail("VIDEO_POSTPROC_INVALID_REQUEST", "output 宽高必须是偶数")
    return {
        "schemaVersion": SCHEMA_VERSION,
        "inputPath": _absolute(value.get("inputPath"), "inputPath"),
        "workDirectory": _absolute(value.get("workDirectory"), "workDirectory"),
        "seedvr2CliPath": _absolute(value.get("seedvr2CliPath"), "seedvr2CliPath"),
        "modelPath": _absolute(value.get("modelPath"), "modelPath"),
        "rifeRoot": _absolute(value.get("rifeRoot"), "rifeRoot"),
        "rifeModelPath": _absolute(value.get("rifeModelPath"), "rifeModelPath"),
        "ffprobePath": _absolute(value.get("ffprobePath"), "ffprobePath"),
        "seedvr2BatchSize": _integer(value.get("seedvr2BatchSize"), "seedvr2BatchSize", 1, 33),
        "trimStartFrames": _integer(value.get("trimStartFrames"), "trimStartFrames", 0, 10_000_000),
        "targetFps": _integer(value.get("targetFps"), "targetFps", 1, MAX_FPS),
        "output": {"width": width, "height": height, "keepAudio": _boolean(output.get("keepAudio"), "output.keepAudio")},
    }


def _ffmpeg_for(ffprobe: Path) -> Path:
    for name in ("ffmpeg.exe", "ffmpeg"):
        candidate = ffprobe.with_name(name)
        if candidate.is_file():
            return candidate
    _fail("VIDEO_POSTPROC_INVALID_REQUEST", "ffprobe 同目录缺少 ffmpeg")


def _run(command: list[str], cwd: Path, timeout: float = 600) -> subprocess.CompletedProcess[str]:
    try:
        completed = subprocess.run(command, cwd=cwd, text=True, capture_output=True, timeout=timeout, shell=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        _fail("VIDEO_POSTPROC_PROCESS_FAILED", "无法运行 " + Path(command[0]).name + "：" + str(error))
    if completed.returncode != 0:
        _fail("VIDEO_POSTPROC_PROCESS_FAILED", Path(command[0]).name + " 失败：" + completed.stderr[-MAX_STDERR_CHARS:])
    return completed


def probe(ffprobe: Path, path: Path) -> dict[str, Any]:
    completed = _run([
        str(ffprobe), "-v", "error", "-protocol_whitelist", "file", "-format_whitelist",
        "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpegts,mpeg,flv",
        "-show_entries", "stream=codec_type,width,height,avg_frame_rate,nb_frames,duration",
        "-of", "json", str(path),
    ], path.parent, timeout=120)
    try:
        streams = json.loads(completed.stdout)["streams"]
    except (KeyError, TypeError, json.JSONDecodeError):
        _fail("VIDEO_POSTPROC_PROBE_FAILED", "ffprobe 返回无法解析的 JSON")
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
    if not video:
        _fail("VIDEO_POSTPROC_PROBE_FAILED", "输入没有视频流")
    try:
        numerator, denominator = (video.get("avg_frame_rate") or "0/0").split("/")
        fps = float(numerator) / float(denominator) if float(denominator) else 0
        duration = float(video.get("duration") or 0)
        frames = int(video.get("nb_frames") or 0) or round(duration * fps)
        audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
        audio_duration = 0.0
        if audio:
            try:
                audio_duration = float(audio.get("duration") or 0)
            except (TypeError, ValueError):
                audio_duration = 0.0
        return {
            "width": int(video["width"]), "height": int(video["height"]), "fps": fps,
            "duration": duration, "frames": frames, "hasAudio": audio is not None,
            "audioDuration": audio_duration,
        }
    except (KeyError, TypeError, ValueError):
        _fail("VIDEO_POSTPROC_PROBE_FAILED", "视频流缺少宽高、帧率或帧数")


def _ffmpeg(ffmpeg: Path, arguments: list[str], cwd: Path) -> None:
    _run([str(ffmpeg), "-nostdin", "-hide_banner", "-loglevel", "error", *arguments], cwd)


def _trim_audio(ffmpeg: Path, source: Path, destination: Path, seconds: float, cwd: Path) -> None:
    _ffmpeg(ffmpeg, [
        "-y", "-i", str(source), "-vn", "-af", f"atrim=start={seconds:.6f},asetpts=PTS-STARTPTS",
        "-ac", "2", "-c:a", "aac", "-b:a", "192k", str(destination),
    ], cwd)


def _mux(ffmpeg: Path, video: Path, audio: Path | None, destination: Path, cwd: Path) -> None:
    arguments = ["-y", "-i", str(video)]
    if audio is not None:
        arguments += ["-i", str(audio), "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-shortest"]
    else:
        arguments += ["-map", "0:v:0", "-c", "copy"]
    _ffmpeg(ffmpeg, [*arguments, str(destination)], cwd)


def _rife(source: Path, destination: Path, trim_start: int, target_fps: int, root: Path, weights: Path) -> None:
    sys.path.insert(0, str(root))
    import av
    import torch
    torch.backends.cudnn.benchmark = True
    from rife.train_log.RIFE_HDv3 import Model

    model = Model()
    _rife_load_model(model, weights, torch)
    model.eval()
    with av.open(str(source)) as container, av.open(str(destination), "w") as out, torch.inference_mode():
        stream = container.streams.video[0]
        source_rate = Fraction(stream.average_rate)
        video = out.add_stream("libx264", rate=target_fps, options={"crf": "14", "preset": "slow"})
        video.width, video.height = stream.width, stream.height
        video.pix_fmt = "yuv420p"
        frames = iter(container.decode(stream))
        for _ in range(trim_start):
            next(frames)
        source_frames = stream.frames or round(float(stream.duration * stream.time_base) * float(source_rate))
        total = round(source_frames * target_fps / float(source_rate))
        decoded_index = -1
        decoded: dict[int, Any] = {}
        for batch_start in range(0, total, 8):
            target_indices = list(range(batch_start, min(batch_start + 8, total)))
            positions = []
            for target_index in target_indices:
                source_position = Fraction(target_index) * source_rate / target_fps
                left_index = min(int(source_position), source_frames - 1)
                right_index = min(left_index + 1, source_frames - 1)
                positions.append((target_index, left_index, right_index, float(source_position - left_index)))
            required = {frame for _, left, right, _ in positions for frame in (left, right)}
            maximum_required = max(required)
            while decoded_index < maximum_required:
                decoded_index += 1
                frame = _rife_tensor(next(frames), torch)
                if decoded_index in required:
                    decoded[decoded_index] = frame
            interpolated = [item for item in positions if 0 < item[3] < 1]
            inferred: dict[int, Any] = {}
            if interpolated:
                first = torch.cat([decoded[left] for _, left, _, _ in interpolated], dim=0)
                second = torch.cat([decoded[right] for _, _, right, _ in interpolated], dim=0)
                weights = [weight for _, _, _, weight in interpolated]
                results = model.inference_batch(first, second, weights)
                inferred = {item[0]: results[offset].unsqueeze(0) for offset, item in enumerate(interpolated)}
            for target_index, left, _right, weight in positions:
                image = inferred[target_index] if weight else decoded[left]
                _write_frame(out, video, image, target_index, target_fps, av, torch)
            decoded = {index: tensor for index, tensor in decoded.items() if index >= decoded_index - 16}
        for packet in video.encode():
            out.mux(packet)


def _rife_load_model(model: Any, weights: Path, torch: Any) -> None:
    """Load either the upstream wrapped checkpoint or a plain state dict."""
    checkpoint = torch.load(str(weights), map_location="cpu", weights_only=True)
    if not isinstance(checkpoint, dict):
        _fail("VIDEO_POSTPROC_RIFE_MODEL_INVALID", "RIFE 权重不是状态字典")
    expected = model.flownet.state_dict()
    normalized = {key.removeprefix("module."): value for key, value in checkpoint.items() if isinstance(key, str)}
    if not all(key in normalized and normalized[key].shape == expected[key].shape for key in expected):
        _fail("VIDEO_POSTPROC_RIFE_MODEL_INVALID", "RIFE 权重与当前模型结构不匹配")
    model.flownet.load_state_dict({key: normalized[key] for key in expected}, strict=True)
    model.flownet.to(device="cuda" if torch.cuda.is_available() else "cpu")


def _rife_tensor(frame, torch):
    tensor = torch.from_numpy(frame.to_ndarray(format="rgb24")).permute(2, 0, 1).unsqueeze(0)
    tensor = tensor.to(device="cuda", dtype=torch.float32).div_(255)
    return torch.nn.functional.pad(tensor, (0, -frame.width % 128, 0, -frame.height % 128))


def _write_frame(out, video, image, index, fps, av, torch):
    pixels = image[0, :, :video.height, :video.width].permute(1, 2, 0)
    frame = av.VideoFrame.from_ndarray(pixels.mul(255).clamp_(0, 255).round_().to(torch.uint8).cpu().numpy(), format="rgb24")
    frame.pts = index
    frame.time_base = Fraction(1, fps)
    for packet in video.encode(frame):
        out.mux(packet)


def seedvr2_arguments(
    python: Path, wrapper: Path, source: Path, destination: Path,
    cli: Path, model: Path, resolution: int, batch_size: int,
) -> list[str]:
    temporal_overlap = 4 if batch_size >= 21 else 1 if batch_size > 1 else 0
    chunk_size = 0 if batch_size >= 21 else batch_size - temporal_overlap
    return [
        str(python), str(wrapper), str(source),
        "--output", str(destination),
        "--model_dir", str(model),
        "--dit_model", DIT_MODEL,
        "--resolution", str(resolution),
        "--batch_size", str(batch_size),
        "--attention_mode", "sdpa",
        "--video_backend", "ffmpeg",
        "--dit_offload_device", "cpu",
        "--vae_offload_device", "cpu",
        "--tensor_offload_device", "cpu",
        "--blocks_to_swap", "32",
        "--swap_io_components",
        "--vae_encode_tiled",
        "--vae_decode_tiled",
        "--vae_encode_tile_size", "512",
        "--vae_decode_tile_size", "512",
        "--vae_encode_tile_overlap", "64",
        "--vae_decode_tile_overlap", "64",
        "--chunk_size", str(chunk_size),
        "--temporal_overlap", str(temporal_overlap),
    ]


def seedvr2_resolution(source_width: int, source_height: int, width: int, height: int) -> int:
    """Return the CLI short-side target after matching SeedVR2 resize geometry.

    SeedVR2 accepts a short-side resolution and derives the long side with
    torchvision's integer resize. The host sends the already-derived width and
    height, so this check prevents an aspect-ratio-changing target or a
    downscale from reaching the model.
    """
    if min(source_width, source_height, width, height) < 1:
        _fail("VIDEO_POSTPROC_INVALID_REQUEST", "SeedVR2 目标宽高无效")
    if width % 2 or height % 2:
        _fail("VIDEO_POSTPROC_INVALID_REQUEST", "SeedVR2 目标宽高必须是偶数")
    if min(width, height) < min(source_width, source_height):
        _fail("VIDEO_POSTPROC_INVALID_REQUEST", "SeedVR2 目标短边不能小于源视频短边")
    target_short = min(width, height)
    source_short = min(source_width, source_height)
    source_long = max(source_width, source_height)
    scaled_long = (target_short * source_long) // source_short
    expected_long = scaled_long - (scaled_long % 2)
    expected = (target_short, expected_long) if source_width <= source_height else (expected_long, target_short)
    if expected != (width, height):
        _fail(
            "VIDEO_POSTPROC_INVALID_REQUEST",
            f"SeedVR2 目标宽高必须保持源视频宽高比；期望 {expected[0]}×{expected[1]}",
        )
    return target_short


def _seedvr2(
    source: Path, destination: Path, width: int, height: int, work: Path,
    cli: Path, model: Path, batch_size: int, ffprobe: Path,
) -> None:
    """Run the fixed SeedVR2 CLI for the validated short-side target."""
    source_info = probe(ffprobe, source)
    resolution = seedvr2_resolution(source_info["width"], source_info["height"], width, height)
    command = seedvr2_arguments(Path(sys.executable), SEEDVR2_WRAPPER, source, destination, cli, model, resolution, batch_size)
    env = {**os.environ, "ZANE_SEEDVR2_CLI_PATH": str(cli), "PYTHONUTF8": "1"}
    ffmpeg_dir = str(ffprobe.parent)
    try:
        env["PATH"] = ffmpeg_dir + os.pathsep + env.get("PATH", "")
    except Exception:
        pass
    try:
        completed = subprocess.run(
            command, cwd=work, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=21_600,
            shell=False, env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        _fail("VIDEO_POSTPROC_PROCESS_FAILED", "无法运行 SeedVR2：" + str(error))
    if completed.returncode != 0:
        _fail("VIDEO_POSTPROC_PROCESS_FAILED", f"SeedVR2 退出码 {completed.returncode}：" + (completed.stdout or "")[-MAX_STDERR_CHARS:])


def execute(
    value: Any,
    *,
    interpolate: Callable[[Path, Path, int, int, Path, Path], None] = _rife,
    upscale: Callable[[Path, Path, int, int, Path, Path, Path, int, Path], None] = _seedvr2,
) -> dict[str, Any]:
    request = parse_request(value)
    work: Path = request["workDirectory"]
    source: Path = request["inputPath"]
    if not work.is_dir():
        _fail("VIDEO_POSTPROC_INVALID_REQUEST", "workDirectory 必须是已存在的目录")
    if not source.is_file():
        _fail("VIDEO_POSTPROC_INVALID_REQUEST", "inputPath 不存在")
    if not request["rifeModelPath"].is_file() or not request["rifeRoot"].is_dir():
        _fail("VIDEO_POSTPROC_INVALID_REQUEST", "RIFE 目录或权重不存在")
    if not request["seedvr2CliPath"].is_file():
        _fail("VIDEO_POSTPROC_PROCESS_FAILED", "SeedVR2 CLI 不存在")
    if not SEEDVR2_WRAPPER.is_file():
        _fail("VIDEO_POSTPROC_PROCESS_FAILED", "SeedVR2 兼容包装不存在")
    if not (request["modelPath"] / DIT_MODEL).is_file() or not (request["modelPath"] / VAE_MODEL).is_file():
        _fail("VIDEO_POSTPROC_INVALID_REQUEST", "SeedVR2 DiT 或 VAE 权重不存在")
    _ensure_clean(work)
    info = probe(request["ffprobePath"], source)
    if request["trimStartFrames"] >= info["frames"] - 1:
        _fail("VIDEO_POSTPROC_INVALID_REQUEST", "裁头帧数超过输入范围")
    if request["targetFps"] < info["fps"]:
        _fail("VIDEO_POSTPROC_INVALID_REQUEST", "目标帧率不能低于输入帧率")
    seedvr2_resolution(
        info["width"], info["height"],
        request["output"]["width"], request["output"]["height"],
    )
    ffmpeg = _ffmpeg_for(request["ffprobePath"])
    audio: Path | None = None
    rife_source = source
    if info["hasAudio"] and request["output"]["keepAudio"]:
        audio = work / "source-audio.m4a"
        _trim_audio(ffmpeg, source, audio, request["trimStartFrames"] / info["fps"], work)
        rife_source = work / "source-silent.mp4"
        _mux(ffmpeg, source, None, rife_source, work)
    interpolated: Path = work / INTERPOLATED
    interpolate(rife_source, interpolated, request["trimStartFrames"], request["targetFps"], request["rifeRoot"], request["rifeModelPath"])
    if not interpolated.is_file():
        _fail("VIDEO_POSTPROC_OUTPUT_INVALID", "RIFE 未生成补帧视频")
    if audio is not None and request["output"]["keepAudio"]:
        merged = work / "interpolated-audio.mp4"
        _mux(ffmpeg, interpolated, audio, merged, work)
        os.replace(merged, interpolated)
    upscaled: Path = work / UPSCALED
    upscale(
        interpolated, upscaled, request["output"]["width"], request["output"]["height"], work,
        request["seedvr2CliPath"], request["modelPath"], request["seedvr2BatchSize"], request["ffprobePath"],
    )
    if not upscaled.is_file():
        _fail("VIDEO_POSTPROC_OUTPUT_INVALID", "SeedVR2 未生成超分视频")
    if audio is not None and request["output"]["keepAudio"]:
        merged = work / "upscaled-audio.mp4"
        _mux(ffmpeg, upscaled, audio, merged, work)
        os.replace(merged, upscaled)
    kept_frames = info["frames"] - request["trimStartFrames"]
    expected_frames = round(kept_frames * request["targetFps"] / info["fps"])
    expected_duration = kept_frames / info["fps"]
    _validate_output(
        request["ffprobePath"], interpolated, info["width"], info["height"], request["targetFps"],
        expected_frames, expected_duration, info["hasAudio"] and request["output"]["keepAudio"], expected_duration if info["hasAudio"] else 0,
    )
    _validate_output(
        request["ffprobePath"], upscaled, request["output"]["width"], request["output"]["height"],
        request["targetFps"], expected_frames, expected_duration,
        request["output"]["keepAudio"] and info["hasAudio"], expected_duration if info["hasAudio"] else 0,
    )
    return {"ok": True, "interpolated": INTERPOLATED, "upscaled": UPSCALED}


def _validate_output(
    ffprobe: Path, path: Path, width: int, height: int, fps: int,
    expected_frames: int, expected_duration: float, audio: bool, expected_audio_duration: float = 0,
) -> None:
    info = probe(ffprobe, path)
    if (info["width"], info["height"]) != (width, height) or abs(info["fps"] - fps) > 0.05:
        _fail("VIDEO_POSTPROC_OUTPUT_INVALID", path.name + " 尺寸或帧率不符")
    if abs(info["frames"] - expected_frames) > 1:
        _fail("VIDEO_POSTPROC_OUTPUT_INVALID", path.name + " 帧数不符")
    if abs(info["duration"] - expected_duration) > max(0.1, 2 / fps):
        _fail("VIDEO_POSTPROC_OUTPUT_INVALID", path.name + " 时长不符")
    if audio != info["hasAudio"]:
        _fail("VIDEO_POSTPROC_OUTPUT_INVALID", path.name + " 音轨状态不符")
    if audio and info.get("audioDuration", 0) and abs(info["audioDuration"] - expected_audio_duration) > max(0.25, 2 / fps):
        _fail("VIDEO_POSTPROC_OUTPUT_INVALID", path.name + " 音轨时长不符")


def _ensure_clean(work: Path) -> None:
    for name in (INTERPOLATED, UPSCALED, "source-audio.m4a", "source-silent.mp4", "interpolated-audio.mp4", "upscaled-audio.mp4"):
        candidate = work / name
        if candidate.exists() or candidate.is_symlink():
            candidate.unlink()


def main(**adapters) -> int:
    try:
        request_bytes = sys.stdin.buffer.read(16_385)
        if len(request_bytes) > 16_384:
            _fail("VIDEO_POSTPROC_INVALID_REQUEST", "runner 请求超过 16 KiB")
        payload = json.loads(request_bytes.decode("utf-8"))
        receipt = execute(payload, **adapters)
    except RunnerError as error:
        sys.stderr.buffer.write(f"{error.code}: {error}\n".encode("utf-8", errors="replace"))
        sys.stdout.write(json.dumps({"ok": False, "code": error.code, "error": str(error)[:500]}))
        return error.status
    except Exception as error:
        message = str(error)[:500]
        sys.stderr.buffer.write(f"VIDEO_POSTPROC_PROCESS_FAILED: {message}\n".encode("utf-8", errors="replace"))
        sys.stdout.write(json.dumps({"ok": False, "code": "VIDEO_POSTPROC_PROCESS_FAILED", "error": message}))
        return 1
    sys.stdout.write(json.dumps(receipt))
    return 0

if __name__ == "__main__":
    sys.exit(main())
