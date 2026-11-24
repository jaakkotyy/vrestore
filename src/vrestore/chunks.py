"""Building blocks for chunked processing by external programs.

Frames come out of one FFmpeg process as a PNG stream (image2pipe) and are
split into numbered chunk folders here. The pipe gives natural backpressure:
FFmpeg waits while the chunks ahead are being processed, so only a couple of
chunks ever sit on disk, and the filters before the external program see one
continuous stream (no seams in temporal filters at chunk boundaries).

The manifest records which chunks are finished, so an interrupted job resumes
where it stopped.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import BinaryIO

from vrestore.errors import VRestoreError

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MANIFEST_VERSION = 1


def _read_exact(stream: BinaryIO, size: int) -> bytes:
    parts: list[bytes] = []
    remaining = size
    while remaining:
        data = stream.read(remaining)
        if not data:
            break
        parts.append(data)
        remaining -= len(data)
    return b"".join(parts)


def iter_png_frames(stream: BinaryIO) -> Iterator[bytes]:
    """Split a stream of concatenated PNG files (FFmpeg's image2pipe) into files."""
    while True:
        signature = _read_exact(stream, len(PNG_SIGNATURE))
        if not signature:
            return
        if signature != PNG_SIGNATURE:
            raise VRestoreError("The frame stream from FFmpeg is not a PNG stream.")
        parts = [signature]
        while True:
            header = _read_exact(stream, 8)  # 4-byte length + 4-byte chunk type
            if len(header) < 8:
                raise VRestoreError("The frame stream from FFmpeg ended in the middle of a frame.")
            length = int.from_bytes(header[:4], "big")
            body = _read_exact(stream, length + 4)  # data + CRC
            if len(body) < length + 4:
                raise VRestoreError("The frame stream from FFmpeg ended in the middle of a frame.")
            parts += [header, body]
            if header[4:8] == b"IEND":
                break
        yield b"".join(parts)


def frame_name(index: int) -> str:
    """File name of frame `index` (0-based) inside a chunk folder."""
    return f"{index:08d}.png"


FRAME_PATTERN = "%08d.png"  # the same, as an FFmpeg image2 pattern


@dataclass
class Manifest:
    """Progress of a chunked job. Chunk i holds frames counts[i]."""

    key: str
    chunk_frames: int
    counts: list[int] = field(default_factory=list)
    complete: bool = False
    version: int = MANIFEST_VERSION

    @property
    def frames_done(self) -> int:
        return sum(self.counts)

    @staticmethod
    def chunk_name(index: int, suffix: str = ".mkv") -> str:
        return f"chunk-{index:05d}{suffix}"

    def save(self, path: Path) -> None:
        partial = path.with_name(path.name + ".part")
        partial.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        os.replace(partial, path)

    @classmethod
    def load(cls, path: Path, key: str, chunk_frames: int) -> Manifest:
        """The saved progress if it belongs to this job, else a fresh manifest."""
        fresh = cls(key=key, chunk_frames=chunk_frames)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            loaded = cls(**data)
        except (OSError, ValueError, TypeError):
            return fresh
        if loaded.version != MANIFEST_VERSION or loaded.key != key or loaded.chunk_frames != chunk_frames:
            return fresh
        return loaded

    def verify(self, folder: Path, suffix: str = ".mkv") -> None:
        """Drop chunks whose files are gone (and everything after them).

        Only the last chunk of a complete job may be shorter than chunk_frames;
        anything else means the manifest does not describe these files.
        """
        valid: list[int] = []
        for index, count in enumerate(self.counts):
            if count <= 0 or not (folder / self.chunk_name(index, suffix)).is_file():
                break
            valid.append(count)
            if count != self.chunk_frames:
                break  # a short chunk can only be the last one
        complete = self.complete and bool(valid) and len(valid) == len(self.counts)
        if valid and valid[-1] != self.chunk_frames and not complete:
            valid.pop()
        self.counts = valid
        self.complete = complete


def _concat_quote(name: str) -> str:
    return "'" + name.replace("'", "'\\''") + "'"


def write_concat_list(path: Path, files: list[str]) -> None:
    """An FFmpeg concat-demuxer list. Names are relative to the list's folder."""
    lines = ["ffconcat version 1.0", *(f"file {_concat_quote(name)}" for name in files)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
