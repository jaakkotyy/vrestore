"""Audio cleanup and two-pass loudness normalization (no real audio needed)."""

from __future__ import annotations

import dataclasses
import math
from fractions import Fraction

import pytest

from tests.conftest import make_context, make_media, preset_config
from vrestore.cli import DenoiseLevel, cli_overrides
from vrestore.config import AudioConfig, PipelineConfig
from vrestore.errors import VRestoreError
from vrestore.ffmpeg.command import Command
from vrestore.ffmpeg.runner import Runner
from vrestore.media import StreamFormat
from vrestore.presets import build_config
from vrestore.stages.audio import (
    AudioStage,
    LoudnessMeasurement,
    load_measurement,
    parse_ebur128,
    save_measurement,
)

FMT = StreamFormat.from_media(make_media(interlaced=False))

def summary(i: str, thresh: str, lra: str, peak: str) -> str:
    """What the ebur128 filter prints at the end of a run (FFmpeg 9.1)."""
    return f"""[Parsed_ebur128_1 @ 0000023a75ba6280] Summary:

  Integrated loudness:
    I:         {i} LUFS
    Threshold: {thresh} LUFS

  Loudness range:
    LRA:         {lra} LU
    Threshold: -54.2 LUFS
    LRA low:   -39.2 LUFS
    LRA high:  -32.0 LUFS

  True peak:
    Peak:      {peak} dBFS
[out#0/null @ 0000023a75b835c0] video:0KiB audio:517KiB subtitle:0KiB
"""


REPORT = summary("-34.2", "-44.2", "7.3", "-24.1")
SILENT_REPORT = summary("-70.0", "  0.0", "0.0", " -inf")


class MeasureRunner(Runner):
    """A real (non-dry) runner whose processing commands return canned stderr."""

    def __init__(self, stderr: str):
        super().__init__()
        self.stderr = stderr
        self.commands: list[Command] = []

    def run(self, cmd: Command) -> str:
        self.commands.append(cmd)
        return self.stderr if cmd.keep_output else ""


def rendered(filters) -> list[str]:
    return [f.render() for f in filters]


def loud_ctx(tmp_path, runner, **audio):
    config = PipelineConfig(audio=AudioConfig(loudness=True, sync=False, **audio))
    ctx = make_context(config, interlaced=False)
    ctx.runner = runner
    ctx.workdir = tmp_path / "job"
    return ctx


# --------------------------------------------------------------------------- cleanup chain


def test_cleanup_chain_order():
    stage = AudioStage(AudioConfig(highpass=70, lowpass=12000, denoise="medium"))
    slowed = FMT.evolve(speed=Fraction(18, 25))
    assert rendered(stage.build_audio_filters(make_context(), slowed)) == [
        "aresample=async=1:first_pts=0",
        "highpass=f=70",
        "lowpass=f=12000",
        "afftdn=nr=12:nf=-45:tn=1",
        "atempo=0.72",
    ]


@pytest.mark.parametrize(
    ("strength", "expected"),
    [("light", "afftdn=nr=6:nf=-50:tn=1"), ("strong", "afftdn=nr=20:nf=-40:tn=1")],
)
def test_afftdn_strengths(strength, expected):
    stage = AudioStage(AudioConfig(sync=False, denoise=strength))
    assert rendered(stage.build_audio_filters(make_context(), FMT)) == [expected]


@pytest.mark.parametrize("value", [False, "off", None])
def test_audio_denoise_off_values(value):
    assert AudioConfig(denoise=value).denoise is None


def test_band_limits_are_validated():
    with pytest.raises(ValueError):
        AudioConfig(lowpass=500)


def test_default_audio_is_untouched():
    stage = AudioStage(AudioConfig(sync=False))
    assert stage.build_audio_filters(make_context(), FMT) == []


# --------------------------------------------------------------------------- ebur128 summary


def test_parse_ebur128_summary():
    m = parse_ebur128(REPORT)
    assert m == LoudnessMeasurement(integrated=-34.2, true_peak=-24.1, lra=7.3, threshold=-44.2)
    assert m.usable


def test_parse_takes_last_summary():
    m = parse_ebur128(summary("-30.0", "-40.0", "1.0", "-9.0") + REPORT)
    assert m.integrated == -34.2


def test_parse_silent_summary():
    m = parse_ebur128(SILENT_REPORT)
    assert m.integrated == -70.0 and m.true_peak == -math.inf
    assert m.is_silent and not m.usable


def test_parse_without_summary_fails():
    with pytest.raises(VRestoreError, match="no ebur128 summary"):
        parse_ebur128("Error while filtering")


def test_measurement_round_trip_keeps_infinity(tmp_path):
    path = tmp_path / "m.json"
    save_measurement(path, parse_ebur128(SILENT_REPORT))
    assert load_measurement(path).true_peak == -math.inf
    assert load_measurement(tmp_path / "missing.json") is None


# --------------------------------------------------------------------------- two-pass flow


def test_measure_command_matches_final_cleanup(tmp_path):
    runner = MeasureRunner(REPORT)
    ctx = loud_ctx(tmp_path, runner, highpass=70, denoise="light")
    ctx.start, ctx.duration = 5.0, 10.0
    stage = AudioStage(ctx.config.audio)
    stage.analyze(ctx, FMT, [])

    (cmd,) = runner.commands
    assert cmd.keep_output
    args = cmd.args
    assert args[args.index("-ss") + 1] == "5.000" and args[args.index("-t") + 1] == "10.000"
    assert args[args.index("-filter_complex") + 1] == (
        "[0:a:0]highpass=f=70,afftdn=nr=6:nf=-50:tn=1,"
        "ebur128=peak=true:framelog=quiet[ameasure]"
    )
    assert args[-4:] == ["-sn", "-f", "null", "-"] and "-vn" in args
    assert cmd.duration == 10.0

    assert rendered(stage.build_audio_filters(ctx, FMT)) == [
        "highpass=f=70",
        "afftdn=nr=6:nf=-50:tn=1",
        "loudnorm=I=-16:TP=-1.5:LRA=11:measured_I=-34.2:measured_TP=-24.1:measured_LRA=7.3"
        ":measured_thresh=-44.2:offset=0:linear=true",
        "aresample=48000",
    ]
    assert "-34.2 -> -16 LUFS" in stage.describe(ctx, FMT)


def test_measurement_is_cached_and_reused(tmp_path):
    first = MeasureRunner(REPORT)
    ctx = loud_ctx(tmp_path, first)
    AudioStage(ctx.config.audio).analyze(ctx, FMT, [])
    assert len(first.commands) == 1
    assert len(list(ctx.workdir.glob("loudness-*.json"))) == 1

    again = MeasureRunner("should not be needed")
    ctx.runner = again
    stage = AudioStage(ctx.config.audio)
    stage.analyze(ctx, FMT, [])
    assert again.commands == []
    assert stage.reused and stage.measurement.integrated == -34.2
    assert "reused" in stage.describe(ctx, FMT)


def test_changed_cleanup_is_measured_again(tmp_path):
    runner = MeasureRunner(REPORT)
    ctx = loud_ctx(tmp_path, runner)
    AudioStage(ctx.config.audio).analyze(ctx, FMT, [])
    changed = AudioConfig(loudness=True, sync=False, highpass=80)
    AudioStage(changed).analyze(ctx, FMT, [])
    assert len(runner.commands) == 2


def test_silent_track_skips_normalization(tmp_path, caplog):
    ctx = loud_ctx(tmp_path, MeasureRunner(SILENT_REPORT), highpass=70)
    stage = AudioStage(ctx.config.audio)
    stage.analyze(ctx, FMT, [])
    assert rendered(stage.build_audio_filters(ctx, FMT)) == ["highpass=f=70"]
    assert "silent" in caplog.text
    assert "no normalization (silent track)" in stage.describe(ctx, FMT)


def test_dry_run_prints_measure_pass_and_uses_placeholders():
    config = PipelineConfig(audio=AudioConfig(loudness=True, sync=False))
    ctx = make_context(config, interlaced=False)  # FakeRunner is a dry-run runner
    stage = AudioStage(config.audio)
    stage.analyze(ctx, FMT, [])
    assert [c.description for c in ctx.runner.commands] == ["Audio: measure loudness"]
    (loudnorm, resample) = rendered(stage.build_audio_filters(ctx, FMT))
    assert loudnorm.startswith("loudnorm=I=-16:TP=-1.5:LRA=11:measured_I=-16:")
    assert resample == "aresample=48000"
    assert "measured at run time" in stage.describe(ctx, FMT)


def test_no_measurement_without_loudness():
    ctx = make_context(PipelineConfig(), interlaced=False)
    AudioStage(AudioConfig()).analyze(ctx, FMT, [])
    assert ctx.runner.commands == []


def test_resample_falls_back_to_48k_without_known_rate(tmp_path):
    ctx = loud_ctx(tmp_path, MeasureRunner(REPORT))
    ctx.media = dataclasses.replace(ctx.media, audio=dataclasses.replace(ctx.media.audio, sample_rate=None))
    stage = AudioStage(ctx.config.audio)
    stage.analyze(ctx, FMT, [])
    assert rendered(stage.build_audio_filters(ctx, FMT))[-1] == "aresample=48000"


# --------------------------------------------------------------------------- presets and CLI


def test_tape_presets_clean_and_normalize_audio():
    vhs = preset_config("vhs").audio
    assert (vhs.highpass, vhs.lowpass, vhs.denoise, vhs.loudness) == (70, 12000, "medium", True)
    assert preset_config("minidv").audio.denoise is None
    assert not preset_config("default").audio.loudness


def test_cli_audio_flags():
    overrides = cli_overrides(audio_denoise=DenoiseLevel.STRONG, target_lufs=-23, highpass=0, lowpass=9000)
    audio = build_config("vhs", [overrides], user_config=None).audio
    assert audio.denoise == "strong"
    assert audio.loudness and audio.target_lufs == -23
    assert audio.highpass is None  # 0 = off
    assert audio.lowpass == 9000


def test_cli_audio_off_switches():
    overrides = cli_overrides(audio_denoise=DenoiseLevel.OFF, loudnorm=False)
    audio = build_config("vhs", [overrides], user_config=None).audio
    assert audio.denoise is None and not audio.loudness
