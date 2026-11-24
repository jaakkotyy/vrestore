"""Spatio-temporal denoising, applied before any upscaling."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from vrestore.config import DenoiseConfig, DenoiseDevice, DenoiseMethod, Strength
from vrestore.errors import ConfigError
from vrestore.ffmpeg.command import FFmpegCommand, vulkan_device_args
from vrestore.ffmpeg.filters import Filter
from vrestore.media import StreamFormat
from vrestore.stages.base import Stage

if TYPE_CHECKING:
    from vrestore.context import Context

# hqdn3d: spatial and temporal strength for luma and chroma. Tape footage has
# much more chroma noise than luma noise, so chroma gets ~1.5x. High temporal
# values cause ghosting on motion, which is why "strong" stops at 9 for luma.
HQDN3D_LEVELS: dict[Strength, dict[str, Any]] = {
    Strength.LIGHT: {"luma_spatial": 2, "chroma_spatial": 3, "luma_tmp": 3, "chroma_tmp": 4.5},
    Strength.MEDIUM: {"luma_spatial": 4, "chroma_spatial": 6, "luma_tmp": 6, "chroma_tmp": 9},
    Strength.STRONG: {"luma_spatial": 6, "chroma_spatial": 9, "luma_tmp": 9, "chroma_tmp": 13.5},
}

# nlmeans: s = strength, p = patch size, r = research window (both odd).
# Larger r finds more similar patches but costs time quadratically.
NLMEANS_LEVELS: dict[Strength, dict[str, Any]] = {
    Strength.LIGHT: {"s": 2.0, "p": 7, "r": 9},
    Strength.MEDIUM: {"s": 3.5, "p": 7, "r": 15},
    Strength.STRONG: {"s": 5.0, "p": 7, "r": 15},
}


# nlmeans_vulkan runs the same algorithm on the GPU, about 12x faster than the
# CPU filter on SD (measured: 106 vs 8.9 fps, RX 7800 XT vs Ryzen 7 9800X3D),
# and denoises as well (PSNR against a clean clip: medium 37.1 vs 34.8 dB).
# It takes the same s/p/r plus per-plane s1-s4/p1-p4 and t (parallelism),
# but not the CPU filter's pc/rc.
VULKAN_OPTIONS = {"s", "p", "r", "t", "s1", "s2", "s3", "s4", "p1", "p2", "p3", "p4"}
VULKAN_FILTERS = {"hwupload", "nlmeans_vulkan", "hwdownload"}

# Pixel formats nlmeans_vulkan accepts (tested): planar YUV 4:2:0/4:2:2/4:4:4
# in 8, 10 and 12 bit, nv12, p010 and gray. Others are converted on upload.
VULKAN_PIX_FMTS = {
    f"yuv{chroma}p{depth}" for chroma in ("420", "422", "444") for depth in ("", "10le", "12le")
} | {"nv12", "p010le", "gray"}
VULKAN_UPLOAD_FALLBACK = {
    "yuvj420p": "yuv420p",  # JPEG range: converted to video range
    "yuvj422p": "yuv422p",
    "yuvj444p": "yuv444p",
    "yuv411p": "yuv422p",  # NTSC DV: chroma is only upsampled, nothing lost
    "yuv410p": "yuv420p",
}


def vulkan_upload_format(pix_fmt: str | None) -> str:
    if pix_fmt in VULKAN_PIX_FMTS:
        return pix_fmt
    if pix_fmt in VULKAN_UPLOAD_FALLBACK:
        return VULKAN_UPLOAD_FALLBACK[pix_fmt]
    return "yuv444p"  # e.g. RGB captures: keeps full chroma


def add_vulkan_device(ctx: Context, cmd: FFmpegCommand) -> None:
    """Give a command the Vulkan device its filtergraph needs, if any."""
    if "hwupload" in cmd.filter_names:
        cmd.global_options += vulkan_device_args(ctx.config.denoise.gpu)


class DenoiseStage(Stage):
    name = "denoise"
    config: DenoiseConfig

    def __init__(self, config: DenoiseConfig):
        super().__init__(config)
        self.vulkan = False  # decided by analyze(); the CPU filter until then

    def options(self) -> dict[str, Any]:
        table = HQDN3D_LEVELS if self.config.method is DenoiseMethod.HQDN3D else NLMEANS_LEVELS
        return {**table[self.config.strength], **self.config.params}

    def required_filters(self) -> set[str]:
        return set(VULKAN_FILTERS) if self.vulkan else set()

    def analyze(self, ctx: Context, fmt: StreamFormat, upstream: list[Filter]) -> None:
        c = self.config
        self.vulkan = False
        if c.method is not DenoiseMethod.NLMEANS or c.device is DenoiseDevice.CPU:
            return
        problem = self._vulkan_problem(ctx)
        if problem is None:
            self.vulkan = True
            ctx.log.debug("nlmeans runs on the GPU (nlmeans_vulkan)")
        elif c.device is DenoiseDevice.VULKAN:
            raise ConfigError(f"denoise.device is vulkan, but nlmeans_vulkan cannot run: {problem}")
        else:
            ctx.log.info("GPU denoising unavailable (%s): nlmeans runs on the CPU, which is much slower.", problem)

    def _vulkan_problem(self, ctx: Context) -> str | None:
        cpu_only = sorted(set(self.config.params) - VULKAN_OPTIONS)
        if cpu_only:
            return f"denoise.params {', '.join(cpu_only)} only exist for the CPU filter"
        if ctx.tools is None:
            return "FFmpeg capabilities unknown"
        return ctx.tools.vulkan_problem(self.config.gpu)

    def build_filters(self, ctx: Context, fmt: StreamFormat) -> list[Filter]:
        if not self.vulkan:
            return [Filter(self.config.method.value, **self.options())]
        upload = vulkan_upload_format(fmt.pix_fmt)
        return [
            Filter("format", upload),
            Filter("hwupload"),
            Filter("nlmeans_vulkan", **self.options()),
            Filter("hwdownload"),
            Filter("format", upload),
        ]

    def output_format(self, ctx: Context, fmt: StreamFormat) -> StreamFormat:
        return fmt.evolve(pix_fmt=vulkan_upload_format(fmt.pix_fmt)) if self.vulkan else fmt

    def describe(self, ctx: Context, fmt: StreamFormat) -> str:
        custom = " (custom params)" if self.config.params else ""
        where = " on the GPU (Vulkan)" if self.vulkan else ""
        return f"{self.config.method.value}{where}, {self.config.strength.value}{custom}"
