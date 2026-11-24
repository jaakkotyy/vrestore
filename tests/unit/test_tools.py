import os
from pathlib import Path

import pytest

from vrestore.errors import ToolCapabilityError, ToolNotFoundError
from vrestore.ffmpeg.runner import parse_progress_line
from vrestore.tools import FFmpegTools, locate, parse_encoder_list, parse_ffmpeg_version, parse_filter_list

FILTERS_V8 = """\
Filters:
  T. = Timeline support
  .S = Slice threading
  ------
 TS bwdif             V->V       Deinterlace the input image.
 .. idet              V->V       Interlace detect Filter.
 .. vidstabdetect     V->V       Extract relative transformations.
 .. abuffer           |->A       Buffer audio frames.
"""

FILTERS_V6 = """\
 TSC bwdif             V->V       Deinterlace the input image.
 T.C hqdn3d            V->V       Apply a High Quality 3D Denoiser.
"""

ENCODERS = """\
Encoders:
 V..... = Video
 A..... = Audio
 ------
 V....D libx264              libx264 H.264 / AVC / MPEG-4 AVC
 A....D aac                  AAC (Advanced Audio Coding)
"""


def test_parse_filter_list_both_formats():
    assert parse_filter_list(FILTERS_V8) == {"bwdif", "idet", "vidstabdetect", "abuffer"}
    assert parse_filter_list(FILTERS_V6) == {"bwdif", "hqdn3d"}


def test_parse_encoder_list():
    assert parse_encoder_list(ENCODERS) == {"libx264", "aac"}


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("ffmpeg version 9.1-full_build-www.gyan.dev Copyright", (9, 1)),
        ("ffmpeg version n6.1.2 Copyright", (6, 1)),
        ("ffmpeg version N-118000-g1234abcd Copyright", None),
    ],
)
def test_parse_version(line, expected):
    assert parse_ffmpeg_version(line) == expected


def test_parse_progress_line():
    assert parse_progress_line("out_time_us=2500000\n") == 2.5
    assert parse_progress_line("out_time_us=N/A") is None
    assert parse_progress_line("frame=12") is None


def test_ffmpeg_without_vidstab_explains_fix():
    tools = FFmpegTools(Path("ffmpeg"), Path("ffprobe"), _filters={"bwdif", "hqdn3d"}, _encoders={"libx264"})
    tools.require(filters={"bwdif"}, encoders={"libx264"})  # all present: no error
    with pytest.raises(ToolCapabilityError) as exc:
        tools.require(filters={"vidstabdetect", "vidstabtransform"})
    message = str(exc.value)
    assert "vidstabdetect, vidstabtransform" in message
    assert "vidstab" in message and "full" in message


def test_missing_tool_message_explains_fix(monkeypatch):
    monkeypatch.delenv("VRESTORE_REALESRGAN", raising=False)
    monkeypatch.setenv("PATH", "")
    with pytest.raises(ToolNotFoundError) as exc:
        locate("realesrgan")
    message = str(exc.value)
    assert "realesrgan-ncnn-vulkan" in message
    assert "--realesrgan" in message and "VRESTORE_REALESRGAN" in message


def test_configured_path_that_does_not_exist_is_an_error(tmp_path):
    with pytest.raises(ToolNotFoundError, match="not found at"):
        locate("ffmpeg", tmp_path / "nope" / "ffmpeg.exe")


def test_configured_folder_is_searched(tmp_path):
    exe = tmp_path / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    exe.write_text("")
    assert locate("ffmpeg", tmp_path) == exe


def test_env_var_is_used(tmp_path, monkeypatch):
    exe = tmp_path / ("ffprobe.exe" if os.name == "nt" else "ffprobe")
    exe.write_text("")
    monkeypatch.setenv("VRESTORE_FFPROBE", str(exe))
    assert locate("ffprobe") == exe
