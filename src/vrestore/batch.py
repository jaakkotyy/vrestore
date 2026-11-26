"""Restoring every video in a folder, one after another.

The files themselves are handled exactly like single runs; this module only
finds them, names the outputs, skips what is already done and sums up.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from vrestore.errors import ConfigError

VIDEO_SUFFIXES = frozenset({
    ".avi", ".mp4", ".mkv", ".mov", ".m4v", ".mpg", ".mpeg", ".dv", ".vob", ".wmv", ".ts", ".m2ts",
})
OUTPUT_FOLDER = "restored"  # default output folder inside the input folder
# Files vrestore writes next to a video: tape-restored.mp4 (also renamed copies such as
# tape-restored-best.mp4), tape-preview-01-30.mp4, tape-preview-01-30-2.mp4.
_OWN_OUTPUT = re.compile(r"-(restored(-.+)?|preview-[\d-]+|still-[\d-]+)$")
# The line a folder run logs before each video; the window reads it for its status line.
BATCH_LINE = re.compile(r"File (\d+) of (\d+): (.+)$")


@dataclass
class BatchResult:
    video: Path
    output: Path
    status: str  # done | skipped | failed
    seconds: float = 0.0
    message: str = ""


def folder_videos(folder: Path) -> list[Path]:
    """The videos directly in a folder (not in subfolders), by name, without vrestore's own results."""
    videos = [
        path for path in folder.iterdir()
        if path.is_file() and path.suffix.lower() in VIDEO_SUFFIXES and not path.name.startswith(".")
        and not path.stem.endswith(".partial") and not _OWN_OUTPUT.search(path.stem)
    ]
    return sorted(videos, key=lambda p: p.name.lower())


def batch_outputs(videos: list[Path], out_dir: Path, suffix: str = ".mp4") -> dict[Path, Path]:
    """tape.avi -> OUT/tape.mp4. Two videos with the same name (tape.avi, tape.mov) keep their type in it."""
    stems: dict[str, int] = {}
    for video in videos:
        stems[video.stem.lower()] = stems.get(video.stem.lower(), 0) + 1
    outputs = {}
    for video in videos:
        name = video.stem if stems[video.stem.lower()] == 1 else f"{video.stem}-{video.suffix[1:].lower()}"
        outputs[video] = out_dir / f"{name}{suffix}"
    return outputs


def output_folder(folder: Path, output: Path | None) -> Path:
    """Where a folder run saves its results: -o, or a 'restored' folder inside the input folder."""
    out_dir = output if output is not None else folder / OUTPUT_FOLDER
    if out_dir.suffix.lower() in VIDEO_SUFFIXES or out_dir.is_file():
        raise ConfigError(f"For a folder, -o is the folder to save the restored videos in, not a file: {out_dir}")
    if out_dir.resolve() == folder.resolve():
        raise ConfigError("Save the restored videos in another folder than the originals "
                          f"(the default is {folder / OUTPUT_FOLDER}).")
    return out_dir
