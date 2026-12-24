"""Background Qt worker threads and runnables for decoding, grading, thumbnails, and export."""

from __future__ import annotations

import hashlib
import logging
import os
import subprocess
from pathlib import Path
from typing import List, Optional, Tuple

from PySide6.QtCore import QObject, QRunnable, QThread, Signal
from PySide6.QtGui import QImage, QPainter

from app.color_grader import ColorGradeSettings, apply_preview_grade_qimage
from app.exporter import ExportProgress, ExportResult, ExportSettings, VideoExporter
from app.fit_parser import TelemetrySeries
from app.gauge_layout import GaugeLayout
from app.paths import get_ffmpeg_path, get_thumbnail_cache_dir
from app.timeline import PipClip, Timeline
from app.video_probe import EncoderProfile, probe_available_encoders

logger = logging.getLogger(__name__)


def _no_window_kwargs() -> dict:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def decode_video_frame(
    video_path: str,
    timestamp_s: float,
    target_w: int,
    target_h: int,
    hflip: bool = False,
    ffmpeg_bin: Optional[str] = None,
) -> Optional[QImage]:
    """Decode a single RGB24 video frame at <=720p via FFmpeg stdout pipe (no disk writes)."""
    vf_parts = [
        f"scale={target_w}:{target_h}:force_original_aspect_ratio=increase",
        f"crop={target_w}:{target_h}",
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
    expected_bytes = target_w * target_h * 3
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            check=False,
            timeout=10,
            **_no_window_kwargs(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("Preview decode error for %s: %s", video_path, exc)
        return None

    if proc.returncode != 0 or len(proc.stdout) < expected_bytes:
        return None

    img = QImage(proc.stdout[:expected_bytes], target_w, target_h, target_w * 3, QImage.Format_RGB888)
    return img.copy()


class FrameDecodeSignals(QObject):
    frame_ready = Signal(int, object, object)  # (request_id, raw_qimage, graded_qimage)


class FrameDecodeWorker(QRunnable):
    """Off-thread 720p-capped frame decoder + live preview colour grader."""

    def __init__(
        self,
        request_id: int,
        video_path: str,
        source_time_s: float,
        preview_w: int,
        preview_h: int,
        color_settings: ColorGradeSettings,
        pip_info: Optional[Tuple[PipClip, float]] = None,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self.signals = FrameDecodeSignals()
        self.request_id = request_id
        self.video_path = video_path
        self.source_time_s = source_time_s
        self.preview_w = preview_w
        self.preview_h = preview_h
        self.color_settings = ColorGradeSettings.from_dict(color_settings.to_dict())
        self.pip_info = pip_info

    def run(self) -> None:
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
            pw = max(32, (int(round(pip_clip.width * self.preview_w)) // 2) * 2)
            ph = max(32, (int(round(pip_clip.height * self.preview_h)) // 2) * 2)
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
    ) -> None:
        super().__init__()
        # Snapshot serializable configs so UI edits cannot mutate mid-export state
        self._exporter = VideoExporter(
            timeline=Timeline.from_dict(timeline.to_dict()),
            layout=GaugeLayout.from_dict(layout.to_dict()),
            color_settings=ColorGradeSettings.from_dict(color_settings.to_dict()),
            export_settings=ExportSettings.from_dict(export_settings.to_dict()),
            series=series,
        )

    def cancel(self) -> None:
        self._exporter.cancel()

    def run(self) -> None:
        result: ExportResult = self._exporter.run(
            progress_cb=lambda prog: self.progress_changed.emit(prog),
        )
        self.export_finished.emit(result)
