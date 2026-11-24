"""Shared helpers for the integration tests (real FFmpeg on generated clips)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from vrestore.cli import app


def _find(name: str) -> str | None:
    env = os.environ.get(f"VRESTORE_{name.upper()}")
    return env if env and Path(env).is_file() else shutil.which(name)


FFMPEG = _find("ffmpeg")
FFPROBE = _find("ffprobe")

requires_ffmpeg = [
    pytest.mark.integration,
    pytest.mark.skipif(not (FFMPEG and FFPROBE), reason="ffmpeg/ffprobe not found"),
]


def ffmpeg(*args: str) -> None:
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def ffprobe_json(path: Path) -> dict:
    out = subprocess.run(
        [FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return json.loads(out)


def stream(info: dict, kind: str) -> dict:
    return next(s for s in info["streams"] if s["codec_type"] == kind)


def count_frames(path: Path) -> int:
    out = subprocess.run(
        [FFPROBE, "-v", "error", "-count_frames", "-select_streams", "v:0",
         "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout
    return int(out.strip())


def luma_averages(path: Path) -> list[float]:
    """Average luma (YAVG) of every frame, via signalstats."""
    proc = subprocess.run(
        [FFMPEG, "-hide_banner", "-nostdin", "-i", str(path), "-vf",
         "signalstats,metadata=mode=print:key=lavfi.signalstats.YAVG", "-an", "-f", "null", "-"],
        check=True, capture_output=True, text=True,
    )
    return [float(v) for v in re.findall(r"lavfi\.signalstats\.YAVG=([\d.]+)", proc.stderr)]


def signal_stats(path: Path, keys=("YAVG", "UAVG", "VAVG", "YLOW", "YHIGH", "SATAVG")) -> dict[str, float]:
    """signalstats values averaged over all frames (8-bit scale)."""
    proc = subprocess.run(
        [FFMPEG, "-hide_banner", "-nostdin", "-i", str(path), "-vf",
         "format=yuv420p,signalstats,metadata=mode=print", "-an", "-f", "null", "-"],
        check=True, capture_output=True, text=True,
    )
    result = {}
    for key in keys:
        values = [float(v) for v in re.findall(rf"signalstats\.{key}=([\d.]+)", proc.stderr)]
        result[key] = sum(values) / len(values)
    return result


def run_cli(*args: str) -> str:
    result = CliRunner().invoke(app, [*args, "--ffmpeg", FFMPEG, "--ffprobe", FFPROBE])
    assert result.exit_code == 0, result.output
    return result.output


def invoke_cli(*args: str):
    """Like run_cli, but returns the Click result without asserting success."""
    return CliRunner().invoke(app, [*args, "--ffmpeg", FFMPEG, "--ffprobe", FFPROBE])
