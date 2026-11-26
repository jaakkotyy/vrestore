"""--still end to end: both halves of the PNG show exactly the chosen frame."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.integration.helpers import FFMPEG, ffmpeg, invoke_cli, requires_ffmpeg, run_cli

pytestmark = requires_ffmpeg

FPS = 25
# Each frame is one flat grey a little brighter than the last (luma 16 + 5 * frame
# number), so the frame number can be read back from the picture.
SOURCE = f"color=c=black:s=320x240:r={FPS}:d=2,geq=lum='16+5*N':cb=128:cr=128"
NOTHING_ELSE = ["--preset", "default", "--crop", "off", "--denoise", "off", "--no-color", "--deinterlace", "off",
                "--no-stabilize", "--no-deflicker"]


@pytest.fixture(scope="module")
def counter_clip(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("still") / "counter.avi"
    ffmpeg("-f", "lavfi", "-i", SOURCE, "-f", "lavfi", "-i", "sine=f=440:d=2", "-shortest",
           "-c:v", "huffyuv", "-c:a", "pcm_s16le", str(path))
    return path


def png_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


def half_brightness(path: Path, left: bool) -> float:
    """Average grey (0-255, full range) of the lower part of one half, away from the labels."""
    width, height = png_size(path)
    half = width // 2
    x = 0 if left else width - half
    crop = f"crop={half - 20}:{height // 2}:{x + 10}:{height // 2 - 10}"
    raw = subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-i", str(path), "-vf", f"{crop},format=gray",
         "-f", "rawvideo", "-"], check=True, capture_output=True,
    ).stdout
    return sum(raw) / len(raw)


def frame_number(grey: float) -> float:
    luma = 16 + grey * 219 / 255  # back from full-range RGB to video-range luma
    return (luma - 16) / 5


@pytest.mark.parametrize("extra", [[], ["--interpolate", "double"]], ids=["25p", "50p-interpolated"])
def test_both_halves_show_the_chosen_frame(counter_clip, tmp_path, extra):
    out = tmp_path / "frame.png"
    run_cli(str(counter_clip), "-o", str(out), *NOTHING_ELSE, *extra, "--still", "1.0")
    assert out.is_file() and not (tmp_path / "frame.partial.png").exists()
    for left in (True, False):
        assert frame_number(half_brightness(out, left)) == pytest.approx(25, abs=0.3), "left" if left else "right"


def test_default_name_and_no_log_file(counter_clip, tmp_path):
    clip = tmp_path / counter_clip.name
    clip.write_bytes(counter_clip.read_bytes())
    run_cli(str(clip), *NOTHING_ELSE, "--still", "0:01")
    images = sorted(p.name for p in tmp_path.iterdir() if p.suffix == ".png")
    assert images == ["counter-still-00-01.png"]
    assert not list(tmp_path.glob("*.log"))
    width, height = png_size(tmp_path / images[0])
    assert (width, height) == (640, 240)  # two 320x240 frames side by side


def test_bad_combinations(counter_clip, tmp_path):
    result = invoke_cli(str(counter_clip), "-o", str(tmp_path / "x.png"), "--still", "1", "--start", "0")
    assert result.exit_code != 0 and "--still TIME picks its own frames" in result.output
    result = invoke_cli(str(counter_clip), "-o", str(tmp_path / "x.mp4"), "--still", "1")
    assert result.exit_code != 0 and "PNG" in result.output
    result = invoke_cli(str(counter_clip), "-o", str(tmp_path / "x.png"), "--still", "5")
    assert result.exit_code != 0 and "past the end" in result.output
