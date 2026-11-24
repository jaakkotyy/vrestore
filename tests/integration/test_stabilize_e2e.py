"""Step 3 integration tests: two-pass vid.stab on a synthetic shaky clip."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from statistics import mean

import pytest

from tests.integration.helpers import FFMPEG, ffmpeg, requires_ffmpeg, run_cli

pytestmark = requires_ffmpeg


@pytest.fixture(scope="session")
def shaky(tmp_path_factory) -> Path:
    # A soft test pattern seen through a window that jumps up to ±16 px per frame.
    path = tmp_path_factory.mktemp("stab") / "shaky.avi"
    ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=size=400x300:rate=25:duration=4",
        "-vf", "gblur=sigma=1.5,crop=352:264:24+16*sin(n*1.9):18+12*cos(n*2.3)",
        "-c:v", "huffyuv", str(path),
    )
    return path


def frame_difference(path: Path) -> float:
    """Mean absolute luma difference between consecutive frames."""
    proc = subprocess.run(
        [FFMPEG, "-hide_banner", "-nostdin", "-i", str(path), "-vf",
         "format=gray,tblend=all_mode=difference,signalstats,metadata=mode=print:key=lavfi.signalstats.YAVG",
         "-an", "-f", "null", "-"],
        check=True, capture_output=True, text=True,
    )
    return mean(float(v) for v in re.findall(r"YAVG=([\d.]+)", proc.stderr))


@pytest.fixture
def out_dir(tmp_path) -> Path:
    folder = tmp_path / "with space"  # the transforms path ends up inside a filter option
    folder.mkdir()
    return folder


def test_stabilization_reduces_shake_and_cleans_up(shaky, out_dir):
    out = out_dir / "stable.mp4"
    run_cli(str(shaky), "-o", str(out), "--stabilize", "--denoise", "off")
    before, after = frame_difference(shaky), frame_difference(out)
    assert after < before / 2, f"frame difference {before:.1f} -> {after:.1f}"
    assert not (out_dir / ".vrestore-work").exists()


def test_analysis_is_kept_and_reused(shaky, out_dir):
    out = out_dir / "stable.mp4"
    run_cli(str(shaky), "-o", str(out), "--stabilize", "--denoise", "off", "--keep-temp")
    [transforms] = (out_dir / ".vrestore-work" / "stable").glob("stabilize-*.trf")
    assert transforms.stat().st_size > 0

    output = run_cli(str(shaky), "-o", str(out), "--stabilize", "--denoise", "off", "-y", "--verbose")
    assert "Reusing motion analysis" in output
    assert "vidstabdetect" not in output.split("Reusing motion analysis")[1]  # no second analysis pass


def test_dry_run_prints_both_passes(shaky, out_dir):
    output = run_cli(str(shaky), "-o", str(out_dir / "x.mp4"), "--stabilize", "--dry-run")
    assert "# Stabilize: analyze motion" in output
    assert "vidstabdetect=result=" in output
    assert "vidstabtransform=input=" in output
    assert not (out_dir / ".vrestore-work").exists()
