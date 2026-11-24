"""Progress reporting, kept behind a protocol so a GUI can supply its own."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Protocol

from rich.console import Console
from rich.progress import (
    BarColumn,
    Progress,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
    TimeElapsedColumn,
    TimeRemainingColumn,
)

Update = Callable[[float], None]


class ProgressReporter(Protocol):
    def task(self, description: str, total: float | None = None) -> AbstractContextManager[Update]:
        """Open a progress task. The yielded callable sets the completed amount."""
        ...


class NullReporter:
    @contextmanager
    def task(self, description: str, total: float | None = None) -> Iterator[Update]:
        yield lambda completed: None


class RichReporter:
    """One Rich progress bar per pass. Use as a context manager around the run."""

    def __init__(self, console: Console):
        self.progress = Progress(
            SpinnerColumn(),
            TextColumn("[bold]{task.description}"),
            BarColumn(),
            TaskProgressColumn(),
            TimeElapsedColumn(),
            TextColumn("eta"),
            TimeRemainingColumn(),
            console=console,
        )

    def __enter__(self) -> RichReporter:
        self.progress.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.progress.stop()

    @contextmanager
    def task(self, description: str, total: float | None = None) -> Iterator[Update]:
        task_id = self.progress.add_task(description, total=total)

        def update(completed: float) -> None:
            if total is not None:
                completed = min(completed, total)
            self.progress.update(task_id, completed=completed)

        yield update
        # Only reached on success: show the bar as complete.
        self.progress.update(task_id, total=total or 1, completed=total or 1)
