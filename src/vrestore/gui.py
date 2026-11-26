"""A small desktop window for vrestore (tkinter, no extra dependencies).

The window builds a `restore` command line from its fields and runs it in a
child process with --machine, which prints plain log lines and JSON progress
lines. Running the real CLI keeps the window and the command line identical in
behaviour, and Stop can end the whole process tree (FFmpeg, Real-ESRGAN) at once.
"""

from __future__ import annotations

import json
import os
import re
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from vrestore import __version__
from vrestore.batch import BATCH_LINE, OUTPUT_FOLDER, folder_videos
from vrestore.cli import parse_time, preview_output
from vrestore.config import ColorCast, ColorConfig, CropConfig, PipelineConfig, UpscaleModel
from vrestore.errors import ConfigError
from vrestore.help_text import TOPICS
from vrestore.pipeline import partial_path
from vrestore.presets import (
    BUILTIN_PRESET_DIR,
    build_config,
    check_preset_name,
    list_presets,
    load_yaml,
    user_preset_dir,
)
from vrestore.progress import PROGRESS_PREFIX

PRESET = "(preset)"  # leave the preset's own value
VIDEO_TYPES = [("Video files", "*.avi *.mp4 *.mkv *.mov *.m4v *.mpg *.mpeg *.dv *.vob *.wmv *.ts *.m2ts"),
               ("All files", "*.*")]
OUTPUT_TYPES = [("MP4", "*.mp4"), ("Matroska", "*.mkv"), ("QuickTime", "*.mov")]

# Color & tone fields: Settings field -> (label, config section, key in that section).
# The window fills them with the preset's values; only the ones changed are passed (as --set).
TONE_FIELDS: dict[str, tuple[str, str, str]] = {
    "levels_strength": ("Levels", "color", "levels_strength"),
    "black_point": ("Black point", "color", "black_point"),
    "contrast": ("Contrast", "color", "contrast"),
    "gamma": ("Gamma", "color", "gamma"),
    "saturation": ("Saturation", "color", "saturation"),
    "cast": ("Cast", "color", "cast"),
    "cast_strength": ("Cast strength", "color", "cast_strength"),
    "crop_bottom": ("Bottom crop", "crop", "bottom"),
}
_SECTION_MODELS = {"color": ColorConfig, "crop": CropConfig}
TONE_HINTS = {
    "levels_strength": "0-1; 1 = full stretch",
    "black_point": "0-0.5; higher = deeper blacks",
    "contrast": "1 = unchanged",
    "gamma": "1 = unchanged; lower = richer",
    "saturation": "1 = unchanged",
    "cast_strength": "0-1",
    "crop_bottom": "rows of noise cut off",
}

# Drop-down fields and their choices (the window adds "preset: <value>" in front).
CHOICES: dict[str, list[str]] = {
    "deinterlace": ["auto", "on", "off"],
    "stabilize": ["on", "off"],
    "denoise": ["off", "light", "medium", "strong"],
    "denoise_method": ["hqdn3d", "nlmeans"],
    "color": ["on", "off"],
    "sharpen": ["off", "light", "medium", "strong"],
    "sharpen_method": ["cas", "unsharp"],
    "clarity": ["off", "light", "medium", "strong"],
    "interpolate": ["off", "double", "50", "60"],
    "film_fps": ["off", "16", "18", "24"],
    "speed_fix": ["retime", "decimate"],
    "upscale": ["off", "2", "3", "4"],
    "upscale_model": [m.value for m in UpscaleModel],
    "loudnorm": ["on", "off"],
    "codec": ["h264", "h265"],
    "quality": ["standard", "best"],
}
# How each field is named when the window lists what differs from the preset.
FIELD_NAMES = {
    "deinterlace": "Deinterlace", "stabilize": "Stabilize", "denoise": "Denoise", "denoise_method": "Denoise method",
    "color": "Color", "sharpen": "Sharpen", "sharpen_method": "Sharpen method", "clarity": "Clarity",
    "interpolate": "Interpolate", "film_fps": "Film fps", "speed_fix": "Film transfer", "upscale": "Upscale",
    "upscale_model": "Upscale model", "loudnorm": "Loudness", "codec": "Codec", "quality": "Quality",
    "no_audio": "No audio", **{field: label for field, (label, _, _) in TONE_FIELDS.items()},
}
PRESET_PREFIX = "preset: "


def preset_label(value: str | None) -> str:
    """What a drop-down shows when it keeps the preset's setting."""
    return PRESET if value is None else PRESET_PREFIX + value


def is_preset_label(text: str) -> bool:
    return text == PRESET or text.startswith(PRESET_PREFIX)


# --------------------------------------------------------------------------- command line (no Tk)


@dataclass
class Settings:
    """What the window's fields hold; every choice is a string as shown."""

    input: str = ""
    output: str = ""
    preset: str = "default"
    deinterlace: str = PRESET  # (preset) | auto | on | off
    film_fps: str = PRESET  # (preset) | off | 16 | 18 | 24
    speed_fix: str = PRESET  # (preset) | retime | decimate
    stabilize: str = PRESET  # (preset) | on | off
    denoise: str = PRESET  # (preset) | off | light | medium | strong
    denoise_method: str = PRESET  # (preset) | hqdn3d | nlmeans
    color: str = PRESET  # (preset) | on | off
    sharpen: str = PRESET  # (preset) | off | light | medium | strong
    sharpen_method: str = PRESET  # (preset) | cas | unsharp
    clarity: str = PRESET  # (preset) | off | light | medium | strong
    interpolate: str = PRESET  # (preset) | off | double | 50 | 60
    upscale: str = PRESET  # (preset) | off | 2 | 3 | 4
    upscale_model: str = PRESET  # (preset) | a model name
    loudnorm: str = PRESET  # (preset) | on | off
    no_audio: bool = False
    redo: bool = False  # folder runs: redo videos that already have a result
    codec: str = PRESET  # (preset) | h264 | h265
    quality: str = PRESET  # (preset) | standard | best
    # Color & tone: "" keeps the preset's value (see TONE_FIELDS).
    levels_strength: str = ""
    black_point: str = ""
    contrast: str = ""
    gamma: str = ""
    saturation: str = ""
    cast: str = ""
    cast_strength: str = ""
    crop_bottom: str = ""
    preview_at: str = "0:00"
    preview_seconds: str = "10"


def default_output(input_path: str) -> str:
    """tape.avi -> tape-restored.mp4 next to it; a folder -> its 'restored' folder."""
    path = Path(input_path)
    if path.is_dir():
        return str(path / OUTPUT_FOLDER)
    return str(path.with_name(f"{path.stem}-restored.mp4"))


def _on_off(value: str, flag: str) -> list[str]:
    if value == "on":
        return [f"--{flag}"]
    if value == "off":
        return [f"--no-{flag}"]
    return []


def _on_off_value(enabled: bool) -> str:
    return "on" if enabled else "off"


def _level(enabled: bool, strength) -> str:
    return strength.value if enabled else "off"


def preset_choices(config: PipelineConfig) -> dict[str, str]:
    """What the preset does for each drop-down, in the drop-down's own words."""
    d, timing, interp, up = config.deinterlace, config.timing, config.interpolate, config.upscale
    fps = interp.fps if isinstance(interp.fps, str) else f"{interp.fps:g}"
    return {
        "deinterlace": ("on" if d.force else "auto") if d.enabled else "off",
        "stabilize": _on_off_value(config.stabilize.enabled),
        "denoise": _level(config.denoise.enabled, config.denoise.strength),
        "denoise_method": config.denoise.method.value,
        "color": _on_off_value(config.color.enabled),
        "sharpen": _level(config.sharpen.enabled, config.sharpen.strength),
        "sharpen_method": config.sharpen.method.value,
        "clarity": _level(config.clarity.enabled, config.clarity.strength),
        "interpolate": fps if interp.enabled else "off",
        "film_fps": f"{timing.film_fps:g}" if timing.enabled else "off",
        "speed_fix": timing.method.value,
        "upscale": str(up.scale) if up.enabled else "off",
        "upscale_model": up.model.value,
        "loudnorm": _on_off_value(config.audio.loudness),
        "codec": config.encode.codec.value,
        "quality": config.encode.quality.value,
    }


def tone_values(config: PipelineConfig) -> dict[str, str]:
    """The Color & tone fields as a preset sets them, as the window shows them."""
    values = {}
    for field, (_, section, key) in TONE_FIELDS.items():
        value = getattr(getattr(config, section), key)
        values[field] = f"{value:g}" if isinstance(value, float) else str(value)
    return values


def load_preset_config(preset: str) -> PipelineConfig | None:
    """The preset as the CLI would use it (with the user config), or None if it cannot be read."""
    try:
        return build_config(preset)
    except (ConfigError, OSError, ValueError):
        return None


def preset_tone_values(preset: str) -> dict[str, str]:
    """tone_values for a preset name; {} if it cannot be read."""
    config = load_preset_config(preset)
    return tone_values(config) if config else {}


def changed_tone(values: dict[str, str], base: dict[str, str]) -> dict[str, str]:
    """Blank every field that still holds the preset's value (1.10 counts as 1.1)."""
    result = {}
    for field, text in values.items():
        text = text.strip()
        same = text == base.get(field, "")
        if not same and field in base:
            try:
                same = float(text.replace(",", ".")) == float(base[field])
            except ValueError:
                pass
        result[field] = "" if same else text
    return result


def _tone_value(field: str, text: str) -> str:
    """Check one Color & tone field against the config's limits; the value as passed to --set."""
    label, section, key = TONE_FIELDS[field]
    text = text.strip().replace(",", ".")  # a decimal comma works too
    try:
        model = _SECTION_MODELS[section].model_validate({key: text})
    except ValidationError as exc:
        reason = exc.errors()[0]["msg"]
        raise ConfigError(f"{label}: '{text}' is not allowed ({reason[0].lower()}{reason[1:]}).") from None
    value = getattr(model, key)
    return str(value.value if isinstance(value, ColorCast) else value)


def tone_args(s: Settings) -> list[str]:
    """--set options for the Color & tone fields that are filled in.

    Changing a color value turns color correction on (unless Color is set to off), and
    changing Levels turns auto levels on, so the number always has an effect.
    """
    args: list[str] = []
    for field, (_, section, key) in TONE_FIELDS.items():
        text = getattr(s, field)
        if text.strip():
            args += ["--set", f"{section}.{key}={_tone_value(field, text)}"]
    color_changed = any(getattr(s, f).strip() for f, (_, section, _) in TONE_FIELDS.items() if section == "color")
    flags = []
    if color_changed and s.color == PRESET:
        flags.append("--color")
    if s.levels_strength.strip():
        flags.append("--auto-levels")
    if s.crop_bottom.strip():
        args += ["--set", "crop.enabled=true"]
    return flags + args


def option_args(s: Settings) -> list[str]:
    """The processing options (everything except input, output and the mode)."""
    args = ["--preset", s.preset]
    if s.deinterlace != PRESET:
        args += ["--deinterlace", s.deinterlace]
    if s.film_fps == "off":
        args += ["--set", "timing.enabled=false"]
    elif s.film_fps != PRESET:
        args += ["--film-fps", s.film_fps]
    if s.speed_fix != PRESET and s.film_fps != "off":
        args += ["--speed-fix", s.speed_fix]
    args += _on_off(s.stabilize, "stabilize")
    if s.denoise != PRESET:
        args += ["--denoise", s.denoise]
    if s.denoise_method != PRESET:
        args += ["--denoise-method", s.denoise_method]
    args += _on_off(s.color, "color")
    if s.sharpen != PRESET:
        args += ["--sharpen", s.sharpen]
    if s.sharpen_method != PRESET:
        args += ["--sharpen-method", s.sharpen_method]
    if s.clarity != PRESET:
        args += ["--clarity", s.clarity]
    if s.interpolate != PRESET:
        args += ["--interpolate", s.interpolate]
    if s.upscale != PRESET:
        args += ["--upscale", "0" if s.upscale == "off" else s.upscale]
    if s.upscale_model != PRESET and s.upscale != "off":
        args += ["--upscale-model", s.upscale_model]
    if s.no_audio:
        args.append("--no-audio")
    else:
        args += _on_off(s.loudnorm, "loudnorm")
    if s.codec != PRESET:
        args += ["--codec", s.codec]
    if s.quality != PRESET:
        args += ["--quality", s.quality]
    return args + tone_args(s)


def save_preset_args(s: Settings, name: str, description: str, overwrite: bool = False) -> list[str]:
    """CLI arguments that save the current settings as preset NAME (nothing is run)."""
    args = [*option_args(s), "--save-preset", check_preset_name(name)]
    if description.strip():
        args += ["--description", description.strip()]
    return [*args, "-y"] if overwrite else args


def still_path(input_path: Path, at: float) -> Path:
    """Where Compare frame writes its image: a temporary folder, so trying settings leaves no files behind."""
    return Path(tempfile.gettempdir()) / "vrestore-stills" / preview_output(Path(input_path.name), at, "still", ".png").name


def build_args(s: Settings, mode: str) -> tuple[list[str], Path | None]:
    """CLI arguments for a mode (run | dry-run | preview | still | info) and the file it will write.

    Raises ConfigError with a message for the user when a field is missing or wrong.
    """
    if not s.input.strip():
        raise ConfigError("Choose a video file or a folder first.")
    source = Path(s.input.strip())
    if source.is_dir():
        return _folder_args(s, source, mode)
    if not source.is_file():
        raise ConfigError(f"The video file does not exist:\n{source}")
    if mode == "info":
        return [str(source), "--info"], None
    if mode == "still":
        at_text = s.preview_at.strip() or "0"
        output = still_path(source, parse_time(at_text))
        return [str(source), "-o", str(output), *option_args(s), "--still", at_text, "-y"], output
    if mode == "preview":
        at = parse_time(s.preview_at.strip() or "0")
        seconds = parse_time(s.preview_seconds.strip() or "10")
        if seconds <= 0:
            raise ConfigError("The preview length must be more than zero seconds.")
        output = preview_output(source, at)
        args = [str(source), "-o", str(output), *option_args(s), "--preview", s.preview_at.strip() or "0",
                "--duration", s.preview_seconds.strip() or "10"]
        return args, output
    if not s.output.strip():
        raise ConfigError("Choose where to save the restored video.")
    output = Path(s.output.strip())
    args = [str(source), "-o", str(output), *option_args(s), "-y"]
    if mode == "dry-run":
        args.append("--dry-run")
        return args, None
    return args, output


def _folder_args(s: Settings, folder: Path, mode: str) -> tuple[list[str], Path | None]:
    """A folder run: every video in the folder, results in the output folder; finished ones are skipped."""
    if mode not in ("run", "dry-run"):
        raise ConfigError("Info, Compare frame and Preview clip work on one video.\n\n"
                          "Pick one of the videos to try the settings, then choose the folder again to "
                          "restore them all.")
    if not folder_videos(folder):
        raise ConfigError(f"There are no videos in this folder:\n{folder}")
    if not s.output.strip():
        raise ConfigError("Choose the folder to save the restored videos in.")
    output = Path(s.output.strip())
    args = [str(folder), "-o", str(output), *option_args(s)]
    if s.redo:
        args.append("-y")
    if mode == "dry-run":
        return [*args, "--dry-run"], None
    return args, output


_INLINE = re.compile(r"(\*\*.+?\*\*|`[^`]+`|\*[^*\s][^*]*?\*)")


def _inline(text: str, base: tuple[str, ...]) -> list[tuple[str, tuple[str, ...]]]:
    runs = []
    for part in _INLINE.split(text):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            runs.append((part[2:-2], (*base, "bold")))
        elif part.startswith("`") and part.endswith("`") and len(part) > 2:
            runs.append((part[1:-1], (*base, "code")))
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            runs.append((part[1:-1], (*base, "italic")))
        else:
            runs.append((part, base))
    return runs


def help_runs(title: str, text: str) -> list[tuple[str, tuple[str, ...]]]:
    """A help topic as (text, tags) pieces for a Tk Text widget.

    Markup: "# " heading, "- " bullet, **bold**, *italic*, `code`; paragraphs are separated by empty lines.
    """
    runs: list[tuple[str, tuple[str, ...]]] = [(title + "\n", ("h1",))]
    for line in text.strip().splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("# "):
            runs.append((line[2:] + "\n", ("h2",)))
        elif line.startswith("- "):
            runs.append(("\u2022  ", ("bullet",)))
            runs += _inline(line[2:], ("bullet",))
            runs.append(("\n", ("bullet",)))
        else:
            runs += _inline(line, ("para",))
            runs.append(("\n", ("para",)))
    return runs


@dataclass
class Progress:
    task: str
    done: float | None
    total: float | None
    elapsed: float
    finished: bool

    @property
    def fraction(self) -> float | None:
        if not self.total or self.done is None:
            return None
        return max(0.0, min(1.0, self.done / self.total))

    @property
    def eta(self) -> float | None:
        """Seconds left, from the average rate so far."""
        f = self.fraction
        if f is None or f <= 0.01 or self.elapsed < 2 or self.finished:
            return None
        return self.elapsed * (1 - f) / f


def parse_line(line: str) -> Progress | str:
    """A progress update, or a log line to show."""
    if line.startswith(PROGRESS_PREFIX):
        try:
            data = json.loads(line[len(PROGRESS_PREFIX):])
            return Progress(data["task"], data.get("done"), data.get("total"), data.get("elapsed", 0.0),
                            data.get("finished", False))
        except (ValueError, KeyError):
            pass
    return line


def format_seconds(seconds: float) -> str:
    seconds = int(round(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


# --------------------------------------------------------------------------- child process


def cli_command() -> list[str]:
    """How to start the restore command: the packaged restore.exe next to this app, or Python."""
    if getattr(sys, "frozen", False):
        return [str(Path(sys.executable).with_name("restore.exe" if os.name == "nt" else "restore"))]
    return [python_executable(), "-m", "vrestore"]


def realesrgan_available() -> bool:
    """Whether Real-ESRGAN (for Upscale) can be found with the user's settings."""
    from vrestore.errors import ToolNotFoundError
    from vrestore.tools import resolve_realesrgan

    try:
        resolve_realesrgan(build_config("default").tools)
        return True
    except (ToolNotFoundError, ConfigError, OSError):
        return False


def python_executable() -> str:
    """python.exe rather than pythonw.exe (the GUI launcher), so pipes behave normally."""
    exe = Path(sys.executable)
    console = exe.with_name("python.exe" if os.name == "nt" else "python")
    return str(console) if exe.stem.lower() == "pythonw" and console.exists() else str(exe)


class Job:
    """`restore ... --machine` in a child process; lines arrive on a queue."""

    def __init__(self, args: list[str], command: list[str] | None = None):
        self.command = command or [*cli_command(), *args, "--machine"]
        self.lines: queue.Queue[str | None] = queue.Queue()  # None = the process has ended
        self.stopped = False
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        kwargs: dict = {}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        else:
            kwargs["start_new_session"] = True  # own process group, so Stop reaches FFmpeg too
        self.proc = subprocess.Popen(
            self.command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            env=env, **kwargs,
        )
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.proc.stdout is not None
        for raw in self.proc.stdout:
            self.lines.put(raw.decode("utf-8", "replace").rstrip("\r\n"))
        self.proc.wait()
        self.lines.put(None)

    @property
    def returncode(self) -> int | None:
        return self.proc.poll()

    def stop(self) -> None:
        """End the run and every program it started."""
        if self.proc.poll() is not None:
            return
        self.stopped = True
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"], capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass


def open_file(path: Path) -> None:
    if os.name == "nt":
        os.startfile(path)  # noqa: S606 - opening the user's own file with its default program
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


# --------------------------------------------------------------------------- window


class App:
    POLL_MS = 100
    LABEL_WIDTH = 118  # pixels for the left column of labels in the setting boxes

    def __init__(self, root) -> None:
        import tkinter as tk
        from tkinter import ttk

        self.tk, self.ttk = tk, ttk
        self.root = root
        self.job: Job | None = None
        self.job_mode = ""
        self.still_at = "0"  # the time of the last Compare frame
        self.still_image: Path | None = None
        self.viewer = None  # the Compare frame window, once opened
        self.job_output: Path | None = None
        self.batch_status = ""  # "File 2 of 7: tape.avi" during a folder run
        self.saving_preset = ""  # the name being saved by Save as preset
        self.last_output: Path | None = None
        self.auto_output = True  # the output name follows the input until the user changes it
        self.presets = list_presets()
        self.tone_base: dict[str, str] = {}  # the preset's Color & tone values
        self.choices: dict[str, str] = {}  # what the preset does for each drop-down
        self.widgets: dict[str, object] = {}
        self.labels: dict[str, object] = {}  # field -> its label, highlighted when changed
        self.descriptions = {name: str(load_yaml(path).get("description", "")) for name, path in self.presets.items()}

        root.title(f"vrestore {__version__}")
        self.has_realesrgan = realesrgan_available()
        root.minsize(960, 800)
        self.vars: dict[str, tk.Variable] = {}
        defaults = Settings()
        for name, value in vars(defaults).items():
            self.vars[name] = tk.BooleanVar(value=value) if isinstance(value, bool) else tk.StringVar(value=value)
        style = ttk.Style(root)
        style.configure("Changed.TLabel", foreground="#0a5bc4", font=("Segoe UI", 9, "bold"))
        style.configure("Hint.TLabel", foreground="gray")

        self.notebook = ttk.Notebook(root)
        self.notebook.pack(fill="both", expand=True, padx=4, pady=4)
        main = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(main, text="  Restore  ")
        self.help_tab = self._help(self.notebook)
        self.notebook.add(self.help_tab, text="  Help  ")
        root.bind("<F1>", lambda _e: self.show_help())
        main.columnconfigure(0, weight=1)
        main.rowconfigure(4, weight=1)
        self._files(main).grid(row=0, column=0, sticky="ew")
        self._settings(main).grid(row=1, column=0, sticky="ew", pady=(8, 0))
        self._actions(main).grid(row=2, column=0, sticky="ew", pady=(8, 0))
        self._progress(main).grid(row=3, column=0, sticky="ew", pady=(8, 0))
        self._log(main).grid(row=4, column=0, sticky="nsew", pady=(8, 0))

        self.vars["input"].trace_add("write", lambda *_: self._input_changed())
        self.vars["preset"].trace_add("write", lambda *_: self._preset_changed())
        for name in (*CHOICES, *TONE_FIELDS, "no_audio"):
            self.vars[name].trace_add("write", lambda *_: self._update_states())
        self._preset_changed()
        self._update_states()
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.write("Choose a video and a preset. Change any setting (changes turn blue), try it with Compare frame "
                   "or Preview clip, then Start.\n")

    # ------------------------------------------------------------------ layout

    def _combo(self, parent, var: str, values: list[str], width: int = 12):
        return self.ttk.Combobox(parent, textvariable=self.vars[var], values=values, width=width, state="readonly")

    def _files(self, parent):
        ttk = self.ttk
        box = ttk.LabelFrame(parent, text="Video and preset", padding=8)
        box.columnconfigure(1, weight=1)
        ttk.Label(box, text="Video or folder").grid(row=0, column=0, sticky="w")
        ttk.Entry(box, textvariable=self.vars["input"]).grid(row=0, column=1, sticky="ew", padx=6)
        buttons = ttk.Frame(box)
        buttons.grid(row=0, column=2, sticky="w")
        ttk.Button(buttons, text="Browse…", command=self.choose_input).pack(side="left")
        ttk.Button(buttons, text="Folder…", command=self.choose_folder).pack(side="left", padx=(6, 0))
        self.info_button = ttk.Button(box, text="Info", command=lambda: self.start("info"))
        self.info_button.grid(row=0, column=3, padx=(6, 0))
        ttk.Label(box, text="Save as").grid(row=1, column=0, sticky="w", pady=(6, 0))
        out = ttk.Entry(box, textvariable=self.vars["output"])
        out.grid(row=1, column=1, sticky="ew", padx=6, pady=(6, 0))
        out.bind("<Key>", lambda _e: setattr(self, "auto_output", False))
        ttk.Button(box, text="Browse…", command=self.choose_output).grid(row=1, column=2, sticky="w", pady=(6, 0))
        self.folder_text = ttk.Label(box, style="Hint.TLabel")
        self.folder_text.grid(row=1, column=3, sticky="w", padx=(6, 0), pady=(6, 0))
        ttk.Label(box, text="Preset").grid(row=2, column=0, sticky="w", pady=(6, 0))
        line = ttk.Frame(box)
        line.grid(row=2, column=1, columnspan=3, sticky="ew", padx=6, pady=(6, 0))
        self.preset_combo = self._combo(line, "preset", list(self.presets), width=16)
        self.preset_combo.pack(side="left")
        self.reset_button = ttk.Button(line, text="Reset all to preset", command=self.reset_all)
        self.reset_button.pack(side="left", padx=(8, 0))
        self.save_preset_button = ttk.Button(line, text="Save as preset…", command=self.ask_save_preset)
        self.save_preset_button.pack(side="left", padx=(6, 0))
        self.changes_text = ttk.Label(line, style="Hint.TLabel")
        self.changes_text.pack(side="left", padx=(10, 0))
        self.preset_text = ttk.Label(box, style="Hint.TLabel")
        self.preset_text.grid(row=3, column=1, columnspan=3, sticky="w", padx=6, pady=(2, 0))
        return box

    def _label(self, box, field: str, text: str, row: int, column: int = 0, padx=(0, 6)):
        label = self.ttk.Label(box, text=text)
        label.grid(row=row, column=column, sticky="w", padx=padx, pady=2)
        self.labels[field] = label
        return label

    def _choice(self, box, field: str, row: int, column: int, width: int = 16):
        widget = self._combo(box, field, [PRESET, *CHOICES[field]], width=width)
        widget.grid(row=row, column=column, sticky="w", pady=2)
        self.widgets[field] = widget
        return widget

    def _group(self, parent, title: str, rows: list[tuple]):
        """A titled box of rows: (label, field) or (label, field, joiner, second field)."""
        box = self.ttk.LabelFrame(parent, text=title, padding=(8, 4))
        box.columnconfigure(0, minsize=self.LABEL_WIDTH)  # line the drop-downs up across the boxes
        for r, row in enumerate(rows):
            label, field = row[0], row[1]
            self._label(box, field, label, r)
            self._choice(box, field, r, 1, width=26 if field == "upscale_model" else 16)
            if len(row) == 4:
                joiner, second = row[2], row[3]
                self._label(box, second, joiner, r, column=2, padx=(10, 6))
                self._choice(box, second, r, 3, width=26 if second == "upscale_model" else 16)
        return box

    def _settings(self, parent):
        """Two columns of grouped settings; every drop-down starts at the preset's value."""
        ttk = self.ttk
        frame = ttk.Frame(parent)
        frame.columnconfigure(0, weight=1)
        frame.columnconfigure(1, weight=1)
        left = ttk.Frame(frame)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 4))
        left.columnconfigure(0, weight=1)
        right = ttk.Frame(frame)
        right.grid(row=0, column=1, sticky="nsew", padx=(4, 0))
        right.columnconfigure(0, weight=1)
        groups = [
            ("Clean-up", [("Deinterlace", "deinterlace"), ("Stabilize", "stabilize"),
                          ("Denoise", "denoise", "using", "denoise_method")]),
            ("Detail", [("Sharpen", "sharpen", "using", "sharpen_method"), ("Clarity", "clarity")]),
            ("Motion and size", [("Interpolate (fps)", "interpolate"),
                                 ("Upscale (x)", "upscale", "model", "upscale_model")]),
            ("Film only", [("Shot at (fps)", "film_fps", "transfer", "speed_fix")]),
        ]
        for r, (title, rows) in enumerate(groups):
            box = self._group(left, title, rows)
            box.grid(row=r, column=0, sticky="ew", pady=(0 if r == 0 else 6, 0))
            if title == "Motion and size" and not self.has_realesrgan:
                ttk.Label(box, style="Hint.TLabel", text="Upscale needs Real-ESRGAN, which is not installed: "
                          "see Help, Motion and size.").grid(row=2, column=0, columnspan=4, sticky="w")
        self._tone(right).grid(row=0, column=0, sticky="ew")
        self._sound(right).grid(row=1, column=0, sticky="ew", pady=(6, 0))
        return frame

    def _tone(self, parent):
        ttk = self.ttk
        box = ttk.LabelFrame(parent, text="Color and tone", padding=(8, 4))
        self._label(box, "color", "Color correction", 0)
        self._choice(box, "color", 0, 1, width=12)
        for r, field in enumerate(["levels_strength", "black_point", "contrast", "gamma", "saturation", "cast",
                                   "cast_strength", "crop_bottom"], start=1):
            text = {"cast": "Remove cast", "crop_bottom": "Bottom crop (px)"}.get(field, TONE_FIELDS[field][0])
            self._label(box, field, text, r)
            if field == "cast":
                widget = self._combo(box, field, [cast.value for cast in ColorCast], width=12)
            else:
                widget = ttk.Entry(box, textvariable=self.vars[field], width=12)
            widget.grid(row=r, column=1, sticky="w", pady=2)
            self.widgets[field] = widget
            if field in TONE_HINTS:
                ttk.Label(box, text=TONE_HINTS[field], style="Hint.TLabel").grid(row=r, column=2, sticky="w",
                                                                                padx=(8, 0))
        return box

    def _sound(self, parent):
        ttk = self.ttk
        box = ttk.LabelFrame(parent, text="Sound and file", padding=(8, 4))
        self._label(box, "loudnorm", "Even loudness", 0)
        self._choice(box, "loudnorm", 0, 1, width=12)
        self.widgets["no_audio"] = ttk.Checkbutton(box, text="No sound", variable=self.vars["no_audio"])
        self.widgets["no_audio"].grid(row=0, column=2, sticky="w", padx=(12, 0))
        self._label(box, "codec", "Codec", 1)
        self._choice(box, "codec", 1, 1, width=12)
        self._label(box, "quality", "Quality", 1, column=2, padx=(12, 6))
        self._choice(box, "quality", 1, 3, width=14)
        return box

    def _actions(self, parent):
        ttk = self.ttk
        bar = ttk.Frame(parent)
        trial = ttk.LabelFrame(bar, text="Try the settings", padding=(8, 4))
        trial.pack(side="left")
        ttk.Label(trial, text="At").pack(side="left")
        ttk.Entry(trial, textvariable=self.vars["preview_at"], width=7).pack(side="left", padx=4)
        self.still_button = ttk.Button(trial, text="Compare frame", command=lambda: self.start("still"))
        self.still_button.pack(side="left", padx=(4, 0))
        self.preview_button = ttk.Button(trial, text="Preview clip", command=lambda: self.start("preview"))
        self.preview_button.pack(side="left", padx=(8, 4))
        ttk.Entry(trial, textvariable=self.vars["preview_seconds"], width=4).pack(side="left")
        ttk.Label(trial, text="s long").pack(side="left", padx=(4, 0))
        run = ttk.LabelFrame(bar, text="Restore the whole video (or every video in the folder)", padding=(8, 4))
        run.pack(side="right")
        self.dry_button = ttk.Button(run, text="Show plan", command=lambda: self.start("dry-run"))
        self.dry_button.pack(side="left")
        self.start_button = ttk.Button(run, text="Start", command=lambda: self.start("run"))
        self.start_button.pack(side="left", padx=(6, 0))
        self.stop_button = ttk.Button(run, text="Stop", command=self.stop, state="disabled")
        self.stop_button.pack(side="left", padx=(6, 0))
        self.open_button = ttk.Button(run, text="Open result", command=self.open_result, state="disabled")
        self.open_button.pack(side="left", padx=(6, 0))
        self.redo_check = ttk.Checkbutton(run, text="Redo finished videos", variable=self.vars["redo"])
        self.redo_check.pack(side="left", padx=(10, 0))
        return bar

    def _progress(self, parent):
        ttk = self.ttk
        box = ttk.Frame(parent)
        box.columnconfigure(0, weight=1)
        self.status = ttk.Label(box, text="Ready.")
        self.status.grid(row=0, column=0, sticky="w")
        self.eta = ttk.Label(box, text="")
        self.eta.grid(row=0, column=1, sticky="e")
        self.bar = ttk.Progressbar(box, mode="determinate", maximum=1000)
        self.bar.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(2, 0))
        return box

    def _help(self, parent):
        """The Help tab: a list of topics on the left, the chosen topic on the right."""
        tk, ttk = self.tk, self.ttk
        tab = ttk.Frame(parent, padding=8)
        tab.columnconfigure(1, weight=1)
        tab.rowconfigure(0, weight=1)
        self.help_list = tk.Listbox(tab, width=24, activestyle="none", exportselection=False,
                                    font=("Segoe UI", 10), borderwidth=1, relief="solid", highlightthickness=0)
        for title, _ in TOPICS:
            self.help_list.insert("end", "  " + title)
        self.help_list.grid(row=0, column=0, sticky="ns", padx=(0, 8))
        self.help_list.bind("<<ListboxSelect>>", lambda _e: self.show_topic(self.help_list.curselection()[0])
                            if self.help_list.curselection() else None)
        self.help_text = tk.Text(tab, wrap="word", padx=16, pady=12, font=("Segoe UI", 10), cursor="arrow",
                                 borderwidth=1, relief="solid", highlightthickness=0, state="disabled")
        scroll = ttk.Scrollbar(tab, orient="vertical", command=self.help_text.yview)
        self.help_text.configure(yscrollcommand=scroll.set)
        self.help_text.grid(row=0, column=1, sticky="nsew")
        scroll.grid(row=0, column=2, sticky="ns")
        text = self.help_text
        text.tag_configure("h1", font=("Segoe UI", 16, "bold"), spacing3=10)
        text.tag_configure("h2", font=("Segoe UI", 11, "bold"), spacing1=12, spacing3=4)
        text.tag_configure("para", spacing3=8)
        text.tag_configure("bullet", lmargin1=8, lmargin2=26, spacing3=5)
        text.tag_configure("bold", font=("Segoe UI", 10, "bold"))
        text.tag_configure("italic", font=("Segoe UI", 10, "italic"))
        text.tag_configure("code", font=("Consolas", 10), foreground="#7a3e00")
        self.show_topic(0)
        return tab

    def show_topic(self, index: int) -> None:
        title, body = TOPICS[index]
        self.help_list.selection_clear(0, "end")
        self.help_list.selection_set(index)
        text = self.help_text
        text.configure(state="normal")
        text.delete("1.0", "end")
        for chunk, tags in help_runs(title, body):
            text.insert("end", chunk, tags)
        text.configure(state="disabled")
        text.yview_moveto(0)

    def show_help(self, topic: str | None = None) -> None:
        """Switch to the Help tab (F1), optionally at a topic by its title."""
        self.notebook.select(self.help_tab)
        if topic is not None:
            self.show_topic([title for title, _ in TOPICS].index(topic))

    def _log(self, parent):
        tk, ttk = self.tk, self.ttk
        box = ttk.Frame(parent)
        box.columnconfigure(0, weight=1)
        box.rowconfigure(0, weight=1)
        self.text = tk.Text(box, wrap="none", height=9, font=("Consolas", 9) if os.name == "nt" else "TkFixedFont",
                            state="disabled")
        ys = ttk.Scrollbar(box, orient="vertical", command=self.text.yview)
        xs = ttk.Scrollbar(box, orient="horizontal", command=self.text.xview)
        self.text.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        self.text.tag_configure("error", foreground="#c00000")
        self.text.tag_configure("warning", foreground="#b06000")
        self.text.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        return box

    # ------------------------------------------------------------------ fields

    def settings(self) -> Settings:
        """The fields as a Settings: drop-downs at the preset's value become PRESET, and
        Color & tone numbers that still match the preset are left out."""
        values = {name: var.get() for name, var in self.vars.items()}
        for field in CHOICES:
            if is_preset_label(values[field]):
                values[field] = PRESET
        values.update(changed_tone({f: values[f] for f in TONE_FIELDS}, self.tone_base))
        return Settings(**values)

    def effective(self, field: str) -> str:
        """A drop-down's value, or what the preset does when it is left at the preset."""
        value = getattr(self.settings(), field)
        return self.choices.get(field, "") if value == PRESET else value

    def changes(self) -> list[str]:
        """The fields that differ from the preset."""
        s = self.settings()
        changed = [f for f in CHOICES if getattr(s, f) != PRESET]
        changed += [f for f in TONE_FIELDS if getattr(s, f)]
        if s.no_audio:
            changed.append("no_audio")
        return changed

    def reset_all(self) -> None:
        """Every setting back to the preset's own value."""
        for field in CHOICES:
            self.vars[field].set(preset_label(self.choices.get(field)))
        self.vars["no_audio"].set(False)
        self.reset_tone()

    def ask_save_preset(self) -> None:
        """Ask for a name and description, then save the current settings as a preset."""
        tk, ttk = self.tk, self.ttk
        if self.job is not None:
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("Save as preset")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        box = ttk.Frame(dialog, padding=12)
        box.pack(fill="both", expand=True)
        base = self.vars["preset"].get()
        changed = self.changes()
        ttk.Label(box, text=f"Saves the '{base}' preset" + (" with your changes" if changed else "") +
                  " as a new preset.").grid(row=0, column=0, columnspan=2, sticky="w")
        name = tk.StringVar(value="" if base not in self.builtin_presets() else f"my-{base}")
        names = ", ".join(FIELD_NAMES[f] for f in changed)
        text = tk.StringVar(value=f"Based on {base}" + (f": {names}" if names else ""))
        ttk.Label(box, text="Name").grid(row=1, column=0, sticky="w", pady=(10, 0))
        entry = ttk.Entry(box, textvariable=name, width=40)
        entry.grid(row=1, column=1, sticky="ew", padx=(8, 0), pady=(10, 0))
        ttk.Label(box, text="Description").grid(row=2, column=0, sticky="w", pady=(6, 0))
        ttk.Entry(box, textvariable=text, width=60).grid(row=2, column=1, sticky="ew", padx=(8, 0), pady=(6, 0))
        ttk.Label(box, style="Hint.TLabel", text=f"Letters, numbers, - and _ ; saved in {user_preset_dir()}").grid(
            row=3, column=1, sticky="w", padx=(8, 0), pady=(2, 0))
        buttons = ttk.Frame(box)
        buttons.grid(row=4, column=0, columnspan=2, sticky="e", pady=(12, 0))

        def save() -> None:
            if self.save_preset_as(name.get(), text.get(), parent=dialog):
                dialog.destroy()

        ttk.Button(buttons, text="Save", command=save).pack(side="left")
        ttk.Button(buttons, text="Cancel", command=dialog.destroy).pack(side="left", padx=(6, 0))
        dialog.bind("<Return>", lambda _e: save())
        dialog.bind("<Escape>", lambda _e: dialog.destroy())
        entry.focus_set()
        dialog.grab_set()

    def builtin_presets(self) -> set[str]:
        return {path.stem for path in BUILTIN_PRESET_DIR.glob("*.yaml")}

    def save_preset_as(self, name: str, description: str, parent=None) -> bool:
        """Check the name, confirm replacing, and start the save. False keeps the dialog open."""
        from tkinter import messagebox

        parent = parent or self.root
        try:
            name = check_preset_name(name)
            args = save_preset_args(self.settings(), name, description)
        except ConfigError as exc:
            messagebox.showerror("vrestore", str(exc), parent=parent)
            return False
        own = user_preset_dir() / f"{name}.yaml"
        if own.exists():
            if not messagebox.askyesno("vrestore", f"You already have a preset called '{name}'. Replace it?",
                                       parent=parent):
                return False
            args.append("-y")
        elif name in self.builtin_presets():
            if not messagebox.askyesno("vrestore", f"'{name}' is a built-in preset. Your preset will be used "
                                       "instead of it from now on. Continue?", parent=parent):
                return False
        self.saving_preset = name
        self._launch("save-preset", args, None)
        return True

    def _preset_saved(self, name: str) -> None:
        """Show the new preset in the list and switch to it, with nothing changed."""
        self.presets = list_presets()
        self.descriptions = {n: str(load_yaml(path).get("description", "")) for n, path in self.presets.items()}
        self.preset_combo.configure(values=list(self.presets))
        self.vars["preset"].set(name)
        self.reset_all()

    def reset_tone(self) -> None:
        for field in TONE_FIELDS:
            self.vars[field].set(self.tone_base.get(field, ""))

    def choose_input(self) -> None:
        from tkinter import filedialog

        path = filedialog.askopenfilename(title="Choose a video", filetypes=VIDEO_TYPES)
        if path:
            self.vars["input"].set(str(Path(path)))

    def choose_folder(self) -> None:
        from tkinter import filedialog

        path = filedialog.askdirectory(title="Choose a folder of videos to restore", mustexist=True)
        if path:
            self.vars["input"].set(str(Path(path)))

    def is_folder(self) -> bool:
        source = self.vars["input"].get().strip()
        return bool(source) and Path(source).is_dir()

    def choose_output(self) -> None:
        from tkinter import filedialog

        if self.is_folder():
            current = Path(self.vars["output"].get() or default_output(self.vars["input"].get()))
            path = filedialog.askdirectory(title="Save the restored videos in",
                                           initialdir=str(current.parent if not current.exists() else current))
            if path:
                self.auto_output = False
                self.vars["output"].set(str(Path(path)))
            return
        current = Path(self.vars["output"].get() or default_output(self.vars["input"].get() or "video.mp4"))
        path = filedialog.asksaveasfilename(title="Save the restored video as", filetypes=OUTPUT_TYPES,
                                            defaultextension=".mp4", initialdir=str(current.parent),
                                            initialfile=current.name)
        if path:
            self.auto_output = False
            self.vars["output"].set(str(Path(path)))

    def _input_changed(self) -> None:
        source = self.vars["input"].get().strip()
        if source and self.auto_output:
            self.vars["output"].set(default_output(source))
        if self.is_folder():
            count = len(folder_videos(Path(source)))
            self.folder_text.configure(text=f"{count} video{'s' if count != 1 else ''} in the folder")
        else:
            self.folder_text.configure(text="")
        self._update_states()

    def _preset_changed(self) -> None:
        """Show the new preset's values. Settings you changed stay changed; Reset all clears them."""
        preset = self.vars["preset"].get()
        self.preset_text.configure(text=self.descriptions.get(preset, ""))
        config = load_preset_config(preset)
        old_tone = self.tone_base
        self.choices = preset_choices(config) if config else {}
        self.tone_base = tone_values(config) if config else {}
        for field in CHOICES:
            label = preset_label(self.choices.get(field))
            self.widgets[field].configure(values=[label, *CHOICES[field]])
            if is_preset_label(self.vars[field].get()):
                self.vars[field].set(label)
        for field in TONE_FIELDS:
            current = self.vars[field].get()
            if not changed_tone({field: current}, old_tone)[field]:
                self.vars[field].set(self.tone_base.get(field, ""))
        self._update_states()

    def _update_states(self) -> None:
        if not hasattr(self, "open_button"):
            return  # still building the window
        running = self.job is not None
        s = self.settings()
        off = {"upscale": not self.has_realesrgan,
               "upscale_model": self.effective("upscale") == "off" or not self.has_realesrgan,
               "speed_fix": self.effective("film_fps") == "off",
               "denoise_method": self.effective("denoise") == "off",
               "sharpen_method": self.effective("sharpen") == "off",
               "loudnorm": s.no_audio}
        for field, disabled in off.items():
            self.widgets[field].configure(state="disabled" if disabled else "readonly")
        changed = self.changes()
        for field, label in self.labels.items():
            label.configure(style="Changed.TLabel" if field in changed else "TLabel")
        if changed:
            names = ", ".join(FIELD_NAMES[f] for f in changed)
            self.changes_text.configure(text=f"Changed from the preset: {names}", style="Changed.TLabel")
        else:
            self.changes_text.configure(text="Using the preset as it is", style="Hint.TLabel")
        self.reset_button.configure(state="normal" if changed and not running else "disabled")
        self.save_preset_button.configure(state="disabled" if running else "normal")
        for button in (self.info_button, self.preview_button, self.still_button, self.start_button, self.dry_button):
            button.configure(state="disabled" if running else "normal")
        self.stop_button.configure(state="normal" if running else "disabled")
        folder = self.is_folder()
        self.redo_check.configure(state="normal" if folder and not running else "disabled")
        for button in (self.info_button, self.preview_button, self.still_button):
            button.configure(state="disabled" if running or folder else "normal")
        self.open_button.configure(state="normal" if self.last_output and self.last_output.exists() else "disabled")

    # ------------------------------------------------------------------ running

    def start(self, mode: str) -> None:
        from tkinter import messagebox

        if self.job is not None:
            return
        try:
            args, output = build_args(self.settings(), mode)
        except ConfigError as exc:
            messagebox.showerror("vrestore", str(exc), parent=self.root)
            return
        if mode == "still" and output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
            # Fit the picture on the screen: two frames side by side get wide after an upscale.
            args += ["--set", f"preview.max_width={max(640, self.root.winfo_screenwidth() - 80)}"]
            self.still_at = self.settings().preview_at.strip() or "0"
        if mode == "run" and output is not None and output.is_file():
            if not messagebox.askyesno("vrestore", f"{output.name} already exists. Replace it?", parent=self.root):
                return
        self._launch(mode, args, output)

    def _launch(self, mode: str, args: list[str], output: Path | None) -> None:
        self.clear()
        self.write(f"$ restore {' '.join(_quote(a) for a in args)}\n\n")
        self.job, self.job_mode, self.job_output = Job(args), mode, output
        self.batch_status = ""
        self.started = time.monotonic()
        self.status.configure(text="Starting…")
        self.eta.configure(text="")
        self.bar.configure(mode="indeterminate")
        self.bar.start(15)
        self._update_states()
        self.root.after(self.POLL_MS, self.poll)

    def poll(self) -> None:
        job = self.job
        if job is None:
            return
        try:
            while True:
                line = job.lines.get_nowait()
                if line is None:
                    self.finished(job)
                    return
                item = parse_line(line)
                if isinstance(item, Progress):
                    self.show_progress(item)
                else:
                    batch = BATCH_LINE.search(item)
                    if batch and item.startswith("INFO"):
                        self.batch_status = f"File {batch[1]} of {batch[2]}: {batch[3]}"
                        self.status.configure(text=self.batch_status)
                    self.write(item + "\n", _tag_for(item))
        except queue.Empty:
            pass
        self.root.after(self.POLL_MS, self.poll)

    def show_progress(self, p: Progress) -> None:
        self.status.configure(text=f"{self.batch_status}  —  {p.task}" if self.batch_status else p.task)
        fraction = p.fraction
        if fraction is None:
            if str(self.bar.cget("mode")) != "indeterminate":
                self.bar.configure(mode="indeterminate")
                self.bar.start(15)
            self.eta.configure(text=format_seconds(p.elapsed))
            return
        if str(self.bar.cget("mode")) != "determinate":
            self.bar.stop()
            self.bar.configure(mode="determinate")
        self.bar.configure(value=fraction * 1000)
        eta = p.eta
        self.eta.configure(text=f"{fraction:.0%}" + (f"  ·  {format_seconds(eta)} left" if eta else ""))

    def finished(self, job: Job) -> None:
        self.job = None
        self.bar.stop()
        self.bar.configure(mode="determinate", value=0)
        took = format_seconds(time.monotonic() - self.started)
        if job.stopped:
            self._remove_partial()
            self.status.configure(text="Stopped.")
            note = ""
            if self.job_mode == "run":
                note = (" Start again to continue: finished videos are skipped." if self.job_output and
                        self.job_output.is_dir() else " Run it again to continue: finished upscale chunks are kept.")
            self.write(f"\nStopped.{note}\n", "warning")
        elif job.returncode == 0:
            self.bar.configure(value=1000)
            self.status.configure(text={"run": "Done", "preview": "Preview ready", "still": "Frame ready",
                                        "dry-run": "Plan shown", "info": "Info shown",
                                        "save-preset": "Preset saved"}[self.job_mode] + f" ({took}).")
            if self.job_mode == "save-preset":
                self._preset_saved(self.saving_preset)
            if self.job_output is not None and self.job_output.exists():
                if self.job_mode == "still":
                    self.show_still(self.job_output)
                else:
                    self.last_output = self.job_output
                if self.job_mode == "preview":
                    open_file(self.job_output)
        else:
            self.status.configure(text="Failed: see the messages below.")
        self.eta.configure(text="")
        self._update_states()

    def show_still(self, image: Path) -> None:
        """Show a Compare frame result in its own window (reused for the next one)."""
        tk, ttk = self.tk, self.ttk
        title = f"Original | Restored at {self.still_at}  —  preset {self.settings().preset}"
        viewer = self.viewer
        if viewer is None or not viewer.winfo_exists():
            viewer = self.viewer = tk.Toplevel(self.root)
            self.viewer_image = ttk.Label(viewer)
            self.viewer_image.pack(padx=6, pady=6)
            bar = ttk.Frame(viewer)
            bar.pack(fill="x", padx=6, pady=(0, 6))
            self.viewer_note = ttk.Label(bar, foreground="gray")
            self.viewer_note.pack(side="left")
            ttk.Button(bar, text="Save as…", command=self.save_still).pack(side="right")
        self.photo = tk.PhotoImage(file=str(image))  # keep a reference, or Tk drops the picture
        self.viewer_image.configure(image=self.photo)
        self.viewer_note.configure(text="Change settings and press Compare frame again to update this view.")
        self.still_image = image
        viewer.title(title)
        viewer.deiconify()
        viewer.lift()

    def save_still(self) -> None:
        from tkinter import filedialog

        image = self.still_image
        if image is None or not image.exists():
            return
        source = Path(self.vars["input"].get().strip())
        target = filedialog.asksaveasfilename(
            parent=self.viewer, title="Save comparison image", defaultextension=".png",
            initialdir=str(source.parent) if source.parent.is_dir() else None, initialfile=image.name,
            filetypes=[("PNG image", "*.png")],
        )
        if target:
            shutil.copyfile(image, target)
            self.write(f"Saved {target}\n")

    def _remove_partial(self) -> None:
        if self.job_output is None:
            return
        # A folder run: the video that was being written when it stopped.
        partials = (self.job_output.glob("*.partial.*") if self.job_output.is_dir()
                    else [partial_path(self.job_output)])
        for partial in partials:
            try:
                partial.unlink(missing_ok=True)
            except OSError:
                pass

    def stop(self) -> None:
        if self.job is not None:
            self.status.configure(text="Stopping…")
            self.job.stop()

    def open_result(self) -> None:
        if self.last_output and self.last_output.exists():
            open_file(self.last_output)

    def close(self) -> None:
        from tkinter import messagebox

        if self.job is not None:
            if not messagebox.askyesno("vrestore", "A run is still going. Stop it and close?", parent=self.root):
                return
            self.job.stop()
            self._remove_partial()
        self.root.destroy()

    # ------------------------------------------------------------------ log

    def clear(self) -> None:
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")

    def write(self, text: str, tag: str | None = None) -> None:
        at_end = self.text.yview()[1] >= 0.999
        self.text.configure(state="normal")
        self.text.insert("end", text, (tag,) if tag else ())
        self.text.configure(state="disabled")
        if at_end:
            self.text.see("end")


def _tag_for(line: str) -> str | None:
    if line.startswith(("ERROR", "Error:", "CRITICAL", "Traceback")):
        return "error"
    if line.startswith("WARNING"):
        return "warning"
    return None


def _quote(arg: str) -> str:
    return f'"{arg}"' if (" " in arg or not arg) else arg


def main(argv: list[str] | None = None) -> None:
    import tkinter as tk

    root = tk.Tk()
    app = App(root)
    args = sys.argv[1:] if argv is None else argv
    if args:  # e.g. a video dropped on the launcher
        app.vars["input"].set(str(Path(args[0])))
    root.mainloop()


if __name__ == "__main__":
    main()
