"""Portable .ccut JSON project serialization for CadenceCut (also loads legacy .tstudio files)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from app import APP_VERSION
from app.color_grader import ColorGradeSettings
from app.exporter import ExportSettings
from app.gauge_layout import GaugeLayout
from app.stabilizer import StabilizationSettings
from app.timeline import Timeline

PROJECT_SCHEMA_VERSION = 2


@dataclass
class StudioProject:
    """Complete serializable CadenceCut project state."""

    timeline: Timeline = field(default_factory=Timeline)
    fit_path: Optional[str] = None
    color_settings: ColorGradeSettings = field(default_factory=ColorGradeSettings)
    stabilization: StabilizationSettings = field(default_factory=StabilizationSettings)
    layout_16_9: GaugeLayout = field(default_factory=GaugeLayout.default_16_9)
    layout_9_16: GaugeLayout = field(default_factory=GaugeLayout.default_9_16)
    active_aspect: str = "16:9"
    export_settings: ExportSettings = field(
        default_factory=lambda: ExportSettings(output_path="")
    )

    @property
    def active_layout(self) -> GaugeLayout:
        return self.layout_9_16 if self.active_aspect == "9:16" else self.layout_16_9

    def sync_shared_layout_settings(self) -> None:
        """Keep theme, athlete zones, units, smoothing, and privacy radius synced across aspect layouts."""
        src = self.active_layout
        other = self.layout_16_9 if self.active_aspect == "9:16" else self.layout_9_16
        other.theme = src.theme
        other.units = src.units
        other.ftp_watts = src.ftp_watts
        other.max_hr = src.max_hr
        other.privacy_radius_m = src.privacy_radius_m
        other.smoothing = src.smoothing

    def to_dict(self) -> dict:
        return {
            "schema_version": PROJECT_SCHEMA_VERSION,
            "app_version": APP_VERSION,
            "active_aspect": self.active_aspect,
            "fit_path": self.fit_path,
            "timeline": self.timeline.to_dict(),
            "color_settings": self.color_settings.to_dict(),
            "stabilization": self.stabilization.to_dict(),
            "layout_16_9": self.layout_16_9.to_dict(),
            "layout_9_16": self.layout_9_16.to_dict(),
            "export_settings": self.export_settings.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "StudioProject":
        aspect = str(data.get("active_aspect", "16:9"))
        if aspect not in ("16:9", "9:16"):
            aspect = "16:9"

        l16_data = data.get("layout_16_9")
        l9_data = data.get("layout_9_16")
        layout_16_9 = (
            GaugeLayout.from_dict({**l16_data, "aspect_ratio": "16:9"})
            if isinstance(l16_data, dict)
            else GaugeLayout.default_16_9()
        )
        layout_9_16 = (
            GaugeLayout.from_dict({**l9_data, "aspect_ratio": "9:16"})
            if isinstance(l9_data, dict)
            else GaugeLayout.default_9_16()
        )

        return cls(
            timeline=Timeline.from_dict(data.get("timeline") or {}),
            fit_path=data.get("fit_path") or None,
            color_settings=ColorGradeSettings.from_dict(data.get("color_settings") or {}),
            stabilization=StabilizationSettings.from_dict(data.get("stabilization") or {}),
            layout_16_9=layout_16_9,
            layout_9_16=layout_9_16,
            active_aspect=aspect,
            export_settings=ExportSettings.from_dict(data.get("export_settings") or {}),
        )

    def save(self, path: str | Path) -> Path:
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        return out

    @classmethod
    def load(cls, path: str | Path) -> "StudioProject":
        in_path = Path(path)
        data = json.loads(in_path.read_text(encoding="utf-8"))
        return cls.from_dict(data)
