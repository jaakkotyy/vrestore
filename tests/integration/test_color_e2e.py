"""Step 4 integration tests: color correction measured with signalstats."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from tests.integration.helpers import ffmpeg, requires_ffmpeg, run_cli, signal_stats

pytestmark = requires_ffmpeg

SOURCE = "testsrc2=size=320x240:rate=25:duration=2"
SOFT = "gblur=sigma=1.5"  # keeps idet from calling the test pattern interlaced
# Simulated fading: lower contrast, green channel weakest -> magenta cast.
FADE = "colorlevels=romin=0.1:romax=0.85:gomin=0.06:gomax=0.7:bomin=0.1:bomax=0.85"
# Simulated VHS: blacks lifted to grey.
MILKY = "colorlevels=romin=0.12:gomin=0.12:bomin=0.12"
# Only the color stage: everything else off.
COLOR_ONLY = ["--no-stabilize", "--no-deflicker", "--denoise", "off", "--crop", "off"]


@pytest.fixture(scope="session")
def color_clips(tmp_path_factory) -> dict[str, Path]:
    folder = tmp_path_factory.mktemp("color")
    clips = {}
    for name, vf in {"original": SOFT, "faded": f"{SOFT},{FADE}", "milky": f"{SOFT},{MILKY}"}.items():
        clips[name] = folder / f"{name}.avi"
        ffmpeg("-f", "lavfi", "-i", SOURCE, "-vf", vf, "-c:v", "huffyuv", str(clips[name]))
    return clips


def color_distance(a: dict, b: dict) -> float:
    return math.dist((a["YAVG"], a["UAVG"], a["VAVG"]), (b["YAVG"], b["UAVG"], b["VAVG"]))


def test_film_preset_restores_faded_magenta_footage(color_clips, tmp_path):
    out = tmp_path / "restored.mp4"
    run_cli(str(color_clips["faded"]), "-o", str(out), "--preset", "film_super8", *COLOR_ONLY)
    original, faded, restored = (signal_stats(p) for p in (color_clips["original"], color_clips["faded"], out))

    # The fade really is magenta: both chroma channels pushed above neutral.
    assert faded["UAVG"] > original["UAVG"] + 4 and faded["VAVG"] > original["VAVG"] + 4
    # Restored colors are much closer to the original than the faded ones.
    assert color_distance(restored, original) < color_distance(faded, original) / 2
    # Contrast is back.
    assert restored["YHIGH"] - restored["YLOW"] > (faded["YHIGH"] - faded["YLOW"]) + 25


def test_black_point_fixes_milky_blacks(color_clips, tmp_path):
    out = tmp_path / "blacks.mp4"
    run_cli(str(color_clips["milky"]), "-o", str(out), "--color", "--set", "color.black_point=0.12", *COLOR_ONLY)
    original, milky, fixed = (signal_stats(p) for p in (color_clips["original"], color_clips["milky"], out))
    assert milky["YLOW"] > original["YLOW"] + 15
    assert fixed["YLOW"] == pytest.approx(original["YLOW"], abs=6)


def test_saturation_boost(color_clips, tmp_path):
    out = tmp_path / "saturated.mp4"
    run_cli(str(color_clips["original"]), "-o", str(out), "--saturation", "1.4", *COLOR_ONLY)
    assert signal_stats(out)["SATAVG"] > signal_stats(color_clips["original"])["SATAVG"] * 1.25


def test_white_balance_filters_encode(color_clips, tmp_path):
    # grayworld works in 32-bit float RGB; make sure that still encodes, and
    # that a warm temperature really warms (more red, less blue).
    warm = tmp_path / "warm.mp4"
    run_cli(str(color_clips["original"]), "-o", str(warm), "--white-balance", "4000", *COLOR_ONLY)
    gray = tmp_path / "grayworld.mp4"
    run_cli(str(color_clips["original"]), "-o", str(gray), "--white-balance", "grayworld", *COLOR_ONLY)
    base, warmed = signal_stats(color_clips["original"]), signal_stats(warm)
    assert warmed["VAVG"] > base["VAVG"] + 3
    assert warmed["UAVG"] < base["UAVG"] - 3
    assert gray.stat().st_size > 0
