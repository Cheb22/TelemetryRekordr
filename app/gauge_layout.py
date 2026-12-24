"""Serializable telemetry gauge layout descriptors and 16:9 / 9:16 preset management."""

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


@dataclass
class GaugeDescriptor:
    """Single customizable telemetry gauge positioned in normalized canvas coordinates."""

    kind: str
    x: float  # Normalized [0..1] top-left X
    y: float  # Normalized [0..1] top-left Y
    width: float = 0.14  # Base normalized width at scale=1.0
    height: float = 0.10  # Base normalized height at scale=1.0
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
            width=float(data.get("width", 0.14)),
            height=float(data.get("height", 0.10)),
            scale=float(data.get("scale", 1.0)),
            opacity=float(data.get("opacity", 0.92)),
            visible=bool(data.get("visible", True)),
            label=str(data.get("label", "")),
            custom_image_path=data.get("custom_image_path") or None,
        )


@dataclass
class GaugeLayout:
    """Complete telemetry overlay layout and athlete/unit configuration."""

    aspect_ratio: str = "16:9"  # "16:9" or "9:16"
    units: str = "metric"  # "metric" or "imperial"
    ftp_watts: int = 250
    max_hr: int = 190
    privacy_radius_m: float = 0.0
    smoothing: str = "3s"  # "instant", "3s", "10s"
    gauges: Dict[str, GaugeDescriptor] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.aspect_ratio not in ("16:9", "9:16"):
            self.aspect_ratio = "16:9"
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

    def visible_gauges(self) -> List[GaugeDescriptor]:
        return [g for g in self.gauges.values() if g.visible]

    def to_dict(self) -> dict:
        return {
            "aspect_ratio": self.aspect_ratio,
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
    """Balanced widescreen 16:9 overlay preset inspired by cycling action cams."""
    return {
        "speed": GaugeDescriptor("speed", x=0.03, y=0.77, width=0.145, height=0.17, visible=True),
        "power": GaugeDescriptor("power", x=0.185, y=0.77, width=0.145, height=0.17, visible=True),
        "heart_rate": GaugeDescriptor("heart_rate", x=0.34, y=0.77, width=0.125, height=0.17, visible=True),
        "cadence": GaugeDescriptor("cadence", x=0.475, y=0.77, width=0.115, height=0.17, visible=True),
        "grade": GaugeDescriptor("grade", x=0.60, y=0.77, width=0.11, height=0.17, visible=True),
        "altitude": GaugeDescriptor("altitude", x=0.03, y=0.65, width=0.115, height=0.10, visible=True),
        "distance": GaugeDescriptor("distance", x=0.155, y=0.65, width=0.12, height=0.10, visible=True),
        "elapsed_time": GaugeDescriptor("elapsed_time", x=0.285, y=0.65, width=0.135, height=0.10, visible=True),
        "elevation_profile": GaugeDescriptor(
            "elevation_profile", x=0.72, y=0.76, width=0.25, height=0.18, visible=True
        ),
        "route_map": GaugeDescriptor(
            "route_map", x=0.80, y=0.04, width=0.17, height=0.28, visible=True
        ),
        "custom_logo": GaugeDescriptor(
            "custom_logo", x=0.03, y=0.04, width=0.12, height=0.10, visible=False
        ),
    }


def default_gauges_9_16() -> Dict[str, GaugeDescriptor]:
    """Vertical 9:16 preset safe for YouTube Shorts / Instagram Reels UI chrome."""
    return {
        "route_map": GaugeDescriptor(
            "route_map", x=0.64, y=0.06, width=0.31, height=0.19, visible=True
        ),
        "elapsed_time": GaugeDescriptor(
            "elapsed_time", x=0.05, y=0.06, width=0.34, height=0.075, visible=True
        ),
        "distance": GaugeDescriptor(
            "distance", x=0.05, y=0.145, width=0.34, height=0.075, visible=True
        ),
        "speed": GaugeDescriptor(
            "speed", x=0.05, y=0.66, width=0.29, height=0.11, visible=True
        ),
        "power": GaugeDescriptor(
            "power", x=0.355, y=0.66, width=0.29, height=0.11, visible=True
        ),
        "heart_rate": GaugeDescriptor(
            "heart_rate", x=0.66, y=0.66, width=0.29, height=0.11, visible=True
        ),
        "cadence": GaugeDescriptor(
            "cadence", x=0.05, y=0.78, width=0.29, height=0.085, visible=True
        ),
        "grade": GaugeDescriptor(
            "grade", x=0.355, y=0.78, width=0.29, height=0.085, visible=True
        ),
        "altitude": GaugeDescriptor(
            "altitude", x=0.66, y=0.78, width=0.29, height=0.085, visible=True
        ),
        "elevation_profile": GaugeDescriptor(
            "elevation_profile", x=0.05, y=0.53, width=0.90, height=0.115, visible=True
        ),
        "custom_logo": GaugeDescriptor(
            "custom_logo", x=0.05, y=0.23, width=0.24, height=0.07, visible=False
        ),
    }
