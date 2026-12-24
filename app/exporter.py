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
from app.paths import get_ffmpeg_path
from app.timeline import Timeline
from app.video_probe import build_encoder_args, get_encoder_profile

logger = logging.getLogger(__name__)

_TIME_RE = re.compile(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)")
_SPEED_RE = re.compile(r"speed=\s*([0-9.]+)x")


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


EXPORT_PRESETS: Dict[str, ExportPreset] = {
    "youtube_1080p60": ExportPreset(
        id="youtube_1080p60",
        name="YouTube 1080p60 (16:9)",
        width=1920,
        height=1080,
        fps=60,
        bitrate_kbps=16000,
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
        bitrate_kbps=28000,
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
        bitrate_kbps=48000,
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
        bitrate_kbps=10000,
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
        bitrate_kbps=16000,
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
        bitrate_kbps=12000,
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
        bitrate_kbps=8000,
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
    overlay_fps: int = 15  # 10, 15, or 30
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

    def resolved_dimensions(self, layout: Optional[GaugeLayout] = None) -> Tuple[int, int]:
        preset = self.resolved_preset()
        if self.custom_width and self.custom_height:
            return (self.custom_width, self.custom_height)
        if preset.mode == "overlay_only" and layout and layout.aspect_ratio == "9:16":
            return (1080, 1920)
        return (preset.width, preset.height)

    def resolved_fps(self) -> int:
        preset = self.resolved_preset()
        if self.custom_fps:
            return max(1, int(self.custom_fps))
        if preset.mode == "overlay_only":
            return max(1, int(self.overlay_fps))
        return preset.fps

    def to_dict(self) -> dict:
        return {
            "output_path": self.output_path,
            "preset_id": self.preset_id,
            "encoder_name": self.encoder_name,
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
) -> Tuple[List[str], int, int, float]:
    """Build a complete single-pass FFmpeg command line.

    Returns (cmd_args, width, height, total_duration_s).
    """
    preset = export_settings.resolved_preset()
    width, height = export_settings.resolved_dimensions(layout)
    target_fps = export_settings.resolved_fps()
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
                    "24",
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

    # Mode 2: Full single-pass video + timeline splice + PiP + grading + audio + RGBA overlay pipe
    segs = timeline.segments()
    if not segs:
        raise ValueError("Cannot export video: timeline has no clips.")

    total_dur = timeline.total_duration()
    any_audio = any(seg.clip.media_info.has_audio for seg in segs)

    cmd = [ffmpeg, "-y", "-hide_banner"]
    filter_parts: List[str] = []

    # 1. Add primary clip inputs
    for seg in segs:
        if export_settings.use_hwaccel:
            cmd.extend(["-hwaccel", "auto"])
        cmd.extend(["-i", seg.clip.source_path])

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

    # 3. Optional raw RGBA overlay pipe on stdin
    overlay_idx: Optional[int] = None
    if has_overlay:
        cmd.extend(
            [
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
            ]
        )
        overlay_idx = next_input_idx
        next_input_idx += 1

    # 4. Per-clip trim, speed, scale/crop, fps, timebase & audio prep
    for seg in segs:
        i = seg.clip_index
        clip = seg.clip
        assert clip.out_point is not None

        v_chain = [
            f"trim=start={clip.in_point:.4f}:end={clip.out_point:.4f}",
            f"setpts=(PTS-STARTPTS)/{clip.speed:.6f}",
            f"scale={width}:{height}:force_original_aspect_ratio=increase",
            f"crop={width}:{height}",
            "setsar=1",
            f"fps={target_fps}",
            "settb=AVTB",
            "format=yuv420p",
        ]
        filter_parts.append(f"[{i}:v]{','.join(v_chain)}[v{i}]")

        if any_audio:
            if clip.media_info.has_audio:
                a_chain = [
                    f"atrim=start={clip.in_point:.4f}:end={clip.out_point:.4f}",
                    "asetpts=PTS-STARTPTS",
                ]
                atempo = build_atempo_chain(clip.speed)
                if atempo:
                    a_chain.append(atempo)
                a_chain.append("aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo")
                filter_parts.append(f"[{i}:a]{','.join(a_chain)}[a{i}]")
            else:
                # Generate clean silence matching clip output duration so acrossfade never fails
                dur = max(0.05, clip.output_duration)
                filter_parts.append(
                    f"anullsrc=channel_layout=stereo:sample_rate=48000,atrim=duration={dur:.4f},asetpts=PTS-STARTPTS[a{i}]"
                )

    # 5. Splice clips with xfade / acrossfade (or direct concat when transition == none)
    curr_v = "v0"
    curr_a = "a0" if any_audio else None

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

        if any_audio and curr_a is not None:
            next_a = f"ax{idx}"
            if seg.effective_transition_in > 0.0 and seg.clip.transition_in != "none":
                filter_parts.append(
                    f"[{curr_a}][a{idx}]acrossfade=d={seg.effective_transition_in:.4f}:c1=tri:c2=tri[{next_a}]"
                )
            else:
                filter_parts.append(f"[{curr_a}][a{idx}]concat=n=2:v=0:a=1[{next_a}]")
            curr_a = next_a

    # 6. Colour grading / 3D LUT on main video
    color_filter = build_video_filter(color_settings)
    if color_filter:
        filter_parts.append(f"[{curr_v}]{color_filter}[v_graded]")
        curr_v = "v_graded"

    # 7. Optional Multi-Cam PiP overlay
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
            f"scale={pip_w}:{pip_h}:force_original_aspect_ratio=increase",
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

    # 8. Composite RGBA telemetry overlay piped from stdin
    if overlay_idx is not None:
        filter_parts.append(
            f"[{curr_v}][{overlay_idx}:v]overlay=x=0:y=0:shortest=1:eof_action=repeat[v_out]"
        )
        curr_v = "v_out"

    # 9. Optional wind-noise audio cleanup
    if any_audio and curr_a is not None:
        audio_filter = build_audio_filter(color_settings.wind_noise_reduction)
        if audio_filter:
            filter_parts.append(f"[{curr_a}]{audio_filter}[a_out]")
            curr_a = "a_out"

    cmd.extend(["-filter_complex", ";".join(filter_parts)])
    cmd.extend(["-map", f"[{curr_v}]"])
    if any_audio and curr_a is not None:
        cmd.extend(["-map", f"[{curr_a}]"])
    else:
        cmd.append("-an")

    # 10. Dynamic vendor-specific video encoder args
    cmd.extend(build_encoder_args(export_settings.encoder_name, bitrate_kbps=preset.bitrate_kbps))

    if any_audio:
        cmd.extend(["-c:a", "aac", "-b:a", "320k", "-ar", "48000"])

    if export_settings.output_path.lower().endswith(".mp4"):
        cmd.extend(["-movflags", "+faststart"])

    cmd.append(export_settings.output_path)
    return (cmd, width, height, total_dur)


def _parse_ffmpeg_time_seconds(line: str) -> Optional[float]:
    m = _TIME_RE.search(line)
    if not m:
        return None
    h, mn, sec = int(m.group(1)), int(m.group(2)), float(m.group(3))
    return h * 3600.0 + mn * 60.0 + sec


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
    ) -> None:
        self.timeline = timeline
        self.layout = layout
        self.color_settings = color_settings
        self.export_settings = export_settings
        self.series = series
        self.ffmpeg_bin = ffmpeg_bin or get_ffmpeg_path()

        self._cancel_event = threading.Event()
        self._proc: Optional[subprocess.Popen] = None
        self._proc_lock = threading.Lock()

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
        has_overlay = preset.mode == "overlay_only" or bool(self.layout.visible_gauges())
        cmd, width, height, total_dur = build_ffmpeg_command(
            timeline=self.timeline,
            color_settings=self.color_settings,
            export_settings=settings,
            layout=self.layout,
            has_overlay=has_overlay,
            ffmpeg_bin=self.ffmpeg_bin,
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
            assert proc.stderr is not None
            try:
                for raw in iter(proc.stderr.readline, b""):
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    stderr_lines.append(line)
                    if len(stderr_lines) > 250:
                        del stderr_lines[:50]
                    if progress_cb is not None and total_dur > 0.0:
                        enc_t = _parse_ffmpeg_time_seconds(line)
                        if enc_t is not None:
                            sm = _SPEED_RE.search(line)
                            spd = float(sm.group(1)) if sm else 0.0
                            frac = max(0.0, min(0.99, enc_t / total_dur))
                            progress_cb(
                                ExportProgress(
                                    fraction=frac,
                                    elapsed_s=time.monotonic() - start_wall,
                                    encoded_time_s=enc_t,
                                    total_duration_s=total_dur,
                                    speed_x=spd,
                                    status_text=f"Encoding ({settings.encoder_name}) {frac * 100:.1f}%",
                                )
                            )
            finally:
                stderr_done.set()

        stderr_thread = threading.Thread(target=_stderr_reader, name="ffmpeg-stderr", daemon=True)
        stderr_thread.start()

        pipe_error: List[str] = []

        if has_overlay:
            overlay_fps = max(1, int(settings.overlay_fps))
            # Render 1 extra pad frame so overlay never runs short at clip end
            total_overlay_frames = max(1, int(math.ceil(total_dur * overlay_fps)) + 1)
            frame_queue: queue.Queue[Optional[bytes]] = queue.Queue(maxsize=8)
            renderer = OverlayRenderer(layout=self.layout, series=self.series)

            def _producer() -> None:
                try:
                    for frame_idx in range(total_overlay_frames):
                        if self._cancel_event.is_set() or proc.poll() is not None:
                            break
                        t_sec = frame_idx / float(overlay_fps)
                        sample = self._sample_at_timeline(t_sec)
                        raw_bytes = renderer.render_frame_bytes(sample, width, height)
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
                )
            )

        return ExportResult(
            success=True,
            output_path=settings.output_path,
            encoder_used=settings.encoder_name,
        )

    def run(
        self,
        progress_cb: Optional[Callable[[ExportProgress], None]] = None,
        fallback_confirm_cb: Optional[Callable[[str, str], bool]] = None,
    ) -> ExportResult:
        """Run export; if a hardware encoder fails at runtime, fall back to libx264."""
        result = self._run_single_attempt(self.export_settings, progress_cb=progress_cb)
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
