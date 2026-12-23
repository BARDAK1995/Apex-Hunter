"""Reconstruct timing beams from calibrated side-camera sightings of each tripod."""

from __future__ import annotations

import json
import warnings

import numpy as np

from raceapp.telemetry.exposures import measured_frames

from .calibration import MODEL3_SPECS, SIDE_PROFILE, level_ray, side_mount, side_origin

# Sanity envelope for an autocross lane. Acceptance also requires two
# well-conditioned bearings and a crossing bracketed by real observations.
MIN_SWEEP_DEG = 15.
MAX_RAY_ERROR_M = .06
MAX_WIDTH_SPREAD_M = .35
MAX_RELATIVE_SPREAD = .035


def _bearing(mount, u, v, roll, pitch):
    fwd, right, _ = level_ray(mount, u, v, roll, pitch)
    return np.arctan2(right, fwd)


def _head(mount, frames, camera, idx, tr, pos, h):
    """Triangulate from independent bearings as the vehicle passes the tripod."""
    shots = np.asarray(frames, dtype=float)
    if shots.ndim != 2 or shots.shape[1] != 3 or not np.isfinite(shots).all():
        return
    seq, u, v = shots.T
    width, height = mount["image_size_px"]
    if (np.diff(seq) <= 0).any() or (u < 0).any() or (v < 0).any() or (u >= width).any() or (v >= height).any():
        return
    sel = np.flatnonzero(tr["clip_idx"] == idx)
    if not len(sel):
        return
    j = np.searchsorted(tr["seq"][sel], seq)
    if (j >= len(sel)).any():
        return
    j = sel[j]
    if (
        len(j) < 3
        or (j >= len(h)).any()
        or not np.all(tr["seq"][j] == seq)
        or not np.all(tr["clip_idx"][j] == idx)
    ):
        return
    lens = MODEL3_SPECS["cameras"][camera]
    sign = np.sign(lens["y_m"])
    roll, pitch = tr["roll_rad"][j] * sign, tr["pitch_rad"][j]
    bearing = _bearing(mount, u, v, roll, pitch)
    sweep = float(np.rad2deg(np.ptp(np.unwrap(bearing))))
    if sweep < MIN_SWEEP_DEG:
        return
    angle = h[j] + sign * bearing
    n = np.stack([-np.sin(angle), np.cos(angle)], axis=1)
    x, outward, _ = side_origin(camera, roll, pitch)
    y = sign * outward
    centres = pos[j] + np.column_stack(
        [x * np.cos(h[j]) - y * np.sin(h[j]), x * np.sin(h[j]) + y * np.cos(h[j])]
    )
    b = np.sum(n * centres, axis=1)
    w = np.ones_like(b)
    for _ in range(5):
        p, _, rank, sv = np.linalg.lstsq(n * w[:, None], b * w, rcond=None)
        err = n @ p - b
        w = 1.0 / np.hypot(1.0, err / 0.045)
    if rank < 2 or sv[-1] < 0.075 * sv[0] or np.median(abs(err)) > MAX_RAY_ERROR_M:
        return
    return p, float(np.median(abs(err))), sweep


def observe(tr, idx, marks):
    """Return rays' intersection in the local body frame and crossing instants."""
    cameras = sorted(marks)
    if len(cameras) != 2 or any(c not in SIDE_PROFILE["mounts"] for c in cameras):
        return
    kind = cameras[0].removeprefix("left_")
    if kind not in ("pillar", "repeater") or cameras != ["left_" + kind, "right_" + kind]:
        return
    t = tr["t_s"]
    speed = tr["speed_mps"]
    seq = [f[0] for frames in marks.values() for f in frames]
    sel = np.flatnonzero(tr["clip_idx"] == idx)
    if not len(sel) or not seq:
        return
    k = sel[np.argmin(abs(tr["seq"][sel] - np.median(seq)))]
    if k >= len(t) or speed[k] < 3.0:
        return
    yaw = np.unwrap(
        tr["gps_heading_rad"] + tr["yaw_correction_rad"] if "gps_heading_rad" in tr else tr["heading_rad"]
    )
    h = yaw - yaw[k]
    path = h + tr["sideslip_rad"]
    velocity = np.stack([np.cos(path), np.sin(path)], axis=1) * speed[:, None]
    ds = (velocity[:-1] + velocity[1:]) * (0.5 * np.diff(t)[:, None])
    pos = np.vstack(([0.0, 0.0], np.cumsum(ds, axis=0)))
    pos -= pos[k].copy()
    heads, errors, sweeps = [], [], []
    for camera in cameras:
        result = _head(side_mount(camera), marks[camera], camera, idx, tr, pos, h)
        if result is None:
            return
        p, error, sweep = result
        sweeps.append(sweep)
        heads.append(p)
        errors.append(error)
    left, right = heads
    width = np.linalg.norm(right - left)
    normal = np.array([right[1] - left[1], left[0] - right[0]]) / max(width, 0.01)
    if not (2.5 < width < 20.0 and left[1] < -1.0 and right[1] > 1.0 and normal[0] > 0.86):
        return

    def crossing(length):
        car = pos + length * np.stack((np.cos(h), np.sin(h)), axis=1)
        d = (car - left) @ normal
        i = np.where((d[1:] >= 0.0) & (d[:-1] < 0.0) & (np.abs(t[:-1] - t[k]) < 0.55))[0]
        if len(i) != 1 or tr["is_gap_after"][i[0]]:
            return
        j = int(i[0])
        return float(t[j] - d[j] * (t[j + 1] - t[j]) / (d[j + 1] - d[j]))

    mid = crossing(0.0)
    nose = crossing(MODEL3_SPECS["half_length_m"])
    if mid is None or nose is None:
        return
    return {
        "source": kind + "_tripods",
        "sample_idx": int(k),
        "t_s": mid,
        "nose_t_s": nose,
        "heads_m": np.array(heads).tolist(),
        "width_m": float(width),
        "bearing_sweep_deg": sweeps,
        "head_errors_m": errors,
        "median_ray_error_m": max(errors),
    }


def _observed_frames(event, clip, tr, marks):
    """Map real side-camera exposures onto the retained primary packets.

    Reject a missing image, a counter without validated alignment or an
    interpolation across a missing packet. A matching PTS alone is not proof.
    """
    frames = {}
    for cam, points in marks.items():
        labels = np.array(points, dtype=float, copy=True)
        if len(points) < 3 or labels.shape != (len(points), 3) or not np.isfinite(labels).all():
            return
        match = measured_frames(event, clip, cam, tr, labels[:, 0])
        if match is None:
            return
        labels[:, 0] = tr["seq"][match[0]]
        frames[cam] = labels
    return frames


def reference_gate(course, key):
    """A manual edit takes precedence over the stored initial plane."""
    current = course.get(key) or {}
    if current.get("source") == "manual":
        return current
    return course.get("gps_" + key) or current


def beam_readings(event_dir, course, runs, trajectories):
    """Measure a gate only when both heads have identified, recorded views.

    An operator's gate override wins over image annotations. Stamps plus
    packet sequence numbers survive changes to run number or guard length.
    """
    path = event_dir / "configs" / "timing_sightings.json"
    if not path.is_file():
        return {}
    doc = json.loads(path.read_text(encoding="utf-8-sig"))
    setups = doc.get("gate_setups", {})
    for edge, by_stamp in setups.items():
        if (edge not in ("start_gate", "finish_gate") or set(by_stamp) != set(doc.get(edge, {}))
                or any(not isinstance(s, str) or not s.strip() for s in by_stamp.values())):
            raise ValueError(f"{edge}: every reviewed crossing needs a named tripod setup")
    result = {}
    for key in ("start_gate", "finish_gate"):
        gate = reference_gate(course, key)
        if gate and gate.get("source") == "manual":
            continue
        readings = {}
        for run in runs:
            rid = run["run_id"]
            for clip in run["clips"]:
                if clip["stamp"] not in doc.get(key, {}):
                    continue
                marks = doc[key][clip["stamp"]]
                tr = trajectories.get(rid)
                if not tr or "yaw_correction_rad" not in tr:
                    raise ValueError(f"{rid} {key}: no camera pose for marked tripods")
                if rid in readings:
                    raise ValueError(f"{rid} {key}: multiple clips claim the same crossing")
                frames = _observed_frames(event_dir, clip, tr, marks)
                reading = observe(tr, clip["clip_idx"], frames) if frames else None
                if reading is None:
                    reason = "invalid geometry" if frames else "unmatched exposures"
                    raise ValueError(f"{rid} {key} {clip['stamp']}: {reason} for marked tripods")
                if key in setups:
                    reading["setup"] = setups[key][clip["stamp"]]
                readings[rid] = reading
        if readings:
            widths = [r["width_m"] for r in readings.values()]
            spread = float(np.ptp(widths))
            disputed = spread > max(MAX_WIDTH_SPREAD_M, MAX_RELATIVE_SPREAD * np.median(widths))
            for reading in readings.values():
                reading["width_spread_m"] = spread
                reading["width_review"] = bool(disputed)
            if disputed:
                warnings.warn(f"{key} tripod widths disagree by {spread:.3f} m. Review calibration.", stacklevel=2)
            result[key] = readings
    return result


def observed_pass(readings, rid, tr, course_m):
    """Can a pair of directly observed gates close a provisional partial?"""
    from raceapp.telemetry.run_detector import matches_course_span

    start = readings.get("start_gate", {}).get(rid)
    finish = readings.get("finish_gate", {}).get(rid)
    if not start or not finish:
        return False
    t = tr["t_s"]
    v = tr["speed_mps"]
    distance = np.r_[0.0, np.cumsum(0.5 * (v[1:] + v[:-1]) * np.diff(t))]
    a, b = start["t_s"], finish["t_s"]
    if not (t[0] <= start["nose_t_s"] < a < finish["nose_t_s"] < b <= t[-1]):
        return False
    lo, hi = np.interp([a, b], t, distance)
    return bool(matches_course_span(b - a, hi - lo, course_m))


def plane(heads):
    """Oriented world plane from the left and right timing heads."""
    left, right = heads
    dx, dy = right - left
    mid = 0.5 * (left + right)
    return float(mid[0]), float(mid[1]), float(np.arctan2(-dy, dx))


def static_pairs(readings):
    """Group sightings of the same physical pair, preserving solver index order.

    A surveyed change of setup is explicit. Width variation alone is never
    evidence to split a gate or bypass the event-wide width check.
    """
    pairs = {}
    for edge, observations in readings.items():
        for rid, record in observations.items():
            pairs.setdefault((edge, record.get("setup")), {})[rid] = record
    return pairs


def registration_anchors(readings, trajectories, grid):
    """Align the first and last meters before matching repeated finish cones.

    A dense chute has multiple plausible translations one cone apart. The
    independently identified tripod pair disambiguates those translations.
    This only initializes matching. The joint fit uses the original rays.
    """
    by_run = {}
    for (key, _), observations in static_pairs(readings).items():
        points = {}
        for rid, record in observations.items():
            tr = trajectories[rid]
            i = record["sample_idx"]
            h = tr["heading_rad"][i]
            x, y = np.mean(record["heads_m"], axis=0)
            points[rid] = np.array(
                [
                    tr["east_m"][i] + x * np.sin(h) + y * np.cos(h),
                    tr["north_m"][i] + x * np.cos(h) - y * np.sin(h),
                ]
            )
        if len(points) < 2:
            continue
        center = np.median(list(points.values()), axis=0)
        station = grid[0] if key == "start_gate" else grid[-1]
        for rid, p in points.items():
            by_run.setdefault(rid, []).append((station, center - p))
    return by_run
