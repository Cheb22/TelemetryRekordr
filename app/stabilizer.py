"""Video stabilization supporting Gyroflow CLI (GoPro GPMF gyro + lens + horizon lock) and 2-pass FFmpeg vidstab."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import shutil
import struct
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from app.color_grader import escape_ffmpeg_filter_path
from app.logging_setup import log_ffmpeg_failure
from app.paths import (
    get_app_data_dir,
    get_default_gopro_hero_2024_lens_profile,
    get_ffmpeg_path,
    get_gyroflow_cache_dir,
    get_gyroflow_path,
)

logger = logging.getLogger(__name__)

_TIME_RE = re.compile(r"(?:out_time|time)=\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_OUT_TIME_US_RE = re.compile(r"out_time_(?:us|ms)=\s*(-?\d+)")
_GF_SYNC_RE = re.compile(r"Synchronization progress:\s*([0-9]+(?:\.[0-9]+)?)%")
_GF_RENDER_RE = re.compile(
    r"Rendering progress:\s*(\d+)/(\d+)\s+frames\s*\(([0-9]+(?:\.[0-9]+)?)%\)(?:\s+ETA\s+([0-9.]+s))?"
)


@dataclass(frozen=True)
class StabilizationPreset:
    """Named stabilization tuning profile (Gyroflow CLI or FFmpeg vidstab/deshake)."""

    id: str
    name: str
    description: str
    shakiness: int  # 1..10 (vidstabdetect)
    accuracy: int  # 1..15 (vidstabdetect)
    smoothing: int  # 5..60 frames (vidstabtransform)
    zoom: int  # 0..15 % static border zoom
    optzoom: int  # 0=fixed, 1=optimal static, 2=adaptive dynamic (HyperSmooth-like)
    sharpen: bool
    engine: str  # "gyroflow", "vidstab", or "deshake"
    gyroflow_smoothness: float = 0.25
    gyroflow_fov: float = 1.0
    gyroflow_zoom_mode: str = "dynamic"  # "dynamic", "static", "none"
    gyroflow_zoom_speed: float = 6.0  # seconds (5-7s recommended for smooth breathing dynamic crop)
    gyroflow_max_zoom: int = 120  # % (120% cap avoids aggressive 16:9 crop/upscaling on 4K)
    gyroflow_horizon_lock: str = "full"  # "full" (On), "banked" (Auto), "off" (Off)
    gyroflow_lens_profile_mode: str = "gopro_hero_2024_wide"  # "gopro_hero_2024_wide", "auto", "custom"
    gyroflow_4k_downscale_1440p: str = "auto"  # "auto" (>120% zoom on 4K -> 2560x1440), "always", "off"
    gyroflow_optical_fallback: bool = True


STABILIZATION_PRESETS: Dict[str, StabilizationPreset] = {
    "off": StabilizationPreset(
        id="off",
        name="Off",
        description="Original unstabilized footage",
        shakiness=5,
        accuracy=10,
        smoothing=10,
        zoom=0,
        optzoom=0,
        sharpen=False,
        engine="vidstab",
    ),
    "gyroflow_cycling": StabilizationPreset(
        id="gyroflow_cycling",
        name="Gyroflow HERO Mounted (0.25s)",
        description=(
            "GoPro HERO (2024) bike/car/walk mount default: GoPro Wide 16:9 lens, 0.25s smoothness, "
            "FOV 1.0, Dynamic zoom (6.0s speed, 120% cap), Horizon Lock On, ~50 Mbps H.265"
        ),
        shakiness=7,
        accuracy=15,
        smoothing=30,
        zoom=5,
        optzoom=2,
        sharpen=False,
        engine="gyroflow",
        gyroflow_smoothness=0.25,
        gyroflow_fov=1.0,
        gyroflow_zoom_mode="dynamic",
        gyroflow_zoom_speed=6.0,
        gyroflow_max_zoom=120,
        gyroflow_horizon_lock="full",
        gyroflow_lens_profile_mode="gopro_hero_2024_wide",
        gyroflow_4k_downscale_1440p="auto",
        gyroflow_optical_fallback=True,
    ),
    "gyroflow_trail": StabilizationPreset(
        id="gyroflow_trail",
        name="Gyroflow Trail / Action (0.15s)",
        description=(
            "GoPro HERO (2024) handheld, trail & banked lean default: GoPro Wide 16:9 lens, 0.15s smoothness "
            "(minimal 16:9 crop), FOV 1.0, Dynamic zoom (6.0s), Horizon Lock Off"
        ),
        shakiness=7,
        accuracy=15,
        smoothing=24,
        zoom=4,
        optzoom=2,
        sharpen=False,
        engine="gyroflow",
        gyroflow_smoothness=0.15,
        gyroflow_fov=1.0,
        gyroflow_zoom_mode="dynamic",
        gyroflow_zoom_speed=6.0,
        gyroflow_max_zoom=120,
        gyroflow_horizon_lock="off",
        gyroflow_lens_profile_mode="gopro_hero_2024_wide",
        gyroflow_4k_downscale_1440p="auto",
        gyroflow_optical_fallback=True,
    ),
    "gyroflow_horizon": StabilizationPreset(
        id="gyroflow_horizon",
        name="Gyroflow Banked Auto (0.20s)",
        description=(
            "GoPro HERO (2024) cycling cornering mode: GoPro Wide 16:9 lens, 0.20s smoothness, "
            "Dynamic zoom (6.0s), automatic banked-turn horizon leveling"
        ),
        shakiness=8,
        accuracy=15,
        smoothing=30,
        zoom=5,
        optzoom=2,
        sharpen=False,
        engine="gyroflow",
        gyroflow_smoothness=0.20,
        gyroflow_fov=1.0,
        gyroflow_zoom_mode="dynamic",
        gyroflow_zoom_speed=6.0,
        gyroflow_max_zoom=120,
        gyroflow_horizon_lock="banked",
        gyroflow_lens_profile_mode="gopro_hero_2024_wide",
        gyroflow_4k_downscale_1440p="auto",
        gyroflow_optical_fallback=True,
    ),
    "cycling_road": StabilizationPreset(
        id="cycling_road",
        name="Cycling Road (Smooth 30)",
        description="FFmpeg 2-pass vidstab for road cycling: shakiness=7, Gaussian smoothing=30, adaptive zoom=5%",
        shakiness=7,
        accuracy=15,
        smoothing=30,
        zoom=5,
        optzoom=2,
        sharpen=True,
        engine="vidstab",
    ),
    "gentle": StabilizationPreset(
        id="gentle",
        name="Gentle (Max FOV)",
        description="Smooths light road buzz while keeping maximum wide-angle field of view",
        shakiness=5,
        accuracy=12,
        smoothing=15,
        zoom=0,
        optzoom=1,
        sharpen=False,
        engine="vidstab",
    ),
    "hypersmooth": StabilizationPreset(
        id="hypersmooth",
        name="HyperSmooth Standard",
        description="FFmpeg adaptive 2-pass stabilization with dynamic zoom & crispness",
        shakiness=8,
        accuracy=12,
        smoothing=24,
        zoom=5,
        optzoom=2,
        sharpen=True,
        engine="vidstab",
    ),
    "boost": StabilizationPreset(
        id="boost",
        name="Gravel / MTB Boost",
        description="Heavy stabilization for rough tarmac, gravel, cobbles, or shaky handlebar mounts",
        shakiness=10,
        accuracy=15,
        smoothing=36,
        zoom=8,
        optzoom=2,
        sharpen=True,
        engine="vidstab",
    ),
    "deshake_fast": StabilizationPreset(
        id="deshake_fast",
        name="Fast 1-Pass Deshake",
        description="Single-pass stabilization (no pre-analysis wait, lighter smoothing)",
        shakiness=6,
        accuracy=10,
        smoothing=15,
        zoom=4,
        optzoom=1,
        sharpen=False,
        engine="deshake",
    ),
}


@dataclass
class StabilizationSettings:
    """Active video stabilization configuration (Gyroflow CLI or FFmpeg vidstab/deshake)."""

    enabled: bool = False
    preset: str = "off"
    shakiness: int = 8
    accuracy: int = 12
    smoothing: int = 22
    zoom: int = 4
    optzoom: int = 2
    sharpen: bool = True
    engine: str = "vidstab"  # "gyroflow", "vidstab" (2-pass), or "deshake" (1-pass)
    use_hevc_hwaccel: bool = True  # Use -hwaccel auto for fast HEVC/4K analysis & GPU decode
    # Gyroflow CLI options (GoPro HERO 2024 tuned defaults)
    gyroflow_smoothness: float = 0.25  # 0.05..1.0 (0.15s trail/handheld, 0.25s mounted glides)
    gyroflow_fov: float = 1.0  # Keep FOV at 1.0 for 16:9 GoPro HERO clips
    gyroflow_zoom_mode: str = "dynamic"  # "dynamic", "static", "none"
    gyroflow_zoom_speed: float = 6.0  # 1.0..10.0s (5-7s recommended breathing crop)
    gyroflow_max_zoom: int = 120  # 105..180 % (>120% on 4K auto-scales to 2560x1440)
    gyroflow_horizon_lock: str = "full"  # "full" (On), "banked" (Auto), "off" (Off)
    gyroflow_lens_profile_mode: str = "gopro_hero_2024_wide"  # "gopro_hero_2024_wide", "auto", "custom"
    gyroflow_lens_profile_path: Optional[str] = None
    gyroflow_4k_downscale_1440p: str = "auto"  # "auto", "always", "off"
    gyroflow_optical_fallback: bool = True  # --optical-correction 50 (works even without gyro!)
    gyroflow_preset_path: Optional[str] = None
    gyroflow_custom_bin: Optional[str] = None

    def apply_preset(self, preset_id: str) -> None:
        p = STABILIZATION_PRESETS.get(preset_id)
        if p is None:
            raise ValueError(f"Unknown stabilization preset: {preset_id}")
        self.preset = p.id
        self.enabled = p.id != "off"
        self.shakiness = p.shakiness
        self.accuracy = p.accuracy
        self.smoothing = p.smoothing
        self.zoom = p.zoom
        self.optzoom = p.optzoom
        self.sharpen = p.sharpen
        self.engine = p.engine
        self.gyroflow_smoothness = p.gyroflow_smoothness
        self.gyroflow_fov = p.gyroflow_fov
        self.gyroflow_zoom_mode = p.gyroflow_zoom_mode
        self.gyroflow_zoom_speed = p.gyroflow_zoom_speed
        self.gyroflow_max_zoom = p.gyroflow_max_zoom
        self.gyroflow_horizon_lock = p.gyroflow_horizon_lock
        self.gyroflow_lens_profile_mode = p.gyroflow_lens_profile_mode
        self.gyroflow_4k_downscale_1440p = p.gyroflow_4k_downscale_1440p
        self.gyroflow_optical_fallback = p.gyroflow_optical_fallback

    def to_dict(self) -> dict:
        return {
            "enabled": self.enabled,
            "preset": self.preset,
            "shakiness": self.shakiness,
            "accuracy": self.accuracy,
            "smoothing": self.smoothing,
            "zoom": self.zoom,
            "optzoom": self.optzoom,
            "sharpen": self.sharpen,
            "engine": self.engine,
            "use_hevc_hwaccel": self.use_hevc_hwaccel,
            "gyroflow_smoothness": round(float(self.gyroflow_smoothness), 3),
            "gyroflow_fov": round(float(self.gyroflow_fov), 3),
            "gyroflow_zoom_mode": self.gyroflow_zoom_mode,
            "gyroflow_zoom_speed": round(float(self.gyroflow_zoom_speed), 2),
            "gyroflow_max_zoom": int(self.gyroflow_max_zoom),
            "gyroflow_horizon_lock": self.gyroflow_horizon_lock,
            "gyroflow_lens_profile_mode": self.gyroflow_lens_profile_mode,
            "gyroflow_lens_profile_path": self.gyroflow_lens_profile_path,
            "gyroflow_4k_downscale_1440p": self.gyroflow_4k_downscale_1440p,
            "gyroflow_optical_fallback": bool(self.gyroflow_optical_fallback),
            "gyroflow_preset_path": self.gyroflow_preset_path,
            "gyroflow_custom_bin": self.gyroflow_custom_bin,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "StabilizationSettings":
        zoom_mode = str(data.get("gyroflow_zoom_mode", "dynamic"))
        if zoom_mode not in ("dynamic", "static", "none"):
            zoom_mode = "dynamic"
        hlock = str(data.get("gyroflow_horizon_lock", "full"))
        if hlock not in ("off", "banked", "full"):
            hlock = "full"
        lens_mode = str(data.get("gyroflow_lens_profile_mode", "gopro_hero_2024_wide"))
        if lens_mode not in ("gopro_hero_2024_wide", "auto", "custom"):
            lens_mode = "gopro_hero_2024_wide"
        ds_mode = str(data.get("gyroflow_4k_downscale_1440p", "auto"))
        if ds_mode not in ("auto", "always", "off"):
            ds_mode = "auto"
        return cls(
            enabled=bool(data.get("enabled", False)),
            preset=str(data.get("preset", "off")),
            shakiness=max(1, min(10, int(data.get("shakiness", 8)))),
            accuracy=max(1, min(15, int(data.get("accuracy", 12)))),
            smoothing=max(5, min(60, int(data.get("smoothing", 22)))),
            zoom=max(0, min(15, int(data.get("zoom", 4)))),
            optzoom=max(0, min(2, int(data.get("optzoom", 2)))),
            sharpen=bool(data.get("sharpen", True)),
            engine=str(data.get("engine", "vidstab")),
            use_hevc_hwaccel=bool(data.get("use_hevc_hwaccel", True)),
            gyroflow_smoothness=max(0.05, min(1.0, float(data.get("gyroflow_smoothness", 0.25)))),
            gyroflow_fov=max(0.5, min(2.0, float(data.get("gyroflow_fov", 1.0)))),
            gyroflow_zoom_mode=zoom_mode,
            gyroflow_zoom_speed=max(1.0, min(10.0, float(data.get("gyroflow_zoom_speed", 6.0)))),
            gyroflow_max_zoom=max(105, min(180, int(data.get("gyroflow_max_zoom", 120)))),
            gyroflow_horizon_lock=hlock,
            gyroflow_lens_profile_mode=lens_mode,
            gyroflow_lens_profile_path=data.get("gyroflow_lens_profile_path") or None,
            gyroflow_4k_downscale_1440p=ds_mode,
            gyroflow_optical_fallback=bool(data.get("gyroflow_optical_fallback", True)),
            gyroflow_preset_path=data.get("gyroflow_preset_path") or None,
            gyroflow_custom_bin=data.get("gyroflow_custom_bin") or None,
        )


def _no_window_kwargs() -> dict:
    if os.name == "nt":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 0x00000001)
        si.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
        return {
            "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            "startupinfo": si,
        }
    return {}


def get_stabilize_cache_dir(app_data_dir: Optional[Path] = None) -> Path:
    path = get_app_data_dir(app_data_dir) / "cache" / "stabilize"
    path.mkdir(parents=True, exist_ok=True)
    return path


def parse_stabilization_filters(filters_stdout: str) -> Tuple[bool, bool]:
    """Return (has_vidstab, has_deshake) from `ffmpeg -hide_banner -filters` output."""
    has_detect = bool(re.search(r"\bvidstabdetect\b", filters_stdout))
    has_transform = bool(re.search(r"\bvidstabtransform\b", filters_stdout))
    has_deshake = bool(re.search(r"\bdeshake\b", filters_stdout))
    return (has_detect and has_transform, has_deshake)


def probe_stabilization_support(ffmpeg_bin: Optional[str] = None) -> Tuple[bool, bool]:
    """Dynamically check whether FFmpeg supports 2-pass vidstab and/or 1-pass deshake."""
    cmd = [ffmpeg_bin or get_ffmpeg_path(), "-hide_banner", "-filters"]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
            **_no_window_kwargs(),
        )
        if proc.returncode == 0:
            return parse_stabilization_filters(proc.stdout)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Could not probe FFmpeg stabilization filters: %s", exc)
    return (False, False)


def get_trf_cache_path(
    source_path: str | Path,
    in_point: float,
    out_point: float,
    settings: StabilizationSettings,
    cache_dir: Optional[Path] = None,
) -> Path:
    """Return deterministic cache path for a clip's vidstab motion analysis `.trf` file."""
    p = Path(source_path)
    try:
        st = p.stat()
        file_sig = f"{p.resolve()}|{st.st_mtime_ns}|{st.st_size}"
    except OSError:
        file_sig = str(source_path)
    key = (
        f"{file_sig}|in={in_point:.2f}|out={out_point:.2f}"
        f"|sh={settings.shakiness}|ac={settings.accuracy}"
    )
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    target_dir = cache_dir or get_stabilize_cache_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    return target_dir / f"stab_{digest}.trf"


def build_vidstab_detect_command(
    source_path: str | Path,
    in_point: float,
    out_point: float,
    trf_path: Path,
    settings: StabilizationSettings,
    ffmpeg_bin: Optional[str] = None,
    use_hwaccel: Optional[bool] = None,
) -> List[str]:
    """Build Pass 1 `vidstabdetect` command line analyzing motion vectors into `trf_path`.

    Uses hardware HEVC/H.264 decoding (`-hwaccel auto`) by default so 4K GoPro HEVC
    clips analyze dramatically faster on GPU-equipped machines.
    """
    escaped_trf = escape_ffmpeg_filter_path(trf_path)
    dur = max(0.1, out_point - in_point)
    hwaccel_on = settings.use_hevc_hwaccel if use_hwaccel is None else bool(use_hwaccel)
    # Use -ss/-t before -i so Pass 1 matches the trimmed span quickly;
    # stepsize=6 + mincontrast=0.25 improves feature tracking on tarmac & cycling roads.
    vf = (
        f"vidstabdetect=shakiness={settings.shakiness}"
        f":accuracy={settings.accuracy}"
        f":stepsize=6"
        f":mincontrast=0.25"
        f":result='{escaped_trf}'"
    )
    cmd = [
        ffmpeg_bin or get_ffmpeg_path(),
        "-y",
        "-hide_banner",
        "-progress",
        "pipe:2",
        "-stats_period",
        "0.25",
    ]
    if hwaccel_on:
        cmd.extend(["-hwaccel", "auto"])
    cmd.extend(
        [
            "-ss",
            f"{max(0.0, in_point):.4f}",
            "-t",
            f"{dur:.4f}",
            "-i",
            str(source_path),
            "-an",
            "-vf",
            vf,
            "-f",
            "null",
            "-" if os.name != "nt" else "NUL",
        ]
    )
    return cmd


def build_stabilize_video_filter(
    settings: StabilizationSettings,
    trf_path: Optional[Path] = None,
) -> str:
    """Build the Pass 2 FFmpeg video filter chain (`vidstabtransform` or 1-pass `deshake`)."""
    if not settings.enabled:
        return ""

    parts: List[str] = []
    if settings.engine == "vidstab" and trf_path is not None:
        escaped = escape_ffmpeg_filter_path(trf_path)
        parts.append(
            f"vidstabtransform=input='{escaped}'"
            f":smoothing={settings.smoothing}"
            f":optalgo=gauss"
            f":zoom={settings.zoom}"
            f":optzoom={settings.optzoom}"
            f":interpol=bicubic"
        )
    else:
        # Built-in 1-pass deshake fallback (FFmpeg deshake requires rx/ry to be multiples of 16 in 16..64)
        rx = max(16, min(64, ((settings.shakiness * 6 + 8) // 16) * 16))
        ry = rx
        parts.append(f"deshake=rx={rx}:ry={ry}:edge=mirror")
        if settings.zoom > 0:
            z = 1.0 + (settings.zoom / 100.0)
            parts.append(f"crop=iw/{z:.3f}:ih/{z:.3f}")

    if settings.sharpen:
        parts.append("unsharp=5:5:0.75:3:3:0.35")

    return ",".join(parts)


@dataclass(frozen=True)
class ShakeReport:
    """Measured camera vibration/shakiness summary from a vidstab `.trf` file."""

    frames_analyzed: int
    mean_jitter_px: float
    peak_jitter_px: float
    severity: str  # "Low", "Moderate", "High", "Very High"
    recommended_preset: str
    recommended_shakiness: int
    recommended_smoothing: int
    recommended_zoom: int
    summary: str


_LM_RE = re.compile(r"\(LM\s+(-?\d+)\s+(-?\d+)\s+")
_BIN_TRF_HEADER_SIZE = struct.calcsize("<iiid")  # accuracy, shakiness, stepSize, contrastThreshold
_BIN_TRF_FRAME_STRUCT = struct.Struct("<ii")  # frameNum, localmotion count
_BIN_TRF_LM_SIZE = struct.calcsize("<hhhhhdd")  # vx, vy, fx, fy, fsize, contrast, match (26 bytes)
_BIN_TRF_XY_STRUCT = struct.Struct("<hh")


def _parse_trf_frame_vectors(raw: bytes) -> List[Tuple[float, float]]:
    """Extract per-frame median (dx, dy) motion vectors from binary (`TRF1`) or ASCII (`VID.STAB`) `.trf` data."""
    frame_vecs: List[Tuple[float, float]] = []
    if raw.startswith(b"TRF"):
        # Binary libvidstab serialization (default in FFmpeg / libvidstab 1.1.1+ on Windows):
        # "TRF<version_digits>" + <int32 accuracy, int32 shakiness, int32 stepSize, float64 contrast>
        # followed by frames: <int32 frameNum, int32 lm_count> + lm_count * <int16 vx, vy, fx, fy, fsize, f64 c, f64 m>
        offset = 3
        limit = min(len(raw), 6)
        while offset < limit and 48 <= raw[offset] <= 57:
            offset += 1
        offset += _BIN_TRF_HEADER_SIZE
        total_len = len(raw)
        while offset + _BIN_TRF_FRAME_STRUCT.size <= total_len:
            _frame_num, lm_count = _BIN_TRF_FRAME_STRUCT.unpack_from(raw, offset)
            offset += _BIN_TRF_FRAME_STRUCT.size
            if lm_count < 0 or lm_count > (1 << 20):
                break
            lm_bytes = lm_count * _BIN_TRF_LM_SIZE
            if offset + lm_bytes > total_len:
                break
            if lm_count > 0:
                dxs: List[int] = []
                dys: List[int] = []
                pos = offset
                for _ in range(lm_count):
                    dx, dy = _BIN_TRF_XY_STRUCT.unpack_from(raw, pos)
                    dxs.append(dx)
                    dys.append(dy)
                    pos += _BIN_TRF_LM_SIZE
                dxs.sort()
                dys.sort()
                mid = lm_count // 2
                frame_vecs.append((float(dxs[mid]), float(dys[mid])))
            offset += lm_bytes
        return frame_vecs

    # ASCII VID.STAB format
    text = raw.decode("utf-8", errors="ignore")
    for line in text.splitlines():
        if not line.startswith("Frame "):
            continue
        matches = _LM_RE.findall(line)
        if not matches:
            continue
        dxs = sorted(int(m[0]) for m in matches)
        dys = sorted(int(m[1]) for m in matches)
        mid = len(dxs) // 2
        frame_vecs.append((float(dxs[mid]), float(dys[mid])))
    return frame_vecs


def analyze_trf_shakiness(trf_path: str | Path, reference_width: int = 1920) -> ShakeReport:
    """Parse motion vectors from a vidstab `.trf` file (ASCII or binary) and measure high-frequency camera shake.

    Computes the median frame-to-frame (dx, dy) displacement per frame and measures
    high-frequency jitter (deviation from a 3-frame rolling trend) so steady forward
    cycling motion or gentle cornering is separated from handlebar buzz and bumps.
    """
    p = Path(trf_path)
    if not p.is_file():
        raise FileNotFoundError(f"Transform file not found: {p}")

    frame_vecs = _parse_trf_frame_vectors(p.read_bytes())

    if len(frame_vecs) < 3:
        return ShakeReport(
            frames_analyzed=len(frame_vecs),
            mean_jitter_px=0.0,
            peak_jitter_px=0.0,
            severity="Moderate",
            recommended_preset="cycling_road",
            recommended_shakiness=7,
            recommended_smoothing=30,
            recommended_zoom=5,
            summary="Default cycling profile suggested (shakiness=7, smoothing=30, zoom=5%)",
        )

    # Normalize pixel jitter to 1080p equivalent so 640p sample scans and 4K scans compare evenly
    scale_to_1080 = 1920.0 / float(max(320, reference_width))
    jitters: List[float] = []
    for i in range(1, len(frame_vecs) - 1):
        # High-pass acceleration: compare current frame vector against neighbor average
        avg_dx = 0.5 * (frame_vecs[i - 1][0] + frame_vecs[i + 1][0])
        avg_dy = 0.5 * (frame_vecs[i - 1][1] + frame_vecs[i + 1][1])
        ddx = frame_vecs[i][0] - avg_dx
        ddy = frame_vecs[i][1] - avg_dy
        jit = ((ddx * ddx + ddy * ddy) ** 0.5) * scale_to_1080
        jitters.append(jit)

    jitters_sorted = sorted(jitters)
    mean_j = sum(jitters) / float(len(jitters))
    p95_j = jitters_sorted[min(len(jitters_sorted) - 1, int(len(jitters_sorted) * 0.95))]

    if mean_j < 1.8 and p95_j < 5.0:
        sev, preset, sh, sm, zm = "Low (Smooth Tarmac)", "gentle", 5, 18, 2
    elif mean_j < 4.5 and p95_j < 12.0:
        sev, preset, sh, sm, zm = "Moderate (Road Buzz)", "cycling_road", 7, 30, 5
    elif mean_j < 9.0 and p95_j < 22.0:
        sev, preset, sh, sm, zm = "High (Rough Tarmac / Bumps)", "hypersmooth", 8, 32, 6
    else:
        sev, preset, sh, sm, zm = "Very High (Gravel / MTB Shock)", "boost", 10, 36, 8

    summary = (
        f"Detected {sev} — avg {mean_j:.1f}px / peak {p95_j:.1f}px jitter. "
        f"Recommended: shakiness={sh}, smoothing={sm}, zoom={zm}%"
    )
    return ShakeReport(
        frames_analyzed=len(frame_vecs),
        mean_jitter_px=round(mean_j, 2),
        peak_jitter_px=round(p95_j, 2),
        severity=sev,
        recommended_preset=preset,
        recommended_shakiness=sh,
        recommended_smoothing=sm,
        recommended_zoom=zm,
        summary=summary,
    )


def detect_clip_shakiness(
    source_path: str | Path,
    sample_start_s: float = 0.0,
    sample_duration_s: float = 6.0,
    use_hwaccel: bool = True,
    ffmpeg_bin: Optional[str] = None,
    cache_dir: Optional[Path] = None,
) -> ShakeReport:
    """Fast (~1-2s) shakiness scan on a 640p sample span to auto-tune cycling stabilization."""
    target_dir = cache_dir or get_stabilize_cache_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    tmp_trf = target_dir / f"shake_probe_{os.getpid()}_{int(time.monotonic() * 1000)}.trf"
    escaped = escape_ffmpeg_filter_path(tmp_trf)
    dur = max(1.0, min(8.0, float(sample_duration_s)))
    vf = (
        f"scale=640:-2,format=yuv420p,"
        f"vidstabdetect=shakiness=8:accuracy=10:stepsize=6:mincontrast=0.25:result='{escaped}'"
    )

    attempts = [True, False] if use_hwaccel else [False]
    try:
        for hw in attempts:
            tmp_trf.unlink(missing_ok=True)
            cmd = [ffmpeg_bin or get_ffmpeg_path(), "-y", "-hide_banner", "-loglevel", "error"]
            if hw:
                cmd.extend(["-hwaccel", "auto"])
            cmd.extend(
                [
                    "-ss",
                    f"{max(0.0, sample_start_s):.3f}",
                    "-t",
                    f"{dur:.3f}",
                    "-i",
                    str(source_path),
                    "-an",
                    "-vf",
                    vf,
                    "-f",
                    "null",
                    "-" if os.name != "nt" else "NUL",
                ]
            )
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
                **_no_window_kwargs(),
            )
            if proc.returncode == 0 and tmp_trf.is_file() and tmp_trf.stat().st_size > 32:
                return analyze_trf_shakiness(tmp_trf, reference_width=640)
        raise RuntimeError("Could not measure clip shakiness with vidstabdetect.")
    finally:
        tmp_trf.unlink(missing_ok=True)


def _run_vidstab_pass1_once(
    cmd: List[str],
    dur: float,
    tmp_trf: Path,
    progress_cb: Optional[Callable[[float], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Tuple[int, str]:
    """Execute one Pass 1 vidstabdetect attempt and return (returncode, stderr_text)."""
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        bufsize=0,
        **_no_window_kwargs(),
    )

    stderr_lines: List[str] = []
    buf = b""
    last_emit = 0.0

    try:
        assert proc.stderr is not None
        while True:
            if cancel_check is not None and cancel_check():
                proc.terminate()
                break
            chunk = proc.stderr.read(2048)
            if not chunk:
                break
            buf += chunk
            while True:
                ir = buf.find(b"\r")
                in_ = buf.find(b"\n")
                if ir == -1 and in_ == -1:
                    break
                cut = in_ if ir == -1 else (ir if in_ == -1 else min(ir, in_))
                line = buf[:cut].decode("utf-8", errors="replace").strip()
                buf = buf[cut + 1 :]
                if not line:
                    continue
                if not line.startswith(("frame=", "fps=", "bitrate=", "total_size=", "out_time", "speed=", "progress=")):
                    stderr_lines.append(line)
                    if len(stderr_lines) > 120:
                        del stderr_lines[:30]
                if progress_cb is not None:
                    enc_t: Optional[float] = None
                    m_us = _OUT_TIME_US_RE.search(line)
                    if m_us:
                        v = int(m_us.group(1))
                        if v >= 0:
                            enc_t = v / 1_000_000.0
                    if enc_t is None:
                        m_t = _TIME_RE.search(line)
                        if m_t:
                            enc_t = int(m_t.group(1)) * 3600 + int(m_t.group(2)) * 60 + float(m_t.group(3))
                    if enc_t is not None:
                        now = time.monotonic()
                        if now - last_emit >= 0.15:
                            last_emit = now
                            progress_cb(max(0.0, min(0.99, enc_t / dur)))
    finally:
        rc = proc.wait()

    return rc, "\n".join(stderr_lines)


def analyze_clip_stabilization(
    source_path: str | Path,
    in_point: float,
    out_point: float,
    settings: StabilizationSettings,
    cache_dir: Optional[Path] = None,
    ffmpeg_bin: Optional[str] = None,
    progress_cb: Optional[Callable[[float], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Path:
    """Run Pass 1 motion analysis for a clip (reusing valid cached `.trf` when available).

    Defaults to hardware-accelerated HEVC decoding (`-hwaccel auto`) and transparently
    retries on CPU decode if the GPU decoder fails on an unsupported driver/clip.
    """
    trf_path = get_trf_cache_path(source_path, in_point, out_point, settings, cache_dir=cache_dir)
    if trf_path.is_file() and trf_path.stat().st_size > 64:
        if progress_cb is not None:
            progress_cb(1.0)
        return trf_path

    tmp_trf = trf_path.with_suffix(".trf.tmp")
    dur = max(0.1, out_point - in_point)

    attempts = [True, False] if settings.use_hevc_hwaccel else [False]
    last_cmd: List[str] = []
    last_rc = 1
    last_err = ""

    for attempt_hwaccel in attempts:
        tmp_trf.unlink(missing_ok=True)
        cmd = build_vidstab_detect_command(
            source_path=source_path,
            in_point=in_point,
            out_point=out_point,
            trf_path=tmp_trf,
            settings=settings,
            ffmpeg_bin=ffmpeg_bin,
            use_hwaccel=attempt_hwaccel,
        )
        last_cmd = cmd
        mode_tag = "HEVC hwaccel" if attempt_hwaccel else "CPU decode"
        logger.info("Running stabilization pass 1 (%s) for %s: %s", mode_tag, Path(source_path).name, " ".join(cmd))

        rc, err_text = _run_vidstab_pass1_once(
            cmd=cmd,
            dur=dur,
            tmp_trf=tmp_trf,
            progress_cb=progress_cb,
            cancel_check=cancel_check,
        )
        last_rc, last_err = rc, err_text

        if cancel_check is not None and cancel_check():
            tmp_trf.unlink(missing_ok=True)
            raise RuntimeError("Stabilization analysis cancelled.")

        if rc == 0 and tmp_trf.is_file() and tmp_trf.stat().st_size > 0:
            tmp_trf.replace(trf_path)
            if progress_cb is not None:
                progress_cb(1.0)
            return trf_path

        if attempt_hwaccel:
            logger.warning(
                "Stabilization Pass 1 with hardware HEVC decode failed (exit %d); retrying with CPU decode.",
                rc,
            )

    log_ffmpeg_failure(last_cmd, last_rc, last_err, context="vidstabdetect pass 1 failed")
    tmp_trf.unlink(missing_ok=True)
    raise RuntimeError(f"Stabilization motion analysis failed (exit {last_rc}): {last_err[-300:]}")


# ======================================================================
# Gyroflow CLI Stabilization Engine (GoPro GPMF Gyro + Lens + Horizon Lock)
# ======================================================================


def resolve_gyroflow_lens_profile(settings: StabilizationSettings) -> Optional[Path]:
    """Return the lens profile JSON path to pass to Gyroflow CLI, or None for automatic detection."""
    mode = settings.gyroflow_lens_profile_mode
    if mode == "auto":
        return None
    if mode == "custom" and settings.gyroflow_lens_profile_path:
        custom = Path(settings.gyroflow_lens_profile_path)
        if custom.is_file():
            return custom
    if mode == "gopro_hero_2024_wide":
        return get_default_gopro_hero_2024_lens_profile()
    return None


def should_downscale_gyroflow_4k_to_1440p(
    settings: StabilizationSettings,
    source_width: int = 0,
    source_height: int = 0,
) -> bool:
    """Return True if Gyroflow should export a 4K clip at 2560x1440 to avoid upscaling cropped pixels."""
    is_4k = source_width >= 3840 or source_height >= 2160
    if not is_4k:
        return False
    if settings.gyroflow_4k_downscale_1440p == "always":
        return True
    if settings.gyroflow_4k_downscale_1440p == "auto":
        return int(settings.gyroflow_max_zoom) > 120
    return False


def get_gyroflow_cache_path(
    source_path: str | Path,
    settings: StabilizationSettings,
    cache_dir: Optional[Path] = None,
) -> Path:
    """Return deterministic cache path for a Gyroflow-stabilized `.mp4` clip."""
    p = Path(source_path)
    try:
        st = p.stat()
        file_sig = f"{p.resolve()}|{st.st_mtime_ns}|{st.st_size}"
    except OSError:
        file_sig = str(source_path)

    preset_sig = ""
    if settings.gyroflow_preset_path:
        pp = Path(settings.gyroflow_preset_path)
        try:
            pst = pp.stat()
            preset_sig = f"|preset={pp.resolve()}:{pst.st_mtime_ns}"
        except OSError:
            preset_sig = f"|preset={settings.gyroflow_preset_path}"

    lens_sig = f"|lens={settings.gyroflow_lens_profile_mode}"
    if settings.gyroflow_lens_profile_mode == "custom" and settings.gyroflow_lens_profile_path:
        lens_sig += f":{settings.gyroflow_lens_profile_path}"

    key = (
        f"{file_sig}|sm={settings.gyroflow_smoothness:.3f}|fov={settings.gyroflow_fov:.3f}"
        f"|zm={settings.gyroflow_zoom_mode}|zs={settings.gyroflow_zoom_speed:.2f}"
        f"|mz={settings.gyroflow_max_zoom}|hl={settings.gyroflow_horizon_lock}"
        f"|ds={settings.gyroflow_4k_downscale_1440p}|opt={int(settings.gyroflow_optical_fallback)}"
        f"{lens_sig}{preset_sig}"
    )
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    target_dir = cache_dir or get_gyroflow_cache_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    return target_dir / f"gf_{digest}.mp4"


def build_gyroflow_preset_dict(settings: StabilizationSettings) -> dict:
    """Build a Gyroflow v1.7 JSON preset dict matching GoPro HERO (2024) tuned settings.

    Verified against Gyroflow v1.7 Stabilization.qml:
      - `adaptive_zoom_window > 0` selects Dynamic zoom with that speed in seconds (5-7s recommended).
      - `adaptive_zoom_window == -1.0` selects Static crop.
      - `adaptive_zoom_window == 0.0` selects No zoom.
      - `adaptive_zoom_method == 1` selects Envelope follower (smooth breathing crop).
    """
    if settings.gyroflow_zoom_mode == "dynamic":
        zoom_win = round(max(1.0, min(10.0, float(settings.gyroflow_zoom_speed))), 2)
    elif settings.gyroflow_zoom_mode == "static":
        zoom_win = -1.0
    else:
        zoom_win = 0.0

    if settings.gyroflow_horizon_lock == "full":
        h_amount = 100.0
        auto_lock = False
    elif settings.gyroflow_horizon_lock == "banked":
        h_amount = 100.0
        auto_lock = True
    else:
        h_amount = 0.0
        auto_lock = False

    return {
        "version": 4,
        "stabilization": {
            "fov": round(max(0.5, min(2.0, float(settings.gyroflow_fov))), 3),
            "method": "Default",
            "smoothing_params": [
                {
                    "name": "smoothness",
                    "value": round(max(0.05, min(1.0, float(settings.gyroflow_smoothness))), 3),
                }
            ],
            "adaptive_zoom_window": zoom_win,
            "adaptive_zoom_method": 1,
            "max_zoom": float(max(105, min(180, int(settings.gyroflow_max_zoom)))),
            "horizon_lock_amount": h_amount,
            "automatic_lock": auto_lock,
        },
    }


def build_gyroflow_command(
    source_path: str | Path,
    output_path: str | Path,
    settings: StabilizationSettings,
    source_bitrate_kbps: int = 0,
    source_width: int = 0,
    source_height: int = 0,
    use_gpu: bool = True,
    gyroflow_bin: Optional[str] = None,
    preset_file: Optional[Path] = None,
) -> List[str]:
    """Build a Gyroflow v1.7+ CLI command line using HEVC output, GoPro lens profile, and audio copy."""
    exe = gyroflow_bin or get_gyroflow_path(settings.gyroflow_custom_bin)
    out_p = Path(output_path).resolve()

    # Match GoPro HERO (2024)'s ~50 Mbps H.265 source bitrate 1:1 (avoid bloating file sizes)
    if source_bitrate_kbps > 0:
        target_mbps = max(15.0, min(65.0, round(source_bitrate_kbps / 1000.0, 1)))
    else:
        target_mbps = 50.0

    out_params: dict = {
        "codec": "H.265/HEVC",
        "output_path": str(out_p),
        "bitrate": target_mbps,
        "use_gpu": bool(use_gpu),
        "audio": True,
        "audio_codec": "Copy",
    }
    if should_downscale_gyroflow_4k_to_1440p(settings, source_width=source_width, source_height=source_height):
        out_params["output_width"] = 2560
        out_params["output_height"] = 1440

    cmd: List[str] = [
        exe,
        str(Path(source_path).resolve()),
    ]

    # Pass explicit lens profile JSON as positional arg (e.g. GoPro HERO 2024 Wide 16:9)
    lens_path = resolve_gyroflow_lens_profile(settings)
    if lens_path is not None and lens_path.is_file():
        cmd.append(str(lens_path.resolve()))

    cmd.extend(
        [
            "-f",
            "--stdout-progress",
            "-p",
            json.dumps(out_params),
        ]
    )

    if settings.gyroflow_preset_path and Path(settings.gyroflow_preset_path).is_file():
        cmd.extend(["--preset", str(Path(settings.gyroflow_preset_path).resolve())])
    elif preset_file is not None:
        cmd.extend(["--preset", str(preset_file.resolve())])
    else:
        cmd.extend(["--preset", json.dumps(build_gyroflow_preset_dict(settings))])

    if settings.gyroflow_optical_fallback:
        cmd.extend(["--optical-correction", "50"])

    if not use_gpu:
        cmd.append("--no-gpu-decoding")

    return cmd


def parse_gyroflow_progress_line(line: str) -> Optional[Tuple[float, str]]:
    """Parse a Gyroflow `--stdout-progress` line into (fraction_0_to_1, status_label)."""
    m_render = _GF_RENDER_RE.search(line)
    if m_render:
        cur_f = int(m_render.group(1))
        tot_f = max(1, int(m_render.group(2)))
        pct = float(m_render.group(3))
        eta = m_render.group(4) or ""
        frac = 0.15 + 0.84 * max(0.0, min(1.0, pct / 100.0))
        eta_txt = f" · ETA {eta}" if eta else ""
        return (frac, f"Gyroflow rendering {cur_f}/{tot_f} ({pct:.0f}%){eta_txt}")

    m_sync = _GF_SYNC_RE.search(line)
    if m_sync:
        pct = float(m_sync.group(1))
        frac = 0.15 * max(0.0, min(1.0, pct / 100.0))
        return (frac, f"Gyroflow syncing gyro {pct:.0f}%…")

    if "Rendering completed" in line:
        return (1.0, "Gyroflow stabilization complete")

    return None


_HIDDEN_GF_PS_SCRIPT = (
    "$cfg = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($env:CC_GF_PAYLOAD)) | ConvertFrom-Json;"
    "$si = New-Object System.Diagnostics.ProcessStartInfo;"
    "$si.FileName = $cfg.exe;"
    "$si.Arguments = $cfg.args;"
    "if ($cfg.cwd) { $si.WorkingDirectory = $cfg.cwd };"
    "$si.UseShellExecute = $false;"
    "$si.CreateNoWindow = $false;"
    "$si.WindowStyle = [System.Diagnostics.ProcessWindowStyle]::Hidden;"
    "$p = [System.Diagnostics.Process]::Start($si);"
    "$p.WaitForExit();"
    "exit $p.ExitCode"
)


def _build_hidden_windows_gyroflow_launch(
    cmd: List[str],
    cwd: Optional[str],
    env: Optional[Dict[str, str]] = None,
) -> Tuple[List[str], Dict[str, str]]:
    """Wrap Gyroflow.exe inside a windowless console host on Windows.

    Gyroflow.exe is compiled with `#![windows_subsystem = "windows"]` and calls
    `if AttachConsole(ATTACH_PARENT_PROCESS).is_err() { AllocConsole(); }` in CLI mode.
    Spawning it directly from a GUI app (CadenceCut.exe) therefore pops up a visible
    black console window even with `CREATE_NO_WINDOW`. Hosting it under `powershell.exe`
    launched with `CREATE_NO_WINDOW` gives Gyroflow a 100% windowless parent console so
    `AttachConsole` succeeds silently and `AllocConsole()` is never called, while stdout
    streams directly to our pipe with zero quoting issues.
    """
    base_env = dict(os.environ if env is None else env)
    ps_exe = shutil.which("powershell.exe") or shutil.which("powershell")
    if not ps_exe:
        return cmd, base_env

    payload = json.dumps(
        {
            "exe": cmd[0],
            "args": subprocess.list2cmdline(cmd[1:]),
            "cwd": cwd or "",
        },
        ensure_ascii=False,
    )
    base_env["CC_GF_PAYLOAD"] = base64.b64encode(payload.encode("utf-8")).decode("ascii")
    encoded_script = base64.b64encode(_HIDDEN_GF_PS_SCRIPT.encode("utf-16-le")).decode("ascii")
    wrapped_cmd = [
        ps_exe,
        "-NoProfile",
        "-NonInteractive",
        "-WindowStyle",
        "Hidden",
        "-EncodedCommand",
        encoded_script,
    ]
    return wrapped_cmd, base_env


def _terminate_process_tree(proc: subprocess.Popen) -> None:
    """Terminate a child process (and its Windows descendant tree if wrapped)."""
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=5,
                **_no_window_kwargs(),
            )
            return
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        proc.terminate()
    except OSError:
        pass


def _run_gyroflow_once(
    cmd: List[str],
    cwd: Optional[str],
    progress_cb: Optional[Callable[[float, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Tuple[int, str]:
    launch_cmd = cmd
    launch_env: Optional[Dict[str, str]] = None
    if os.name == "nt":
        launch_cmd, launch_env = _build_hidden_windows_gyroflow_launch(cmd, cwd)

    proc = subprocess.Popen(
        launch_cmd,
        cwd=cwd,
        env=launch_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
        **_no_window_kwargs(),
    )

    log_lines: List[str] = []
    buf = b""
    last_emit = 0.0

    try:
        assert proc.stdout is not None
        while True:
            if cancel_check is not None and cancel_check():
                _terminate_process_tree(proc)
                break
            chunk = proc.stdout.read(2048)
            if not chunk:
                break
            buf += chunk
            while True:
                ir = buf.find(b"\r")
                in_ = buf.find(b"\n")
                if ir == -1 and in_ == -1:
                    break
                cut = in_ if ir == -1 else (ir if in_ == -1 else min(ir, in_))
                line = buf[:cut].decode("utf-8", errors="replace").strip()
                buf = buf[cut + 1 :]
                if not line:
                    continue
                parsed = parse_gyroflow_progress_line(line)
                if parsed is not None:
                    frac, label = parsed
                    now = time.monotonic()
                    if progress_cb is not None and (now - last_emit >= 0.15 or frac >= 0.99):
                        last_emit = now
                        progress_cb(frac, label)
                else:
                    log_lines.append(line)
                    if len(log_lines) > 140:
                        del log_lines[:40]
        tail = buf.decode("utf-8", errors="replace").strip()
        if tail:
            parsed = parse_gyroflow_progress_line(tail)
            if parsed is not None and progress_cb is not None:
                progress_cb(parsed[0], parsed[1])
            else:
                log_lines.append(tail)
    finally:
        rc = proc.wait()

    return rc, "\n".join(log_lines)


def stabilize_clip_gyroflow(
    source_path: str | Path,
    settings: StabilizationSettings,
    source_bitrate_kbps: int = 0,
    source_width: int = 0,
    source_height: int = 0,
    cache_dir: Optional[Path] = None,
    gyroflow_bin: Optional[str] = None,
    progress_cb: Optional[Callable[[float, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Path:
    """Stabilize a clip with Gyroflow CLI into the cache folder (reusing cached output when valid).

    Tries GPU acceleration first and transparently retries on CPU if GPU init/encoding fails.
    """
    out_path = get_gyroflow_cache_path(source_path, settings, cache_dir=cache_dir)
    if out_path.is_file() and out_path.stat().st_size > 16_384:
        if progress_cb is not None:
            progress_cb(1.0, "Using cached Gyroflow clip")
        return out_path

    tmp_out = out_path.with_name(f"{out_path.stem}.tmp.mp4")
    preset_tmp = out_path.with_suffix(".gyroflow")
    preset_tmp.write_text(json.dumps(build_gyroflow_preset_dict(settings), indent=2), encoding="utf-8")

    exe = gyroflow_bin or get_gyroflow_path(settings.gyroflow_custom_bin)
    exe_path = Path(exe)
    run_cwd = str(exe_path.parent) if exe_path.is_file() else None

    attempts = [True, False] if settings.use_hevc_hwaccel else [False]
    last_cmd: List[str] = []
    last_rc = 1
    last_out = ""

    try:
        for use_gpu in attempts:
            tmp_out.unlink(missing_ok=True)
            cmd = build_gyroflow_command(
                source_path=source_path,
                output_path=tmp_out,
                settings=settings,
                source_bitrate_kbps=source_bitrate_kbps,
                source_width=source_width,
                source_height=source_height,
                use_gpu=use_gpu,
                gyroflow_bin=exe,
                preset_file=None if settings.gyroflow_preset_path else preset_tmp,
            )
            last_cmd = cmd
            mode_tag = "GPU" if use_gpu else "CPU"
            logger.info("Running Gyroflow CLI (%s) for %s: %s", mode_tag, Path(source_path).name, " ".join(cmd))
            if progress_cb is not None:
                progress_cb(0.02, f"Starting Gyroflow ({mode_tag}) on {Path(source_path).name}…")

            rc, out_text = _run_gyroflow_once(
                cmd=cmd,
                cwd=run_cwd,
                progress_cb=progress_cb,
                cancel_check=cancel_check,
            )
            last_rc, last_out = rc, out_text

            if cancel_check is not None and cancel_check():
                tmp_out.unlink(missing_ok=True)
                raise RuntimeError("Gyroflow stabilization cancelled.")

            if rc == 0 and tmp_out.is_file() and tmp_out.stat().st_size > 16_384:
                tmp_out.replace(out_path)
                if progress_cb is not None:
                    progress_cb(1.0, f"Gyroflow ready ({Path(source_path).name})")
                return out_path

            if use_gpu:
                logger.warning(
                    "Gyroflow CLI GPU render failed (exit %d); retrying with CPU mode.",
                    rc,
                )
    finally:
        preset_tmp.unlink(missing_ok=True)

    log_ffmpeg_failure(last_cmd, last_rc, last_out, context="Gyroflow CLI stabilization failed")
    tmp_out.unlink(missing_ok=True)
    raise RuntimeError(f"Gyroflow stabilization failed (exit {last_rc}): {last_out[-300:]}")
