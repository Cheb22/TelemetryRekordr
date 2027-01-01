"""FFprobe metadata extraction, GoPro chapter auto-stitching, and FFmpeg HW encoder probing."""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from app.logging_setup import log_ffmpeg_failure
from app.paths import get_ffmpeg_path, get_ffprobe_path

logger = logging.getLogger(__name__)

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".m4v", ".mts", ".m2ts"}

# GoPro Hero 6–13+: GX010123.MP4 (HEVC) or GH010123.MP4 (H.264)
_GOPRO_MODERN_RE = re.compile(r"^(G[XH])(\d{2})(\d{4})\.(mp4|mov)$", re.IGNORECASE)
# GoPro Hero 3–5 legacy: GOPR0123.MP4 (chapter 0) + GP010123.MP4 (chapter 1+)
_GOPRO_LEGACY_FIRST_RE = re.compile(r"^GOPR(\d{4})\.(mp4|mov)$", re.IGNORECASE)
_GOPRO_LEGACY_NEXT_RE = re.compile(r"^GP(\d{2})(\d{4})\.(mp4|mov)$", re.IGNORECASE)


def _subprocess_no_window_kwargs() -> dict:
    """Prevent console flash on Windows when spawning ffmpeg/ffprobe."""
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        return {"creationflags": creationflags}
    return {}


@dataclass
class MediaInfo:
    """Probed technical metadata for a video file."""

    path: str
    width: int
    height: int
    fps: float
    duration: float
    has_audio: bool
    video_codec: str
    audio_codec: Optional[str] = None
    creation_time: Optional[datetime] = None  # UTC
    rotation: int = 0
    file_size: int = 0
    bit_rate: int = 0  # bits per second

    @property
    def creation_timestamp(self) -> Optional[float]:
        if self.creation_time is None:
            return None
        dt = self.creation_time
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()

    @property
    def effective_bitrate_kbps(self) -> int:
        """Return measured or file-size-derived bitrate in kbps (0 if unknown)."""
        if self.bit_rate > 0:
            return max(100, int(round(self.bit_rate / 1000.0)))
        if self.file_size > 0 and self.duration > 0.1:
            return max(100, int(round((self.file_size * 8.0) / self.duration / 1000.0)))
        return 0

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
            "duration": self.duration,
            "has_audio": self.has_audio,
            "video_codec": self.video_codec,
            "audio_codec": self.audio_codec,
            "creation_time": self.creation_time.isoformat() if self.creation_time else None,
            "rotation": self.rotation,
            "file_size": self.file_size,
            "bit_rate": self.bit_rate,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "MediaInfo":
        ct_raw = data.get("creation_time")
        ct = parse_iso_datetime(ct_raw) if isinstance(ct_raw, str) else None
        return cls(
            path=str(data["path"]),
            width=int(data.get("width", 1920)),
            height=int(data.get("height", 1080)),
            fps=float(data.get("fps", 30.0)),
            duration=float(data.get("duration", 0.0)),
            has_audio=bool(data.get("has_audio", False)),
            video_codec=str(data.get("video_codec", "unknown")),
            audio_codec=data.get("audio_codec"),
            creation_time=ct,
            rotation=int(data.get("rotation", 0)),
            file_size=int(data.get("file_size", 0)),
            bit_rate=int(data.get("bit_rate", 0)),
        )


@dataclass
class GoProChapterGroup:
    """Grouped chapter sequence or standalone clip."""

    group_id: str
    display_name: str
    files: List[Path]
    is_chapter_group: bool = False


@dataclass(frozen=True)
class EncoderProfile:
    """Detected FFmpeg video encoder capability."""

    name: str
    label: str
    codec_family: str  # "h264" or "hevc"
    vendor: str  # "nvidia", "intel", "amd", "apple", "cpu"
    is_hardware: bool


# Ordered preference for encoder discovery and UI display (HEVC hardware prioritized by default)
KNOWN_ENCODERS: Tuple[EncoderProfile, ...] = (
    EncoderProfile("hevc_nvenc", "NVIDIA NVENC (HEVC)", "hevc", "nvidia", True),
    EncoderProfile("hevc_qsv", "Intel QuickSync (HEVC)", "hevc", "intel", True),
    EncoderProfile("hevc_amf", "AMD AMF (HEVC)", "hevc", "amd", True),
    EncoderProfile("hevc_videotoolbox", "Apple VideoToolbox (HEVC)", "hevc", "apple", True),
    EncoderProfile("h264_nvenc", "NVIDIA NVENC (H.264)", "h264", "nvidia", True),
    EncoderProfile("h264_qsv", "Intel QuickSync (H.264)", "h264", "intel", True),
    EncoderProfile("h264_amf", "AMD AMF (H.264)", "h264", "amd", True),
    EncoderProfile("h264_videotoolbox", "Apple VideoToolbox (H.264)", "h264", "apple", True),
    EncoderProfile("libx265", "Software CPU (libx265 / HEVC)", "hevc", "cpu", False),
    EncoderProfile("libx264", "Software CPU (libx264 / H.264)", "h264", "cpu", False),
)

_ENCODER_LOOKUP: Dict[str, EncoderProfile] = {enc.name: enc for enc in KNOWN_ENCODERS}


def preferred_hevc_encoder(encoders: Sequence[EncoderProfile]) -> Optional[str]:
    """Return the highest-priority detected HEVC encoder name (GPU first, then libx265)."""
    for enc in encoders:
        if enc.codec_family == "hevc" and enc.is_hardware:
            return enc.name
    for enc in encoders:
        if enc.codec_family == "hevc":
            return enc.name
    return None


def parse_fraction(raw: Optional[str], default: float = 30.0) -> float:
    """Parse FFprobe frame rate fractions such as '60000/1001' or '30/1'."""
    if not raw or raw in ("0/0", "N/A"):
        return default
    if "/" in raw:
        num_s, den_s = raw.split("/", 1)
        try:
            num = float(num_s)
            den = float(den_s)
            if den != 0.0 and num > 0.0:
                return num / den
        except ValueError:
            return default
        return default
    try:
        val = float(raw)
        return val if val > 0.0 else default
    except ValueError:
        return default


def parse_iso_datetime(raw: Optional[str]) -> Optional[datetime]:
    """Parse FFprobe creation_time tag into a UTC-aware datetime."""
    if not raw:
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"):
            try:
                dt = datetime.strptime(raw.strip().rstrip("Z"), fmt)
                break
            except ValueError:
                continue
        else:
            return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_ffprobe_json(payload: dict, path: str | Path) -> MediaInfo:
    """Convert raw ffprobe JSON payload into a MediaInfo object."""
    streams = payload.get("streams") or []
    fmt = payload.get("format") or {}

    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video_stream is None:
        raise ValueError(f"No video stream found in file: {path}")

    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    width = int(video_stream.get("width") or 0)
    height = int(video_stream.get("height") or 0)

    rotation = 0
    v_tags = video_stream.get("tags") or {}
    if "rotate" in v_tags:
        try:
            rotation = int(float(v_tags["rotate"])) % 360
        except (ValueError, TypeError):
            rotation = 0
    if rotation == 0:
        for side in video_stream.get("side_data_list") or []:
            if "rotation" in side:
                try:
                    rotation = int(float(side["rotation"])) % 360
                    break
                except (ValueError, TypeError):
                    pass

    if abs(rotation) in (90, 270):
        width, height = height, width

    fps = parse_fraction(video_stream.get("avg_frame_rate"), default=0.0)
    if fps <= 0.0:
        fps = parse_fraction(video_stream.get("r_frame_rate"), default=30.0)

    duration = 0.0
    for cand in (fmt.get("duration"), video_stream.get("duration")):
        if cand is not None:
            try:
                val = float(cand)
                if val > 0.0:
                    duration = val
                    break
            except (ValueError, TypeError):
                pass

    fmt_tags = fmt.get("tags") or {}
    creation_time = parse_iso_datetime(
        fmt_tags.get("creation_time") or v_tags.get("creation_time")
    )
    if creation_time is None:
        try:
            mtime = Path(path).stat().st_mtime
            creation_time = datetime.fromtimestamp(mtime, tz=timezone.utc)
        except OSError:
            creation_time = None

    file_size = 0
    if fmt.get("size") is not None:
        try:
            file_size = int(fmt["size"])
        except (ValueError, TypeError):
            file_size = 0
    if file_size == 0:
        try:
            file_size = Path(path).stat().st_size
        except OSError:
            file_size = 0

    bit_rate = 0
    for cand in (video_stream.get("bit_rate"), fmt.get("bit_rate")):
        if cand is not None:
            try:
                val = int(float(cand))
                if val > 0:
                    bit_rate = val
                    break
            except (ValueError, TypeError):
                pass
    if bit_rate == 0 and file_size > 0 and duration > 0.1:
        bit_rate = int((file_size * 8.0) / duration)

    return MediaInfo(
        path=str(path),
        width=width,
        height=height,
        fps=fps,
        duration=duration,
        has_audio=audio_stream is not None,
        video_codec=str(video_stream.get("codec_name") or "unknown"),
        audio_codec=str(audio_stream.get("codec_name")) if audio_stream else None,
        creation_time=creation_time,
        rotation=rotation,
        file_size=file_size,
        bit_rate=bit_rate,
    )


def probe_video(path: str | Path, ffprobe_bin: Optional[str] = None) -> MediaInfo:
    """Invoke ffprobe on a video file and return structured MediaInfo."""
    video_path = Path(path)
    if not video_path.is_file():
        raise FileNotFoundError(f"Video file not found: {video_path}")

    cmd = [
        ffprobe_bin or get_ffprobe_path(),
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(video_path),
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=False,
        **_subprocess_no_window_kwargs(),
    )
    if proc.returncode != 0:
        log_ffmpeg_failure(cmd, proc.returncode, proc.stderr, context="ffprobe failed")
        raise RuntimeError(f"ffprobe failed for '{video_path.name}': {proc.stderr.strip()}")

    payload = json.loads(proc.stdout)
    return parse_ffprobe_json(payload, video_path)


@dataclass
class AudioInfo:
    """Probed metadata for an imported audio/music file (MP3, WAV, M4A, etc.)."""

    path: str
    duration: float
    codec: str = "mp3"
    sample_rate: int = 44100
    channels: int = 2


def probe_audio(path: str | Path, ffprobe_bin: Optional[str] = None) -> AudioInfo:
    """Invoke ffprobe on an audio file (MP3, WAV, AAC, M4A, FLAC, OGG) and return AudioInfo."""
    audio_path = Path(path)
    if not audio_path.is_file():
        raise FileNotFoundError(f"Audio file not found: {audio_path}")

    cmd = [
        ffprobe_bin or get_ffprobe_path(),
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(audio_path),
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=False,
        **_subprocess_no_window_kwargs(),
    )
    if proc.returncode != 0:
        log_ffmpeg_failure(cmd, proc.returncode, proc.stderr, context="ffprobe audio failed")
        raise RuntimeError(f"ffprobe failed for '{audio_path.name}': {proc.stderr.strip()}")

    payload = json.loads(proc.stdout)
    streams = payload.get("streams") or []
    fmt = payload.get("format") or {}
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if audio_stream is None:
        raise ValueError(f"No audio stream found in file: {audio_path}")

    duration = 0.0
    for cand in (fmt.get("duration"), audio_stream.get("duration")):
        if cand is not None:
            try:
                val = float(cand)
                if val > 0.0:
                    duration = val
                    break
            except (ValueError, TypeError):
                pass

    return AudioInfo(
        path=str(audio_path),
        duration=duration,
        codec=str(audio_stream.get("codec_name") or audio_path.suffix.lstrip(".") or "audio"),
        sample_rate=int(audio_stream.get("sample_rate") or 44100),
        channels=int(audio_stream.get("channels") or 2),
    )


def collect_video_files(inputs: Sequence[str | Path], recursive: bool = False) -> List[Path]:
    """Expand files and directories into a sorted list of supported video file paths."""
    collected: List[Path] = []
    for raw in inputs:
        p = Path(raw)
        if p.is_dir():
            iterator = p.rglob("*") if recursive else p.iterdir()
            for child in sorted(iterator):
                if child.is_file() and child.suffix.lower() in VIDEO_EXTENSIONS:
                    collected.append(child)
        elif p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS:
            collected.append(p)
        elif not p.exists() and p.suffix.lower() in VIDEO_EXTENSIONS:
            # Allow grouping virtual/non-existent paths in unit tests or previews.
            collected.append(p)
    return collected


def _gopro_chapter_key(path: Path) -> Optional[Tuple[str, str, int]]:
    """Return (prefix, video_id, chapter_number) if filename matches GoPro chapter rules."""
    name = path.name
    m = _GOPRO_MODERN_RE.match(name)
    if m:
        prefix, chapter_str, vid_id, _ = m.groups()
        return (prefix.upper(), vid_id, int(chapter_str))

    m = _GOPRO_LEGACY_FIRST_RE.match(name)
    if m:
        (vid_id, _) = m.groups()
        return ("GOPR", vid_id, 0)

    m = _GOPRO_LEGACY_NEXT_RE.match(name)
    if m:
        chapter_str, vid_id, _ = m.groups()
        return ("GOPR", vid_id, int(chapter_str))

    return None


def group_gopro_chapters(paths: Sequence[str | Path]) -> List[GoProChapterGroup]:
    """Group matching GoPro chapter files (GX01xxxx/GH01xxxx/GOPRxxxx) in chapter order.

    Non-GoPro files remain individual groups in their original relative order.
    """
    path_objs = [Path(p) for p in paths]
    grouped_chapters: Dict[Tuple[str, str, str], List[Tuple[int, Path]]] = {}
    order_tokens: List[Tuple[str, object]] = []
    seen_groups: set[Tuple[str, str, str]] = set()

    for p in path_objs:
        key_info = _gopro_chapter_key(p)
        if key_info is None:
            order_tokens.append(("single", p))
            continue

        prefix, vid_id, chapter_num = key_info
        parent_key = str(p.parent)
        group_key = (parent_key, prefix, vid_id)
        if group_key not in seen_groups:
            seen_groups.add(group_key)
            order_tokens.append(("gopro", group_key))
            grouped_chapters[group_key] = []
        grouped_chapters[group_key].append((chapter_num, p))

    results: List[GoProChapterGroup] = []
    for kind, token in order_tokens:
        if kind == "single":
            p = token  # type: ignore[assignment]
            results.append(
                GoProChapterGroup(
                    group_id=p.stem,
                    display_name=p.name,
                    files=[p],
                    is_chapter_group=False,
                )
            )
        else:
            group_key = token  # type: ignore[assignment]
            _, prefix, vid_id = group_key
            items = sorted(grouped_chapters[group_key], key=lambda item: (item[0], item[1].name))
            ordered_files = [item[1] for item in items]
            is_multi = len(ordered_files) > 1
            display = (
                f"{prefix}xx{vid_id} ({len(ordered_files)} chapters)"
                if is_multi
                else ordered_files[0].name
            )
            results.append(
                GoProChapterGroup(
                    group_id=f"{prefix}_{vid_id}",
                    display_name=display,
                    files=ordered_files,
                    is_chapter_group=is_multi,
                )
            )

    return results


def parse_encoders_output(stdout_text: str) -> List[EncoderProfile]:
    """Parse `ffmpeg -hide_banner -encoders` output into supported EncoderProfiles."""
    found_names: set[str] = set()
    # Format: " V..... h264_nvenc           NVIDIA NVENC H.264 encoder ..."
    line_re = re.compile(r"^\s*V[A-Z\.]{5}\s+([A-Za-z0-9_]+)\s+")
    for line in stdout_text.splitlines():
        m = line_re.match(line)
        if m:
            enc_name = m.group(1)
            if enc_name in _ENCODER_LOOKUP:
                found_names.add(enc_name)

    return [enc for enc in KNOWN_ENCODERS if enc.name in found_names]


def probe_available_encoders(ffmpeg_bin: Optional[str] = None) -> List[EncoderProfile]:
    """Dynamically probe FFmpeg for available hardware and software video encoders."""
    cmd = [ffmpeg_bin or get_ffmpeg_path(), "-hide_banner", "-encoders"]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
            **_subprocess_no_window_kwargs(),
        )
        if proc.returncode == 0:
            detected = parse_encoders_output(proc.stdout)
            if detected:
                return detected
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Could not probe FFmpeg encoders: %s", exc)

    # Always provide libx264 fallback descriptor.
    return [_ENCODER_LOOKUP["libx264"]]


def probe_hwaccels(ffmpeg_bin: Optional[str] = None) -> List[str]:
    """Probe supported FFmpeg hardware decode acceleration methods."""
    cmd = [ffmpeg_bin or get_ffmpeg_path(), "-hide_banner", "-hwaccels"]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
            **_subprocess_no_window_kwargs(),
        )
        if proc.returncode != 0:
            return []
        accels: List[str] = []
        for line in proc.stdout.splitlines():
            stripped = line.strip()
            if not stripped or stripped.lower().startswith("hardware acceleration"):
                continue
            accels.append(stripped)
        return accels
    except (OSError, subprocess.SubprocessError):
        return []


def get_encoder_profile(name: str) -> EncoderProfile:
    """Return EncoderProfile metadata for a known encoder name."""
    if name in _ENCODER_LOOKUP:
        return _ENCODER_LOOKUP[name]
    return EncoderProfile(name=name, label=name, codec_family="h264", vendor="cpu", is_hardware=False)


def build_encoder_args(
    encoder_name: str,
    bitrate_kbps: int = 12000,
    maxrate_kbps: Optional[int] = None,
    quality_mode: str = "match_source",
) -> List[str]:
    """Return vendor-appropriate FFmpeg encoder flags for the chosen encoder.

    Never emits NVENC-only flags for AMD/Intel/Apple/CPU encoders.
    Supports `quality_mode` in ("match_source", "compact", "high") to keep file sizes predictable.
    """
    profile = get_encoder_profile(encoder_name)
    mode = (quality_mode or "match_source").strip().lower()
    if mode == "compact":
        cq_nv, gq_qsv, crf_264, crf_265, max_mult = 27, 27, 26, 28, 1.12
    elif mode == "high":
        cq_nv, gq_qsv, crf_264, crf_265, max_mult = 21, 21, 20, 22, 1.25
    else:
        # "match_source" / balanced default: crisp quality without bloating past source file size
        cq_nv, gq_qsv, crf_264, crf_265, max_mult = 24, 24, 23, 25, 1.15

    target_kbps = max(1000, int(bitrate_kbps))
    maxrate = max(target_kbps, maxrate_kbps or int(round(target_kbps * max_mult)))
    bufsize = maxrate * 2

    if profile.vendor == "nvidia":
        nv_preset = "p3" if mode == "compact" else ("p5" if mode == "high" else "p4")
        args = [
            "-c:v",
            profile.name,
            "-preset",
            nv_preset,
            "-rc",
            "vbr",
            "-cq",
            str(cq_nv),
            "-b:v",
            f"{target_kbps}k",
            "-maxrate",
            f"{maxrate}k",
            "-bufsize",
            f"{bufsize}k",
            "-pix_fmt",
            "nv12",
        ]
        if profile.codec_family == "hevc":
            args.extend(["-tag:v", "hvc1"])
        return args

    if profile.vendor == "intel":
        args = [
            "-c:v",
            profile.name,
            "-preset",
            "medium",
            "-global_quality",
            str(gq_qsv),
            "-b:v",
            f"{target_kbps}k",
            "-maxrate",
            f"{maxrate}k",
            "-bufsize",
            f"{bufsize}k",
            "-pix_fmt",
            "nv12",
        ]
        if profile.codec_family == "hevc":
            args.extend(["-tag:v", "hvc1"])
        return args

    if profile.vendor == "amd":
        args = [
            "-c:v",
            profile.name,
            "-quality",
            "balanced",
            "-rc",
            "vbr_peak",
            "-b:v",
            f"{target_kbps}k",
            "-maxrate",
            f"{maxrate}k",
            "-bufsize",
            f"{bufsize}k",
            "-pix_fmt",
            "yuv420p",
        ]
        if profile.codec_family == "hevc":
            args.extend(["-tag:v", "hvc1"])
        return args

    if profile.vendor == "apple":
        args = [
            "-c:v",
            profile.name,
            "-b:v",
            f"{target_kbps}k",
            "-maxrate",
            f"{maxrate}k",
            "-allow_sw",
            "1",
            "-pix_fmt",
            "yuv420p",
        ]
        if profile.codec_family == "hevc":
            args.extend(["-tag:v", "hvc1"])
        return args

    # Software CPU fallback: libx264 / libx265 (CRF constrained by maxrate)
    if profile.name == "libx265":
        return [
            "-c:v",
            "libx265",
            "-preset",
            "medium",
            "-crf",
            str(crf_265),
            "-maxrate",
            f"{maxrate}k",
            "-bufsize",
            f"{bufsize}k",
            "-pix_fmt",
            "yuv420p",
            "-tag:v",
            "hvc1",
        ]

    return [
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        str(crf_264),
        "-maxrate",
        f"{maxrate}k",
        "-bufsize",
        f"{bufsize}k",
        "-pix_fmt",
        "yuv420p",
    ]
