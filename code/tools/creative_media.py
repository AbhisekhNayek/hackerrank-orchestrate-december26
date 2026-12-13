"""Read release media and extract original-time evidence in memory."""

import hashlib
import re
import shutil
import subprocess
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from providers.base import MediaPart

IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
VIDEO_TYPES = {".mp4", ".mov", ".webm"}
FRAME_TIME = re.compile(rb"\bn:\s*\d+\s+pts:\s*-?\d+\s+pts_time:([-\d.]+)")


class MediaUnavailable(ValueError):
    pass


@dataclass(frozen=True)
class Asset:
    path: Path
    digest: str
    mime: str


@dataclass(frozen=True)
class Sample:
    modality: str
    part: MediaPart
    timestamp_ms: int | None = None
    audio_window_ms: tuple[int, int] | None = None


def release_asset(dataset: Path, media_path: str) -> Asset:
    root = (dataset / "media").resolve()
    path = (dataset / media_path).resolve()
    suffix = path.suffix.lower()
    if not path.is_relative_to(root) or not path.is_file():
        raise MediaUnavailable("missing_or_outside_media_root")
    if suffix not in IMAGE_TYPES and suffix not in VIDEO_TYPES:
        raise MediaUnavailable("unsupported_media_type")
    with path.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    return Asset(path, digest, IMAGE_TYPES.get(suffix, "video"))


def ffmpeg_executable() -> str:
    if exe := shutil.which("ffmpeg"):
        return exe
    try:
        from imageio_ffmpeg import get_ffmpeg_exe
        return get_ffmpeg_exe()
    except (ImportError, RuntimeError):
        raise MediaUnavailable("ffmpeg_unavailable") from None


def _ffmpeg(args: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run([ffmpeg_executable(), "-hide_banner", "-nostdin", *args],
                              capture_output=True, timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise MediaUnavailable("ffmpeg_execution_failed") from None


def _seconds(ms: int) -> str:
    return f"{ms // 1000}.{ms % 1000:03d}"


def timestamp(ms: int) -> str:
    return f"{ms // 60000:02d}:{ms // 1000 % 60:02d}.{ms % 1000:03d}"


def video_duration(asset: Asset) -> int:
    result = _ffmpeg(["-i", str(asset.path)])
    meta = result.stderr.decode("utf-8", errors="replace")
    duration = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", meta)
    if not duration:
        raise MediaUnavailable("video_duration_unavailable")
    h, m, sec = duration.groups()
    return int((int(h) * 3600 + int(m) * 60 + Decimal(sec)) * 1000)


def image(asset: Asset, crop_top_pct: int | None = None) -> Sample:
    if crop_top_pct is None:
        if asset.path.stat().st_size > 5_000_000:
            raise MediaUnavailable("image_too_large_for_inline_analysis")
        return Sample("image", MediaPart("full image", asset.mime, asset.path.read_bytes()))
    if not 1 <= crop_top_pct <= 100:
        raise MediaUnavailable("invalid_crop")
    result = _ffmpeg(["-loglevel", "error", "-i", str(asset.path), "-vf",
                      f"crop=iw:floor(ih*{crop_top_pct}/100):0:0:exact=1", "-frames:v", "1",
                      "-threads", "1", "-c:v", "mjpeg", "-f", "image2pipe", "pipe:1"])
    if result.returncode or not result.stdout:
        raise MediaUnavailable("image_crop_failed")
    return Sample("image", MediaPart(f"top {crop_top_pct}% crop", "image/jpeg", result.stdout))


def frame(asset: Asset, target_ms: int, end_ms: int | None) -> Sample:
    # select preserves input timestamps. Reading showinfo after select gives the
    # timestamp of the actual returned frame for variable-frame-rate files.
    filters = f"select=gte(t\\,{_seconds(target_ms)}),showinfo,scale='min(960,iw)':-2"
    result = _ffmpeg(["-copyts", "-i", str(asset.path), "-map", "0:v:0", "-vf", filters,
                      "-frames:v", "1", "-threads", "1", "-c:v", "mjpeg", "-f", "image2pipe", "pipe:1"])
    match = FRAME_TIME.search(result.stderr)
    if result.returncode or not result.stdout or not match:
        raise MediaUnavailable("frame_unavailable")
    pts = int(Decimal(match[1].decode("ascii")) * 1000)
    if pts < target_ms or (end_ms is not None and pts >= end_ms):
        raise MediaUnavailable("no_frame_inside_window")
    return Sample("frame", MediaPart(f"frame at original {timestamp(pts)}", "image/jpeg", result.stdout), pts)


def transitions(asset: Asset, start_ms: int, end_ms: int) -> tuple[int, ...]:
    end_ms = min(end_ms, start_ms + 20000)
    expression = f"select=between(t\\,{_seconds(start_ms)}\\,{_seconds(end_ms)})*gt(scene\\,0.35),showinfo"
    result = _ffmpeg(["-copyts", "-i", str(asset.path), "-an", "-vf", expression, "-frames:v", "4",
                      "-f", "null", "-"])
    if result.returncode:
        raise MediaUnavailable("scene_transition_scan_failed")
    return tuple(int(Decimal(match.decode("ascii")) * 1000) for match in FRAME_TIME.findall(result.stderr))


def audio(asset: Asset, start_ms: int, end_ms: int) -> Sample:
    if not 0 <= start_ms < end_ms or end_ms - start_ms > 12000:
        raise MediaUnavailable("audio_window_unavailable")
    result = _ffmpeg(["-loglevel", "error", "-ss", _seconds(start_ms), "-i", str(asset.path),
                      "-t", _seconds(end_ms - start_ms), "-map", "0:a:0", "-vn", "-ac", "1", "-ar",
                      "16000", "-c:a", "pcm_s16le", "-f", "wav", "pipe:1"])
    if result.returncode or len(result.stdout) < 100:
        raise MediaUnavailable("audio_track_unavailable")
    # A WAV pipe emits streaming-size sentinels. Supply finite RIFF/data sizes
    # so downstream decoders can validate the in-memory sample.
    payload = bytearray(result.stdout)
    index = 12
    while index + 8 <= len(payload):
        size = int.from_bytes(payload[index + 4:index + 8], "little")
        if payload[index:index + 4] == b"data":
            pcm_bytes = len(payload) - index - 8
            payload[index + 4:index + 8] = pcm_bytes.to_bytes(4, "little")
            break
        index += 8 + size + size % 2
    else:
        raise MediaUnavailable("audio_decode_failed")
    payload[4:8] = (len(payload) - 8).to_bytes(4, "little")
    observed_end = min(end_ms, start_ms + pcm_bytes * 1000 // 32000)
    return Sample("audio", MediaPart(f"audio {timestamp(start_ms)} to {timestamp(observed_end)}",
                                    "audio/wav", bytes(payload)), audio_window_ms=(start_ms, observed_end))
