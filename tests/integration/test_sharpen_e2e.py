"""Sharpening end to end: edges get stronger in the brightness and stay the same in the color."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from tests.integration.helpers import FFMPEG, ffmpeg, requires_ffmpeg, run_cli

pytestmark = requires_ffmpeg

# A soft test pattern, like a tape capture.
SOURCE = "testsrc2=size=320x240:rate=25:duration=2"
SOFT = "gblur=sigma=1.5"
ONLY_SHARPEN = ["--no-stabilize", "--no-deflicker", "--denoise", "off", "--crop", "off", "--no-color",
                "--deinterlace", "off", "--crf", "10"]


@pytest.fixture(scope="module")
def soft_clip(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("sharpen") / "soft.avi"
    ffmpeg("-f", "lavfi", "-i", SOURCE, "-vf", SOFT, "-c:v", "huffyuv", str(path))
    return path


def edge_energy(path: Path) -> tuple[float, float]:
    """Average Sobel edge strength of the luma and of the U chroma plane."""
    proc = subprocess.run(
        [FFMPEG, "-hide_banner", "-nostdin", "-i", str(path), "-vf",
         "format=yuv420p,sobel=planes=7,signalstats,metadata=mode=print", "-an", "-f", "null", "-"],
        check=True, capture_output=True, text=True,
    )
    out = []
    for key in ("YAVG", "UAVG"):
        values = [float(v) for v in re.findall(rf"signalstats\.{key}=([\d.]+)", proc.stderr)]
        out.append(sum(values) / len(values))
    return out[0], out[1]


def render(source: Path, out: Path, *args: str) -> tuple[float, float]:
    run_cli(str(source), "-o", str(out), "--preset", "default", *ONLY_SHARPEN, "--no-audio", *args)
    return edge_energy(out)


@pytest.mark.parametrize("method", ["cas", "unsharp"])
def test_sharpening_raises_luma_edges_only(soft_clip, tmp_path, method):
    plain_y, plain_u = render(soft_clip, tmp_path / "plain.mp4")
    light_y, _ = render(soft_clip, tmp_path / "light.mp4", "--sharpen", "light", "--sharpen-method", method)
    strong_y, strong_u = render(soft_clip, tmp_path / "strong.mp4", "--sharpen", "strong",
                                "--sharpen-method", method)
    assert plain_y < light_y < strong_y
    assert strong_y > plain_y * 1.05  # measured +8-9% for both methods on this pattern
    assert strong_u == pytest.approx(plain_u, rel=0.03)  # color untouched


def test_plan_shows_the_sharpen_row(soft_clip, tmp_path):
    output = run_cli(str(soft_clip), "-o", str(tmp_path / "x.mp4"), "--sharpen", "medium", "--dry-run")
    assert "sharpen" in output and "cas=strength=0.8:planes=1" in output
