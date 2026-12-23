"""Self-fixing kinematic-IMU-GPS trajectory fusion, SE(2) ICP alignment, and course reference builder.

Eliminates Tesla 6-10 m dual-hypothesis GPS/heading ping-pong jumps using O(N)
banded-matrix IRLS MAP smoothing (scipy.linalg.solveh_banded, ~40-50 ms/run),
plus 4D heading-aware SE(2) ICP multi-run registration.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Tuple

import numpy as np
from scipy.linalg import solveh_banded
from scipy.ndimage import gaussian_filter1d
from scipy.optimize import least_squares
from scipy.spatial import cKDTree

from .ingest import ChainedStream

GRAVITY_MPS2 = 9.80665
DEFAULT_WHEELBASE_M = 2.875
DEFAULT_STEER_RATIO = 15.5
DEFAULT_VEHICLE_LENGTH_M = 4.720
GATE_HALF_WIDTH_M = 14.0
GATE_MIN_COS = math.cos(math.radians(55.0))


@dataclass
class FusedStream:
    stream: ChainedStream
    east_m: np.ndarray
    north_m: np.ndarray
    heading_rad: np.ndarray  # unwrapped radians, 0=North, +CW East
    lat_g: np.ndarray        # +right / -left
    lon_g: np.ndarray        # +accel / -brake (sign-corrected from -ay/g)
    vert_g: np.ndarray
    dist_m: np.ndarray       # cumulative speed-integrated arc length (m)
    qa: Dict[str, float]


def _estimate_imu_calibration(stream: ChainedStream, fallback_ax_bias: float = 0.0, fallback_ay_bias: float = 0.0) -> Tuple[float, float, int]:
    """Estimate static accelerometer biases (m/s^2) and IMU group delay (frames)."""
    v = stream.speed_mps
    ax = stream.ax
    ay = stream.ay
    sw = stream.steer_deg

    stat = v < 0.2
    if int(stat.sum()) >= 20:
        ax_bias = float(np.clip(np.median(ax[stat]), -0.45, 0.45))
        ay_bias = float(np.clip(np.median(ay[stat]), -0.45, 0.45))
    else:
        # Fallback for rolling/partial streams: straight-line driving gives ax bias
        straight = (v > 5.0) & (np.abs(sw) < 3.0)
        if int(straight.sum()) >= 25:
            ax_bias = float(np.clip(np.median(ax[straight]), -0.45, 0.45))
        else:
            ax_bias = fallback_ax_bias
        ay_bias = fallback_ay_bias

    # Estimate IMU group delay (ax vs v * d(heading)/dt) on clean moving frames
    dt = np.diff(stream.t_s)
    dh_deg = (np.diff(stream.heading_deg) + 180.0) % 360.0 - 180.0
    vm = 0.5 * (v[:-1] + v[1:])
    h_rad = np.deg2rad(stream.heading_deg)
    de = np.diff(stream.raw_east_m)
    dn = np.diff(stream.raw_north_m)
    res_pos = np.hypot(
        de - dt * 0.5 * (v[:-1] * np.sin(h_rad[:-1]) + v[1:] * np.sin(h_rad[1:])),
        dn - dt * 0.5 * (v[:-1] * np.cos(h_rad[:-1]) + v[1:] * np.cos(h_rad[1:])),
    )
    clean = (dt > 0.01) & (dt < 0.08) & (res_pos < 0.4) & (np.abs(dh_deg) < 4.0) & (vm > 6.0)

    imu_delay = 3  # Empirically verified Tesla Model 3 HW4 default (~83 ms)
    if int(clean.sum()) >= 120:
        v_dh = vm * np.deg2rad(dh_deg) / np.maximum(dt, 1e-4)
        ax_zero = ax[:-1] - ax_bias
        if float(np.std(v_dh[clean])) > 1.5 and float(np.std(ax_zero[clean])) > 1.5:
            best_lag = 3
            best_corr = -1.0
            len(ax_zero)
            for lag in range(0, 6):
                # positive lag means ax is delayed by `lag` frames relative to v*dh/dt
                if lag == 0:
                    a_s, b_s, mk = ax_zero, v_dh, clean
                else:
                    a_s, b_s, mk = ax_zero[lag:], v_dh[:-lag], clean[lag:] & clean[:-lag]
                if int(mk.sum()) < 80:
                    continue
                c = float(np.corrcoef(a_s[mk], b_s[mk])[0, 1])
                if math.isfinite(c) and c > best_corr:
                    best_corr = c
                    best_lag = lag
            if best_corr > 0.70:
                imu_delay = best_lag

    return ax_bias, ay_bias, int(imu_delay)


# Consecutive 36 Hz packets and occlusions have different integration errors.
# Only short, bounded joins have been checked against intact autocross turns.
MAX_MOTION_BRIDGE_S = 0.75
GAP_STEP_S = 0.12


@dataclass
class MotionSteps:
    """Each time step contributes two body-frame offsets, one per endpoint."""

    ends: np.ndarray
    forward: np.ndarray
    right: np.ndarray
    sigma: np.ndarray

    def world(self, heading):
        angles = heading[self.ends]
        s, c = np.sin(angles), np.cos(angles)
        return self.forward * s + self.right * c, self.forward * c - self.right * s


def motion_steps(k, dt, is_gap, speed, slip, lon_g, lat_g, sigma_m):
    """Integrate wheel speed and sideslip, correcting short joins with the IMU.

    The integral of cubic Hermite velocity is dt*(v0+v1)/2 + dt²*(a0-a1)/12.
    Here the accelerations are body vectors, while velocity points along
    heading + slip. Keeping each contribution in its own body frame also
    gives exact yaw derivatives when the landmark solver rotates a pose.
    """
    ends = np.column_stack((k, k + 1))
    stationary = np.all(speed[ends] < 0.15, axis=1)
    span = np.where(stationary, 0.0, dt)[:, None]
    ds = 0.5 * span * speed[ends]
    forward = ds * np.cos(slip[ends])
    right = ds * np.sin(slip[ends])

    bridge = is_gap & (dt <= MAX_MOTION_BRIDGE_S) & ~stationary
    bridge &= np.all(np.isfinite(lon_g[ends]) & np.isfinite(lat_g[ends]), axis=1)
    join = ends[bridge]
    coeff = span[bridge] ** 2 * (GRAVITY_MPS2 / 12.0) * np.array([1.0, -1.0])
    forward[bridge] += coeff * lon_g[join]
    right[bridge] += coeff * lat_g[join]

    ordinary = np.where(stationary, 0.005, sigma_m)
    # Across 0.58–0.75 s masked spans the per-axis displacement error was
    # about 0.14–0.19 * dt² metres. Keep the independent step variance too.
    drift = np.where(bridge, 0.20, 1.0) * dt**2
    uncertain = np.hypot(ordinary * np.sqrt(np.maximum(1.0, dt * 36.0)), drift)
    return MotionSteps(ends, forward, right, np.where(is_gap, uncertain, ordinary))


def fuse_stream(
    stream: ChainedStream,
    fallback_ax_bias: float = 0.0,
    fallback_ay_bias: float = 0.0,
) -> FusedStream:
    """Fuse wheel speed, lateral IMU, steering kinematics, and outlier-rejected GPS via banded IRLS."""
    t = stream.t_s
    n = len(t)
    v = np.maximum(stream.speed_mps, 0.0)
    e_gps = stream.raw_east_m
    n_gps = stream.raw_north_m
    h_deg = stream.heading_deg
    sw = stream.steer_deg

    ax_bias, ay_bias, imu_delay = _estimate_imu_calibration(stream, fallback_ax_bias, fallback_ay_bias)
    lat_g = (stream.ax - ax_bias) / GRAVITY_MPS2
    lon_g = -(stream.ay - ay_bias) / GRAVITY_MPS2  # +accel, -brake
    vert_g = stream.az / GRAVITY_MPS2

    if n < 3:
        h_rad = np.unwrap(np.deg2rad(h_deg))
        dist = np.zeros(n, dtype=np.float64)
        if n == 2:
            dist[1] = 0.5 * (v[0] + v[1]) * (t[1] - t[0])
        return FusedStream(
            stream=stream,
            east_m=e_gps.copy(),
            north_m=n_gps.copy(),
            heading_rad=h_rad,
            lat_g=lat_g,
            lon_g=lon_g,
            vert_g=vert_g,
            dist_m=dist,
            qa={
                "raw_jumps_fixed": 0,
                "max_raw_jump_m": 0.0,
                "roll_alpha": 0.95,
                "ax_bias": round(ax_bias, 4),
                "ay_bias": round(ay_bias, 4),
                "imu_delay_frames": imu_delay,
            },
        )

    dt = np.diff(t)
    dt_safe = np.maximum(dt, 1e-4)
    dist_m = np.r_[0.0, np.cumsum(0.5 * (v[:-1] + v[1:]) * dt)]

    # Compensate IMU group delay for kinematic yaw integration
    ax_zero = stream.ax - ax_bias
    if imu_delay > 0 and n > imu_delay:
        # Never borrow sensor samples across a missing packet or a clip join.
        index = np.arange(n)
        block_end = np.where(stream.is_gap_after!=0,index,n-1)
        block_end = np.minimum.accumulate(block_end[::-1])[::-1]
        ax_corr = ax_zero[np.minimum(index+imu_delay,block_end)]
    else:
        ax_corr = ax_zero

    # Raw GPS jump diagnostics
    h_rad_raw = np.deg2rad(h_deg)
    dh_deg_raw = (np.diff(h_deg) + 180.0) % 360.0 - 180.0
    dh_rad_raw = np.deg2rad(dh_deg_raw)
    de_raw = np.diff(e_gps)
    dn_raw = np.diff(n_gps)
    res_pos = np.hypot(
        de_raw - dt * 0.5 * (v[:-1] * np.sin(h_rad_raw[:-1]) + v[1:] * np.sin(h_rad_raw[1:])),
        dn_raw - dt * 0.5 * (v[:-1] * np.cos(h_rad_raw[:-1]) + v[1:] * np.cos(h_rad_raw[1:])),
    )
    is_gap = (dt >= GAP_STEP_S) | (stream.is_gap_after[:-1] != 0)
    cont_res = res_pos[~is_gap]
    raw_jumps_fixed = int((cont_res > 1.0).sum()) if len(cont_res) else 0
    max_raw_jump_m = float(cont_res.max()) if len(cont_res) else 0.0

    # Kinematic yaw rate: blend bicycle steering model (low speed) + roll-corrected IMU (high speed)
    vm = 0.5 * (v[:-1] + v[1:])
    axm = 0.5 * (ax_corr[:-1] + ax_corr[1:])
    swm = 0.5 * (sw[:-1] + sw[1:])

    w_steer = vm * np.tan(np.deg2rad(np.clip(swm / DEFAULT_STEER_RATIO, -42.0, 42.0))) / DEFAULT_WHEELBASE_M

    # Fit per-stream body-roll scale alpha (dpsi/dt ~= alpha * ax/v) on clean turning steps
    alpha = 0.95
    good_turn = (~is_gap) & (res_pos < 0.40) & (np.abs(dh_deg_raw) < 4.0) & (vm > 6.0)
    if int(good_turn.sum()) >= 50:
        w_obs = dh_rad_raw[good_turn] / dt_safe[good_turn]
        w_i = axm[good_turn] / vm[good_turn]
        sig = np.abs(w_i) > 0.15
        if int(sig.sum()) >= 20:
            alpha = float(np.clip(np.median(w_obs[sig] / w_i[sig]), 0.85, 1.05))

    w_imu = alpha * axm / np.maximum(vm, 2.0)
    blend = np.clip((vm - 2.0) / 4.0, 0.0, 1.0)
    w_kin = (1.0 - blend) * w_steer + blend * w_imu
    # Zero yaw rate when truly stationary so heading does not drift in staging queue
    stationary_step = (v[:-1] < 0.15) & (v[1:] < 0.15)
    w_kin = np.where(stationary_step, 0.0, w_kin)
    dpsi_kin = w_kin * dt

    # --- Stage A: Banded-matrix IRLS Heading Smoother ---
    # Fuse kinematic yaw step with clean non-jump raw heading increments
    sigma_kin_h = np.where(is_gap, np.maximum(0.06, 0.35 * dt), np.where(stationary_step, 0.002, 0.009))
    w_kin_h = 1.0 / (sigma_kin_h ** 2)
    use_dh = (~is_gap) & (~stationary_step) & (res_pos < 0.35) & (np.abs(dh_rad_raw - dpsi_kin) < 0.045)
    w_dh = np.where(use_dh, 1.0 / (0.006 ** 2), 0.0)
    w_step_h = w_kin_h + w_dh
    dpsi_target = (w_kin_h * dpsi_kin + w_dh * dh_rad_raw) / w_step_h

    # Initialize continuous unwrapped heading
    psi = np.empty(n, dtype=np.float64)
    psi[0] = h_rad_raw[0]
    psi[1:] = h_rad_raw[0] + np.cumsum(dpsi_target)
    # Shift initial global heading offset to robust median against raw heading
    h_diff0 = ((h_rad_raw - psi + math.pi) % (2.0 * math.pi)) - math.pi
    moving_pts = v >= 1.0
    if int(moving_pts.sum()) >= 10:
        psi += float(np.median(h_diff0[moving_pts]))
    else:
        psi += float(np.median(h_diff0))

    base_wh = np.where(moving_pts, 1.0 / (math.radians(3.5) ** 2), 0.25 / (math.radians(3.5) ** 2))
    scale_h = math.radians(2.0)
    ab = np.zeros((2, n), dtype=np.float64)
    for _ in range(6):
        h_obs = psi + (((h_rad_raw - psi + math.pi) % (2.0 * math.pi)) - math.pi)
        w_h = base_wh / (1.0 + ((h_obs - psi) / scale_h) ** 2)
        diag = w_h.copy()
        diag[:-1] += w_step_h
        diag[1:] += w_step_h
        rhs = w_h * h_obs
        rhs[:-1] -= w_step_h * dpsi_target
        rhs[1:] += w_step_h * dpsi_target
        ab[0, 1:] = -w_step_h
        ab[1, :] = diag
        psi = solveh_banded(ab, rhs, lower=False, overwrite_ab=False, overwrite_b=True)

    # --- Stage B: Banded-matrix IRLS 2D Position Smoother ---
    steps = motion_steps(np.arange(n - 1), dt, is_gap, v, np.zeros_like(v), lon_g, lat_g, .022)
    east, north = steps.world(psi)
    de_kin, dn_kin = east.sum(axis=1), north.sum(axis=1)
    w_step_p = 1.0 / steps.sigma**2

    e_est = np.r_[0.0, np.cumsum(de_kin)]
    n_est = np.r_[0.0, np.cumsum(dn_kin)]
    if int(moving_pts.sum()) >= 10:
        e_est += float(np.median((e_gps - e_est)[moving_pts]))
        n_est += float(np.median((n_gps - n_est)[moving_pts]))
    else:
        e_est += float(np.median(e_gps - e_est))
        n_est += float(np.median(n_gps - n_est))

    # Downweight stationary GPS (avoids locking entire run onto a biased staging queue fix!)
    base_wg = np.where(moving_pts, 1.0 / (3.5 ** 2), 0.20 / (3.5 ** 2))
    scale_g = 1.5
    for _ in range(8):
        r_dist = np.hypot(e_gps - e_est, n_gps - n_est)
        w_g = base_wg / (1.0 + (r_dist / scale_g) ** 2)
        diag = w_g.copy()
        diag[:-1] += w_step_p
        diag[1:] += w_step_p

        ab[0, 1:] = -w_step_p
        ab[1, :] = diag
        rhs_e = w_g * e_gps
        rhs_e[:-1] -= w_step_p * de_kin
        rhs_e[1:] += w_step_p * de_kin
        e_est = solveh_banded(ab, rhs_e, lower=False, overwrite_ab=False, overwrite_b=True)

        ab[0, 1:] = -w_step_p
        ab[1, :] = diag
        rhs_n = w_g * n_gps
        rhs_n[:-1] -= w_step_p * dn_kin
        rhs_n[1:] += w_step_p * dn_kin
        n_est = solveh_banded(ab, rhs_n, lower=False, overwrite_ab=False, overwrite_b=True)

    return FusedStream(
        stream=stream,
        east_m=e_est,
        north_m=n_est,
        heading_rad=psi,
        lat_g=lat_g,
        lon_g=lon_g,
        vert_g=vert_g,
        dist_m=dist_m,
        qa={
            "raw_jumps_fixed": raw_jumps_fixed,
            "max_raw_jump_m": round(max_raw_jump_m, 3),
            "roll_alpha": round(alpha, 4),
            "ax_bias": round(ax_bias, 4),
            "ay_bias": round(ay_bias, 4),
            "imu_delay_frames": imu_delay,
        },
    )


def align_trajectory_se2(
    xy: np.ndarray,
    heading_rad: np.ndarray,
    ref_xy: np.ndarray,
    ref_heading_rad: np.ndarray,
    max_shift_m: float = 20.0,
    max_rot_deg: float = 5.0,
    heading_weight: float = 25.0,
    max_match_dist_m: float = 18.0,
) -> Tuple[np.ndarray, np.ndarray, Dict[str, float], float, float]:
    """4D heading-aware SE(2) ICP aligning (xy, heading_rad) onto (ref_xy, ref_heading_rad).

    Works cleanly for both complete and partial runs by gating out unmatched points.
    Returns (xy_aligned, heading_aligned, se2_dict, cross_track_med_m, cross_track_p90_m).
    """
    if len(xy) < 10 or len(ref_xy) < 10:
        return xy.copy(), heading_rad.copy(), {"dx": 0.0, "dy": 0.0, "dtheta_deg": 0.0}, 0.0, 0.0

    ref_h = np.column_stack([np.sin(ref_heading_rad), np.cos(ref_heading_rad)])
    step_r = max(1, len(ref_xy) // 800)
    sub_ref = ref_xy[::step_r]
    sub_ref_h = ref_h[::step_r]
    tree = cKDTree(np.column_stack([sub_ref, heading_weight * sub_ref_h]))

    step_s = max(1, len(xy) // 450)
    sub = xy[::step_s]
    sub_h = np.column_stack([np.sin(heading_rad[::step_s]), np.cos(heading_rad[::step_s])])
    centroid = sub.mean(axis=0)
    sub_c = sub - centroid

    max_rot_rad = math.radians(max_rot_deg)
    dx, dy, dth = 0.0, 0.0, 0.0

    for _ in range(6):
        c, s = math.cos(dth), math.sin(dth)
        R = np.array([[c, s], [-s, c]])  # clockwise rotation in (E, N)
        pts_t = sub_c @ R.T + centroid + np.array([dx, dy])
        h_t = sub_h @ R.T
        _, nn = tree.query(np.column_stack([pts_t, heading_weight * h_t]))
        tgt = sub_ref[nn]
        tgt_h = sub_ref_h[nn]
        dist_2d = np.linalg.norm(pts_t - tgt, axis=1)
        dot_h = np.sum(h_t * tgt_h, axis=1)
        inlier = (dist_2d <= max_match_dist_m) & (dot_h >= 0.5)
        if int(inlier.sum()) < 10:
            break

        sc_in = sub_c[inlier]
        tgt_in = tgt[inlier]

        def resid(p: np.ndarray) -> np.ndarray:
            c_, s_ = math.cos(p[2]), math.sin(p[2])
            R_ = np.array([[c_, s_], [-s_, c_]])
            pt = sc_in @ R_.T + centroid + p[:2]
            return (pt - tgt_in).ravel()

        sol = least_squares(
            resid,
            np.array([dx, dy, dth]),
            loss="soft_l1",
            f_scale=1.2,
            bounds=([-max_shift_m, -max_shift_m, -max_rot_rad], [max_shift_m, max_shift_m, max_rot_rad]),
            max_nfev=40,
        )
        dx, dy, dth = float(sol.x[0]), float(sol.x[1]), float(sol.x[2])

    c, s = math.cos(dth), math.sin(dth)
    R = np.array([[c, s], [-s, c]])
    xy_al = (xy - centroid) @ R.T + centroid + np.array([dx, dy])
    h_al = heading_rad + dth

    # Cross-track residual metrics
    h_vec_al = np.column_stack([np.sin(h_al), np.cos(h_al)])
    _, nn_all = tree.query(np.column_stack([xy_al, heading_weight * h_vec_al]))
    dvec = xy_al - sub_ref[nn_all]
    th = sub_ref_h[nn_all]
    ct = np.abs(dvec[:, 0] * th[:, 1] - dvec[:, 1] * th[:, 0])
    dist_all = np.linalg.norm(dvec, axis=1)
    inliers_all = dist_all <= max_match_dist_m
    if int(inliers_all.sum()) >= 5:
        ct_med = float(np.median(ct[inliers_all]))
        ct_p90 = float(np.percentile(ct[inliers_all], 90))
    else:
        ct_med = float(np.median(ct))
        ct_p90 = float(np.percentile(ct, 90))

    se2 = {"dx": round(dx, 4), "dy": round(dy, 4), "dtheta_deg": round(math.degrees(dth), 4)}
    return xy_al, h_al, se2, round(ct_med, 4), round(ct_p90, 4)


def find_gate_crossings(
    t_s: np.ndarray,
    xy: np.ndarray,
    heading_rad: np.ndarray,
    speed_mps: np.ndarray,
    gate_east: float,
    gate_north: float,
    gate_heading_rad: float,
    half_width_m: float = GATE_HALF_WIDTH_M,
    min_cos: float = GATE_MIN_COS,
) -> List[Tuple[float, int, float]]:
    """Return all directional crossings [(t_cross, right_idx, lateral_offset_m), ...] of a gate."""
    g_xy = np.array([gate_east, gate_north], dtype=np.float64)
    g_h = np.array([math.sin(gate_heading_rad), math.cos(gate_heading_rad)], dtype=np.float64)
    delta = xy - g_xy
    fwd = delta @ g_h
    crossing = (fwd[:-1]<0.) & (fwd[1:]>=0.)
    if len(crossing) and fwd[0]==0. and fwd[1]>0.:
        crossing[0] = True
    ids = np.flatnonzero(crossing)+1
    hits: List[Tuple[float, int, float]] = []
    for i in ids:
        if t_s[i] - t_s[i - 1] > 1.8:
            continue
        if max(speed_mps[i - 1], speed_mps[i]) < 0.8:
            continue
        dh = heading_rad[i] - heading_rad[i-1]
        h_mid = heading_rad[i-1] + .5*math.atan2(math.sin(dh),math.cos(dh))
        if math.sin(h_mid) * g_h[0] + math.cos(h_mid) * g_h[1] < min_cos:
            continue
        denom = fwd[i] - fwd[i - 1]
        if denom <= 1e-9:
            continue
        frac = float(-fwd[i - 1] / denom)
        p = delta[i - 1] + frac * (delta[i] - delta[i - 1])
        lat_off = float(p[0] * g_h[1] - p[1] * g_h[0])
        if abs(lat_off) > half_width_m:
            continue
        tc = float(t_s[i - 1] + frac * (t_s[i] - t_s[i - 1]))
        hits.append((tc, int(i), lat_off))
    return hits


def nose_time_advance(
    t_s: np.ndarray,
    speed_mps: np.ndarray,
    midpoint_t: float,
    half_length_m: float = DEFAULT_VEHICLE_LENGTH_M / 2.0,
) -> float:
    """Integrate backward by half_length_m to find front-bumper crossing time from midpoint_t."""
    if half_length_m <= 0.0 or len(t_s) < 2:
        return midpoint_t
    t0 = float(t_s[0])
    t1 = float(t_s[-1])
    if midpoint_t <= t0:
        v0 = max(1.0, float(speed_mps[0]))
        return midpoint_t - half_length_m / v0

    rem = half_length_m
    end = midpoint_t
    if end > t1:
        v_end = max(1.0, float(speed_mps[-1]))
        d_extra = v_end * (end - t1)
        if rem <= d_extra:
            return end - rem / v_end
        rem -= d_extra
        end = t1

    j = int(np.searchsorted(t_s, end))
    j = min(max(j, 1), len(t_s) - 1)
    while j > 0:
        left, right = float(t_s[j - 1]), float(t_s[j])
        if right <= left or end <= left:
            j -= 1
            continue
        vl = max(0.0, float(speed_mps[j - 1]))
        vr = max(0.0, float(speed_mps[j]))
        rate = (vr - vl) / (right - left)
        ve = max(0.0, vl + rate * (end - left))
        travelled = 0.5 * (vl + ve) * (end - left)
        if 0.0 < rem <= travelled and (ve + vl) > 1e-6:
            v_cross = math.sqrt(max(0.0, ve * ve - 2.0 * rate * rem))
            denom = ve + v_cross
            if denom > 1e-6:
                return end - 2.0 * rem / denom
            return left
        rem -= travelled
        end = left
        j -= 1
    # Fallback using start-of-trajectory speed if history before midpoint_t is shorter than half_length_m
    v0 = max(1.0, float(speed_mps[0]))
    return end - rem / v0


def build_course_reference(
    origin_lat: float,
    origin_lon: float,
    reference_run_id: str,
    ref_t: np.ndarray,
    ref_east: np.ndarray,
    ref_north: np.ndarray,
    ref_heading_rad: np.ndarray,
    ref_speed: np.ndarray,
    t_start: float,
    t_finish: float,
    start_gate_source: str = "auto",
    finish_gate_source: str = "auto",
    station_step_m: float = 1.0,
) -> dict:
    """Build 1.0 m spaced consensus centerline + curvature + start/finish gates JSON."""
    # Restrict & interpolate exact endpoints at [t_start, t_finish]
    inner = ref_t[(ref_t > t_start) & (ref_t < t_finish)]
    tt = np.r_[t_start, inner, t_finish]
    ee = np.interp(tt, ref_t, ref_east)
    nn = np.interp(tt, ref_t, ref_north)
    hh = np.interp(tt, ref_t, ref_heading_rad)
    vv = np.interp(tt, ref_t, np.maximum(ref_speed, 0.0))

    # Arc length along the fused geometric path (closely matches wheel-speed integral!)
    ds_geom = np.hypot(np.diff(ee), np.diff(nn))
    s_cum = np.r_[0.0, np.cumsum(ds_geom)]
    course_length = float(s_cum[-1])
    if course_length < 10.0:
        # Fallback to speed integral if geometry is degenerate
        s_cum = np.r_[0.0, np.cumsum(0.5 * (vv[:-1] + vv[1:]) * np.diff(tt))]
        course_length = float(s_cum[-1])

    # Strictly increasing s for interpolation
    keep = np.r_[True, np.diff(s_cum) > 1e-6]
    s_u = s_cum[keep]
    e_u = ee[keep]
    n_u = nn[keep]
    h_u = hh[keep]

    n_stations = max(2, int(math.floor(course_length / station_step_m)) + 1)
    s_grid = np.arange(n_stations, dtype=np.float64) * station_step_m
    if course_length - s_grid[-1] > 0.25 * station_step_m:
        s_grid = np.r_[s_grid, course_length]
    else:
        s_grid[-1] = course_length

    e_grid = np.interp(s_grid, s_u, e_u)
    n_grid = np.interp(s_grid, s_u, n_u)
    h_grid = np.interp(s_grid, s_u, h_u)

    # Smooth curvature kappa = d(heading)/ds (signed: +right, -left) using Gaussian sigma=2.0m
    if len(s_grid) >= 5:
        h_smooth = gaussian_filter1d(h_grid, sigma=2.0 / max(station_step_m, 0.5), mode="nearest")
        curv = np.gradient(h_smooth, s_grid)
    else:
        curv = np.zeros_like(s_grid)

    start_gate = {
        "east_m": round(float(e_grid[0]), 4),
        "north_m": round(float(n_grid[0]), 4),
        "heading_rad": round(float(h_grid[0] % (2.0 * math.pi)), 6),
        "s_m": 0.0,
        "source": start_gate_source,
    }
    finish_gate = {
        "east_m": round(float(e_grid[-1]), 4),
        "north_m": round(float(n_grid[-1]), 4),
        "heading_rad": round(float(h_grid[-1] % (2.0 * math.pi)), 6),
        "s_m": round(course_length, 3),
        "source": finish_gate_source,
    }

    return {
        "origin": {"lat": origin_lat, "lon": origin_lon},
        "course_length_m": round(course_length, 3),
        "station_step_m": float(station_step_m),
        "reference_run_id": reference_run_id,
        "s_m": [round(float(x), 3) for x in s_grid],
        "east_m": [round(float(x), 4) for x in e_grid],
        "north_m": [round(float(x), 4) for x in n_grid],
        "heading_rad": [round(float(x), 6) for x in h_grid],
        "curvature_1pm": [round(float(x), 6) for x in curv],
        "start_gate": start_gate,
        "finish_gate": finish_gate,
    }


def refine_consensus_centerline(
    course_ref: dict,
    aligned_runs: List[Tuple[np.ndarray, np.ndarray]],
    station_step_m: float = 1.0,
) -> dict:
    """Center a course_reference onto the smoothed multi-run median lateral path (N >= 3 runs).

    Shifts each station along its local normal by the smoothed median cross-track offset of all
    aligned complete runs, then re-parameterizes at exact 1.0 m arc-length stations. Eliminates
    any single reference run's residual GPS drift (especially at start/finish gates).
    """
    if len(aligned_runs) < 3 or len(course_ref.get("s_m", [])) < 10:
        return course_ref

    e0 = np.asarray(course_ref["east_m"], dtype=np.float64)
    n0 = np.asarray(course_ref["north_m"], dtype=np.float64)
    h0 = np.asarray(course_ref["heading_rad"], dtype=np.float64)
    n_st = len(e0)
    tang = np.column_stack([np.sin(h0), np.cos(h0)])
    # Unit right-hand normal in ENU: (cos h, -sin h)
    norm_r = np.column_stack([np.cos(h0), -np.sin(h0)])
    ref_xy = np.column_stack([e0, n0])

    # Collect each run's signed lateral offset at every station via 4D heading-aware nearest lookup
    offsets = np.full((len(aligned_runs), n_st), np.nan, dtype=np.float64)
    ref_4d = np.column_stack([ref_xy, 25.0 * tang])
    for r_i, (xy, h_rad) in enumerate(aligned_runs):
        if len(xy) < 10:
            continue
        hv = np.column_stack([np.sin(h_rad), np.cos(h_rad)])
        tree_r = cKDTree(np.column_stack([xy, 25.0 * hv]))
        _, nn = tree_r.query(ref_4d)
        dvec = xy[nn] - ref_xy
        dist_2d = np.linalg.norm(dvec, axis=1)
        dot_h = np.sum(hv[nn] * tang, axis=1)
        lat_off = dvec[:, 0] * norm_r[:, 0] + dvec[:, 1] * norm_r[:, 1]
        ok = (dist_2d <= 12.0) & (dot_h >= 0.65)
        offsets[r_i, ok] = lat_off[ok]

    valid_counts = np.sum(np.isfinite(offsets), axis=0)
    med_off = np.zeros(n_st, dtype=np.float64)
    has_med = valid_counts >= 3
    if not np.any(has_med):
        return course_ref
    med_off[has_med] = np.nanmedian(offsets[:, has_med], axis=0)
    if not np.all(has_med):
        idx_all = np.arange(n_st)
        med_off[~has_med] = np.interp(idx_all[~has_med], idx_all[has_med], med_off[has_med])

    # Smooth lateral shift gently (sigma = 3.0 m) so centerline curvature remains clean
    med_off_smooth = gaussian_filter1d(med_off, sigma=3.0 / max(station_step_m, 0.5), mode="nearest")
    e_new = e0 + med_off_smooth * norm_r[:, 0]
    n_new = n0 + med_off_smooth * norm_r[:, 1]

    # Re-parameterize at exact 1.0 m arc length
    ds = np.hypot(np.diff(e_new), np.diff(n_new))
    s_cum = np.r_[0.0, np.cumsum(ds)]
    course_length = float(s_cum[-1])
    if course_length < 10.0:
        return course_ref

    keep = np.r_[True, np.diff(s_cum) > 1e-6]
    s_u, e_u, n_u = s_cum[keep], e_new[keep], n_new[keep]
    n_stations = max(2, int(math.floor(course_length / station_step_m)) + 1)
    s_grid = np.arange(n_stations, dtype=np.float64) * station_step_m
    if course_length - s_grid[-1] > 0.25 * station_step_m:
        s_grid = np.r_[s_grid, course_length]
    else:
        s_grid[-1] = course_length

    e_grid = np.interp(s_grid, s_u, e_u)
    n_grid = np.interp(s_grid, s_u, n_u)

    # Recompute continuous unwrapped heading from smoothed centerline tangent
    e_sm = gaussian_filter1d(e_grid, sigma=1.5 / max(station_step_m, 0.5), mode="nearest")
    n_sm = gaussian_filter1d(n_grid, sigma=1.5 / max(station_step_m, 0.5), mode="nearest")
    de_ds = np.gradient(e_sm, s_grid)
    dn_ds = np.gradient(n_sm, s_grid)
    h_raw = np.arctan2(de_ds, dn_ds)
    h_grid = np.unwrap(h_raw)
    # Match branch offset to original h0[0]
    branch_shift = round((float(h0[0]) - float(h_grid[0])) / (2.0 * math.pi)) * (2.0 * math.pi)
    h_grid = h_grid + branch_shift

    h_curv_sm = gaussian_filter1d(h_grid, sigma=2.0 / max(station_step_m, 0.5), mode="nearest")
    curv = np.gradient(h_curv_sm, s_grid)

    updated = dict(course_ref)
    updated["course_length_m"] = round(course_length, 3)
    updated["s_m"] = [round(float(x), 3) for x in s_grid]
    updated["east_m"] = [round(float(x), 4) for x in e_grid]
    updated["north_m"] = [round(float(x), 4) for x in n_grid]
    updated["heading_rad"] = [round(float(x), 6) for x in h_grid]
    updated["curvature_1pm"] = [round(float(x), 6) for x in curv]
    updated["start_gate"] = dict(
        course_ref["start_gate"],
        east_m=round(float(e_grid[0]), 4),
        north_m=round(float(n_grid[0]), 4),
        heading_rad=round(float(h_grid[0] % (2.0 * math.pi)), 6),
        s_m=0.0,
    )
    updated["finish_gate"] = dict(
        course_ref["finish_gate"],
        east_m=round(float(e_grid[-1]), 4),
        north_m=round(float(n_grid[-1]), 4),
        heading_rad=round(float(h_grid[-1] % (2.0 * math.pi)), 6),
        s_m=round(course_length, 3),
    )
    for key in ("start_gate","finish_gate"):
        if course_ref[key].get("source") == "manual":
            updated[key] = dict(course_ref[key], s_m=updated[key]["s_m"])
    return updated
