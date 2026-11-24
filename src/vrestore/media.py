"""Data describing the input file and the video stream as it moves through stages."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum
from fractions import Fraction
from pathlib import Path
from typing import Any


class FieldOrder(StrEnum):
    PROGRESSIVE = "progressive"
    TFF = "tff"
    BFF = "bff"
    UNKNOWN = "unknown"

    @classmethod
    def from_ffprobe(cls, value: str | None) -> FieldOrder:
        # ffprobe: tt/bb = top/bottom coded and displayed first;
        # tb = top coded first, bottom displayed first (so BFF in display order); bt = the reverse.
        return {
            "progressive": cls.PROGRESSIVE,
            "tt": cls.TFF,
            "bt": cls.TFF,
            "bb": cls.BFF,
            "tb": cls.BFF,
        }.get((value or "").lower(), cls.UNKNOWN)

    @property
    def is_interlaced(self) -> bool:
        return self in (FieldOrder.TFF, FieldOrder.BFF)


STANDARD_RATES = tuple(
    Fraction(r) for r in ("16", "18", "24000/1001", "24", "25", "30000/1001", "30", "48", "50", "60000/1001", "60")
)


def parse_ratio(value: Any) -> Fraction | None:
    """'30000/1001' or '16:15' -> Fraction. Returns None for 0/0, N/A and garbage."""
    if value in (None, "", "N/A"):
        return None
    num, _, den = str(value).replace(":", "/").partition("/")
    try:
        n = Fraction(num)
        d = Fraction(den) if den else Fraction(1)
        if d == 0 or n <= 0:
            return None
        return n / d
    except (ValueError, ZeroDivisionError):
        return None


def snap_rate(rate: Fraction, tolerance: float = 0.002) -> Fraction:
    """Snap a measured rate (e.g. 29.9701) to the nearest standard rate if it is close.

    24/23.976, 30/29.97 and 60/59.94 are only 0.1% apart, so the nearest one wins.
    """
    nearest = min(STANDARD_RATES, key=lambda standard: abs(rate - standard))
    if abs(rate - nearest) / nearest <= tolerance:
        return nearest
    return rate.limit_denominator(1001)


def format_fps(fps: Fraction) -> str:
    return f"{float(fps):.3f}".rstrip("0").rstrip(".")


def format_duration(seconds: float | None) -> str:
    if seconds is None:
        return "unknown"
    minutes, sec = divmod(seconds, 60)
    hours, minutes = divmod(int(minutes), 60)
    return f"{hours:d}:{minutes:02d}:{sec:06.3f}"


HD_MIN_HEIGHT = 720


def matrix_for_height(height: int) -> str:
    """The YUV matrix players assume for a frame height (untagged video)."""
    return "bt709" if height >= HD_MIN_HEIGHT else "bt601"


@dataclass(frozen=True)
class VideoInfo:
    index: int
    codec: str
    width: int
    height: int
    fps: Fraction
    is_vfr: bool
    sar: Fraction
    pix_fmt: str | None
    field_order: FieldOrder  # as declared by the container/codec, not detected
    nb_frames: int | None = None
    duration: float | None = None

    @property
    def display_aspect(self) -> Fraction:
        return Fraction(self.width) * self.sar / self.height


@dataclass(frozen=True)
class AudioInfo:
    index: int
    codec: str
    sample_rate: int | None
    channels: int | None
    channel_layout: str | None = None
    duration: float | None = None


@dataclass(frozen=True)
class IdetCounts:
    tff: int = 0
    bff: int = 0
    progressive: int = 0
    undetermined: int = 0

    def __add__(self, other: IdetCounts) -> IdetCounts:
        return IdetCounts(
            self.tff + other.tff,
            self.bff + other.bff,
            self.progressive + other.progressive,
            self.undetermined + other.undetermined,
        )

    @property
    def decided(self) -> int:
        return self.tff + self.bff + self.progressive


@dataclass(frozen=True)
class InterlaceInfo:
    interlaced: bool
    field_order: FieldOrder
    source: str  # "idet", "metadata" or "none"
    counts: IdetCounts | None = None


@dataclass(frozen=True)
class MediaInfo:
    path: Path
    format_name: str
    duration: float | None
    size: int | None
    video: VideoInfo
    audio: AudioInfo | None
    interlace: InterlaceInfo | None = None

    def with_interlace(self, info: InterlaceInfo) -> MediaInfo:
        return replace(self, interlace=info)


@dataclass(frozen=True)
class StreamFormat:
    """What the video looks like at a given point in the pipeline.

    Each stage receives the format produced by the previous stage and reports
    the format it outputs, so later stages (and the audio) know about frame
    rate, size and speed changes.
    """

    width: int
    height: int
    fps: Fraction
    sar: Fraction = Fraction(1)
    pix_fmt: str | None = None
    interlaced: bool = False
    field_order: FieldOrder = FieldOrder.PROGRESSIVE
    speed: Fraction = Fraction(1)  # playback speed relative to the source; audio follows it
    # YUV matrix of the frames: SD uses BT.601, HD BT.709. Upscaling SD to HD
    # converts it, since players assume BT.709 for HD and colors would shift.
    color_matrix: str = "bt601"

    @classmethod
    def from_media(cls, media: MediaInfo) -> StreamFormat:
        v = media.video
        if media.interlace is not None:
            interlaced, order = media.interlace.interlaced, media.interlace.field_order
        else:
            order = v.field_order
            interlaced = order.is_interlaced
        return cls(
            width=v.width,
            height=v.height,
            fps=v.fps,
            sar=v.sar,
            pix_fmt=v.pix_fmt,
            interlaced=interlaced,
            field_order=order if interlaced else FieldOrder.PROGRESSIVE,
            color_matrix=matrix_for_height(v.height),
        )

    def evolve(self, **changes: Any) -> StreamFormat:
        return replace(self, **changes)

    def describe(self) -> str:
        text = f"{self.width}x{self.height} @ {format_fps(self.fps)} fps"
        if self.interlaced:
            text += f", interlaced ({self.field_order})"
        if self.sar != 1:
            text += f", SAR {self.sar.numerator}:{self.sar.denominator}"
        if self.speed != 1:
            text += f", speed x{float(self.speed):.3f}"
        return text
