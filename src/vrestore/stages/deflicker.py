"""Evening out frame-to-frame brightness flicker (film exposure, projector capture)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from vrestore.config import DeflickerConfig
from vrestore.ffmpeg.filters import Filter
from vrestore.media import StreamFormat
from vrestore.stages.base import Stage

if TYPE_CHECKING:
    from vrestore.context import Context

MODE_NAMES = {
    "am": "arithmetic mean",
    "gm": "geometric mean",
    "hm": "harmonic mean",
    "qm": "quadratic mean",
    "cm": "cubic mean",
    "pm": "power mean",
    "median": "median",
}


class DeflickerStage(Stage):
    name = "deflicker"
    config: DeflickerConfig

    def build_filters(self, ctx: Context, fmt: StreamFormat) -> list[Filter]:
        return [Filter("deflicker", size=self.config.size, mode=self.config.mode)]

    def describe(self, ctx: Context, fmt: StreamFormat) -> str:
        return f"{MODE_NAMES[self.config.mode]} over {self.config.size} frames"
