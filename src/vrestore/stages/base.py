"""The common stage interface.

A stage is one restoration step. FILTER stages only contribute FFmpeg filters
and are fused with their neighbours into a single filtergraph (one FFmpeg
pass). EXTERNAL stages run another program (Real-ESRGAN, RIFE) and therefore
split the pipeline into separate segments.
"""

from __future__ import annotations

from abc import ABC
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Protocol

from vrestore.ffmpeg.filters import Filter
from vrestore.media import StreamFormat

if TYPE_CHECKING:
    from pydantic import BaseModel

    from vrestore.context import Context
    from vrestore.ffmpeg.command import Command


class StageKind(Enum):
    FILTER = "filter"
    EXTERNAL = "external"


@dataclass
class VideoSource:
    """Where a pipeline segment reads its video: the input file, or the output
    of an EXTERNAL stage (e.g. a concat list of upscaled chunks)."""

    path: Path
    input_options: list[str] = field(default_factory=list)  # e.g. ["-f", "concat", "-safe", "0"]
    start: float | None = None
    duration: float | None = None
    # Filters every reader of this source applies first (e.g. rebuilding exact timestamps).
    filters: list[Filter] = field(default_factory=list)
    is_original: bool = True


class Job(Protocol):
    """Work an EXTERNAL stage does before the final FFmpeg pass."""

    description: str

    def run(self, ctx: Context) -> None: ...

    def dry_run_commands(self, ctx: Context) -> list[Command]:
        """The commands a run would use, for --dry-run (examples for per-chunk ones)."""
        ...

    def required_filters(self) -> set[str]: ...

    def required_encoders(self) -> set[str]: ...


class Stage(ABC):
    name: ClassVar[str]
    kind: ClassVar[StageKind] = StageKind.FILTER

    def __init__(self, config: BaseModel):
        self.config = config

    def is_enabled(self, ctx: Context, fmt: StreamFormat) -> bool:
        """Whether the stage runs for this input. May depend on analysis results."""
        return bool(getattr(self.config, "enabled", True))

    def required_filters(self) -> set[str]:
        """FFmpeg filters needed beyond those returned by build_filters (e.g. analysis-only ones)."""
        return set()

    def analyze(self, ctx: Context, fmt: StreamFormat, upstream: list[Filter]) -> None:
        """Optional analysis pass (cropdetect, vidstabdetect).

        `upstream` holds the filters of all earlier stages, so the analysis sees
        exactly the frames this stage will process.
        """

    def build_filters(self, ctx: Context, fmt: StreamFormat) -> list[Filter]:
        """Video filters for FILTER stages, given the incoming stream format."""
        return []

    def build_audio_filters(self, ctx: Context, fmt: StreamFormat) -> list[Filter]:
        """Audio filters. Applied in the final pass, where audio is read from the source."""
        return []

    def output_format(self, ctx: Context, fmt: StreamFormat) -> StreamFormat:
        """The stream format this stage produces."""
        return fmt

    def external_job(
        self, ctx: Context, fmt: StreamFormat, source: VideoSource, filters: list[Filter]
    ) -> tuple[Job, VideoSource]:
        """EXTERNAL stages only: a job that reads `source` through `filters` (the
        FILTER stages since the previous segment), and the source it produces."""
        raise NotImplementedError(f"{self.name} is not an external stage")

    def describe(self, ctx: Context, fmt: StreamFormat) -> str:
        """One-line human summary of what the stage will do."""
        return ", ".join(f.render() for f in self.build_filters(ctx, fmt)) or "-"
