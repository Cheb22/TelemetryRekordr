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
from app.highlights import HIGHLIGHT_MEDIUM_PRESETS, HighlightReelConfig
from app.paths import get_gyroflow_path, get_luts_dir, get_user_presets_dir, has_gyroflow
from app.stabilizer import STABILIZATION_PRESETS, StabilizationSettings
from app.timeline import AudioTrack, IntroOutroSettings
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
    highlights_requested = Signal(object)  # HighlightReelConfig
    restore_full_timeline_requested = Signal()
    intro_outro_changed = Signal(object)  # IntroOutroSettings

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
        default_stab_preset = "gyroflow_cycling" if has_gyroflow() else "cycling_road"
        default_stab_btn = "Gyroflow" if has_gyroflow() else "Cycling Smooth"
        step_defs = [
            ("clips", "1. Import GoPro Footage", "Import…", lambda: self.import_videos_requested.emit()),
            ("stab", "2. Stabilize Footage", default_stab_btn, lambda: self._on_stab_preset_clicked(default_stab_preset)),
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

        # Auto Action Highlights Reel (Strava / Instagram / YouTube Shorts + Logos & Fades)
        grp_hl = QGroupBox("Auto Highlights Reel (Strava / Social / Logos)")
        hl_v = QVBoxLayout(grp_hl)
        hl_v.setSpacing(8)

        hl_hint = QLabel(
            "Pick a platform preset (Strava 30s, Instagram Reels, YouTube Shorts, etc.), add optional "
            "Start/End brand logos and 1–3s fade-in/out, and auto-cut peak cycling action."
        )
        hl_hint.setWordWrap(True)
        hl_hint.setStyleSheet("color: #94a3b8; font-size: 11px;")
        hl_v.addWidget(hl_hint)

        hl_form = QFormLayout()
        hl_form.setSpacing(6)

        self._combo_hl_medium = QComboBox()
        for mid, mpreset in HIGHLIGHT_MEDIUM_PRESETS.items():
            self._combo_hl_medium.addItem(mpreset.name, mid)
        self._combo_hl_medium.addItem("Custom Length / Aspect…", "custom")
        self._combo_hl_medium.currentIndexChanged.connect(self._on_hl_medium_changed)
        hl_form.addRow("Platform:", self._combo_hl_medium)

        dur_row = QHBoxLayout()
        self._spin_hl_dur = QSpinBox()
        self._spin_hl_dur.setRange(10, 120)
        self._spin_hl_dur.setSingleStep(5)
        self._spin_hl_dur.setValue(30)
        self._spin_hl_dur.setSuffix(" s")
        self._spin_hl_dur.valueChanged.connect(self._on_hl_dur_changed)
        dur_row.addWidget(self._spin_hl_dur, 1)

        self._combo_hl_aspect = QComboBox()
        self._combo_hl_aspect.addItem("16:9 Widescreen", "16:9")
        self._combo_hl_aspect.addItem("9:16 Vertical", "9:16")
        dur_row.addWidget(self._combo_hl_aspect, 1)
        hl_form.addRow("Length / Aspect:", dur_row)

        self._combo_hl_cut = QComboBox()
        self._combo_hl_cut.addItem("2.0s — Rapid Fire", 2.0)
        self._combo_hl_cut.addItem("2.2s — Reels Snappy", 2.2)
        self._combo_hl_cut.addItem("2.5s — Fast Action", 2.5)
        self._combo_hl_cut.addItem("3.0s — Dynamic Quick Cuts", 3.0)
        self._combo_hl_cut.addItem("3.5s — Balanced Recap", 3.5)
        self._combo_hl_cut.addItem("4.0s — Smooth Cuts", 4.0)
        self._combo_hl_cut.setCurrentIndex(3)  # 3.0s default
        hl_form.addRow("Cut Pace:", self._combo_hl_cut)

        self._combo_hl_trans = QComboBox()
        self._combo_hl_trans.addItem("Hard Cuts (Snappy)", "none")
        self._combo_hl_trans.addItem("Quick Dissolve (0.25s)", "dissolve")
        self._combo_hl_trans.addItem("Quick Fade (0.25s)", "fade")
        hl_form.addRow("Cut Transitions:", self._combo_hl_trans)

        fade_row = QHBoxLayout()
        fade_row.setSpacing(6)
        self._spin_hl_fade_in = QDoubleSpinBox()
        self._spin_hl_fade_in.setRange(0.0, 3.0)
        self._spin_hl_fade_in.setSingleStep(0.5)
        self._spin_hl_fade_in.setDecimals(1)
        self._spin_hl_fade_in.setValue(1.5)
        self._spin_hl_fade_in.setSuffix(" s")
        self._spin_hl_fade_in.setToolTip("Intro fade-in from black (0.0s = Off, 1.0–3.0s recommended)")
        self._spin_hl_fade_in.valueChanged.connect(self._on_intro_outro_ui_changed)
        fade_row.addWidget(QLabel("In:"))
        fade_row.addWidget(self._spin_hl_fade_in, 1)

        self._spin_hl_fade_out = QDoubleSpinBox()
        self._spin_hl_fade_out.setRange(0.0, 3.0)
        self._spin_hl_fade_out.setSingleStep(0.5)
        self._spin_hl_fade_out.setDecimals(1)
        self._spin_hl_fade_out.setValue(1.5)
        self._spin_hl_fade_out.setSuffix(" s")
        self._spin_hl_fade_out.setToolTip("Outro fade-out to black (0.0s = Off, 1.0–3.0s recommended)")
        self._spin_hl_fade_out.valueChanged.connect(self._on_intro_outro_ui_changed)
        fade_row.addWidget(QLabel("Out:"))
        fade_row.addWidget(self._spin_hl_fade_out, 1)
        hl_form.addRow("Fade In / Out:", fade_row)

        # Start Logo Picker
        intro_logo_row = QHBoxLayout()
        self._edit_hl_intro_logo = QLineEdit()
        self._edit_hl_intro_logo.setPlaceholderText("Optional start logo (PNG/JPG)…")
        self._edit_hl_intro_logo.setReadOnly(True)
        intro_logo_row.addWidget(self._edit_hl_intro_logo, 1)
        btn_intro_logo = QPushButton("Pick…")
        btn_intro_logo.setFixedHeight(24)
        btn_intro_logo.clicked.connect(self._on_pick_hl_intro_logo)
        intro_logo_row.addWidget(btn_intro_logo)
        btn_intro_clr = QPushButton("×")
        btn_intro_clr.setFixedWidth(24)
        btn_intro_clr.clicked.connect(self._on_clear_hl_intro_logo)
        intro_logo_row.addWidget(btn_intro_clr)
        hl_form.addRow("Start Logo:", intro_logo_row)

        # End Logo Picker + Same-as-Start checkbox
        outro_logo_row = QHBoxLayout()
        self._edit_hl_outro_logo = QLineEdit()
        self._edit_hl_outro_logo.setPlaceholderText("Optional end logo (PNG/JPG)…")
        self._edit_hl_outro_logo.setReadOnly(True)
        outro_logo_row.addWidget(self._edit_hl_outro_logo, 1)
        btn_outro_logo = QPushButton("Pick…")
        btn_outro_logo.setFixedHeight(24)
        btn_outro_logo.clicked.connect(self._on_pick_hl_outro_logo)
        outro_logo_row.addWidget(btn_outro_logo)
        btn_outro_clr = QPushButton("×")
        btn_outro_clr.setFixedWidth(24)
        btn_outro_clr.clicked.connect(self._on_clear_hl_outro_logo)
        outro_logo_row.addWidget(btn_outro_clr)
        hl_form.addRow("End Logo:", outro_logo_row)

        self._chk_hl_same_logo = QCheckBox("Use same logo for Start & End")
        self._chk_hl_same_logo.setChecked(True)
        self._chk_hl_same_logo.toggled.connect(self._on_hl_same_logo_toggled)
        hl_form.addRow("", self._chk_hl_same_logo)

        self._chk_hl_chrono = QCheckBox("Keep ride order (uncheck for peak-action-first)")
        self._chk_hl_chrono.setChecked(True)
        hl_form.addRow("", self._chk_hl_chrono)
        hl_v.addLayout(hl_form)

        self._hl_progress = QProgressBar()
        self._hl_progress.setRange(0, 1000)
        self._hl_progress.setValue(0)
        self._hl_progress.setVisible(False)
        hl_v.addWidget(self._hl_progress)

        self._lbl_hl_status = QLabel("Import clips (and optional .fit) to auto-cut a 30s action reel")
        self._lbl_hl_status.setWordWrap(True)
        self._lbl_hl_status.setStyleSheet("color: #94a3b8; font-size: 11px;")
        hl_v.addWidget(self._lbl_hl_status)

        hl_btn_row = QHBoxLayout()
        self._btn_hl_build = QPushButton("⚡ Auto-Create 30s Highlights")
        self._btn_hl_build.setProperty("accent", "true")
        self._btn_hl_build.setToolTip(
            "Non-destructively builds a quick-cut action timeline; click 'Restore Full Ride' anytime to revert"
        )
        self._btn_hl_build.clicked.connect(self._on_build_highlights_clicked)
        hl_btn_row.addWidget(self._btn_hl_build, 2)

        self._btn_hl_restore = QPushButton("↩ Restore Full Ride")
        self._btn_hl_restore.setEnabled(False)
        self._btn_hl_restore.setToolTip("Restore your original full-length timeline before highlights were generated")
        self._btn_hl_restore.clicked.connect(self.restore_full_timeline_requested.emit)
        hl_btn_row.addWidget(self._btn_hl_restore, 1)
        hl_v.addLayout(hl_btn_row)

        vbox.addWidget(grp_hl)

        # Cycling Stabilization Studio (Gyroflow CLI + FFmpeg vidstab)
        grp_stab = QGroupBox("Cycling Video Stabilization (Gyroflow / vidstab)")
        stab_v = QVBoxLayout(grp_stab)
        stab_v.setSpacing(9)

        hint = QLabel(
            "Use bundled Gyroflow CLI for GoPro gyroscope + lens undistortion + horizon lock, "
            "or FFmpeg 2-pass vidstab for optical stabilization on any camera."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #94a3b8; font-size: 11px;")
        stab_v.addWidget(hint)

        stab_grid = QGridLayout()
        stab_grid.setSpacing(7)
        accents = {
            "off": "#64748b",
            "gyroflow_cycling": "#6366f1",
            "gyroflow_trail": "#06b6d4",
            "gyroflow_horizon": "#22d3ee",
            "cycling_road": "#34d399",
            "gentle": "#38bdf8",
            "hypersmooth": "#818cf8",
            "boost": "#a78bfa",
            "deshake_fast": "#f59e0b",
        }
        grid_idx = 0
        for sid, preset in STABILIZATION_PRESETS.items():
            btn = QPushButton(preset.name)
            btn.setCheckable(True)
            btn.setToolTip(preset.description)
            btn.setStyleSheet(
                f"QPushButton {{ border-left: 3px solid {accents.get(sid, '#818cf8')}; text-align: left; padding: 8px 10px; }}"
            )
            btn.clicked.connect(lambda _=False, p=sid: self._on_stab_preset_clicked(p))
            self._stab_buttons[sid] = btn
            if sid == "off":
                stab_grid.addWidget(btn, 0, 0, 1, 2)
            else:
                row = 1 + (grid_idx // 2)
                col = grid_idx % 2
                stab_grid.addWidget(btn, row, col)
                grid_idx += 1
        stab_v.addLayout(stab_grid)

        # --- Gyroflow CLI Controls Container ---
        self._gyroflow_controls = QWidget()
        gf_v = QVBoxLayout(self._gyroflow_controls)
        gf_v.setContentsMargins(0, 2, 0, 2)
        gf_v.setSpacing(7)

        gf_bin_row = QHBoxLayout()
        self._lbl_gf_bin = QLabel("")
        self._lbl_gf_bin.setWordWrap(True)
        gf_bin_row.addWidget(self._lbl_gf_bin, 1)
        btn_gf_bin = QPushButton("Gyroflow…")
        btn_gf_bin.setFixedHeight(24)
        btn_gf_bin.setStyleSheet("QPushButton { padding: 2px 8px; font-size: 11px; }")
        btn_gf_bin.setToolTip("Optional: browse to a custom Gyroflow.exe binary")
        btn_gf_bin.clicked.connect(self._on_pick_gyroflow_bin)
        gf_bin_row.addWidget(btn_gf_bin)
        gf_v.addLayout(gf_bin_row)

        gf_form = QFormLayout()
        gf_form.setSpacing(7)

        # Lens Profile selector (defaults to GoPro HERO 2024 Wide 16:9)
        lens_row = QHBoxLayout()
        self._combo_gf_lens = QComboBox()
        self._combo_gf_lens.addItem("GoPro HERO (2024) Wide 16:9", "gopro_hero_2024_wide")
        self._combo_gf_lens.addItem("Auto-Detect from Video", "auto")
        self._combo_gf_lens.addItem("Custom Lens JSON…", "custom")
        self._combo_gf_lens.setToolTip(
            "Bundled GoPro HERO (2024) Wide 16:9 profile ensures unmodded HERO 4K clips stabilize reliably out of the box"
        )
        self._combo_gf_lens.currentIndexChanged.connect(self._on_stab_sliders_changed)
        lens_row.addWidget(self._combo_gf_lens, 1)
        self._btn_gf_lens = QPushButton("…")
        self._btn_gf_lens.setFixedWidth(28)
        self._btn_gf_lens.setToolTip("Browse to a custom Gyroflow .json lens profile")
        self._btn_gf_lens.clicked.connect(self._on_pick_gyroflow_lens_profile)
        lens_row.addWidget(self._btn_gf_lens)
        gf_form.addRow("Lens Profile:", lens_row)

        self._slider_gf_smooth = QSlider(Qt.Horizontal)
        self._slider_gf_smooth.setRange(5, 100)
        self._slider_gf_smooth.setValue(25)
        self._slider_gf_smooth.setToolTip(
            "0.15s for handheld/trail shots, 0.25s for mounted bike/car glides (higher values crop 16:9 more aggressively)"
        )
        self._lbl_gf_smooth = QLabel("0.25s")
        self._lbl_gf_smooth.setFixedWidth(46)
        self._lbl_gf_smooth.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._slider_gf_smooth.valueChanged.connect(self._on_stab_sliders_changed)
        gf_form.addRow("Smoothness:", self._pair_slider(self._slider_gf_smooth, self._lbl_gf_smooth))

        self._combo_gf_horizon = QComboBox()
        self._combo_gf_horizon.addItem("On — Level Ground (Bike / Car)", "full")
        self._combo_gf_horizon.addItem("Banked Turns (Cycling Auto)", "banked")
        self._combo_gf_horizon.addItem("Off — Banked Leans / Action", "off")
        self._combo_gf_horizon.setToolTip(
            "On for walking, car, or bike mounts where you want level ground; Off for banked leans or action angles"
        )
        self._combo_gf_horizon.currentIndexChanged.connect(self._on_stab_sliders_changed)
        gf_form.addRow("Horizon Lock:", self._combo_gf_horizon)

        self._combo_gf_zoom_mode = QComboBox()
        self._combo_gf_zoom_mode.addItem("Dynamic Zoom (FOV 1.0)", "dynamic")
        self._combo_gf_zoom_mode.addItem("Static Zoom (Fixed Crop)", "static")
        self._combo_gf_zoom_mode.addItem("No Zoom", "none")
        self._combo_gf_zoom_mode.currentIndexChanged.connect(self._on_stab_sliders_changed)
        gf_form.addRow("Zoom Mode:", self._combo_gf_zoom_mode)

        self._slider_gf_zoom_speed = QSlider(Qt.Horizontal)
        self._slider_gf_zoom_speed.setRange(10, 100)  # 1.0s .. 10.0s in 0.1s steps
        self._slider_gf_zoom_speed.setValue(60)
        self._slider_gf_zoom_speed.setToolTip(
            "Dynamic zooming speed (5–7s recommended so the crop breathes smoothly instead of staying tight)"
        )
        self._lbl_gf_zoom_speed = QLabel("6.0s")
        self._lbl_gf_zoom_speed.setFixedWidth(46)
        self._lbl_gf_zoom_speed.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._slider_gf_zoom_speed.valueChanged.connect(self._on_stab_sliders_changed)
        gf_form.addRow("Zoom Speed:", self._pair_slider(self._slider_gf_zoom_speed, self._lbl_gf_zoom_speed))

        self._slider_gf_max_zoom = QSlider(Qt.Horizontal)
        self._slider_gf_max_zoom.setRange(105, 180)
        self._slider_gf_max_zoom.setValue(120)
        self._slider_gf_max_zoom.setToolTip(
            "Max dynamic crop limit (120% recommended for 4K 16:9; higher values can auto-export 2560×1440)"
        )
        self._lbl_gf_max_zoom = QLabel("120%")
        self._lbl_gf_max_zoom.setFixedWidth(46)
        self._lbl_gf_max_zoom.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._slider_gf_max_zoom.valueChanged.connect(self._on_stab_sliders_changed)
        gf_form.addRow("Zoom Limit:", self._pair_slider(self._slider_gf_max_zoom, self._lbl_gf_max_zoom))

        self._combo_gf_4k_res = QComboBox()
        self._combo_gf_4k_res.addItem("Auto 1440p if Zoom > 120%", "auto")
        self._combo_gf_4k_res.addItem("Always 2560×1440 (4K Clips)", "always")
        self._combo_gf_4k_res.addItem("Keep Native 4K (3840×2160)", "off")
        self._combo_gf_4k_res.setToolTip(
            "Avoids upscaling cropped pixels on 4K clips when dynamic zoom exceeds 120% (matches ~50 Mbps H.265 source bitrate)"
        )
        self._combo_gf_4k_res.currentIndexChanged.connect(self._on_stab_sliders_changed)
        gf_form.addRow("4K Output:", self._combo_gf_4k_res)

        self._chk_gf_optical = QCheckBox("Optical correction fallback (works even without gyro)")
        self._chk_gf_optical.setChecked(True)
        self._chk_gf_optical.setToolTip(
            "Passes --optical-correction 50 to Gyroflow 1.7+: refines gyro sync and stabilizes clips lacking gyro metadata"
        )
        self._chk_gf_optical.toggled.connect(self._on_stab_sliders_changed)
        gf_form.addRow("", self._chk_gf_optical)

        gf_pre_row = QHBoxLayout()
        self._edit_gf_preset = QLineEdit()
        self._edit_gf_preset.setPlaceholderText("Optional .gyroflow preset…")
        self._edit_gf_preset.setReadOnly(True)
        gf_pre_row.addWidget(self._edit_gf_preset, 1)
        btn_gf_pre = QPushButton("Load…")
        btn_gf_pre.clicked.connect(self._on_pick_gyroflow_preset)
        gf_pre_row.addWidget(btn_gf_pre)
        btn_gf_pre_clr = QPushButton("×")
        btn_gf_pre_clr.setFixedWidth(26)
        btn_gf_pre_clr.clicked.connect(self._on_clear_gyroflow_preset)
        gf_pre_row.addWidget(btn_gf_pre_clr)
        gf_form.addRow("Preset File:", gf_pre_row)

        gf_v.addLayout(gf_form)
        stab_v.addWidget(self._gyroflow_controls)

        # --- FFmpeg vidstab / deshake Controls Container ---
        self._vidstab_controls = QWidget()
        sform = QFormLayout(self._vidstab_controls)
        sform.setContentsMargins(0, 2, 0, 2)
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

        self._chk_stab_sharpen = QCheckBox("Post-stabilize crispness (subtle unsharp)")
        self._chk_stab_sharpen.setChecked(True)
        self._chk_stab_sharpen.toggled.connect(self._on_stab_sliders_changed)
        sform.addRow("", self._chk_stab_sharpen)
        stab_v.addWidget(self._vidstab_controls)

        # Shared GPU / HEVC decode option
        self._chk_stab_hevc_hwaccel = QCheckBox("GPU / Hardware HEVC acceleration (default)")
        self._chk_stab_hevc_hwaccel.setChecked(True)
        self._chk_stab_hevc_hwaccel.setToolTip(
            "Uses GPU acceleration in Gyroflow CLI and -hwaccel auto HEVC decode in vidstab Pass 1, with automatic CPU fallback"
        )
        self._chk_stab_hevc_hwaccel.toggled.connect(self._on_stab_sliders_changed)
        stab_v.addWidget(self._chk_stab_hevc_hwaccel)

        self._stab_progress = QProgressBar()
        self._stab_progress.setRange(0, 1000)
        self._stab_progress.setValue(0)
        self._stab_progress.setVisible(False)
        stab_v.addWidget(self._stab_progress)

        self._lbl_stab_status = QLabel("Stabilization Off — pick Gyroflow or a cycling preset above")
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
            "Pre-render Gyroflow stabilized cache or compute vidstab Pass 1 motion vectors for instant preview & export"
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
        self._combo_overlay_fps.addItem("5 fps (Ultra-Fast)", 5)
        self._combo_overlay_fps.addItem("10 fps (Recommended)", 10)
        self._combo_overlay_fps.addItem("15 fps (Smooth)", 15)
        self._combo_overlay_fps.addItem("30 fps (Max)", 30)
        self._combo_overlay_fps.setCurrentIndex(1)  # 10 fps default (10x FIT sensor rate)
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
            self._sync_stabilization_controls()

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
        can_pre = self._stabilization.enabled and self._stabilization.engine in ("vidstab", "gyroflow")
        self._btn_stab_analyze.setEnabled((not running) and can_pre)
        self._btn_stab_cancel.setEnabled(running)
        if progress is not None:
            self._stab_progress.setVisible(True)
            self._stab_progress.setValue(int(round(max(0.0, min(1.0, progress)) * 1000)))
        elif not running:
            self._stab_progress.setVisible(False)

    def current_intro_outro_settings(self) -> IntroOutroSettings:
        fade_in = float(self._spin_hl_fade_in.value())
        fade_out = float(self._spin_hl_fade_out.value())
        intro_logo = self._edit_hl_intro_logo.text().strip() or None
        outro_logo = (
            intro_logo
            if self._chk_hl_same_logo.isChecked()
            else (self._edit_hl_outro_logo.text().strip() or None)
        )
        return IntroOutroSettings(
            fade_in_s=fade_in,
            fade_out_s=fade_out,
            intro_logo_path=intro_logo,
            outro_logo_path=outro_logo,
            logo_duration_s=max(2.0, fade_in, fade_out),
        )

    def sync_intro_outro_controls(self, io: Optional[IntroOutroSettings]) -> None:
        if io is None:
            return
        self._syncing = True
        try:
            self._spin_hl_fade_in.setValue(io.fade_in_s)
            self._spin_hl_fade_out.setValue(io.fade_out_s)
            self._edit_hl_intro_logo.setText(io.intro_logo_path or "")
            self._edit_hl_outro_logo.setText(io.outro_logo_path or "")
            if io.intro_logo_path and io.outro_logo_path and io.intro_logo_path != io.outro_logo_path:
                self._chk_hl_same_logo.setChecked(False)
        finally:
            self._syncing = False

    def current_highlights_config(self) -> HighlightReelConfig:
        tr = str(self._combo_hl_trans.currentData() or "none")
        io = self.current_intro_outro_settings()
        return HighlightReelConfig(
            medium=str(self._combo_hl_medium.currentData() or "strava_30s"),
            target_duration_s=float(self._spin_hl_dur.value()),
            cut_duration_s=float(self._combo_hl_cut.currentData() or 3.0),
            aspect_ratio=str(self._combo_hl_aspect.currentData() or "16:9"),
            transition=tr,
            transition_duration=0.25 if tr != "none" else 0.0,
            chronological=self._chk_hl_chrono.isChecked(),
            fade_in_s=io.fade_in_s,
            fade_out_s=io.fade_out_s,
            intro_logo_path=io.intro_logo_path,
            outro_logo_path=io.outro_logo_path,
            logo_scale=io.logo_scale,
            ftp_watts=self._layout.ftp_watts,
            max_hr=self._layout.max_hr,
            units=self._layout.units,
        )

    def _on_hl_medium_changed(self) -> None:
        mid = str(self._combo_hl_medium.currentData() or "custom")
        preset = HIGHLIGHT_MEDIUM_PRESETS.get(mid)
        if preset is None:
            return
        self._spin_hl_dur.blockSignals(True)
        self._spin_hl_dur.setValue(int(round(preset.target_duration_s)))
        self._spin_hl_dur.blockSignals(False)

        a_idx = self._combo_hl_aspect.findData(preset.aspect_ratio)
        if a_idx >= 0:
            self._combo_hl_aspect.setCurrentIndex(a_idx)

        c_idx = self._combo_hl_cut.findData(preset.cut_duration_s)
        if c_idx >= 0:
            self._combo_hl_cut.setCurrentIndex(c_idx)
        self._update_hl_button_label()

    def _on_hl_dur_changed(self, _val: int) -> None:
        self._update_hl_button_label()

    def _update_hl_button_label(self) -> None:
        dur = int(self._spin_hl_dur.value())
        self._btn_hl_build.setText(f"⚡ Auto-Create {dur}s Highlights")

    def _on_intro_outro_ui_changed(self) -> None:
        if self._syncing:
            return
        self.intro_outro_changed.emit(self.current_intro_outro_settings())

    def _on_hl_same_logo_toggled(self, checked: bool) -> None:
        if checked:
            self._edit_hl_outro_logo.setText(self._edit_hl_intro_logo.text())
        self._on_intro_outro_ui_changed()

    def _on_pick_hl_intro_logo(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Start Logo (PNG / WebP / JPG)", "", "Images (*.png *.PNG *.webp *.jpg *.jpeg)"
        )
        if not path:
            return
        self._edit_hl_intro_logo.setText(path)
        if self._chk_hl_same_logo.isChecked():
            self._edit_hl_outro_logo.setText(path)
        self._on_intro_outro_ui_changed()

    def _on_clear_hl_intro_logo(self) -> None:
        self._edit_hl_intro_logo.setText("")
        if self._chk_hl_same_logo.isChecked():
            self._edit_hl_outro_logo.setText("")
        self._on_intro_outro_ui_changed()

    def _on_pick_hl_outro_logo(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Select End Logo (PNG / WebP / JPG)", "", "Images (*.png *.PNG *.webp *.jpg *.jpeg)"
        )
        if not path:
            return
        self._chk_hl_same_logo.blockSignals(True)
        self._chk_hl_same_logo.setChecked(path == self._edit_hl_intro_logo.text())
        self._chk_hl_same_logo.blockSignals(False)
        self._edit_hl_outro_logo.setText(path)
        self._on_intro_outro_ui_changed()

    def _on_clear_hl_outro_logo(self) -> None:
        self._chk_hl_same_logo.blockSignals(True)
        self._chk_hl_same_logo.setChecked(False)
        self._chk_hl_same_logo.blockSignals(False)
        self._edit_hl_outro_logo.setText("")
        self._on_intro_outro_ui_changed()

    def set_highlights_state(
        self,
        text: str,
        progress: Optional[float] = None,
        running: bool = False,
        can_restore: Optional[bool] = None,
    ) -> None:
        self._lbl_hl_status.setText(text)
        self._btn_hl_build.setEnabled(not running)
        if can_restore is not None:
            self._btn_hl_restore.setEnabled(bool(can_restore) and not running)
        elif running:
            self._btn_hl_restore.setEnabled(False)
        if progress is not None:
            self._hl_progress.setVisible(True)
            self._hl_progress.setValue(int(round(max(0.0, min(1.0, progress)) * 1000)))
        elif not running:
            self._hl_progress.setVisible(False)

    def _on_build_highlights_clicked(self) -> None:
        self.highlights_requested.emit(self.current_highlights_config())

    def set_export_mode(self, mode: str) -> None:
        """Programmatically switch export/preview aspect mode ('16:9', '9:16', or 'overlay_only')."""
        if mode in ("16:9", "9:16", "overlay_only"):
            self._set_export_mode(mode)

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
    def _sync_stabilization_controls(self) -> None:
        """Sync all Gyroflow and vidstab widgets from self._stabilization (caller sets _syncing)."""
        stab = self._stabilization
        for sid, btn in self._stab_buttons.items():
            btn.setChecked(sid == stab.preset)

        is_gf = stab.engine == "gyroflow"
        is_vidstab = stab.engine == "vidstab"
        stab_on = stab.enabled

        # Toggle visible parameter pane cleanly
        self._gyroflow_controls.setVisible(is_gf)
        self._vidstab_controls.setVisible(not is_gf)

        # Gyroflow binary status badge
        if has_gyroflow(stab.gyroflow_custom_bin):
            gf_exe = Path(get_gyroflow_path(stab.gyroflow_custom_bin))
            self._lbl_gf_bin.setText(f"✓ Gyroflow CLI ready ({gf_exe.name})")
            self._lbl_gf_bin.setStyleSheet("color: #34d399; font-size: 11px; font-weight: 600;")
        else:
            self._lbl_gf_bin.setText("Gyroflow.exe not found (will use vidstab or browse →)")
            self._lbl_gf_bin.setStyleSheet("color: #f59e0b; font-size: 11px;")

        # Gyroflow widgets
        lens_idx = self._combo_gf_lens.findData(stab.gyroflow_lens_profile_mode)
        if lens_idx >= 0:
            self._combo_gf_lens.setCurrentIndex(lens_idx)
        self._btn_gf_lens.setEnabled(stab.gyroflow_lens_profile_mode == "custom")
        if stab.gyroflow_lens_profile_mode == "custom" and stab.gyroflow_lens_profile_path:
            self._combo_gf_lens.setToolTip(f"Custom lens profile: {stab.gyroflow_lens_profile_path}")

        self._slider_gf_smooth.setValue(int(round(stab.gyroflow_smoothness * 100)))
        self._lbl_gf_smooth.setText(f"{stab.gyroflow_smoothness:.2f}s")
        h_idx = self._combo_gf_horizon.findData(stab.gyroflow_horizon_lock)
        if h_idx >= 0:
            self._combo_gf_horizon.setCurrentIndex(h_idx)
        z_idx = self._combo_gf_zoom_mode.findData(stab.gyroflow_zoom_mode)
        if z_idx >= 0:
            self._combo_gf_zoom_mode.setCurrentIndex(z_idx)
        self._slider_gf_zoom_speed.setValue(int(round(stab.gyroflow_zoom_speed * 10)))
        self._lbl_gf_zoom_speed.setText(f"{stab.gyroflow_zoom_speed:.1f}s")
        self._slider_gf_zoom_speed.setEnabled(stab.gyroflow_zoom_mode == "dynamic")
        self._slider_gf_max_zoom.setValue(stab.gyroflow_max_zoom)
        self._lbl_gf_max_zoom.setText(f"{stab.gyroflow_max_zoom}%")
        ds_idx = self._combo_gf_4k_res.findData(stab.gyroflow_4k_downscale_1440p)
        if ds_idx >= 0:
            self._combo_gf_4k_res.setCurrentIndex(ds_idx)
        self._chk_gf_optical.setChecked(stab.gyroflow_optical_fallback)
        self._edit_gf_preset.setText(stab.gyroflow_preset_path or "")

        # vidstab / deshake widgets
        self._slider_stab_shakiness.setValue(stab.shakiness)
        self._lbl_stab_shakiness.setText(f"{stab.shakiness} / 10")
        self._slider_stab_accuracy.setValue(stab.accuracy)
        self._lbl_stab_accuracy.setText(f"{stab.accuracy} / 15")
        self._slider_stab_smooth.setValue(stab.smoothing)
        self._lbl_stab_smooth.setText(f"{stab.smoothing} fr")
        self._slider_stab_zoom.setValue(stab.zoom)
        self._lbl_stab_zoom.setText(f"{stab.zoom}%")
        self._chk_stab_sharpen.setChecked(stab.sharpen)
        self._chk_stab_hevc_hwaccel.setChecked(stab.use_hevc_hwaccel)

        self._slider_stab_shakiness.setEnabled(stab_on)
        self._slider_stab_accuracy.setEnabled(stab_on and is_vidstab)
        self._slider_stab_smooth.setEnabled(stab_on)
        self._slider_stab_zoom.setEnabled(stab_on)
        self._chk_stab_sharpen.setEnabled(stab_on)
        self._chk_stab_hevc_hwaccel.setEnabled(stab_on and (is_vidstab or is_gf))

        self._btn_stab_analyze.setText(
            "Stabilize Clips (Gyroflow)" if is_gf else "Analyze Clips (HEVC)"
        )
        self._btn_stab_analyze.setEnabled(stab_on and (is_vidstab or is_gf))

    def _on_stab_preset_clicked(self, preset_id: str) -> None:
        self._stabilization.apply_preset(preset_id)
        self._syncing = True
        try:
            self._sync_stabilization_controls()
        finally:
            self._syncing = False
        if self._stabilization.enabled:
            self.prefer_hevc_encoder()
        self.stabilization_changed.emit()

    def _on_stab_sliders_changed(self) -> None:
        self._lbl_gf_smooth.setText(f"{self._slider_gf_smooth.value() / 100.0:.2f}s")
        self._lbl_gf_zoom_speed.setText(f"{self._slider_gf_zoom_speed.value() / 10.0:.1f}s")
        self._lbl_gf_max_zoom.setText(f"{self._slider_gf_max_zoom.value()}%")
        self._lbl_stab_shakiness.setText(f"{self._slider_stab_shakiness.value()} / 10")
        self._lbl_stab_accuracy.setText(f"{self._slider_stab_accuracy.value()} / 15")
        self._lbl_stab_smooth.setText(f"{self._slider_stab_smooth.value()} fr")
        self._lbl_stab_zoom.setText(f"{self._slider_stab_zoom.value()}%")
        if self._syncing:
            return
        lens_mode = str(self._combo_gf_lens.currentData() or "gopro_hero_2024_wide")
        zoom_mode = str(self._combo_gf_zoom_mode.currentData() or "dynamic")
        self._btn_gf_lens.setEnabled(lens_mode == "custom")
        self._slider_gf_zoom_speed.setEnabled(zoom_mode == "dynamic")
        self._stabilization.gyroflow_lens_profile_mode = lens_mode
        self._stabilization.gyroflow_smoothness = self._slider_gf_smooth.value() / 100.0
        self._stabilization.gyroflow_horizon_lock = str(self._combo_gf_horizon.currentData() or "full")
        self._stabilization.gyroflow_zoom_mode = zoom_mode
        self._stabilization.gyroflow_zoom_speed = self._slider_gf_zoom_speed.value() / 10.0
        self._stabilization.gyroflow_max_zoom = self._slider_gf_max_zoom.value()
        self._stabilization.gyroflow_4k_downscale_1440p = str(self._combo_gf_4k_res.currentData() or "auto")
        self._stabilization.gyroflow_optical_fallback = self._chk_gf_optical.isChecked()
        self._stabilization.shakiness = self._slider_stab_shakiness.value()
        self._stabilization.accuracy = self._slider_stab_accuracy.value()
        self._stabilization.smoothing = self._slider_stab_smooth.value()
        self._stabilization.zoom = self._slider_stab_zoom.value()
        self._stabilization.use_hevc_hwaccel = self._chk_stab_hevc_hwaccel.isChecked()
        self._stabilization.sharpen = self._chk_stab_sharpen.isChecked()
        self.stabilization_changed.emit()

    def _on_pick_gyroflow_lens_profile(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Gyroflow Lens Profile (.json)", "", "Gyroflow Lens Profile (*.json)"
        )
        if not path:
            return
        self._stabilization.gyroflow_lens_profile_mode = "custom"
        self._stabilization.gyroflow_lens_profile_path = path
        self._syncing = True
        try:
            self._sync_stabilization_controls()
        finally:
            self._syncing = False
        self.stabilization_changed.emit()

    def _on_pick_gyroflow_bin(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Gyroflow Executable", "", "Gyroflow (Gyroflow.exe gyroflow);;All Files (*)"
        )
        if not path:
            return
        self._stabilization.gyroflow_custom_bin = path
        self._syncing = True
        try:
            self._sync_stabilization_controls()
        finally:
            self._syncing = False
        self.stabilization_changed.emit()

    def _on_pick_gyroflow_preset(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Gyroflow Preset (.gyroflow)", "", "Gyroflow Preset (*.gyroflow *.json)"
        )
        if not path:
            return
        self._stabilization.gyroflow_preset_path = path
        self._edit_gf_preset.setText(path)
        self.stabilization_changed.emit()

    def _on_clear_gyroflow_preset(self) -> None:
        self._stabilization.gyroflow_preset_path = None
        self._edit_gf_preset.setText("")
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
            self._edit_lut.setText(self._color.lut_path or "")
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
        default_name = f"CadenceCut_Export{ext}"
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
