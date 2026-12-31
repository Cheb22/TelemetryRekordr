"""Serializable telemetry gauge layout descriptors, compact defaults, and visual style presets."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

GAUGE_KINDS: Tuple[str, ...] = (
    "power",
    "speed",
    "cadence",
    "heart_rate",
    "altitude",
    "grade",
    "distance",
    "elapsed_time",
    "route_map",
    "elevation_profile",
    "custom_logo",
)

GAUGE_DISPLAY_NAMES: Dict[str, str] = {
    "power": "Power (W)",
    "speed": "Speed",
    "cadence": "Cadence (RPM)",
    "heart_rate": "Heart Rate (BPM)",
    "altitude": "Altitude",
    "grade": "Grade (%)",
    "distance": "Distance",
    "elapsed_time": "Elapsed Time",
    "route_map": "Route Mini-Map",
    "elevation_profile": "Elevation Profile",
    "custom_logo": "Custom Logo",
}


@dataclass(frozen=True)
class OverlayStylePreset:
    """Visual style template for telemetry HUD overlays."""

    id: str
    name: str
    description: str
    accent_hex: str
    minimal_visible_only: bool = False  # If True, hides secondary metrics for a stripped-back HUD


OVERLAY_THEMES: Dict[str, OverlayStylePreset] = {
    "alpine_descent": OverlayStylePreset(
        id="alpine_descent",
        name="Alpine Descent",
        description="Left-rail downhill HUD: top-left route trace, stacked MPH/KMH/PWR white numerals, bottom-left elevation slope & grade",
        accent_hex="#f8fafc",
        minimal_visible_only=True,
    ),
    "antigravity": OverlayStylePreset(
        id="antigravity",
        name="Antigravity Glass",
        description="Obsidian translucent glass tiles with indigo-cyan hairline glow & dynamic FTP/HR zones",
        accent_hex="#818cf8",
    ),
    "crit_broadcast": OverlayStylePreset(
        id="crit_broadcast",
        name="Crit Broadcast",
        description="High-contrast crit race HUD: jet-black Power & HR meter bars, top-left route map, and circular radial speed dial",
        accent_hex="#e86520",
    ),
    "enduro_hud": OverlayStylePreset(
        id="enduro_hud",
        name="Enduro Tactical HUD",
        description="Carbon tactical telemetry panels with orange accent bars, viewfinder corner ticks, and bottom elevation profile",
        accent_hex="#ff5a1f",
    ),
    "pure_white": OverlayStylePreset(
        id="pure_white",
        name="All-White Minimal",
        description="Crisp all-white boxless typography & route lines floated directly over footage",
        accent_hex="#f8fafc",
    ),
    "stripped_back": OverlayStylePreset(
        id="stripped_back",
        name="Stripped Back",
        description="Ultra-minimal boxless HUD showing only core Speed, Power, HR, Grade & Route",
        accent_hex="#cbd5e1",
        minimal_visible_only=True,
    ),
    "telemetry_strip": OverlayStylePreset(
        id="telemetry_strip",
        name="Sports Strip",
        description="Tight dark frosted telemetry tiles with crisp bottom zone underlines",
        accent_hex="#22d3ee",
    ),
    "aero_neon": OverlayStylePreset(
        id="aero_neon",
        name="Aero High-Vis",
        description="High-contrast daylight pills with vibrant zone-coloured numerals",
        accent_hex="#facc15",
    ),
}

STRIPPED_BACK_GAUGES = {"speed", "power", "heart_rate", "grade", "route_map"}
ALPINE_DESCENT_GAUGES = {"route_map", "speed", "power", "elevation_profile", "grade"}
CRIT_BROADCAST_GAUGES = {"route_map", "speed", "power", "heart_rate", "distance"}


@dataclass
class GaugeDescriptor:
    """Single customizable telemetry gauge positioned in normalized canvas coordinates."""

    kind: str
    x: float  # Normalized [0..1] top-left X
    y: float  # Normalized [0..1] top-left Y
    width: float = 0.105  # Base normalized width at scale=1.0
    height: float = 0.095  # Base normalized height at scale=1.0
    scale: float = 1.0
    opacity: float = 0.92
    visible: bool = True
    label: str = ""
    custom_image_path: Optional[str] = None

    def __post_init__(self) -> None:
        if self.kind not in GAUGE_KINDS:
            raise ValueError(f"Unsupported gauge kind: {self.kind}")
        self.x = max(0.0, min(1.0, float(self.x)))
        self.y = max(0.0, min(1.0, float(self.y)))
        self.width = max(0.04, min(0.8, float(self.width)))
        self.height = max(0.04, min(0.6, float(self.height)))
        self.scale = max(0.35, min(3.0, float(self.scale)))
        self.opacity = max(0.1, min(1.0, float(self.opacity)))
        if not self.label:
            self.label = GAUGE_DISPLAY_NAMES.get(self.kind, self.kind.replace("_", " ").title())

    def pixel_rect(self, canvas_w: int, canvas_h: int) -> Tuple[int, int, int, int]:
        """Compute pixel bounding box (x, y, w, h) inside a canvas of size (canvas_w, canvas_h)."""
        w = max(32, int(round(self.width * self.scale * canvas_w)))
        h = max(24, int(round(self.height * self.scale * canvas_h)))
        x = int(round(self.x * canvas_w))
        y = int(round(self.y * canvas_h))
        x = max(0, min(x, max(0, canvas_w - w)))
        y = max(0, min(y, max(0, canvas_h - h)))
        return (x, y, w, h)

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "x": round(self.x, 5),
            "y": round(self.y, 5),
            "width": round(self.width, 5),
            "height": round(self.height, 5),
            "scale": round(self.scale, 4),
            "opacity": round(self.opacity, 4),
            "visible": self.visible,
            "label": self.label,
            "custom_image_path": self.custom_image_path,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "GaugeDescriptor":
        return cls(
            kind=str(data["kind"]),
            x=float(data.get("x", 0.05)),
            y=float(data.get("y", 0.05)),
            width=float(data.get("width", 0.105)),
            height=float(data.get("height", 0.095)),
            scale=float(data.get("scale", 1.0)),
            opacity=float(data.get("opacity", 0.92)),
            visible=bool(data.get("visible", True)),
            label=str(data.get("label", "")),
            custom_image_path=data.get("custom_image_path") or None,
        )


@dataclass
class GaugeLayout:
    """Complete telemetry overlay layout, visual theme, and athlete/unit configuration."""

    aspect_ratio: str = "16:9"  # "16:9" or "9:16"
    theme: str = "antigravity"  # One of OVERLAY_THEMES
    units: str = "metric"  # "metric" or "imperial"
    ftp_watts: int = 250
    max_hr: int = 190
    privacy_radius_m: float = 0.0
    smoothing: str = "3s"  # "instant", "3s", "10s"
    gauges: Dict[str, GaugeDescriptor] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.aspect_ratio not in ("16:9", "9:16"):
            self.aspect_ratio = "16:9"
        if self.theme not in OVERLAY_THEMES:
            self.theme = "antigravity"
        if self.units not in ("metric", "imperial"):
            self.units = "metric"
        self.ftp_watts = max(50, min(1000, int(self.ftp_watts)))
        self.max_hr = max(100, min(240, int(self.max_hr)))
        self.privacy_radius_m = max(0.0, float(self.privacy_radius_m))
        if self.smoothing not in ("instant", "3s", "10s"):
            self.smoothing = "3s"
        if not self.gauges:
            defaults = (
                default_gauges_9_16()
                if self.aspect_ratio == "9:16"
                else default_gauges_16_9()
            )
            self.gauges = defaults

    @classmethod
    def default_16_9(cls) -> "GaugeLayout":
        return cls(aspect_ratio="16:9", gauges=default_gauges_16_9())

    @classmethod
    def default_9_16(cls) -> "GaugeLayout":
        return cls(aspect_ratio="9:16", gauges=default_gauges_9_16())

    def apply_style_preset(self, preset_id: str, update_visibility: bool = True) -> None:
        """Apply a visual HUD template, optionally updating gauge positions and visibility."""
        if preset_id not in OVERLAY_THEMES:
            raise ValueError(f"Unknown overlay theme preset: {preset_id}")
        self.theme = preset_id
        preset = OVERLAY_THEMES[preset_id]
        if not update_visibility:
            return

        # Preserve any user-loaded custom logo path & visibility across template switches
        prev_logo = self.gauges.get("custom_logo")
        template_gauges = template_gauges_for_theme(preset_id, self.aspect_ratio)
        if template_gauges is not None:
            if prev_logo is not None and "custom_logo" in template_gauges:
                template_gauges["custom_logo"].custom_image_path = prev_logo.custom_image_path
                template_gauges["custom_logo"].visible = prev_logo.visible
            self.gauges = template_gauges
            return

        # Standard themes restore clean default layout coordinates when coming from a specialized template
        base = default_gauges_9_16() if self.aspect_ratio == "9:16" else default_gauges_16_9()
        if prev_logo is not None and "custom_logo" in base:
            base["custom_logo"].custom_image_path = prev_logo.custom_image_path
            base["custom_logo"].visible = prev_logo.visible
        if preset.minimal_visible_only:
            for kind, desc in base.items():
                if kind == "custom_logo":
                    continue
                desc.visible = kind in STRIPPED_BACK_GAUGES
        self.gauges = base

    def visible_gauges(self) -> List[GaugeDescriptor]:
        return [g for g in self.gauges.values() if g.visible]

    def to_dict(self) -> dict:
        return {
            "aspect_ratio": self.aspect_ratio,
            "theme": self.theme,
            "units": self.units,
            "ftp_watts": self.ftp_watts,
            "max_hr": self.max_hr,
            "privacy_radius_m": self.privacy_radius_m,
            "smoothing": self.smoothing,
            "gauges": {k: v.to_dict() for k, v in self.gauges.items()},
        }

    @classmethod
    def from_dict(cls, data: dict) -> "GaugeLayout":
        aspect = str(data.get("aspect_ratio", "16:9"))
        base = default_gauges_9_16() if aspect == "9:16" else default_gauges_16_9()
        raw_gauges = data.get("gauges") or {}
        merged: Dict[str, GaugeDescriptor] = dict(base)
        for kind, gdata in raw_gauges.items():
            if kind in GAUGE_KINDS and isinstance(gdata, dict):
                merged[kind] = GaugeDescriptor.from_dict({**gdata, "kind": kind})
        return cls(
            aspect_ratio=aspect,
            theme=str(data.get("theme", "antigravity")),
            units=str(data.get("units", "metric")),
            ftp_watts=int(data.get("ftp_watts", 250)),
            max_hr=int(data.get("max_hr", 190)),
            privacy_radius_m=float(data.get("privacy_radius_m", 0.0)),
            smoothing=str(data.get("smoothing", "3s")),
            gauges=merged,
        )

    def save_json(self, path: str | Path) -> Path:
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        return out

    @classmethod
    def load_json(cls, path: str | Path) -> "GaugeLayout":
        in_path = Path(path)
        data = json.loads(in_path.read_text(encoding="utf-8"))
        return cls.from_dict(data)


def default_gauges_16_9() -> Dict[str, GaugeDescriptor]:
    """Sleek, compact 16:9 telemetry overlay leaving maximum screen space for ride footage."""
    return {
        "speed": GaugeDescriptor("speed", x=0.025, y=0.845, width=0.105, height=0.112, visible=True),
        "power": GaugeDescriptor("power", x=0.138, y=0.845, width=0.105, height=0.112, visible=True),
        "heart_rate": GaugeDescriptor("heart_rate", x=0.251, y=0.845, width=0.092, height=0.112, visible=True),
        "cadence": GaugeDescriptor("cadence", x=0.351, y=0.845, width=0.086, height=0.112, visible=True),
        "grade": GaugeDescriptor("grade", x=0.445, y=0.845, width=0.082, height=0.112, visible=True),
        "altitude": GaugeDescriptor("altitude", x=0.025, y=0.768, width=0.086, height=0.068, visible=True),
        "distance": GaugeDescriptor("distance", x=0.119, y=0.768, width=0.090, height=0.068, visible=True),
        "elapsed_time": GaugeDescriptor("elapsed_time", x=0.217, y=0.768, width=0.100, height=0.068, visible=True),
        "elevation_profile": GaugeDescriptor(
            "elevation_profile", x=0.775, y=0.835, width=0.200, height=0.122, visible=True
        ),
        "route_map": GaugeDescriptor(
            "route_map", x=0.845, y=0.035, width=0.130, height=0.210, visible=True
        ),
        "custom_logo": GaugeDescriptor(
            "custom_logo", x=0.025, y=0.035, width=0.095, height=0.075, visible=False
        ),
    }


def default_gauges_9_16() -> Dict[str, GaugeDescriptor]:
    """Compact vertical 9:16 preset safe for YouTube Shorts / Instagram Reels UI chrome."""
    return {
        "route_map": GaugeDescriptor(
            "route_map", x=0.69, y=0.055, width=0.26, height=0.155, visible=True
        ),
        "elapsed_time": GaugeDescriptor(
            "elapsed_time", x=0.045, y=0.055, width=0.27, height=0.055, visible=True
        ),
        "distance": GaugeDescriptor(
            "distance", x=0.045, y=0.118, width=0.27, height=0.055, visible=True
        ),
        "speed": GaugeDescriptor(
            "speed", x=0.045, y=0.725, width=0.29, height=0.082, visible=True
        ),
        "power": GaugeDescriptor(
            "power", x=0.355, y=0.725, width=0.29, height=0.082, visible=True
        ),
        "heart_rate": GaugeDescriptor(
            "heart_rate", x=0.665, y=0.725, width=0.29, height=0.082, visible=True
        ),
        "cadence": GaugeDescriptor(
            "cadence", x=0.045, y=0.816, width=0.29, height=0.064, visible=True
        ),
        "grade": GaugeDescriptor(
            "grade", x=0.355, y=0.816, width=0.29, height=0.064, visible=True
        ),
        "altitude": GaugeDescriptor(
            "altitude", x=0.665, y=0.816, width=0.29, height=0.064, visible=True
        ),
        "elevation_profile": GaugeDescriptor(
            "elevation_profile", x=0.045, y=0.625, width=0.91, height=0.088, visible=True
        ),
        "custom_logo": GaugeDescriptor(
            "custom_logo", x=0.045, y=0.185, width=0.20, height=0.055, visible=False
        ),
    }


def _alpine_descent_gauges_16_9() -> Dict[str, GaugeDescriptor]:
    """Left-rail downhill HUD: top-left route trace, stacked MPH/KMH/PWR white numerals, bottom-left elevation slope & grade."""
    return {
        "route_map": GaugeDescriptor("route_map", x=0.008, y=0.012, width=0.145, height=0.285, opacity=0.95, visible=True),
        "speed": GaugeDescriptor("speed", x=0.018, y=0.312, width=0.125, height=0.285, opacity=0.95, visible=True),
        "power": GaugeDescriptor("power", x=0.018, y=0.602, width=0.120, height=0.142, opacity=0.95, visible=True),
        "elevation_profile": GaugeDescriptor("elevation_profile", x=0.000, y=0.768, width=0.340, height=0.232, opacity=0.94, visible=True),
        "grade": GaugeDescriptor("grade", x=0.012, y=0.862, width=0.115, height=0.128, opacity=0.96, visible=True),
        # Secondary metrics hidden by default, cleanly positioned if toggled on
        "heart_rate": GaugeDescriptor("heart_rate", x=0.870, y=0.030, width=0.110, height=0.110, opacity=0.92, visible=False),
        "cadence": GaugeDescriptor("cadence", x=0.870, y=0.150, width=0.110, height=0.110, opacity=0.92, visible=False),
        "altitude": GaugeDescriptor("altitude", x=0.870, y=0.270, width=0.110, height=0.100, opacity=0.92, visible=False),
        "distance": GaugeDescriptor("distance", x=0.870, y=0.380, width=0.110, height=0.100, opacity=0.92, visible=False),
        "elapsed_time": GaugeDescriptor("elapsed_time", x=0.870, y=0.490, width=0.110, height=0.100, opacity=0.92, visible=False),
        "custom_logo": GaugeDescriptor("custom_logo", x=0.880, y=0.030, width=0.095, height=0.075, opacity=0.92, visible=False),
    }


def _alpine_descent_gauges_9_16() -> Dict[str, GaugeDescriptor]:
    """Vertical 9:16 Alpine Descent left-rail HUD for Shorts/Reels."""
    return {
        "route_map": GaugeDescriptor("route_map", x=0.030, y=0.055, width=0.290, height=0.175, opacity=0.95, visible=True),
        "speed": GaugeDescriptor("speed", x=0.040, y=0.245, width=0.310, height=0.205, opacity=0.95, visible=True),
        "power": GaugeDescriptor("power", x=0.040, y=0.460, width=0.290, height=0.105, opacity=0.95, visible=True),
        "elevation_profile": GaugeDescriptor("elevation_profile", x=0.000, y=0.735, width=0.680, height=0.155, opacity=0.94, visible=True),
        "grade": GaugeDescriptor("grade", x=0.035, y=0.785, width=0.260, height=0.095, opacity=0.96, visible=True),
        "heart_rate": GaugeDescriptor("heart_rate", x=0.680, y=0.060, width=0.270, height=0.080, opacity=0.92, visible=False),
        "cadence": GaugeDescriptor("cadence", x=0.680, y=0.150, width=0.270, height=0.080, opacity=0.92, visible=False),
        "altitude": GaugeDescriptor("altitude", x=0.680, y=0.240, width=0.270, height=0.075, opacity=0.92, visible=False),
        "distance": GaugeDescriptor("distance", x=0.680, y=0.325, width=0.270, height=0.075, opacity=0.92, visible=False),
        "elapsed_time": GaugeDescriptor("elapsed_time", x=0.680, y=0.410, width=0.270, height=0.075, opacity=0.92, visible=False),
        "custom_logo": GaugeDescriptor("custom_logo", x=0.720, y=0.055, width=0.220, height=0.055, opacity=0.92, visible=False),
    }


def _crit_broadcast_gauges_16_9() -> Dict[str, GaugeDescriptor]:
    """Crit race broadcast HUD: top-left route trace, bottom-left HR & Power fill bars, bottom-right radial speedometer."""
    return {
        "route_map": GaugeDescriptor("route_map", x=0.015, y=0.025, width=0.155, height=0.310, opacity=0.95, visible=True),
        "heart_rate": GaugeDescriptor("heart_rate", x=0.015, y=0.862, width=0.165, height=0.116, opacity=0.94, visible=True),
        "power": GaugeDescriptor("power", x=0.188, y=0.862, width=0.165, height=0.116, opacity=0.94, visible=True),
        "distance": GaugeDescriptor("distance", x=0.362, y=0.902, width=0.115, height=0.076, opacity=0.92, visible=True),
        "speed": GaugeDescriptor("speed", x=0.822, y=0.688, width=0.158, height=0.282, opacity=0.96, visible=True),
        "cadence": GaugeDescriptor("cadence", x=0.362, y=0.818, width=0.115, height=0.076, opacity=0.92, visible=False),
        "grade": GaugeDescriptor("grade", x=0.486, y=0.902, width=0.095, height=0.076, opacity=0.92, visible=False),
        "altitude": GaugeDescriptor("altitude", x=0.486, y=0.818, width=0.095, height=0.076, opacity=0.92, visible=False),
        "elapsed_time": GaugeDescriptor("elapsed_time", x=0.855, y=0.030, width=0.120, height=0.070, opacity=0.92, visible=False),
        "elevation_profile": GaugeDescriptor("elevation_profile", x=0.590, y=0.862, width=0.218, height=0.116, opacity=0.92, visible=False),
        "custom_logo": GaugeDescriptor("custom_logo", x=0.875, y=0.030, width=0.095, height=0.075, opacity=0.92, visible=False),
    }


def _enduro_hud_gauges_16_9() -> Dict[str, GaugeDescriptor]:
    """Tactical Enduro carbon HUD with top status chips, lower metric cluster, and bottom-right elevation profile."""
    return {
        "altitude": GaugeDescriptor("altitude", x=0.028, y=0.048, width=0.095, height=0.068, opacity=0.94, visible=True),
        "distance": GaugeDescriptor("distance", x=0.130, y=0.048, width=0.095, height=0.068, opacity=0.94, visible=True),
        "elapsed_time": GaugeDescriptor("elapsed_time", x=0.232, y=0.048, width=0.105, height=0.068, opacity=0.94, visible=True),
        "route_map": GaugeDescriptor("route_map", x=0.835, y=0.048, width=0.135, height=0.215, opacity=0.94, visible=True),
        "speed": GaugeDescriptor("speed", x=0.028, y=0.835, width=0.118, height=0.118, opacity=0.95, visible=True),
        "power": GaugeDescriptor("power", x=0.154, y=0.835, width=0.118, height=0.118, opacity=0.95, visible=True),
        "heart_rate": GaugeDescriptor("heart_rate", x=0.280, y=0.835, width=0.102, height=0.118, opacity=0.95, visible=True),
        "cadence": GaugeDescriptor("cadence", x=0.390, y=0.835, width=0.095, height=0.118, opacity=0.95, visible=True),
        "grade": GaugeDescriptor("grade", x=0.493, y=0.835, width=0.088, height=0.118, opacity=0.95, visible=True),
        "elevation_profile": GaugeDescriptor("elevation_profile", x=0.735, y=0.825, width=0.235, height=0.128, opacity=0.95, visible=True),
        "custom_logo": GaugeDescriptor("custom_logo", x=0.028, y=0.128, width=0.095, height=0.075, opacity=0.92, visible=False),
    }


def template_gauges_for_theme(theme_id: str, aspect_ratio: str = "16:9") -> Optional[Dict[str, GaugeDescriptor]]:
    """Return a specialized template gauge layout for cycling templates, or None for standard themes."""
    if theme_id == "alpine_descent":
        return _alpine_descent_gauges_9_16() if aspect_ratio == "9:16" else _alpine_descent_gauges_16_9()
    if theme_id == "crit_broadcast":
        if aspect_ratio == "9:16":
            base = default_gauges_9_16()
            for k, g in base.items():
                if k != "custom_logo":
                    g.visible = k in CRIT_BROADCAST_GAUGES
            return base
        return _crit_broadcast_gauges_16_9()
    if theme_id == "enduro_hud":
        return default_gauges_9_16() if aspect_ratio == "9:16" else _enduro_hud_gauges_16_9()
    return None

