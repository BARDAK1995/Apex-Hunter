"""Recover body attitude and the velocity direction as distinct quantities.

All estimates at the sensor rate, in radians. Yaw and sideslip are positive
clockwise from above. Positive roll lowers the right side, positive pitch raises
the nose. Only the artistic rig ever amplifies the measured suspension motion.
"""

from __future__ import annotations

import numpy as np
from scipy.linalg import solveh_banded
from scipy.ndimage import gaussian_filter1d

from .calibration import FRONT_LENS, MODEL3_SPECS, ray_scale
from .optical_flow import HEIGHT, REAR_FOCAL, REAR_HORIZON, WIDTH, read_flow


def _rays(points, rear):
    # Work in focal-length units after lens correction.
    xy = (points - [0.5 * WIDTH, (REAR_HORIZON if rear else 0.5) * HEIGHT]) / WIDTH
    if rear:
        return xy / REAR_FOCAL
    return xy * ray_scale(np.sum(xy * xy, axis=1, keepdims=True))


def _fit_field(points, rear):
    """Robust eight-parameter differential homography on the visible pavement.

    Work at mid-exposure, rejecting sky, bumper, independently moving points
    and ill-conditioned sets before inferring a rotation or lateral velocity.
    """
    u, v, r, s = points.T
    near, far = (0.36, 0.70) if rear else (0.54, 0.914)
    mask = (v >= near * HEIGHT) & (v <= far * HEIGHT) & (s < (0.73 if rear else 0.936) * HEIGHT)
    points = points[mask]
    if len(points) < 18:
        return None
    prev = _rays(points[:, :2], rear)
    curr = _rays(points[:, 2:], rear)
    x, y = (0.5 * (prev + curr)).T
    du, dv = (curr - prev).T
    o, z = np.ones_like(x), np.zeros_like(x)
    ax = np.stack([o, x, y, x * x, x * y, z, z, z], 1)
    ay = np.stack([z, z, z, x * y, y * y, o, x, y], 1)
    f = WIDTH * (REAR_FOCAL if rear else FRONT_LENS["focal_widths"])
    weight = o
    for threshold in (5.0, 2.0, 1.0, 0.52, 0.45):
        xw, yw = ax.T * weight, ay.T * weight
        normal = xw @ ax + yw @ ay
        try:
            p = np.linalg.solve(normal, xw @ du + yw @ dv)
        except np.linalg.LinAlgError:
            return None
        err = np.hypot(ax @ p - du, ay @ p - dv) * f
        weight = 1.0 / (1.0 + (err / (threshold * (2.0 if rear else 1.0))) ** 2)
    good = weight > 0.28
    if good.sum() < 15 or np.ptp(x[good]) * f < 0.25 * WIDTH or np.ptp(y[good]) * f < 0.075 * HEIGHT:
        return None
    if not np.isfinite(p).all() or np.linalg.cond(normal) > 2.0e7:
        return None
    return p, min(1.0, weight.sum() / (30 if rear else 65))


def decompose(p):
    # Camera coordinates (right,down,forward). Instantaneous ground inverse
    # depth is ny*(k*x + y + l)/height. Factor the observed projective field
    # into translation and rotation near the upright solution.
    a, b, c, d, e, f, g, h = p.T
    k, l = np.zeros_like(e), np.zeros_like(e)
    for _ in range(4):
        r = (-(c + g) - k * (b - h)) / (1 + k * k)
        z = b - h + r * k
        forward = e - f - z * l
        trusted = np.abs(forward) > 0.5
        den = np.where(trusted, forward, 1.0)
        k = np.clip((d - a - r * l) / den, -0.35, 0.35)
        l = np.clip((b + r * k) / den, -0.24, 0.24)
    wx, wy, wz = f + z * l, -a - r * l, c + r
    bank = -np.arctan(k)
    pitch = -np.arctan(l / np.sqrt(1 + k * k))
    cb, sb, cp, sp = np.cos(bank), np.sin(bank), np.cos(pitch), np.sin(pitch)
    yaw_rate = (wy * cb - wx * sb) / cp
    pitch_rate = wx * cb + wy * sb
    bank_rate = -wz - yaw_rate * sp
    ny = cb * cp
    right = (r * cb + z * sb) / ny
    down = (z * cb - r * sb - forward * np.tan(pitch)) / cb
    speed = ((z * cb - r * sb) * sp + forward * cp) / ny
    return np.column_stack([right, down, speed, yaw_rate, pitch_rate, bank_rate, pitch, bank])


def _measure_clip(ev_dir, cache, clip, tr, cam, back_lens):
    """Return a per-step observation and weight, keeping gaps unsupported."""
    rear = cam == "back"
    ii = np.where(tr["clip_idx"] == clip["clip_idx"])[0]
    if len(ii) < 3:
        return None
    times = tr["t_s"][ii]
    frame_pts = tr["clip_pts_s"][ii]
    offset = float(clip["cam_offsets_s"].get(cam, 0.0))
    pts, offsets, edges = read_flow(
        ev_dir,
        cache,
        clip["files"][cam],
        cam,
        max(0.0, frame_pts[0] + offset),
        frame_pts[-1] + offset,
        back_lens,
    )
    if len(pts) < 2:
        return None
    from raceapp.telemetry.exposures import camera_clock

    measured = camera_clock(ev_dir, clip, cam, tr).to_run(pts)
    right = np.clip(np.searchsorted(times, measured), 1, len(ii) - 1)
    j = right - (np.abs(measured - times[right - 1]) < np.abs(measured - times[right]))
    close = abs(measured - times[j]) <= 0.5 * np.median(np.diff(times))
    ok = (np.diff(j) == 1) & close[:-1] & close[1:]
    ok &= (np.diff(measured) > 0) & (np.diff(measured) < 0.055)
    ok &= tr["is_gap_after"][ii[j[:-1]]] == 0
    keys, params, weights = [], [], []
    for i in np.flatnonzero(ok) + 1:
        result = _fit_field(edges[offsets[i] : offsets[i + 1]], rear)
        if result is not None:
            p, w = result
            keys.append(ii[j[i - 1]])
            params.append(p / (times[j[i]] - times[j[i - 1]]))
            weights.append(w)
    if len(keys) < 6:
        return None
    return np.asarray(keys), decompose(np.asarray(params)), np.asarray(weights)


def camera_measurements(ev_dir, cache, clips, tr, cam, back_lens=None):
    """Per-pair motions. Rear optical axis points backwards, yaw sign is unchanged."""
    n = len(tr["t_s"])
    data = np.zeros((n - 1, 8))
    weight = np.zeros(n - 1)
    for clip in clips:
        path = (clip.get("files") or {}).get(cam)
        if not path or not (ev_dir / path).is_file():
            continue
        obs = _measure_clip(ev_dir, cache, clip, tr, cam, back_lens)
        if obs is not None:
            indices, solution, w = obs
            data[indices], weight[indices] = solution, w
    # The sensor velocity provides an independent scale and outlier check.
    right, down, forward, yaw, dp, db, pitch, bank = data.T
    sign = -1.0 if cam == "back" else 1.0
    lens = MODEL3_SPECS["cameras"][cam]
    ht = lens["z_m"]
    speed = tr["speed_mps"]
    v = (speed[1:] + speed[:-1]) * 0.5
    raw_h = np.unwrap(tr.get("gps_heading_rad", tr["heading_rad"]))
    est_yaw = np.diff(raw_h) / np.maximum(0.001, np.diff(tr["t_s"]))
    valid = (v >= 5.0) & (np.abs(forward * ht * sign - v) < 0.24 * v)
    valid &= (
        (np.abs(yaw - est_yaw) < 0.45) & (np.abs(down) < 2.0) & (np.abs(bank) < 0.22) & (np.abs(pitch) < 0.13)
    )
    # Transfer the camera's velocity to the body midpoint. Rotation of the
    # camera about both yaw and roll axes contributes to horizontal motion.
    lever = ht - MODEL3_SPECS["roll_center_m"]
    lateral = sign * (right * ht + lever * (db + yaw * np.sin(pitch))) - lens["x_m"] * yaw
    valid &= (np.abs(lateral) < 0.30 * v) & (np.abs(dp) < 1.0) & (np.abs(db) < 1.5)
    weight *= valid
    measured = np.column_stack([yaw, sign * dp, -sign * db, sign * pitch, -sign * bank, lateral])
    return np.where(valid[:, None], measured, 0.0), weight


def _smooth_with_increments(base, step, weight, tau, dt):
    """Least squares fit to absolute anchors and measured inter-frame changes."""
    w = weight * (tau / np.maximum(dt, 0.001)) ** 2
    ab = np.zeros((2, len(base)))
    ab[0, 1:] = -w
    ab[1] = 1.0
    ab[1, 1:] += w
    ab[1, :-1] += w
    rhs = base.copy()
    rhs[1:] += w * step
    rhs[:-1] -= w * step
    return solveh_banded(ab, rhs)


def _response(acceleration, rate, weight, dt, prior):
    """Robust scale over changes in load. Integrating over a quarter second
    suppresses inter-frame noise and cancels fixed camera mounting angles.
    """
    n = max(2, round(0.28 / np.median(dt)))
    if len(dt) < n + 10:
        return prior
    w = np.convolve(weight * dt, np.ones(n), "valid")
    observed = np.convolve(rate * weight * dt, np.ones(n), "valid")
    duration = np.convolve(dt, np.ones(n), "valid")
    change = acceleration[n:] - acceleration[:-n]
    complete = np.convolve((weight <= 0).astype(int), np.ones(n), "valid") == 0
    good = complete & (w > 0.6 * duration) & (np.abs(change) > 0.3) & (duration < 0.4)
    if np.count_nonzero(good) < 20:
        return prior
    estimate = np.median(observed[good] * duration[good] / (w[good] * change[good]))
    return float(estimate) if 0.4 < estimate / prior < 1.7 else prior


def _smooth_blocks(values, sigma, breaks, mode="nearest"):
    """No Gaussian support can cross an unrecorded time interval."""
    return np.concatenate(
        [gaussian_filter1d(block, sigma, mode=mode) for block in np.split(values, breaks) if len(block)]
    )


def _attitude(tr, front, weight):
    dt = np.diff(tr["t_s"])
    good = (dt > 0) & (dt < 0.12) & (tr["is_gap_after"][:-1] == 0)
    weight = weight * good
    breaks = np.flatnonzero(~good) + 1
    angles = {}
    gains = {}
    for name, load, rate, prior in (("pitch", "lon_g", 1, 0.020), ("roll", "lat_g", 2, -0.059)):
        g = _smooth_blocks(tr[load], 1.8, breaks)
        gain = _response(g, front[:, rate], weight, dt, prior)
        predicted = gain * g
        increment = front[:, rate] * dt
        w = weight / (1 + ((increment - np.diff(predicted)) / 0.008) ** 2)
        angle = _smooth_with_increments(predicted, increment, w, 0.20, dt)
        angles[name + "_rad"] = _smooth_blocks(angle, 1.0, breaks)
        gains[name + "_deg_per_g"] = round(float(np.rad2deg(gain)), 4)
    return angles, gains


def _weighted_smooth(values, weight, sigma, valid):
    gaps = np.flatnonzero(~valid)
    breaks = np.unique(np.r_[gaps, gaps + 1])
    weight = valid * weight
    density = _smooth_blocks(weight, sigma, breaks, "constant")
    filtered = _smooth_blocks(weight * values, sigma, breaks, "constant")
    return filtered / np.maximum(density, 0.01), density


def estimate_motion(tr, front, rear):
    """Fuse rigid body rotations, camera translation and inertial acceleration.

    The SEI heading serves as a drift anchor. The displacement constraint
    uses heading + beta. No steering input is used to infer lateral motion.
    """
    f, wf = front
    r, wr = rear
    t = tr["t_s"]
    dt = np.diff(t)
    base = np.unwrap(tr.get("gps_heading_rad", tr["heading_rad"]))
    speed = tr["speed_mps"]
    valid = (dt > 0) & (dt < 0.12) & (tr["is_gap_after"][:-1] == 0)
    angles, qa = _attitude(tr, f, wf)
    h = _smooth_with_increments(base, f[:, 0] * dt, wf * valid, 0.2, dt)
    # The two views are independent velocity observations at the SAME point.
    # Reduce the weight of outliers within each camera and of disagreements.
    sigma = max(1.0, 0.095 / np.median(dt))
    vf, sf = _weighted_smooth(f[:, 5], wf, sigma, valid)
    vr, sr = _weighted_smooth(r[:, 5], wr, sigma, valid)
    mutual = (sf > 0.45) & (sr > 0.32)
    v = np.maximum(1.0, 0.5 * (speed[1:] + speed[:-1]))
    err = np.abs(np.arctan2(vf, v) - np.arctan2(vr, v))
    agree = np.where(mutual, 1.0 / (1 + (err / np.deg2rad(2.0)) ** 2), 1.0)
    front_w = wf / (1.0 + ((f[:, 5] - vf) / 0.65) ** 2)
    rear_w = 0.32 * wr / (1.0 + ((r[:, 5] - vr) / 0.90) ** 2)
    w = (front_w + rear_w) * agree * valid
    obs = (front_w * f[:, 5] + rear_w * r[:, 5]) / np.maximum(0.001, front_w + rear_w)
    # Accelerometers see the component of gravity along the banked body.
    # Integrated lateral acceleration constrains rapid transitions. Translation
    # observations anchor the speed and prevent inertial drift.
    accel = (tr["lat_g"] + np.sin(angles["roll_rad"])) * 9.80665
    dv = 0.5 * (accel[1:] + accel[:-1]) * dt - v * np.diff(h)
    # Place the observations at the actual exposure midpoint.
    wl = np.r_[w, 0.0]
    wt = wl + np.r_[0.0, w]
    estimate = (np.r_[w * (obs - 0.5 * dv), 0.0] + np.r_[0.0, w * (obs + 0.5 * dv)]) / np.maximum(0.001, wt)
    support = _smooth_blocks(wt * 0.5, sigma, np.flatnonzero(~valid) + 1, "constant")
    z = np.zeros_like(h)
    # Dropouts cannot manufacture a slide. Bound the interpolation support in
    # time and never integrate an unobserved acceleration across a clip gap.
    edge = valid * (0.10 / np.maximum(dt, 0.001)) ** 2
    for _ in range(3):
        robust = wt / (1.0 + ((estimate - z) / 0.6) ** 2) if _ else wt
        ab = np.zeros((2, len(t)))
        ab[1] = robust + 0.008 + (1.0 - np.minimum(1.0, support / 0.12))
        ab[0, 1:] = -edge
        ab[1, :-1] += edge
        ab[1, 1:] += edge
        rhs = robust * estimate
        rhs[1:] += edge * dv
        rhs[:-1] -= edge * dv
        z = solveh_banded(ab, rhs)
    beta = np.arctan2(z, np.maximum(speed, 1.0))
    beta *= np.clip(support / 0.12, 0.0, 1.0) * np.clip((speed - 3.0) / 2.0, 0.0, 1.0)
    if np.any(mutual):
        med, p90 = np.rad2deg(np.percentile(err[mutual], [50, 90]))
        qa.update(
            paired_frames=int(mutual.sum()),
            camera_disagreement_median_deg=round(float(med), 3),
            camera_disagreement_p90_deg=round(float(p90), 3),
        )
    qa.update(
        front_steps=int((wf > 0).sum()),
        rear_steps=int((wr > 0).sum()),
        steps=len(dt),
        beta_peak_deg=round(float(np.rad2deg(np.max(abs(beta)))), 3),
    )
    angles.update(yaw_correction_rad=h - base, sideslip_rad=beta, motion_support=np.minimum(1.0, support))
    return angles, qa


MOTION_COLUMNS = ("yaw_correction_rad", "sideslip_rad", "roll_rad", "pitch_rad", "motion_support")


def analyse_run(ev_dir, cache, run, tr, back_lens):
    """Prepare visual odometry for association, retaining the unaltered GPS/IMU prior."""
    for name in ("east_m", "north_m", "heading_rad"):
        tr[name] = tr.get("gps_" + name, tr[name]).copy()
    clips = run["clips"]
    front = camera_measurements(ev_dir, cache, clips, tr, "front")
    rear = camera_measurements(ev_dir, cache, clips, tr, "back", back_lens)
    motion, qa = estimate_motion(tr, front, rear)
    tr.update(motion)
    tr["heading_rad"] += motion["yaw_correction_rad"]
    direction = tr["heading_rad"] + motion["sideslip_rad"]
    dt = np.diff(tr["t_s"])
    # Reduce short-range lateral bias before landmark association. The final
    # joint solve starts afresh from the original position prior.
    for axis, unit in (("east_m", np.sin(direction)), ("north_m", np.cos(direction))):
        vel = tr["speed_mps"] * unit
        tr[axis] = _smooth_with_increments(tr[axis], 0.5 * (vel[1:] + vel[:-1]) * dt, dt < 0.25, 1.5, dt)
    return qa


def frame_evidence(tr, run):
    """Source keys for matching observations after a heat append or gate edit."""
    return {
        "stamps": [c["stamp"] for c in run["clips"]],
        "clip_idx": tr["clip_idx"].tolist(),
        "seq": tr["seq"].tolist(),
        "motion": {name: np.round(tr[name], 8).tolist() for name in MOTION_COLUMNS},
    }


def match_evidence(doc, run, tr):
    """Map old detections onto the exact new frame, never a clamped array index."""
    rid = run["run_id"]
    sources = doc.get("sources", {})
    if not sources:
        return
    source = sources.get(rid)
    if source is None:
        # A run number can be reassigned when a session is rescanned.
        doc["runs"][rid] = []
        doc.setdefault("side_evidence", {})[rid] = []
        return
    clips = {c["clip_idx"]: c["stamp"] for c in run["clips"]}
    indices = {
        (clips[j], int(seq)): i for i, (j, seq) in enumerate(zip(tr["clip_idx"], tr["seq"])) if j in clips
    }
    stamps = source["stamps"]
    remap = np.array(
        [indices.get((stamps[j], s), -1) for j, s in zip(source["clip_idx"], source["seq"])], dtype=int
    )
    matched = remap >= 0
    for name, col in source["motion"].items():
        tr[name] = np.zeros(len(tr["seq"]))
        tr[name][remap[matched]] = np.asarray(col)[matched]
    for key in ("runs", "side_evidence"):
        records = doc.setdefault(key, {})
        updated = []
        for ob in records.get(rid, []):
            j = int(ob.get("sample_idx", -1))
            if 0 <= j < len(remap) and remap[j] >= 0:
                idx = int(remap[j])
                updated.append(dict(ob, sample_idx=idx, t_s=float(tr["t_s"][idx])))
        records[rid] = updated
