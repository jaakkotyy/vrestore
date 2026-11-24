"""Deinterlacing tape footage with bwdif."""

from __future__ import annotations

from typing import TYPE_CHECKING

from vrestore.config import DeinterlaceConfig, DeinterlaceMode, ParitySetting
from vrestore.ffmpeg.filters import Filter
from vrestore.media import FieldOrder, StreamFormat, format_fps
from vrestore.stages.base import Stage

if TYPE_CHECKING:
    from vrestore.context import Context


class DeinterlaceStage(Stage):
    name = "deinterlace"
    config: DeinterlaceConfig

    def is_enabled(self, ctx: Context, fmt: StreamFormat) -> bool:
        return self.config.enabled and (self.config.force or fmt.interlaced)

    def parity(self, fmt: StreamFormat) -> str:
        if self.config.parity is not ParitySetting.AUTO:
            return self.config.parity.value
        if fmt.field_order.is_interlaced:
            return fmt.field_order.value
        return "auto"  # let bwdif read the per-frame flags

    def build_filters(self, ctx: Context, fmt: StreamFormat) -> list[Filter]:
        return [Filter("bwdif", mode=self.config.mode, parity=self.parity(fmt), deint=self.config.deint)]

    def output_format(self, ctx: Context, fmt: StreamFormat) -> StreamFormat:
        fps = fmt.fps * 2 if self.config.mode is DeinterlaceMode.SEND_FIELD else fmt.fps
        return fmt.evolve(fps=fps, interlaced=False, field_order=FieldOrder.PROGRESSIVE)

    def describe(self, ctx: Context, fmt: StreamFormat) -> str:
        out = self.output_format(ctx, fmt)
        rate = "double rate" if self.config.mode is DeinterlaceMode.SEND_FIELD else "single rate"
        return f"bwdif, {rate}, field order {self.parity(fmt)} -> {format_fps(out.fps)} fps"
