"""Tela foundation layer: runtime/doctor probe, hardware watermark, L0-L3 preflight & artifact ledger."""
from __future__ import annotations

import ctypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from typing import Any

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_VERSION_RE = re.compile(r"\bv?(\d+)\.(\d+)\.(\d+)\b")
_SPECTRAL_RE = re.compile(r"^(?:off|speed|on(?::\d+(?:\.\d+)?(?::\d+(?:\.\d+)?)?)?|fixed:[A-Za-z0-9_.,:@+-]+)$")
_LATENT_UPSCALER_RE = re.compile(
    r"^(?:off|[A-Za-z0-9_.-]+(?::(?:[1-9]\d*\+[1-9]\d*|split=0?\.\d+|denoise=(?:1(?:\.0+)?|0?\.\d+)|x\d+(?:\.\d+)?|size=[1-9]\d*x[1-9]\d*))*)$"
)
_VIDEO_PRESET_RE = re.compile(r"^[A-Za-z0-9_-]{1,24}$")
_DISTILLED_CHECKPOINT_RE = re.compile(r"(?:turbo|distill|4step|8step|fusion)", re.IGNORECASE)

TELA_STARTUP_STEP_FLAGS = frozenset({"quant", "refiner-residency", "cuda-graph"})
TELA_WINDOWS_EMBED_PROMPT_LIMIT = 3000
TELA_MIN_SUPPORTED_VERSION = (0, 5, 1)
TELA_V0524_VERSION = (0, 5, 24)
TELA_RECOMMENDED_VERSION = (0, 5, 25)

_PROBE_CACHE_TTL_SECONDS = 60.0
_PROBE_CACHE: dict[tuple[str, int, int], tuple[float, dict[str, Any]]] = {}


def clear_probe_cache() -> None:
    _PROBE_CACHE.clear()


def parse_tela_version(text: str | None) -> tuple[int, int, int] | None:
    if not text or not isinstance(text, str):
        return None
    match = _VERSION_RE.search(text)
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def format_version(version: tuple[int, int, int] | None) -> str | None:
    if version is None:
        return None
    return f"{version[0]}.{version[1]}.{version[2]}"


def derive_tela_capabilities(
    version: tuple[int, int, int] | None,
    doctor_text: str | None = None,
) -> dict[str, Any]:
    """Derive machine-readable Tela engine capabilities from version + doctor output."""
    has_v0524 = version is not None and version >= TELA_V0524_VERSION
    has_min = version is not None and version >= TELA_MIN_SUPPORTED_VERSION
    doc_lower = (doctor_text or "").lower()

    codec_gazer: bool | None = None
    if "codec_gazer" in doc_lower or "codecop" in doc_lower:
        if any(tok in doc_lower for tok in ("missing", "not found", "unavailable", "disabled", "fail")):
            codec_gazer = False
        else:
            codec_gazer = True
    elif version is not None:
        codec_gazer = has_v0524

    cuda_ok: bool | None = None
    if "cuda" in doc_lower:
        cuda_ok = not any(tok in doc_lower for tok in ("cuda: fail", "cuda unavailable", "no cuda"))

    ffmpeg_ok: bool | None = None
    if "ffmpeg" in doc_lower:
        ffmpeg_ok = not any(tok in doc_lower for tok in ("ffmpeg: fail", "ffmpeg not found", "ffmpeg missing"))

    return {
        "version": format_version(version),
        "versionTuple": list(version) if version is not None else None,
        "minSupportedVersion": format_version(TELA_MIN_SUPPORTED_VERSION),
        "recommendedVersion": format_version(TELA_RECOMMENDED_VERSION),
        "serve": has_min if version is not None else True,
        "liteca": has_v0524 if version is not None else None,
        "spectralSpeed": has_v0524 if version is not None else None,
        "videoCodec": has_v0524 if version is not None else None,
        "latentUpscalerSteps": has_v0524 if version is not None else None,
        "metadataSidecar": has_v0524 if version is not None else None,
        "codecGazer": codec_gazer,
        "cudaOk": cuda_ok,
        "ffmpegOk": ffmpeg_ok,
    }


def _probe_system_memory() -> dict[str, Any]:
    """Read physical RAM and system commit limit (Windows pagefile / Linux RAM+Swap)."""
    if os.name == "nt":
        class _MemoryStatusEx(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        try:
            stat = _MemoryStatusEx()
            stat.dwLength = ctypes.sizeof(_MemoryStatusEx)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
                mib = 1024 * 1024
                return {
                    "available": True,
                    "platform": "windows",
                    "totalPhysicalMiB": int(stat.ullTotalPhys // mib),
                    "availablePhysicalMiB": int(stat.ullAvailPhys // mib),
                    "totalCommitMiB": int(stat.ullTotalPageFile // mib),
                    "availableCommitMiB": int(stat.ullAvailPageFile // mib),
                    "memoryLoadPercent": int(stat.dwMemoryLoad),
                }
        except (AttributeError, OSError):
            return {"available": False, "platform": "windows"}
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        try:
            parsed: dict[str, int] = {}
            for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                key, _, rest = line.partition(":")
                parts = rest.strip().split()
                if parts and parts[0].isdigit():
                    parsed[key] = int(parts[0]) // 1024  # KiB -> MiB
            total_phys = parsed.get("MemTotal", 0)
            avail_phys = parsed.get("MemAvailable", parsed.get("MemFree", 0))
            total_swap = parsed.get("SwapTotal", 0)
            free_swap = parsed.get("SwapFree", 0)
            return {
                "available": True,
                "platform": "linux",
                "totalPhysicalMiB": total_phys,
                "availablePhysicalMiB": avail_phys,
                "totalCommitMiB": total_phys + total_swap,
                "availableCommitMiB": avail_phys + free_swap,
            }
        except OSError:
            pass
    return {"available": False, "platform": os.name}


def _probe_nvidia_vram(device: int = 0) -> dict[str, Any]:
    """Query NVIDIA GPU VRAM headroom via nvidia-smi without importing torch."""
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=index,name,memory.total,memory.free,memory.used",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5.0,
            creationflags=_CREATE_NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {"available": False, "device": int(device)}
    if proc.returncode != 0 or not proc.stdout.strip():
        return {"available": False, "device": int(device)}
    gpus: list[dict[str, Any]] = []
    for raw_line in proc.stdout.strip().splitlines():
        parts = [p.strip() for p in raw_line.split(",")]
        if len(parts) < 5:
            continue
        try:
            gpus.append(
                {
                    "index": int(parts[0]),
                    "name": parts[1],
                    "totalMiB": int(float(parts[2])),
                    "freeMiB": int(float(parts[3])),
                    "usedMiB": int(float(parts[4])),
                }
            )
        except ValueError:
            continue
    if not gpus:
        return {"available": False, "device": int(device)}
    selected = next((g for g in gpus if g["index"] == int(device)), gpus[0])
    return {"available": True, "device": selected["index"], **selected, "gpuCount": len(gpus)}


def probe_hardware_resources(device: int = 0) -> dict[str, Any]:
    """Return GPU VRAM + system RAM/commit watermark and actionable warnings."""
    gpu = _probe_nvidia_vram(device=device)
    memory = _probe_system_memory()
    warnings: list[dict[str, str]] = []
    if gpu.get("available") and int(gpu.get("freeMiB") or 0) < 6144:
        warnings.append(
            {
                "code": "LOW_VRAM",
                "message": f"GPU #{gpu.get('device')} 当前可用显存仅 {gpu.get('freeMiB')} MiB（低于 6 GiB 安全线）",
                "suggestion": "建议释放占用显存的进程，或使用 qualityProfile='fast' / 降低分辨率与帧数。",
            }
        )
    if memory.get("available"):
        total_phys = int(memory.get("totalPhysicalMiB") or 0)
        total_commit = int(memory.get("totalCommitMiB") or 0)
        avail_commit = int(memory.get("availableCommitMiB") or 0)
        if total_phys <= 33 * 1024 and total_commit < 45 * 1024:
            warnings.append(
                {
                    "code": "LOW_COMMIT_LIMIT",
                    "message": f"系统物理内存 {total_phys // 1024} GiB 且总提交内存上限仅 {total_commit // 1024} GiB（建议 ≥45 GiB）",
                    "suggestion": "建议调大 Windows 虚拟内存（页面文件）或 Linux Swap 至 45–65 GiB 防止大模型加载 OOM。",
                }
            )
        elif avail_commit < 16 * 1024:
            warnings.append(
                {
                    "code": "LOW_AVAILABLE_COMMIT",
                    "message": f"当前剩余可用提交内存仅 {avail_commit} MiB（低于 16 GiB）",
                    "suggestion": "建议关闭高内存占用应用，避免 Tela 加载权重时被系统终止。",
                }
            )
    return {"gpu": gpu, "memory": memory, "warnings": warnings}


def _run_cli_text(args: list[str], *, timeout_seconds: float) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            creationflags=_CREATE_NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as err:
        return -1, str(err)
    combined = "\n".join(part.strip() for part in (proc.stdout, proc.stderr) if part and part.strip())
    return proc.returncode, combined[:4000]


def probe_tela_runtime(
    executable_path: str | Path,
    *,
    device: int = 0,
    timeout_seconds: float = 10.0,
    use_cache: bool = True,
) -> dict[str, Any]:
    """Execute `tela --version` + `tela doctor` + hardware watermark probe (cached 60s)."""
    exe = Path(str(executable_path)).resolve() if str(executable_path).strip() else None
    mtime_ns = 0
    if exe is not None and exe.is_file():
        try:
            mtime_ns = exe.stat().st_mtime_ns
        except OSError:
            mtime_ns = 0
    cache_key = (str(exe) if exe is not None else "", mtime_ns, int(device))
    now = time.monotonic()
    if use_cache:
        cached = _PROBE_CACHE.get(cache_key)
        if cached is not None and (now - cached[0]) < _PROBE_CACHE_TTL_SECONDS:
            return cached[1]

    hardware = probe_hardware_resources(device=device)
    if exe is None or not exe.is_file():
        result = {
            "executableFound": False,
            "version": None,
            "versionTuple": None,
            "versionRaw": "",
            "doctorOk": False,
            "doctorSummary": "",
            "capabilities": derive_tela_capabilities(None, None),
            "hardware": hardware,
        }
        return result

    ver_rc, ver_text = _run_cli_text([str(exe), "--version"], timeout_seconds=timeout_seconds)
    version_tuple = parse_tela_version(ver_text)
    doc_rc, doc_text = _run_cli_text([str(exe), "doctor"], timeout_seconds=timeout_seconds)
    doctor_ok = doc_rc == 0
    capabilities = derive_tela_capabilities(version_tuple, doc_text)
    result = {
        "executableFound": True,
        "version": format_version(version_tuple),
        "versionTuple": list(version_tuple) if version_tuple is not None else None,
        "versionRaw": ver_text[:400],
        "versionOk": ver_rc == 0 and version_tuple is not None,
        "doctorOk": doctor_ok,
        "doctorSummary": doc_text[:2000],
        "capabilities": capabilities,
        "hardware": hardware,
    }
    if use_cache:
        _PROBE_CACHE[cache_key] = (now, result)
    return result


def resolve_effective_tela_config(config: dict[str, Any], *, prompt_len: int = 0) -> dict[str, Any]:
    """Expand semantic qualityProfile and Windows long-prompt sidecar guard."""
    effective = dict(config)
    profile = effective.get("qualityProfile")
    if profile == "anti_greasy":
        if effective.get("spark") is None:
            effective["spark"] = False
        if effective.get("videoVaeDecodeQuant") is None:
            effective["videoVaeDecodeQuant"] = "fp16"
    elif profile == "fast":
        steps_val = effective.get("steps")
        steps_ok = steps_val is None or (isinstance(steps_val, int) and steps_val >= 10)
        if effective.get("stepCache") is None and steps_ok:
            effective["stepCache"] = "liteca"
        if effective.get("spectral") is None and effective.get("latentUpscaler") in (None, "off"):
            effective["spectral"] = "speed"
    if os.name == "nt" and prompt_len > TELA_WINDOWS_EMBED_PROMPT_LIMIT and effective.get("metadata") == "embed":
        effective["metadata"] = "sidecar"
    return effective


def preflight_tela_config(
    config: dict[str, Any],
    *,
    prompt_len: int = 0,
    runtime_probe: dict[str, Any] | None = None,
    checkpoint_name: str | None = None,
) -> dict[str, Any]:
    """Single-source-of-truth L0-L3 validation & preflight check for Tela config."""
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, Any]] = []

    def add_error(level: str, code: str, message: str) -> None:
        errors.append({"level": level, "code": code, "message": message})

    def add_warning(level: str, code: str, message: str, suggestion: str = "") -> None:
        warnings.append({"level": level, "code": code, "message": message, "suggestion": suggestion})

    # ---- L1: Schema & Range ----
    role = str(config.get("role") or "fl2va")
    if role not in {"image", "fl2va", "ref2va"}:
        add_error("L1", "TELA_INVALID_CONFIG", "Tela role 无效")

    spectral = config.get("spectral")
    if spectral is not None:
        if not isinstance(spectral, bool) and (not isinstance(spectral, str) or not _SPECTRAL_RE.fullmatch(spectral)):
            add_error("L1", "TELA_INVALID_CONFIG", "Tela spectral 无效")

    for key in ("sparkReblockReuse", "swigluQuant"):
        value = config.get(key)
        if value is not None and not isinstance(value, bool):
            add_error("L1", "TELA_INVALID_CONFIG", f"Tela {key} 必须为布尔值")

    cuda_graph = config.get("cudaGraph")
    if cuda_graph is not None and cuda_graph not in {"off", "on", "auto"}:
        add_error("L1", "TELA_INVALID_CONFIG", "Tela cudaGraph 无效")

    refiner_residency = config.get("refinerResidency")
    if refiner_residency is not None and refiner_residency not in {"auto", "host"}:
        add_error("L1", "TELA_INVALID_CONFIG", "Tela refinerResidency 无效")

    crf = config.get("crf")
    if crf is not None and (isinstance(crf, bool) or not isinstance(crf, int) or not 0 <= crf <= 51):
        add_error("L1", "TELA_INVALID_CONFIG", "Tela crf 必须为 0 到 51 的整数")

    latent_upscaler = config.get("latentUpscaler")
    if latent_upscaler is not None:
        if not isinstance(latent_upscaler, str) or ".." in latent_upscaler or not _LATENT_UPSCALER_RE.fullmatch(latent_upscaler):
            add_error("L1", "TELA_INVALID_CONFIG", "Tela latentUpscaler 无效")

    latent_upscaler_steps = config.get("latentUpscalerSteps")
    if latent_upscaler_steps is not None and (isinstance(latent_upscaler_steps, bool) or latent_upscaler_steps not in (1, 2)):
        add_error("L1", "TELA_INVALID_CONFIG", "Tela latentUpscalerSteps 必须为 1 或 2")

    quality_profile = config.get("qualityProfile")
    if quality_profile is not None and quality_profile not in {"anti_greasy", "balanced", "fast"}:
        add_error("L1", "TELA_INVALID_CONFIG", "Tela qualityProfile 无效（仅支持 anti_greasy / balanced / fast）")

    video_codec = config.get("videoCodec")
    if video_codec is not None and video_codec not in {"libx264", "auto", "h264_nvenc"}:
        add_error("L1", "TELA_INVALID_CONFIG", "Tela videoCodec 无效（仅支持 libx264 / auto / h264_nvenc）")

    video_preset = config.get("videoPreset")
    if video_preset is not None and (not isinstance(video_preset, str) or not _VIDEO_PRESET_RE.fullmatch(video_preset)):
        add_error("L1", "TELA_INVALID_CONFIG", "Tela videoPreset 无效")

    vae_dec_quant = config.get("videoVaeDecodeQuant")
    if vae_dec_quant is not None and vae_dec_quant not in {"int8:bf16", "fp16", "bf16"}:
        add_error("L1", "TELA_INVALID_CONFIG", "Tela videoVaeDecodeQuant 无效（仅支持 int8:bf16 / fp16 / bf16）")

    metadata = config.get("metadata")
    if metadata is not None and metadata not in {"embed", "sidecar", "none"}:
        add_error("L1", "TELA_INVALID_CONFIG", "Tela metadata 无效（仅支持 embed / sidecar / none）")

    dub = config.get("dub")
    if dub is not None and not isinstance(dub, bool):
        add_error("L1", "TELA_INVALID_CONFIG", "Tela dub 必须为布尔值")

    steps = config.get("steps")
    if steps is not None and (isinstance(steps, bool) or not isinstance(steps, int) or steps < 1 or steps > 200):
        add_error("L1", "TELA_INVALID_CONFIG", "Tela steps 必须为 1 到 200 的整数")

    effective = resolve_effective_tela_config(config, prompt_len=prompt_len)

    # ---- L2: Cross-Parameter Mutual Exclusion & Model Compatibility ----
    eff_latent = effective.get("latentUpscaler")
    eff_spectral = effective.get("spectral")
    if eff_latent not in (None, "off") and eff_spectral not in (None, False, "off"):
        add_error("L2", "TELA_INVALID_CONFIG", "Tela latentUpscaler 不能与 spectral 同时启用")

    eff_step_cache = effective.get("stepCache")
    if eff_step_cache == "liteca" and isinstance(steps, int) and steps < 10:
        add_error("L2", "TELA_INVALID_CONFIG", "Tela stepCache=liteca 要求 steps >= 10")

    if effective.get("dub") is True and role == "image":
        add_error("L2", "TELA_INVALID_CONFIG", "Tela dub 仅支持视频模式（fl2va / ref2va）")

    if checkpoint_name and _DISTILLED_CHECKPOINT_RE.search(checkpoint_name):
        if isinstance(steps, int) and steps > 12:
            add_warning(
                "L2",
                "TELA_DISTILLED_HIGH_STEPS",
                f"当前权重 {checkpoint_name} 为蒸馏/加速底模，但配置了 steps={steps}",
                "建议将 steps 降至 4–8 步以避免过曝或画面油腻。",
            )

    # ---- L0: Engine Version & Doctor Capability Gate ----
    caps = runtime_probe.get("capabilities") if isinstance(runtime_probe, dict) else None
    if isinstance(caps, dict):
        ver_str = caps.get("version")
        if caps.get("liteca") is False and eff_step_cache == "liteca":
            add_error("L0", "TELA_VERSION_UNSUPPORTED", f"当前 Tela 版本（{ver_str}）不支持 stepCache=liteca（需 >= 0.5.24）")
        if caps.get("spectralSpeed") is False and eff_spectral == "speed":
            add_error("L0", "TELA_VERSION_UNSUPPORTED", f"当前 Tela 版本（{ver_str}）不支持 spectral=speed（需 >= 0.5.24）")
        if caps.get("videoCodec") is False and effective.get("videoCodec") is not None:
            add_error("L0", "TELA_VERSION_UNSUPPORTED", f"当前 Tela 版本（{ver_str}）不支持 videoCodec（需 >= 0.5.24）")
        if caps.get("latentUpscalerSteps") is False and effective.get("latentUpscalerSteps") is not None:
            add_error("L0", "TELA_VERSION_UNSUPPORTED", f"当前 Tela 版本（{ver_str}）不支持 latentUpscalerSteps（需 >= 0.5.24）")
        if caps.get("codecGazer") is False and effective.get("refTokens") == "codec":
            add_error("L0", "TELA_CAPABILITY_UNAVAILABLE", "当前环境未检测到 codec_gazer，不支持 refTokens=codec")

    # ---- L3: Platform & Hardware Resource Watermark ----
    if os.name == "nt" and prompt_len > TELA_WINDOWS_EMBED_PROMPT_LIMIT and config.get("metadata") == "embed":
        add_warning(
            "L3",
            "TELA_WINDOWS_METADATA_SIDECAR",
            f"Windows 提示词长度 {prompt_len} 超过安全阈值，已自动将 metadata 从 embed 降级为 sidecar 防止 WinError 206",
            "无需人工干预，旁路 .json 元数据仍可正常复现。",
        )

    hardware = runtime_probe.get("hardware") if isinstance(runtime_probe, dict) else None
    if isinstance(hardware, dict):
        for hw_warn in hardware.get("warnings") or []:
            if isinstance(hw_warn, dict):
                add_warning(
                    "L3",
                    str(hw_warn.get("code") or "HARDWARE_WARNING"),
                    str(hw_warn.get("message") or ""),
                    str(hw_warn.get("suggestion") or ""),
                )

    startup_flags: list[str] = []
    request_flags: list[str] = []
    if effective.get("attnQuant") or effective.get("videoVaeDecodeQuant"):
        startup_flags.append("quant")
    if effective.get("refinerResidency") is not None:
        startup_flags.append("refiner-residency")
    if effective.get("cudaGraph") is not None:
        startup_flags.append("cuda-graph")
    for key in (
        "sampler", "steps", "cfg", "shift", "spark", "spectral", "latentUpscaler",
        "latentUpscalerSteps", "stepCache", "videoCodec", "videoPreset", "metadata", "dub",
    ):
        if effective.get(key) is not None:
            request_flags.append(key)

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "effectiveConfig": effective,
        "startupRestartFlags": startup_flags,
        "requestFlags": request_flags,
    }


def artifact_meta_path(output_file: Path) -> Path:
    return output_file.with_name(f"{output_file.name}.meta.json")


def write_tela_artifact_meta(output_file: Path, meta: dict[str, Any]) -> Path:
    """Atomically write sidecar `.meta.json` ledger alongside a Tela output file."""
    target = artifact_meta_path(output_file)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schemaVersion": 1,
        "createdAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        **meta,
    }
    raw = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".tela-meta-", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(raw)
        tmp_path.replace(target)
    finally:
        tmp_path.unlink(missing_ok=True)
    return target


def read_tela_artifact_meta(output_file: Path) -> dict[str, Any] | None:
    target = artifact_meta_path(output_file)
    if not target.is_file():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def merge_reproduce_from_meta(
    config: dict[str, Any],
    inputs: dict[str, Any],
    base_meta: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Inherit seed/size/frames/effectiveConfig from a prior artifact ledger (`--from` semantics)."""
    merged_config = dict(base_meta.get("effectiveConfig") or {})
    merged_config.pop("reproduceFrom", None)
    for key, value in config.items():
        if key == "reproduceFrom":
            continue
        if value is not None:
            merged_config[key] = value

    merged_inputs = dict(inputs)
    for key in ("seed", "size", "frames"):
        if merged_inputs.get(key) is None and base_meta.get(key) is not None:
            merged_inputs[key] = base_meta[key]
    return merged_config, merged_inputs
