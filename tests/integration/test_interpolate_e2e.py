"""Frame interpolation on generated clips, checked against real in-between frames."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from tests.integration.helpers import (
    FFMPEG,
    count_frames,
    ffmpeg,
    ffprobe_json,
    luma_averages,
    requires_ffmpeg,
    run_cli,
    stream,
)

pytestmark = requires_ffmpeg

SECONDS = 3
PLAIN = ["--preset", "default", "--denoise", "off"]


@pytest.fixture(scope="module")
def pan(tmp_path_factory) -> dict[str, Path]:
    """A 50 fps camera pan (ground truth) and the same at 25 fps (every other frame), with audio."""
    folder = tmp_path_factory.mktemp("interp")
    truth, half = folder / "truth50.avi", folder / "pan25.avi"
    ffmpeg("-f", "lavfi", "-i", f"testsrc2=size=1000x700:rate=50:duration={SECONDS}",
           "-vf", "crop=352:288:x='40+t*90':y='20+t*40',gblur=sigma=0.8,format=yuv420p",
           "-c:v", "huffyuv", str(truth))
    ffmpeg("-i", str(truth), "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={SECONDS}",
           "-vf", "select='not(mod(n,2))',setpts=N/25/TB", "-r", "25",
           "-c:v", "huffyuv", "-c:a", "pcm_s16le", str(half))
    return {"truth": truth, "half": half}


def in_between_psnr(path: Path, truth: Path) -> float:
    """PSNR of the made-up frames (odd frames) against the real ones."""
    err = subprocess.run(
        [FFMPEG, "-hide_banner", "-i", str(path), "-i", str(truth), "-filter_complex",
         "[0]format=yuv420p,select='mod(n,2)'[a];[1]select='mod(n,2)'[b];[a][b]psnr", "-f", "null", "-"],
        capture_output=True, text=True, check=True,
    ).stderr
    return float(re.search(r"average:([\d.]+)", err).group(1))


def test_25p_to_50p_with_real_in_between_frames(pan, tmp_path):
    out, repeated = tmp_path / "smooth.mp4", tmp_path / "repeated.mp4"
    run_cli(str(pan["half"]), "-o", str(out), *PLAIN, "--interpolate", "double", "--crf", "10")
    info = ffprobe_json(out)
    video, audio = stream(info, "video"), stream(info, "audio")
    assert video["r_frame_rate"] == "50/1"
    # minterpolate ends at the last input frame: at most one frame short.
    assert count_frames(out) in (2 * 25 * SECONDS - 1, 2 * 25 * SECONDS)
    assert float(video["duration"]) == pytest.approx(SECONDS, abs=0.05)
    assert float(audio["duration"]) == pytest.approx(SECONDS, abs=0.05)

    # Baseline: the same 50 fps made by repeating frames.
    ffmpeg("-i", str(pan["half"]), "-vf", "fps=50", "-c:v", "libx264", "-crf", "10", str(repeated))
    smooth, baseline = in_between_psnr(out, pan["truth"]), in_between_psnr(repeated, pan["truth"])
    # Measured: 32.4 dB interpolated, 27.8 blended, 24.8 repeated.
    assert smooth > baseline + 5, (smooth, baseline)


def test_blend_mode_is_between_repeat_and_motion(pan, tmp_path):
    out = tmp_path / "blend.mp4"
    run_cli(str(pan["half"]), "-o", str(out), *PLAIN, "--interpolate", "50", "--interpolate-mode", "blend",
            "--crf", "10")
    assert 25 < in_between_psnr(out, pan["truth"]) < 30


def test_film_speed_fix_with_interpolation(pan, tmp_path):
    # A frame-by-frame scan at 25 fps of 18 fps film: retime to 18, then
    # interpolate up to 50 instead of repeating frames to 25.
    out = tmp_path / "film.mp4"
    run_cli(str(pan["half"]), "-o", str(out), *PLAIN, "--film-fps", "18", "--speed-fix", "retime",
            "--interpolate", "double")
    info = ffprobe_json(out)
    video, audio = stream(info, "video"), stream(info, "audio")
    length = SECONDS * 25 / 18
    assert video["r_frame_rate"] == "50/1"
    assert float(video["duration"]) == pytest.approx(length, abs=0.06)
    assert float(audio["duration"]) == pytest.approx(length, abs=0.06)


@pytest.fixture(scope="module")
def cut(tmp_path_factory) -> Path:
    """25 fps: two seconds of a bright scene, then a hard cut to a dark scene."""
    path = tmp_path_factory.mktemp("cut") / "cut.avi"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=352x288:rate=25:duration=2",
           "-f", "lavfi", "-i", "mandelbrot=size=352x288:rate=25,trim=duration=2",
           "-filter_complex", "[0]eq=brightness=0.25[a];[1]eq=brightness=-0.2,format=yuv420p[b];"
           "[a]format=yuv420p[a2];[a2][b]concat=n=2:v=1[v]",
           "-map", "[v]", "-c:v", "huffyuv", str(path))
    return path


def mixed_frames_at_cut(path: Path) -> int:
    """Frames near the cut whose brightness belongs to neither scene (a morph of both)."""
    luma = luma_averages(path)
    jumps = [abs(b - a) for a, b in zip(luma, luma[1:])]
    i = max(range(len(jumps)), key=jumps.__getitem__)  # somewhere inside the cut
    bright, dark = luma[i - 4], luma[i + 5]  # clearly inside each scene
    window = luma[i - 2 : i + 4]
    return sum(1 for y in window if min(abs(y - bright), abs(y - dark)) > 10)


def test_scene_cut_is_not_morphed(cut, tmp_path):
    detected, morphed = tmp_path / "scd.mp4", tmp_path / "noscd.mp4"
    run_cli(str(cut), "-o", str(detected), *PLAIN, "--interpolate", "double")
    run_cli(str(cut), "-o", str(morphed), *PLAIN, "--interpolate", "double", "--set", "interpolate.scene_threshold=0")
    assert mixed_frames_at_cut(detected) == 0  # every frame belongs to one of the two shots
    assert mixed_frames_at_cut(morphed) >= 1  # without detection, the shots are blended at the cut
