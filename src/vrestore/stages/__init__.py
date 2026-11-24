"""Pipeline stages, in processing order."""

from __future__ import annotations

from vrestore.config import PipelineConfig
from vrestore.stages.audio import AudioStage
from vrestore.stages.base import Stage, StageKind
from vrestore.stages.deinterlace import DeinterlaceStage
from vrestore.stages.denoise import DenoiseStage
from vrestore.stages.encode import Encoder

__all__ = ["AudioStage", "DeinterlaceStage", "DenoiseStage", "Encoder", "Stage", "StageKind", "build_stages"]


def build_stages(config: PipelineConfig) -> list[Stage]:
    """All stages in pipeline order. Disabled ones are skipped by the planner.

    Planned order: deinterlace, timing, crop, deflicker, stabilize, denoise,
    color, upscale, interpolate, audio.
    """
    return [
        DeinterlaceStage(config.deinterlace),
        DenoiseStage(config.denoise),
        AudioStage(config.audio),
    ]
