"""Shared video post-processing primitives (RelayVSR x2 weights, Tela version, readiness).

The settings domain and the `core.code` host operation both need the exact same
dependency checks, so the vocabulary lives here instead of being duplicated on
either side of the domains/engine boundary.
"""
from __future__ import annotations

import asyncio
import math
import os
from pathlib import Path
import re
import subprocess
from typing import Any, Awaitable, Callable

VIDEO_POSTPROC_SETTING_KEY = "video-postproc"
VIDEO_POSTPROC_FORMAT = "zane-studio.video-postproc/v2"
VIDEO_POSTPROC_NEXT_ACTION = "check_video_postproc_readiness"
VIDEO_POSTPROC_DECLARATION_TYPE = "video_postprocess"
VIDEO_POSTPROC_DEFAULT_SHORT_SIDE = 1080
RELAY_VSR_SELECTOR = "relayvsr:x2"
MAX_VIDEO_POSTPROC_INPUT_BYTES = 4 * 1024**3
MAX_VIDEO_POSTPROC_OUTPUT_BYTES = 8 * 1024**3
UPSCALE_INTERVAL_DEFAULT = 15
UPSCALE_INTERVAL_MIN = 1
UPSCALE_INTERVAL_MAX = 120

# Either the quantised x2 DiT or one of the half-precision variants satisfies
# the readiness check; the host never picks a weight file on its own.
RELAY_VSR_DIT_NAMES: tuple[str, ...] = (
    "relayvsr_x2_lightx2v_int8_convrot.safetensors",
    "relayvsr_x2_lightx2v_bf16.safetensors",
    "relayvsr_x2_lightx2v_fp16.safetensors",
)
RELAY_VSR_VAE_NAMES: tuple[str, ...] = (
    "relayvsr_flash_vae_x2_fp32.safetensors",
    "relayvsr_flash_vae_x2_bf16.safetensors",
    "relayvsr_flash_vae_x2_fp16.safetensors",
)
RELAY_VSR_DIT_DIRS: tuple[str, ...] = ("diffusion_models", "upscale_models")
RELAY_VSR_VAE_DIRS: tuple[str, ...] = ("vae", "")
MIN_RELAY_VSR_VERSION: tuple[int, int, int] = (0, 5, 19)
TELA_VERSION_PROBE_TIMEOUT_SECONDS = 10.0

_TELA_VERSION_RE = re.compile(
    r"(?:^|\s)(?:sfumato\s+)?tela(?=$|[\s(])[^\S\r\n]*v?(\d+)\.(\d+)\.(\d+)(?=$|[\s(+])",
    re.IGNORECASE,
)
_TELA_ENV_ALLOW = frozenset(
    {
        "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP",
        "USERPROFILE", "HOME", "LANG", "LC_ALL", "NVIDIA_VISIBLE_DEVICES", "CUDA_VISIBLE_DEVICES",
    }
)

VIDEO_POSTPROC_DEFAULTS: dict[str, Any] = {
    "revision": 0,
    "enabled": False,
    "pythonPath": "",
    "runnerPath": "",
    "rifeRoot": "",
    "rifeModelPath": "",
    "ffprobePath": "",
    "timeoutSeconds": 3600,
    "upscaleInterval": UPSCALE_INTERVAL_DEFAULT,
    "upscaleDetail": None,
}
VIDEO_POSTPROC_PATH_FIELDS: tuple[str, ...] = ("pythonPath", "runnerPath", "rifeRoot", "rifeModelPath", "ffprobePath")

VersionProber = Callable[..., Awaitable[str | None]]


def _format_upscale_detail(value: float) -> str:
    text = repr(float(value))
    return text[:-2] if text.endswith(".0") else text


def upscaler_spec(name: str, interval: int | None = None, detail: float | None = None) -> str:
    """Render the Tela `--upscaler` spec with a single fixed knob order.

    With no knobs the bare weight name is returned byte-for-byte as before.
    Invalid knobs raise instead of ever being rendered into a request.
    """
    if not isinstance(name, str) or not name:
        raise ValueError("upscaler name 必须是非空字符串")
    if interval is not None:
        if isinstance(interval, bool) or not isinstance(interval, int) or not UPSCALE_INTERVAL_MIN <= interval <= UPSCALE_INTERVAL_MAX:
            raise ValueError(f"upscale interval 必须是 {UPSCALE_INTERVAL_MIN}..{UPSCALE_INTERVAL_MAX} 的整数")
    normalized_detail: float | None = None
    if detail is not None:
        if isinstance(detail, bool) or not isinstance(detail, (int, float)):
            raise ValueError("upscale detail 必须是 0..1 之间的浮点数")
        normalized_detail = float(detail)
        if not math.isfinite(normalized_detail) or not 0.0 <= normalized_detail <= 1.0:
            raise ValueError("upscale detail 必须是 0..1 之间的有限浮点数")
    parts = [name]
    if interval is not None:
        parts.append(f"interval={interval}")
    if normalized_detail is not None:
        parts.append(f"detail={_format_upscale_detail(normalized_detail)}")
    return ":".join(parts)


def _projected_upscale_interval(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return UPSCALE_INTERVAL_DEFAULT
    return value if UPSCALE_INTERVAL_MIN <= value <= UPSCALE_INTERVAL_MAX else UPSCALE_INTERVAL_DEFAULT


def _projected_upscale_detail(value: Any) -> float | None:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or not 0.0 <= number <= 1.0:
        return None
    return number


def project_video_postproc_settings(
    saved: dict[str, Any] | None, revision: int, tela: dict[str, Any]
) -> dict[str, Any]:
    """Project the exact Node wire shape in schema key order.

    `configured` spans both documents: the RIFE/ffprobe paths live here while the
    Tela executable and model root stay in the Tela settings document.
    """
    merged = {**VIDEO_POSTPROC_DEFAULTS, **({} if saved is None else saved), "revision": int(revision)}
    configured = all(bool(merged[field]) for field in VIDEO_POSTPROC_PATH_FIELDS) and bool(
        tela.get("executablePath") and tela.get("modelsPath")
    )
    return {
        "id": VIDEO_POSTPROC_SETTING_KEY,
        "format": VIDEO_POSTPROC_FORMAT,
        "revision": int(merged["revision"]),
        "enabled": bool(merged["enabled"]),
        "pythonPath": str(merged["pythonPath"]),
        "runnerPath": str(merged["runnerPath"]),
        "rifeRoot": str(merged["rifeRoot"]),
        "rifeModelPath": str(merged["rifeModelPath"]),
        "ffprobePath": str(merged["ffprobePath"]),
        "timeoutSeconds": int(merged["timeoutSeconds"]),
        "upscaleInterval": _projected_upscale_interval(merged.get("upscaleInterval")),
        "upscaleDetail": _projected_upscale_detail(merged.get("upscaleDetail")),
        "configured": configured,
        "nextAction": VIDEO_POSTPROC_NEXT_ACTION,
    }


def tela_version_supported(output: str) -> bool:
    """Match the Node regex that decides whether Tela can run RelayVSR (>= 0.5.19)."""
    match = _TELA_VERSION_RE.search(output or "")
    if match is None:
        return False
    found = tuple(int(part) for part in match.groups())
    return found >= MIN_RELAY_VSR_VERSION


def _tela_probe_env() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key.upper() in _TELA_ENV_ALLOW}


async def probe_tela_version(executable: str, *, timeout_seconds: float = TELA_VERSION_PROBE_TIMEOUT_SECONDS) -> str | None:
    """Run `<tela> --version` once and return stdout, or None when it cannot be read.

    Only the readiness check calls this; reads and updates never start a process.

    Uses a synchronous `subprocess.run` offloaded to a worker thread instead of
    `asyncio.create_subprocess_exec`: readiness checks run on per-request event
    loops in worker threads, where asyncio's child-watcher raises
    `NotImplementedError` on Windows. The thread-based runner matches the
    provider subprocess pattern used elsewhere in the engine.
    """
    if not executable:
        return None

    def _run() -> str | None:
        try:
            completed = subprocess.run(
                [executable, "--version"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=_tela_probe_env(),
                timeout=max(1.0, float(timeout_seconds)),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                check=False,
            )
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
        if completed.returncode != 0:
            return None
        return (completed.stdout or b"").decode("utf-8", "replace")

    return await asyncio.to_thread(_run)


def first_existing_file(candidates: list[Path]) -> Path | None:
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def relay_vsr_weights(models_root: str) -> tuple[Path | None, Path | None]:
    """Locate the RelayVSR x2 DiT and Flash VAE inside the Tela model root."""
    if not models_root:
        return None, None
    root = Path(models_root)
    dit = first_existing_file([root / directory / name for directory in RELAY_VSR_DIT_DIRS for name in RELAY_VSR_DIT_NAMES])
    vae = first_existing_file([root / directory / name for directory in RELAY_VSR_VAE_DIRS for name in RELAY_VSR_VAE_NAMES])
    return dit, vae


def _is_file(path: str) -> bool:
    if not path:
        return False
    try:
        return Path(path).is_file()
    except OSError:
        return False


def _is_dir(path: str) -> bool:
    if not path:
        return False
    try:
        return Path(path).is_dir()
    except OSError:
        return False


async def inspect_video_postproc(
    settings: dict[str, Any],
    tela: dict[str, Any],
    *,
    version_prober: VersionProber | None = None,
) -> dict[str, Any]:
    """Read-only readiness inspection mirroring the retired Node `inspect()`."""
    prober = version_prober or probe_tela_version
    checks: list[dict[str, str]] = []

    def check(code: str, status: str, message: str) -> None:
        checks.append({"code": code, "status": status, "message": message[:500]})

    enabled = bool(settings.get("enabled"))
    configured = bool(settings.get("configured"))
    python_exists = _is_file(str(settings.get("pythonPath") or ""))
    runner_exists = _is_file(str(settings.get("runnerPath") or ""))
    ffprobe_exists = _is_file(str(settings.get("ffprobePath") or ""))
    rife_files_exist = _is_dir(str(settings.get("rifeRoot") or "")) and _is_file(str(settings.get("rifeModelPath") or ""))
    models_path = str(tela.get("modelsPath") or "")
    executable_path = str(tela.get("executablePath") or "")
    relay_vsr: dict[str, bool] = {
        "ditFound": False,
        "vaeFound": False,
        "executableExists": False,
        "versionSupported": False,
    }

    if not enabled:
        check("VIDEO_POSTPROC_DISABLED", "warn", "视频后处理未启用")
    if not configured:
        check("VIDEO_POSTPROC_NOT_CONFIGURED", "fail", "请先配置 Python、runner、RIFE、ffprobe 以及 Tela 可执行文件和模型目录")
    check(
        "VIDEO_POSTPROC_PYTHON_OK" if python_exists else "VIDEO_POSTPROC_PYTHON_MISSING",
        "pass" if python_exists else "fail",
        "Python 入口存在" if python_exists else "Python 入口不存在",
    )
    check(
        "VIDEO_POSTPROC_RUNNER_OK" if runner_exists else "VIDEO_POSTPROC_RUNNER_MISSING",
        "pass" if runner_exists else "fail",
        "runner 脚本存在" if runner_exists else "runner 脚本不存在",
    )
    check(
        "VIDEO_POSTPROC_FFPROBE_OK" if ffprobe_exists else "VIDEO_POSTPROC_FFPROBE_MISSING",
        "pass" if ffprobe_exists else "fail",
        "ffprobe 存在" if ffprobe_exists else "ffprobe 不存在",
    )
    check(
        "VIDEO_POSTPROC_RIFE_OK" if rife_files_exist else "VIDEO_POSTPROC_RIFE_MISSING",
        "pass" if rife_files_exist else "fail",
        "RIFE 目录与权重存在" if rife_files_exist else "RIFE 目录或权重不存在",
    )
    if not models_path:
        check("VIDEO_POSTPROC_RELAYVSR_MODELS_MISSING", "fail", "未配置 Tela 模型目录")
    if not executable_path:
        check("VIDEO_POSTPROC_TELA_EXECUTABLE_MISSING", "fail", "未配置 Tela 可执行文件")
    if models_path:
        dit, vae = relay_vsr_weights(models_path)
        relay_vsr["ditFound"] = dit is not None
        relay_vsr["vaeFound"] = vae is not None
        check(
            "VIDEO_POSTPROC_RELAYVSR_DIT_OK" if relay_vsr["ditFound"] else "VIDEO_POSTPROC_RELAYVSR_DIT_MISSING",
            "pass" if relay_vsr["ditFound"] else "fail",
            "RelayVSR DiT 权重存在" if relay_vsr["ditFound"] else "RelayVSR DiT 权重不存在",
        )
        check(
            "VIDEO_POSTPROC_RELAYVSR_VAE_OK" if relay_vsr["vaeFound"] else "VIDEO_POSTPROC_RELAYVSR_VAE_MISSING",
            "pass" if relay_vsr["vaeFound"] else "fail",
            "RelayVSR Flash VAE 权重存在" if relay_vsr["vaeFound"] else "RelayVSR Flash VAE 权重不存在",
        )
    if executable_path:
        relay_vsr["executableExists"] = _is_file(executable_path)
        check(
            "VIDEO_POSTPROC_TELA_EXECUTABLE_OK" if relay_vsr["executableExists"] else "VIDEO_POSTPROC_TELA_EXECUTABLE_MISSING",
            "pass" if relay_vsr["executableExists"] else "fail",
            "Tela 可执行文件存在" if relay_vsr["executableExists"] else "Tela 可执行文件不存在",
        )
        if relay_vsr["executableExists"]:
            try:
                budget = min(TELA_VERSION_PROBE_TIMEOUT_SECONDS, float(settings.get("timeoutSeconds") or TELA_VERSION_PROBE_TIMEOUT_SECONDS))
                output = await prober(executable_path, timeout_seconds=budget)
            except Exception:
                output = None
            if output is None:
                check("VIDEO_POSTPROC_TELA_VERSION_CHECK_FAILED", "fail", "无法读取 Tela 版本")
            else:
                relay_vsr["versionSupported"] = tela_version_supported(output)
                check(
                    "VIDEO_POSTPROC_TELA_VERSION_OK" if relay_vsr["versionSupported"] else "VIDEO_POSTPROC_TELA_VERSION_UNSUPPORTED",
                    "pass" if relay_vsr["versionSupported"] else "fail",
                    "Tela 版本支持 RelayVSR（最低 0.5.19）" if relay_vsr["versionSupported"] else "Tela 版本低于 RelayVSR 所需的 0.5.19",
                )

    ready = bool(
        enabled
        and configured
        and python_exists
        and runner_exists
        and ffprobe_exists
        and rife_files_exist
        and relay_vsr["ditFound"]
        and relay_vsr["vaeFound"]
        and relay_vsr["executableExists"]
        and relay_vsr["versionSupported"]
    )
    return {
        "revision": int(settings.get("revision") or 0),
        "configured": configured,
        "enabled": enabled,
        "ready": ready,
        "pythonExists": python_exists,
        "runnerExists": runner_exists,
        "rifeFilesExist": rife_files_exist,
        "ffprobeExists": ffprobe_exists,
        "relayVsr": relay_vsr,
        "checks": checks,
    }
