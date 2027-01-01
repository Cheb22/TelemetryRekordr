"""Main window orchestrating CadenceCut preview, timeline, inspector, projects, and diagnostics."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import List, Optional

from PySide6.QtCore import Qt, QThreadPool, QTimer, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFileDialog,
    QMainWindow,
    QMessageBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from app import APP_NAME, APP_VERSION, PROJECT_EXT
from app.exporter import ExportProgress, ExportResult, ExportSettings, estimate_export_size_mb
from app.fit_parser import TelemetrySample, TelemetrySeries, parse_fit_file
from app.gauge_layout import OVERLAY_THEMES, GaugeLayout
from app.highlights import HighlightReelConfig, HighlightReelResult
from app.paths import (
    get_ffmpeg_path,
    get_ffprobe_path,
    get_gyroflow_path,
    get_logs_dir,
    get_projects_dir,
    get_user_presets_dir,
    has_ffmpeg,
    has_gyroflow,
)
from app.project import StudioProject
from app.stabilizer import STABILIZATION_PRESETS, ShakeReport, get_gyroflow_cache_path
from app.timeline import AudioTrack, Timeline
from app.ui.inspector_panel import InspectorPanel
from app.ui.preview_canvas import PreviewCanvas
from app.ui.timeline_widget import TimelineWidget
from app.ui.workers import (
    EncoderProbeThread,
    ExportThread,
    FrameDecodeWorker,
    HighlightsBuilderThread,
    PreviewStreamThread,
    ShakeDetectThread,
    StabilizeAnalyzeThread,
    ThumbnailWorker,
)
from app.video_probe import (
    EncoderProfile,
    collect_video_files,
    group_gopro_chapters,
    probe_audio,
    probe_video,
)

logger = logging.getLogger(__name__)


class MainWindow(QMainWindow):
    """CadenceCut dark-mode main desktop application window."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")
        self.resize(1420, 860)

        self.project = StudioProject()
        self.project_path: Optional[Path] = None
        self.series: Optional[TelemetrySeries] = None
        self._playhead: float = 0.0
        self._decode_req_id: int = 0
        self._scrub_in_flight: bool = False
        self._scrub_pending: bool = False
        self._transparent_preview: bool = False
        self._detected_encoders: List[EncoderProfile] = []

        # Dedicated thread pools so thumbnail generation never stalls video frame scrubbing
        self._scrub_pool = QThreadPool(self)
        self._scrub_pool.setMaxThreadCount(1)
        self._thumb_pool = QThreadPool(self)
        self._thumb_pool.setMaxThreadCount(2)

        self._preview_stream: Optional[PreviewStreamThread] = None
        self._stabilize_thread: Optional[StabilizeAnalyzeThread] = None
        self._shake_detect_thread: Optional[ShakeDetectThread] = None
        self._highlights_thread: Optional[HighlightsBuilderThread] = None
        self._highlights_pending_cfg: Optional[HighlightReelConfig] = None
        self._full_timeline_backup: Optional[dict] = None
        self._export_thread: Optional[ExportThread] = None
        self._encoder_probe_thread: Optional[EncoderProbeThread] = None

        self._is_preview_fullscreen: bool = False
        self._was_maximized_before_fs: bool = False
        self._saved_main_sizes: List[int] = []
        self._saved_left_sizes: List[int] = []

        # Fallback timer used only when playing overlay-only (no video clips)
        self._play_timer = QTimer(self)
        self._play_timer.setInterval(66)
        self._play_timer.timeout.connect(self._on_playback_tick)

        self._build_ui()
        self._build_menus()
        self._setup_shortcuts()
        self._start_encoder_probe()
        self._update_status_bar()
        self._refresh_size_estimate()
        self._refresh_workflow_checklist()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)

        self._main_splitter = QSplitter(Qt.Horizontal, central)

        # Left column: Preview Canvas (top) + Timeline & Splicer Strip (bottom)
        self._left_splitter = QSplitter(Qt.Vertical)
        self.preview_canvas = PreviewCanvas(self.project.active_layout, self)
        self.preview_canvas.layout_changed.connect(self._on_canvas_layout_changed)
        self.preview_canvas.gauge_selected.connect(self._on_gauge_selected)
        self.preview_canvas.before_after_toggled.connect(self._on_canvas_before_after)
        self.preview_canvas.fullscreen_toggled.connect(self.set_preview_fullscreen)
        self.preview_canvas.play_toggle_requested.connect(self._toggle_playback)
        self._left_splitter.addWidget(self.preview_canvas)

        self.timeline_widget = TimelineWidget(self.project.timeline, self)
        self.timeline_widget.play_toggled.connect(self._on_play_toggled)
        self.timeline_widget.playhead_changed.connect(self._on_playhead_changed)
        self.timeline_widget.import_videos_requested.connect(self._on_import_videos)
        self.timeline_widget.import_folder_requested.connect(self._on_import_folder)
        self.timeline_widget.import_pip_requested.connect(self._on_import_pip)
        self.timeline_widget.timeline_modified.connect(self._on_timeline_modified)
        self.timeline_widget.track_canvas.highlight_clicked.connect(
            lambda t, lbl: self.statusBar().showMessage(f"Jumped to highlight: {lbl}", 4000)
        )
        self._left_splitter.addWidget(self.timeline_widget)
        self._left_splitter.setStretchFactor(0, 4)
        self._left_splitter.setStretchFactor(1, 1)

        self._main_splitter.addWidget(self._left_splitter)

        # Right column: Tabbed Inspector
        self.inspector = InspectorPanel(
            layout=self.project.active_layout,
            color_settings=self.project.color_settings,
            export_settings=self.project.export_settings,
            stabilization=self.project.stabilization,
            parent=self,
        )
        self.inspector.import_videos_requested.connect(self._on_import_videos)
        self.inspector.import_folder_requested.connect(self._on_import_folder)
        self.inspector.stabilization_changed.connect(self._on_stabilization_changed)
        self.inspector.stabilize_detect_shake_requested.connect(self._on_stabilize_detect_shake)
        self.inspector.stabilize_analyze_requested.connect(self._on_stabilize_analyze)
        self.inspector.stabilize_cancel_requested.connect(self._on_stabilize_cancel)
        self.inspector.highlights_requested.connect(self._on_highlights_requested)
        self.inspector.restore_full_timeline_requested.connect(self._on_restore_full_timeline)
        self.inspector.intro_outro_changed.connect(self._on_intro_outro_changed)

        self.inspector.fit_import_requested.connect(self._on_import_fit)
        self.inspector.auto_sync_requested.connect(self._on_auto_sync)
        self.inspector.offset_changed.connect(self._on_offset_changed)
        self.inspector.sync_activity_time_selected.connect(self._on_sync_activity_time_selected)
        self.inspector.sync_offset_nudge_requested.connect(self._on_sync_offset_nudge)
        self.inspector.layout_settings_changed.connect(self._on_layout_settings_changed)
        self.inspector.gauge_visibility_changed.connect(self._on_gauge_visibility_changed)
        self.inspector.style_preset_applied.connect(self._on_style_preset_applied)
        self.inspector.save_layout_requested.connect(self._on_save_layout_json)
        self.inspector.load_layout_requested.connect(self._on_load_layout_json)
        self.inspector.reset_layout_requested.connect(self._on_reset_layout)

        self.inspector.color_settings_changed.connect(self._on_color_settings_changed)
        self.inspector.before_after_requested.connect(self.preview_canvas.set_before_after)
        self.inspector.music_import_requested.connect(self._on_import_music)
        self.inspector.music_remove_requested.connect(self._on_remove_music)
        self.inspector.audio_mix_changed.connect(self._on_audio_mix_changed)

        self.inspector.export_mode_changed.connect(self._on_export_mode_changed)
        self.inspector.export_config_changed.connect(self._refresh_size_estimate)
        self.inspector.export_started.connect(self._on_start_export)
        self.inspector.export_cancelled.connect(self._on_cancel_export)
        self._main_splitter.addWidget(self.inspector)

        self._main_splitter.setStretchFactor(0, 3)
        self._main_splitter.setStretchFactor(1, 1)

        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._main_splitter)

    def _setup_shortcuts(self) -> None:
        sc_fs = QShortcut(QKeySequence("F11"), self)
        sc_fs.activated.connect(lambda: self.set_preview_fullscreen(not self._is_preview_fullscreen))

        sc_esc = QShortcut(QKeySequence(Qt.Key_Escape), self)
        sc_esc.activated.connect(self._on_escape_pressed)

    def _on_escape_pressed(self) -> None:
        if self._is_preview_fullscreen:
            self.set_preview_fullscreen(False)

    def _toggle_playback(self) -> None:
        is_playing = self._preview_stream is not None or self._play_timer.isActive()
        self.timeline_widget.set_playing(not is_playing)
        self._on_play_toggled(not is_playing)

    def set_preview_fullscreen(self, active: bool) -> None:
        """Toggle full-screen preview mode hiding inspector, timeline, and window chrome."""
        if active == self._is_preview_fullscreen:
            return
        self._is_preview_fullscreen = active

        if active:
            self._was_maximized_before_fs = self.isMaximized()
            self._saved_main_sizes = self._main_splitter.sizes()
            self._saved_left_sizes = self._left_splitter.sizes()
            self.menuBar().setVisible(False)
            self.statusBar().setVisible(False)
            self.timeline_widget.setVisible(False)
            self.inspector.setVisible(False)
            self.showFullScreen()
            self.preview_canvas.set_fullscreen_state(True)
        else:
            self.preview_canvas.set_fullscreen_state(False)
            self.menuBar().setVisible(True)
            self.statusBar().setVisible(True)
            self.timeline_widget.setVisible(True)
            self.inspector.setVisible(True)
            if self._was_maximized_before_fs:
                self.showMaximized()
            else:
                self.showNormal()
            if self._saved_main_sizes:
                self._main_splitter.setSizes(self._saved_main_sizes)
            if self._saved_left_sizes:
                self._left_splitter.setSizes(self._saved_left_sizes)

    def _build_menus(self) -> None:
        menu_bar = self.menuBar()

        # File Menu
        m_file = menu_bar.addMenu("&File")

        act_new = QAction("&New Project", self)
        act_new.setShortcut(QKeySequence.New)
        act_new.triggered.connect(self._on_new_project)
        m_file.addAction(act_new)

        act_open = QAction("&Open Project (.ccut)…", self)
        act_open.setShortcut(QKeySequence.Open)
        act_open.triggered.connect(self._on_open_project)
        m_file.addAction(act_open)

        act_save = QAction("&Save Project", self)
        act_save.setShortcut(QKeySequence.Save)
        act_save.triggered.connect(self._on_save_project)
        m_file.addAction(act_save)

        act_save_as = QAction("Save Project &As…", self)
        act_save_as.setShortcut(QKeySequence.SaveAs)
        act_save_as.triggered.connect(self._on_save_project_as)
        m_file.addAction(act_save_as)

        m_file.addSeparator()

        act_imp_vid = QAction("Import Video(s)…", self)
        act_imp_vid.triggered.connect(self._on_import_videos)
        m_file.addAction(act_imp_vid)

        act_imp_dir = QAction("Import Folder (GoPro Chapter Auto-Stitch)…", self)
        act_imp_dir.triggered.connect(self._on_import_folder)
        m_file.addAction(act_imp_dir)

        act_imp_fit = QAction("Import .fit Activity…", self)
        act_imp_fit.triggered.connect(self._on_import_fit)
        m_file.addAction(act_imp_fit)

        act_imp_music = QAction("Import Background Music (MP3/WAV)…", self)
        act_imp_music.triggered.connect(self._on_import_music)
        m_file.addAction(act_imp_music)

        m_file.addSeparator()
        act_exit = QAction("E&xit", self)
        act_exit.triggered.connect(self.close)
        m_file.addAction(act_exit)

        # View & Layout Menu
        m_layout = menu_bar.addMenu("&View && Layout")
        act_fs = QAction("Toggle Full-Screen Preview (F11)", self)
        act_fs.triggered.connect(lambda: self.set_preview_fullscreen(not self._is_preview_fullscreen))
        m_layout.addAction(act_fs)
        m_layout.addSeparator()

        act_reset_16 = QAction("Reset 16:9 Gauge Layout", self)
        act_reset_16.triggered.connect(lambda: self._reset_aspect_layout("16:9"))
        m_layout.addAction(act_reset_16)

        act_reset_9 = QAction("Reset 9:16 Gauge Layout", self)
        act_reset_9.triggered.connect(lambda: self._reset_aspect_layout("9:16"))
        m_layout.addAction(act_reset_9)

        # Diagnostics Menu
        m_diag = menu_bar.addMenu("&Diagnostics")
        act_logs = QAction("Open Logs Folder", self)
        act_logs.triggered.connect(self._on_open_logs_folder)
        m_diag.addAction(act_logs)

        act_sys = QAction("FFmpeg && Hardware Encoders Info…", self)
        act_sys.triggered.connect(self._on_show_diagnostics)
        m_diag.addAction(act_sys)

    def _start_encoder_probe(self) -> None:
        self._encoder_probe_thread = EncoderProbeThread(self)
        self._encoder_probe_thread.encoders_ready.connect(self._on_encoders_probed)
        self._encoder_probe_thread.start()

    def _on_encoders_probed(self, profiles: List[EncoderProfile]) -> None:
        self._detected_encoders = profiles
        self.inspector.set_available_encoders(profiles)
        self._refresh_size_estimate()
        hw = [p.name for p in profiles if p.is_hardware]
        if hw:
            self.statusBar().showMessage(f"Detected GPU encoders: {', '.join(hw)}", 5000)

    def _update_status_bar(self) -> None:
        ff_state = "FFmpeg Ready" if has_ffmpeg() else "FFmpeg NOT FOUND (place in bin/ or PATH)"
        clips = len(self.project.timeline.clips)
        fit_txt = Path(self.project.fit_path).name if self.project.fit_path else "No .fit"
        self.statusBar().showMessage(
            f"{ff_state}  |  Clips: {clips}  |  Duration: {self.project.timeline.output_duration():.1f}s  |  FIT: {fit_txt}"
        )

    # ------------------------------------------------------------------
    # Media & Telemetry Import
    # ------------------------------------------------------------------
    def _import_paths(self, raw_paths: List[str]) -> None:
        files = collect_video_files(raw_paths)
        if not files:
            QMessageBox.information(self, "Import Video", "No supported video files were found.")
            return

        groups = group_gopro_chapters(files)
        added = 0
        stitched_groups = 0
        errors: List[str] = []

        for grp in groups:
            if grp.is_chapter_group:
                stitched_groups += 1
            for fpath in grp.files:
                try:
                    info = probe_video(fpath)
                    clip = self.project.timeline.add_clip(
                        info,
                        transition_in="none",
                        transition_duration=0.0,
                        label=fpath.name,
                    )
                    added += 1
                    self._schedule_thumbnails(clip.id, clip.source_path, info.duration)
                except Exception as exc:
                    logger.exception("Failed probing %s", fpath)
                    errors.append(f"{fpath.name}: {exc}")

        if added > 0:
            if self.series is not None and len(self.project.timeline.clips) == added:
                self.project.timeline.auto_sync_offset(self.series)
                self.inspector.sync_from_models(
                    self.project.active_layout,
                    self.project.color_settings,
                    self.project.export_settings,
                    offset_s=self.project.timeline.telemetry_offset_s,
                )
            self._on_timeline_modified()
            msg = f"Imported {added} clip(s)"
            if stitched_groups:
                msg += f" ({stitched_groups} GoPro chapter group(s) auto-stitched in order)"
            self.statusBar().showMessage(msg, 6000)

        if errors:
            QMessageBox.warning(
                self,
                "Import Warnings",
                "Some files could not be probed:\n" + "\n".join(errors[:5]),
            )

    def _schedule_thumbnails(self, clip_id: str, path: str, duration: float) -> None:
        worker = ThumbnailWorker(clip_id=clip_id, video_path=path, duration_s=duration, count=4)
        worker.signals.thumbnails_ready.connect(
            self.timeline_widget.track_canvas.set_clip_thumbnails
        )
        self._thumb_pool.start(worker)

    def _on_import_videos(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Import GoPro / Action Videos",
            "",
            "Video Files (*.mp4 *.MP4 *.mov *.MOV *.mkv *.avi *.m4v);;All Files (*)",
        )
        if paths:
            self._import_paths(paths)

    def _on_import_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Import Video Folder (GoPro Chapter Stitch)")
        if folder:
            self._import_paths([folder])

    def _on_import_pip(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select Secondary Multi-Cam / PiP Clip",
            "",
            "Video Files (*.mp4 *.MP4 *.mov *.MOV *.mkv);;All Files (*)",
        )
        if not path:
            return
        try:
            info = probe_video(path)
            pip = self.project.timeline.auto_align_pip(info)
            self.timeline_widget.refresh()
            self._request_preview_refresh()
            self.statusBar().showMessage(
                f"Loaded PiP clip '{Path(path).name}' (auto-offset {pip.timeline_offset_s:+.1f}s)",
                5000,
            )
        except Exception as exc:
            logger.exception("Failed loading PiP clip")
            QMessageBox.critical(self, "PiP Import Error", str(exc))

    def _on_import_fit(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Garmin / Wahoo Telemetry (.fit)", "", "FIT Activity (*.fit *.FIT)"
        )
        if not path:
            return
        self._load_fit_path(path, auto_sync=True)

    def _load_fit_path(self, path: str, auto_sync: bool = True) -> None:
        try:
            series = parse_fit_file(path)
        except Exception as exc:
            logger.exception("Failed parsing FIT file %s", path)
            QMessageBox.critical(self, "FIT Parse Error", str(exc))
            return

        self.series = series
        self.project.fit_path = path
        if auto_sync and self.project.timeline.clips:
            self.project.timeline.auto_sync_offset(series)

        self.preview_canvas.set_telemetry_series(series)
        self.inspector.set_sync_map_series(series)
        highlights = series.detect_highlights()
        sensors_str = ", ".join(sorted(series.available_sensors)) or "none"
        self.inspector.set_fit_status(
            f"{Path(path).name} — {series.duration_s / 60:.1f} min | Sensors: {sensors_str} | {len(highlights)} highlight(s)"
        )
        self._sync_inspector_all()
        self._refresh_highlights_and_overlays()
        self._update_status_bar()

    # ------------------------------------------------------------------
    # Playback, Scrubbing & Off-Thread Preview
    # ------------------------------------------------------------------
    def _video_time_at_playhead(self) -> float:
        """Convert output playhead time (including pre-video Start Logo slate) to ride video time."""
        return self._playhead - self.project.timeline.intro_slate_duration()

    def _sample_at_playhead(self) -> Optional[TelemetrySample]:
        if self.series is None:
            return None
        vid_dur = self.project.timeline.total_duration()
        vid_t = max(0.0, min(vid_dur, self._video_time_at_playhead()))
        mapping = self.project.timeline.map_timeline_time(vid_t)
        if mapping is not None and mapping.source_utc is not None:
            return self.series.sample_at_utc(
                mapping.source_utc,
                offset_s=self.project.timeline.telemetry_offset_s,
                smoothing=self.project.active_layout.smoothing,
            )
        return self.series.sample_at(
            vid_t + self.project.timeline.telemetry_offset_s,
            smoothing=self.project.active_layout.smoothing,
        )

    def _refresh_overlays_and_sync_map(self) -> None:
        sample = self._sample_at_playhead()
        self.preview_canvas.refresh_overlays(sample)
        self.preview_canvas.update_intro_outro_preview(
            self.project.timeline.intro_outro,
            self._playhead,
            self.project.timeline.total_duration(),
        )
        self.inspector.update_sync_map_sample(sample, units=self.project.active_layout.units)

    def _refresh_highlights_and_overlays(self) -> None:
        projected = self.project.timeline.project_highlights(self.series)
        self.timeline_widget.set_highlights(projected)
        self._refresh_overlays_and_sync_map()

    def _stop_preview_stream(self) -> None:
        if self._preview_stream is not None:
            stream = self._preview_stream
            self._preview_stream = None
            try:
                stream.frame_ready.disconnect(self._on_stream_frame_ready)
                stream.playback_ended.disconnect(self._on_stream_ended)
                stream.playback_error.disconnect(self._on_stream_error)
            except (RuntimeError, TypeError):
                pass
            stream.stop()
            stream.wait(1500)

    def _request_preview_refresh(self) -> None:
        self._refresh_overlays_and_sync_map()
        if self._transparent_preview or not self.project.timeline.clips:
            self.preview_canvas.set_video_frames(None, None)
            return

        # Coalesce rapid scrub requests: at most 1 decode in flight + 1 pending latest timestamp
        if self._scrub_in_flight:
            self._scrub_pending = True
            return

        self._launch_scrub_decode()

    def _launch_scrub_decode(self) -> None:
        vid_dur = self.project.timeline.total_duration()
        vid_t = self._video_time_at_playhead()
        # Playhead is on the dedicated black Start Logo or End Logo slate
        if vid_t < 0.0 or vid_t > vid_dur:
            self.preview_canvas.set_video_frames(None, None)
            return

        mapping = self.project.timeline.map_timeline_time(vid_t)
        if mapping is None:
            return

        pip_info = None
        pip = self.project.timeline.pip_clip
        if pip is not None and pip.enabled:
            pip_t = pip.source_time_at(vid_t)
            if pip_t is not None:
                pip_info = (pip, pip_t)

        transition_blend = self.project.timeline.transition_at(vid_t)

        self._decode_req_id += 1
        req_id = self._decode_req_id
        self._scrub_in_flight = True
        self._scrub_pending = False
        pw, ph = self.preview_canvas.preview_size

        src_path = mapping.clip.source_path
        stab = self.project.stabilization
        if stab.enabled and stab.engine == "gyroflow":
            gf_cached = get_gyroflow_cache_path(src_path, stab)
            if gf_cached.is_file() and gf_cached.stat().st_size > 16_384:
                src_path = str(gf_cached)

        worker = FrameDecodeWorker(
            request_id=req_id,
            video_path=src_path,
            source_time_s=mapping.source_time_s,
            preview_w=pw,
            preview_h=ph,
            color_settings=self.project.color_settings,
            pip_info=pip_info,
            transition_blend=transition_blend,
        )
        worker.signals.frame_ready.connect(self._on_preview_frame_ready)
        self._scrub_pool.start(worker)

    def _on_preview_frame_ready(self, req_id: int, raw_img, graded_img) -> None:
        self._scrub_in_flight = False
        if raw_img is not None and self._preview_stream is None:
            self.preview_canvas.set_video_frames(raw_img, graded_img)
        if self._scrub_pending and self._preview_stream is None and not self._transparent_preview:
            self._launch_scrub_decode()

    def _on_play_toggled(self, playing: bool) -> None:
        self.preview_canvas.set_playing_state(playing)
        if not playing:
            self._play_timer.stop()
            self._stop_preview_stream()
            return

        total_out = self.project.timeline.output_duration()
        if total_out <= 0.0 and self.series is None:
            self.timeline_widget.set_playing(False)
            self.preview_canvas.set_playing_state(False)
            return

        # Restart from 0 if playhead is at the very end
        if total_out > 0.0 and self._playhead >= total_out - 0.1:
            self._playhead = 0.0
            self.timeline_widget.set_playhead(0.0)

        # Overlay-only playback (no video clips or transparent mode) uses timer
        if self._transparent_preview or total_out <= 0.0 or not has_ffmpeg():
            self._play_timer.start()
            return

        # Real-time streaming FFmpeg preview playback with slates, clips, speeds, transitions, stabilization & PiP
        self._stop_preview_stream()
        pw, ph = self.preview_canvas.preview_size
        stream = PreviewStreamThread(
            timeline=self.project.timeline,
            start_time_s=self._playhead,
            preview_w=pw,
            preview_h=ph,
            color_settings=self.project.color_settings,
            fps=24,
            stabilization=self.project.stabilization,
            parent=self,
        )
        stream.frame_ready.connect(self._on_stream_frame_ready)
        stream.playback_ended.connect(self._on_stream_ended)
        stream.playback_error.connect(self._on_stream_error)
        self._preview_stream = stream
        stream.start()

    def _on_stream_frame_ready(self, timeline_t: float, raw_img, graded_img) -> None:
        if self._preview_stream is None:
            return
        self._playhead = timeline_t
        self.preview_canvas.set_video_frames(raw_img, graded_img)
        self.timeline_widget.set_playhead(timeline_t)
        self._refresh_overlays_and_sync_map()

    def _on_stream_ended(self) -> None:
        self._stop_preview_stream()
        self.timeline_widget.set_playing(False)
        self.preview_canvas.set_playing_state(False)

    def _on_stream_error(self, message: str) -> None:
        self._stop_preview_stream()
        self.timeline_widget.set_playing(False)
        self.preview_canvas.set_playing_state(False)
        self.statusBar().showMessage(f"Preview playback error: {message}", 6000)

    def _on_playback_tick(self) -> None:
        total = self.project.timeline.output_duration()
        if total <= 0.0 and self.series is not None:
            total = self.series.duration_s
        if total <= 0.0:
            self._play_timer.stop()
            self.timeline_widget.set_playing(False)
            self.preview_canvas.set_playing_state(False)
            return

        self._playhead += 0.066
        if self._playhead >= total:
            self._playhead = 0.0
            self._play_timer.stop()
            self.timeline_widget.set_playing(False)
            self.preview_canvas.set_playing_state(False)

        self.timeline_widget.set_playhead(self._playhead)
        self._refresh_overlays_and_sync_map()

    def _on_playhead_changed(self, t: float) -> None:
        if self._preview_stream is not None:
            self._stop_preview_stream()
            self.timeline_widget.set_playing(False)
            self.preview_canvas.set_playing_state(False)
        self._playhead = t
        self._request_preview_refresh()

    # ------------------------------------------------------------------
    # Inspector, Workflow, Stabilization, Style & Music Synchronization
    # ------------------------------------------------------------------
    def _refresh_workflow_checklist(self) -> None:
        stab = self.project.stabilization
        stab_preset = STABILIZATION_PRESETS.get(stab.preset)
        stab_label = stab_preset.name if stab_preset else stab.preset
        theme_preset = OVERLAY_THEMES.get(self.project.active_layout.theme)
        theme_label = theme_preset.name if theme_preset else self.project.active_layout.theme
        aud = self.project.timeline.audio_track
        music_name = Path(aud.source_path).name if (aud and aud.enabled) else None
        self.inspector.update_workflow_checklist(
            clip_count=len(self.project.timeline.clips),
            stab_enabled=stab.enabled,
            stab_name=stab_label,
            has_fit=self.series is not None,
            theme_name=theme_label,
            music_name=music_name,
        )

    def _sync_inspector_all(self) -> None:
        self.inspector.sync_from_models(
            self.project.active_layout,
            self.project.color_settings,
            self.project.export_settings,
            offset_s=self.project.timeline.telemetry_offset_s,
            stabilization=self.project.stabilization,
            audio_track=self.project.timeline.audio_track,
            gopro_volume=self.project.timeline.gopro_audio_volume,
        )
        self._refresh_workflow_checklist()

    def _on_stabilization_changed(self) -> None:
        stab = self.project.stabilization
        if not stab.enabled:
            self.inspector.set_stabilization_status(
                "Stabilization Off — pick Gyroflow or a cycling preset above"
            )
        elif stab.engine == "gyroflow":
            preset_name = STABILIZATION_PRESETS.get(stab.preset).name if stab.preset in STABILIZATION_PRESETS else "Gyroflow"
            if has_gyroflow(stab.gyroflow_custom_bin):
                cached_n = sum(
                    1
                    for c in self.project.timeline.clips
                    if get_gyroflow_cache_path(c.source_path, stab).is_file()
                )
                total_n = len(self.project.timeline.clips)
                if total_n > 0 and cached_n == total_n:
                    self.inspector.set_stabilization_status(
                        f"{preset_name} — all {total_n} clip(s) stabilized & cached! Preview & Export use Gyroflow output."
                    )
                else:
                    self.inspector.set_stabilization_status(
                        f"{preset_name} (smooth={stab.gyroflow_smoothness:.2f}, horizon={stab.gyroflow_horizon_lock}) — "
                        "click 'Stabilize Clips (Gyroflow)' for WYSIWYG preview or auto-run during Export."
                    )
            else:
                self.inspector.set_stabilization_status(
                    "Gyroflow.exe not found — browse to Gyroflow.exe or export will fall back to 2-pass vidstab."
                )
        elif stab.engine == "deshake":
            self.inspector.set_stabilization_status(
                f"Fast 1-Pass Deshake (shakiness={stab.shakiness}, zoom={stab.zoom}%) — applies live in preview & export"
            )
        else:
            preset_name = STABILIZATION_PRESETS.get(stab.preset).name if stab.preset in STABILIZATION_PRESETS else stab.preset
            hw_note = "HEVC hwaccel" if stab.use_hevc_hwaccel else "CPU decode"
            self.inspector.set_stabilization_status(
                f"{preset_name} (shakiness={stab.shakiness}, smoothing={stab.smoothing}, zoom={stab.zoom}%, {hw_note}) — "
                "fast preview active; export uses full 2-pass vidstab."
            )
        self._refresh_workflow_checklist()
        # If video is currently playing, restart the stream seamlessly with the new stabilization setting
        if self._preview_stream is not None:
            self._on_play_toggled(True)
        else:
            self._request_preview_refresh()

    def _on_stabilize_detect_shake(self) -> None:
        if not self.project.timeline.clips:
            QMessageBox.information(self, "Auto-Detect Shake", "Import at least one video clip first.")
            return
        if not has_ffmpeg():
            QMessageBox.critical(self, "FFmpeg Missing", "FFmpeg executable was not found.")
            return
        if self._shake_detect_thread is not None and self._shake_detect_thread.isRunning():
            return

        # Sample around the current playhead (or 20% into the first clip so rider is moving)
        mapping = self.project.timeline.map_timeline_time(self._playhead)
        if mapping is not None:
            clip = mapping.clip
            sample_start = max(clip.in_point, mapping.source_time_s)
            clip_end = clip.out_point if clip.out_point is not None else clip.media_info.duration
        else:
            clip = self.project.timeline.clips[0]
            clip_end = clip.out_point if clip.out_point is not None else clip.media_info.duration
            sample_start = clip.in_point + min(5.0, max(0.0, (clip_end - clip.in_point) * 0.2))
        sample_dur = min(6.0, max(1.0, clip_end - sample_start))

        self.inspector.set_stabilization_status(
            f"Measuring cycling camera shake on {clip.label} ({sample_dur:.0f}s sample)…",
            running=True,
        )
        self._shake_detect_thread = ShakeDetectThread(
            source_path=clip.source_path,
            sample_start_s=sample_start,
            sample_duration_s=sample_dur,
            use_hwaccel=self.project.stabilization.use_hevc_hwaccel,
            parent=self,
        )
        self._shake_detect_thread.detection_finished.connect(self._on_shake_detect_finished)
        self._shake_detect_thread.start()

    def _on_shake_detect_finished(self, success: bool, report: Optional[ShakeReport], message: str) -> None:
        if success and report is not None:
            stab = self.project.stabilization
            stab.apply_preset(report.recommended_preset)
            stab.shakiness = report.recommended_shakiness
            stab.smoothing = report.recommended_smoothing
            stab.zoom = report.recommended_zoom
            self.inspector.prefer_hevc_encoder()
            self._sync_inspector_from_project()
            self.inspector.set_stabilization_status(report.summary, running=False)
            self.statusBar().showMessage(report.summary, 6000)
            if self._preview_stream is not None:
                self._on_play_toggled(True)
        else:
            self.inspector.set_stabilization_status(message, running=False)
            self.statusBar().showMessage(message, 5000)

    def _on_stabilize_analyze(self) -> None:
        if not self.project.timeline.clips:
            QMessageBox.information(self, "Stabilization", "Import at least one video clip first.")
            return
        stab = self.project.stabilization
        if stab.engine == "gyroflow":
            if not has_gyroflow(stab.gyroflow_custom_bin):
                QMessageBox.warning(
                    self,
                    "Gyroflow Not Found",
                    "Gyroflow.exe was not found. Use the Windows installer (which bundles Gyroflow) "
                    "or click 'Gyroflow…' in the Workflow tab to select Gyroflow.exe.",
                )
                return
        elif not has_ffmpeg():
            QMessageBox.critical(self, "FFmpeg Missing", "FFmpeg executable was not found.")
            return
        if self._stabilize_thread is not None and self._stabilize_thread.isRunning():
            return

        start_msg = (
            "Starting Gyroflow CLI stabilization…"
            if stab.engine == "gyroflow"
            else "Starting Pass 1 motion analysis…"
        )
        self.inspector.set_stabilization_status(start_msg, progress=0.0, running=True)
        self._stabilize_thread = StabilizeAnalyzeThread(
            timeline=self.project.timeline,
            stabilization=stab,
            parent=self,
        )
        self._stabilize_thread.progress_changed.connect(
            lambda f, txt: self.inspector.set_stabilization_status(txt, progress=f, running=True)
        )
        self._stabilize_thread.analysis_finished.connect(self._on_stabilize_finished)
        self._stabilize_thread.start()

    def _on_stabilize_cancel(self) -> None:
        if self._stabilize_thread is not None and self._stabilize_thread.isRunning():
            self._stabilize_thread.cancel()
            self.inspector.set_stabilization_status("Cancelling stabilization…", running=True)

    def _on_stabilize_finished(self, success: bool, message: str) -> None:
        self.inspector.set_stabilization_status(message, progress=1.0 if success else None, running=False)
        self.statusBar().showMessage(message, 6000)
        if success:
            if self._preview_stream is not None:
                self._on_play_toggled(True)
            else:
                self._request_preview_refresh()

    def _on_highlights_requested(self, cfg: HighlightReelConfig) -> None:
        if self._highlights_thread is not None and self._highlights_thread.isRunning():
            return

        # Always analyze the original full ride if user re-rolls highlights settings
        source_timeline = (
            Timeline.from_dict(self._full_timeline_backup)
            if self._full_timeline_backup is not None
            else self.project.timeline
        )
        if not source_timeline.clips:
            QMessageBox.information(
                self,
                "Auto 30s Highlights",
                "Import at least one video clip before creating a Highlights Reel.",
            )
            return

        cfg.ftp_watts = self.project.active_layout.ftp_watts
        cfg.max_hr = self.project.active_layout.max_hr
        cfg.units = self.project.active_layout.units
        self._highlights_pending_cfg = cfg

        if self._preview_stream is not None:
            self._stop_preview_stream()
            self.timeline_widget.set_playing(False)
            self.preview_canvas.set_playing_state(False)

        self.inspector.set_highlights_state(
            f"Scanning ride for top {int(round(cfg.target_duration_s))}s action moments…",
            progress=0.05,
            running=True,
        )
        self._highlights_thread = HighlightsBuilderThread(
            timeline=source_timeline,
            config=cfg,
            series=self.series,
            parent=self,
        )
        self._highlights_thread.progress_changed.connect(
            lambda f, txt: self.inspector.set_highlights_state(txt, progress=f, running=True)
        )
        self._highlights_thread.highlights_finished.connect(self._on_highlights_finished)
        self._highlights_thread.start()

    def _on_highlights_finished(
        self,
        success: bool,
        result: Optional[HighlightReelResult],
        message: str,
    ) -> None:
        if success and result is not None:
            if self._full_timeline_backup is None:
                self._full_timeline_backup = self.project.timeline.to_dict()

            self.project.timeline = result.timeline
            self._playhead = 0.0
            self.timeline_widget.set_timeline(self.project.timeline)
            for clip in self.project.timeline.clips:
                if Path(clip.source_path).is_file():
                    self._schedule_thumbnails(clip.id, clip.source_path, clip.media_info.duration)

            target_aspect = (
                self._highlights_pending_cfg.aspect_ratio
                if self._highlights_pending_cfg is not None
                else "16:9"
            )
            if target_aspect in ("16:9", "9:16") and (
                self.project.active_aspect != target_aspect or self._transparent_preview
            ):
                self.inspector.set_export_mode(target_aspect)

            self._on_timeline_modified()
            self.inspector.set_highlights_state(
                result.summary,
                progress=1.0,
                running=False,
                can_restore=True,
            )
            self.statusBar().showMessage(result.summary, 7000)
        else:
            self.inspector.set_highlights_state(
                message,
                progress=None,
                running=False,
                can_restore=self._full_timeline_backup is not None,
            )
            self.statusBar().showMessage(message, 6000)

    def _on_restore_full_timeline(self) -> None:
        if self._full_timeline_backup is None:
            return
        if self._preview_stream is not None:
            self._stop_preview_stream()
            self.timeline_widget.set_playing(False)
            self.preview_canvas.set_playing_state(False)

        self.project.timeline = Timeline.from_dict(self._full_timeline_backup)
        self._full_timeline_backup = None
        self._playhead = 0.0
        self.timeline_widget.set_timeline(self.project.timeline)
        for clip in self.project.timeline.clips:
            if Path(clip.source_path).is_file():
                self._schedule_thumbnails(clip.id, clip.source_path, clip.media_info.duration)
        self._on_timeline_modified()
        self.inspector.set_highlights_state(
            "Restored original full-ride timeline",
            progress=None,
            running=False,
            can_restore=False,
        )
        self.statusBar().showMessage("Restored full ride timeline", 4000)

    def _on_intro_outro_changed(self, intro_outro) -> None:
        self.project.timeline.intro_outro = intro_outro
        total = self.project.timeline.output_duration()
        self._playhead = max(0.0, min(self._playhead, total))
        self.timeline_widget.set_playhead(self._playhead)
        self.timeline_widget.refresh()
        self._request_preview_refresh()
        self._update_status_bar()
        self._refresh_size_estimate()

    def _on_style_preset_applied(self, theme_id: str) -> None:
        self.project.sync_shared_layout_settings()
        self.preview_canvas.rebuild_gauges()
        self._refresh_workflow_checklist()
        theme = OVERLAY_THEMES.get(theme_id)
        if theme is not None:
            self.statusBar().showMessage(f"Applied overlay style: {theme.name}", 4000)

    def _on_import_music(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import Background Music (MP3 / WAV / M4A)",
            "",
            "Audio Files (*.mp3 *.MP3 *.wav *.WAV *.m4a *.aac *.flac *.ogg);;All Files (*)",
        )
        if not path:
            return
        try:
            info = probe_audio(path)
        except Exception as exc:
            logger.exception("Failed probing audio file %s", path)
            QMessageBox.critical(self, "Audio Import Error", str(exc))
            return

        self.project.timeline.audio_track = AudioTrack(
            source_path=path,
            duration=info.duration,
            enabled=True,
            volume=0.45,
            loop=True,
        )
        # Default GoPro audio slightly reduced (85%) when mixing music for clean balance
        if self.project.timeline.gopro_audio_volume >= 0.99:
            self.project.timeline.gopro_audio_volume = 0.85
        self._sync_inspector_all()
        self._refresh_size_estimate()
        self.statusBar().showMessage(
            f"Loaded music track '{Path(path).name}' ({info.duration / 60:.1f} min) — adjust mix in Colour & Audio tab",
            6000,
        )

    def _on_remove_music(self) -> None:
        self.project.timeline.audio_track = None
        self._sync_inspector_all()
        self._refresh_size_estimate()
        self.statusBar().showMessage("Removed background music track", 3000)

    def _on_audio_mix_changed(self) -> None:
        self.project.timeline.gopro_audio_volume = self.inspector.gopro_audio_volume()
        self._refresh_workflow_checklist()
        self._refresh_size_estimate()

    def _on_timeline_modified(self) -> None:
        if self._preview_stream is not None:
            self._stop_preview_stream()
            self.timeline_widget.set_playing(False)
            self.preview_canvas.set_playing_state(False)
        total = self.project.timeline.output_duration()
        self._playhead = max(0.0, min(self._playhead, total))
        self.timeline_widget.set_playhead(self._playhead)
        self.timeline_widget.refresh()
        self._refresh_highlights_and_overlays()
        self._request_preview_refresh()
        self._update_status_bar()
        self._refresh_size_estimate()
        self._refresh_workflow_checklist()

    def _on_auto_sync(self) -> None:
        if self.series is None:
            QMessageBox.information(self, "Auto-Sync", "Load a .fit file first.")
            return
        off = self.project.timeline.auto_sync_offset(self.series)
        self.inspector.set_offset_display(off)
        self._refresh_highlights_and_overlays()
        self.statusBar().showMessage(f"Auto-sync applied (offset: {off:+.1f}s)", 4000)

    def _on_offset_changed(self, value: float) -> None:
        self.project.timeline.telemetry_offset_s = value
        self._refresh_highlights_and_overlays()

    def _on_sync_activity_time_selected(self, elapsed_s: float) -> None:
        """Snap telemetry_offset_s so the current video playhead matches `elapsed_s` in the FIT track."""
        if self.series is None:
            return
        target_fit_utc = self.series.start_timestamp + elapsed_s
        mapping = self.project.timeline.map_timeline_time(self._playhead)
        if mapping is not None and mapping.source_utc is not None:
            new_offset = round(target_fit_utc - mapping.source_utc, 1)
        else:
            new_offset = round(elapsed_s - self._playhead, 1)
        self.project.timeline.telemetry_offset_s = new_offset
        self.inspector.set_offset_display(new_offset)
        self._refresh_highlights_and_overlays()

    def _on_sync_offset_nudge(self, delta_s: float) -> None:
        new_offset = round(self.project.timeline.telemetry_offset_s + delta_s, 1)
        self.project.timeline.telemetry_offset_s = new_offset
        self.inspector.set_offset_display(new_offset)
        self._refresh_highlights_and_overlays()

    def _on_layout_settings_changed(self) -> None:
        self.project.sync_shared_layout_settings()
        self._refresh_overlays_and_sync_map()

    def _on_gauge_visibility_changed(self) -> None:
        self.preview_canvas.rebuild_gauges()

    def _on_canvas_layout_changed(self) -> None:
        self.inspector.set_selected_gauge(self.inspector._selected_gauge_kind)

    def _on_gauge_selected(self, kind: str) -> None:
        self.inspector.set_selected_gauge(kind)

    def _on_canvas_before_after(self, checked: bool) -> None:
        self.inspector.set_before_after_checked(checked)

    def _on_color_settings_changed(self) -> None:
        if self._preview_stream is not None:
            self._preview_stream.update_color_settings(self.project.color_settings)
        else:
            self._request_preview_refresh()

    def _refresh_size_estimate(self) -> None:
        if not self.project.timeline.clips:
            self.inspector.set_size_estimate_text("Import a video clip to estimate file size")
            return
        settings = self.inspector.current_export_settings()
        src_mb, est_mb, vid_kbps = estimate_export_size_mb(
            self.project.timeline,
            settings,
            layout=self.project.active_layout,
        )

        def _fmt_sz(mb: float) -> str:
            return f"{mb / 1024.0:.2f} GB" if mb >= 1024.0 else f"{mb:.0f} MB"

        if src_mb > 0.5:
            self.inspector.set_size_estimate_text(
                f"Source: {_fmt_sz(src_mb)}  →  Est. Export: ~{_fmt_sz(est_mb)} ({vid_kbps / 1000.0:.1f} Mbps)"
            )
        else:
            self.inspector.set_size_estimate_text(
                f"Est. Export: ~{_fmt_sz(est_mb)} ({vid_kbps / 1000.0:.1f} Mbps)"
            )

    def _on_export_mode_changed(self, mode: str) -> None:
        if self._preview_stream is not None:
            self._stop_preview_stream()
            self.timeline_widget.set_playing(False)
        if mode == "9:16":
            self.project.active_aspect = "9:16"
            self._transparent_preview = False
        elif mode == "16:9":
            self.project.active_aspect = "16:9"
            self._transparent_preview = False
        else:
            self._transparent_preview = True

        self.project.sync_shared_layout_settings()
        self.preview_canvas.set_layout(
            self.project.active_layout, transparent_mode=self._transparent_preview
        )
        self._sync_inspector_all()
        self._request_preview_refresh()
        self._refresh_size_estimate()

    def _on_save_layout_json(self) -> None:
        start_dir = str(get_user_presets_dir())
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Gauge Layout Preset",
            str(Path(start_dir) / f"layout_{self.project.active_aspect.replace(':', 'x')}.json"),
            "Layout JSON (*.json)",
        )
        if not path:
            return
        self.project.active_layout.save_json(path)
        self.statusBar().showMessage(f"Saved gauge layout to {Path(path).name}", 4000)

    def _on_load_layout_json(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Load Gauge Layout Preset", str(get_user_presets_dir()), "Layout JSON (*.json)"
        )
        if not path:
            return
        try:
            loaded = GaugeLayout.load_json(path)
        except Exception as exc:
            QMessageBox.critical(self, "Layout Load Error", str(exc))
            return
        if loaded.aspect_ratio == "9:16":
            self.project.layout_9_16 = loaded
            self.project.active_aspect = "9:16"
        else:
            self.project.layout_16_9 = loaded
            self.project.active_aspect = "16:9"
        self.preview_canvas.set_layout(
            self.project.active_layout, transparent_mode=self._transparent_preview
        )
        self._sync_inspector_all()

    def _on_reset_layout(self) -> None:
        self._reset_aspect_layout(self.project.active_aspect)

    def _reset_aspect_layout(self, aspect: str) -> None:
        if aspect == "9:16":
            self.project.layout_9_16 = GaugeLayout.default_9_16()
        else:
            self.project.layout_16_9 = GaugeLayout.default_16_9()
        self.project.sync_shared_layout_settings()
        self.preview_canvas.set_layout(
            self.project.active_layout, transparent_mode=self._transparent_preview
        )
        self._sync_inspector_all()

    # ------------------------------------------------------------------
    # Export Execution
    # ------------------------------------------------------------------
    def _on_start_export(self, settings: ExportSettings) -> None:
        if not has_ffmpeg():
            QMessageBox.critical(
                self,
                "FFmpeg Missing",
                "FFmpeg executable was not found in bin/ or system PATH.",
            )
            return

        preset = settings.resolved_preset()
        if preset.mode == "video" and not self.project.timeline.clips:
            QMessageBox.warning(
                self, "No Clips", "Import at least one video clip before exporting."
            )
            return

        if preset.mode == "overlay_only" and self.project.timeline.total_duration() <= 0.0:
            if self.series is not None:
                settings.overlay_only_duration_s = min(self.series.duration_s, 300.0)
            else:
                settings.overlay_only_duration_s = 10.0

        self.project.export_settings = settings
        self.inspector.set_export_running(True)
        self.inspector.set_export_status("Starting single-pass FFmpeg pipeline…", reset_bar=True)

        self._export_thread = ExportThread(
            timeline=self.project.timeline,
            layout=self.project.active_layout,
            color_settings=self.project.color_settings,
            export_settings=settings,
            series=self.series,
            stabilization=self.project.stabilization,
        )
        self._export_thread.progress_changed.connect(self._on_export_progress)
        self._export_thread.export_finished.connect(self._on_export_finished)
        self._export_thread.start()

    def _on_cancel_export(self) -> None:
        if self._export_thread is not None and self._export_thread.isRunning():
            self._export_thread.cancel()
            self.inspector.set_export_status("Cancelling export…")

    def _on_export_progress(self, prog: ExportProgress) -> None:
        self.inspector.update_export_progress(prog)

    def _on_export_finished(self, result: ExportResult) -> None:
        self.inspector.set_export_running(False)
        if result.success:
            note = " (used CPU libx264 fallback)" if result.used_cpu_fallback else ""
            self.inspector.set_export_status(f"Done: {Path(result.output_path).name}{note}")
            QMessageBox.information(
                self,
                "Export Complete",
                f"Exported successfully using {result.encoder_used}{note}:\n{result.output_path}",
            )
        elif result.cancelled:
            self.inspector.set_export_status("Export cancelled", reset_bar=True)
        else:
            self.inspector.set_export_status("Export failed — see Diagnostics → Open Logs Folder")
            QMessageBox.critical(
                self,
                "Export Failed",
                f"{result.error_message}\n\nDetails logged to app.log:\n{result.stderr_tail[-500:]}",
            )

    # ------------------------------------------------------------------
    # Project Save / Load & Diagnostics
    # ------------------------------------------------------------------
    def _on_new_project(self) -> None:
        self._play_timer.stop()
        self._stop_preview_stream()
        self.timeline_widget.set_playing(False)
        self.preview_canvas.set_playing_state(False)
        self.project = StudioProject()
        self.project_path = None
        self.series = None
        self._full_timeline_backup = None
        self._playhead = 0.0
        self.timeline_widget.set_timeline(self.project.timeline)
        self.preview_canvas.set_telemetry_series(None)
        self.inspector.set_sync_map_series(None)
        self.preview_canvas.set_layout(self.project.active_layout, transparent_mode=False)
        self.preview_canvas.set_video_frames(None, None)
        self.inspector.set_fit_status("No .fit telemetry loaded")
        self.inspector.set_highlights_state(
            "Import clips (and optional .fit) to auto-cut a 30s action reel",
            progress=None,
            running=False,
            can_restore=False,
        )
        self._sync_inspector_all()
        self._update_status_bar()
        self._refresh_size_estimate()

    def _on_open_project(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Open CadenceCut Project",
            str(get_projects_dir()),
            f"CadenceCut Project (*{PROJECT_EXT} *.tstudio)",
        )
        if not path:
            return
        try:
            loaded = StudioProject.load(path)
        except Exception as exc:
            logger.exception("Failed opening project %s", path)
            QMessageBox.critical(self, "Project Open Error", str(exc))
            return

        self._stop_preview_stream()
        self.project = loaded
        self.project_path = Path(path)
        self._full_timeline_backup = None
        self._playhead = 0.0
        self.inspector.set_highlights_state(
            "Import clips (and optional .fit) to auto-cut a 30s action reel",
            progress=None,
            running=False,
            can_restore=False,
        )
        self.timeline_widget.set_timeline(self.project.timeline)
        for clip in self.project.timeline.clips:
            if Path(clip.source_path).is_file():
                self._schedule_thumbnails(clip.id, clip.source_path, clip.media_info.duration)

        if self.project.fit_path and Path(self.project.fit_path).is_file():
            self._load_fit_path(self.project.fit_path, auto_sync=False)
        else:
            self.series = None
            self.preview_canvas.set_telemetry_series(None)
            self.inspector.set_sync_map_series(None)

        self.preview_canvas.set_layout(self.project.active_layout, transparent_mode=False)
        if self.project.timeline.intro_outro.is_active():
            self.inspector.sync_intro_outro_controls(self.project.timeline.intro_outro)
        self._sync_inspector_all()
        self._on_timeline_modified()

    def _on_save_project(self) -> None:
        if self.project_path is None:
            self._on_save_project_as()
            return
        self.project.save(self.project_path)
        self.statusBar().showMessage(f"Saved project to {self.project_path.name}", 4000)

    def _on_save_project_as(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Save CadenceCut Project",
            str(get_projects_dir() / f"untitled{PROJECT_EXT}"),
            f"CadenceCut Project (*{PROJECT_EXT})",
        )
        if not path:
            return
        if not path.lower().endswith(PROJECT_EXT):
            path += PROJECT_EXT
        self.project_path = Path(path)
        self.project.save(self.project_path)
        self.statusBar().showMessage(f"Saved project to {self.project_path.name}", 4000)

    def _on_open_logs_folder(self) -> None:
        logs_dir = get_logs_dir()
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(logs_dir)))

    def _on_show_diagnostics(self) -> None:
        enc_lines = "\n".join(
            f"  • {e.label} ({e.name})" for e in self._detected_encoders
        ) or "  • (Probing…)"
        gf_status = (
            get_gyroflow_path(self.project.stabilization.gyroflow_custom_bin)
            if has_gyroflow(self.project.stabilization.gyroflow_custom_bin)
            else "Not found (optional)"
        )
        QMessageBox.information(
            self,
            "Diagnostics",
            f"CadenceCut v{APP_VERSION}\n\n"
            f"FFmpeg: {get_ffmpeg_path()}\n"
            f"FFprobe: {get_ffprobe_path()}\n"
            f"Gyroflow: {gf_status}\n"
            f"Logs: {get_logs_dir()}\n\n"
            f"Detected Encoders:\n{enc_lines}",
        )

    def closeEvent(self, event) -> None:
        self._play_timer.stop()
        self._stop_preview_stream()
        if self._stabilize_thread is not None and self._stabilize_thread.isRunning():
            self._stabilize_thread.cancel()
            self._stabilize_thread.wait(2000)
        if self._shake_detect_thread is not None and self._shake_detect_thread.isRunning():
            self._shake_detect_thread.wait(2000)
        if self._highlights_thread is not None and self._highlights_thread.isRunning():
            self._highlights_thread.cancel()
            self._highlights_thread.wait(2000)
        if self._export_thread is not None and self._export_thread.isRunning():
            self._export_thread.cancel()
            self._export_thread.wait(3000)
        if self._encoder_probe_thread is not None and self._encoder_probe_thread.isRunning():
            self._encoder_probe_thread.wait(1500)
        self._scrub_pool.waitForDone(1500)
        self._thumb_pool.waitForDone(1500)
        super().closeEvent(event)
