"""Pipeline stages, in processing order."""

from __future__ import annotations

from vrestore.config import DeinterlaceMode, PipelineConfig, TimingMethod
from vrestore.stages.audio import AudioStage
from vrestore.stages.base import Job, Stage, StageKind, VideoSource
from vrestore.stages.clarity import ClarityStage
from vrestore.stages.color import ColorStage
from vrestore.stages.crop import CropStage
from vrestore.stages.deflicker import DeflickerStage
from vrestore.stages.deinterlace import DeinterlaceStage
from vrestore.stages.denoise import DenoiseStage
from vrestore.stages.encode import Encoder
from vrestore.stages.interpolate import InterpolateStage, Interpolator
from vrestore.stages.sharpen import SharpenStage
from vrestore.stages.stabilize import StabilizeStage
from vrestore.stages.timing import FrameRateStage, TimingStage
from vrestore.stages.upscale import UpscaleStage

__all__ = [
    "AudioStage",
    "ClarityStage",
    "ColorStage",
    "CropStage",
    "DeflickerStage",
    "DeinterlaceStage",
    "DenoiseStage",
    "Encoder",
    "FrameRateStage",
    "InterpolateStage",
    "Interpolator",
    "Job",
    "SharpenStage",
    "StabilizeStage",
    "Stage",
    "StageKind",
    "TimingStage",
    "UpscaleStage",
    "VideoSource",
    "build_stages",
]


def build_stages(config: PipelineConfig) -> list[Stage]:
    """All stages in pipeline order. Disabled ones are skipped by the planner."""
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
        # Interpolation and upscaling come after denoise and color: on clean,
        # small frames they are cheaper, motion search is not fooled by noise,
        # and Real-ESRGAN does not sharpen the noise. Interpolating before the
        # upscale is ~2.6x faster than after (see stages/interpolate.py).
        InterpolateStage(config.interpolate, config.timing),
        UpscaleStage(config.upscale, config.encode),
        # Sharpening last, at the final size: before Real-ESRGAN it would be read
        # as detail and exaggerated, and minterpolate's motion search prefers
        # unsharpened frames.
        ClarityStage(config.clarity),  # broad contrast first, then fine edges
        SharpenStage(config.sharpen),
        FrameRateStage(config.timing, interpolating=config.interpolate.enabled),
        AudioStage(config.audio),
    ]
