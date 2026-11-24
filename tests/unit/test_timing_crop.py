"""Speed fix, frame-rate conversion, crop and deflicker stages."""

from fractions import Fraction

import pytest

from vrestore.cli import cli_overrides
from vrestore.config import CropConfig, CropFill, DeflickerConfig, TimingConfig, TimingMethod
from vrestore.errors import ConfigError
from vrestore.ffmpeg.filters import Filter
from vrestore.media import StreamFormat
from vrestore.stages.crop import Box, CropStage, align_inward, parse_cropdetect, resolve_crop
from vrestore.stages.deflicker import DeflickerStage
from vrestore.stages.timing import FrameRateStage, TimingStage
from tests.conftest import FakeRunner, make_context

SCAN_25 = StreamFormat(720, 576, Fraction(25))
PAL = StreamFormat(720, 576, Fraction(25), sar=Fraction(16, 15), pix_fmt="yuv420p")


def rendered(filters: list[Filter]) -> list[str]:
    return [f.render() for f in filters]


# --------------------------------------------------------------------------- timing


def test_retime_25_to_18():
    stage = TimingStage(TimingConfig(enabled=True))
    ctx = make_context(interlaced=False)
    assert rendered(stage.build_filters(ctx, SCAN_25)) == ["settb=1/18", "setpts=N", "fps=18"]
    out = stage.output_format(ctx, SCAN_25)
    assert out.fps == 18
    assert out.speed == Fraction(18, 25)


def test_retime_from_ntsc_rate():
    stage = TimingStage(TimingConfig(enabled=True, film_fps=16))
    out = stage.output_format(make_context(), SCAN_25.evolve(fps=Fraction(30000, 1001)))
    assert out.speed == Fraction(16 * 1001, 30000)


def test_retime_noop_when_already_at_film_rate():
    stage = TimingStage(TimingConfig(enabled=True))
    at_18 = SCAN_25.evolve(fps=Fraction(18))
    assert stage.build_filters(make_context(), at_18) == []
    assert stage.output_format(make_context(), at_18).speed == 1


def test_decimate_keeps_speed():
    stage = TimingStage(TimingConfig(enabled=True, method=TimingMethod.DECIMATE, decimate_params={"hi": 1024}))
    assert rendered(stage.build_filters(make_context(), SCAN_25)) == ["mpdecimate=hi=1024", "fps=18"]
    out = stage.output_format(make_context(), SCAN_25)
    assert (out.fps, out.speed) == (18, 1)


def test_retime_on_interlaced_input_warns(caplog):
    stage = TimingStage(TimingConfig(enabled=True))
    ctx = make_context(interlaced=True)
    ctx.log.propagate = True
    with caplog.at_level("WARNING", logger="vrestore"):
        stage.analyze(ctx, SCAN_25, [])
    assert "decimate" in caplog.text


@pytest.mark.parametrize(("target", "expected"), [("source", Fraction(25)), (24, Fraction(24)), (29.97, Fraction(30000, 1001))])
def test_frame_rate_targets(target, expected):
    stage = FrameRateStage(TimingConfig(enabled=True, target_fps=target))
    ctx = make_context(interlaced=False)
    at_18 = SCAN_25.evolve(fps=Fraction(18))
    assert stage.is_enabled(ctx, at_18)
    assert stage.build_filters(ctx, at_18) == [Filter("fps", expected)]
    assert stage.output_format(ctx, at_18).fps == expected


def test_frame_rate_film_target_and_disabled_timing():
    ctx = make_context(interlaced=False)
    at_18 = SCAN_25.evolve(fps=Fraction(18))
    assert not FrameRateStage(TimingConfig(enabled=True, target_fps="film")).is_enabled(ctx, at_18)
    assert not FrameRateStage(TimingConfig(enabled=False)).is_enabled(ctx, at_18)
    assert not FrameRateStage(TimingConfig(enabled=True)).is_enabled(ctx, SCAN_25)  # already at target


# --------------------------------------------------------------------------- crop helpers

CROPDETECT_LOG = """\
[Parsed_cropdetect_1 @ 0] x1:20 x2:699 y1:4 y2:571 w:678 h:566 x:22 y:6 pts:1 t:0.04 limit:0.094 crop=678:566:22:6
[Parsed_cropdetect_1 @ 0] x1:10 x2:709 y1:2 y2:573 w:698 h:570 x:10 y:2 pts:2 t:0.08 limit:0.094 crop=698:570:10:2
"""


def test_parse_cropdetect_takes_last_result():
    assert parse_cropdetect(CROPDETECT_LOG) == Box(698, 570, 10, 2)
    assert parse_cropdetect("nothing") is None


def test_box_union_covers_both():
    assert Box(700, 560, 10, 8).union(Box(690, 570, 20, 2)) == Box(700, 570, 10, 2)


def test_align_inward_never_grows():
    assert align_inward(Box(703, 571, 9, 3), 2) == Box(702, 570, 10, 4)
    assert align_inward(Box(703, 480, 9, 0), 4) == Box(700, 480, 12, 0)


def test_resolve_detected_plus_head_switching():
    box = resolve_crop(720, 576, Box(704, 576, 8, 0), CropConfig(enabled=True, bottom=10), "yuv420p")
    assert box == Box(704, 566, 8, 0)


def test_resolve_ignores_implausible_detection(caplog):
    import logging

    log = logging.getLogger("test.crop")
    with caplog.at_level("WARNING", logger="test.crop"):
        box = resolve_crop(720, 576, Box(300, 200, 200, 180), CropConfig(enabled=True), "yuv420p", log)
    assert box == Box(720, 576)
    assert "Ignoring detected borders" in caplog.text


def test_manual_box_replaces_auto_and_edges():
    cfg = CropConfig(enabled=True, box="700:560:10:8", bottom=50)
    assert resolve_crop(720, 576, Box(600, 500, 50, 30), cfg, "yuv420p") == Box(700, 560, 10, 8)


def test_manual_box_outside_frame_is_an_error():
    with pytest.raises(ConfigError, match="does not fit"):
        resolve_crop(720, 576, None, CropConfig(enabled=True, box="720:576:8:0"), "yuv420p")


def test_crop_that_leaves_nothing_is_an_error():
    with pytest.raises(ConfigError, match="leaves only"):
        resolve_crop(720, 576, None, CropConfig(enabled=True, top=300, bottom=300), "yuv420p")


def test_invalid_box_syntax_rejected_by_config():
    with pytest.raises(ValueError):
        CropConfig(box="700x560")


# --------------------------------------------------------------------------- crop stage


def test_crop_stage_analysis_unions_samples_and_sees_upstream():
    runner = FakeRunner(
        [
            "crop=704:560:8:8\n",
            "crop=700:570:10:2\n",
        ]
    )
    ctx = make_context(runner=runner, duration=600)
    stage = CropStage(CropConfig(enabled=True, samples=2, frames=50))
    upstream = [Filter("bwdif", mode="send_field")]
    stage.analyze(ctx, PAL, upstream)
    assert stage.detected == Box(704, 570, 8, 2)
    assert len(runner.captured) == 2
    vf = runner.captured[0].args[runner.captured[0].args.index("-vf") + 1]
    assert vf == "bwdif=mode=send_field,cropdetect=limit=24:round=2:reset=0"
    assert rendered(stage.build_filters(ctx, PAL)) == ["crop=w=704:h=570:x=8:y=2:exact=1"]
    out = stage.output_format(ctx, PAL)
    assert (out.width, out.height, out.sar) == (704, 570, Fraction(16, 15))


def test_crop_without_detection_or_edges_is_a_noop():
    ctx = make_context(runner=FakeRunner(""))
    stage = CropStage(CropConfig(enabled=True))
    stage.analyze(ctx, PAL, [])
    assert stage.build_filters(ctx, PAL) == []
    assert stage.describe(ctx, PAL) == "nothing to crop"


def test_crop_manual_box_runs_no_analysis():
    runner = FakeRunner()
    stage = CropStage(CropConfig(enabled=True, box="704:566:8:0"))
    stage.analyze(make_context(runner=runner), PAL, [])
    assert runner.captured == []
    assert stage.required_filters() == set()


def test_crop_fill_pad_and_scale():
    ctx = make_context()
    pad = CropStage(CropConfig(enabled=True, auto=False, bottom=10, fill=CropFill.PAD))
    assert rendered(pad.build_filters(ctx, PAL)) == [
        "crop=w=720:h=566:x=0:y=0:exact=1",
        "pad=width=720:height=576:x=0:y=0:color=black",
    ]
    assert pad.output_format(ctx, PAL).height == 576

    scale = CropStage(CropConfig(enabled=True, auto=False, bottom=10, fill=CropFill.SCALE))
    assert rendered(scale.build_filters(ctx, PAL))[1:] == ["scale=w=720:h=576:flags=lanczos", "setsar=16/15"]


# --------------------------------------------------------------------------- deflicker


def test_deflicker_filter():
    stage = DeflickerStage(DeflickerConfig(enabled=True, size=7, mode="pm"))
    assert rendered(stage.build_filters(make_context(), PAL)) == ["deflicker=size=7:mode=pm"]


# --------------------------------------------------------------------------- CLI


def test_cli_crop_choices():
    assert cli_overrides(crop="off") == {"crop": {"enabled": False}}
    assert cli_overrides(crop="auto")["crop"] == {"enabled": True, "auto": True, "box": None}
    assert cli_overrides(crop="704:566:8:0")["crop"] == {"enabled": True, "box": "704:566:8:0"}
    with pytest.raises(ConfigError):
        cli_overrides(crop="704x566")


def test_cli_film_fps_enables_timing():
    assert cli_overrides(film_fps=18, speed_fix=TimingMethod.DECIMATE) == {
        "timing": {"enabled": True, "film_fps": 18, "method": "decimate"}
    }


def test_cli_target_fps():
    assert cli_overrides(target_fps="film") == {"timing": {"target_fps": "film"}}
    assert cli_overrides(target_fps="30000/1001")["timing"]["target_fps"] == pytest.approx(29.97, abs=0.001)
    with pytest.raises(ConfigError):
        cli_overrides(target_fps="fast")


def test_planned_format_after_crop_uses_the_detected_borders():
    # Regression: the planner asked for the output format before the analysis
    # ran, so later stages (upscale geometry, preview, encode) saw the frame
    # cropped by the manual edges only.
    from pathlib import Path

    from tests.conftest import preset_config
    from vrestore.pipeline import build_plan
    from vrestore.tools import RealEsrgan

    detect = "[Parsed_cropdetect_0 @ 0] x1:10 x2:715 y1:0 y2:575 w:706 h:576 x:10 y:0 pts:0 t:0 crop=706:576:10:0\n"
    ctx = make_context(preset_config("vhs", {"upscale": {"enabled": True}}), FakeRunner(detect), interlaced=False)
    ctx.workdir = Path("work")
    ctx.realesrgan = RealEsrgan(Path("realesrgan-ncnn-vulkan.exe"), Path("models"))
    plan = build_plan(ctx, Path("out.mp4"))
    crop = next(p for p in plan.stages if p.name == "crop")
    assert crop.summary.startswith("706x566+10+0")  # detected sides, plus 10 lines at the bottom
    assert (crop.fmt_out.width, crop.fmt_out.height) == (706, 566)
    upscale = next(p for p in plan.stages if p.name == "upscale")
    assert (upscale.fmt_in.width, upscale.fmt_in.height) == (706, 566)
    # 706 * 16/15 * 2 = 1506 wide: square pixels, right shape
    assert (plan.output_format.width, plan.output_format.height) == (1506, 1132)
