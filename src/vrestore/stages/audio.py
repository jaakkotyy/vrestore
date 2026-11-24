"""Audio handling: keeps the audio in sync with the processed video.

Audio is always read from the source file in the final FFmpeg pass, with the
same start/duration as the video. Any speed change made by a video stage is
carried in StreamFormat.speed and applied here with atempo, so sync holds no
matter which stages ran. (Cleanup filters are added in a later step.)
"""

from __future__ import annotations

from fractions import Fraction
from typing import TYPE_CHECKING

from vrestore.config import AudioConfig
from vrestore.ffmpeg.filters import Filter
from vrestore.media import StreamFormat
from vrestore.stages.base import Stage

if TYPE_CHECKING:
    from vrestore.context import Context

ATEMPO_MIN = Fraction(1, 2)
ATEMPO_MAX = Fraction(100)


def atempo_chain(speed: Fraction) -> list[Filter]:
    """atempo accepts 0.5..100 per instance; chain instances for slower speeds."""
    if speed <= 0:
        raise ValueError("speed must be positive")
    filters: list[Filter] = []
    remaining = Fraction(speed)
    while remaining < ATEMPO_MIN:
        filters.append(Filter("atempo", float(ATEMPO_MIN)))
        remaining /= ATEMPO_MIN
    while remaining > ATEMPO_MAX:
        filters.append(Filter("atempo", float(ATEMPO_MAX)))
        remaining /= ATEMPO_MAX
    if remaining != 1:
        filters.append(Filter("atempo", float(remaining)))
    return filters


class AudioStage(Stage):
    name = "audio"
    config: AudioConfig

    def is_enabled(self, ctx: Context, fmt: StreamFormat) -> bool:
        return self.config.keep and ctx.media.audio is not None

    def build_audio_filters(self, ctx: Context, fmt: StreamFormat) -> list[Filter]:
        filters: list[Filter] = []
        if self.config.sync:
            # Stretch/pad audio to its timestamps (absorbs capture drift and
            # dropped samples) and start it at 0 together with the video.
            filters.append(Filter("aresample", **{"async": 1, "first_pts": 0}))
        filters += atempo_chain(fmt.speed)
        return filters

    def describe(self, ctx: Context, fmt: StreamFormat) -> str:
        audio = ctx.media.audio
        parts = [f"{audio.codec} {audio.sample_rate or '?'} Hz" if audio else "no audio"]
        if self.config.sync:
            parts.append("timestamp sync")
        if fmt.speed != 1:
            parts.append(f"tempo x{float(fmt.speed):.3f}")
        return ", ".join(parts)
