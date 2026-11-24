from fractions import Fraction
from pathlib import Path

import pytest

from vrestore.errors import ProbeError
from vrestore.media import FieldOrder, IdetCounts, parse_ratio, snap_rate
from vrestore.probe import (
    choose_frame_rate,
    decide_interlacing,
    parse_ffprobe,
    parse_idet,
    sample_positions,
)

FFPROBE_DV = {
    "streams": [
        {
            "index": 0,
            "codec_type": "video",
            "codec_name": "dvvideo",
            "width": 720,
            "height": 576,
            "sample_aspect_ratio": "16:15",
            "pix_fmt": "yuv420p",
            "field_order": "bb",
            "r_frame_rate": "25/1",
            "avg_frame_rate": "25/1",
            "duration": "62.400000",
            "nb_frames": "1560",
        },
        {
            "index": 1,
            "codec_type": "audio",
            "codec_name": "pcm_s16le",
            "sample_rate": "48000",
            "channels": 2,
            "channel_layout": "stereo",
        },
    ],
    "format": {"format_name": "avi", "duration": "62.400000", "size": "224640000"},
}

IDET_STDERR = """\
[Parsed_idet_0 @ 000001] Repeated Fields: Neither:   301 Top:     0 Bottom:     0
[Parsed_idet_0 @ 000001] Single frame detection: TFF:   180 BFF:     3 Progressive:    60 Undetermined:    58
[Parsed_idet_0 @ 000001] Multi frame detection: TFF:   270 BFF:     0 Progressive:    25 Undetermined:     6
"""


def test_parse_ffprobe_dv():
    media = parse_ffprobe(FFPROBE_DV, Path("tape.avi"))
    v = media.video
    assert (v.width, v.height, v.fps, v.is_vfr) == (720, 576, Fraction(25), False)
    assert v.sar == Fraction(16, 15)
    assert v.field_order is FieldOrder.BFF
    assert v.nb_frames == 1560
    assert media.duration == pytest.approx(62.4)
    assert media.audio is not None and media.audio.sample_rate == 48000
    assert media.interlace is None  # filled in by idet later


def test_parse_ffprobe_without_video_fails():
    data = {"streams": [{"codec_type": "audio", "codec_name": "mp3"}], "format": {}}
    with pytest.raises(ProbeError, match="No video stream"):
        parse_ffprobe(data, Path("song.mp3"))


def test_attached_cover_art_is_not_the_video():
    data = {
        "streams": [
            {"index": 0, "codec_type": "video", "codec_name": "mjpeg", "width": 300, "height": 300,
             "avg_frame_rate": "0/0", "r_frame_rate": "90000/1", "disposition": {"attached_pic": 1}},
            {**FFPROBE_DV["streams"][0], "index": 1},
        ],
        "format": {},
    }
    assert parse_ffprobe(data, Path("x.mkv")).video.index == 1


@pytest.mark.parametrize(
    ("text", "expected"),
    [("30000/1001", Fraction(30000, 1001)), ("16:15", Fraction(16, 15)), ("0/0", None), ("N/A", None), ("25", 25)],
)
def test_parse_ratio(text, expected):
    assert parse_ratio(text) == expected


def test_snap_rate_to_ntsc():
    assert snap_rate(Fraction(29.9701)) == Fraction(30000, 1001)
    assert snap_rate(Fraction(18)) == 18


@pytest.mark.parametrize("rate", [24, 30, 60])
def test_snap_rate_keeps_exact_integer_rates(rate):
    # 24 and 23.976 are within 0.1% of each other; an exact 24 must stay 24.
    assert snap_rate(Fraction(rate)) == rate
    assert snap_rate(Fraction(rate * 1000, 1001)) == Fraction(rate * 1000, 1001)


def test_frame_rate_field_rate_is_not_vfr():
    fps, vfr = choose_frame_rate(Fraction(25), Fraction(50))
    assert (fps, vfr) == (25, False)


def test_frame_rate_vfr_detected():
    # Phone footage: nominal 30 fps, actual average 29 fps.
    fps, vfr = choose_frame_rate(Fraction(29), Fraction(30))
    assert vfr
    assert fps == 29


def test_frame_rate_falls_back_to_r_frame_rate():
    assert choose_frame_rate(None, Fraction(25)) == (Fraction(25), False)


def test_parse_idet_uses_multi_frame_line():
    assert parse_idet(IDET_STDERR) == IdetCounts(tff=270, bff=0, progressive=25, undetermined=6)
    assert parse_idet("no idet output here") is None


def test_decide_interlaced_tff():
    info = decide_interlacing(IdetCounts(tff=270, progressive=25), FieldOrder.UNKNOWN)
    assert (info.interlaced, info.field_order, info.source) == (True, FieldOrder.TFF, "idet")


def test_decide_progressive():
    info = decide_interlacing(IdetCounts(tff=8, progressive=900), FieldOrder.UNKNOWN)
    assert not info.interlaced
    assert info.field_order is FieldOrder.PROGRESSIVE


def test_weak_combing_confirmed_by_metadata():
    # Mostly static tape footage: little combing, but the file says bottom field first.
    info = decide_interlacing(IdetCounts(bff=60, progressive=900), FieldOrder.BFF)
    assert info.interlaced and info.field_order is FieldOrder.BFF


def test_noise_without_consistent_field_order_is_progressive():
    # Measured on a noisy progressive test clip: idet sees "combing" in both orders.
    info = decide_interlacing(IdetCounts(tff=29, bff=23, progressive=22, undetermined=1), FieldOrder.UNKNOWN)
    assert not info.interlaced


def test_balanced_combing_defers_to_metadata():
    info = decide_interlacing(IdetCounts(tff=100, bff=90, progressive=50), FieldOrder.BFF)
    assert (info.interlaced, info.field_order, info.source) == (True, FieldOrder.BFF, "metadata")


def test_idet_disagreeing_with_metadata_wins():
    info = decide_interlacing(IdetCounts(tff=400, bff=10, progressive=50), FieldOrder.BFF)
    assert info.field_order is FieldOrder.TFF


def test_no_idet_data_falls_back_to_metadata():
    info = decide_interlacing(IdetCounts(undetermined=300), FieldOrder.BFF)
    assert (info.interlaced, info.source) == (True, "metadata")
    assert not decide_interlacing(None, FieldOrder.UNKNOWN).interlaced


def test_sample_positions_spread_over_long_file():
    assert sample_positions(3600, Fraction(25), 3, 300) == [900.0, 1800.0, 2700.0]


def test_sample_positions_short_file_starts_at_zero():
    assert sample_positions(20, Fraction(25), 3, 300) == [0.0]
    assert sample_positions(None, Fraction(25), 3, 300) == [0.0]
