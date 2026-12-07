"""Deep per-segment, braking-zone, line-choice, cone-clearance, and G-G friction circle metrics."""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any

import numpy as np

from .signals import (
    G_FILTER_WINDOW_S,
    MPH_PER_MPS,
    STANDARD_GRAVITY,
    STEER_YAW_LEAD_S,
    SUSTAINED_BRAKE_WINDOW_S,
    SUSTAINED_LOAD_WINDOW_S,
    _continuous_blocks,
    corner_sustained_loads,
    sustained_scalar_peak,
)

# Model 3 physical footprint for fallback OBB clearance if clearances/<run_id>.json is absent
MODEL3_HALF_LENGTH_M = 2.360
MODEL3_HALF_WIDTH_M = 0.925
CONE_BASE_RADIUS_M = 0.180
NEAR_HIT_THRESHOLD_M = 0.30

# Model 3 physical parameters for Session Health wheel-power & heat-trend modeling
VEHICLE_MASS_KG = 1850.0
HEAT_BREAK_MIN = 40.0
AERO_CDA_M2 = 0.51
AIR_DENSITY_KGM3 = 1.225
TIRE_CRR = 0.011


def _weighted_percentile(values: np.ndarray, weights: np.ndarray, q: float) -> float:
    if len(values) == 0:
        return 0.0
    total_w = float(np.sum(weights))
    if total_w <= 0.0:
        return float(np.percentile(values, q * 100.0))
    order = np.argsort(values)
    v_sorted = values[order]
    w_sorted = weights[order]
    cdf = np.cumsum(w_sorted) - 0.5 * w_sorted
    return float(np.interp(q * total_w, cdf, v_sorted))


def compute_event_grip_envelope(
    prepared_runs: list[dict[str, Any]],
    ackermann: dict[str, float],
) -> dict[str, float]:
    """Auto-calibrate event tire/surface grip envelope from active driving across all runs."""
    comb_list: list[np.ndarray] = []
    lat_list: list[np.ndarray] = []
    brk_list: list[np.ndarray] = []
    acc_list: list[np.ndarray] = []

    for sig in prepared_runs:
        valid = np.r_[sig["valid_step"], True]
        moving = valid & (sig["speed_mps"] > 4.0)
        if not np.any(moving):
            continue
        comb_list.append(sig["combined_g"][moving])
        lat_list.append(np.abs(sig["lat_g"][moving]))
        neg_lon = -sig["lon_g"][moving]
        brk_list.append(neg_lon[neg_lon > 0.05])
        pos_lon = sig["lon_g"][moving]
        acc_list.append(pos_lon[pos_lon > 0.05])

    if comb_list:
        all_comb = np.concatenate(comb_list)
        all_lat = np.concatenate(lat_list)
        p98_comb = float(np.clip(np.percentile(all_comb, 98.0), 0.85, 1.85))
        peak_lat = float(np.percentile(all_lat, 99.5))
    else:
        p98_comb, peak_lat = 1.15, 1.10

    brk_cat = np.concatenate([b for b in brk_list if len(b)]) if any(len(b) for b in brk_list) else np.array([0.9])
    acc_cat = np.concatenate([a for a in acc_list if len(a)]) if any(len(a) for a in acc_list) else np.array([0.55])

    return {
        "p98_combined_g": round(p98_comb, 3),
        "peak_lat_g": round(peak_lat, 3),
        "peak_brake_g": round(float(np.percentile(brk_cat, 99.5)), 3),
        "peak_accel_g": round(float(np.percentile(acc_cat, 99.5)), 3),
        "g_filter_window_s": round(float(G_FILTER_WINDOW_S), 3),
        "ackermann_steer_ratio": ackermann["ackermann_steer_ratio"],
        "ackermann_gain_deg_per_1pm": ackermann["ackermann_gain_deg_per_1pm"],
    }


def _fallback_obb_clearance(proj: dict[str, Any], cone_map: dict[str, Any]) -> dict[str, Any]:
    """Compute Model 3 oriented-bounding-box clearance to cones when vision clearances are absent."""
    s_m = proj["s_m"]
    m = len(s_m)
    c_left = np.full(m, np.nan, dtype=np.float64)
    c_right = np.full(m, np.nan, dtype=np.float64)
    c_min = np.full(m, np.nan, dtype=np.float64)
    nearest_id: list[str | None] = [None] * m
    nearest_part: list[str | None] = [None] * m
    tightest: list[dict[str, Any]] = []

    cones = cone_map.get("cones") or []
    if not cones:
        return {
            "clearance_left_m": c_left,
            "clearance_right_m": c_right,
            "clearance_min_m": c_min,
            "nearest_cone_id": nearest_id,
            "nearest_part": nearest_part,
            "side_cam_verified": [],
            "tightest_passes": [],
        }

    cone_xy = np.array([[float(c["x"]), float(c["y"])] for c in cones], dtype=np.float64)
    cone_ids = [str(c.get("id", f"cone_{i}")) for i, c in enumerate(cones)]
    valid = proj["valid_mask"]
    px = proj["x"]
    py = proj["y"]
    ph = proj["heading_rad"]

    for j in np.flatnonzero(valid):
        fx = math.sin(ph[j])
        fy = math.cos(ph[j])
        # Right vector = [cos(h), -sin(h)], Left vector = [-cos(h), sin(h)]
        rx = fy
        ry = -fx
        dx = cone_xy[:, 0] - px[j]
        dy = cone_xy[:, 1] - py[j]
        # Longitudinal (+forward) and lateral (+right, -left) in car body frame
        bx = dx * fx + dy * fy
        by = dx * rx + dy * ry

        # Only consider cones within 8 m longitudinally and 12 m laterally
        near_mask = (np.abs(bx) <= 8.0) & (np.abs(by) <= 12.0)
        if not np.any(near_mask):
            continue
        idxs = np.flatnonzero(near_mask)
        best_l = math.inf
        best_r = math.inf
        best_any = math.inf
        best_cid = None
        best_part = None
        for idx in idxs:
            ex = max(0.0, abs(float(bx[idx])) - MODEL3_HALF_LENGTH_M)
            ey = max(0.0, abs(float(by[idx])) - MODEL3_HALF_WIDTH_M)
            dist = max(0.0, math.hypot(ex, ey) - CONE_BASE_RADIUS_M)
            if by[idx] < 0.0:
                if dist < best_l:
                    best_l = dist
            else:
                if dist < best_r:
                    best_r = dist
            if dist < best_any:
                best_any = dist
                best_cid = cone_ids[idx]
                fb = "F" if bx[idx] >= 0.0 else "R"
                lr = "L" if by[idx] < 0.0 else "R"
                best_part = fb + lr
        if math.isfinite(best_l):
            c_left[j] = best_l
        if math.isfinite(best_r):
            c_right[j] = best_r
        if math.isfinite(best_any):
            c_min[j] = best_any
            nearest_id[j] = best_cid
            nearest_part[j] = best_part

    # Collect local tightest passes (< 1.2 m, separated by >= 8 m)
    cand = np.flatnonzero(np.isfinite(c_min) & (c_min < 1.2))
    if len(cand):
        order = cand[np.argsort(c_min[cand])]
        used_s: list[float] = []
        for j in order:
            sj = float(s_m[j])
            if any(abs(sj - u) < 8.0 for u in used_s):
                continue
            used_s.append(sj)
            cl = c_left[j]
            cr = c_right[j]
            side = "left" if (np.isfinite(cl) and (not np.isfinite(cr) or cl <= cr)) else "right"
            cm = float(c_min[j])
            tightest.append(
                {
                    "s_m": round(sj, 1),
                    "clearance_m": round(cm, 3),
                    "side": side,
                    "cone_id": nearest_id[j],
                    "nearest_part": nearest_part[j],
                    "hit_risk": bool(cm < NEAR_HIT_THRESHOLD_M),
                }
            )
            if len(tightest) >= 8:
                break

    return {
        "clearance_left_m": c_left,
        "clearance_right_m": c_right,
        "clearance_min_m": c_min,
        "nearest_cone_id": nearest_id,
        "nearest_part": nearest_part,
        "side_cam_verified": [],
        "tightest_passes": tightest,
    }


def attach_clearance(
    proj: dict[str, Any],
    clearance_doc: dict[str, Any] | None,
    cone_map: dict[str, Any] | None,
) -> dict[str, Any]:
    """Align vision clearance onto the 1 m course grid, falling back to OBB if cone_map is present."""
    s_m = proj["s_m"]
    m = len(s_m)
    if clearance_doc and clearance_doc.get("s_m"):
        src_s = np.asarray(clearance_doc["s_m"], dtype=np.float64)

        def to_grid(raw_list: list[Any] | None) -> np.ndarray:
            out = np.full(m, np.nan, dtype=np.float64)
            if not raw_list or len(raw_list) != len(src_s):
                return out
            arr = np.array([np.nan if v is None else float(v) for v in raw_list], dtype=np.float64)
            ok = np.isfinite(arr)
            if not np.any(ok):
                return out
            # Snap each target station to nearest valid source station within 2.5 m
            idx = np.searchsorted(src_s, s_m)
            for j in range(m):
                if not proj["valid_mask"][j]:
                    continue
                cands = [k for k in (idx[j] - 1, idx[j]) if 0 <= k < len(src_s) and np.isfinite(arr[k]) and abs(src_s[k] - s_m[j]) <= 2.5]
                if len(cands) == 2:
                    k0, k1 = cands
                    if src_s[k1] > src_s[k0]:
                        out[j] = float(np.interp(s_m[j], [src_s[k0], src_s[k1]], [arr[k0], arr[k1]]))
                    else:
                        out[j] = float(arr[k0])
                elif len(cands) == 1:
                    out[j] = float(arr[cands[0]])
            return out

        c_left = to_grid(clearance_doc.get("clearance_left_m"))
        c_right = to_grid(clearance_doc.get("clearance_right_m"))
        c_min = to_grid(clearance_doc.get("clearance_min_m"))
        # Nearest cone id / part by nearest station within 2.5 m
        raw_ids = clearance_doc.get("nearest_cone_id") or []
        raw_parts = clearance_doc.get("nearest_part") or []
        nearest_id: list[str | None] = [None] * m
        nearest_part: list[str | None] = [None] * m
        if len(src_s) > 0:
            idx = np.clip(np.searchsorted(src_s, s_m), 0, len(src_s) - 1)
            for j in range(m):
                k = int(idx[j])
                if k > 0 and abs(src_s[k - 1] - s_m[j]) < abs(src_s[k] - s_m[j]):
                    k -= 1
                if abs(src_s[k] - s_m[j]) <= 2.5:
                    if k < len(raw_ids):
                        nearest_id[j] = raw_ids[k]
                    if k < len(raw_parts):
                        nearest_part[j] = raw_parts[k]
        return {
            "clearance_left_m": c_left,
            "clearance_right_m": c_right,
            "clearance_min_m": c_min,
            "nearest_cone_id": nearest_id,
            "nearest_part": nearest_part,
            "side_cam_verified": clearance_doc.get("side_cam_verified") or [],
            "tightest_passes": clearance_doc.get("tightest_passes") or [],
        }

    if cone_map and cone_map.get("cones"):
        return _fallback_obb_clearance(proj, cone_map)

    return {
        "clearance_left_m": np.full(m, np.nan, dtype=np.float64),
        "clearance_right_m": np.full(m, np.nan, dtype=np.float64),
        "clearance_min_m": np.full(m, np.nan, dtype=np.float64),
        "nearest_cone_id": [None] * m,
        "nearest_part": [None] * m,
        "side_cam_verified": [],
        "tightest_passes": [],
    }


def compute_steering_exit(
    sig: dict[str, Any],
    gate_t: float,
    stop_t: float,
    band_deg: float = 5.0,
    hold_s: float = 0.30,
    reapp_deg: float = 10.0,
) -> dict[str, Any]:
    """Exact piecewise-linear settled-steering unwind detection after a corner exit gate."""
    t = sig["t_s"]
    valid = sig["valid_step"]
    if stop_t <= gate_t + 1e-4 or len(t) < 2:
        return {"status": "Observation ended", "delay_s": None, "speed_mph": None}

    inner = t[(t > gate_t) & (t < stop_t)]
    ts = np.r_[gate_t, inner, stop_t]
    wheel = np.interp(ts, t, sig["steer_deg"])
    smallest = abs(float(wheel[0]))
    settled: float | None = gate_t if smallest <= band_deg else None

    for i in range(len(ts) - 1):
        start, end = float(ts[i]), float(ts[i + 1])
        seg_idx = int(np.clip(np.searchsorted(t, 0.5 * (start + end)) - 1, 0, len(valid) - 1))
        if not valid[seg_idx]:
            return {"status": "Recording gap", "delay_s": None, "speed_mph": None}
        w, z = float(wheel[i]), float(wheel[i + 1])
        pts = [start, end]
        if z != w:
            for b in (-band_deg, band_deg):
                if min(w, z) < b < max(w, z):
                    pts.append(start + (b - w) * (end - start) / (z - w))
        pts.sort()
        for lo, hi in zip(pts, pts[1:]):
            if hi <= lo:
                continue
            mid = float(np.interp(0.5 * (lo + hi), [start, end], [w, z]))
            if abs(mid) <= band_deg:
                if settled is None:
                    settled = lo
                if hi - settled >= hold_s - 1e-9:
                    return {
                        "status": "Settled",
                        "delay_s": round(settled - gate_t, 3),
                        "speed_mph": round(float(np.interp(settled, t, sig["speed_mps"])) * MPH_PER_MPS, 1),
                    }
            else:
                settled = None
        smallest = 0.0 if w * z <= 0.0 else min(smallest, abs(z))
        if abs(z) > smallest + reapp_deg:
            return {"status": "Renewed steering", "delay_s": None, "speed_mph": None}

    return {"status": "Observation ended", "delay_s": None, "speed_mph": None}


def _count_steer_reversals(steer_smooth: np.ndarray, min_swing_deg: float = 12.0) -> int:
    """Count meaningful steering direction reversals (sawtooth corrections) inside a single-direction corner."""
    if len(steer_smooth) < 5:
        return 0
    # Compress monotonic extrema with hysteresis `min_swing_deg`
    reversals = 0
    direction = 0  # +1 rising, -1 falling
    extreme = float(steer_smooth[0])
    for val in steer_smooth[1:]:
        v = float(val)
        if direction == 0:
            if v - extreme >= min_swing_deg:
                direction = 1
                extreme = v
            elif extreme - v >= min_swing_deg:
                direction = -1
                extreme = v
        elif direction == 1:
            if v > extreme:
                extreme = v
            elif extreme - v >= min_swing_deg:
                reversals += 1
                direction = -1
                extreme = v
        else:
            if v < extreme:
                extreme = v
            elif v - extreme >= min_swing_deg:
                reversals += 1
                direction = 1
                extreme = v
    # A clean single turn-in and unwind has 1 reversal (turn-in -> peak -> unwind); extra ones are mid-corner corrections
    return max(0, reversals - 1)


def compute_segment_metrics(
    sig: dict[str, Any],
    proj: dict[str, Any],
    seg: dict[str, Any],
    next_seg: dict[str, Any] | None,
    g_cap: float,
    clr: dict[str, Any],
) -> dict[str, Any]:
    """Compute complete motorsport metrics for one run on one auto-detected course segment."""
    s_m = proj["s_m"]
    valid_s = proj["valid_mask"]
    s0, s1 = float(seg["start_m"]), float(seg["end_m"])
    i0 = int(np.clip(np.searchsorted(s_m, s0), 0, len(s_m) - 1))
    i1 = int(np.clip(np.searchsorted(s_m, s1), 0, len(s_m) - 1))

    base: dict[str, Any] = {
        "id": seg["id"],
        "name": seg["name"],
        "type": seg["type"],
        "subtype": seg["subtype"],
        "direction": seg["direction"],
        "start_m": s0,
        "end_m": s1,
        "complete": False,
        "coverage_pct": 0.0,
        "split_s": None,
        "delta_vs_best_s": None,
        "delta_vs_purple_s": None,
        "entry_mph": None,
        "apex_mph": None,
        "apex_m": seg.get("apex_m"),
        "exit_mph": None,
        "max_mph": None,
        "mean_mph": None,
        "steering_exit_mph": None,
        "steering_unwind_delay_s": None,
        "steering_exit_status": None,
        "peak_lat_g": None,
        "sustained_08s_left_g": None,
        "sustained_08s_right_g": None,
        "sustained_08s_peak_g": None,
        "peak_brake_g": None,
        "regen_peak_g": None,
        "peak_accel_g": None,
        "peak_combined_g": None,
        "p95_combined_g": None,
        "traction_util_pct": None,
        "lift_m": None,
        "brake_start_m": None,
        "brake_release_m": None,
        "braking_dist_m": 0.0,
        "braking_dur_s": 0.0,
        "mech_brake_used": False,
        "trail_brake_dist_m": 0.0,
        "trail_brake_pct": 0.0,
        "throttle_on_m": None,
        "throttle_50_m": None,
        "throttle_90_m": None,
        "full_throttle_pct": 0.0,
        "brake_pct": 0.0,
        "regen_pct": 0.0,
        "coast_s": 0.0,
        "peak_steer_deg": None,
        "max_steer_rate_deg_s": None,
        "understeer_p90_deg": None,
        "understeer_mean_deg": None,
        "steer_reversals": 0,
        "entry_offset_m": None,
        "apex_offset_m": None,
        "exit_offset_m": None,
        "inside_apex_offset_m": None,
        "min_radius_m": None,
        "mean_radius_m": None,
        "path_length_m": None,
        "extra_distance_m": None,
        "dt_from_speed_s": None,
        "dt_from_distance_s": None,
        "min_clearance_m": None,
        "apex_inside_room_m": None,
        "clearance_side": None,
        "nearest_cone_id": None,
        "near_hit": False,
        "off_course": False,
        "max_abs_offset_m": None,
        "line_summary": None,
        "sub_turns": [],
        "coaching": [],
    }

    if i1 <= i0 or not (valid_s[i0] and valid_s[i1]):
        return base

    lo_t = float(proj["t"][i0])
    hi_t = float(proj["t"][i1])
    if not (math.isfinite(lo_t) and math.isfinite(hi_t) and hi_t > lo_t):
        return base

    t = sig["t_s"]
    valid_step = sig["valid_step"]
    left = np.maximum(t[:-1], lo_t)
    right = np.minimum(t[1:], hi_t)
    keep = valid_step & (right > left)
    if not np.any(keep):
        return base

    s_left, s_right = left[keep], right[keep]
    dt = s_right - s_left
    obs_dur = float(np.sum(dt))
    split_s = hi_t - lo_t
    coverage_pct = min(100.0, 100.0 * obs_dur / split_s)

    mid_t = 0.5 * (s_left + s_right)
    v_mid = np.interp(mid_t, t, sig["speed_mps"]) * MPH_PER_MPS
    lat_mid = np.interp(mid_t, t, sig["lat_g"])
    lon_mid = np.interp(mid_t, t, sig["lon_g"])
    comb_mid = np.hypot(lat_mid, lon_mid)
    pedal_left = sig["pedal_pct"][:-1][keep]
    brake_left = sig["brake_flag"][:-1][keep]
    steer_mid = np.interp(mid_t, t, sig["steer_deg"])
    steer_rate_mid = np.interp(mid_t, t, sig["steer_rate_deg_s"])
    us_mid = np.interp(mid_t, t, sig["understeer_deg"])

    # Speed stats + apex station
    entry_mph = float(np.interp(lo_t, t, sig["speed_mps"])) * MPH_PER_MPS
    exit_mph = float(np.interp(hi_t, t, sig["speed_mps"])) * MPH_PER_MPS
    seg_s_slice = slice(i0, i1 + 1)
    seg_valid_s = valid_s[seg_s_slice]
    s_local = s_m[seg_s_slice][seg_valid_s]
    v_local = proj["speed_mph"][seg_s_slice][seg_valid_s]
    lat_local = proj["lat_g"][seg_s_slice][seg_valid_s]
    lon_local = proj["lon_g"][seg_s_slice][seg_valid_s]
    lon_sm_local = proj["lon_g_smooth"][seg_s_slice][seg_valid_s]
    lat_sm_local = proj["lat_g_smooth"][seg_s_slice][seg_valid_s]
    pedal_local = proj["throttle_pct"][seg_s_slice][seg_valid_s]
    brake_local = proj["brake"][seg_s_slice][seg_valid_s]
    off_local = proj["line_offset_m"][seg_s_slice][seg_valid_s]
    rad_local = proj["radius_m"][seg_s_slice][seg_valid_s]

    if len(v_local):
        vmin_val = float(np.min(v_local))
        # When minimum speed is a flat trough (within 0.6 mph of vmin), pick peak-|lat_g| or center of trough
        near_min = np.flatnonzero(v_local <= vmin_val + 0.6)
        if len(near_min) > 1 and np.any(np.isfinite(lat_local[near_min])):
            best_sub = near_min[int(np.nanargmax(np.abs(lat_local[near_min])))]
            apex_mph = float(v_local[best_sub])
            apex_m = float(s_local[best_sub])
        else:
            vmin_idx = int(np.argmin(v_local))
            apex_mph = float(v_local[vmin_idx])
            apex_m = float(s_local[vmin_idx])
        vmax_mph = float(np.max(v_local))
    else:
        apex_mph = float(min(entry_mph, exit_mph, float(np.min(v_mid))))
        apex_m = seg.get("apex_m") or 0.5 * (s0 + s1)
        vmax_mph = float(max(entry_mph, exit_mph, float(np.max(v_mid))))
    mean_mph = float(np.average(v_mid, weights=dt))

    # Exact integrated wheel-speed path length through the segment
    path_length_m = float(np.interp(hi_t, t, sig["wheel_dist_m"]) - np.interp(lo_t, t, sig["wheel_dist_m"]))
    extra_distance_m = path_length_m - (s1 - s0)

    # Sustained 0.8 s cornering loads (exact piecewise-linear integral on raw unsmoothed lat_g)
    # Allow half-window margin at edges so peaks straddling a gate are not clipped
    lat_g_raw = sig.get("lat_g_raw", sig["lat_g"])
    win_lo = max(float(t[0]), lo_t - 0.5 * SUSTAINED_LOAD_WINDOW_S)
    win_hi = min(float(t[-1]), hi_t + 0.5 * SUSTAINED_LOAD_WINDOW_S)
    _, lat_peaks = corner_sustained_loads(t, lat_g_raw, valid_step, win_lo, win_hi, window=SUSTAINED_LOAD_WINDOW_S)
    sust_left = lat_peaks["left"][1] if "left" in lat_peaks else None
    sust_right = lat_peaks["right"][1] if "right" in lat_peaks else None
    sust_vals = [x for x in (sust_left, sust_right) if x is not None]
    sust_peak = max(sust_vals) if sust_vals else None

    peak_lat_g = float(np.max(np.abs(lat_mid)))
    peak_brake_g = float(max(0.0, -np.min(lon_mid)))
    peak_accel_g = float(max(0.0, np.max(lon_mid)))
    regen_mask = (pedal_left < 5.0) & (brake_left < 0.5) & (lon_mid < -0.05)
    regen_peak_g = float(-np.min(lon_mid[regen_mask])) if np.any(regen_mask) else 0.0
    peak_combined_g = float(np.max(comb_mid))
    p95_combined_g = _weighted_percentile(comb_mid, dt, 0.95)
    traction_util_pct = min(100.0, 100.0 * float(np.average(comb_mid, weights=dt)) / max(g_cap, 0.5))

    # Braking & throttle inside segment (plus up to 20 m approach before non-straight corners for lift/brake points)
    app_i0 = int(np.clip(np.searchsorted(s_m, max(0.0, s0 - 20.0)), 0, i0)) if seg["type"] != "straight" else i0
    app_slice = slice(app_i0, i1 + 1)
    app_valid = valid_s[app_slice]
    s_app = s_m[app_slice][app_valid]
    lon_app = proj["lon_g_smooth"][app_slice][app_valid]
    lat_app = proj["lat_g_smooth"][app_slice][app_valid]
    ped_app = proj["throttle_pct"][app_slice][app_valid]
    brk_app = proj["brake"][app_slice][app_valid]
    t_app = proj["t"][app_slice][app_valid]

    in_brk_app = (brk_app >= 0.5) | (lon_app <= -0.25)
    lift_m = None
    brake_start_m = None
    brake_release_m = None
    braking_dist_m = 0.0
    braking_dur_s = 0.0
    mech_brake_used = bool(np.any(brk_app >= 0.5))
    trail_brake_dist_m = 0.0

    if np.any(in_brk_app):
        # Find the primary braking episode affecting this segment (must end >= s0 - 2 m)
        ch = np.diff(np.r_[0, in_brk_app.astype(np.int8), 0])
        b_starts = np.flatnonzero(ch == 1)
        b_ends = np.flatnonzero(ch == -1) - 1
        qual = [(a, b) for a, b in zip(b_starts, b_ends) if s_app[b] >= s0 - 2.0 and (s_app[b] - s_app[a] >= 3.0 or np.any(brk_app[a : b + 1] >= 0.5))]
        if qual:
            # Pick longest/heaviest braking episode
            a, b = max(qual, key=lambda ab: float(-np.min(lon_app[ab[0] : ab[1] + 1])) * (s_app[ab[1]] - s_app[ab[0]] + 2.0))
            brake_start_m = float(s_app[a])
            brake_release_m = float(s_app[b])
            braking_dist_m = max(0.0, brake_release_m - brake_start_m)
            braking_dur_s = max(0.0, float(t_app[b] - t_app[a]))
            # Walk back from brake_start to find throttle lift (last point where pedal >= 50%)
            pre_hi = np.flatnonzero(ped_app[: a + 1] >= 50.0)
            if len(pre_hi):
                lift_m = float(s_app[int(pre_hi[-1])])
            else:
                lift_m = brake_start_m

    # Trail braking inside segment
    trail_pts = ((brake_local >= 0.5) | (lon_sm_local <= -0.18)) & (np.abs(lat_sm_local) >= 0.30)
    if len(s_local) >= 2 and np.any(trail_pts):
        step_s = float(np.median(np.diff(s_local)))
        trail_brake_dist_m = float(np.sum(trail_pts)) * step_s
    trail_time_mask = ((brake_left >= 0.5) | (lon_mid <= -0.18)) & (np.abs(lat_mid) >= 0.30)
    trail_brake_pct = 100.0 * float(np.sum(dt[trail_time_mask])) / obs_dur

    # Throttle pickup after apex (or from start on straights)
    search_from_m = apex_m if seg["type"] != "straight" else s0
    post_mask = s_local >= search_from_m - 1.0
    s_post = s_local[post_mask]
    p_post = pedal_local[post_mask]
    throttle_50_m = None
    throttle_90_m = None
    if len(s_post):
        idx50 = np.flatnonzero(p_post >= 50.0)
        if len(idx50):
            throttle_50_m = float(s_post[int(idx50[0])])
        idx90 = np.flatnonzero(p_post >= 90.0)
        if len(idx90):
            throttle_90_m = float(s_post[int(idx90[0])])

    full_throttle_pct = 100.0 * float(np.sum(dt[pedal_left >= 90.0])) / obs_dur
    brake_pct = 100.0 * float(np.sum(dt[brake_left >= 0.5])) / obs_dur
    regen_pct = 100.0 * float(np.sum(dt[(pedal_left < 5.0) & (brake_left < 0.5) & (lon_mid < -0.12)])) / obs_dur
    # Genuine coasting hesitation: uninterrupted >= 0.25 s stretches off-throttle, off-brake,
    # low regen (|lon_g| < 0.12g), AND low lateral load (|lat_g| < 0.48g), ignoring brief slalom transitions.
    coast_mask = (pedal_left < 5.0) & (brake_left < 0.5) & (lon_mid > -0.12) & (lon_mid < 0.12) & (np.abs(lat_mid) < 0.48)
    coast_s = 0.0
    if np.any(coast_mask):
        c_ch = np.diff(np.r_[0, coast_mask.astype(np.int8), 0])
        for ca, cb in zip(np.flatnonzero(c_ch == 1), np.flatnonzero(c_ch == -1)):
            dur_c = float(np.sum(dt[ca:cb]))
            if dur_c >= 0.25:
                coast_s += dur_c

    # Steering & understeer
    peak_steer_deg = float(np.max(np.abs(steer_mid)))
    max_steer_rate = float(np.max(np.abs(steer_rate_mid)))
    us_active = us_mid[np.abs(lat_mid) > 0.25]
    if len(us_active) >= 3:
        understeer_p90 = float(np.percentile(us_active, 90.0))
        understeer_mean = float(np.mean(us_active))
    else:
        understeer_p90 = 0.0
        understeer_mean = 0.0

    # Steering reversals only meaningful inside single-direction corners (not slaloms/chicanes)
    steer_reversals = 0
    if seg["direction"] in ("left", "right"):
        t_in = (t >= lo_t) & (t <= hi_t)
        if int(np.sum(t_in)) >= 6:
            steer_reversals = _count_steer_reversals(sig["steer_smooth"][t_in], min_swing_deg=12.0)

    # Steering unwind after exit gate
    stop_t = float(t[-1])
    if next_seg is not None:
        j_next = int(np.clip(np.searchsorted(s_m, float(next_seg["end_m"])), 0, len(s_m) - 1))
        if valid_s[j_next] and math.isfinite(proj["t"][j_next]):
            stop_t = float(proj["t"][j_next])
    se = compute_steering_exit(sig, hi_t, stop_t)

    # Line geometry & curvature radius
    entry_offset_m = float(off_local[0]) if len(off_local) else None
    exit_offset_m = float(off_local[-1]) if len(off_local) else None
    apex_off_idx = int(np.argmin(np.abs(s_local - apex_m))) if len(s_local) else 0
    apex_offset_m = float(off_local[apex_off_idx]) if len(off_local) else None
    max_abs_offset_m = float(np.nanmax(np.abs(off_local))) if (len(off_local) and np.any(np.isfinite(off_local))) else None

    # Inside offset relative to turn direction (+ = tighter/more inside, - = wider/more outside)
    inside_apex_offset_m = None
    if apex_offset_m is not None:
        if seg["direction"] == "left":
            inside_apex_offset_m = apex_offset_m
        elif seg["direction"] == "right":
            inside_apex_offset_m = -apex_offset_m

    fin_rad = rad_local[np.isfinite(rad_local)]
    min_radius_m = float(np.percentile(fin_rad, 10.0)) if len(fin_rad) >= 3 else (float(np.min(fin_rad)) if len(fin_rad) else None)
    mean_radius_m = float(np.median(fin_rad)) if len(fin_rad) else None

    # Cone clearance & apex inside room
    cl_seg = clr["clearance_left_m"][seg_s_slice]
    cr_seg = clr["clearance_right_m"][seg_s_slice]
    cm_seg = clr["clearance_min_m"][seg_s_slice]
    cid_seg = clr["nearest_cone_id"][seg_s_slice]
    s_seg_all = s_m[seg_s_slice]

    min_clearance_m = None
    clearance_side = None
    nearest_cone_id = None
    near_hit = False
    if np.any(np.isfinite(cm_seg)):
        k_min = int(np.nanargmin(cm_seg))
        min_clearance_m = float(cm_seg[k_min])
        cl_k = cl_seg[k_min]
        cr_k = cr_seg[k_min]
        clearance_side = "left" if (np.isfinite(cl_k) and (not np.isfinite(cr_k) or cl_k <= cr_k)) else "right"
        nearest_cone_id = cid_seg[k_min]
        near_hit = bool(min_clearance_m < NEAR_HIT_THRESHOLD_M)

    apex_inside_room_m = None
    if seg["direction"] in ("left", "right"):
        seg_span = max(1.0, s1 - s0)
        core_lo = min(apex_m - 12.0, s0 + 0.15 * seg_span)
        core_hi = max(apex_m + 12.0, s1 - 0.15 * seg_span)
        near_apex = (s_seg_all >= core_lo) & (s_seg_all <= core_hi)
        inside_arr = cl_seg[near_apex] if seg["direction"] == "left" else cr_seg[near_apex]
        if np.any(np.isfinite(inside_arr)):
            apex_inside_room_m = float(np.nanmin(inside_arr))

    # Nested sub-turn stats for slaloms / chicanes / double-apex corners
    sub_turns_out: list[dict[str, Any]] = []
    for st in seg.get("sub_turns") or []:
        st_i0 = int(np.clip(np.searchsorted(s_m, float(st["start_m"])), 0, len(s_m) - 1))
        st_i1 = int(np.clip(np.searchsorted(s_m, float(st["end_m"])), 0, len(s_m) - 1))
        if st_i1 > st_i0 and valid_s[st_i0] and valid_s[st_i1]:
            st_lo = float(proj["t"][st_i0])
            st_hi = float(proj["t"][st_i1])
            _, st_peaks = corner_sustained_loads(
                t, lat_g_raw, valid_step,
                max(float(t[0]), st_lo - 0.4), min(float(t[-1]), st_hi + 0.4),
                window=SUSTAINED_LOAD_WINDOW_S,
            )
            st_v = proj["speed_mph"][st_i0 : st_i1 + 1]
            st_lat = proj["lat_g"][st_i0 : st_i1 + 1]
            st_off = proj["line_offset_m"][st_i0 : st_i1 + 1]
            st_dir = st["direction"]
            st_sust = st_peaks[st_dir][1] if st_dir in st_peaks else None
            st_apex_v = float(np.nanmin(st_v)) if np.any(np.isfinite(st_v)) else None
            st_peak_g = float(np.nanmax(np.abs(st_lat))) if np.any(np.isfinite(st_lat)) else None
            st_apex_idx = int(np.nanargmin(st_v)) if np.any(np.isfinite(st_v)) else 0
            st_off_val = float(st_off[st_apex_idx]) if np.isfinite(st_off[st_apex_idx]) else None
            sub_turns_out.append(
                {
                    "index": st["index"],
                    "direction": st_dir,
                    "start_m": st["start_m"],
                    "end_m": st["end_m"],
                    "split_s": round(st_hi - st_lo, 3),
                    "apex_mph": round(st_apex_v, 1) if st_apex_v is not None else None,
                    "peak_lat_g": round(st_peak_g, 2) if st_peak_g is not None else None,
                    "sustained_08s_g": round(st_sust, 2) if st_sust is not None else None,
                    "apex_offset_m": round(st_off_val, 2) if st_off_val is not None else None,
                }
            )

    base.update(
        {
            "complete": True,
            "coverage_pct": round(coverage_pct, 1),
            "split_s": round(split_s, 4),
            "entry_mph": round(entry_mph, 1),
            "apex_mph": round(apex_mph, 1),
            "apex_m": round(apex_m, 1),
            "exit_mph": round(exit_mph, 1),
            "max_mph": round(vmax_mph, 1),
            "mean_mph": round(mean_mph, 1),
            "steering_exit_mph": se["speed_mph"],
            "steering_unwind_delay_s": se["delay_s"],
            "steering_exit_status": se["status"],
            "peak_lat_g": round(peak_lat_g, 3),
            "sustained_08s_left_g": round(sust_left, 3) if sust_left is not None else None,
            "sustained_08s_right_g": round(sust_right, 3) if sust_right is not None else None,
            "sustained_08s_peak_g": round(sust_peak, 3) if sust_peak is not None else None,
            "peak_brake_g": round(peak_brake_g, 3),
            "regen_peak_g": round(regen_peak_g, 3),
            "peak_accel_g": round(peak_accel_g, 3),
            "peak_combined_g": round(peak_combined_g, 3),
            "p95_combined_g": round(p95_combined_g, 3),
            "traction_util_pct": round(traction_util_pct, 1),
            "lift_m": round(lift_m, 1) if lift_m is not None else None,
            "brake_start_m": round(brake_start_m, 1) if brake_start_m is not None else None,
            "brake_release_m": round(brake_release_m, 1) if brake_release_m is not None else None,
            "braking_dist_m": round(braking_dist_m, 1),
            "braking_dur_s": round(braking_dur_s, 3),
            "mech_brake_used": mech_brake_used,
            "trail_brake_dist_m": round(trail_brake_dist_m, 1),
            "trail_brake_pct": round(trail_brake_pct, 1),
            "throttle_on_m": round(throttle_50_m, 1) if throttle_50_m is not None else None,
            "throttle_50_m": round(throttle_50_m, 1) if throttle_50_m is not None else None,
            "throttle_90_m": round(throttle_90_m, 1) if throttle_90_m is not None else None,
            "full_throttle_pct": round(full_throttle_pct, 1),
            "brake_pct": round(brake_pct, 1),
            "regen_pct": round(regen_pct, 1),
            "coast_s": round(coast_s, 3),
            "peak_steer_deg": round(peak_steer_deg, 1),
            "max_steer_rate_deg_s": round(max_steer_rate, 1),
            "understeer_p90_deg": round(understeer_p90, 1),
            "understeer_mean_deg": round(understeer_mean, 1),
            "steer_reversals": int(steer_reversals),
            "entry_offset_m": round(entry_offset_m, 2) if entry_offset_m is not None else None,
            "apex_offset_m": round(apex_offset_m, 2) if apex_offset_m is not None else None,
            "exit_offset_m": round(exit_offset_m, 2) if exit_offset_m is not None else None,
            "inside_apex_offset_m": round(inside_apex_offset_m, 2) if inside_apex_offset_m is not None else None,
            "min_radius_m": round(min_radius_m, 1) if min_radius_m is not None else None,
            "mean_radius_m": round(mean_radius_m, 1) if mean_radius_m is not None else None,
            "path_length_m": round(path_length_m, 2),
            "extra_distance_m": round(extra_distance_m, 2),
            "min_clearance_m": round(min_clearance_m, 3) if min_clearance_m is not None else None,
            "apex_inside_room_m": round(apex_inside_room_m, 3) if apex_inside_room_m is not None else None,
            "clearance_side": clearance_side,
            "nearest_cone_id": nearest_cone_id,
            "near_hit": near_hit,
            "max_abs_offset_m": round(max_abs_offset_m, 2) if max_abs_offset_m is not None else None,
            "sub_turns": sub_turns_out,
        }
    )
    return base


def measure_run_braking_zones(
    sig: dict[str, Any],
    proj: dict[str, Any],
    event_zones: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Measure exact lift, brake-start, release, peak decel, and trail-braking per event braking zone."""
    s_m = proj["s_m"]
    valid = proj["valid_mask"]
    results: list[dict[str, Any]] = []

    for z in event_zones:
        lo_s = max(0.0, float(z["start_m"]) - 22.0)
        hi_s = min(float(s_m[-1]), float(z["end_m"]) + 18.0)
        i0 = int(np.searchsorted(s_m, lo_s))
        i1 = int(np.clip(np.searchsorted(s_m, hi_s), 0, len(s_m) - 1))
        sl = slice(i0, i1 + 1)
        ok = valid[sl]
        row: dict[str, Any] = {
            "id": z["id"],
            "name": z["name"],
            "segment_name": z.get("linked_segment_name") or z["name"],
            "linked_segment_id": z["linked_segment_id"],
            "covered": False,
            "braked": False,
            "type": "brake",
            "start_m": None,
            "end_m": None,
            "lift_m": None,
            "brake_start_m": None,
            "brake_release_m": None,
            "peak_decel_m": None,
            "entry_mph": None,
            "min_mph": None,
            "speed_drop_mph": 0.0,
            "braking_dist_m": 0.0,
            "braking_dur_s": 0.0,
            "peak_brake_g": 0.0,
            "peak_decel_g": 0.0,
            "sustained_04s_decel_g": None,
            "mean_decel_g": 0.0,
            "mech_brake_used": False,
            "trail_brake_dist_m": 0.0,
            "max_lat_during_brake_g": 0.0,
            "early_vs_best_m": None,
        }
        if int(np.sum(ok)) < 4:
            results.append(row)
            continue

        row["covered"] = True
        s_loc = s_m[sl][ok]
        t_loc = proj["t"][sl][ok]
        v_loc = proj["speed_mph"][sl][ok]
        lon_loc = proj["lon_g"][sl][ok]
        lon_sm = proj["lon_g_smooth"][sl][ok]
        lat_sm = proj["lat_g_smooth"][sl][ok]
        ped_loc = proj["throttle_pct"][sl][ok]
        brk_loc = proj["brake"][sl][ok]

        in_brk = (brk_loc >= 0.5) | (lon_sm <= -0.24)
        # Bridge <= 5 m gaps
        trues = np.flatnonzero(in_brk)
        if len(trues) == 0:
            results.append(row)
            continue
        bridged = in_brk.copy()
        for a, b in zip(trues, trues[1:]):
            if 1 < b - a <= 5:
                bridged[a : b + 1] = True
        ch = np.diff(np.r_[0, bridged.astype(np.int8), 0])
        starts = np.flatnonzero(ch == 1)
        ends = np.flatnonzero(ch == -1) - 1

        # Pick episode overlapping [z.start_m - 12, z.end_m + 12] with highest decel work
        best_ab = None
        best_score = -1.0
        for a, b in zip(starts, ends):
            if s_loc[b] < z["start_m"] - 12.0 or s_loc[a] > z["end_m"] + 12.0:
                continue
            score = float(-np.min(lon_loc[a : b + 1])) * (float(s_loc[b] - s_loc[a]) + 3.0)
            if score > best_score:
                best_score = score
                best_ab = (int(a), int(b))
        if best_ab is None:
            results.append(row)
            continue

        a, b = best_ab
        b_start_m = float(s_loc[a])
        b_rel_m = float(s_loc[b])
        pre_hi = np.flatnonzero(ped_loc[: a + 1] >= 50.0)
        lift_m = float(s_loc[int(pre_hi[-1])]) if len(pre_hi) else b_start_m
        peak_rel = a + int(np.argmin(lon_loc[a : b + 1]))
        peak_decel_g = float(max(0.0, -lon_loc[peak_rel]))
        mean_decel_g = float(max(0.0, -np.mean(lon_loc[a : b + 1])))
        entry_mph = float(v_loc[a])
        min_mph = float(np.min(v_loc[a : min(len(v_loc), b + 4)]))
        trail_mask = ((brk_loc[a : b + 1] >= 0.5) | (lon_sm[a : b + 1] <= -0.18)) & (np.abs(lat_sm[a : b + 1]) >= 0.30)
        ds_med = float(np.median(np.diff(s_loc))) if len(s_loc) > 1 else 1.0
        trail_m = float(np.sum(trail_mask)) * ds_med

        # Sustained 0.4 s decel G on native clock
        sust_brk = sustained_scalar_peak(
            sig["t_s"], np.maximum(0.0, -sig["lon_g"]), sig["valid_step"],
            float(t_loc[a]) - 0.1, float(t_loc[b]) + 0.1, window=SUSTAINED_BRAKE_WINDOW_S,
        )

        mech_used = bool(np.any(brk_loc[a : b + 1] >= 0.5))
        row.update(
            {
                "braked": True,
                "type": "brake" if mech_used else "regen",
                "start_m": round(b_start_m, 1),
                "end_m": round(b_rel_m, 1),
                "lift_m": round(lift_m, 1),
                "brake_start_m": round(b_start_m, 1),
                "brake_release_m": round(b_rel_m, 1),
                "peak_decel_m": round(float(s_loc[peak_rel]), 1),
                "entry_mph": round(entry_mph, 1),
                "min_mph": round(min_mph, 1),
                "speed_drop_mph": round(max(0.0, entry_mph - min_mph), 1),
                "braking_dist_m": round(max(0.0, b_rel_m - b_start_m), 1),
                "braking_dur_s": round(max(0.0, float(t_loc[b] - t_loc[a])), 3),
                "peak_brake_g": round(peak_decel_g, 3),
                "peak_decel_g": round(peak_decel_g, 3),
                "sustained_04s_decel_g": round(sust_brk[1], 3) if sust_brk else None,
                "mean_decel_g": round(mean_decel_g, 3),
                "mech_brake_used": mech_used,
                "trail_brake_dist_m": round(trail_m, 1),
                "max_lat_during_brake_g": round(float(np.max(np.abs(lat_sm[a : b + 1]))), 2),
            }
        )
        results.append(row)
    return results


def compute_gg_stats(sig: dict[str, Any], g_cap: float, lo_t: float | None = None, hi_t: float | None = None) -> dict[str, Any]:
    """Compute G-G friction circle traction utilization, 8-sector dwell, and 36-bin envelope polygon."""
    t = sig["t_s"]
    valid = np.r_[sig["valid_step"], True]
    mask = valid & (sig["speed_mps"] > 3.0)
    if lo_t is not None and hi_t is not None:
        mask &= (t >= lo_t) & (t <= hi_t)

    if not np.any(mask):
        return {
            "peak_combined_g": 0.0,
            "p95_combined_g": 0.0,
            "peak_lat_left_g": 0.0,
            "peak_lat_right_g": 0.0,
            "peak_brake_g": 0.0,
            "peak_accel_g": 0.0,
            "sustained_g": 0.0,
            "traction_util_pct": 0.0,
            "trail_brake_pct": 0.0,
            "quadrants_pct": {
                "pure_accel": 0.0, "pure_brake": 0.0,
                "corner_left": 0.0, "corner_right": 0.0,
                "trail_left": 0.0, "trail_right": 0.0,
                "power_left": 0.0, "power_right": 0.0,
            },
            "envelope_xy": [],
        }

    lat = sig["lat_g"][mask]
    lon = sig["lon_g"][mask]
    comb = np.hypot(lat, lon)

    t0 = lo_t if lo_t is not None else float(t[0])
    t1 = hi_t if hi_t is not None else float(t[-1])
    sust_comb = sustained_scalar_peak(t, sig["combined_g"], sig["valid_step"], t0, t1, window=SUSTAINED_LOAD_WINDOW_S)

    # Active cornering/braking traction utilization
    active = (np.abs(lat) > 0.25) | (lon < -0.20) | (sig["brake_flag"][mask] >= 1)
    util_src = comb[active] if np.any(active) else comb
    traction_util = min(100.0, 100.0 * float(np.mean(util_src)) / max(g_cap, 0.5))

    # 8-sector G-G dwell classification (on moving samples)
    n_m = float(len(comb))
    trail_l = (lat < -0.30) & (lon < -0.18)
    trail_r = (lat > 0.30) & (lon < -0.18)
    power_l = (lat < -0.30) & (lon > 0.15)
    power_r = (lat > 0.30) & (lon > 0.15)
    pure_brk = (np.abs(lat) <= 0.30) & (lon < -0.18)
    pure_acc = (np.abs(lat) <= 0.30) & (lon > 0.15)
    corn_l = (lat < -0.30) & (lon >= -0.18) & (lon <= 0.15)
    corn_r = (lat > 0.30) & (lon >= -0.18) & (lon <= 0.15)

    quadrants = {
        "pure_accel": round(100.0 * float(np.sum(pure_acc)) / n_m, 1),
        "pure_brake": round(100.0 * float(np.sum(pure_brk)) / n_m, 1),
        "corner_left": round(100.0 * float(np.sum(corn_l)) / n_m, 1),
        "corner_right": round(100.0 * float(np.sum(corn_r)) / n_m, 1),
        "trail_left": round(100.0 * float(np.sum(trail_l)) / n_m, 1),
        "trail_right": round(100.0 * float(np.sum(trail_r)) / n_m, 1),
        "power_left": round(100.0 * float(np.sum(power_l)) / n_m, 1),
        "power_right": round(100.0 * float(np.sum(power_r)) / n_m, 1),
    }

    # 36-bin (10 deg) polar 95th-percentile envelope polygon for G-G chart rendering
    # Omit empty angular bins so the closed polygon traces the real achieved traction boundary without (0,0) spikes.
    angles = np.arctan2(lon, lat)  # [-pi, pi]
    bins = np.linspace(-math.pi, math.pi, 37)
    envelope_xy: list[list[float]] = []
    for k in range(36):
        in_bin = (angles >= bins[k]) & (angles < bins[k + 1])
        cnt = int(np.sum(in_bin))
        if cnt == 0:
            continue
        theta = 0.5 * (bins[k] + bins[k + 1])
        r = float(np.percentile(comb[in_bin], 95.0)) if cnt >= 2 else float(np.max(comb[in_bin]))
        if r > 0.05:
            envelope_xy.append([round(r * math.cos(theta), 3), round(r * math.sin(theta), 3)])

    return {
        "peak_combined_g": round(float(np.max(comb)), 3),
        "p95_combined_g": round(float(np.percentile(comb, 95.0)), 3),
        "peak_lat_left_g": round(float(max(0.0, -np.min(lat))), 3),
        "peak_lat_right_g": round(float(max(0.0, np.max(lat))), 3),
        "peak_brake_g": round(float(max(0.0, -np.min(lon))), 3),
        "peak_accel_g": round(float(max(0.0, np.max(lon))), 3),
        "sustained_g": round(sust_comb[1], 3) if sust_comb else round(float(np.percentile(comb, 90.0)), 3),
        "traction_util_pct": round(traction_util, 1),
        "trail_brake_pct": round(quadrants["trail_left"] + quadrants["trail_right"], 1),
        "quadrants_pct": quadrants,
        "envelope_xy": envelope_xy,
    }


def enrich_cross_run_comparisons(
    runs_data: list[dict[str, Any]],
    segments: list[dict[str, Any]],
    event_braking_zones: list[dict[str, Any]],
    best_run_id: str | None,
) -> None:
    """Populate exact speed-vs-distance Δt decomposition, braking-point deltas, and tight-vs-wide line summaries."""
    by_id = {r["id"]: r for r in runs_data}
    best_run = by_id.get(best_run_id) if best_run_id else None

    # 1. Per-run vs best-run segment deltas, exact path-vs-speed decomposition, and braking point deltas
    if best_run is not None:
        best_t_grid = best_run["_proj"]["t_rel"]
        best_valid = best_run["_proj"]["valid_mask"]
        for r in runs_data:
            p = r["_proj"]
            delta_grid = np.full(len(p["s_m"]), np.nan, dtype=np.float64)
            both = p["valid_mask"] & best_valid
            if np.any(both):
                # Anchor cumulative delta to 0 at first mutually valid station (handles partial runs cleanly!)
                first_both = int(np.flatnonzero(both)[0])
                offset = float(p["t_rel"][first_both] - best_t_grid[first_both])
                delta_grid[both] = (p["t_rel"][both] - best_t_grid[both]) - offset
            p["cum_delta_best_s"] = delta_grid

            # Per-segment decomposition
            for i, sm in enumerate(r["segments"]):
                bm = best_run["segments"][i]
                if not sm["complete"] or not bm["complete"]:
                    continue
                dt_tot = sm["split_s"] - bm["split_s"]
                sm["delta_vs_best_s"] = round(dt_tot, 4)

                # Exact algebraic decomposition: t_A - t_B = 0.5*(1/v_A + 1/v_B)*(L_A - L_B) + 0.5*(L_A + L_B)*(1/v_A - 1/v_B)
                la, lb = sm["path_length_m"], bm["path_length_m"]
                ta, tb = sm["split_s"], bm["split_s"]
                if la and lb and ta and tb and la > 0.5 and lb > 0.5:
                    va = la / ta
                    vb = lb / tb
                    dt_dist = 0.5 * (1.0 / va + 1.0 / vb) * (la - lb)
                    dt_spd = 0.5 * (la + lb) * (1.0 / va - 1.0 / vb)
                    sm["dt_from_distance_s"] = round(dt_dist, 4)
                    sm["dt_from_speed_s"] = round(dt_spd, 4)

                    # Concise human-readable line summary ("which line does what")
                    parts: list[str] = []
                    if sm["inside_apex_offset_m"] is not None and bm["inside_apex_offset_m"] is not None:
                        d_in = sm["inside_apex_offset_m"] - bm["inside_apex_offset_m"]
                        if abs(d_in) >= 0.35:
                            parts.append(f"{abs(d_in):.1f} m {'tighter' if d_in > 0 else 'wider'} at apex")
                    if abs(la - lb) >= 0.5:
                        parts.append(f"{la - lb:+.1f} m path ({dt_dist:+.2f}s)")
                    if sm["exit_mph"] is not None and bm["exit_mph"] is not None:
                        d_ex = sm["exit_mph"] - bm["exit_mph"]
                        if abs(d_ex) >= 0.8:
                            parts.append(f"{d_ex:+.1f} mph exit")
                    sm["line_summary"] = ", ".join(parts) if parts else "Similar line to best"

            # Per-braking-zone early vs late brake comparison
            for i, bz in enumerate(r["braking_zones"]):
                bbz = best_run["braking_zones"][i]
                if bz["braked"] and bbz["braked"] and bz["brake_start_m"] is not None and bbz["brake_start_m"] is not None:
                    # Positive = braked EARLIER than best; Negative = braked LATER than best
                    bz["early_vs_best_m"] = round(bbz["brake_start_m"] - bz["brake_start_m"], 1)
    else:
        for r in runs_data:
            p = r["_proj"]
            p["cum_delta_best_s"] = np.zeros(len(p["s_m"]), dtype=np.float64)

    # 2. Event-level braking zone table across runs
    for i, z in enumerate(event_braking_zones):
        by_run: list[dict[str, Any]] = []
        b_starts: list[float] = []
        for r in runs_data:
            rb = r["braking_zones"][i]
            if rb["braked"]:
                b_starts.append(rb["brake_start_m"])
                by_run.append(
                    {
                        "run_id": r["id"],
                        "label": r["label"],
                        "lift_m": rb["lift_m"],
                        "brake_start_m": rb["brake_start_m"],
                        "brake_release_m": rb["brake_release_m"],
                        "braking_dist_m": rb["braking_dist_m"],
                        "entry_mph": rb["entry_mph"],
                        "min_mph": rb["min_mph"],
                        "peak_decel_g": rb["peak_decel_g"],
                        "trail_brake_dist_m": rb["trail_brake_dist_m"],
                        "mech_brake_used": rb["mech_brake_used"],
                        "early_vs_best_m": rb["early_vs_best_m"],
                    }
                )
        z["median_brake_start_m"] = round(float(np.median(b_starts)), 1) if b_starts else z["start_m"]
        z["by_run"] = by_run

    # 2b. Automatic off-course / shortcut detection (requires >= 3 runs covering a segment)
    for i, seg in enumerate(segments):
        path_lens = [
            float(r["segments"][i]["path_length_m"])
            for r in runs_data
            if r["segments"][i]["complete"] and r["segments"][i]["path_length_m"] is not None
        ]
        if len(path_lens) < 3:
            continue
        med_len = float(np.median(path_lens))
        for r in runs_data:
            sm = r["segments"][i]
            if not sm["complete"] or sm["path_length_m"] is None:
                continue
            pl = float(sm["path_length_m"])
            max_off = float(sm.get("max_abs_offset_m") or 0.0)
            is_shortcut = (pl < 0.84 * med_len and (med_len - pl) >= 6.0) or (
                max_off > 9.0 and pl < 0.90 * med_len
            )
            sm["off_course"] = bool(is_shortcut)

    for r in runs_data:
        r["suspected_off_course"] = any(sm.get("off_course") for sm in r["segments"])

    # 3. Event-level multi-run line comparison ("which line does what") per segment
    eligible_runs = [r for r in runs_data if (not r["dnf"]) and (r["cone_penalties"] == 0) and (not r["excluded"])]
    if not eligible_runs:
        eligible_runs = runs_data

    for i, seg in enumerate(segments):
        cands = [
            (r, r["segments"][i])
            for r in eligible_runs
            if r["segments"][i]["complete"] and not r["segments"][i].get("off_course")
        ]
        if len(cands) < 2 or seg["type"] == "straight":
            seg["line_comparison"] = None
            continue

        fastest_r, fastest_m = min(cands, key=lambda x: x[1]["split_s"])
        # Compare shortest-path / tightest-apex vs widest-arc / longest-path
        with_in = [(r, m) for r, m in cands if m["inside_apex_offset_m"] is not None]
        if len(with_in) >= 2:
            tight_r, tight_m = max(with_in, key=lambda x: x[1]["inside_apex_offset_m"])
            wide_r, wide_m = min(with_in, key=lambda x: x[1]["inside_apex_offset_m"])
            spread_m = tight_m["inside_apex_offset_m"] - wide_m["inside_apex_offset_m"]
        else:
            tight_r, tight_m = min(cands, key=lambda x: x[1]["path_length_m"])
            wide_r, wide_m = max(cands, key=lambda x: x[1]["path_length_m"])
            spread_m = wide_m["path_length_m"] - tight_m["path_length_m"]

        # Check coupled pair time (this corner + following segment) to see if wide exit beat tight apex!
        pair_winner = None
        if i + 1 < len(segments):
            t_next = tight_r["segments"][i + 1]
            w_next = wide_r["segments"][i + 1]
            if t_next["complete"] and w_next["complete"]:
                t_pair = tight_m["split_s"] + t_next["split_s"]
                w_pair = wide_m["split_s"] + w_next["split_s"]
                pair_winner = {
                    "tight_pair_s": round(t_pair, 3),
                    "wide_pair_s": round(w_pair, 3),
                    "winner": "tight" if t_pair <= w_pair else "wide",
                    "delta_s": round(abs(t_pair - w_pair), 3),
                }

        if tight_r["id"] == wide_r["id"] or spread_m < 0.35:
            summary = f"Consistent line across runs (apex spread {spread_m:.1f} m); {fastest_r['label']} fastest at {fastest_m['split_s']:.2f}s (exit {fastest_m['exit_mph']:.1f} mph)."
        else:
            dt_tw = wide_m["split_s"] - tight_m["split_s"]
            dv_ex = wide_m["exit_mph"] - tight_m["exit_mph"]
            winner_lbl = "Tighter line" if dt_tw > 0 else "Wider arc"
            summary = (
                f"{winner_lbl} won this segment by {abs(dt_tw):.2f}s: "
                f"Tight ({tight_r['label']}: {tight_m['path_length_m']:.1f}m, exit {tight_m['exit_mph']:.1f} mph) vs "
                f"Wide ({wide_r['label']}: {wide_m['path_length_m']:.1f}m, exit {wide_m['exit_mph']:.1f} mph, {dv_ex:+.1f} mph)."
            )
            if pair_winner and pair_winner["winner"] == "wide" and dt_tw > 0:
                summary += f" However, wide line gained net {pair_winner['delta_s']:.2f}s across corner + exit!"

        seg["line_comparison"] = {
            "apex_spread_m": round(float(spread_m), 2),
            "fastest_run_id": fastest_r["id"],
            "fastest_label": fastest_r["label"],
            "tightest": {
                "run_id": tight_r["id"],
                "label": tight_r["label"],
                "split_s": tight_m["split_s"],
                "path_length_m": tight_m["path_length_m"],
                "apex_mph": tight_m["apex_mph"],
                "exit_mph": tight_m["exit_mph"],
                "inside_apex_offset_m": tight_m["inside_apex_offset_m"],
                "apex_inside_room_m": tight_m["apex_inside_room_m"],
            },
            "widest": {
                "run_id": wide_r["id"],
                "label": wide_r["label"],
                "split_s": wide_m["split_s"],
                "path_length_m": wide_m["path_length_m"],
                "apex_mph": wide_m["apex_mph"],
                "exit_mph": wide_m["exit_mph"],
                "inside_apex_offset_m": wide_m["inside_apex_offset_m"],
                "apex_inside_room_m": wide_m["apex_inside_room_m"],
            },
            "coupled_pair": pair_winner,
            "summary": summary,
        }


def _parse_run_wall_ts(start_wall_iso: str | None, clock_str: str | None) -> float | None:
    """Parse run wall-clock timestamp in seconds for chronological cooldown & heat detection."""
    if start_wall_iso and isinstance(start_wall_iso, str):
        try:
            return datetime.fromisoformat(start_wall_iso.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    if clock_str and isinstance(clock_str, str):
        parts = clock_str.strip().split(":")
        if len(parts) == 3:
            try:
                return int(parts[0]) * 3600.0 + int(parts[1]) * 60.0 + float(parts[2])
            except ValueError:
                pass
    return None


def _compute_run_wot_power(
    sig: dict[str, Any],
    lo_t: float,
    hi_t: float,
) -> tuple[float | None, float | None, float | None]:
    """Compute sustained straight-line WOT wheel power (W/kg) across high/P90/mid speed bands.

    Requires pedal >= 98% continuously for >= 0.25 s strictly within gap-free blocks, using exact
    interior 0.25 s finite-difference dv/dt + aerodynamic & rolling-resistance drag (zero ramp-in
    or lift-off bleed, and rejects mid-slalom yaw-whip / stability-control torque-cut frames).
    """
    t = sig["t_s"]
    v = sig["speed_mps"]
    lat = sig["lat_g"]
    ped = sig["pedal_pct"]
    steer = sig["steer_deg"]
    st_rate = np.abs(sig["steer_rate_deg_s"])
    valid_step = sig["valid_step"]
    n = len(t)
    if n < 6:
        return None, None, None

    aero_k = 0.5 * AIR_DENSITY_KGM3 * AERO_CDA_M2 / VEHICLE_MASS_KG
    a_drag = TIRE_CRR * STANDARD_GRAVITY + aero_k * (v ** 2)

    p_wkg = np.full(n, np.nan, dtype=np.float64)
    dv_arr = np.full(n, np.nan, dtype=np.float64)
    for blk in _continuous_blocks(n, valid_step):
        if len(blk) < 4:
            continue
        w = (ped[blk] >= 98.0) & (t[blk] >= lo_t) & (t[blk] <= hi_t)
        if not np.any(w):
            continue
        ch = np.diff(np.r_[0, w.astype(np.int8), 0])
        for a_i, b_i in zip(np.flatnonzero(ch == 1), np.flatnonzero(ch == -1) - 1):
            sub = blk[a_i : b_i + 1]
            ts = t[sub]
            vs_sub = v[sub]
            if len(sub) < 4 or (ts[-1] - ts[0]) < 0.25:
                continue
            ok_in = (ts - 0.125 >= ts[0] - 1e-6) & (ts + 0.125 <= ts[-1] + 1e-6)
            if not np.any(ok_in):
                continue
            v_lo = np.interp(ts[ok_in] - 0.125, ts, vs_sub)
            v_hi = np.interp(ts[ok_in] + 0.125, ts, vs_sub)
            dv_in = (v_hi - v_lo) / 0.25
            dv_arr[sub[ok_in]] = dv_in
            p_wkg[sub[ok_in]] = vs_sub[ok_in] * (dv_in + a_drag[sub[ok_in]])

    straight_wot = (
        np.isfinite(p_wkg)
        & (np.abs(lat) < 0.28)
        & (np.abs(steer) < 25.0)
        & (st_rate < 140.0)
        & (dv_arr >= 2.4)
    )
    hi_mask = straight_wot & (v >= 20.12) & (v <= 26.5)    # 45-59 mph
    p90_mask = straight_wot & (v >= 13.86) & (v <= 26.5)   # 31-59 mph
    mid_mask = straight_wot & (v >= 13.41) & (v < 20.12)   # 30-45 mph

    p_hi = float(np.median(p_wkg[hi_mask])) if int(np.sum(hi_mask)) >= 2 else None
    p_p90 = float(np.percentile(p_wkg[p90_mask], 90.0)) if int(np.sum(p90_mask)) >= 4 else None
    p_mid = float(np.median(p_wkg[mid_mask])) if int(np.sum(mid_mask)) >= 3 else None
    return p_hi, p_p90, p_mid


def compute_session_trends(
    runs_data: list[dict[str, Any]],
    bundle_runs: list[dict[str, Any]],
    event_grip_envelope: dict[str, float] | None,
) -> dict[str, Any]:
    """Compute physics-pure chronological Session Health trends (Tire Grip, Front Bite & EV Power)."""
    empty_out: dict[str, Any] = {
        "vehicle_mass_kg": VEHICLE_MASS_KG,
        "heat_break_min": HEAT_BREAK_MIN,
        "peak_grip_run_id": None,
        "peak_grip_label": None,
        "peak_grip_index": None,
        "heat_comparison": None,
        "alerts": [],
        "runs": [],
    }
    if not runs_data:
        return empty_out

    env = event_grip_envelope or {}
    k_ack = float(env.get("ackermann_gain_deg_per_1pm") or 2400.0)

    # Sight-lap threshold (>10% slower than fastest clean complete run when >= 4 clean complete runs exist)
    clean_complete_times = [
        float(r["telemetry_time_s"])
        for r in runs_data
        if (not r.get("is_partial"))
        and (not r.get("dnf"))
        and (not r.get("excluded"))
        and (not r.get("suspected_off_course"))
        and r.get("telemetry_time_s") is not None
    ]
    sight_thresh_s = (min(clean_complete_times) * 1.10) if len(clean_complete_times) >= 4 else None

    bundle_by_id = {br["id"]: br for br in (bundle_runs or [])}

    rows: list[dict[str, Any]] = []
    prev_ts: float | None = None
    cur_heat = 1

    for r in runs_data:
        rid = r["id"]
        sig = r["_sig"]
        proj = r["_proj"]
        br = bundle_by_id.get(rid, r)

        # Wall-clock cooldown & automatic heat detection
        wall_ts = _parse_run_wall_ts(r.get("start_wall_iso"), r.get("clock"))
        cooldown_min: float | None = None
        if wall_ts is not None and prev_ts is not None:
            dt_wall = wall_ts - prev_ts
            if dt_wall < -43200.0:
                dt_wall += 86400.0
            if dt_wall >= 0.0:
                cooldown_min = dt_wall / 60.0
                if cooldown_min >= HEAT_BREAK_MIN:
                    cur_heat += 1
        if wall_ts is not None:
            prev_ts = wall_ts

        # Active on-course lap window [lap_lo_t, lap_hi_t]
        valid_t = proj["t"][proj["valid_mask"]]
        lap_lo_t = float(valid_t[0]) if len(valid_t) else float(sig["t_s"][0])
        lap_hi_t = float(valid_t[-1]) if len(valid_t) else float(sig["t_s"][-1])

        t = sig["t_s"]
        valid = np.r_[sig["valid_step"], True]
        in_lap = valid & (t >= lap_lo_t) & (t <= lap_hi_t)
        v = sig["speed_mps"]
        lat = sig["lat_g"]
        lon = sig["lon_g"]
        comb = sig["combined_g"]
        ped = sig["pedal_pct"]
        steer = sig["steer_deg"]
        us = sig["understeer_deg"]

        # 1. Active combined G P98 (comb > 0.45g)
        comb_act = comb[in_lap & (comb > 0.45)]
        comb_p98 = float(np.percentile(comb_act, 98.0)) if len(comb_act) >= 5 else None

        # 2. Mean top-3 clean segment sustained 0.8s lateral G
        seg_lat_peaks = sorted(
            [
                float(sm["sustained_08s_peak_g"])
                for sm in r.get("segments", [])
                if sm.get("complete")
                and not sm.get("off_course")
                and sm.get("sustained_08s_peak_g") is not None
            ],
            reverse=True,
        )
        lat_08s_top3 = float(np.mean(seg_lat_peaks[:3])) if seg_lat_peaks else None

        # 3. Gap-isolated maximum 0.5s continuous braking G
        brk_res = sustained_scalar_peak(
            t, np.maximum(0.0, -lon), sig["valid_step"], lap_lo_t, lap_hi_t, window=0.5
        )
        brake_05s = float(brk_res[1]) if (brk_res is not None and brk_res[1] > 0.05) else None

        # 4. Front Bite: median |lat_g| / max(expected_Ackermann_lat_g, 0.1) under hard cornering
        steer_lag = np.interp(t - STEER_YAW_LEAD_S, t, sig["steer_smooth"])
        expected_ack_lat_g = (v ** 2 * np.abs(steer_lag)) / max(k_ack * STANDARD_GRAVITY, 1.0)
        bite_mask = in_lap & (v >= 10.0) & (np.abs(lat) >= 0.65) & (np.abs(steer) >= 25.0)
        if int(np.sum(bite_mask)) >= 5:
            bite_ratios = np.abs(lat[bite_mask]) / np.maximum(expected_ack_lat_g[bite_mask], 0.1)
            front_bite = float(np.median(bite_ratios))
        else:
            front_bite = None

        # 5. High-load understeer push P90 (|lat_g| >= 0.70g)
        push_mask = in_lap & (np.abs(lat) >= 0.70) & (v >= 5.0)
        push_p90 = float(np.percentile(us[push_mask], 90.0)) if int(np.sum(push_mask)) >= 5 else None

        # 6. Corner-exit / WOT traction (P95 longitudinal G at WOT pedal >= 95%, v >= 5 m/s)
        exit_mask = in_lap & (ped >= 95.0) & (v >= 5.0)
        exit_wot = float(np.percentile(lon[exit_mask], 95.0)) if int(np.sum(exit_mask)) >= 5 else None

        # 7. Sustained straight-line WOT wheel power (W/kg & kW)
        p_hi, p_p90, p_mid = _compute_run_wot_power(sig, lap_lo_t, lap_hi_t)

        telem_t = r.get("telemetry_time_s")
        is_partial = bool(r.get("is_partial", False))
        segs_r = r.get("segments") or []
        missed_seg = (not is_partial) and bool(segs_r) and any(not sm.get("complete") for sm in segs_r)
        off_course = bool(r.get("suspected_off_course", False)) or missed_seg
        is_sight = bool(
            (not is_partial)
            and sight_thresh_s is not None
            and telem_t is not None
            and float(telem_t) > sight_thresh_s
        )

        rows.append(
            {
                "run_id": rid,
                "label": r["label"],
                "clock": r.get("clock") or "",
                "heat": cur_heat,
                "cooldown_min": round(cooldown_min, 1) if cooldown_min is not None else None,
                "telemetry_time_s": round(float(telem_t), 3) if telem_t is not None else None,
                "official_time_s": br.get("official_time_s"),
                "is_best": bool(r.get("is_best", False)),
                "is_sight_lap": is_sight,
                "off_course": off_course,
                "comb_p98_g": round(comb_p98, 3) if comb_p98 is not None else None,
                "lat_08s_top3_g": round(lat_08s_top3, 3) if lat_08s_top3 is not None else None,
                "brake_05s_g": round(brake_05s, 3) if brake_05s is not None else None,
                "front_bite": round(front_bite, 3) if front_bite is not None else None,
                "push_p90_deg": round(push_p90, 1) if push_p90 is not None else None,
                "exit_wot_g": round(exit_wot, 3) if exit_wot is not None else None,
                "grip_index": None,
                "wot_power_hi_wkg": round(p_hi, 1) if p_hi is not None else None,
                "wot_power_hi_kw": round(p_hi * VEHICLE_MASS_KG / 1000.0, 1) if p_hi is not None else None,
                "wot_power_p90_wkg": round(p_p90, 1) if p_p90 is not None else None,
                "wot_power_p90_kw": round(p_p90 * VEHICLE_MASS_KG / 1000.0, 1) if p_p90 is not None else None,
                "wot_power_mid_wkg": round(p_mid, 1) if p_mid is not None else None,
                "tire_state": "optimal",
                "_is_partial": is_partial,
                "_dnf": bool(r.get("dnf", False)),
                "_excluded": bool(r.get("excluded", False)),
            }
        )

    # Compute normalized Grip Index (45% comb_p98 + 40% lat_08s_top3 + 15% brake_05s; 100 = clean non-sight-lap median)
    base_pool = [
        row for row in rows
        if (not row["is_sight_lap"]) and (not row["off_course"]) and (not row["_is_partial"])
        and (not row["_dnf"]) and (not row["_excluded"])
    ]
    if len(base_pool) < 2:
        base_pool = [
            row for row in rows
            if (not row["is_sight_lap"]) and (not row["off_course"]) and (not row["_dnf"]) and (not row["_excluded"])
        ]
    if not base_pool:
        base_pool = rows

    def _med_key(pool: list[dict[str, Any]], key: str) -> float | None:
        vals = [float(x[key]) for x in pool if x.get(key) is not None and float(x[key]) > 0.0]
        return float(np.median(vals)) if vals else None

    med_comb = _med_key(base_pool, "comb_p98_g") or _med_key(rows, "comb_p98_g")
    med_lat = _med_key(base_pool, "lat_08s_top3_g") or _med_key(rows, "lat_08s_top3_g")
    med_brk = _med_key(base_pool, "brake_05s_g") or _med_key(rows, "brake_05s_g")

    for row in rows:
        num = 0.0
        den = 0.0
        if row["comb_p98_g"] is not None and med_comb:
            num += 0.45 * (row["comb_p98_g"] / med_comb)
            den += 0.45
        if row["lat_08s_top3_g"] is not None and med_lat:
            num += 0.40 * (row["lat_08s_top3_g"] / med_lat)
            den += 0.40
        if row["brake_05s_g"] is not None and med_brk:
            num += 0.15 * (row["brake_05s_g"] / med_brk)
            den += 0.15
        if den > 0.0:
            row["grip_index"] = round(100.0 * (num / den), 1)

    # Identify Peak Grip run among clean competitive runs
    comp_rows = [
        row for row in rows
        if (not row["is_sight_lap"]) and (not row["off_course"]) and (not row["_dnf"]) and (not row["_excluded"])
        and row["grip_index"] is not None
    ]
    comp_complete = [row for row in comp_rows if not row["_is_partial"]]
    peak_pool = comp_complete if comp_complete else (comp_rows if comp_rows else [row for row in rows if row["grip_index"] is not None])
    peak_row = max(peak_pool, key=lambda x: (float(x["grip_index"]), 1 if x["is_best"] else 0)) if peak_pool else None

    peak_grip_run_id = peak_row["run_id"] if peak_row else None
    peak_grip_label = peak_row["label"] if peak_row else None
    peak_grip_index = peak_row["grip_index"] if peak_row else None
    peak_bite = peak_row["front_bite"] if peak_row else None
    peak_push = peak_row["push_p90_deg"] if peak_row else None

    # Per-heat chronological state tagging (cold | warming | optimal | peak | fading | sight_lap | off_course)
    fade_events: list[tuple[float, dict[str, Any], dict[str, Any]]] = []  # (drop_pts, faded_row, ref_peak_row)
    seen_heat_peak: dict[int, dict[str, Any]] = {}
    heat_comp_count: dict[int, int] = {}

    for row in rows:
        h = row["heat"]
        if row["is_sight_lap"]:
            row["tire_state"] = "sight_lap"
            continue
        if row["off_course"]:
            row["tire_state"] = "off_course"
            continue
        heat_comp_count[h] = heat_comp_count.get(h, 0) + 1
        g = row["grip_index"]

        if len(comp_rows) <= 1:
            row["tire_state"] = "optimal"
            if g is not None:
                seen_heat_peak[h] = row
            continue

        if row["run_id"] == peak_grip_run_id:
            row["tire_state"] = "peak"
            seen_heat_peak[h] = row
            continue

        # Check late-heat fade: grip dropped >= 2.0 pts from an earlier peak in this heat with rising push_p90_deg
        ref_hp = seen_heat_peak.get(h)
        is_fading = False
        if ref_hp is not None and g is not None and ref_hp["grip_index"] is not None:
            drop_pts = float(ref_hp["grip_index"]) - float(g)
            push_rose = (
                row["push_p90_deg"] is not None
                and ref_hp["push_p90_deg"] is not None
                and (float(row["push_p90_deg"]) - float(ref_hp["push_p90_deg"])) >= 3.0
            )
            bite_fell = (
                row["front_bite"] is not None
                and ref_hp["front_bite"] is not None
                and (float(ref_hp["front_bite"]) - float(row["front_bite"])) >= 0.025
            )
            if drop_pts >= 2.0 and (push_rose or bite_fell):
                is_fading = True
                fade_events.append((drop_pts, row, ref_hp))

        if is_fading:
            row["tire_state"] = "fading"
        elif g is None:
            row["tire_state"] = "warming"
        else:
            bite_low = (
                peak_bite is not None
                and row["front_bite"] is not None
                and (float(peak_bite) - float(row["front_bite"])) >= 0.06
            )
            push_high = (
                peak_push is not None
                and row["push_p90_deg"] is not None
                and (float(row["push_p90_deg"]) - float(peak_push)) >= 12.0
            )
            if heat_comp_count[h] == 1 and h == 1 and (g < 99.2 or (bite_low and push_high)):
                row["tire_state"] = "cold"
            elif g < 99.4 or (bite_low and push_high):
                row["tire_state"] = "warming"
            else:
                row["tire_state"] = "optimal"

        if g is not None and (ref_hp is None or float(g) > float(ref_hp["grip_index"])):
            seen_heat_peak[h] = row

    # Heat-over-heat comparison (early_heat vs late_heat when >= 2 heats have valid runs)
    heat_ids = sorted({row["heat"] for row in comp_rows})
    heat_comparison: dict[str, Any] | None = None
    hc_details: dict[str, Any] = {}
    if len(heat_ids) >= 2:
        early_h, late_h = heat_ids[0], heat_ids[-1]
        e_rows = [row for row in comp_rows if row["heat"] == early_h]
        l_rows = [row for row in comp_rows if row["heat"] == late_h]

        def _mean_key(pool: list[dict[str, Any]], key: str) -> float | None:
            vals = [float(x[key]) for x in pool if x.get(key) is not None]
            return float(np.mean(vals)) if vals else None

        e_grip, l_grip = _mean_key(e_rows, "grip_index"), _mean_key(l_rows, "grip_index")
        e_bite, l_bite = _mean_key(e_rows, "front_bite"), _mean_key(l_rows, "front_bite")
        e_push, l_push = _mean_key(e_rows, "push_p90_deg"), _mean_key(l_rows, "push_p90_deg")
        e_hi, l_hi = _mean_key(e_rows, "wot_power_hi_wkg"), _mean_key(l_rows, "wot_power_hi_wkg")
        e_mid, l_mid = _mean_key(e_rows, "wot_power_mid_wkg"), _mean_key(l_rows, "wot_power_mid_wkg")

        def _pct_delta(a: float | None, b: float | None) -> float | None:
            if a is None or b is None or abs(a) < 1e-6:
                return None
            return round(100.0 * (b - a) / a, 1)

        heat_comparison = {
            "early_heat": early_h,
            "late_heat": late_h,
            "grip_delta_pct": _pct_delta(e_grip, l_grip),
            "bite_delta_pct": _pct_delta(e_bite, l_bite),
            "push_delta_deg": round(l_push - e_push, 1) if (e_push is not None and l_push is not None) else None,
            "hi_power_delta_pct": _pct_delta(e_hi, l_hi),
            "mid_power_delta_pct": _pct_delta(e_mid, l_mid),
        }
        hc_details = {
            "e_bite": e_bite, "l_bite": l_bite,
            "e_push": e_push, "l_push": l_push,
            "e_hi": e_hi, "l_hi": l_hi,
            "l_rows": l_rows,
        }

    # Concise, evidence-backed session alerts
    alerts: list[dict[str, Any]] = []
    if len(comp_rows) <= 1 and rows:
        r0 = comp_rows[0] if comp_rows else rows[0]
        parts = []
        if r0["comb_p98_g"] is not None:
            parts.append(f"P98 {r0['comb_p98_g']:.2f}g")
        if r0["front_bite"] is not None:
            parts.append(f"front bite {r0['front_bite']:.2f}")
        if r0["wot_power_p90_kw"] is not None:
            parts.append(f"P90 WOT {r0['wot_power_p90_kw']:.0f} kW")
        alerts.append(
            {
                "type": "info",
                "title": f"Heat 1 Baseline Recorded ({r0['label']})",
                "detail": (
                    f"Session baseline set at 100.0 Grip Index ({' · '.join(parts)}). "
                    f"Upload Heat 2+ runs to track tire warm-up, front bite, fade, and EV SoC power."
                ),
                "run_id": r0["run_id"],
            }
        )
    else:
        # 1. Peak Grip Window
        if peak_row is not None and peak_grip_index is not None:
            metric_bits = []
            if peak_row["comb_p98_g"] is not None:
                metric_bits.append(f"P98 {peak_row['comb_p98_g']:.2f}g")
            if peak_row["lat_08s_top3_g"] is not None:
                metric_bits.append(f"0.8s lat {peak_row['lat_08s_top3_g']:.2f}g")
            if peak_row["brake_05s_g"] is not None:
                metric_bits.append(f"0.5s brake {peak_row['brake_05s_g']:.2f}g")
            best_note = " — also your fastest lap!" if peak_row["is_best"] else "."
            alerts.append(
                {
                    "type": "peak",
                    "title": f"Peak Grip: {peak_row['label']} ({peak_grip_index:.1f})",
                    "detail": f"Highest composite grip in Heat {peak_row['heat']} ({' · '.join(metric_bits)}){best_note}",
                    "run_id": peak_row["run_id"],
                }
            )

        # 2. Heat-over-Heat Front Bite / Push shift
        if heat_comparison is not None:
            bd = heat_comparison.get("bite_delta_pct")
            pd = heat_comparison.get("push_delta_deg")
            early_h = heat_comparison["early_heat"]
            late_h = heat_comparison["late_heat"]
            l_rows = hc_details.get("l_rows") or []
            rep_late = max(l_rows, key=lambda x: float(x["grip_index"] or 0.0)) if l_rows else peak_row
            if (bd is not None and abs(bd) >= 5.0) or (pd is not None and abs(pd) >= 8.0):
                e_b, l_b = hc_details.get("e_bite"), hc_details.get("l_bite")
                e_p, l_p = hc_details.get("e_push"), hc_details.get("l_push")
                improved = (bd is not None and bd > 0) or (pd is not None and pd < 0)
                if improved:
                    title_bits = []
                    if bd is not None:
                        title_bits.append(f"{bd:+.1f}% Bite")
                    if pd is not None:
                        title_bits.append(f"{pd:+.0f}° Push")
                    alerts.append(
                        {
                            "type": "bite",
                            "title": f"Heat {late_h} Front-End Sharpened ({', '.join(title_bits)})",
                            "detail": (
                                f"Heat {early_h} → Heat {late_h}: front bite {e_b:.2f} → {l_b:.2f} and "
                                f"P90 understeer {e_p:.0f}° → {l_p:.0f}° as tires and asphalt came into the grip window."
                                if (e_b and l_b and e_p is not None and l_p is not None)
                                else f"Front turn-in response sharpened from Heat {early_h} to Heat {late_h}."
                            ),
                            "run_id": rep_late["run_id"] if rep_late else peak_grip_run_id,
                        }
                    )
                else:
                    alerts.append(
                        {
                            "type": "bite",
                            "title": f"Heat {late_h} Front Push Climbed ({pd:+.0f}°)" if pd is not None else f"Heat {late_h} Front Bite Dropped ({bd:+.1f}%)",
                            "detail": (
                                f"Heat {early_h} → Heat {late_h}: front bite slipped {e_b:.2f} → {l_b:.2f} "
                                f"(P90 push {e_p:.0f}° → {l_p:.0f}°). Bleed hot front PSI or inspect surface grip."
                                if (e_b and l_b and e_p is not None and l_p is not None)
                                else f"Front-end understeer increased from Heat {early_h} to Heat {late_h}."
                            ),
                            "run_id": rep_late["run_id"] if rep_late else peak_grip_run_id,
                        }
                    )

        # 3. Late-heat tire heat-soak / hot-PSI fade alert
        if fade_events:
            drop_pts, f_row, ref_hp = max(fade_events, key=lambda x: x[0])
            push_txt = ""
            if f_row["push_p90_deg"] is not None and ref_hp["push_p90_deg"] is not None:
                d_push = f_row["push_p90_deg"] - ref_hp["push_p90_deg"]
                push_txt = f", {d_push:+.0f}° push ({ref_hp['push_p90_deg']:.0f}° → {f_row['push_p90_deg']:.0f}°)"
            cd_txt = f" after {f_row['cooldown_min']:.0f}m cooldown" if f_row["cooldown_min"] is not None else ""
            alerts.append(
                {
                    "type": "fade",
                    "title": f"Tire Fade on {f_row['label']} (−{drop_pts:.1f} Grip)",
                    "detail": (
                        f"Grip Index fell {ref_hp['grip_index']:.1f} ({ref_hp['label']}) → {f_row['grip_index']:.1f}"
                        f"{push_txt}{cd_txt} — check hot tire PSI / spray tires for heat-soak."
                    ),
                    "run_id": f_row["run_id"],
                }
            )

        # 4. High-speed EV SoC power sag alert (<= -2.5%)
        if heat_comparison is not None:
            hi_d = heat_comparison.get("hi_power_delta_pct")
            mid_d = heat_comparison.get("mid_power_delta_pct")
            if hi_d is not None and hi_d <= -2.5:
                early_h = heat_comparison["early_heat"]
                late_h = heat_comparison["late_heat"]
                e_hi, l_hi = hc_details.get("e_hi"), hc_details.get("l_hi")
                l_rows = hc_details.get("l_rows") or []
                pwr_rows = [x for x in l_rows if x.get("wot_power_hi_wkg") is not None]
                rep_pwr = pwr_rows[-1] if pwr_rows else (l_rows[-1] if l_rows else peak_row)
                e_kw = e_hi * VEHICLE_MASS_KG / 1000.0 if e_hi else 0.0
                l_kw = l_hi * VEHICLE_MASS_KG / 1000.0 if l_hi else 0.0
                if mid_d is None:
                    mid_note = ""
                elif mid_d <= -2.5:
                    mid_note = f" Mid-speed (30–45 mph) also dipped {mid_d:.1f}%."
                else:
                    mid_note = f" Mid-speed (30–45 mph) held {mid_d:+.1f}%."
                alerts.append(
                    {
                        "type": "power",
                        "title": f"EV High-Speed Power {hi_d:.1f}% in Heat {late_h}",
                        "detail": (
                            f"Sustained >45 mph WOT wheel power dipped {e_kw:.0f} → {l_kw:.0f} kW "
                            f"({e_hi:.1f} → {l_hi:.1f} W/kg) from Heat {early_h} to Heat {late_h} — typical lower-SoC battery sag.{mid_note}"
                        ),
                        "run_id": rep_pwr["run_id"] if rep_pwr else peak_grip_run_id,
                    }
                )

    # Strip internal scratch keys before returning
    clean_rows = [{k: v for k, v in row.items() if not k.startswith("_")} for row in rows]
    return {
        "vehicle_mass_kg": VEHICLE_MASS_KG,
        "heat_break_min": HEAT_BREAK_MIN,
        "peak_grip_run_id": peak_grip_run_id,
        "peak_grip_label": peak_grip_label,
        "peak_grip_index": peak_grip_index,
        "heat_comparison": heat_comparison,
        "alerts": alerts,
        "runs": clean_rows,
    }
