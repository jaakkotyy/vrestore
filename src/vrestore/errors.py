"""Exceptions that are shown to the user as a plain message, without a traceback."""

from __future__ import annotations


class VRestoreError(Exception):
    """Base class for expected, user-facing errors."""


class ConfigError(VRestoreError):
    """Invalid preset, config file or command-line override."""


class ToolNotFoundError(VRestoreError):
    """An external program (ffmpeg, ffprobe, realesrgan) could not be located."""


class ToolCapabilityError(VRestoreError):
    """The external program exists but lacks a filter, encoder or feature we need."""


class ProbeError(VRestoreError):
    """The input file could not be read or analyzed."""


class CommandError(VRestoreError):
    """An external command exited with an error."""

    def __init__(self, description: str, command: str, returncode: int, output_tail: list[str]):
        self.description = description
        self.command = command
        self.returncode = returncode
        self.output_tail = output_tail
        lines = [f"{description} failed (exit code {returncode})."]
        if output_tail:
            lines.append("Last output:")
            lines.extend(f"  {line}" for line in output_tail)
        lines.append("The full command and output are in the log file.")
        super().__init__("\n".join(lines))
