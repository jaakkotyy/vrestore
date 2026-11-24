"""Planning tests: full FFmpeg command lines from a fake probe result."""

from fractions import Fraction
from pathlib import Path

import pytest

from vrestore.context import Context
from vrestore.errors import ConfigError
from vrestore.pipeline import build_plan, execute, partial_path
from tests.conftest import FakeRunner, make_media, preset_config

OUT = Path("out.mp4")


def plan_for(preset="vhs", *overrides, start=None, duration=None, cropdetect="", **media):
    ctx = Context(
        config=preset_config(preset, *overrides),
        media=make_media(**media),
        runner=FakeRunner(cropdetect),
        workdir=Path("work"),  # dry run: never created
        start=start,
        duration=duration,
    )
    return ctx, build_plan(ctx, OUT)


def arg_after(args, flag):
    return args[args.index(flag) + 1]


def graph(plan) -> str:
    return arg_after(plan.commands[0].args, "-filter_complex")


def test_vhs_plan_fuses_stages_into_one_graph():
    _, plan = plan_for("vhs")
    assert [p.name for p in plan.stages] == ["deinterlace", "crop", "denoise", "color", "audio"]
    assert len(plan.commands) == 1
    args = plan.commands[0].args
    assert graph(plan) == (
        "[0:v:0]bwdif=mode=send_field:parity=tff:deint=all,"
        "crop=w=720:h=566:x=0:y=0:exact=1,"
        "hqdn3d=luma_spatial=4:chroma_spatial=6:luma_tmp=6:chroma_tmp=9,"
        "normalize=smoothing=50:independence=0:strength=0.6,"
        "eq=saturation=1.1[vout];"
        "[0:a:0]aresample=async=1:first_pts=0,highpass=f=70,lowpass=f=12000,afftdn=nr=12:nf=-45:tn=1,"
        # dry run: placeholder measurements (the measure pass did not run)
        "loudnorm=I=-16:TP=-1.5:LRA=11:measured_I=-16:measured_TP=-1.5:measured_LRA=11:measured_thresh=-26:offset=0:linear=true,aresample=48000[aout]"
    )
    assert args[args.index("-map") : args.index("-map") + 4] == ["-map", "[vout]", "-map", "[aout]"]
    assert arg_after(args, "-c:v") == "libx264"
    assert arg_after(args, "-c:a") == "aac"
    assert args[-1] == str(partial_path(OUT))
    assert plan.output_format.fps == 50
    assert (plan.output_format.width, plan.output_format.height) == (720, 566)


def test_detected_borders_combine_with_head_switching_crop():
    detect = "[Parsed_cropdetect_1 @ 0] x1:8 x2:711 y1:0 y2:575 w:704 h:576 x:8 y:0 crop=704:576:8:0\n"
    ctx, plan = plan_for("vhs", cropdetect=detect)
    assert "crop=w=704:h=566:x=8:y=0:exact=1" in graph(plan)
    # The border analysis saw the same frames as the crop: deinterlaced first.
    analysis = ctx.runner.captured[0].args
    assert arg_after(analysis, "-vf").startswith("bwdif=mode=send_field:parity=tff:deint=all,cropdetect=")


def test_progressive_input_skips_deinterlace():
    _, plan = plan_for("vhs", interlaced=False)
    assert "deinterlace" not in [p.name for p in plan.stages]
    assert "bwdif" not in graph(plan)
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
    assert graph(plan).startswith("[0:v:0]fps=30000/1001,crop=")


def test_film_retime_plan():
    _, plan = plan_for("film_super8", {"timing": {"enabled": True}}, interlaced=False, audio=True)
    names = [p.name for p in plan.stages]
    assert names == ["timing", "crop", "deflicker", "stabilize", "denoise", "color", "frame rate", "audio"]
    video, audio = graph(plan).split(";")
    assert video.startswith("[0:v:0]settb=1/18,setpts=N,fps=18,")
    assert "deflicker=size=5:mode=am,vidstabtransform=" in video  # stabilize after deflicker, before denoise
    assert video.endswith(",fps=25[vout]")  # back to the file's rate at the very end
    assert "deflicker=size=5:mode=am" in video
    # tempo is applied before loudnorm, so the measurement sees the final audio
    assert audio.startswith("[0:a:0]aresample=async=1:first_pts=0,highpass=f=80,lowpass=f=10000,afftdn=")
    assert ",atempo=0.72,loudnorm=" in audio
    # 60 s of 25 fps scan = 1500 film frames = 83.3 s at 18 fps
    assert plan.commands[0].duration == pytest.approx(60 / 0.72)
    assert plan.output_format.fps == 25
    assert plan.output_format.speed == Fraction(18, 25)


def test_retime_forces_single_rate_deinterlacing():
    # Measured bug: 50p deinterlacing + retime to 18 fps made the film twice as long.
    _, plan = plan_for("film_super8", {"timing": {"enabled": True}}, interlaced=True)
    assert graph(plan).startswith("[0:v:0]bwdif=mode=send_frame:")
    assert plan.commands[0].duration == pytest.approx(60 / 0.72)


def test_decimate_keeps_double_rate_deinterlacing():
    _, plan = plan_for("film_super8", {"timing": {"enabled": True, "method": "decimate"}}, interlaced=True)
    assert graph(plan).startswith("[0:v:0]bwdif=mode=send_field:")


def test_film_target_film_keeps_18fps():
    _, plan = plan_for("film_super8", {"timing": {"enabled": True, "target_fps": "film"}}, interlaced=False)
    assert "frame rate" not in [p.name for p in plan.stages]
    assert plan.output_format.fps == 18


def test_required_filters_and_encoders():
    _, plan = plan_for("vhs", {"encode": {"codec": "h265"}})
    assert plan.required_filters == {
        "bwdif", "crop", "cropdetect", "hqdn3d", "normalize", "eq",
        "aresample", "highpass", "lowpass", "afftdn", "loudnorm",
    }
    assert plan.required_encoders == {"libx265", "aac"}


def test_unsupported_container_rejected():
    ctx = Context(config=preset_config("vhs"), media=make_media(), runner=FakeRunner())
    with pytest.raises(ConfigError, match="Unsupported output"):
        build_plan(ctx, Path("out.avi"))


def test_metadata_is_preserved():
    _, plan = plan_for("vhs")
    assert arg_after(plan.commands[0].args, "-map_metadata") == "0"


def test_dry_run_prints_and_writes_nothing(tmp_path, capsys):
    ctx = Context(config=preset_config("vhs"), media=make_media(), runner=FakeRunner())
    plan = build_plan(ctx, tmp_path / "out.mp4")
    execute(ctx, plan)
    printed = capsys.readouterr().out
    assert "bwdif=mode=send_field" in printed
    assert not list(tmp_path.iterdir())
