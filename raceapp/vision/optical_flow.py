"""Measured image correspondences, independent of the car and cone reconstruction.

Cache pixel measurements, never an inferred attitude or distance. Media time
remains the container PTS. No pair straddles two source files.
"""

from __future__ import annotations

import hashlib
import json
import threading
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from .calibration import BACK_LENS_DEFAULT, MODEL3_SPECS
from .detector import _decode_frames

WIDTH, HEIGHT = 905, 586
# Rectify the rear camera into a level virtual pinhole. Keep the horizon
# high enough to see the road without sampling the bumper at the bottom.
REAR_FOCAL = 0.47
REAR_HORIZON = 0.30
REAR_PITCH = np.deg2rad(MODEL3_SPECS["cameras"]["back"]["pitch_deg"])
# Good corners must span a range of depths. A single feature-rich cone or
# line of trees otherwise crowds out nearly all the pavement measurements.
_BANDS = {
    "front": ((0.29, 0.53, 90), (0.53, 0.63, 120), (0.63, 0.74, 100), (0.74, 0.915, 100)),
    "back": ((0.19, 0.34, 115), (0.34, 0.435, 145), (0.435, 0.535, 130), (0.535, 0.72, 110)),
}
_PIXEL_SCALE = 32.0


@lru_cache(maxsize=4)
def _rear_rays(focal, center_x, center_y):
    yy, xx = np.mgrid[0:HEIGHT, 0:WIDTH]
    x = (xx - WIDTH * 0.5) / (REAR_FOCAL * WIDTH)
    y = (yy - HEIGHT * REAR_HORIZON) / (REAR_FOCAL * WIDTH)
    c, s = np.cos(REAR_PITCH), np.sin(REAR_PITCH)
    down, forward = y * c + s, c - y * s
    r = np.hypot(x, down)
    scale = WIDTH * focal * np.arctan2(r, forward) / np.maximum(r, 1e-9)
    u = (WIDTH * center_x + scale * x).astype(np.float32)
    v = (HEIGHT * center_y + scale * down).astype(np.float32)
    return cv2.convertMaps(u, v, cv2.CV_16SC2)


def _correspondences(prev, current, bands):
    seeds = []
    for lo, hi, n in bands:
        a, b = round(lo * HEIGHT), round(hi * HEIGHT)
        corners = cv2.goodFeaturesToTrack(prev[a:b], n, 0.003, 10, blockSize=5)
        if corners is not None:
            corners[:, :, 1] += a
            seeds.append(corners)
    if not seeds:
        return np.empty((0, 4), np.int16)
    pts = np.concatenate(seeds)
    options = dict(
        winSize=(19, 19), maxLevel=3, criteria=(cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 20, 0.01)
    )
    end, good, cost = cv2.calcOpticalFlowPyrLK(prev, current, pts, None, **options)
    back, back_good, _ = cv2.calcOpticalFlowPyrLK(current, prev, end, None, **options)
    roundtrip = np.linalg.norm((back - pts)[:, 0, :], axis=1)
    ok = (good.ravel() != 0) & (back_good.ravel() != 0) & (roundtrip < 0.75) & (cost.ravel() < 20)
    ok &= ((end[:, 0, :] > 1) & (end[:, 0, :] < [WIDTH - 2, HEIGHT - 2])).all(1)
    edges = np.column_stack([pts[ok, 0, :], end[ok, 0, :]])
    return np.rint(edges * _PIXEL_SCALE).astype(np.int16)


def read_flow(
    event_dir: Path,
    cache: Path,
    relpath: str,
    camera: str,
    start: float,
    end: float,
    back_lens: dict | None = None,
):
    """Return PTS, row offsets and matched (u0,v0,u1,v1) pixel coordinates.

    Rows offsets[i]:offsets[i+1] refer to the exposure ending at pts[i].
    """
    src = event_dir / relpath
    stat = src.stat()
    lens = (back_lens or BACK_LENS_DEFAULT) if camera == "back" else None
    signature = ["LK1", relpath, stat.st_size, stat.st_mtime_ns, camera, lens, WIDTH, HEIGHT, _BANDS[camera]]
    key = hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()[:24]
    path = cache / f"flow_{key}.npz"
    if path.is_file():
        try:
            with np.load(path, allow_pickle=False) as z:
                lo, hi = z["bounds"]
                if lo <= start + 0.001 and hi >= end - 0.001:
                    return z["pts"], z["offsets"], z["pairs"].astype(float) / _PIXEL_SCALE
                start, end = min(lo, start), max(hi, end)
        except (OSError, ValueError, KeyError):
            pass
    remap = None
    if lens:
        w, h = lens["image_size_px"]
        cx, cy = lens["center_px"]
        remap = _rear_rays(lens["focal_length_px"] / w, cx / w, cy / h)
    previous = None

    def measure(frame):
        nonlocal previous
        if remap:
            frame = cv2.remap(frame, *remap, cv2.INTER_LINEAR)
        result = (
            _correspondences(previous, frame, _BANDS[camera])
            if previous is not None
            else np.empty((0, 4), np.int16)
        )
        previous = frame
        return result

    # Cover subsequent changes to a timing gate without decoding the same interval twice.
    lo, hi = max(0.0, start - 2.0), end + 2.0
    samples = _decode_frames(src, lo, hi, WIDTH, HEIGHT, stride=1, threads=3, consume=measure, grey=True)
    pts = np.asarray([t for t, _ in samples])
    offsets = np.cumsum([0] + [len(points) for _, points in samples], dtype=np.int64)
    pairs = np.vstack([points for _, points in samples]) if samples else np.empty((0, 4), np.int16)
    if len(samples) > 1:
        cache.mkdir(exist_ok=True, parents=True)
        tmp = path.with_suffix(f".{threading.get_ident()}.tmp.npz")
        try:
            np.savez_compressed(tmp, pts=pts, offsets=offsets, pairs=pairs, bounds=[lo, hi])
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
    return pts, offsets, pairs.astype(float) / _PIXEL_SCALE
