"""Rich tables for --info, --list-presets and the processing plan."""

from __future__ import annotations

from pathlib import Path

from rich.console import Console
from rich.table import Table

from vrestore.media import MediaInfo, format_duration, format_fps
from vrestore.pipeline import Plan


def media_table(media: MediaInfo) -> Table:
    v = media.video
    table = Table(title=str(media.path.name), show_header=False, title_justify="left")
    table.add_column(style="bold")
    table.add_column()
    table.add_row("Container", media.format_name)
    table.add_row("Duration", format_duration(media.duration))
    if media.size:
        table.add_row("Size", f"{media.size / 1_000_000:.1f} MB")
    rate = f"{format_fps(v.fps)} fps" + (" (variable)" if v.is_vfr else "")
    table.add_row("Video", f"{v.codec}, {v.width}x{v.height}, {rate}, {v.pix_fmt or '?'}")
    aspect = v.display_aspect
    table.add_row(
        "Aspect",
        f"SAR {v.sar.numerator}:{v.sar.denominator}, display {float(aspect):.3f}:1",
    )
    table.add_row("Field order (file)", str(v.field_order))
    if media.interlace is not None:
        il = media.interlace
        verdict = f"interlaced, {il.field_order}" if il.interlaced else "progressive"
        detail = f" (from {il.source})"
        if il.counts is not None:
            c = il.counts
            detail += f"  idet: TFF {c.tff}, BFF {c.bff}, progressive {c.progressive}, undetermined {c.undetermined}"
        table.add_row("Detected", verdict + detail)
    if media.audio:
        a = media.audio
        table.add_row("Audio", f"{a.codec}, {a.sample_rate or '?'} Hz, {a.channels or '?'} ch")
    else:
        table.add_row("Audio", "none")
    return table


def plan_table(plan: Plan) -> Table:
    table = Table(title="Processing plan", title_justify="left")
    table.add_column("Stage", style="bold")
    table.add_column("Settings")
    table.add_column("Output")
    table.add_row("input", "", plan.input_format.describe())
    if plan.pre_filters:
        table.add_row("cfr", "variable -> constant frame rate", plan.input_format.describe())
    for p in plan.stages:
        table.add_row(p.name, p.summary, p.fmt_out.describe() if p.name != "audio" else "")
    if plan.preview is not None and plan.preview.still_at is not None:
        table.add_row("still", plan.preview.describe(), str(plan.output))
        return table
    if plan.preview is not None:
        table.add_row("preview", plan.preview.describe(), plan.output_format.describe())
    table.add_row("encode", plan.encoder.describe(), str(plan.output))
    return table


def batch_table(results, dry_run: bool = False) -> Table:
    """The summary after a folder run: one row per video."""

    def format_seconds(seconds: float) -> str:
        minutes, secs = divmod(int(round(seconds)), 60)
        return f"{minutes // 60}:{minutes % 60:02d}:{secs:02d}" if minutes >= 60 else f"{minutes}:{secs:02d}"

    table = Table(title="Folder" + (" (dry run)" if dry_run else ""), title_justify="left")
    table.add_column("Video", style="bold")
    table.add_column("Result")
    table.add_column("Time", justify="right")
    table.add_column("Saved as / reason")
    styles = {"done": "green", "skipped": "dim", "failed": "red"}
    for r in results:
        status = "planned" if dry_run and r.status == "done" else r.status
        table.add_row(r.video.name, f"[{styles[r.status]}]{status}[/]",
                      format_seconds(r.seconds) if r.status != "skipped" else "",
                      r.message if r.status != "done" else r.output.name)
    return table


def presets_table(presets: dict[str, Path], describe: dict[str, str]) -> Table:
    table = Table(title="Presets", title_justify="left")
    table.add_column("Name", style="bold")
    table.add_column("Description")
    table.add_column("File")
    for name, path in presets.items():
        table.add_row(name, describe.get(name, ""), str(path))
    return table


def print_table(console: Console, table: Table) -> None:
    console.print(table)
