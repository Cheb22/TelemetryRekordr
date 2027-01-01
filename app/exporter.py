"""Single-pass FFmpeg filter_complex builder and bounded RGBA stdin streaming exporter."""

from __future__ import annotations

import logging
import math
import os
import queue
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from app.color_grader import ColorGradeSettings, build_audio_filter, build_video_filter
from app.fit_parser import TelemetrySample, TelemetrySeries
from app.gauge_layout import GaugeLayout
from app.logging_setup import log_ffmpeg_failure
from app.overlay_renderer import OverlayRenderer
from app.paths import get_ffmpeg_path, has_gyroflow
from app.stabilizer import (
    StabilizationSettings,
    analyze_clip_stabilization,
    build_stabilize_video_filter,
    probe_stabilization_support,
    stabilize_clip_gyroflow,
)
from app.timeline import Timeline
from app.video_probe import build_encoder_args, get_encoder_profile

logger = logging.getLogger(__name__)

_TIME_RE = re.compile(r"(?:out_time|time)=\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_OUT_TIME_US_RE = re.compile(r"out_time_(?:us|ms)=\s*(-?\d+)")
_SPEED_RE = re.compile(r"speed=\s*([0-9.]+)x")

QUALITY_MODES: Dict[str, str] = {
    "match_source": "Balanced (Match Source Size)",
    "compact": "Compact (~65% Smaller File)",
    "high": "High Quality (YouTube Master)",
}


@dataclass(frozen=True)
class ExportPreset:
    """Export target resolution, frame rate, bitrate, and container settings."""

    id: str
    name: str
    width: int
    height: int
    fps: int
    bitrate_kbps: int
    aspect_ratio: str  # "16:9" or "9:16"
    mode: str  # "video" or "overlay_only"
    container: str  # ".mp4", ".webm", ".mov"
    overlay_codec: Optional[str] = None  # "vp9_alpha" or "prores_4444"
    match_source_format: bool = False


EXPORT_PRESETS: Dict[str, ExportPreset] = {
    "match_source_16_9": ExportPreset(
        id="match_source_16_9",
        name="Match Source Resolution & FPS (16:9)",
        width=1920,
        height=1080,
        fps=60,
        bitrate_kbps=24000,
        aspect_ratio="16:9",
        mode="video",
        container=".mp4",
        match_source_format=True,
    ),
    "youtube_1080p60": ExportPreset(
        id="youtube_1080p60",
        name="YouTube 1080p60 (16:9)",
        width=1920,
        height=1080,
        fps=60,
        bitrate_kbps=12000,
        aspect_ratio="16:9",
        mode="video",
        container=".mp4",
    ),
    "youtube_1440p60": ExportPreset(
        id="youtube_1440p60",
        name="YouTube 1440p60 (16:9)",
        width=2560,
        height=1440,
        fps=60,
        bitrate_kbps=22000,
        aspect_ratio="16:9",
        mode="video",
        container=".mp4",
    ),
    "youtube_4k60": ExportPreset(
        id="youtube_4k60",
        name="YouTube 4K60 (16:9)",
        width=3840,
        height=2160,
        fps=60,
        bitrate_kbps=36000,
        aspect_ratio="16:9",
        mode="video",
        container=".mp4",
    ),
    "youtube_1080p30": ExportPreset(
        id="youtube_1080p30",
        name="YouTube 1080p30 (16:9)",
        width=1920,
        height=1080,
        fps=30,
        bitrate_kbps=8000,
        aspect_ratio="16:9",
        mode="video",
        container=".mp4",
    ),
    "vertical_1080x1920_60": ExportPreset(
        id="vertical_1080x1920_60",
        name="Vertical Shorts / Reels 1080x1920 60fps (9:16)",
        width=1080,
        height=1920,
        fps=60,
        bitrate_kbps=12000,
        aspect_ratio="9:16",
        mode="video",
        container=".mp4",
    ),
    "vertical_1080x1920_30": ExportPreset(
        id="vertical_1080x1920_30",
        name="Vertical Shorts / Reels 1080x1920 30fps (9:16)",
        width=1080,
        height=1920,
        fps=30,
        bitrate_kbps=8000,
        aspect_ratio="9:16",
        mode="video",
        container=".mp4",
    ),
    "overlay_webm_vp9": ExportPreset(
        id="overlay_webm_vp9",
        name="Transparent Overlay Only — WebM VP9 Alpha",
        width=1920,
        height=1080,
        fps=30,
        bitrate_kbps=6000,
        aspect_ratio="16:9",
        mode="overlay_only",
        container=".webm",
        overlay_codec="vp9_alpha",
    ),
    "overlay_prores_4444": ExportPreset(
        id="overlay_prores_4444",
        name="Transparent Overlay Only — ProRes 4444 (.mov)",
        width=1920,
        height=1080,
        fps=30,
        bitrate_kbps=0,
        aspect_ratio="16:9",
        mode="overlay_only",
        container=".mov",
        overlay_codec="prores_4444",
    ),
}


@dataclass
class ExportSettings:
    """User-selected export configuration."""

    output_path: str
    preset_id: str = "youtube_1080p60"
    encoder_name: str = "libx264"
    quality_mode: str = "match_source"  # "match_source", "compact", "high"
    overlay_fps: int = 10  # 5, 10, 15, or 30
    use_hwaccel: bool = True
    auto_fallback_to_cpu: bool = True
    custom_width: Optional[int] = None
    custom_height: Optional[int] = None
    custom_fps: Optional[int] = None
    overlay_only_duration_s: Optional[float] = None  # Used if exporting overlay without clips

    def resolved_preset(self) -> ExportPreset:
        if self.preset_id not in EXPORT_PRESETS:
            raise ValueError(f"Unknown export preset: {self.preset_id}")
        return EXPORT_PRESETS[self.preset_id]

    def resolved_dimensions(
        self,
        layout: Optional[GaugeLayout] = None,
        timeline: Optional[Timeline] = None,
    ) -> Tuple[int, int]:
        preset = self.resolved_preset()
        if self.custom_width and self.custom_height:
            return (self.custom_width, self.custom_height)
        if preset.match_source_format and timeline is not None and timeline.clips:
            m = timeline.clips[0].media_info
            if m.width >= 320 and m.height >= 240:
                return ((m.width // 2) * 2, (m.height // 2) * 2)
        if preset.mode == "overlay_only" and layout and layout.aspect_ratio == "9:16":
            return (1080, 1920)
        return (preset.width, preset.height)

    def resolved_fps(self, timeline: Optional[Timeline] = None) -> int:
        preset = self.resolved_preset()
        if self.custom_fps:
            return max(1, int(self.custom_fps))
        if preset.mode == "overlay_only":
            return max(1, int(self.overlay_fps))
        if preset.match_source_format and timeline is not None and timeline.clips:
            src_fps = timeline.clips[0].media_info.fps
            if src_fps > 1.0:
                return max(15, min(120, int(round(src_fps))))
        return preset.fps

    def to_dict(self) -> dict:
        return {
            "output_path": self.output_path,
            "preset_id": self.preset_id,
            "encoder_name": self.encoder_name,
            "quality_mode": self.quality_mode,
            "overlay_fps": self.overlay_fps,
            "use_hwaccel": self.use_hwaccel,
            "auto_fallback_to_cpu": self.auto_fallback_to_cpu,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ExportSettings":
        return cls(
            output_path=str(data.get("output_path", "")),
            preset_id=str(data.get("preset_id", "youtube_1080p60")),
            encoder_name=str(data.get("encoder_name", "libx264")),
            quality_mode=str(data.get("quality_mode", "match_source")),
            overlay_fps=int(data.get("overlay_fps", 15)),
            use_hwaccel=bool(data.get("use_hwaccel", True)),
            auto_fallback_to_cpu=bool(data.get("auto_fallback_to_cpu", True)),
        )


@dataclass
class ExportProgress:
    """Progress snapshot reported during export."""

    fraction: float  # 0.0 .. 1.0
    elapsed_s: float
    encoded_time_s: float
    total_duration_s: float
    speed_x: float
    status_text: str
    eta_s: Optional[float] = None


@dataclass
class ExportResult:
    """Final outcome of an export run."""

    success: bool
    output_path: str
    encoder_used: str
    used_cpu_fallback: bool = False
    cancelled: bool = False
    error_message: str = ""
    stderr_tail: str = ""


def compute_source_bitrate_kbps(timeline: Timeline) -> int:
    """Compute duration-weighted average source bitrate in kbps across timeline clips."""
    if not timeline.clips:
        return 0
    total_weight = 0.0
    weighted_sum = 0.0
    for clip in timeline.clips:
        kbps = clip.media_info.effective_bitrate_kbps
        if kbps > 0:
            w = max(0.1, clip.output_duration)
            weighted_sum += kbps * w
            total_weight += w
    if total_weight <= 0.0:
        return 0
    return int(round(weighted_sum / total_weight))


def compute_target_bitrate_kbps(
    timeline: Timeline,
    export_settings: ExportSettings,
    width: int,
    height: int,
    fps: int,
) -> int:
    """Compute a source-aware, codec-aware video bitrate in kbps so exports don't bloat file sizes."""
    preset = export_settings.resolved_preset()
    profile = get_encoder_profile(export_settings.encoder_name)
    mode = (export_settings.quality_mode or "match_source").strip().lower()

    # Baseline ceiling from resolution & fps (or preset bitrate)
    if preset.match_source_format:
        pixels = max(1, width * height)
        # Sensible H.264 ceiling proportional to pixel throughput (~12 Mbps @ 1080p60, ~36 Mbps @ 4K60)
        pixel_ratio = pixels / float(1920 * 1080)
        fps_ratio = max(0.5, min(2.0, fps / 60.0))
        preset_kbps = int(round(12000 * (pixel_ratio ** 0.80) * (fps_ratio ** 0.65)))
        preset_kbps = max(4000, min(42000, preset_kbps))
    else:
        preset_kbps = max(2000, preset.bitrate_kbps)

    source_kbps = compute_source_bitrate_kbps(timeline)

    if mode == "high":
        target = preset_kbps
    else:
        if source_kbps > 0 and timeline.clips:
            # Scale source bitrate proportionally if user is changing resolution or fps
            src0 = timeline.clips[0].media_info
            src_pixels = max(1, src0.width * src0.height)
            out_pixels = max(1, width * height)
            scale_factor = (out_pixels / float(src_pixels)) ** 0.70
            src_fps = max(15.0, src0.fps or 30.0)
            fps_factor = (max(15.0, float(fps)) / src_fps) ** 0.50
            scaled_source = int(round(source_kbps * scale_factor * fps_factor * 0.88))
            # Never exceed ~92% of source bitrate (at same res/fps) or the preset ceiling
            target = min(preset_kbps, max(2500, scaled_source))
        else:
            target = int(round(preset_kbps * 0.85))

        if mode == "compact":
            target = int(round(target * 0.65))

    # HEVC achieves equivalent visual quality at ~70-75% of H.264 bitrate
    if profile.codec_family == "hevc":
        target = int(round(target * 0.72))

    return max(1500, target)


def estimate_export_size_mb(
    timeline: Timeline,
    export_settings: ExportSettings,
    layout: Optional[GaugeLayout] = None,
) -> Tuple[float, float, int]:
    """Return (source_size_mb, estimated_export_mb, target_video_kbps)."""
    total_dur = timeline.output_duration()
    source_bytes = 0.0
    for clip in timeline.clips:
        if clip.media_info.file_size > 0 and clip.media_info.duration > 0.1:
            frac = min(1.0, clip.source_duration / clip.media_info.duration)
            source_bytes += clip.media_info.file_size * frac
    source_mb = source_bytes / (1024.0 * 1024.0)

    if total_dur <= 0.0:
        return (source_mb, 0.0, 0)

    preset = export_settings.resolved_preset()
    width, height = export_settings.resolved_dimensions(layout, timeline)
    fps = export_settings.resolved_fps(timeline)

    if preset.mode == "overlay_only":
        vid_kbps = preset.bitrate_kbps if preset.bitrate_kbps > 0 else 18000
        audio_kbps = 0
    else:
        vid_kbps = compute_target_bitrate_kbps(timeline, export_settings, width, height, fps)
        has_music = bool(timeline.audio_track and timeline.audio_track.enabled and timeline.audio_track.source_path)
        any_audio = any(c.media_info.has_audio for c in timeline.clips) or has_music
        audio_kbps = 192 if any_audio else 0

    est_bytes = ((vid_kbps + audio_kbps) * 1000.0 / 8.0) * total_dur
    est_mb = est_bytes / (1024.0 * 1024.0)
    return (source_mb, est_mb, vid_kbps)


def build_atempo_chain(speed: float) -> str:
    """Decompose any playback speed in [0.5, 8.0] into chained FFmpeg atempo stages in [0.5, 2.0]."""
    remaining = max(0.25, min(16.0, float(speed)))
    if abs(remaining - 1.0) < 1e-4:
        return ""

    stages: List[str] = []
    while remaining > 2.0 + 1e-6:
        stages.append("atempo=2.0000")
        remaining /= 2.0
    while remaining < 0.5 - 1e-6:
        stages.append("atempo=0.5000")
        remaining /= 0.5
    if abs(remaining - 1.0) >= 1e-4:
        stages.append(f"atempo={remaining:.4f}")
    return ",".join(stages)


def _subprocess_no_window_kwargs() -> dict:
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        return {"creationflags": creationflags}
    return {}


def build_ffmpeg_command(
    timeline: Timeline,
    color_settings: ColorGradeSettings,
    export_settings: ExportSettings,
    layout: Optional[GaugeLayout] = None,
    has_overlay: bool = True,
    ffmpeg_bin: Optional[str] = None,
    stabilization: Optional[StabilizationSettings] = None,
    stabilization_trf_map: Optional[Dict[int, Path]] = None,
    gyroflow_clip_map: Optional[Dict[int, Path]] = None,
    overlay_region: Optional[Tuple[int, int, int, int]] = None,
) -> Tuple[List[str], int, int, float]:
    """Build a complete single-pass FFmpeg command line.

    Returns (cmd_args, width, height, total_duration_s).
    """
    preset = export_settings.resolved_preset()
    width, height = export_settings.resolved_dimensions(layout, timeline)
    target_fps = export_settings.resolved_fps(timeline)
    overlay_fps = max(1, int(export_settings.overlay_fps))
    ffmpeg = ffmpeg_bin or get_ffmpeg_path()

    # Mode 1: Transparent Overlay-Only (reads raw RGBA from stdin, no video clips)
    if preset.mode == "overlay_only":
        total_dur = timeline.total_duration()
        if total_dur <= 0.0:
            total_dur = float(export_settings.overlay_only_duration_s or 10.0)
        cmd: List[str] = [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-progress",
            "pipe:2",
            "-stats_period",
            "0.25",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgba",
            "-s",
            f"{width}x{height}",
            "-r",
            str(overlay_fps),
            "-i",
            "pipe:0",
            "-an",
        ]
        if preset.overlay_codec == "prores_4444":
            cmd.extend(
                [
                    "-c:v",
                    "prores_ks",
                    "-profile:v",
                    "4",
                    "-pix_fmt",
                    "yuva444p10le",
                    "-vendor",
                    "apl0",
                ]
            )
        else:
            # WebM VP9 with alpha
            cmd.extend(
                [
                    "-c:v",
                    "libvpx-vp9",
                    "-pix_fmt",
                    "yuva420p",
                    "-auto-alt-ref",
                    "0",
                    "-crf",
                    "26",
                    "-b:v",
                    "0",
                    "-deadline",
                    "good",
                    "-cpu-used",
                    "3",
                ]
            )
        cmd.append(export_settings.output_path)
        return (cmd, width, height, total_dur)

    # Mode 2: Full single-pass video + timeline splice + stabilization + PiP + grading + audio/music + RGBA overlay pipe
    segs = timeline.segments()
    if not segs:
        raise ValueError("Cannot export video: timeline has no clips.")

    video_dur = timeline.total_duration()
    intro_slate_s = timeline.intro_slate_duration()
    outro_slate_s = timeline.outro_slate_duration()
    total_dur = timeline.output_duration()
    any_cam_audio = any(seg.clip.media_info.has_audio for seg in segs)
    music = timeline.audio_track
    has_music = bool(music is not None and music.enabled and music.source_path and music.volume > 0.001)
    use_cam_audio = any_cam_audio and timeline.gopro_audio_volume > 0.001
    any_out_audio = use_cam_audio or has_music

    stab = stabilization if (stabilization is not None and stabilization.enabled) else None
    trf_map = stabilization_trf_map or {}
    gf_map = gyroflow_clip_map or {}
    enc_profile = get_encoder_profile(export_settings.encoder_name)
    color_filter = build_video_filter(color_settings)

    # Resolve tight overlay bounding box so 4K HUDs don't pipe/blend empty transparent pixels
    intro_outro = timeline.intro_outro
    if has_overlay:
        if overlay_region is not None:
            ov_x, ov_y, ov_w, ov_h = overlay_region
        elif layout is not None:
            ov_x, ov_y, ov_w, ov_h = OverlayRenderer(layout).compute_overlay_bounds(
                width, height, intro_outro=intro_outro
            )
        else:
            ov_x, ov_y, ov_w, ov_h = (0, 0, width, height)
    else:
        ov_x, ov_y, ov_w, ov_h = (0, 0, width, height)

    cmd = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-progress",
        "pipe:2",
        "-stats_period",
        "0.25",
        "-filter_complex_threads",
        "0",
        "-sws_flags",
        "fast_bilinear",
    ]
    filter_parts: List[str] = []

    # 1. Add primary clip inputs using fast keyframe input seeking (-ss/-t before -i) whenever trimmed
    pre_trimmed_indices: set[int] = set()
    for seg in segs:
        if export_settings.use_hwaccel:
            cmd.extend(["-hwaccel", "auto"])
        clip = seg.clip
        assert clip.out_point is not None
        input_src = str(gf_map[seg.clip_index]) if seg.clip_index in gf_map else clip.source_path
        src_dur = max(0.0, clip.media_info.duration)
        is_trimmed = clip.in_point > 0.05 or (src_dur > 0.1 and clip.out_point < src_dur - 0.05)
        is_vidstab = (
            seg.clip_index not in gf_map
            and stab is not None
            and stab.engine == "vidstab"
            and seg.clip_index in trf_map
        )
        if is_trimmed or is_vidstab:
            dur_clip = max(0.1, clip.out_point - clip.in_point)
            cmd.extend(["-ss", f"{max(0.0, clip.in_point):.4f}", "-t", f"{dur_clip:.4f}"])
        pre_trimmed_indices.add(seg.clip_index)
        cmd.extend(["-i", input_src])

    next_input_idx = len(segs)

    # 2. Optional PiP input
    pip_idx: Optional[int] = None
    pip = timeline.pip_clip
    if pip is not None and pip.enabled:
        if export_settings.use_hwaccel:
            cmd.extend(["-hwaccel", "auto"])
        cmd.extend(["-i", pip.source_path])
        pip_idx = next_input_idx
        next_input_idx += 1

    # 3. Optional background MP3 / music input
    music_idx: Optional[int] = None
    if has_music and music is not None:
        if music.loop:
            cmd.extend(["-stream_loop", "-1"])
        cmd.extend(["-i", music.source_path])
        music_idx = next_input_idx
        next_input_idx += 1

    # 4. Optional raw RGBA overlay pipe on stdin (tight bounding box size ov_w x ov_h)
    overlay_idx: Optional[int] = None
    if has_overlay:
        cmd.extend(
            [
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgba",
                "-s",
                f"{ov_w}x{ov_h}",
                "-r",
                str(overlay_fps),
                "-i",
                "pipe:0",
            ]
        )
        overlay_idx = next_input_idx
        next_input_idx += 1

    # 5. Per-clip stabilization, speed, scale/crop (only when needed), fps (only when needed) & audio prep
    use_native_nv12 = (
        enc_profile.vendor in ("nvidia", "intel")
        and len(segs) == 1
        and not color_filter
    )
    clip_pix_fmt = "nv12" if use_native_nv12 else "yuv420p"

    for seg in segs:
        i = seg.clip_index
        clip = seg.clip
        assert clip.out_point is not None

        v_chain: List[str] = []
        if i not in pre_trimmed_indices:
            v_chain.append(f"trim=start={clip.in_point:.4f}:end={clip.out_point:.4f}")
        if stab is not None and i not in gf_map and stab.engine != "gyroflow":
            stab_flt = build_stabilize_video_filter(stab, trf_path=trf_map.get(i))
            if stab_flt:
                v_chain.append(stab_flt)

        if abs(clip.speed - 1.0) >= 1e-4:
            v_chain.append(f"setpts=(PTS-STARTPTS)/{clip.speed:.6f}")
        else:
            v_chain.append("setpts=PTS-STARTPTS")

        needs_scale = (
            (i in gf_map)
            or (clip.media_info.width != width)
            or (clip.media_info.height != height)
            or (clip.media_info.rotation != 0)
        )
        if needs_scale:
            v_chain.extend(
                [
                    f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=bilinear",
                    f"crop={width}:{height}",
                    "setsar=1",
                ]
            )

        needs_fps = (
            len(segs) > 1
            or abs(clip.speed - 1.0) >= 1e-4
            or clip.media_info.fps <= 0.0
            or abs(clip.media_info.fps - target_fps) >= 0.25
        )
        if needs_fps:
            v_chain.append(f"fps={target_fps}")

        if len(segs) > 1:
            v_chain.append("settb=AVTB")
        v_chain.append(f"format={clip_pix_fmt}")
        filter_parts.append(f"[{i}:v]{','.join(v_chain)}[v{i}]")

        if use_cam_audio:
            if clip.media_info.has_audio:
                a_chain: List[str] = []
                if i not in pre_trimmed_indices:
                    a_chain.append(f"atrim=start={clip.in_point:.4f}:end={clip.out_point:.4f}")
                a_chain.append("asetpts=PTS-STARTPTS")
                atempo = build_atempo_chain(clip.speed)
                if atempo:
                    a_chain.append(atempo)
                a_chain.append("aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo")
                filter_parts.append(f"[{i}:a]{','.join(a_chain)}[a{i}]")
            else:
                dur = max(0.05, clip.output_duration)
                filter_parts.append(
                    f"anullsrc=channel_layout=stereo:sample_rate=48000,atrim=duration={dur:.4f},asetpts=PTS-STARTPTS[a{i}]"
                )

    # 6. Splice clips with xfade / acrossfade (or direct concat when transition == none)
    curr_v = "v0"
    curr_a = "a0" if use_cam_audio else None

    for idx in range(1, len(segs)):
        seg = segs[idx]
        next_v = f"vx{idx}"
        if seg.effective_transition_in > 0.0 and seg.clip.transition_in != "none":
            filter_parts.append(
                f"[{curr_v}][v{idx}]xfade=transition={seg.clip.transition_in}"
                f":duration={seg.effective_transition_in:.4f}:offset={seg.xfade_offset:.4f}[{next_v}]"
            )
        else:
            filter_parts.append(f"[{curr_v}][v{idx}]concat=n=2:v=1:a=0[{next_v}]")
        curr_v = next_v

        if use_cam_audio and curr_a is not None:
            next_a = f"ax{idx}"
            if seg.effective_transition_in > 0.0 and seg.clip.transition_in != "none":
                filter_parts.append(
                    f"[{curr_a}][a{idx}]acrossfade=d={seg.effective_transition_in:.4f}:c1=tri:c2=tri[{next_a}]"
                )
            else:
                filter_parts.append(f"[{curr_a}][a{idx}]concat=n=2:v=0:a=1[{next_a}]")
            curr_a = next_a

    # 7. Colour grading / 3D LUT on main video
    if color_filter:
        filter_parts.append(f"[{curr_v}]{color_filter}[v_graded]")
        curr_v = "v_graded"

    # 8. Optional Multi-Cam PiP overlay
    if pip_idx is not None and pip is not None:
        assert pip.out_point is not None
        pip_w = max(32, (int(round(pip.width * width)) // 2) * 2)
        pip_h = max(32, (int(round(pip.height * height)) // 2) * 2)
        pip_x = max(0, min(width - pip_w, int(round(pip.x * width))))
        pip_y = max(0, min(height - pip_h, int(round(pip.y * height))))

        trim_start = pip.in_point
        pts_shift = pip.timeline_offset_s
        if pts_shift < 0.0:
            trim_start += abs(pts_shift)
            pts_shift = 0.0
        trim_end = max(trim_start + 0.05, pip.out_point)

        pip_chain = [
            f"trim=start={trim_start:.4f}:end={trim_end:.4f}",
            f"setpts=PTS-STARTPTS+{pts_shift:.4f}/TB",
            f"scale={pip_w}:{pip_h}:force_original_aspect_ratio=increase:flags=bilinear",
            f"crop={pip_w}:{pip_h}",
            f"fps={target_fps}",
        ]
        if pip.horizontal_flip:
            pip_chain.append("hflip")
        if pip.opacity < 0.999:
            pip_chain.append(f"format=rgba,colorchannelmixer=aa={pip.opacity:.3f}")
        else:
            pip_chain.append("format=yuva420p")

        filter_parts.append(f"[{pip_idx}:v]{','.join(pip_chain)}[v_pip]")
        pip_end = pts_shift + (trim_end - trim_start)
        filter_parts.append(
            f"[{curr_v}][v_pip]overlay=x={pip_x}:y={pip_y}:eof_action=pass"
            f":enable='between(t,{pts_shift:.4f},{pip_end:.4f})'[v_with_pip]"
        )
        curr_v = "v_with_pip"

    # 8b. Optional Intro / Outro video fade-in & fade-out on the ride video itself,
    #     followed by dedicated black slates BEFORE (Start Logo) and AFTER (End Logo):
    #     Sequence: [Start Logo Slate] -> [Fade In -> Ride Video -> Fade Out] -> [End Logo Slate]
    vid_fade_in = intro_outro.video_fade_in_s(video_dur) if intro_outro is not None else 0.0
    vid_fade_out = intro_outro.video_fade_out_s(video_dur) if intro_outro is not None else 0.0
    if (vid_fade_in >= 0.05 or vid_fade_out >= 0.05) and video_dur > 0.2:
        v_fades: List[str] = []
        if vid_fade_in >= 0.05:
            v_fades.append(f"fade=t=in:st=0:d={vid_fade_in:.3f}")
        if vid_fade_out >= 0.05:
            st_out = max(0.0, video_dur - vid_fade_out)
            v_fades.append(f"fade=t=out:st={st_out:.3f}:d={vid_fade_out:.3f}")
        if v_fades:
            filter_parts.append(f"[{curr_v}]{','.join(v_fades)}[v_faded]")
            curr_v = "v_faded"

    if intro_slate_s >= 0.05 or outro_slate_s >= 0.05:
        slate_fmt = clip_pix_fmt
        filter_parts.append(
            f"[{curr_v}]fps={target_fps},setsar=1,settb=AVTB,setpts=PTS-STARTPTS,format={slate_fmt}[v_main_norm]"
        )
        slate_inputs: List[str] = []
        if intro_slate_s >= 0.05:
            filter_parts.append(
                f"color=c=black:s={width}x{height}:r={target_fps}:d={intro_slate_s:.4f},"
                f"setsar=1,settb=AVTB,format={slate_fmt}[v_intro_slate]"
            )
            slate_inputs.append("[v_intro_slate]")
        slate_inputs.append("[v_main_norm]")
        if outro_slate_s >= 0.05:
            filter_parts.append(
                f"color=c=black:s={width}x{height}:r={target_fps}:d={outro_slate_s:.4f},"
                f"setsar=1,settb=AVTB,format={slate_fmt}[v_outro_slate]"
            )
            slate_inputs.append("[v_outro_slate]")
        filter_parts.append(f"{''.join(slate_inputs)}concat=n={len(slate_inputs)}:v=1:a=0[v_slated]")
        curr_v = "v_slated"

    # 9. Composite tight-bounded RGBA telemetry + intro/outro logo overlay piped from stdin
    if overlay_idx is not None:
        filter_parts.append(
            f"[{curr_v}][{overlay_idx}:v]overlay=x={ov_x}:y={ov_y}:shortest=1:eof_action=repeat:format=auto[v_out]"
        )
        curr_v = "v_out"

    # 10. GoPro audio cleanup/volume + camera intro/outro fade & slate delay + optional MP3 music mixing
    if use_cam_audio and curr_a is not None:
        cam_filters: List[str] = []
        wind_flt = build_audio_filter(color_settings.wind_noise_reduction)
        if wind_flt:
            cam_filters.append(wind_flt)
        if abs(timeline.gopro_audio_volume - 1.0) >= 0.005:
            cam_filters.append(f"volume={timeline.gopro_audio_volume:.3f}")
        if vid_fade_in >= 0.05:
            cam_filters.append(f"afade=t=in:st=0:d={vid_fade_in:.3f}")
        if vid_fade_out >= 0.05 and video_dur > 0.2:
            st_out = max(0.0, video_dur - vid_fade_out)
            cam_filters.append(f"afade=t=out:st={st_out:.3f}:d={vid_fade_out:.3f}")
        if intro_slate_s >= 0.05:
            delay_ms = int(round(intro_slate_s * 1000.0))
            cam_filters.append(f"adelay={delay_ms}|{delay_ms}")
        if outro_slate_s >= 0.05:
            cam_filters.append(f"apad=whole_dur={total_dur:.4f}")
        if cam_filters:
            filter_parts.append(f"[{curr_a}]{','.join(cam_filters)}[a_cam]")
            curr_a = "a_cam"

    if has_music and music_idx is not None and music is not None:
        music_dur = max(0.05, total_dur - music.start_offset_s)
        m_chain = [
            f"atrim=start={music.trim_in_s:.4f}:duration={music_dur:.4f}",
            "asetpts=PTS-STARTPTS",
        ]
        eff_music_in = max(music.fade_in_s, intro_outro.fade_in_s if intro_outro is not None else 0.0)
        eff_music_out = max(music.fade_out_s, intro_outro.fade_out_s if intro_outro is not None else 0.0)
        if eff_music_in > 0.05:
            fi = min(eff_music_in, music_dur * 0.45)
            m_chain.append(f"afade=t=in:st=0:d={fi:.3f}")
        if eff_music_out > 0.05 and music_dur > 0.2:
            fo = min(eff_music_out, music_dur * 0.45)
            fo_st = max(0.0, music_dur - fo)
            m_chain.append(f"afade=t=out:st={fo_st:.3f}:d={fo:.3f}")
        if abs(music.volume - 1.0) >= 0.005:
            m_chain.append(f"volume={music.volume:.3f}")
        if music.start_offset_s > 0.01:
            delay_ms = int(round(music.start_offset_s * 1000.0))
            m_chain.append(f"adelay={delay_ms}|{delay_ms}")
        m_chain.append("aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo")
        filter_parts.append(f"[{music_idx}:a]{','.join(m_chain)}[a_music]")

        if use_cam_audio and curr_a is not None:
            filter_parts.append(
                f"[{curr_a}][a_music]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,alimiter=limit=0.95[a_out]"
            )
            curr_a = "a_out"
        else:
            curr_a = "a_music"

    cmd.extend(["-filter_complex", ";".join(filter_parts)])
    cmd.extend(["-map", f"[{curr_v}]"])
    if any_out_audio and curr_a is not None:
        cmd.extend(["-map", f"[{curr_a}]"])
    else:
        cmd.append("-an")

    # 11. Dynamic vendor-specific video encoder args with source-aware bitrate sizing
    target_kbps = compute_target_bitrate_kbps(timeline, export_settings, width, height, target_fps)
    cmd.extend(
        build_encoder_args(
            export_settings.encoder_name,
            bitrate_kbps=target_kbps,
            quality_mode=export_settings.quality_mode,
        )
    )

    if any_out_audio:
        cmd.extend(["-c:a", "aac", "-b:a", "192k", "-ar", "48000"])

    if export_settings.output_path.lower().endswith(".mp4"):
        cmd.extend(["-movflags", "+faststart"])

    cmd.append(export_settings.output_path)
    return (cmd, width, height, total_dur)


def parse_ffmpeg_progress_line(line: str) -> Tuple[Optional[float], Optional[float]]:
    """Parse encoded seconds and speed multiplier from either FFmpeg -progress or stats lines.

    Handles both `out_time_us=...` / `out_time_ms=...` / `out_time=HH:MM:SS.xx`
    and classic `frame=... time=HH:MM:SS.xx speed=1.5x` lines.
    """
    enc_t: Optional[float] = None
    speed_x: Optional[float] = None

    m_us = _OUT_TIME_US_RE.search(line)
    if m_us:
        raw_us = int(m_us.group(1))
        if raw_us >= 0:
            enc_t = raw_us / 1_000_000.0

    if enc_t is None:
        m_t = _TIME_RE.search(line)
        if m_t:
            h, mn, sec = int(m_t.group(1)), int(m_t.group(2)), float(m_t.group(3))
            enc_t = h * 3600.0 + mn * 60.0 + sec

    m_s = _SPEED_RE.search(line)
    if m_s:
        try:
            speed_x = float(m_s.group(1))
        except ValueError:
            speed_x = None

    return (enc_t, speed_x)


def _format_eta(seconds: Optional[float]) -> str:
    if seconds is None or not math.isfinite(seconds) or seconds < 0.0:
        return ""
    s = int(round(seconds))
    h = s // 3600
    m = (s % 3600) // 60
    sec = s % 60
    if h > 0:
        return f"{h:d}:{m:02d}:{sec:02d}"
    return f"{m:02d}:{sec:02d}"


class VideoExporter:
    """Executes single-pass FFmpeg export with bounded RGBA producer/consumer streaming."""

    def __init__(
        self,
        timeline: Timeline,
        layout: GaugeLayout,
        color_settings: ColorGradeSettings,
        export_settings: ExportSettings,
        series: Optional[TelemetrySeries] = None,
        ffmpeg_bin: Optional[str] = None,
        stabilization: Optional[StabilizationSettings] = None,
    ) -> None:
        self.timeline = timeline
        self.layout = layout
        self.color_settings = color_settings
        self.export_settings = export_settings
        self.series = series
        self.ffmpeg_bin = ffmpeg_bin or get_ffmpeg_path()
        self.stabilization = stabilization

        self._cancel_event = threading.Event()
        self._proc: Optional[subprocess.Popen] = None
        self._proc_lock = threading.Lock()
        self._trf_map: Dict[int, Path] = {}
        self._gyroflow_clip_map: Dict[int, Path] = {}

    def cancel(self) -> None:
        """Request immediate graceful cancellation of the active export."""
        self._cancel_event.set()
        with self._proc_lock:
            proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except OSError:
                pass
            try:
                proc.terminate()
            except OSError:
                pass

    def _sample_at_timeline(self, timeline_time: float) -> Optional[TelemetrySample]:
        if self.series is None:
            return None
        mapping = self.timeline.map_timeline_time(timeline_time)
        if mapping is not None and mapping.source_utc is not None:
            return self.series.sample_at_utc(
                mapping.source_utc,
                offset_s=self.timeline.telemetry_offset_s,
                smoothing=self.layout.smoothing,
            )
        # Overlay-only or video without UTC creation_time
        return self.series.sample_at(
            timeline_time + self.timeline.telemetry_offset_s,
            smoothing=self.layout.smoothing,
        )

    def _run_single_attempt(
        self,
        settings: ExportSettings,
        progress_cb: Optional[Callable[[ExportProgress], None]] = None,
    ) -> ExportResult:
        preset = settings.resolved_preset()
        intro_outro = self.timeline.intro_outro
        has_overlay = (
            preset.mode == "overlay_only"
            or bool(self.layout.visible_gauges())
            or bool(intro_outro is not None and intro_outro.has_logos())
        )
        renderer = OverlayRenderer(layout=self.layout, series=self.series) if has_overlay else None
        est_w, est_h = settings.resolved_dimensions(self.layout, self.timeline)
        overlay_region: Optional[Tuple[int, int, int, int]] = None
        if has_overlay and renderer is not None:
            if preset.mode == "overlay_only":
                overlay_region = (0, 0, est_w, est_h)
            else:
                overlay_region = renderer.compute_overlay_bounds(
                    est_w, est_h, intro_outro=intro_outro
                )

        cmd, width, height, total_dur = build_ffmpeg_command(
            timeline=self.timeline,
            color_settings=self.color_settings,
            export_settings=settings,
            layout=self.layout,
            has_overlay=has_overlay,
            ffmpeg_bin=self.ffmpeg_bin,
            stabilization=self.stabilization,
            stabilization_trf_map=self._trf_map,
            gyroflow_clip_map=self._gyroflow_clip_map,
            overlay_region=overlay_region,
        )

        out_path = Path(settings.output_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        logger.info("Starting FFmpeg export (%s): %s", settings.encoder_name, " ".join(cmd))

        start_wall = time.monotonic()
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE if has_overlay else subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            bufsize=0,
            **_subprocess_no_window_kwargs(),
        )
        with self._proc_lock:
            self._proc = proc

        stderr_lines: List[str] = []
        stderr_done = threading.Event()

        def _stderr_reader() -> None:
            """Read stderr in raw chunks splitting on both CR and LF for live FFmpeg progress."""
            assert proc.stderr is not None
            buf = b""
            last_speed = 0.0
            last_enc_t = 0.0
            last_emit_wall = 0.0

            def _handle_line(line: str) -> None:
                nonlocal last_speed, last_enc_t, last_emit_wall
                if not line:
                    return
                # Keep non-progress diagnostic lines for error reporting
                if not line.startswith(
                    ("frame=", "fps=", "stream_", "bitrate=", "total_size=", "out_time", "dup_frames=", "drop_frames=", "speed=", "progress=")
                ):
                    stderr_lines.append(line)
                    if len(stderr_lines) > 250:
                        del stderr_lines[:50]

                if progress_cb is None or total_dur <= 0.0:
                    return

                enc_t, spd = parse_ffmpeg_progress_line(line)
                if spd is not None and spd > 0.0:
                    last_speed = spd
                if enc_t is not None and enc_t >= last_enc_t:
                    last_enc_t = enc_t
                    now = time.monotonic()
                    if now - last_emit_wall >= 0.15 or enc_t >= total_dur * 0.99:
                        last_emit_wall = now
                        frac = max(0.0, min(0.99, last_enc_t / total_dur))
                        elapsed = now - start_wall
                        eta: Optional[float] = None
                        if last_speed > 0.02:
                            eta = max(0.0, (total_dur - last_enc_t) / last_speed)
                        elif frac > 0.02:
                            eta = max(0.0, elapsed * (1.0 - frac) / frac)
                        eta_txt = f"  |  ETA {_format_eta(eta)}" if eta is not None else ""
                        progress_cb(
                            ExportProgress(
                                fraction=frac,
                                elapsed_s=elapsed,
                                encoded_time_s=last_enc_t,
                                total_duration_s=total_dur,
                                speed_x=last_speed,
                                status_text=f"Encoding ({settings.encoder_name}) {frac * 100:.1f}%{eta_txt}",
                                eta_s=eta,
                            )
                        )

            try:
                while True:
                    chunk = proc.stderr.read(2048)
                    if not chunk:
                        break
                    buf += chunk
                    # Split on both \r and \n so FFmpeg progress updates never stall
                    while True:
                        idx_r = buf.find(b"\r")
                        idx_n = buf.find(b"\n")
                        if idx_r == -1 and idx_n == -1:
                            break
                        if idx_r == -1:
                            cut = idx_n
                        elif idx_n == -1:
                            cut = idx_r
                        else:
                            cut = min(idx_r, idx_n)
                        raw_line = buf[:cut]
                        buf = buf[cut + 1 :]
                        _handle_line(raw_line.decode("utf-8", errors="replace").strip())
                if buf:
                    _handle_line(buf.decode("utf-8", errors="replace").strip())
            finally:
                stderr_done.set()

        stderr_thread = threading.Thread(target=_stderr_reader, name="ffmpeg-stderr", daemon=True)
        stderr_thread.start()

        pipe_error: List[str] = []

        if has_overlay and renderer is not None:
            overlay_fps = max(1, int(settings.overlay_fps))
            video_dur = self.timeline.total_duration()
            intro_slate_s = self.timeline.intro_slate_duration()
            # Render 1 extra pad frame so overlay never runs short at clip end
            total_overlay_frames = max(1, int(math.ceil(total_dur * overlay_fps)) + 1)
            frame_queue: queue.Queue[Optional[bytes]] = queue.Queue(maxsize=16)

            def _producer() -> None:
                try:
                    for frame_idx in range(total_overlay_frames):
                        if self._cancel_event.is_set() or proc.poll() is not None:
                            break
                        t_sec = frame_idx / float(overlay_fps)
                        ride_t = max(0.0, min(video_dur, t_sec - intro_slate_s))
                        sample = self._sample_at_timeline(ride_t)
                        raw_bytes = renderer.render_region_bytes(
                            sample,
                            width,
                            height,
                            region=overlay_region,
                            intro_outro=intro_outro,
                            timeline_time_s=t_sec,
                            total_duration_s=video_dur,
                        )
                        while not self._cancel_event.is_set() and proc.poll() is None:
                            try:
                                frame_queue.put(raw_bytes, timeout=0.1)
                                break
                            except queue.Full:
                                continue
                except Exception as exc:
                    pipe_error.append(f"Overlay renderer error: {exc}")
                    logger.exception("Overlay producer crashed")
                finally:
                    while True:
                        try:
                            frame_queue.put(None, timeout=0.1)
                            break
                        except queue.Full:
                            if self._cancel_event.is_set() or proc.poll() is not None:
                                break

            def _consumer() -> None:
                assert proc.stdin is not None
                try:
                    while True:
                        item = frame_queue.get()
                        if item is None:
                            break
                        if self._cancel_event.is_set():
                            break
                        try:
                            proc.stdin.write(item)
                        except (BrokenPipeError, OSError):
                            break
                finally:
                    try:
                        proc.stdin.flush()
                    except OSError:
                        pass
                    try:
                        proc.stdin.close()
                    except OSError:
                        pass

            prod_t = threading.Thread(target=_producer, name="overlay-producer", daemon=True)
            cons_t = threading.Thread(target=_consumer, name="overlay-consumer", daemon=True)
            prod_t.start()
            cons_t.start()
            prod_t.join()
            cons_t.join()

        rc = proc.wait()
        stderr_thread.join(timeout=5.0)
        with self._proc_lock:
            self._proc = None

        stderr_text = "\n".join(stderr_lines)

        if self._cancel_event.is_set():
            return ExportResult(
                success=False,
                output_path=settings.output_path,
                encoder_used=settings.encoder_name,
                cancelled=True,
                error_message="Export cancelled by user.",
                stderr_tail=stderr_text[-1500:],
            )

        if rc != 0 or pipe_error:
            err_msg = pipe_error[0] if pipe_error else f"FFmpeg exited with code {rc}"
            log_ffmpeg_failure(cmd, rc, stderr_text, context=f"Export failed ({settings.encoder_name})")
            return ExportResult(
                success=False,
                output_path=settings.output_path,
                encoder_used=settings.encoder_name,
                error_message=err_msg,
                stderr_tail=stderr_text[-2000:],
            )

        if progress_cb is not None:
            progress_cb(
                ExportProgress(
                    fraction=1.0,
                    elapsed_s=time.monotonic() - start_wall,
                    encoded_time_s=total_dur,
                    total_duration_s=total_dur,
                    speed_x=0.0,
                    status_text="Export complete",
                    eta_s=0.0,
                )
            )

        return ExportResult(
            success=True,
            output_path=settings.output_path,
            encoder_used=settings.encoder_name,
        )

    def _prepare_stabilization(
        self,
        progress_cb: Optional[Callable[[ExportProgress], None]] = None,
    ) -> Optional[ExportResult]:
        """Run Pass 1 stabilization (Gyroflow CLI render or vidstabdetect) for uncached clips."""
        preset = self.export_settings.resolved_preset()
        if preset.mode != "video" or self.stabilization is None or not self.stabilization.enabled:
            return None

        segs = self.timeline.segments()
        n = len(segs)
        total_dur = self.timeline.total_duration()
        start_wall = time.monotonic()

        # Mode A: Gyroflow CLI (GoPro GPMF gyroscope + lens profile + horizon lock)
        if self.stabilization.engine == "gyroflow":
            if has_gyroflow(self.stabilization.gyroflow_custom_bin):
                done_by_src: Dict[str, Path] = {}
                for idx, seg in enumerate(segs):
                    if self._cancel_event.is_set():
                        return ExportResult(
                            success=False,
                            output_path=self.export_settings.output_path,
                            encoder_used=self.export_settings.encoder_name,
                            cancelled=True,
                            error_message="Export cancelled during Gyroflow stabilization.",
                        )
                    clip = seg.clip
                    if clip.source_path in done_by_src:
                        self._gyroflow_clip_map[seg.clip_index] = done_by_src[clip.source_path]
                        continue

                    def _gf_prog(frac: float, label: str, c_idx: int = idx) -> None:
                        if progress_cb is not None:
                            overall = (c_idx + frac) / float(max(1, n))
                            progress_cb(
                                ExportProgress(
                                    fraction=overall * 0.45,
                                    elapsed_s=time.monotonic() - start_wall,
                                    encoded_time_s=0.0,
                                    total_duration_s=total_dur,
                                    speed_x=0.0,
                                    status_text=f"Pass 1/2 (Gyroflow {c_idx + 1}/{n}): {label}",
                                )
                            )

                    try:
                        gf_path = stabilize_clip_gyroflow(
                            source_path=clip.source_path,
                            settings=self.stabilization,
                            source_bitrate_kbps=clip.media_info.effective_bitrate_kbps,
                            source_width=clip.media_info.width,
                            source_height=clip.media_info.height,
                            progress_cb=_gf_prog,
                            cancel_check=self._cancel_event.is_set,
                        )
                        done_by_src[clip.source_path] = gf_path
                        self._gyroflow_clip_map[seg.clip_index] = gf_path
                    except Exception as exc:
                        if self._cancel_event.is_set():
                            return ExportResult(
                                success=False,
                                output_path=self.export_settings.output_path,
                                encoder_used=self.export_settings.encoder_name,
                                cancelled=True,
                                error_message="Export cancelled by user.",
                            )
                        return ExportResult(
                            success=False,
                            output_path=self.export_settings.output_path,
                            encoder_used=self.export_settings.encoder_name,
                            error_message=f"Gyroflow stabilization failed: {exc}",
                            stderr_tail=str(exc),
                        )
                return None

            logger.warning(
                "Gyroflow executable not found; falling back to 2-pass FFmpeg vidstab for export."
            )
            self.stabilization = StabilizationSettings.from_dict(self.stabilization.to_dict())
            self.stabilization.engine = "vidstab"

        # Mode B: FFmpeg 2-pass vidstab / 1-pass deshake
        has_vidstab, has_deshake = probe_stabilization_support(self.ffmpeg_bin)
        if self.stabilization.engine == "vidstab" and not has_vidstab:
            if has_deshake:
                logger.warning("vidstab filter unavailable in FFmpeg; falling back to 1-pass deshake.")
                self.stabilization = StabilizationSettings.from_dict(self.stabilization.to_dict())
                self.stabilization.engine = "deshake"
                return None
            logger.warning("Neither vidstab nor deshake available; disabling stabilization.")
            self.stabilization = StabilizationSettings(enabled=False)
            return None

        if self.stabilization.engine != "vidstab":
            return None

        for idx, seg in enumerate(segs):
            if self._cancel_event.is_set():
                return ExportResult(
                    success=False,
                    output_path=self.export_settings.output_path,
                    encoder_used=self.export_settings.encoder_name,
                    cancelled=True,
                    error_message="Export cancelled during stabilization analysis.",
                )
            clip = seg.clip
            assert clip.out_point is not None

            def _clip_prog(frac: float, c_idx: int = idx) -> None:
                if progress_cb is not None:
                    overall = (c_idx + frac) / float(max(1, n))
                    progress_cb(
                        ExportProgress(
                            fraction=overall * 0.35,  # Pass 1 occupies 0..35%, Pass 2 occupies 35..100%
                            elapsed_s=time.monotonic() - start_wall,
                            encoded_time_s=0.0,
                            total_duration_s=total_dur,
                            speed_x=0.0,
                            status_text=f"Pass 1/2: Stabilizing clip {c_idx + 1}/{n} ({frac * 100:.0f}%)",
                        )
                    )

            try:
                trf_path = analyze_clip_stabilization(
                    source_path=clip.source_path,
                    in_point=clip.in_point,
                    out_point=clip.out_point,
                    settings=self.stabilization,
                    ffmpeg_bin=self.ffmpeg_bin,
                    progress_cb=_clip_prog,
                    cancel_check=self._cancel_event.is_set,
                )
                self._trf_map[seg.clip_index] = trf_path
            except Exception as exc:
                if self._cancel_event.is_set():
                    return ExportResult(
                        success=False,
                        output_path=self.export_settings.output_path,
                        encoder_used=self.export_settings.encoder_name,
                        cancelled=True,
                        error_message="Export cancelled by user.",
                    )
                return ExportResult(
                    success=False,
                    output_path=self.export_settings.output_path,
                    encoder_used=self.export_settings.encoder_name,
                    error_message=f"Stabilization Pass 1 failed: {exc}",
                    stderr_tail=str(exc),
                )
        return None

    def run(
        self,
        progress_cb: Optional[Callable[[ExportProgress], None]] = None,
        fallback_confirm_cb: Optional[Callable[[str, str], bool]] = None,
    ) -> ExportResult:
        """Run export (with optional Gyroflow or vidstab Pass 1) and automatic GPU-to-libx264 fallback."""
        stab_err = self._prepare_stabilization(progress_cb=progress_cb)
        if stab_err is not None:
            return stab_err

        had_2pass = bool(self._trf_map or self._gyroflow_clip_map)
        pass1_weight = 0.45 if self._gyroflow_clip_map else 0.35

        def _mapped_progress(prog: ExportProgress) -> None:
            if progress_cb is None:
                return
            if had_2pass and prog.fraction < 1.0:
                remapped = pass1_weight + prog.fraction * (1.0 - pass1_weight)
                progress_cb(
                    ExportProgress(
                        fraction=remapped,
                        elapsed_s=prog.elapsed_s,
                        encoded_time_s=prog.encoded_time_s,
                        total_duration_s=prog.total_duration_s,
                        speed_x=prog.speed_x,
                        status_text=f"Pass 2/2: {prog.status_text}",
                        eta_s=prog.eta_s,
                    )
                )
            else:
                progress_cb(prog)

        result = self._run_single_attempt(self.export_settings, progress_cb=_mapped_progress)
        if result.success or result.cancelled:
            return result

        preset = self.export_settings.resolved_preset()
        profile = get_encoder_profile(self.export_settings.encoder_name)
        can_fallback = (
            preset.mode == "video"
            and (profile.is_hardware or self.export_settings.use_hwaccel)
            and self.export_settings.encoder_name != "libx264"
        )
        if not can_fallback:
            return result

        should_fallback = self.export_settings.auto_fallback_to_cpu
        if fallback_confirm_cb is not None:
            should_fallback = fallback_confirm_cb(
                self.export_settings.encoder_name,
                result.stderr_tail or result.error_message,
            )

        if not should_fallback:
            return result

        logger.warning(
            "Hardware encoder '%s' failed; retrying export with CPU fallback (libx264).",
            self.export_settings.encoder_name,
        )
        if progress_cb is not None:
            progress_cb(
                ExportProgress(
                    fraction=0.0,
                    elapsed_s=0.0,
                    encoded_time_s=0.0,
                    total_duration_s=self.timeline.total_duration(),
                    speed_x=0.0,
                    status_text=f"{self.export_settings.encoder_name} failed — falling back to libx264...",
                )
            )

        fallback_settings = ExportSettings(
            output_path=self.export_settings.output_path,
            preset_id=self.export_settings.preset_id,
            encoder_name="libx264",
            quality_mode=self.export_settings.quality_mode,
            overlay_fps=self.export_settings.overlay_fps,
            use_hwaccel=False,
            auto_fallback_to_cpu=False,
            custom_width=self.export_settings.custom_width,
            custom_height=self.export_settings.custom_height,
            custom_fps=self.export_settings.custom_fps,
            overlay_only_duration_s=self.export_settings.overlay_only_duration_s,
        )
        fallback_result = self._run_single_attempt(fallback_settings, progress_cb=progress_cb)
        fallback_result.used_cpu_fallback = True
        return fallback_result
