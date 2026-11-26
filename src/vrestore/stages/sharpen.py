"""Sharpening at the final picture size (after interpolation and upscaling)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from vrestore.config import SharpenConfig, SharpenMethod, Strength
from vrestore.ffmpeg.filters import Filter
from vrestore.media import StreamFormat
from vrestore.stages.base import Stage

if TYPE_CHECKING:
    from vrestore.context import Context

# Both filters touch only the luma plane: tape chroma is soft and noisy, and
# sharpening it adds color speckle without adding visible detail.
#
# cas (AMD's contrast-adaptive sharpening) sharpens edges more than flat areas,
# so leftover noise is amplified less than with unsharp. Its strength rises
# steeply near the top and breaks into a pattern of artifacts at 1.0 (tested on
# a Video8 capture: 0.95 still clean, 1.0 unusable), so "strong" stays at 0.9.
CAS_LEVELS: dict[Strength, dict[str, Any]] = {
    Strength.LIGHT: {"strength": 0.6, "planes": 1},
    Strength.MEDIUM: {"strength": 0.8, "planes": 1},
    Strength.STRONG: {"strength": 0.9, "planes": 1},
}
CAS_MAX = 0.95
# unsharp: matrix size (odd, 3-23) and amount for luma; chroma amount 0.
UNSHARP_LEVELS: dict[Strength, dict[str, Any]] = {
    Strength.LIGHT: {"luma_msize_x": 5, "luma_msize_y": 5, "luma_amount": 0.6},
    Strength.MEDIUM: {"luma_msize_x": 7, "luma_msize_y": 7, "luma_amount": 1.0},
    Strength.STRONG: {"luma_msize_x": 7, "luma_msize_y": 7, "luma_amount": 1.4},
}
UNSHARP_CHROMA_OFF = {"chroma_msize_x": 5, "chroma_msize_y": 5, "chroma_amount": 0.0}


class SharpenStage(Stage):
    name = "sharpen"
    config: SharpenConfig

    def options(self) -> dict[str, Any]:
        if self.config.method is SharpenMethod.CAS:
            return {**CAS_LEVELS[self.config.strength], **self.config.params}
        return {**UNSHARP_LEVELS[self.config.strength], **UNSHARP_CHROMA_OFF, **self.config.params}

    def build_filters(self, ctx: Context, fmt: StreamFormat) -> list[Filter]:
        return [Filter(self.config.method.value, **self.options())]

    def describe(self, ctx: Context, fmt: StreamFormat) -> str:
        opts = self.options()
        if self.config.method is SharpenMethod.CAS:
            text = f"cas (contrast-adaptive) {self.config.strength.value}, strength {opts['strength']:g}"
            if opts["strength"] > CAS_MAX:
                text += " - above 0.95 cas breaks into artifacts"
        else:
            text = (f"unsharp {self.config.strength.value}, "
                    f"{opts['luma_msize_x']}x{opts['luma_msize_y']} amount {opts['luma_amount']:g}")
        return text + (" (custom params)" if self.config.params else "") + ", brightness only"
