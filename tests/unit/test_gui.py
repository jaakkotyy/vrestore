"""The GUI: building command lines, reading the CLI's --machine output, the child process, the window."""

from __future__ import annotations

import io
import json
import sys
import time
from pathlib import Path

import pytest

from vrestore.errors import ConfigError
from vrestore.gui import (
    PRESET,
    Job,
    Progress,
    Settings,
    build_args,
    default_output,
    format_seconds,
    parse_line,
    still_path,
)
from vrestore.progress import PROGRESS_PREFIX, LineReporter


@pytest.fixture
def video(tmp_path) -> Path:
    path = tmp_path / "tape 1.avi"
    path.write_bytes(b"not really a video")
    return path


# --------------------------------------------------------------------------- command lines


def test_defaults_only_pass_the_preset(video, tmp_path):
    out = tmp_path / "out.mp4"
    args, output = build_args(Settings(input=str(video), output=str(out)), "run")
    assert args == [str(video), "-o", str(out), "--preset", "default", "-y"]
    assert output == out


def test_every_option(video, tmp_path):
    s = Settings(
        input=str(video), output=str(tmp_path / "o.mkv"), preset="vhs", deinterlace="on", film_fps="18",
        speed_fix="decimate", stabilize="on", denoise="strong", denoise_method="nlmeans", color="off",
        sharpen="light", sharpen_method="unsharp", clarity="medium",
        interpolate="double", upscale="2", upscale_model="realesrgan-x4plus", loudnorm="off", codec="h265",
        quality="best",
    )
    args, _ = build_args(s, "run")
    assert args[3:] == [
        "--preset", "vhs", "--deinterlace", "on", "--film-fps", "18", "--speed-fix", "decimate", "--stabilize",
        "--denoise", "strong", "--denoise-method", "nlmeans", "--no-color", "--sharpen", "light",
        "--sharpen-method", "unsharp", "--clarity", "medium", "--interpolate", "double",
        "--upscale", "2", "--upscale-model", "realesrgan-x4plus", "--no-loudnorm", "--codec", "h265",
        "--quality", "best", "-y",
    ]


def test_no_audio_replaces_loudness(video, tmp_path):
    args, _ = build_args(Settings(input=str(video), output=str(tmp_path / "o.mp4"), loudnorm="on", no_audio=True),
                         "run")
    assert "--no-audio" in args and "--loudnorm" not in args


def test_preview_names_its_own_output(video):
    args, output = build_args(Settings(input=str(video), preview_at="1:30", preview_seconds="5"), "preview")
    assert output == video.with_name("tape 1-preview-01-30.mp4")
    assert args[:3] == [str(video), "-o", str(output)]
    assert args[-4:] == ["--preview", "1:30", "--duration", "5"]


def test_compare_frame_writes_to_a_temporary_image(video):
    args, output = build_args(Settings(input=str(video), preview_at="0:37", denoise="strong"), "still")
    assert output == still_path(video, 37)
    assert output.name == "tape 1-still-00-37.png" and output.parent.name == "vrestore-stills"
    assert output.parent != video.parent  # trying settings leaves no files next to the video
    assert args[:3] == [str(video), "-o", str(output)]
    assert args[3:] == ["--preset", "default", "--denoise", "strong", "--still", "0:37", "-y"]


def test_dry_run_and_info(video, tmp_path):
    args, output = build_args(Settings(input=str(video), output=str(tmp_path / "o.mp4")), "dry-run")
    assert args[-1] == "--dry-run" and output is None
    assert build_args(Settings(input=str(video)), "info") == ([str(video), "--info"], None)


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        (Settings(), "Choose a video"),
        (Settings(input="C:/nowhere/missing.avi"), "does not exist"),
    ],
)
def test_missing_input(settings, message):
    with pytest.raises(ConfigError, match=message):
        build_args(settings, "run")


def test_missing_output_and_bad_times(video):
    with pytest.raises(ConfigError, match="where to save"):
        build_args(Settings(input=str(video)), "run")
    with pytest.raises(ConfigError, match="Invalid time"):
        build_args(Settings(input=str(video), preview_at="soon"), "preview")
    with pytest.raises(ConfigError, match="more than zero"):
        build_args(Settings(input=str(video), preview_seconds="0"), "preview")


def test_default_output():
    assert Path(default_output(r"D:\Videos\tape 1.avi")) == Path(r"D:\Videos\tape 1-restored.mp4")


def test_preset_sentinel_is_not_a_cli_value():
    assert PRESET.startswith("(")  # never confused with a real choice


# --------------------------------------------------------------------------- --machine output


def test_line_reporter_round_trip():
    stream = io.StringIO()
    reporter = LineReporter(stream, interval=0)
    with reporter.task("Render", total=10) as update:
        update(4)
        update(25)  # clamped to the total
    lines = stream.getvalue().splitlines()
    assert all(line.startswith(PROGRESS_PREFIX) for line in lines)
    parsed = [parse_line(line) for line in lines]
    assert [(p.done, p.finished) for p in parsed] == [(0, False), (4, False), (10, False), (10, True)]
    assert parsed[1].fraction == pytest.approx(0.4)


def test_line_reporter_throttles():
    stream = io.StringIO()
    with LineReporter(stream, interval=60).task("Render", total=100) as update:
        for i in range(100):
            update(i)
    assert len(stream.getvalue().splitlines()) == 2  # the first and the final update


def test_parse_line_and_eta():
    assert parse_line("INFO Done: x.mp4") == "INFO Done: x.mp4"
    assert parse_line(PROGRESS_PREFIX + "{broken") == PROGRESS_PREFIX + "{broken"
    p = parse_line(PROGRESS_PREFIX + json.dumps({"task": "Upscale", "done": 25, "total": 100, "elapsed": 10}))
    assert isinstance(p, Progress) and p.eta == pytest.approx(30)
    unknown = Progress("Analyze", 3, None, 5.0, False)
    assert unknown.fraction is None and unknown.eta is None


def test_format_seconds():
    assert [format_seconds(s) for s in (5, 75, 3725)] == ["0:05", "1:15", "1:02:05"]


# --------------------------------------------------------------------------- child process


def _drain(job: Job, timeout: float = 20) -> list[str]:
    lines, deadline = [], time.monotonic() + timeout
    while time.monotonic() < deadline:
        line = job.lines.get(timeout=timeout)
        if line is None:
            return lines
        lines.append(line)
    raise AssertionError("the job did not end")


def test_job_streams_lines():
    job = Job([], command=[sys.executable, "-c", "print('INFO one'); print('Ünïcode ✓', flush=True)"])
    assert _drain(job) == ["INFO one", "Ünïcode ✓"]
    assert job.returncode == 0 and not job.stopped


def test_job_stop_ends_the_child_and_its_children():
    # A child that starts a grandchild, like restore starting FFmpeg.
    code = (
        "import subprocess, sys, time; "
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
        "print('started', flush=True); time.sleep(60)"
    )
    job = Job([], command=[sys.executable, "-c", code])
    assert job.lines.get(timeout=20) == "started"
    t = time.monotonic()
    job.stop()
    _drain(job)
    assert job.stopped and time.monotonic() - t < 10


def test_cli_machine_mode_errors_are_plain(tmp_path):
    job = Job([str(tmp_path / "missing.avi"), "--preview", "1:00", "--start", "5"])
    lines = _drain(job)
    assert job.returncode == 1
    assert any(line.startswith("Error: --preview TIME sets where the clip starts") for line in lines), lines


# --------------------------------------------------------------------------- the window


def test_window_builds_and_runs_info(video, monkeypatch):
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    try:
        from vrestore import gui

        started = []

        class FakeJob:
            def __init__(self, args):
                started.append(args)
                import queue

                self.lines = queue.Queue()
                for line in ["INFO Input: fake", PROGRESS_PREFIX + json.dumps(
                        {"task": "Detect interlacing", "done": 1, "total": 2, "elapsed": 1}), None]:
                    self.lines.put(line)
                self.stopped, self.returncode = False, 0

        monkeypatch.setattr(gui, "Job", FakeJob)
        app = gui.App(root)
        app.vars["input"].set(str(video))
        assert app.vars["output"].get().endswith("tape 1-restored.mp4")  # follows the input
        app.vars["upscale"].set("off")
        assert str(app.widgets["upscale_model"].cget("state")) == "disabled"
        app.start("info")
        assert started == [[str(video), "--info"]]
        assert str(app.stop_button.cget("state")) == "normal"
        app.poll()
        assert app.job is None and app.status.cget("text").startswith("Info shown")
        assert "INFO Input: fake" in app.text.get("1.0", "end")
    finally:
        root.destroy()


def test_compare_frame_opens_the_image_in_a_window(video, tmp_path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    try:
        from vrestore import gui

        image = tmp_path / "still.png"
        tk.PhotoImage(width=8, height=4).write(str(image), format="png")
        monkeypatch.setattr(gui, "still_path", lambda source, at: image)
        started = []

        class FakeJob:
            def __init__(self, args):
                started.append(args)
                import queue

                self.lines = queue.Queue()
                self.lines.put(None)
                self.stopped, self.returncode = False, 0

        monkeypatch.setattr(gui, "Job", FakeJob)
        app = gui.App(root)
        app.vars["input"].set(str(video))
        app.vars["preview_at"].set("0:20")
        app.start("still")
        args = started[0]
        assert args[args.index("--still") + 1] == "0:20" and "-y" in args
        assert any(a.startswith("preview.max_width=") for a in args)  # fits the screen
        app.poll()
        assert app.status.cget("text").startswith("Frame ready")
        assert app.viewer is not None and app.viewer.winfo_exists()
        assert app.viewer.title() == "Original | Restored at 0:20  —  preset default"
        assert (app.photo.width(), app.photo.height()) == (8, 4)
        assert app.last_output is None  # Open result stays for real runs and previews
        first = app.viewer
        app.start("still")
        app.poll()
        assert app.viewer is first  # the same window is updated
    finally:
        root.destroy()
