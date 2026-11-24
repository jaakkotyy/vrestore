"""Upscaling with Real-ESRGAN (ncnn-vulkan, runs on any Vulkan GPU incl. AMD).

The stage splits the pipeline: every FILTER stage before it runs in one FFmpeg
process that streams PNG frames into chunk folders (see chunks.py); each chunk
is upscaled by realesrgan-ncnn-vulkan and encoded to a high-quality
intermediate, then its PNGs are deleted. The final FFmpeg pass reads the
intermediates through a concat list, runs the remaining stages and encodes.

Per chunk the GPU work overlaps with the CPU work: the next chunk's frames are
extracted while the GPU upscales, and a finished chunk is encoded while the
GPU starts on the next one.

Resume: finished chunks are recorded in a manifest in the work directory. A
rerun with the same input and settings skips them (the frames before them are
decoded again, which is quick compared with upscaling, but not upscaled).

Color: frames are converted to RGB for Real-ESRGAN with the source's matrix
(BT.601 for SD) and back to YUV with the matrix that fits the new size, so SD
upscaled to HD is stored as BT.709, which players assume for HD.
"""

from __future__ import annotations

import logging
import os
import queue
import shutil
import subprocess
import threading
import time
from collections import deque
from fractions import Fraction
from pathlib import Path
from typing import IO, TYPE_CHECKING

from vrestore.chunks import FRAME_PATTERN, Manifest, frame_name, iter_png_frames, write_concat_list
from vrestore.config import EncodeConfig, UpscaleConfig, UpscaleModel
from vrestore.errors import CommandError, ToolNotFoundError, VRestoreError
from vrestore.ffmpeg.command import Command, FFmpegCommand, display_command
from vrestore.ffmpeg.filters import Filter, render_chain
from vrestore.media import FieldOrder, StreamFormat, matrix_for_height
from vrestore.stages.base import Stage, StageKind, VideoSource
from vrestore.stages.denoise import add_vulkan_device
from vrestore.stages.encode import Encoder
from vrestore.tools import RealEsrgan

if TYPE_CHECKING:
    from vrestore.context import Context

log = logging.getLogger("vrestore.upscale")

# Scales each model can do in one pass. Others run at 4x and are scaled down.
NATIVE_SCALES: dict[UpscaleModel, tuple[int, ...]] = {
    UpscaleModel.ANIMEVIDEO_V3: (2, 3, 4),
    UpscaleModel.X4PLUS: (4,),
    UpscaleModel.X4PLUS_ANIME: (4,),
}
# Speed for 720x576 frames on an RX 7800 XT (measured with the 20220424 build),
# for the plan's time estimate. A full VHS run with 2x upscaling measured 15.7
# fps end to end, so decoding and encoding hide behind the GPU work.
FRAMES_PER_SECOND_SD = {UpscaleModel.ANIMEVIDEO_V3: 15.5, UpscaleModel.X4PLUS: 0.64, UpscaleModel.X4PLUS_ANIME: 1.95}

PLACEHOLDER_ESRGAN = RealEsrgan(Path("realesrgan-ncnn-vulkan"), Path("models"))
TAIL_LINES = 15
# Part of the cache key: bump when a change makes earlier chunks unusable.
ENGINE_VERSION = 1
POLL_SECONDS = 0.5


def color_params(matrix: str, fps: Fraction) -> Filter:
    """Color properties for the intermediates' frames. Set on the frames (not as
    encoder options, which FFmpeg overrides with frame data): the PNG frames
    would otherwise pass on sRGB tags. SD primaries follow the TV system."""
    if matrix == "bt709":
        space = primaries = trc = "bt709"
    else:
        pal = round(float(fps)) in (25, 50)
        space = primaries = "bt470bg" if pal else "smpte170m"
        trc = "bt709" if pal else "smpte170m"  # the same curve
    return Filter("setparams", range="tv", colorspace=space, color_primaries=primaries, color_trc=trc)


def chunk_filters(out: StreamFormat) -> list[Filter]:
    """Upscaled RGB frames -> the intermediate's YUV frames (final size, square pixels, matrix)."""
    return [
        Filter("scale", w=out.width, h=out.height, flags="lanczos",
               out_color_matrix=out.color_matrix, out_range="tv"),
        Filter("format", out.pix_fmt),
        Filter("setsar", out.sar),
        color_params(out.color_matrix, out.fps),
    ]


def even(value: float) -> int:
    return max(2, int(round(value / 2)) * 2)


class UpscaleStage(Stage):
    name = "upscale"
    kind = StageKind.EXTERNAL
    config: UpscaleConfig

    def __init__(self, config: UpscaleConfig, encode: EncodeConfig | None = None):
        super().__init__(config)
        self.encode = encode or EncodeConfig()

    # ------------------------------------------------------------------ model

    @property
    def native_scale(self) -> int:
        scales = NATIVE_SCALES[self.config.model]
        return self.config.scale if self.config.scale in scales else max(scales)

    @property
    def model_file(self) -> str:
        """Base name of the .param/.bin files in the models folder."""
        if self.config.model is UpscaleModel.ANIMEVIDEO_V3:
            return f"{self.config.model.value}-x{self.native_scale}"
        return self.config.model.value

    def required_filters(self) -> set[str]:
        return {"scale", "format", "settb", "setpts", "fps"}

    # ------------------------------------------------------------------ format

    def output_format(self, ctx: Context, fmt: StreamFormat) -> StreamFormat:
        s = self.config.scale
        width, height, sar = fmt.width * s, fmt.height * s, fmt.sar
        if self.config.square_pixels and sar != 1:
            width, sar = width * sar, Fraction(1)
        height = even(height)
        return fmt.evolve(
            width=even(width),
            height=height,
            sar=sar,
            pix_fmt=self.intermediate_pix_fmt(),
            interlaced=False,
            field_order=FieldOrder.PROGRESSIVE,
            color_matrix=matrix_for_height(height),
        )

    def intermediate_pix_fmt(self) -> str:
        final = Encoder(self.encode).settings().pix_fmt
        return "yuv420p10le" if "10" in final else "yuv420p"

    # ------------------------------------------------------------------ job

    def external_job(
        self, ctx: Context, fmt: StreamFormat, source: VideoSource, filters: list[Filter]
    ) -> tuple[UpscaleJob, VideoSource]:
        if fmt.interlaced:
            ctx.log.warning(
                "Upscaling interlaced frames: the combing gets upscaled too. Turn deinterlacing on (--deinterlace on)."
            )
        esrgan = ctx.realesrgan or PLACEHOLDER_ESRGAN
        out = self.output_format(ctx, fmt)
        c = self.config
        key = ctx.cache_key(
            "upscale", ENGINE_VERSION, source.path, source.input_options,
            render_chain([*source.filters, *filters]), fmt.color_matrix, self.model_file, self.native_scale,
            c.tta, render_chain(chunk_filters(out)), c.intermediate_crf, c.chunk_frames,
        )
        folder = ctx.ensure_workdir() / f"upscale-{key}"
        job = UpscaleJob(self, esrgan, fmt, out, source, filters, folder, estimate_frames(ctx, fmt))
        rebuilt = VideoSource(
            path=job.concat_path,
            input_options=["-f", "concat", "-safe", "0"],
            # Chunk containers round timestamps; rebuild exact ones from frame numbers.
            filters=[Filter("settb", 1 / fmt.fps), Filter("setpts", "N"), Filter("fps", fmt.fps)],
            is_original=False,
        )
        return job, rebuilt

    def describe(self, ctx: Context, fmt: StreamFormat) -> str:
        c = self.config
        out = self.output_format(ctx, fmt)
        parts = [f"Real-ESRGAN {c.model.value} {c.scale}x"]
        if self.native_scale != c.scale:
            parts.append(f"(runs at {self.native_scale}x, then lanczos down)")
        if self.config.square_pixels and fmt.sar != 1:
            parts.append("square pixels")
        if out.color_matrix != fmt.color_matrix:
            parts.append(f"{fmt.color_matrix.upper()} -> {out.color_matrix.upper()}")
        parts.append(f"chunks of {c.chunk_frames}")
        frames = estimate_frames(ctx, fmt)
        if frames:
            pixels = fmt.width * fmt.height / (720 * 576)
            seconds = frames * pixels / FRAMES_PER_SECOND_SD[c.model] * (8 if c.tta else 1)
            parts.append(f"~{frames} frames, roughly {format_hours(seconds)} on a fast GPU")
        return ", ".join(parts)


def estimate_frames(ctx: Context, fmt: StreamFormat) -> int | None:
    duration = ctx.processed_duration
    if duration is None:
        return None
    return max(1, round(duration / float(fmt.speed) * float(fmt.fps)))


def format_hours(seconds: float) -> str:
    if seconds < 90:
        return f"{seconds:.0f} s"
    if seconds < 5400:
        return f"{seconds / 60:.0f} min"
    return f"{seconds / 3600:.1f} h"


# --------------------------------------------------------------------------- processes


class _Process:
    """A subprocess whose stderr is drained in the background (last lines kept)."""

    def __init__(self, args: list[str], description: str, stdout: int | None = subprocess.DEVNULL):
        self.args = args
        self.description = description
        self.tail: deque[str] = deque(maxlen=TAIL_LINES)
        ffmpeg_log = logging.getLogger("vrestore.ffmpeg")
        log.debug("$ %s", display_command(args))
        try:
            self.proc = subprocess.Popen(
                args, stdin=subprocess.DEVNULL, stdout=stdout, stderr=subprocess.PIPE
            )
        except FileNotFoundError as exc:
            raise ToolNotFoundError(f"Could not start {args[0]}: {exc}") from exc

        def drain(stream: IO[bytes]) -> None:
            for raw in stream:
                line = raw.decode("utf-8", "replace").rstrip()
                if line:
                    self.tail.append(line)
                    ffmpeg_log.debug("%s", line)

        self._reader = threading.Thread(target=drain, args=(self.proc.stderr,), daemon=True)
        self._reader.start()

    @property
    def stdout(self) -> IO[bytes]:
        assert self.proc.stdout is not None
        return self.proc.stdout

    def poll(self) -> int | None:
        return self.proc.poll()

    def wait(self) -> int:
        code = self.proc.wait()
        self._reader.join(timeout=5)
        return code

    def check(self) -> None:
        code = self.wait()
        if code != 0:
            raise CommandError(self.description, display_command(self.args), code, list(self.tail))

    def kill(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass


class _Stop(Exception):
    pass


# --------------------------------------------------------------------------- job


class UpscaleJob:
    def __init__(
        self,
        stage: UpscaleStage,
        esrgan: RealEsrgan,
        fmt_in: StreamFormat,
        fmt_out: StreamFormat,
        source: VideoSource,
        filters: list[Filter],
        folder: Path,
        estimated_frames: int | None,
    ):
        self.stage = stage
        self.config = stage.config
        self.esrgan = esrgan
        self.fmt_in = fmt_in
        self.fmt_out = fmt_out
        self.source = source
        self.filters = filters
        self.folder = folder
        self.estimated_frames = estimated_frames
        self.description = f"Upscale (Real-ESRGAN {self.config.model.value} {self.config.scale}x)"

    @property
    def concat_path(self) -> Path:
        return self.folder / "chunks.ffconcat"

    @property
    def manifest_path(self) -> Path:
        return self.folder / "manifest.json"

    def required_filters(self) -> set[str]:
        return {f.name for f in [*self.source.filters, *self.filters]} | {"scale", "format", "setsar", "setparams"}

    def required_encoders(self) -> set[str]:
        return {"png", "libx264"}

    # ------------------------------------------------------------------ commands

    def extract_command(self, ctx: Context) -> Command:
        """Decode, run the earlier stages, and stream RGB PNG frames to stdout."""
        cmd = FFmpegCommand(ctx.ffmpeg_path)
        cmd.global_options += ["-loglevel", "warning"]
        src = cmd.add_input(
            self.source.path, start=self.source.start, duration=self.source.duration,
            options=self.source.input_options,
        )
        chain = [
            *self.source.filters,
            *self.filters,
            Filter("scale", in_color_matrix=self.fmt_in.color_matrix),
            Filter("format", "rgb24"),
        ]
        cmd.add_chain([f"{src}:v:0"], chain, ["vframes"])
        add_vulkan_device(ctx, cmd)
        cmd.map("[vframes]")
        cmd.output_options("-an", "-sn", "-c:v", "png", "-compression_level", "1", "-f", "image2pipe")
        return cmd.build("-", description="Upscale: decode frames (vrestore splits them into chunks)")

    def esrgan_command(self, in_dir: Path, out_dir: Path) -> Command:
        c = self.config
        args = [
            str(self.esrgan.executable),
            "-i", str(in_dir),
            "-o", str(out_dir),
            "-n", self.stage.model_file,
            "-s", str(self.stage.native_scale),
            "-m", str(self.esrgan.models_dir),
            "-f", "png",
            "-t", str(c.tile),
            "-j", c.threads,
        ]
        if c.gpu is not None:
            args += ["-g", str(c.gpu)]
        if c.tta:
            args.append("-x")
        return Command(args, description="Upscale: Real-ESRGAN (per chunk)", progress=False)

    def encode_command(self, ctx: Context, frames_dir: Path, output: Path) -> Command:
        out = self.fmt_out
        cmd = FFmpegCommand(ctx.ffmpeg_path)
        cmd.global_options += ["-loglevel", "error"]
        src = cmd.add_input(
            frames_dir / FRAME_PATTERN, options=["-framerate", str(self.fmt_in.fps), "-start_number", "0"]
        )
        cmd.add_chain([f"{src}:v:0"], chunk_filters(out), ["vchunk"])
        cmd.map("[vchunk]")
        cmd.output_options(
            "-c:v", "libx264", "-preset", "veryfast", "-crf", str(self.config.intermediate_crf),
            "-an", "-f", "matroska",
        )
        return cmd.build(output, description="Upscale: encode chunk (per chunk)")

    def dry_run_commands(self, ctx: Context) -> list[Command]:
        in_dir, out_dir = self.folder / "in-00000", self.folder / "out-00000"
        return [
            self.extract_command(ctx),
            self.esrgan_command(in_dir, out_dir),
            self.encode_command(ctx, out_dir, self.folder / Manifest.chunk_name(0)),
        ]

    # ------------------------------------------------------------------ run

    def run(self, ctx: Context) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        c = self.config
        manifest = Manifest.load(self.manifest_path, self.folder.name, c.chunk_frames)
        manifest.verify(self.folder)
        self._remove_leftovers(manifest)
        if manifest.complete:
            ctx.log.info("Reusing %d upscaled frames from an earlier run", manifest.frames_done)
            self._write_concat(manifest)
            return
        if manifest.counts:
            ctx.log.info(
                "Resuming the upscale: %d chunk(s), %d frames already done", len(manifest.counts), manifest.frames_done
            )
        self._check_disk_space(ctx)

        with ctx.reporter.task(self.description, total=self.estimated_frames) as update:
            self._process(ctx, manifest, update)
        manifest.complete = True
        manifest.save(self.manifest_path)
        if manifest.frames_done == 0:
            raise VRestoreError("The upscale stage received no frames.")
        self._write_concat(manifest)

    def _process(self, ctx: Context, manifest: Manifest, update) -> None:
        stop = threading.Event()
        chunks: queue.Queue[tuple[int, Path, int] | BaseException | None] = queue.Queue(maxsize=1)
        extract = _Process(self.extract_command(ctx).args, "Upscale: decode frames", stdout=subprocess.PIPE)
        producer = threading.Thread(
            target=self._produce, args=(extract, manifest, chunks, stop), name="vrestore-frames", daemon=True
        )
        producer.start()
        running: list[_Process] = [extract]
        encoding: tuple[_Process, int, Path, int] | None = None
        upscaled = manifest.frames_done
        update(upscaled)
        try:
            while True:
                item = self._next(chunks, producer)
                if item is None:
                    break
                index, in_dir, count = item
                out_dir = self.folder / f"out-{index:05d}"
                self._upscale(index, in_dir, out_dir, count, running, lambda n: update(upscaled + n))
                upscaled += count
                update(upscaled)
                shutil.rmtree(in_dir, ignore_errors=True)
                if encoding:
                    self._finish_encode(manifest, *encoding)
                    running.remove(encoding[0])
                encoding = self._start_encode(ctx, index, out_dir, count)
                running.append(encoding[0])
            if encoding:
                self._finish_encode(manifest, *encoding)
                running.remove(encoding[0])
            extract.check()
        except Exception:
            # An error in a later chunk: keep the chunk that is still being
            # encoded (it is already upscaled), so a rerun does not redo it.
            stop.set()
            for proc in running:
                if not (encoding and proc is encoding[0]):
                    proc.kill()
            if encoding and encoding[0] in running:
                try:
                    self._finish_encode(manifest, *encoding)
                except Exception as exc:  # report the original error, not this one
                    log.debug("Could not finish encoding chunk %d: %s", encoding[1] + 1, exc)
                    encoding[0].kill()
            raise
        except BaseException:  # Ctrl+C: stop at once
            stop.set()
            for proc in running:
                proc.kill()
            raise
        finally:
            producer.join(timeout=10)

    def _next(self, chunks: queue.Queue, producer: threading.Thread):
        # A timeout keeps Ctrl+C working on Windows, where a blocking get() ignores it.
        while True:
            try:
                item = chunks.get(timeout=POLL_SECONDS)
            except queue.Empty:
                if not producer.is_alive():
                    raise VRestoreError("Frame extraction stopped unexpectedly.") from None
                continue
            if isinstance(item, BaseException):
                raise item
            return item

    def _produce(self, extract: _Process, manifest: Manifest, chunks: queue.Queue, stop: threading.Event) -> None:
        """Reader thread: split the PNG stream into chunk folders."""

        def put(item) -> None:
            while not stop.is_set():
                try:
                    chunks.put(item, timeout=POLL_SECONDS)
                    return
                except queue.Full:
                    continue
            raise _Stop

        try:
            skip = manifest.frames_done
            index = len(manifest.counts)
            in_dir: Path | None = None
            count = 0
            for number, data in enumerate(iter_png_frames(extract.stdout)):
                if stop.is_set():
                    return
                if number < skip:
                    continue  # already upscaled in an earlier run
                if in_dir is None:
                    in_dir = self.folder / f"in-{index:05d}"
                    shutil.rmtree(in_dir, ignore_errors=True)
                    in_dir.mkdir()
                (in_dir / frame_name(count)).write_bytes(data)
                count += 1
                if count == manifest.chunk_frames:
                    put((index, in_dir, count))
                    index, in_dir, count = index + 1, None, 0
            if in_dir is not None and count:
                put((index, in_dir, count))
            put(None)
        except _Stop:
            return
        except BaseException as exc:  # handed to the main thread
            try:
                put(exc)
            except _Stop:
                pass

    def _upscale(self, index: int, in_dir: Path, out_dir: Path, count: int, running: list[_Process], progress) -> None:
        shutil.rmtree(out_dir, ignore_errors=True)
        out_dir.mkdir()
        cmd = self.esrgan_command(in_dir, out_dir)
        proc = _Process(cmd.args, f"Real-ESRGAN, chunk {index + 1}")
        running.append(proc)
        try:
            while proc.poll() is None:
                time.sleep(POLL_SECONDS)
                progress(_count_png(out_dir))
            proc.check()
        finally:
            running.remove(proc)
        written = _count_png(out_dir)
        if written != count:
            raise VRestoreError(
                f"Real-ESRGAN wrote {written} of {count} frames for chunk {index + 1}.\n"
                "If the GPU ran out of memory, try a smaller tile size: --set upscale.tile=256\n"
                + "\n".join(proc.tail)
            )

    def _start_encode(self, ctx: Context, index: int, out_dir: Path, count: int) -> tuple[_Process, int, Path, int]:
        target = self.folder / (Manifest.chunk_name(index) + ".part")
        cmd = self.encode_command(ctx, out_dir, target)
        return _Process(cmd.args, f"Encode upscaled chunk {index + 1}"), index, out_dir, count

    def _finish_encode(self, manifest: Manifest, proc: _Process, index: int, out_dir: Path, count: int) -> None:
        proc.check()
        os.replace(self.folder / (Manifest.chunk_name(index) + ".part"), self.folder / Manifest.chunk_name(index))
        manifest.counts.append(count)
        manifest.save(self.manifest_path)
        shutil.rmtree(out_dir, ignore_errors=True)

    # ------------------------------------------------------------------ helpers

    def _write_concat(self, manifest: Manifest) -> None:
        write_concat_list(self.concat_path, [Manifest.chunk_name(i) for i in range(len(manifest.counts))])

    def _remove_leftovers(self, manifest: Manifest) -> None:
        """Frame folders and partial files of an interrupted run, and stale chunks."""
        keep = {Manifest.chunk_name(i) for i in range(len(manifest.counts))}
        for path in self.folder.iterdir():
            if path.is_dir() and path.name.startswith(("in-", "out-")):
                shutil.rmtree(path, ignore_errors=True)
            elif path.name.endswith(".part") or (path.name.startswith("chunk-") and path.name not in keep):
                path.unlink(missing_ok=True)

    def _check_disk_space(self, ctx: Context) -> None:
        # PNG frames on disk at once: about two input chunks and two upscaled
        # chunks (one being upscaled, one being encoded). ~1.5 bytes/pixel at
        # PNG level 1 for noisy video, a bit less for the smoother upscaled frames.
        c = self.config
        native = self.stage.native_scale
        pixels_in = self.fmt_in.width * self.fmt_in.height
        need = 2 * c.chunk_frames * pixels_in * (1.6 + 1.2 * native * native)
        try:
            free = shutil.disk_usage(self.folder).free
        except OSError:
            return
        if free < need:
            ctx.log.warning(
                "Low disk space for upscaling: about %.1f GB needed for temporary frames in %s, %.1f GB free. "
                "Lower upscale.chunk_frames or use --work-dir on a bigger drive.",
                need / 1e9, self.folder, free / 1e9,
            )


def _count_png(folder: Path) -> int:
    try:
        return sum(1 for entry in os.scandir(folder) if entry.name.endswith(".png"))
    except OSError:
        return 0
