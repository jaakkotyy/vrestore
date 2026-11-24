"""Upscaling end to end: the chunk engine, resume, geometry and color.

Most tests use a stand-in for realesrgan-ncnn-vulkan (fake_esrgan.py, which
scales with FFmpeg), so they need no GPU and can simulate a crash on a chosen
chunk. The tests marked `gpu` run the real binary when it is installed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.integration.helpers import (
    FFMPEG,
    FFPROBE,
    count_frames,
    ffmpeg,
    ffprobe_json,
    invoke_cli,
    luma_averages,
    requires_ffmpeg,
    run_cli,
    stream,
)
from vrestore.config import ToolsConfig
from vrestore.errors import ToolNotFoundError
from vrestore.tools import resolve_realesrgan

pytestmark = requires_ffmpeg

FAKE_MODELS = ["realesr-animevideov3-x2", "realesr-animevideov3-x4", "realesrgan-x4plus"]  # no x3: see below
SECONDS = 4
FRAMES = SECONDS * 25
CHUNK = 30  # -> chunks of 30, 30, 30, 10
PLAIN = ["--preset", "default", "--denoise", "off"]


def _real_esrgan():
    try:
        return resolve_realesrgan(ToolsConfig())
    except ToolNotFoundError:
        return None


REAL_ESRGAN = _real_esrgan()
requires_gpu = pytest.mark.skipif(REAL_ESRGAN is None, reason="realesrgan-ncnn-vulkan not installed")


@pytest.fixture(scope="module")
def fake_esrgan(tmp_path_factory) -> Path:
    """A folder laid out like the Real-ESRGAN download, with the stand-in as the program."""
    folder = tmp_path_factory.mktemp("fake-esrgan")
    script = Path(__file__).with_name("fake_esrgan.py")
    if os.name == "nt":
        exe = folder / "realesrgan-ncnn-vulkan.cmd"
        exe.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    else:
        exe = folder / "realesrgan-ncnn-vulkan"
        exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        exe.chmod(0o755)
    models = folder / "models"
    models.mkdir()
    for name in FAKE_MODELS:
        (models / f"{name}.param").write_text("fake", encoding="utf-8")
        (models / f"{name}.bin").write_text("fake", encoding="utf-8")
    return exe


@pytest.fixture
def esrgan_log(monkeypatch, tmp_path) -> Path:
    log = tmp_path / "esrgan.log"
    monkeypatch.setenv("FAKE_ESRGAN_FFMPEG", FFMPEG)
    monkeypatch.setenv("FAKE_ESRGAN_LOG", str(log))
    monkeypatch.delenv("FAKE_ESRGAN_FAIL", raising=False)
    return log


def calls(log: Path) -> list[str]:
    return log.read_text(encoding="utf-8").split("\n")[:-1] if log.exists() else []


@pytest.fixture(scope="module")
def clip(tmp_path_factory) -> Path:
    """Progressive PAL-like SD: 352x288 with 16:15 pixels, 25 fps, with a tone."""
    path = tmp_path_factory.mktemp("upscale") / "home video.avi"
    ffmpeg(
        "-f", "lavfi", "-i", f"testsrc2=size=352x288:rate=25:duration={SECONDS}",
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={SECONDS}",
        "-vf", "gblur=sigma=1.5,setsar=16/15,format=yuv422p",
        "-c:v", "huffyuv", "-c:a", "pcm_s16le", str(path),
    )
    return path


def upscale_args(clip: Path, out: Path, exe: Path, *extra: str) -> list[str]:
    return [str(clip), "-o", str(out), *PLAIN, "--upscale", "2", "--chunk-frames", str(CHUNK),
            "--realesrgan", str(exe), *extra]


# --------------------------------------------------------------------------- engine


def test_gpu_denoise_before_upscale(clip, fake_esrgan, esrgan_log, tmp_path):
    from tests.integration.test_denoise_vulkan_e2e import VULKAN_PROBLEM

    if VULKAN_PROBLEM is not None:
        pytest.skip(f"nlmeans_vulkan unavailable: {VULKAN_PROBLEM}")
    out = tmp_path / "denoised.mp4"
    # The frame extraction for Real-ESRGAN runs nlmeans_vulkan, so it needs the device too.
    run_cli(*upscale_args(clip, out, fake_esrgan, "--denoise", "medium", "--denoise-method", "nlmeans",
                          "--denoise-device", "vulkan"))
    assert count_frames(out) == FRAMES


def test_preview_with_upscale(clip, fake_esrgan, esrgan_log, tmp_path):
    out = tmp_path / "preview.mp4"
    run_cli(*upscale_args(clip, out, fake_esrgan, "--preview", "1", "--duration", "2"))
    video = stream(ffprobe_json(out), "video")
    # 352 * 16/15 * 2 = 750.9 -> 750 wide restored; the original is scaled to the same size.
    assert (video["width"], video["height"]) == (750 + 750, 576)
    assert count_frames(out) == 50
    assert len(calls(esrgan_log)) == 2  # only the 50 preview frames were upscaled (chunks of 30 + 20)


def test_chunked_upscale_end_to_end(clip, fake_esrgan, esrgan_log, tmp_path):
    out = tmp_path / "up.mp4"
    run_cli(*upscale_args(clip, out, fake_esrgan))
    info = ffprobe_json(out)
    video, audio = stream(info, "video"), stream(info, "audio")
    # 352x288 at 16:15 -> 2x -> square pixels: 704 * 16/15 = 751 -> 750 (even)
    assert (video["width"], video["height"]) == (750, 576)
    assert video.get("sample_aspect_ratio", "1:1") == "1:1"
    assert count_frames(out) == FRAMES
    assert float(video["duration"]) == pytest.approx(SECONDS, abs=0.05)
    assert float(audio["duration"]) == pytest.approx(SECONDS, abs=0.05)
    assert [c.split()[0] for c in calls(esrgan_log)] == ["in-00000", "in-00001", "in-00002", "in-00003"]
    assert not (tmp_path / ".vrestore-work").exists()  # temporary files removed after success


def test_resume_after_crash_upscales_only_the_rest(clip, fake_esrgan, esrgan_log, tmp_path, monkeypatch):
    reference = tmp_path / "reference.mp4"
    run_cli(*upscale_args(clip, reference, fake_esrgan))
    esrgan_log.unlink()

    out = tmp_path / "resumed.mp4"
    monkeypatch.setenv("FAKE_ESRGAN_FAIL", "in-00002")
    crashed = invoke_cli(*upscale_args(clip, out, fake_esrgan))
    assert crashed.exit_code == 1
    assert "simulated" in crashed.output  # the tool's own error message is shown
    assert not out.exists()
    (manifest,) = (tmp_path / ".vrestore-work" / "resumed").glob("upscale-*/manifest.json")
    assert json.loads(manifest.read_text())["counts"] == [CHUNK, CHUNK]

    monkeypatch.delenv("FAKE_ESRGAN_FAIL")
    esrgan_log.unlink()
    output = run_cli(*upscale_args(clip, out, fake_esrgan))
    assert "Resuming the upscale: 2 chunk(s), 60 frames already done" in " ".join(output.split())
    assert [c.split()[0] for c in calls(esrgan_log)] == ["in-00002", "in-00003"]
    # No frame lost or doubled at the seam: the result matches an uninterrupted run.
    assert count_frames(out) == FRAMES
    assert luma_averages(out) == pytest.approx(luma_averages(reference), abs=0.5)


def test_finished_upscale_is_reused(clip, fake_esrgan, esrgan_log, tmp_path):
    out = tmp_path / "keep.mp4"
    run_cli(*upscale_args(clip, out, fake_esrgan, "--keep-temp"))
    first = len(calls(esrgan_log))
    output = run_cli(*upscale_args(clip, out, fake_esrgan, "--keep-temp", "-y"))
    assert "Reusing 100 upscaled frames" in " ".join(output.split())
    assert len(calls(esrgan_log)) == first  # Real-ESRGAN not run again


def test_changed_settings_upscale_again(clip, fake_esrgan, esrgan_log, tmp_path):
    out = tmp_path / "change.mp4"
    run_cli(*upscale_args(clip, out, fake_esrgan, "--keep-temp"))
    run_cli(*upscale_args(clip, out, fake_esrgan, "--keep-temp", "-y", "--denoise", "light"))
    assert len(calls(esrgan_log)) == 8  # different filters before the upscale -> new frames


def test_x4plus_at_2x_runs_at_4x_then_scales_down(clip, fake_esrgan, esrgan_log, tmp_path):
    out = tmp_path / "x4plus.mp4"
    run_cli(*upscale_args(clip, out, fake_esrgan, "--upscale-model", "realesrgan-x4plus", "--duration", "1"))
    assert calls(esrgan_log)[0].split()[1:] == ["realesrgan-x4plus", "4"]
    video = stream(ffprobe_json(out), "video")
    assert (video["width"], video["height"]) == (750, 576)


def test_keeps_non_square_pixels_when_asked(clip, fake_esrgan, esrgan_log, tmp_path):
    out = tmp_path / "sar.mp4"
    run_cli(*upscale_args(clip, out, fake_esrgan, "--duration", "1", "--set", "upscale.square_pixels=false"))
    video = stream(ffprobe_json(out), "video")
    assert (video["width"], video["height"], video["sample_aspect_ratio"]) == (704, 576, "16:15")


def test_upscale_then_film_frame_rate(clip, fake_esrgan, esrgan_log, tmp_path):
    # Retime 25 -> 18 fps before the upscale (fewer frames to upscale), back to 25 after it.
    out = tmp_path / "film.mp4"
    run_cli(*upscale_args(clip, out, fake_esrgan, "--film-fps", "18", "--speed-fix", "retime"))
    video, audio = stream(ffprobe_json(out), "video"), stream(ffprobe_json(out), "audio")
    assert video["r_frame_rate"] == "25/1"
    assert float(video["duration"]) == pytest.approx(SECONDS * 25 / 18, abs=0.1)
    assert float(audio["duration"]) == pytest.approx(float(video["duration"]), abs=0.1)
    assert [c.split()[0] for c in calls(esrgan_log)] == ["in-00000", "in-00001", "in-00002", "in-00003"]


# --------------------------------------------------------------------------- color


def _rgb(path: Path, matrix: str) -> bytes:
    return subprocess.run(
        [FFMPEG, "-v", "error", "-i", str(path), "-frames:v", "1", "-vf",
         f"scale=48:36:flags=area:in_color_matrix={matrix},format=rgb24", "-f", "rawvideo", "-"],
        check=True, capture_output=True,
    ).stdout


def _flat_difference(ref: bytes, other: bytes, w: int = 48, h: int = 36) -> float:
    """Mean RGB difference where the reference is flat (away from bar edges)."""
    def px(buf: bytes, x: int, y: int) -> bytes:
        return buf[(y * w + x) * 3 : (y * w + x) * 3 + 3]

    total, count = 0.0, 0
    for y in range(1, h - 1):
        for x in range(1, w - 1):
            c = px(ref, x, y)
            if all(max(abs(a - b) for a, b in zip(px(ref, x + i, y + j), c)) <= 2
                   for i in (-1, 0, 1) for j in (-1, 0, 1)):
                total += sum(abs(a - b) for a, b in zip(c, px(other, x, y))) / 3
                count += 1
    return total / count


def test_sd_to_hd_converts_to_bt709_and_keeps_colors(fake_esrgan, esrgan_log, tmp_path):
    bars, out = tmp_path / "bars.avi", tmp_path / "bars.mp4"
    ffmpeg("-f", "lavfi", "-i", "smptehdbars=size=720x576:rate=25:duration=1", "-vf", "format=yuv422p",
           "-c:v", "huffyuv", str(bars))
    run_cli(str(bars), "-o", str(out), *PLAIN, "--upscale", "2", "--realesrgan", str(fake_esrgan))
    video = stream(ffprobe_json(out), "video")
    assert (video["width"], video["height"]) == (1440, 1152)
    assert (video["color_space"], video["color_primaries"], video["color_transfer"]) == ("bt709",) * 3
    ref = _rgb(bars, "bt601")
    right, wrong = _flat_difference(ref, _rgb(out, "bt709")), _flat_difference(ref, _rgb(out, "bt601"))
    # Measured: 0.66 decoded as tagged, 2.85 with the SD matrix (gray bars dilute
    # the second number: the matrix only matters for colors).
    assert right < 1.0
    assert wrong > 3 * right  # sanity check: the measurement does see a wrong matrix


def test_sd_output_keeps_sd_tags(clip, fake_esrgan, esrgan_log, tmp_path):
    out = tmp_path / "sd.mp4"
    run_cli(*upscale_args(clip, out, fake_esrgan, "--duration", "1"))
    video = stream(ffprobe_json(out), "video")
    assert (video["color_space"], video["color_primaries"]) == ("bt470bg", "bt470bg")  # 576 lines: still SD


# --------------------------------------------------------------------------- errors and dry run


def test_missing_model_is_explained(clip, fake_esrgan, esrgan_log, tmp_path):
    result = invoke_cli(*upscale_args(clip, tmp_path / "x3.mp4", fake_esrgan), "--upscale", "3")
    assert result.exit_code == 1
    text = " ".join(result.output.split())
    assert "realesr-animevideov3-x3" in text and "Models there:" in text


def test_missing_binary_is_an_error_but_dry_run_still_plans(clip, tmp_path):
    missing = tmp_path / "nowhere" / "realesrgan-ncnn-vulkan.exe"
    args = [str(clip), "-o", str(tmp_path / "m.mp4"), *PLAIN, "--upscale", "2", "--realesrgan", str(missing)]
    result = invoke_cli(*args)
    assert result.exit_code == 1 and "not found" in result.output
    dry = invoke_cli(*args, "--dry-run")
    assert dry.exit_code == 0, dry.output
    assert "# Upscale: Real-ESRGAN (per chunk)" in dry.output


def test_dry_run_prints_every_kind_of_command(clip, fake_esrgan, esrgan_log, tmp_path):
    output = run_cli(*upscale_args(clip, tmp_path / "dry.mp4", fake_esrgan, "--dry-run"))
    for header in ("Upscale: decode frames", "Upscale: Real-ESRGAN (per chunk)",
                   "Upscale: encode chunk (per chunk)", "Render (encode)"):
        assert f"# {header}" in output
    assert "-f concat" in output
    assert calls(esrgan_log) == []
    assert not (tmp_path / ".vrestore-work").exists()


# --------------------------------------------------------------------------- real Real-ESRGAN


@requires_gpu
def test_real_esrgan_2x(clip, tmp_path):
    out = tmp_path / "real.mp4"
    run_cli(str(clip), "-o", str(out), *PLAIN, "--upscale", "2", "--chunk-frames", "20", "--duration", "2")
    video = stream(ffprobe_json(out), "video")
    assert (video["width"], video["height"]) == (750, 576)
    assert count_frames(out) == 50


@requires_gpu
def test_real_esrgan_x4plus_at_2x(clip, tmp_path):
    out = tmp_path / "real-x4plus.mp4"
    run_cli(str(clip), "-o", str(out), *PLAIN, "--upscale", "2", "--upscale-model", "realesrgan-x4plus",
            "--duration", "0.2")
    video = stream(ffprobe_json(out), "video")
    assert (video["width"], video["height"]) == (750, 576)
    assert count_frames(out) == 5
