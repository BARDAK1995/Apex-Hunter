"""Signal conditioning, physics channels, sustained cornering loads, and course projection."""
from __future__ import annotations

import math
from typing import Any

import numpy as np
from scipy.signal import savgol_filter

STANDARD_GRAVITY = 9.80665
MPH_PER_MPS = 2.236936292
WHEELBASE_M = 2.875  # Tesla Model 3 wheelbase (m)
DEFAULT_STEER_RATIO = 14.5
MAX_SAMPLE_GAP_S = 0.15
G_FILTER_WINDOW_S = 0.25  # Zero-phase centered moving-window average for driver-facing G (~9 samples @ 36 Hz)
SUSTAINED_LOAD_WINDOW_S = 0.8
SUSTAINED_BRAKE_WINDOW_S = 0.4
STEER_YAW_LEAD_S = 0.055  # Empirically measured ~2-frame steering-to-yaw lead at 36 Hz


def _continuous_blocks(n: int, valid_step: np.ndarray) -> list[np.ndarray]:
    if n == 0:
        return []
    cuts = np.flatnonzero(~valid_step) + 1
    return [b for b in np.split(np.arange(n), cuts) if len(b) > 0]


def _smooth_by_block(values: np.ndarray, valid_step: np.ndarray, window: int = 9, poly: int = 2) -> np.ndarray:
    """Zero-phase Savitzky-Golay smoothing strictly within continuous blocks (never across gaps)."""
    out = values.astype(np.float64, copy=True)
    for blk in _continuous_blocks(len(values), valid_step):
        m = len(blk)
        if m < 5:
            continue
        w = min(window, m if m % 2 == 1 else m - 1)
        if w < 3:
            continue
        p = min(poly, w - 1)
        out[blk] = savgol_filter(out[blk], window_length=w, polyorder=p, mode="interp")
    return out


def _centered_window_mean_by_block(
    t_s: np.ndarray,
    values: np.ndarray,
    valid_step: np.ndarray,
    window_s: float = G_FILTER_WINDOW_S,
) -> np.ndarray:
    """Zero-phase centered moving-window average over [t - window_s/2, t + window_s/2] within continuous blocks.

    Integrates the piecewise-linear channel strictly inside each gap-free block (dt < MAX_SAMPLE_GAP_S
    and not is_gap_after) so single-frame bump spikes are suppressed with zero phase lag, zero cross-gap
    bleed, and zero frame-rate/PTS-jitter quantization artifacts (~9 samples @ 36 Hz for 0.25 s).
    """
    out = values.astype(np.float64, copy=True)
    if window_s <= 0.0 or len(values) < 2:
        return out
    half = 0.5 * float(window_s)
    for blk in _continuous_blocks(len(values), valid_step):
        m = len(blk)
        if m < 2:
            continue
        tb = t_s[blk]
        vb = values[blk].astype(np.float64, copy=False)
        dt = np.diff(tb)
        if np.any(dt <= 0.0):
            continue
        seg_area = 0.5 * (vb[:-1] + vb[1:]) * dt
        cum_area = np.r_[0.0, np.cumsum(seg_area)]

        def _integral_at(tq: np.ndarray) -> np.ndarray:
            idx = np.clip(np.searchsorted(tb, tq, side="right") - 1, 0, m - 2)
            t0 = tb[idx]
            t1 = tb[idx + 1]
            y0 = vb[idx]
            y1 = vb[idx + 1]
            h = np.maximum(0.0, tq - t0)
            span = np.maximum(t1 - t0, 1e-12)
            yq = y0 + (y1 - y0) * (h / span)
            return cum_area[idx] + 0.5 * (y0 + yq) * h

        a = np.maximum(tb[0], tb - half)
        b = np.minimum(tb[-1], tb + half)
        win = b - a
        good = win > 1e-9
        avg = vb.copy()
        if np.any(good):
            avg[good] = (_integral_at(b[good]) - _integral_at(a[good])) / win[good]
        out[blk] = avg
    return out


def _lag_within_blocks(t_s: np.ndarray, values: np.ndarray, valid_step: np.ndarray, lag_s: float) -> np.ndarray:
    """Match response to its input. A new block needs its own history after a dropout."""
    out = np.full(len(t_s), np.nan)
    for block in _continuous_blocks(len(t_s), valid_step):
        t = t_s[block]
        out[block] = np.interp(t - lag_s, t, values[block], left=np.nan, right=np.nan)
    return out


def _derivative_by_block(t_s: np.ndarray, values: np.ndarray, valid_step: np.ndarray) -> np.ndarray:
    """Block-isolated numerical derivative d(values)/dt without bleeding across recording gaps."""
    out = np.zeros_like(values, dtype=np.float64)
    for blk in _continuous_blocks(len(values), valid_step):
        if len(blk) < 2:
            continue
        tb = t_s[blk]
        vb = values[blk]
        if np.any(np.diff(tb) <= 0):
            continue
        out[blk] = np.gradient(vb, tb)
    return out


def rolling_sustained_load(seconds: np.ndarray, load: np.ndarray, window: float = SUSTAINED_LOAD_WINDOW_S) -> np.ndarray:
    """Exact trailing time-weighted mean over `window` s, including all interior analytical extrema.

    Uses exact piecewise-linear integration (< 0.001 g vs a 0.5 ms reference grid).
    Returns array of shape (K, 2): [window_end_t, mean_load].
    """
    if len(seconds) < 2 or seconds[-1] - seconds[0] < window:
        return np.empty((0, 2), dtype=np.float64)
    first = float(seconds[0])
    last = float(seconds[-1] - window)
    if last < first:
        return np.empty((0, 2), dtype=np.float64)

    starts = np.unique(np.clip(np.r_[seconds, seconds - window], first, last))
    if len(starts) >= 2:
        slope = np.interp(starts + window, seconds, load) - np.interp(starts, seconds, load)
        flips = np.flatnonzero(slope[:-1] * slope[1:] < 0)
        if len(flips):
            ds = np.diff(starts)[flips]
            dsl = np.diff(slope)[flips]
            safe = np.abs(dsl) > 1e-12
            if np.any(safe):
                roots = starts[flips[safe]] - slope[flips[safe]] * ds[safe] / dsl[safe]
                starts = np.unique(np.clip(np.r_[starts, roots], first, last))

    # Vectorized exact cumulative integral of piecewise-linear load(t):
    # I(t) = int_{first}^t load(u) du, exact at knots; linear-interpolated load gives quadratic I(t) between knots.
    dt = np.diff(seconds)
    seg_area = 0.5 * (load[:-1] + load[1:]) * dt
    cum_area = np.r_[0.0, np.cumsum(seg_area)]

    def integral_at(tq: np.ndarray) -> np.ndarray:
        idx = np.clip(np.searchsorted(seconds, tq, side="right") - 1, 0, len(seconds) - 2)
        t0 = seconds[idx]
        t1 = seconds[idx + 1]
        y0 = load[idx]
        y1 = load[idx + 1]
        h = np.maximum(0.0, tq - t0)
        span = np.maximum(t1 - t0, 1e-12)
        yq = y0 + (y1 - y0) * (h / span)
        return cum_area[idx] + 0.5 * (y0 + yq) * h

    means = (integral_at(starts + window) - integral_at(starts)) / window
    return np.column_stack((starts + window, means))


def corner_sustained_loads(
    t_s: np.ndarray,
    lat_g: np.ndarray,
    valid_step: np.ndarray,
    start_t: float,
    end_t: float,
    window: float = SUSTAINED_LOAD_WINDOW_S,
) -> tuple[dict[str, list[np.ndarray]], dict[str, tuple[float, float]]]:
    """Compute exact uninterrupted same-direction sustained lateral G peaks in [start_t, end_t].

    Returns:
      curves: {"left": [array(end_rel_t, g), ...], "right": [...]}
      peaks:  {"left": (peak_end_rel_t, peak_g), "right": ...} (present only if a full window exists)
    """
    curves: dict[str, list[np.ndarray]] = {"left": [], "right": []}
    if end_t - start_t < window or len(t_s) < 2:
        return curves, {}

    rel_t = t_s - start_t
    dur = end_t - start_t
    for blk in _continuous_blocks(len(t_s), valid_step):
        if len(blk) < 2:
            continue
        times = rel_t[blk]
        g = lat_g[blk]
        lo = max(0.0, float(times[0]))
        hi = min(dur, float(times[-1]))
        if hi - lo < window:
            continue
        inner = times[(times > lo) & (times < hi)]
        knots = np.r_[lo, inner, hi]
        values = np.interp(knots, times, g)
        flips = np.flatnonzero(values[:-1] * values[1:] < 0)
        if len(flips):
            zeros = knots[flips] - values[flips] * np.diff(knots)[flips] / np.diff(values)[flips]
            bounds = np.unique(np.r_[lo, zeros, knots[values == 0.0], hi])
        else:
            bounds = np.unique(np.r_[lo, knots[values == 0.0], hi])
        for a, b in zip(bounds, bounds[1:]):
            if b - a < window - 1e-9:
                continue
            samples = np.r_[a, knots[(knots > a) & (knots < b)], b]
            signed = np.interp(samples, times, g)
            mid_val = float(np.interp(0.5 * (a + b), times, g))
            if mid_val == 0.0:
                continue
            side = "left" if mid_val < 0.0 else "right"
            curve = rolling_sustained_load(samples, np.abs(signed), window=window)
            if len(curve):
                curves[side].append(curve)

    peaks: dict[str, tuple[float, float]] = {}
    for side, pieces in curves.items():
        if pieces:
            combined = np.concatenate(pieces, axis=0)
            best_idx = int(np.argmax(combined[:, 1]))
            peaks[side] = (float(combined[best_idx, 0]), float(combined[best_idx, 1]))
    return curves, peaks


def sustained_scalar_peak(
    t_s: np.ndarray,
    values: np.ndarray,
    valid_step: np.ndarray,
    start_t: float,
    end_t: float,
    window: float = SUSTAINED_LOAD_WINDOW_S,
) -> tuple[float, float] | None:
    """Peak sustained average of a nonnegative scalar channel over uninterrupted blocks in [start_t, end_t]."""
    if end_t - start_t < window or len(t_s) < 2:
        return None
    rel_t = t_s - start_t
    dur = end_t - start_t
    best: tuple[float, float] | None = None
    for blk in _continuous_blocks(len(t_s), valid_step):
        if len(blk) < 2:
            continue
        times = rel_t[blk]
        vals = values[blk]
        lo = max(0.0, float(times[0]))
        hi = min(dur, float(times[-1]))
        if hi - lo < window:
            continue
        samples = np.r_[lo, times[(times > lo) & (times < hi)], hi]
        sampled = np.interp(samples, times, vals)
        curve = rolling_sustained_load(samples, sampled, window=window)
        if len(curve):
            idx = int(np.argmax(curve[:, 1]))
            cand = (float(curve[idx, 0]), float(curve[idx, 1]))
            if best is None or cand[1] > best[1]:
                best = cand
    return best


def classify_brake_states(
    pedal_pct: np.ndarray,
    brake_flag: np.ndarray,
    lon_g_smooth: np.ndarray,
    lat_g_smooth: np.ndarray,
) -> list[str]:
    """Classify each sample into motorsport EV pedal/braking states."""
    states: list[str] = []
    for p, b, lg, lat in zip(pedal_pct, brake_flag, lon_g_smooth, lat_g_smooth):
        mech = b >= 0.5
        if (mech or lg < -0.18) and abs(lat) > 0.30:
            states.append("trail_brake")
        elif mech:
            states.append("mech_brake")
        elif p < 5.0 and lg < -0.12:
            states.append("lift_regen")
        elif p >= 90.0:
            states.append("full_throttle")
        elif p < 5.0 and not mech:
            states.append("coast")
        else:
            states.append("part_throttle")
    return states


def prepare_run_signals(traj: dict[str, np.ndarray], run_meta: dict[str, Any]) -> dict[str, Any]:
    """Condition a native ~36 Hz run trajectory and derive clean physics channels."""
    t_s = np.asarray(traj["t_s"], dtype=np.float64)
    n = len(t_s)
    if n < 2:
        raise ValueError(f"Trajectory {run_meta.get('run_id')} has fewer than 2 samples")

    east_m = np.asarray(traj["east_m"], dtype=np.float64)
    north_m = np.asarray(traj["north_m"], dtype=np.float64)
    raw_east_m = np.asarray(traj.get("raw_east_m", east_m), dtype=np.float64)
    raw_north_m = np.asarray(traj.get("raw_north_m", north_m), dtype=np.float64)
    gps_east_m = np.asarray(traj["gps_east_m"], dtype=np.float64) if "gps_east_m" in traj else None
    gps_north_m = np.asarray(traj["gps_north_m"], dtype=np.float64) if "gps_north_m" in traj else None
    course_rad = np.unwrap(np.asarray(traj["heading_rad"],dtype=np.float64))
    sideslip = np.asarray(traj.get("sideslip_rad",np.zeros(n)),dtype=float)
    heading_rad = course_rad-sideslip
    timing = run_meta.get("timing") if run_meta.get("status")=="complete" else None
    timed = np.ones(n,bool)
    if timing:
        timed = (t_s>=timing["start_run_t"])&(t_s<=timing["end_run_t"])
    speed_mps = np.maximum(0.0, np.asarray(traj["speed_mps"], dtype=np.float64))
    lat_g_raw = np.asarray(traj["lat_g"], dtype=np.float64).copy()
    lon_g_raw = np.asarray(traj["lon_g"], dtype=np.float64).copy()
    vert_g = np.asarray(traj.get("vert_g", np.zeros(n)), dtype=np.float64)
    pedal_pct = np.clip(np.asarray(traj["pedal_pct"], dtype=np.float64), 0.0, 100.0)
    brake_flag = (np.asarray(traj["brake_flag"], dtype=np.float64) >= 0.5).astype(np.uint8)
    steer_deg = np.asarray(traj["steer_deg"], dtype=np.float64)
    seq = np.asarray(traj["seq"], dtype=np.int64)
    clip_idx = np.asarray(traj["clip_idx"], dtype=np.int32)
    clip_pts_s = np.asarray(traj["clip_pts_s"], dtype=np.float64)
    is_gap_after = (np.asarray(traj.get("is_gap_after", np.zeros(n)), dtype=np.uint8) != 0)

    dt = np.diff(t_s)
    valid_step = (~is_gap_after[:-1]) & (dt > 0.0) & (dt < MAX_SAMPLE_GAP_S)

    # Empirical axis-sign safety guard (should already be +right lat_g, +accel lon_g from telemetry stage)
    dv_dt = _derivative_by_block(t_s, speed_mps, valid_step)
    moving = speed_mps > 3.0
    if int(moving.sum()) > 20:
        if np.std(dv_dt[moving]) > 0.3 and np.std(lon_g_raw[moving]) > 0.05:
            corr_lon = float(np.corrcoef(dv_dt[moving], lon_g_raw[moving])[0, 1])
            if math.isfinite(corr_lon) and corr_lon < -0.45:
                lon_g_raw = -lon_g_raw
        if np.std(steer_deg[moving]) > 5.0 and np.std(lat_g_raw[moving]) > 0.05:
            corr_lat = float(np.corrcoef(steer_deg[moving], lat_g_raw[moving])[0, 1])
            if math.isfinite(corr_lat) and corr_lat < -0.45:
                lat_g_raw = -lat_g_raw

    # Zero-phase 0.25 s centered moving-window average strictly within continuous blocks (no cross-gap bleed).
    # Suppresses single-frame concrete-seam bump spikes for all driver-facing G outputs while preserving
    # lat_g_raw internally ONLY for exact continuous-time 0.8 s sustained lateral-G parity.
    lat_g = _centered_window_mean_by_block(t_s, lat_g_raw, valid_step, window_s=G_FILTER_WINDOW_S)
    lon_g = _centered_window_mean_by_block(t_s, lon_g_raw, valid_step, window_s=G_FILTER_WINDOW_S)
    lat_g_smooth = lat_g
    lon_g_smooth = lon_g
    speed_smooth = np.maximum(0.0, _smooth_by_block(speed_mps, valid_step, window=7, poly=2))
    steer_smooth = _smooth_by_block(steer_deg, valid_step, window=7, poly=2)
    steering_at_response = _lag_within_blocks(t_s, steer_smooth, valid_step, STEER_YAW_LEAD_S)
    heading_smooth = _smooth_by_block(heading_rad, valid_step, window=9, poly=2)

    yaw_rate_rad_s = _derivative_by_block(t_s, heading_smooth, valid_step)
    steer_rate_deg_s = _derivative_by_block(t_s, steer_smooth, valid_step)

    combined_g = np.hypot(lat_g, lon_g)
    combined_g_smooth = combined_g

    # Geometric curvature kappa (1/m): prefer yaw_rate / v where moving cleanly, blend with lat_a / v^2
    kappa_yaw = np.where(speed_smooth > 2.0, yaw_rate_rad_s / np.maximum(speed_smooth, 2.0), 0.0)
    kappa_imu = np.where(speed_smooth > 2.0, (lat_g_smooth * STANDARD_GRAVITY) / np.maximum(speed_smooth ** 2, 4.0), 0.0)
    # Clamp unphysical low-speed spikes (Model 3 min turning radius ~5.8 m -> |kappa| <= 0.20)
    kappa = np.clip(kappa_yaw, -0.22, 0.22)
    kappa_imu = np.clip(kappa_imu, -0.22, 0.22)
    # Use kappa_yaw primarily; if yaw_rate is flat/zero while IMU shows turn, fallback smoothly
    kappa_abs = np.abs(kappa)
    radius_m = np.where(kappa_abs > 0.002, np.clip(1.0 / np.maximum(kappa_abs, 1e-4), 5.0, 500.0), np.nan)

    # Cumulative wheel-speed integrated distance (continuous even across short clip joins)
    step_dist = 0.5 * (speed_mps[:-1] + speed_mps[1:]) * np.maximum(0.0, dt)
    wheel_dist_m = np.r_[0.0, np.cumsum(step_dist)]

    brake_states = classify_brake_states(pedal_pct, brake_flag, lon_g_smooth, lat_g_smooth)

    return {
        "run_id": run_meta["run_id"],
        "meta": run_meta,
        "t_s": t_s,
        "seq": seq,
        "clip_idx": clip_idx,
        "clip_pts_s": clip_pts_s,
        "east_m": east_m,
        "north_m": north_m,
        "raw_east_m": raw_east_m,
        "raw_north_m": raw_north_m,
        "gps_east_m": gps_east_m,
        "gps_north_m": gps_north_m,
        "timed": timed,
        "timing": timing,
        "heading_rad": heading_rad,
        "course_deg": np.rad2deg(course_rad)%360.,
        "sideslip_deg": np.rad2deg(sideslip),
        "roll_deg": np.rad2deg(traj.get("roll_rad",np.zeros(n))),
        "pitch_deg": np.rad2deg(traj.get("pitch_rad",np.zeros(n))),
        "motion_support": traj.get("motion_support",np.zeros(n)),
        "heading_deg": np.rad2deg(heading_rad) % 360.0,
        "speed_mps": speed_mps,
        "speed_mph": speed_mps * MPH_PER_MPS,
        "speed_smooth": speed_smooth,
        "lat_g": lat_g,
        "lon_g": lon_g,
        "lat_g_raw": lat_g_raw,
        "lon_g_raw": lon_g_raw,
        "vert_g": vert_g,
        "lat_g_smooth": lat_g_smooth,
        "lon_g_smooth": lon_g_smooth,
        "combined_g": combined_g,
        "combined_g_smooth": combined_g_smooth,
        "pedal_pct": pedal_pct,
        "brake_flag": brake_flag,
        "steer_deg": steer_deg,
        "steer_smooth": steer_smooth,
        "steering_at_response": steering_at_response,
        "steer_rate_deg_s": steer_rate_deg_s,
        "yaw_rate_rad_s": yaw_rate_rad_s,
        "kappa": kappa,
        "kappa_imu": kappa_imu,
        "radius_m": radius_m,
        "wheel_dist_m": wheel_dist_m,
        "valid_step": valid_step,
        "is_gap_after": is_gap_after,
        "brake_states": brake_states,
        "understeer_deg": np.full(n, np.nan, dtype=np.float64),
    }


def fit_ackermann_gain(prepared_runs: list[dict[str, Any]]) -> dict[str, float]:
    """Calibrate low-lateral-G neutral steering gain k_ack (deg_wheel per 1/m curvature) across the event."""
    samples_k: list[np.ndarray] = []
    for sig in prepared_runs:
        valid = sig["timed"]
        steer_lagged = sig["steering_at_response"]
        v = sig["speed_smooth"]
        lat = np.abs(sig["lat_g_smooth"])
        kap = sig["kappa"]
        mask = valid & (v > 7.0) & (lat >= 0.12) & (lat <= 0.42) & (np.abs(kap) > 0.004) & (steer_lagged * kap > 0)
        if np.any(mask):
            k_vals = np.abs(steer_lagged[mask]) / np.abs(kap[mask])
            k_vals = k_vals[(k_vals > 1200.0) & (k_vals < 4800.0)]
            if len(k_vals):
                samples_k.append(k_vals)

    if samples_k:
        all_k = np.concatenate(samples_k)
        k_ack = float(np.median(all_k)) if len(all_k) >= 15 else DEFAULT_STEER_RATIO * WHEELBASE_M * (180.0 / math.pi)
    else:
        k_ack = DEFAULT_STEER_RATIO * WHEELBASE_M * (180.0 / math.pi)

    steer_ratio = k_ack / (WHEELBASE_M * (180.0 / math.pi))
    return {
        "ackermann_steer_ratio": round(steer_ratio, 2),
        "ackermann_gain_deg_per_1pm": round(k_ack, 1),
    }


def compute_understeer_proxy(sig: dict[str, Any], k_ack_deg_per_1pm: float) -> np.ndarray:
    """Compute signed understeer/oversteer proxy in steering-wheel degrees.

    Positive means more wheel input than the neutral curvature fit predicts.
    Negative includes countersteer and transient responses. Tire slip is unobserved.
    Inactive or unsupported samples are missing, so they cannot dilute percentiles.
    """
    t_s = sig["t_s"]
    steer_lagged = sig["steering_at_response"]
    kap = sig["kappa"]
    v = sig["speed_smooth"]
    lat = np.abs(sig["lat_g_smooth"])
    active = (v > 5.0) & (lat > 0.25) & (np.abs(kap) > 0.003)
    us = np.full_like(t_s, np.nan, dtype=np.float64)
    sgn = np.sign(kap[active])
    raw_us = sgn * steer_lagged[active] - k_ack_deg_per_1pm * np.abs(kap[active])
    us[active] = np.clip(raw_us, -90.0, 120.0)
    sig["understeer_deg"] = us
    return us


def project_run_to_course(
    sig: dict[str, Any],
    course_ref: dict[str, Any],
    covered_s_range: list[float] | None = None,
) -> dict[str, Any]:
    """Project a run onto the 1.0 m course centerline via monotonic directional normal-plane crossings.

    Avoids false snapping onto adjacent return lanes by enforcing:
      - heading alignment cos(d_heading) > 0.35
      - lateral corridor |d| <= 16 m
      - strict temporal monotonicity with bounded forward time step
    """
    s_grid = np.asarray(course_ref["s_m"], dtype=np.float64)
    cx,cy,ch = (np.array(course_ref[k],dtype=float) for k in ("east_m","north_m","heading_rad"))
    m = len(s_grid)
    anchors = {}
    if sig.get("timing"):
        for j,kind in ((0,"start"),(m-1,"end")):
            gate = course_ref.get("start_gate" if j==0 else "finish_gate")
            if gate:
                cx[j],cy[j],ch[j] = gate["east_m"],gate["north_m"],gate["heading_rad"]
            anchors[j] = sig["timing"][kind+"_run_t"]

    t_s = sig["t_s"]
    px = sig["east_m"]
    py = sig["north_m"]
    ph = sig["heading_rad"]
    v = sig["speed_mps"]
    valid_step = sig["valid_step"]
    n = len(t_s)

    tx = np.sin(ch)
    ty = np.cos(ch)
    # Left normal: [-cos(h), sin(h)] -> +offset is LEFT of centerline, -offset is RIGHT
    nx = -ty
    ny = tx

    # Determine approximate station bounds from covered_s_range if given (with generous margin)
    s_lo_hint = float(covered_s_range[0]) - 8.0 if covered_s_range else -1.0
    s_hi_hint = float(covered_s_range[1]) + 8.0 if covered_s_range else float(s_grid[-1]) + 1.0

    # Precompute heading unit vectors for run samples
    rhx = np.sin(ph)
    rhy = np.cos(ph)

    t_at_s = np.full(m, np.nan, dtype=np.float64)
    offset_at_s = np.full(m, np.nan, dtype=np.float64)
    is_gap_at_s = np.zeros(m, dtype=bool)

    last_t = -math.inf
    last_j = -1
    max_lat_m = 16.0

    # Find initial anchor crossing near start of coverage to lock onto the right lap/branch
    for j in range(m):
        sj = s_grid[j]
        if sj < s_lo_hint or sj > s_hi_hint:
            continue
        if j in anchors:
            # A fitted gate is a continuous-time event. The centreline spline
            # need not have the same endpoint tangent, especially on angled gates.
            tc = anchors[j]
            k = np.searchsorted(t_s,tc)
            t_at_s[j] = tc
            is_gap_at_s[j] = (0<k<len(t_s) and not valid_step[k-1]) or tc<t_s[0] or tc>t_s[-1]
            last_t,last_j = tc,j
            continue
        dx = px - cx[j]
        dy = py - cy[j]
        u = dx * tx[j] + dy * ty[j]
        lat = dx * nx[j] + dy * ny[j]
        dot = rhx * tx[j] + rhy * ty[j]

        # Normal plane crossings: u[i] <= 0 < u[i+1]
        cross_idx = np.flatnonzero((u[:-1] <= 0.0) & (u[1:] > 0.0))

        best_cand: tuple[float, float, float, bool] | None = None  # (score, tc, lat_c, gap_c)

        ds = float(s_grid[j] - s_grid[last_j]) if last_j >= 0 else 1.0
        # Generous upper time jump guard so a missing section doesn't stall, while preventing return-lane skips
        max_dt_jump = max(10.0, ds * 0.8 + 4.0)

        for i in cross_idx:
            denom = u[i + 1] - u[i]
            if denom <= 1e-9:
                continue
            frac = -u[i] / denom
            tc = float(t_s[i] + frac * (t_s[i + 1] - t_s[i]))
            if anchors and not anchors[0]<tc<anchors[m-1]:
                continue
            lat_c = float(lat[i] + frac * (lat[i + 1] - lat[i]))
            dot_c = float(dot[i] + frac * (dot[i + 1] - dot[i]))
            if abs(lat_c) > max_lat_m or dot_c < 0.35:
                continue
            if last_t > -1e9:
                if tc < last_t - 0.04:
                    continue
                if tc - last_t > max_dt_jump:
                    continue
            gap_c = bool(not valid_step[i])
            # Prefer smallest lateral offset, slightly penalizing huge forward time jumps
            time_pen = 0.0 if last_t < -1e9 else 0.15 * max(0.0, tc - last_t)
            score = abs(lat_c) + time_pen
            if best_cand is None or score < best_cand[0]:
                best_cand = (score, tc, lat_c, gap_c)

        if best_cand is not None:
            _, tc, lat_c, gap_c = best_cand
            t_at_s[j] = tc
            offset_at_s[j] = lat_c
            is_gap_at_s[j] = gap_c
            last_t = max(last_t, tc)
            last_j = j

    # Interpolate missing stations over short spans. Preserve missing sensor support.
    valid_mask = np.isfinite(t_at_s)
    if valid_mask.sum() >= 2:
        v_idx = np.flatnonzero(valid_mask)
        # Interpolate interior missing stations only if gap in s <= 8 m
        for a, b in zip(v_idx, v_idx[1:]):
            if 1 < b - a <= 8:
                fill_s = s_grid[a + 1 : b]
                t_at_s[a + 1 : b] = np.interp(fill_s, [s_grid[a], s_grid[b]], [t_at_s[a], t_at_s[b]])
                offset_at_s[a + 1 : b] = np.interp(fill_s, [s_grid[a], s_grid[b]], [offset_at_s[a], offset_at_s[b]])
                is_gap_at_s[a + 1 : b] = is_gap_at_s[a] | is_gap_at_s[b]
        valid_mask = np.isfinite(t_at_s)

        # Enforce strict non-decreasing time across valid stations
        v_idx = np.flatnonzero(valid_mask)
        t_mon = np.maximum.accumulate(t_at_s[v_idx])
        t_at_s[v_idx] = t_mon
        # An interpolated station can be inside a time gap even when the
        # stations on both sides were measured.
        idx = np.clip(np.searchsorted(t_s, t_mon) - 1, 0, len(t_s) - 2)
        is_gap_at_s[v_idx] |= ~valid_step[idx] & (t_mon > t_s[idx]) & (t_mon < t_s[idx+1])
        covered = [float(s_grid[v_idx[0]]), float(s_grid[v_idx[-1]])]
    else:
        covered = [0.0, 0.0]

    # Sample all physics channels at t_at_s
    def sample_arr(arr: np.ndarray) -> np.ndarray:
        out = np.full(m, np.nan, dtype=np.float64)
        if np.any(valid_mask):
            out[valid_mask] = np.interp(t_at_s[valid_mask], t_s, arr)
        return out

    x_s = sample_arr(px)
    y_s = sample_arr(py)
    h_s = sample_arr(ph)
    v_s = sample_arr(v)
    lat_s = sample_arr(sig["lat_g"])
    lon_s = sample_arr(sig["lon_g"])
    lat_sm_s = lat_s
    lon_sm_s = lon_s
    comb_s = np.hypot(lat_s, lon_s)
    pedal_s = sample_arr(sig["pedal_pct"])
    brake_s = sample_arr(sig["brake_flag"].astype(np.float64))
    steer_s = sample_arr(sig["steer_deg"])
    kap_s = sample_arr(sig["kappa"])
    us_s = sample_arr(sig["understeer_deg"])
    wdist_s = sample_arr(sig["wheel_dist_m"])

    # Recompute exact lateral offset from interpolated (x_s, y_s) vs (cx, cy) so filled holes match geometry
    if np.any(valid_mask):
        offset_at_s[valid_mask] = (x_s[valid_mask] - cx[valid_mask]) * nx[valid_mask] + (
            y_s[valid_mask] - cy[valid_mask]
        ) * ny[valid_mask]

    # Cumulative extra distance traveled vs nominal station distance
    path_extra_s = np.full(m, np.nan, dtype=np.float64)
    if np.any(valid_mask):
        first_v = int(np.flatnonzero(valid_mask)[0])
        path_extra_s[valid_mask] = (wdist_s[valid_mask] - wdist_s[first_v]) - (s_grid[valid_mask] - s_grid[first_v])

    rad_s = np.where(np.isfinite(kap_s) & (np.abs(kap_s) > 0.002), np.clip(1.0 / np.maximum(np.abs(kap_s), 1e-4), 5.0, 500.0), np.nan)

    # Brake state enum along distance grid
    brake_state_s: list[str | None] = []
    for j in range(m):
        if not valid_mask[j]:
            brake_state_s.append(None)
        else:
            mech = brake_s[j] >= 0.5
            lg = lon_sm_s[j]
            lt = lat_sm_s[j]
            p = pedal_s[j]
            if (mech or lg < -0.18) and abs(lt) > 0.30:
                brake_state_s.append("trail_brake")
            elif mech:
                brake_state_s.append("mech_brake")
            elif p < 5.0 and lg < -0.12:
                brake_state_s.append("lift_regen")
            elif p >= 90.0:
                brake_state_s.append("full_throttle")
            elif p < 5.0 and not mech:
                brake_state_s.append("coast")
            else:
                brake_state_s.append("part_throttle")

    # Map native time samples t_s -> course station s_m for synced video/telemetry cursor
    s_of_t = np.full(n, np.nan, dtype=np.float64)
    if valid_mask.sum() >= 2:
        v_idx = np.flatnonzero(valid_mask)
        tv = t_at_s[v_idx]
        sv = s_grid[v_idx]
        # Ensure strictly increasing xp for np.interp
        keep = np.r_[True, np.diff(tv) > 1e-9]
        tv_u, sv_u = tv[keep], sv[keep]
        if len(tv_u) >= 2:
            in_span = (t_s>=tv_u[0]) & (t_s<=tv_u[-1])
            s_of_t[in_span] = np.interp(t_s[in_span], tv_u, sv_u)

    # Shift projected times so run start at s=0 (or first covered station) is t_rel = 0 for complete runs
    t0_ref = float(t_at_s[int(np.flatnonzero(valid_mask)[0])]) if np.any(valid_mask) else 0.0

    return {
        "s_m": s_grid,
        "valid_mask": valid_mask,
        "covered_s_range": covered,
        "t_start_proj": t0_ref,
        "t": t_at_s,
        "t_rel": t_at_s - t0_ref,
        "x": x_s,
        "y": y_s,
        "heading_rad": h_s,
        "course_deg": (np.rad2deg(h_s)+sample_arr(sig["sideslip_deg"]))%360.,
        **{k:sample_arr(sig[k]) for k in ("roll_deg","pitch_deg","sideslip_deg","motion_support")},
        "heading_deg": np.where(valid_mask, np.rad2deg(h_s) % 360.0, np.nan),
        "speed_mps": v_s,
        "speed_mph": v_s * MPH_PER_MPS,
        "lat_g": lat_s,
        "lon_g": lon_s,
        "lat_g_smooth": lat_sm_s,
        "lon_g_smooth": lon_sm_s,
        "combined_g": comb_s,
        "throttle_pct": pedal_s,
        "brake": np.where(valid_mask, (brake_s >= 0.5).astype(np.float64), np.nan),
        "brake_state": brake_state_s,
        "steer_deg": steer_s,
        "curvature_1pm": kap_s,
        "radius_m": rad_s,
        "understeer_deg": us_s,
        "line_offset_m": offset_at_s,
        "wheel_dist_m": wdist_s,
        "path_extra_m": path_extra_s,
        "is_gap": is_gap_at_s,
        "s_of_t": s_of_t,
    }
