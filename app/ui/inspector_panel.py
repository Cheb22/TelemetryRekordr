"""Tabbed Right Inspector Panel: Telemetry & Sync, Colour & Audio, and Export."""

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
from app.gauge_layout import GAUGE_DISPLAY_NAMES, GAUGE_KINDS, GaugeLayout
from app.paths import get_luts_dir, get_user_presets_dir
from app.ui.sync_map_widget import SyncMapWidget
from app.video_probe import EncoderProfile


class InspectorPanel(QTabWidget):
    """Right-hand tabbed inspector for Telemetry & Sync, Colour & Audio, and Export."""

    fit_import_requested = Signal()
    auto_sync_requested = Signal()
    offset_changed = Signal(float)
    sync_activity_time_selected = Signal(float)
    sync_offset_nudge_requested = Signal(float)
    layout_settings_changed = Signal()
    gauge_visibility_changed = Signal()
    save_layout_requested = Signal()
    load_layout_requested = Signal()
    reset_layout_requested = Signal()

    color_settings_changed = Signal()
    before_after_requested = Signal(bool)

    export_mode_changed = Signal(str)  # "16:9", "9:16", "overlay_only"
    export_config_changed = Signal()
    export_started = Signal(object)  # ExportSettings
    export_cancelled = Signal()

    def __init__(
        self,
        layout: GaugeLayout,
        color_settings: ColorGradeSettings,
        export_settings: ExportSettings,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._layout = layout
        self._color = color_settings
        self._export = export_settings
        self._selected_gauge_kind: str = "power"
        self._export_mode: str = "16:9"
        self._syncing = False
        self._encoders: List[EncoderProfile] = []

        self.setMinimumWidth(330)
        self.setMaximumWidth(440)

        self._gauge_checkboxes: Dict[str, QCheckBox] = {}
        self._preset_buttons: Dict[str, QPushButton] = {}

        self.addTab(self._wrap_scroll(self._build_telemetry_tab()), "Telemetry & Sync")
        self.addTab(self._wrap_scroll(self._build_color_tab()), "Colour & Audio")
        self.addTab(self._wrap_scroll(self._build_export_tab()), "Export")

        self.sync_from_models(layout, color_settings, export_settings, offset_s=0.0)

    @staticmethod
    def _wrap_scroll(widget: QWidget) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(widget)
        return scroll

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
        self._lbl_selected_gauge.setStyleSheet("color: #00d4ff; font-weight: 600;")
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
    # Tab 2: Colour & Audio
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

        # Audio Cleanup
        grp_audio = QGroupBox("Audio Cleanup")
        aud_v = QVBoxLayout(grp_audio)
        self._chk_wind_noise = QCheckBox("Wind-Noise Reduction (highpass 120Hz + afftdn)")
        self._chk_wind_noise.toggled.connect(self._on_wind_noise_toggled)
        aud_v.addWidget(self._chk_wind_noise)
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
        self._combo_encoder.addItem("Probing encoders…", "libx264")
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
    ) -> None:
        self._syncing = True
        try:
            self._layout = layout
            self._color = color_settings
            self._export = export_settings

            self._spin_offset.setValue(offset_s)
            self._slider_offset.setValue(max(-600, min(600, int(round(offset_s * 10)))))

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

            # Colour tab
            for pid, btn in self._preset_buttons.items():
                btn.setChecked(pid == color_settings.preset)
            self._edit_lut.setText(color_settings.lut_path or "")
            self._slider_exp.setValue(int(round(color_settings.exposure * 100)))
            self._slider_con.setValue(int(round(color_settings.contrast * 100)))
            self._slider_sat.setValue(int(round(color_settings.saturation * 100)))
            self._slider_tmp.setValue(int(round(color_settings.temperature * 100)))
            self._update_grade_labels()
            self._chk_wind_noise.setChecked(color_settings.wind_noise_reduction)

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
        prev = self._combo_encoder.currentData() or self._export.encoder_name
        self._combo_encoder.clear()
        for enc in encoders:
            tag = "GPU" if enc.is_hardware else "CPU"
            self._combo_encoder.addItem(f"[{tag}] {enc.label}", enc.name)
        idx = self._combo_encoder.findData(prev)
        self._combo_encoder.setCurrentIndex(idx if idx >= 0 else 0)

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
