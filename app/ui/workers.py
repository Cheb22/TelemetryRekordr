"""Background Qt worker threads and runnables for streaming preview, scrubbing, grading, thumbnails, and export."""

from __future__ import annotations

import hashlib
import logging
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import List, Optional, Tuple

from PySide6.QtCore import QObject, QPointF, QRectF, QRunnable, QThread, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath

from app.color_grader import ColorGradeSettings, apply_preview_grade_qimage
from app.exporter import ExportProgress, ExportResult, ExportSettings, VideoExporter
from app.fit_parser import TelemetrySeries
from app.gauge_layout import GaugeLayout
from app.highlights import HighlightReelConfig, HighlightReelResult, generate_highlights_reel
from app.paths import get_ffmpeg_path, get_thumbnail_cache_dir, has_gyroflow
from app.stabilizer import (
    ShakeReport,
    StabilizationSettings,
    analyze_clip_stabilization,
    analyze_trf_shakiness,
    detect_clip_shakiness,
    get_gyroflow_cache_path,
    probe_stabilization_support,
    stabilize_clip_gyroflow,
)
from app.timeline import PipClip, Timeline, TransitionBlend
from app.video_probe import EncoderProfile, probe_available_encoders

logger = logging.getLogger(__name__)


def _no_window_kwargs() -> dict:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def _even(n: int) -> int:
    return max(2, (int(n) // 2) * 2)


def decode_video_frame(
    video_path: str,
    timestamp_s: float,
    target_w: int,
    target_h: int,
    hflip: bool = False,
    ffmpeg_bin: Optional[str] = None,
) -> Optional[QImage]:
    """Decode a single RGB24 video frame at <=720p via FFmpeg stdout pipe (no disk writes)."""
    w = _even(target_w)
    h = _even(target_h)
    vf_parts = [
        f"scale={w}:{h}:force_original_aspect_ratio=increase",
        f"crop={w}:{h}",
    ]
    if hflip:
        vf_parts.append("hflip")

    cmd = [
        ffmpeg_bin or get_ffmpeg_path(),
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{max(0.0, timestamp_s):.3f}",
        "-i",
        video_path,
        "-frames:v",
        "1",
        "-vf",
        ",".join(vf_parts),
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "pipe:1",
    ]
    expected_bytes = w * h * 3
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            check=False,
            timeout=12,
            **_no_window_kwargs(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Preview decode error for %s: %s", video_path, exc)
        return None

    if proc.returncode != 0 or len(proc.stdout) < expected_bytes:
        err = proc.stderr.decode("utf-8", errors="replace").strip() if proc.stderr else ""
        if err:
            logger.warning("Preview frame decode failed (%s @ %.2fs): %s", Path(video_path).name, timestamp_s, err)
        return None

    img = QImage(proc.stdout[:expected_bytes], w, h, w * 3, QImage.Format_RGB888)
    return img.copy()


def blend_transition_frames(
    outgoing: QImage,
    incoming: QImage,
    transition: str,
    progress: float,
) -> QImage:
    """Blend outgoing and incoming frames to preview clip transitions while scrubbing."""
    p = max(0.0, min(1.0, float(progress)))
    if p <= 0.001:
        return outgoing.copy()
    if p >= 0.999:
        return incoming.copy()

    w = outgoing.width()
    h = outgoing.height()
    result = QImage(w, h, QImage.Format_RGB888)
    result.fill(QColor(0, 0, 0))

    painter = QPainter(result)
    painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

    if transition == "fadeblack":
        if p < 0.5:
            painter.setOpacity(1.0 - p * 2.0)
            painter.drawImage(0, 0, outgoing)
        else:
            painter.setOpacity((p - 0.5) * 2.0)
            painter.drawImage(0, 0, incoming)
    elif transition in ("wipeleft", "smoothleft"):
        split = int(round(w * (1.0 - p)))
        painter.drawImage(QRectF(0, 0, split, h), outgoing, QRectF(0, 0, split, h))
        painter.drawImage(QRectF(split, 0, w - split, h), incoming, QRectF(split, 0, w - split, h))
    elif transition in ("wiperight", "smoothright"):
        split = int(round(w * p))
        painter.drawImage(QRectF(0, 0, split, h), incoming, QRectF(0, 0, split, h))
        painter.drawImage(QRectF(split, 0, w - split, h), outgoing, QRectF(split, 0, w - split, h))
    elif transition == "circleopen":
        painter.drawImage(0, 0, outgoing)
        max_r = ((w * 0.5) ** 2 + (h * 0.5) ** 2) ** 0.5
        cur_r = max_r * p
        clip_path = QPainterPath()
        clip_path.addEllipse(QPointF(w * 0.5, h * 0.5), cur_r, cur_r)
        painter.setClipPath(clip_path)
        painter.drawImage(0, 0, incoming)
    else:
        # fade / dissolve default crossfade
        painter.drawImage(0, 0, outgoing)
        painter.setOpacity(p)
        painter.drawImage(0, 0, incoming)

    painter.end()
    return result


def build_preview_stream_command(
    timeline: Timeline,
    start_time_s: float,
    width: int,
    height: int,
    fps: int = 24,
    ffmpeg_bin: Optional[str] = None,
    stabilization: Optional[StabilizationSettings] = None,
) -> Tuple[List[str], int, int, float]:
    """Build a fast instant-seek FFmpeg streaming preview command from `start_time_s`.

    Uses `-ss` before `-i` on each clip so playback starts immediately even on large 4K GoPro files,
    while preserving trims, per-clip speeds, real `xfade` transitions, optional stabilization, and PiP.

    Returns (cmd, stream_w, stream_h, remaining_duration_s).
    """
    w = _even(width)
    h = _even(height)
    target_fps = max(10, min(30, int(fps)))
    segs = timeline.segments()
    if not segs:
        raise ValueError("Cannot stream preview: timeline has no clips.")

    video_dur = timeline.total_duration()
    intro_slate_s = timeline.intro_slate_duration()
    outro_slate_s = timeline.outro_slate_duration()
    total_out_dur = timeline.output_duration()
    start_out = max(0.0, min(float(start_time_s), max(0.0, total_out_dur - 0.05)))
    remaining_dur = max(0.05, total_out_dur - start_out)

    rem_intro = max(0.0, intro_slate_s - start_out)
    start_t = max(0.0, start_out - intro_slate_s)
    rem_vid = max(0.0, video_dur - start_t)
    outro_elapsed = max(0.0, start_out - (intro_slate_s + video_dur))
    rem_outro = max(0.0, outro_slate_s - outro_elapsed)

    # If playhead is already inside the post-video End Logo slate, stream pure black for remaining_dur
    if rem_vid <= 0.02:
        cmd_black = [
            ffmpeg_bin or get_ffmpeg_path(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=c=black:s={w}x{h}:r={target_fps}:d={remaining_dur:.4f}",
            "-an",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ]
        return (cmd_black, w, h, remaining_dur)

    # Select clips still active after video start_t
    active = [seg for seg in segs if seg.timeline_end > start_t + 0.02]
    if not active:
        active = [segs[-1]]

    stab = stabilization if (stabilization is not None and stabilization.enabled) else None

    cmd: List[str] = [
        ffmpeg_bin or get_ffmpeg_path(),
        "-hide_banner",
        "-loglevel",
        "error",
    ]
    filter_parts: List[str] = []
    clip_rem_durs: List[float] = []

    for idx, seg in enumerate(active):
        clip = seg.clip
        assert clip.out_point is not None
        skip_out = max(0.0, start_t - seg.timeline_start)
        src_start = clip.in_point + skip_out * clip.speed
        src_start = max(clip.in_point, min(src_start, max(clip.in_point, clip.out_point - 0.05)))
        src_dur = max(0.05, clip.out_point - src_start)
        out_dur = src_dur / clip.speed
        clip_rem_durs.append(out_dur)

        # If Gyroflow already stabilized & cached this clip, stream directly from the Gyroflow output!
        src_for_preview = clip.source_path
        already_gyroflow = False
        if stab is not None and stab.engine == "gyroflow":
            gf_cached = get_gyroflow_cache_path(clip.source_path, stab)
            if gf_cached.is_file() and gf_cached.stat().st_size > 16_384:
                src_for_preview = str(gf_cached)
                already_gyroflow = True

        # Fast keyframe seek before -i + read only the needed span
        cmd.extend(["-ss", f"{src_start:.4f}", "-t", f"{src_dur:.4f}", "-i", src_for_preview])

        # Downscale & cap preview fps FIRST (12-20x faster than filtering full 4K/60fps),
        # and normalize pixel format to yuv420p for 10-bit HEVC / yuvj420p compatibility.
        v_chain: List[str] = [
            f"setpts=(PTS-STARTPTS)/{clip.speed:.6f}",
            f"fps={target_fps}",
            f"scale={w}:{h}:force_original_aspect_ratio=increase",
            f"crop={w}:{h}",
            "setsar=1",
            "format=yuv420p",
        ]
        if stab is not None and not already_gyroflow:
            # Lightweight real-time preview stabilization on the already-downscaled preview stream.
            # FFmpeg's deshake filter strictly requires rx/ry to be multiples of 16 (16, 32, 48, 64).
            # Full-resolution Gyroflow CLI or 2-pass vidstabtransform is applied during pre-render / export.
            rx = 32 if stab.shakiness >= 8 else 16
            v_chain.append(f"deshake=rx={rx}:ry={rx}:edge=mirror")
            if stab.zoom > 0:
                z = 1.0 + (stab.zoom / 100.0)
                v_chain.append(f"crop=iw/{z:.3f}:ih/{z:.3f}")
                v_chain.append(f"scale={w}:{h}")
                v_chain.append("setsar=1")
            if stab.sharpen:
                v_chain.append("unsharp=3:3:0.5:3:3:0.25")
        v_chain.append("settb=AVTB")
        filter_parts.append(f"[{idx}:v]{','.join(v_chain)}[v{idx}]")

    next_input_idx = len(active)

    # Optional PiP stream
    pip_idx: Optional[int] = None
    pip = timeline.pip_clip
    if pip is not None and pip.enabled:
        assert pip.out_point is not None
        pip_timeline_start = pip.timeline_offset_s
        pip_timeline_end = pip.timeline_offset_s + max(0.05, pip.out_point - pip.in_point)
        if pip_timeline_end > start_t + 0.02:
            rel_start = pip_timeline_start - start_t
            pip_src_start = pip.in_point
            pts_shift = rel_start
            if pts_shift < 0.0:
                pip_src_start += abs(pts_shift)
                pts_shift = 0.0
            pip_src_dur = max(0.05, pip.out_point - pip_src_start)
            cmd.extend(["-ss", f"{pip_src_start:.4f}", "-t", f"{pip_src_dur:.4f}", "-i", pip.source_path])
            pip_idx = next_input_idx
            next_input_idx += 1

    # Splice active clips with real FFmpeg xfade transitions
    curr_v = "v0"
    accum_dur = clip_rem_durs[0]

    for idx in range(1, len(active)):
        seg = active[idx]
        next_v = f"vx{idx}"
        rel_offset = max(0.0, seg.xfade_offset - start_t)
        curr_dur = clip_rem_durs[idx]

        if seg.effective_transition_in > 0.0 and seg.clip.transition_in != "none":
            # Clamp overlap safely when starting near/inside a transition
            ov_available = max(0.0, accum_dur - rel_offset)
            eff_d = min(seg.effective_transition_in, ov_available, 0.45 * min(accum_dur, curr_dur))
            if eff_d >= 0.05:
                safe_off = max(0.0, min(rel_offset, accum_dur - eff_d))
                filter_parts.append(
                    f"[{curr_v}][v{idx}]xfade=transition={seg.clip.transition_in}"
                    f":duration={eff_d:.4f}:offset={safe_off:.4f}[{next_v}]"
                )
                accum_dur = safe_off + curr_dur
                curr_v = next_v
                continue

        filter_parts.append(f"[{curr_v}][v{idx}]concat=n=2:v=1:a=0[{next_v}]")
        accum_dur += curr_dur
        curr_v = next_v

    # Composite optional PiP onto preview stream
    if pip_idx is not None and pip is not None:
        assert pip.out_point is not None
        pw = max(32, _even(int(round(pip.width * w))))
        ph = max(32, _even(int(round(pip.height * h))))
        px = max(0, min(w - pw, int(round(pip.x * w))))
        py = max(0, min(h - ph, int(round(pip.y * h))))

        rel_start = pip.timeline_offset_s - start_t
        pts_shift = max(0.0, rel_start)
        pip_src_start = pip.in_point + (abs(rel_start) if rel_start < 0.0 else 0.0)
        pip_span = max(0.05, pip.out_point - pip_src_start)

        pip_chain = [
            f"setpts=PTS-STARTPTS+{pts_shift:.4f}/TB",
            f"scale={pw}:{ph}:force_original_aspect_ratio=increase",
            f"crop={pw}:{ph}",
            f"fps={target_fps}",
        ]
        if pip.horizontal_flip:
            pip_chain.append("hflip")
        if pip.opacity < 0.999:
            pip_chain.append(f"format=rgba,colorchannelmixer=aa={pip.opacity:.3f}")
        else:
            pip_chain.append("format=yuva420p")

        filter_parts.append(f"[{pip_idx}:v]{','.join(pip_chain)}[v_pip]")
        filter_parts.append(
            f"[{curr_v}][v_pip]overlay=x={px}:y={py}:eof_action=pass"
            f":enable='between(t,{pts_shift:.4f},{pts_shift + pip_span:.4f})'[v_with_pip]"
        )
        curr_v = "v_with_pip"

    # Prepend/append dedicated black slates so Play previews Logo > Fade > Video > Fade > Logo
    if rem_intro >= 0.04 or rem_outro >= 0.04:
        filter_parts.append(
            f"[{curr_v}]fps={target_fps},setsar=1,settb=AVTB,setpts=PTS-STARTPTS,format=yuv420p[v_prev_main]"
        )
        slate_parts: List[str] = []
        if rem_intro >= 0.04:
            filter_parts.append(
                f"color=c=black:s={w}x{h}:r={target_fps}:d={rem_intro:.4f},setsar=1,settb=AVTB,format=yuv420p[v_prev_in]"
            )
            slate_parts.append("[v_prev_in]")
        slate_parts.append("[v_prev_main]")
        if rem_outro >= 0.04:
            filter_parts.append(
                f"color=c=black:s={w}x{h}:r={target_fps}:d={rem_outro:.4f},setsar=1,settb=AVTB,format=yuv420p[v_prev_out]"
            )
            slate_parts.append("[v_prev_out]")
        filter_parts.append(f"{''.join(slate_parts)}concat=n={len(slate_parts)}:v=1:a=0[v_prev_slated]")
        curr_v = "v_prev_slated"

    cmd.extend(["-filter_complex", ";".join(filter_parts)])
    cmd.extend(
        [
            "-map",
            f"[{curr_v}]",
            "-an",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ]
    )
    return (cmd, w, h, remaining_dur)


class FrameDecodeSignals(QObject):
    frame_ready = Signal(int, object, object)  # (request_id, raw_qimage, graded_qimage)


class FrameDecodeWorker(QRunnable):
    """Off-thread 720p-capped frame decoder with live transition preview and colour grading."""

    def __init__(
        self,
        request_id: int,
        video_path: str,
        source_time_s: float,
        preview_w: int,
        preview_h: int,
        color_settings: ColorGradeSettings,
        pip_info: Optional[Tuple[PipClip, float]] = None,
        transition_blend: Optional[TransitionBlend] = None,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self.signals = FrameDecodeSignals()
        self.request_id = request_id
        self.video_path = video_path
        self.source_time_s = source_time_s
        self.preview_w = _even(preview_w)
        self.preview_h = _even(preview_h)
        self.color_settings = ColorGradeSettings.from_dict(color_settings.to_dict())
        self.pip_info = pip_info
        self.transition_blend = transition_blend

    def run(self) -> None:
        raw_img: Optional[QImage] = None

        if self.transition_blend is not None:
            tb = self.transition_blend
            img_out = decode_video_frame(
                tb.outgoing_clip.source_path,
                tb.outgoing_source_time_s,
                self.preview_w,
                self.preview_h,
            )
            img_in = decode_video_frame(
                tb.incoming_clip.source_path,
                tb.incoming_source_time_s,
                self.preview_w,
                self.preview_h,
            )
            if img_out is not None and img_in is not None:
                raw_img = blend_transition_frames(img_out, img_in, tb.transition, tb.progress)
            else:
                raw_img = img_in or img_out
        else:
            raw_img = decode_video_frame(
                self.video_path,
                self.source_time_s,
                self.preview_w,
                self.preview_h,
            )

        if raw_img is None:
            self.signals.frame_ready.emit(self.request_id, None, None)
            return

        graded = apply_preview_grade_qimage(raw_img, self.color_settings)

        # Composite optional PiP preview onto both raw & graded copies
        if self.pip_info is not None:
            pip_clip, pip_src_t = self.pip_info
            pw = max(32, _even(int(round(pip_clip.width * self.preview_w))))
            ph = max(32, _even(int(round(pip_clip.height * self.preview_h))))
            pip_img = decode_video_frame(
                pip_clip.source_path,
                pip_src_t,
                pw,
                ph,
                hflip=pip_clip.horizontal_flip,
            )
            if pip_img is not None:
                px = max(0, min(self.preview_w - pw, int(round(pip_clip.x * self.preview_w))))
                py = max(0, min(self.preview_h - ph, int(round(pip_clip.y * self.preview_h))))
                for target in (raw_img, graded):
                    painter = QPainter(target)
                    painter.setOpacity(pip_clip.opacity)
                    painter.drawImage(px, py, pip_img)
                    painter.end()

        self.signals.frame_ready.emit(self.request_id, raw_img, graded)


class PreviewStreamThread(QThread):
    """Continuous real-time FFmpeg preview player showing clips, speeds, transitions, PiP, and grading."""

    frame_ready = Signal(float, object, object)  # (timeline_time_s, raw_qimage, graded_qimage)
    playback_ended = Signal()
    playback_error = Signal(str)

    def __init__(
        self,
        timeline: Timeline,
        start_time_s: float,
        preview_w: int,
        preview_h: int,
        color_settings: ColorGradeSettings,
        fps: int = 24,
        ffmpeg_bin: Optional[str] = None,
        stabilization: Optional[StabilizationSettings] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._timeline = Timeline.from_dict(timeline.to_dict())
        self._start_time_s = float(start_time_s)
        self._stabilization = (
            StabilizationSettings.from_dict(stabilization.to_dict())
            if stabilization is not None
            else None
        )
        # Keep streaming preview crisp yet fast enough for smooth 4K GoPro playback
        scale_cap = 640 if preview_w >= preview_h else 360
        if preview_w > scale_cap:
            ratio = scale_cap / float(preview_w)
            self._stream_w = _even(scale_cap)
            self._stream_h = _even(int(round(preview_h * ratio)))
        else:
            self._stream_w = _even(preview_w)
            self._stream_h = _even(preview_h)
        self._fps = max(12, min(30, int(fps)))
        self._ffmpeg_bin = ffmpeg_bin or get_ffmpeg_path()

        self._color_lock = threading.Lock()
        self._color = ColorGradeSettings.from_dict(color_settings.to_dict())

        self._stop_event = threading.Event()
        self._proc_lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None

    def update_color_settings(self, color_settings: ColorGradeSettings) -> None:
        """Live-update grading parameters without restarting playback."""
        with self._color_lock:
            self._color = ColorGradeSettings.from_dict(color_settings.to_dict())

    def stop(self) -> None:
        self._stop_event.set()
        with self._proc_lock:
            proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
            try:
                if proc.stdout:
                    proc.stdout.close()
            except OSError:
                pass

    def _read_exact(self, stream, nbytes: int) -> Optional[bytes]:
        buf = bytearray()
        while len(buf) < nbytes and not self._stop_event.is_set():
            chunk = stream.read(nbytes - len(buf))
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf) if len(buf) == nbytes else None

    def _run_stream_once(self, stab: Optional[StabilizationSettings]) -> Tuple[int, str]:
        """Run FFmpeg preview stream once and return (frames_emitted, stderr_text)."""
        cmd, w, h, _ = build_preview_stream_command(
            timeline=self._timeline,
            start_time_s=self._start_time_s,
            width=self._stream_w,
            height=self._stream_h,
            fps=self._fps,
            ffmpeg_bin=self._ffmpeg_bin,
            stabilization=stab,
        )

        logger.debug("Starting preview playback stream: %s", " ".join(cmd))
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=w * h * 3 * 2,
            **_no_window_kwargs(),
        )

        with self._proc_lock:
            self._proc = proc

        frame_bytes = w * h * 3
        frame_idx = 0
        start_wall = time.monotonic()
        total_dur = self._timeline.total_duration()
        stderr_text = ""

        try:
            assert proc.stdout is not None
            while not self._stop_event.is_set():
                raw = self._read_exact(proc.stdout, frame_bytes)
                if raw is None:
                    break

                # Real-time pacing anchored to first decoded frame
                if frame_idx == 0:
                    start_wall = time.monotonic()
                else:
                    target_wall = start_wall + (frame_idx / float(self._fps))
                    sleep_s = target_wall - time.monotonic()
                    if sleep_s > 0.002:
                        if self._stop_event.wait(timeout=min(sleep_s, 0.25)):
                            break

                timeline_t = min(total_dur, self._start_time_s + (frame_idx / float(self._fps)))
                raw_img = QImage(raw, w, h, w * 3, QImage.Format_RGB888).copy()

                with self._color_lock:
                    cur_color = self._color
                graded_img = apply_preview_grade_qimage(raw_img, cur_color)

                if not self._stop_event.is_set():
                    self.frame_ready.emit(timeline_t, raw_img, graded_img)
                frame_idx += 1
        finally:
            try:
                if proc.stdout:
                    proc.stdout.close()
            except OSError:
                pass
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=2.0)
                except Exception:
                    try:
                        proc.kill()
                    except OSError:
                        pass
            if proc.stderr:
                try:
                    stderr_text = proc.stderr.read().decode("utf-8", errors="replace").strip()
                except OSError:
                    pass
            with self._proc_lock:
                self._proc = None

        return frame_idx, stderr_text

    def run(self) -> None:
        has_stab = self._stabilization is not None and self._stabilization.enabled
        attempts: List[Optional[StabilizationSettings]] = (
            [self._stabilization, None] if has_stab else [None]
        )
        frame_idx = 0
        stderr_text = ""

        for idx, attempt_stab in enumerate(attempts):
            if self._stop_event.is_set():
                return
            try:
                frame_idx, stderr_text = self._run_stream_once(attempt_stab)
            except Exception as exc:
                stderr_text = str(exc)
                frame_idx = 0

            if frame_idx > 0 or self._stop_event.is_set():
                break

            if idx == 0 and attempt_stab is not None:
                logger.warning(
                    "Stabilized preview produced 0 frames (%s); retrying plain preview playback.",
                    stderr_text[-240:],
                )

        if not self._stop_event.is_set():
            if frame_idx == 0 and stderr_text:
                logger.warning("Preview stream produced 0 frames: %s", stderr_text)
                self.playback_error.emit(stderr_text[-400:])
            else:
                self.playback_ended.emit()


class ThumbnailSignals(QObject):
    thumbnails_ready = Signal(str, list)  # (clip_id, list[QImage])


class ThumbnailWorker(QRunnable):
    """Generates and caches small filmstrip thumbnails for timeline clips off the UI thread."""

    def __init__(
        self,
        clip_id: str,
        video_path: str,
        duration_s: float,
        count: int = 4,
        thumb_w: int = 128,
        thumb_h: int = 72,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self.signals = ThumbnailSignals()
        self.clip_id = clip_id
        self.video_path = video_path
        self.duration_s = max(0.1, duration_s)
        self.count = max(1, min(8, count))
        self.thumb_w = thumb_w
        self.thumb_h = thumb_h

    def _cache_key(self, idx: int) -> Path:
        p = Path(self.video_path)
        try:
            st = p.stat()
            sig = f"{p.resolve()}|{st.st_mtime_ns}|{st.st_size}|{idx}|{self.thumb_w}x{self.thumb_h}"
        except OSError:
            sig = f"{self.video_path}|{idx}|{self.thumb_w}x{self.thumb_h}"
        digest = hashlib.sha1(sig.encode("utf-8")).hexdigest()[:16]
        return get_thumbnail_cache_dir() / f"thumb_{digest}.jpg"

    def run(self) -> None:
        thumbs: List[QImage] = []
        for i in range(self.count):
            cache_file = self._cache_key(i)
            img: Optional[QImage] = None
            if cache_file.is_file():
                loaded = QImage(str(cache_file))
                if not loaded.isNull():
                    img = loaded

            if img is None:
                frac = (i + 0.5) / float(self.count)
                t = self.duration_s * frac
                img = decode_video_frame(self.video_path, t, self.thumb_w, self.thumb_h)
                if img is not None:
                    try:
                        img.save(str(cache_file), "JPG", 82)
                    except Exception:
                        pass

            if img is not None:
                thumbs.append(img)

        self.signals.thumbnails_ready.emit(self.clip_id, thumbs)


class EncoderProbeThread(QThread):
    """Probes available FFmpeg hardware/software encoders without blocking startup."""

    encoders_ready = Signal(list)  # list[EncoderProfile]

    def run(self) -> None:
        profiles: List[EncoderProfile] = probe_available_encoders()
        self.encoders_ready.emit(profiles)


class StabilizeAnalyzeThread(QThread):
    """Runs Pass 1 vidstab motion analysis for all timeline clips off the UI thread."""

    progress_changed = Signal(float, str)  # (fraction 0..1, status_text)
    analysis_finished = Signal(bool, str)  # (success, message)

    def __init__(
        self,
        timeline: Timeline,
        stabilization: StabilizationSettings,
        ffmpeg_bin: Optional[str] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._timeline = Timeline.from_dict(timeline.to_dict())
        self._settings = StabilizationSettings.from_dict(stabilization.to_dict())
        self._ffmpeg_bin = ffmpeg_bin or get_ffmpeg_path()
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:
        segs = self._timeline.segments()
        if not segs:
            self.analysis_finished.emit(False, "Import at least one video clip first.")
            return

        if self._settings.engine == "gyroflow":
            if not has_gyroflow(self._settings.gyroflow_custom_bin):
                self.analysis_finished.emit(
                    False,
                    "Gyroflow.exe was not found. Use the bundled Windows installer or browse to Gyroflow.exe.",
                )
                return

            unique_clips = []
            seen_paths: set[str] = set()
            for seg in segs:
                if seg.clip.source_path not in seen_paths:
                    seen_paths.add(seg.clip.source_path)
                    unique_clips.append(seg.clip)

            n = len(unique_clips)
            for idx, clip in enumerate(unique_clips):
                if self._cancel.is_set():
                    self.analysis_finished.emit(False, "Gyroflow stabilization cancelled.")
                    return

                def _gf_cb(frac: float, label: str, i: int = idx) -> None:
                    overall = (i + frac) / float(n)
                    self.progress_changed.emit(overall, f"Clip {i + 1}/{n}: {label}")

                try:
                    stabilize_clip_gyroflow(
                        source_path=clip.source_path,
                        settings=self._settings,
                        source_bitrate_kbps=clip.media_info.effective_bitrate_kbps,
                        source_width=clip.media_info.width,
                        source_height=clip.media_info.height,
                        progress_cb=_gf_cb,
                        cancel_check=self._cancel.is_set,
                    )
                except Exception as exc:
                    self.analysis_finished.emit(False, str(exc))
                    return

            self.progress_changed.emit(1.0, f"Gyroflow stabilized & cached {n} clip(s)!")
            self.analysis_finished.emit(
                True,
                f"Gyroflow ready for {n} clip(s) — Edit Preview & Export now use the stabilized footage.",
            )
            return

        has_vidstab, _ = probe_stabilization_support(self._ffmpeg_bin)
        if not has_vidstab:
            self.analysis_finished.emit(
                False,
                "FFmpeg build does not include vidstab; 1-pass Deshake will be used automatically.",
            )
            return

        n = len(segs)
        first_trf: Optional[Path] = None
        first_w: int = 1920
        for idx, seg in enumerate(segs):
            if self._cancel.is_set():
                self.analysis_finished.emit(False, "Analysis cancelled.")
                return
            clip = seg.clip
            assert clip.out_point is not None

            def _cb(frac: float, i: int = idx) -> None:
                overall = (i + frac) / float(n)
                self.progress_changed.emit(
                    overall, f"Analyzing clip {i + 1}/{n} ({frac * 100:.0f}%)…"
                )

            try:
                trf = analyze_clip_stabilization(
                    source_path=clip.source_path,
                    in_point=clip.in_point,
                    out_point=clip.out_point,
                    settings=self._settings,
                    ffmpeg_bin=self._ffmpeg_bin,
                    progress_cb=_cb,
                    cancel_check=self._cancel.is_set,
                )
                if first_trf is None:
                    first_trf = trf
                    first_w = clip.media_info.width or 1920
            except Exception as exc:
                self.analysis_finished.emit(False, str(exc))
                return

        detail = f"Stabilization ready for {n} clip(s)."
        if first_trf is not None:
            try:
                report = analyze_trf_shakiness(first_trf, reference_width=first_w)
                detail = f"Ready for {n} clip(s) · {report.summary}"
            except Exception:
                pass
        self.progress_changed.emit(1.0, f"All {n} clip(s) analyzed & cached!")
        self.analysis_finished.emit(True, detail)


class ShakeDetectThread(QThread):
    """Fast (~1-2s) background scan that measures cycling camera shake and suggests optimal vidstab settings."""

    detection_finished = Signal(bool, object, str)  # (success, Optional[ShakeReport], message)

    def __init__(
        self,
        source_path: str,
        sample_start_s: float = 0.0,
        sample_duration_s: float = 6.0,
        use_hwaccel: bool = True,
        ffmpeg_bin: Optional[str] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._source_path = source_path
        self._sample_start_s = float(sample_start_s)
        self._sample_duration_s = float(sample_duration_s)
        self._use_hwaccel = bool(use_hwaccel)
        self._ffmpeg_bin = ffmpeg_bin or get_ffmpeg_path()

    def run(self) -> None:
        has_vidstab, _ = probe_stabilization_support(self._ffmpeg_bin)
        if not has_vidstab:
            self.detection_finished.emit(
                False,
                None,
                "FFmpeg build does not include vidstabdetect for shakiness measurement.",
            )
            return
        try:
            report: ShakeReport = detect_clip_shakiness(
                source_path=self._source_path,
                sample_start_s=self._sample_start_s,
                sample_duration_s=self._sample_duration_s,
                use_hwaccel=self._use_hwaccel,
                ffmpeg_bin=self._ffmpeg_bin,
            )
            self.detection_finished.emit(True, report, report.summary)
        except Exception as exc:
            self.detection_finished.emit(False, None, f"Shake detection failed: {exc}")


class HighlightsBuilderThread(QThread):
    """Runs action highlights analysis and quick-cut timeline assembly off the UI thread."""

    progress_changed = Signal(float, str)  # (fraction 0..1, status_text)
    highlights_finished = Signal(bool, object, str)  # (success, Optional[HighlightReelResult], message)

    def __init__(
        self,
        timeline: Timeline,
        config: HighlightReelConfig,
        series: Optional[TelemetrySeries] = None,
        ffmpeg_bin: Optional[str] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._timeline = Timeline.from_dict(timeline.to_dict())
        self._config = HighlightReelConfig(**vars(config))
        self._series = series
        self._ffmpeg_bin = ffmpeg_bin or get_ffmpeg_path()
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:
        try:
            result: HighlightReelResult = generate_highlights_reel(
                timeline=self._timeline,
                series=self._series,
                config=self._config,
                ffmpeg_bin=self._ffmpeg_bin,
                progress_cb=lambda frac, txt: self.progress_changed.emit(float(frac), str(txt)),
                cancel_check=self._cancel.is_set,
            )
            self.highlights_finished.emit(True, result, result.summary)
        except Exception as exc:
            self.highlights_finished.emit(False, None, f"Highlights build failed: {exc}")


class ExportThread(QThread):
    """Runs VideoExporter off the UI thread and relays progress & completion signals."""

    progress_changed = Signal(object)  # ExportProgress
    export_finished = Signal(object)  # ExportResult

    def __init__(
        self,
        timeline: Timeline,
        layout: GaugeLayout,
        color_settings: ColorGradeSettings,
        export_settings: ExportSettings,
        series: Optional[TelemetrySeries] = None,
        stabilization: Optional[StabilizationSettings] = None,
    ) -> None:
        super().__init__()
        # Snapshot serializable configs so UI edits cannot mutate mid-export state
        self._exporter = VideoExporter(
            timeline=Timeline.from_dict(timeline.to_dict()),
            layout=GaugeLayout.from_dict(layout.to_dict()),
            color_settings=ColorGradeSettings.from_dict(color_settings.to_dict()),
            export_settings=ExportSettings.from_dict(export_settings.to_dict()),
            series=series,
            stabilization=(
                StabilizationSettings.from_dict(stabilization.to_dict())
                if stabilization is not None
                else None
            ),
        )

    def cancel(self) -> None:
        self._exporter.cancel()

    def run(self) -> None:
        result: ExportResult = self._exporter.run(
            progress_cb=lambda prog: self.progress_changed.emit(prog),
        )
        self.export_finished.emit(result)
