"""A small desktop window for vrestore (tkinter, no extra dependencies).

The window builds a `restore` command line from its fields and runs it in a
child process with --machine, which prints plain log lines and JSON progress
lines. Running the real CLI keeps the window and the command line identical in
behaviour, and Stop can end the whole process tree (FFmpeg, Real-ESRGAN) at once.
"""

from __future__ import annotations

import json
import os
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

from vrestore.cli import parse_time, preview_output
from vrestore.config import UpscaleModel
from vrestore.errors import ConfigError
from vrestore.pipeline import partial_path
from vrestore.presets import list_presets, load_yaml
from vrestore.progress import PROGRESS_PREFIX

PRESET = "(preset)"  # leave the preset's own value
VIDEO_TYPES = [("Video files", "*.avi *.mp4 *.mkv *.mov *.m4v *.mpg *.mpeg *.dv *.vob *.wmv *.ts *.m2ts"),
               ("All files", "*.*")]
OUTPUT_TYPES = [("MP4", "*.mp4"), ("Matroska", "*.mkv"), ("QuickTime", "*.mov")]


# --------------------------------------------------------------------------- command line (no Tk)


@dataclass
class Settings:
    """What the window's fields hold; every choice is a string as shown."""

    input: str = ""
    output: str = ""
    preset: str = "default"
    deinterlace: str = PRESET  # (preset) | auto | on | off
    film_fps: str = "off"  # off | 16 | 18 | 24
    speed_fix: str = "retime"  # retime | decimate
    stabilize: str = PRESET  # (preset) | on | off
    denoise: str = PRESET  # (preset) | off | light | medium | strong
    denoise_method: str = PRESET  # (preset) | hqdn3d | nlmeans
    color: str = PRESET  # (preset) | on | off
    sharpen: str = PRESET  # (preset) | off | light | medium | strong
    sharpen_method: str = PRESET  # (preset) | cas | unsharp
    clarity: str = PRESET  # (preset) | off | light | medium | strong
    interpolate: str = "off"  # off | double | 50 | 60
    upscale: str = "off"  # off | 2 | 3 | 4
    upscale_model: str = UpscaleModel.ANIMEVIDEO_V3.value
    loudnorm: str = PRESET  # (preset) | on | off
    no_audio: bool = False
    codec: str = PRESET  # (preset) | h264 | h265
    quality: str = PRESET  # (preset) | standard | best
    preview_at: str = "0:00"
    preview_seconds: str = "10"


def default_output(input_path: str) -> str:
    """tape.avi -> tape-restored.mp4 next to it."""
    path = Path(input_path)
    return str(path.with_name(f"{path.stem}-restored.mp4"))


def _on_off(value: str, flag: str) -> list[str]:
    if value == "on":
        return [f"--{flag}"]
    if value == "off":
        return [f"--no-{flag}"]
    return []


def option_args(s: Settings) -> list[str]:
    """The processing options (everything except input, output and the mode)."""
    args = ["--preset", s.preset]
    if s.deinterlace != PRESET:
        args += ["--deinterlace", s.deinterlace]
    if s.film_fps != "off":
        args += ["--film-fps", s.film_fps, "--speed-fix", s.speed_fix]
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
    if s.interpolate != "off":
        args += ["--interpolate", s.interpolate]
    if s.upscale != "off":
        args += ["--upscale", s.upscale, "--upscale-model", s.upscale_model]
    if s.no_audio:
        args.append("--no-audio")
    else:
        args += _on_off(s.loudnorm, "loudnorm")
    if s.codec != PRESET:
        args += ["--codec", s.codec]
    if s.quality != PRESET:
        args += ["--quality", s.quality]
    return args


def still_path(input_path: Path, at: float) -> Path:
    """Where Compare frame writes its image: a temporary folder, so trying settings leaves no files behind."""
    return Path(tempfile.gettempdir()) / "vrestore-stills" / preview_output(Path(input_path.name), at, "still", ".png").name


def build_args(s: Settings, mode: str) -> tuple[list[str], Path | None]:
    """CLI arguments for a mode (run | dry-run | preview | still | info) and the file it will write.

    Raises ConfigError with a message for the user when a field is missing or wrong.
    """
    if not s.input.strip():
        raise ConfigError("Choose a video file first.")
    source = Path(s.input.strip())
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


def python_executable() -> str:
    """python.exe rather than pythonw.exe (the GUI launcher), so pipes behave normally."""
    exe = Path(sys.executable)
    console = exe.with_name("python.exe" if os.name == "nt" else "python")
    return str(console) if exe.stem.lower() == "pythonw" and console.exists() else str(exe)


class Job:
    """`restore ... --machine` in a child process; lines arrive on a queue."""

    def __init__(self, args: list[str], command: list[str] | None = None):
        self.command = command or [python_executable(), "-m", "vrestore", *args, "--machine"]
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
        self.last_output: Path | None = None
        self.auto_output = True  # the output name follows the input until the user changes it
        self.presets = list_presets()
        self.descriptions = {name: str(load_yaml(path).get("description", "")) for name, path in self.presets.items()}

        root.title("vrestore")
        root.minsize(820, 640)
        self.vars: dict[str, tk.Variable] = {}
        defaults = Settings()
        for name, value in vars(defaults).items():
            self.vars[name] = tk.BooleanVar(value=value) if isinstance(value, bool) else tk.StringVar(value=value)

        main = ttk.Frame(root, padding=10)
        main.pack(fill="both", expand=True)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(4, weight=1)
        self._files(main).grid(row=0, column=0, sticky="ew")
        self._options(main).grid(row=1, column=0, sticky="ew", pady=(8, 0))
        self._actions(main).grid(row=2, column=0, sticky="ew", pady=(8, 0))
        self._progress(main).grid(row=3, column=0, sticky="ew", pady=(8, 0))
        self._log(main).grid(row=4, column=0, sticky="nsew", pady=(8, 0))

        self.vars["input"].trace_add("write", lambda *_: self._input_changed())
        self.vars["preset"].trace_add("write", lambda *_: self._preset_changed())
        self.vars["upscale"].trace_add("write", lambda *_: self._update_states())
        self.vars["film_fps"].trace_add("write", lambda *_: self._update_states())
        self.vars["no_audio"].trace_add("write", lambda *_: self._update_states())
        self._preset_changed()
        self._update_states()
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.write("Choose a video, a preset and any changes, then Compare frame, Preview a few seconds, or Start.\n")

    # ------------------------------------------------------------------ layout

    def _combo(self, parent, var: str, values: list[str], width: int = 12):
        return self.ttk.Combobox(parent, textvariable=self.vars[var], values=values, width=width, state="readonly")

    def _files(self, parent):
        ttk = self.ttk
        box = ttk.LabelFrame(parent, text="Files", padding=8)
        box.columnconfigure(1, weight=1)
        ttk.Label(box, text="Video").grid(row=0, column=0, sticky="w")
        ttk.Entry(box, textvariable=self.vars["input"]).grid(row=0, column=1, sticky="ew", padx=6)
        ttk.Button(box, text="Browse…", command=self.choose_input).grid(row=0, column=2)
        self.info_button = ttk.Button(box, text="Info", command=lambda: self.start("info"))
        self.info_button.grid(row=0, column=3, padx=(6, 0))
        ttk.Label(box, text="Save as").grid(row=1, column=0, sticky="w", pady=(6, 0))
        out = ttk.Entry(box, textvariable=self.vars["output"])
        out.grid(row=1, column=1, sticky="ew", padx=6, pady=(6, 0))
        out.bind("<Key>", lambda _e: setattr(self, "auto_output", False))
        ttk.Button(box, text="Browse…", command=self.choose_output).grid(row=1, column=2, pady=(6, 0))
        ttk.Label(box, text="Preset").grid(row=2, column=0, sticky="w", pady=(6, 0))
        self._combo(box, "preset", list(self.presets), width=14).grid(row=2, column=1, sticky="w", padx=6,
                                                                       pady=(6, 0))
        self.preset_text = ttk.Label(box, foreground="gray")
        self.preset_text.grid(row=3, column=1, columnspan=3, sticky="w", padx=6)
        return box

    def _options(self, parent):
        ttk = self.ttk
        box = ttk.LabelFrame(parent, text="Options  —  (preset) keeps the preset's setting", padding=8)
        rows = [
            [("Deinterlace", "deinterlace", [PRESET, "auto", "on", "off"]),
             ("Stabilize", "stabilize", [PRESET, "on", "off"]),
             ("Color", "color", [PRESET, "on", "off"])],
            [("Denoise", "denoise", [PRESET, "off", "light", "medium", "strong"]),
             ("Method", "denoise_method", [PRESET, "hqdn3d", "nlmeans"]),
             ("Interpolate", "interpolate", ["off", "double", "50", "60"])],
            [("Sharpen", "sharpen", [PRESET, "off", "light", "medium", "strong"]),
             ("Method", "sharpen_method", [PRESET, "cas", "unsharp"]),
             ("Clarity", "clarity", [PRESET, "off", "light", "medium", "strong"])],
            [("Film shot at (fps)", "film_fps", ["off", "16", "18", "24"]),
             ("Film transfer", "speed_fix", ["retime", "decimate"]),
             ("Loudness", "loudnorm", [PRESET, "on", "off"])],
            [("Upscale", "upscale", ["off", "2", "3", "4"]),
             ("Model", "upscale_model", [m.value for m in UpscaleModel]),
             ("Codec", "codec", [PRESET, "h264", "h265"])],
        ]
        self.widgets: dict[str, object] = {}
        for r, row in enumerate(rows):
            for c, (label, var, values) in enumerate(row):
                ttk.Label(box, text=label).grid(row=r, column=2 * c, sticky="w", padx=(0 if c == 0 else 14, 4), pady=2)
                width = 22 if var == "upscale_model" else 10
                widget = self._combo(box, var, values, width=width)
                widget.grid(row=r, column=2 * c + 1, sticky="w", pady=2)
                self.widgets[var] = widget
        ttk.Label(box, text="Quality").grid(row=4, column=0, sticky="w", pady=2)
        self._combo(box, "quality", [PRESET, "standard", "best"], width=10).grid(row=4, column=1, sticky="w")
        self.widgets["no_audio"] = ttk.Checkbutton(box, text="No audio", variable=self.vars["no_audio"])
        self.widgets["no_audio"].grid(row=4, column=2, columnspan=2, sticky="w", padx=(14, 0))
        return box

    def _actions(self, parent):
        ttk = self.ttk
        bar = ttk.Frame(parent)
        ttk.Label(bar, text="Preview from").pack(side="left")
        ttk.Entry(bar, textvariable=self.vars["preview_at"], width=8).pack(side="left", padx=4)
        ttk.Label(bar, text="for").pack(side="left")
        ttk.Entry(bar, textvariable=self.vars["preview_seconds"], width=4).pack(side="left", padx=4)
        ttk.Label(bar, text="s").pack(side="left")
        self.preview_button = ttk.Button(bar, text="Preview", command=lambda: self.start("preview"))
        self.preview_button.pack(side="left", padx=(6, 0))
        self.still_button = ttk.Button(bar, text="Compare frame", command=lambda: self.start("still"))
        self.still_button.pack(side="left", padx=(6, 0))
        self.open_button = ttk.Button(bar, text="Open result", command=self.open_result, state="disabled")
        self.open_button.pack(side="right")
        self.stop_button = ttk.Button(bar, text="Stop", command=self.stop, state="disabled")
        self.stop_button.pack(side="right", padx=6)
        self.start_button = ttk.Button(bar, text="Start", command=lambda: self.start("run"))
        self.start_button.pack(side="right")
        self.dry_button = ttk.Button(bar, text="Show plan", command=lambda: self.start("dry-run"))
        self.dry_button.pack(side="right", padx=6)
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

    def _log(self, parent):
        tk, ttk = self.tk, self.ttk
        box = ttk.Frame(parent)
        box.columnconfigure(0, weight=1)
        box.rowconfigure(0, weight=1)
        self.text = tk.Text(box, wrap="none", height=14, font=("Consolas", 9) if os.name == "nt" else "TkFixedFont",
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
        return Settings(**{name: var.get() for name, var in self.vars.items()})

    def choose_input(self) -> None:
        from tkinter import filedialog

        path = filedialog.askopenfilename(title="Choose a video", filetypes=VIDEO_TYPES)
        if path:
            self.vars["input"].set(str(Path(path)))

    def choose_output(self) -> None:
        from tkinter import filedialog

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

    def _preset_changed(self) -> None:
        self.preset_text.configure(text=self.descriptions.get(self.vars["preset"].get(), ""))

    def _update_states(self) -> None:
        running = self.job is not None
        s = self.settings()
        self.widgets["upscale_model"].configure(state="disabled" if s.upscale == "off" else "readonly")
        self.widgets["speed_fix"].configure(state="disabled" if s.film_fps == "off" else "readonly")
        self.widgets["loudnorm"].configure(state="disabled" if s.no_audio else "readonly")
        for button in (self.info_button, self.preview_button, self.still_button, self.start_button, self.dry_button):
            button.configure(state="disabled" if running else "normal")
        self.stop_button.configure(state="normal" if running else "disabled")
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
        if mode == "run" and output is not None and output.exists():
            if not messagebox.askyesno("vrestore", f"{output.name} already exists. Replace it?", parent=self.root):
                return
        self.clear()
        self.write(f"$ restore {' '.join(_quote(a) for a in args)}\n\n")
        self.job, self.job_mode, self.job_output = Job(args), mode, output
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
                    self.write(item + "\n", _tag_for(item))
        except queue.Empty:
            pass
        self.root.after(self.POLL_MS, self.poll)

    def show_progress(self, p: Progress) -> None:
        self.status.configure(text=p.task)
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
            note = " Run it again to continue: finished upscale chunks are kept." if self.job_mode == "run" else ""
            self.write(f"\nStopped.{note}\n", "warning")
        elif job.returncode == 0:
            self.bar.configure(value=1000)
            self.status.configure(text={"run": "Done", "preview": "Preview ready", "still": "Frame ready",
                                        "dry-run": "Plan shown", "info": "Info shown"}[self.job_mode] + f" ({took}).")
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
        if self.job_output is not None:
            try:
                partial_path(self.job_output).unlink(missing_ok=True)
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
