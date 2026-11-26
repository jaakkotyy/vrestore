"""Locating external programs and checking what they support."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from vrestore.config import ToolsConfig
from vrestore.errors import ToolCapabilityError, ToolNotFoundError

log = logging.getLogger("vrestore.tools")

MIN_FFMPEG_VERSION = (6, 1)


@dataclass(frozen=True)
class ToolSpec:
    key: str  # config key and CLI flag name
    executable: str  # base name without .exe
    env_var: str
    display_name: str
    install_hint: str


FFMPEG_INSTALL_HINT = (
    "Install FFmpeg 6.1 or newer:\n"
    "  Windows: winget install Gyan.FFmpeg   (the 'full' build includes vidstab)\n"
    "  Linux:   sudo apt install ffmpeg      (or your distribution's package)"
)

TOOLS = {
    "ffmpeg": ToolSpec("ffmpeg", "ffmpeg", "VRESTORE_FFMPEG", "FFmpeg", FFMPEG_INSTALL_HINT),
    "ffprobe": ToolSpec("ffprobe", "ffprobe", "VRESTORE_FFPROBE", "ffprobe", FFMPEG_INSTALL_HINT),
    "realesrgan": ToolSpec(
        "realesrgan",
        "realesrgan-ncnn-vulkan",
        "VRESTORE_REALESRGAN",
        "Real-ESRGAN (ncnn-vulkan)",
        "Download realesrgan-ncnn-vulkan-20220424-<os>.zip from\n"
        "  https://github.com/xinntao/Real-ESRGAN/releases/tag/v0.2.5.0\n"
        "and unzip it, keeping the 'models' folder next to the executable.\n"
        "vrestore finds it automatically in <user data>/vrestore/tools/realesrgan\n"
        "(Windows: %LOCALAPPDATA%\\vrestore\\tools\\realesrgan).",
    ),
}


def executable_name(base: str) -> str:
    return f"{base}.exe" if os.name == "nt" else base


def _resolve_candidate(value: str | Path, executable: str) -> Path | None:
    path = Path(value).expanduser()
    if path.is_dir():
        path = path / executable_name(executable)
    return path if path.is_file() else None


def config_hint(spec: ToolSpec) -> str:
    from vrestore.presets import user_config_file  # local import: avoid a cycle

    return (
        f"Or point to it with --{spec.key} PATH, the {spec.env_var} environment variable,\n"
        f"or 'tools: {{{spec.key}: PATH}}' in {user_config_file()}"
    )


def locate(key: str, configured: Path | None = None, also_try: list[Path] | None = None) -> Path:
    """Find a tool: configured path -> environment variable -> extra folders -> PATH.

    An explicitly configured path that does not exist is an error rather than
    silently falling back to something else.
    """
    spec = TOOLS[key]
    sources: list[tuple[str, str | Path | None]] = [
        (f"--{spec.key} / config file", configured),
        (f"${spec.env_var}", os.environ.get(spec.env_var)),
    ]
    for label, value in sources:
        if value:
            found = _resolve_candidate(value, spec.executable)
            if found is None:
                raise ToolNotFoundError(
                    f"{spec.display_name} not found at {value} (from {label}).\n"
                    f"Give the path to {executable_name(spec.executable)} or the folder that contains it."
                )
            return found
    for folder in also_try or []:
        found = _resolve_candidate(folder, spec.executable)
        if found:
            return found
    on_path = shutil.which(spec.executable)
    if on_path:
        return Path(on_path)
    raise ToolNotFoundError(
        f"{spec.display_name} ({executable_name(spec.executable)}) was not found on PATH.\n"
        f"{spec.install_hint}\n{config_hint(spec)}"
    )


# --------------------------------------------------------------------------- parsing


def parse_ffmpeg_version(text: str) -> tuple[int, int] | None:
    """'ffmpeg version 7.1-full_build-www.gyan.dev ...' -> (7, 1). Git builds return None."""
    match = re.search(r"ffmpeg version n?(\d+)\.(\d+)", text)
    return (int(match.group(1)), int(match.group(2))) if match else None


# Flag columns: three characters up to FFmpeg 7 ("TSC"), two from FFmpeg 8 ("TS").
_FILTER_LINE = re.compile(r"^\s*[.A-Z|]{2,3}\s+(\w+)\s+\S+->\S+")
_ENCODER_LINE = re.compile(r"^\s*[VAS][.A-Z]{5}\s+(\S+)")


def parse_filter_list(text: str) -> set[str]:
    return {m.group(1) for line in text.splitlines() if (m := _FILTER_LINE.match(line))}


def parse_encoder_list(text: str) -> set[str]:
    return {
        m.group(1) for line in text.splitlines() if (m := _ENCODER_LINE.match(line)) and m.group(1) != "="
    }


def _run_text(args: list[str | Path]) -> str:
    proc = subprocess.run(
        [str(a) for a in args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
    )
    return proc.stdout + proc.stderr


# --------------------------------------------------------------------------- FFmpeg


@dataclass
class FFmpegTools:
    ffmpeg: Path
    ffprobe: Path
    version_line: str = ""
    version: tuple[int, int] | None = None
    _filters: set[str] | None = field(default=None, repr=False)
    _encoders: set[str] | None = field(default=None, repr=False)
    _vulkan: dict[int | None, str | None] = field(default_factory=dict, repr=False)

    def filters(self) -> set[str]:
        if self._filters is None:
            self._filters = parse_filter_list(_run_text([self.ffmpeg, "-hide_banner", "-filters"]))
        return self._filters

    def vulkan_problem(self, gpu: int | None = None) -> str | None:
        """Why nlmeans_vulkan cannot run here, or None if a tiny test run works."""
        needed = {"hwupload", "hwdownload", "nlmeans_vulkan"}
        missing = sorted(needed - self.filters())
        if missing:
            return f"this FFmpeg build has no {', '.join(missing)}"
        if gpu not in self._vulkan:
            from vrestore.ffmpeg.command import vulkan_device_args  # local import: avoid a cycle

            args = [
                str(self.ffmpeg), "-hide_banner", "-nostdin", "-loglevel", "error", *vulkan_device_args(gpu),
                "-f", "lavfi", "-i", "testsrc2=size=64x64:duration=0.04",
                "-vf", "format=yuv420p,hwupload,nlmeans_vulkan,hwdownload,format=yuv420p", "-f", "null", "-",
            ]
            try:
                proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                      stdin=subprocess.DEVNULL, timeout=60)
                lines = proc.stderr.strip().splitlines()
                problem = None if proc.returncode == 0 else (lines[-1] if lines else f"exit code {proc.returncode}")
            except (OSError, subprocess.TimeoutExpired) as exc:
                problem = str(exc)
            log.debug("Vulkan test (gpu %s): %s", gpu, problem or "ok")
            self._vulkan[gpu] = problem
        return self._vulkan[gpu]

    def encoders(self) -> set[str]:
        if self._encoders is None:
            self._encoders = parse_encoder_list(_run_text([self.ffmpeg, "-hide_banner", "-encoders"]))
        return self._encoders

    def require(self, filters: set[str] = frozenset(), encoders: set[str] = frozenset()) -> None:
        missing_filters = sorted(set(filters) - self.filters())
        missing_encoders = sorted(set(encoders) - self.encoders())
        if not (missing_filters or missing_encoders):
            return
        parts = [f"Your FFmpeg build ({self.ffmpeg}) is missing:"]
        if missing_filters:
            parts.append(f"  filters:  {', '.join(missing_filters)}")
        if missing_encoders:
            parts.append(f"  encoders: {', '.join(missing_encoders)}")
        hints = {"vidstabdetect": "vidstab", "vidstabtransform": "vidstab"}
        libs = sorted({hints[f] for f in missing_filters if f in hints})
        if libs:
            parts.append(f"These come from: {', '.join(libs)}. A 'full' FFmpeg build includes them.")
        parts.append(FFMPEG_INSTALL_HINT)
        raise ToolCapabilityError("\n".join(parts))


def app_dir() -> Path | None:
    """The folder of the packaged app (restore.exe, vrestore.exe), or None when run from Python."""
    return Path(sys.executable).parent if getattr(sys, "frozen", False) else None


def bundled_ffmpeg_dir() -> list[Path]:
    """FFmpeg shipped with the packaged app, in its 'ffmpeg' folder; tried before PATH."""
    folder = app_dir()
    return [folder / "ffmpeg"] if folder else []


def user_tools_dir() -> Path:
    """Where vrestore looks for tools unpacked by the user (e.g. %LOCALAPPDATA%\\vrestore\\tools)."""
    import platformdirs

    return Path(platformdirs.user_data_dir("vrestore", appauthor=False)) / "tools"


# --------------------------------------------------------------------------- Real-ESRGAN


@dataclass(frozen=True)
class RealEsrgan:
    executable: Path
    models_dir: Path

    def available_models(self) -> list[str]:
        return sorted(p.stem for p in self.models_dir.glob("*.param"))

    def require_model(self, file_stem: str) -> None:
        """Check that <file_stem>.param and .bin exist in the models folder."""
        param, binary = self.models_dir / f"{file_stem}.param", self.models_dir / f"{file_stem}.bin"
        if param.is_file() and binary.is_file():
            return
        available = ", ".join(self.available_models()) or "none"
        raise ToolNotFoundError(
            f"Real-ESRGAN model '{file_stem}' not found in {self.models_dir}\n"
            f"(needs {param.name} and {binary.name}). Models there: {available}.\n"
            "The 'models' folder from the Real-ESRGAN download must sit next to the executable."
        )


def resolve_realesrgan(cfg: ToolsConfig) -> RealEsrgan:
    default_dir = user_tools_dir() / "realesrgan"
    exe = locate("realesrgan", cfg.realesrgan, also_try=[default_dir])
    models = exe.parent / "models"
    if not models.is_dir():
        raise ToolNotFoundError(
            f"Found {exe}, but no 'models' folder next to it.\n{TOOLS['realesrgan'].install_hint}"
        )
    log.debug("Using Real-ESRGAN %s (models in %s)", exe, models)
    return RealEsrgan(executable=exe, models_dir=models)


def resolve_ffmpeg(cfg: ToolsConfig) -> FFmpegTools:
    ffmpeg = locate("ffmpeg", cfg.ffmpeg, also_try=bundled_ffmpeg_dir())
    # ffprobe normally sits next to ffmpeg; prefer that over whatever is on PATH.
    ffprobe = locate("ffprobe", cfg.ffprobe, also_try=[ffmpeg.parent])
    first_line = _run_text([ffmpeg, "-hide_banner", "-version"]).splitlines()[:1]
    version_line = first_line[0] if first_line else ""
    version = parse_ffmpeg_version(version_line)
    if version is None:
        log.debug("Could not parse FFmpeg version from %r; assuming a recent git build", version_line)
    elif version < MIN_FFMPEG_VERSION:
        log.warning(
            "FFmpeg %d.%d is older than the supported %d.%d; some filters may be missing.",
            *version,
            *MIN_FFMPEG_VERSION,
        )
    log.debug("Using ffmpeg=%s ffprobe=%s (%s)", ffmpeg, ffprobe, version_line)
    return FFmpegTools(ffmpeg=ffmpeg, ffprobe=ffprobe, version_line=version_line, version=version)
