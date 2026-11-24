"""Cropping black borders, overscan and VHS head-switching noise."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import reduce
from pathlib import Path
from typing import TYPE_CHECKING

from vrestore.config import CropConfig, CropFill
from vrestore.errors import ConfigError
from vrestore.ffmpeg.command import Command, format_time
from vrestore.ffmpeg.filters import Filter, render_chain
from vrestore.media import StreamFormat
from vrestore.probe import sample_positions
from vrestore.stages.base import Stage

if TYPE_CHECKING:
    import logging

    from vrestore.context import Context

MIN_SIZE = 16


@dataclass(frozen=True)
class Box:
    w: int
    h: int
    x: int = 0
    y: int = 0

    @property
    def x2(self) -> int:
        return self.x + self.w

    @property
    def y2(self) -> int:
        return self.y + self.h

    @classmethod
    def parse(cls, text: str) -> Box:
        w, h, x, y = (int(v) for v in text.split(":"))
        return cls(w, h, x, y)

    @classmethod
    def from_edges(cls, x: int, y: int, x2: int, y2: int) -> Box:
        return cls(x2 - x, y2 - y, x, y)

    def union(self, other: Box) -> Box:
        return Box.from_edges(min(self.x, other.x), min(self.y, other.y), max(self.x2, other.x2), max(self.y2, other.y2))

    def __str__(self) -> str:
        return f"{self.w}x{self.h}+{self.x}+{self.y}"


_CROPDETECT = re.compile(r"crop=(\d+):(\d+):(\d+):(\d+)")


def parse_cropdetect(stderr: str) -> Box | None:
    """cropdetect logs a running result per frame; with reset=0 the last one
    covers the largest picture area seen in the whole sample."""
    matches = _CROPDETECT.findall(stderr)
    if not matches:
        return None
    w, h, x, y = (int(v) for v in matches[-1])
    return Box(w, h, x, y)


def horizontal_alignment(pix_fmt: str | None) -> int:
    # 4:1:1 (NTSC DV) stores one chroma sample per 4 pixels; everything else needs even values.
    return 4 if pix_fmt and "411" in pix_fmt else 2


def align_inward(box: Box, mod_x: int, mod_y: int = 2) -> Box:
    """Shrink the box so all edges sit on chroma boundaries (never grow into the border)."""
    x = -(-box.x // mod_x) * mod_x
    y = -(-box.y // mod_y) * mod_y
    x2 = box.x2 // mod_x * mod_x
    y2 = box.y2 // mod_y * mod_y
    return Box.from_edges(x, y, x2, y2)


def resolve_crop(
    width: int,
    height: int,
    detected: Box | None,
    cfg: CropConfig,
    pix_fmt: str | None,
    log: logging.Logger | None = None,
) -> Box:
    full = Box(width, height)
    if cfg.box:
        box = Box.parse(cfg.box)
        if box.x2 > width or box.y2 > height:
            raise ConfigError(f"crop.box {cfg.box} does not fit in the {width}x{height} frame.")
    else:
        box = full
        if detected is not None:
            too_much = detected.w < width * (1 - cfg.max_crop) or detected.h < height * (1 - cfg.max_crop)
            if too_much:
                if log:
                    log.warning(
                        "Ignoring detected borders %s: they would remove more than %d%% of the frame "
                        "(very dark footage?). Set crop.box or crop edges manually if needed.",
                        detected,
                        round(cfg.max_crop * 100),
                    )
            else:
                box = detected
        box = Box.from_edges(box.x + cfg.left, box.y + cfg.top, box.x2 - cfg.right, box.y2 - cfg.bottom)
    box = align_inward(box, horizontal_alignment(pix_fmt))
    if box.w < MIN_SIZE or box.h < MIN_SIZE:
        raise ConfigError(f"Cropping leaves only {box.w}x{box.h} pixels; check the crop settings.")
    return box


def cropdetect_command(
    ffmpeg: str | Path, path: Path, position: float, frames: int, upstream: list[Filter], limit: int
) -> Command:
    chain = [*upstream, Filter("cropdetect", limit=limit, round=2, reset=0)]
    args = [str(ffmpeg), "-hide_banner", "-nostdin", "-nostats"]
    if position > 0:
        args += ["-ss", format_time(position)]
    args += ["-i", str(path), "-map", "0:v:0", "-vf", render_chain(chain), "-frames:v", str(frames)]
    args += ["-an", "-sn", "-f", "null", "-"]
    return Command(args=args, description="Detect borders", progress=False)


class CropStage(Stage):
    name = "crop"
    config: CropConfig

    def __init__(self, config: CropConfig):
        super().__init__(config)
        self.detected: Box | None = None
        self.box: Box | None = None

    @property
    def detects(self) -> bool:
        return self.config.auto and not self.config.box

    def required_filters(self) -> set[str]:
        return {"cropdetect"} if self.detects else set()

    def analyze(self, ctx: Context, fmt: StreamFormat, upstream: list[Filter]) -> None:
        if self.detects:
            cfg = self.config
            positions = sample_positions(ctx.media.duration, fmt.fps, cfg.samples, cfg.frames)
            frames = cfg.frames if len(positions) > 1 else cfg.frames * cfg.samples
            boxes: list[Box] = []
            with ctx.reporter.task("Detect borders", total=len(positions)) as update:
                for done, position in enumerate(positions, start=1):
                    cmd = cropdetect_command(ctx.ffmpeg_path, ctx.media.path, position, frames, upstream, cfg.limit)
                    found = parse_cropdetect(ctx.runner.capture(cmd).stderr)
                    if found is not None:
                        boxes.append(found)
                    update(done)
            self.detected = reduce(Box.union, boxes) if boxes else None
            ctx.log.info("Detected picture area: %s", self.detected or "no borders found")
        self.box = resolve_crop(fmt.width, fmt.height, self.detected, self.config, fmt.pix_fmt, ctx.log)

    def crop_box(self, fmt: StreamFormat) -> Box:
        if self.box is None:  # analyze() not run (e.g. unit tests): manual settings only
            self.box = resolve_crop(fmt.width, fmt.height, self.detected, self.config, fmt.pix_fmt)
        return self.box

    def build_filters(self, ctx: Context, fmt: StreamFormat) -> list[Filter]:
        box = self.crop_box(fmt)
        if box == Box(fmt.width, fmt.height):
            return []
        filters = [Filter("crop", w=box.w, h=box.h, x=box.x, y=box.y, exact=1)]
        if self.config.fill is CropFill.PAD:
            filters.append(Filter("pad", width=fmt.width, height=fmt.height, x=box.x, y=box.y, color="black"))
        elif self.config.fill is CropFill.SCALE:
            # scale keeps the display aspect by changing SAR; setsar restores the
            # original pixel shape so the picture really fills the frame.
            filters += [Filter("scale", w=fmt.width, h=fmt.height, flags="lanczos"), Filter("setsar", fmt.sar)]
        return filters

    def output_format(self, ctx: Context, fmt: StreamFormat) -> StreamFormat:
        if self.config.fill is not CropFill.NONE:
            return fmt
        box = self.crop_box(fmt)
        return fmt.evolve(width=box.w, height=box.h)

    def describe(self, ctx: Context, fmt: StreamFormat) -> str:
        box = self.crop_box(fmt)
        if box == Box(fmt.width, fmt.height):
            return "nothing to crop"
        source = "manual box" if self.config.box else ("auto + edges" if self.detects else "edges")
        fill = "" if self.config.fill is CropFill.NONE else f", {self.config.fill.value} back to {fmt.width}x{fmt.height}"
        return f"{box} ({source}){fill}"
