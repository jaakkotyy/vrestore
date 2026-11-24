"""Shared state for one pipeline run."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from vrestore.config import PipelineConfig
from vrestore.ffmpeg.runner import DryRunRunner, Runner
from vrestore.media import MediaInfo
from vrestore.progress import NullReporter, ProgressReporter
from vrestore.tools import FFmpegTools


@dataclass
class Context:
    config: PipelineConfig
    media: MediaInfo
    runner: Runner = field(default_factory=DryRunRunner)
    tools: FFmpegTools | None = None  # None in unit tests: capability checks are skipped
    reporter: ProgressReporter = field(default_factory=NullReporter)
    workdir: Path | None = None
    start: float | None = None  # seconds into the input
    duration: float | None = None  # seconds to process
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
        if self.workdir is None:
            raise RuntimeError("no work directory configured")
        self.workdir.mkdir(parents=True, exist_ok=True)
        return self.workdir
