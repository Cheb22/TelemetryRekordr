"""TelemetryStudio desktop application entry point."""

from __future__ import annotations

import sys

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from app import APP_NAME, APP_VERSION
from app.logging_setup import setup_logging
from app.paths import get_icon_path
from app.ui.main_window import MainWindow
from app.ui.theme import apply_dark_theme


def main(argv: list[str] | None = None) -> int:
    setup_logging()
    app = QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)
    icon_path = get_icon_path()
    if icon_path is not None:
        app.setWindowIcon(QIcon(str(icon_path)))
    apply_dark_theme(app)

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
