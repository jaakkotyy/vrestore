"""Shared state for one pipeline run."""

from __future__ import annotations

import hashlib
import logging
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from vrestore.config import PipelineConfig
from vrestore.ffmpeg.runner import DryRunRunner, Runner
from vrestore.media import MediaInfo
from vrestore.progress import NullReporter, ProgressReporter
from vrestore.tools import FFmpegTools, RealEsrgan

WORKDIR_MARKER = ".vrestore-job"


@dataclass
class Context:
    config: PipelineConfig
    media: MediaInfo
    runner: Runner = field(default_factory=DryRunRunner)
    tools: FFmpegTools | None = None  # None in unit tests: capability checks are skipped
    realesrgan: RealEsrgan | None = None  # located only when upscaling is enabled
    reporter: ProgressReporter = field(default_factory=NullReporter)
    workdir: Path | None = None
    keep_temp: bool = False  # keep the work directory after a successful run
    start: float | None = None  # seconds into the input
    duration: float | None = None  # seconds to process
    preview: bool = False  # render original and restored side by side
    # --still: keep only the frame this many seconds after start (input time), as a PNG
    still_offset: float | None = None
    log: logging.Logger = field(default_factory=lambda: logging.getLogger("vrestore"))

    @property
    def dry_run(self) -> bool:
        return self.runner.dry_run

    @property
    def ffmpeg_path(self) -> str:
        return str(self.tools.ffmpeg) if self.tools else "ffmpeg"

    @property
    def processed_duration(self) -> float | None:
        """Length of the input range being processed, in source seconds."""
        total = self.media.duration
        start = self.start or 0.0
        if total is None:
            return self.duration
        remaining = max(total - start, 0.0)
        return min(self.duration, remaining) if self.duration is not None else remaining

    def ensure_workdir(self) -> Path:
        """Create the job's work directory (not in a dry run) and mark it as ours."""
        if self.workdir is None:
            raise RuntimeError("no work directory configured")
        if not self.dry_run:
            self.workdir.mkdir(parents=True, exist_ok=True)
            marker = self.workdir / WORKDIR_MARKER
            if not marker.exists():
                marker.write_text(f"vrestore work directory for {self.media.path}\n", encoding="utf-8")
        return self.workdir

    def cleanup_workdir(self) -> None:
        """Delete the work directory after success, but only one vrestore created."""
        workdir = self.workdir
        if self.keep_temp or self.dry_run or workdir is None or not (workdir / WORKDIR_MARKER).is_file():
            return
        shutil.rmtree(workdir, ignore_errors=True)
        self.log.debug("Removed work directory %s", workdir)
        try:
            workdir.parent.rmdir()  # the shared .vrestore-work folder, if now empty
        except OSError:
            pass

    def cache_key(self, *parts: object) -> str:
        """Short hash identifying an intermediate result.

        Covers the input file (path, size, modification time), the processed
        range and whatever the caller passes (e.g. upstream filters and stage
        settings), so a cached file is only reused when it would come out the same.
        """
        path = self.media.path
        try:
            stat = path.stat()
            file_id: tuple[object, ...] = (str(path.resolve()), stat.st_size, stat.st_mtime_ns)
        except OSError:
            file_id = (str(path),)
        text = repr((file_id, self.start, self.duration, parts))
        return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]
