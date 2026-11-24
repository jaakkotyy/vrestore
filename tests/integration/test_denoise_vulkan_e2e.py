"""nlmeans on the GPU end to end. Skipped where FFmpeg cannot run nlmeans_vulkan."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from tests.integration.helpers import FFMPEG, FFPROBE, ffmpeg, requires_ffmpeg, run_cli
from vrestore.tools import FFmpegTools


def _vulkan_problem() -> str | None:
    if not (FFMPEG and FFPROBE):
        return "no ffmpeg"
    return FFmpegTools(Path(FFMPEG), Path(FFPROBE)).vulkan_problem()


VULKAN_PROBLEM = _vulkan_problem()
pytestmark = [
    *requires_ffmpeg,
    pytest.mark.skipif(VULKAN_PROBLEM is not None, reason=f"nlmeans_vulkan unavailable: {VULKAN_PROBLEM}"),
]


@pytest.fixture(scope="module")
def clips(tmp_path_factory) -> dict[str, Path]:
    """A smooth moving picture, and the same with strong added noise."""
    folder = tmp_path_factory.mktemp("vk")
    ref, noisy = folder / "ref.avi", folder / "noisy.avi"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=352x288:rate=25:duration=2",
           "-vf", "gblur=sigma=2,format=yuv420p", "-c:v", "huffyuv", str(ref))
    ffmpeg("-i", str(ref), "-vf", "noise=c0s=18:c1s=10:c2s=10:allf=t,format=yuv420p", "-c:v", "huffyuv", str(noisy))
    return {"ref": ref, "noisy": noisy}


def psnr(a: Path, b: Path) -> float:
    err = subprocess.run(
        [FFMPEG, "-hide_banner", "-i", str(a), "-i", str(b), "-lavfi", "[0]format=yuv420p[x];[1]format=yuv420p[y];[x][y]psnr",
         "-f", "null", "-"],
        capture_output=True, text=True, check=True,
    ).stderr
    return float(re.search(r"average:([\d.]+|inf)", err).group(1))


def test_gpu_denoises_like_the_cpu(clips, tmp_path):
    gpu, cpu = tmp_path / "gpu.mp4", tmp_path / "cpu.mp4"
    args = ["--preset", "default", "--denoise", "strong", "--denoise-method", "nlmeans", "--crf", "8"]
    output = run_cli(str(clips["noisy"]), "-o", str(gpu), *args, "--denoise-device", "vulkan")
    assert "on the GPU (Vulkan)" in " ".join(output.split())
    run_cli(str(clips["noisy"]), "-o", str(cpu), *args, "--denoise-device", "cpu")

    before = psnr(clips["noisy"], clips["ref"])
    after_gpu, after_cpu = psnr(gpu, clips["ref"]), psnr(cpu, clips["ref"])
    assert after_gpu > before + 4, (before, after_gpu)  # it really denoises
    assert after_gpu > after_cpu - 1, (after_gpu, after_cpu)  # at least about as well as the CPU filter
    assert psnr(gpu, cpu) > 35  # and looks like it
