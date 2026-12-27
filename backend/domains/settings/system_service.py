"""Full system settings parity (connections, Tela, concurrency, local-export, webhook, DirectLLM, MCP) & ComfyUI proxy."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timezone
from ipaddress import ip_address
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any, Literal
from urllib.parse import quote, unquote, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field

from backend.core.config import is_loopback_host
from backend.core.errors import ApiError
from backend.core.redaction import redact_error_text
from backend.core.security import is_public_ip, validate_public_http_url
from backend.engine.scheduler import resolve_step_limits
from backend.engine.tela_foundation import probe_tela_runtime

from backend.engine.providers.blender import resolve_template_entry

from .models import AudioCppTtsUpdateRequest, BlenderUpdateRequest, MusicUpdateRequest, VideoPostprocUpdateRequest
from .repo import SettingsRepository
from .service import QwenTtsSettingsService
from .video_postproc_service import VideoPostprocSettingsService

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_ENV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_MCP_ENV_RE = re.compile(r"^MCP_[A-Z0-9_]{1,124}$")
_TELA_DIRS = ("diffusion_models", "text_encoders", "vae", "loras")
_WEBHOOK_FORMATS = [
    {"id": "discord", "label": "Discord", "maxChars": 1900},
    {"id": "slack", "label": "Slack", "maxChars": 2900},
    {"id": "feishu", "label": "飞书自定义机器人", "maxChars": 3500},
    {"id": "generic", "label": "通用 JSON", "maxChars": 1900},
]
_WEBHOOK_EVENTS = [
    "run.queued",
    "run.started",
    "run.waiting",
    "run.completed",
    "run.failed",
    "run.cancelled",
    "run.stale",
    "step.failed",
    "step.completed_with_errors",
    "review.approve",
    "review.redo",
]
_DEFAULT_WEBHOOK_EVENTS = ["run.waiting", "run.completed", "run.failed", "run.cancelled", "run.stale"]


def _webhook_aggregate_seconds(value: Any) -> int:
    """Clamp persisted or legacy aggregate windows to the advertised 5–300 contract."""
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return 30
    return parsed if 5 <= parsed <= 300 else 30


def _webhook_events(value: Any) -> list[str]:
    """Filter saved events to the whitelist in the canonical fixed order."""
    if not isinstance(value, list):
        return list(_DEFAULT_WEBHOOK_EVENTS)
    selected = set(value)
    return [event for event in _WEBHOOK_EVENTS if event in selected]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _mask_secret(secret: str) -> tuple[str, str]:
    if not secret:
        return "", ""
    last4 = secret[-4:] if len(secret) >= 4 else secret
    return f"****{last4}", last4


def _mask_url(url: str) -> str:
    if not url:
        return ""
    parsed = urlsplit(url)
    host = parsed.netloc or "webhook"
    return f"{parsed.scheme or 'https'}://{host}/****"


def _validate_outbound_url(url: str, *, allow_loopback: bool, resolve_dns: bool) -> str:
    clean = url.strip().rstrip("/")
    parts = urlsplit(clean)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ApiError(400, "INVALID_REQUEST", "外部 URL 必须为合法的 http 或 https 地址")
    if parts.username is not None or parts.password is not None:
        raise ApiError(400, "INVALID_REQUEST", "外部 URL 不允许内嵌用户凭据")
    host = parts.hostname.lower()
    if allow_loopback and is_loopback_host(host):
        return clean
    if is_loopback_host(host) or host.endswith((".local", ".internal")):
        raise ApiError(403, "SSRF_BLOCKED", "目标地址不属于允许访问的公网地址")
    try:
        ip_address(host.split("%", 1)[0])
        is_literal_ip = True
    except ValueError:
        is_literal_ip = False
    if is_literal_ip and not is_public_ip(host):
        raise ApiError(403, "SSRF_BLOCKED", "目标地址不属于允许访问的公网 IP")
    if resolve_dns:
        validate_public_http_url(clean)
    return clean


class ConnectionSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    comfyuiBaseUrl: str = ""
    projectDirectory: str = ""
    workflowTimeoutMinutes: int = Field(default=30, ge=1, le=240)


class TelaLoraModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file: str = ""
    strength: float = Field(default=1.0, ge=-5.0, le=5.0)


class TelaUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    enabled: bool = False
    executablePath: str = ""
    modelsPath: str = ""
    checkpoints: dict[str, str] = Field(default_factory=dict)
    loras: dict[str, TelaLoraModel] = Field(default_factory=dict)
    textEncoder: str = ""
    videoVae: str = ""
    videoVaeDecoder: str = ""
    audioVae: str = ""
    imageVae: str = ""
    device: int = Field(default=0, ge=0, le=32)
    vramBudget: Literal["auto", "6gb", "8gb", "12gb", "14gb", "16gb"] = "auto"
    timeoutMinutes: int = Field(default=30, ge=1, le=240)
    serveEnabled: bool = True
    serveIdleFreeSeconds: int = Field(default=1800, ge=0, le=3600)


class TaskConcurrencyUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    maxActiveGpuSteps: int | None = Field(default=None, ge=1, le=32)
    maxActiveGeneralSteps: int | None = Field(default=None, ge=1, le=32)
    maxActiveRuns: int | None = Field(default=None, ge=1, le=32)
    generalMaxActiveRuns: int | None = Field(default=None, ge=1, le=32)


class LocalExportUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    root: str = Field(default="", max_length=1024)


class NotificationWebhookUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    enabled: bool | None = None
    url: str | None = Field(default=None, max_length=2048)
    webhookFormat: Literal["discord", "slack", "feishu", "generic"] | None = None
    events: list[str] | None = None
    aggregateSeconds: int | None = Field(default=None, ge=5, le=300)


class DirectLlmCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    providerId: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    protocol: Literal["openai-chat", "anthropic"]
    baseUrl: str = Field(min_length=1, max_length=2048)
    allowLoopback: bool = False
    apiKey: str | None = Field(default=None, max_length=2048)
    apiKeyEnv: str | None = Field(default=None, max_length=128)
    models: list[str] = Field(default_factory=list, max_length=200)
    enabled: bool = True


class DirectLlmUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    name: str = Field(min_length=1, max_length=120)
    protocol: Literal["openai-chat", "anthropic"]
    baseUrl: str = Field(min_length=1, max_length=2048)
    allowLoopback: bool = False
    apiKey: str | None = Field(default=None, max_length=2048)
    apiKeyEnv: str | None = Field(default=None, max_length=128)
    models: list[str] | None = Field(default=None, max_length=200)
    enabled: bool = True


class DeleteWithRevisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)


class McpServerCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    serverId: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    url: str = Field(min_length=1, max_length=2048)
    tokenEnv: str | None = Field(default=None, max_length=128)
    enabled: bool = True


class McpServerUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    name: str = Field(min_length=1, max_length=120)
    url: str = Field(min_length=1, max_length=2048)
    tokenEnv: str | None = Field(default=None, max_length=128)
    enabled: bool = True


async def apply_saved_step_limits(scheduler: Any | None, repo: Any) -> None:
    """Apply saved (or env-default) step caps to a host-owned scheduler.

    The scheduler is shared across hot-update generations, so this runs exactly once
    at host startup against the authoritative settings repo — never per generation
    build, which would reset an operator's live change to a stale snapshot.
    """
    if scheduler is None:
        return
    row = await repo.get("task-concurrency")
    saved = row.value if row else {}
    gpu, gen = resolve_step_limits()
    scheduler.configure(
        gpu_limit=int(saved.get("maxActiveGpuSteps") or gpu),
        general_limit=int(saved.get("maxActiveGeneralSteps") or gen),
    )


class SystemSettingsService:
    """Unified settings & ComfyUI proxy service backed by SettingsRepository."""

    def __init__(
        self,
        repo: SettingsRepository,
        *,
        qwen_service: QwenTtsSettingsService | None = None,
        video_postproc_service: VideoPostprocSettingsService | None = None,
        scheduler: Any | None = None,
        data_dir: Path | None = None,
    ) -> None:
        self._repo = repo
        self._qwen = qwen_service
        self._video_postproc = video_postproc_service
        self._scheduler = scheduler
        self._data_dir = data_dir

    # ---- Connections (/api/settings) ----
    async def get_connections(self) -> dict[str, Any]:
        row = await self._repo.get("connections")
        val = row.value if row else {}
        return {
            "comfyuiBaseUrl": str(val.get("comfyuiBaseUrl") or "http://127.0.0.1:8188"),
            "projectDirectory": str(val.get("projectDirectory") or ""),
            "workflowTimeoutMinutes": int(val.get("workflowTimeoutMinutes") or 30),
        }

    async def put_connections(self, req: ConnectionSettingsUpdate) -> dict[str, Any]:
        raw_base = req.comfyuiBaseUrl.strip().rstrip("/")
        base = _validate_outbound_url(raw_base, allow_loopback=True, resolve_dns=False) if raw_base else ""
        payload = {
            "comfyuiBaseUrl": base,
            "projectDirectory": req.projectDirectory.strip(),
            "workflowTimeoutMinutes": int(req.workflowTimeoutMinutes),
        }
        cur = await self._repo.get("connections")
        stored = await self._repo.put_checked("connections", cur.revision if cur else 0, payload)
        return dict(stored.value)

    async def check_integrations(self) -> list[dict[str, Any]]:
        conn = await self.get_connections()
        base = conn["comfyuiBaseUrl"]
        checked_at = _now_iso()
        if not base:
            return [{"id": "comfyui", "name": "ComfyUI", "status": "idle", "message": "未配置 ComfyUI 地址", "checkedAt": checked_at}]
        try:
            safe_base = _validate_outbound_url(base, allow_loopback=True, resolve_dns=True)
            async with httpx.AsyncClient(follow_redirects=False, timeout=5.0) as client:
                resp = await client.get(f"{safe_base}/system_stats")
            if resp.status_code < 400:
                return [{"id": "comfyui", "name": "ComfyUI", "status": "connected", "message": "ComfyUI 服务在线", "checkedAt": checked_at}]
            return [{"id": "comfyui", "name": "ComfyUI", "status": "error", "message": f"HTTP {resp.status_code}", "checkedAt": checked_at}]
        except Exception as exc:
            return [{"id": "comfyui", "name": "ComfyUI", "status": "error", "message": f"无法连接 ComfyUI: {type(exc).__name__}", "checkedAt": checked_at}]

    # ---- Qwen Check ----
    async def check_qwen_tts(self) -> dict[str, Any]:
        cfg = await (self._qwen.read() if self._qwen is not None else QwenTtsSettingsService(self._repo).read())
        py_ok = bool(cfg["pythonPath"]) and Path(cfg["pythonPath"]).is_file()
        run_ok = bool(cfg["runnerPath"]) and Path(cfg["runnerPath"]).is_file()
        mod_ok = bool(cfg["modelPath"]) and Path(cfg["modelPath"]).exists()
        checks = [
            {"code": "python_path", "status": "pass" if py_ok else "fail", "message": "Python 解释器存在" if py_ok else "未找到 Python 解释器"},
            {"code": "runner_path", "status": "pass" if run_ok else "fail", "message": "Runner 脚本存在" if run_ok else "未找到 Runner 脚本"},
            {"code": "model_path", "status": "pass" if mod_ok else "fail", "message": "模型目录/文件存在" if mod_ok else "未找到模型路径"},
        ]
        ready = bool(cfg["enabled"]) and py_ok and run_ok and mod_ok
        return {
            "revision": cfg["revision"],
            "configured": cfg["configured"],
            "enabled": cfg["enabled"],
            "ready": ready,
            "pythonExists": py_ok,
            "runnerExists": run_ok,
            "modelExists": mod_ok,
            "checks": checks,
        }

    # ---- Tela H3 ----

    # ---- audio.cpp TTS (IndexTTS2 / Ming3 CLI) ----
    def _project_audiocpp_tts(self, saved: dict[str, Any] | None, revision: int) -> dict[str, Any]:
        v = saved or {}
        exe = str(v.get("executablePath") or "")
        index = str(v.get("indexTts2ModelPath") or "")
        ming = str(v.get("ming3TtsModelPath") or "")
        return {
            "id": "audiocpp-tts", "format": "zane-studio.audiocpp-tts/v1",
            "configured": bool(exe and (index or ming)), "nextAction": "check_audiocpp_tts_settings",
            "revision": revision, "enabled": bool(v.get("enabled", False)),
            "executablePath": exe, "indexTts2ModelPath": index, "ming3TtsModelPath": ming,
            "backend": str(v.get("backend") or "cuda").strip().lower(),
            "device": int(v.get("device") if v.get("device") is not None else 0),
            "timeoutSeconds": int(v.get("timeoutSeconds") or 900),
        }

    async def _probe_audiocpp_tts(self, cfg: dict[str, Any]) -> dict[str, Any]:
        exe = Path(cfg["executablePath"]) if cfg["executablePath"] else None
        exe_ok = bool(exe and exe.is_file())
        index_ok = bool(cfg["indexTts2ModelPath"] and Path(cfg["indexTts2ModelPath"]).is_file())
        ming_ok = bool(cfg["ming3TtsModelPath"] and Path(cfg["ming3TtsModelPath"]).is_file())
        backend_ok = cfg["backend"] in {"cuda", "cpu", "vulkan", "hip", "best"}
        version, version_ok = "", False
        message = "未找到 audio.cpp CLI，跳过版本探测"
        if exe_ok and exe is not None:
            try:
                completed = await asyncio.to_thread(
                    subprocess.run, [str(exe.resolve()), "--version"], cwd=str(exe.resolve().parent),
                    capture_output=True, timeout=10.0,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                )
                text = (completed.stdout or b"").decode("utf-8", "replace").strip()
                if completed.returncode == 0 and text:
                    version = redact_error_text(text.splitlines()[0])[:200]
                    version_ok = cfg["backend"] != "cuda" or "cuda" in text.lower()
                    message = version if version_ok else "CLI 未报告 cuda 后端支持"
                else:
                    message = f"audio.cpp --version 返回码 {completed.returncode}"
            except subprocess.TimeoutExpired:
                message = "audio.cpp --version 执行超时"
            except OSError:
                message = "无法执行 audio.cpp CLI"
        checks = [
            {"code": "executable", "status": "pass" if exe_ok else "fail", "message": "CLI 存在" if exe_ok else "CLI 文件缺失"},
            {"code": "version", "status": "pass" if version_ok else "fail", "message": message},
            {"code": "backend", "status": "pass" if backend_ok else "fail", "message": "后端配置有效" if backend_ok else "后端配置无效"},
            {"code": "index_tts2_model", "status": "pass" if index_ok else "fail", "message": "IndexTTS2 模型存在" if index_ok else "IndexTTS2 模型文件缺失"},
            {"code": "ming3_tts_model", "status": "pass" if ming_ok else "fail", "message": "Ming3 模型存在" if ming_ok else "Ming3 模型文件缺失"},
        ]
        return {"ready": exe_ok and version_ok and backend_ok and (index_ok or ming_ok),
                "executableExists": exe_ok, "indexTts2ModelExists": index_ok, "ming3TtsModelExists": ming_ok,
                "version": version, "checks": checks}

    async def get_audiocpp_tts(self) -> dict[str, Any]:
        row = await self._repo.get("audiocpp-tts")
        cfg = self._project_audiocpp_tts(row.value if row else None, row.revision if row else 0)
        return {**cfg, **await self._probe_audiocpp_tts(cfg)}

    async def update_audiocpp_tts(self, req: AudioCppTtsUpdateRequest) -> dict[str, Any]:
        backend = req.backend.strip().lower()
        if backend not in {"cuda", "cpu", "vulkan", "hip", "best"}:
            raise ApiError(400, "AUDIOCPP_TTS_INVALID_CONFIG", "audio.cpp backend 仅支持 cuda/cpu/vulkan/hip/best")
        payload = req.model_dump(exclude={"revision"})
        for key in ("executablePath", "indexTts2ModelPath", "ming3TtsModelPath"):
            payload[key] = payload[key].strip()
        payload["backend"] = backend
        stored = await self._repo.put_checked("audiocpp-tts", req.revision, payload)
        return self._project_audiocpp_tts(stored.value, stored.revision)

    async def check_audiocpp_tts(self) -> dict[str, Any]:
        cfg = await self.get_audiocpp_tts()
        return {key: cfg[key] for key in ("revision", "configured", "enabled", "ready", "executableExists", "indexTts2ModelExists", "ming3TtsModelExists", "version", "checks")}

    # ---- Music (audio.cpp / ACE-Step 1.5 CLI) ----
    def _project_music(self, saved: dict[str, Any] | None, revision: int) -> dict[str, Any]:
        v = saved or {}
        exe = str(v.get("executablePath") or "")
        model = str(v.get("modelPath") or "")
        backend = str(v.get("backend") or "cuda").strip().lower() or "cuda"
        return {
            "id": "music",
            "format": "zane-studio.music/v1",
            "configured": bool(exe and model),
            "nextAction": "check_music_settings",
            "revision": int(revision),
            "enabled": bool(v.get("enabled", False)),
            "executablePath": exe,
            "modelPath": model,
            "backend": backend,
            "device": int(v.get("device") if v.get("device") is not None else 0),
            "defaultDurationSeconds": int(v.get("defaultDurationSeconds") or 30),
            "defaultSteps": int(v.get("defaultSteps") or 8),
            "timeoutSeconds": int(v.get("timeoutSeconds") or 600),
        }

    async def get_music(self) -> dict[str, Any]:
        row = await self._repo.get("music")
        return self._project_music(row.value if row else None, row.revision if row else 0)

    async def update_music(self, req: MusicUpdateRequest) -> dict[str, Any]:
        backend = req.backend.strip().lower()
        if backend not in {"cuda", "cpu", "vulkan", "hip", "best"}:
            raise ApiError(400, "MUSIC_INVALID_CONFIG", "audio.cpp backend 无效，仅支持 cuda/cpu/vulkan/hip/best")
        payload = {
            "enabled": req.enabled,
            "executablePath": req.executablePath.strip(),
            "modelPath": req.modelPath.strip(),
            "backend": backend,
            "device": int(req.device),
            "defaultDurationSeconds": int(req.defaultDurationSeconds),
            "defaultSteps": int(req.defaultSteps),
            "timeoutSeconds": int(req.timeoutSeconds),
        }
        stored = await self._repo.put_checked("music", req.revision, payload)
        return self._project_music(stored.value, stored.revision)

    async def check_music(self) -> dict[str, Any]:
        cfg = await self.get_music()
        exe_path = Path(cfg["executablePath"]) if cfg["executablePath"] else None
        mod_path = Path(cfg["modelPath"]) if cfg["modelPath"] else None
        exe_ok = bool(exe_path and exe_path.is_file())
        mod_ok = bool(mod_path and mod_path.exists())
        version = ""
        version_ok = False
        version_msg = "未找到 audio.cpp CLI，跳过版本探测"
        if exe_ok and exe_path is not None:
            try:
                completed = await asyncio.to_thread(
                    subprocess.run,
                    [str(exe_path), "--version"],
                    cwd=str(exe_path.parent),
                    capture_output=True,
                    timeout=10.0,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                )
            except subprocess.TimeoutExpired:
                version_msg = "audio.cpp --version 执行超时"
            except OSError as exc:
                version_msg = f"无法执行 audio.cpp CLI：{exc}"
            else:
                text = (completed.stdout or b"").decode("utf-8", "replace").strip()
                err_text = (completed.stderr or b"").decode("utf-8", "replace").strip()
                if completed.returncode == 0 and text:
                    first_line = text.splitlines()[0].strip()
                    version = first_line
                    version_ok = True
                    if cfg["backend"] == "cuda" and "cuda" not in text.lower():
                        version_ok = False
                        version_msg = f"{first_line}（未检测到 cuda 后端支持）"
                    else:
                        version_msg = f"{first_line}（可用）"
                else:
                    version_msg = f"audio.cpp --version 返回码 {completed.returncode}{f'：{err_text[:160]}' if err_text else ''}"
        checks = [
            {"code": "executable", "status": "pass" if exe_ok else "fail", "message": "audio.cpp CLI 存在" if exe_ok else "未找到 audio.cpp CLI 可执行文件"},
            {"code": "version", "status": "pass" if version_ok else "fail", "message": version_msg},
            {"code": "model_path", "status": "pass" if mod_ok else "fail", "message": "ACE-Step 模型文件/目录存在" if mod_ok else "未找到 ACE-Step 模型路径"},
        ]
        return {
            "revision": cfg["revision"],
            "configured": cfg["configured"],
            "enabled": cfg["enabled"],
            "ready": ready,
            "executableExists": exe_ok,
            "modelExists": mod_ok,
            "version": version,
            "checks": checks,
        }

    # ---- Blender (Headless Workbench Previs) ----
    def _project_blender(self, saved: dict[str, Any] | None, revision: int) -> dict[str, Any]:
        v = saved or {}
        exe = str(v.get("executablePath") or "")
        return {
            "id": "blender",
            "format": "zane-studio.blender/v1",
            "configured": bool(exe),
            "nextAction": "check_blender_settings",
            "revision": int(revision),
            "enabled": bool(v.get("enabled", False)),
            "executablePath": exe,
            "templateDir": str(v.get("templateDir") or ""),
            "assetsDir": str(v.get("assetsDir") or ""),
            "timeoutSeconds": int(v.get("timeoutSeconds") or 90),
            "maxDurationSeconds": int(v.get("maxDurationSeconds") or 15),
            "maxFps": int(v.get("maxFps") or 30),
        }

    async def get_blender(self) -> dict[str, Any]:
        row = await self._repo.get("blender")
        return self._project_blender(row.value if row else None, row.revision if row else 0)

    async def update_blender(self, req: BlenderUpdateRequest) -> dict[str, Any]:
        payload = {
            "enabled": req.enabled,
            "executablePath": req.executablePath.strip(),
            "templateDir": req.templateDir.strip(),
            "assetsDir": req.assetsDir.strip(),
            "timeoutSeconds": int(req.timeoutSeconds),
            "maxDurationSeconds": int(req.maxDurationSeconds),
            "maxFps": int(req.maxFps),
        }
        stored = await self._repo.put_checked("blender", req.revision, payload)
        return self._project_blender(stored.value, stored.revision)

    async def check_blender(self) -> dict[str, Any]:
        cfg = await self.get_blender()
        exe_path = Path(cfg["executablePath"]) if cfg["executablePath"] else None
        exe_ok = bool(exe_path and exe_path.is_file())
        template_entry = resolve_template_entry(cfg)
        tpl_ok = template_entry.is_file()
        version = ""
        version_ok = False
        version_msg = "未找到 Blender 可执行文件，跳过版本探测"
        if exe_ok and exe_path is not None:
            try:
                completed = await asyncio.to_thread(
                    subprocess.run,
                    [str(exe_path), "--version"],
                    cwd=str(exe_path.parent),
                    capture_output=True,
                    timeout=10.0,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                )
            except subprocess.TimeoutExpired:
                version_msg = "blender --version 执行超时"
            except OSError as exc:
                version_msg = f"无法执行 Blender：{exc}"
            else:
                text = (completed.stdout or b"").decode("utf-8", "replace").strip()
                err_text = (completed.stderr or b"").decode("utf-8", "replace").strip()
                if completed.returncode == 0 and text:
                    first_line = text.splitlines()[0].strip()
                    version = first_line
                    version_ok = True
                    version_msg = f"{first_line}（可用）"
                else:
                    version_msg = f"blender --version 返回码 {completed.returncode}{f'：{err_text[:160]}' if err_text else ''}"
        checks = [
            {"code": "executable", "status": "pass" if exe_ok else "fail", "message": "Blender 可执行文件存在" if exe_ok else "未找到 Blender 可执行文件"},
            {"code": "version", "status": "pass" if version_ok else "fail", "message": version_msg},
            {"code": "templates", "status": "pass" if tpl_ok else "fail", "message": "预演模板脚本就绪" if tpl_ok else f"未找到预演模板入口：{template_entry}"},
        ]
        ready = bool(cfg["enabled"]) and exe_ok and version_ok and tpl_ok
        return {
            "revision": cfg["revision"],
            "configured": cfg["configured"],
            "enabled": cfg["enabled"],
            "ready": ready,
            "executableExists": exe_ok,
            "templateExists": tpl_ok,
            "version": version,
            "checks": checks,
        }
    def _project_tela(self, saved: dict[str, Any] | None, revision: int) -> dict[str, Any]:
        v = saved or {}
        exe = str(v.get("executablePath") or "")
        models = str(v.get("modelsPath") or "")
        raw_idle_seconds = v.get("serveIdleFreeSeconds")
        return {
            "id": "tela",
            "format": "zane-studio.tela/v1",
            "configured": bool(exe and models),
            "nextAction": "check_tela",
            "revision": revision,
            "enabled": bool(v.get("enabled", False)),
            "executablePath": exe,
            "modelsPath": models,
            "checkpoints": dict(v.get("checkpoints") or {}),
            "loras": dict(v.get("loras") or {}),
            "textEncoder": str(v.get("textEncoder") or ""),
            "videoVae": str(v.get("videoVae") or ""),
            "videoVaeDecoder": str(v.get("videoVaeDecoder") or ""),
            "audioVae": str(v.get("audioVae") or ""),
            "imageVae": str(v.get("imageVae") or ""),
            "device": int(v.get("device") or 0),
            "vramBudget": str(v.get("vramBudget") or "auto"),
            "timeoutMinutes": int(v.get("timeoutMinutes") or 30),
            "serveEnabled": bool(v.get("serveEnabled", True)),
            "serveIdleFreeSeconds": int(raw_idle_seconds) if raw_idle_seconds is not None else 1800,
        }

    async def get_tela(self) -> dict[str, Any]:
        row = await self._repo.get("tela")
        return self._project_tela(row.value if row else None, row.revision if row else 0)

    async def update_tela(self, req: TelaUpdateRequest) -> dict[str, Any]:
        payload = req.model_dump(exclude={"revision"})
        stored = await self._repo.put_checked("tela", req.revision, payload)
        return self._project_tela(stored.value, stored.revision)

    async def check_tela(self) -> dict[str, Any]:
        cfg = await self.get_tela()
        exe_ok = bool(cfg["executablePath"]) and Path(cfg["executablePath"]).is_file()
        mod_ok = bool(cfg["modelsPath"]) and Path(cfg["modelsPath"]).is_dir()
        probe = await asyncio.to_thread(
            probe_tela_runtime,
            cfg["executablePath"],
            use_cache=False,
        )
        version = probe.get("version")
        doctor_summary = probe.get("doctorSummary") or None
        doctor_ok = bool(probe.get("doctorOk"))
        capabilities = probe.get("capabilities") or {}
        checks = [
            {"code": "executable", "status": "pass" if exe_ok else "fail", "message": "Tela CLI 存在" if exe_ok else "未找到 Tela 可执行文件"},
            {"code": "models_dir", "status": "pass" if mod_ok else "fail", "message": "模型目录存在" if mod_ok else "未找到 Tela 模型目录"},
        ]
        if exe_ok:
            checks.append(
                {
                    "code": "version",
                    "status": "pass" if version else "warn",
                    "message": f"Tela 版本 {version}" if version else "未能解析 Tela 版本号",
                }
            )
            checks.append(
                {
                    "code": "doctor",
                    "status": "pass" if doctor_ok else "warn",
                    "message": "tela doctor 通过" if doctor_ok else "tela doctor 返回非零或未就绪",
                }
            )
        return {
            "revision": cfg["revision"],
            "configured": cfg["configured"],
            "enabled": cfg["enabled"],
            "ready": bool(cfg["enabled"]) and exe_ok and mod_ok,
            "executable": cfg["executablePath"],
            "modelsRoot": cfg["modelsPath"],
            "version": version,
            "doctor": doctor_summary,
            "doctorOk": doctor_ok,
            "capabilities": capabilities,
            "checks": checks,
        }

    # ---- Video post-processing (RIFE + Tela RelayVSR) ----
    def _video_postproc_service(self) -> VideoPostprocSettingsService:
        if self._video_postproc is not None:
            return self._video_postproc
        return VideoPostprocSettingsService(self._repo, tela_reader=self.get_tela)

    async def get_video_postproc(self) -> dict[str, Any]:
        return await self._video_postproc_service().read()

    async def update_video_postproc(self, req: VideoPostprocUpdateRequest) -> dict[str, Any]:
        return await self._video_postproc_service().update(req)

    async def check_video_postproc(self) -> dict[str, Any]:
        return await self._video_postproc_service().check()

    async def list_tela_models(self, directory: str, offset: int = 0, limit: int = 100) -> dict[str, Any]:
        if directory not in _TELA_DIRS:
            raise ApiError(400, "INVALID_REQUEST", f"不支持的 Tela 模型目录: {directory}")
        cfg = await self.get_tela()
        items: list[dict[str, Any]] = []
        root_str = cfg["modelsPath"]
        if root_str:
            target = (Path(root_str) / directory).resolve()
            base_resolved = Path(root_str).resolve()
            if target.is_relative_to(base_resolved) and target.is_dir():
                entries = sorted((p for p in target.iterdir() if p.is_file()), key=lambda p: p.name.lower())
                sliced = entries[offset : offset + limit]
                for p in sliced:
                    st = p.stat()
                    items.append(
                        {
                            "name": p.name,
                            "bytes": int(st.st_size),
                            "modifiedAt": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
                        }
                    )
                next_off = offset + len(sliced) if offset + len(sliced) < len(entries) else None
                return {"revision": cfg["revision"], "directory": directory, "items": items, "nextOffset": next_off}
        return {"revision": cfg["revision"], "directory": directory, "items": [], "nextOffset": None}

    # ---- Task Concurrency ----
    def _project_concurrency(self, saved: dict[str, Any] | None, revision: int) -> dict[str, Any]:
        v = saved or {}
        gpu, gen = resolve_step_limits()
        effective_gpu = int(v.get("maxActiveGpuSteps") or gpu)
        effective_gen = int(v.get("maxActiveGeneralSteps") or gen)
        metrics = self._scheduler.metrics() if self._scheduler is not None else {}
        return {
            "revision": revision,
            "maxActiveGpuSteps": effective_gpu,
            "defaultMaxActiveGpuSteps": gpu,
            "maxActiveGeneralSteps": effective_gen,
            "defaultMaxActiveGeneralSteps": gen,
            "maxActiveRuns": effective_gpu,
            "generalMaxActiveRuns": effective_gen,
            "source": "saved" if revision > 0 else "environment",
            "scope": "system",
            "applyPolicy": "immediate_without_interrupting_active_steps",
            "worker": {
                "activeRuns": 0, "queuedRuns": 0, "preparingRuns": 0,
                "gpuActiveSteps": metrics.get("gpuActiveSteps", 0),
                "gpuQueuedSteps": metrics.get("gpuQueuedSteps", 0),
                "generalActiveSteps": metrics.get("generalActiveSteps", 0),
                "generalQueuedSteps": metrics.get("generalQueuedSteps", 0),
                "active": 0, "queued": 0, "preparing": 0,
                "comfyuiActive": metrics.get("gpuActiveSteps", 0),
                "comfyuiQueued": metrics.get("gpuQueuedSteps", 0),
                "generalActive": metrics.get("generalActiveSteps", 0),
                "generalQueued": metrics.get("generalQueuedSteps", 0),
            },
            "nextAction": "update_with_revision",
        }

    async def bootstrap_concurrency(self) -> None:
        """Delegate to the shared host-level bootstrap (direct-app listener path)."""
        await apply_saved_step_limits(self._scheduler, self._repo)

    async def get_task_concurrency(self) -> dict[str, Any]:
        row = await self._repo.get("task-concurrency")
        return self._project_concurrency(row.value if row else None, row.revision if row else 0)

    async def update_task_concurrency(self, req: TaskConcurrencyUpdateRequest) -> dict[str, Any]:
        cur = await self._repo.get("task-concurrency")
        cur_val = cur.value if cur else {}
        env_gpu, env_gen = resolve_step_limits()
        gpu = req.maxActiveGpuSteps or req.maxActiveRuns or int(cur_val.get("maxActiveGpuSteps") or env_gpu)
        gen = req.maxActiveGeneralSteps or req.generalMaxActiveRuns or int(cur_val.get("maxActiveGeneralSteps") or env_gen)
        payload = {"maxActiveGpuSteps": gpu, "maxActiveGeneralSteps": gen}
        stored = await self._repo.put_checked("task-concurrency", req.revision, payload)
        if self._scheduler is not None:
            self._scheduler.configure(gpu_limit=gpu, general_limit=gen)
        return self._project_concurrency(stored.value, stored.revision)

    # ---- Local Export ----
    def _project_local_export(self, saved: dict[str, Any] | None, revision: int) -> dict[str, Any]:
        root = str((saved or {}).get("root") or "")
        return {
            "format": "zane-studio.local-export/v1",
            "id": "local-export",
            "revision": revision,
            "root": root,
            "source": "saved" if revision > 0 else "unset",
            "configured": bool(root),
            "enabled": bool(root),
            "scope": "system",
            "appliesTo": "core.code.localExport",
            "conflictPolicies": ["overwrite", "skip", "fail"],
            "limits": {"files": 144, "fileBytes": 32 * 1024 * 1024, "totalBytes": 512 * 1024 * 1024},
            "nextAction": "update_with_revision",
        }

    async def get_local_export(self) -> dict[str, Any]:
        row = await self._repo.get("local-export")
        return self._project_local_export(row.value if row else None, row.revision if row else 0)

    async def update_local_export(self, req: LocalExportUpdateRequest) -> dict[str, Any]:
        root = req.root.strip()
        if "\0" in root:
            raise ApiError(400, "INVALID_REQUEST", "导出根目录无效")
        stored = await self._repo.put_checked("local-export", req.revision, {"root": root})
        return self._project_local_export(stored.value, stored.revision)

    # ---- Notification Webhook ----
    def _project_webhook(self, saved: dict[str, Any] | None, revision: int) -> dict[str, Any]:
        v = saved or {}
        raw_url = str(v.get("url") or "")
        aggregate_seconds = _webhook_aggregate_seconds(v.get("aggregateSeconds"))
        return {
            "format": "zane-studio.notification-webhook/v1",
            "id": "notification-webhook",
            "revision": revision,
            "enabled": bool(v.get("enabled", False)),
            "urlMasked": _mask_url(raw_url),
            "configured": bool(raw_url),
            "hasUrl": bool(raw_url),
            "webhookFormat": str(v.get("webhookFormat") or "generic"),
            "events": _webhook_events(v.get("events")),
            "supportedEvents": list(_WEBHOOK_EVENTS),
            "formats": deepcopy(_WEBHOOK_FORMATS),
            "aggregateSeconds": aggregate_seconds,
            "scope": "system",
            "limits": {
                "eventsPerMessage": 10,
                "minAggregateSeconds": 5,
                "maxAggregateSeconds": 300,
                "maxPendingEvents": 200,
                "messageChars": 1900,
            },
            "delivery": {
                "pendingEvents": 0,
                "deliveredMessages": 0,
                "deliveredEvents": 0,
                "failedMessages": 0,
                "droppedEvents": 0,
            },
            "storageNotice": "Webhook 地址保存在服务端系统配置中，读接口只返回脱敏地址。",
            "nextAction": "test_notification_webhook" if raw_url else "update_with_revision",
        }

    async def get_webhook(self) -> dict[str, Any]:
        row = await self._repo.get("notification-webhook")
        return self._project_webhook(row.value if row else None, row.revision if row else 0)

    async def update_webhook(self, req: NotificationWebhookUpdateRequest) -> dict[str, Any]:
        cur = await self._repo.get("notification-webhook")
        existing = dict(cur.value) if cur else {}
        next_url = str(existing.get("url") or "")
        if req.url is not None:
            stripped = req.url.strip()
            if stripped:
                validate_public_http_url(stripped)
            next_url = stripped
        events = _webhook_events(existing.get("events")) if req.events is None else []
        if req.events is not None:
            unknown = [event for event in req.events if event not in _WEBHOOK_EVENTS]
            if unknown:
                raise ApiError(400, "INVALID_NOTIFICATION_WEBHOOK_REQUEST", f"不支持的通知事件: {unknown[0]}")
            events = _webhook_events(req.events)
        requested_enabled = req.enabled if req.enabled is not None else bool(existing.get("enabled", False))
        if req.enabled is True:
            if not next_url:
                raise ApiError(400, "INVALID_NOTIFICATION_WEBHOOK_REQUEST", "启用转发前必须填写 Webhook 地址")
            if not events:
                raise ApiError(400, "INVALID_NOTIFICATION_WEBHOOK_REQUEST", "启用转发前至少选择 1 个事件")
        final_enabled = bool(next_url) and requested_enabled
        payload = {
            "enabled": final_enabled,
            "url": next_url,
            "webhookFormat": req.webhookFormat or str(existing.get("webhookFormat") or "generic"),
            "events": events,
            "aggregateSeconds": req.aggregateSeconds if req.aggregateSeconds is not None else _webhook_aggregate_seconds(existing.get("aggregateSeconds")),
        }
        stored = await self._repo.put_checked("notification-webhook", req.revision, payload)
        return self._project_webhook(stored.value, stored.revision)

    async def test_webhook(self) -> dict[str, Any]:
        row = await self._repo.get("notification-webhook")
        val = row.value if row else {}
        raw_url = str(val.get("url") or "")
        attempted_at = _now_iso()
        if not raw_url:
            return {
                "format": "zane-studio.notification-webhook-test/v1",
                "id": "notification-webhook",
                "attempted": False,
                "sent": False,
                "status": 0,
                "urlMasked": "",
                "attemptedAt": attempted_at,
                "error": "未配置 Webhook 地址",
                "nextAction": "update_with_revision",
            }
        try:
            validate_public_http_url(raw_url)
            async with httpx.AsyncClient(follow_redirects=False, timeout=8.0) as client:
                resp = await client.post(raw_url, json={"content": "Zane Studio Webhook 连通测试"})
            return {
                "format": "zane-studio.notification-webhook-test/v1",
                "id": "notification-webhook",
                "attempted": True,
                "sent": resp.status_code < 400,
                "status": int(resp.status_code),
                "urlMasked": _mask_url(raw_url),
                "attemptedAt": attempted_at,
                **({"error": f"HTTP {resp.status_code}"} if resp.status_code >= 400 else {}),
                "nextAction": "get_notification_webhook",
            }
        except Exception as exc:
            return {
                "format": "zane-studio.notification-webhook-test/v1",
                "id": "notification-webhook",
                "attempted": True,
                "sent": False,
                "status": 0,
                "urlMasked": _mask_url(raw_url),
                "attemptedAt": attempted_at,
                "error": type(exc).__name__,
                "nextAction": "update_with_revision",
            }

    # ---- Direct LLM Providers ----
    def _project_llm(self, pid: str, saved: dict[str, Any], revision: int) -> dict[str, Any]:
        api_key = str(saved.get("apiKey") or "")
        api_env = str(saved.get("apiKeyEnv") or "")
        env_present = bool(api_env and os.environ.get(api_env))
        if api_key:
            src = "provider-apiKey"
            masked, last4 = _mask_secret(api_key)
        elif env_present:
            src = "environment"
            masked, last4 = _mask_secret(os.environ.get(api_env, ""))
        else:
            src = "unset"
            masked, last4 = "", ""
        models = list(saved.get("models") or [])
        base_url = str(saved.get("baseUrl") or "")
        protocol = str(saved.get("protocol") or "openai-chat")
        return {
            "format": "zane-studio.direct-llm-provider/v1",
            "providerId": pid,
            "name": str(saved.get("name") or pid),
            "protocol": protocol,
            "baseUrl": base_url,
            "allowLoopback": bool(saved.get("allowLoopback", False)),
            "apiKeyEnv": api_env,
            "hasApiKey": bool(api_key),
            "credential": {
                "configured": bool(api_key or env_present),
                "source": src,
                "apiKeyMasked": masked,
                "lastFour": last4,
                "plaintextAtRest": bool(api_key),
                "notes": "API 密钥仅保存于服务端配置，读接口不回显明文。",
            },
            "models": models,
            "modelsFetchedAt": saved.get("modelsFetchedAt"),
            "enabled": bool(saved.get("enabled", True)),
            "revision": revision,
            "origin": "saved",
            "reservedDefault": pid == "default",
            "configured": bool(base_url and (api_key or env_present)),
            "hasModels": len(models) > 0,
            "secretStorage": "server_database_plaintext",
            "apiKeyEnvPattern": _ENV_RE.pattern,
            "providerIdPattern": _ID_RE.pattern,
            "scope": "system",
            "appliesTo": "core.llm",
            "request": {
                "method": "POST",
                "endpointSuffix": "/v1/messages" if protocol == "anthropic" else "/chat/completions",
                "modelsEndpointSuffix": "/models",
                "authentication": "x-api-key" if protocol == "anthropic" else "Authorization: Bearer",
                "retries": 0,
                "timeoutSource": "workflowTimeoutMinutes",
            },
            "nextAction": "update_with_revision",
        }

    async def list_direct_llm(self, *, limit: int = 50, q: str = "") -> dict[str, Any]:
        rows = await self._repo.list_prefix("direct-llm-provider:")
        items = []
        needle = q.strip().lower()
        for row in rows:
            pid = row.key.split(":", 1)[1]
            proj = self._project_llm(pid, row.value, row.revision)
            if needle and needle not in pid.lower() and needle not in proj["name"].lower():
                continue
            items.append(proj)
        rev_sig = ",".join(f"{it['providerId']}:{it['revision']}" for it in items) or "0"
        return {
            "format": "zane-studio.direct-llm-providers/v1",
            "revision": rev_sig,
            "total": len(items),
            "providers": items[:limit],
            "hasMore": len(items) > limit,
            "protocols": ["openai-chat", "anthropic"],
            "providerIdPattern": _ID_RE.pattern,
            "apiKeyEnvPattern": _ENV_RE.pattern,
            "apiKeyMaxLength": 2048,
            "reservedDefaultProviderId": "default",
            "secretStorage": "server_database_plaintext",
            "secretStorageNotice": "API 密钥仅保存于受保护的服务端存储中，接口不回显明文。",
            "nextAction": "create_or_update_provider_with_revision",
        }

    async def create_direct_llm(self, req: DirectLlmCreateRequest) -> dict[str, Any]:
        pid = req.providerId.strip().lower()
        if not _ID_RE.fullmatch(pid):
            raise ApiError(400, "INVALID_REQUEST", "providerId 格式无效")
        key = f"direct-llm-provider:{pid}"
        if await self._repo.get(key) is not None:
            raise ApiError(409, "PROVIDER_ALREADY_EXISTS", "模型提供商已存在")
        api_env = (req.apiKeyEnv or "").strip()
        if api_env and not _ENV_RE.fullmatch(api_env):
            raise ApiError(400, "INVALID_REQUEST", "apiKeyEnv 格式无效")
        base_url = _validate_outbound_url(req.baseUrl, allow_loopback=req.allowLoopback, resolve_dns=False)
        payload = {
            "name": req.name.strip(),
            "protocol": req.protocol,
            "baseUrl": base_url,
            "allowLoopback": req.allowLoopback,
            "apiKey": (req.apiKey or "").strip(),
            "apiKeyEnv": api_env,
            "models": [m.strip() for m in req.models if m.strip()],
            "modelsFetchedAt": None,
            "enabled": req.enabled,
        }
        stored = await self._repo.put_checked(key, 0, payload)
        return self._project_llm(pid, stored.value, stored.revision)

    async def update_direct_llm(self, provider_id: str, req: DirectLlmUpdateRequest) -> dict[str, Any]:
        pid = provider_id.strip().lower()
        key = f"direct-llm-provider:{pid}"
        cur = await self._repo.get(key)
        if cur is None:
            raise ApiError(404, "PROVIDER_NOT_FOUND", "模型提供商不存在")
        old = cur.value
        next_key = str(old.get("apiKey") or "") if req.apiKey is None else req.apiKey.strip()
        next_env = str(old.get("apiKeyEnv") or "") if req.apiKeyEnv is None else req.apiKeyEnv.strip()
        if next_env and not _ENV_RE.fullmatch(next_env):
            raise ApiError(400, "INVALID_REQUEST", "apiKeyEnv 格式无效")
        base_url = _validate_outbound_url(req.baseUrl, allow_loopback=req.allowLoopback, resolve_dns=False)
        payload = {
            "name": req.name.strip(),
            "protocol": req.protocol,
            "baseUrl": base_url,
            "allowLoopback": req.allowLoopback,
            "apiKey": next_key,
            "apiKeyEnv": next_env,
            "models": list(old.get("models") or []) if req.models is None else [m.strip() for m in req.models if m.strip()],
            "modelsFetchedAt": old.get("modelsFetchedAt"),
            "enabled": req.enabled,
        }
        stored = await self._repo.put_checked(key, req.revision, payload)
        return self._project_llm(pid, stored.value, stored.revision)

    async def delete_direct_llm(self, provider_id: str, revision: int) -> dict[str, Any]:
        pid = provider_id.strip().lower()
        key = f"direct-llm-provider:{pid}"
        deleted = await self._repo.delete_checked(key, revision)
        if not deleted:
            raise ApiError(404, "PROVIDER_NOT_FOUND", "模型提供商不存在")
        return {"providerId": pid, "deleted": True, "nextAction": "list_direct_llm_providers"}

    async def query_direct_llm_models(self, provider_id: str) -> dict[str, Any]:
        pid = provider_id.strip().lower()
        key = f"direct-llm-provider:{pid}"
        cur = await self._repo.get(key)
        if cur is None:
            raise ApiError(404, "PROVIDER_NOT_FOUND", "模型提供商不存在")
        val = dict(cur.value)
        secret = str(val.get("apiKey") or "") or os.environ.get(str(val.get("apiKeyEnv") or ""), "")
        base = _validate_outbound_url(str(val.get("baseUrl") or ""), allow_loopback=bool(val.get("allowLoopback", False)), resolve_dns=True)
        headers = {"Authorization": f"Bearer {secret}"} if secret else {}
        try:
            async with httpx.AsyncClient(follow_redirects=False, timeout=15.0) as client:
                resp = await client.get(f"{base}/models", headers=headers)
            if resp.status_code >= 400:
                raise ApiError(502, "UPSTREAM_MODEL_QUERY_FAILED", f"上游模型列表返回 HTTP {resp.status_code}")
            data = resp.json()
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(502, "UPSTREAM_MODEL_QUERY_FAILED", f"查询模型失败: {type(exc).__name__}") from exc
        fetched = [str(item["id"]) for item in (data.get("data") or []) if isinstance(item, dict) and item.get("id")]
        existing = list(val.get("models") or [])
        added = [m for m in fetched if m not in existing]
        merged = existing + added
        fetched_at = _now_iso()
        val["models"] = merged
        val["modelsFetchedAt"] = fetched_at
        stored = await self._repo.put_checked(key, cur.revision, val)
        return {
            "format": "zane-studio.direct-llm-models/v1",
            "providerId": pid,
            "revision": stored.revision,
            "fetched": fetched,
            "added": added,
            "models": merged,
            "modelsFetchedAt": fetched_at,
            "nextAction": "use_model_ids_in_step_or_provider",
        }

    # ---- MCP Servers ----
    def _project_mcp(self, sid: str, saved: dict[str, Any], revision: int) -> dict[str, Any]:
        tenv = str(saved.get("tokenEnv") or "")
        env_ok = bool(tenv and os.environ.get(tenv))
        url = str(saved.get("url") or "")
        return {
            "format": "zane-studio.mcp-server/v1",
            "serverId": sid,
            "name": str(saved.get("name") or sid),
            "url": url,
            "tokenEnv": tenv,
            "hasToken": bool(tenv),
            "tokenAvailable": (not tenv) or env_ok,
            "enabled": bool(saved.get("enabled", True)),
            "configured": bool(url and ((not tenv) or env_ok)),
            "tools": list(saved.get("tools") or []),
            "toolsFetchedAt": saved.get("toolsFetchedAt"),
            "revision": revision,
            "transport": "streamable-http",
            "protocolVersion": "2025-03-26",
            "nextAction": "discover_tools_or_update_with_revision",
        }

    async def list_mcp_servers(self, *, limit: int = 50, q: str = "") -> dict[str, Any]:
        rows = await self._repo.list_prefix("mcp-server:")
        items = []
        needle = q.strip().lower()
        for row in rows:
            sid = row.key.split(":", 1)[1]
            proj = self._project_mcp(sid, row.value, row.revision)
            if needle and needle not in sid.lower() and needle not in proj["name"].lower():
                continue
            items.append(proj)
        rev_sig = ",".join(f"{it['serverId']}:{it['revision']}" for it in items) or "0"
        return {
            "format": "zane-studio.mcp-servers/v1",
            "revision": rev_sig,
            "total": len(items),
            "servers": items[:limit],
            "hasMore": len(items) > limit,
            "transport": "streamable-http",
            "protocolVersion": "2025-03-26",
            "maxTools": 200,
            "nextAction": "create_or_update_server_then_discover_tools",
        }

    async def get_mcp_server(self, server_id: str) -> dict[str, Any]:
        sid = server_id.strip().lower()
        row = await self._repo.get(f"mcp-server:{sid}")
        if row is None:
            raise ApiError(404, "MCP_SERVER_NOT_FOUND", "MCP 服务不存在")
        return self._project_mcp(sid, row.value, row.revision)

    async def create_mcp_server(self, req: McpServerCreateRequest) -> dict[str, Any]:
        sid = req.serverId.strip().lower()
        if not _ID_RE.fullmatch(sid):
            raise ApiError(400, "INVALID_REQUEST", "serverId 格式无效")
        key = f"mcp-server:{sid}"
        if await self._repo.get(key) is not None:
            raise ApiError(409, "MCP_SERVER_ALREADY_EXISTS", "MCP 服务已存在")
        tenv = (req.tokenEnv or "").strip()
        if tenv and not _MCP_ENV_RE.fullmatch(tenv):
            raise ApiError(400, "INVALID_REQUEST", "MCP tokenEnv 必须以 MCP_ 开头，后续使用大写字母、数字和下划线")
        target_url = _validate_outbound_url(req.url, allow_loopback=False, resolve_dns=False)
        payload = {
            "name": req.name.strip(),
            "url": target_url,
            "tokenEnv": tenv,
            "enabled": req.enabled,
            "tools": [],
            "toolsFetchedAt": None,
        }
        stored = await self._repo.put_checked(key, 0, payload)
        return self._project_mcp(sid, stored.value, stored.revision)

    async def update_mcp_server(self, server_id: str, req: McpServerUpdateRequest) -> dict[str, Any]:
        sid = server_id.strip().lower()
        key = f"mcp-server:{sid}"
        cur = await self._repo.get(key)
        if cur is None:
            raise ApiError(404, "MCP_SERVER_NOT_FOUND", "MCP 服务不存在")
        old = cur.value
        tenv = str(old.get("tokenEnv") or "") if req.tokenEnv is None else req.tokenEnv.strip()
        if tenv and not _MCP_ENV_RE.fullmatch(tenv):
            raise ApiError(400, "INVALID_REQUEST", "MCP tokenEnv 必须以 MCP_ 开头，后续使用大写字母、数字和下划线")
        target_url = _validate_outbound_url(req.url, allow_loopback=False, resolve_dns=False)
        payload = {
            "name": req.name.strip(),
            "url": target_url,
            "tokenEnv": tenv,
            "enabled": req.enabled,
            "tools": list(old.get("tools") or []),
            "toolsFetchedAt": old.get("toolsFetchedAt"),
        }
        stored = await self._repo.put_checked(key, req.revision, payload)
        return self._project_mcp(sid, stored.value, stored.revision)

    async def delete_mcp_server(self, server_id: str, revision: int) -> dict[str, Any]:
        sid = server_id.strip().lower()
        deleted = await self._repo.delete_checked(f"mcp-server:{sid}", revision)
        if not deleted:
            raise ApiError(404, "MCP_SERVER_NOT_FOUND", "MCP 服务不存在")
        return {"serverId": sid, "deleted": True, "nextAction": "list_mcp_servers"}

    async def discover_mcp_tools(self, server_id: str) -> dict[str, Any]:
        sid = server_id.strip().lower()
        key = f"mcp-server:{sid}"
        cur = await self._repo.get(key)
        if cur is None:
            raise ApiError(404, "MCP_SERVER_NOT_FOUND", "MCP 服务不存在")
        val = dict(cur.value)
        target_url = _validate_outbound_url(str(val.get("url") or ""), allow_loopback=False, resolve_dns=True)
        tenv = str(val.get("tokenEnv") or "")
        tok = os.environ.get(tenv, "") if tenv else ""
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        try:
            async with httpx.AsyncClient(follow_redirects=False, timeout=15.0) as client:
                await client.post(
                    target_url,
                    headers=headers,
                    json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "zane-studio", "version": "2.0"}}},
                )
                resp = await client.post(
                    target_url,
                    headers=headers,
                    json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                )
            if resp.status_code >= 400:
                raise ApiError(502, "MCP_DISCOVERY_FAILED", f"MCP 服务返回 HTTP {resp.status_code}")
            body = resp.json()
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(502, "MCP_DISCOVERY_FAILED", f"MCP 工具发现失败: {type(exc).__name__}") from exc
        tools = list(((body.get("result") or {}).get("tools")) or [])
        fetched_at = _now_iso()
        val["tools"] = tools
        val["toolsFetchedAt"] = fetched_at
        stored = await self._repo.put_checked(key, cur.revision, val)
        return {
            "format": "zane-studio.mcp-tools/v1",
            "serverId": sid,
            "revision": stored.revision,
            "tools": tools,
            "toolsFetchedAt": fetched_at,
            "protocolVersion": "2025-03-26",
            "nextAction": "use_tool_name_in_step",
        }

    # ---- ComfyUI Admin Proxy (/api/comfyui/*) ----
    async def _comfyui_base(self) -> str:
        conn = await self.get_connections()
        base = conn["comfyuiBaseUrl"].rstrip("/")
        if not base:
            raise ApiError(503, "COMFYUI_UNAVAILABLE", "尚未配置 ComfyUI 地址")
        return _validate_outbound_url(base, allow_loopback=True, resolve_dns=True)

    async def comfyui_workflows(self) -> list[dict[str, Any]]:
        base = await self._comfyui_base()
        try:
            async with httpx.AsyncClient(follow_redirects=False, timeout=10.0) as client:
                resp = await client.get(f"{base}/api/userdata?dir=workflows")
            if resp.status_code >= 400:
                return []
            raw = resp.json()
            if isinstance(raw, list):
                return [{"filename": str(item), "name": str(item)} if isinstance(item, str) else item for item in raw]
            return []
        except Exception as exc:
            raise ApiError(503, "COMFYUI_UNAVAILABLE", f"无法连接 ComfyUI: {type(exc).__name__}") from exc

    async def comfyui_workflow_detail(self, filename: str) -> dict[str, Any]:
        if not filename:
            raise ApiError(400, "INVALID_REQUEST", "缺少工作流文件名")
        base = await self._comfyui_base()
        try:
            async with httpx.AsyncClient(follow_redirects=False, timeout=10.0) as client:
                resp = await client.get(f"{base}/api/userdata/{quote(filename, safe='')}")
            if resp.status_code >= 400:
                raise ApiError(resp.status_code, "COMFYUI_WORKFLOW_ERROR", f"ComfyUI 返回 HTTP {resp.status_code}")
            return resp.json()
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(503, "COMFYUI_UNAVAILABLE", f"读取 ComfyUI 工作流失败: {type(exc).__name__}") from exc

    async def comfyui_node_info(self, node_type: str) -> dict[str, Any]:
        if not node_type:
            raise ApiError(400, "INVALID_REQUEST", "缺少节点类型")
        base = await self._comfyui_base()
        try:
            async with httpx.AsyncClient(follow_redirects=False, timeout=10.0) as client:
                resp = await client.get(f"{base}/object_info/{quote(node_type, safe='')}")
            if resp.status_code >= 400:
                raise ApiError(resp.status_code, "COMFYUI_NODE_INFO_ERROR", f"ComfyUI 返回 HTTP {resp.status_code}")
            return resp.json()
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(503, "COMFYUI_UNAVAILABLE", f"读取 ComfyUI 节点定义失败: {type(exc).__name__}") from exc

    async def comfyui_upload(self, kind: Literal["image", "audio"], *, raw_bytes: bytes, file_name: str, mime_type: str) -> dict[str, Any]:
        if not raw_bytes:
            raise ApiError(400, "EMPTY_UPLOAD", "上传文件为空")
        base = await self._comfyui_base()
        clean_name = Path(unquote(file_name or f"upload.bin")).name or "upload.bin"
        endpoint = f"{base}/upload/{kind}"
        try:
            async with httpx.AsyncClient(follow_redirects=False, timeout=30.0) as client:
                resp = await client.post(
                    endpoint,
                    files={kind: (clean_name, raw_bytes, mime_type or "application/octet-stream")},
                )
            if resp.status_code >= 400:
                raise ApiError(resp.status_code, "COMFYUI_UPLOAD_FAILED", f"ComfyUI 上传返回 HTTP {resp.status_code}")
            data = resp.json()
            if isinstance(data, dict) and "name" in data and "filename" not in data:
                data["filename"] = data["name"]
            return data if isinstance(data, dict) else {"filename": clean_name}
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(503, "COMFYUI_UNAVAILABLE", f"ComfyUI 上传失败: {type(exc).__name__}") from exc
