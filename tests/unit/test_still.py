"""--still: one frame, original and restored side by side, as a PNG."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import pytest

from tests.conftest import FakeRunner, make_media, preset_config
from tests.unit.test_pipeline import arg_after
from vrestore.cli import preview_output
from vrestore.context import Context
from vrestore.display import plan_table
from vrestore.errors import ConfigError
from vrestore.pipeline import build_plan
from vrestore.preview import STILL_LEAD, STILL_TAIL, check_still_output, still_filters, still_window


def test_window_renders_a_lead_in_before_the_frame():
    w = still_window(37.0, total=50.0)
    assert (w.start, w.duration, w.offset) == (37.0 - STILL_LEAD, STILL_LEAD + STILL_TAIL, STILL_LEAD)


def test_window_at_the_start_and_the_end():
    assert still_window(0.5, 50.0) == still_window(0.5)  # no lead-in before 0
    assert still_window(0.5).start == 0 and still_window(0.5).offset == 0.5
    end = still_window(49.9, total=50.0)
    assert end.start + end.duration == pytest.approx(50.0)


def test_filters_keep_one_frame_and_convert_to_rgb():
    rendered = [f.render() for f in still_filters(2.0, Fraction(50), "bt601")]
    assert rendered == [
        "trim=start=1.99",  # half a frame early so rounding cannot skip it
        "setpts=PTS-STARTPTS",
        "scale=in_color_matrix=bt601:flags=bicubic+full_chroma_int+accurate_rnd",
        "format=rgb24",
    ]


def test_only_png_output():
    check_still_output(Path("frame.PNG"))
    with pytest.raises(ConfigError, match="PNG"):
        check_still_output(Path("frame.mp4"))


def test_default_output_name():
    assert preview_output(Path("tape.avi"), 97, "still", ".png") == Path("tape-still-01-37.png")


def still_plan(preset: str, *overrides: dict, offset: float = 2.0, start: float = 35.0, **media):
    media = {"interlaced": False, "duration": 50.0, **media}
    ctx = Context(
        config=preset_config(preset, *overrides),
        media=make_media(**media),
        runner=FakeRunner(""),
        workdir=Path("work"),
        start=start,
        duration=offset + STILL_TAIL,
        still_offset=offset,
    )
    return ctx, build_plan(ctx, Path("frame.png"))


def test_plan_writes_one_png_frame_without_sound():
    _, plan = still_plan("vhs", {"interpolate": {"enabled": True}})
    args = plan.commands[0].args
    graph = arg_after(args, "-filter_complex")
    assert graph.endswith("hstack=inputs=2:shortest=1,trim=start=1.99,setpts=PTS-STARTPTS,"
                          "scale=in_color_matrix=bt601:flags=bicubic+full_chroma_int+accurate_rnd,format=rgb24[vout]")
    assert "[aout]" not in graph and "0:a:0" not in args
    assert args[args.index("-frames:v"):args.index("-frames:v") + 6] == ["-frames:v", "1", "-update", "1", "-c:v", "png"]
    assert "-an" in args and "libx264" not in args
    assert plan.required_encoders == {"png"}
    assert {"trim", "hstack", "scale", "format"} <= plan.required_filters
    assert plan.commands[0].description == "Render still frame (crop + denoise + color + interpolate)"


def test_film_speed_fix_moves_the_frame_in_output_time():
    # 18 fps film scanned at 25 and slowed to 18: one input second becomes 25/18 output seconds,
    # and the output runs at 25 fps again after the frame rate stage.
    _, plan = still_plan("film_super8", {"timing": {"enabled": True}, "stabilize": {"enabled": False}},
                         offset=1.8)
    graph = arg_after(plan.commands[0].args, "-filter_complex")
    offset_out = 1.8 * 25 / 18
    assert f"trim=start={round(offset_out - 0.5 / 25, 6)}" in graph  # 2.48


def test_plan_table_names_the_still(capsys):
    from rich.console import Console

    _, plan = still_plan("vhs")
    console = Console(width=200)
    console.print(plan_table(plan))
    out = capsys.readouterr().out
    assert "still" in out and "one frame at 0:37" in out and "frame.png" in out
    assert "encode" not in out.split("still")[-1]
