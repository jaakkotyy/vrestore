"""A small builder for FFmpeg command lines."""

from __future__ import annotations

import os
import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from vrestore.ffmpeg.filters import Filter, render_labeled_chain


# Characters that PowerShell or cmd.exe would interpret if left unquoted.
_WINDOWS_SPECIAL = set(" \t;&|<>()[]{},'`@#")


def _quote_windows(arg: str) -> str:
    if arg and not (_WINDOWS_SPECIAL & set(arg)) and '"' not in arg:
        return arg
    return '"' + arg.replace('"', '\\"') + '"'


def display_command(args: Sequence[str], windows: bool | None = None) -> str:
    """Quote a command for copy-pasting into the user's shell (PowerShell/cmd or POSIX)."""
    if windows is None:
        windows = os.name == "nt"
    if windows:
        text = " ".join(_quote_windows(str(a)) for a in args)
        # PowerShell needs the call operator to run a quoted executable path.
        return f"& {text}" if text.startswith('"') else text
    return shlex.join(str(a) for a in args)


@dataclass
class Command:
    args: list[str]
    description: str
    duration: float | None = None  # output duration in seconds, for progress
    progress: bool = True  # True for ffmpeg commands that accept -progress
    keep_output: bool = False  # Runner.run returns the full stderr (e.g. loudnorm's JSON report)

    def display(self) -> str:
        return display_command(self.args)


VULKAN_DEVICE = "vk"


def vulkan_device_args(index: int | None = None) -> list[str]:
    """Global options that create a Vulkan device for hwupload / *_vulkan filters."""
    spec = f"vulkan={VULKAN_DEVICE}" + (f":{index}" if index is not None else "")
    return ["-init_hw_device", spec, "-filter_hw_device", VULKAN_DEVICE]


def format_time(seconds: float) -> str:
    return f"{seconds:.3f}"


class FFmpegCommand:
    """Collects inputs, a filter_complex graph, stream maps and output options."""

    def __init__(self, ffmpeg: Path | str):
        self.ffmpeg = str(ffmpeg)
        self.global_options = ["-hide_banner", "-nostdin", "-y"]
        self._inputs: list[list[str]] = []
        self._chains: list[str] = []
        self.filter_names: set[str] = set()
        self._maps: list[str] = []
        self._output_options: list[str] = []

    def add_input(
        self,
        path: Path | str,
        *,
        start: float | None = None,
        duration: float | None = None,
        options: Sequence[str] = (),
    ) -> int:
        """Add an input. start/duration are input options (fast, accurate seek when transcoding)."""
        args: list[str] = list(options)
        if start:
            args += ["-ss", format_time(start)]
        if duration is not None:
            args += ["-t", format_time(duration)]
        args += ["-i", str(path)]
        self._inputs.append(args)
        return len(self._inputs) - 1

    def add_chain(self, inputs: Sequence[str], filters: Sequence[Filter], outputs: Sequence[str]) -> None:
        if not filters:
            raise ValueError("a filter chain needs at least one filter")
        self._chains.append(render_labeled_chain(inputs, filters, outputs))
        self.filter_names |= {f.name for f in filters}

    def map(self, spec: str) -> None:
        self._maps += ["-map", spec]

    def output_options(self, *args: str) -> None:
        self._output_options += list(args)

    @property
    def filter_graph(self) -> str:
        return ";".join(self._chains)

    def build(self, output: Path | str, description: str, duration: float | None = None) -> Command:
        args = [self.ffmpeg, *self.global_options]
        for input_args in self._inputs:
            args += input_args
        if self._chains:
            args += ["-filter_complex", self.filter_graph]
        args += self._maps
        args += self._output_options
        args.append(str(output))
        return Command(args=args, description=description, duration=duration)
