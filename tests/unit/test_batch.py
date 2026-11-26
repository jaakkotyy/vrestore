"""Folder runs: which files count as videos, where their results go."""

from __future__ import annotations

from pathlib import Path

import pytest

from vrestore.batch import BATCH_LINE, batch_outputs, folder_videos, output_folder
from vrestore.errors import ConfigError


def touch(folder: Path, *names: str) -> None:
    for name in names:
        (folder / name).write_bytes(b"x")


def test_finds_videos_but_not_vrestores_own_files(tmp_path):
    touch(tmp_path, "b tape.AVI", "a.mp4", "c.mkv", "notes.txt", "a-restored.mp4", "a-restored-best.mp4",
          "a-preview-01-30.mp4", "a-preview-01-30-2.mp4", "a-still-00-37.png", "a.partial.mp4", ".hidden.mp4")
    (tmp_path / "sub").mkdir()
    touch(tmp_path / "sub", "deeper.avi")
    assert [p.name for p in folder_videos(tmp_path)] == ["a.mp4", "b tape.AVI", "c.mkv"]


def test_outputs_go_in_the_output_folder_as_mp4():
    out = Path("out")
    videos = [Path("in/tape1.avi"), Path("in/tape2.mov"), Path("in/Tape3.avi"), Path("in/tape3.mp4")]
    assert batch_outputs(videos, out) == {
        Path("in/tape1.avi"): out / "tape1.mp4",
        Path("in/tape2.mov"): out / "tape2.mp4",
        # Same name, different type: both keep their type so neither overwrites the other.
        Path("in/Tape3.avi"): out / "Tape3-avi.mp4",
        Path("in/tape3.mp4"): out / "tape3-mp4.mp4",
    }


def test_output_folder_defaults_to_restored_inside(tmp_path):
    assert output_folder(tmp_path, None) == tmp_path / "restored"
    assert output_folder(tmp_path, tmp_path / "elsewhere") == tmp_path / "elsewhere"


@pytest.mark.parametrize("bad", ["out.mp4", "."])
def test_output_folder_must_be_a_separate_folder(tmp_path, bad):
    with pytest.raises(ConfigError):
        output_folder(tmp_path, tmp_path / bad)


def test_batch_line_is_what_the_window_reads():
    match = BATCH_LINE.search("INFO File 2 of 7: tape 1.avi")
    assert match is not None and match.groups() == ("2", "7", "tape 1.avi")
