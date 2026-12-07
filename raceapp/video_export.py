"""Event-agnostic multi-camera MP4 video compositor & motorsport HUD exporter for Apex Hunter.

Supports 3 quality tiers and 4 universally playable H.264 (yuv420p, +faststart) layouts across Windows & macOS:
  Quality tiers:
    - master     (2.9K Native Master, 36 fps, Lanczos / 1:1 native HW4 sensor crop, CRF 15, preset medium):
        three_views 2896x1628 | four_views 2896x1946 | front_hud 2896x1628 | compare_ab 2896x1628
    - high_1080p (1080p High, 36 fps, Lanczos, CRF 17, preset medium):
        three_views 1920x1080 | four_views 1920x1290 | front_hud 1920x1080 | compare_ab 1920x1080
    - fast_720p  (720p Fast Share, 30 fps, fast_bilinear, CRF 20, preset veryfast):
        three_views 1280x720  | four_views 1280x860  | front_hud 1280x720  | compare_ab 1280x720
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

import numpy as np
from PIL import Image, ImageDraw, ImageFont

try:
    from raceapp.vision.calibration import BACK_LENS_DEFAULT, MODEL3_SPECS
except Exception:
    BACK_LENS_DEFAULT = {
        "camera": "back",
        "projection": "equidistant",
        "image_size_px": [1448, 938],
        "center_px": [724.0, 469.0],
        "focal_length_px": 459.027379,
        "rectified_horizontal_fov_deg": 120.0,
    }
    MODEL3_SPECS = {
        "length_m": 4.720,
        "half_length_m": 2.360,
        "body_width_m": 1.849,
        "half_body_width_m": 0.9245,
        "mirror_width_m": 2.089,
        "half_mirror_width_m": 1.0445,
        "mirror_x_range_m": (0.45, 0.85),
    }


MPS_TO_MPH = 2.236936292
MPS_TO_KMH = 3.6
M_TO_FT = 3.280839895

VALID_LAYOUTS = ("three_views", "four_views", "front_hud", "compare_ab")
VALID_SIDE_MODES = ("auto", "repeaters", "pillars")
VALID_UNITS = ("imperial", "metric")
VALID_COMPARE_SYNCS = ("ghost", "distance")
VALID_QUALITIES = ("fast_720p", "high_1080p", "master")

_QUALITY_ALIASES: dict[str, str] = {
    "master": "master",
    "2.9k": "master",
    "native": "master",
    "high_1080p": "high_1080p",
    "1080p": "high_1080p",
    "fast_720p": "fast_720p",
    "720p": "fast_720p",
}

_QUALITY_SPECS: dict[str, dict[str, Any]] = {
    "master": {
        "default_fps": 36,
        "crf": 15,
        "preset": "medium",
        "sws_flags": "lanczos",
        "v360_interp": "cubic",
        "dims": {
            "three_views": (2896, 1628),
            "four_views": (2896, 1946),
            "front_hud": (2896, 1628),
            "compare_ab": (2896, 1628),
        },
        # Exact even panel heights matching Tesla HW4 native sensor rows (0 horizontal downscale!)
        "three_views_geom": {"front_h": 994, "div_h": 8, "side_h": 626},
        "four_views_geom": {"front_h": 814, "div_h": 8, "side_h": 534, "rear_h": 582},
        "compare_geom": {"header_h": 86, "cam_h": 1086, "deck_h": 456, "seam_w": 8},
    },
    "high_1080p": {
        "default_fps": 36,
        "crf": 17,
        "preset": "medium",
        "sws_flags": "lanczos",
        "v360_interp": "cubic",
        "dims": {
            "three_views": (1920, 1080),
            "four_views": (1920, 1290),
            "front_hud": (1920, 1080),
            "compare_ab": (1920, 1080),
        },
        "three_views_geom": {"front_h": 660, "div_h": 6, "side_h": 414},
        "four_views_geom": {"front_h": 540, "div_h": 6, "side_h": 354, "rear_h": 384},
        "compare_geom": {"header_h": 58, "cam_h": 720, "deck_h": 302, "seam_w": 6},
    },
    "fast_720p": {
        "default_fps": 30,
        "crf": 20,
        "preset": "veryfast",
        "sws_flags": "fast_bilinear",
        "v360_interp": "linear",
        "dims": {
            "three_views": (1280, 720),
            "four_views": (1280, 860),
            "front_hud": (1280, 720),
            "compare_ab": (1280, 720),
        },
        "three_views_geom": {"front_h": 440, "div_h": 4, "side_h": 276},
        "four_views_geom": {"front_h": 360, "div_h": 4, "side_h": 236, "rear_h": 256},
        "compare_geom": {"header_h": 38, "cam_h": 480, "deck_h": 202, "seam_w": 4},
    },
}

# Cross-platform font probe lists (zero hardcoded drive paths)
_BOLD_FONT_CANDIDATES = (
    "DejaVuSans-Bold.ttf",
    "arialbd.ttf",
    "Arial Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    "/System/Library/Fonts/SFNS.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "DejaVuSans.ttf",
    "arial.ttf",
)
_REG_FONT_CANDIDATES = (
    "DejaVuSans.ttf",
    "arial.ttf",
    "Arial.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/Library/Fonts/Arial.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "segoeui.ttf",
)

# Color palette (motorsport broadcast aesthetic matching Apex Hunter + approved 3-view look)
COL_CYAN = (98, 227, 237)
COL_CYAN_BRIGHT = (56, 189, 248)
COL_AMBER = (245, 158, 11)
COL_YELLOW = (255, 224, 115)
COL_PURPLE = (200, 122, 255)
COL_RED = (255, 65, 65)
COL_GREEN = (16, 185, 129)
COL_ORANGE = (251, 146, 60)
COL_CONE = (255, 145, 66)
COL_CONE_OUTLINE = (62, 26, 8)
COL_STROKE = (8, 17, 26, 235)
COL_MUTED = (180, 198, 208)
COL_WHITE = (255, 255, 255)


# ---------------------------------------------------------------------------
# Cross-platform FFmpeg, Font & Math Utilities
# ---------------------------------------------------------------------------

def _normalize_quality(quality: str) -> str:
    key = str(quality or "master").strip().lower()
    if key in _QUALITY_ALIASES:
        return _QUALITY_ALIASES[key]
    raise ValueError(f"Unsupported quality {quality!r}; expected one of {VALID_QUALITIES}")


def _sc(val: float, scale: float, minimum: int = 1) -> int:
    return max(minimum, int(round(val * scale)))


@lru_cache(maxsize=1)
def _get_ffmpeg_exe() -> str:
    """Resolve bundled imageio-ffmpeg executable first, with PATH fallback."""
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            return exe
    except Exception:
        pass
    found = shutil.which("ffmpeg")
    if found:
        return found
    raise RuntimeError(
        "FFmpeg executable not found. Install 'imageio-ffmpeg' or ensure 'ffmpeg' is on PATH."
    )


class _FontBook:
    """Cached cross-platform TrueType font loader with safe Pillow fallback."""

    def __init__(self) -> None:
        self._bold_path = self._find_font(_BOLD_FONT_CANDIDATES)
        self._reg_path = self._find_font(_REG_FONT_CANDIDATES) or self._bold_path
        self._cache: dict[tuple[str, int], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}

    @staticmethod
    def _find_font(candidates: tuple[str, ...]) -> str | None:
        for cand in candidates:
            try:
                ImageFont.truetype(cand, 16)
                return cand
            except Exception:
                continue
        return None

    def get(self, size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        sz = max(8, int(round(size)))
        key = ("b" if bold else "r", sz)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        path = self._bold_path if bold else self._reg_path
        font: ImageFont.FreeTypeFont | ImageFont.ImageFont
        if path is not None:
            try:
                font = ImageFont.truetype(path, sz)
                self._cache[key] = font
                return font
            except Exception:
                pass
        try:
            font = ImageFont.load_default(size=sz)
        except TypeError:
            font = ImageFont.load_default()
        self._cache[key] = font
        return font


def _slug_part(val: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(val).strip()).strip("_")
    return cleaned or "run"


def _to_float_array(seq: Any, length: int | None = None) -> np.ndarray:
    if not seq:
        return np.full(length or 0, np.nan, dtype=np.float64)
    arr = np.array([float(v) if v is not None else np.nan for v in seq], dtype=np.float64)
    if length is not None and len(arr) != length:
        out = np.full(length, np.nan, dtype=np.float64)
        n = min(length, len(arr))
        out[:n] = arr[:n]
        return out
    return arr


def _interp_angle_deg(a0: float, a1: float, frac: float) -> float:
    if not math.isfinite(a0):
        return a1 if math.isfinite(a1) else 0.0
    if not math.isfinite(a1):
        return a0
    diff = ((a1 - a0 + 540.0) % 360.0) - 180.0
    return (a0 + frac * diff) % 360.0


def _read_exact(pipe: Any, nbytes: int) -> bytes:
    """Read exactly nbytes from a binary pipe, handling partial reads cleanly."""
    if pipe is None:
        return b""
    chunks: list[bytes] = []
    remaining = nbytes
    while remaining > 0:
        chunk = pipe.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    if remaining != 0:
        return b""
    return chunks[0] if len(chunks) == 1 else b"".join(chunks)


def _alpha_blit(canvas: np.ndarray, overlay_rgba: Image.Image, x: int, y: int) -> None:
    """Fast vectorized integer alpha composite of a local RGBA Pillow ROI onto an RGB NumPy canvas."""
    arr = np.asarray(overlay_rgba, dtype=np.uint8)
    oh, ow = arr.shape[:2]
    ch, cw = canvas.shape[:2]
    x0 = max(0, int(x))
    y0 = max(0, int(y))
    x1 = min(cw, int(x) + ow)
    y1 = min(ch, int(y) + oh)
    if x0 >= x1 or y0 >= y1:
        return
    sub = arr[y0 - int(y) : y1 - int(y), x0 - int(x) : x1 - int(x)]
    alpha = sub[:, :, 3:4].astype(np.uint16)
    dst = canvas[y0:y1, x0:x1]
    inv = 255 - alpha
    dst[:] = ((sub[:, :, :3].astype(np.uint16) * alpha + dst.astype(np.uint16) * inv + 127) // 255).astype(
        np.uint8
    )


def _draw_text(
    draw: ImageDraw.ImageDraw,
    xy: tuple[float, float],
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    fill: Any = COL_WHITE,
    anchor: str = "mm",
    stroke_width: int = 2,
    stroke_fill: Any = COL_STROKE,
) -> None:
    draw.text(
        xy,
        text,
        font=font,
        fill=fill,
        anchor=anchor,
        stroke_width=stroke_width,
        stroke_fill=stroke_fill,
    )


def _fmt_speed(speed_mps: float, units: str) -> tuple[str, str]:
    v = max(0.0, float(speed_mps)) if math.isfinite(speed_mps) else 0.0
    if units == "metric":
        return f"{v * MPS_TO_KMH:.0f}", "KM/H"
    return f"{v * MPS_TO_MPH:.0f}", "MPH"


def _fmt_dist_short(dist_m: float, units: str) -> str:
    if not math.isfinite(dist_m):
        return "--"
    if units == "metric":
        return f"{dist_m:.1f} m"
    return f"{dist_m * M_TO_FT:.1f} ft"


def _fmt_room(dist_m: float | None, units: str) -> str:
    if dist_m is None or not math.isfinite(dist_m):
        return "--"
    if units == "metric":
        return f"{dist_m:.2f}m"
    return f"{dist_m * M_TO_FT:.1f}ft"


def _make_placeholder_frame(w: int, h: int, label: str, fonts: _FontBook, ui_scale: float) -> np.ndarray:
    img = Image.new("RGB", (w, h), (12, 18, 28))
    d = ImageDraw.Draw(img)
    bw = _sc(2, ui_scale)
    d.rectangle((bw, bw, w - bw - 1, h - bw - 1), outline=(45, 62, 82), width=bw)
    _draw_text(d, (w / 2, h / 2), label, fonts.get(_sc(18, ui_scale), bold=True), fill=(130, 152, 174), stroke_width=0)
    return np.asarray(img, dtype=np.uint8).copy()


# ---------------------------------------------------------------------------
# Run Telemetry & Course Data Model
# ---------------------------------------------------------------------------

def _gaussian_time_kernel_avg(
    t_s: np.ndarray,
    values: np.ndarray,
    sigma_s: float = 0.085,
    half_width_s: float = 0.25,
    max_gap_s: float = 0.15,
) -> np.ndarray:
    """Zero-phase gap-aware Gaussian kernel average over |dt| <= half_width_s.

    Weights neighbors by w(dt) = exp(-0.5 * (dt / sigma_s)^2) normalized per continuous
    block (strictly isolated across recording gaps dt > max_gap_s and non-finite values),
    giving C-infinity smooth kernel averaging with zero phase lag and zero boxcar edge steps.
    """
    n = len(values)
    out = values.astype(np.float64, copy=True)
    if n < 2 or len(t_s) != n or sigma_s <= 1e-4 or half_width_s <= 1e-4:
        return out

    finite = np.isfinite(t_s) & np.isfinite(values)
    if not np.any(finite):
        return out

    inv_2sig2 = 0.5 / (float(sigma_s) * float(sigma_s))
    hw = float(half_width_s) + 1e-6
    dt = np.diff(t_s)
    breaks = np.flatnonzero((~finite[:-1]) | (~finite[1:]) | (dt <= 0.0) | (dt > max_gap_s)) + 1
    for blk in np.split(np.arange(n, dtype=np.int64), breaks):
        m = len(blk)
        if m < 2 or not finite[blk[0]]:
            continue
        tb = t_s[blk]
        vb = values[blk]
        med_dt = float(np.median(np.diff(tb)))
        max_k = min(m - 1, max(8, int(math.ceil(hw / max(med_dt, 1e-3))) + 3))
        num = vb.copy()
        den = np.ones(m, dtype=np.float64)
        for k in range(1, max_k + 1):
            dt_k = tb[k:] - tb[:-k]
            mask = dt_k <= hw
            if not np.any(mask):
                break
            w = np.where(mask, np.exp(-(dt_k * dt_k) * inv_2sig2), 0.0)
            num[:-k] += w * vb[k:]
            den[:-k] += w
            num[k:] += w * vb[:-k]
            den[k:] += w
        out[blk] = num / np.maximum(den, 1e-12)
    return out


class _RunTrack:
    """Fast interpolated telemetry and distance lookup for one processed Apex Hunter run."""

    def __init__(self, doc: dict[str, Any], *, prefiltered_g_window_s: float = 0.0) -> None:
        self.doc = doc
        self.run_id = str(doc.get("id") or doc.get("run_id") or "")
        self.label = str(doc.get("label") or self.run_id)
        self.summary = doc.get("summary") or {}
        self.clips = sorted(
            (doc.get("cameras") or {}).get("clips") or [],
            key=lambda c: float(c.get("start_run_t", 0.0)),
        )

        # Distance-indexed arrays (1.0 m course grid)
        self.grid_m = _to_float_array(doc.get("distance_grid_m"))
        n_d = len(self.grid_m)
        ds = doc.get("dist_series") or {}
        self.ds_t = _to_float_array(ds.get("t"), n_d)
        self.ds_x = _to_float_array(ds.get("x"), n_d)
        self.ds_y = _to_float_array(ds.get("y"), n_d)
        self.ds_heading = _to_float_array(ds.get("heading_deg"), n_d)
        self.ds_speed_mps = _to_float_array(ds.get("speed_mps"), n_d)
        self.ds_lat_g = _to_float_array(ds.get("lat_g"), n_d)
        self.ds_lon_g = _to_float_array(ds.get("lon_g"), n_d)
        self.ds_throttle = _to_float_array(ds.get("throttle_pct"), n_d)
        self.ds_brake = _to_float_array(ds.get("brake"), n_d)
        self.ds_brake_state = list(ds.get("brake_state") or [])
        self.ds_steer = _to_float_array(ds.get("steer_deg"), n_d)
        self.ds_cum_delta_best = _to_float_array(ds.get("cum_delta_best_s"), n_d)
        self.ds_clr_left = _to_float_array(ds.get("clearance_left_m"), n_d)
        self.ds_clr_right = _to_float_array(ds.get("clearance_right_m"), n_d)
        self.ds_clr_min = _to_float_array(ds.get("clearance_min_m"), n_d)

        valid_d = np.flatnonzero(np.isfinite(self.ds_t))
        self.valid_d_idx = valid_d
        self.valid_d_s = self.grid_m[valid_d] if len(valid_d) else np.empty(0, dtype=np.float64)
        self.valid_d_t = self.ds_t[valid_d] if len(valid_d) else np.empty(0, dtype=np.float64)
        self.d_min = float(self.valid_d_s[0]) if len(self.valid_d_s) else 0.0
        self.d_max = float(self.valid_d_s[-1]) if len(self.valid_d_s) else 0.0
        self.t_lap_start = float(self.valid_d_t[0]) if len(self.valid_d_t) else 0.0
        self.t_lap_end = float(self.valid_d_t[-1]) if len(self.valid_d_t) else 0.0

        # Time-indexed arrays (native ~36 Hz)
        ts = doc.get("time_series") or {}
        self.ts_t = _to_float_array(ts.get("t"))
        n_t = len(self.ts_t)
        if n_t > 0:
            self.ts_s = _to_float_array(ts.get("s_m"), n_t)
            self.ts_x = _to_float_array(ts.get("x"), n_t)
            self.ts_y = _to_float_array(ts.get("y"), n_t)
            self.ts_heading = _to_float_array(ts.get("heading_deg"), n_t)
            self.ts_speed_mps = _to_float_array(ts.get("speed_mps"), n_t)
            self.ts_lat_g = _to_float_array(ts.get("lat_g"), n_t)
            self.ts_lon_g = _to_float_array(ts.get("lon_g"), n_t)
            self.ts_throttle = _to_float_array(ts.get("throttle_pct"), n_t)
            self.ts_brake = _to_float_array(ts.get("brake"), n_t)
            self.ts_steer = _to_float_array(ts.get("steer_deg"), n_t)
            if not len(self.valid_d_t):
                self.t_lap_start = float(self.ts_t[0])
                self.t_lap_end = float(self.ts_t[-1])
        else:
            self.ts_t = self.valid_d_t.copy()
            self.ts_s = self.valid_d_s.copy()
            self.ts_x = self.ds_x[valid_d] if len(valid_d) else np.empty(0)
            self.ts_y = self.ds_y[valid_d] if len(valid_d) else np.empty(0)
            self.ts_heading = self.ds_heading[valid_d] if len(valid_d) else np.empty(0)
            self.ts_speed_mps = self.ds_speed_mps[valid_d] if len(valid_d) else np.empty(0)
            self.ts_lat_g = self.ds_lat_g[valid_d] if len(valid_d) else np.empty(0)
            self.ts_lon_g = self.ds_lon_g[valid_d] if len(valid_d) else np.empty(0)
            self.ts_throttle = self.ds_throttle[valid_d] if len(valid_d) else np.empty(0)
            self.ts_brake = self.ds_brake[valid_d] if len(valid_d) else np.empty(0)
            self.ts_steer = self.ds_steer[valid_d] if len(valid_d) else np.empty(0)

        self.telemetry_time_s = float(
            self.summary.get("telemetry_time_s") or max(0.0, self.t_lap_end - self.t_lap_start)
        )

        # Broadcast G-meter Gaussian kernel smoothing (gap-aware, zero phase lag, full framerate):
        # - Raw/unfiltered bundle: Gaussian sigma = 0.085 s over +/-0.25 s window
        # - Pre-filtered bundle (g_filter_window_s >= 0.20 s): gentle polishing Gaussian sigma = 0.055 s
        pf_w = max(0.0, float(prefiltered_g_window_s))
        g_sigma = 0.055 if pf_w >= 0.20 else 0.085
        self.ts_lat_g_smooth = _gaussian_time_kernel_avg(self.ts_t, self.ts_lat_g, sigma_s=g_sigma, half_width_s=0.25)
        self.ts_lon_g_smooth = _gaussian_time_kernel_avg(self.ts_t, self.ts_lon_g, sigma_s=g_sigma, half_width_s=0.25)

    def time_at_dist(self, s_m: float) -> float | None:
        if len(self.valid_d_s) == 0:
            return None
        if s_m < self.valid_d_s[0] - 0.5 or s_m > self.valid_d_s[-1] + 0.5:
            return None
        return float(np.interp(s_m, self.valid_d_s, self.valid_d_t))

    def dist_at_time(self, t_s: float) -> float:
        if len(self.valid_d_t) >= 2:
            if t_s <= self.valid_d_t[0]:
                return float(self.valid_d_s[0])
            if t_s >= self.valid_d_t[-1]:
                return float(self.valid_d_s[-1])
            return float(np.interp(t_s, self.valid_d_t, self.valid_d_s))
        if len(self.ts_t) >= 2:
            val = float(np.interp(t_s, self.ts_t, self.ts_s))
            return val if math.isfinite(val) else 0.0
        return 0.0

    def _dist_lookup(self, s_m: float) -> dict[str, Any]:
        if len(self.grid_m) == 0:
            return {
                "brake_state": None,
                "clearance_left_m": None,
                "clearance_right_m": None,
                "clearance_min_m": None,
                "cum_delta_best_s": None,
            }
        idx = int(np.clip(np.searchsorted(self.grid_m, s_m), 0, len(self.grid_m) - 1))
        if idx > 0 and abs(self.grid_m[idx - 1] - s_m) < abs(self.grid_m[idx] - s_m):
            idx -= 1
        cl = float(self.ds_clr_left[idx])
        cr = float(self.ds_clr_right[idx])
        cm = float(self.ds_clr_min[idx])
        cdb = float(self.ds_cum_delta_best[idx])
        bs = self.ds_brake_state[idx] if idx < len(self.ds_brake_state) else None
        return {
            "brake_state": bs,
            "clearance_left_m": cl if math.isfinite(cl) else None,
            "clearance_right_m": cr if math.isfinite(cr) else None,
            "clearance_min_m": cm if math.isfinite(cm) else None,
            "cum_delta_best_s": cdb if math.isfinite(cdb) else None,
        }

    def _interp_at(self, t_s: float) -> tuple[int, int, float]:
        n = len(self.ts_t)
        if t_s <= self.ts_t[0]:
            return 0, 0, 0.0
        if t_s >= self.ts_t[-1]:
            return n - 1, n - 1, 0.0
        hi = int(np.searchsorted(self.ts_t, t_s, side="right"))
        i0 = max(0, hi - 1)
        i1 = min(n - 1, hi)
        dt = self.ts_t[i1] - self.ts_t[i0]
        f = float(np.clip((t_s - self.ts_t[i0]) / dt, 0.0, 1.0)) if 1e-6 < dt < 0.30 else 0.0
        return i0, i1, f

    @staticmethod
    def _lerp_pair(arr: np.ndarray, i0: int, i1: int, f: float, default: float = 0.0) -> float:
        a, b = float(arr[i0]), float(arr[i1])
        if not math.isfinite(a) and not math.isfinite(b):
            return default
        if not math.isfinite(a):
            return b
        if not math.isfinite(b):
            return a
        return a + f * (b - a)

    def sample_at_time(self, t_s: float) -> dict[str, Any]:
        """Interpolate full telemetry snapshot at run-relative time t_s.

        Uses Gaussian kernel-smoothed G (zero phase lag, full video frame rate) for both
        the G-circle dot and responsive per-frame numeric X.XX G / LAT / LON readouts.
        """
        n = len(self.ts_t)
        if n == 0:
            return {
                "t": t_s,
                "s_m": 0.0,
                "x": 0.0,
                "y": 0.0,
                "heading_deg": 0.0,
                "speed_mps": 0.0,
                "lat_g": 0.0,
                "lon_g": 0.0,
                "total_g": 0.0,
                "disp_lat_g": 0.0,
                "disp_lon_g": 0.0,
                "disp_total_g": 0.0,
                "throttle_pct": 0.0,
                "brake": 0,
                "brake_state": None,
                "steer_deg": 0.0,
                "clearance_left_m": None,
                "clearance_right_m": None,
                "clearance_min_m": None,
                "cum_delta_best_s": None,
            }

        i0, i1, f = self._interp_at(t_s)
        s_m = self._lerp_pair(self.ts_s, i0, i1, f, self.dist_at_time(t_s))
        x = self._lerp_pair(self.ts_x, i0, i1, f, 0.0)
        y = self._lerp_pair(self.ts_y, i0, i1, f, 0.0)
        heading = _interp_angle_deg(float(self.ts_heading[i0]), float(self.ts_heading[i1]), f)
        speed_mps = max(0.0, self._lerp_pair(self.ts_speed_mps, i0, i1, f, 0.0))
        lat_g = self._lerp_pair(self.ts_lat_g_smooth, i0, i1, f, 0.0)
        lon_g = self._lerp_pair(self.ts_lon_g_smooth, i0, i1, f, 0.0)
        throttle = float(np.clip(self._lerp_pair(self.ts_throttle, i0, i1, f, 0.0), 0.0, 100.0))
        steer = self._lerp_pair(self.ts_steer, i0, i1, f, 0.0)
        inear = i0 if f < 0.5 else i1
        brake_raw = float(self.ts_brake[inear]) if math.isfinite(self.ts_brake[inear]) else 0.0
        brake = 1 if brake_raw >= 0.5 else 0

        # Physically consistent planar G magnitude: always >= max(|lat_g|, |lon_g|), updated every frame
        total_g = math.hypot(lat_g, lon_g)

        dl = self._dist_lookup(s_m)
        if t_s < self.t_lap_start - 0.05 or t_s > self.t_lap_end + 0.05:
            dl["brake_state"] = None

        return {
            "t": t_s,
            "s_m": s_m,
            "x": x,
            "y": y,
            "heading_deg": heading,
            "speed_mps": speed_mps,
            "lat_g": lat_g,
            "lon_g": lon_g,
            "total_g": total_g,
            "disp_lat_g": lat_g,
            "disp_lon_g": lon_g,
            "disp_total_g": total_g,
            "throttle_pct": throttle,
            "brake": brake,
            "brake_state": dl["brake_state"],
            "steer_deg": steer,
            "clearance_left_m": dl["clearance_left_m"],
            "clearance_right_m": dl["clearance_right_m"],
            "clearance_min_m": dl["clearance_min_m"],
            "cum_delta_best_s": dl["cum_delta_best_s"],
        }

    def g_trail_at_time(self, t_s: float, window_s: float = 0.8) -> list[tuple[float, float, float]]:
        """Return [(lat_g, lon_g, age_frac_0_to_1), ...] over trailing window_s from 0.25 s smoothed G."""
        if len(self.ts_t) == 0:
            return []
        lo = int(np.searchsorted(self.ts_t, t_s - window_s, side="left"))
        hi = int(np.searchsorted(self.ts_t, t_s, side="right"))
        if hi <= lo:
            return []
        out: list[tuple[float, float, float]] = []
        for idx in range(lo, hi):
            lg = float(self.ts_lat_g_smooth[idx])
            ag = float(self.ts_lon_g_smooth[idx])
            if not (math.isfinite(lg) and math.isfinite(ag)):
                continue
            age = max(0.0, min(1.0, (t_s - float(self.ts_t[idx])) / max(1e-6, window_s)))
            out.append((lg, ag, age))
        return out


def _find_first_common_dist(run_a: _RunTrack, run_b: _RunTrack) -> float | None:
    if len(run_a.grid_m) == 0 or len(run_b.grid_m) == 0:
        return None
    n = min(len(run_a.ds_t), len(run_b.ds_t), len(run_a.grid_m))
    for i in range(n):
        if math.isfinite(run_a.ds_t[i]) and math.isfinite(run_b.ds_t[i]):
            return float(run_a.grid_m[i])
    return None


def _delta_at_dist(run_a: _RunTrack, run_b: _RunTrack, s_m: float, anchor_m: float) -> float | None:
    ta = run_a.time_at_dist(s_m)
    tb = run_b.time_at_dist(s_m)
    ta0 = run_a.time_at_dist(anchor_m)
    tb0 = run_b.time_at_dist(anchor_m)
    if ta is None or tb is None or ta0 is None or tb0 is None:
        return None
    return (ta - ta0) - (tb - tb0)


# ---------------------------------------------------------------------------
# Camera Geometry, Rear Lens Rectification & Multi-Clip Streaming Decoder
# ---------------------------------------------------------------------------

def _load_rear_lens(event_dir: Path) -> dict[str, Any]:
    cfg_path = event_dir / "configs" / "rear-lens.json"
    if cfg_path.is_file():
        try:
            lens = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
            w, h = lens.get("image_size_px", [0, 0])
            f = float(lens.get("focal_length_px", 0.0))
            hfov = float(lens.get("rectified_horizontal_fov_deg", 120.0))
            if (
                lens.get("projection") == "equidistant"
                and w > 0
                and h > 0
                and f > 0
                and 40.0 <= hfov <= 160.0
            ):
                return lens
        except Exception:
            pass
    return dict(BACK_LENS_DEFAULT)


def _rear_rectify_filter(lens: dict[str, Any], out_w: int, out_h: int, interp: str = "cubic") -> str:
    """Scale-invariant FFmpeg v360 equidistant fisheye -> rectilinear mirror projection."""
    w, h = lens["image_size_px"]
    f = float(lens["focal_length_px"])
    ih_fov = math.degrees(float(w) / f)
    iv_fov = math.degrees(float(h) / f)
    hfov = 134.0
    vfov = math.degrees(2.0 * math.atan((float(out_h) / float(out_w)) * math.tan(math.radians(hfov / 2.0))))
    return (
        f"v360=input=fisheye:output=flat:ih_fov={ih_fov:.6f}:iv_fov={iv_fov:.6f}:"
        f"h_fov={hfov:.3f}:v_fov={vfov:.6f}:pitch=12:w={out_w}:h={out_h}:interp={interp},setsar=1"
    )


def _camera_filter(
    camera: str,
    out_w: int,
    out_h: int,
    *,
    top_crop: float = 0.0,
    bottom_crop: float = 0.0,
    mirror: bool = False,
    rear_lens: dict[str, Any] | None = None,
    sws_flags: str = "lanczos",
    v360_interp: str = "cubic",
) -> str:
    """Build exact aspect-preserving crop-before-scale(+hflip/+v360) FFmpeg video filter.

    When input dimensions match the cropped native HW4 sensor window (e.g. master 2896x994 front
    and 1448x626 side cams), `crop` emits exact out_w x out_h and `scale` passes through 1:1 with
    zero horizontal or vertical resampling; otherwise uses crisp `sws_flags` (lanczos / fast_bilinear).
    """
    if camera == "back" and rear_lens is not None:
        return _rear_rectify_filter(rear_lens, out_w, out_h, interp=v360_interp)

    keep_frac = max(0.20, 1.0 - top_crop - bottom_crop)
    ar_base = (float(out_w) / float(out_h)) * keep_frac
    # Use integer-rounded crop width/height so native 1:1 sensor crops hit exact out_w x out_h
    cw_expr = f"trunc(min(iw\\,ih*{ar_base:.6f}))"
    ch_base_expr = f"({cw_expr}/{ar_base:.6f})"
    ch_expr = f"trunc({ch_base_expr}*{keep_frac:.6f}+0.5)"
    cx_expr = f"trunc((iw-{cw_expr})/2)"
    cy_expr = f"trunc((ih-{ch_base_expr})/2+{ch_base_expr}*{top_crop:.6f})"
    parts = [
        f"crop=w={cw_expr}:h={ch_expr}:x={cx_expr}:y={cy_expr}",
        f"scale={out_w}:{out_h}:flags={sws_flags}",
    ]
    if mirror:
        parts.append("hflip")
    parts.append("setsar=1")
    return ",".join(parts)


def _resolve_side_cameras(
    event_dir: Path,
    clips: list[dict[str, Any]],
    mode: str,
) -> tuple[str, str, bool]:
    """Return (left_cam_name, right_cam_name, mirror_horizontal)."""
    def _has_pair(left_cam: str, right_cam: str) -> bool:
        for c in clips:
            files = c.get("files") or {}
            lp = files.get(left_cam)
            rp = files.get(right_cam)
            if (lp and (event_dir / lp).is_file()) or (rp and (event_dir / rp).is_file()):
                return True
        return False

    if mode == "repeaters":
        return "left_repeater", "right_repeater", True
    if mode == "pillars":
        return "left_pillar", "right_pillar", False
    if _has_pair("left_repeater", "right_repeater"):
        return "left_repeater", "right_repeater", True
    if _has_pair("left_pillar", "right_pillar"):
        return "left_pillar", "right_pillar", False
    return "left_repeater", "right_repeater", True


@dataclass
class _ClipSeg:
    index: int
    path: Path | None
    start_run_t: float
    end_run_t: float
    pts_start: float
    pts_end: float
    cam_offset: float
    clip_duration_s: float | None


class _CameraClipReader:
    """Multi-clip streaming FFmpeg rawvideo pipe reader with strict cross-camera sync."""

    def __init__(
        self,
        event_dir: Path,
        clips: list[dict[str, Any]],
        camera: str,
        panel_size: tuple[int, int],
        vf_geom: str,
        decode_fps: int,
        run_times: np.ndarray,
        clip_durations: dict[str, float],
        fonts: _FontBook,
        ui_scale: float,
        sws_flags: str = "lanczos",
        label_if_missing: str | None = None,
    ) -> None:
        self.event_dir = event_dir
        self.camera = camera
        self.w, self.h = panel_size
        self.frame_bytes = self.w * self.h * 3
        self.vf_geom = vf_geom
        self.decode_fps = int(decode_fps)
        self.sws_flags = sws_flags
        self.ff = _get_ffmpeg_exe()
        self.placeholder = _make_placeholder_frame(
            self.w,
            self.h,
            label_if_missing or f"{camera.replace('_', ' ').upper()} UNAVAILABLE",
            fonts,
            ui_scale,
        )

        self.segs: list[_ClipSeg] = []
        for idx, c in enumerate(clips):
            files = c.get("files") or {}
            rel = files.get(camera) or (c.get("relpath") if camera == "front" else None)
            path: Path | None = None
            dur_s: float | None = None
            if rel:
                cand = (event_dir / rel).resolve()
                if cand.is_file():
                    path = cand
                dur_s = clip_durations.get(str(rel).replace("\\", "/"))
            offsets = c.get("cam_offsets_s") or {}
            self.segs.append(
                _ClipSeg(
                    index=idx,
                    path=path,
                    start_run_t=float(c.get("start_run_t", 0.0)),
                    end_run_t=float(c.get("end_run_t", 0.0)),
                    pts_start=float(c.get("clip_pts_start", 0.0)),
                    pts_end=float(c.get("clip_pts_end", 0.0)),
                    cam_offset=float(offsets.get(camera, 0.0)),
                    clip_duration_s=dur_s,
                )
            )

        self._seg_bounds: dict[int, tuple[float, float]] = {}
        if self.segs and len(run_times) > 0:
            for t_val in run_times:
                seg_i = self._locate_seg_idx(float(t_val))
                if seg_i is None:
                    continue
                seg = self.segs[seg_i]
                t_cam = seg.pts_start + (float(t_val) - seg.start_run_t) + seg.cam_offset
                lo, hi = self._seg_bounds.get(seg_i, (t_cam, t_cam))
                self._seg_bounds[seg_i] = (min(lo, t_cam), max(hi, t_cam))

        self._active_seg_idx: int | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._err_thread: threading.Thread | None = None
        self._err_chunks: list[bytes] = []
        self._pipe_start_pts: float = 0.0
        self._pipe_frame_idx: int = -1
        self._pipe_eof: bool = False
        self._last_frame: np.ndarray | None = None

    def _locate_seg_idx(self, run_t: float) -> int | None:
        if not self.segs:
            return None
        if len(self.segs) == 1:
            return 0
        if run_t <= self.segs[0].end_run_t + 1e-4:
            return 0
        if run_t >= self.segs[-1].start_run_t - 1e-4:
            return len(self.segs) - 1
        for i, seg in enumerate(self.segs):
            if seg.start_run_t - 1e-4 <= run_t <= seg.end_run_t + 1e-4:
                return i
        return None

    def _close_proc(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                if proc.stdout is not None:
                    proc.stdout.close()
            except Exception:
                pass
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2.0)
            except Exception:
                pass
        if self._err_thread is not None:
            self._err_thread.join(timeout=1.5)
            self._err_thread = None

    def _open_seg(self, seg_idx: int) -> None:
        self._close_proc()
        self._active_seg_idx = seg_idx
        self._pipe_frame_idx = -1
        self._pipe_eof = False
        seg = self.segs[seg_idx]
        if seg.path is None or not seg.path.is_file():
            self._pipe_eof = True
            return

        lo_cam, hi_cam = self._seg_bounds.get(seg_idx, (seg.pts_start + seg.cam_offset, seg.pts_end + seg.cam_offset))
        decode_start = max(0.0, lo_cam)
        decode_end = max(decode_start + 0.05, hi_cam)
        if seg.clip_duration_s is not None:
            decode_start = min(decode_start, max(0.0, seg.clip_duration_s - 0.1))
            decode_end = min(decode_end, seg.clip_duration_s + 0.2)
        decode_frames = max(2, int(math.ceil((decode_end - decode_start) * self.decode_fps)) + 4)

        vf_full = f"{self.vf_geom},fps={self.decode_fps}:round=near"
        cmd = [
            self.ff,
            "-hide_banner",
            "-loglevel",
            "error",
            "-threads",
            "3",
            "-ss",
            f"{decode_start:.4f}",
            "-i",
            str(seg.path),
            "-an",
            "-sn",
            "-sws_flags",
            self.sws_flags,
            "-vf",
            vf_full,
            "-frames:v",
            str(decode_frames),
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "pipe:1",
        ]
        self._err_chunks = []
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self._proc = proc
        self._pipe_start_pts = decode_start

        def _drain(stderr_pipe: Any, sink: list[bytes]) -> None:
            try:
                while True:
                    data = stderr_pipe.read(4096)
                    if not data:
                        break
                    sink.append(data)
            except Exception:
                pass

        self._err_thread = threading.Thread(target=_drain, args=(proc.stderr, self._err_chunks), daemon=True)
        self._err_thread.start()

    def read_at(self, run_t: float) -> np.ndarray:
        seg_idx = self._locate_seg_idx(run_t)
        if seg_idx is None:
            return self._last_frame if self._last_frame is not None else self.placeholder

        if seg_idx != self._active_seg_idx:
            self._open_seg(seg_idx)

        seg = self.segs[seg_idx]
        if self._proc is None or self._pipe_eof:
            return self._last_frame if self._last_frame is not None else self.placeholder

        t_cam = seg.pts_start + (run_t - seg.start_run_t) + seg.cam_offset
        want_idx = max(0, int(round((t_cam - self._pipe_start_pts) * self.decode_fps)))

        while self._pipe_frame_idx < want_idx and not self._pipe_eof:
            raw = _read_exact(self._proc.stdout, self.frame_bytes)
            if len(raw) != self.frame_bytes:
                self._pipe_eof = True
                break
            self._last_frame = np.frombuffer(raw, dtype=np.uint8).reshape((self.h, self.w, 3))
            self._pipe_frame_idx += 1

        return self._last_frame if self._last_frame is not None else self.placeholder

    def close(self) -> None:
        self._close_proc()


# ---------------------------------------------------------------------------
# Hi-DPI Pre-rendered Course Map + Zoom Tracking Map + Motorsport HUD Primitives
# ---------------------------------------------------------------------------

def _draw_cone_tri(draw: ImageDraw.ImageDraw, u: float, v: float, r: float, fill: Any = COL_CONE) -> None:
    draw.polygon(
        [(u, v - r * 1.15), (u - r, v + r * 0.9), (u + r, v + r * 0.9)],
        fill=fill,
        outline=COL_CONE_OUTLINE,
    )


def _draw_car_arrow(
    draw: ImageDraw.ImageDraw,
    x: float,
    y: float,
    heading_deg: float,
    scale: float = 1.0,
    fill: Any = COL_YELLOW,
    outline: Any = (7, 18, 27),
    outline_w: int = 2,
) -> None:
    rad = math.radians(heading_deg % 360.0)
    fwd = (math.sin(rad), -math.cos(rad))
    rgt = (math.cos(rad), math.sin(rad))
    pts = [
        (x + scale * (14.5 * fwd[0]), y + scale * (14.5 * fwd[1])),
        (x + scale * (-8.5 * fwd[0] + 6.8 * rgt[0]), y + scale * (-8.5 * fwd[1] + 6.8 * rgt[1])),
        (x + scale * (-4.5 * fwd[0]), y + scale * (-4.5 * fwd[1])),
        (x + scale * (-8.5 * fwd[0] - 6.8 * rgt[0]), y + scale * (-8.5 * fwd[1] - 6.8 * rgt[1])),
    ]
    draw.polygon(pts, fill=fill, outline=outline, width=max(1, outline_w))


def _draw_model3_footprint(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    heading_deg: float,
    px_per_m: float,
    ui_scale: float = 1.0,
    fill: tuple[int, int, int, int] = (56, 189, 248, 175),
    outline: tuple[int, int, int, int] = (232, 248, 255, 245),
) -> None:
    """Draw true-scale 2024 Tesla Model 3 Highland silhouette oriented to heading_deg."""
    hl = float(MODEL3_SPECS.get("half_length_m", 2.360))
    hw = float(MODEL3_SPECS.get("half_body_width_m", 0.9245))
    hmw = float(MODEL3_SPECS.get("half_mirror_width_m", 1.0445))
    mx0, mx1 = MODEL3_SPECS.get("mirror_x_range_m", (0.45, 0.85))
    rad = math.radians(heading_deg % 360.0)
    fwd = (math.sin(rad), -math.cos(rad))
    rgt = (math.cos(rad), math.sin(rad))

    def _pt(xb: float, yb: float) -> tuple[float, float]:
        return (
            cx + (xb * fwd[0] + yb * rgt[0]) * px_per_m,
            cy + (xb * fwd[1] + yb * rgt[1]) * px_per_m,
        )

    body = [
        _pt(hl, -hw * 0.62),
        _pt(hl, hw * 0.62),
        _pt(hl * 0.78, hw),
        _pt(-hl * 0.82, hw),
        _pt(-hl, hw * 0.74),
        _pt(-hl, -hw * 0.74),
        _pt(-hl * 0.82, -hw),
        _pt(hl * 0.78, -hw),
    ]
    draw.polygon(body, fill=fill, outline=outline, width=_sc(1.3, ui_scale))

    mx_mid = 0.5 * (mx0 + mx1)
    mw = _sc(2.0, ui_scale)
    for sign in (-1.0, 1.0):
        draw.line([_pt(mx_mid, sign * hw), _pt(mx_mid, sign * hmw)], fill=outline, width=mw)

    windshield = [_pt(hl * 0.36, -hw * 0.72), _pt(hl * 0.36, hw * 0.72), _pt(-hl * 0.02, hw * 0.76), _pt(-hl * 0.02, -hw * 0.76)]
    draw.polygon(windshield, fill=(10, 22, 34, 195))
    nose_chev = [_pt(hl * 0.94, 0.0), _pt(hl * 0.52, hw * 0.45), _pt(hl * 0.52, -hw * 0.45)]
    draw.polygon(nose_chev, fill=(255, 224, 115, 245))


class _FullCourseMapRenderer:
    """Hi-DPI transparent full-course + mapped-cones overlay with pre-rendered static base."""

    def __init__(
        self,
        bundle: dict[str, Any],
        fonts: _FontBook,
        units: str,
        ui_scale: float = 1.0,
        max_w_720: int = 340,
        max_h_720: int = 148,
        show_footer: bool = True,
        show_grid: bool = True,
        show_segment_pill: bool = True,
        bg_fill: tuple[int, int, int, int] | None = None,
    ) -> None:
        self.fonts = fonts
        self.units = units
        self.s = float(ui_scale)
        self.show_footer = show_footer
        self.show_segment_pill = show_segment_pill
        self.segments = bundle.get("segments") or []

        course = bundle.get("course") or {}
        cl_raw = course.get("centerline_xy") or []
        self.cl_xy = np.array(cl_raw, dtype=np.float64) if cl_raw else np.empty((0, 2), dtype=np.float64)
        self.cl_s = _to_float_array(course.get("s_m"), len(self.cl_xy))
        cones_raw = bundle.get("cones") or []
        self.cones_xy = (
            np.array([[float(c["x"]), float(c["y"])] for c in cones_raw if "x" in c and "y" in c], dtype=np.float64)
            if cones_raw
            else np.empty((0, 2), dtype=np.float64)
        )

        pts_list = []
        if len(self.cl_xy):
            pts_list.append(self.cl_xy)
        if len(self.cones_xy):
            pts_list.append(self.cones_xy)
        if not pts_list:
            self.valid = False
            self.patch_w = 1
            self.patch_h = 1
            self.base = Image.new("RGBA", (1, 1), (0, 0, 0, 0))
            return

        self.valid = True
        all_pts = np.vstack(pts_list)
        lo = np.min(all_pts, axis=0)
        hi = np.max(all_pts, axis=0)
        span_x = max(10.0, float(hi[0] - lo[0]))
        span_y = max(10.0, float(hi[1] - lo[1]))

        max_w = _sc(max_w_720, self.s)
        max_h = _sc(max_h_720, self.s)
        pad = _sc(10, self.s)
        avail_w = max(60, max_w - 2 * pad)
        avail_h = max(48, max_h - 2 * pad)
        self.scale = min(avail_w / span_x, avail_h / span_y)
        self.mid = 0.5 * (lo + hi)

        map_w = int(math.ceil(span_x * self.scale)) + 2 * pad
        map_h = int(math.ceil(span_y * self.scale)) + 2 * pad
        self.map_w = max(_sc(140, self.s), map_w)
        self.map_h = max(_sc(72, self.s), map_h)
        self.cx = self.map_w * 0.5
        self.cy = self.map_h * 0.5

        footer_h = _sc(46, self.s) if show_footer else 0
        self.patch_w = max(self.map_w, _sc(344, self.s) if show_segment_pill else self.map_w)
        self.patch_h = self.map_h + footer_h

        self.base = Image.new("RGBA", (self.patch_w, self.patch_h), (0, 0, 0, 0))
        d = ImageDraw.Draw(self.base)
        grid_w = max(1, int(round(self.s * 0.75)))
        line_w = _sc(3.0, self.s)

        if bg_fill is not None:
            d.rounded_rectangle(
                (0, 0, self.patch_w - 1, self.patch_h - 1),
                radius=_sc(8, self.s),
                fill=bg_fill,
                outline=(60, 82, 106, 130),
                width=max(1, int(round(self.s))),
            )

        if show_grid:
            grid_step = 50.0
            e0 = math.ceil(lo[0] / grid_step) * grid_step
            for east in np.arange(e0, hi[0] + 1e-6, grid_step):
                gx = self.cx + (float(east) - self.mid[0]) * self.scale
                if 2 <= gx <= self.map_w - 2:
                    d.line((gx, 2, gx, self.map_h - 2), fill=(230, 245, 250, 72), width=grid_w)
            n0 = math.ceil(lo[1] / grid_step) * grid_step
            for north in np.arange(n0, hi[1] + 1e-6, grid_step):
                gy = self.cy - (float(north) - self.mid[1]) * self.scale
                if 2 <= gy <= self.map_h - 2:
                    d.line((2, gy, self.map_w - 2, gy), fill=(230, 245, 250, 72), width=grid_w)

        corridor = bundle.get("corridor") or {}
        for key in ("left_xy", "right_xy"):
            edge = corridor.get(key) or []
            if len(edge) >= 2:
                pts = [self.world_to_px(float(p[0]), float(p[1])) for p in edge]
                d.line(pts, fill=(195, 220, 236, 65), width=grid_w)

        self.cl_screen: list[tuple[float, float]] = [
            self.world_to_px(float(p[0]), float(p[1])) for p in self.cl_xy
        ]
        if len(self.cl_screen) >= 2:
            d.line(self.cl_screen, fill=(168, 190, 204, 195), width=line_w)

        cone_r = 2.3 * self.s
        for pt in self.cones_xy:
            u, v = self.world_to_px(float(pt[0]), float(pt[1]))
            if 1 <= u <= self.map_w - 1 and 1 <= v <= self.map_h - 1:
                _draw_cone_tri(d, u, v, cone_r)

        for gate_key, gcol in (("start_gate", (74, 222, 128, 240)), ("finish_gate", (244, 114, 182, 240))):
            g = course.get(gate_key)
            if g and "east_m" in g and "north_m" in g:
                gx, gy = self.world_to_px(float(g["east_m"]), float(g["north_m"]))
                hrad = float(g.get("heading_rad", 0.0))
                rx, ry = math.cos(hrad) * 7.0 * self.s, math.sin(hrad) * 7.0 * self.s
                d.line((gx - rx, gy - ry, gx + rx, gy + ry), fill=gcol, width=line_w)

        if show_footer:
            fy = self.map_h + 7.0 * self.s
            scale_m = 50.0 if units == "metric" else (150.0 / M_TO_FT)
            scale_lbl = "50 m" if units == "metric" else "150 ft"
            bar_px = max(24.0 * self.s, min(self.map_w * 0.45, scale_m * self.scale))
            d.line((4.0 * self.s, fy, 4.0 * self.s + bar_px, fy), fill=COL_WHITE, width=_sc(2.0, self.s))
            _draw_text(
                d, (4.0 * self.s, fy + 13.0 * self.s), scale_lbl,
                fonts.get(_sc(14, self.s), bold=True), fill=(214, 234, 244), anchor="lm", stroke_width=_sc(1.2, self.s),
            )
            nx = max(72.0 * self.s, bar_px + 28.0 * self.s)
            _draw_text(
                d, (nx, fy + 13.0 * self.s), "N",
                fonts.get(_sc(15, self.s), bold=True), fill=(214, 234, 244), anchor="lm", stroke_width=_sc(1.2, self.s),
            )
            ax = nx + 24.0 * self.s
            d.line((ax, fy + 23.0 * self.s, ax, fy + 4.0 * self.s), fill=(214, 234, 244), width=_sc(2.0, self.s))
            d.polygon(
                [(ax, fy - 1.0 * self.s), (ax - 4.5 * self.s, fy + 7.0 * self.s), (ax + 4.5 * self.s, fy + 7.0 * self.s)],
                fill=(214, 234, 244),
            )

    def world_to_px(self, east_m: float, north_m: float) -> tuple[float, float]:
        return (
            self.cx + (east_m - float(self.mid[0])) * self.scale,
            self.cy - (north_m - float(self.mid[1])) * self.scale,
        )

    def _segment_at_s(self, s_m: float) -> tuple[int, dict[str, Any]] | None:
        for i, seg in enumerate(self.segments, 1):
            s0 = float(seg.get("start_m", 0.0))
            s1 = float(seg.get("end_m", 0.0))
            if s0 - 0.5 <= s_m <= s1 + 0.5:
                return i, seg
        return None

    def render_frame(
        self,
        snap_a: dict[str, Any],
        *,
        snap_b: dict[str, Any] | None = None,
        sync_gate_m: float | None = None,
        trail_xy: list[tuple[float, float]] | None = None,
    ) -> Image.Image:
        layer = self.base.copy()
        if not self.valid:
            return layer
        d = ImageDraw.Draw(layer)
        line_w = _sc(3.0, self.s)
        out_w = _sc(2.0, self.s)

        if trail_xy is not None and len(trail_xy) >= 2:
            d.line(trail_xy, fill=COL_CYAN, width=line_w)
        elif len(self.cl_screen) >= 2 and len(self.cl_s) == len(self.cl_screen):
            end_i = int(np.searchsorted(self.cl_s, snap_a["s_m"], side="right"))
            if end_i >= 2:
                d.line(self.cl_screen[:end_i], fill=COL_CYAN, width=line_w)

        if sync_gate_m is not None and sync_gate_m > 0.5 and len(self.cl_s) >= 2:
            si = int(np.clip(np.searchsorted(self.cl_s, sync_gate_m), 0, len(self.cl_screen) - 1))
            sx, sy = self.cl_screen[si]
            sr = 5.0 * self.s
            d.ellipse((sx - sr, sy - sr, sx + sr, sy + sr), fill=(255, 255, 255, 225), outline=(8, 17, 26, 240), width=out_w)

        if snap_b is not None:
            bx, by = self.world_to_px(snap_b["x"], snap_b["y"])
            arrow_scale_b = (0.85 if self.show_footer else 1.05) * self.s
            if not self.show_footer:
                hr = 7.0 * self.s
                d.ellipse((bx - hr, by - hr, bx + hr, by + hr), fill=(245, 158, 11, 95))
            _draw_car_arrow(d, bx, by, snap_b["heading_deg"], scale=arrow_scale_b, fill=COL_AMBER, outline_w=out_w)

        ax, ay = self.world_to_px(snap_a["x"], snap_a["y"])
        arrow_scale_a = (0.96 if snap_b is None else (0.90 if self.show_footer else 1.08)) * self.s
        if snap_b is not None and not self.show_footer:
            hr = 7.0 * self.s
            d.ellipse((ax - hr, ay - hr, ax + hr, ay + hr), fill=(56, 189, 248, 95))
        _draw_car_arrow(
            d,
            ax,
            ay,
            snap_a["heading_deg"],
            scale=arrow_scale_a,
            fill=COL_YELLOW if snap_b is None else COL_CYAN_BRIGHT,
            outline_w=out_w,
        )

        if self.show_footer and self.show_segment_pill:
            seg_hit = self._segment_at_s(snap_a["s_m"])
            if seg_hit is not None:
                idx, seg = seg_hit
                seg_name = str(seg.get("name") or f"Segment {idx}")
                if len(seg_name) > 28:
                    seg_name = seg_name[:27] + "…"
                pill_txt = f"S{idx} · {seg_name}"
                fnt = self.fonts.get(_sc(12, self.s), bold=True)
                tw = d.textlength(pill_txt, font=fnt)
                px0 = _sc(116, self.s)
                py0 = self.map_h + _sc(11, self.s)
                ph = _sc(22, self.s)
                pw = min(self.patch_w - px0 - 2, max(_sc(96, self.s), int(math.ceil(tw)) + _sc(18, self.s)))
                if pw >= _sc(68, self.s):
                    d.rounded_rectangle(
                        (px0, py0, px0 + pw, py0 + ph),
                        radius=_sc(5, self.s),
                        fill=(8, 17, 26, 188),
                        outline=(98, 227, 237, 145),
                        width=max(1, int(round(self.s * 0.8))),
                    )
                    d.rectangle((px0 + _sc(2, self.s), py0 + _sc(4, self.s), px0 + _sc(5, self.s), py0 + ph - _sc(4, self.s)), fill=COL_CYAN)
                    _draw_text(d, (px0 + _sc(10, self.s), py0 + ph * 0.5), pill_txt, fnt, fill=(235, 246, 252), anchor="lm", stroke_width=0)

        return layer


class _TrackingZoomMapRenderer:
    """Hi-DPI transparent North-Up 35m x 35m car-centered zoom map with cones, Model 3 footprint & L/R room."""

    def __init__(
        self,
        bundle: dict[str, Any],
        fonts: _FontBook,
        units: str,
        ui_scale: float = 1.0,
        box_px_720: int = 192,
        field_m: float = 35.0,
    ) -> None:
        self.fonts = fonts
        self.units = units
        self.s = float(ui_scale)
        self.box_px = _sc(box_px_720, self.s)
        self.field_m = float(field_m)
        self.half_m = self.field_m * 0.5
        self.scale = self.box_px / self.field_m
        self.center = self.box_px * 0.5
        self.patch_w = self.box_px
        self.patch_h = self.box_px + _sc(48, self.s)

        course = bundle.get("course") or {}
        cl_raw = course.get("centerline_xy") or []
        self.cl_xy = np.array(cl_raw, dtype=np.float64) if cl_raw else np.empty((0, 2), dtype=np.float64)
        self.cl_s = _to_float_array(course.get("s_m"), len(self.cl_xy))

        cones_raw = bundle.get("cones") or []
        self.cones_xy = (
            np.array([[float(c["x"]), float(c["y"])] for c in cones_raw if "x" in c and "y" in c], dtype=np.float64)
            if cones_raw
            else np.empty((0, 2), dtype=np.float64)
        )

        self.footer_base = Image.new("RGBA", (self.patch_w, self.patch_h), (0, 0, 0, 0))
        fd = ImageDraw.Draw(self.footer_base)
        scale_m = 10.0 if units == "metric" else (30.0 / M_TO_FT)
        scale_lbl = "10 m" if units == "metric" else "30 ft"
        bar_px = scale_m * self.scale
        fy = self.box_px + 7.0 * self.s
        pad_r = 2.0 * self.s
        fd.line((self.box_px - pad_r - bar_px, fy, self.box_px - pad_r, fy), fill=COL_WHITE, width=_sc(2.0, self.s))
        _draw_text(
            fd, (self.box_px - pad_r, fy + 12.0 * self.s), scale_lbl,
            fonts.get(_sc(13, self.s), bold=True), fill=(214, 234, 244), anchor="rm", stroke_width=_sc(1.2, self.s),
        )

    def render_frame(self, snap: dict[str, Any], ghost_snap: dict[str, Any] | None = None) -> Image.Image:
        layer = self.footer_base.copy()
        cx_w = float(snap["x"])
        cy_w = float(snap["y"])
        box = Image.new("RGBA", (self.box_px, self.box_px), (0, 0, 0, 0))
        d = ImageDraw.Draw(box)
        grid_w = max(1, int(round(self.s * 0.75)))
        cl_w = _sc(2.0, self.s)
        tr_w = _sc(3.0, self.s)

        e0 = math.ceil((cx_w - self.half_m) / 10.0) * 10.0
        for east in np.arange(e0, cx_w + self.half_m + 1e-6, 10.0):
            gx = self.center + (float(east) - cx_w) * self.scale
            d.line((gx, 0, gx, self.box_px - 1), fill=(230, 245, 250, 72), width=grid_w)
        n0 = math.ceil((cy_w - self.half_m) / 10.0) * 10.0
        for north in np.arange(n0, cy_w + self.half_m + 1e-6, 10.0):
            gy = self.center - (float(north) - cy_w) * self.scale
            d.line((0, gy, self.box_px - 1, gy), fill=(230, 245, 250, 72), width=grid_w)

        if len(self.cl_xy) >= 2:
            dx = self.cl_xy[:, 0] - cx_w
            dy = self.cl_xy[:, 1] - cy_w
            near = (np.abs(dx) <= self.half_m + 12.0) & (np.abs(dy) <= self.half_m + 12.0)
            if np.any(near):
                idxs = np.flatnonzero(near)
                splits = np.where(np.diff(idxs) > 1)[0] + 1
                for block in np.split(idxs, splits):
                    if len(block) < 2:
                        continue
                    pts = [
                        (
                            self.center + float(dx[k]) * self.scale,
                            self.center - float(dy[k]) * self.scale,
                        )
                        for k in block
                    ]
                    d.line(pts, fill=(168, 190, 204, 185), width=cl_w)
                    if len(self.cl_s) == len(self.cl_xy):
                        done_pts = [
                            (
                                self.center + float(dx[k]) * self.scale,
                                self.center - float(dy[k]) * self.scale,
                            )
                            for k in block
                            if float(self.cl_s[k]) <= snap["s_m"] + 0.5
                        ]
                        if len(done_pts) >= 2:
                            d.line(done_pts, fill=COL_CYAN, width=tr_w)

        if len(self.cones_xy):
            cdx = self.cones_xy[:, 0] - cx_w
            cdy = self.cones_xy[:, 1] - cy_w
            vis = np.flatnonzero((np.abs(cdx) <= self.half_m + 1.5) & (np.abs(cdy) <= self.half_m + 1.5))
            cr_px = 4.2 * self.s
            for k in vis:
                u = self.center + float(cdx[k]) * self.scale
                v = self.center - float(cdy[k]) * self.scale
                dist = math.hypot(float(cdx[k]), float(cdy[k]))
                col = (255, 92, 62) if dist < 3.5 else COL_CONE
                _draw_cone_tri(d, u, v, cr_px, fill=col)

        if ghost_snap is not None:
            gdx = float(ghost_snap["x"]) - cx_w
            gdy = float(ghost_snap["y"]) - cy_w
            if abs(gdx) <= self.half_m and abs(gdy) <= self.half_m:
                _draw_model3_footprint(
                    d,
                    self.center + gdx * self.scale,
                    self.center - gdy * self.scale,
                    ghost_snap["heading_deg"],
                    self.scale,
                    ui_scale=self.s,
                    fill=(245, 158, 11, 130),
                    outline=(254, 215, 170, 220),
                )

        _draw_model3_footprint(d, self.center, self.center, snap["heading_deg"], self.scale, ui_scale=self.s)

        d.rectangle((0, 0, self.box_px - 1, self.box_px - 1), outline=(230, 245, 250, 92), width=grid_w)
        layer.paste(box, (0, 0))

        cl = snap.get("clearance_left_m")
        cr = snap.get("clearance_right_m")
        cmin = snap.get("clearance_min_m")
        if cl is not None or cr is not None:
            ld = ImageDraw.Draw(layer)
            room_txt = f"L {_fmt_room(cl, self.units)} | R {_fmt_room(cr, self.units)}"
            fnt = self.fonts.get(_sc(11, self.s), bold=True)
            col = COL_RED if (cmin is not None and cmin < 0.30) else (COL_YELLOW if (cmin is not None and cmin < 0.65) else (225, 242, 250))
            ry0 = self.box_px + _sc(26, self.s)
            ry1 = self.box_px + _sc(46, self.s)
            ld.rounded_rectangle(
                (0, ry0, self.box_px - 1, ry1),
                radius=_sc(5, self.s),
                fill=(8, 17, 26, 188),
                outline=(230, 245, 250, 75),
                width=grid_w,
            )
            _draw_text(ld, (self.box_px * 0.5, 0.5 * (ry0 + ry1)), room_txt, fnt, fill=col, anchor="mm", stroke_width=0)

        return layer


def _draw_steering_wheel(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    radius: float,
    steer_deg: float,
    ui_scale: float = 1.0,
    rim_color: Any = COL_PURPLE,
    rim_width_720: float = 7.0,
) -> None:
    rad = math.radians(steer_deg)
    rw = _sc(rim_width_720, ui_scale)
    halo_pad = max(1.0, 1.2 * ui_scale)
    halo_w = rw + _sc(3.0, ui_scale)
    draw.ellipse(
        (cx - radius - halo_pad, cy - radius - halo_pad, cx + radius + halo_pad, cy + radius + halo_pad),
        outline=(8, 17, 26, 225),
        width=halo_w,
    )
    draw.ellipse(
        (cx - radius, cy - radius, cx + radius, cy + radius),
        outline=rim_color,
        width=rw,
    )
    spoke_len = radius - 2.5 * ui_scale
    for theta in (0.0, math.pi, math.pi * 0.5):
        px = cx + math.cos(theta + rad) * spoke_len
        py = cy + math.sin(theta + rad) * spoke_len
        draw.line((cx, cy, px, py), fill=(8, 17, 26, 225), width=rw + _sc(2.2, ui_scale))
        draw.line((cx, cy, px, py), fill=rim_color, width=max(2, rw - max(1, int(round(ui_scale)))))
    hub_r = max(4.0 * ui_scale, radius * 0.14)
    draw.ellipse((cx - hub_r, cy - hub_r, cx + hub_r, cy + hub_r), fill=(18, 28, 42, 238), outline=rim_color, width=_sc(2.0, ui_scale))
    mx = cx + math.sin(rad) * radius
    my = cy - math.cos(rad) * radius
    mr = max(3.0 * ui_scale, rw * 0.52)
    mr_out = mr + max(1.0, 1.2 * ui_scale)
    draw.ellipse((mx - mr_out, my - mr_out, mx + mr_out, my + mr_out), fill=(8, 17, 26, 238))
    draw.ellipse((mx - mr, my - mr, mx + mr, my + mr), fill=(254, 240, 138))


def _classify_pedal_badge(snap: dict[str, Any]) -> tuple[str, tuple[int, int, int, int], Any]:
    """Return (label, fill_rgba, text_color) for BRAKE ON / EV REGEN / BRAKE OFF."""
    bs = snap.get("brake_state")
    is_brake = bool(snap.get("brake")) or bs in ("mech_brake", "trail_brake")
    is_regen = (not is_brake) and (
        bs in ("lift_regen", "regen") or (snap["throttle_pct"] < 8.0 and snap["lon_g"] < -0.12)
    )
    if is_brake:
        return "BRAKE ON", (240, 45, 58, 238), COL_WHITE
    if is_regen:
        return "EV REGEN", (251, 146, 60, 238), (9, 14, 22)
    return "BRAKE OFF", (8, 17, 26, 135), (200, 214, 224)


def _draw_pedals_block(
    draw: ImageDraw.ImageDraw,
    x: float,
    y: float,
    width: float,
    snap: dict[str, Any],
    fonts: _FontBook,
    ui_scale: float = 1.0,
    *,
    compact: bool = False,
    bar_color: tuple[int, int, int, int] = (98, 227, 237, 240),
) -> None:
    s = ui_scale
    badge_txt, badge_bg, badge_fg = _classify_pedal_badge(snap)
    bh = (24.0 if compact else 30.0) * s
    bw = min(width, (126.0 if compact else 140.0) * s)
    bw_stroke = max(1, int(round(s * 0.9)))
    draw.rounded_rectangle(
        (x, y, x + bw, y + bh),
        radius=_sc(6, s),
        fill=badge_bg,
        outline=(255, 255, 255, 165),
        width=bw_stroke,
    )
    _draw_text(
        draw,
        (x + bw * 0.5, y + bh * 0.5),
        badge_txt,
        fonts.get(_sc(13 if compact else 15, s), bold=True),
        fill=badge_fg,
        stroke_width=0 if badge_txt == "EV REGEN" else _sc(1.1, s),
    )

    thr = float(np.clip(snap["throttle_pct"], 0.0, 100.0))
    lbl_y = y + bh + (11.0 if compact else 15.0) * s
    _draw_text(
        draw,
        (x, lbl_y),
        f"THR {thr:.0f}%",
        fonts.get(_sc(13 if compact else 15, s), bold=True),
        fill=COL_WHITE,
        anchor="lm",
        stroke_width=_sc(1.2, s),
    )

    bar_y = lbl_y + (9.0 if compact else 12.0) * s
    bar_h = (13.0 if compact else 16.0) * s
    draw.rounded_rectangle(
        (x, bar_y, x + width, bar_y + bar_h),
        radius=_sc(4, s),
        fill=(8, 17, 26, 145),
        outline=(255, 255, 255, 200),
        width=bw_stroke,
    )
    if thr > 0.5:
        pad = 2.0 * s
        fill_w = max(3.0 * s, (width - 2.0 * pad) * thr / 100.0)
        fill_col = (16, 215, 155, 245) if thr >= 92.0 else bar_color
        draw.rectangle((x + pad, bar_y + pad, x + pad + fill_w, bar_y + bar_h - pad), fill=fill_col)


def _draw_g_circle(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    radius: float,
    snap: dict[str, Any],
    trail: list[tuple[float, float, float]],
    ui_scale: float = 1.0,
    *,
    g_limit: float = 1.5,
    dot_color: tuple[int, int, int] = COL_RED,
    show_backdrop: bool = False,
) -> None:
    s = ui_scale
    if show_backdrop:
        bp = 2.0 * s
        draw.ellipse((cx - radius - bp, cy - radius - bp, cx + radius + bp, cy + radius + bp), fill=(8, 15, 24, 125))
    for g_val, w720, alpha in ((1.0, 3.0, 245), (1.5, 1.0, 205)):
        rr = radius * (g_val / g_limit)
        draw.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), outline=(235, 248, 255, alpha), width=_sc(w720, s))
    ch_w = max(1, int(round(s * 0.85)))
    draw.line((cx - radius, cy, cx + radius, cy), fill=(220, 240, 248, 125), width=ch_w)
    draw.line((cx, cy - radius, cx, cy + radius), fill=(220, 240, 248, 125), width=ch_w)

    # Driver-felt G-ball vertical convention: braking (lon_g < 0) moves UP (py < cy),
    # accelerating (lon_g > 0) moves DOWN (py > cy); horizontal px = cx + lat_g/limit*r.
    prev: tuple[float, float] | None = None
    w_head = _sc(3.0, s)
    w_tail = _sc(2.0, s)
    for lg, ag, age in trail:
        px = cx + float(np.clip(lg / g_limit, -1.06, 1.06)) * radius
        py = cy + float(np.clip(ag / g_limit, -1.06, 1.06)) * radius
        alpha = int(round(235 * (max(0.0, 1.0 - age) ** 1.4)))
        if prev is not None and alpha > 12:
            draw.line((*prev, px, py), fill=(*dot_color, alpha), width=w_head if age < 0.35 else w_tail)
        prev = (px, py)

    gx = cx + float(np.clip(snap["lat_g"] / g_limit, -1.06, 1.06)) * radius
    gy = cy + float(np.clip(snap["lon_g"] / g_limit, -1.06, 1.06)) * radius
    dr = max(3.5 * s, radius * 0.068)
    dr_out = dr + 2.0 * s
    draw.ellipse((gx - dr_out, gy - dr_out, gx + dr_out, gy + dr_out), fill=(8, 17, 26, 235))
    draw.ellipse((gx - dr, gy - dr, gx + dr, gy + dr), fill=(*dot_color, 255))


# ---------------------------------------------------------------------------
# Hi-DPI Layout Compositors (ROI-blitted directly onto NumPy canvas)
# ---------------------------------------------------------------------------

def _draw_clock_delta_pill(
    canvas: np.ndarray,
    fonts: _FontBook,
    ui_scale: float,
    run_label: str,
    t_run: float,
    lap_start: float,
    lap_end: float,
    dt_vs_ref: float | None,
    ref_tag: str,
    is_best: bool,
) -> None:
    s = ui_scale
    lap_dur = max(0.0, lap_end - lap_start)
    if t_run < lap_start - 0.02:
        clock_str = "READY  00.00s"
    elif t_run > lap_end + 0.05:
        clock_str = f"FINISH {lap_dur:05.2f}s"
    else:
        clock_str = f"{max(0.0, t_run - lap_start):05.2f}s"

    delta_str = ""
    delta_col: Any = COL_WHITE
    if dt_vs_ref is not None and math.isfinite(dt_vs_ref):
        sign = "+" if dt_vs_ref > 0 else ""
        delta_str = f"{ref_tag} {sign}{dt_vs_ref:.2f}s"
        delta_col = COL_GREEN if dt_vs_ref <= 0.0 else COL_RED
    elif is_best:
        delta_str = "BEST RUN"
        delta_col = COL_YELLOW

    f_main = fonts.get(_sc(15, s), bold=True)
    f_delta = fonts.get(_sc(14, s), bold=True)
    main_txt = f"{run_label}   {clock_str}"

    probe = Image.new("RGBA", (1, 1))
    pd = ImageDraw.Draw(probe)
    w_main = pd.textlength(main_txt, font=f_main)
    w_delta = pd.textlength(delta_str, font=f_delta) if delta_str else 0.0
    pill_w = int(math.ceil(w_main + (w_delta + 22.0 * s if delta_str else 0.0) + 28.0 * s))
    pill_h = _sc(36, s)

    patch = Image.new("RGBA", (pill_w, pill_h), (0, 0, 0, 0))
    d = ImageDraw.Draw(patch)
    d.rounded_rectangle(
        (0, 0, pill_w - 1, pill_h - 1),
        radius=_sc(8, s),
        fill=(8, 15, 24, 212),
        outline=(98, 227, 237, 115),
        width=max(1, int(round(s * 0.9))),
    )
    pad_l = 14.0 * s
    _draw_text(d, (pad_l, pill_h * 0.5), main_txt, f_main, fill=COL_WHITE, anchor="lm", stroke_width=0)
    if delta_str:
        sep_x = int(round(pad_l + w_main + 11.0 * s))
        d.line((sep_x, _sc(8, s), sep_x, pill_h - _sc(8, s)), fill=(120, 145, 165, 130), width=max(1, int(round(s * 0.8))))
        _draw_text(d, (sep_x + 10.0 * s, pill_h * 0.5), delta_str, f_delta, fill=delta_col, anchor="lm", stroke_width=0)

    ch, cw = canvas.shape[:2]
    _alpha_blit(canvas, patch, cw - pill_w - _sc(14, s), ch - pill_h - _sc(12, s))


def _draw_multiview_center_hud(
    canvas: np.ndarray,
    fonts: _FontBook,
    ui_scale: float,
    units: str,
    snap: dict[str, Any],
    g_trail: list[tuple[float, float, float]],
    *,
    wheel_cy: int,
    wheel_r_720: float,
    g_cy: int,
    g_r_720: float,
    g_val_y: int,
    latlon_y: int,
) -> None:
    """Blit the signature Hi-DPI transparent center telemetry HUD across the Front / Side-Cam seam."""
    s = ui_scale
    wheel_r = wheel_r_720 * s
    g_r = g_r_720 * s
    patch_w = _sc(560, s)
    y_top = max(0, int(round(wheel_cy - wheel_r - 24.0 * s)))
    y_bot = min(canvas.shape[0], int(round(latlon_y + 22.0 * s)))
    patch_h = max(10, y_bot - y_top)
    x_left = (canvas.shape[1] - patch_w) // 2

    patch = Image.new("RGBA", (patch_w, patch_h), (0, 0, 0, 0))
    d = ImageDraw.Draw(patch)
    cx = patch_w * 0.5
    compact = wheel_r_720 < 50.0

    # 1. Speed left of steering wheel
    spd_num, spd_unit = _fmt_speed(snap["speed_mps"], units)
    spd_x = cx - wheel_r - 78.0 * s
    spd_y = (wheel_cy - y_top) - 8.0 * s
    _draw_text(
        d, (spd_x, spd_y), spd_num,
        fonts.get(_sc(50 if compact else 58, s), bold=True), fill=COL_WHITE, stroke_width=_sc(2.2, s),
    )
    _draw_text(
        d, (spd_x, spd_y + (36.0 if compact else 42.0) * s), spd_unit,
        fonts.get(_sc(18, s), bold=True), fill=COL_CYAN, stroke_width=_sc(1.2, s),
    )

    # 2. Rotating Steering Wheel
    _draw_steering_wheel(
        d, cx, wheel_cy - y_top, wheel_r, snap["steer_deg"],
        ui_scale=s, rim_width_720=6.0 if compact else 7.0,
    )

    # 3. Brake / EV Regen badge + Throttle bar right of wheel
    ped_x = cx + wheel_r + 22.0 * s
    ped_y = (wheel_cy - y_top) - (34.0 if compact else 38.0) * s
    _draw_pedals_block(d, ped_x, ped_y, 178.0 * s, snap, fonts, ui_scale=s, compact=compact)

    # 4. G-Circle centered on the left/right side-camera seam (over car flanks!)
    d_tot = snap.get("disp_total_g", snap["total_g"])
    d_lat = snap.get("disp_lat_g", snap["lat_g"])
    d_lon = snap.get("disp_lon_g", snap["lon_g"])
    _draw_text(
        d, (cx, g_val_y - y_top), f"{d_tot:.2f} G",
        fonts.get(_sc(26 if g_r_720 < 70 else 30, s), bold=True), fill=COL_RED, stroke_width=_sc(2.2, s),
    )
    _draw_g_circle(d, cx, g_cy - y_top, g_r, snap, g_trail, ui_scale=s)
    lat_str = f"LAT {d_lat:+.2f}   LON {d_lon:+.2f}"
    pill_hw = 98.0 * s
    pill_hh = 11.0 * s
    d.rounded_rectangle(
        (cx - pill_hw, latlon_y - y_top - pill_hh, cx + pill_hw, latlon_y - y_top + pill_hh),
        radius=_sc(5, s),
        fill=(8, 15, 24, 178),
    )
    _draw_text(d, (cx, latlon_y - y_top), lat_str, fonts.get(_sc(12, s), bold=True), fill=(224, 238, 246), stroke_width=0)

    _alpha_blit(canvas, patch, x_left, y_top)


def _draw_front_hud_bar(
    canvas: np.ndarray,
    fonts: _FontBook,
    ui_scale: float,
    units: str,
    snap: dict[str, Any],
    g_trail: list[tuple[float, float, float]],
    run_label: str,
    t_run: float,
    lap_start: float,
    lap_end: float,
    dt_vs_ref: float | None,
    ref_tag: str,
    is_best: bool,
) -> None:
    """Blit sleek Hi-DPI bottom-center glass motorsport telemetry bar for 1-View Front + HUD."""
    s = ui_scale
    bar_w, bar_h = _sc(776, s), _sc(114, s)
    ch, cw = canvas.shape[:2]
    bx = (cw - bar_w) // 2
    by = ch - bar_h - _sc(14, s)

    patch = Image.new("RGBA", (bar_w, bar_h), (0, 0, 0, 0))
    d = ImageDraw.Draw(patch)
    d.rounded_rectangle(
        (0, 0, bar_w - 1, bar_h - 1),
        radius=_sc(12, s),
        fill=(8, 15, 24, 206),
        outline=(56, 189, 248, 145),
        width=_sc(2.0, s),
    )

    spd_num, spd_unit = _fmt_speed(snap["speed_mps"], units)
    _draw_text(d, (72.0 * s, 46.0 * s), spd_num, fonts.get(_sc(52, s), bold=True), fill=COL_WHITE, stroke_width=_sc(1.2, s))
    _draw_text(d, (72.0 * s, 86.0 * s), spd_unit, fonts.get(_sc(16, s), bold=True), fill=COL_CYAN, stroke_width=0)

    _draw_steering_wheel(d, 180.0 * s, bar_h * 0.5, 36.0 * s, snap["steer_deg"], ui_scale=s, rim_width_720=6.0)
    _draw_pedals_block(d, 236.0 * s, 22.0 * s, 166.0 * s, snap, fonts, ui_scale=s, compact=True)
    _draw_g_circle(d, 464.0 * s, bar_h * 0.5, 42.0 * s, snap, g_trail, ui_scale=s)

    d_tot = snap.get("disp_total_g", snap["total_g"])
    d_lat = snap.get("disp_lat_g", snap["lat_g"])
    d_lon = snap.get("disp_lon_g", snap["lon_g"])
    _draw_text(d, (520.0 * s, 32.0 * s), f"{d_tot:.2f} G", fonts.get(_sc(22, s), bold=True), fill=COL_RED, anchor="lm", stroke_width=0)
    _draw_text(d, (520.0 * s, 58.0 * s), f"LAT {d_lat:+.2f} G", fonts.get(_sc(13, s), bold=True), fill=(210, 228, 240), anchor="lm", stroke_width=0)
    _draw_text(d, (520.0 * s, 78.0 * s), f"LON {d_lon:+.2f} G", fonts.get(_sc(13, s), bold=True), fill=(210, 228, 240), anchor="lm", stroke_width=0)

    d.line((628.0 * s, 18.0 * s, 628.0 * s, bar_h - 18.0 * s), fill=(110, 140, 168, 110), width=max(1, int(round(s * 0.8))))

    lap_dur = max(0.0, lap_end - lap_start)
    if t_run < lap_start - 0.02:
        clock_str = "00.00s"
    elif t_run > lap_end + 0.05:
        clock_str = f"{lap_dur:05.2f}s"
    else:
        clock_str = f"{max(0.0, t_run - lap_start):05.2f}s"

    _draw_text(d, (644.0 * s, 24.0 * s), run_label[:16], fonts.get(_sc(13, s), bold=True), fill=COL_CYAN, anchor="lm", stroke_width=0)
    _draw_text(d, (644.0 * s, 54.0 * s), clock_str, fonts.get(_sc(26, s), bold=True), fill=COL_WHITE, anchor="lm", stroke_width=0)
    if dt_vs_ref is not None and math.isfinite(dt_vs_ref):
        sign = "+" if dt_vs_ref > 0 else ""
        col = COL_GREEN if dt_vs_ref <= 0.0 else COL_RED
        _draw_text(d, (644.0 * s, 86.0 * s), f"{ref_tag} {sign}{dt_vs_ref:.2f}s", fonts.get(_sc(15, s), bold=True), fill=col, anchor="lm", stroke_width=0)
    elif is_best:
        _draw_text(d, (644.0 * s, 86.0 * s), "BEST RUN", fonts.get(_sc(14, s), bold=True), fill=COL_YELLOW, anchor="lm", stroke_width=0)

    _alpha_blit(canvas, patch, bx, by)


def _draw_compare_header_static(
    w: int,
    h: int,
    fonts: _FontBook,
    ui_scale: float,
    run_a: _RunTrack,
    run_b: _RunTrack,
    compare_sync: str,
    sync_label: str,
    seg_label: str | None,
) -> np.ndarray:
    s = ui_scale
    img = Image.new("RGB", (w, h), (8, 13, 21))
    d = ImageDraw.Draw(img)
    d.line((0, h - 1, w, h - 1), fill=(40, 56, 76), width=max(1, int(round(s))))
    bar_w = _sc(6, s)
    d.rectangle((0, 0, bar_w, h), fill=COL_CYAN_BRIGHT)
    t_a = run_a.summary.get("official_time_s") or run_a.telemetry_time_s
    _draw_text(d, (16.0 * s, h * 0.5), f"A · {run_a.label} ({t_a:.2f}s)", fonts.get(_sc(15, s), bold=True), fill=COL_CYAN_BRIGHT, anchor="lm", stroke_width=0)
    d.rectangle((w - bar_w, 0, w, h), fill=COL_AMBER)
    t_b = run_b.summary.get("official_time_s") or run_b.telemetry_time_s
    _draw_text(d, (w - 16.0 * s, h * 0.5), f"B · {run_b.label} ({t_b:.2f}s)", fonts.get(_sc(15, s), bold=True), fill=COL_AMBER, anchor="rm", stroke_width=0)
    mode_txt = f"GHOST RACE · Synced {sync_label}" if compare_sync == "ghost" else "SAME-METER COMPARE"
    if seg_label:
        mode_txt = f"{mode_txt} · {seg_label}"
    _draw_text(d, (w * 0.5, h * 0.5), mode_txt, fonts.get(_sc(14, s), bold=True), fill=(224, 236, 246), anchor="mm", stroke_width=0)
    return np.asarray(img, dtype=np.uint8)


def _draw_compare_bottom_deck(
    w: int,
    h: int,
    fonts: _FontBook,
    ui_scale: float,
    units: str,
    snap_a: dict[str, Any],
    trail_a: list[tuple[float, float, float]],
    snap_b: dict[str, Any],
    trail_b: list[tuple[float, float, float]],
    dt_s: float | None,
    gap_m: float,
    compare_sync: str,
    t_rel: float,
    mini_map: _FullCourseMapRenderer | None,
    sync_gate_m: float,
) -> np.ndarray:
    """Render the Hi-DPI motorsport broadcast comparison deck (Run A | Battle + Dual-Car Map | Run B)."""
    s = ui_scale
    img = Image.new("RGBA", (w, h), (9, 15, 24, 255))
    d = ImageDraw.Draw(img)
    d.line((0, 0, w, 0), fill=(46, 66, 88, 255), width=_sc(2.0, s))
    sep_l = _sc(416, s)
    sep_r = w - sep_l
    d.line((sep_l, _sc(12, s), sep_l, h - _sc(12, s)), fill=(36, 52, 72, 220), width=max(1, int(round(s * 0.9))))
    d.line((sep_r, _sc(12, s), sep_r, h - _sc(12, s)), fill=(36, 52, 72, 220), width=max(1, int(round(s * 0.9))))

    def _draw_side_cluster(x0: float, snap: dict[str, Any], trail: list[tuple[float, float, float]], accent: tuple[int, int, int], tag: str) -> None:
        spd_num, spd_unit = _fmt_speed(snap["speed_mps"], units)
        _draw_text(d, (x0 + 10.0 * s, 18.0 * s), f"RUN {tag}", fonts.get(_sc(12, s), bold=True), fill=accent, anchor="lm", stroke_width=0)
        _draw_text(d, (x0 + 54.0 * s, 72.0 * s), spd_num, fonts.get(_sc(46, s), bold=True), fill=COL_WHITE, stroke_width=0)
        _draw_text(d, (x0 + 54.0 * s, 108.0 * s), spd_unit, fonts.get(_sc(14, s), bold=True), fill=accent, stroke_width=0)
        d_tot = snap.get("disp_total_g", snap["total_g"])
        d_lat = snap.get("disp_lat_g", snap["lat_g"])
        _draw_text(d, (x0 + 54.0 * s, 152.0 * s), f"{d_tot:.2f} G", fonts.get(_sc(18, s), bold=True), fill=COL_RED, stroke_width=0)
        _draw_text(d, (x0 + 54.0 * s, 174.0 * s), f"L {d_lat:+.2f}", fonts.get(_sc(12, s), bold=True), fill=COL_MUTED, stroke_width=0)

        _draw_steering_wheel(d, x0 + 158.0 * s, 66.0 * s, 32.0 * s, snap["steer_deg"], ui_scale=s, rim_color=accent, rim_width_720=5.0)
        _draw_text(d, (x0 + 158.0 * s, 114.0 * s), f"{snap['steer_deg']:+.0f}°", fonts.get(_sc(12, s), bold=True), fill=COL_MUTED, stroke_width=0)

        _draw_pedals_block(d, x0 + 210.0 * s, 26.0 * s, 118.0 * s, snap, fonts, ui_scale=s, compact=True, bar_color=(*accent, 235))
        _draw_g_circle(d, x0 + 362.0 * s, 134.0 * s, 34.0 * s, snap, trail, ui_scale=s, dot_color=accent, show_backdrop=True)

        cmin = snap.get("clearance_min_m")
        if cmin is not None:
            rcol = COL_RED if cmin < 0.30 else (COL_YELLOW if cmin < 0.65 else COL_MUTED)
            _draw_text(d, (x0 + 210.0 * s, 148.0 * s), f"ROOM {_fmt_room(cmin, units)}", fonts.get(_sc(12, s), bold=True), fill=rcol, anchor="lm", stroke_width=0)

    _draw_side_cluster(8.0 * s, snap_a, trail_a, COL_CYAN_BRIGHT, "A")
    _draw_side_cluster(sep_r + 8.0 * s, snap_b, trail_b, COL_AMBER, "B")

    cx = w * 0.5
    if dt_s is not None and math.isfinite(dt_s):
        sign = "+" if dt_s > 0 else ""
        dt_txt = f"Δt {sign}{dt_s:.2f}s"
        dt_col = COL_GREEN if dt_s <= 0.0 else COL_RED
    else:
        dt_txt = "Δt --"
        dt_col = COL_MUTED
    _draw_text(d, (sep_l + 18.0 * s, 24.0 * s), dt_txt, fonts.get(_sc(22, s), bold=True), fill=dt_col, anchor="lm", stroke_width=0)

    if compare_sync == "ghost":
        if abs(gap_m) < 0.35:
            gap_txt, gap_col = "NOSE TO NOSE", COL_WHITE
        elif gap_m < 0:
            gap_txt, gap_col = f"A +{_fmt_dist_short(abs(gap_m), units)}", COL_CYAN_BRIGHT
        else:
            gap_txt, gap_col = f"B +{_fmt_dist_short(abs(gap_m), units)}", COL_AMBER
    else:
        gap_txt, gap_col = _fmt_dist_short(snap_a["s_m"], units), COL_WHITE
    _draw_text(d, (cx + 12.0 * s, 24.0 * s), gap_txt, fonts.get(_sc(16, s), bold=True), fill=gap_col, anchor="mm", stroke_width=0)

    dv_mps = snap_a["speed_mps"] - snap_b["speed_mps"]
    dv_val = dv_mps * (MPS_TO_KMH if units == "metric" else MPS_TO_MPH)
    dv_unit = "KM/H" if units == "metric" else "MPH"
    dv_col = COL_GREEN if dv_val >= 0 else COL_RED
    _draw_text(d, (sep_r - 16.0 * s, 19.0 * s), f"{dv_val:+.1f} {dv_unit}", fonts.get(_sc(14, s), bold=True), fill=dv_col, anchor="rm", stroke_width=0)
    _draw_text(d, (sep_r - 16.0 * s, 37.0 * s), f"T {max(0.0, t_rel):05.2f}s", fonts.get(_sc(12, s), bold=True), fill=COL_MUTED, anchor="rm", stroke_width=0)

    if mini_map is not None and mini_map.valid:
        mp = mini_map.render_frame(snap_a, snap_b=snap_b, sync_gate_m=sync_gate_m if sync_gate_m > 0.5 else None)
        mx = int(cx - mp.width * 0.5)
        avail_top = _sc(48, s)
        avail_h = max(1, h - avail_top - _sc(8, s))
        my = avail_top + max(0, (avail_h - mp.height) // 2)
        img.alpha_composite(mp, (mx, my))
    else:
        _draw_text(d, (cx, h * 0.6), f"Course Dist: {_fmt_dist_short(snap_a['s_m'], units)}", fonts.get(_sc(16, s), bold=True), fill=COL_MUTED, stroke_width=0)

    return np.asarray(img.convert("RGB"), dtype=np.uint8)


# ---------------------------------------------------------------------------
# Main Public Exporter API
# ---------------------------------------------------------------------------

def render_run_video(
    event_dir: Path | str,
    run_id: str,
    *,
    layout: str = "three_views",
    compare_run_id: str | None = None,
    sync_gate_m: float = 0.0,
    compare_sync: str = "ghost",
    side_cameras: str = "auto",
    units: str = "imperial",
    segment_id: str | None = None,
    include_maps: bool = True,
    quality: str = "master",
    fps: int | None = None,
    lead_s: float = 1.5,
    tail_s: float = 2.0,
    output_path: Path | str | None = None,
    progress_cb: Callable[[str, float, str], None] | None = None,
) -> dict[str, Any]:
    """Composite and encode a universally playable H.264 MP4 race video for any Apex Hunter event.

    Args:
        quality: "master" (default, 2.9K native HW4 2896x1628 @ 36fps CRF 15),
                 "high_1080p" (1920x1080 @ 36fps CRF 17), or "fast_720p" (1280x720 @ 30fps CRF 20).
                 Aliases ("2.9k"/"native", "1080p", "720p") are also accepted.
        fps: Optional override; defaults to 36 for master/high_1080p and 30 for fast_720p.

    Returns:
        dict with keys: output_path, relpath, filename, size_bytes, duration_s,
        width, height, fps, layout, units, quality.
    """
    t_wall_start = time.perf_counter()

    def emit(stage: str, pct: float, msg: str) -> None:
        if progress_cb is not None:
            try:
                progress_cb(stage, float(pct), str(msg))
            except Exception:
                pass

    # --- 1. Validate inputs & resolve quality profile ---
    if layout not in VALID_LAYOUTS:
        raise ValueError(f"Unsupported layout {layout!r}; expected one of {VALID_LAYOUTS}")
    if side_cameras not in VALID_SIDE_MODES:
        raise ValueError(f"Unsupported side_cameras {side_cameras!r}; expected one of {VALID_SIDE_MODES}")
    if units not in VALID_UNITS:
        raise ValueError(f"Unsupported units {units!r}; expected one of {VALID_UNITS}")
    if compare_sync not in VALID_COMPARE_SYNCS:
        raise ValueError(f"Unsupported compare_sync {compare_sync!r}; expected one of {VALID_COMPARE_SYNCS}")

    norm_quality = _normalize_quality(quality)
    qspec = _QUALITY_SPECS[norm_quality]
    fps_int = int(qspec["default_fps"] if fps is None else fps)
    if fps_int not in (24, 25, 30, 36, 60):
        fps_int = max(15, min(60, fps_int))

    W, H = qspec["dims"][layout]
    ui_scale = float(W) / 1280.0
    sws_flags = str(qspec["sws_flags"])
    v360_interp = str(qspec["v360_interp"])

    ev_dir = Path(event_dir).resolve()
    raceapp_dir = ev_dir / "processed" / "raceapp"
    bundle_path = raceapp_dir / "event_bundle.json"
    if not bundle_path.is_file():
        raise FileNotFoundError(f"Event bundle not found: {bundle_path}")

    def _safe_run_path(rid: str) -> Path:
        if not rid or "/" in rid or "\\" in rid or ".." in rid:
            raise ValueError(f"Invalid run_id: {rid!r}")
        p = (raceapp_dir / "runs" / f"{rid}.json").resolve()
        if not p.is_file():
            raise FileNotFoundError(f"Run payload not found: {p}")
        return p

    if run_id == "_optimal":
        raise ValueError("Cannot export video for virtual Theoretical Optimal lap; select a recorded run.")

    emit("init", 2.0, f"Loading telemetry, cones & camera sync for {run_id} ({norm_quality})…")
    bundle = json.loads(bundle_path.read_text(encoding="utf-8-sig"))
    g_filt_win = float((bundle.get("event_grip_envelope") or {}).get("g_filter_window_s") or 0.0)
    run_a = _RunTrack(json.loads(_safe_run_path(run_id).read_text(encoding="utf-8-sig")), prefiltered_g_window_s=g_filt_win)
    if not run_a.clips:
        raise ValueError(f"Run {run_id!r} has no associated video clips.")

    clip_durations: dict[str, float] = {}
    ti_path = raceapp_dir / "telemetry_index.json"
    if ti_path.is_file():
        try:
            ti = json.loads(ti_path.read_text(encoding="utf-8-sig"))
            for c in ti.get("clips") or []:
                rp = c.get("relpath")
                dur = c.get("duration_s")
                if rp and dur is not None:
                    clip_durations[str(rp).replace("\\", "/")] = float(dur)
        except Exception:
            pass

    run_b: _RunTrack | None = None
    ref_tag = "Δ"
    if layout == "compare_ab":
        if not compare_run_id:
            raise ValueError("compare_run_id is required for 'compare_ab' layout.")
        if compare_run_id == "_optimal":
            raise ValueError("Split-screen compare video requires a real recorded Run B (not Theoretical Optimal).")
        run_b = _RunTrack(json.loads(_safe_run_path(compare_run_id).read_text(encoding="utf-8-sig")), prefiltered_g_window_s=g_filt_win)
        if not run_b.clips:
            raise ValueError(f"Compare run {compare_run_id!r} has no associated video clips.")
        ref_tag = f"vs {run_b.label}"
    else:
        ref_id = compare_run_id
        if not ref_id:
            best_id = bundle.get("best_clean_run_id")
            if best_id and best_id != run_id:
                ref_id = str(best_id)
                ref_tag = "Δ BEST"
        else:
            ref_tag = "Δ REF"
        if ref_id and ref_id != run_id:
            try:
                run_b = _RunTrack(json.loads(_safe_run_path(ref_id).read_text(encoding="utf-8-sig")), prefiltered_g_window_s=g_filt_win)
                if ref_tag == "Δ REF":
                    ref_tag = f"Δ {run_b.label}"
            except Exception:
                run_b = None

    # --- 2. Resolve output window (full run + lead/tail OR single segment + 1.5s pad) ---
    seg_obj: dict[str, Any] | None = None
    seg_label: str | None = None
    if segment_id:
        for idx, s in enumerate(bundle.get("segments") or [], 1):
            if str(s.get("id")) == str(segment_id):
                seg_obj = s
                seg_label = f"S{idx} · {s.get('name', segment_id)}"
                break
        if seg_obj is None:
            raise ValueError(f"Segment {segment_id!r} not found in event bundle.")

    first_c = run_a.clips[0]
    last_c = run_a.clips[-1]
    clip_min_t = float(first_c["start_run_t"]) - max(0.0, float(first_c["clip_pts_start"]))
    last_rel = str((last_c.get("files") or {}).get("front") or last_c.get("relpath") or "").replace("\\", "/")
    last_file_dur = clip_durations.get(last_rel)
    if last_file_dur is not None:
        clip_max_t = float(last_c["start_run_t"]) + max(0.0, last_file_dur - float(last_c["clip_pts_start"]))
    else:
        clip_max_t = float(last_c["end_run_t"]) + max(0.0, float(tail_s))

    if seg_obj is not None:
        t_s0 = run_a.time_at_dist(float(seg_obj["start_m"]))
        t_s1 = run_a.time_at_dist(float(seg_obj["end_m"]))
        if t_s0 is None or t_s1 is None or t_s1 <= t_s0:
            raise ValueError(f"Run {run_id!r} does not cover segment {segment_id!r}.")
        seg_pad = 1.5
        t_win_start = max(clip_min_t, t_s0 - seg_pad)
        t_win_end = min(clip_max_t, t_s1 + seg_pad)
    else:
        t_win_start = max(clip_min_t, run_a.t_lap_start - max(0.0, float(lead_s)))
        t_win_end = min(clip_max_t, run_a.t_lap_end + max(0.0, float(tail_s)))

    if t_win_end <= t_win_start + 0.1:
        raise ValueError(f"Computed video duration is empty ({t_win_start:.2f}s .. {t_win_end:.2f}s).")

    total_frames = max(1, int(round((t_win_end - t_win_start) * fps_int)))
    t_a_frames = t_win_start + np.arange(total_frames, dtype=np.float64) / float(fps_int)

    # --- 3. Compute Run B synchronized timeline ---
    anchor_m = float(sync_gate_m or 0.0)
    sync_label = "Start (0m)" if anchor_m <= 0.5 else f"{anchor_m:.0f}m"
    for idx, s in enumerate(bundle.get("segments") or [], 1):
        if abs(float(s.get("start_m", -999.0)) - anchor_m) < 0.75 and anchor_m > 0.5:
            sync_label = f"S{idx} ({anchor_m:.0f}m)"
            break

    t_b_frames: np.ndarray | None = None
    b_finished_flags: np.ndarray | None = None
    if run_b is not None:
        t_a0 = run_a.time_at_dist(anchor_m)
        t_b0 = run_b.time_at_dist(anchor_m)
        if t_a0 is None or t_b0 is None:
            common = _find_first_common_dist(run_a, run_b)
            if common is not None:
                anchor_m = common
                t_a0 = run_a.time_at_dist(anchor_m)
                t_b0 = run_b.time_at_dist(anchor_m)
                sync_label = f"{anchor_m:.0f}m"
        if t_a0 is None:
            t_a0 = run_a.t_lap_start
        if t_b0 is None:
            t_b0 = run_b.t_lap_start

        if layout == "compare_ab" and compare_sync == "distance":
            tb_list = np.empty(total_frames, dtype=np.float64)
            bf_list = np.zeros(total_frames, dtype=bool)
            last_tb = run_b.t_lap_start
            for i in range(total_frames):
                s_a = run_a.dist_at_time(float(t_a_frames[i]))
                tb_val = run_b.time_at_dist(s_a)
                if tb_val is None:
                    tb_val = run_b.t_lap_start if s_a <= run_b.d_min else run_b.t_lap_end
                    bf_list[i] = s_a > run_b.d_max
                last_tb = max(last_tb, tb_val)
                tb_list[i] = last_tb
            t_b_frames = tb_list
            b_finished_flags = bf_list
        else:
            raw_tb = t_b0 + (t_a_frames - t_a0)
            b_finished_flags = raw_tb > (run_b.t_lap_end + 0.08)
            if run_b.clips:
                b_first = run_b.clips[0]
                b_last = run_b.clips[-1]
                b_min_t = float(b_first["start_run_t"]) - max(0.0, float(b_first["clip_pts_start"]))
                b_last_rel = str((b_last.get("files") or {}).get("front") or b_last.get("relpath") or "").replace("\\", "/")
                b_last_dur = clip_durations.get(b_last_rel)
                b_max_t = (
                    float(b_last["start_run_t"]) + max(0.0, b_last_dur - float(b_last["clip_pts_start"]))
                    if b_last_dur is not None
                    else float(b_last["end_run_t"]) + 2.0
                )
                t_b_frames = np.clip(raw_tb, b_min_t, max(b_min_t, b_max_t))
            else:
                t_b_frames = raw_tb

    # --- 4. Determine destination path & build camera panel streams ---
    if output_path is not None:
        out_path = Path(output_path).resolve()
    else:
        exports_dir = raceapp_dir / "exports"
        exports_dir.mkdir(parents=True, exist_ok=True)
        seg_part = f"_{_slug_part(segment_id)}" if segment_id else ""
        if layout == "compare_ab" and run_b is not None:
            fname = f"{_slug_part(run_id)}_vs_{_slug_part(run_b.run_id)}_{compare_sync}_{units}{seg_part}.mp4"
        else:
            fname = f"{_slug_part(run_id)}_{layout}_{units}{seg_part}.mp4"
        out_path = (exports_dir / fname).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    fonts = _FontBook()
    readers: list[_CameraClipReader] = []
    panel_specs: list[tuple[_CameraClipReader, int, int, int, int, str]] = []
    half_w = W // 2

    emit("decode", 4.0, f"Opening synchronized camera streams ({layout}, {W}×{H} @ {fps_int} fps, {norm_quality})…")

    tv_g = qspec["three_views_geom"]
    fv_g = qspec["four_views_geom"]
    cm_g = qspec["compare_geom"]

    if layout == "three_views":
        front_h, div_h, side_h = tv_g["front_h"], tv_g["div_h"], tv_g["side_h"]
        side_y = front_h + div_h
        left_cam, right_cam, side_mirror = _resolve_side_cameras(ev_dir, run_a.clips, side_cameras)
        r_front = _CameraClipReader(
            ev_dir, run_a.clips, "front", (W, front_h),
            _camera_filter("front", W, front_h, top_crop=0.33, bottom_crop=0.14, sws_flags=sws_flags),
            fps_int, t_a_frames, clip_durations, fonts, ui_scale, sws_flags=sws_flags,
        )
        r_left = _CameraClipReader(
            ev_dir, run_a.clips, left_cam, (half_w, side_h),
            _camera_filter(left_cam, half_w, side_h, top_crop=0.33, bottom_crop=0.0, mirror=side_mirror, sws_flags=sws_flags),
            fps_int, t_a_frames, clip_durations, fonts, ui_scale, sws_flags=sws_flags,
        )
        r_right = _CameraClipReader(
            ev_dir, run_a.clips, right_cam, (half_w, side_h),
            _camera_filter(right_cam, half_w, side_h, top_crop=0.33, bottom_crop=0.0, mirror=side_mirror, sws_flags=sws_flags),
            fps_int, t_a_frames, clip_durations, fonts, ui_scale, sws_flags=sws_flags,
        )
        readers = [r_front, r_left, r_right]
        panel_specs = [
            (r_front, 0, 0, W, front_h, "A"),
            (r_left, 0, side_y, half_w, side_h, "A"),
            (r_right, half_w, side_y, half_w, side_h, "A"),
        ]
    elif layout == "four_views":
        front_h, div_h, side_h, rear_h = fv_g["front_h"], fv_g["div_h"], fv_g["side_h"], fv_g["rear_h"]
        side_y = front_h + div_h
        rear_y = side_y + side_h + div_h
        left_cam, right_cam, side_mirror = _resolve_side_cameras(ev_dir, run_a.clips, side_cameras)
        rear_lens = _load_rear_lens(ev_dir)
        r_front = _CameraClipReader(
            ev_dir, run_a.clips, "front", (W, front_h),
            _camera_filter("front", W, front_h, top_crop=0.35, bottom_crop=0.21, sws_flags=sws_flags),
            fps_int, t_a_frames, clip_durations, fonts, ui_scale, sws_flags=sws_flags,
        )
        r_left = _CameraClipReader(
            ev_dir, run_a.clips, left_cam, (half_w, side_h),
            _camera_filter(left_cam, half_w, side_h, top_crop=0.36, bottom_crop=0.06, mirror=side_mirror, sws_flags=sws_flags),
            fps_int, t_a_frames, clip_durations, fonts, ui_scale, sws_flags=sws_flags,
        )
        r_right = _CameraClipReader(
            ev_dir, run_a.clips, right_cam, (half_w, side_h),
            _camera_filter(right_cam, half_w, side_h, top_crop=0.36, bottom_crop=0.06, mirror=side_mirror, sws_flags=sws_flags),
            fps_int, t_a_frames, clip_durations, fonts, ui_scale, sws_flags=sws_flags,
        )
        r_back = _CameraClipReader(
            ev_dir, run_a.clips, "back", (W, rear_h),
            _camera_filter("back", W, rear_h, rear_lens=rear_lens, sws_flags=sws_flags, v360_interp=v360_interp),
            fps_int, t_a_frames, clip_durations, fonts, ui_scale, sws_flags=sws_flags,
            label_if_missing="REAR CAMERA UNAVAILABLE",
        )
        readers = [r_front, r_left, r_right, r_back]
        panel_specs = [
            (r_front, 0, 0, W, front_h, "A"),
            (r_left, 0, side_y, half_w, side_h, "A"),
            (r_right, half_w, side_y, half_w, side_h, "A"),
            (r_back, 0, rear_y, W, rear_h, "A"),
        ]
    elif layout == "front_hud":
        r_front = _CameraClipReader(
            ev_dir, run_a.clips, "front", (W, H),
            _camera_filter("front", W, H, top_crop=0.09, bottom_crop=0.04, sws_flags=sws_flags),
            fps_int, t_a_frames, clip_durations, fonts, ui_scale, sws_flags=sws_flags,
        )
        readers = [r_front]
        panel_specs = [(r_front, 0, 0, W, H, "A")]
    else:  # compare_ab
        assert run_b is not None and t_b_frames is not None
        header_h, cam_h = cm_g["header_h"], cm_g["cam_h"]
        r_a = _CameraClipReader(
            ev_dir, run_a.clips, "front", (half_w, cam_h),
            _camera_filter("front", half_w, cam_h, top_crop=0.14, bottom_crop=0.06, sws_flags=sws_flags),
            fps_int, t_a_frames, clip_durations, fonts, ui_scale, sws_flags=sws_flags,
        )
        r_b = _CameraClipReader(
            ev_dir, run_b.clips, "front", (half_w, cam_h),
            _camera_filter("front", half_w, cam_h, top_crop=0.14, bottom_crop=0.06, sws_flags=sws_flags),
            fps_int, t_b_frames, clip_durations, fonts, ui_scale, sws_flags=sws_flags,
        )
        readers = [r_a, r_b]
        panel_specs = [
            (r_a, 0, header_h, half_w, cam_h, "A"),
            (r_b, half_w, header_h, half_w, cam_h, "B"),
        ]

    # --- 5. Pre-render static Hi-DPI maps & chrome ---
    full_map: _FullCourseMapRenderer | None = None
    zoom_map: _TrackingZoomMapRenderer | None = None
    compare_mini_map: _FullCourseMapRenderer | None = None
    compare_header_rgb: np.ndarray | None = None
    rear_badge_patch: Image.Image | None = None
    b_finished_patch: Image.Image | None = None

    if layout in ("three_views", "four_views", "front_hud"):
        if include_maps:
            map_h_cap = 132 if layout == "four_views" else 148
            zoom_px = 172 if layout == "four_views" else 192
            full_map = _FullCourseMapRenderer(bundle, fonts, units, ui_scale=ui_scale, max_w_720=340, max_h_720=map_h_cap)
            zoom_map = _TrackingZoomMapRenderer(bundle, fonts, units, ui_scale=ui_scale, box_px_720=zoom_px, field_m=35.0)
        if layout == "four_views":
            rb_w, rb_h = _sc(152, ui_scale), _sc(26, ui_scale)
            rear_badge_patch = Image.new("RGBA", (rb_w, rb_h), (0, 0, 0, 0))
            rd = ImageDraw.Draw(rear_badge_patch)
            rd.rounded_rectangle(
                (0, 0, rb_w - 1, rb_h - 1),
                radius=_sc(5, ui_scale),
                fill=(8, 15, 24, 178),
                outline=(230, 245, 250, 95),
                width=max(1, int(round(ui_scale * 0.85))),
            )
            _draw_text(rd, (rb_w * 0.5, rb_h * 0.5), "REAR · RECTIFIED", fonts.get(_sc(11, ui_scale), bold=True), fill=(214, 232, 244), stroke_width=0)
    else:
        assert run_b is not None
        compare_header_rgb = _draw_compare_header_static(
            W, cm_g["header_h"], fonts, ui_scale, run_a, run_b, compare_sync, sync_label, seg_label
        )
        if include_maps:
            compare_mini_map = _FullCourseMapRenderer(
                bundle,
                fonts,
                units,
                ui_scale=ui_scale,
                max_w_720=424,
                max_h_720=142,
                show_footer=False,
                show_grid=False,
                show_segment_pill=False,
                bg_fill=(13, 21, 33, 235),
            )
        bf_w, bf_h = _sc(136, ui_scale), _sc(28, ui_scale)
        b_finished_patch = Image.new("RGBA", (bf_w, bf_h), (0, 0, 0, 0))
        bd = ImageDraw.Draw(b_finished_patch)
        bd.rounded_rectangle(
            (0, 0, bf_w - 1, bf_h - 1),
            radius=_sc(6, ui_scale),
            fill=(245, 158, 11, 232),
            outline=(8, 17, 26, 200),
            width=max(1, int(round(ui_scale * 0.85))),
        )
        _draw_text(bd, (bf_w * 0.5, bf_h * 0.5), "B FINISHED", fonts.get(_sc(13, ui_scale), bold=True), fill=(9, 14, 22), stroke_width=0)

    # --- 6. Spawn H.264 encoder to atomic temporary file in destination directory ---
    fd, tmp_name = tempfile.mkstemp(dir=str(out_path.parent), prefix=f".{out_path.stem}_", suffix=".mp4")
    os.close(fd)
    tmp_path = Path(tmp_name)

    ff = _get_ffmpeg_exe()
    enc_cmd = [
        ff,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{W}x{H}",
        "-r",
        str(fps_int),
        "-i",
        "pipe:0",
        "-an",
        "-c:v",
        "libx264",
        "-profile:v",
        "high",
        "-preset",
        str(qspec["preset"]),
        "-crf",
        str(qspec["crf"]),
        "-threads",
        "8",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(tmp_path),
    ]
    enc_err: list[bytes] = []
    encoder = subprocess.Popen(enc_cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)

    def _drain_enc(stderr_pipe: Any, sink: list[bytes]) -> None:
        try:
            while True:
                data = stderr_pipe.read(4096)
                if not data:
                    break
                sink.append(data)
        except Exception:
            pass

    enc_err_thread = threading.Thread(target=_drain_enc, args=(encoder.stderr, enc_err), daemon=True)
    enc_err_thread.start()

    canvas = np.zeros((H, W, 3), dtype=np.uint8)
    if compare_header_rgb is not None:
        canvas[0 : cm_g["header_h"], 0:W] = compare_header_rgb
    is_best_run = bool(run_a.summary.get("is_best")) or (bundle.get("best_clean_run_id") == run_id)

    emit("render", 6.0, f"Compositing {total_frames} frames ({total_frames / fps_int:.1f}s @ {W}×{H} {fps_int} fps)…")
    t_loop_start = time.perf_counter()

    # Precompute scaled anchor Y coordinates for clean layout alignment
    tv_front_h, tv_div_h = tv_g["front_h"], tv_g["div_h"]
    tv_side_y = tv_front_h + tv_div_h
    fv_front_h, fv_div_h, fv_side_h = fv_g["front_h"], fv_g["div_h"], fv_g["side_h"]
    fv_side_y = fv_front_h + fv_div_h
    fv_rear_y = fv_side_y + fv_side_h + fv_div_h
    cm_header_h, cm_cam_h, cm_deck_h, cm_seam_w = cm_g["header_h"], cm_g["cam_h"], cm_g["deck_h"], cm_g["seam_w"]
    cm_deck_y = cm_header_h + cm_cam_h
    cm_accent_h = max(2, _sc(2.5, ui_scale))
    cm_seam_half = cm_seam_w // 2

    try:
        assert encoder.stdin is not None
        for i in range(total_frames):
            t_a = float(t_a_frames[i])
            t_b = float(t_b_frames[i]) if t_b_frames is not None else t_a

            # 6a. Blit synchronized camera panels into reusable RGB canvas
            for reader, px, py, pw, ph, tag in panel_specs:
                frame = reader.read_at(t_a if tag == "A" else t_b)
                canvas[py : py + ph, px : px + pw] = frame

            # Clean dividers & accents
            if layout == "three_views":
                canvas[tv_front_h : tv_front_h + tv_div_h, :] = 10
            elif layout == "four_views":
                canvas[fv_front_h : fv_front_h + fv_div_h, :] = 10
                canvas[fv_side_y + fv_side_h : fv_rear_y, :] = 10
            elif layout == "compare_ab":
                canvas[cm_header_h:cm_deck_y, half_w - cm_seam_half : half_w + cm_seam_half] = 10
                canvas[cm_header_h : cm_header_h + cm_accent_h, 0 : half_w - cm_seam_half] = COL_CYAN_BRIGHT
                canvas[cm_header_h : cm_header_h + cm_accent_h, half_w + cm_seam_half : W] = COL_AMBER

            # 6b. Sample fused telemetry + 0.8s G-comet trails (Gaussian kernel-smoothed, full frame rate)
            snap_a = run_a.sample_at_time(t_a)
            trail_a = run_a.g_trail_at_time(t_a, window_s=0.8)
            snap_b = run_b.sample_at_time(t_b) if run_b is not None else None

            dt_vs_ref: float | None = None
            if run_b is not None:
                dt_vs_ref = _delta_at_dist(run_a, run_b, snap_a["s_m"], anchor_m)
            elif snap_a.get("cum_delta_best_s") is not None and not is_best_run:
                dt_vs_ref = snap_a["cum_delta_best_s"]

            # 6c. Composite Hi-DPI motorsport overlays (ROI-only blitting)
            if layout == "three_views":
                if full_map is not None and full_map.valid:
                    _alpha_blit(canvas, full_map.render_frame(snap_a, snap_b=snap_b), _sc(12, ui_scale), _sc(10, ui_scale))
                if zoom_map is not None:
                    _alpha_blit(canvas, zoom_map.render_frame(snap_a, ghost_snap=snap_b), W - zoom_map.patch_w - _sc(12, ui_scale), _sc(10, ui_scale))
                _draw_multiview_center_hud(
                    canvas, fonts, ui_scale, units, snap_a, trail_a,
                    wheel_cy=tv_front_h - _sc(70, ui_scale), wheel_r_720=54.0,
                    g_cy=tv_side_y + _sc(148, ui_scale), g_r_720=76.0,
                    g_val_y=tv_side_y + _sc(32, ui_scale), latlon_y=H - _sc(26, ui_scale),
                )
                _draw_clock_delta_pill(
                    canvas, fonts, ui_scale, run_a.label, t_a, run_a.t_lap_start, run_a.t_lap_end,
                    dt_vs_ref, ref_tag, is_best_run,
                )
            elif layout == "four_views":
                if full_map is not None and full_map.valid:
                    _alpha_blit(canvas, full_map.render_frame(snap_a, snap_b=snap_b), _sc(12, ui_scale), _sc(8, ui_scale))
                if zoom_map is not None:
                    _alpha_blit(canvas, zoom_map.render_frame(snap_a, ghost_snap=snap_b), W - zoom_map.patch_w - _sc(12, ui_scale), _sc(8, ui_scale))
                _draw_multiview_center_hud(
                    canvas, fonts, ui_scale, units, snap_a, trail_a,
                    wheel_cy=fv_front_h - _sc(60, ui_scale), wheel_r_720=46.0,
                    g_cy=fv_side_y + _sc(128, ui_scale), g_r_720=66.0,
                    g_val_y=fv_side_y + _sc(30, ui_scale), latlon_y=fv_side_y + fv_side_h - _sc(20, ui_scale),
                )
                if rear_badge_patch is not None:
                    _alpha_blit(canvas, rear_badge_patch, _sc(14, ui_scale), fv_rear_y + _sc(12, ui_scale))
                _draw_clock_delta_pill(
                    canvas, fonts, ui_scale, run_a.label, t_a, run_a.t_lap_start, run_a.t_lap_end,
                    dt_vs_ref, ref_tag, is_best_run,
                )
            elif layout == "front_hud":
                if full_map is not None and full_map.valid:
                    _alpha_blit(canvas, full_map.render_frame(snap_a, snap_b=snap_b), _sc(14, ui_scale), _sc(12, ui_scale))
                if zoom_map is not None:
                    _alpha_blit(canvas, zoom_map.render_frame(snap_a, ghost_snap=snap_b), W - zoom_map.patch_w - _sc(14, ui_scale), _sc(12, ui_scale))
                _draw_front_hud_bar(
                    canvas, fonts, ui_scale, units, snap_a, trail_a,
                    run_a.label, t_a, run_a.t_lap_start, run_a.t_lap_end,
                    dt_vs_ref, ref_tag, is_best_run,
                )
            else:  # compare_ab
                assert run_b is not None and snap_b is not None
                trail_b = run_b.g_trail_at_time(t_b, window_s=0.8)
                if b_finished_flags is not None and bool(b_finished_flags[i]) and b_finished_patch is not None:
                    _alpha_blit(canvas, b_finished_patch, W - b_finished_patch.width - _sc(14, ui_scale), cm_header_h + _sc(14, ui_scale))
                gap_m = float(snap_b["s_m"] - snap_a["s_m"]) if compare_sync == "ghost" else 0.0
                deck_rgb = _draw_compare_bottom_deck(
                    W, cm_deck_h, fonts, ui_scale, units, snap_a, trail_a, snap_b, trail_b,
                    dt_vs_ref, gap_m, compare_sync, t_a - run_a.t_lap_start,
                    compare_mini_map, anchor_m,
                )
                canvas[cm_deck_y : cm_deck_y + cm_deck_h, 0:W] = deck_rgb

            # 6d. Stream raw RGB frame straight into libx264 encoder stdin
            encoder.stdin.write(memoryview(canvas))

            if (i + 1) % 18 == 0 or i + 1 == total_frames:
                frac = (i + 1) / float(total_frames)
                pct = 6.0 + frac * 89.0
                dt_loop = max(1e-3, time.perf_counter() - t_loop_start)
                live_fps = (i + 1) / dt_loop
                emit("render", pct, f"Compositing frame {i + 1}/{total_frames} ({live_fps:.1f} fps)…")

        emit("finalize", 96.0, "Finalizing H.264 MP4 faststart container…")
        encoder.stdin.close()
        rc = encoder.wait()
        enc_err_thread.join(timeout=3.0)
        if rc != 0:
            err_txt = b"".join(enc_err).decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"FFmpeg MP4 encoding failed (exit {rc}): {err_txt}")

        os.replace(tmp_path, out_path)
    except BaseException:
        try:
            if encoder.stdin and not encoder.stdin.closed:
                encoder.stdin.close()
        except Exception:
            pass
        try:
            if encoder.poll() is None:
                encoder.kill()
                encoder.wait(timeout=2.0)
        except Exception:
            pass
        tmp_path.unlink(missing_ok=True)
        raise
    finally:
        for r in readers:
            r.close()
        enc_err_thread.join(timeout=1.5)

    size_bytes = int(out_path.stat().st_size)
    duration_s = round(total_frames / float(fps_int), 3)
    try:
        relpath = out_path.relative_to(ev_dir).as_posix()
    except ValueError:
        relpath = out_path.name

    elapsed_wall = time.perf_counter() - t_wall_start
    emit(
        "done",
        100.0,
        f"Exported {out_path.name} ({W}×{H} {fps_int}fps, {size_bytes / (1024 * 1024):.1f} MB) in {elapsed_wall:.1f}s",
    )
    return {
        "output_path": str(out_path),
        "relpath": relpath,
        "filename": out_path.name,
        "size_bytes": size_bytes,
        "duration_s": duration_s,
        "width": W,
        "height": H,
        "fps": fps_int,
        "layout": layout,
        "units": units,
        "quality": norm_quality,
    }


__all__ = ["VALID_QUALITIES", "render_run_video"]
