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



# A vertical edge between two flat greys (luma ~85 | ~150), SD-sized so clarity
# uses its full 13x13 kernel. FFmpeg's unsharp is not a box filter: its effect
# fades out about 4 pixels from an edge, still wider than cas (1 pixel).
EDGE = "color=c=0x555555:s=640x480:r=25:d=1,drawbox=x=320:y=0:w=320:h=480:color=0x969696:t=fill,gblur=sigma=1"


def column_means(path: Path) -> list[float]:
    """Average luma of every pixel column of the first frame."""
    raw = subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-i", str(path), "-frames:v", "1", "-vf", "format=gray",
         "-f", "rawvideo", "-"], check=True, capture_output=True,
    ).stdout
    width, height = 640, 480
    return [sum(raw[y * width + x] for y in range(height)) / height for x in range(width)]


def edge_contrast(path: Path) -> float:
    """Light side minus dark side, 2-4 pixels from the edge (beyond what cas reaches)."""
    cols = column_means(path)
    return sum(cols[322:325]) / 3 - sum(cols[315:318]) / 3


def test_clarity_lifts_contrast_between_areas(tmp_path):
    source = tmp_path / "edge.avi"
    ffmpeg("-f", "lavfi", "-i", EDGE, "-c:v", "huffyuv", str(source))
    plain = edge_contrast(Path(render_path(source, tmp_path / "plain.mp4")))
    light = edge_contrast(Path(render_path(source, tmp_path / "light.mp4", "--clarity", "light")))
    strong = edge_contrast(Path(render_path(source, tmp_path / "strong.mp4", "--clarity", "strong")))
    assert plain < light < strong
    assert strong > plain + 2  # measured 64.3 -> 66.0 (light) -> 67.3 (strong)
    far_plain = column_means(tmp_path / "plain.mp4")[80]
    far_strong = column_means(tmp_path / "strong.mp4")[80]
    assert far_strong == pytest.approx(far_plain, abs=1)  # flat areas far from edges stay as they were


def render_path(source: Path, out: Path, *args: str) -> Path:
    run_cli(str(source), "-o", str(out), "--preset", "default", *ONLY_SHARPEN, "--no-audio", *args)
    return out
