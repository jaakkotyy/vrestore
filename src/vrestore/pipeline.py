"""Turning the configured stages into FFmpeg commands, and running them.

Planning walks the stages in order, threading a StreamFormat through them.
Consecutive FILTER stages are fused into one filtergraph. An EXTERNAL stage
(Real-ESRGAN; later RIFE) splits the run into segments: it becomes a job that
reads the source through the filters before it, and the stages after it read
the job's output instead. Audio is always taken from the source in the final
pass, so it never goes through the intermediates.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from vrestore.context import Context
from vrestore.ffmpeg.command import Command, FFmpegCommand
from vrestore.ffmpeg.filters import Filter
from vrestore.media import StreamFormat
from vrestore.preview import STILL_OUTPUT_ARGS, Preview, build_preview, check_still_output, find_font, still_filters
from vrestore.stages import Encoder, Job, Stage, StageKind, VideoSource, build_stages
from vrestore.stages.denoise import add_vulkan_device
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
    video_source: VideoSource | None = None  # what the final pass reads video from
    final_filters: list[Filter] = field(default_factory=list)  # video filters of the final pass
    jobs: list[Job] = field(default_factory=list)  # EXTERNAL stage work, run before the commands
    preview: Preview | None = None  # --preview: output_format is then the side-by-side picture
    commands: list[Command] = field(default_factory=list)
    required_filters: set[str] = field(default_factory=set)
    required_encoders: set[str] = field(default_factory=set)

    @property
    def has_audio(self) -> bool:
        return any(p.name == "audio" for p in self.stages)

    @property
    def video_filters(self) -> list[Filter]:
        """Video filters of the final FFmpeg pass."""
        return self.final_filters

    @property
    def audio_filters(self) -> list[Filter]:
        return [f for p in self.stages for f in p.audio_filters]


def partial_path(output: Path) -> Path:
    """FFmpeg writes here first; the file is renamed only once encoding succeeded."""
    return output.with_name(f"{output.stem}.partial{output.suffix}")


def build_plan(ctx: Context, output: Path, stages: list[Stage] | None = None) -> Plan:
    if ctx.still_offset is not None:
        check_still_output(output)
    else:
        check_container(output)
    fmt = StreamFormat.from_media(ctx.media)
    input_format = fmt
    pre: list[Filter] = []
    if ctx.media.video.is_vfr:
        ctx.log.info("Variable frame rate input: converting to a constant %s fps first", float(fmt.fps))
        pre.append(Filter("fps", fmt.fps))

    planned: list[PlannedStage] = []
    jobs: list[Job] = []
    source = VideoSource(ctx.media.path, start=ctx.start, duration=ctx.duration)
    upstream: list[Filter] = list(pre)  # everything since the source file (for analysis passes)
    segment: list[Filter] = list(pre)  # filters since the current source
    for stage in stages if stages is not None else build_stages(ctx.config):
        if not stage.is_enabled(ctx, fmt):
            ctx.log.debug("Stage %s skipped", stage.name)
            continue
        if ctx.tools is not None:
            ctx.tools.require(filters=stage.required_filters())
        if stage.kind is StageKind.EXTERNAL:
            out = stage.output_format(ctx, fmt)
            job, source = stage.external_job(ctx, fmt, source, segment)
            jobs.append(job)
            planned.append(PlannedStage(stage, fmt, out, [], [], stage.describe(ctx, fmt)))
            # Analysis passes of later stages would have to read the job's
            # output; none needs to yet, so all of them stay before EXTERNAL stages.
            segment = []
            fmt = out
            continue
        # Analysis first: what it finds (e.g. the crop box) decides the output format.
        stage.analyze(ctx, fmt, upstream)
        out = stage.output_format(ctx, fmt)
        video = stage.build_filters(ctx, fmt)
        audio = stage.build_audio_filters(ctx, fmt)
        planned.append(PlannedStage(stage, fmt, out, video, audio, stage.describe(ctx, fmt)))
        upstream += video
        segment += video
        fmt = out

    plan = Plan(
        output=output,
        partial=partial_path(output),
        input_format=input_format,
        output_format=fmt,
        stages=planned,
        encoder=Encoder(ctx.config.encode),
        pre_filters=pre,
        video_source=source,
        final_filters=[*([] if source.is_original else source.filters), *segment],
        jobs=jobs,
    )
    if ctx.preview or ctx.still_offset is not None:
        plan.preview = plan_preview(ctx, plan)
        plan.output_format = plan.preview.fmt
        if ctx.still_offset is not None:
            fmt = plan.preview.fmt
            extra = still_filters(ctx.still_offset / float(fmt.speed), fmt.fps, fmt.color_matrix)
            plan.preview.stack += extra
            plan.preview.required_filters |= {f.name for f in extra}
            plan.preview.still_at = (ctx.start or 0.0) + ctx.still_offset
            plan.output_format = fmt.evolve(pix_fmt="rgb24")
    plan.commands = [final_command(ctx, plan)]
    plan.required_filters = {f.name for f in plan.video_filters + plan.audio_filters}
    for p in planned:
        plan.required_filters |= p.stage.required_filters()
    plan.required_encoders = (
        {"png"} if ctx.still_offset is not None else plan.encoder.required_encoders(plan.has_audio)
    )
    if plan.preview is not None:
        plan.required_filters |= plan.preview.required_filters
    for job in jobs:
        plan.required_filters |= job.required_filters()
        plan.required_encoders |= job.required_encoders()
    return plan


def plan_preview(ctx: Context, plan: Plan) -> Preview:
    config = ctx.config.preview
    font = None
    if config.labels:
        if ctx.tools is not None and "drawtext" not in ctx.tools.filters():
            ctx.log.warning("This FFmpeg build has no drawtext filter: the preview is not labelled.")
        else:
            font = find_font(config.font)
            if font is None and config.font is None:
                ctx.log.warning("No font found for the preview labels (set preview.font): leaving them out.")
    return build_preview(
        config,
        plan.input_format,
        plan.output_format,
        plan.encoder.settings().pix_fmt,
        plan.pre_filters,
        font,
    )


def final_command(ctx: Context, plan: Plan) -> Command:
    cmd = FFmpegCommand(ctx.ffmpeg_path)
    source = plan.video_source
    if source is None or source.is_original:
        vsrc = src = cmd.add_input(ctx.media.path, start=ctx.start, duration=ctx.duration)
    else:
        # Video from an EXTERNAL stage's output; audio and metadata from the source.
        vsrc = cmd.add_input(source.path, options=source.input_options)
        src = cmd.add_input(ctx.media.path, start=ctx.start, duration=ctx.duration)

    video = plan.video_filters
    if plan.preview is not None:
        # The source video is read a second time for the original side.
        cmd.add_chain([f"{vsrc}:v:0"], [*video, *plan.preview.after], ["vafter"])
        cmd.add_chain([f"{src}:v:0"], plan.preview.before, ["vbefore"])
        cmd.add_chain(["vbefore", "vafter"], plan.preview.stack, ["vout"])
        cmd.map("[vout]")
    elif video:
        cmd.add_chain([f"{vsrc}:v:0"], video, ["vout"])
        cmd.map("[vout]")
    else:
        cmd.map(f"{vsrc}:v:0")

    still = ctx.still_offset is not None
    if plan.has_audio and not still:
        audio = plan.audio_filters
        if audio:
            cmd.add_chain([f"{src}:a:0"], audio, ["aout"])
            cmd.map("[aout]")
        else:
            cmd.map(f"{src}:a:0")

    add_vulkan_device(ctx, cmd)
    if still:
        cmd.output_options(*STILL_OUTPUT_ARGS)
    else:
        cmd.output_options(*plan.encoder.output_args(plan.output_format, plan.output, plan.has_audio))
    cmd.output_options("-map_metadata", str(src))  # keep creation date and other tags

    duration = ctx.processed_duration
    if duration is not None:
        duration = duration / float(plan.output_format.speed)
    # Name the stages that run in this pass (after the last EXTERNAL stage).
    externals = [i for i, p in enumerate(plan.stages) if p.stage.kind is StageKind.EXTERNAL]
    tail = plan.stages[externals[-1] + 1 :] if externals else plan.stages
    names = [p.name for p in tail if p.name != "audio"] + ([] if still else ["encode"])
    what = "Render still frame" if still else "Render preview" if plan.preview is not None else "Render"
    return cmd.build(plan.partial, description=f"{what} ({' + '.join(names)})", duration=duration)


def check_capabilities(ctx: Context, plan: Plan) -> None:
    if ctx.tools is not None:
        ctx.tools.require(filters=plan.required_filters, encoders=plan.required_encoders)


def execute(ctx: Context, plan: Plan) -> None:
    check_capabilities(ctx, plan)
    if ctx.dry_run:
        for job in plan.jobs:
            for command in job.dry_run_commands(ctx):
                ctx.runner.run(command)
        for command in plan.commands:
            ctx.runner.run(command)
        return
    for job in plan.jobs:
        job.run(ctx)  # results stay in the work directory, so a later failure can resume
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
