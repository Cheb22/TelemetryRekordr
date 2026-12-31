"""Cross-platform path resolution for development and PyInstaller frozen builds.

Resolves bundled ``ffmpeg``/``ffprobe`` binaries and ``assets/luts/`` cleanly both
when running from source and when frozen via PyInstaller (``sys._MEIPASS`` and the
executable's ``bin/`` folder), falling back to system ``PATH``.

All writable application data (logs, thumbnail cache, user presets, project files)
is stored under ``%APPDATA%\\TelemetryStudio`` on Windows (or XDG data directory on
POSIX systems for development/CI).
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Optional

from app import APP_NAME


def is_frozen() -> bool:
    """Return True when running inside a PyInstaller frozen bundle."""
    return bool(getattr(sys, "frozen", False))


def get_bundle_root() -> Path:
    """Return the root directory containing bundled read-only resources."""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_executable_dir() -> Path:
    """Return the directory holding the running executable (or project root in dev)."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_app_data_dir(override: Optional[Path] = None) -> Path:
    """Return the writable TelemetryStudio data directory, creating it if needed.

    On Windows this resolves to ``%APPDATA%\\TelemetryStudio``.
    On macOS/Linux (dev/CI), falls back to ``$XDG_DATA_HOME/TelemetryStudio`` or
    ``~/.local/share/TelemetryStudio``.
    """
    if override is not None:
        base = Path(override)
    elif os.name == "nt":
        appdata = os.environ.get("APPDATA")
        if appdata:
            base = Path(appdata) / APP_NAME
        else:
            base = Path.home() / "AppData" / "Roaming" / APP_NAME
    else:
        xdg = os.environ.get("XDG_DATA_HOME")
        if xdg:
            base = Path(xdg) / APP_NAME
        else:
            base = Path.home() / ".local" / "share" / APP_NAME

    base.mkdir(parents=True, exist_ok=True)
    return base


def get_logs_dir(app_data_dir: Optional[Path] = None) -> Path:
    path = get_app_data_dir(app_data_dir) / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_log_file_path(app_data_dir: Optional[Path] = None) -> Path:
    return get_logs_dir(app_data_dir) / "app.log"


def get_thumbnail_cache_dir(app_data_dir: Optional[Path] = None) -> Path:
    path = get_app_data_dir(app_data_dir) / "cache" / "thumbnails"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_user_presets_dir(app_data_dir: Optional[Path] = None) -> Path:
    path = get_app_data_dir(app_data_dir) / "presets"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_projects_dir(app_data_dir: Optional[Path] = None) -> Path:
    path = get_app_data_dir(app_data_dir) / "projects"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_assets_dir() -> Path:
    """Locate the read-only ``assets`` directory."""
    candidates = [
        get_bundle_root() / "assets",
        get_executable_dir() / "assets",
        Path(__file__).resolve().parent.parent / "assets",
    ]
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return candidates[0]


def get_luts_dir() -> Path:
    """Locate the bundled ``assets/luts`` directory."""
    return get_assets_dir() / "luts"


def get_lens_profiles_dir() -> Path:
    """Locate the bundled ``assets/lens_profiles`` directory."""
    return get_assets_dir() / "lens_profiles"


def get_default_gopro_hero_2024_lens_profile() -> Optional[Path]:
    """Return the bundled GoPro HERO (2024) Wide 16:9 Gyroflow lens profile path if present."""
    candidate = get_lens_profiles_dir() / "GoPro_HERO_2024_Wide_NO-EIS_4k_16by9.json"
    if candidate.is_file():
        return candidate
    return None


def get_icon_path() -> Optional[Path]:
    """Locate the bundled application icon (``.ico`` on Windows, ``.png`` fallback)."""
    assets = get_assets_dir()
    names = ("icon.ico", "icon.png") if os.name == "nt" else ("icon.png", "icon.ico")
    for name in names:
        candidate = assets / name
        if candidate.is_file():
            return candidate
    return None


def _resolve_binary(name: str) -> Optional[Path]:
    """Resolve an external binary (``ffmpeg`` or ``ffprobe``) from bundle or PATH."""
    exe_names = [f"{name}.exe", name] if os.name == "nt" else [name, f"{name}.exe"]

    search_dirs = [
        get_executable_dir() / "bin",
        get_bundle_root() / "bin",
        get_executable_dir(),
        get_bundle_root(),
        Path(__file__).resolve().parent.parent / "bin",
    ]

    seen: set[Path] = set()
    for directory in search_dirs:
        try:
            resolved_dir = directory.resolve()
        except OSError:
            continue
        if resolved_dir in seen:
            continue
        seen.add(resolved_dir)
        for exe in exe_names:
            candidate = resolved_dir / exe
            if candidate.is_file():
                return candidate

    for exe in exe_names:
        found = shutil.which(exe)
        if found:
            return Path(found)

    return None


def get_ffmpeg_path() -> str:
    """Return the path to ``ffmpeg``/``ffmpeg.exe`` (or ``'ffmpeg'`` if unresolved)."""
    resolved = _resolve_binary("ffmpeg")
    if resolved is not None:
        return str(resolved)
    return "ffmpeg.exe" if os.name == "nt" else "ffmpeg"


def get_ffprobe_path() -> str:
    """Return the path to ``ffprobe``/``ffprobe.exe`` (or ``'ffprobe'`` if unresolved)."""
    resolved = _resolve_binary("ffprobe")
    if resolved is not None:
        return str(resolved)
    return "ffprobe.exe" if os.name == "nt" else "ffprobe"


def get_gyroflow_cache_dir(app_data_dir: Optional[Path] = None) -> Path:
    path = get_app_data_dir(app_data_dir) / "cache" / "gyroflow"
    path.mkdir(parents=True, exist_ok=True)
    return path


def resolve_gyroflow_binary(custom_path: Optional[str | Path] = None) -> Optional[Path]:
    """Locate bundled or installed Gyroflow executable (`bin/gyroflow/Gyroflow.exe` first)."""
    if custom_path:
        cp = Path(custom_path)
        if cp.is_file():
            return cp

    exe_names = (
        ["Gyroflow.exe", "gyroflow.exe", "gyroflow"]
        if os.name == "nt"
        else ["gyroflow", "Gyroflow", "Gyroflow.exe"]
    )

    search_dirs = [
        get_executable_dir() / "bin" / "gyroflow",
        get_bundle_root() / "bin" / "gyroflow",
        Path(__file__).resolve().parent.parent / "bin" / "gyroflow",
        get_executable_dir() / "bin",
        get_bundle_root() / "bin",
        Path(__file__).resolve().parent.parent / "bin",
    ]
    if os.name == "nt":
        pf = os.environ.get("ProgramFiles")
        if pf:
            search_dirs.append(Path(pf) / "Gyroflow")
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            search_dirs.append(Path(local_app) / "Programs" / "Gyroflow")

    seen: set[Path] = set()
    for directory in search_dirs:
        try:
            resolved_dir = directory.resolve()
        except OSError:
            continue
        if resolved_dir in seen:
            continue
        seen.add(resolved_dir)
        for exe in exe_names:
            candidate = resolved_dir / exe
            if candidate.is_file():
                return candidate

    for exe in exe_names:
        found = shutil.which(exe)
        if found:
            return Path(found)

    return None


def get_gyroflow_path(custom_path: Optional[str | Path] = None) -> str:
    """Return path to Gyroflow CLI binary (or default executable name if unresolved)."""
    resolved = resolve_gyroflow_binary(custom_path)
    if resolved is not None:
        return str(resolved)
    return "Gyroflow.exe" if os.name == "nt" else "gyroflow"


def has_gyroflow(custom_path: Optional[str | Path] = None) -> bool:
    """Return True if a usable Gyroflow executable can be located."""
    return resolve_gyroflow_binary(custom_path) is not None


def has_ffmpeg() -> bool:
    """Return True if a usable ffmpeg binary can be located."""
    return _resolve_binary("ffmpeg") is not None


def has_ffprobe() -> bool:
    """Return True if a usable ffprobe binary can be located."""
    return _resolve_binary("ffprobe") is not None
