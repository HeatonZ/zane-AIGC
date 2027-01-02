"""Pydantic models for audio.cpp, video post-processing, and system settings."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator

from backend.core.video_postproc import UPSCALE_INTERVAL_DEFAULT, UPSCALE_INTERVAL_MAX, UPSCALE_INTERVAL_MIN


class VideoPostprocUpdateRequest(BaseModel):
    """Host-owned RIFE/Tela paths only; the Tela executable, model root and device
    stay in the Tela settings document so the two configurations cannot drift."""

    model_config = ConfigDict(extra="forbid")

    revision: StrictInt = Field(ge=0, le=2**53 - 1)
    enabled: StrictBool
    pythonPath: StrictStr = ""
    runnerPath: StrictStr = ""
    rifeRoot: StrictStr = ""
    rifeModelPath: StrictStr = ""
    ffprobePath: StrictStr = ""
    timeoutSeconds: StrictInt = Field(default=3600, ge=1, le=21600)
    upscaleInterval: StrictInt = Field(default=UPSCALE_INTERVAL_DEFAULT, ge=UPSCALE_INTERVAL_MIN, le=UPSCALE_INTERVAL_MAX)
    upscaleDetail: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)

    @field_validator("upscaleDetail", mode="before")
    @classmethod
    def _reject_bool_detail(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("upscaleDetail 必须是 0..1 之间的浮点数")
        return value


class AudioCppTtsUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: StrictInt = Field(ge=0, le=2**53 - 1)
    enabled: StrictBool
    executablePath: StrictStr = ""
    ming3TtsModelPath: StrictStr = ""
    voxcpm2ModelPath: StrictStr = ""
    # Design-only Qwen3-TTS VoiceDesign GGUF; voice_clone stays on voxcpm2.
    qwen3TtsModelPath: StrictStr = ""
    defaultFamily: StrictStr = ""
    backend: StrictStr = "cuda"
    device: StrictInt = Field(default=0, ge=0, le=15)
    timeoutSeconds: StrictInt = Field(default=900, ge=10, le=21600)


class AudioCppAsrUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: StrictInt = Field(ge=0, le=2**53 - 1)
    enabled: StrictBool
    executablePath: StrictStr = ""
    modelPath: StrictStr = ""
    defaultFamily: StrictStr = ""
    backend: StrictStr = "cuda"
    device: StrictInt = Field(default=0, ge=0, le=15)
    timeoutSeconds: StrictInt = Field(default=600, ge=10, le=21600)


class MusicUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: StrictInt = Field(ge=0, le=2**53 - 1)
    enabled: StrictBool
    executablePath: StrictStr = ""
    modelPath: StrictStr = ""
    backend: StrictStr = "cuda"
    device: StrictInt = Field(default=0, ge=0, le=15)
    defaultDurationSeconds: StrictInt = Field(default=30, ge=5, le=600)
    defaultSteps: StrictInt = Field(default=8, ge=1, le=100)
    timeoutSeconds: StrictInt = Field(default=600, ge=10, le=3600)


class BlenderUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: StrictInt = Field(ge=0, le=2**53 - 1)
    enabled: StrictBool
    executablePath: StrictStr = ""
    templateDir: StrictStr = ""
    assetsDir: StrictStr = ""
    timeoutSeconds: StrictInt = Field(default=90, ge=10, le=180)
    maxDurationSeconds: StrictInt = Field(default=15, ge=2, le=60)
    maxFps: StrictInt = Field(default=30, ge=16, le=30)
