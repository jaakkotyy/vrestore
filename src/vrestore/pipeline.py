"""Turning the configured stages into FFmpeg commands, and running them.

Planning walks the stages in order, threading a StreamFormat through them.
Consecutive FILTER stages are fused into one filtergraph. EXTERNAL stages
(added later: upscale, RIFE interpolation) will split the run into segments
with lossless intermediates between them.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from vrestore.context import Context
from vrestore.ffmpeg.command import Command, FFmpegCommand
from vrestore.ffmpeg.filters import Filter
from vrestore.media import StreamFormat
from vrestore.stages import Encoder, Stage, StageKind, build_stages
from vrestore.stages.encode import check_container


@dataclass
class PlannedStage:
    stage: Stage
    fmt_in: StreamFormat
    fmt_out: StreamFormat
    video_filters: list[Filter]
    audio_filters: list[Filter]
    summary: str

    @property
    def name(self) -> str:
        return self.stage.name


@dataclass
class Plan:
    output: Path
    partial: Path
    input_format: StreamFormat
    output_format: StreamFormat
    stages: list[PlannedStage]
    encoder: Encoder
    pre_filters: list[Filter] = field(default_factory=list)  # e.g. VFR -> CFR, applied before all stages
    commands: list[Command] = field(default_factory=list)
    required_filters: set[str] = field(default_factory=set)
    required_encoders: set[str] = field(default_factory=set)

    @property
    def has_audio(self) -> bool:
        return any(p.name == "audio" for p in self.stages)

    @property
    def video_filters(self) -> list[Filter]:
        return self.pre_filters + [f for p in self.stages for f in p.video_filters]

    @property
    def audio_filters(self) -> list[Filter]:
        return [f for p in self.stages for f in p.audio_filters]


def partial_path(output: Path) -> Path:
    """FFmpeg writes here first; the file is renamed only once encoding succeeded."""
    return output.with_name(f"{output.stem}.partial{output.suffix}")


def build_plan(ctx: Context, output: Path, stages: list[Stage] | None = None) -> Plan:
    check_container(output)
    fmt = StreamFormat.from_media(ctx.media)
    input_format = fmt
    pre: list[Filter] = []
    if ctx.media.video.is_vfr:
        ctx.log.info("Variable frame rate input: converting to a constant %s fps first", float(fmt.fps))
        pre.append(Filter("fps", fmt.fps))

    planned: list[PlannedStage] = []
    upstream: list[Filter] = list(pre)
    for stage in stages if stages is not None else build_stages(ctx.config):
        if not stage.is_enabled(ctx, fmt):
            ctx.log.debug("Stage %s skipped", stage.name)
            continue
        if stage.kind is StageKind.EXTERNAL:
            raise NotImplementedError(f"external stage '{stage.name}' is not supported yet")
        if ctx.tools is not None:
            ctx.tools.require(filters=stage.required_filters())
        stage.analyze(ctx, fmt, upstream)
        video = stage.build_filters(ctx, fmt)
        audio = stage.build_audio_filters(ctx, fmt)
        out = stage.output_format(ctx, fmt)
        planned.append(PlannedStage(stage, fmt, out, video, audio, stage.describe(ctx, fmt)))
        upstream += video
        fmt = out

    plan = Plan(
        output=output,
        partial=partial_path(output),
        input_format=input_format,
        output_format=fmt,
        stages=planned,
        encoder=Encoder(ctx.config.encode),
        pre_filters=pre,
    )
    plan.commands = [final_command(ctx, plan)]
    plan.required_filters = {f.name for f in plan.video_filters + plan.audio_filters}
    for p in planned:
        plan.required_filters |= p.stage.required_filters()
    plan.required_encoders = plan.encoder.required_encoders(plan.has_audio)
    return plan


def final_command(ctx: Context, plan: Plan) -> Command:
    cmd = FFmpegCommand(ctx.ffmpeg_path)
    src = cmd.add_input(ctx.media.path, start=ctx.start, duration=ctx.duration)

    video = plan.video_filters
    if video:
        cmd.add_chain([f"{src}:v:0"], video, ["vout"])
        cmd.map("[vout]")
    else:
        cmd.map(f"{src}:v:0")

    if plan.has_audio:
        audio = plan.audio_filters
        if audio:
            cmd.add_chain([f"{src}:a:0"], audio, ["aout"])
            cmd.map("[aout]")
        else:
            cmd.map(f"{src}:a:0")

    cmd.output_options(*plan.encoder.output_args(plan.output_format, plan.output, plan.has_audio))
    cmd.output_options("-map_metadata", str(src))  # keep creation date and other tags

    duration = ctx.processed_duration
    if duration is not None:
        duration = duration / float(plan.output_format.speed)
    names = [p.name for p in plan.stages if p.name != "audio"] + ["encode"]
    return cmd.build(plan.partial, description=f"Render ({' + '.join(names)})", duration=duration)


def check_capabilities(ctx: Context, plan: Plan) -> None:
    if ctx.tools is not None:
        ctx.tools.require(filters=plan.required_filters, encoders=plan.required_encoders)


def execute(ctx: Context, plan: Plan) -> None:
    check_capabilities(ctx, plan)
    if ctx.dry_run:
        for command in plan.commands:
            ctx.runner.run(command)
        return
    plan.partial.parent.mkdir(parents=True, exist_ok=True)
    try:
        for command in plan.commands:
            ctx.runner.run(command)
        os.replace(plan.partial, plan.output)
    except BaseException:
        # Keep the work directory: analysis results are reused on the next run.
        plan.partial.unlink(missing_ok=True)
        raise
    ctx.cleanup_workdir()
