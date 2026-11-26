"""A folder run end to end: every video restored, finished ones skipped, failures do not stop the rest."""

from __future__ import annotations

import pytest

from tests.integration.helpers import count_frames, ffmpeg, invoke_cli, requires_ffmpeg, run_cli

pytestmark = requires_ffmpeg

QUICK = ["--preset", "default", "--deinterlace", "off", "--denoise", "off", "--no-color", "--crop", "off",
         "--no-loudnorm"]


@pytest.fixture
def folder(tmp_path):
    clip = "testsrc2=s=160x120:r=25:d=1"
    ffmpeg("-f", "lavfi", "-i", clip, "-f", "lavfi", "-i", "sine=d=1", "-shortest", "-c:v", "libx264",
           "-c:a", "aac", str(tmp_path / "a.mp4"))
    ffmpeg("-f", "lavfi", "-i", clip, "-c:v", "mjpeg", str(tmp_path / "b.avi"))
    (tmp_path / "a-restored.mp4").write_bytes((tmp_path / "a.mp4").read_bytes())  # an earlier single run
    return tmp_path


def test_restores_every_video_then_skips_them(folder):
    out = run_cli(str(folder), *QUICK)
    results = folder / "restored"
    assert sorted(p.name for p in results.glob("*.mp4")) == ["a.mp4", "b.mp4"]
    assert count_frames(results / "b.mp4") == 25
    assert (results / "a.restore.log").is_file() and (results / "b.restore.log").is_file()
    assert "File 1 of 2: a.mp4" in out and "File 2 of 2: b.avi" in out
    assert not list(results.glob("*.partial.*"))

    before = (results / "a.mp4").stat().st_mtime_ns
    out = run_cli(str(folder), *QUICK)
    assert out.count("already there") == 2
    assert (results / "a.mp4").stat().st_mtime_ns == before

    out = run_cli(str(folder), *QUICK, "-y")  # redo them
    assert "already there" not in out and (results / "a.mp4").stat().st_mtime_ns != before


def test_a_broken_video_fails_alone(folder, tmp_path):
    (folder / "broken.mov").write_bytes(b"not a video")
    out_dir = tmp_path / "elsewhere"
    result = invoke_cli(str(folder), "-o", str(out_dir), *QUICK)
    assert result.exit_code == 1
    assert sorted(p.name for p in out_dir.glob("*.mp4")) == ["a.mp4", "b.mp4"]
    assert "1 of 3 videos failed: broken.mov" in result.output


@pytest.mark.parametrize(("extra", "message"), [
    (["--preview", "0"], "work on one video"),
    (["--still", "0"], "work on one video"),
    (["--log-file", "x.log"], "--log-file needs one video"),
    (["-o", "out.mp4"], "For a folder, -o is the folder"),
    (["--set", "color.gamma=9"], "gamma"),
])
def test_wrong_options_stop_before_any_video(folder, extra, message):
    result = invoke_cli(str(folder), *QUICK, *extra)
    assert result.exit_code == 1 and message in result.output
    assert not (folder / "restored").exists()


def test_an_empty_folder(tmp_path):
    result = invoke_cli(str(tmp_path))
    assert result.exit_code == 1 and "No videos found" in result.output
