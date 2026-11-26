"""The downloadable app: what changes when vrestore runs packaged (PyInstaller sets sys.frozen)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from vrestore import gui, tools


@pytest.fixture
def packaged(tmp_path, monkeypatch):
    """Pretend to run as the packaged vrestore.exe in tmp_path."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "vrestore.exe"))
    return tmp_path


def test_from_python_the_window_runs_the_module():
    assert gui.cli_command()[1:] == ["-m", "vrestore"]
    assert tools.app_dir() is None and tools.bundled_ffmpeg_dir() == []


def test_packaged_window_runs_the_restore_exe_next_to_it(packaged, monkeypatch):
    name = "restore.exe" if sys.platform == "win32" else "restore"
    assert gui.cli_command() == [str(packaged / name)]
    started = []

    class FakePopen:
        def __init__(self, command, **_kwargs):
            started.append(command)
            self.stdout, self.pid = iter([]), 0

        def wait(self):
            return 0

        def poll(self):
            return 0

    monkeypatch.setattr(gui.subprocess, "Popen", FakePopen)
    job = gui.Job(["tape.avi", "--info"])
    assert job.lines.get(timeout=5) is None
    assert started == [[str(packaged / name), "tape.avi", "--info", "--machine"]]


def test_packaged_ffmpeg_is_found_before_path(packaged, monkeypatch):
    folder = packaged / "ffmpeg"
    folder.mkdir()
    for name in ("ffmpeg", "ffprobe"):
        (folder / tools.executable_name(name)).write_bytes(b"")
    monkeypatch.setenv("PATH", "")
    monkeypatch.delenv("VRESTORE_FFMPEG", raising=False)
    assert tools.bundled_ffmpeg_dir() == [folder]
    assert tools.locate("ffmpeg", None, also_try=tools.bundled_ffmpeg_dir()) == folder / tools.executable_name("ffmpeg")


def test_upscale_is_greyed_out_without_realesrgan(monkeypatch):
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    try:
        monkeypatch.setattr(gui, "realesrgan_available", lambda: False)
        app = gui.App(root)
        assert str(app.widgets["upscale"].cget("state")) == "disabled"
        assert str(app.widgets["upscale_model"].cget("state")) == "disabled"
        assert root.title().startswith("vrestore ")
    finally:
        root.destroy()


def test_build_files_exist():
    packaging = Path(__file__).resolve().parents[2] / "packaging"
    for name in ("vrestore.spec", "vrestore.iss", "build_windows.py", "vrestore_gui.py", "restore_cli.py",
                 "READ ME FIRST.txt"):
        assert (packaging / name).is_file(), name
    script = (packaging / "vrestore.iss").read_text(encoding="utf-8")
    # Per-user install (no administrator prompt), a fixed AppId so upgrades replace the old version, and a
    # file name without the version so the "latest" download link never changes.
    assert "PrivilegesRequired=lowest" in script and "AppId={{" in script
    assert "OutputBaseFilename=vrestore-setup\n" in script
    readme = (packaging / "READ ME FIRST.txt").read_text(encoding="utf-8")
    assert "{version}" in readme and "Run anyway" in readme and "GPL" in readme
    assert "LICENSE.txt" in readme and "MIT License" in (packaging.parent / "LICENSE").read_text(encoding="utf-8")
