"""Spatio-temporal denoising, applied before any upscaling."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from vrestore.config import DenoiseConfig, DenoiseMethod, Strength
from vrestore.ffmpeg.filters import Filter
from vrestore.media import StreamFormat
from vrestore.stages.base import Stage

if TYPE_CHECKING:
    from vrestore.context import Context

# hqdn3d: spatial and temporal strength for luma and chroma. Tape footage has
# much more chroma noise than luma noise, so chroma gets ~1.5x. High temporal
# values cause ghosting on motion, which is why "strong" stops at 9 for luma.
HQDN3D_LEVELS: dict[Strength, dict[str, Any]] = {
    Strength.LIGHT: {"luma_spatial": 2, "chroma_spatial": 3, "luma_tmp": 3, "chroma_tmp": 4.5},
    Strength.MEDIUM: {"luma_spatial": 4, "chroma_spatial": 6, "luma_tmp": 6, "chroma_tmp": 9},
    Strength.STRONG: {"luma_spatial": 6, "chroma_spatial": 9, "luma_tmp": 9, "chroma_tmp": 13.5},
}

# nlmeans: s = strength, p = patch size, r = research window (both odd).
# Larger r finds more similar patches but costs time quadratically.
NLMEANS_LEVELS: dict[Strength, dict[str, Any]] = {
    Strength.LIGHT: {"s": 2.0, "p": 7, "r": 9},
    Strength.MEDIUM: {"s": 3.5, "p": 7, "r": 15},
    Strength.STRONG: {"s": 5.0, "p": 7, "r": 15},
}


class DenoiseStage(Stage):
    name = "denoise"
    config: DenoiseConfig

    def options(self) -> dict[str, Any]:
        table = HQDN3D_LEVELS if self.config.method is DenoiseMethod.HQDN3D else NLMEANS_LEVELS
        return {**table[self.config.strength], **self.config.params}

    def build_filters(self, ctx: Context, fmt: StreamFormat) -> list[Filter]:
        return [Filter(self.config.method.value, **self.options())]

    def describe(self, ctx: Context, fmt: StreamFormat) -> str:
        custom = " (custom params)" if self.config.params else ""
        return f"{self.config.method.value}, {self.config.strength.value}{custom}"
