from fractions import Fraction
from pathlib import Path

import pytest

from vrestore.config import (
    AudioConfig,
    DeinterlaceConfig,
    DeinterlaceMode,
    DenoiseConfig,
    DenoiseMethod,
    EncodeConfig,
    ParitySetting,
    Quality,
    Strength,
    VideoCodec,
)
from vrestore.ffmpeg.filters import Filter
from vrestore.media import FieldOrder, StreamFormat
from vrestore.stages.audio import AudioStage, atempo_chain
from vrestore.stages.deinterlace import DeinterlaceStage
from vrestore.stages.denoise import DenoiseStage
from vrestore.stages.encode import Encoder
from tests.conftest import make_context

INTERLACED = StreamFormat(720, 576, Fraction(25), interlaced=True, field_order=FieldOrder.TFF)
PROGRESSIVE = StreamFormat(720, 576, Fraction(25))


# --------------------------------------------------------------------------- deinterlace


def test_deinterlace_uses_detected_field_order():
    stage = DeinterlaceStage(DeinterlaceConfig())
    ctx = make_context()
    bff = INTERLACED.evolve(field_order=FieldOrder.BFF)
    assert stage.is_enabled(ctx, bff)
    assert stage.build_filters(ctx, bff) == [Filter("bwdif", mode="send_field", parity="bff", deint="all")]


def test_deinterlace_parity_override_wins():
    stage = DeinterlaceStage(DeinterlaceConfig(parity=ParitySetting.TFF))
    f = stage.build_filters(make_context(), INTERLACED.evolve(field_order=FieldOrder.BFF))[0]
    assert f.options["parity"] == "tff"


def test_deinterlace_unknown_order_falls_back_to_auto():
    stage = DeinterlaceStage(DeinterlaceConfig(force=True))
    f = stage.build_filters(make_context(), PROGRESSIVE.evolve(field_order=FieldOrder.UNKNOWN))[0]
    assert f.options["parity"] == "auto"


def test_send_field_doubles_frame_rate():
    stage = DeinterlaceStage(DeinterlaceConfig(mode=DeinterlaceMode.SEND_FIELD))
    out = stage.output_format(make_context(), INTERLACED)
    assert out.fps == 50
    assert not out.interlaced
    assert out.field_order is FieldOrder.PROGRESSIVE


def test_ntsc_send_field_keeps_exact_rate():
    stage = DeinterlaceStage(DeinterlaceConfig())
    out = stage.output_format(make_context(), INTERLACED.evolve(fps=Fraction(30000, 1001)))
    assert out.fps == Fraction(60000, 1001)


def test_send_frame_keeps_frame_rate():
    stage = DeinterlaceStage(DeinterlaceConfig(mode=DeinterlaceMode.SEND_FRAME))
    assert stage.output_format(make_context(), INTERLACED).fps == 25


def test_deinterlace_skipped_for_progressive_unless_forced():
    ctx = make_context()
    assert not DeinterlaceStage(DeinterlaceConfig()).is_enabled(ctx, PROGRESSIVE)
    assert DeinterlaceStage(DeinterlaceConfig(force=True)).is_enabled(ctx, PROGRESSIVE)
    assert not DeinterlaceStage(DeinterlaceConfig(enabled=False, force=True)).is_enabled(ctx, INTERLACED)


# --------------------------------------------------------------------------- denoise


@pytest.mark.parametrize(
    ("strength", "expected"),
    [
        (Strength.LIGHT, "hqdn3d=luma_spatial=2:chroma_spatial=3:luma_tmp=3:chroma_tmp=4.5"),
        (Strength.MEDIUM, "hqdn3d=luma_spatial=4:chroma_spatial=6:luma_tmp=6:chroma_tmp=9"),
        (Strength.STRONG, "hqdn3d=luma_spatial=6:chroma_spatial=9:luma_tmp=9:chroma_tmp=13.5"),
    ],
)
def test_hqdn3d_strengths(strength, expected):
    stage = DenoiseStage(DenoiseConfig(enabled=True, strength=strength))
    assert [f.render() for f in stage.build_filters(make_context(), PROGRESSIVE)] == [expected]


def test_nlmeans_medium():
    stage = DenoiseStage(DenoiseConfig(enabled=True, method=DenoiseMethod.NLMEANS))
    assert stage.build_filters(make_context(), PROGRESSIVE)[0].render() == "nlmeans=s=3.5:p=7:r=15"


def test_denoise_params_override_table():
    stage = DenoiseStage(DenoiseConfig(enabled=True, strength=Strength.LIGHT, params={"luma_tmp": 1}))
    assert stage.build_filters(make_context(), PROGRESSIVE)[0].options["luma_tmp"] == 1


def test_denoise_disabled_by_default():
    assert not DenoiseStage(DenoiseConfig()).is_enabled(make_context(), PROGRESSIVE)


# --------------------------------------------------------------------------- audio


def test_audio_sync_filter():
    stage = AudioStage(AudioConfig())
    filters = stage.build_audio_filters(make_context(), PROGRESSIVE)
    assert [f.render() for f in filters] == ["aresample=async=1:first_pts=0"]


def test_audio_follows_video_speed_change():
    stage = AudioStage(AudioConfig(sync=False))
    slowed = PROGRESSIVE.evolve(speed=Fraction(18, 25))
    assert [f.render() for f in stage.build_audio_filters(make_context(), slowed)] == ["atempo=0.72"]


def test_atempo_chains_below_half_speed():
    rendered = [f.render() for f in atempo_chain(Fraction(1, 5))]
    assert rendered == ["atempo=0.5", "atempo=0.5", "atempo=0.8"]


def test_audio_stage_skipped_without_audio_stream():
    ctx = make_context(audio=False)
    assert not AudioStage(AudioConfig()).is_enabled(ctx, PROGRESSIVE)


# --------------------------------------------------------------------------- encode


def test_h264_standard_defaults():
    args = Encoder(EncodeConfig()).output_args(PROGRESSIVE, Path("out.mp4"), has_audio=True)
    assert args == [
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart",
    ]


def test_h264_best_quality():
    s = Encoder(EncodeConfig(quality=Quality.BEST)).settings()
    assert (s.crf, s.preset) == (16, "slower")


def test_explicit_crf_and_preset_beat_quality_table():
    s = Encoder(EncodeConfig(quality=Quality.BEST, crf=22, preset="fast")).settings()
    assert (s.crf, s.preset) == (22, "fast")


def test_h265_in_mp4_gets_hvc1_tag_and_10bit_for_best():
    args = Encoder(EncodeConfig(codec=VideoCodec.H265, quality=Quality.BEST)).output_args(
        PROGRESSIVE, Path("out.mp4"), has_audio=False
    )
    assert args[:2] == ["-c:v", "libx265"]
    assert "yuv420p10le" in args
    assert args[args.index("-tag:v") + 1] == "hvc1"
    assert "-an" in args


def test_mkv_has_no_faststart():
    args = Encoder(EncodeConfig()).output_args(PROGRESSIVE, Path("out.mkv"), has_audio=True)
    assert "-movflags" not in args


def test_interlaced_output_is_flagged_for_x264():
    args = Encoder(EncodeConfig()).output_args(INTERLACED, Path("out.mp4"), has_audio=False)
    assert "+ildct+ilme" in args
    assert args[args.index("-field_order") + 1] == "tt"


def test_lossless_audio_has_no_bitrate():
    args = Encoder(EncodeConfig(audio_codec="flac")).audio_args()
    assert args == ["-c:a", "flac"]
