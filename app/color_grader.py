"""GoPro-style colour grading presets, .cube 3D LUT support, FFmpeg filter compiler, and fast preview grading."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

from app.paths import get_app_data_dir, get_luts_dir

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ColorPreset:
    """Built-in colour grading look preset."""

    id: str
    name: str
    description: str
    exposure: float
    contrast: float
    saturation: float
    temperature: float
    accent_hex: str
    bundled_lut: Optional[str] = None


COLOR_PRESETS: Dict[str, ColorPreset] = {
    "neutral": ColorPreset(
        id="neutral",
        name="Neutral",
        description="Original camera look with no adjustments",
        exposure=0.0,
        contrast=1.0,
        saturation=1.0,
        temperature=0.0,
        accent_hex="#64748b",
    ),
    "alpine_cinema": ColorPreset(
        id="alpine_cinema",
        name="Alpine Cinema",
        description="Filmic alpine look: lifted cool-slate shadows, warm olive foliage, soft highlight roll-off",
        exposure=0.0,
        contrast=1.04,
        saturation=0.96,
        temperature=0.04,
        accent_hex="#a3a86b",
        bundled_lut="alpine_cinema.cube",
    ),
    "gopro_vibrant": ColorPreset(
        id="gopro_vibrant",
        name="GoPro Vibrant",
        description="Punchy outdoor skies, crisp foliage, vivid action colour",
        exposure=0.04,
        contrast=1.14,
        saturation=1.28,
        temperature=0.08,
        accent_hex="#00b4d8",
    ),
    "flat_to_pop": ColorPreset(
        id="flat_to_pop",
        name="Flat-to-Pop",
        description="Expands GoPro Flat / GP-Log contrast and colour",
        exposure=0.02,
        contrast=1.28,
        saturation=1.34,
        temperature=0.05,
        accent_hex="#22c55e",
    ),
    "golden_hour": ColorPreset(
        id="golden_hour",
        name="Golden Hour",
        description="Warm sunset highlights with smooth shadow contrast",
        exposure=0.05,
        contrast=1.12,
        saturation=1.18,
        temperature=0.35,
        accent_hex="#f59e0b",
    ),
    "cool_cinematic": ColorPreset(
        id="cool_cinematic",
        name="Cool Cinematic",
        description="Crisp teal-slate shadows and controlled saturation",
        exposure=-0.03,
        contrast=1.18,
        saturation=0.90,
        temperature=-0.30,
        accent_hex="#3b82f6",
    ),
    "high_contrast": ColorPreset(
        id="high_contrast",
        name="High Contrast",
        description="Deep blacks and crisp road texture for overcast rides",
        exposure=0.0,
        contrast=1.36,
        saturation=1.12,
        temperature=0.0,
        accent_hex="#e11d48",
    ),
}


@dataclass
class ColorGradeSettings:
    """Active colour grading and audio cleanup configuration."""

    preset: str = "neutral"
    exposure: float = 0.0  # -1.0 .. +1.0 (maps to eq brightness)
    contrast: float = 1.0  # 0.5 .. 2.0
    saturation: float = 1.0  # 0.0 .. 2.0
    temperature: float = 0.0  # -1.0 (cool) .. +1.0 (warm)
    lut_path: Optional[str] = None
    wind_noise_reduction: bool = False

    def apply_preset(self, preset_id: str) -> None:
        preset = COLOR_PRESETS.get(preset_id)
        if preset is None:
            raise ValueError(f"Unknown colour preset: {preset_id}")
        self.preset = preset.id
        self.exposure = preset.exposure
        self.contrast = preset.contrast
        self.saturation = preset.saturation
        self.temperature = preset.temperature
        if preset.bundled_lut:
            candidate = get_luts_dir() / preset.bundled_lut
            self.lut_path = str(candidate) if candidate.is_file() else None
        else:
            self.lut_path = None

    def reset(self) -> None:
        self.preset = "neutral"
        self.exposure = 0.0
        self.contrast = 1.0
        self.saturation = 1.0
        self.temperature = 0.0
        self.lut_path = None

    def is_identity_video(self) -> bool:
        return (
            not self.lut_path
            and abs(self.exposure) < 1e-4
            and abs(self.contrast - 1.0) < 1e-4
            and abs(self.saturation - 1.0) < 1e-4
            and abs(self.temperature) < 1e-4
        )

    def to_dict(self) -> dict:
        return {
            "preset": self.preset,
            "exposure": self.exposure,
            "contrast": self.contrast,
            "saturation": self.saturation,
            "temperature": self.temperature,
            "lut_path": self.lut_path,
            "wind_noise_reduction": self.wind_noise_reduction,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ColorGradeSettings":
        return cls(
            preset=str(data.get("preset", "neutral")),
            exposure=float(data.get("exposure", 0.0)),
            contrast=float(data.get("contrast", 1.0)),
            saturation=float(data.get("saturation", 1.0)),
            temperature=float(data.get("temperature", 0.0)),
            lut_path=data.get("lut_path") or None,
            wind_noise_reduction=bool(data.get("wind_noise_reduction", False)),
        )


class CubeLUT3D:
    """Adobe .cube 3D LUT loader and trilinear evaluator for fast preview grading."""

    def __init__(
        self,
        size: int,
        table: np.ndarray,
        domain_min: Tuple[float, float, float] = (0.0, 0.0, 0.0),
        domain_max: Tuple[float, float, float] = (1.0, 1.0, 1.0),
        title: str = "",
    ) -> None:
        self.size = size
        # Shape: (size, size, size, 3) indexed as [b, g, r, c] per .cube spec (R varies fastest)
        self.table = table.astype(np.float32, copy=False)
        self.domain_min = np.array(domain_min, dtype=np.float32)
        self.domain_max = np.array(domain_max, dtype=np.float32)
        self.title = title

    @classmethod
    def from_file(cls, path: str | Path) -> "CubeLUT3D":
        lut_path = Path(path)
        if not lut_path.is_file():
            raise FileNotFoundError(f".cube LUT file not found: {lut_path}")

        size: Optional[int] = None
        domain_min = (0.0, 0.0, 0.0)
        domain_max = (1.0, 1.0, 1.0)
        title = lut_path.stem
        values: List[Tuple[float, float, float]] = []

        with lut_path.open("r", encoding="utf-8", errors="ignore") as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                upper = line.upper()
                if upper.startswith("TITLE"):
                    title = line[5:].strip().strip('"')
                    continue
                if upper.startswith("LUT_3D_SIZE"):
                    parts = line.split()
                    size = int(parts[1])
                    continue
                if upper.startswith("DOMAIN_MIN"):
                    parts = line.split()
                    domain_min = (float(parts[1]), float(parts[2]), float(parts[3]))
                    continue
                if upper.startswith("DOMAIN_MAX"):
                    parts = line.split()
                    domain_max = (float(parts[1]), float(parts[2]), float(parts[3]))
                    continue
                if upper.startswith("LUT_1D_SIZE"):
                    raise ValueError("1D .cube LUTs are not supported; provide a 3D .cube LUT.")

                parts = line.split()
                if len(parts) == 3:
                    try:
                        values.append((float(parts[0]), float(parts[1]), float(parts[2])))
                    except ValueError:
                        continue

        if size is None or size < 2:
            raise ValueError(f"Invalid or missing LUT_3D_SIZE in '{lut_path.name}'.")

        expected = size**3
        if len(values) != expected:
            raise ValueError(
                f"Expected {expected} RGB entries for {size}^3 LUT in '{lut_path.name}', found {len(values)}."
            )

        arr = np.array(values, dtype=np.float32).reshape((size, size, size, 3))
        return cls(size=size, table=arr, domain_min=domain_min, domain_max=domain_max, title=title)

    def apply(self, rgb_float: np.ndarray) -> np.ndarray:
        """Apply trilinear 3D LUT interpolation to float32 RGB array in [0, 1]."""
        span = np.maximum(self.domain_max - self.domain_min, 1e-6)
        norm = np.clip((rgb_float - self.domain_min) / span, 0.0, 1.0)
        scaled = norm * (self.size - 1)

        r = scaled[..., 0]
        g = scaled[..., 1]
        b = scaled[..., 2]

        r0 = np.floor(r).astype(np.int32)
        g0 = np.floor(g).astype(np.int32)
        b0 = np.floor(b).astype(np.int32)
        r1 = np.minimum(r0 + 1, self.size - 1)
        g1 = np.minimum(g0 + 1, self.size - 1)
        b1 = np.minimum(b0 + 1, self.size - 1)

        dr = (r - r0)[..., None]
        dg = (g - g0)[..., None]
        db = (b - b0)[..., None]

        # table is indexed [b, g, r]
        c000 = self.table[b0, g0, r0]
        c001 = self.table[b0, g0, r1]
        c010 = self.table[b0, g1, r0]
        c011 = self.table[b0, g1, r1]
        c100 = self.table[b1, g0, r0]
        c101 = self.table[b1, g0, r1]
        c110 = self.table[b1, g1, r0]
        c111 = self.table[b1, g1, r1]

        c00 = c000 * (1.0 - dr) + c001 * dr
        c01 = c010 * (1.0 - dr) + c011 * dr
        c10 = c100 * (1.0 - dr) + c101 * dr
        c11 = c110 * (1.0 - dr) + c111 * dr

        c0 = c00 * (1.0 - dg) + c01 * dg
        c1 = c10 * (1.0 - dg) + c11 * dg

        return np.clip(c0 * (1.0 - db) + c1 * db, 0.0, 1.0)


_LUT_CACHE: Dict[str, CubeLUT3D] = {}


def load_cached_lut(path: str | Path) -> CubeLUT3D:
    key = str(Path(path).resolve())
    cached = _LUT_CACHE.get(key)
    if cached is None:
        cached = CubeLUT3D.from_file(key)
        _LUT_CACHE[key] = cached
    return cached


def escape_ffmpeg_filter_path(path: str | Path) -> str:
    """Escape a filesystem path safely for FFmpeg filter arguments (Windows & POSIX)."""
    text = str(path).replace("\\", "/")
    text = text.replace(":", r"\:")
    text = text.replace("'", r"\'")
    return text


def _apply_sliders_float_rgb(
    img: np.ndarray,
    exposure: float,
    contrast: float,
    saturation: float,
    temperature: float,
) -> np.ndarray:
    """Apply exposure, contrast, saturation, and temperature to float32 RGB in [0, 1]."""
    out = img.copy()
    if abs(exposure) >= 1e-4:
        out = out + (exposure * 0.5)
    if abs(contrast - 1.0) >= 1e-4:
        out = (out - 0.5) * contrast + 0.5
    if abs(saturation - 1.0) >= 1e-4:
        luma = (
            out[..., 0:1] * 0.2126
            + out[..., 1:2] * 0.7152
            + out[..., 2:3] * 0.0722
        )
        out = luma + (out - luma) * saturation
    if abs(temperature) >= 1e-4:
        t = max(-1.0, min(1.0, temperature))
        out[..., 0] = out[..., 0] + t * 0.09
        out[..., 1] = out[..., 1] + t * 0.015
        out[..., 2] = out[..., 2] - t * 0.09
    return np.clip(out, 0.0, 1.0)


def bake_combined_lut(settings: ColorGradeSettings) -> Optional[Path]:
    """Bake a .cube LUT + exposure/contrast/saturation/temperature into one cached .cube file.

    Eliminates multi-pass RGB<->YUV conversions in FFmpeg (3x faster on 4K exports).
    Returns None if the source LUT does not exist on disk.
    """
    if not settings.lut_path:
        return None
    src = Path(settings.lut_path)
    if not src.is_file():
        return None
    try:
        st = src.stat()
        key_src = (
            f"{src.resolve()}|{st.st_mtime_ns}|{st.st_size}|"
            f"{settings.exposure:.4f}|{settings.contrast:.4f}|"
            f"{settings.saturation:.4f}|{settings.temperature:.4f}"
        )
        digest = hashlib.sha256(key_src.encode("utf-8")).hexdigest()[:16]
        cache_dir = get_app_data_dir() / "cache" / "luts"
        out_path = cache_dir / f"baked_{src.stem}_{digest}.cube"
        if out_path.is_file() and out_path.stat().st_size > 128:
            return out_path

        lut = load_cached_lut(src)
        baked = _apply_sliders_float_rgb(
            lut.table,
            settings.exposure,
            settings.contrast,
            settings.saturation,
            settings.temperature,
        )
        cache_dir.mkdir(parents=True, exist_ok=True)
        dmin = lut.domain_min
        dmax = lut.domain_max
        lines = [
            f'TITLE "{lut.title} (Baked)"',
            f"LUT_3D_SIZE {lut.size}",
            f"DOMAIN_MIN {dmin[0]:.6f} {dmin[1]:.6f} {dmin[2]:.6f}",
            f"DOMAIN_MAX {dmax[0]:.6f} {dmax[1]:.6f} {dmax[2]:.6f}",
        ]
        flat = baked.reshape((-1, 3))
        lines.extend(f"{r:.6f} {g:.6f} {b:.6f}" for r, g, b in flat)
        out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return out_path
    except Exception as exc:
        logger.warning("Failed baking combined LUT for '%s': %s", settings.lut_path, exc)
        return None


def build_video_filter(settings: ColorGradeSettings) -> str:
    """Compile ColorGradeSettings into a fast FFmpeg filter chain.

    - Non-LUT grades stay 100% in native YUV (`eq` + `lutyuv`), avoiding slow 4K RGB conversions
      (~10x faster than RGB `colorbalance` on 4K NVENC exports).
    - LUT + slider grades (e.g. Alpine Cinema) bake into a single cached `lut3d` pass with
      `interp=tetrahedral`, cutting 4 RGB<->YUV conversions down to 1 (~3x faster).
    """
    has_eq = (
        abs(settings.exposure) >= 1e-4
        or abs(settings.contrast - 1.0) >= 1e-4
        or abs(settings.saturation - 1.0) >= 1e-4
    )
    has_temp = abs(settings.temperature) >= 1e-4

    if settings.lut_path:
        if has_eq or has_temp:
            baked = bake_combined_lut(settings)
            if baked is not None:
                escaped = escape_ffmpeg_filter_path(baked)
                return f"lut3d=file='{escaped}':interp=tetrahedral"
        # LUT only (or synthetic/missing LUT path): single tetrahedral lut3d + optional YUV sliders
        filters: List[str] = [
            f"lut3d=file='{escape_ffmpeg_filter_path(settings.lut_path)}':interp=tetrahedral"
        ]
    else:
        filters = []

    if has_eq:
        brightness = max(-1.0, min(1.0, settings.exposure * 0.5))
        contrast = max(0.0, min(3.0, settings.contrast))
        saturation = max(0.0, min(3.0, settings.saturation))
        filters.append(
            f"eq=brightness={brightness:.3f}:contrast={contrast:.3f}:saturation={saturation:.3f}"
        )

    if has_temp:
        # Native YUV white-balance shift: warm (+t) raises V (red/amber) and lowers U (blue)
        t = max(-1.0, min(1.0, settings.temperature))
        du = -t * 22.0
        dv = t * 22.0
        filters.append(
            f"lutyuv=u='clip(val{du:+.2f},16,240)':v='clip(val{dv:+.2f},16,240)'"
        )

    return ",".join(filters)


def build_audio_filter(wind_noise_reduction: bool) -> str:
    """Compile wind-noise reduction audio filter chain."""
    if not wind_noise_reduction:
        return ""
    return "highpass=f=120,afftdn"


def grade_rgb_array(rgb_uint8: np.ndarray, settings: ColorGradeSettings) -> np.ndarray:
    """Apply fast preview colour grading + optional .cube LUT to an HxWx3 uint8 array."""
    if settings.is_identity_video():
        return rgb_uint8.copy()

    img = rgb_uint8.astype(np.float32) / 255.0

    if settings.lut_path:
        try:
            lut = load_cached_lut(settings.lut_path)
            img = lut.apply(img)
        except Exception as exc:
            logger.warning("Failed to apply preview LUT '%s': %s", settings.lut_path, exc)

    # Exposure / brightness shift
    if abs(settings.exposure) >= 1e-4:
        img = img + (settings.exposure * 0.5)

    # Contrast around 0.5 midpoint
    if abs(settings.contrast - 1.0) >= 1e-4:
        img = (img - 0.5) * settings.contrast + 0.5

    # Saturation via Rec.709 luma
    if abs(settings.saturation - 1.0) >= 1e-4:
        luma = (
            img[..., 0:1] * 0.2126
            + img[..., 1:2] * 0.7152
            + img[..., 2:3] * 0.0722
        )
        img = luma + (img - luma) * settings.saturation

    # Colour temperature shift (warm = +R/-B, cool = -R/+B)
    if abs(settings.temperature) >= 1e-4:
        t = max(-1.0, min(1.0, settings.temperature))
        img[..., 0] = img[..., 0] + t * 0.09
        img[..., 1] = img[..., 1] + t * 0.015
        img[..., 2] = img[..., 2] - t * 0.09

    out = np.clip(img * 255.0, 0.0, 255.0).astype(np.uint8)
    return out


def apply_preview_grade_qimage(qimage, settings: ColorGradeSettings):
    """Apply fast preview colour grading to a PySide6 QImage without modifying the source."""
    from PySide6.QtGui import QImage

    if qimage is None or qimage.isNull() or settings.is_identity_video():
        return qimage

    rgb_img = qimage.convertToFormat(QImage.Format_RGB888)
    width = rgb_img.width()
    height = rgb_img.height()
    bpl = rgb_img.bytesPerLine()

    ptr = rgb_img.constBits()
    raw = np.frombuffer(ptr, dtype=np.uint8).reshape((height, bpl))
    rgb_view = raw[:, : width * 3].reshape((height, width, 3))

    graded = np.ascontiguousarray(grade_rgb_array(rgb_view, settings))
    result = QImage(graded.data, width, height, width * 3, QImage.Format_RGB888)
    return result.copy()


def write_cube_lut_file(
    target_path: str | Path,
    title: str,
    size: int,
    transform_fn,
) -> Path:
    """Generate a valid Adobe .cube 3D LUT file using a per-RGB transform function."""
    out_path = Path(target_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f'TITLE "{title}"',
        f"LUT_3D_SIZE {size}",
        "DOMAIN_MIN 0.0 0.0 0.0",
        "DOMAIN_MAX 1.0 1.0 1.0",
    ]
    denom = float(size - 1)
    for b_i in range(size):
        b = b_i / denom
        for g_i in range(size):
            g = g_i / denom
            for r_i in range(size):
                r = r_i / denom
                nr, ng, nb = transform_fn(r, g, b)
                lines.append(f"{nr:.6f} {ng:.6f} {nb:.6f}")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path
