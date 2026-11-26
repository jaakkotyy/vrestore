"""--preview: the original and the restored clip side by side.

The final pass gets two branches. The restored side is the normal filter
chain. The original side reads the source again and only gets what is needed
to line it up with the restored side, the way a player would show it:

- deinterlaced (plainly, one frame per frame) if the source is interlaced;
- slowed or sped up by the same factor as the film speed fix;
- repeated or dropped to the restored frame rate;
- scaled to the restored height with square pixels (bicubic, like a TV);
- converted to the restored side's YUV matrix (BT.601 SD to BT.709 HD).

Cropping is not copied, so the borders that were cut off stay visible on the left.
Both sides are labelled ("Original" / "Restored") when a font is available.
"""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

from vrestore.config import PreviewConfig
from vrestore.ffmpeg.filters import Filter
from vrestore.media import FieldOrder, StreamFormat, matrix_for_height

log = logging.getLogger("vrestore.preview")

BEFORE_LABEL = "Original"
AFTER_LABEL = "Restored"


def _font_candidates() -> list[Path]:
    if os.name == "nt":
        fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        return [fonts / name for name in ("arial.ttf", "segoeui.ttf", "calibri.ttf", "tahoma.ttf")]
    if sys.platform == "darwin":
        return [
            Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
            Path("/Library/Fonts/Arial.ttf"),
            Path("/System/Library/Fonts/Helvetica.ttc"),
        ]
    return [
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/TTF/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
        Path("/usr/share/fonts/liberation/LiberationSans-Regular.ttf"),
    ]


def find_font(configured: Path | None = None, candidates: list[Path] | None = None) -> Path | None:
    """The font file for the labels, or None.

    An explicit font always needs a file: FFmpeg's built-in font lookup goes
    through fontconfig, which crashes drawtext on Windows when unconfigured.
    """
    if configured is not None:
        if configured.is_file():
            return configured
        log.warning("Preview font %s not found: the labels are left out.", configured)
        return None
    return next((path for path in candidates or _font_candidates() if path.is_file()), None)


def even(value: float) -> int:
    return max(2, int(round(value / 2)) * 2)


def display_width(fmt: StreamFormat) -> int:
    """Frame width with square pixels at the same height."""
    return even(fmt.width * fmt.sar)


@dataclass
class Preview:
    before: list[Filter]  # source video -> [vbefore]
    after: list[Filter]  # appended to the restored chain -> [vafter]
    stack: list[Filter]  # [vbefore][vafter] -> [vout]
    restored: StreamFormat  # what the restored side looked like before stacking
    fmt: StreamFormat  # the side-by-side picture
    labels: bool
    required_filters: set[str] = field(default_factory=set)
    still_at: float | None = None  # --still: the chosen time, seconds into the input

    def describe(self) -> str:
        labels = "" if self.labels else ", no labels (no font found)"
        what = "original | restored side by side"
        if self.still_at is not None:
            what = f"one frame at {_clock(self.still_at)}, {what}, PNG"
        return f"{what}, {self.fmt.width}x{self.fmt.height}{labels}"


def _clock(seconds: float) -> str:
    minutes, rest = divmod(seconds, 60)
    hours, minutes = divmod(int(minutes), 60)
    sec = f"{rest:05.2f}".rstrip("0").rstrip(".").zfill(2)
    return f"{hours}:{minutes:02d}:{sec}" if hours else f"{minutes}:{sec}"


def _label(text: str, font: Path, height: int) -> Filter:
    size = max(12, height // 20)
    return Filter(
        "drawtext",
        fontfile=font,
        text=text,
        fontsize=size,
        fontcolor="white",
        box=1,
        boxcolor="black@0.55",
        boxborderw=max(2, size // 4),
        x=size // 2,
        y=size // 2,
    )


def build_preview(
    config: PreviewConfig,
    source: StreamFormat,
    restored: StreamFormat,
    pix_fmt: str,
    pre_filters: list[Filter] | None = None,
    font: Path | None = None,
) -> Preview:
    """Filters for the two sides and the stacking.

    source is the input as probed, restored what the normal chain outputs,
    pix_fmt the encoder's pixel format, pre_filters what runs on the source
    before all stages (e.g. VFR -> CFR), font the label font or None.
    """
    height = restored.height
    after_width = display_width(restored)
    before_width = even(source.width * source.sar * height / source.height)

    before: list[Filter] = list(pre_filters or [])
    if source.interlaced:
        before.append(Filter("bwdif", mode="send_frame", deint="all"))
    speed = Fraction(restored.speed)
    if speed == 1:
        before.append(Filter("setpts", "PTS-STARTPTS"))
    else:
        # Retime frame by frame like the timing stage does. Scaling the PTS
        # instead would round them to the source time base, and the fps
        # filter would then pick a neighbouring frame now and then.
        before += [Filter("settb", 1 / (source.fps * speed)), Filter("setpts", "N")]
    before += [
        Filter("fps", restored.fps),
        Filter(
            "scale",
            w=before_width,
            h=height,
            in_color_matrix=source.color_matrix,
            out_color_matrix=restored.color_matrix,
            flags="bicubic",
        ),
        Filter("setsar", 1),
        Filter("format", pix_fmt),
    ]

    after: list[Filter] = []
    if restored.interlaced:  # deinterlacing turned off: show it as a player would
        after.append(Filter("bwdif", mode="send_frame", deint="all"))
    after.append(Filter("setpts", "PTS-STARTPTS"))
    if after_width != restored.width:
        after.append(Filter("scale", w=after_width, h=height, flags="bicubic"))
    after += [Filter("setsar", 1), Filter("format", pix_fmt)]

    labels = font is not None
    if labels:
        before.append(_label(BEFORE_LABEL, font, height))
        after.append(_label(AFTER_LABEL, font, height))

    width = before_width + after_width
    matrix = restored.color_matrix
    stack = [Filter("hstack", inputs=2, shortest=1)]
    if width > config.max_width:
        factor = config.max_width / width
        width, height = even(width * factor), even(height * factor)
        new_matrix = matrix_for_height(height)
        stack.append(
            Filter(
                "scale",
                w=width,
                h=height,
                in_color_matrix=matrix if new_matrix != matrix else None,
                out_color_matrix=new_matrix if new_matrix != matrix else None,
                flags="bicubic",
            )
        )
        matrix = new_matrix

    fmt = restored.evolve(
        width=width,
        height=height,
        sar=Fraction(1),
        pix_fmt=pix_fmt,
        interlaced=False,
        field_order=FieldOrder.PROGRESSIVE,
        color_matrix=matrix,
    )
    required = {f.name for f in before + after + stack}
    return Preview(before, after, stack, restored, fmt, labels, required)


# --------------------------------------------------------------------------- still frame
#
# --still renders the same side-by-side picture for one moment and saves it as
# a PNG. Filters that look at neighbouring frames (temporal denoise, auto
# levels, interpolation, stabilization) need some frames before the chosen one
# to settle, so a short stretch before it is rendered and only the frame at
# the chosen time is kept.

STILL_LEAD = 2.0  # seconds rendered before the chosen frame
STILL_TAIL = 0.5  # and after it: interpolation needs the next frame
STILL_SUFFIXES = {".png"}


@dataclass(frozen=True)
class StillWindow:
    start: float  # where the render starts, seconds into the input
    duration: float  # how long it is
    offset: float  # the chosen frame, seconds after start (input time)


def still_window(at: float, total: float | None = None) -> StillWindow:
    start = max(0.0, at - STILL_LEAD)
    end = at + STILL_TAIL if total is None else min(at + STILL_TAIL, total)
    return StillWindow(start, max(end - start, 0.05), at - start)


def still_filters(offset: float, fps: Fraction, matrix: str) -> list[Filter]:
    """Keep the first frame at offset (output time) and turn it into RGB for the PNG."""
    # Half a frame early, so rounding never skips the frame that is exactly there.
    begin = max(0.0, offset - 0.5 / float(fps))
    return [
        Filter("trim", start=round(begin, 6)),
        Filter("setpts", "PTS-STARTPTS"),
        Filter("scale", in_color_matrix=matrix, flags="bicubic+full_chroma_int+accurate_rnd"),
        Filter("format", "rgb24"),
    ]


STILL_OUTPUT_ARGS = ["-frames:v", "1", "-update", "1", "-c:v", "png", "-an"]


def check_still_output(output: Path) -> None:
    from vrestore.errors import ConfigError

    if output.suffix.lower() not in STILL_SUFFIXES:
        raise ConfigError(f"A still frame is saved as a PNG image: use a .png output, not '{output.suffix or '(none)'}'.")
