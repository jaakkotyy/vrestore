"""Running commands: for real (with progress parsing) or as a dry run."""

from __future__ import annotations

import logging
import subprocess
import sys
import threading
from collections import deque
from typing import IO

from vrestore.errors import CommandError, ToolNotFoundError
from vrestore.ffmpeg.command import Command, display_command
from vrestore.progress import NullReporter, ProgressReporter

TAIL_LINES = 15


def _tail(text: str, lines: int = TAIL_LINES) -> list[str]:
    return [line for line in text.splitlines() if line.strip()][-lines:]


class Runner:
    """Base runner. capture() always executes: it is used for read-only analysis
    (ffprobe, idet), which a dry run still needs to plan the processing."""

    dry_run = False

    def __init__(self, reporter: ProgressReporter | None = None, log: logging.Logger | None = None):
        self.reporter = reporter or NullReporter()
        self.log = log or logging.getLogger("vrestore")

    def capture(self, cmd: Command, check: bool = True) -> subprocess.CompletedProcess[str]:
        self.log.debug("$ %s", cmd.display())
        try:
            proc = subprocess.run(
                cmd.args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                stdin=subprocess.DEVNULL,
            )
        except FileNotFoundError as exc:
            raise ToolNotFoundError(f"Could not start {cmd.args[0]}: {exc}") from exc
        if check and proc.returncode != 0:
            self.log.debug("stderr:\n%s", proc.stderr)
            raise CommandError(cmd.description, cmd.display(), proc.returncode, _tail(proc.stderr))
        return proc

    def run(self, cmd: Command) -> str:
        """Run a processing command. Returns its stderr if cmd.keep_output, else ''."""
        raise NotImplementedError


class SubprocessRunner(Runner):
    """Runs commands, feeding FFmpeg's -progress output into the reporter."""

    def run(self, cmd: Command) -> str:
        args = list(cmd.args)
        if cmd.progress:
            args[1:1] = ["-progress", "pipe:1", "-nostats"]
        self.log.info("%s", cmd.description)
        self.log.debug("$ %s", display_command(args))

        tail: deque[str] = deque(maxlen=TAIL_LINES)
        kept: list[str] = []
        ffmpeg_log = logging.getLogger("vrestore.ffmpeg")

        def drain(stream: IO[str]) -> None:
            for line in stream:
                line = line.rstrip()
                if line:
                    tail.append(line)
                    if cmd.keep_output:
                        kept.append(line)
                    ffmpeg_log.debug("%s", line)

        with self.reporter.task(cmd.description, total=cmd.duration) as update:
            try:
                proc = subprocess.Popen(
                    args,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    stdin=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                )
            except FileNotFoundError as exc:
                raise ToolNotFoundError(f"Could not start {args[0]}: {exc}") from exc

            assert proc.stdout is not None and proc.stderr is not None
            reader = threading.Thread(target=drain, args=(proc.stderr,), daemon=True)
            reader.start()
            try:
                for line in proc.stdout:
                    if cmd.progress:
                        seconds = parse_progress_line(line)
                        if seconds is not None:
                            update(seconds)
                    else:
                        drain_line = line.rstrip()
                        if drain_line:
                            tail.append(drain_line)
                returncode = proc.wait()
            except BaseException:
                proc.kill()
                proc.wait()
                raise
            finally:
                reader.join(timeout=5)

            if returncode != 0:
                raise CommandError(cmd.description, display_command(args), returncode, list(tail))
        return "\n".join(kept)


def parse_progress_line(line: str) -> float | None:
    """Return output time in seconds from an FFmpeg -progress line, if it carries one."""
    key, _, value = line.strip().partition("=")
    # out_time_ms is (despite its name) also in microseconds.
    if key in ("out_time_us", "out_time_ms"):
        try:
            micro = int(value)
        except ValueError:
            return None
        return micro / 1_000_000 if micro >= 0 else None
    return None


class DryRunRunner(Runner):
    """Prints processing commands instead of running them."""

    dry_run = True

    def __init__(self, reporter: ProgressReporter | None = None, log: logging.Logger | None = None,
                 out: IO[str] | None = None):
        super().__init__(reporter, log)
        self.out = out
        self.commands: list[Command] = []

    def run(self, cmd: Command) -> str:
        self.commands.append(cmd)
        self.log.debug("[dry-run] %s", cmd.display())
        out = self.out or sys.stdout
        out.write(f"# {cmd.description}\n{cmd.display()}\n\n")
        out.flush()
        return ""
