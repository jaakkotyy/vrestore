"""Command-line interface: turns flags into config overrides and runs the pipeline."""

from __future__ import annotations

import re
import time
from enum import StrEnum
from fractions import Fraction
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console

from vrestore import __version__
from vrestore.batch import BatchResult, batch_outputs, folder_videos, output_folder
from vrestore.config import (
    ColorCast,
    DenoiseDevice,
    DenoiseMethod,
    ParitySetting,
    PipelineConfig,
    Quality,
    SharpenMethod,
    TimingMethod,
    UpscaleModel,
    VideoCodec,
)
from vrestore.context import Context
from vrestore.display import batch_table, media_table, plan_table, presets_table
from vrestore.errors import ConfigError, ToolNotFoundError, VRestoreError
from vrestore.ffmpeg.runner import DryRunRunner, SubprocessRunner
from vrestore.logging_setup import setup_logging
from vrestore.pipeline import build_plan, execute
from vrestore.presets import (
    build_config,
    deep_merge,
    list_presets,
    load_yaml,
    nested,
    parse_set_option,
    save_preset as write_preset,
)
from vrestore.preview import check_still_output, still_window
from vrestore.probe import probe
from vrestore.progress import LineReporter, RichReporter
from vrestore.stages.encode import check_container
from vrestore.tools import RealEsrgan, resolve_ffmpeg, resolve_realesrgan

app = typer.Typer(add_completion=False, no_args_is_help=True, rich_markup_mode="rich")


class DenoiseLevel(StrEnum):
    OFF = "off"
    LIGHT = "light"
    MEDIUM = "medium"
    STRONG = "strong"


class DeinterlaceChoice(StrEnum):
    AUTO = "auto"
    ON = "on"
    OFF = "off"


def format_clock(seconds: float) -> str:
    """95.5 -> '1:35.5', 3600 -> '1:00:00'"""
    minutes, rest = divmod(seconds, 60)
    hours, minutes = divmod(int(minutes), 60)
    sec = f"{rest:04.1f}".removesuffix(".0").zfill(2)
    return f"{hours}:{minutes:02d}:{sec}" if hours else f"{minutes}:{sec}"


def make_console(machine: bool = False, stderr: bool = False) -> Console:
    """The normal Rich console, or for --machine a wide, uncoloured one (the GUI shows it as is)."""
    if machine:
        return Console(stderr=stderr, width=140, no_color=True, highlight=False, soft_wrap=False)
    return Console(stderr=stderr)


def parse_time(text: str) -> float:
    """'90', '1:30', '00:01:30.5' -> seconds."""
    if not re.fullmatch(r"\d+(\.\d+)?|(\d+:){1,2}\d+(\.\d+)?", text.strip()):
        raise ConfigError(f"Invalid time '{text}'. Use seconds (90) or [HH:]MM:SS(.ms) (1:30).")
    seconds = 0.0
    for part in text.strip().split(":"):
        seconds = seconds * 60 + float(part)
    return seconds


def cli_overrides(
    *,
    denoise: DenoiseLevel | None = None,
    denoise_method: DenoiseMethod | None = None,
    denoise_device: DenoiseDevice | None = None,
    deinterlace: DeinterlaceChoice | None = None,
    single_rate: bool | None = None,
    field_order: ParitySetting | None = None,
    codec: VideoCodec | None = None,
    quality: Quality | None = None,
    crf: int | None = None,
    encoder_preset: str | None = None,
    no_audio: bool = False,
    ffmpeg: Path | None = None,
    ffprobe: Path | None = None,
    crop: str | None = None,
    deflicker: bool | None = None,
    film_fps: float | None = None,
    speed_fix: TimingMethod | None = None,
    target_fps: str | None = None,
    stabilize: bool | None = None,
    color: bool | None = None,
    auto_levels: bool | None = None,
    saturation: float | None = None,
    white_balance: str | None = None,
    cast: ColorCast | None = None,
    audio_denoise: DenoiseLevel | None = None,
    loudnorm: bool | None = None,
    target_lufs: float | None = None,
    highpass: float | None = None,
    lowpass: float | None = None,
    upscale: int | None = None,
    upscale_model: UpscaleModel | None = None,
    realesrgan: Path | None = None,
    chunk_frames: int | None = None,
    interpolate: str | None = None,
    interpolate_mode: str | None = None,
    sharpen: DenoiseLevel | None = None,
    sharpen_method: SharpenMethod | None = None,
    clarity: DenoiseLevel | None = None,
) -> dict[str, Any]:
    """Translate CLI flags into a config override dict. Unset flags change nothing."""
    result: dict[str, Any] = {}

    def put(key: str, value: Any) -> None:
        nonlocal result
        result = deep_merge(result, nested(key, value))

    if crop is not None:
        choice = crop.strip().lower()
        if choice == "off":
            put("crop.enabled", False)
        elif choice == "auto":
            put("crop", {"enabled": True, "auto": True, "box": None})
        elif re.fullmatch(r"\d+:\d+:\d+:\d+", choice):
            put("crop", {"enabled": True, "box": choice})
        else:
            raise ConfigError(f"--crop expects auto, off or W:H:X:Y (e.g. 704:566:8:0), got '{crop}'")
    if deflicker is not None:
        put("deflicker.enabled", deflicker)
    if stabilize is not None:
        put("stabilize.enabled", stabilize)
    if color is not None:
        put("color.enabled", color)
    # Any specific color adjustment turns the color stage on.
    if auto_levels is not None:
        put("color", {"enabled": True, "auto_levels": auto_levels})
    if saturation is not None:
        put("color", {"enabled": True, "saturation": saturation})
    if cast is not None:
        put("color", {"enabled": True, "cast": cast.value})
    if white_balance is not None:
        choice = white_balance.strip().lower()
        if choice not in ("off", "grayworld"):
            try:
                choice = float(choice.removesuffix("k"))
            except ValueError:
                raise ConfigError(
                    f"--white-balance expects off, grayworld or a temperature like 5500, got '{white_balance}'"
                ) from None
        put("color", {"enabled": True, "white_balance": choice})
    if film_fps is not None:
        put("timing", {"enabled": True, "film_fps": film_fps})
    if speed_fix is not None:
        put("timing", {"enabled": True, "method": speed_fix.value})
    if target_fps is not None:
        choice = target_fps.strip().lower()
        if choice not in ("source", "film"):
            try:
                put("timing.target_fps", float(Fraction(choice)))
            except (ValueError, ZeroDivisionError):
                raise ConfigError(f"--target-fps expects source, film or a number, got '{target_fps}'") from None
        else:
            put("timing.target_fps", choice)

    if denoise is DenoiseLevel.OFF:
        put("denoise.enabled", False)
    elif denoise is not None:
        put("denoise.enabled", True)
        put("denoise.strength", denoise.value)
    if denoise_method is not None:
        put("denoise.method", denoise_method.value)
    if sharpen is DenoiseLevel.OFF:
        put("sharpen.enabled", False)
    elif sharpen is not None:
        put("sharpen", {"enabled": True, "strength": sharpen.value})
    if sharpen_method is not None:
        put("sharpen.method", sharpen_method.value)
    if clarity is DenoiseLevel.OFF:
        put("clarity.enabled", False)
    elif clarity is not None:
        put("clarity", {"enabled": True, "strength": clarity.value})
    if denoise_device is not None:
        put("denoise.device", denoise_device.value)
    if deinterlace is DeinterlaceChoice.OFF:
        put("deinterlace.enabled", False)
    elif deinterlace is not None:
        put("deinterlace.enabled", True)
        put("deinterlace.force", deinterlace is DeinterlaceChoice.ON)
    if single_rate is not None:
        put("deinterlace.mode", "send_frame" if single_rate else "send_field")
    if field_order is not None:
        put("deinterlace.parity", field_order.value)
    if codec is not None:
        put("encode.codec", codec.value)
    if quality is not None:
        put("encode.quality", quality.value)
    if crf is not None:
        put("encode.crf", crf)
    if encoder_preset is not None:
        put("encode.preset", encoder_preset)
    if no_audio:
        put("audio.keep", False)
    if audio_denoise is not None:
        put("audio.denoise", None if audio_denoise is DenoiseLevel.OFF else audio_denoise.value)
    if loudnorm is not None:
        put("audio.loudness", loudnorm)
    if target_lufs is not None:
        put("audio", {"loudness": True, "target_lufs": target_lufs})
    # 0 turns a band filter off.
    if highpass is not None:
        put("audio.highpass", highpass or None)
    if lowpass is not None:
        put("audio.lowpass", lowpass or None)
    if interpolate is not None:
        choice = interpolate.strip().lower()
        if choice == "off":
            put("interpolate.enabled", False)
        elif choice == "double":
            put("interpolate", {"enabled": True, "fps": "double"})
        else:
            try:
                put("interpolate", {"enabled": True, "fps": float(Fraction(choice))})
            except (ValueError, ZeroDivisionError):
                raise ConfigError(f"--interpolate expects off, double or a frame rate like 50, got '{interpolate}'") from None
    if interpolate_mode is not None:
        if interpolate_mode not in ("motion", "blend"):
            raise ConfigError(f"--interpolate-mode expects motion or blend, got '{interpolate_mode}'")
        put("interpolate", {"enabled": True, "mode": interpolate_mode})
    if upscale is not None:
        if upscale in (0, 1):
            put("upscale.enabled", False)
        elif upscale in (2, 3, 4):
            put("upscale", {"enabled": True, "scale": upscale})
        else:
            raise ConfigError(f"--upscale expects 2, 3 or 4 (0 = off), got {upscale}")
    if upscale_model is not None:
        put("upscale.model", upscale_model.value)
    if chunk_frames is not None:
        put("upscale.chunk_frames", chunk_frames)
    if realesrgan is not None:
        put("tools.realesrgan", str(realesrgan))
    if ffmpeg is not None:
        put("tools.ffmpeg", str(ffmpeg))
    if ffprobe is not None:
        put("tools.ffprobe", str(ffprobe))
    return result


def default_log_file(output: Path) -> Path:
    return output.with_name(f"{output.stem}.restore.log")


def preview_output(input_path: Path, at: float, kind: str = "preview", suffix: str = ".mp4") -> Path:
    """Default --preview output: clip-preview-01-30.mp4 next to the input, not overwriting.

    --still uses kind="still", suffix=".png": clip-still-01-30.png.
    """
    whole = int(at)
    hours, minutes, seconds = whole // 3600, whole // 60 % 60, whole % 60
    stamp = f"{hours}-{minutes:02d}-{seconds:02d}" if hours else f"{minutes:02d}-{seconds:02d}"
    base = input_path.with_name(f"{input_path.stem}-{kind}-{stamp}")
    path, n = base.with_suffix(suffix), 2
    while path.exists():  # keep earlier previews (e.g. other settings) for comparison
        path, n = base.with_name(f"{base.name}-{n}").with_suffix(suffix), n + 1
    return path


def job_workdir(output: Path, work_root: Path | None = None) -> Path:
    """Per-output folder for analysis files and intermediates (removed after success)."""
    return (work_root or output.parent / ".vrestore-work") / output.stem


def _print_presets(console: Console) -> None:
    presets = list_presets()
    descriptions = {name: str(load_yaml(path).get("description", "")) for name, path in presets.items()}
    console.print(presets_table(presets, descriptions))


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"vrestore {__version__}")
        raise typer.Exit()


@app.command(
    help="Restore and enhance a digitized home video.\n\n"
    "Example: restore input.avi -o output.mp4 --preset vhs --denoise medium"
)
def restore(
    input_path: Annotated[
        Path | None,
        typer.Argument(metavar="INPUT", help="Video file to restore, or a folder to restore every video in it.",
                       show_default=False),
    ] = None,
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Output file (.mp4, .mkv, .mov). For a folder: the folder for the "
                     "results (default: a 'restored' folder inside it)."),
    ] = None,
    preset: Annotated[
        str, typer.Option("--preset", "-p", help="Preset name (see --list-presets) or path to a .yaml file.")
    ] = "default",
    denoise: Annotated[
        DenoiseLevel | None, typer.Option(help="Denoise strength, or 'off'.", case_sensitive=False)
    ] = None,
    denoise_method: Annotated[
        DenoiseMethod | None, typer.Option(help="hqdn3d (fast) or nlmeans (keeps detail; fast only on a GPU).")
    ] = None,
    denoise_device: Annotated[
        DenoiseDevice | None,
        typer.Option(help="Where nlmeans runs: auto = GPU (Vulkan) if it works, else CPU (~12x slower).",
                     case_sensitive=False),
    ] = None,
    sharpen: Annotated[
        DenoiseLevel | None,
        typer.Option(help="Sharpen the picture (brightness only), or 'off'.", case_sensitive=False),
    ] = None,
    sharpen_method: Annotated[
        SharpenMethod | None,
        typer.Option(help="cas (adaptive, spares flat noisy areas) or unsharp (classic, stronger halos).",
                     case_sensitive=False),
    ] = None,
    clarity: Annotated[
        DenoiseLevel | None,
        typer.Option(help="Local contrast for a punchier picture (adds no detail), or 'off'.",
                     case_sensitive=False),
    ] = None,
    deinterlace: Annotated[
        DeinterlaceChoice | None,
        typer.Option(help="auto = only if detected, on = always, off = never.", case_sensitive=False),
    ] = None,
    single_rate: Annotated[
        bool | None,
        typer.Option("--single-rate/--double-rate", help="Deinterlace to 25/30p instead of 50/60p."),
    ] = None,
    field_order: Annotated[
        ParitySetting | None, typer.Option(help="Override the detected field order.")
    ] = None,
    film_fps: Annotated[
        float | None,
        typer.Option(min=1, max=60, help="Enable the film speed fix: the rate the film was shot at (16, 18, 24)."),
    ] = None,
    speed_fix: Annotated[
        TimingMethod | None,
        typer.Option(help="retime = frame-by-frame scan; decimate = real-time projector capture."),
    ] = None,
    target_fps: Annotated[
        str | None, typer.Option(help="Output rate after the speed fix: source, film or a number.")
    ] = None,
    crop: Annotated[
        str | None, typer.Option(metavar="auto|off|W:H:X:Y", help="Crop black borders automatically or exactly.")
    ] = None,
    deflicker: Annotated[
        bool | None, typer.Option("--deflicker/--no-deflicker", help="Even out brightness flicker (film).")
    ] = None,
    stabilize: Annotated[
        bool | None, typer.Option("--stabilize/--no-stabilize", help="Two-pass vid.stab stabilization.")
    ] = None,
    color: Annotated[
        bool | None, typer.Option("--color/--no-color", help="Turn the preset's color correction on or off.")
    ] = None,
    auto_levels: Annotated[
        bool | None, typer.Option("--auto-levels/--no-auto-levels", help="Stretch levels to the full range.")
    ] = None,
    saturation: Annotated[
        float | None, typer.Option(min=0, max=3, help="Color saturation (1 = unchanged).")
    ] = None,
    white_balance: Annotated[
        str | None,
        typer.Option(metavar="off|grayworld|KELVIN", help="White balance; a temperature tints (lower = warmer)."),
    ] = None,
    cast: Annotated[
        ColorCast | None, typer.Option(help="Remove a color cast, e.g. magenta for faded Ektachrome.")
    ] = None,
    codec: Annotated[VideoCodec | None, typer.Option(help="Output video codec.")] = None,
    quality: Annotated[Quality | None, typer.Option(help="'best' = slower preset, lower CRF.")] = None,
    crf: Annotated[int | None, typer.Option(min=0, max=51, help="Override the encoder CRF.")] = None,
    encoder_preset: Annotated[str | None, typer.Option(help="x264/x265 preset, e.g. veryfast, slow.")] = None,
    no_audio: Annotated[bool, typer.Option("--no-audio", help="Drop the audio track.")] = False,
    audio_denoise: Annotated[
        DenoiseLevel | None, typer.Option(help="Audio noise reduction (afftdn), or 'off'.", case_sensitive=False)
    ] = None,
    loudnorm: Annotated[
        bool | None, typer.Option("--loudnorm/--no-loudnorm", help="Two-pass EBU R128 loudness normalization.")
    ] = None,
    target_lufs: Annotated[
        float | None, typer.Option(min=-70, max=-5, help="Loudness target (turns --loudnorm on). Default -16.")
    ] = None,
    highpass: Annotated[
        float | None, typer.Option(min=0, max=1000, help="Audio high-pass in Hz against rumble/hum; 0 = off.")
    ] = None,
    lowpass: Annotated[
        float | None, typer.Option(min=0, max=24000, help="Audio low-pass in Hz against hiss; 0 = off.")
    ] = None,
    interpolate: Annotated[
        str | None,
        typer.Option(
            metavar="off|double|FPS",
            help="Make in-between frames: double the rate (25p -> 50p, film -> 50) or reach FPS.",
        ),
    ] = None,
    interpolate_mode: Annotated[
        str | None,
        typer.Option(metavar="motion|blend", help="motion = sharp, motion-compensated; blend = soft cross-fade."),
    ] = None,
    upscale: Annotated[
        int | None,
        typer.Option(min=0, max=4, metavar="2|3|4", help="Upscale with Real-ESRGAN by this factor (0 = off)."),
    ] = None,
    upscale_model: Annotated[
        UpscaleModel | None,
        typer.Option(help="realesr-animevideov3 = fast; realesrgan-x4plus = more detail, ~25x slower."),
    ] = None,
    chunk_frames: Annotated[
        int | None, typer.Option(min=10, help="Frames per upscale chunk (temporary disk use scales with it).")
    ] = None,
    realesrgan: Annotated[
        Path | None, typer.Option(help="Path to realesrgan-ncnn-vulkan (file or folder).")
    ] = None,
    start: Annotated[str | None, typer.Option(help="Start at this time (90 or 1:30).")] = None,
    preview: Annotated[
        str | None,
        typer.Option(
            metavar="TIME",
            help="Render a short clip from TIME with the original and restored video side by side "
            "(10 s, or --duration). Output defaults to INPUT-preview-MM-SS.mp4.",
        ),
    ] = None,
    still: Annotated[
        str | None,
        typer.Option(
            metavar="TIME",
            help="Save one frame at TIME as a PNG, original and restored side by side. "
            "Output defaults to INPUT-still-MM-SS.png.",
        ),
    ] = None,
    duration: Annotated[str | None, typer.Option(help="Process only this long (seconds or MM:SS).")] = None,
    set_values: Annotated[
        list[str] | None,
        typer.Option("--set", metavar="KEY=VALUE", help="Override any preset value, e.g. denoise.params.luma_tmp=4."),
    ] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Print the FFmpeg commands without running them.")] = False,
    info: Annotated[bool, typer.Option("--info", help="Show what the input contains and exit.")] = False,
    show_presets: Annotated[bool, typer.Option("--list-presets", help="List available presets and exit.")] = False,
    save_preset: Annotated[
        str | None,
        typer.Option(metavar="NAME", help="Save the preset with your changes (flags, --set) as a new preset "
                     "NAME, and run nothing."),
    ] = None,
    description: Annotated[
        str | None, typer.Option(help="The description shown for a preset made with --save-preset.")
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option("--overwrite", "-y",
                     help="Replace an existing output file. For a folder: redo videos already restored."),
    ] = False,
    ffmpeg: Annotated[Path | None, typer.Option(help="Path to ffmpeg (file or folder).")] = None,
    ffprobe: Annotated[Path | None, typer.Option(help="Path to ffprobe (file or folder).")] = None,
    log_file: Annotated[Path | None, typer.Option(help="Log file (default: next to the output).")] = None,
    work_dir: Annotated[
        Path | None,
        typer.Option(help="Folder for temporary files (default: .vrestore-work next to the output)."),
    ] = None,
    keep_temp: Annotated[
        bool, typer.Option("--keep-temp", help="Keep temporary files (e.g. motion analysis) after success.")
    ] = False,
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Show debug output and FFmpeg's log.")] = False,
    machine: Annotated[
        bool, typer.Option("--machine", hidden=True, help="Plain log lines and JSON progress (for the GUI).")
    ] = False,
    version: Annotated[
        bool | None, typer.Option("--version", callback=_version_callback, is_eager=True, help="Show version.")
    ] = None,
) -> None:
    console = make_console(machine, stderr=True)
    try:
        if show_presets:
            _print_presets(make_console(machine))
            return
        overrides = cli_overrides(
            denoise=denoise,
            denoise_method=denoise_method,
            denoise_device=denoise_device,
            deinterlace=deinterlace,
            single_rate=single_rate,
            field_order=field_order,
            codec=codec,
            quality=quality,
            crf=crf,
            encoder_preset=encoder_preset,
            no_audio=no_audio,
            ffmpeg=ffmpeg,
            ffprobe=ffprobe,
            crop=crop,
            deflicker=deflicker,
            film_fps=film_fps,
            speed_fix=speed_fix,
            target_fps=target_fps,
            stabilize=stabilize,
            color=color,
            auto_levels=auto_levels,
            saturation=saturation,
            white_balance=white_balance,
            cast=cast,
            audio_denoise=audio_denoise,
            loudnorm=loudnorm,
            target_lufs=target_lufs,
            highpass=highpass,
            lowpass=lowpass,
            upscale=upscale,
            upscale_model=upscale_model,
            realesrgan=realesrgan,
            chunk_frames=chunk_frames,
            interpolate=interpolate,
            interpolate_mode=interpolate_mode,
            sharpen=sharpen,
            sharpen_method=sharpen_method,
            clarity=clarity,
        )
        if save_preset is not None:
            _save_preset(console, save_preset, input_path, preset, overrides, set_values or [], description,
                         overwrite, machine)
            return
        run = _run_batch if input_path is not None and input_path.is_dir() else _run
        run(
            console,
            machine=machine,
            input_path=input_path,
            output=output,
            preset=preset,
            overrides=overrides,
            set_values=set_values or [],
            start=parse_time(start) if start else None,
            duration=parse_time(duration) if duration else None,
            preview=parse_time(preview) if preview is not None else None,
            still=parse_time(still) if still is not None else None,
            dry_run=dry_run,
            info=info,
            overwrite=overwrite,
            log_file=log_file,
            work_dir=work_dir,
            keep_temp=keep_temp,
            verbose=verbose,
        )
    except VRestoreError as exc:
        console.print(f"[bold red]Error:[/] {exc}", markup=True, highlight=False)
        raise typer.Exit(1) from None
    except KeyboardInterrupt:
        console.print("[yellow]Interrupted.[/]")
        raise typer.Exit(130) from None


def _run(
    console: Console,
    *,
    input_path: Path | None,
    output: Path | None,
    preset: str,
    overrides: dict[str, Any],
    set_values: list[str],
    start: float | None,
    duration: float | None,
    dry_run: bool,
    info: bool,
    preview: float | None = None,
    still: float | None = None,
    overwrite: bool,
    log_file: Path | None,
    work_dir: Path | None,
    keep_temp: bool,
    verbose: bool,
    machine: bool = False,
) -> None:
    if input_path is None:
        raise ConfigError("Missing INPUT file. Run 'restore --help' for usage.")
    if preview is not None and not info:
        if start is not None:
            raise ConfigError("--preview TIME sets where the clip starts: leave out --start.")
        start = preview
        if output is None:
            output = preview_output(input_path, preview)
    if still is not None and not info:
        if preview is not None or start is not None or duration is not None:
            raise ConfigError("--still TIME picks its own frames: leave out --preview, --start and --duration.")
        if output is None:
            output = preview_output(input_path, still, kind="still", suffix=".png")
        check_still_output(output)
    if not info:
        if output is None:
            raise ConfigError("Missing output file: pass -o/--output.")
        if still is None:
            check_container(output)
        if output.resolve() == input_path.resolve():
            raise ConfigError("The output file must be different from the input file.")
        if output.exists() and not overwrite and not dry_run:
            raise ConfigError(f"{output} already exists. Use --overwrite (-y) to replace it.")
    if duration is not None and duration <= 0:
        raise ConfigError("--duration must be greater than zero.")

    config: PipelineConfig = build_config(preset, [overrides, *map(parse_set_option, set_values)])
    if preview is not None and duration is None:
        duration = config.preview.seconds

    if still is not None:
        # One frame: no sound, and no log file next to every image.
        config = config.model_copy(update={"audio": config.audio.model_copy(update={"keep": False})})
    if log_file is None and output is not None and not (dry_run or info or still is not None):
        log_file = default_log_file(output)
    log = setup_logging(console, log_file, verbose, plain=machine)
    log.debug("vrestore %s, preset %s", __version__, preset)
    log.debug("Effective config: %s", config.model_dump_json())

    tools = resolve_ffmpeg(config.tools)
    reporter = LineReporter(console.file) if machine else RichReporter(console)
    runner = DryRunRunner(reporter, log) if dry_run else SubprocessRunner(reporter, log)

    # One live progress display for the whole run; tables print above it.
    with reporter:
        media = probe(input_path, tools, runner, config.analysis, detect_interlace=True)
        if info:
            make_console(machine).print(media_table(media))
            return

        assert output is not None
        if start is not None and media.duration is not None and start >= media.duration:
            raise ConfigError(f"--start {start:g}s is past the end of the video ({media.duration:.1f}s).")

        window = None
        if still is not None:
            if media.duration is not None and still >= media.duration:
                raise ConfigError(f"--still {still:g}s is past the end of the video ({media.duration:.1f}s).")
            window = still_window(still, media.duration)
            start, duration = window.start, window.duration
            log.info(
                "Still frame at %s: rendering from %s so filters that use neighbouring frames have settled.",
                format_clock(still),
                format_clock(start),
            )
        if preview is not None:
            log.info(
                "Preview: %gs from %s. Crop, stabilization and loudness are measured on this clip only, "
                "so the full run may differ slightly.",
                duration,
                format_clock(start or 0.0),
            )
        ctx = Context(
            config=config,
            media=media,
            runner=runner,
            tools=tools,
            reporter=reporter,
            workdir=job_workdir(output, work_dir),
            keep_temp=keep_temp,
            start=start,
            duration=duration,
            preview=preview is not None,
            still_offset=window.offset if window is not None else None,
            log=log,
        )
        if config.upscale.enabled:
            ctx.realesrgan = find_realesrgan(config, dry_run, log)
        plan = build_plan(ctx, output)
        console.print(plan_table(plan))
        execute(ctx, plan)
    if dry_run:
        log.info("Dry run: nothing was written.")
    else:
        log.info("Done: %s", output)
        if log_file:
            log.info("Log: %s", log_file)


def _save_preset(
    console: Console,
    name: str,
    input_path: Path | None,
    preset: str,
    overrides: dict[str, Any],
    set_values: list[str],
    description: str | None,
    overwrite: bool,
    machine: bool,
) -> None:
    if input_path is not None:
        raise ConfigError("--save-preset only saves the settings and runs nothing: leave out INPUT.")
    path = write_preset(name, preset, [overrides, *map(parse_set_option, set_values)], description, overwrite)
    make_console(machine).print(f"Saved preset '{path.stem}': {path}", markup=False, highlight=False)


def _run_batch(
    console: Console,
    *,
    input_path: Path,
    output: Path | None,
    preset: str,
    overrides: dict[str, Any],
    set_values: list[str],
    dry_run: bool,
    info: bool,
    preview: float | None = None,
    still: float | None = None,
    overwrite: bool,
    log_file: Path | None,
    verbose: bool,
    machine: bool = False,
    **rest: Any,
) -> None:
    """Restore every video in a folder with the same settings, one after another.

    Videos whose result already exists are skipped (unless --overwrite), so a
    stopped folder run continues where it left off. A failed video does not stop
    the others; the run fails at the end if any did.
    """
    folder = input_path
    if info or preview is not None or still is not None:
        raise ConfigError("--info, --preview and --still work on one video: give a file, not a folder.")
    if log_file is not None:
        raise ConfigError("--log-file needs one video; a folder run writes a log next to each result.")
    out_dir = output_folder(folder, output)
    videos = folder_videos(folder)
    if not videos:
        raise ConfigError(f"No videos found in {folder}.")
    build_config(preset, [overrides, *map(parse_set_option, set_values)])  # bad settings stop before the first video
    outputs = batch_outputs(videos, out_dir)

    log = setup_logging(console, None, verbose, plain=machine)
    log.info("Folder: %d video(s) in %s -> %s", len(videos), folder, out_dir)
    results: list[BatchResult] = []
    for number, video in enumerate(videos, 1):
        target = outputs[video]
        log = setup_logging(console, None, verbose, plain=machine)  # the previous video's log file is closed
        log.info("File %d of %d: %s", number, len(videos), video.name)
        if target.exists() and not overwrite and not dry_run:
            log.info("Skipped: %s is already there (use --overwrite to redo it).", target.name)
            results.append(BatchResult(video, target, "skipped", message="already restored"))
            continue
        started = time.monotonic()
        try:
            _run(console, input_path=video, output=target, preset=preset, overrides=overrides,
                 set_values=set_values, dry_run=dry_run, info=False, overwrite=True, log_file=None,
                 verbose=verbose, machine=machine, **rest)
        except VRestoreError as exc:
            log = setup_logging(console, None, verbose, plain=machine)
            log.error("%s failed: %s", video.name, exc)
            reason = (str(exc).strip().splitlines() or ["error"])[0].rstrip(":").replace(str(video), video.name)
            results.append(BatchResult(video, target, "failed", time.monotonic() - started,
                                       f"{reason} (details in {default_log_file(target).name})"))
        else:
            results.append(BatchResult(video, target, "done", time.monotonic() - started))

    log = setup_logging(console, None, verbose, plain=machine)
    make_console(machine).print(batch_table(results, dry_run))
    failed = [r for r in results if r.status == "failed"]
    if failed:
        raise VRestoreError(f"{len(failed)} of {len(results)} videos failed: {', '.join(r.video.name for r in failed)}.")
    log.info("Folder done: %s", out_dir)


def find_realesrgan(config: PipelineConfig, dry_run: bool, log) -> RealEsrgan | None:
    """Locate Real-ESRGAN and the chosen model. A dry run only warns when it is missing."""
    from vrestore.stages.upscale import UpscaleStage

    try:
        esrgan = resolve_realesrgan(config.tools)
        esrgan.require_model(UpscaleStage(config.upscale).model_file)
        return esrgan
    except ToolNotFoundError as exc:
        if not dry_run:
            raise
        log.warning("%s", exc)
        return None


def main() -> None:
    app()


if __name__ == "__main__":
    main()
