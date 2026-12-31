"""GoPro-like video stabilization using 2-pass FFmpeg vidstab (with 1-pass deshake fallback)."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from app.color_grader import escape_ffmpeg_filter_path
from app.logging_setup import log_ffmpeg_failure
from app.paths import get_app_data_dir, get_ffmpeg_path

logger = logging.getLogger(__name__)

_TIME_RE = re.compile(r"(?:out_time|time)=\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_OUT_TIME_US_RE = re.compile(r"out_time_(?:us|ms)=\s*(-?\d+)")


@dataclass(frozen=True)
class StabilizationPreset:
    """Named stabilization tuning profile inspired by GoPro HyperSmooth."""

    id: str
    name: str
    description: str
    shakiness: int  # 1..10 (vidstabdetect)
    accuracy: int  # 1..15 (vidstabdetect)
    smoothing: int  # 5..60 frames (vidstabtransform)
    zoom: int  # 0..15 % static border zoom
    optzoom: int  # 0=fixed, 1=optimal static, 2=adaptive dynamic (HyperSmooth-like)
    sharpen: bool
    engine: str  # "vidstab" or "deshake"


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
    "cycling_road": StabilizationPreset(
        id="cycling_road",
        name="Cycling Road (Smooth 30)",
        description="Recommended for road cycling: vidstabdetect shakiness=7, Gaussian smoothing=30, adaptive zoom=5%",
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
        description="GoPro-like adaptive 2-pass stabilization with dynamic zoom & crispness",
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
    """Active video stabilization configuration."""

    enabled: bool = False
    preset: str = "off"
    shakiness: int = 8
    accuracy: int = 12
    smoothing: int = 22
    zoom: int = 4
    optzoom: int = 2
    sharpen: bool = True
    engine: str = "vidstab"  # "vidstab" (2-pass) or "deshake" (1-pass)
    use_hevc_hwaccel: bool = True  # Use -hwaccel auto for fast HEVC/4K Pass 1 analysis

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
        }

    @classmethod
    def from_dict(cls, data: dict) -> "StabilizationSettings":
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
        )


def _no_window_kwargs() -> dict:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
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


def analyze_trf_shakiness(trf_path: str | Path, reference_width: int = 1920) -> ShakeReport:
    """Parse motion vectors from a vidstab `.trf` file and measure high-frequency camera shake.

    Computes the median frame-to-frame (dx, dy) displacement per frame and measures
    high-frequency jitter (deviation from a 3-frame rolling trend) so steady forward
    cycling motion or gentle cornering is separated from handlebar buzz and bumps.
    """
    p = Path(trf_path)
    if not p.is_file():
        raise FileNotFoundError(f"Transform file not found: {p}")

    frame_vecs: List[Tuple[float, float]] = []
    with p.open("r", encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            if not line.startswith("Frame "):
                continue
            matches = _LM_RE.findall(line)
            if not matches:
                continue
            dxs = sorted(int(m[0]) for m in matches)
            dys = sorted(int(m[1]) for m in matches)
            mid = len(dxs) // 2
            frame_vecs.append((float(dxs[mid]), float(dys[mid])))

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
