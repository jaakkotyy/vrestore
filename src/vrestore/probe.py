"""Reading metadata with ffprobe and detecting interlacing with FFmpeg's idet filter."""

from __future__ import annotations

import json
import logging
import re
from fractions import Fraction
from pathlib import Path
from typing import Any

from vrestore.config import AnalysisConfig
from vrestore.errors import ProbeError
from vrestore.ffmpeg.command import Command, format_time
from vrestore.ffmpeg.runner import Runner
from vrestore.media import (
    AudioInfo,
    FieldOrder,
    IdetCounts,
    InterlaceInfo,
    MediaInfo,
    VideoInfo,
    parse_ratio,
    snap_rate,
)
from vrestore.tools import FFmpegTools

log = logging.getLogger("vrestore.probe")

# A source is VFR when r_frame_rate and avg_frame_rate disagree by more than this.
VFR_TOLERANCE = 0.01
# Below this many decided frames, idet results are not trusted.
MIN_DECIDED_FRAMES = 20
# If the file declares interlacing, this much combing is enough to confirm it.
METADATA_CONFIRM_RATIO = 0.05
# Real interlacing has a consistent field order. Noise and film grain also
# look "combed" to idet, but split roughly evenly between TFF and BFF.
MIN_FIELD_DOMINANCE = 0.75


# --------------------------------------------------------------------------- ffprobe


def ffprobe_command(ffprobe: Path, path: Path) -> Command:
    return Command(
        args=[str(ffprobe), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        description="Read metadata",
        progress=False,
    )


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _float(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result >= 0 else None


def choose_frame_rate(avg: Fraction | None, real: Fraction | None) -> tuple[Fraction, bool]:
    """Pick the stream's frame rate and decide whether it is variable.

    avg_frame_rate is preferred. r_frame_rate equal to twice avg is the field
    rate of interlaced video, not a sign of VFR.
    """
    valid = [r for r in (avg, real) if r is not None and 0 < r <= 240]
    if not valid:
        raise ProbeError("Could not determine the video frame rate")
    primary = avg if avg in valid else valid[0]
    vfr = False
    if avg in valid and real in valid and avg is not None and real is not None:
        differs = abs(real - avg) / avg > VFR_TOLERANCE
        field_rate = abs(real - 2 * avg) / avg <= VFR_TOLERANCE
        vfr = differs and not field_rate
    return snap_rate(primary), vfr


def parse_ffprobe(data: dict[str, Any], path: Path) -> MediaInfo:
    streams = data.get("streams") or []
    video = next(
        (
            s
            for s in streams
            if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")
        ),
        None,
    )
    if video is None:
        raise ProbeError(f"No video stream found in {path}")
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = data.get("format") or {}

    width, height = _int(video.get("width")), _int(video.get("height"))
    if not width or not height:
        raise ProbeError(f"Could not read the video size of {path}")
    fps, vfr = choose_frame_rate(parse_ratio(video.get("avg_frame_rate")), parse_ratio(video.get("r_frame_rate")))

    video_info = VideoInfo(
        index=_int(video.get("index")) or 0,
        codec=video.get("codec_name", "unknown"),
        width=width,
        height=height,
        fps=fps,
        is_vfr=vfr,
        sar=parse_ratio(video.get("sample_aspect_ratio")) or Fraction(1),
        pix_fmt=video.get("pix_fmt"),
        field_order=FieldOrder.from_ffprobe(video.get("field_order")),
        nb_frames=_int(video.get("nb_frames")),
        duration=_float(video.get("duration")),
    )
    audio_info = None
    if audio is not None:
        audio_info = AudioInfo(
            index=_int(audio.get("index")) or 0,
            codec=audio.get("codec_name", "unknown"),
            sample_rate=_int(audio.get("sample_rate")),
            channels=_int(audio.get("channels")),
            channel_layout=audio.get("channel_layout"),
            duration=_float(audio.get("duration")),
        )
    duration = _float(fmt.get("duration")) or video_info.duration
    return MediaInfo(
        path=path,
        format_name=fmt.get("format_name", "unknown"),
        duration=duration,
        size=_int(fmt.get("size")),
        video=video_info,
        audio=audio_info,
    )


# --------------------------------------------------------------------------- idet

_IDET_MULTI = re.compile(
    r"Multi frame detection:\s*TFF:\s*(\d+)\s*BFF:\s*(\d+)\s*Progressive:\s*(\d+)\s*Undetermined:\s*(\d+)"
)


def idet_command(ffmpeg: Path, path: Path, position: float, frames: int) -> Command:
    args = [str(ffmpeg), "-hide_banner", "-nostdin", "-nostats"]
    if position > 0:
        args += ["-ss", format_time(position)]
    args += ["-i", str(path), "-map", "0:v:0", "-vf", "idet", "-frames:v", str(frames), "-an", "-sn", "-f", "null", "-"]
    return Command(args=args, description="Detect interlacing", progress=False)


def parse_idet(stderr: str) -> IdetCounts | None:
    """Read idet's multi-frame summary (more reliable than single-frame)."""
    matches = _IDET_MULTI.findall(stderr)
    if not matches:
        return None
    tff, bff, prog, und = (int(x) for x in matches[-1])
    return IdetCounts(tff=tff, bff=bff, progressive=prog, undetermined=und)


def sample_positions(duration: float | None, fps: Fraction, samples: int, frames: int) -> list[float]:
    """Spread idet samples over the file; tapes often start with noise or blank frames."""
    clip = frames / float(fps)
    if duration is None or samples <= 1 or duration < samples * clip * 2:
        return [0.0]
    return [round(duration * (i + 1) / (samples + 1), 3) for i in range(samples)]


def decide_interlacing(
    counts: IdetCounts | None,
    metadata: FieldOrder,
    threshold: float = 0.25,
) -> InterlaceInfo:
    if counts is not None and counts.decided >= MIN_DECIDED_FRAMES:
        combed = counts.tff + counts.bff
        ratio = combed / counts.decided
        if ratio >= threshold or (metadata.is_interlaced and ratio >= METADATA_CONFIRM_RATIO):
            dominance = max(counts.tff, counts.bff) / combed
            if dominance >= MIN_FIELD_DOMINANCE:
                order = FieldOrder.TFF if counts.tff > counts.bff else FieldOrder.BFF
                return InterlaceInfo(True, order, "idet", counts)
            if metadata.is_interlaced:
                return InterlaceInfo(True, metadata, "metadata", counts)
            log.info(
                "Combing without a consistent field order (TFF %d / BFF %d): treating it as noise or grain, "
                "not interlacing. Use --deinterlace on to override.",
                counts.tff,
                counts.bff,
            )
        return InterlaceInfo(False, FieldOrder.PROGRESSIVE, "idet", counts)
    # Static or very short footage gives idet nothing to work with; trust the file.
    if metadata.is_interlaced:
        return InterlaceInfo(True, metadata, "metadata", counts)
    source = "metadata" if metadata is FieldOrder.PROGRESSIVE else "none"
    return InterlaceInfo(False, FieldOrder.PROGRESSIVE, source, counts)


def detect_interlacing(
    media: MediaInfo, tools: FFmpegTools, runner: Runner, analysis: AnalysisConfig
) -> InterlaceInfo:
    positions = sample_positions(media.duration, media.video.fps, analysis.idet_samples, analysis.idet_frames)
    frames = analysis.idet_frames if len(positions) > 1 else analysis.idet_frames * analysis.idet_samples
    total = IdetCounts()
    found = False
    with runner.reporter.task("Detect interlacing", total=len(positions)) as update:
        for done, position in enumerate(positions, start=1):
            proc = runner.capture(idet_command(tools.ffmpeg, media.path, position, frames))
            counts = parse_idet(proc.stderr)
            if counts is not None:
                total, found = total + counts, True
            update(done)
    info = decide_interlacing(total if found else None, media.video.field_order, analysis.interlaced_threshold)
    log.info(
        "Interlacing: %s (%s; idet TFF=%d BFF=%d progressive=%d undetermined=%d; file says %s)",
        f"interlaced {info.field_order}" if info.interlaced else "progressive",
        info.source,
        total.tff,
        total.bff,
        total.progressive,
        total.undetermined,
        media.video.field_order,
    )
    return info


# --------------------------------------------------------------------------- entry point


def probe(
    path: Path,
    tools: FFmpegTools,
    runner: Runner,
    analysis: AnalysisConfig | None = None,
    detect_interlace: bool = True,
) -> MediaInfo:
    if not path.is_file():
        raise ProbeError(f"Input file not found: {path}")
    proc = runner.capture(ffprobe_command(tools.ffprobe, path), check=False)
    if proc.returncode != 0:
        detail = proc.stderr.strip() or f"exit code {proc.returncode}"
        raise ProbeError(f"ffprobe could not read {path}:\n  {detail}")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ProbeError(f"ffprobe returned unreadable output for {path}") from exc
    media = parse_ffprobe(data, path)
    log.info(
        "Input: %s, %dx%d @ %s fps%s, %s",
        media.video.codec,
        media.video.width,
        media.video.height,
        float(media.video.fps),
        " (variable)" if media.video.is_vfr else "",
        f"audio {media.audio.codec}" if media.audio else "no audio",
    )
    if detect_interlace:
        media = media.with_interlace(detect_interlacing(media, tools, runner, analysis or AnalysisConfig()))
    return media
