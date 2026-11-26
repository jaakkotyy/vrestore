"""The GUI: building command lines, reading the CLI's --machine output, the child process, the window."""

from __future__ import annotations

import io
import json
import sys
import time
from pathlib import Path

import pytest

from tests.conftest import preset_config
from vrestore.errors import ConfigError
from vrestore.gui import (
    PRESET,
    Job,
    Progress,
    Settings,
    build_args,
    changed_tone,
    default_output,
    is_preset_label,
    preset_choices,
    preset_label,
    format_seconds,
    parse_line,
    still_path,
    tone_args,
    tone_values,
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


def test_interpolate_and_upscale_off_really_turn_them_off(video, tmp_path):
    out = str(tmp_path / "o.mp4")
    args, _ = build_args(Settings(input=str(video), output=out, interpolate="off", upscale="off",
                                  upscale_model="realesrgan-x4plus"), "run")
    assert args[3:] == ["--preset", "default", "--interpolate", "off", "--upscale", "0", "-y"]
    args, _ = build_args(Settings(input=str(video), output=out, upscale_model="realesrgan-x4plus"), "run")
    assert args[3:] == ["--preset", "default", "--upscale-model", "realesrgan-x4plus", "-y"]


def test_film_off_turns_a_film_presets_speed_fix_off(video, tmp_path):
    out = str(tmp_path / "o.mp4")
    args, _ = build_args(Settings(input=str(video), output=out, film_fps="off", speed_fix="decimate"), "run")
    assert args[3:] == ["--preset", "default", "--set", "timing.enabled=false", "-y"]
    args, _ = build_args(Settings(input=str(video), output=out, film_fps="18"), "run")
    assert args[3:] == ["--preset", "default", "--film-fps", "18", "-y"]


def test_preset_choices_describe_what_the_preset_does():
    choices = preset_choices(preset_config("hi8", {
        "sharpen": {"enabled": True, "strength": "strong"}, "interpolate": {"enabled": True, "fps": 50},
        "timing": {"enabled": True, "film_fps": 18}, "deinterlace": {"enabled": True, "force": True},
    }))
    assert choices["sharpen"] == "strong" and choices["clarity"] == "off"
    assert choices["interpolate"] == "50" and choices["film_fps"] == "18" and choices["deinterlace"] == "on"
    assert choices["upscale"] == "off" and choices["upscale_model"] == "realesr-animevideov3"
    assert preset_label("strong") == "preset: strong" and is_preset_label("preset: strong")
    assert is_preset_label(PRESET) and not is_preset_label("strong")


def test_tone_values_show_the_preset():
    config = preset_config("hi8", {"color": {"contrast": 1.1, "cast": "blue"}, "crop": {"bottom": 20}})
    values = tone_values(config)
    assert values["contrast"] == "1.1" and values["cast"] == "blue" and values["crop_bottom"] == "20"
    assert set(values) == {"levels_strength", "black_point", "contrast", "gamma", "saturation", "cast",
                           "cast_strength", "crop_bottom"}


def test_only_changed_tone_values_are_passed():
    base = {"contrast": "1.1", "gamma": "1", "cast": "blue", "crop_bottom": "8"}
    changed = changed_tone({"contrast": "1.10", "gamma": "0,92", "cast": "blue", "crop_bottom": "20"}, base)
    assert changed == {"contrast": "", "gamma": "0,92", "cast": "", "crop_bottom": "20"}
    assert tone_args(Settings(**changed)) == ["--color", "--set", "color.gamma=0.92", "--set", "crop.bottom=20",
                                              "--set", "crop.enabled=true"]
    assert tone_args(Settings()) == []


def test_tone_flags_turn_the_stage_on_unless_color_is_off():
    assert tone_args(Settings(levels_strength="1")) == ["--color", "--auto-levels", "--set",
                                                        "color.levels_strength=1.0"]
    assert tone_args(Settings(color="off", saturation="1.2")) == ["--set", "color.saturation=1.2"]
    assert tone_args(Settings(color="on", cast="green")) == ["--set", "color.cast=green"]


@pytest.mark.parametrize(("field", "text", "message"), [
    ("black_point", "0.7", "Black point: '0.7' is not allowed"),
    ("gamma", "lots", "Gamma: 'lots' is not allowed"),
    ("crop_bottom", "-3", "Bottom crop"),
    ("crop_bottom", "2.5", "Bottom crop"),
])
def test_tone_values_are_checked(field, text, message):
    with pytest.raises(ConfigError, match=message):
        tone_args(Settings(**{field: text}))


def test_a_folder_restores_every_video_and_skips_finished_ones(tmp_path):
    (tmp_path / "tape1.avi").write_bytes(b"x")
    assert default_output(str(tmp_path)) == str(tmp_path / "restored")
    out = str(tmp_path / "restored")
    args, output = build_args(Settings(input=str(tmp_path), output=out, denoise="light"), "run")
    assert args == [str(tmp_path), "-o", out, "--preset", "default", "--denoise", "light"]  # no -y: skip finished
    assert output == Path(out)
    args, _ = build_args(Settings(input=str(tmp_path), output=out, redo=True), "run")
    assert args[-1] == "-y"
    args, output = build_args(Settings(input=str(tmp_path), output=out), "dry-run")
    assert args[-1] == "--dry-run" and output is None


@pytest.mark.parametrize("mode", ["still", "preview", "info"])
def test_a_folder_cannot_be_tried_frame_by_frame(tmp_path, mode):
    (tmp_path / "tape1.avi").write_bytes(b"x")
    with pytest.raises(ConfigError, match="work on one video"):
        build_args(Settings(input=str(tmp_path), output=str(tmp_path / "restored")), mode)


def test_a_folder_without_videos(tmp_path):
    with pytest.raises(ConfigError, match="no videos"):
        build_args(Settings(input=str(tmp_path), output=str(tmp_path / "restored")), "run")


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


# --------------------------------------------------------------------------- help


def test_help_markup():
    from vrestore.gui import help_runs

    runs = help_runs("Title", "Intro with **bold**, *italic* and `code`.\n\n# Heading\n- A **bullet**")
    assert runs == [
        ("Title\n", ("h1",)),
        ("Intro with ", ("para",)), ("bold", ("para", "bold")), (", ", ("para",)), ("italic", ("para", "italic")),
        (" and ", ("para",)), ("code", ("para", "code")), (".", ("para",)), ("\n", ("para",)),
        ("Heading\n", ("h2",)),
        ("•  ", ("bullet",)), ("A ", ("bullet",)), ("bullet", ("bullet", "bold")), ("\n", ("bullet",)),
    ]


def test_every_help_topic_renders_cleanly():
    from vrestore.gui import help_runs
    from vrestore.help_text import TOPICS

    titles = [title for title, _ in TOPICS]
    assert len(titles) == len(set(titles)) and titles[0] == "Getting started"
    for title, body in TOPICS:
        text = "".join(chunk for chunk, _ in help_runs(title, body))
        assert "**" not in text and "`" not in text, title  # all markup was understood
        assert "\\n" not in body, title  # a literal backslash-n would show as text


def test_help_names_the_windows_real_controls():
    from vrestore.help_text import TOPICS

    everything = " ".join(body for _, body in TOPICS)
    for control in ("Browse…", "Folder…", "Compare frame", "Preview clip", "Show plan", "Start", "Stop",
                    "Open result", "Reset all to preset", "Save as preset…", "Redo finished videos", "Save as…", "F1"):
        assert control in everything, control
    for field in ("Levels", "Black point", "Contrast", "Gamma", "Saturation", "Remove cast", "Cast strength",
                  "Bottom crop", "Even loudness", "No sound", "Interpolate", "Upscale", "Shot at"):
        assert field in everything, field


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
                for line in ["INFO Input: fake", "INFO File 2 of 3: tape 1.avi", PROGRESS_PREFIX + json.dumps(
                        {"task": "Detect interlacing", "done": 1, "total": 2, "elapsed": 1}), None]:
                    self.lines.put(line)
                self.stopped, self.returncode = False, 0

        monkeypatch.setattr(gui, "Job", FakeJob)
        app = gui.App(root)
        app.vars["input"].set(str(video))
        assert app.vars["output"].get().endswith("tape 1-restored.mp4")  # follows the input
        app.vars["upscale"].set("off")
        assert str(app.widgets["upscale_model"].cget("state")) == "disabled"
        app.vars["upscale"].set("2")
        assert str(app.widgets["upscale_model"].cget("state")) == "readonly"
        app.vars["upscale"].set("off")
        assert app.changes() == ["upscale"]
        app.reset_all()
        # Every setting starts at the preset's value and says what that is.
        app.vars["preset"].set("vhs")
        vhs = gui.preset_choices(gui.load_preset_config("vhs"))
        assert app.vars["denoise"].get() == "preset: " + vhs["denoise"]
        assert app.vars["contrast"].get() == app.tone_base["contrast"] != ""
        assert app.changes() == [] and "as it is" in app.changes_text.cget("text")
        assert str(app.reset_button.cget("state")) == "disabled"
        args = gui.option_args(app.settings())
        assert args == ["--preset", "vhs"]  # nothing changed, nothing passed
        # Changes are highlighted, listed and passed; another preset keeps them.
        app.vars["gamma"].set("0.8")
        app.vars["sharpen"].set("light")
        assert app.changes() == ["sharpen", "gamma"]
        assert "Sharpen, Gamma" in app.changes_text.cget("text")
        assert str(app.labels["gamma"].cget("style")) == "Changed.TLabel"
        assert str(app.labels["contrast"].cget("style")) == "TLabel"
        assert "color.gamma=0.8" in gui.tone_args(app.settings())
        app.vars["preset"].set("default")
        assert app.vars["gamma"].get() == "0.8" and app.vars["sharpen"].get() == "light"
        assert app.vars["contrast"].get() == gui.preset_tone_values("default")["contrast"]
        # Reset all puts every field back to the preset.
        app.vars["no_audio"].set(True)
        app.reset_all()
        assert app.changes() == [] and app.vars["no_audio"].get() is False
        assert app.vars["gamma"].get() == app.tone_base["gamma"]
        assert app.vars["sharpen"].get().startswith("preset: ")
        # A folder: results go in its restored folder; one-video buttons are off.
        app.vars["input"].set(str(video.parent))
        assert app.vars["output"].get() == str(video.parent / "restored")
        assert app.folder_text.cget("text") == "1 video in the folder"
        assert str(app.still_button.cget("state")) == "disabled"
        assert str(app.redo_check.cget("state")) == "normal"
        app.vars["input"].set(str(video))
        assert str(app.still_button.cget("state")) == "normal" and app.folder_text.cget("text") == ""
        assert str(app.redo_check.cget("state")) == "disabled"
        # Help: a tab with every topic; F1 jumps to it.
        assert app.notebook.tab(app.notebook.select(), "text").strip() == "Restore"
        app.show_help("A whole folder")
        assert app.notebook.tab(app.notebook.select(), "text").strip() == "Help"
        assert app.help_text.get("1.0", "1.end") == "A whole folder"
        assert app.help_list.curselection() == (11,)
        app.notebook.select(0)
        app.start("info")
        assert started == [[str(video), "--info"]]
        assert str(app.stop_button.cget("state")) == "normal"
        app.poll()
        assert app.batch_status == "File 2 of 3: tape 1.avi"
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
