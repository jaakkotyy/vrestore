"""Final encoding settings (the pipeline's sink rather than a filter stage)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from vrestore.config import EncodeConfig, Quality, VideoCodec
from vrestore.errors import ConfigError
from vrestore.media import HD_MIN_HEIGHT, FieldOrder, StreamFormat

log = logging.getLogger("vrestore.encode")

SUPPORTED_CONTAINERS = {".mp4", ".m4v", ".mov", ".mkv"}
MP4_LIKE = {".mp4", ".m4v", ".mov"}


@dataclass(frozen=True)
class EncodeSettings:
    crf: int
    preset: str
    pix_fmt: str
    audio_bitrate: str


# Defaults per codec and quality level; any value set in the config wins.
# x265 CRF 20 looks roughly like x264 CRF 18 at a smaller size.
QUALITY_TABLE: dict[tuple[VideoCodec, Quality], EncodeSettings] = {
    (VideoCodec.H264, Quality.STANDARD): EncodeSettings(18, "veryfast", "yuv420p", "192k"),
    (VideoCodec.H264, Quality.BEST): EncodeSettings(16, "slower", "yuv420p", "256k"),
    (VideoCodec.H265, Quality.STANDARD): EncodeSettings(20, "veryfast", "yuv420p", "192k"),
    (VideoCodec.H265, Quality.BEST): EncodeSettings(18, "slow", "yuv420p10le", "256k"),
}

VIDEO_ENCODERS = {VideoCodec.H264: "libx264", VideoCodec.H265: "libx265"}
LOSSLESS_AUDIO = {"flac", "alac"}


def check_container(output: Path) -> None:
    if output.suffix.lower() not in SUPPORTED_CONTAINERS:
        raise ConfigError(
            f"Unsupported output type '{output.suffix or '(none)'}'. "
            f"Use one of: {', '.join(sorted(SUPPORTED_CONTAINERS))}"
        )


class Encoder:
    def __init__(self, config: EncodeConfig):
        self.config = config

    def settings(self) -> EncodeSettings:
        base = QUALITY_TABLE[(self.config.codec, self.config.quality)]
        return EncodeSettings(
            crf=self.config.crf if self.config.crf is not None else base.crf,
            preset=self.config.preset or base.preset,
            pix_fmt=self.config.pix_fmt or base.pix_fmt,
            audio_bitrate=self.config.audio_bitrate or base.audio_bitrate,
        )

    def required_encoders(self, has_audio: bool) -> set[str]:
        needed = {VIDEO_ENCODERS[self.config.codec]}
        if has_audio:
            needed.add(self.config.audio_codec)
        return needed

    def video_args(self, fmt: StreamFormat, output: Path) -> list[str]:
        s = self.settings()
        args = ["-c:v", VIDEO_ENCODERS[self.config.codec], "-preset", s.preset, "-crf", str(s.crf)]
        if self.config.tune:
            args += ["-tune", self.config.tune]
        args += ["-pix_fmt", s.pix_fmt]
        if fmt.color_matrix == "bt709" and fmt.height >= HD_MIN_HEIGHT:
            # Say so explicitly: some players guess BT.601 for untagged video.
            args += ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709"]
        if self.config.codec is VideoCodec.H265:
            args += ["-x265-params", "log-level=error"]
            if output.suffix.lower() in MP4_LIKE:
                args += ["-tag:v", "hvc1"]  # lets Apple devices play HEVC in MP4/MOV
        if fmt.interlaced:
            # Deinterlacing was turned off for interlaced footage: encode it as interlaced.
            if self.config.codec is VideoCodec.H264:
                order = "tt" if fmt.field_order is FieldOrder.TFF else "bb"
                args += ["-flags", "+ildct+ilme", "-field_order", order]
            else:
                log.warning("Encoding interlaced video as progressive H.265; consider enabling deinterlace.")
        return args

    def audio_args(self) -> list[str]:
        args = ["-c:a", self.config.audio_codec]
        if self.config.audio_codec not in LOSSLESS_AUDIO and not self.config.audio_codec.startswith("pcm_"):
            args += ["-b:a", self.settings().audio_bitrate]
        return args

    def output_args(self, fmt: StreamFormat, output: Path, has_audio: bool) -> list[str]:
        args = self.video_args(fmt, output)
        args += self.audio_args() if has_audio else ["-an"]
        if output.suffix.lower() in MP4_LIKE:
            args += ["-movflags", "+faststart"]
        return args

    def describe(self) -> str:
        s = self.settings()
        return f"{VIDEO_ENCODERS[self.config.codec]} CRF {s.crf}, preset {s.preset}, {s.pix_fmt}"
