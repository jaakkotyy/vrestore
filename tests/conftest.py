from __future__ import annotations

import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

from vrestore.config import PipelineConfig
from vrestore.context import Context
from vrestore.ffmpeg.command import Command
from vrestore.ffmpeg.runner import DryRunRunner
from vrestore.media import AudioInfo, FieldOrder, InterlaceInfo, MediaInfo, VideoInfo
from vrestore.presets import build_config


def make_media(
    *,
    width: int = 720,
    height: int = 576,
    fps: Fraction = Fraction(25),
    interlaced: bool = True,
    field_order: FieldOrder = FieldOrder.TFF,
    audio: bool = True,
    vfr: bool = False,
    duration: float = 60.0,
    sar: Fraction = Fraction(16, 15),
    path: Path = Path("input.avi"),
) -> MediaInfo:
    """A fake probe result, so planning can be tested without any video file."""
    video = VideoInfo(
        index=0,
        codec="dvvideo",
        width=width,
        height=height,
        fps=fps,
        is_vfr=vfr,
        sar=sar,
        pix_fmt="yuv420p",
        field_order=field_order if interlaced else FieldOrder.PROGRESSIVE,
        duration=duration,
    )
    audio_info = AudioInfo(index=1, codec="pcm_s16le", sample_rate=48000, channels=2) if audio else None
    interlace = InterlaceInfo(
        interlaced=interlaced,
        field_order=field_order if interlaced else FieldOrder.PROGRESSIVE,
        source="idet",
    )
    return MediaInfo(
        path=path,
        format_name="avi",
        duration=duration,
        size=None,
        video=video,
        audio=audio_info,
        interlace=interlace,
    )


class FakeRunner(DryRunRunner):
    """Dry-run runner whose analysis passes return canned FFmpeg stderr instead of running FFmpeg."""

    def __init__(self, stderr: str | list[str] = ""):
        super().__init__()
        self.responses = list(stderr) if isinstance(stderr, list) else None
        self.default = stderr if isinstance(stderr, str) else ""
        self.captured: list[Command] = []

    def capture(self, cmd: Command, check: bool = True) -> subprocess.CompletedProcess[str]:
        self.captured.append(cmd)
        stderr = self.responses.pop(0) if self.responses else self.default
        return subprocess.CompletedProcess(cmd.args, 0, "", stderr)


def make_context(config: PipelineConfig | None = None, runner: FakeRunner | None = None, **media_kwargs) -> Context:
    return Context(config=config or PipelineConfig(), media=make_media(**media_kwargs), runner=runner or FakeRunner())


def preset_config(name: str, *overrides: dict) -> PipelineConfig:
    return build_config(name, list(overrides), user_config=None)


@pytest.fixture
def vhs_config() -> PipelineConfig:
    return preset_config("vhs")
