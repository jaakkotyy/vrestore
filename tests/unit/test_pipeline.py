"""Planning tests: full FFmpeg command lines from a fake probe result."""

from fractions import Fraction
from pathlib import Path

import pytest

from vrestore.context import Context
from vrestore.errors import ConfigError
from vrestore.pipeline import build_plan, execute, partial_path
from tests.conftest import make_media, preset_config

OUT = Path("out.mp4")


def plan_for(preset="vhs", *overrides, start=None, duration=None, **media):
    ctx = Context(config=preset_config(preset, *overrides), media=make_media(**media), start=start, duration=duration)
    return ctx, build_plan(ctx, OUT)


def arg_after(args, flag):
    return args[args.index(flag) + 1]


def test_vhs_plan_fuses_stages_into_one_graph():
    _, plan = plan_for("vhs")
    assert [p.name for p in plan.stages] == ["deinterlace", "denoise", "audio"]
    assert len(plan.commands) == 1
    args = plan.commands[0].args
    assert arg_after(args, "-filter_complex") == (
        "[0:v:0]bwdif=mode=send_field:parity=tff:deint=all,"
        "hqdn3d=luma_spatial=4:chroma_spatial=6:luma_tmp=6:chroma_tmp=9[vout];"
        "[0:a:0]aresample=async=1:first_pts=0[aout]"
    )
    assert args[args.index("-map") : args.index("-map") + 4] == ["-map", "[vout]", "-map", "[aout]"]
    assert arg_after(args, "-c:v") == "libx264"
    assert arg_after(args, "-c:a") == "aac"
    assert args[-1] == str(partial_path(OUT))
    assert plan.output_format.fps == 50


def test_progressive_input_skips_deinterlace():
    _, plan = plan_for("vhs", interlaced=False)
    assert "deinterlace" not in [p.name for p in plan.stages]
    assert "bwdif" not in arg_after(plan.commands[0].args, "-filter_complex")
    assert plan.output_format.fps == 25


def test_no_filters_maps_streams_directly():
    _, plan = plan_for("default", {"denoise": {"enabled": False}, "audio": {"sync": False}}, interlaced=False)
    args = plan.commands[0].args
    assert "-filter_complex" not in args
    assert ["-map", "0:v:0", "-map", "0:a:0"] == args[args.index("-map") : args.index("-map") + 4]


def test_no_audio_stream():
    _, plan = plan_for("vhs", audio=False)
    args = plan.commands[0].args
    assert "[aout]" not in args
    assert "-an" in args
    assert "aac" not in plan.required_encoders


def test_audio_dropped_on_request():
    _, plan = plan_for("vhs", {"audio": {"keep": False}})
    assert "-an" in plan.commands[0].args


def test_start_and_duration_are_input_options():
    _, plan = plan_for("vhs", start=30, duration=10)
    args = plan.commands[0].args
    assert args.index("-ss") < args.index("-i")
    assert arg_after(args, "-ss") == "30.000"
    assert arg_after(args, "-t") == "10.000"
    assert plan.commands[0].duration == pytest.approx(10)


def test_progress_duration_clamped_to_end_of_file():
    _, plan = plan_for("vhs", start=55, duration=10)  # the fake file is 60 s long
    assert plan.commands[0].duration == pytest.approx(5)


def test_vfr_input_gets_constant_rate_first():
    _, plan = plan_for("vhs", vfr=True, interlaced=False, fps=Fraction(30000, 1001))
    graph = arg_after(plan.commands[0].args, "-filter_complex")
    assert graph.startswith("[0:v:0]fps=30000/1001,hqdn3d=")


def test_required_filters_and_encoders():
    _, plan = plan_for("vhs", {"encode": {"codec": "h265"}})
    assert plan.required_filters == {"bwdif", "hqdn3d", "aresample"}
    assert plan.required_encoders == {"libx265", "aac"}


def test_unsupported_container_rejected():
    ctx = Context(config=preset_config("vhs"), media=make_media())
    with pytest.raises(ConfigError, match="Unsupported output"):
        build_plan(ctx, Path("out.avi"))


def test_metadata_is_preserved():
    _, plan = plan_for("vhs")
    assert arg_after(plan.commands[0].args, "-map_metadata") == "0"


def test_dry_run_prints_and_writes_nothing(tmp_path, capsys):
    ctx = Context(config=preset_config("vhs"), media=make_media())
    plan = build_plan(ctx, tmp_path / "out.mp4")
    execute(ctx, plan)
    printed = capsys.readouterr().out
    assert "bwdif=mode=send_field" in printed
    assert not list(tmp_path.iterdir())
