"""nlmeans on the GPU (nlmeans_vulkan): device choice, fallback, filters and commands."""

from __future__ import annotations

import logging
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

from tests.conftest import FakeRunner, make_context, preset_config
from vrestore.cli import cli_overrides
from vrestore.config import DenoiseConfig, DenoiseDevice, DenoiseMethod
from vrestore.errors import ConfigError
from vrestore.media import StreamFormat
from vrestore.pipeline import build_plan
from vrestore.presets import build_config
from vrestore.stages.denoise import DenoiseStage, vulkan_upload_format
from vrestore.tools import FFmpegTools, RealEsrgan

SD = StreamFormat(width=720, height=576, fps=Fraction(25), pix_fmt="yuv420p")
CROPDETECT = "[Parsed_cropdetect_0 @ 0] x1:0 x2:719 y1:0 y2:575 w:720 h:576 x:0 y:0 pts:0 t:0 crop=720:576:0:0\n"
ALL_FILTERS = {"nlmeans", "nlmeans_vulkan", "hwupload", "hwdownload", "format", "hqdn3d", "bwdif"}


class FakeTools:
    """FFmpegTools stand-in: every filter present, Vulkan working or not."""

    ffmpeg = Path("ffmpeg")

    def __init__(self, problem: str | None = None):
        self.problem = problem
        self.asked: list[int | None] = []

    def filters(self) -> set[str]:
        return ALL_FILTERS

    def vulkan_problem(self, gpu=None) -> str | None:
        self.asked.append(gpu)
        return self.problem

    def require(self, filters=frozenset(), encoders=frozenset()) -> None:
        pass


def analyzed(tools: FakeTools | None, fmt: StreamFormat = SD, **config) -> tuple[DenoiseStage, object]:
    ctx = make_context()
    ctx.tools = tools
    stage = DenoiseStage(DenoiseConfig(enabled=True, method=DenoiseMethod.NLMEANS, **config))
    stage.analyze(ctx, fmt, [])
    return stage, ctx


def rendered(filters) -> list[str]:
    return [f.render() for f in filters]


# --------------------------------------------------------------------------- device choice


def test_auto_uses_the_gpu_when_it_works():
    stage, ctx = analyzed(FakeTools())
    assert stage.vulkan
    assert rendered(stage.build_filters(ctx, SD)) == [
        "format=yuv420p",
        "hwupload",
        "nlmeans_vulkan=s=3.5:p=7:r=15",
        "hwdownload",
        "format=yuv420p",
    ]
    assert stage.required_filters() == {"hwupload", "nlmeans_vulkan", "hwdownload"}
    assert stage.describe(ctx, SD) == "nlmeans on the GPU (Vulkan), medium"


def test_auto_falls_back_to_the_cpu(caplog):
    with caplog.at_level(logging.INFO):
        stage, ctx = analyzed(FakeTools("No such device"))
    assert not stage.vulkan
    assert rendered(stage.build_filters(ctx, SD)) == ["nlmeans=s=3.5:p=7:r=15"]
    assert "GPU denoising unavailable (No such device)" in caplog.text


def test_vulkan_required_but_unavailable_is_an_error():
    with pytest.raises(ConfigError, match="nlmeans_vulkan cannot run: No such device"):
        analyzed(FakeTools("No such device"), device=DenoiseDevice.VULKAN)


def test_cpu_device_never_asks_for_the_gpu():
    tools = FakeTools()
    stage, _ = analyzed(tools, device=DenoiseDevice.CPU)
    assert not stage.vulkan and tools.asked == []


def test_hqdn3d_always_runs_on_the_cpu():
    tools = FakeTools()
    ctx = make_context()
    ctx.tools = tools
    stage = DenoiseStage(DenoiseConfig(enabled=True, method=DenoiseMethod.HQDN3D, device=DenoiseDevice.VULKAN))
    stage.analyze(ctx, SD, [])
    assert not stage.vulkan and tools.asked == []


def test_unknown_capabilities_mean_cpu():
    stage, _ = analyzed(None)  # unit tests and other callers without FFmpegTools
    assert not stage.vulkan


def test_cpu_only_params_keep_nlmeans_on_the_cpu():
    stage, _ = analyzed(FakeTools(), params={"pc": 5})
    assert not stage.vulkan
    with pytest.raises(ConfigError, match="pc only exist for the CPU filter"):
        analyzed(FakeTools(), params={"pc": 5}, device=DenoiseDevice.VULKAN)
    shared, _ = analyzed(FakeTools(), params={"s": 4.2, "t": 4})
    assert shared.vulkan


def test_gpu_index_is_passed_to_the_check():
    tools = FakeTools()
    analyzed(tools, gpu=1)
    assert tools.asked == [1]


# --------------------------------------------------------------------------- pixel formats


@pytest.mark.parametrize(
    ("pix_fmt", "upload"),
    [
        ("yuv420p", "yuv420p"),
        ("yuv422p10le", "yuv422p10le"),
        ("yuv411p", "yuv422p"),  # NTSC DV
        ("yuvj420p", "yuv420p"),
        ("rgb24", "yuv444p"),
        (None, "yuv444p"),
    ],
)
def test_upload_format(pix_fmt, upload):
    assert vulkan_upload_format(pix_fmt) == upload


def test_dv_ntsc_output_format_follows_the_upload():
    dv = SD.evolve(width=720, height=480, pix_fmt="yuv411p")
    stage, ctx = analyzed(FakeTools(), dv)
    assert rendered(stage.build_filters(ctx, dv))[0] == "format=yuv422p"
    assert stage.output_format(ctx, dv).pix_fmt == "yuv422p"


# --------------------------------------------------------------------------- commands


def plan_with(tools: FakeTools, *overrides: dict):
    config = preset_config("film_super8", {"stabilize": {"enabled": False}}, *overrides)
    ctx = make_context(config, FakeRunner(CROPDETECT), interlaced=False)
    ctx.tools = tools
    ctx.workdir = Path("work")
    ctx.realesrgan = RealEsrgan(Path("realesrgan-ncnn-vulkan.exe"), Path("models"))
    return build_plan(ctx, Path("out.mp4"))


def test_final_command_creates_the_vulkan_device():
    plan = plan_with(FakeTools(), {"denoise": {"gpu": 1}})
    args = plan.commands[0].args
    device = args.index("-init_hw_device")
    assert args[device : device + 4] == ["-init_hw_device", "vulkan=vk:1", "-filter_hw_device", "vk"]
    assert device < args.index("-i")  # a global option, before the inputs
    assert {"hwupload", "nlmeans_vulkan"} <= plan.required_filters


def test_no_device_without_gpu_filters():
    plan = plan_with(FakeTools("no GPU"))
    assert "-init_hw_device" not in plan.commands[0].args


def test_upscale_extraction_gets_the_device():
    plan = plan_with(FakeTools(), {"upscale": {"enabled": True}})
    (job,) = plan.jobs
    extract = job.extract_command(make_context()).args
    assert "nlmeans_vulkan" in extract[extract.index("-filter_complex") + 1]
    assert extract[extract.index("-init_hw_device") + 1] == "vulkan=vk"
    assert "-init_hw_device" not in plan.commands[0].args  # the final pass only joins the chunks


def test_cli_denoise_device():
    config = build_config("film_super8", [cli_overrides(denoise_device=DenoiseDevice.CPU)], user_config=None)
    assert config.denoise.device is DenoiseDevice.CPU
    assert build_config("film_super8", [], user_config=None).denoise.device is DenoiseDevice.AUTO


# --------------------------------------------------------------------------- FFmpegTools.vulkan_problem


def test_vulkan_check_reports_missing_filters():
    tools = FFmpegTools(Path("ffmpeg"), Path("ffprobe"), _filters={"nlmeans", "hwupload"})
    assert tools.vulkan_problem() == "this FFmpeg build has no hwdownload, nlmeans_vulkan"


def test_vulkan_check_runs_once_per_gpu(monkeypatch):
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        failing = "vulkan=vk:3" in args
        return subprocess.CompletedProcess(args, 1 if failing else 0, "", "Error parsing global options: No such device\n" if failing else "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    tools = FFmpegTools(Path("ffmpeg"), Path("ffprobe"), _filters={"nlmeans_vulkan", "hwupload", "hwdownload"})
    assert tools.vulkan_problem() is None and tools.vulkan_problem() is None
    assert tools.vulkan_problem(3) == "Error parsing global options: No such device"
    assert len(calls) == 2
