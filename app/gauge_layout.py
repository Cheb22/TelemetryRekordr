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
    "antigravity": OverlayStylePreset(
        id="antigravity",
        name="Antigravity Glass",
        description="Obsidian translucent glass tiles with indigo-cyan hairline glow & dynamic FTP/HR zones",
        accent_hex="#818cf8",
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
        """Apply a visual HUD preset, optionally streamlining visible gauges."""
        if preset_id not in OVERLAY_THEMES:
            raise ValueError(f"Unknown overlay theme preset: {preset_id}")
        self.theme = preset_id
        preset = OVERLAY_THEMES[preset_id]
        if update_visibility:
            if preset.minimal_visible_only:
                for kind, desc in self.gauges.items():
                    if kind == "custom_logo":
                        continue
                    desc.visible = kind in STRIPPED_BACK_GAUGES
            else:
                for kind, desc in self.gauges.items():
                    if kind == "custom_logo":
                        continue
                    desc.visible = True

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
