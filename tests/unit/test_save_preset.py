"""Saving the current settings as a new preset: the file, the --save-preset flag and the window's button."""

from __future__ import annotations

import queue

import pytest
from typer.testing import CliRunner

from vrestore import presets
from vrestore.cli import app as cli_app
from vrestore.cli import DenoiseLevel, cli_overrides
from vrestore.errors import ConfigError
from vrestore.gui import Settings, save_preset_args
from vrestore.presets import build_config, check_preset_name, load_yaml, parse_set_option, save_preset


@pytest.fixture
def user_dir(tmp_path, monkeypatch):
    """A temporary user config folder, so tests never touch the real presets."""
    monkeypatch.setattr(presets, "user_config_dir", lambda: tmp_path)
    return tmp_path / "presets"


@pytest.mark.parametrize(("name", "clean"), [("vhs-grandma-1992", "vhs-grandma-1992"), ("my tape 1", "my-tape-1"),
                                             ("Tape_2.v2", "Tape_2.v2"), ("mine.yaml", "mine")])
def test_preset_names(name, clean):
    assert check_preset_name(name) == clean


@pytest.mark.parametrize("bad", ["", "  ", "-dash-first", "a/b", "ä" * 3, "x" * 41, "..\\up"])
def test_bad_preset_names(bad):
    with pytest.raises(ConfigError, match="cannot be a preset name"):
        check_preset_name(bad)


def test_saves_the_base_preset_with_the_changes(user_dir):
    changes = [cli_overrides(sharpen=DenoiseLevel.MEDIUM, interpolate="double", clarity=DenoiseLevel.STRONG),
               parse_set_option("color.gamma=0.85")]
    path = save_preset("my tape", "hi8", changes, "Grandma's tapes")
    assert path == user_dir / "my-tape.yaml"
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# vrestore preset 'my-tape', saved ") and "from the 'hi8' preset" in text
    data = load_yaml(path)
    assert list(data)[0] == "description" and data["description"] == "Grandma's tapes"
    config = build_config(str(path), user_config=None)
    base = build_config("hi8", user_config=None)
    assert config.color.gamma == 0.85 and config.sharpen.enabled and config.sharpen.strength == "medium"
    assert config.interpolate.enabled and config.clarity.strength == "strong"
    assert config.crop == base.crop and config.audio == base.audio  # everything else as in hi8
    assert build_config("my-tape", user_config=None) == config  # found by name, like built-in presets


def test_default_description_and_no_changes(user_dir):
    path = save_preset("copy", "vhs", [])
    assert load_yaml(path)["description"] == "Based on vhs"
    assert build_config(str(path), user_config=None).model_dump(exclude={"description"}) == \
        build_config("vhs", user_config=None).model_dump(exclude={"description"})


def test_existing_presets_need_overwrite(user_dir):
    save_preset("mine", "vhs", [])
    with pytest.raises(ConfigError, match="already exists"):
        save_preset("mine", "vhs", [])
    save_preset("mine", "hi8", [], overwrite=True)
    assert load_yaml(user_dir / "mine.yaml")["description"] == "Based on hi8"


def test_invalid_settings_are_not_saved(user_dir):
    with pytest.raises(ConfigError, match="color.gamma"):
        save_preset("broken", "vhs", [parse_set_option("color.gamma=9")])
    assert not (user_dir / "broken.yaml").exists()


def test_cli_flag(user_dir):
    runner = CliRunner()
    result = runner.invoke(cli_app, ["--preset", "vhs", "--denoise", "light", "--set", "color.contrast=1.2",
                                     "--save-preset", "cli-made", "--description", "From the CLI"])
    assert result.exit_code == 0, result.output
    assert "Saved preset 'cli-made'" in result.output
    config = build_config(str(user_dir / "cli-made.yaml"), user_config=None)
    assert config.denoise.strength == "light" and config.color.contrast == 1.2 and config.description == "From the CLI"
    result = runner.invoke(cli_app, ["tape.avi", "--save-preset", "x"])
    assert result.exit_code == 1 and "leave out INPUT" in result.output


def test_window_args():
    s = Settings(preset="vhs", sharpen="light", gamma="0.9")
    assert save_preset_args(s, "my tape", " Mine ") == [
        "--preset", "vhs", "--sharpen", "light", "--color", "--set", "color.gamma=0.9",
        "--save-preset", "my-tape", "--description", "Mine"]
    assert save_preset_args(s, "t", "", overwrite=True)[-3:] == ["--save-preset", "t", "-y"]
    with pytest.raises(ConfigError):
        save_preset_args(s, "a/b", "")


def test_window_button_saves_and_switches_to_the_new_preset(user_dir, monkeypatch):
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    try:
        from vrestore import gui

        class InProcessJob:
            """Runs the CLI in this process (so it sees the temporary preset folder)."""

            def __init__(self, args):
                self.args = args
                result = CliRunner().invoke(cli_app, args)
                self.lines = queue.Queue()
                for line in result.output.splitlines():
                    self.lines.put(line)
                self.lines.put(None)
                self.stopped, self.returncode = False, result.exit_code

        monkeypatch.setattr(gui, "Job", InProcessJob)
        app = gui.App(root)
        app.vars["preset"].set("vhs")
        app.vars["sharpen"].set("strong")
        app.vars["gamma"].set("0.9")
        assert app.save_preset_as("tapes 1992", "Our tapes")
        assert app.job.args[-4:] == ["--save-preset", "tapes-1992", "--description", "Our tapes"]
        app.poll()
        assert app.status.cget("text").startswith("Preset saved")
        assert app.vars["preset"].get() == "tapes-1992"
        assert "tapes-1992" in app.preset_combo.cget("values")
        assert app.changes() == []  # the new preset already holds the changes
        assert app.vars["sharpen"].get() == "preset: strong" and app.vars["gamma"].get() == "0.9"
        assert app.preset_text.cget("text") == "Our tapes"

        # Saving again under the same name asks first.
        asked = []
        monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: asked.append(a[1]) or False)
        assert not app.save_preset_as("tapes-1992", "")
        assert "already have a preset" in asked[0]
        assert not app.save_preset_as("vhs", "")  # a built-in name: also asks
        assert "built-in preset" in asked[1]
    finally:
        root.destroy()
