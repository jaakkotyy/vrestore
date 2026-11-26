"""Local contrast ("clarity") at the final picture size, before sharpening."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from vrestore.config import ClarityConfig, Strength
from vrestore.ffmpeg.filters import Filter
from vrestore.media import StreamFormat
from vrestore.stages.base import Stage

if TYPE_CHECKING:
    from vrestore.context import Context

# A wide unsharp mask on the luma: it lifts contrast between neighbouring
# areas (a face against a wall) rather than fine edges, which sharpen handles.
# Tested on a Video8 capture at 628x472: 0.25 is barely visible, 0.4-0.6 gives
# the punchy look, 0.9 draws dark halos around bright clothes.
AMOUNTS = {Strength.LIGHT: 0.3, Strength.MEDIUM: 0.45, Strength.STRONG: 0.6}
# unsharp allows at most 13x13 for a square kernel. Its blur is not a box: the
# effect fades out about 4 pixels from an edge (measured), wider than cas's
# 1 pixel, so clarity works on shapes and sharpen on fine edges. SD gets the
# full 13x13 (~1/36 of the height), smaller pictures a smaller kernel; in HD it
# stays at 13, so the effect is finer there. A truly wide radius would need a
# blur-and-blend graph (stages are single chains) or fftfilt, whose frequency
# scale changed with the picture width in tests, so neither is used.
MAX_KERNEL = 13
MIN_KERNEL = 5


def kernel_size(height: int) -> int:
    size = round(height / 36)
    size = size if size % 2 else size + 1
    return max(MIN_KERNEL, min(MAX_KERNEL, size))


class ClarityStage(Stage):
    name = "clarity"
    config: ClarityConfig

    def options(self, fmt: StreamFormat) -> dict[str, Any]:
        size = kernel_size(fmt.height)
        return {
            "luma_msize_x": size,
            "luma_msize_y": size,
            "luma_amount": AMOUNTS[self.config.strength],
            "chroma_msize_x": 5,
            "chroma_msize_y": 5,
            "chroma_amount": 0.0,
            **self.config.params,
        }

    def build_filters(self, ctx: Context, fmt: StreamFormat) -> list[Filter]:
        return [Filter("unsharp", **self.options(fmt))]

    def describe(self, ctx: Context, fmt: StreamFormat) -> str:
        o = self.options(fmt)
        custom = " (custom params)" if self.config.params else ""
        return (f"local contrast {self.config.strength.value}, {o['luma_msize_x']}x{o['luma_msize_y']} "
                f"amount {o['luma_amount']:g}{custom}, brightness only")
