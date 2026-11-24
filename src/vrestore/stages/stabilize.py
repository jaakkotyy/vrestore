"""Two-pass stabilization with vid.stab.

Pass 1 (analyze) runs vidstabdetect over exactly the frames this stage will
see: same input range, same upstream filters (deinterlace, speed fix, crop,
deflicker). It writes a transforms file into the job's work directory.
Pass 2 is vidstabtransform inside the main filtergraph.

The transforms file is named by a hash of everything that affects it, so an
interrupted or repeated run reuses it instead of analyzing again.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from vrestore.config import StabilizeConfig
from vrestore.errors import VRestoreError
from vrestore.ffmpeg.command import Command, FFmpegCommand
from vrestore.ffmpeg.filters import Filter, render_chain
from vrestore.media import StreamFormat
from vrestore.stages.base import Stage

if TYPE_CHECKING:
    from vrestore.context import Context

PLACEHOLDER = Path("stabilize.trf")  # used only when analyze() has not run (unit tests)
OPTZOOM = {0: "no zoom", 1: "static zoom", 2: "adaptive zoom"}


class StabilizeStage(Stage):
    name = "stabilize"
    config: StabilizeConfig

    def __init__(self, config: StabilizeConfig):
        super().__init__(config)
        self.transforms: Path | None = None
        self.reused = False

    def required_filters(self) -> set[str]:
        return {"vidstabdetect", "vidstabtransform"}

    # ------------------------------------------------------------------ pass 1

    def detect_filter(self, result: Path) -> Filter:
        c = self.config
        return Filter(
            "vidstabdetect",
            result=result,
            shakiness=c.shakiness,
            accuracy=c.accuracy,
            stepsize=c.stepsize,
            mincontrast=c.mincontrast,
            tripod=1 if c.tripod else None,  # reference frame for tripod mode
        )

    def detect_command(self, ctx: Context, fmt: StreamFormat, upstream: list[Filter], result: Path) -> Command:
        cmd = FFmpegCommand(ctx.ffmpeg_path)
        src = cmd.add_input(ctx.media.path, start=ctx.start, duration=ctx.duration)
        cmd.add_chain([f"{src}:v:0"], [*upstream, self.detect_filter(result)], ["vdetect"])
        cmd.map("[vdetect]")
        cmd.output_options("-an", "-sn", "-f", "null")
        duration = ctx.processed_duration
        if duration is not None:
            duration /= float(fmt.speed)
        return cmd.build("-", description="Stabilize: analyze motion", duration=duration)

    def analyze(self, ctx: Context, fmt: StreamFormat, upstream: list[Filter]) -> None:
        c = self.config
        key = ctx.cache_key(
            "vidstabdetect", render_chain(upstream), c.shakiness, c.accuracy, c.stepsize, c.mincontrast, c.tripod
        )
        transforms = ctx.ensure_workdir() / f"stabilize-{key}.trf"
        self.transforms = transforms
        if transforms.is_file():
            self.reused = True
            ctx.log.info("Reusing motion analysis from an earlier run (%s)", transforms.name)
            return
        partial = transforms.with_name(transforms.name + ".part")
        ctx.runner.run(self.detect_command(ctx, fmt, upstream, partial))
        if ctx.dry_run:
            return
        if not partial.is_file():
            raise VRestoreError(f"vidstabdetect did not write its transforms file ({partial}).")
        os.replace(partial, transforms)

    # ------------------------------------------------------------------ pass 2

    def build_filters(self, ctx: Context, fmt: StreamFormat) -> list[Filter]:
        c = self.config
        filters = [
            Filter(
                "vidstabtransform",
                input=self.transforms or PLACEHOLDER,
                smoothing=c.smoothing,
                optzoom=c.optzoom,
                zoom=c.zoom,
                crop=c.border,
                interpol=c.interpol,
                tripod=1 if c.tripod else None,
            )
        ]
        if c.sharpen:
            # The values vid.stab's documentation suggests to offset interpolation softness.
            filters.append(
                Filter(
                    "unsharp",
                    luma_msize_x=5,
                    luma_msize_y=5,
                    luma_amount=0.8,
                    chroma_msize_x=3,
                    chroma_msize_y=3,
                    chroma_amount=0.4,
                )
            )
        return filters

    def describe(self, ctx: Context, fmt: StreamFormat) -> str:
        c = self.config
        mode = "tripod (locked to first frame)" if c.tripod else f"smoothing {c.smoothing}"
        parts = [f"vid.stab, {mode}, {OPTZOOM[c.optzoom]}"]
        if c.zoom:
            parts.append(f"zoom {c.zoom:+g}%")
        if self.reused:
            parts.append("reusing earlier analysis")
        return ", ".join(parts)
