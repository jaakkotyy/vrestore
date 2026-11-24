"""Frame interpolation: new in-between frames instead of repeated ones.

The stage decides *what* rate to reach; an Interpolator backend decides *how*
the frames are made. Backends come in the two stage kinds:

* FILTER backends return FFmpeg filters for the main filtergraph.
  MinterpolateInterpolator (FFmpeg's minterpolate) is one.
* EXTERNAL backends return a Job, like the Real-ESRGAN upscaler: frames are
  streamed into chunk folders, a program processes each folder, and the
  final pass reads the results. RIFE (rife-ncnn-vulkan, Vulkan, so it runs on
  AMD GPUs) will be one: subclass Interpolator with kind = EXTERNAL,
  implement external_job() on top of the chunk engine (chunks.py, with each
  chunk also given the previous chunk's last frame so no in-between frame is
  missing at a seam), and register it in INTERPOLATORS.

Placement: after denoise and color (noise confuses motion search) and before
the upscale. Measured with FFmpeg 9.1: minterpolate makes 32-46 frames/s at
720x576 but only 7-9 at the 2x upscaled size, so interpolating first is about
2.6x faster overall, and it then runs on the CPU while the GPU upscales.

minterpolate defaults were chosen by interpolating 25 fps test footage back to
50 fps and comparing with the real 50 fps frames (PSNR of the new frames):
                     smooth pan   fast pan   grainy pan
  repeat frames        25.1 dB     23.1 dB     24.3 dB
  blend                27.8        25.7        26.4
  mci obmc bilat       34.0        31.9        29.8   <- "motion" (also the fastest mci)
  mci aobmc bidir      31.8        30.2        29.4
"""

from __future__ import annotations

from abc import ABC
from fractions import Fraction
from typing import TYPE_CHECKING, ClassVar

from vrestore.config import InterpolateConfig, InterpolateMethod, TimingConfig
from vrestore.errors import ConfigError
from vrestore.ffmpeg.filters import Filter
from vrestore.media import StreamFormat, format_fps
from vrestore.stages.base import Job, Stage, StageKind, VideoSource
from vrestore.stages.timing import FrameRateStage, rate_fraction

if TYPE_CHECKING:
    from vrestore.context import Context

MAX_SENSIBLE_FPS = 60


class Interpolator(ABC):
    """A way of making in-between frames (see the module docstring)."""

    name: ClassVar[str]
    kind: ClassVar[StageKind] = StageKind.FILTER

    def __init__(self, config: InterpolateConfig):
        self.config = config

    def required_filters(self) -> set[str]:
        return set()

    def build_filters(self, fmt: StreamFormat, target: Fraction) -> list[Filter]:
        """FILTER backends: filters turning `fmt` into `target` fps."""
        raise NotImplementedError(f"{self.name} is not a filter backend")

    def external_job(
        self, ctx: Context, fmt: StreamFormat, target: Fraction, source: VideoSource, filters: list[Filter]
    ) -> tuple[Job, VideoSource]:
        """EXTERNAL backends: a chunked job and the source it produces (see Stage.external_job)."""
        raise NotImplementedError(f"{self.name} is not an external backend")

    def describe(self, fmt: StreamFormat, target: Fraction) -> str:
        return f"{self.name}, {format_fps(fmt.fps)} -> {format_fps(target)} fps"


class MinterpolateInterpolator(Interpolator):
    name = "minterpolate"

    MODES: ClassVar[dict[str, dict[str, str]]] = {
        "motion": {"mi_mode": "mci", "mc_mode": "obmc", "me_mode": "bilat"},
        "blend": {"mi_mode": "blend"},
    }

    def required_filters(self) -> set[str]:
        return {"tpad", "minterpolate"}

    def build_filters(self, fmt: StreamFormat, target: Fraction) -> list[Filter]:
        threshold = self.config.scene_threshold
        scene = {"scd": "fdiff", "scd_threshold": threshold} if threshold > 0 else {"scd": "none"}
        return [
            # minterpolate stops at the last input frame's timestamp, which
            # would cut the in-between frames after it (60 ms at 25 -> 50 fps);
            # one repeated frame at the end keeps the length within a frame.
            Filter("tpad", stop_mode="clone", stop=1),
            Filter("minterpolate", fps=target, **self.MODES[self.config.mode], **scene),
        ]

    def describe(self, fmt: StreamFormat, target: Fraction) -> str:
        how = "motion-compensated" if self.config.mode == "motion" else "blended"
        parts = [f"minterpolate {how}, {format_fps(fmt.fps)} -> {format_fps(target)} fps"]
        parts.append("scene-cut detection" if self.config.scene_threshold > 0 else "no scene-cut detection")
        return ", ".join(parts)


class RifeInterpolator(Interpolator):
    """Placeholder for rife-ncnn-vulkan. Selecting it explains that it is not there yet."""

    name = "rife"
    kind = StageKind.EXTERNAL

    def __init__(self, config: InterpolateConfig):
        raise ConfigError(
            "RIFE interpolation (rife-ncnn-vulkan) is not supported yet.\n"
            "Use interpolate.method: minterpolate (the default) for now."
        )


INTERPOLATORS: dict[InterpolateMethod, type[Interpolator]] = {
    InterpolateMethod.MINTERPOLATE: MinterpolateInterpolator,
    InterpolateMethod.RIFE: RifeInterpolator,
}


class InterpolateStage(Stage):
    name = "interpolate"
    config: InterpolateConfig

    def __init__(self, config: InterpolateConfig, timing: TimingConfig | None = None):
        super().__init__(config)
        self.timing = timing or TimingConfig()
        # Only build the backend when used, so an unavailable one fails only if chosen.
        self.interpolator: Interpolator | None = INTERPOLATORS[config.method](config) if config.enabled else None
        self.kind = self.interpolator.kind if self.interpolator else StageKind.FILTER  # type: ignore[misc]

    def base_rate(self, ctx: Context, fmt: StreamFormat) -> Fraction:
        """The rate the video would end with without interpolation."""
        if self.timing.enabled:
            target = FrameRateStage(self.timing).target(ctx)
            if target is not None:
                return target
        return fmt.fps

    def target(self, ctx: Context, fmt: StreamFormat) -> Fraction:
        fps = self.config.fps
        return self.base_rate(ctx, fmt) * 2 if fps == "double" else rate_fraction(fps)

    def is_enabled(self, ctx: Context, fmt: StreamFormat) -> bool:
        return self.interpolator is not None and self.target(ctx, fmt) != fmt.fps

    def required_filters(self) -> set[str]:
        return self.interpolator.required_filters() if self.interpolator else set()

    def analyze(self, ctx: Context, fmt: StreamFormat, upstream: list[Filter]) -> None:
        target = self.target(ctx, fmt)
        if fmt.interlaced:
            ctx.log.warning("Interpolating interlaced frames gives poor results. Turn deinterlacing on.")
        if target > MAX_SENSIBLE_FPS:
            ctx.log.warning(
                "Interpolating to %s fps: few players show more than %d fps. "
                "Set an exact rate with --interpolate 50 (or 59.94).", format_fps(target), MAX_SENSIBLE_FPS,
            )
        elif target < fmt.fps:
            ctx.log.warning("Interpolation target %s fps is below the current %s fps.",
                            format_fps(target), format_fps(fmt.fps))

    def build_filters(self, ctx: Context, fmt: StreamFormat) -> list[Filter]:
        assert self.interpolator is not None
        return self.interpolator.build_filters(fmt, self.target(ctx, fmt))

    def external_job(
        self, ctx: Context, fmt: StreamFormat, source: VideoSource, filters: list[Filter]
    ) -> tuple[Job, VideoSource]:
        assert self.interpolator is not None
        return self.interpolator.external_job(ctx, fmt, self.target(ctx, fmt), source, filters)

    def output_format(self, ctx: Context, fmt: StreamFormat) -> StreamFormat:
        return fmt.evolve(fps=self.target(ctx, fmt))

    def describe(self, ctx: Context, fmt: StreamFormat) -> str:
        assert self.interpolator is not None
        return self.interpolator.describe(fmt, self.target(ctx, fmt))
