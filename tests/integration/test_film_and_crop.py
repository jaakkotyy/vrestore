"""Step 2 integration tests: crop detection, film speed fix and deflicker."""

from __future__ import annotations

from pathlib import Path
from statistics import mean

import pytest

from tests.integration.helpers import (
    count_frames,
    ffmpeg,
    ffprobe_json,
    luma_averages,
    requires_ffmpeg,
    run_cli,
    stream,
)

pytestmark = requires_ffmpeg

AUDIO = ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration={d}"]


def _audio(seconds: float) -> list[str]:
    return [a.format(d=seconds) for a in AUDIO]


@pytest.fixture(scope="session")
def film_clips(tmp_path_factory) -> dict[str, Path]:
    folder = tmp_path_factory.mktemp("film")
    clips = {
        "bordered": folder / "bordered.avi",
        "scan25": folder / "scan25.avi",
        "projector": folder / "projector.avi",
        "flicker": folder / "flicker.avi",
    }
    # 320x240 picture inside a 352x288 frame with clean black borders (16 left, 24 top).
    ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=3",
        "-vf", "noise=alls=10:allf=t+u,pad=352:288:16:24:black,format=yuv422p",
        "-c:v", "huffyuv", str(clips["bordered"]),
    )
    # testsrc2's one-pixel horizontal edges fool idet into "interlaced"; a
    # slight blur makes it look like a (soft) optical film scan.
    soft = "gblur=sigma=1.5"
    # Frame-by-frame film scan saved at 25 fps (should play at 18), with audio.
    ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=2", *_audio(2),
        "-map", "0:v", "-map", "1:a", "-vf", soft,
        "-c:v", "huffyuv", "-c:a", "pcm_s16le", str(clips["scan25"]),
    )
    # Real-time projector capture: 18 fps film shown at 25 fps -> repeated frames.
    ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=18:duration=3",
        "-vf", f"{soft},fps=25", "-c:v", "huffyuv", str(clips["projector"]),
    )
    # Brightness jumps on every other frame, like uneven film exposure.
    ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=2",
        "-vf", rf"{soft},eq=brightness=0.08*mod(n\,2):eval=frame", "-c:v", "huffyuv", str(clips["flicker"]),
    )
    return clips


def video_info(path: Path) -> dict:
    return stream(ffprobe_json(path), "video")


def test_auto_crop_finds_black_borders(film_clips, tmp_path):
    out = tmp_path / "cropped.mp4"
    run_cli(str(film_clips["bordered"]), "-o", str(out), "--crop", "auto", "--denoise", "off")
    v = video_info(out)
    assert (v["width"], v["height"]) == (320, 240)


def test_auto_crop_plus_head_switching_edge(film_clips, tmp_path):
    out = tmp_path / "cropped.mp4"
    run_cli(str(film_clips["bordered"]), "-o", str(out), "--preset", "vhs", "--denoise", "off")
    v = video_info(out)
    assert (v["width"], v["height"]) == (320, 230)


def test_crop_pad_keeps_frame_size(film_clips, tmp_path):
    out = tmp_path / "padded.mp4"
    run_cli(str(film_clips["bordered"]), "-o", str(out), "--crop", "auto", "--set", "crop.fill=pad", "--denoise", "off")
    v = video_info(out)
    assert (v["width"], v["height"]) == (352, 288)


def test_retime_scan_to_film_speed(film_clips, tmp_path):
    out = tmp_path / "film18.mp4"
    run_cli(str(film_clips["scan25"]), "-o", str(out), "--preset", "film_super8",
            "--film-fps", "18", "--target-fps", "film", "--denoise", "off")
    info = ffprobe_json(out)
    v, a = stream(info, "video"), stream(info, "audio")
    assert v["avg_frame_rate"] == "18/1"
    expected = 2 * 25 / 18  # 50 frames shown at 18 fps
    assert float(v["duration"]) == pytest.approx(expected, abs=0.1)
    assert float(a["duration"]) == pytest.approx(expected, abs=0.1)  # audio slowed to match
    assert count_frames(out) == 50  # every scanned frame kept, none repeated


def test_retime_then_back_to_source_rate(film_clips, tmp_path):
    out = tmp_path / "film25.mp4"
    run_cli(str(film_clips["scan25"]), "-o", str(out), "--preset", "film_super8", "--film-fps", "18", "--denoise", "off")
    v = video_info(out)
    assert v["avg_frame_rate"] == "25/1"
    assert float(v["duration"]) == pytest.approx(2 * 25 / 18, abs=0.1)


def test_retime_with_deinterlacing_keeps_correct_length(film_clips, tmp_path):
    # Regression: double-rate deinterlacing before retime made the film twice as long.
    out = tmp_path / "film_deint.mp4"
    run_cli(str(film_clips["scan25"]), "-o", str(out), "--preset", "film_super8", "--film-fps", "18",
            "--target-fps", "film", "--deinterlace", "on", "--denoise", "off")
    assert count_frames(out) == 50
    assert float(video_info(out)["duration"]) == pytest.approx(2 * 25 / 18, abs=0.1)


def test_decimate_projector_capture(film_clips, tmp_path):
    out = tmp_path / "decimated.mp4"
    run_cli(str(film_clips["projector"]), "-o", str(out), "--preset", "film_super8",
            "--film-fps", "18", "--speed-fix", "decimate", "--target-fps", "film", "--denoise", "off")
    v = video_info(out)
    assert v["avg_frame_rate"] == "18/1"
    assert float(v["duration"]) == pytest.approx(3, abs=0.15)  # speed unchanged
    assert count_frames(out) == pytest.approx(54, abs=2)  # 3 s of unique 18 fps film frames


def test_deflicker_reduces_brightness_jumps(film_clips, tmp_path):
    def jumpiness(path: Path) -> float:
        luma = luma_averages(path)
        return mean(abs(a - b) for a, b in zip(luma, luma[1:]))

    out = tmp_path / "deflickered.mp4"
    run_cli(str(film_clips["flicker"]), "-o", str(out), "--deflicker", "--crop", "off", "--denoise", "off")
    before, after = jumpiness(film_clips["flicker"]), jumpiness(out)
    assert before > 10
    assert after < before / 3
