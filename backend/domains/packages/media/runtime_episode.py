"""Episode FFmpeg/concat assembly facade delegating to the business export module."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from .. import concat_backend
from .. import episode_video_export
from ..episode_compose import EpisodeDubSpec, EpisodeSfxSpec
from ..service import PackageExecution


class EpisodeComposeMixin:
    """Compatibility facade for PackageRuntime episode-video export methods."""

    def _editing_plan_roots_warning(self, export_dir: Path, allowed_root: Path | None = None) -> str | None:
        return episode_video_export._editing_plan_roots_warning(self, export_dir, allowed_root)

    async def _preflight_editing_plan_media(self, clip_entries: list[tuple[Path, dict[str, Any]]]) -> None:
        return await episode_video_export._preflight_editing_plan_media(self, clip_entries)

    @staticmethod
    def _editing_media_name(kind: str, index: int, source: Path, bundle: str) -> str:
        return episode_video_export._editing_media_name(kind, index, source, bundle)

    async def _probe_editing_media(self, path: Path, *, kind: str) -> dict[str, Any]:
        return await episode_video_export._probe_editing_media(self, path, kind=kind)

    @staticmethod
    def _copy_editing_media(source: Path, destination: Path) -> str:
        return episode_video_export._copy_editing_media(source, destination)

    async def _write_editing_plan_receipt(
        self,
        compose_plan: dict[str, Any],
        execution: PackageExecution,
        clip_entries: list[tuple[Path, dict[str, Any]]],
        target: Path,
        base_url: str,
        *,
        bgm_path: Path | None,
        sfx_specs: list[EpisodeSfxSpec],
        dub_specs: list[EpisodeDubSpec],
        keep_original_audio: bool,
        original_volume: float,
        bgm_volume: float,
        audio_limiter: bool,
        allowed_root: Path | None = None,
        concat_captions: bool = False,
        emit_otio: bool = False,
        media_copy: Callable[[Path, Path], Awaitable[str]] | None = None,
    ) -> dict[str, Any]:
        return await episode_video_export._write_editing_plan_receipt(
            self, compose_plan, execution, clip_entries, target, base_url,
            bgm_path=bgm_path, sfx_specs=sfx_specs, dub_specs=dub_specs,
            keep_original_audio=keep_original_audio, original_volume=original_volume,
            bgm_volume=bgm_volume, audio_limiter=audio_limiter, allowed_root=allowed_root,
            concat_captions=concat_captions, emit_otio=emit_otio, media_copy=media_copy,
        )

    async def _compose_episode(self, plan: dict[str, Any], execution: PackageExecution) -> dict[str, Any]:
        return await episode_video_export._compose_episode(self, plan, execution)

    async def _compose_episode_active(
        self, plan: dict[str, Any], execution: PackageExecution, cancel: asyncio.Event | None,
    ) -> dict[str, Any]:
        return await episode_video_export._compose_episode_active(self, plan, execution, cancel)

    async def _compose_episode_ffmpeg_result(
        self, plan: dict[str, Any], execution: PackageExecution, cancel: asyncio.Event, fallback_reason: str | None,
    ) -> dict[str, Any]:
        return await episode_video_export._compose_episode_ffmpeg_result(self, plan, execution, cancel, fallback_reason)

    async def _episode_segments(self, plan: dict[str, Any], execution: PackageExecution) -> list[dict[str, Any]]:
        return await episode_video_export._episode_segments(self, plan, execution)

    async def _resolve_episode_clips(
        self, segments: list[dict[str, Any]], execution: PackageExecution, work_dir: Path,
    ) -> list[tuple[Path, dict[str, Any]]]:
        return await episode_video_export._resolve_episode_clips(self, segments, execution, work_dir)

    async def _concat_export(
        self, plan: dict[str, Any], execution: PackageExecution, segments: list[dict[str, Any]],
        *, commit: concat_backend.ExportCommit | None = None,
    ) -> dict[str, Any]:
        return await episode_video_export._concat_export(self, plan, execution, segments, commit=commit)

    async def _compose_episode_ffmpeg(
        self, plan: dict[str, Any], execution: PackageExecution, cancel: asyncio.Event,
    ) -> dict[str, Any]:
        return await episode_video_export._compose_episode_ffmpeg(self, plan, execution, cancel)
