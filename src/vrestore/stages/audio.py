"""Audio: cleanup, loudness normalization, and keeping it in sync with the video.

Audio is always read from the source file in the final FFmpeg pass, with the
same start/duration as the video. Any speed change made by a video stage is
carried in StreamFormat.speed and applied here with atempo, so sync holds no
matter which stages ran.

Filter order: timestamp sync -> highpass (rumble, hum) -> lowpass (hiss above
the format's range) -> afftdn (broadband tape noise) -> atempo -> loudnorm ->
resample back to the source rate.

Loudness normalization is two-pass: analyze() measures the cleaned audio, and
the final pass runs loudnorm in linear mode with those numbers, i.e. one fixed
gain, so quiet and loud scenes keep their relative levels (single-pass
loudnorm rides the gain like an automatic volume control). It falls back to
dynamic mode by itself only when the gain would push peaks over the ceiling.

The measurement uses the ebur128 filter rather than loudnorm's own first pass:
measured with FFmpeg 9.1, loudnorm under-reads material with loud and quiet
parts (by 1.4 LU on a 6 s clip, 0.5 LU at 20 s), which a short --preview would
inherit; ebur128 is exact at any length. The result is cached in the work
directory.
"""

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import asdict, dataclass
from fractions import Fraction
from typing import TYPE_CHECKING

from vrestore.config import AudioConfig, Strength
from vrestore.errors import VRestoreError
from vrestore.ffmpeg.command import Command, FFmpegCommand
from vrestore.ffmpeg.filters import Filter, render_chain
from vrestore.media import StreamFormat
from vrestore.stages.base import Stage

if TYPE_CHECKING:
    from vrestore.context import Context

ATEMPO_MIN = Fraction(1, 2)
ATEMPO_MAX = Fraction(100)

# afftdn: noise reduction in dB, noise floor in dB, tn=1 tracks a changing noise floor.
AFFTDN_TABLE: dict[Strength, dict[str, float | int]] = {
    Strength.LIGHT: {"nr": 6, "nf": -50, "tn": 1},
    Strength.MEDIUM: {"nr": 12, "nf": -45, "tn": 1},
    Strength.STRONG: {"nr": 20, "nf": -40, "tn": 1},
}

# Below this integrated loudness the track is treated as silent: normalizing it
# would only amplify hiss.
SILENCE_LUFS = -70.0
DEFAULT_SAMPLE_RATE = 48000


def atempo_chain(speed: Fraction) -> list[Filter]:
    """atempo accepts 0.5..100 per instance; chain instances for slower speeds."""
    if speed <= 0:
        raise ValueError("speed must be positive")
    filters: list[Filter] = []
    remaining = Fraction(speed)
    while remaining < ATEMPO_MIN:
        filters.append(Filter("atempo", float(ATEMPO_MIN)))
        remaining /= ATEMPO_MIN
    while remaining > ATEMPO_MAX:
        filters.append(Filter("atempo", float(ATEMPO_MAX)))
        remaining /= ATEMPO_MAX
    if remaining != 1:
        filters.append(Filter("atempo", float(remaining)))
    return filters


# --------------------------------------------------------------------------- loudness


@dataclass(frozen=True)
class LoudnessMeasurement:
    """EBU R128 statistics of the cleaned audio: what loudnorm's second pass needs."""

    integrated: float  # LUFS
    true_peak: float  # dBTP
    lra: float  # LU
    threshold: float  # LUFS, the relative gate of the integrated measurement

    @property
    def is_silent(self) -> bool:
        return not math.isfinite(self.integrated) or self.integrated <= SILENCE_LUFS

    @property
    def usable(self) -> bool:
        return not self.is_silent and all(math.isfinite(v) for v in (self.true_peak, self.lra, self.threshold))


_MEASUREMENT_KEYS = ("integrated", "true_peak", "lra", "threshold")
_NUMBER = r"(-?(?:inf|\d+(?:\.\d+)?))"
_SUMMARY = re.compile(
    r"Integrated loudness:\s+I:\s+" + _NUMBER + r" LUFS\s+Threshold:\s+" + _NUMBER + r" LUFS"
    r".*?Loudness range:\s+LRA:\s+" + _NUMBER + r" LU"
    r".*?True peak:\s+Peak:\s+" + _NUMBER + r" dBFS",
    re.DOTALL,
)


def parse_ebur128(stderr: str) -> LoudnessMeasurement:
    """Parse the last summary the ebur128 filter (peak=true) wrote to stderr."""
    found = _SUMMARY.findall(stderr)
    if not found:
        raise VRestoreError("Loudness analysis produced no ebur128 summary.")
    integrated, threshold, lra, peak = (float(v) for v in found[-1])
    return LoudnessMeasurement(integrated=integrated, true_peak=peak, lra=lra, threshold=threshold)


def save_measurement(path: os.PathLike[str] | str, measurement: LoudnessMeasurement) -> None:
    # json writes inf as Infinity, which json.loads reads back.
    partial = f"{os.fspath(path)}.part"
    with open(partial, "w", encoding="utf-8") as fh:
        json.dump(asdict(measurement), fh, indent=2)
    os.replace(partial, path)


def load_measurement(path: os.PathLike[str] | str) -> LoudnessMeasurement | None:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return LoudnessMeasurement(**{key: float(data[key]) for key in _MEASUREMENT_KEYS})
    except (OSError, ValueError, KeyError, TypeError):
        return None


# --------------------------------------------------------------------------- stage


class AudioStage(Stage):
    name = "audio"
    config: AudioConfig

    def __init__(self, config: AudioConfig):
        super().__init__(config)
        self.measurement: LoudnessMeasurement | None = None
        self.reused = False
        self.skipped_reason: str | None = None  # why normalization was skipped

    def is_enabled(self, ctx: Context, fmt: StreamFormat) -> bool:
        return self.config.keep and ctx.media.audio is not None

    # ------------------------------------------------------------------ filters

    def cleanup_filters(self, ctx: Context, fmt: StreamFormat) -> list[Filter]:
        """Everything before loudnorm. The loudness pass measures exactly this."""
        c = self.config
        filters: list[Filter] = []
        if c.sync:
            # Stretch/pad audio to its timestamps (absorbs capture drift and
            # dropped samples) and start it at 0 together with the video.
            filters.append(Filter("aresample", **{"async": 1, "first_pts": 0}))
        if c.highpass:
            filters.append(Filter("highpass", f=c.highpass))
        if c.lowpass:
            filters.append(Filter("lowpass", f=c.lowpass))
        if c.denoise is not None:
            filters.append(Filter("afftdn", **AFFTDN_TABLE[c.denoise]))
        filters += atempo_chain(fmt.speed)
        return filters

    def _targets(self) -> dict[str, float]:
        c = self.config
        return {"I": c.target_lufs, "TP": c.true_peak, "LRA": c.lra}

    def measure_filter(self) -> Filter:
        return Filter("ebur128", peak="true", framelog="quiet")

    def loudnorm_filter(self, m: LoudnessMeasurement) -> Filter:
        return Filter(
            "loudnorm",
            **self._targets(),
            measured_I=m.integrated,
            measured_TP=m.true_peak,
            measured_LRA=m.lra,
            measured_thresh=m.threshold,
            offset=0,  # only used by dynamic mode
            linear="true",
        )

    def sample_rate(self, ctx: Context) -> int:
        audio = ctx.media.audio
        return audio.sample_rate if audio and audio.sample_rate else DEFAULT_SAMPLE_RATE

    def normalizes(self) -> bool:
        return self.config.loudness and self.skipped_reason is None

    def build_audio_filters(self, ctx: Context, fmt: StreamFormat) -> list[Filter]:
        filters = self.cleanup_filters(ctx, fmt)
        if self.normalizes():
            m = self.measurement or placeholder_measurement(self.config)
            filters.append(self.loudnorm_filter(m))
            # loudnorm works (and outputs) at 192 kHz; go back to the source rate.
            filters.append(Filter("aresample", self.sample_rate(ctx)))
        return filters

    # ------------------------------------------------------------------ pass 1

    def measure_command(self, ctx: Context, fmt: StreamFormat) -> Command:
        cmd = FFmpegCommand(ctx.ffmpeg_path)
        src = cmd.add_input(ctx.media.path, start=ctx.start, duration=ctx.duration)
        cmd.add_chain([f"{src}:a:0"], [*self.cleanup_filters(ctx, fmt), self.measure_filter()], ["ameasure"])
        cmd.map("[ameasure]")
        cmd.output_options("-vn", "-sn", "-f", "null")
        duration = ctx.processed_duration
        if duration is not None:
            duration /= float(fmt.speed)
        command = cmd.build("-", description="Audio: measure loudness", duration=duration)
        command.keep_output = True
        return command

    def analyze(self, ctx: Context, fmt: StreamFormat, upstream: list[Filter]) -> None:
        self.measurement, self.reused, self.skipped_reason = None, False, None
        if not self.config.loudness:
            return
        c = self.config
        cache = None
        if ctx.workdir is not None:
            key = ctx.cache_key("ebur128", render_chain(self.cleanup_filters(ctx, fmt)), c.target_lufs,
                                c.true_peak, c.lra)
            cache = ctx.ensure_workdir() / f"loudness-{key}.json"
            cached = load_measurement(cache)
            if cached is not None:
                self.reused = True
                ctx.log.info("Reusing loudness measurement from an earlier run (%s)", cache.name)
                self._accept(ctx, cached)
                return

        stderr = ctx.runner.run(self.measure_command(ctx, fmt))
        if ctx.dry_run:
            ctx.log.info(
                "Dry run: the render command shows placeholder loudness values (measured_I=...); "
                "a real run fills them in from the measurement above."
            )
            return
        measurement = parse_ebur128(stderr)
        if cache is not None:
            save_measurement(cache, measurement)
        self._accept(ctx, measurement)

    def _accept(self, ctx: Context, m: LoudnessMeasurement) -> None:
        if m.usable:
            self.measurement = m
            return
        self.skipped_reason = "silent track" if m.is_silent else "unusable measurement"
        ctx.log.warning("Audio is silent or nearly so (%.1f LUFS): skipping loudness normalization.", m.integrated)

    def describe(self, ctx: Context, fmt: StreamFormat) -> str:
        c = self.config
        audio = ctx.media.audio
        parts = [f"{audio.codec} {audio.sample_rate or '?'} Hz" if audio else "no audio"]
        if c.sync:
            parts.append("timestamp sync")
        if c.highpass or c.lowpass:
            low = f"{c.highpass:g}" if c.highpass else "0"
            high = f"{c.lowpass:g}" if c.lowpass else "-"
            parts.append(f"band {low}-{high} Hz")
        if c.denoise is not None:
            parts.append(f"denoise {c.denoise.value}")
        if fmt.speed != 1:
            parts.append(f"tempo x{float(fmt.speed):.3f}")
        if c.loudness:
            if self.skipped_reason:
                parts.append(f"no normalization ({self.skipped_reason})")
            elif self.measurement:
                m = self.measurement
                note = ", reused" if self.reused else ""
                parts.append(f"loudness {m.integrated:.1f} -> {c.target_lufs:g} LUFS{note}")
            else:
                parts.append(f"loudness -> {c.target_lufs:g} LUFS (measured at run time)")
        return ", ".join(parts)


def placeholder_measurement(config: AudioConfig) -> LoudnessMeasurement:
    """Stand-in values for dry runs, where the measurement pass does not run."""
    return LoudnessMeasurement(
        integrated=config.target_lufs,
        true_peak=config.true_peak,
        lra=config.lra,
        threshold=config.target_lufs - 10,
    )
