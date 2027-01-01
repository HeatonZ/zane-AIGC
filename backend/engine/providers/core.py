"""Canonical provider registry assembly and compatibility re-exports."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from backend.engine.contracts import ProviderRegistry
from backend.engine.http_client import SafeHttpClient

from .audiocpp_asr import AudioCppAsrProvider
from .audiocpp_tts import AudioCppTtsProvider
from .code_worker import CodeWorkerProvider
from .comfyui import ComfyUiProvider
from .common import (
    _IMAGE_SIGNATURES,
    _MUSIC_BACKENDS,
    _TEMPLATE_RE,
    _image_extension,
    _json_pointer,
    _media_collection,
    _media_value,
    _provider_failure,
    _safe_provider_message,
)
from .direct_llm import DirectLlmProvider
from .http_request import HttpRequestProvider
from .image_process import ImageProcessHost
from .mcp_tool import (
    MCP_PROTOCOL_VERSION,
    McpToolProvider,
    _McpCallResult,
    _McpStreamableHttpClient,
)
from .music import MusicProvider
from .scene import MAX_NESTED_SCENE_DEPTH, SceneProvider
from .tela import TELA_VERIFIED_SERVE_MEDIA, TelaProvider, _valid_tela_media
from .video_interpolate import VideoInterpolateProvider
from .video_postproc import VideoPostprocessHost, run_process


def build_default_provider_registry(
    http_client: SafeHttpClient | None = None,
    *,
    js_worker: Any | None = None,
    settings_repo: Any | None = None,
    artifacts_root: Path | None = None,
    http_client_factory: Callable[[], SafeHttpClient] | None = None,
    tela_serve_manager: Any | None = None,
    scene_service: Any | None = None,
) -> ProviderRegistry:
    """Register all canonical core capabilities into a ProviderRegistry."""
    reg = ProviderRegistry()
    reg.register(ComfyUiProvider(
        http_client,
        settings_repo=settings_repo,
        artifacts_root=artifacts_root,
        http_client_factory=http_client_factory,
    ))
    reg.register(DirectLlmProvider(
        http_client,
        settings_repo=settings_repo,
        http_client_factory=http_client_factory,
        artifacts_root=artifacts_root,
    ))
    reg.register(HttpRequestProvider(http_client, artifacts_root=artifacts_root, http_client_factory=http_client_factory))
    reg.register(McpToolProvider(settings_repo=settings_repo, artifacts_root=artifacts_root))
    video_postprocess_host = VideoPostprocessHost(
        settings_repo=settings_repo,
        artifacts_root=artifacts_root,
        serve_manager=tela_serve_manager,
    )
    reg.register(
        TelaProvider(
            settings_repo=settings_repo,
            artifacts_root=artifacts_root,
            serve_manager=tela_serve_manager,
            video_postprocess=video_postprocess_host,
        )
    )
    reg.register(MusicProvider(settings_repo=settings_repo, artifacts_root=artifacts_root))
    reg.register(AudioCppTtsProvider(settings_repo=settings_repo, artifacts_root=artifacts_root))
    reg.register(AudioCppAsrProvider(settings_repo=settings_repo, artifacts_root=artifacts_root))
    reg.register(VideoInterpolateProvider(video_postprocess=video_postprocess_host))
    from backend.engine.providers.blender import BlenderProvider
    reg.register(BlenderProvider(settings_repo=settings_repo, artifacts_root=artifacts_root))
    reg.register(
        CodeWorkerProvider(
            js_worker=js_worker,
            video_postprocess=video_postprocess_host,
            image_process=ImageProcessHost(artifacts_root=artifacts_root),
        )
    )
    reg.register(SceneProvider(scene_service=scene_service))
    return reg
