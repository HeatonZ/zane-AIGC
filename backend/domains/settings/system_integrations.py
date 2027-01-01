"""Media/provider integration settings mixin (AudioCpp TTS, Music, Blender, Tela, Video Postproc)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import subprocess
from typing import Any

import httpx

from backend.core.errors import ApiError
from backend.core.redaction import redact_error_text
from backend.engine.providers.blender import resolve_template_entry
from backend.engine.tela_foundation import probe_tela_runtime

from .models import (
    AudioCppAsrUpdateRequest,
    AudioCppTtsUpdateRequest,
    BlenderUpdateRequest,
    MusicUpdateRequest,
    VideoPostprocUpdateRequest,
)
from .repo import SettingsRepository
from .system_models import (
    _TELA_DIRS,
    TelaUpdateRequest,
    _now_iso,
)
from .video_postproc_service import VideoPostprocSettingsService


class _SystemIntegrationsMixin:
    _repo: SettingsRepository
    _http: httpx.AsyncClient | None
    _tela_serve: Any | None
    _comfyui_default_base: str

    # ---- Tela H3 ----

    # ---- audio.cpp TTS (VoxCPM2 / Ming3 / Qwen3-TTS design CLI) ----
    # qwen3_tts is design-only: the provider sends voice_design there and keeps
    # voice_clone on voxcpm2, so this enum only gates what may be configured.
    _AUDIOCPP_TTS_FAMILIES = frozenset({"voxcpm2", "ming3_tts", "qwen3_tts"})
    _AUDIOCPP_TTS_MODEL_KEYS = {
        "voxcpm2": "voxcpm2ModelPath",
        "ming3_tts": "ming3TtsModelPath",
        "qwen3_tts": "qwen3TtsModelPath",
    }
    _AUDIOCPP_TTS_LABELS = {
        "voxcpm2": "VoxCPM2",
        "ming3_tts": "Ming3",
        "qwen3_tts": "Qwen3-TTS VoiceDesign",
    }

    @classmethod
    def _resolve_audiocpp_tts_family(
        cls, default_family: str, voxcpm2_path: str, ming_path: str, qwen3_path: str = ""
    ) -> str:
        clean = default_family.strip().lower()
        if clean in cls._AUDIOCPP_TTS_FAMILIES:
            return clean
        if voxcpm2_path.strip():
            return "voxcpm2"
        if ming_path.strip():
            return "ming3_tts"
        if qwen3_path.strip():
            return "qwen3_tts"
        return "ming3_tts"

    def _project_audiocpp_tts(self, saved: dict[str, Any] | None, revision: int) -> dict[str, Any]:
        v = saved or {}
        exe = str(v.get("executablePath") or "")
        ming = str(v.get("ming3TtsModelPath") or "")
        voxcpm2 = str(v.get("voxcpm2ModelPath") or "")
        qwen3 = str(v.get("qwen3TtsModelPath") or "")
        default_family = str(v.get("defaultFamily") or "").strip().lower()
        active_family = self._resolve_audiocpp_tts_family(default_family, voxcpm2, ming, qwen3)
        active_model_path = str(v.get(self._AUDIOCPP_TTS_MODEL_KEYS[active_family]) or "")
        return {
            "id": "audiocpp-tts", "format": "zane-studio.audiocpp-tts/v1",
            "configured": bool(exe and active_model_path), "nextAction": "check_audiocpp_tts_settings",
            "revision": revision, "enabled": bool(v.get("enabled", False)),
            "executablePath": exe, "ming3TtsModelPath": ming, "voxcpm2ModelPath": voxcpm2,
            "qwen3TtsModelPath": qwen3, "defaultFamily": default_family, "activeFamily": active_family,
            "backend": str(v.get("backend") or "cuda").strip().lower(),
            "device": int(v.get("device") if v.get("device") is not None else 0),
            "timeoutSeconds": int(v.get("timeoutSeconds") or 900),
        }

    async def _probe_audiocpp_tts(self, cfg: dict[str, Any]) -> dict[str, Any]:
        exe = Path(cfg["executablePath"]) if cfg["executablePath"] else None
        exe_ok = bool(exe and exe.is_file())
        ming_ok = bool(cfg["ming3TtsModelPath"] and Path(cfg["ming3TtsModelPath"]).is_file())
        voxcpm2_ok = bool(cfg["voxcpm2ModelPath"] and Path(cfg["voxcpm2ModelPath"]).is_file())
        qwen3_path = cfg.get("qwen3TtsModelPath") or ""
        qwen3_ok = bool(qwen3_path and Path(qwen3_path).is_file())
        model_exists = {"voxcpm2": voxcpm2_ok, "ming3_tts": ming_ok, "qwen3_tts": qwen3_ok}
        backend_ok = cfg["backend"] in {"cuda", "cpu", "vulkan", "hip", "best"}
        default_family = cfg["defaultFamily"]
        family_ok = default_family in {"", *self._AUDIOCPP_TTS_FAMILIES}
        active_family = cfg["activeFamily"]
        active_model_ok = model_exists[active_family]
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
        family_message = (
            f"默认家族：{active_family}（自动）"
            if not default_family
            else (f"默认家族：{default_family}" if family_ok else "默认家族无效，仅支持留空/voxcpm2/ming3_tts/qwen3_tts")
        )
        checks = [
            {"code": "executable", "status": "pass" if exe_ok else "fail", "message": "CLI 存在" if exe_ok else "CLI 文件缺失"},
            {"code": "version", "status": "pass" if version_ok else "fail", "message": message},
            {"code": "backend", "status": "pass" if backend_ok else "fail", "message": "后端配置有效" if backend_ok else "后端配置无效"},
            {"code": "default_family", "status": "pass" if family_ok else "fail", "message": family_message},
        ]
        active_label = self._AUDIOCPP_TTS_LABELS[active_family]
        checks.append({
            "code": f"{active_family}_model",
            "status": "pass" if active_model_ok else "fail",
            "message": f"{active_label} 模型存在" if active_model_ok else f"{active_label} 模型文件缺失",
        })
        for family, model_key in self._AUDIOCPP_TTS_MODEL_KEYS.items():
            if family == active_family or not cfg.get(model_key):
                continue
            label = self._AUDIOCPP_TTS_LABELS[family]
            checks.append({
                "code": f"{family}_model", "status": "pass" if model_exists[family] else "warn",
                "message": f"{label} 备用模型存在" if model_exists[family] else f"{label} 备用模型文件缺失（不影响当前 {active_label}）",
            })
        return {"ready": exe_ok and version_ok and backend_ok and family_ok and active_model_ok,
                "executableExists": exe_ok, "ming3TtsModelExists": ming_ok,
                "voxcpm2ModelExists": voxcpm2_ok, "qwen3TtsModelExists": qwen3_ok,
                "activeFamily": active_family,
                "version": version, "checks": checks}

    async def get_audiocpp_tts(self) -> dict[str, Any]:
        row = await self._repo.get("audiocpp-tts")
        cfg = self._project_audiocpp_tts(row.value if row else None, row.revision if row else 0)
        return {**cfg, **await self._probe_audiocpp_tts(cfg)}

    async def update_audiocpp_tts(self, req: AudioCppTtsUpdateRequest) -> dict[str, Any]:
        backend = req.backend.strip().lower()
        if backend not in {"cuda", "cpu", "vulkan", "hip", "best"}:
            raise ApiError(400, "AUDIOCPP_TTS_INVALID_CONFIG", "audio.cpp backend 仅支持 cuda/cpu/vulkan/hip/best")
        default_family = req.defaultFamily.strip().lower()
        if default_family not in {"", *self._AUDIOCPP_TTS_FAMILIES}:
            raise ApiError(400, "AUDIOCPP_TTS_INVALID_CONFIG", "defaultFamily 仅支持留空（自动）、voxcpm2、ming3_tts 或 qwen3_tts")
        payload = req.model_dump(exclude={"revision"})
        for key in ("executablePath", "ming3TtsModelPath", "voxcpm2ModelPath", "qwen3TtsModelPath"):
            payload[key] = payload[key].strip()
        payload["defaultFamily"] = default_family
        payload["backend"] = backend
        stored = await self._repo.put_checked("audiocpp-tts", req.revision, payload)
        return self._project_audiocpp_tts(stored.value, stored.revision)

    async def check_audiocpp_tts(self) -> dict[str, Any]:
        cfg = await self.get_audiocpp_tts()
        return {key: cfg[key] for key in ("revision", "configured", "enabled", "ready", "executableExists", "ming3TtsModelExists", "voxcpm2ModelExists", "qwen3TtsModelExists", "defaultFamily", "activeFamily", "version", "checks")}

    # ---- audio.cpp ASR (configurable family CLI) ----
    def _project_audiocpp_asr(self, saved: dict[str, Any] | None, revision: int) -> dict[str, Any]:
        v = saved or {}
        exe = str(v.get("executablePath") or "")
        model = str(v.get("modelPath") or "")
        return {
            "id": "audiocpp-asr", "format": "zane-studio.audiocpp-asr/v1",
            "configured": bool(exe and model), "nextAction": "check_audiocpp_asr_settings",
            "revision": revision, "enabled": bool(v.get("enabled", False)),
            "executablePath": exe, "modelPath": model,
            "defaultFamily": str(v.get("defaultFamily") or "").strip(),
            "backend": str(v.get("backend") or "cuda").strip().lower(),
            "device": int(v.get("device") if v.get("device") is not None else 0),
            "timeoutSeconds": int(v.get("timeoutSeconds") or 600),
        }

    async def _probe_audiocpp_asr(self, cfg: dict[str, Any]) -> dict[str, Any]:
        exe = Path(cfg["executablePath"]) if cfg["executablePath"] else None
        exe_ok = bool(exe and exe.is_file())
        model_ok = bool(cfg["modelPath"] and Path(cfg["modelPath"]).is_file())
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
            {"code": "model", "status": "pass" if model_ok else "fail", "message": "ASR 模型存在" if model_ok else "ASR 模型文件缺失"},
        ]
        return {"ready": exe_ok and version_ok and backend_ok and model_ok,
                "executableExists": exe_ok, "modelExists": model_ok,
                "version": version, "checks": checks}

    async def get_audiocpp_asr(self) -> dict[str, Any]:
        row = await self._repo.get("audiocpp-asr")
        cfg = self._project_audiocpp_asr(row.value if row else None, row.revision if row else 0)
        return {**cfg, **await self._probe_audiocpp_asr(cfg)}

    async def update_audiocpp_asr(self, req: AudioCppAsrUpdateRequest) -> dict[str, Any]:
        backend = req.backend.strip().lower()
        if backend not in {"cuda", "cpu", "vulkan", "hip", "best"}:
            raise ApiError(400, "AUDIOCPP_ASR_INVALID_CONFIG", "audio.cpp backend 仅支持 cuda/cpu/vulkan/hip/best")
        family = req.defaultFamily.strip()
        if family and not re.fullmatch(r"[A-Za-z0-9_.-]+", family):
            raise ApiError(400, "AUDIOCPP_ASR_INVALID_CONFIG", "defaultFamily 仅支持字母、数字、下划线、点或连字符")
        payload = req.model_dump(exclude={"revision"})
        for key in ("executablePath", "modelPath", "defaultFamily"):
            payload[key] = payload[key].strip()
        payload["backend"] = backend
        stored = await self._repo.put_checked("audiocpp-asr", req.revision, payload)
        return self._project_audiocpp_asr(stored.value, stored.revision)

    async def check_audiocpp_asr(self) -> dict[str, Any]:
        cfg = await self.get_audiocpp_asr()
        return {key: cfg[key] for key in ("revision", "configured", "enabled", "ready", "executableExists", "modelExists", "version", "checks")}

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
