"""Tabbed Right Inspector Panel: Workflow & Stabilization, Telemetry & Sync, Colour & Audio/Music, and Export."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.color_grader import COLOR_PRESETS, ColorGradeSettings
from app.exporter import EXPORT_PRESETS, QUALITY_MODES, ExportProgress, ExportSettings
from app.fit_parser import TelemetrySample, TelemetrySeries
from app.gauge_layout import GAUGE_DISPLAY_NAMES, GAUGE_KINDS, OVERLAY_THEMES, GaugeLayout
from app.paths import get_luts_dir, get_user_presets_dir
from app.stabilizer import STABILIZATION_PRESETS, StabilizationSettings
from app.timeline import AudioTrack
from app.ui.sync_map_widget import SyncMapWidget
from app.video_probe import EncoderProfile, preferred_hevc_encoder


class InspectorPanel(QTabWidget):
    """Right-hand tabbed inspector: Workflow, Telemetry & Sync, Colour & Audio, and Export."""

    # Workflow & Stabilization signals
    import_videos_requested = Signal()
    import_folder_requested = Signal()
    stabilization_changed = Signal()
    stabilize_detect_shake_requested = Signal()
    stabilize_analyze_requested = Signal()
    stabilize_cancel_requested = Signal()

    # Telemetry & Sync signals
    fit_import_requested = Signal()
    auto_sync_requested = Signal()
    offset_changed = Signal(float)
    sync_activity_time_selected = Signal(float)
    sync_offset_nudge_requested = Signal(float)
    layout_settings_changed = Signal()
    gauge_visibility_changed = Signal()
    style_preset_applied = Signal(str)
    save_layout_requested = Signal()
    load_layout_requested = Signal()
    reset_layout_requested = Signal()

    # Colour & Audio / Music Mix signals
    color_settings_changed = Signal()
    before_after_requested = Signal(bool)
    music_import_requested = Signal()
    music_remove_requested = Signal()
    audio_mix_changed = Signal()

    # Export signals
    export_mode_changed = Signal(str)  # "16:9", "9:16", "overlay_only"
    export_config_changed = Signal()
    export_started = Signal(object)  # ExportSettings
    export_cancelled = Signal()

    def __init__(
        self,
        layout: GaugeLayout,
        color_settings: ColorGradeSettings,
        export_settings: ExportSettings,
        stabilization: Optional[StabilizationSettings] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._layout = layout
        self._color = color_settings
        self._export = export_settings
        self._stabilization = stabilization or StabilizationSettings()
        self._audio_track: Optional[AudioTrack] = None
        self._gopro_volume: float = 1.0
        self._selected_gauge_kind: str = "power"
        self._export_mode: str = "16:9"
        self._syncing = False
        self._encoders: List[EncoderProfile] = []
        self._encoders_probed: bool = False

        self.setMinimumWidth(355)
        self.setMaximumWidth(465)

        self._gauge_checkboxes: Dict[str, QCheckBox] = {}
        self._theme_buttons: Dict[str, QPushButton] = {}
        self._preset_buttons: Dict[str, QPushButton] = {}
        self._stab_buttons: Dict[str, QPushButton] = {}

        self.addTab(self._wrap_scroll(self._build_workflow_tab()), "Workflow")
        self.addTab(self._wrap_scroll(self._build_telemetry_tab()), "Telemetry & Sync")
        self.addTab(self._wrap_scroll(self._build_color_tab()), "Colour & Audio")
        self.addTab(self._wrap_scroll(self._build_export_tab()), "Export")

        self.sync_from_models(
            layout,
            color_settings,
            export_settings,
            offset_s=0.0,
            stabilization=self._stabilization,
            audio_track=None,
            gopro_volume=1.0,
        )

    @staticmethod
    def _wrap_scroll(widget: QWidget) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(widget)
        return scroll

    # ------------------------------------------------------------------
    # Tab 0: Workflow & GoPro-Like Stabilization
    # ------------------------------------------------------------------
    def _build_workflow_tab(self) -> QWidget:
        page = QWidget()
        vbox = QVBoxLayout(page)
        vbox.setContentsMargins(12, 12, 12, 12)
        vbox.setSpacing(12)

        # Guided GoPro Hero Checklist
        grp_steps = QGroupBox("GoPro Hero Guided Workflow")
        steps_v = QVBoxLayout(grp_steps)
        steps_v.setSpacing(7)

        self._wf_labels: Dict[str, QLabel] = {}
        step_defs = [
            ("clips", "1. Import GoPro Footage", "Import…", lambda: self.import_videos_requested.emit()),
            ("stab", "2. Stabilize Footage", "Cycling Smooth", lambda: self._on_stab_preset_clicked("cycling_road")),
            ("fit", "3. Sync .fit Telemetry", "Sync Tab →", lambda: self.setCurrentIndex(1)),
            ("style", "4. Overlay Style & Grade", "Colour Tab →", lambda: self.setCurrentIndex(2)),
            ("music", "5. Mix MP3 Background Audio", "Add MP3…", lambda: self.music_import_requested.emit()),
            ("export", "6. Export Video (HEVC)", "Export Tab →", lambda: self.setCurrentIndex(3)),
        ]
        for key, title, btn_txt, callback in step_defs:
            row = QHBoxLayout()
            row.setSpacing(8)
            lbl = QLabel(f"○  {title}")
            lbl.setStyleSheet("color: #cbd5e1; font-size: 12px;")
            row.addWidget(lbl, 1)
            btn = QPushButton(btn_txt)
            btn.setFixedHeight(26)
            btn.setStyleSheet("QPushButton { padding: 2px 10px; font-size: 11px; border-radius: 6px; }")
            btn.clicked.connect(callback)
            row.addWidget(btn)
            steps_v.addLayout(row)
            self._wf_labels[key] = lbl

        vbox.addWidget(grp_steps)

        # GoPro-Like Image Stabilization Studio
        grp_stab = QGroupBox("Cycling Video Stabilization (vidstab)")
        stab_v = QVBoxLayout(grp_stab)
        stab_v.setSpacing(9)

        hint = QLabel(
            "2-pass FFmpeg vidstabdetect + vidstabtransform (Gaussian smoothing & hardware HEVC decode). "
            "Edit preview uses fast downscaled smoothing; Export applies full-resolution 2-pass stabilization."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #94a3b8; font-size: 11px;")
        stab_v.addWidget(hint)

        stab_grid = QGridLayout()
        stab_grid.setSpacing(7)
        accents = {
            "off": "#64748b",
            "cycling_road": "#34d399",
            "gentle": "#38bdf8",
            "hypersmooth": "#818cf8",
            "boost": "#22d3ee",
            "deshake_fast": "#f59e0b",
        }
        for idx, (sid, preset) in enumerate(STABILIZATION_PRESETS.items()):
            btn = QPushButton(preset.name)
            btn.setCheckable(True)
            btn.setToolTip(preset.description)
            btn.setStyleSheet(
                f"QPushButton {{ border-left: 3px solid {accents.get(sid, '#818cf8')}; text-align: left; padding: 8px 10px; }}"
            )
            btn.clicked.connect(lambda _=False, p=sid: self._on_stab_preset_clicked(p))
            self._stab_buttons[sid] = btn
            stab_grid.addWidget(btn, idx // 2, idx % 2)
        stab_v.addLayout(stab_grid)

        sform = QFormLayout()
        sform.setSpacing(8)

        self._slider_stab_shakiness = QSlider(Qt.Horizontal)
        self._slider_stab_shakiness.setRange(1, 10)
        self._slider_stab_shakiness.setValue(7)
        self._slider_stab_shakiness.setToolTip(
            "vidstabdetect shakiness (1 = smooth gimbal, 7 = road cycling, 10 = rough gravel / MTB)"
        )
        self._lbl_stab_shakiness = QLabel("7 / 10")
        self._lbl_stab_shakiness.setFixedWidth(46)
        self._lbl_stab_shakiness.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._slider_stab_shakiness.valueChanged.connect(self._on_stab_sliders_changed)
        sform.addRow("Shakiness:", self._pair_slider(self._slider_stab_shakiness, self._lbl_stab_shakiness))

        self._slider_stab_accuracy = QSlider(Qt.Horizontal)
        self._slider_stab_accuracy.setRange(5, 15)
        self._slider_stab_accuracy.setValue(15)
        self._slider_stab_accuracy.setToolTip(
            "vidstabdetect motion-vector tracking accuracy (12-15 recommended for cycling roads)"
        )
        self._lbl_stab_accuracy = QLabel("15 / 15")
        self._lbl_stab_accuracy.setFixedWidth(46)
        self._lbl_stab_accuracy.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._slider_stab_accuracy.valueChanged.connect(self._on_stab_sliders_changed)
        sform.addRow("Detect Accuracy:", self._pair_slider(self._slider_stab_accuracy, self._lbl_stab_accuracy))

        self._slider_stab_smooth = QSlider(Qt.Horizontal)
        self._slider_stab_smooth.setRange(5, 60)
        self._slider_stab_smooth.setValue(30)
        self._lbl_stab_smooth = QLabel("30 fr")
        self._lbl_stab_smooth.setFixedWidth(46)
        self._lbl_stab_smooth.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._slider_stab_smooth.valueChanged.connect(self._on_stab_sliders_changed)
        sform.addRow("Smoothness:", self._pair_slider(self._slider_stab_smooth, self._lbl_stab_smooth))

        self._slider_stab_zoom = QSlider(Qt.Horizontal)
        self._slider_stab_zoom.setRange(0, 15)
        self._slider_stab_zoom.setValue(5)
        self._lbl_stab_zoom = QLabel("5%")
        self._lbl_stab_zoom.setFixedWidth(46)
        self._lbl_stab_zoom.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._slider_stab_zoom.valueChanged.connect(self._on_stab_sliders_changed)
        sform.addRow("Edge Crop/Zoom:", self._pair_slider(self._slider_stab_zoom, self._lbl_stab_zoom))

        self._chk_stab_hevc_hwaccel = QCheckBox("Hardware HEVC decode during analysis (-hwaccel auto)")
        self._chk_stab_hevc_hwaccel.setChecked(True)
        self._chk_stab_hevc_hwaccel.setToolTip(
            "Accelerates Pass 1 motion analysis on GoPro HEVC footage using GPU decode, with automatic CPU fallback"
        )
        self._chk_stab_hevc_hwaccel.toggled.connect(self._on_stab_sliders_changed)
        sform.addRow("", self._chk_stab_hevc_hwaccel)

        self._chk_stab_sharpen = QCheckBox("Post-stabilize crispness (subtle unsharp)")
        self._chk_stab_sharpen.setChecked(True)
        self._chk_stab_sharpen.toggled.connect(self._on_stab_sliders_changed)
        sform.addRow("", self._chk_stab_sharpen)
        stab_v.addLayout(sform)

        self._stab_progress = QProgressBar()
        self._stab_progress.setRange(0, 1000)
        self._stab_progress.setValue(0)
        self._stab_progress.setVisible(False)
        stab_v.addWidget(self._stab_progress)

        self._lbl_stab_status = QLabel("Stabilization Off — pick a preset or click Auto-Detect Shake")
        self._lbl_stab_status.setWordWrap(True)
        self._lbl_stab_status.setStyleSheet("color: #94a3b8; font-size: 11px;")
        stab_v.addWidget(self._lbl_stab_status)

        detect_row = QHBoxLayout()
        self._btn_stab_detect_shake = QPushButton("Auto-Detect Shake")
        self._btn_stab_detect_shake.setToolTip(
            "Scans a 6-second sample of your cycling clip (~1-2s) to measure jitter and set optimal shakiness, smoothing & zoom"
        )
        self._btn_stab_detect_shake.clicked.connect(self.stabilize_detect_shake_requested.emit)
        detect_row.addWidget(self._btn_stab_detect_shake)
        stab_v.addLayout(detect_row)

        an_row = QHBoxLayout()
        self._btn_stab_analyze = QPushButton("Analyze Clips (HEVC)")
        self._btn_stab_analyze.setProperty("accent", "true")
        self._btn_stab_analyze.setToolTip(
            "Pre-compute full Pass 1 motion vectors (.trf) with hardware HEVC decode for export"
        )
        self._btn_stab_analyze.clicked.connect(self.stabilize_analyze_requested.emit)
        an_row.addWidget(self._btn_stab_analyze, 2)

        self._btn_stab_cancel = QPushButton("Cancel")
        self._btn_stab_cancel.setProperty("danger", "true")
        self._btn_stab_cancel.setEnabled(False)
        self._btn_stab_cancel.clicked.connect(self.stabilize_cancel_requested.emit)
        an_row.addWidget(self._btn_stab_cancel, 1)
        stab_v.addLayout(an_row)

        vbox.addWidget(grp_stab)
        vbox.addStretch(1)
        return page

    # ------------------------------------------------------------------
    # Tab 1: Telemetry & Sync
    # ------------------------------------------------------------------
    def _build_telemetry_tab(self) -> QWidget:
        page = QWidget()
        vbox = QVBoxLayout(page)
        vbox.setContentsMargins(10, 10, 10, 10)
        vbox.setSpacing(10)

        # FIT File & Sync Group
        grp_fit = QGroupBox("Activity (.fit) & Sync")
        fit_layout = QVBoxLayout(grp_fit)

        row_pick = QHBoxLayout()
        btn_fit = QPushButton("Load .fit File…")
        btn_fit.setProperty("accent", "true")
        btn_fit.clicked.connect(self.fit_import_requested.emit)
        row_pick.addWidget(btn_fit)

        btn_auto_sync = QPushButton("Auto-Sync")
        btn_auto_sync.setToolTip("Align .fit activity timestamps with video creation_time")
        btn_auto_sync.clicked.connect(self.auto_sync_requested.emit)
        row_pick.addWidget(btn_auto_sync)
        fit_layout.addLayout(row_pick)

        self._lbl_fit_status = QLabel("No .fit telemetry loaded")
        self._lbl_fit_status.setWordWrap(True)
        self._lbl_fit_status.setStyleSheet("color: #94a3b8; font-size: 11px;")
        fit_layout.addWidget(self._lbl_fit_status)

        # Manual offset slider + 0.1s spinbox
        off_row = QHBoxLayout()
        off_row.addWidget(QLabel("Sync Offset:"))
        self._spin_offset = QDoubleSpinBox()
        self._spin_offset.setRange(-7200.0, 7200.0)
        self._spin_offset.setSingleStep(0.1)
        self._spin_offset.setDecimals(1)
        self._spin_offset.setSuffix(" s")
        self._spin_offset.valueChanged.connect(self._on_offset_spin_changed)
        off_row.addWidget(self._spin_offset)
        fit_layout.addLayout(off_row)

        self._slider_offset = QSlider(Qt.Horizontal)
        self._slider_offset.setRange(-600, 600)  # -60.0s .. +60.0s in 0.1s ticks
        self._slider_offset.setValue(0)
        self._slider_offset.valueChanged.connect(self._on_offset_slider_changed)
        fit_layout.addWidget(self._slider_offset)

        # Interactive GPS Corner / Landmark Sync Mini-Map
        self.sync_map = SyncMapWidget(self)
        self.sync_map.activity_time_selected.connect(self.sync_activity_time_selected.emit)
        self.sync_map.offset_nudge_requested.connect(self.sync_offset_nudge_requested.emit)
        fit_layout.addWidget(self.sync_map)

        vbox.addWidget(grp_fit)

        # Visual HUD Style Presets
        grp_style = QGroupBox("Overlay Style Presets")
        st_grid = QGridLayout(grp_style)
        st_grid.setSpacing(7)
        for idx, (tid, tpreset) in enumerate(OVERLAY_THEMES.items()):
            btn = QPushButton(tpreset.name)
            btn.setCheckable(True)
            btn.setToolTip(tpreset.description)
            btn.setStyleSheet(
                f"QPushButton {{ border-left: 3px solid {tpreset.accent_hex}; text-align: left; padding: 8px 10px; }}"
            )
            btn.clicked.connect(lambda _=False, t=tid: self._on_theme_clicked(t))
            self._theme_buttons[tid] = btn
            st_grid.addWidget(btn, idx // 2, idx % 2)
        vbox.addWidget(grp_style)

        # Smoothing, Units & Athlete Zones
        grp_zones = QGroupBox("Display, Zones & Privacy")
        form = QFormLayout(grp_zones)

        self._combo_smoothing = QComboBox()
        self._combo_smoothing.addItem("Instant (Raw)", "instant")
        self._combo_smoothing.addItem("3s Rolling Avg", "3s")
        self._combo_smoothing.addItem("10s Rolling Avg", "10s")
        self._combo_smoothing.currentIndexChanged.connect(self._on_layout_param_changed)
        form.addRow("Smoothing:", self._combo_smoothing)

        self._combo_units = QComboBox()
        self._combo_units.addItem("Metric (km/h, m, km)", "metric")
        self._combo_units.addItem("Imperial (mph, ft, mi)", "imperial")
        self._combo_units.currentIndexChanged.connect(self._on_layout_param_changed)
        form.addRow("Units:", self._combo_units)

        self._spin_ftp = QSpinBox()
        self._spin_ftp.setRange(50, 800)
        self._spin_ftp.setSuffix(" W")
        self._spin_ftp.valueChanged.connect(self._on_layout_param_changed)
        form.addRow("FTP (Power Zones):", self._spin_ftp)

        self._spin_max_hr = QSpinBox()
        self._spin_max_hr.setRange(110, 230)
        self._spin_max_hr.setSuffix(" bpm")
        self._spin_max_hr.valueChanged.connect(self._on_layout_param_changed)
        form.addRow("Max HR (HR Zones):", self._spin_max_hr)

        self._spin_privacy = QSpinBox()
        self._spin_privacy.setRange(0, 5000)
        self._spin_privacy.setSingleStep(100)
        self._spin_privacy.setSuffix(" m")
        self._spin_privacy.setToolTip("Hide start & end of route mini-map within this radius")
        self._spin_privacy.valueChanged.connect(self._on_layout_param_changed)
        form.addRow("Privacy Radius:", self._spin_privacy)

        vbox.addWidget(grp_zones)

        # Gauges Visibility & Selected Gauge Controls
        grp_gauges = QGroupBox("Gauges & Custom Logo")
        g_vbox = QVBoxLayout(grp_gauges)

        grid = QGridLayout()
        for idx, kind in enumerate(GAUGE_KINDS):
            cb = QCheckBox(GAUGE_DISPLAY_NAMES[kind])
            cb.toggled.connect(lambda checked, k=kind: self._on_gauge_toggled(k, checked))
            self._gauge_checkboxes[kind] = cb
            grid.addWidget(cb, idx // 2, idx % 2)
        g_vbox.addLayout(grid)

        # Selected gauge opacity/scale
        sel_form = QFormLayout()
        self._lbl_selected_gauge = QLabel("Selected Gauge: Power (W)")
        self._lbl_selected_gauge.setStyleSheet("color: #818cf8; font-weight: 600;")
        g_vbox.addWidget(self._lbl_selected_gauge)

        self._slider_gauge_scale = QSlider(Qt.Horizontal)
        self._slider_gauge_scale.setRange(40, 260)
        self._slider_gauge_scale.setValue(100)
        self._slider_gauge_scale.valueChanged.connect(self._on_selected_gauge_style_changed)
        sel_form.addRow("Scale:", self._slider_gauge_scale)

        self._slider_gauge_opacity = QSlider(Qt.Horizontal)
        self._slider_gauge_opacity.setRange(20, 100)
        self._slider_gauge_opacity.setValue(92)
        self._slider_gauge_opacity.valueChanged.connect(self._on_selected_gauge_style_changed)
        sel_form.addRow("Opacity:", self._slider_gauge_opacity)
        g_vbox.addLayout(sel_form)

        # Custom PNG Logo picker
        logo_row = QHBoxLayout()
        self._edit_logo = QLineEdit()
        self._edit_logo.setPlaceholderText("Optional PNG logo / watermark…")
        self._edit_logo.setReadOnly(True)
        logo_row.addWidget(self._edit_logo, 1)
        btn_logo = QPushButton("Browse…")
        btn_logo.clicked.connect(self._on_pick_logo)
        logo_row.addWidget(btn_logo)
        g_vbox.addLayout(logo_row)

        # Layout JSON Save/Load/Reset
        lay_row = QHBoxLayout()
        btn_save_lay = QPushButton("Save Layout…")
        btn_save_lay.clicked.connect(self.save_layout_requested.emit)
        btn_load_lay = QPushButton("Load Layout…")
        btn_load_lay.clicked.connect(self.load_layout_requested.emit)
        btn_reset_lay = QPushButton("Reset")
        btn_reset_lay.clicked.connect(self.reset_layout_requested.emit)
        lay_row.addWidget(btn_save_lay)
        lay_row.addWidget(btn_load_lay)
        lay_row.addWidget(btn_reset_lay)
        g_vbox.addLayout(lay_row)

        vbox.addWidget(grp_gauges)
        vbox.addStretch(1)
        return page

    # ------------------------------------------------------------------
    # Tab 2: Colour & Audio / MP3 Music Mixer
    # ------------------------------------------------------------------
    def _build_color_tab(self) -> QWidget:
        page = QWidget()
        vbox = QVBoxLayout(page)
        vbox.setContentsMargins(10, 10, 10, 10)
        vbox.setSpacing(10)

        # GoPro Preset Cards
        grp_presets = QGroupBox("GoPro Colour Presets")
        grid = QGridLayout(grp_presets)
        grid.setSpacing(6)
        for idx, (pid, preset) in enumerate(COLOR_PRESETS.items()):
            btn = QPushButton(preset.name)
            btn.setCheckable(True)
            btn.setToolTip(preset.description)
            btn.setStyleSheet(
                f"QPushButton {{ border-left: 4px solid {preset.accent_hex}; text-align: left; padding: 8px; }}"
            )
            btn.clicked.connect(lambda _=False, p=pid: self._on_preset_clicked(p))
            self._preset_buttons[pid] = btn
            grid.addWidget(btn, idx // 2, idx % 2)
        vbox.addWidget(grp_presets)

        # .cube 3D LUT loader
        grp_lut = QGroupBox("3D LUT (.cube)")
        lut_v = QVBoxLayout(grp_lut)
        lut_row = QHBoxLayout()
        self._edit_lut = QLineEdit()
        self._edit_lut.setPlaceholderText("No .cube LUT loaded")
        self._edit_lut.setReadOnly(True)
        lut_row.addWidget(self._edit_lut, 1)
        btn_lut = QPushButton("Load .cube…")
        btn_lut.clicked.connect(self._on_pick_lut)
        lut_row.addWidget(btn_lut)
        btn_clear_lut = QPushButton("Clear")
        btn_clear_lut.clicked.connect(self._on_clear_lut)
        lut_row.addWidget(btn_clear_lut)
        lut_v.addLayout(lut_row)
        vbox.addWidget(grp_lut)

        # Manual Grading Sliders
        grp_sliders = QGroupBox("Manual Grading")
        form = QFormLayout(grp_sliders)

        self._slider_exp, self._lbl_exp = self._make_grade_slider(-100, 100, 0)
        form.addRow("Exposure:", self._pair_slider(self._slider_exp, self._lbl_exp))

        self._slider_con, self._lbl_con = self._make_grade_slider(50, 200, 100)
        form.addRow("Contrast:", self._pair_slider(self._slider_con, self._lbl_con))

        self._slider_sat, self._lbl_sat = self._make_grade_slider(0, 200, 100)
        form.addRow("Saturation:", self._pair_slider(self._slider_sat, self._lbl_sat))

        self._slider_tmp, self._lbl_tmp = self._make_grade_slider(-100, 100, 0)
        form.addRow("Temperature:", self._pair_slider(self._slider_tmp, self._lbl_tmp))

        btn_row = QHBoxLayout()
        self._btn_before_after_tab = QPushButton("Compare Before / After")
        self._btn_before_after_tab.setCheckable(True)
        self._btn_before_after_tab.toggled.connect(self.before_after_requested.emit)
        btn_row.addWidget(self._btn_before_after_tab)

        btn_reset_grade = QPushButton("Reset Grade")
        btn_reset_grade.clicked.connect(self._on_reset_grade)
        btn_row.addWidget(btn_reset_grade)
        form.addRow(btn_row)

        vbox.addWidget(grp_sliders)

        # GoPro Audio Cleanup & Background Music (MP3) Mixer
        grp_audio = QGroupBox("Audio Cleanup & MP3 Music Mix")
        aud_v = QVBoxLayout(grp_audio)
        aud_v.setSpacing(8)

        self._chk_wind_noise = QCheckBox("Wind-Noise Reduction on GoPro Audio (120Hz HP + afftdn)")
        self._chk_wind_noise.toggled.connect(self._on_wind_noise_toggled)
        aud_v.addWidget(self._chk_wind_noise)

        m_pick = QHBoxLayout()
        btn_add_mp3 = QPushButton("+ Import MP3 / Audio…")
        btn_add_mp3.setProperty("accent", "true")
        btn_add_mp3.clicked.connect(self.music_import_requested.emit)
        m_pick.addWidget(btn_add_mp3, 2)

        self._btn_remove_mp3 = QPushButton("Remove")
        self._btn_remove_mp3.setEnabled(False)
        self._btn_remove_mp3.clicked.connect(self.music_remove_requested.emit)
        m_pick.addWidget(self._btn_remove_mp3, 1)
        aud_v.addLayout(m_pick)

        self._lbl_music_status = QLabel("No music track loaded")
        self._lbl_music_status.setWordWrap(True)
        self._lbl_music_status.setStyleSheet("color: #94a3b8; font-size: 11px;")
        aud_v.addWidget(self._lbl_music_status)

        m_flags = QHBoxLayout()
        self._chk_music_enabled = QCheckBox("Enable Music Mix")
        self._chk_music_enabled.setEnabled(False)
        self._chk_music_enabled.toggled.connect(self._on_audio_mix_ui_changed)
        m_flags.addWidget(self._chk_music_enabled)

        self._chk_music_loop = QCheckBox("Loop to Video")
        self._chk_music_loop.setChecked(True)
        self._chk_music_loop.setEnabled(False)
        self._chk_music_loop.toggled.connect(self._on_audio_mix_ui_changed)
        m_flags.addWidget(self._chk_music_loop)
        aud_v.addLayout(m_flags)

        mix_form = QFormLayout()

        self._slider_gopro_vol = QSlider(Qt.Horizontal)
        self._slider_gopro_vol.setRange(0, 150)
        self._slider_gopro_vol.setValue(100)
        self._lbl_gopro_vol = QLabel("100%")
        self._lbl_gopro_vol.setFixedWidth(40)
        self._lbl_gopro_vol.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._slider_gopro_vol.valueChanged.connect(self._on_audio_mix_ui_changed)
        mix_form.addRow("GoPro Audio:", self._pair_slider(self._slider_gopro_vol, self._lbl_gopro_vol))

        self._slider_music_vol = QSlider(Qt.Horizontal)
        self._slider_music_vol.setRange(0, 150)
        self._slider_music_vol.setValue(45)
        self._slider_music_vol.setEnabled(False)
        self._lbl_music_vol = QLabel("45%")
        self._lbl_music_vol.setFixedWidth(40)
        self._lbl_music_vol.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._slider_music_vol.valueChanged.connect(self._on_audio_mix_ui_changed)
        mix_form.addRow("Music Volume:", self._pair_slider(self._slider_music_vol, self._lbl_music_vol))

        t_row = QHBoxLayout()
        self._spin_music_start = QDoubleSpinBox()
        self._spin_music_start.setRange(0.0, 36000.0)
        self._spin_music_start.setSingleStep(1.0)
        self._spin_music_start.setSuffix("s")
        self._spin_music_start.setEnabled(False)
        self._spin_music_start.setToolTip("Timeline timestamp where music starts playing")
        self._spin_music_start.valueChanged.connect(self._on_audio_mix_ui_changed)
        t_row.addWidget(QLabel("At:"))
        t_row.addWidget(self._spin_music_start)

        self._spin_music_trim = QDoubleSpinBox()
        self._spin_music_trim.setRange(0.0, 36000.0)
        self._spin_music_trim.setSingleStep(1.0)
        self._spin_music_trim.setSuffix("s")
        self._spin_music_trim.setEnabled(False)
        self._spin_music_trim.setToolTip("Skip into the MP3 file by this many seconds")
        self._spin_music_trim.valueChanged.connect(self._on_audio_mix_ui_changed)
        t_row.addWidget(QLabel("Trim:"))
        t_row.addWidget(self._spin_music_trim)
        mix_form.addRow("Timing:", t_row)

        f_row = QHBoxLayout()
        self._spin_music_fade_in = QDoubleSpinBox()
        self._spin_music_fade_in.setRange(0.0, 15.0)
        self._spin_music_fade_in.setSingleStep(0.5)
        self._spin_music_fade_in.setValue(1.5)
        self._spin_music_fade_in.setSuffix("s")
        self._spin_music_fade_in.setEnabled(False)
        self._spin_music_fade_in.valueChanged.connect(self._on_audio_mix_ui_changed)
        f_row.addWidget(QLabel("In:"))
        f_row.addWidget(self._spin_music_fade_in)

        self._spin_music_fade_out = QDoubleSpinBox()
        self._spin_music_fade_out.setRange(0.0, 15.0)
        self._spin_music_fade_out.setSingleStep(0.5)
        self._spin_music_fade_out.setValue(2.5)
        self._spin_music_fade_out.setSuffix("s")
        self._spin_music_fade_out.setEnabled(False)
        self._spin_music_fade_out.valueChanged.connect(self._on_audio_mix_ui_changed)
        f_row.addWidget(QLabel("Out:"))
        f_row.addWidget(self._spin_music_fade_out)
        mix_form.addRow("Fades:", f_row)

        aud_v.addLayout(mix_form)
        vbox.addWidget(grp_audio)

        vbox.addStretch(1)
        return page

    def _make_grade_slider(self, lo: int, hi: int, val: int):
        slider = QSlider(Qt.Horizontal)
        slider.setRange(lo, hi)
        slider.setValue(val)
        lbl = QLabel(f"{val / 100.0:.2f}")
        lbl.setFixedWidth(40)
        lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        slider.valueChanged.connect(self._on_grade_slider_changed)
        return slider, lbl

    @staticmethod
    def _pair_slider(slider: QSlider, lbl: QLabel) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(slider, 1)
        h.addWidget(lbl)
        return w

    # ------------------------------------------------------------------
    # Tab 3: Export
    # ------------------------------------------------------------------
    def _build_export_tab(self) -> QWidget:
        page = QWidget()
        vbox = QVBoxLayout(page)
        vbox.setContentsMargins(10, 10, 10, 10)
        vbox.setSpacing(10)

        # Aspect / Mode toggle
        grp_mode = QGroupBox("Output Format & Aspect Ratio")
        mode_v = QVBoxLayout(grp_mode)
        mode_row = QHBoxLayout()
        self._btn_mode_16_9 = QPushButton("16:9 YouTube")
        self._btn_mode_9_16 = QPushButton("9:16 Shorts")
        self._btn_mode_overlay = QPushButton("Overlay Alpha")
        for btn, mode in (
            (self._btn_mode_16_9, "16:9"),
            (self._btn_mode_9_16, "9:16"),
            (self._btn_mode_overlay, "overlay_only"),
        ):
            btn.setCheckable(True)
            btn.clicked.connect(lambda _=False, m=mode: self._set_export_mode(m))
            mode_row.addWidget(btn)
        self._btn_mode_16_9.setChecked(True)
        mode_v.addLayout(mode_row)
        vbox.addWidget(grp_mode)

        # Encoder & Preset Form
        grp_enc = QGroupBox("Encoding & Hardware Acceleration")
        form = QFormLayout(grp_enc)

        self._combo_preset = QComboBox()
        self._combo_preset.currentIndexChanged.connect(self._on_export_preset_changed)
        form.addRow("Preset:", self._combo_preset)

        self._combo_encoder = QComboBox()
        self._combo_encoder.addItem("Probing encoders…", "")
        self._combo_encoder.currentIndexChanged.connect(lambda _: self.export_config_changed.emit())
        form.addRow("Encoder:", self._combo_encoder)

        self._combo_quality = QComboBox()
        for qid, qlabel in QUALITY_MODES.items():
            self._combo_quality.addItem(qlabel, qid)
        self._combo_quality.currentIndexChanged.connect(lambda _: self.export_config_changed.emit())
        form.addRow("Quality / Size:", self._combo_quality)

        self._combo_overlay_fps = QComboBox()
        for fps in (10, 15, 30):
            self._combo_overlay_fps.addItem(f"{fps} fps", fps)
        self._combo_overlay_fps.setCurrentIndex(1)  # 15 fps default
        form.addRow("Overlay Rate:", self._combo_overlay_fps)

        self._chk_hwaccel = QCheckBox("Use -hwaccel auto decode")
        self._chk_hwaccel.setChecked(True)
        form.addRow("", self._chk_hwaccel)

        self._chk_auto_fallback = QCheckBox("Auto fallback to libx264 on GPU error")
        self._chk_auto_fallback.setChecked(True)
        form.addRow("", self._chk_auto_fallback)

        self._lbl_size_estimate = QLabel("Est. Size: Import a clip to calculate")
        self._lbl_size_estimate.setWordWrap(True)
        self._lbl_size_estimate.setStyleSheet("color: #38bdf8; font-size: 11px; font-weight: 600;")
        form.addRow("File Size:", self._lbl_size_estimate)

        vbox.addWidget(grp_enc)

        # Destination path
        grp_out = QGroupBox("Destination")
        out_v = QVBoxLayout(grp_out)
        out_row = QHBoxLayout()
        self._edit_output = QLineEdit()
        self._edit_output.setPlaceholderText("Choose output video path…")
        out_row.addWidget(self._edit_output, 1)
        btn_browse = QPushButton("Browse…")
        btn_browse.clicked.connect(self._on_pick_output)
        out_row.addWidget(btn_browse)
        out_v.addLayout(out_row)
        vbox.addWidget(grp_out)

        # Progress & Export / Cancel buttons
        self._progress = QProgressBar()
        self._progress.setRange(0, 1000)
        self._progress.setValue(0)
        vbox.addWidget(self._progress)

        self._lbl_export_status = QLabel("Ready to export")
        self._lbl_export_status.setWordWrap(True)
        self._lbl_export_status.setStyleSheet("color: #94a3b8;")
        vbox.addWidget(self._lbl_export_status)

        act_row = QHBoxLayout()
        self._btn_export = QPushButton("Start Export")
        self._btn_export.setProperty("accent", "true")
        self._btn_export.setMinimumHeight(36)
        self._btn_export.clicked.connect(self._on_start_export)
        act_row.addWidget(self._btn_export, 2)

        self._btn_cancel_export = QPushButton("Cancel")
        self._btn_cancel_export.setProperty("danger", "true")
        self._btn_cancel_export.setMinimumHeight(36)
        self._btn_cancel_export.setEnabled(False)
        self._btn_cancel_export.clicked.connect(self.export_cancelled.emit)
        act_row.addWidget(self._btn_cancel_export, 1)
        vbox.addLayout(act_row)

        vbox.addStretch(1)
        self._populate_export_presets("16:9")
        return page

    # ------------------------------------------------------------------
    # External Sync Helpers
    # ------------------------------------------------------------------
    def sync_from_models(
        self,
        layout: GaugeLayout,
        color_settings: ColorGradeSettings,
        export_settings: ExportSettings,
        offset_s: float = 0.0,
        stabilization: Optional[StabilizationSettings] = None,
        audio_track: Optional[AudioTrack] = None,
        gopro_volume: Optional[float] = None,
    ) -> None:
        self._syncing = True
        try:
            self._layout = layout
            self._color = color_settings
            self._export = export_settings
            if stabilization is not None:
                self._stabilization = stabilization
            self._audio_track = audio_track
            if gopro_volume is not None:
                self._gopro_volume = gopro_volume

            # Workflow / Stabilization tab
            for sid, btn in self._stab_buttons.items():
                btn.setChecked(sid == self._stabilization.preset)
            self._slider_stab_shakiness.setValue(self._stabilization.shakiness)
            self._lbl_stab_shakiness.setText(f"{self._stabilization.shakiness} / 10")
            self._slider_stab_accuracy.setValue(self._stabilization.accuracy)
            self._lbl_stab_accuracy.setText(f"{self._stabilization.accuracy} / 15")
            self._slider_stab_smooth.setValue(self._stabilization.smoothing)
            self._lbl_stab_smooth.setText(f"{self._stabilization.smoothing} fr")
            self._slider_stab_zoom.setValue(self._stabilization.zoom)
            self._lbl_stab_zoom.setText(f"{self._stabilization.zoom}%")
            self._chk_stab_hevc_hwaccel.setChecked(self._stabilization.use_hevc_hwaccel)
            self._chk_stab_sharpen.setChecked(self._stabilization.sharpen)
            stab_on = self._stabilization.enabled
            is_vidstab = self._stabilization.engine == "vidstab"
            self._slider_stab_shakiness.setEnabled(stab_on)
            self._slider_stab_accuracy.setEnabled(stab_on and is_vidstab)
            self._slider_stab_smooth.setEnabled(stab_on)
            self._slider_stab_zoom.setEnabled(stab_on)
            self._chk_stab_hevc_hwaccel.setEnabled(stab_on and is_vidstab)
            self._chk_stab_sharpen.setEnabled(stab_on)
            self._btn_stab_analyze.setEnabled(stab_on and is_vidstab)

            # Telemetry tab
            self._spin_offset.setValue(offset_s)
            self._slider_offset.setValue(max(-600, min(600, int(round(offset_s * 10)))))

            for tid, btn in self._theme_buttons.items():
                btn.setChecked(tid == layout.theme)

            s_idx = self._combo_smoothing.findData(layout.smoothing)
            self._combo_smoothing.setCurrentIndex(max(0, s_idx))

            u_idx = self._combo_units.findData(layout.units)
            self._combo_units.setCurrentIndex(max(0, u_idx))

            self._spin_ftp.setValue(layout.ftp_watts)
            self._spin_max_hr.setValue(layout.max_hr)
            self._spin_privacy.setValue(int(round(layout.privacy_radius_m)))

            for kind, cb in self._gauge_checkboxes.items():
                desc = layout.gauges.get(kind)
                cb.setChecked(bool(desc and desc.visible))

            logo_desc = layout.gauges.get("custom_logo")
            self._edit_logo.setText(logo_desc.custom_image_path or "" if logo_desc else "")
            self.set_selected_gauge(self._selected_gauge_kind)

            # Colour & Audio tab
            for pid, btn in self._preset_buttons.items():
                btn.setChecked(pid == color_settings.preset)
            self._edit_lut.setText(color_settings.lut_path or "")
            self._slider_exp.setValue(int(round(color_settings.exposure * 100)))
            self._slider_con.setValue(int(round(color_settings.contrast * 100)))
            self._slider_sat.setValue(int(round(color_settings.saturation * 100)))
            self._slider_tmp.setValue(int(round(color_settings.temperature * 100)))
            self._update_grade_labels()
            self._chk_wind_noise.setChecked(color_settings.wind_noise_reduction)

            # Audio / MP3 Mix
            self._slider_gopro_vol.setValue(int(round(self._gopro_volume * 100)))
            self._lbl_gopro_vol.setText(f"{int(round(self._gopro_volume * 100))}%")
            has_music = audio_track is not None
            for w in (
                self._btn_remove_mp3,
                self._chk_music_enabled,
                self._chk_music_loop,
                self._slider_music_vol,
                self._spin_music_start,
                self._spin_music_trim,
                self._spin_music_fade_in,
                self._spin_music_fade_out,
            ):
                w.setEnabled(has_music)

            if audio_track is not None:
                dur_str = f" ({audio_track.duration / 60:.1f} min)" if audio_track.duration > 0 else ""
                self._lbl_music_status.setText(f"♫ {Path(audio_track.source_path).name}{dur_str}")
                self._lbl_music_status.setStyleSheet("color: #38bdf8; font-size: 11px; font-weight: 600;")
                self._chk_music_enabled.setChecked(audio_track.enabled)
                self._chk_music_loop.setChecked(audio_track.loop)
                self._slider_music_vol.setValue(int(round(audio_track.volume * 100)))
                self._lbl_music_vol.setText(f"{int(round(audio_track.volume * 100))}%")
                self._spin_music_start.setValue(audio_track.start_offset_s)
                self._spin_music_trim.setValue(audio_track.trim_in_s)
                self._spin_music_fade_in.setValue(audio_track.fade_in_s)
                self._spin_music_fade_out.setValue(audio_track.fade_out_s)
            else:
                self._lbl_music_status.setText("No music track loaded")
                self._lbl_music_status.setStyleSheet("color: #94a3b8; font-size: 11px;")
                self._chk_music_enabled.setChecked(False)

            # Export tab
            self._edit_output.setText(export_settings.output_path or "")
            q_idx = self._combo_quality.findData(export_settings.quality_mode)
            if q_idx >= 0:
                self._combo_quality.setCurrentIndex(q_idx)
            fps_idx = self._combo_overlay_fps.findData(export_settings.overlay_fps)
            if fps_idx >= 0:
                self._combo_overlay_fps.setCurrentIndex(fps_idx)
            self._chk_hwaccel.setChecked(export_settings.use_hwaccel)
            self._chk_auto_fallback.setChecked(export_settings.auto_fallback_to_cpu)
        finally:
            self._syncing = False

    def update_workflow_checklist(
        self,
        clip_count: int,
        stab_enabled: bool,
        stab_name: str,
        has_fit: bool,
        theme_name: str,
        music_name: Optional[str],
    ) -> None:
        """Update the GoPro Hero guided workflow checklist badges."""
        def _set(key: str, done: bool, text: str) -> None:
            lbl = self._wf_labels.get(key)
            if lbl is None:
                return
            icon = "✓" if done else "○"
            color = "#34d399" if done else "#cbd5e1"
            lbl.setText(f"{icon}  {text}")
            lbl.setStyleSheet(f"color: {color}; font-size: 12px; font-weight: {'600' if done else '400'};")

        _set("clips", clip_count > 0, f"1. Import GoPro Footage ({clip_count} clip{'s' if clip_count != 1 else ''})")
        _set("stab", stab_enabled, f"2. Stabilize Footage ({stab_name})")
        _set("fit", has_fit, "3. Sync .fit Telemetry" + (" (Loaded)" if has_fit else ""))
        _set("style", True, f"4. Overlay Style ({theme_name})")
        _set("music", bool(music_name), f"5. Music Mix ({music_name})" if music_name else "5. Mix MP3 Background Audio (Optional)")
        _set("export", False, "6. Export Final Video (HEVC)")

    def set_stabilization_status(self, text: str, progress: Optional[float] = None, running: bool = False) -> None:
        self._lbl_stab_status.setText(text)
        self._btn_stab_detect_shake.setEnabled(not running)
        self._btn_stab_analyze.setEnabled(
            (not running) and self._stabilization.enabled and self._stabilization.engine == "vidstab"
        )
        self._btn_stab_cancel.setEnabled(running)
        if progress is not None:
            self._stab_progress.setVisible(True)
            self._stab_progress.setValue(int(round(max(0.0, min(1.0, progress)) * 1000)))
        elif not running:
            self._stab_progress.setVisible(False)

    def set_fit_status(self, text: str) -> None:
        self._lbl_fit_status.setText(text)

    def set_sync_map_series(self, series: Optional[TelemetrySeries]) -> None:
        self.sync_map.set_series(series)

    def update_sync_map_sample(self, sample: Optional[TelemetrySample], units: str = "metric") -> None:
        self.sync_map.set_current_sample(sample, units=units)

    def set_offset_display(self, offset_s: float) -> None:
        """Update offset spinbox & slider without emitting offset_changed."""
        self._syncing = True
        try:
            self._spin_offset.setValue(offset_s)
            self._slider_offset.setValue(max(-600, min(600, int(round(offset_s * 10)))))
        finally:
            self._syncing = False

    def set_size_estimate_text(self, text: str) -> None:
        self._lbl_size_estimate.setText(text)

    def current_export_settings(self) -> ExportSettings:
        pid = str(self._combo_preset.currentData() or "youtube_1080p60")
        return ExportSettings(
            output_path=self._edit_output.text().strip(),
            preset_id=pid,
            encoder_name=str(self._combo_encoder.currentData() or "libx264"),
            quality_mode=str(self._combo_quality.currentData() or "match_source"),
            overlay_fps=int(self._combo_overlay_fps.currentData() or 15),
            use_hwaccel=self._chk_hwaccel.isChecked(),
            auto_fallback_to_cpu=self._chk_auto_fallback.isChecked(),
        )

    def set_selected_gauge(self, kind: str) -> None:
        self._selected_gauge_kind = kind
        desc = self._layout.gauges.get(kind)
        if desc is None:
            return
        self._syncing = True
        try:
            self._lbl_selected_gauge.setText(
                f"Selected Gauge: {GAUGE_DISPLAY_NAMES.get(kind, kind)}"
            )
            self._slider_gauge_scale.setValue(int(round(desc.scale * 100)))
            self._slider_gauge_opacity.setValue(int(round(desc.opacity * 100)))
        finally:
            self._syncing = False

    def set_available_encoders(self, encoders: List[EncoderProfile]) -> None:
        self._encoders = list(encoders)
        prev = str(self._combo_encoder.currentData() or "")
        if not prev and self._encoders_probed:
            prev = self._export.encoder_name
        self._encoders_probed = True

        self._combo_encoder.blockSignals(True)
        self._combo_encoder.clear()
        for enc in encoders:
            tag = "GPU" if enc.is_hardware else "CPU"
            self._combo_encoder.addItem(f"[{tag}] {enc.label}", enc.name)
        idx = self._combo_encoder.findData(prev) if prev else -1
        # Default to index 0 (highest-priority detected HEVC hardware encoder) on first probe
        self._combo_encoder.setCurrentIndex(idx if idx >= 0 else 0)
        self._combo_encoder.blockSignals(False)

        chosen = str(self._combo_encoder.currentData() or "libx264")
        self._export.encoder_name = chosen
        self.export_config_changed.emit()

    def prefer_hevc_encoder(self) -> Optional[str]:
        """Select the highest-priority detected HEVC encoder if available."""
        hevc_enc = preferred_hevc_encoder(self._encoders)
        if not hevc_enc:
            return None
        idx = self._combo_encoder.findData(hevc_enc)
        if idx >= 0 and self._combo_encoder.currentIndex() != idx:
            self._combo_encoder.setCurrentIndex(idx)
            self._export.encoder_name = hevc_enc
        return hevc_enc

    def set_before_after_checked(self, checked: bool) -> None:
        self._btn_before_after_tab.blockSignals(True)
        self._btn_before_after_tab.setChecked(checked)
        self._btn_before_after_tab.blockSignals(False)

    def set_export_running(self, running: bool) -> None:
        self._btn_export.setEnabled(not running)
        self._btn_cancel_export.setEnabled(running)

    def update_export_progress(self, prog: ExportProgress) -> None:
        self._progress.setValue(int(round(prog.fraction * 1000)))
        speed_txt = f"  ({prog.speed_x:.2f}x)" if prog.speed_x > 0 else ""
        self._lbl_export_status.setText(f"{prog.status_text}{speed_txt}")

    def set_export_status(self, text: str, reset_bar: bool = False) -> None:
        if reset_bar:
            self._progress.setValue(0)
        self._lbl_export_status.setText(text)

    # ------------------------------------------------------------------
    # Internal Event Handlers
    # ------------------------------------------------------------------
    def _on_stab_preset_clicked(self, preset_id: str) -> None:
        self._stabilization.apply_preset(preset_id)
        self._syncing = True
        try:
            for sid, btn in self._stab_buttons.items():
                btn.setChecked(sid == preset_id)
            self._slider_stab_shakiness.setValue(self._stabilization.shakiness)
            self._lbl_stab_shakiness.setText(f"{self._stabilization.shakiness} / 10")
            self._slider_stab_accuracy.setValue(self._stabilization.accuracy)
            self._lbl_stab_accuracy.setText(f"{self._stabilization.accuracy} / 15")
            self._slider_stab_smooth.setValue(self._stabilization.smoothing)
            self._lbl_stab_smooth.setText(f"{self._stabilization.smoothing} fr")
            self._slider_stab_zoom.setValue(self._stabilization.zoom)
            self._lbl_stab_zoom.setText(f"{self._stabilization.zoom}%")
            self._chk_stab_hevc_hwaccel.setChecked(self._stabilization.use_hevc_hwaccel)
            self._chk_stab_sharpen.setChecked(self._stabilization.sharpen)
            stab_on = self._stabilization.enabled
            is_vidstab = self._stabilization.engine == "vidstab"
            self._slider_stab_shakiness.setEnabled(stab_on)
            self._slider_stab_accuracy.setEnabled(stab_on and is_vidstab)
            self._slider_stab_smooth.setEnabled(stab_on)
            self._slider_stab_zoom.setEnabled(stab_on)
            self._chk_stab_hevc_hwaccel.setEnabled(stab_on and is_vidstab)
            self._chk_stab_sharpen.setEnabled(stab_on)
            self._btn_stab_analyze.setEnabled(stab_on and is_vidstab)
        finally:
            self._syncing = False
        if self._stabilization.enabled:
            self.prefer_hevc_encoder()
        self.stabilization_changed.emit()

    def _on_stab_sliders_changed(self) -> None:
        self._lbl_stab_shakiness.setText(f"{self._slider_stab_shakiness.value()} / 10")
        self._lbl_stab_accuracy.setText(f"{self._slider_stab_accuracy.value()} / 15")
        self._lbl_stab_smooth.setText(f"{self._slider_stab_smooth.value()} fr")
        self._lbl_stab_zoom.setText(f"{self._slider_stab_zoom.value()}%")
        if self._syncing:
            return
        self._stabilization.shakiness = self._slider_stab_shakiness.value()
        self._stabilization.accuracy = self._slider_stab_accuracy.value()
        self._stabilization.smoothing = self._slider_stab_smooth.value()
        self._stabilization.zoom = self._slider_stab_zoom.value()
        self._stabilization.use_hevc_hwaccel = self._chk_stab_hevc_hwaccel.isChecked()
        self._stabilization.sharpen = self._chk_stab_sharpen.isChecked()
        self.stabilization_changed.emit()

    def _on_theme_clicked(self, theme_id: str) -> None:
        self._layout.apply_style_preset(theme_id, update_visibility=True)
        self._syncing = True
        try:
            for tid, btn in self._theme_buttons.items():
                btn.setChecked(tid == theme_id)
            for kind, cb in self._gauge_checkboxes.items():
                desc = self._layout.gauges.get(kind)
                cb.setChecked(bool(desc and desc.visible))
        finally:
            self._syncing = False
        self.style_preset_applied.emit(theme_id)

    def _on_offset_spin_changed(self, value: float) -> None:
        if self._syncing:
            return
        self._slider_offset.blockSignals(True)
        self._slider_offset.setValue(max(-600, min(600, int(round(value * 10)))))
        self._slider_offset.blockSignals(False)
        self.offset_changed.emit(value)

    def _on_offset_slider_changed(self, ticks: int) -> None:
        if self._syncing:
            return
        val = ticks / 10.0
        self._spin_offset.blockSignals(True)
        self._spin_offset.setValue(val)
        self._spin_offset.blockSignals(False)
        self.offset_changed.emit(val)

    def _on_layout_param_changed(self) -> None:
        if self._syncing:
            return
        self._layout.smoothing = str(self._combo_smoothing.currentData() or "3s")
        self._layout.units = str(self._combo_units.currentData() or "metric")
        self._layout.ftp_watts = self._spin_ftp.value()
        self._layout.max_hr = self._spin_max_hr.value()
        self._layout.privacy_radius_m = float(self._spin_privacy.value())
        self.layout_settings_changed.emit()

    def _on_gauge_toggled(self, kind: str, checked: bool) -> None:
        if self._syncing:
            return
        desc = self._layout.gauges.get(kind)
        if desc is not None:
            desc.visible = checked
            self.gauge_visibility_changed.emit()

    def _on_selected_gauge_style_changed(self) -> None:
        if self._syncing:
            return
        desc = self._layout.gauges.get(self._selected_gauge_kind)
        if desc is not None:
            desc.scale = self._slider_gauge_scale.value() / 100.0
            desc.opacity = self._slider_gauge_opacity.value() / 100.0
            self.gauge_visibility_changed.emit()

    def _on_pick_logo(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Select PNG Logo / Watermark", "", "Images (*.png *.webp *.jpg)"
        )
        if not path:
            return
        desc = self._layout.gauges.get("custom_logo")
        if desc is not None:
            desc.custom_image_path = path
            desc.visible = True
            self._edit_logo.setText(path)
            self._gauge_checkboxes["custom_logo"].setChecked(True)
            self.gauge_visibility_changed.emit()

    def _on_preset_clicked(self, preset_id: str) -> None:
        self._color.apply_preset(preset_id)
        self._syncing = True
        try:
            for pid, btn in self._preset_buttons.items():
                btn.setChecked(pid == preset_id)
            self._slider_exp.setValue(int(round(self._color.exposure * 100)))
            self._slider_con.setValue(int(round(self._color.contrast * 100)))
            self._slider_sat.setValue(int(round(self._color.saturation * 100)))
            self._slider_tmp.setValue(int(round(self._color.temperature * 100)))
            self._update_grade_labels()
        finally:
            self._syncing = False
        self.color_settings_changed.emit()

    def _on_pick_lut(self) -> None:
        start_dir = str(get_luts_dir()) if get_luts_dir().is_dir() else ""
        path, _ = QFileDialog.getOpenFileName(
            self, "Select 3D LUT (.cube)", start_dir, "Cube 3D LUT (*.cube)"
        )
        if not path:
            return
        self._color.lut_path = path
        self._edit_lut.setText(path)
        self.color_settings_changed.emit()

    def _on_clear_lut(self) -> None:
        self._color.lut_path = None
        self._edit_lut.setText("")
        self.color_settings_changed.emit()

    def _update_grade_labels(self) -> None:
        self._lbl_exp.setText(f"{self._slider_exp.value() / 100.0:+.2f}")
        self._lbl_con.setText(f"{self._slider_con.value() / 100.0:.2f}")
        self._lbl_sat.setText(f"{self._slider_sat.value() / 100.0:.2f}")
        self._lbl_tmp.setText(f"{self._slider_tmp.value() / 100.0:+.2f}")

    def _on_grade_slider_changed(self) -> None:
        self._update_grade_labels()
        if self._syncing:
            return
        self._color.exposure = self._slider_exp.value() / 100.0
        self._color.contrast = self._slider_con.value() / 100.0
        self._color.saturation = self._slider_sat.value() / 100.0
        self._color.temperature = self._slider_tmp.value() / 100.0
        self.color_settings_changed.emit()

    def _on_reset_grade(self) -> None:
        self._color.reset()
        self._on_preset_clicked("neutral")
        self._edit_lut.setText("")

    def _on_wind_noise_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        self._color.wind_noise_reduction = checked
        self.color_settings_changed.emit()

    def _on_audio_mix_ui_changed(self) -> None:
        self._lbl_gopro_vol.setText(f"{self._slider_gopro_vol.value()}%")
        self._lbl_music_vol.setText(f"{self._slider_music_vol.value()}%")
        if self._syncing:
            return
        self._gopro_volume = self._slider_gopro_vol.value() / 100.0
        if self._audio_track is not None:
            self._audio_track.enabled = self._chk_music_enabled.isChecked()
            self._audio_track.loop = self._chk_music_loop.isChecked()
            self._audio_track.volume = self._slider_music_vol.value() / 100.0
            self._audio_track.start_offset_s = self._spin_music_start.value()
            self._audio_track.trim_in_s = self._spin_music_trim.value()
            self._audio_track.fade_in_s = self._spin_music_fade_in.value()
            self._audio_track.fade_out_s = self._spin_music_fade_out.value()
        self.audio_mix_changed.emit()

    def gopro_audio_volume(self) -> float:
        return self._slider_gopro_vol.value() / 100.0

    def _set_export_mode(self, mode: str) -> None:
        self._export_mode = mode
        self._btn_mode_16_9.setChecked(mode == "16:9")
        self._btn_mode_9_16.setChecked(mode == "9:16")
        self._btn_mode_overlay.setChecked(mode == "overlay_only")
        self._populate_export_presets(mode)
        self.export_mode_changed.emit(mode)

    def _populate_export_presets(self, mode: str) -> None:
        self._combo_preset.blockSignals(True)
        self._combo_preset.clear()
        for pid, preset in EXPORT_PRESETS.items():
            if mode == "overlay_only" and preset.mode == "overlay_only":
                self._combo_preset.addItem(preset.name, pid)
            elif mode in ("16:9", "9:16") and preset.mode == "video" and preset.aspect_ratio == mode:
                self._combo_preset.addItem(preset.name, pid)
        self._combo_preset.blockSignals(False)
        self._on_export_preset_changed()

    def _on_export_preset_changed(self) -> None:
        pid = self._combo_preset.currentData()
        if not pid or pid not in EXPORT_PRESETS:
            return
        preset = EXPORT_PRESETS[pid]
        is_overlay = preset.mode == "overlay_only"
        self._combo_encoder.setEnabled(not is_overlay)
        self._combo_quality.setEnabled(not is_overlay)
        self._chk_hwaccel.setEnabled(not is_overlay)
        current = self._edit_output.text().strip()
        if current:
            p = Path(current)
            if p.suffix.lower() != preset.container:
                self._edit_output.setText(str(p.with_suffix(preset.container)))
        self.export_config_changed.emit()

    def _on_pick_output(self) -> None:
        pid = str(self._combo_preset.currentData() or "youtube_1080p60")
        preset = EXPORT_PRESETS[pid]
        ext = preset.container
        flt = f"Video (*{ext})"
        default_name = f"TelemetryStudio_Export{ext}"
        path, _ = QFileDialog.getSaveFileName(self, "Save Export Video", default_name, flt)
        if path:
            if not path.lower().endswith(ext):
                path += ext
            self._edit_output.setText(path)

    def _on_start_export(self) -> None:
        out_path = self._edit_output.text().strip()
        if not out_path:
            self._on_pick_output()
            out_path = self._edit_output.text().strip()
            if not out_path:
                return

        settings = self.current_export_settings()
        settings.output_path = out_path
        self.export_started.emit(settings)
