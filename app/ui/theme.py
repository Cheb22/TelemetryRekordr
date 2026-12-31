"""Antigravity-inspired obsidian dark-mode Qt stylesheet, typography, and palette for TelemetryStudio."""

from __future__ import annotations

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication

ANTIGRAVITY_FONT_FAMILIES = [
    "Inter",
    "Space Grotesk",
    "Segoe UI Variable Text",
    "Segoe UI",
    "Ubuntu",
    "sans-serif",
]

DARK_STYLESHEET = """
QMainWindow, QDialog {
    background-color: #090b10;
    color: #e6ecf8;
    font-family: "Inter", "Space Grotesk", "Segoe UI Variable Text", "Segoe UI", "Ubuntu", sans-serif;
    font-size: 12px;
}

QMenuBar {
    background-color: #0c0f17;
    color: #b8c4db;
    border-bottom: 1px solid #1b2233;
    padding: 4px 8px;
    spacing: 4px;
}
QMenuBar::item {
    padding: 5px 12px;
    border-radius: 6px;
    font-weight: 500;
}
QMenuBar::item:selected {
    background-color: #182033;
    color: #f8fafc;
}
QMenu {
    background-color: #0f1420;
    color: #e6ecf8;
    border: 1px solid #26314a;
    border-radius: 8px;
    padding: 5px;
}
QMenu::item {
    padding: 7px 24px 7px 14px;
    border-radius: 6px;
}
QMenu::item:selected {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #4f46e5, stop:1 #0891b2);
    color: #ffffff;
}
QMenu::separator {
    height: 1px;
    background: #1e273b;
    margin: 4px 8px;
}

QStatusBar {
    background-color: #0b0e16;
    color: #8b9bb8;
    border-top: 1px solid #1b2233;
    padding: 2px 8px;
    font-size: 11px;
}

QSplitter::handle {
    background-color: #131826;
}
QSplitter::handle:hover {
    background-color: #6366f1;
}

QTabWidget::pane {
    border: 1px solid #1e263a;
    background-color: #0d111a;
    border-radius: 10px;
    top: -1px;
}
QTabBar::tab {
    background-color: #111624;
    color: #8b9bb8;
    padding: 9px 14px;
    margin-right: 4px;
    border: 1px solid #1b2235;
    border-bottom: none;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
    font-weight: 600;
    font-size: 11px;
}
QTabBar::tab:selected {
    background-color: #0d111a;
    color: #a5b4fc;
    border-color: #2b3654;
    border-top: 2px solid qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #6366f1, stop:1 #22d3ee);
}
QTabBar::tab:hover:!selected {
    background-color: #171e30;
    color: #e6ecf8;
}

QGroupBox {
    background-color: #111624;
    border: 1px solid #1f283d;
    border-radius: 10px;
    margin-top: 14px;
    padding: 14px 10px 10px 10px;
    font-weight: 600;
    color: #d6e0f2;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 12px;
    padding: 0 8px;
    color: #8da2c8;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.6px;
}

QLabel {
    color: #cbd5e1;
    background: transparent;
}

QPushButton {
    background-color: #161d2e;
    color: #e2e8f6;
    border: 1px solid #26314a;
    border-radius: 8px;
    padding: 6px 13px;
    font-weight: 600;
}
QPushButton:hover {
    background-color: #1e273d;
    border-color: #44567e;
    color: #ffffff;
}
QPushButton:pressed {
    background-color: #111726;
}
QPushButton:disabled {
    background-color: #10141f;
    color: #475569;
    border-color: #1a2133;
}
QPushButton[accent="true"] {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #4f46e5, stop:1 #0891b2);
    color: #ffffff;
    border: 1px solid #6366f1;
}
QPushButton[accent="true"]:hover {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #6366f1, stop:1 #06b6d4);
    border-color: #38bdf8;
}
QPushButton[accent="true"]:pressed {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #4338ca, stop:1 #0e7490);
}
QPushButton[danger="true"] {
    background-color: #7f1d1d;
    color: #fef2f2;
    border: 1px solid #ef4444;
}
QPushButton[danger="true"]:hover {
    background-color: #991b1b;
    border-color: #f87171;
}
QPushButton:checked {
    background-color: #1d2545;
    border-color: #818cf8;
    color: #e0e7ff;
}

QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit {
    background-color: #0b0e17;
    color: #e6ecf8;
    border: 1px solid #242e45;
    border-radius: 7px;
    padding: 5px 9px;
    min-height: 22px;
}
QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover, QLineEdit:hover {
    border-color: #384769;
}
QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QLineEdit:focus {
    border-color: #818cf8;
    background-color: #0e1320;
}
QComboBox::drop-down {
    border: none;
    width: 24px;
}
QComboBox QAbstractItemView {
    background-color: #101524;
    color: #e6ecf8;
    selection-background-color: #4f46e5;
    selection-color: #ffffff;
    border: 1px solid #2a3652;
    border-radius: 6px;
    padding: 4px;
}

QSlider::groove:horizontal {
    height: 4px;
    background: #1e263b;
    border-radius: 2px;
}
QSlider::sub-page:horizontal {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #6366f1, stop:1 #22d3ee);
    border-radius: 2px;
}
QSlider::handle:horizontal {
    background: #f8fafc;
    border: 2px solid #818cf8;
    width: 13px;
    height: 13px;
    margin: -5px 0;
    border-radius: 7px;
}
QSlider::handle:horizontal:hover {
    background: #ffffff;
    border-color: #22d3ee;
}

QCheckBox {
    spacing: 8px;
    color: #cbd5e1;
}
QCheckBox::indicator {
    width: 15px;
    height: 15px;
    border-radius: 4px;
    border: 1px solid #354361;
    background-color: #0b0e17;
}
QCheckBox::indicator:hover {
    border-color: #818cf8;
}
QCheckBox::indicator:checked {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #6366f1, stop:1 #06b6d4);
    border-color: #818cf8;
}

QProgressBar {
    background-color: #0b0e17;
    border: 1px solid #232d45;
    border-radius: 7px;
    text-align: center;
    color: #e6ecf8;
    font-weight: 600;
    font-size: 11px;
    height: 20px;
}
QProgressBar::chunk {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #6366f1, stop:0.55 #38bdf8, stop:1 #22d3ee);
    border-radius: 6px;
}

QScrollArea {
    border: none;
    background: transparent;
}
QScrollBar:vertical {
    background: #0b0e16;
    width: 8px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: #26314a;
    min-height: 28px;
    border-radius: 4px;
}
QScrollBar::handle:vertical:hover {
    background: #475a85;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}
QScrollBar:horizontal {
    background: #0b0e16;
    height: 8px;
    margin: 2px;
}
QScrollBar::handle:horizontal {
    background: #26314a;
    min-width: 28px;
    border-radius: 4px;
}
QScrollBar::handle:horizontal:hover {
    background: #475a85;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0;
}

QToolTip {
    background-color: #131a2b;
    color: #f1f5f9;
    border: 1px solid #39486b;
    border-radius: 6px;
    padding: 5px 8px;
    font-size: 11px;
}
"""


def apply_dark_theme(app: QApplication) -> None:
    """Apply the Antigravity dark QPalette, geometric font stack, and QSS stylesheet."""
    app.setStyle("Fusion")
    base_font = QFont()
    base_font.setFamilies(ANTIGRAVITY_FONT_FAMILIES)
    base_font.setPointSize(9)
    app.setFont(base_font)

    palette = QPalette()
    palette.setColor(QPalette.Window, QColor("#090b10"))
    palette.setColor(QPalette.WindowText, QColor("#e6ecf8"))
    palette.setColor(QPalette.Base, QColor("#0b0e17"))
    palette.setColor(QPalette.AlternateBase, QColor("#111624"))
    palette.setColor(QPalette.ToolTipBase, QColor("#131a2b"))
    palette.setColor(QPalette.ToolTipText, QColor("#f8fafc"))
    palette.setColor(QPalette.Text, QColor("#e6ecf8"))
    palette.setColor(QPalette.Button, QColor("#161d2e"))
    palette.setColor(QPalette.ButtonText, QColor("#e6ecf8"))
    palette.setColor(QPalette.BrightText, QColor("#22d3ee"))
    palette.setColor(QPalette.Highlight, QColor("#6366f1"))
    palette.setColor(QPalette.HighlightedText, QColor("#ffffff"))
    app.setPalette(palette)
    app.setStyleSheet(DARK_STYLESHEET)
