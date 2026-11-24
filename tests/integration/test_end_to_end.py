"""End-to-end tests on small synthetic clips generated with FFmpeg.

The interlaced clip mimics a tape capture: a moving test pattern at 50p with
noise, woven into 25i top-field-first, stored as HuffYUV in AVI with PCM audio.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from vrestore.cli import app
from vrestore.config import AnalysisConfig
from vrestore.ffmpeg.runner import SubprocessRunner
from vrestore.media import FieldOrder
from vrestore.probe import probe
from vrestore.tools import resolve_ffmpeg
from vrestore.config import ToolsConfig


def _find(name: str) -> str | None:
    env = os.environ.get(f"VRESTORE_{name.upper()}")
    return env if env and Path(env).is_file() else shutil.which(name)


FFMPEG = _find("ffmpeg")
FFPROBE = _find("ffprobe")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not (FFMPEG and FFPROBE), reason="ffmpeg/ffprobe not found"),
]

CLIP_SECONDS = 3
SIZE = "352x288"


def _ffmpeg(*args: str) -> None:
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def ffprobe_json(path: Path) -> dict:
    out = subprocess.run(
        [FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return json.loads(out)


def stream(info: dict, kind: str) -> dict:
    return next(s for s in info["streams"] if s["codec_type"] == kind)


@pytest.fixture(scope="session")
def clips(tmp_path_factory) -> dict[str, Path]:
    folder = tmp_path_factory.mktemp("clips")
    interlaced = folder / "tape capture.avi"  # space in the name on purpose
    progressive = folder / "progressive.avi"
    audio_src = ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={CLIP_SECONDS}"]
    _ffmpeg(
        "-f", "lavfi", "-i", f"testsrc2=size={SIZE}:rate=50:duration={CLIP_SECONDS}",
        *audio_src,
        "-filter_complex",
        "[0:v]noise=alls=12:allf=t+u,tinterlace=mode=interleave_top,setfield=tff,format=yuv422p[v]",
        "-map", "[v]", "-map", "1:a",
        "-c:v", "huffyuv", "-c:a", "pcm_s16le",
        str(interlaced),
    )
    _ffmpeg(
        "-f", "lavfi", "-i", f"testsrc2=size={SIZE}:rate=25:duration={CLIP_SECONDS}",
        *audio_src,
        "-filter_complex", "[0:v]noise=alls=12:allf=t+u,format=yuv422p[v]",
        "-map", "[v]", "-map", "1:a",
        "-c:v", "huffyuv", "-c:a", "pcm_s16le",
        str(progressive),
    )
    return {"interlaced": interlaced, "progressive": progressive}


def run_cli(*args: str) -> str:
    result = CliRunner().invoke(app, [*args, "--ffmpeg", FFMPEG, "--ffprobe", FFPROBE])
    assert result.exit_code == 0, result.output
    return result.output


def _probe(path: Path):
    tools = resolve_ffmpeg(ToolsConfig(ffmpeg=Path(FFMPEG), ffprobe=Path(FFPROBE)))
    return probe(path, tools, SubprocessRunner(), AnalysisConfig())


def test_probe_detects_interlaced_tff(clips):
    media = _probe(clips["interlaced"])
    assert media.interlace is not None
    assert media.interlace.interlaced
    assert media.interlace.field_order is FieldOrder.TFF
    assert media.interlace.source == "idet"
    assert media.audio is not None


def test_probe_detects_progressive(clips):
    media = _probe(clips["progressive"])
    assert media.interlace is not None and not media.interlace.interlaced


def test_vhs_end_to_end(clips, tmp_path):
    out = tmp_path / "restored.mp4"
    run_cli(str(clips["interlaced"]), "-o", str(out), "--preset", "vhs", "--denoise", "medium")

    assert out.is_file()
    assert not (tmp_path / "restored.partial.mp4").exists()
    assert (tmp_path / "restored.restore.log").is_file()

    info = ffprobe_json(out)
    video, audio = stream(info, "video"), stream(info, "audio")
    assert video["codec_name"] == "h264"
    assert video["avg_frame_rate"] == "50/1"  # bwdif send_field doubled the rate
    assert (video["width"], video["height"]) == (352, 288)
    assert audio["codec_name"] == "aac"
    v_dur, a_dur = float(video["duration"]), float(audio["duration"])
    assert v_dur == pytest.approx(CLIP_SECONDS, abs=0.1)
    assert a_dur == pytest.approx(v_dur, abs=0.1)  # audio still in sync


def test_progressive_keeps_frame_rate_and_single_rate_option(clips, tmp_path):
    out = tmp_path / "prog.mkv"
    run_cli(str(clips["progressive"]), "-o", str(out))
    assert stream(ffprobe_json(out), "video")["avg_frame_rate"] == "25/1"

    single = tmp_path / "single.mp4"
    run_cli(str(clips["interlaced"]), "-o", str(single), "--preset", "vhs", "--single-rate", "--codec", "h265")
    video = stream(ffprobe_json(single), "video")
    assert video["avg_frame_rate"] == "25/1"
    assert video["codec_name"] == "hevc"


def test_trim_with_start_and_duration(clips, tmp_path):
    out = tmp_path / "trim.mp4"
    run_cli(str(clips["interlaced"]), "-o", str(out), "--preset", "vhs", "--start", "1", "--duration", "1.2")
    info = ffprobe_json(out)
    assert float(stream(info, "video")["duration"]) == pytest.approx(1.2, abs=0.1)
    assert float(stream(info, "audio")["duration"]) == pytest.approx(1.2, abs=0.1)


def test_dry_run_writes_nothing(clips, tmp_path):
    out = tmp_path / "dry.mp4"
    output = run_cli(str(clips["interlaced"]), "-o", str(out), "--preset", "vhs", "--dry-run")
    assert "bwdif=mode=send_field:parity=tff" in output
    assert "hqdn3d=" in output
    assert not out.exists()
    assert list(tmp_path.iterdir()) == []


def test_existing_output_needs_overwrite(clips, tmp_path):
    out = tmp_path / "exists.mp4"
    out.write_bytes(b"")
    result = CliRunner().invoke(app, [str(clips["progressive"]), "-o", str(out), "--ffmpeg", FFMPEG])
    assert result.exit_code == 1
    assert "--overwrite" in result.output


def test_info(clips):
    output = run_cli(str(clips["interlaced"]), "--info")
    assert "interlaced, tff" in output
