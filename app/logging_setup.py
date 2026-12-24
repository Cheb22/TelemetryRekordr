"""Rotating application logging, exception hooks, and FFmpeg failure diagnostics."""

from __future__ import annotations

import logging
import sys
import threading
import traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional, Sequence

from app.paths import get_log_file_path

_LOGGING_CONFIGURED = False


def setup_logging(
    app_data_dir: Optional[Path] = None,
    level: int = logging.INFO,
    install_hooks: bool = True,
) -> Path:
    """Configure rotating file logs and optional unhandled exception hooks.

    Returns the resolved log file path.
    """
    global _LOGGING_CONFIGURED
    log_path = get_log_file_path(app_data_dir)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s (%(threadName)s): %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # Avoid duplicate rotating handlers if setup_logging is called multiple times.
    existing_file_handlers = [
        h
        for h in root_logger.handlers
        if isinstance(h, RotatingFileHandler) and Path(h.baseFilename) == log_path
    ]
    if not existing_file_handlers:
        file_handler = RotatingFileHandler(
            log_path,
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        file_handler.setLevel(level)
        file_handler.setFormatter(formatter)
        root_logger.addHandler(file_handler)

    if not _LOGGING_CONFIGURED:
        if not any(isinstance(h, logging.StreamHandler) and not isinstance(h, RotatingFileHandler) for h in root_logger.handlers):
            console_handler = logging.StreamHandler(sys.stderr)
            console_handler.setLevel(logging.WARNING)
            console_handler.setFormatter(formatter)
            root_logger.addHandler(console_handler)

        if install_hooks:
            _install_exception_hooks()
            _install_qt_message_handler()

        _LOGGING_CONFIGURED = True

    logging.getLogger(__name__).info("Logging initialized at %s", log_path)
    return log_path


def _install_exception_hooks() -> None:
    logger = logging.getLogger("telemetry_studio.unhandled")
    prev_excepthook = sys.excepthook

    def _handle_exception(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            prev_excepthook(exc_type, exc_value, exc_tb)
            return
        formatted = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        logger.critical("Unhandled exception:\n%s", formatted)
        prev_excepthook(exc_type, exc_value, exc_tb)

    sys.excepthook = _handle_exception

    if hasattr(threading, "excepthook"):
        prev_thread_hook = threading.excepthook

        def _handle_thread_exception(args: threading.ExceptHookArgs) -> None:
            if args.exc_type is SystemExit:
                return
            formatted = "".join(
                traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)
            )
            thread_name = args.thread.name if args.thread else "unknown"
            logger.critical("Unhandled thread exception (%s):\n%s", thread_name, formatted)
            prev_thread_hook(args)

        threading.excepthook = _handle_thread_exception


def _install_qt_message_handler() -> None:
    try:
        from PySide6.QtCore import QtMsgType, qInstallMessageHandler
    except Exception:
        return

    qt_logger = logging.getLogger("telemetry_studio.qt")

    def _qt_handler(mode, context, message: str) -> None:
        if mode == QtMsgType.QtDebugMsg:
            qt_logger.debug("%s", message)
        elif mode == QtMsgType.QtInfoMsg:
            qt_logger.info("%s", message)
        elif mode == QtMsgType.QtWarningMsg:
            qt_logger.warning("%s", message)
        elif mode in (QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
            qt_logger.error("%s", message)

    qInstallMessageHandler(_qt_handler)


def log_ffmpeg_failure(
    command: Sequence[str],
    returncode: int,
    stderr_text: str,
    context: str = "FFmpeg command failed",
) -> None:
    """Log an FFmpeg failure with full command line and captured stderr."""
    logger = logging.getLogger("telemetry_studio.ffmpeg")
    cmd_str = " ".join(str(part) for part in command)
    logger.error(
        "%s (exit code %s)\nCommand: %s\n--- FFmpeg stderr ---\n%s\n---------------------",
        context,
        returncode,
        cmd_str,
        stderr_text.strip() if stderr_text else "<empty>",
    )
