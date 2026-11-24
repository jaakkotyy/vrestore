from fractions import Fraction
from pathlib import PureWindowsPath

from vrestore.config import DeinterlaceMode
from vrestore.ffmpeg.command import FFmpegCommand, display_command
from vrestore.ffmpeg.filters import Filter, format_value, render_chain, render_labeled_chain


def test_filter_without_options():
    assert Filter("null").render() == "null"


def test_named_options_in_order():
    f = Filter("bwdif", mode="send_field", parity="tff", deint="all")
    assert f.render() == "bwdif=mode=send_field:parity=tff:deint=all"


def test_positional_option():
    assert Filter("fps", Fraction(30000, 1001)).render() == "fps=30000/1001"


def test_none_options_are_dropped():
    assert Filter("scale", w=640, h=None).render() == "scale=w=640"


def test_value_formatting():
    assert format_value(True) == "1"
    assert format_value(4.5) == "4.5"
    assert format_value(6.0) == "6"
    assert format_value(1 / 3) == "0.333333"
    assert format_value(Fraction(25)) == "25"
    assert format_value(DeinterlaceMode.SEND_FRAME) == "send_frame"


def test_windows_path_is_escaped_for_both_parser_levels():
    # C:/work/t.trf -> option level escapes ':' -> graph level escapes the backslash.
    f = Filter("vidstabtransform", input=PureWindowsPath(r"C:\work\t.trf"))
    assert f.render() == r"vidstabtransform=input=C\\:/work/t.trf"


def test_graph_special_characters_are_escaped():
    f = Filter("select", r"between(n,0,10)")
    assert f.render() == r"select=between(n\,0\,10)"


def test_quotes_are_escaped():
    f = Filter("drawtext", text="it's")
    assert f.render() == r"drawtext=text=it\\\'s"


def test_chain_and_labels():
    chain = [Filter("bwdif", mode="send_field"), Filter("hqdn3d", luma_spatial=4)]
    assert render_chain(chain) == "bwdif=mode=send_field,hqdn3d=luma_spatial=4"
    assert render_labeled_chain(["0:v:0"], chain, ["vout"]) == (
        "[0:v:0]bwdif=mode=send_field,hqdn3d=luma_spatial=4[vout]"
    )


def test_filter_equality():
    assert Filter("hqdn3d", luma_spatial=4) == Filter("hqdn3d", luma_spatial=4)
    assert Filter("hqdn3d", luma_spatial=4) != Filter("hqdn3d", luma_spatial=5)


def test_display_quotes_filtergraph_for_powershell():
    args = ["ffmpeg", "-i", "my tape.avi", "-filter_complex", "[0:v:0]bwdif[vout];[0:a:0]anull[aout]", "-crf", "18"]
    assert display_command(args, windows=True) == (
        'ffmpeg -i "my tape.avi" -filter_complex "[0:v:0]bwdif[vout];[0:a:0]anull[aout]" -crf 18'
    )
    assert display_command(args, windows=False) == (
        "ffmpeg -i 'my tape.avi' -filter_complex '[0:v:0]bwdif[vout];[0:a:0]anull[aout]' -crf 18"
    )


def test_command_builder_orders_arguments():
    cmd = FFmpegCommand("ffmpeg")
    idx = cmd.add_input("in.avi", start=12.5, duration=10)
    cmd.add_chain([f"{idx}:v:0"], [Filter("bwdif")], ["vout"])
    cmd.map("[vout]")
    cmd.output_options("-c:v", "libx264")
    built = cmd.build("out.mp4", description="Render").args
    assert built == [
        "ffmpeg", "-hide_banner", "-nostdin", "-y",
        "-ss", "12.500", "-t", "10.000", "-i", "in.avi",
        "-filter_complex", "[0:v:0]bwdif[vout]",
        "-map", "[vout]",
        "-c:v", "libx264",
        "out.mp4",
    ]
