"""Progress reporting, kept behind a protocol so a GUI can supply its own."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Protocol, TextIO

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


PROGRESS_PREFIX = "@@progress "


class LineReporter:
    """Progress as JSON lines, for a program driving the CLI (the GUI).

    Each line is PROGRESS_PREFIX + {"task", "done", "total", "elapsed", "finished"}.
    Updates are throttled; the first and the final one are always written.
    """

    def __init__(self, stream: TextIO, interval: float = 0.25):
        self.stream = stream
        self.interval = interval
        self._lock = threading.Lock()

    def __enter__(self) -> LineReporter:
        return self

    def __exit__(self, *exc: object) -> None:
        pass

    def _emit(self, **fields: object) -> None:
        with self._lock:
            self.stream.write(PROGRESS_PREFIX + json.dumps(fields) + "\n")
            self.stream.flush()

    @contextmanager
    def task(self, description: str, total: float | None = None) -> Iterator[Update]:
        start = time.monotonic()
        last = [float("-inf")]

        def update(completed: float) -> None:
            now = time.monotonic()
            if now - last[0] < self.interval:
                return
            last[0] = now
            done = min(completed, total) if total is not None else completed
            self._emit(task=description, done=done, total=total, elapsed=round(now - start, 2), finished=False)

        update(0)
        yield update
        # Only reached on success.
        self._emit(task=description, done=total, total=total, elapsed=round(time.monotonic() - start, 2),
                   finished=True)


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
