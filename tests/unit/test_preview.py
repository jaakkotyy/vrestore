"""--preview: the side-by-side filter graph, labels, fonts and the CLI option."""

from __future__ import annotations

import logging
from fractions import Fraction
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.conftest import FakeRunner, make_context, preset_config
from vrestore.cli import app, format_clock, preview_output
from vrestore.config import PreviewConfig
from vrestore.display import plan_table
from vrestore.ffmpeg.filters import Filter
from vrestore.media import FieldOrder, StreamFormat
from vrestore.pipeline import build_plan
from vrestore.preview import build_preview, find_font
from vrestore.tools import RealEsrgan

SOURCE = StreamFormat(width=720, height=576, fps=Fraction(25), sar=Fraction(16, 15))
CROPPED = SOURCE.evolve(height=566)
FONT = Path("C:/Windows/Fonts/arial.ttf")
CROPDETECT = "[Parsed_cropdetect_0 @ 0] x1:0 x2:719 y1:0 y2:575 w:720 h:576 x:0 y:0 pts:0 t:0 crop=720:576:0:0\n"


def names(filters: list[Filter]) -> list[str]:
    return [f.name for f in filters]


def find(filters: list[Filter], name: str) -> Filter:
    return next(f for f in filters if f.name == name)


# --------------------------------------------------------------------------- geometry


def test_both_sides_get_square_pixels_at_the_restored_height():
    p = build_preview(PreviewConfig(), SOURCE, CROPPED, "yuv420p", font=FONT)
    before, after = find(p.before, "scale"), find(p.after, "scale")
    # 720 * 16/15 = 768 wide at 576 high, i.e. 754.7 at 566 high (the crop is not copied).
    assert (before.options["w"], before.options["h"]) == (754, 566)
    assert (after.options["w"], after.options["h"]) == (768, 566)
    assert (p.fmt.width, p.fmt.height, p.fmt.sar) == (754 + 768, 566, 1)
    assert names(p.stack) == ["hstack"]
    assert p.stack[0].render() == "hstack=inputs=2:shortest=1"


def test_square_pixel_restored_side_is_not_rescaled():
    restored = SOURCE.evolve(width=1536, height=1152, sar=Fraction(1), color_matrix="bt709")
    p = build_preview(PreviewConfig(), SOURCE, restored, "yuv420p")
    assert "scale" not in names(p.after)
    before = find(p.before, "scale")
    assert (before.options["w"], before.options["h"]) == (1536, 1152)
    # The original is converted to the HD matrix, as the restored side already is.
    assert (before.options["in_color_matrix"], before.options["out_color_matrix"]) == ("bt601", "bt709")
    assert p.fmt.color_matrix == "bt709"


def test_wide_picture_is_scaled_down_and_matrix_follows_the_height():
    restored = SOURCE.evolve(width=2880, height=2304, sar=Fraction(1), color_matrix="bt709")
    p = build_preview(PreviewConfig(max_width=1440), SOURCE, restored, "yuv420p")
    scale = p.stack[1]
    assert (scale.options["w"], p.fmt.width) == (1440, 1440)
    # 3072 (original at 2304 high) + 2880 = 5952 wide -> 1440 x 557.4 -> 558 high
    assert p.fmt.height == 558 and p.fmt.color_matrix == "bt601"
    assert (scale.options["in_color_matrix"], scale.options["out_color_matrix"]) == ("bt709", "bt601")


def test_no_matrix_change_when_the_height_stays_hd():
    restored = SOURCE.evolve(width=2880, height=2304, sar=Fraction(1), color_matrix="bt709")
    p = build_preview(PreviewConfig(), SOURCE, restored, "yuv420p")
    scale = p.stack[1]
    assert scale.options["w"] == 3840 and "in_color_matrix" not in scale.options
    assert p.fmt.color_matrix == "bt709"


# --------------------------------------------------------------------------- timing


def test_original_side_follows_speed_fix_and_frame_rate():
    # Film scanned at 25 fps, retimed to 18 (slower) and interpolated to 36.
    restored = SOURCE.evolve(fps=Fraction(36), speed=Fraction(18, 25))
    p = build_preview(PreviewConfig(), SOURCE, restored, "yuv420p")
    assert [f.render() for f in p.before[:2]] == ["settb=1/18", "setpts=N"]  # as the timing stage does
    assert find(p.before, "fps").render() == "fps=36"
    assert p.fmt.fps == 36 and p.fmt.speed == Fraction(18, 25)


def test_interlaced_sides_are_deinterlaced_for_display():
    interlaced = SOURCE.evolve(interlaced=True, field_order=FieldOrder.TFF)
    p = build_preview(PreviewConfig(), interlaced, interlaced, "yuv420p", pre_filters=[Filter("fps", 25)])
    assert names(p.before)[:2] == ["fps", "bwdif"]  # VFR -> CFR first, as in the main chain
    assert find(p.before, "bwdif").render() == "bwdif=mode=send_frame:deint=all"
    assert names(p.after)[0] == "bwdif"  # deinterlacing was off: shown as a player would
    assert not p.fmt.interlaced and p.fmt.field_order is FieldOrder.PROGRESSIVE


# --------------------------------------------------------------------------- labels and fonts


def test_labels():
    p = build_preview(PreviewConfig(), SOURCE, CROPPED, "yuv420p10le", font=FONT)
    left, right = p.before[-1], p.after[-1]
    assert left.options["text"] == "Original" and right.options["text"] == "Restored"
    assert left.options["fontsize"] == 28  # height / 20
    assert left.render().startswith(r"drawtext=fontfile=C\\:/Windows/Fonts/arial.ttf:text=Original:")
    # Both sides in the encoder's pixel format, so hstack does not convert either.
    assert find(p.before, "format").render() == find(p.after, "format").render() == "format=yuv420p10le"
    assert "drawtext" in p.required_filters and p.labels


def test_no_font_no_labels():
    p = build_preview(PreviewConfig(), SOURCE, CROPPED, "yuv420p")
    assert "drawtext" not in names(p.before + p.after) and "drawtext" not in p.required_filters
    assert "no labels" in p.describe()


def test_find_font(tmp_path, caplog):
    first, second = tmp_path / "a.ttf", tmp_path / "b.ttf"
    second.write_bytes(b"font")
    assert find_font(None, [first, second]) == second
    assert find_font(None, [first]) is None
    assert find_font(second) == second
    with caplog.at_level(logging.WARNING):
        assert find_font(tmp_path / "missing.ttf") is None
    assert "missing.ttf not found" in caplog.text


# --------------------------------------------------------------------------- planning


def preview_plan(config=None, **media):
    ctx = make_context(config or preset_config("vhs"), FakeRunner(CROPDETECT), **media)
    ctx.workdir = Path("work")
    ctx.realesrgan = RealEsrgan(Path("realesrgan-ncnn-vulkan.exe"), Path("models"))
    ctx.start, ctx.duration, ctx.preview = 30.0, 10.0, True
    return build_plan(ctx, Path("out.mp4"))


def graph(plan) -> str:
    args = plan.commands[0].args
    return args[args.index("-filter_complex") + 1]


def test_plan_renders_both_sides_from_one_input():
    plan = preview_plan()
    chains = graph(plan).split(";")
    assert chains[0].startswith("[0:v:0]bwdif=") and chains[0].endswith("[vafter]")
    assert chains[1].startswith("[0:v:0]bwdif=mode=send_frame") and chains[1].endswith("[vbefore]")
    assert chains[2] == "[vbefore][vafter]hstack=inputs=2:shortest=1[vout]"
    assert plan.commands[0].description.startswith("Render preview (")
    args = plan.commands[0].args
    assert args[args.index("-ss") + 1] == "30.000" and args[args.index("-t") + 1] == "10.000"
    assert "+ildct+ilme" not in args  # the side-by-side picture is progressive
    # the VHS preset crops 10 lines: 754 (original at 566 high) + 768
    assert plan.output_format.width == 754 + 768 and {"hstack", "drawtext"} <= plan.required_filters


def test_plan_without_preview_is_unchanged():
    ctx = make_context(preset_config("vhs"), FakeRunner(CROPDETECT))
    plan = build_plan(ctx, Path("out.mp4"))
    assert plan.preview is None and "hstack" not in graph(plan)


def test_plan_with_upscale_reads_the_original_from_the_source_input():
    plan = preview_plan(preset_config("vhs", {"upscale": {"enabled": True}}))
    chains = graph(plan).split(";")
    assert chains[0].startswith("[0:v:0]settb=") and chains[0].endswith("[vafter]")  # the upscaled chunks
    assert chains[1].startswith("[1:v:0]") and chains[1].endswith("[vbefore]")  # the source file
    assert plan.output_format.height == 2 * 566 and plan.output_format.color_matrix == "bt709"
    assert "-colorspace" in plan.commands[0].args


class NoDrawtext:
    ffmpeg = Path("ffmpeg")

    def filters(self) -> set[str]:
        return {"hstack", "scale"}

    def require(self, filters=frozenset(), encoders=frozenset()) -> None:
        pass


def test_ffmpeg_without_drawtext_gives_an_unlabelled_preview(caplog):
    ctx = make_context(preset_config("default"), FakeRunner(CROPDETECT))
    ctx.tools, ctx.preview = NoDrawtext(), True
    plan = build_plan(ctx, Path("out.mp4"))
    assert "drawtext" not in graph(plan)
    assert "no drawtext filter" in caplog.text


def test_plan_table_shows_the_preview_row():
    from rich.console import Console

    console = Console(record=True, width=200)
    console.print(plan_table(preview_plan()))
    assert "original | restored side by side, 1522x566" in console.export_text()


# --------------------------------------------------------------------------- CLI


def test_format_clock():
    assert [format_clock(s) for s in (0, 5, 95.5, 3600, 3725.25)] == ["0:00", "0:05", "1:35.5", "1:00:00", "1:02:05.2"]


def test_default_preview_output_never_overwrites(tmp_path):
    source = tmp_path / "tape 1.avi"
    first = preview_output(source, 95.7)
    assert first == tmp_path / "tape 1-preview-01-35.mp4"
    first.write_bytes(b"")
    assert preview_output(source, 95.7) == tmp_path / "tape 1-preview-01-35-2.mp4"
    assert preview_output(source, 3725).name == "tape 1-preview-1-02-05.mp4"


def test_preview_and_start_conflict():
    result = CliRunner().invoke(app, ["input.avi", "--preview", "1:00", "--start", "10"])
    assert result.exit_code == 1
    assert "leave out --start" in " ".join(result.output.split())


def test_preview_time_is_validated():
    result = CliRunner().invoke(app, ["input.avi", "--preview", "soon"])
    assert result.exit_code == 1 and "Invalid time" in result.output
