"""Color correction: black/white point, cast removal, auto levels, white balance, eq.

Order matters:
1. manual black/white point   (colorlevels)  - fixes raised "milky" blacks first
2. cast correction            (colorbalance) - removes a known dye shift in the midtones
3. auto levels                (normalize)    - stretches what is left to full range;
                                               per channel it also neutralizes casts
4. white balance              (grayworld / colortemperature)
5. brightness/contrast/gamma/saturation (eq) - taste adjustments last
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from vrestore.config import ColorCast, ColorConfig
from vrestore.ffmpeg.filters import Filter, format_number
from vrestore.media import StreamFormat
from vrestore.stages.base import Stage

if TYPE_CHECKING:
    from vrestore.context import Context

# colorbalance adjustments at cast_strength 1.0, for shadows/midtones/highlights.
# Magenta is too much red+blue, so it is corrected by adding green, and so on.
CAST_CORRECTION: dict[ColorCast, dict[str, float]] = {
    ColorCast.MAGENTA: {"gs": 0.2, "gm": 0.3, "gh": 0.16},
    ColorCast.RED: {"rs": -0.2, "rm": -0.3, "rh": -0.16},
    ColorCast.GREEN: {"gs": -0.2, "gm": -0.3, "gh": -0.16},
    ColorCast.BLUE: {"bs": -0.2, "bm": -0.3, "bh": -0.16},
}

EQ_DEFAULTS = {"brightness": 0.0, "contrast": 1.0, "gamma": 1.0, "saturation": 1.0}


class ColorStage(Stage):
    name = "color"
    config: ColorConfig

    def build_filters(self, ctx: Context, fmt: StreamFormat) -> list[Filter]:
        c = self.config
        filters: list[Filter] = []

        if c.black_point > 0 or c.white_point < 1:
            points = {}
            for channel in "rgb":
                if c.black_point > 0:
                    points[f"{channel}imin"] = c.black_point
                if c.white_point < 1:
                    points[f"{channel}imax"] = c.white_point
            filters.append(Filter("colorlevels", **points))

        if c.cast is not ColorCast.NONE and c.cast_strength > 0:
            shift = {k: round(v * c.cast_strength, 4) for k, v in CAST_CORRECTION[c.cast].items()}
            filters.append(Filter("colorbalance", **shift, pl=1))

        if c.auto_levels and c.levels_strength > 0:
            filters.append(
                Filter(
                    "normalize",
                    smoothing=c.levels_smoothing,
                    independence=c.levels_independence,
                    strength=c.levels_strength,
                )
            )

        if c.white_balance == "grayworld":
            filters.append(Filter("grayworld"))
        elif not isinstance(c.white_balance, str):
            filters.append(Filter("colortemperature", temperature=c.white_balance, pl=1))

        eq = {k: getattr(c, k) for k, default in EQ_DEFAULTS.items() if getattr(c, k) != default}
        if eq:
            filters.append(Filter("eq", **eq))
        return filters

    def describe(self, ctx: Context, fmt: StreamFormat) -> str:
        c = self.config
        parts = []
        if c.black_point > 0 or c.white_point < 1:
            parts.append(f"levels {format_number(c.black_point)}-{format_number(c.white_point)}")
        if c.cast is not ColorCast.NONE and c.cast_strength > 0:
            parts.append(f"remove {c.cast.value} cast ({format_number(c.cast_strength)})")
        if c.auto_levels and c.levels_strength > 0:
            mode = "per channel" if c.levels_independence >= 0.5 else "linked"
            parts.append(f"auto levels {mode} ({format_number(c.levels_strength)})")
        if c.white_balance == "grayworld":
            parts.append("auto white balance")
        elif not isinstance(c.white_balance, str):
            parts.append(f"tint {format_number(c.white_balance)} K")
        parts += [f"{k} {format_number(getattr(c, k))}" for k, d in EQ_DEFAULTS.items() if getattr(c, k) != d]
        return ", ".join(parts) or "no changes"
