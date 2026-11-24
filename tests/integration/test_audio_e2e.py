"""Audio cleanup and loudness normalization on generated tape-like audio.

The noisy clip has a quiet 440 Hz tone for the first half and only noise for
the second: hiss (white noise) plus 30 Hz rumble. Comparing the level of the
two halves gives a signal-to-noise ratio that normalization gain cannot fake,
so it shows what the cleanup filters actually removed. Measured with FFmpeg
9.1: source 9.7 dB, VHS preset 18.7 dB (band filters ~6 dB, afftdn ~3 dB).
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from tests.integration.helpers import FFMPEG, ffmpeg, ffprobe_json, requires_ffmpeg, run_cli, stream

pytestmark = requires_ffmpeg

SECONDS = 6
HALF = SECONDS / 2
VIDEO = ["-f", "lavfi", "-i", f"testsrc2=size=160x120:rate=25:duration={SECONDS}"]
# Audio-only runs: leave the video alone so the tests stay fast and focused.
AUDIO_ONLY = ["--deinterlace", "off", "--denoise", "off", "--no-color", "--crop", "off"]


def _clip(path: Path, audio_graph: str) -> Path:
    ffmpeg(
        *VIDEO,
        "-filter_complex", audio_graph,
        "-map", "0:v", "-map", "[a]",
        "-c:v", "huffyuv", "-c:a", "pcm_s16le", "-ar", "44100",
        str(path),
    )
    return path


@pytest.fixture(scope="module")
def audio_clips(tmp_path_factory) -> dict[str, Path]:
    folder = tmp_path_factory.mktemp("audio")
    # sine's own amplitude is 1/8, so the tone peaks at 0.0375 (about -34 LUFS overall).
    tone = f"sine=frequency=440:sample_rate=44100:duration={SECONDS},volume='if(lt(t,{HALF}),0.3,0)':eval=frame"
    hiss = f"anoisesrc=color=white:sample_rate=44100:amplitude=0.01:duration={SECONDS}"
    rumble = f"sine=frequency=30:sample_rate=44100:duration={SECONDS},volume=0.08"
    noisy = _clip(folder / "noisy.avi", f"{tone}[t];{hiss}[n];{rumble}[r];[t][n][r]amix=inputs=3:normalize=0[a]")
    silent = _clip(folder / "silent.avi", f"anullsrc=r=44100:cl=mono,atrim=duration={SECONDS}[a]")
    return {"noisy": noisy, "silent": silent}


def _ffmpeg_stderr(*args: str) -> str:
    return subprocess.run(
        [FFMPEG, "-hide_banner", "-nostdin", *args, "-f", "null", "-"],
        check=True, capture_output=True, text=True,
    ).stderr


def integrated_loudness(path: Path) -> float:
    stderr = _ffmpeg_stderr("-i", str(path), "-vn", "-af", "ebur128")
    return float(re.findall(r"I:\s+(-?[\d.]+) LUFS", stderr)[-1])


def rms_db(path: Path, start: float, duration: float) -> float:
    stderr = _ffmpeg_stderr("-ss", str(start), "-t", str(duration), "-i", str(path), "-vn", "-af", "astats")
    return float(re.findall(r"RMS level dB:\s+(-?[\d.]+)", stderr)[-1])


def snr_db(path: Path) -> float:
    # Skip the edges: filters and the encoder need a moment to settle.
    return rms_db(path, 0.5, HALF - 1) - rms_db(path, HALF + 0.5, HALF - 1)


def test_loudness_reaches_target(audio_clips, tmp_path):
    src = audio_clips["noisy"]
    assert integrated_loudness(src) < -30  # a quiet tape
    out = tmp_path / "loud.mp4"
    output = run_cli(str(src), "-o", str(out), *AUDIO_ONLY, "--loudnorm")
    assert integrated_loudness(out) == pytest.approx(-16, abs=0.5)
    assert int(stream(ffprobe_json(out), "audio")["sample_rate"]) == 44100  # back from loudnorm's 192 kHz


def test_custom_loudness_target(audio_clips, tmp_path):
    out = tmp_path / "broadcast.mp4"
    output = run_cli(str(audio_clips["noisy"]), "-o", str(out), *AUDIO_ONLY, "--target-lufs", "-23")
    assert integrated_loudness(out) == pytest.approx(-23, abs=0.5)


def test_vhs_audio_cleanup_improves_signal_to_noise(audio_clips, tmp_path):
    src = audio_clips["noisy"]
    plain, cleaned = tmp_path / "plain.mp4", tmp_path / "cleaned.mp4"
    run_cli(str(src), "-o", str(plain), *AUDIO_ONLY)
    output = run_cli(str(src), "-o", str(cleaned), "--preset", "vhs", *AUDIO_ONLY)
    before, after = snr_db(plain), snr_db(cleaned)
    assert after > before + 6, (before, after)  # rumble and hiss clearly reduced


def test_silent_track_is_kept_without_normalization(audio_clips, tmp_path):
    out = tmp_path / "silent.mp4"
    output = run_cli(str(audio_clips["silent"]), "-o", str(out), "--preset", "vhs", *AUDIO_ONLY)
    assert "skipping loudness normalization" in " ".join(output.split())  # Rich wraps lines
    info = ffprobe_json(out)
    assert stream(info, "audio")
    assert float(info["format"]["duration"]) == pytest.approx(SECONDS, abs=0.2)


def test_audio_stays_in_sync_with_video(audio_clips, tmp_path):
    out = tmp_path / "sync.mp4"
    output = run_cli(str(audio_clips["noisy"]), "-o", str(out), "--preset", "vhs", *AUDIO_ONLY)
    info = ffprobe_json(out)
    video, audio = stream(info, "video"), stream(info, "audio")
    assert float(audio["duration"]) == pytest.approx(float(video["duration"]), abs=0.1)
    assert float(audio["start_time"]) == pytest.approx(float(video["start_time"]), abs=0.05)


def test_measurement_is_kept_and_reused(audio_clips, tmp_path):
    out = tmp_path / "keep.mp4"
    args = [str(audio_clips["noisy"]), "-o", str(out), *AUDIO_ONLY, "--loudnorm", "--keep-temp", "-y"]
    run_cli(*args)
    cached = list((tmp_path / ".vrestore-work" / "keep").glob("loudness-*.json"))
    assert len(cached) == 1
    assert "Reusing loudness measurement" in run_cli(*args, "-v")


def test_dry_run_prints_measure_pass(audio_clips, tmp_path):
    out = tmp_path / "dry.mp4"
    output = run_cli(str(audio_clips["noisy"]), "-o", str(out), *AUDIO_ONLY, "--loudnorm", "--dry-run")
    assert "# Audio: measure loudness" in output
    assert "ebur128=peak=true" in output
    assert not out.exists()
