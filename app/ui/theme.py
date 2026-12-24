"""Modern dark-mode Qt stylesheet and palette for TelemetryStudio."""

from __future__ import annotations

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

DARK_STYLESHEET = """
QMainWindow, QDialog {
    background-color: #111318;
    color: #e2e8f0;
    font-family: "Segoe UI", "Inter", "Ubuntu", sans-serif;
    font-size: 12px;
}

QMenuBar {
    background-color: #161920;
    color: #cbd5e1;
    border-bottom: 1px solid #262b36;
    padding: 2px 6px;
}
QMenuBar::item {
    padding: 5px 10px;
    border-radius: 4px;
}
QMenuBar::item:selected {
    background-color: #252b38;
    color: #ffffff;
}
QMenu {
    background-color: #1a1e27;
    color: #e2e8f0;
    border: 1px solid #2e3545;
    padding: 4px;
}
QMenu::item {
    padding: 6px 22px 6px 14px;
    border-radius: 4px;
}
QMenu::item:selected {
    background-color: #0096c7;
    color: #ffffff;
}

QStatusBar {
    background-color: #151820;
    color: #94a3b8;
    border-top: 1px solid #242936;
}

QSplitter::handle {
    background-color: #1e2330;
}
QSplitter::handle:hover {
    background-color: #00b4d8;
}

QTabWidget::pane {
    border: 1px solid #252b38;
    background-color: #161922;
    border-radius: 6px;
}
QTabBar::tab {
    background-color: #1b202b;
    color: #94a3b8;
    padding: 8px 14px;
    margin-right: 2px;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    font-weight: 600;
}
QTabBar::tab:selected {
    background-color: #161922;
    color: #00d4ff;
    border-top: 2px solid #00b4d8;
}
QTabBar::tab:hover:!selected {
    background-color: #222836;
    color: #e2e8f0;
}

QGroupBox {
    border: 1px solid #262d3d;
    border-radius: 6px;
    margin-top: 10px;
    padding: 10px 8px 8px 8px;
    font-weight: 600;
    color: #cbd5e1;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 10px;
    padding: 0 6px;
    color: #94a3b8;
}

QLabel {
    color: #cbd5e1;
}

QPushButton {
    background-color: #222836;
    color: #e2e8f0;
    border: 1px solid #323b4e;
    border-radius: 5px;
    padding: 6px 12px;
    font-weight: 600;
}
QPushButton:hover {
    background-color: #2b3345;
    border-color: #475569;
}
QPushButton:pressed {
    background-color: #1b202c;
}
QPushButton:disabled {
    background-color: #1a1d24;
    color: #475569;
    border-color: #232834;
}
QPushButton[accent="true"] {
    background-color: #0096c7;
    color: #ffffff;
    border: 1px solid #00b4d8;
}
QPushButton[accent="true"]:hover {
    background-color: #00b4d8;
}
QPushButton[danger="true"] {
    background-color: #991b1b;
    color: #ffffff;
    border: 1px solid #dc2626;
}
QPushButton[danger="true"]:hover {
    background-color: #b91c1c;
}
QPushButton:checked {
    background-color: #0077b6;
    border-color: #00d4ff;
    color: #ffffff;
}

QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit {
    background-color: #10131a;
    color: #e2e8f0;
    border: 1px solid #2d3546;
    border-radius: 5px;
    padding: 4px 8px;
    min-height: 22px;
}
QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QLineEdit:focus {
    border-color: #00b4d8;
}
QComboBox::drop-down {
    border: none;
    width: 22px;
}
QComboBox QAbstractItemView {
    background-color: #181d27;
    color: #e2e8f0;
    selection-background-color: #0077b6;
    border: 1px solid #2e3647;
}

QSlider::groove:horizontal {
    height: 5px;
    background: #262e3f;
    border-radius: 2px;
}
QSlider::sub-page:horizontal {
    background: #00b4d8;
    border-radius: 2px;
}
QSlider::handle:horizontal {
    background: #e2e8f0;
    border: 2px solid #00b4d8;
    width: 13px;
    height: 13px;
    margin: -5px 0;
    border-radius: 7px;
}
QSlider::handle:horizontal:hover {
    background: #ffffff;
}

QCheckBox {
    spacing: 7px;
    color: #cbd5e1;
}
QCheckBox::indicator {
    width: 15px;
    height: 15px;
    border-radius: 3px;
    border: 1px solid #3c465c;
    background-color: #10131a;
}
QCheckBox::indicator:checked {
    background-color: #00b4d8;
    border-color: #00d4ff;
}

QProgressBar {
    background-color: #10131a;
    border: 1px solid #2d3546;
    border-radius: 5px;
    text-align: center;
    color: #e2e8f0;
    height: 20px;
}
QProgressBar::chunk {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0077b6, stop:1 #00d4ff);
    border-radius: 4px;
}

QScrollArea {
    border: none;
    background: transparent;
}
QScrollBar:vertical {
    background: #14171f;
    width: 10px;
    margin: 0;
}
QScrollBar::handle:vertical {
    background: #2f384a;
    min-height: 24px;
    border-radius: 4px;
}
QScrollBar::handle:vertical:hover {
    background: #475569;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}
"""


def apply_dark_theme(app: QApplication) -> None:
    """Apply the dark QPalette and custom QSS stylesheet to the QApplication."""
    app.setStyle("Fusion")
    palette = QPalette()
    palette.setColor(QPalette.Window, QColor("#111318"))
    palette.setColor(QPalette.WindowText, QColor("#e2e8f0"))
    palette.setColor(QPalette.Base, QColor("#10131a"))
    palette.setColor(QPalette.AlternateBase, QColor("#181c24"))
    palette.setColor(QPalette.ToolTipBase, QColor("#1a1f2b"))
    palette.setColor(QPalette.ToolTipText, QColor("#f8fafc"))
    palette.setColor(QPalette.Text, QColor("#e2e8f0"))
    palette.setColor(QPalette.Button, QColor("#222836"))
    palette.setColor(QPalette.ButtonText, QColor("#e2e8f0"))
    palette.setColor(QPalette.BrightText, QColor("#00d4ff"))
    palette.setColor(QPalette.Highlight, QColor("#0096c7"))
    palette.setColor(QPalette.HighlightedText, QColor("#ffffff"))
    app.setPalette(palette)
    app.setStyleSheet(DARK_STYLESHEET)
