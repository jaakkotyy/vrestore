"""Stand-in for realesrgan-ncnn-vulkan, used by the upscale integration tests.

Accepts the same arguments, scales a folder of PNG frames with FFmpeg
(no GPU needed), and can be told to fail on a chunk to simulate an
interruption. Configured through environment variables:

  FAKE_ESRGAN_FFMPEG  ffmpeg executable (required)
  FAKE_ESRGAN_LOG     file to append each input folder name to
  FAKE_ESRGAN_FAIL    input folder name (e.g. in-00002) to fail on
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("-i", required=True)
    parser.add_argument("-o", required=True)
    parser.add_argument("-n", default="realesr-animevideov3")
    parser.add_argument("-s", type=int, default=4)
    parser.add_argument("-m")
    parser.add_argument("-f", default="png")
    parser.add_argument("-t")
    parser.add_argument("-j")
    parser.add_argument("-g")
    parser.add_argument("-x", action="store_true")
    args = parser.parse_args()

    src, dst = Path(args.i), Path(args.o)
    if log := os.environ.get("FAKE_ESRGAN_LOG"):
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(f"{src.name} {args.n} {args.s}\n")
    if os.environ.get("FAKE_ESRGAN_FAIL") == src.name:
        print("vkQueueSubmit failed -4 (simulated)", file=sys.stderr)
        return 1
    dst.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [os.environ["FAKE_ESRGAN_FFMPEG"], "-hide_banner", "-loglevel", "error", "-y",
         "-start_number", "0", "-i", str(src / "%08d.png"),
         "-vf", f"scale=iw*{args.s}:ih*{args.s}:flags=bicubic",
         "-start_number", "0", str(dst / "%08d.png")],
        check=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
