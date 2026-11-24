"""Pipeline stages, in processing order."""

from __future__ import annotations

from vrestore.config import DeinterlaceMode, PipelineConfig, TimingMethod
from vrestore.stages.audio import AudioStage
from vrestore.stages.base import Job, Stage, StageKind, VideoSource
from vrestore.stages.color import ColorStage
from vrestore.stages.crop import CropStage
from vrestore.stages.deflicker import DeflickerStage
from vrestore.stages.deinterlace import DeinterlaceStage
from vrestore.stages.denoise import DenoiseStage
from vrestore.stages.encode import Encoder
from vrestore.stages.stabilize import StabilizeStage
from vrestore.stages.timing import FrameRateStage, TimingStage
from vrestore.stages.upscale import UpscaleStage

__all__ = [
    "AudioStage",
    "ColorStage",
    "CropStage",
    "DeflickerStage",
    "DeinterlaceStage",
    "DenoiseStage",
    "Encoder",
    "FrameRateStage",
    "Job",
    "StabilizeStage",
    "Stage",
    "StageKind",
    "TimingStage",
    "UpscaleStage",
    "VideoSource",
    "build_stages",
]


def build_stages(config: PipelineConfig) -> list[Stage]:
    """All stages in pipeline order. Disabled ones are skipped by the planner.

    Still to come: interpolate (between upscale and frame rate).
    """
    deinterlace = config.deinterlace
    timing = config.timing
    if timing.enabled and timing.method is TimingMethod.RETIME and deinterlace.mode is DeinterlaceMode.SEND_FIELD:
        # Retiming maps one video frame to one film frame; double-rate
        # deinterlacing would make two frames out of each and double the length.
        deinterlace = deinterlace.model_copy(update={"mode": DeinterlaceMode.SEND_FRAME})
    return [
        DeinterlaceStage(deinterlace),
        TimingStage(config.timing),
        CropStage(config.crop),
        DeflickerStage(config.deflicker),
        StabilizeStage(config.stabilize),
        DenoiseStage(config.denoise),
        ColorStage(config.color),
        # Denoise and color run before upscaling: on the small frames they are
        # cheaper, and Real-ESRGAN would otherwise sharpen the noise.
        UpscaleStage(config.upscale, config.encode),
        FrameRateStage(config.timing),
        AudioStage(config.audio),
    ]
