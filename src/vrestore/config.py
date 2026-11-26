"""Pydantic models for the pipeline configuration.

The effective config is built in this order (later wins):
Pydantic defaults -> preset YAML -> user config file -> CLI flags -> --set overrides.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Strength(StrEnum):
    LIGHT = "light"
    MEDIUM = "medium"
    STRONG = "strong"


# --------------------------------------------------------------------------- analysis


class AnalysisConfig(_Model):
    """How the input is analyzed before processing."""

    idet_samples: int = Field(3, ge=1, le=20, description="Number of places in the file idet samples")
    idet_frames: int = Field(300, ge=50, description="Frames analyzed per sample")
    interlaced_threshold: float = Field(
        0.25, gt=0, lt=1, description="Share of combed frames (TFF+BFF) that counts as interlaced"
    )


# --------------------------------------------------------------------------- stages


class DeinterlaceMode(StrEnum):
    SEND_FIELD = "send_field"  # one frame per field: 50i -> 50p, 60i -> 60p
    SEND_FRAME = "send_frame"  # one frame per frame: 50i -> 25p, 60i -> 30p


class ParitySetting(StrEnum):
    AUTO = "auto"
    TFF = "tff"
    BFF = "bff"


class DeinterlaceConfig(_Model):
    enabled: bool = True
    force: bool = False  # deinterlace even when detection says the video is progressive
    mode: DeinterlaceMode = DeinterlaceMode.SEND_FIELD
    parity: ParitySetting = ParitySetting.AUTO  # auto = use the detected field order
    deint: Literal["all", "interlaced"] = "all"


class TimingMethod(StrEnum):
    RETIME = "retime"  # frame-by-frame scan: every video frame is one film frame
    DECIMATE = "decimate"  # real-time capture of a projector: drop the duplicated frames


class TimingConfig(_Model):
    """Film speed correction. Off by default: applying it to the wrong kind of
    transfer makes the video play too slow."""

    enabled: bool = False
    method: TimingMethod = TimingMethod.RETIME
    film_fps: float = Field(18.0, gt=0, le=60, description="Speed the film was shot at (16, 18, 24)")
    # Frame rate of the result: "source" = the file's original rate, "film" =
    # keep film_fps, or a number. Converted at the end of the pipeline, so
    # the expensive stages only process unique film frames.
    target_fps: Literal["source", "film"] | float = "source"
    # mpdecimate options for the decimate method (hi, lo, frac).
    decimate_params: dict[str, float | int] = Field(default_factory=dict)


class CropFill(StrEnum):
    NONE = "none"  # keep the cropped size (correct geometry, slightly different aspect)
    PAD = "pad"  # pad back to the original size with black
    SCALE = "scale"  # stretch back to the original size


class CropConfig(_Model):
    enabled: bool = False
    auto: bool = True  # find black borders with cropdetect
    # Extra pixels removed after auto-detection, e.g. VHS head-switching noise at the bottom.
    top: int = Field(0, ge=0)
    bottom: int = Field(0, ge=0)
    left: int = Field(0, ge=0)
    right: int = Field(0, ge=0)
    # Exact crop "W:H:X:Y". Replaces auto-detection and the edge values.
    box: str | None = Field(None, pattern=r"^\d+:\d+:\d+:\d+$")
    limit: int = Field(24, ge=0, le=255, description="cropdetect black threshold (8-bit)")
    samples: int = Field(5, ge=1, le=50)
    frames: int = Field(60, ge=5, description="Frames analyzed per sample")
    max_crop: float = Field(0.25, gt=0, lt=1, description="Ignore auto results removing more than this share")
    fill: CropFill = CropFill.NONE


class DeflickerConfig(_Model):
    enabled: bool = False
    size: int = Field(5, ge=2, le=129, description="Frames averaged")
    mode: Literal["am", "gm", "hm", "qm", "cm", "pm", "median"] = "am"


class StabilizeConfig(_Model):
    """Two-pass vid.stab: vidstabdetect measures motion, vidstabtransform smooths it."""

    enabled: bool = False
    # Pass 1 (detect)
    shakiness: int = Field(5, ge=1, le=10, description="How shaky the footage is; higher = faster motion")
    accuracy: int = Field(15, ge=1, le=15)
    stepsize: int = Field(6, ge=1, le=32)
    mincontrast: float = Field(0.25, ge=0, le=1)
    # Pass 2 (transform)
    smoothing: int = Field(10, ge=0, le=500, description="Frames on each side used to smooth the camera path")
    optzoom: Literal[0, 1, 2] = 1  # 0 = none, 1 = static zoom hiding borders, 2 = adaptive zoom
    zoom: float = Field(0, ge=-50, le=50, description="Extra zoom in percent")
    border: Literal["black", "keep"] = "black"  # keep = fill borders from previous frames
    interpol: Literal["no", "linear", "bilinear", "bicubic"] = "bicubic"
    tripod: bool = False  # lock to the first frame (camera on a tripod)
    sharpen: bool = True  # light unsharp mask after the transform, as vid.stab recommends


class ColorCast(StrEnum):
    NONE = "none"
    MAGENTA = "magenta"  # faded Ektachrome / many Kodak stocks
    RED = "red"
    GREEN = "green"
    BLUE = "blue"


class ColorConfig(_Model):
    enabled: bool = False
    # Manual black/white point (0-1 input level), e.g. black_point 0.06 for milky VHS blacks.
    black_point: float = Field(0.0, ge=0, le=0.5)
    white_point: float = Field(1.0, ge=0.5, le=1)
    # Known dye shift, corrected before auto levels. 0-1.
    cast: ColorCast = ColorCast.NONE
    cast_strength: float = Field(0.5, ge=0, le=1)
    # Auto levels (FFmpeg normalize): stretches the darkest/brightest parts to full range.
    auto_levels: bool = False
    levels_strength: float = Field(0.7, ge=0, le=1, description="Blend with the original; 1 = full stretch")
    # 0 = stretch R, G, B together (keeps color balance); 1 = each channel on its
    # own, which also neutralizes casts and restores faded film dyes.
    levels_independence: float = Field(0.0, ge=0, le=1)
    levels_smoothing: int = Field(50, ge=0, le=1000, description="Frames averaged, avoids pumping")
    # off, grayworld (automatic, per frame) or a color temperature in Kelvin to
    # tint towards: lower = warmer, 6500 = neutral, higher = cooler.
    white_balance: Literal["off", "grayworld"] | float = "off"
    brightness: float = Field(0.0, ge=-1, le=1)
    contrast: float = Field(1.0, ge=0, le=3)
    gamma: float = Field(1.0, ge=0.1, le=3)
    saturation: float = Field(1.0, ge=0, le=3)

    @field_validator("white_balance", mode="before")
    @classmethod
    def _yaml_off(cls, value: object) -> object:
        # YAML 1.1 reads an unquoted `off` as False.
        return "off" if value is False else value

    @field_validator("white_balance")
    @classmethod
    def _check_temperature(cls, value: str | float) -> str | float:
        if isinstance(value, float | int) and not 1000 <= value <= 40000:
            raise ValueError("a color temperature must be between 1000 and 40000 K")
        return value

    @field_validator("white_point")
    @classmethod
    def _check_points(cls, value: float, info) -> float:
        black = info.data.get("black_point", 0.0)
        if value <= black:
            raise ValueError("white_point must be above black_point")
        return value


class DenoiseMethod(StrEnum):
    HQDN3D = "hqdn3d"
    NLMEANS = "nlmeans"


class DenoiseDevice(StrEnum):
    AUTO = "auto"  # the GPU (Vulkan) when a quick test run works, else the CPU
    CPU = "cpu"
    VULKAN = "vulkan"  # the GPU, or an error


class DenoiseConfig(_Model):
    enabled: bool = False
    method: DenoiseMethod = DenoiseMethod.HQDN3D
    strength: Strength = Strength.MEDIUM
    # Where nlmeans runs: FFmpeg's nlmeans_vulkan is ~12x faster than the CPU
    # filter and denoises about as well. hqdn3d always runs on the CPU.
    device: DenoiseDevice = DenoiseDevice.AUTO
    gpu: int | None = Field(None, ge=0, description="Vulkan device index; None = FFmpeg's choice")
    # Raw filter options merged over the strength table, e.g. {"chroma_spatial": 8}
    params: dict[str, float | int] = Field(default_factory=dict)


class InterpolateMethod(StrEnum):
    MINTERPOLATE = "minterpolate"  # FFmpeg's motion-compensated interpolation (CPU)
    RIFE = "rife"  # rife-ncnn-vulkan: planned, see stages/interpolate.py


class InterpolateConfig(_Model):
    """Frame interpolation: makes new in-between frames instead of repeating them.

    When enabled it also takes over the speed fix's conversion to the target
    frame rate (film 18 fps -> 25/50 fps with real in-between frames).
    """

    enabled: bool = False
    # "double" = twice the rate the video would otherwise end with (25p -> 50p,
    # film 18 -> 25 -> 50), or an exact rate such as 50 or 59.94.
    fps: Literal["double"] | float = "double"
    method: InterpolateMethod = InterpolateMethod.MINTERPOLATE
    # motion = motion-compensated (sharp, can warp at fast motion); blend =
    # cross-fade between frames (fast, soft ghosting, never warps).
    mode: Literal["motion", "blend"] = "motion"
    # Scene-cut detection: at a cut, repeat a frame instead of morphing two
    # shots into each other. Higher = fewer cuts detected; 0 = off.
    scene_threshold: float = Field(10.0, ge=0, le=100)

    @field_validator("fps")
    @classmethod
    def _check_fps(cls, value: str | float) -> str | float:
        if isinstance(value, float | int) and not 1 <= value <= 240:
            raise ValueError("fps must be between 1 and 240, or 'double'")
        return value


class UpscaleModel(StrEnum):
    ANIMEVIDEO_V3 = "realesr-animevideov3"  # fast (about 15 fps for SD at 2x on an RX 7800 XT)
    X4PLUS = "realesrgan-x4plus"  # general photos/video, more detail, about 25x slower
    X4PLUS_ANIME = "realesrgan-x4plus-anime"


class UpscaleConfig(_Model):
    """Real-ESRGAN (ncnn-vulkan) upscaling, run in chunks with resume."""

    enabled: bool = False
    scale: Literal[2, 3, 4] = 2
    model: UpscaleModel = UpscaleModel.ANIMEVIDEO_V3
    chunk_frames: int = Field(500, ge=10, le=20000, description="Frames upscaled per chunk")
    tile: int = Field(0, ge=0, description="Tile size; 0 = automatic. Lower it if the GPU runs out of memory")
    gpu: int | None = Field(None, ge=0, description="GPU index; None = Real-ESRGAN's automatic choice")
    threads: str = Field("1:2:2", pattern=r"^\d+:\d+:\d+$", description="load:process:save threads")
    tta: bool = False  # test-time augmentation: slightly better, 8x slower
    # Stretch non-square SD pixels (e.g. 720x576 at 16:15) to square ones, so
    # the upscaled file shows the right shape in every player.
    square_pixels: bool = True
    # Quality of the per-chunk intermediates (x264 CRF; 0 = lossless). They are
    # re-encoded in the final pass, so this only needs to be visually lossless.
    intermediate_crf: int = Field(10, ge=0, le=30)

    @field_validator("tile")
    @classmethod
    def _check_tile(cls, value: int) -> int:
        if 0 < value < 32:
            raise ValueError("tile must be 0 (automatic) or at least 32")
        return value


class ClarityConfig(_Model):
    """Local contrast ("clarity"): a wide, gentle unsharp mask on the brightness.

    It makes shapes and outlines stand out, which reads as a punchier, more
    modern picture. It adds no detail. Runs at the final size, before sharpen.
    """

    enabled: bool = False
    strength: Strength = Strength.MEDIUM
    # Raw unsharp options merged over the table, e.g. {"luma_amount": 0.5}.
    params: dict[str, float | int] = Field(default_factory=dict)


class SharpenMethod(StrEnum):
    CAS = "cas"  # contrast-adaptive: sharpens edges more than flat (noisy) areas
    UNSHARP = "unsharp"  # classic unsharp mask: even sharpening, wider halo


class SharpenConfig(_Model):
    """Sharpening of the brightness (luma) only; sharpening tape chroma brings out color noise.

    Runs after interpolation and upscaling, at the final picture size.
    """

    enabled: bool = False
    method: SharpenMethod = SharpenMethod.CAS
    strength: Strength = Strength.MEDIUM
    # Raw filter options merged over the strength table, e.g. {"strength": 0.85}
    # for cas or {"luma_amount": 1.2} for unsharp.
    params: dict[str, float | int] = Field(default_factory=dict)


class AudioConfig(_Model):
    keep: bool = True
    sync: bool = True  # aresample=async=1 absorbs drift and gaps typical of tape captures
    # Cleanup, applied in this order before any tempo change and normalization.
    highpass: float | None = Field(None, ge=10, le=1000, description="Hz; removes rumble and hum")
    lowpass: float | None = Field(None, ge=1000, le=24000, description="Hz; removes hiss above the tape's range")
    denoise: Strength | None = None  # afftdn strength; None/off = no denoising
    # Two-pass EBU R128 loudness normalization (loudnorm, linear mode).
    loudness: bool = False
    target_lufs: float = Field(-16.0, ge=-70, le=-5, description="Integrated loudness target")
    true_peak: float = Field(-1.5, ge=-9, le=0, description="dBTP ceiling")
    lra: float = Field(11.0, ge=1, le=50, description="Loudness range target")

    @field_validator("denoise", mode="before")
    @classmethod
    def _off_means_none(cls, value: object) -> object:
        return None if value is False or value == "off" else value


class VideoCodec(StrEnum):
    H264 = "h264"
    H265 = "h265"


class Quality(StrEnum):
    STANDARD = "standard"
    BEST = "best"


X26X_PRESETS = (
    "ultrafast", "superfast", "veryfast", "faster", "fast",
    "medium", "slow", "slower", "veryslow", "placebo",
)


class EncodeConfig(_Model):
    codec: VideoCodec = VideoCodec.H264
    quality: Quality = Quality.STANDARD
    # Left unset, these come from the codec/quality table in stages/encode.py.
    crf: int | None = Field(None, ge=0, le=51)
    preset: str | None = None
    pix_fmt: str | None = None
    tune: str | None = None
    audio_codec: str = "aac"
    audio_bitrate: str | None = None

    @field_validator("preset")
    @classmethod
    def _check_preset(cls, value: str | None) -> str | None:
        if value is not None and value not in X26X_PRESETS:
            raise ValueError(f"must be one of: {', '.join(X26X_PRESETS)}")
        return value


class PreviewConfig(_Model):
    """--preview: a short clip, original and restored side by side."""

    seconds: float = Field(10.0, gt=0, le=600, description="Clip length unless --duration is given")
    labels: bool = True  # "Original" / "Restored" captions
    # Font for the captions. Unset = a common system font (Arial, Segoe UI,
    # DejaVu Sans); captions are left out if none is found.
    font: Path | None = None
    max_width: int = Field(3840, ge=640, description="Scale the side-by-side picture down to this width")


# --------------------------------------------------------------------------- tools


class ToolsConfig(_Model):
    """Paths to external programs. A path may be the executable or the folder holding it."""

    ffmpeg: Path | None = None
    ffprobe: Path | None = None
    realesrgan: Path | None = None


# --------------------------------------------------------------------------- root


class PipelineConfig(_Model):
    description: str = ""
    analysis: AnalysisConfig = Field(default_factory=AnalysisConfig)
    deinterlace: DeinterlaceConfig = Field(default_factory=DeinterlaceConfig)
    timing: TimingConfig = Field(default_factory=TimingConfig)
    crop: CropConfig = Field(default_factory=CropConfig)
    deflicker: DeflickerConfig = Field(default_factory=DeflickerConfig)
    stabilize: StabilizeConfig = Field(default_factory=StabilizeConfig)
    denoise: DenoiseConfig = Field(default_factory=DenoiseConfig)
    color: ColorConfig = Field(default_factory=ColorConfig)
    interpolate: InterpolateConfig = Field(default_factory=InterpolateConfig)
    upscale: UpscaleConfig = Field(default_factory=UpscaleConfig)
    clarity: ClarityConfig = Field(default_factory=ClarityConfig)
    sharpen: SharpenConfig = Field(default_factory=SharpenConfig)
    audio: AudioConfig = Field(default_factory=AudioConfig)
    encode: EncodeConfig = Field(default_factory=EncodeConfig)
    preview: PreviewConfig = Field(default_factory=PreviewConfig)
    tools: ToolsConfig = Field(default_factory=ToolsConfig)
