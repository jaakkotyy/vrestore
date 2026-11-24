"""--preview end to end: geometry, sync of the two sides, labels and output naming."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from tests.integration.helpers import FFMPEG, count_frames, ffmpeg, ffprobe_json, requires_ffmpeg, run_cli, stream

pytestmark = requires_ffmpeg

SECONDS = 14
PLAIN = ["--preset", "default", "--denoise", "off"]
NO_LABELS = ["--set", "preview.labels=false"]


@pytest.fixture(scope="module")
def clip(tmp_path_factory) -> Path:
    """Progressive, square pixels, 25 fps, moving picture with a tone."""
    path = tmp_path_factory.mktemp("preview") / "home video.avi"
    ffmpeg("-f", "lavfi", "-i", f"testsrc2=size=352x288:rate=25:duration={SECONDS}",
           "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={SECONDS}",
           "-vf", "format=yuv420p", "-c:v", "huffyuv", "-c:a", "pcm_s16le", str(path))
    return path


@pytest.fixture(scope="module")
def tape(tmp_path_factory) -> Path:
    """Interlaced PAL-like tape: 720x576 TFF with 16:15 pixels and a tone."""
    path = tmp_path_factory.mktemp("tape") / "tape.avi"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=720x576:rate=50:duration=6",
           "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=6",
           "-vf", "tinterlace=mode=interleave_top,setfield=tff,setsar=16/15,format=yuv420p",
           "-c:v", "huffyuv", "-c:a", "pcm_s16le", str(path))
    return path


def sides_psnr(path: Path, region: str = "") -> float:
    """PSNR of the left half against the right half (both sides must be the same width)."""
    crop = f",crop={region}" if region else ""
    err = subprocess.run(
        [FFMPEG, "-hide_banner", "-i", str(path), "-filter_complex",
         f"[0]split[a][b];[a]crop=iw/2:ih:0:0{crop}[l];[b]crop=iw/2:ih:iw/2:0{crop}[r];[l][r]psnr",
         "-f", "null", "-"],
        capture_output=True, text=True, check=True,
    ).stderr
    value = re.search(r"average:([\d.]+|inf)", err).group(1)
    return float(value)


def test_default_name_size_and_length(clip, tmp_path):
    source = tmp_path / clip.name
    source.write_bytes(clip.read_bytes())
    run_cli(str(source), *PLAIN, "--preview", "0:02")
    out = tmp_path / "home video-preview-00-02.mp4"
    info = ffprobe_json(out)
    video, audio = stream(info, "video"), stream(info, "audio")
    assert (video["width"], video["height"]) == (2 * 352, 288)
    assert count_frames(out) == 250  # 10 s at 25 fps
    assert float(audio["duration"]) == pytest.approx(10, abs=0.05)

    # A second preview from the same place keeps the first one.
    run_cli(str(source), *PLAIN, "--preview", "0:02", "--duration", "3", "--denoise", "strong")
    second = tmp_path / "home video-preview-00-02-2.mp4"
    assert count_frames(second) == 75 and out.exists()


def test_both_sides_show_the_same_moment(clip, tmp_path):
    out = tmp_path / "same.mp4"
    run_cli(str(clip), "-o", str(out), *PLAIN, *NO_LABELS, "--preview", "5", "--duration", "2")
    # Nothing restores the right side, so it matches the left except for encoding.
    assert sides_psnr(out) > 40


def test_original_side_is_retimed_with_the_film_speed_fix(clip, tmp_path):
    # 18 fps film scanned at 25: the restored side is slowed down to 18/25 of the
    # speed; the original side must be slowed too, or the two drift apart.
    out = tmp_path / "film.mp4"
    run_cli(str(clip), "-o", str(out), *PLAIN, *NO_LABELS, "--film-fps", "18", "--speed-fix", "retime",
            "--preview", "2", "--duration", "4")
    info = ffprobe_json(out)
    assert float(stream(info, "video")["duration"]) == pytest.approx(4 * 25 / 18, abs=0.1)
    assert float(stream(info, "audio")["duration"]) == pytest.approx(4 * 25 / 18, abs=0.1)
    assert sides_psnr(out) > 35


def test_labels_are_drawn(clip, tmp_path):
    plain, labelled = tmp_path / "plain.mp4", tmp_path / "labelled.mp4"
    run_cli(str(clip), "-o", str(plain), *PLAIN, *NO_LABELS, "--preview", "5", "--duration", "1")
    output = run_cli(str(clip), "-o", str(labelled), *PLAIN, "--preview", "5", "--duration", "1")
    if "no labels" in output:
        pytest.skip("no label font on this system")
    assert sides_psnr(plain, "80:30:0:0") > 40  # the top-left corners match without labels...
    assert sides_psnr(labelled, "80:30:0:0") < 25  # ...but say "Original" / "Restored" with them


def test_interlaced_tape_with_vhs_preset(tape, tmp_path):
    out = tmp_path / "tape.mp4"
    run_cli(str(tape), "-o", str(out), "--preset", "vhs", "--deinterlace", "on", "--preview", "1",
            "--duration", "2")
    video = stream(ffprobe_json(out), "video")
    assert video["r_frame_rate"] == "50/1"  # double-rate deinterlacing on the restored side
    assert video.get("field_order", "progressive") == "progressive"
    assert video["sample_aspect_ratio"] == "1:1"
    assert video["height"] < 576  # the preset crops the edges; the original is scaled to match
    assert video["width"] >= 2 * 750
    assert count_frames(out) == 100
