"""Upscale stage planning, commands and the chunk building blocks (no GPU, no video)."""

from __future__ import annotations

import io
import json
from fractions import Fraction
from pathlib import Path

import pytest

from tests.conftest import FakeRunner, make_context, make_media, preset_config
from vrestore.chunks import Manifest, frame_name, iter_png_frames, write_concat_list
from vrestore.cli import cli_overrides
from vrestore.config import EncodeConfig, PipelineConfig, UpscaleConfig, UpscaleModel
from vrestore.errors import ConfigError, ToolNotFoundError, VRestoreError
from vrestore.media import StreamFormat
from vrestore.pipeline import build_plan
from vrestore.presets import build_config
from vrestore.stages import UpscaleStage, VideoSource
from vrestore.stages.encode import Encoder
from vrestore.tools import RealEsrgan

PAL = StreamFormat(width=720, height=576, fps=Fraction(50), sar=Fraction(16, 15))
NTSC = StreamFormat(width=720, height=480, fps=Fraction(60000, 1001), sar=Fraction(8, 9))
ESRGAN = RealEsrgan(Path("tools/realesrgan-ncnn-vulkan.exe"), Path("tools/models"))
CROPDETECT = "[Parsed_cropdetect_0 @ 0] x1:0 x2:719 y1:0 y2:575 w:720 h:576 x:0 y:0 pts:0 t:0 crop=720:576:0:0\n"


def stage(**config) -> UpscaleStage:
    return UpscaleStage(UpscaleConfig(enabled=True, **config))


def upscale_ctx(config: PipelineConfig, **media):
    ctx = make_context(config, FakeRunner(CROPDETECT), **media)
    ctx.workdir = Path("work")
    ctx.realesrgan = ESRGAN
    return ctx


def args_after(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


# --------------------------------------------------------------------------- model and geometry


@pytest.mark.parametrize(
    ("model", "scale", "native", "file"),
    [
        ("realesr-animevideov3", 2, 2, "realesr-animevideov3-x2"),
        ("realesr-animevideov3", 3, 3, "realesr-animevideov3-x3"),
        ("realesr-animevideov3", 4, 4, "realesr-animevideov3-x4"),
        ("realesrgan-x4plus", 2, 4, "realesrgan-x4plus"),
        ("realesrgan-x4plus", 4, 4, "realesrgan-x4plus"),
    ],
)
def test_model_files_and_native_scale(model, scale, native, file):
    s = stage(model=model, scale=scale)
    assert (s.native_scale, s.model_file) == (native, file)


def test_pal_2x_gets_square_pixels_and_bt709():
    out = stage().output_format(make_context(), PAL)
    assert (out.width, out.height, out.sar) == (1536, 1152, 1)  # 1440 * 16/15
    assert out.color_matrix == "bt709" and not out.interlaced
    assert out.fps == 50


def test_ntsc_2x_square_pixels():
    out = stage().output_format(make_context(), NTSC)
    assert (out.width, out.height) == (1280, 960)  # 1440 * 8/9


def test_square_pixels_off_keeps_sar():
    out = stage(square_pixels=False).output_format(make_context(), PAL)
    assert (out.width, out.height, out.sar) == (1440, 1152, Fraction(16, 15))


def test_small_upscale_stays_sd():
    small = StreamFormat(width=320, height=240, fps=Fraction(25))
    assert stage().output_format(make_context(), small).color_matrix == "bt601"


def test_ten_bit_final_encode_gets_ten_bit_intermediates():
    s = UpscaleStage(UpscaleConfig(enabled=True), EncodeConfig(codec="h265", quality="best"))
    assert s.output_format(make_context(), PAL).pix_fmt == "yuv420p10le"


def test_tile_validation():
    with pytest.raises(ValueError):
        UpscaleConfig(tile=16)
    assert UpscaleConfig(tile=0).tile == 0 and UpscaleConfig(tile=256).tile == 256


def test_describe_mentions_downscale_and_estimate():
    ctx = make_context(interlaced=False)
    text = stage(model="realesrgan-x4plus").describe(ctx, PAL)
    assert "runs at 4x, then lanczos down" in text
    assert "3000 frames" in text  # 60 s at 50 fps


# --------------------------------------------------------------------------- commands


def make_job(**config):
    s = stage(**config)
    ctx = upscale_ctx(PipelineConfig(upscale=s.config), interlaced=False)
    ctx.start, ctx.duration = 10.0, 20.0
    source = VideoSource(ctx.media.path, start=ctx.start, duration=ctx.duration)
    job, rebuilt = s.external_job(ctx, PAL, source, [])
    return ctx, job, rebuilt


def test_extract_command_streams_rgb_png():
    ctx, job, _ = make_job()
    args = job.extract_command(ctx).args
    assert args_after(args, "-ss") == "10.000" and args_after(args, "-t") == "20.000"
    assert args_after(args, "-filter_complex") == "[0:v:0]scale=in_color_matrix=bt601,format=rgb24[vframes]"
    assert args_after(args, "-c:v") == "png"
    assert args[-3:] == ["-f", "image2pipe", "-"]


def test_esrgan_command_options():
    _, job, _ = make_job(model="realesrgan-x4plus", scale=2, gpu=1, tile=256, tta=True)
    args = job.esrgan_command(Path("in-00000"), Path("out-00000")).args
    assert args[0] == str(ESRGAN.executable)
    assert args_after(args, "-n") == "realesrgan-x4plus"
    assert args_after(args, "-s") == "4"
    assert args_after(args, "-m") == str(ESRGAN.models_dir)
    assert args_after(args, "-g") == "1" and args_after(args, "-t") == "256"
    assert "-x" in args


def test_encode_command_converts_matrix_and_tags_frames():
    ctx, job, _ = make_job()
    args = job.encode_command(ctx, Path("out-00000"), Path("chunk-00000.mkv.part")).args
    assert args_after(args, "-framerate") == "50"
    assert args_after(args, "-filter_complex") == (
        "[0:v:0]scale=w=1536:h=1152:flags=lanczos:out_color_matrix=bt709:out_range=tv,"
        "format=yuv420p,setsar=1,"
        "setparams=range=tv:colorspace=bt709:color_primaries=bt709:color_trc=bt709[vchunk]"
    )
    assert args_after(args, "-crf") == "10"
    assert args[-3:] == ["-f", "matroska", "chunk-00000.mkv.part"]


def test_rebuilt_source_reads_concat_list_with_exact_timestamps():
    _, job, rebuilt = make_job()
    assert rebuilt.path == job.concat_path and not rebuilt.is_original
    assert rebuilt.input_options == ["-f", "concat", "-safe", "0"]
    assert [f.render() for f in rebuilt.filters] == ["settb=1/50", "setpts=N", "fps=50"]


def test_cache_key_follows_model():
    _, a, _ = make_job()
    _, b, _ = make_job(model="realesrgan-x4plus")
    _, c, _ = make_job(gpu=1)  # where it runs does not change the result
    assert a.folder != b.folder
    assert a.folder == c.folder
    assert a.folder.parent == Path("work")


# --------------------------------------------------------------------------- planner


def test_plan_splits_at_the_upscale():
    config = preset_config("vhs", {"upscale": {"enabled": True}})
    ctx = upscale_ctx(config)
    plan = build_plan(ctx, Path("out.mp4"))
    names = [p.name for p in plan.stages]
    assert names == ["deinterlace", "crop", "denoise", "color", "upscale", "audio"]
    (job,) = plan.jobs
    extract = job.extract_command(ctx).args
    assert args_after(extract, "-filter_complex").startswith("[0:v:0]bwdif=")  # earlier stages before the upscale

    final = plan.commands[0]
    args = final.args
    assert args[args.index("-i") - 5 : args.index("-i") + 2] == [
        "-y", "-f", "concat", "-safe", "0", "-i", str(job.concat_path),
    ]
    graph = args_after(args, "-filter_complex")
    assert graph.startswith("[0:v:0]settb=1/50,setpts=N,fps=50[vout];[1:a:0]aresample=")
    assert args_after(args, "-map_metadata") == "1"  # tags from the source, not the intermediates
    assert "-colorspace" in args  # HD output tagged BT.709
    assert final.description == "Render (encode)"
    assert {"libx264", "png", "aac"} <= plan.required_encoders
    assert {"bwdif", "settb", "setparams"} <= plan.required_filters


def test_film_frame_rate_conversion_runs_after_the_upscale():
    config = preset_config("film_super8", {"timing": {"enabled": True}, "upscale": {"enabled": True}})
    plan = build_plan(upscale_ctx(config, interlaced=False), Path("out.mp4"))
    names = [p.name for p in plan.stages]
    assert names.index("upscale") < names.index("frame rate")
    video = args_after(plan.commands[0].args, "-filter_complex").split(";")[0]
    # Real-ESRGAN gets 18 fps film frames; the duplicates for 25 fps come afterwards.
    assert video == "[0:v:0]settb=1/18,setpts=N,fps=18,fps=25[vout]"
    assert plan.commands[0].description == "Render (frame rate + encode)"


def test_plan_without_upscale_is_unchanged():
    plan = build_plan(upscale_ctx(preset_config("vhs")), Path("out.mp4"))
    assert plan.jobs == []
    assert plan.commands[0].args.count("-i") == 1


def test_dry_run_prints_job_commands_before_render(capsys):
    from vrestore.pipeline import execute

    config = preset_config("default", {"upscale": {"enabled": True}})
    ctx = upscale_ctx(config, interlaced=False)
    plan = build_plan(ctx, Path("out.mp4"))
    execute(ctx, plan)
    headers = [line for line in capsys.readouterr().out.splitlines() if line.startswith("# ")]
    assert headers == [
        "# Upscale: decode frames (vrestore splits them into chunks)",
        "# Upscale: Real-ESRGAN (per chunk)",
        "# Upscale: encode chunk (per chunk)",
        "# Render (encode)",
    ]


def test_sd_encode_has_no_color_tags_hd_does():
    enc = Encoder(EncodeConfig())
    assert "-colorspace" not in enc.video_args(PAL, Path("o.mp4"))
    hd = PAL.evolve(width=1536, height=1152, color_matrix="bt709")
    assert enc.video_args(hd, Path("o.mp4"))[-6:] == [
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
    ]


# --------------------------------------------------------------------------- PNG stream


def fake_png(payload: bytes) -> bytes:
    """Structurally valid PNG framing (signature + chunks); the content is not an image."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return len(data).to_bytes(4, "big") + kind + data + b"CRC!"

    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", b"x" * 13) + chunk(b"IDAT", payload) + chunk(b"IEND", b"")


class Trickle(io.RawIOBase):
    """Returns at most 7 bytes per read, like a pipe delivering partial reads."""

    def __init__(self, data: bytes):
        self.data = io.BytesIO(data)

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        return self.data.read(min(size, 7) if size > 0 else 7)


def test_png_stream_is_split_into_frames():
    frames = [fake_png(b"a" * 100), fake_png(b""), fake_png(b"IEND inside data" * 50)]
    assert list(iter_png_frames(Trickle(b"".join(frames)))) == frames


def test_png_stream_errors():
    with pytest.raises(VRestoreError, match="not a PNG"):
        list(iter_png_frames(io.BytesIO(b"GIF89a.........")))
    with pytest.raises(VRestoreError, match="middle of a frame"):
        list(iter_png_frames(io.BytesIO(fake_png(b"abc")[:-6])))
    assert list(iter_png_frames(io.BytesIO(b""))) == []


def test_frame_names_sort_in_order():
    assert frame_name(0) == "00000000.png"
    assert sorted(frame_name(i) for i in (10, 9, 100)) == [frame_name(9), frame_name(10), frame_name(100)]


# --------------------------------------------------------------------------- manifest


def make_chunks(folder: Path, count: int) -> None:
    for i in range(count):
        (folder / Manifest.chunk_name(i)).write_bytes(b"x")


def test_manifest_round_trip_and_mismatch(tmp_path):
    path = tmp_path / "manifest.json"
    Manifest("k1", 500, [500, 500]).save(path)
    assert Manifest.load(path, "k1", 500).counts == [500, 500]
    assert Manifest.load(path, "other", 500).counts == []  # different settings: start over
    assert Manifest.load(path, "k1", 400).counts == []
    path.write_text("{broken", encoding="utf-8")
    assert Manifest.load(path, "k1", 500).counts == []


def test_manifest_drops_missing_chunks(tmp_path):
    make_chunks(tmp_path, 3)
    (tmp_path / Manifest.chunk_name(1)).unlink()
    m = Manifest("k", 10, [10, 10, 10])
    m.verify(tmp_path)
    assert m.counts == [10]


def test_manifest_short_chunk_only_counts_when_complete(tmp_path):
    make_chunks(tmp_path, 3)
    done = Manifest("k", 10, [10, 10, 4], complete=True)
    done.verify(tmp_path)
    assert (done.counts, done.complete) == ([10, 10, 4], True)
    # A short chunk before the end, or a short last chunk of an unfinished run, is not trusted.
    unfinished = Manifest("k", 10, [10, 10, 4])
    unfinished.verify(tmp_path)
    assert unfinished.counts == [10, 10]
    odd = Manifest("k", 10, [10, 4, 10], complete=True)
    odd.verify(tmp_path)
    assert (odd.counts, odd.complete) == ([10], False)


def test_concat_list_quotes_names(tmp_path):
    path = tmp_path / "list.ffconcat"
    write_concat_list(path, ["chunk-00000.mkv", "it's.mkv"])
    assert path.read_text(encoding="utf-8").splitlines() == [
        "ffconcat version 1.0", "file 'chunk-00000.mkv'", "file 'it'\\''s.mkv'",
    ]


# --------------------------------------------------------------------------- CLI and tools


def test_cli_upscale_flags():
    o = cli_overrides(upscale=4, upscale_model=UpscaleModel.X4PLUS, chunk_frames=200, realesrgan=Path("C:/esr"))
    config = build_config("vhs", [o], user_config=None)
    assert config.upscale.enabled and config.upscale.scale == 4
    assert config.upscale.model is UpscaleModel.X4PLUS and config.upscale.chunk_frames == 200
    assert config.tools.realesrgan == Path("C:/esr")
    off = build_config("vhs", [cli_overrides(upscale=0)], user_config=None)
    assert not off.upscale.enabled
    with pytest.raises(ConfigError):
        cli_overrides(upscale=5)


def test_presets_leave_upscaling_off():
    for name in ("default", "vhs", "hi8", "minidv", "film_super8"):
        assert not preset_config(name).upscale.enabled


def test_missing_model_lists_what_is_there(tmp_path):
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "realesrgan-x4plus.param").write_text("p")
    (tmp_path / "models" / "realesrgan-x4plus.bin").write_text("b")
    esrgan = RealEsrgan(tmp_path / "realesrgan-ncnn-vulkan.exe", tmp_path / "models")
    esrgan.require_model("realesrgan-x4plus")
    with pytest.raises(ToolNotFoundError, match="Models there: realesrgan-x4plus"):
        esrgan.require_model("realesr-animevideov3-x2")


def test_interlaced_upscale_warns(caplog):
    s = stage()
    ctx = upscale_ctx(PipelineConfig(upscale=s.config))
    s.external_job(ctx, PAL.evolve(interlaced=True), VideoSource(Path("in.avi")), [])
    assert "Upscaling interlaced frames" in caplog.text


def test_manifest_file_is_json(tmp_path):
    Manifest("k", 5, [5]).save(tmp_path / "m.json")
    assert json.loads((tmp_path / "m.json").read_text())["chunk_frames"] == 5
    assert not (tmp_path / "m.json.part").exists()


def test_media_matrix_follows_height():
    assert StreamFormat.from_media(make_media(height=576)).color_matrix == "bt601"
    assert StreamFormat.from_media(make_media(width=1920, height=1080)).color_matrix == "bt709"
