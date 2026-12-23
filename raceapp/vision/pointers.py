"""Recover lying direction markers from calibrated, short side silhouettes."""

from __future__ import annotations

import numpy as np
from scipy.ndimage import gaussian_filter1d
from scipy.signal import find_peaks
from scipy.spatial import cKDTree


def _fan(delta, distance, runs, cameras, exposures, axis, at_base):
    """Follow observed density peaks outwards. Do not extrapolate count or spacing."""
    # A pointer is up to half a metre long. Near the car the detected
    # centre is sensitive to whether the dark base is visible.
    # Use the distant silhouettes to determine the line. A 10 cm
    # base error next to the upright would otherwise extrapolate to
    # nearly two metres at the outside of a row.
    use = (distance > 1.25) & (distance < 11.0) & (delta @ axis > 0.84 * distance)
    if use.sum() < 24:
        return []
    axis = np.median(delta[use] / distance[use, None], axis=0)
    if np.linalg.norm(axis) < 0.8:
        return []
    axis /= np.linalg.norm(axis)
    along = delta @ axis
    lat = delta @ np.array([-axis[1], axis[0]])
    possible = (along > 1.25) & (distance < 11.0) & (abs(lat) < 1.50)
    bins = np.arange(0.0, 12.05, 0.05)
    hist = gaussian_filter1d(np.histogram(distance[possible], bins)[0].astype(float), 4)
    peaks = find_peaks(hist, distance=23, prominence=0.8)[0]
    out = []
    prev = 0.50
    seen = set()
    for i in peaks:
        d = bins[i] + 0.025
        if d - prev > 3.4:
            break
        good = possible & (abs(distance - d) < 0.55)
        if good.sum() < 12 or len(set(runs[good])) < 3 or len(set(cameras[good])) < 2:
            continue
        frames = {exposures[j] for j in np.flatnonzero(good)}
        if seen and len({k[0] for k in seen & frames}) < 3:
            continue
        points = delta[good]
        center = np.median(points, axis=0)
        if np.linalg.norm(center) < prev + 1.10:
            continue
        # If there is an upright here, this is a second apex, not a
        # continuation. Short detections of its base are common at range.
        if at_base(center):
            break
        out.append((center, len(set(runs[good]))))
        prev = d
        seen = frames
    return out if len(out) >= 2 else []


def recover_pointers(cones, low, samples):
    """Return one record per supported prone cone, relative to its upright.

    Offset points from the upright to the observed orange centre. Rotation
    points the narrow tip towards the upright. Relative offsets survive
    datum shifts during the final adjustment.
    """
    if not low or not cones:
        return
    from collections import defaultdict

    visible = defaultdict(set)
    for s in samples:
        if "cone_id" in s.detection:
            visible[s.detection["cone_id"]].add((s.rid, s.camera, s.detection["sample_idx"]))
    xy = np.asarray([r[:2] for r in low])
    runs = np.array([r[2] for r in low])
    cameras = np.array([r[3] for r in low])
    uprights = np.asarray([(c["x"], c["y"]) for c in cones])
    tree = cKDTree(xy)
    known = cKDTree(uprights)
    for c, origin in zip(cones, uprights):
        indices = np.asarray(tree.query_ball_point(origin, 11.0), dtype=int)
        delta = xy[indices] - origin
        distance = np.linalg.norm(delta, axis=1)
        near = (distance > 0.28) & (distance < 0.83)
        r = runs[indices]
        exposures = [low[j][2:] for j in indices]
        paired = np.array([e in visible[c["id"]] for e in exposures], bool)
        if len(set(r[near & paired])) < 3:
            continue
        # Use frames which resolve *both* items. A low estimate of the
        # upright's height by itself cannot create a horizontal cone.
        support_all = len(set(r[near]))
        if (near & paired).sum() >= 9:
            near &= paired
        supporters = set(r[near])
        if len(supporters) < 3 or near.sum() < 9:
            continue
        # Give each run one direction vote, regardless of its speed.
        per_run = np.array([np.median(delta[near & (r == key)], axis=0) for key in sorted(supporters)])
        mean = (per_run / np.maximum(0.01, np.linalg.norm(per_run, axis=1))[:, None]).mean(0)
        coherence = np.linalg.norm(mean)
        if coherence < 0.50:
            continue
        axis = mean / coherence
        if "row" in c:
            row = np.array([q for q, k in zip(uprights, cones) if k.get("row") == c["row"]])
            along = np.linalg.svd(row - row.mean(0), full_matrices=False)[2][0]
            normal = np.array([-along[1], along[0]])
            axis = normal if normal @ axis > 0 else -normal
        elif coherence < 0.77:
            continue
        head = c.get("pointer_dir_rad")
        if head is not None and axis @ [np.sin(head), np.cos(head)] < 0.5:
            continue
        # A front vote or a substantial separately resolved silhouette
        # is needed to reject truncated bases of an ordinary upright.
        if head is None and (np.median(distance[near]) < 0.40 or support_all < 0.55 * c["support_runs"]):
            continue
        fan = _fan(
            delta,
            distance,
            r,
            cameras[indices],
            exposures,
            axis,
            lambda v, origin=origin: known.query(origin + v)[0] < 0.78,
        )
        if fan:
            vectors = np.array([p / np.linalg.norm(p) for p, _ in fan])
            axis = np.mean(vectors, axis=0)
            axis /= np.linalg.norm(axis)
        angle = float(np.arctan2(*axis))
        c["pointer_dir_rad"] = round(angle, 5)
        c["type"] = "pointer"
        # Keep the tip beside the base even when shadows merge the
        # two orange masks. Keep the other observed centres independent.
        c["pointers"] = [
            dict(offset_m=pt.round(3).tolist(), support_runs=n)
            for pt, n in [(0.50 * axis, len(supporters)), *fan]
        ]
