"""Video post-processing settings service preserving the Node v2 wire projection and readiness."""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from backend.core.errors import ApiError
from backend.core.video_postproc import (
    VIDEO_POSTPROC_PATH_FIELDS,
    VIDEO_POSTPROC_SETTING_KEY,
    VersionProber,
    inspect_video_postproc,
    project_video_postproc_settings,
)

from .models import VideoPostprocUpdateRequest
from .repo import SettingsRepository
from .path_validation import _TRIM, _valid_local_path

_TELA_KEY = "tela"

TelaReader = Callable[[], Awaitable[dict[str, Any]]]


def _valid_optional_local_path(path: str) -> bool:
    """An empty field is allowed so a partial configuration can be saved; readiness
    then reports the missing dependency instead of the write being rejected."""
    return not path or _valid_local_path(path)


class VideoPostprocSettingsService:
    """Read/write video post-processing configuration without starting RIFE or Tela."""

    def __init__(
        self,
        repo: SettingsRepository,
        *,
        tela_reader: TelaReader | None = None,
        version_prober: VersionProber | None = None,
    ) -> None:
        self._repo = repo
        self._tela_reader = tela_reader or self._read_tela
        self._version_prober = version_prober

    async def _read_tela(self) -> dict[str, Any]:
        """Fall back to the raw Tela document when no settings service was injected."""
        row = await self._repo.get(_TELA_KEY)
        value = row.value if row is not None and isinstance(row.value, dict) else {}
        return {
            "enabled": bool(value.get("enabled", False)),
            "executablePath": str(value.get("executablePath") or ""),
            "modelsPath": str(value.get("modelsPath") or ""),
            "device": int(value.get("device") or 0),
        }

    async def _tela(self) -> dict[str, Any]:
        tela = await self._tela_reader()
        return {
            "enabled": bool(tela.get("enabled", False)),
            "executablePath": str(tela.get("executablePath") or ""),
            "modelsPath": str(tela.get("modelsPath") or ""),
            "device": int(tela.get("device") or 0),
        }

    async def read(self) -> dict[str, Any]:
        row = await self._repo.get(VIDEO_POSTPROC_SETTING_KEY)
        tela = await self._tela()
        return project_video_postproc_settings(row.value if row else None, row.revision if row else 0, tela)

    async def update(self, body: VideoPostprocUpdateRequest) -> dict[str, Any]:
        paths = {field: getattr(body, field).strip(_TRIM) for field in VIDEO_POSTPROC_PATH_FIELDS}
        if not all(_valid_optional_local_path(path) for path in paths.values()):
            raise ApiError(400, "VIDEO_POSTPROC_INVALID_CONFIG", "视频后处理配置无效")
        payload = {
            "enabled": body.enabled,
            **paths,
            "timeoutSeconds": int(body.timeoutSeconds),
            "upscaleInterval": int(body.upscaleInterval),
            "upscaleDetail": None if body.upscaleDetail is None else float(body.upscaleDetail),
        }
        stored = await self._repo.put_checked(VIDEO_POSTPROC_SETTING_KEY, body.revision, payload)
        tela = await self._tela()
        return project_video_postproc_settings(stored.value, stored.revision, tela)

    async def check(self) -> dict[str, Any]:
        settings = await self.read()
        tela = await self._tela()
        return await inspect_video_postproc(settings, tela, version_prober=self._version_prober)
