"""Pydantic models for the pipeline configuration.

The effective config is built in this order (later wins):
Pydantic defaults -> preset YAML -> user config file -> CLI flags -> --set overrides.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Strength(StrEnum):
    LIGHT = "light"
    MEDIUM = "medium"
    STRONG = "strong"


# --------------------------------------------------------------------------- analysis


class AnalysisConfig(_Model):
    """How the input is analyzed before processing."""

    idet_samples: int = Field(3, ge=1, le=20, description="Number of places in the file idet samples")
    idet_frames: int = Field(300, ge=50, description="Frames analyzed per sample")
    interlaced_threshold: float = Field(
        0.25, gt=0, lt=1, description="Share of combed frames (TFF+BFF) that counts as interlaced"
    )


# --------------------------------------------------------------------------- stages


class DeinterlaceMode(StrEnum):
    SEND_FIELD = "send_field"  # one frame per field: 50i -> 50p, 60i -> 60p
    SEND_FRAME = "send_frame"  # one frame per frame: 50i -> 25p, 60i -> 30p


class ParitySetting(StrEnum):
    AUTO = "auto"
    TFF = "tff"
    BFF = "bff"


class DeinterlaceConfig(_Model):
    enabled: bool = True
    force: bool = False  # deinterlace even when detection says the video is progressive
    mode: DeinterlaceMode = DeinterlaceMode.SEND_FIELD
    parity: ParitySetting = ParitySetting.AUTO  # auto = use the detected field order
    deint: Literal["all", "interlaced"] = "all"


class DenoiseMethod(StrEnum):
    HQDN3D = "hqdn3d"
    NLMEANS = "nlmeans"


class DenoiseConfig(_Model):
    enabled: bool = False
    method: DenoiseMethod = DenoiseMethod.HQDN3D
    strength: Strength = Strength.MEDIUM
    # Raw filter options merged over the strength table, e.g. {"chroma_spatial": 8}
    params: dict[str, float | int] = Field(default_factory=dict)


class AudioConfig(_Model):
    keep: bool = True
    sync: bool = True  # aresample=async=1 absorbs drift and gaps typical of tape captures


class VideoCodec(StrEnum):
    H264 = "h264"
    H265 = "h265"


class Quality(StrEnum):
    STANDARD = "standard"
    BEST = "best"


X26X_PRESETS = (
    "ultrafast", "superfast", "veryfast", "faster", "fast",
    "medium", "slow", "slower", "veryslow", "placebo",
)


class EncodeConfig(_Model):
    codec: VideoCodec = VideoCodec.H264
    quality: Quality = Quality.STANDARD
    # Left unset, these come from the codec/quality table in stages/encode.py.
    crf: int | None = Field(None, ge=0, le=51)
    preset: str | None = None
    pix_fmt: str | None = None
    tune: str | None = None
    audio_codec: str = "aac"
    audio_bitrate: str | None = None

    @field_validator("preset")
    @classmethod
    def _check_preset(cls, value: str | None) -> str | None:
        if value is not None and value not in X26X_PRESETS:
            raise ValueError(f"must be one of: {', '.join(X26X_PRESETS)}")
        return value


# --------------------------------------------------------------------------- tools


class ToolsConfig(_Model):
    """Paths to external programs. A path may be the executable or the folder holding it."""

    ffmpeg: Path | None = None
    ffprobe: Path | None = None
    realesrgan: Path | None = None


# --------------------------------------------------------------------------- root


class PipelineConfig(_Model):
    description: str = ""
    analysis: AnalysisConfig = Field(default_factory=AnalysisConfig)
    deinterlace: DeinterlaceConfig = Field(default_factory=DeinterlaceConfig)
    denoise: DenoiseConfig = Field(default_factory=DenoiseConfig)
    audio: AudioConfig = Field(default_factory=AudioConfig)
    encode: EncodeConfig = Field(default_factory=EncodeConfig)
    tools: ToolsConfig = Field(default_factory=ToolsConfig)
