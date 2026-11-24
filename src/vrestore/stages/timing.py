"""Film speed correction and the final frame-rate conversion.

Super 8 is usually shot at 18 fps (sometimes 16 or 24), but transfers often
end up at 25 or 30 fps:

* retime: a frame-by-frame scanner wrote one video frame per film frame at
  the wrong rate, so the film plays too fast. Re-stamp the frames at 18 fps.
  The video gets longer and the audio (if any) is slowed to match.
* decimate: a camcorder filmed a projector in real time, so the speed is
  already right but film frames appear twice. Drop the duplicates.

Both leave the stream at film_fps. Conversion to the delivery rate
(timing.target_fps) is done by FrameRateStage near the end of the pipeline,
so stabilization, denoise and upscaling only process unique film frames.
"""

from __future__ import annotations

from fractions import Fraction
from typing import TYPE_CHECKING

from vrestore.config import TimingConfig, TimingMethod
from vrestore.ffmpeg.filters import Filter, format_value
from vrestore.media import StreamFormat, format_fps, snap_rate
from vrestore.stages.base import Stage

if TYPE_CHECKING:
    from vrestore.context import Context


def rate_fraction(value: float | Fraction) -> Fraction:
    return snap_rate(Fraction(value).limit_denominator(1001))


class TimingStage(Stage):
    name = "timing"
    config: TimingConfig

    @property
    def film_rate(self) -> Fraction:
        return rate_fraction(self.config.film_fps)

    def analyze(self, ctx: Context, fmt: StreamFormat, upstream: list[Filter]) -> None:
        interlace = ctx.media.interlace
        if self.config.method is TimingMethod.RETIME and interlace is not None and interlace.interlaced:
            ctx.log.warning(
                "Speed fix 'retime' expects one video frame per film frame, but the input looks interlaced, "
                "so it is deinterlaced at single rate. If this is a real-time projector transfer, use "
                "--speed-fix decimate; if the scan is really progressive, add --deinterlace off."
            )
        if self.config.method is TimingMethod.RETIME and fmt.fps == self.film_rate:
            ctx.log.info("Input is already at %s fps; no retiming needed.", format_fps(fmt.fps))

    def build_filters(self, ctx: Context, fmt: StreamFormat) -> list[Filter]:
        film = self.film_rate
        if self.config.method is TimingMethod.DECIMATE:
            return [Filter("mpdecimate", **self.config.decimate_params), Filter("fps", film)]
        if fmt.fps == film:
            return []
        # Exact timestamps: time base 1/film, frame n at pts n. Multiplying the
        # old PTS by 25/18 instead would round in the old time base and judder.
        return [Filter("settb", 1 / film), Filter("setpts", "N"), Filter("fps", film)]

    def output_format(self, ctx: Context, fmt: StreamFormat) -> StreamFormat:
        film = self.film_rate
        if self.config.method is TimingMethod.DECIMATE:
            return fmt.evolve(fps=film)
        return fmt.evolve(fps=film, speed=fmt.speed * film / fmt.fps)

    def describe(self, ctx: Context, fmt: StreamFormat) -> str:
        film = format_fps(self.film_rate)
        if self.config.method is TimingMethod.DECIMATE:
            return f"drop duplicated frames -> {film} fps"
        if fmt.fps == self.film_rate:
            return f"already {film} fps"
        speed = float(self.film_rate / fmt.fps)
        return f"retime {format_fps(fmt.fps)} -> {film} fps (plays at {speed:.2f}x)"


class FrameRateStage(Stage):
    """Converts to timing.target_fps by repeating frames.

    Sits at the end of the pipeline, after the upscale, so only unique frames
    are upscaled. When frame interpolation is enabled it takes over this job
    (with real in-between frames) and this stage steps aside.
    """

    name = "frame rate"
    config: TimingConfig

    def __init__(self, config: TimingConfig, interpolating: bool = False):
        super().__init__(config)
        self.interpolating = interpolating

    def target(self, ctx: Context) -> Fraction | None:
        target = self.config.target_fps
        if target == "film":
            return None
        if target == "source":
            return ctx.media.video.fps
        return rate_fraction(target)

    def is_enabled(self, ctx: Context, fmt: StreamFormat) -> bool:
        target = self.target(ctx)
        return self.config.enabled and not self.interpolating and target is not None and target != fmt.fps

    def build_filters(self, ctx: Context, fmt: StreamFormat) -> list[Filter]:
        return [Filter("fps", self.target(ctx))]

    def output_format(self, ctx: Context, fmt: StreamFormat) -> StreamFormat:
        target = self.target(ctx)
        return fmt.evolve(fps=target) if target is not None else fmt

    def describe(self, ctx: Context, fmt: StreamFormat) -> str:
        target = self.target(ctx)
        return f"{format_fps(fmt.fps)} -> {format_value(target)} fps (repeats frames)"
