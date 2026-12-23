"""Independent rear-view height check for close markers.

A tight pass can disturb a cone. Rejecting negative modeled margins would
hide precisely those cases. Instead check the actual camera looking back,
and keep suspect *post*-pass observations out of the stationary map.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np

from raceapp.media import native_frames
from raceapp.telemetry.exposures import camera_clock

from .calibration import MODEL3_SPECS


def _rear_vertical(x, y, roll, pitch, lens):
    """Project the base and top of a vertical marker into the raw equidistant view."""
    center = MODEL3_SPECS["roll_center_m"]
    cam = {**MODEL3_SPECS["cameras"]["back"], **lens.get("mount", {})}
    z = center - np.array([0.0, MODEL3_SPECS["cone_height_m"]])
    # Undo body pitch and bank in forward, right, down coordinates.
    c, s = np.cos(pitch), np.sin(pitch)
    x, z = c * x - s * z, c * z + s * x
    c, s = np.cos(roll), np.sin(roll)
    y, z = c * y + s * z, c * z - s * y
    dx, dy, down = x - cam["x_m"], y - cam["y_m"], z - center + cam["z_m"]
    yaw, pitch, bank = np.deg2rad([cam["yaw_deg"], cam["pitch_deg"], cam.get("bank_deg", 0.)])
    rear = np.cos(yaw) * dx + np.sin(yaw) * dy
    side = np.cos(yaw) * dy - np.sin(yaw) * dx
    forward = np.cos(pitch) * rear - np.sin(pitch) * down
    low = np.sin(pitch) * rear + np.cos(pitch) * down
    across = np.cos(bank) * side + np.sin(bank) * low
    vertical = np.cos(bank) * low - np.sin(bank) * side
    r = np.hypot(across, vertical)
    scale = lens["focal_length_px"] * np.arctan2(r, forward) / np.maximum(r, 0.0001)
    return np.column_stack([lens["center_px"][0] + across * scale, lens["center_px"][1] + vertical * scale])


def _height(image, base, tip):
    """Length of a contiguous upright silhouette, in nominal cone heights.

    Rectify gravity at this part of the fisheye image. Allow the adjacent
    pointer to touch the cone. A wide bounding box may contain both.
    """
    v = tip - base
    if np.linalg.norm(v) < 16.0:
        return None
    across = np.array([-v[1], v[0]])
    q = 48
    p = base - 1.20 * across + 1.62 * v
    transform = np.column_stack([across / q, -v / q, p])
    patch = cv2.warpAffine(
        image,
        transform,
        (116, 109),
        flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(255, 255, 255),
    )
    blue, green, red = cv2.split(patch)
    orange = (red > 1.19 * cv2.max(green, blue) + 3.0) & (red > 43)
    if orange.sum() < 0.06 * q * q:
        return None
    # A backlit cone has a dark stem attached to an orange base. Thin
    # pavement seams and unrelated shadows must not create a stem.
    shadow = np.uint8(cv2.max(red, cv2.max(green, blue)) < 95)
    shadow = cv2.morphologyEx(shadow, cv2.MORPH_OPEN, np.ones((4, 4), "uint8"))
    labels = cv2.connectedComponents(cv2.max(np.uint8(orange), shadow))[1]
    mask = np.isin(labels, np.unique(labels[orange])).astype("uint8")
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((4, 2), "uint8"))
    rows = np.arange(1, len(mask) + 1)[:, None]
    longest = (rows - np.maximum.accumulate(rows * (1 - mask), axis=0)).max(0)
    # Several neighbouring columns must support the same height.
    return float(np.percentile(longest, 97) / q)


def _check(root, run, tr, site, passage, lens, used=()):
    axle = passage.get("front_axle_time_s")
    if axle is None:
        return None
    t = tr["t_s"]
    h = tr["heading_rad"]
    de, dn = site[0] - tr["east_m"], site[1] - tr["north_m"]
    x = de * np.sin(h) + dn * np.cos(h)
    y = de * np.cos(h) - dn * np.sin(h)
    # The cone should be well clear of the bumper and still resolve to
    # several dozen pixels. Never combine visits or straddle a recording gap.
    take = (t > axle) & (t < axle + 1.5) & (x < -7.0) & (x > -11.0) & (abs(y) < 5.0)
    indices = np.flatnonzero(take)
    if len(indices) < 3:
        return None
    i, j = indices[0], indices[-1]
    clip = next((c for c in run["clips"] if c["start_run_t"] <= t[i] and c["end_run_t"] >= t[j]), None)
    if not clip or "back" not in clip["files"] or np.any(np.diff(t[i : j + 1]) > 0.12):
        return None
    path = clip["files"]["back"]
    if not (root / path).is_file():
        return None
    clock = camera_clock(root, clip, "back", tr)
    if not clock.counter_aligned:
        return None
    start, end = clock.to_media(t[i]) - 0.016, clock.to_media(t[j]) + 0.016
    width, height = lens["image_size_px"]
    observations = []
    for pts, img in native_frames(
        root / path, start, end, f"scale={width}:{height}", (height, width, 3), "bgr24", 2
    ):
        stamp = clock.to_run(pts)
        k = int(np.argmin(abs(t - stamp)))
        # The height check needs a different exposure from the base annotation.
        if k in used or abs(t[k] - stamp) > 0.01 or not take[k]:
            continue
        base, tip = _rear_vertical(x[k], y[k], tr["roll_rad"][k], tr["pitch_rad"][k], lens)
        value = _height(img, base, tip)
        if value is not None:
            observations.append((pts, value))
    if len(observations) < 3:
        return None
    heights = np.array([v for _, v in observations])
    check = bool(np.mean(heights < 0.93) >= 0.7)
    mid = np.median(heights)
    sample = observations[int(np.argmin(abs(heights - mid)))][0]
    return dict(
        cone_id=passage["cone_id"],
        camera="back",
        relpath=path,
        pts_s=sample,
        exposures=len(observations),
        height_ratio=round(float(mid), 3),
        review=check,
    )


def review(root, runs, poses, sites, clearances, cone_obs, lens):
    """Return camera evidence and reject static assumptions only on supported short views."""
    locations = {c["id"]: (c["x"], c["y"]) for c in sites}
    jobs = []
    fitted = {}
    for run in runs:
        rid = run["run_id"]
        for view in cone_obs["runs"][rid]:
            if view["cam"] == "back":
                fitted.setdefault((rid, view["cone_id"]), set()).add(view["sample_idx"])
        for p in clearances[rid]["tightest_passes"]:
            if p["hit_risk"] == "high":
                jobs.append((run, p))

    def worker(job):
        run, p = job
        rid, cid = run["run_id"], p["cone_id"]
        return _check(root, run, poses[rid], locations[cid], p, lens, fitted.get((rid, cid), ()))

    checks = {}
    with ThreadPoolExecutor(max_workers=5) as pool:
        for (run, p), item in zip(jobs, pool.map(worker, jobs)):
            if item is None:
                continue
            rid = run["run_id"]
            checks.setdefault(rid, []).append(item)
            if item["review"]:
                axle = p["front_axle_time_s"]

                def stationary(v, cid=p["cone_id"], axle=axle):
                    return not (v["cone_id"] == cid and 0 <= v["t_s"] - axle < 1.5)

                # Keep the approach. An airborne base cannot establish
                # stationary position, or its own pre-pass clearance.
                sv = clearances[rid]["side_cam_verified"]
                sv[:] = [v for v in sv if stationary(v)]
                views = cone_obs["runs"][rid]
                prior = len(views)
                views[:] = [v for v in views if stationary(v)]
                item["withheld"] = prior - len(views)
    return dict(candidates=len(jobs), evaluated=sum(map(len, checks.values())), runs=checks)
