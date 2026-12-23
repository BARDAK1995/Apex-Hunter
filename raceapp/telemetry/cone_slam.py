"""Sparse visual-inertial bundle adjustment for autocross.

Fit heading, translation and static landmarks together, with a separate
travel direction for odometry. Stage-1 trajectories remain immutable.
Track-level validation withholds whole run/marker measurements after
association. It does not test the detector or provide surveyed coordinates.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
from scipy.spatial import cKDTree

from raceapp.artifacts import trajectory_files, verify_observations, verify_trajectories, vision_files

from .fusion import (
    DEFAULT_VEHICLE_LENGTH_M,
    build_course_reference,
    find_gate_crossings,
    nose_time_advance,
    GAP_STEP_S,
    motion_steps,
    refine_consensus_centerline,
)
from .ingest import atomic_write_json

# Joint fit uncertainties for the 36 Hz trajectory and the camera rays.
SIGMA_KIN_CONT_M = 0.010      # Continuous 36 Hz wheel-speed + IMU step std (m)
SIGMA_GPS_1S_M = 2.0          # Continuous-time 1-second GPS+IMU prior std (m)
SIGMA_YAW_STEP_RAD = 0.0025   # Smooth per-frame yaw correction step std (~0.14 deg)
SIGMA_YAW_1S_RAD = 0.028      # Continuous-time 1-second yaw prior std (~1.6 deg)
CAUCHY_SCALE_SIGMA = 2.5      # Anisotropic Mahalanobis Cauchy robust scale
MAX_INLIER_DIST_M = 4.5       # Hard reject gross misassociations / knocked cones
MIN_SIGMA_X_M = 0.09
MIN_SIGMA_Y_M = 0.055
N_BA_ITERS = 7


def _emit(progress_cb: Optional[Callable[..., Any]], pct: float, message: str) -> None:
    if progress_cb is None:
        return
    try:
        params = list(inspect.signature(progress_cb).parameters.values())
        pos = [p for p in params if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)]
        has_var = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
        if not has_var and len(pos) == 2:
            progress_cb(float(pct), message)
        else:
            progress_cb("cone_slam", float(pct), message)
    except Exception:
        try:
            progress_cb(float(pct), message)
        except Exception:
            pass


def _body_to_world_delta(heading_rad: np.ndarray, x_b: np.ndarray, y_b: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Rotate body-frame (x_b=forward, y_b=right) into world ENU (dE, dN)."""
    s = np.sin(heading_rad)
    c = np.cos(heading_rad)
    return s * x_b + c * y_b, c * x_b - s * y_b


def _world_to_body_delta(heading_rad: np.ndarray, d_e: np.ndarray, d_n: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Rotate world ENU (dE, dN) into body-frame (forward, right). Note R(h)^T == R(h)."""
    s = np.sin(heading_rad)
    c = np.cos(heading_rad)
    return s * d_e + c * d_n, c * d_e - s * d_n


def _pack_run_observations(
    obs_list: List[dict],
    t_s: np.ndarray,
    cone_to_idx: Dict[str, int],
) -> Dict[str, np.ndarray]:
    """Convert raw JSON observation dicts for one run into contiguous NumPy arrays."""
    n = len(t_s)
    cids: List[int] = []
    k_idx: List[int] = []
    xb: List[float] = []
    yb: List[float] = []
    sx: List[float] = []
    sy: List[float] = []
    wt: List[float] = []
    rays = []
    is_side: List[int] = []
    is_rear: List[bool] = []

    for o in obs_list:
        cid_str = str(o.get("cone_id", ""))
        if cid_str not in cone_to_idx:
            continue
        x_val = float(o.get("x_b_m", float("nan")))
        y_val = float(o.get("y_b_m", float("nan")))
        sx_val = float(o.get("sigma_x_m", 0.6))
        sy_val = float(o.get("sigma_y_m", 0.3))
        w_val = float(o.get("weight", 1.0))
        if not (math.isfinite(x_val) and math.isfinite(y_val) and math.isfinite(sx_val) and math.isfinite(sy_val) and math.isfinite(w_val)):
            continue
        if w_val <= 0.0 or sx_val <= 0.0 or sy_val <= 0.0:
            continue
        if "sample_idx" in o and o["sample_idx"] is not None:
            k = int(o["sample_idx"])
        elif "t_s" in o and o["t_s"] is not None:
            k = int(np.searchsorted(t_s, float(o["t_s"])))
        else:
            continue
        if not 0<=k<n:
            continue
        rays.append(float(o.get("ray_rad",0.)))
        cids.append(cone_to_idx[cid_str])
        k_idx.append(k)
        xb.append(x_val)
        yb.append(y_val)
        sx.append(max(MIN_SIGMA_X_M, sx_val))
        sy.append(max(MIN_SIGMA_Y_M, sy_val))
        wt.append(w_val)
        is_side.append(1 if o.get("is_side_cam") else 0)
        is_rear.append(o.get("cam") == "back")

    return {
        "cone_idx": np.asarray(cids, dtype=np.int32),
        "k_idx": np.asarray(k_idx, dtype=np.int32),
        "x_b": np.asarray(xb, dtype=np.float64),
        "y_b": np.asarray(yb, dtype=np.float64),
        "ray": np.asarray(rays),
        "sigma_x": np.asarray(sx, dtype=np.float64),
        "sigma_y": np.asarray(sy, dtype=np.float64),
        "weight": np.asarray(wt, dtype=np.float64),
        "is_side": np.asarray(is_side, dtype=np.uint8),
        "is_rear": np.asarray(is_rear, dtype=bool),
    }


def _solve_landmarks(
    n_cones: int,
    poses: Dict[str, Tuple[np.ndarray, np.ndarray, np.ndarray]],
    obs_by_run: Dict[str, Dict[str, np.ndarray]],
    landmarks_init: Optional[np.ndarray] = None,
    n_irls: int = 3,
) -> np.ndarray:
    """Update static 2D cone landmarks via anisotropic Cauchy IRLS across all runs' poses."""
    # Gather world-projected cone observations across all runs
    all_cidx = []
    all_pe = []
    all_pn = []
    all_h = []
    all_sx = []
    all_sy = []
    all_wt = []

    for rid, obs in obs_by_run.items():
        if len(obs["cone_idx"]) == 0 or rid not in poses:
            continue
        e, n, h = poses[rid]
        k = obs["k_idx"]
        hk = h[k]
        de, dn = _body_to_world_delta(hk, obs["x_b"], obs["y_b"])
        all_cidx.append(obs["cone_idx"])
        all_pe.append(e[k] + de)
        all_pn.append(n[k] + dn)
        all_h.append(hk+obs["ray"])
        all_sx.append(obs["sigma_x"])
        all_sy.append(obs["sigma_y"])
        all_wt.append(obs["weight"])

    if not all_cidx:
        return np.zeros((n_cones, 2), dtype=np.float64) if landmarks_init is None else landmarks_init.copy()

    cidx = np.concatenate(all_cidx)
    pe = np.concatenate(all_pe)
    pn = np.concatenate(all_pn)
    hk = np.concatenate(all_h)
    sx = np.concatenate(all_sx)
    sy = np.concatenate(all_sy)
    wt = np.concatenate(all_wt)

    s = np.sin(hk)
    c = np.cos(hk)
    s2 = s * s
    c2 = c * c
    sc = s * c
    inv_sx2 = wt / (sx * sx)
    inv_sy2 = wt / (sy * sy)

    # Initialize from weighted mean or prior
    if landmarks_init is not None:
        lm = landmarks_init.copy()
    else:
        lm = np.zeros((n_cones, 2), dtype=np.float64)
        # Robust per-cone median init (immune to single outlier sighting)
        by_cone: Dict[int, List[int]] = defaultdict(list)
        for m_i, cj in enumerate(cidx):
            by_cone[int(cj)].append(m_i)
        for cj, idxs in by_cone.items():
            lm[cj, 0] = float(np.median(pe[idxs]))
            lm[cj, 1] = float(np.median(pn[idxs]))

    prior_reg = 1e-3
    lm_prior = lm.copy() if landmarks_init is None else landmarks_init

    for _ in range(n_irls):
        re = pe - lm[cidx, 0]
        rn = pn - lm[cidx, 1]
        dist_euc = np.hypot(re, rn)
        rx, ry = _world_to_body_delta(hk, re, rn)
        maha2 = (rx / sx) ** 2 + (ry / sy) ** 2
        rho = 1.0 / (1.0 + maha2 / (CAUCHY_SCALE_SIGMA ** 2))
        rho = np.where(dist_euc <= MAX_INLIER_DIST_M, rho, 0.0)

        wx = inv_sx2 * rho
        wy = inv_sy2 * rho
        w_ee = wx * s2 + wy * c2
        w_nn = wx * c2 + wy * s2
        w_en = (wx - wy) * sc

        sum_ee = np.bincount(cidx, weights=w_ee, minlength=n_cones) + prior_reg
        sum_nn = np.bincount(cidx, weights=w_nn, minlength=n_cones) + prior_reg
        sum_en = np.bincount(cidx, weights=w_en, minlength=n_cones)
        rhs_e = np.bincount(cidx, weights=w_ee * pe + w_en * pn, minlength=n_cones) + prior_reg * lm_prior[:, 0]
        rhs_n = np.bincount(cidx, weights=w_en * pe + w_nn * pn, minlength=n_cones) + prior_reg * lm_prior[:, 1]

        det = sum_ee * sum_nn - sum_en * sum_en
        good = det > 1e-12
        lm_new = lm.copy()
        lm_new[good, 0] = (sum_nn[good] * rhs_e[good] - sum_en[good] * rhs_n[good]) / det[good]
        lm_new[good, 1] = (-sum_en[good] * rhs_e[good] + sum_ee[good] * rhs_n[good]) / det[good]
        lm = lm_new

    return lm


def _eval_reprojection(
    poses: Dict[str, Tuple[np.ndarray, np.ndarray, np.ndarray]],
    obs_by_run: Dict[str, Dict[str, np.ndarray]],
    landmarks: np.ndarray,
    cone_mask: Optional[np.ndarray] = None,
) -> Dict[str, float]:
    """Evaluate Euclidean reprojection & side-cam lateral residuals across given observations."""
    euc_all = []
    side_lat_all = []
    for rid, obs in obs_by_run.items():
        if len(obs["cone_idx"]) == 0 or rid not in poses:
            continue
        e, n, h = poses[rid]
        cidx = obs["cone_idx"]
        keep = cone_mask[cidx] if cone_mask is not None else np.ones(len(cidx), dtype=bool)
        if not np.any(keep):
            continue
        cidx = cidx[keep]
        k = obs["k_idx"][keep]
        xb = obs["x_b"][keep]
        yb = obs["y_b"][keep]
        is_side = obs["is_side"][keep]

        hk = h[k]
        de, dn = _body_to_world_delta(hk, xb, yb)
        re = (e[k] + de) - landmarks[cidx, 0]
        rn = (n[k] + dn) - landmarks[cidx, 1]
        d = np.hypot(re, rn)
        # Score the identical set before and after fitting. Outliers
        # downweighted by the robust estimator remain in the audit.
        euc_all.append(d)
        sm = is_side!=0
        if np.any(sm):
            _, ry = _world_to_body_delta(hk[sm], re[sm], rn[sm])
            side_lat_all.append(np.abs(ry))

    if not euc_all:
        return {"count": 0, "med_m": 0.0, "p90_m": 0.0, "rms_m": 0.0, "side_lat_med_m": 0.0, "side_count": 0}
    euc = np.concatenate(euc_all)
    side_lat = np.concatenate(side_lat_all) if side_lat_all else np.empty(0, dtype=np.float64)
    return {
        "count": int(len(euc)),
        "med_m": round(float(np.median(euc)), 4),
        "p90_m": round(float(np.percentile(euc, 90)), 4),
        "rms_m": round(float(np.sqrt(np.mean(euc * euc))), 4),
        "side_lat_med_m": round(float(np.median(side_lat)), 4) if len(side_lat) else 0.0,
        "side_count": int(len(side_lat)),
    }


def _eval_multi_run_cone_scatter(
    poses: Dict[str, Tuple[np.ndarray, np.ndarray, np.ndarray]],
    obs_by_run: Dict[str, Dict[str, np.ndarray]],
    landmarks: np.ndarray,
    n_cones: int,
) -> Tuple[float, float, int]:
    """Compute per-(run, cone) track-centroid scatter around static cone landmarks (med, p90, n_cones)."""
    per_cone_dists: List[float] = []
    cone_run_pts: Dict[int, List[np.ndarray]] = defaultdict(list)

    for rid, obs in obs_by_run.items():
        if len(obs["cone_idx"]) == 0 or rid not in poses:
            continue
        e, n, h = poses[rid]
        k = obs["k_idx"]
        de, dn = _body_to_world_delta(h[k], obs["x_b"], obs["y_b"])
        pe = e[k] + de
        pn = n[k] + dn
        wt = obs["weight"] / (obs["sigma_x"] * obs["sigma_y"])
        for cj in np.unique(obs["cone_idx"]):
            m = obs["cone_idx"] == cj
            w_sub = wt[m]
            w_sum = float(w_sub.sum())
            if w_sum <= 0:
                continue
            ce = float(np.sum(pe[m] * w_sub) / w_sum)
            cn = float(np.sum(pn[m] * w_sub) / w_sum)
            cone_run_pts[int(cj)].append(np.array([ce, cn], dtype=np.float64))

    multi_cones = 0
    for cj, pts in cone_run_pts.items():
        if len(pts) < 2:
            continue
        multi_cones += 1
        arr = np.asarray(pts, dtype=np.float64)
        med_p = np.median(arr, axis=0)
        d = np.linalg.norm(arr - med_p, axis=1)
        per_cone_dists.append(float(np.median(d)))

    if not per_cone_dists:
        return 0.0, 0.0, 0
    return (
        round(float(np.median(per_cone_dists)), 4),
        round(float(np.percentile(per_cone_dists, 90)), 4),
        multi_cones,
    )


def _with_beams(observations, active, beams):
    """Fit one pair per stationary setup, outside cone scoring."""
    if not beams:
        return observations,active
    from raceapp.vision.beams import static_pairs

    pairs = static_pairs(beams)
    result = {}
    for rid,obs in observations.items():
        tail = []
        for i,readings in enumerate(pairs.values()):
            if rid not in readings:
                continue
            reading = readings[rid]
            for j,(x,y) in enumerate(reading["heads_m"]):
                # Angular motion through abeam constrains along-track position
                # better than range. Both heads share one physical gate.
                tail.append(dict(cone_idx=len(active)+2*i+j,k_idx=reading["sample_idx"],
                          x_b=x,y_b=y,ray=0.,sigma_x=.09,sigma_y=.20,weight=2.,is_side=0,is_rear=False))
        result[rid] = {key:np.concatenate((arr,np.array([row[key] for row in tail],dtype=arr.dtype)))
                       for key,arr in obs.items()}
    return result,np.r_[active,np.ones(2*len(pairs),dtype=bool)]


def register_for_association(trajectories, runs, cone_ids, beams):
    """Provisional positions for identity tests only.

    All position priors and landmarks are rebuilt for validation and the
    final fit. The shared track labels still make validation conditional.
    """
    index = {cid:i for i,cid in enumerate(cone_ids)}
    kin, observations = {}, {}
    for rid,z in trajectories.items():
        kin[rid] = dict(z,gps_east_m=z["east_m"],gps_north_m=z["north_m"],
                         gps_heading_rad=z["heading_rad"])
        observations[rid] = _pack_run_observations(runs[rid],z["t_s"],index)
    n = len(index)
    poses, landmarks, _ = _solve_bundle_adjustment(
        kin, observations, n, np.ones(n, bool), n_iters=5, beams=beams)
    registered = {rid:dict(trajectories[rid],east_m=e,north_m=n,heading_rad=h)
                  for rid,(e,n,h) in poses.items()}
    return registered, landmarks[:len(index)]


def _joint_contacts(frames, rear, xb, yb, sx):
    """Separate common camera error from offsets measured within a rear frame.

    Each exposure supplies one absolute position's worth of information.
    A group's centred residuals can be written as all pair differences
    divided by sqrt(group size). All terms use the actual measured vectors,
    so the fit has no preferred spacing, direction or line shape. Build
    these *after* the validation split to keep held-out contacts out.
    """
    from itertools import combinations

    groups = defaultdict(list)
    for k in np.flatnonzero(rear):
        groups[frames[k]].append(k)
    count = np.ones(len(frames))
    pairs = []
    for group in groups.values():
        count[group] = len(group)
        pairs.extend(combinations(group, 2))
    left, right = np.asarray(pairs, dtype=int).reshape(-1, 2).T
    dx, dy = xb[right] - xb[left], yb[right] - yb[left]
    # Range scatter from picking a base (~2 px) is about a fifth of
    # absolute projection error. Allow additional scale error as the
    # contacts separate on the pavement.
    variance = .2**2 * (sx[left]**2 + sx[right]**2) + .03**2 * (dx**2 + dy**2)
    return count, left, right, dx, dy, np.sqrt(variance)


def _solve_bundle_adjustment(runs_kin, obs_by_run, n_cones, active_cone_mask,
                             n_iters=N_BA_ITERS, beams=None):
    """Jointly fit positions, yaw and landmarks in the original frame clock.

    Position and yaw are strongly coupled over a slalom. Solving for them
    separately can anchor an entire turn on the wrong side of a landmark.
    Solve one sparse linearization of all factors per Gauss-Newton iteration.
    """
    from scipy.sparse import coo_matrix, diags
    from scipy.sparse.linalg import spsolve

    gps = {rid:(d["gps_east_m"],d["gps_north_m"],d["gps_heading_rad"]) for rid,d in runs_kin.items()}
    readings,active = _with_beams(obs_by_run,active_cone_mask,beams)
    lm_init = _solve_landmarks(len(active),gps,readings,landmarks_init=None,n_irls=3)
    lm = lm_init.copy()
    starts = {}
    left,weights = [],[]
    count = 0
    for rid,d in runs_kin.items():
        t = d["t_s"]
        starts[rid] = slice(count,count+len(t))
        left.append(np.arange(count,count+len(t)-1))
        dt = np.diff(t)
        node = np.minimum(.10,np.r_[dt[:1],(dt[:-1]+dt[1:])*.5,dt[-1:]])
        weights.append(node if len(t)>1 else np.array([1.]))
        count += len(t)

    def series(key):
        return np.concatenate([d[key] for d in runs_kin.values()])
    def field(key):
        return np.concatenate([readings[rid][key] for rid in runs_kin])

    prior = np.stack([series(k) for k in ("gps_east_m","gps_north_m","gps_heading_rad")],axis=1)
    pose = prior.copy()
    velocity = series("speed_mps")
    beta = series("sideslip_rad")
    k = np.concatenate(left)
    times = series("t_s")
    dt = times[k+1]-times[k]
    gap = (dt >= GAP_STEP_S) | (series("is_gap_after")[k] != 0)
    steps = motion_steps(k, dt, gap, velocity, beta, series("lon_g"), series("lat_g"), SIGMA_KIN_CONT_M)
    yaw_sigma = SIGMA_YAW_STEP_RAD*np.sqrt(np.maximum(1.,dt*36.))
    i = np.concatenate([readings[rid]["k_idx"]+starts[rid].start for rid in runs_kin])
    idx = field("cone_idx")
    keep = active[idx]
    j,i = idx[keep],i[keep]
    xb,yb,ray,sx,sy,weight = (field(key)[keep] for key in
                                 ("x_b","y_b","ray","sigma_x","sigma_y","weight"))
    c,s = np.cos(ray),np.sin(ray)
    radial,lateral = c*xb+s*yb,c*yb-s*xb
    rear = field("is_rear")[keep]
    multiplicity, first, second, pair_x, pair_y, pair_sigma = _joint_contacts(i, rear, xb, yb, sx)
    frame, left, right = i[first], j[first], j[second]
    rows = []
    cols = []
    lengths = []
    def block(*columns):
        n = len(columns[0])
        start = sum(lengths)
        lengths.append(n)
        rows.append(np.tile(np.arange(start,start+n),len(columns)))
        cols.append(np.concatenate(columns))
    origin = count*3
    for axis in range(2):
        block(3*k+axis,3*k+3+axis,3*k+2,3*k+5)
    block(3*k+2,3*k+5)
    for _ in range(2):
        block(3*i,3*i+1,3*i+2,origin+2*j,origin+2*j+1)
    for _ in range(2):
        block(3*frame+2, origin+2*left, origin+2*left+1, origin+2*right, origin+2*right+1)
    pattern = np.concatenate(rows),np.concatenate(cols)
    n_vars = origin+lm.size
    shape = (sum(lengths),n_vars)
    reg = np.concatenate(weights)[:,None]/np.square([SIGMA_GPS_1S_M,SIGMA_GPS_1S_M,SIGMA_YAW_1S_RAD])
    damping = diags(np.r_[reg.ravel(),np.full(lm.size,1.e-6)])
    for iteration in range(n_iters):
        east, north = steps.world(pose[:, 2])
        data, residual = [], []
        for axis, delta, derivative in ((0, east, north), (1, north, -east)):
            inv = 1.0 / steps.sigma
            residual.append((pose[k+1, axis] - pose[k, axis] - delta.sum(axis=1)) * inv)
            data.extend((-inv, inv, -derivative[:, 0] * inv, -derivative[:, 1] * inv))
        dh = pose[:,2]-prior[:,2]
        residual.append((dh[k+1]-dh[k])/yaw_sigma)
        data.extend((-1./yaw_sigma,1./yaw_sigma))

        # Rotate each ray's error into its own range/bearing axes. Including
        # the directional derivative of both axes is essential in close turns.
        a = pose[i,2]+ray
        sa,ca = np.sin(a),np.cos(a)
        de,dn = (lm[j]-pose[i,:2]).T
        x,y = sa*de+ca*dn,ca*de-sa*dn
        rx,ry = x-radial,y-lateral
        # Graduated robust weighting admits registration error initially,
        # then rejects mismatches at the calibrated measurement precision.
        floor = max(0.,1.-iteration/3.)**2
        maha = (rx**2/(sx**2+floor)+ry**2/(sy**2+floor))/CAUCHY_SCALE_SIGMA**2
        rho = 1./(1.+maha)
        rho[np.hypot(rx,ry)>MAX_INLIER_DIST_M+4*floor] = 0.
        # Surveyed image identities (tripod heads and reviewed rear bases)
        # can start far from their site under a drifting GPS prior. Huber
        # influence permits recovery after the first coarse iterations.
        annotated = (j >= n_cones) | rear
        rho[annotated] = 1. / np.sqrt(1. + maha[annotated])
        w = np.sqrt(weight*rho / multiplicity)
        for r,dx,dy,dr,inv in ((rx,sa,ca,y,w/sx),(ry,ca,-sa,-x,w/sy)):
            residual.append(r*inv)
            data.extend((-inv*dx,-inv*dy,inv*dr,inv*dx,inv*dy))
        # Neighbouring bases share the same camera pose. Their measured
        # separation constrains yaw and the two landmarks, never translation.
        dd_e, dd_n = (lm[right] - lm[left]).T
        fs, fc = np.sin(pose[frame, 2]), np.cos(pose[frame, 2])
        fx, fy = fs*dd_e + fc*dd_n, fc*dd_e - fs*dd_n
        ex, ey = fx - pair_x, fy - pair_y
        distance2 = ex**2 + ey**2
        strength = (1. + distance2 / ((pair_sigma**2 + floor) * CAUCHY_SCALE_SIGMA**2))**(-.25)
        inv = strength * np.sqrt(2. / multiplicity[first]) / pair_sigma
        for error, de, dn, turn in ((ex, fs, fc, fy), (ey, fc, -fs, -fx)):
            residual.append(error * inv)
            data.extend((turn*inv, -de*inv, -dn*inv, de*inv, dn*inv))
        J = coo_matrix((np.concatenate(data),pattern),shape=shape).tocsr()
        rhs = -J.T@np.concatenate(residual)
        rhs[:origin] -= (reg*(pose-prior)).ravel()
        step = spsolve(J.T@J+damping,rhs,permc_spec="MMD_AT_PLUS_A")
        if not np.isfinite(step).all():
            raise ValueError("Nonfinite pose update in cone bundle adjustment")
        pose += step[:origin].reshape(-1,3)
        lm += step[origin:].reshape(-1,2)
    return {rid:tuple(pose[sl].T) for rid,sl in starts.items()},lm,lm_init


def _split_train_heldout_observations(
    obs_by_run: Dict[str, Dict[str, np.ndarray]],
    cone_ids: List[str],
) -> Tuple[Dict[str, Dict[str, np.ndarray]], Dict[str, Dict[str, np.ndarray]]]:
    """Deterministic 80/20 split by (run_id, cone_id) track for conditional validation."""
    # Find which runs see each cone
    runs_per_cone: Dict[int, List[str]] = defaultdict(list)
    for rid, obs in sorted(obs_by_run.items()):
        for cj in np.unique(obs["cone_idx"]):
            runs_per_cone[int(cj)].append(rid)

    heldout_pairs: set[Tuple[str, int]] = set()
    for cj, rids in runs_per_cone.items():
        if len(rids) < 2:
            continue
        cid_str = cone_ids[cj]
        cands = []
        for rid in rids:
            h_int = int(hashlib.md5(f"{rid}:{cid_str}".encode("utf-8")).hexdigest()[:8], 16)
            if h_int % 5 == 0:
                cands.append(rid)
        # Ensure at least 1 run remains in train for every multi-run cone
        if len(cands) >= len(rids):
            cands = cands[:-1]
        for rid in cands:
            heldout_pairs.add((rid, cj))

    train_obs: Dict[str, Dict[str, np.ndarray]] = {}
    val_obs: Dict[str, Dict[str, np.ndarray]] = {}
    for rid, obs in obs_by_run.items():
        n_o = len(obs["cone_idx"])
        if n_o == 0:
            train_obs[rid] = obs
            val_obs[rid] = obs
            continue
        is_val = np.array([(rid, int(cj)) in heldout_pairs for cj in obs["cone_idx"]], dtype=bool)
        is_tr = ~is_val
        train_obs[rid] = {k: v[is_tr] for k, v in obs.items()}
        val_obs[rid] = {k: v[is_val] for k, v in obs.items()}
    return train_obs, val_obs


def _gate_crossing_with_endpoint_extrap(
    t_s: np.ndarray,
    xy: np.ndarray,
    heading_rad: np.ndarray,
    speed_mps: np.ndarray,
    gate_e: float,
    gate_n: float,
    gate_h: float,
    prefer: str = "start",
    max_extrap_m: float = 10.0,
) -> Optional[float]:
    """Find directional gate crossing, with bounded speed-exact endpoint extrapolation for trimmed runs."""
    hits = find_gate_crossings(t_s, xy, heading_rad, speed_mps, gate_e, gate_n, gate_h)
    if hits:
        return hits[0][0] if prefer == "start" else hits[-1][0]

    g_xy = np.array([gate_e, gate_n], dtype=np.float64)
    g_h = np.array([math.sin(gate_h), math.cos(gate_h)], dtype=np.float64)
    min_cos = math.cos(math.radians(55.0))

    if prefer == "start":
        delta0 = xy[0] - g_xy
        fwd0 = float(delta0 @ g_h)
        lat0 = float(delta0[0] * g_h[1] - delta0[1] * g_h[0])
        cos0 = math.sin(float(heading_rad[0])) * g_h[0] + math.cos(float(heading_rad[0])) * g_h[1]
        if 0.0 <= fwd0 <= max_extrap_m and abs(lat0) <= 14.0 and cos0 >= min_cos:
            v0 = max(1.0, float(speed_mps[0])*cos0)
            return float(t_s[0] - fwd0 / v0)
    else:
        delta1 = xy[-1] - g_xy
        fwd1 = float(delta1 @ g_h)
        lat1 = float(delta1[0] * g_h[1] - delta1[1] * g_h[0])
        cos1 = math.sin(float(heading_rad[-1])) * g_h[0] + math.cos(float(heading_rad[-1])) * g_h[1]
        if -max_extrap_m <= fwd1 <= 0.0 and abs(lat1) <= 14.0 and cos1 >= min_cos:
            v1 = max(1.0, float(speed_mps[-1])*cos1)
            return float(t_s[-1] + (-fwd1) / v1)
    return None


def _max_kinematic_step_err(
    t_s: np.ndarray,
    e: np.ndarray,
    n: np.ndarray,
    h: np.ndarray,
    speed_mps: np.ndarray,
    is_gap_after: np.ndarray,
) -> float:
    if len(t_s) < 2:
        return 0.0
    cont = (is_gap_after[:-1] == 0) & (np.diff(t_s) < 0.12)
    if not np.any(cont):
        return 0.0
    dt = np.diff(t_s)[cont]
    de = np.diff(e)[cont]
    dn = np.diff(n)[cont]
    v_mid = 0.5 * (np.maximum(speed_mps[:-1][cont], 0.0) + np.maximum(speed_mps[1:][cont], 0.0))
    psi_mid = 0.5 * (h[:-1][cont] + h[1:][cont])
    err = np.hypot(de - v_mid * dt * np.sin(psi_mid), dn - v_mid * dt * np.cos(psi_mid))
    return float(np.max(err))


def _project_to_ref_med(xy: np.ndarray, h_rad: np.ndarray, course_ref: dict) -> Tuple[float, Tuple[float, float]]:
    ref_s = np.asarray(course_ref["s_m"], dtype=np.float64)
    ref_xy = np.column_stack([course_ref["east_m"], course_ref["north_m"]])
    ref_h = np.asarray(course_ref["heading_rad"], dtype=np.float64)
    ref_hv = np.column_stack([np.sin(ref_h), np.cos(ref_h)])
    tree = cKDTree(np.column_stack([ref_xy, 25.0 * ref_hv]))
    hv = np.column_stack([np.sin(h_rad), np.cos(h_rad)])
    _, nn = tree.query(np.column_stack([xy, 25.0 * hv]))
    dvec = xy - ref_xy[nn]
    dist_2d = np.linalg.norm(dvec, axis=1)
    dot_h = np.sum(hv * ref_hv[nn], axis=1)
    ct = np.abs(dvec[:, 0] * ref_hv[nn, 1] - dvec[:, 1] * ref_hv[nn, 0])
    along = dvec[:, 0] * ref_hv[nn, 0] + dvec[:, 1] * ref_hv[nn, 1]
    s_proj = np.clip(ref_s[nn] + along, 0.0, float(course_ref["course_length_m"]))
    valid = (dist_2d <= 12.0) & (dot_h >= 0.60)
    if int(valid.sum()) >= 5:
        v_ids = np.flatnonzero(valid)
        return float(np.median(ct[valid])), (float(s_proj[v_ids[0]]), float(s_proj[v_ids[-1]]))
    return float(np.median(ct)), (0.0, float(course_ref["course_length_m"]))


def run_cone_slam_stage(
    event_dir: Path | str,
    progress_cb: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """Run Visual-Inertial Cone-SLAM Bundle Adjustment on an event and update poses, gates, and cones.

    Reads:
      - processed/raceapp/runs_manifest.json
      - processed/raceapp/course_reference.json
      - processed/raceapp/trajectories/<run_id>.npz
      - processed/raceapp/cone_observations.json
    Updates atomically:
      - processed/raceapp/trajectories/<run_id>.npz (preserving Stage-1 gps_east_m/gps_north_m/gps_heading_rad)
      - processed/raceapp/course_reference.json
      - processed/raceapp/runs_manifest.json (with cone_slam_qa)
      - processed/raceapp/cone_slam_report.json
      - Calls raceapp.vision.recompute_cone_outputs_from_poses(event_dir, refined_cones)
    """
    t0_wall = time.perf_counter()
    ev_dir = Path(event_dir).resolve()
    out_dir = ev_dir / "processed" / "raceapp"
    traj_dir = out_dir / "trajectories"
    obs_path = out_dir / "cone_observations.json"
    manifest_path = out_dir / "runs_manifest.json"
    cref_path = out_dir / "course_reference.json"

    if not obs_path.is_file() or not manifest_path.is_file() or not cref_path.is_file():
        return {"status": "skipped", "reason": "missing_inputs"}

    _emit(progress_cb, 0.05, "Loading trajectories and body-frame cone observations")
    obs_doc = json.loads(obs_path.read_text(encoding="utf-8"))
    from raceapp.vision.motion import match_evidence
    from raceapp.vision.beams import beam_readings, observed_pass, plane, reference_gate, static_pairs
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    course_ref = json.loads(cref_path.read_text(encoding="utf-8"))

    obs_runs_raw: Dict[str, List[dict]] = obs_doc.get("runs") or {}
    runs = manifest.get("runs") or []
    active_runs = [r for r in runs if r.get("activity_type") in ("race", "partial")]

    if not active_runs or not obs_runs_raw:
        return {"status": "skipped", "reason": "no_cone_observations"}

    verify_trajectories(out_dir, manifest)
    verify_observations(out_dir, manifest, obs_doc)

    # Load trajectories, preserving Stage-1 GPS+IMU prior for strict idempotency
    npz_full: Dict[str, Dict[str, np.ndarray]] = {}
    runs_kin: Dict[str, Dict[str, np.ndarray]] = {}
    obs_by_run: Dict[str, Dict[str, np.ndarray]] = {}

    for r in active_runs:
        rid = r["run_id"]
        npz_p = traj_dir / f"{rid}.npz"
        with np.load(npz_p, allow_pickle=False) as z:
            d = {k: z[k].copy() for k in z.files}
        if "gps_east_m" not in d:
            d["gps_east_m"] = d["east_m"].copy()
            d["gps_north_m"] = d["north_m"].copy()
            d["gps_heading_rad"] = d["heading_rad"].copy()
        match_evidence(obs_doc,r,d)
        npz_full[rid] = d
        runs_kin[rid] = {
            "t_s": d["t_s"],
            "speed_mps": d["speed_mps"],
            "lat_g": d["lat_g"],
            "lon_g": d["lon_g"],
            "is_gap_after": d["is_gap_after"],
            "gps_east_m": d["gps_east_m"],
            "gps_north_m": d["gps_north_m"],
            "gps_heading_rad": d["gps_heading_rad"]+d.get("yaw_correction_rad",0.),
            "sideslip_rad": d.get("sideslip_rad",np.zeros_like(d["t_s"])),
        }

    # Count only measurements whose physical frame survived the gate edit.
    cone_run_sets: Dict[str,set[str]] = defaultdict(set)
    for rid in runs_kin:
        for ob in obs_runs_raw.get(rid, []):
            if ob.get("cone_id"):
                cone_run_sets[str(ob["cone_id"])].add(rid)
    cone_ids = sorted(cone_run_sets)
    if not cone_ids:
        return {"status": "skipped", "reason": "no_cone_ids"}
    cone_to_idx = {cid:i for i,cid in enumerate(cone_ids)}
    n_cones = len(cone_ids)
    for rid,d in runs_kin.items():
        obs_by_run[rid] = _pack_run_observations(obs_runs_raw.get(rid, []), d["t_s"], cone_to_idx)

    total_obs = sum(len(v["cone_idx"]) for v in obs_by_run.values())
    if total_obs < 10 or not runs_kin:
        return {"status": "skipped", "reason": "insufficient_observations", "total_observations": total_obs}

    # On multi-run events (N >= 2), constrain poses using cones seen by >= 2 runs (true cross-run anchors).
    # On single-run Heat-1 events (N == 1), allow all observed cones (within-run front/side loop closure).
    min_support = 2 if len(runs_kin) >= 2 else 1
    active_cone_mask = np.array([len(cone_run_sets[cid]) >= min_support for cid in cone_ids], dtype=bool)
    if not np.any(active_cone_mask):
        return {"status": "skipped", "reason": "no_shared_landmarks"}

    _emit(progress_cb, 0.20, f"Running 20% held-out Cone-SLAM cross-validation ({len(runs_kin)} runs, {n_cones} cones)")

    beams = beam_readings(ev_dir,course_ref,active_runs,npz_full)
    # Hold out whole run/landmark tracks from the pose fit. Association is shared.
    gps_poses = {rid: (d["gps_east_m"], d["gps_north_m"], d["gps_heading_rad"]) for rid, d in runs_kin.items()}
    train_obs, val_obs = _split_train_heldout_observations(obs_by_run, cone_ids)
    val_count_raw = sum(len(v["cone_idx"]) for v in val_obs.values())
    if val_count_raw >= 10:
        # Compute landmarks from Stage-1 GPS+IMU poses on TRAIN observations only
        lm_gps_train = _solve_landmarks(n_cones, gps_poses, train_obs, landmarks_init=None, n_irls=3)
        val_before = _eval_reprojection(gps_poses, val_obs, lm_gps_train, cone_mask=active_cone_mask)
        # Solve BA strictly on TRAIN observations only
        ba_train_poses, lm_ba_train, _ = _solve_bundle_adjustment(
            runs_kin, train_obs, n_cones, active_cone_mask, n_iters=N_BA_ITERS, beams=beams
        )
        val_after = _eval_reprojection(ba_train_poses, val_obs, lm_ba_train, cone_mask=active_cone_mask)
    else:
        val_before = {"count": 0, "med_m": 0.0, "p90_m": 0.0, "rms_m": 0.0, "side_lat_med_m": 0.0, "side_count": 0}
        val_after = dict(val_before)

    _emit(progress_cb, 0.50, f"Solving full Visual-Inertial Cone-SLAM BA ({total_obs} cone observations)")

    # 2. Full production Visual-Inertial Cone-SLAM BA on 100% of observations
    poses_opt, lm_opt, lm_gps_init = _solve_bundle_adjustment(
        runs_kin, obs_by_run, n_cones, active_cone_mask, n_iters=N_BA_ITERS, beams=beams
    )

    # Full-dataset before vs after diagnostics
    reproj_before = _eval_reprojection(gps_poses, obs_by_run, lm_gps_init, cone_mask=active_cone_mask)
    reproj_after = _eval_reprojection(poses_opt, obs_by_run, lm_opt, cone_mask=active_cone_mask)
    scatter_med_before, scatter_p90_before, n_multi_cones = _eval_multi_run_cone_scatter(
        gps_poses, obs_by_run, lm_gps_init, n_cones
    )
    scatter_med_after, scatter_p90_after, _ = _eval_multi_run_cone_scatter(
        poses_opt, obs_by_run, lm_opt, n_cones
    )

    # Compute per-run shift & kinematic step smoothness
    per_run_qa: Dict[str, Dict[str, Any]] = {}
    all_shifts = []
    max_step_err_overall = 0.0
    for rid, d in runs_kin.items():
        e_new, n_new, h_new = poses_opt[rid]
        shift_vec = np.hypot(e_new - d["gps_east_m"], n_new - d["gps_north_m"])
        all_shifts.append(shift_vec)
        step_err = _max_kinematic_step_err(d["t_s"], e_new, n_new, h_new+d["sideslip_rad"], d["speed_mps"], d["is_gap_after"])
        max_step_err_overall = max(max_step_err_overall, step_err)
        yaw_deg_max = float(np.max(np.abs(np.rad2deg(h_new - d["gps_heading_rad"]))))
        per_run_qa[rid] = {
            "pose_shift_rms_m": round(float(np.sqrt(np.mean(shift_vec * shift_vec))), 4),
            "pose_shift_max_m": round(float(np.max(shift_vec)), 4),
            "yaw_corr_max_deg": round(yaw_deg_max, 3),
            "max_kinematic_step_err_m": round(step_err, 4),
            "observations_used": int(np.sum(active_cone_mask[obs_by_run[rid]["cone_idx"]])) if len(obs_by_run[rid]["cone_idx"]) else 0,
        }

    all_shift_cat = np.concatenate(all_shifts) if all_shifts else np.zeros(1)
    pose_shift_rms = float(np.sqrt(np.mean(all_shift_cat * all_shift_cat)))
    pose_shift_max = float(np.max(all_shift_cat))

    _emit(progress_cb, 0.72, "Rebuilding Cone-SLAM consensus centerline and re-timing runs")

    # 3. Preserve original Stage-1 gates in course_reference.json for strict idempotency
    if "gps_start_gate" not in course_ref and course_ref.get("start_gate"):
        course_ref["gps_start_gate"] = dict(course_ref["start_gate"])
    if "gps_finish_gate" not in course_ref and course_ref.get("finish_gate"):
        course_ref["gps_finish_gate"] = dict(course_ref["finish_gate"])

    base_sg = reference_gate(course_ref, "start_gate")
    base_fg = reference_gate(course_ref, "finish_gate")

    # Shift Stage-1 reference gates into the Cone-SLAM frame via the reference run's endpoint shifts
    ref_rid = str(course_ref.get("reference_run_id") or "")
    if ref_rid not in poses_opt:
        comp_ids = [r["run_id"] for r in active_runs if r.get("status") == "complete" and r["run_id"] in poses_opt]
        ref_rid = comp_ids[0] if comp_ids else next(iter(poses_opt.keys()))

    e_ref, n_ref, h_ref = poses_opt[ref_rid]
    d_ref = runs_kin[ref_rid]
    sg_src = str(base_sg.get("source", "auto")) if base_sg else "auto"
    fg_src = str(base_fg.get("source", "auto")) if base_fg else "auto"

    def shift_plane(gate, prefer):
        g = (float(gate["east_m"]), float(gate["north_m"]),float(gate["heading_rad"]))
        if gate.get("source")=="manual":
            return g
        xy = np.column_stack((d_ref["gps_east_m"],d_ref["gps_north_m"]))
        at = _gate_crossing_with_endpoint_extrap(d_ref["t_s"],xy,d_ref["gps_heading_rad"],
                                                 d_ref["speed_mps"],*g,prefer=prefer)
        if at is None:
            return g
        # Read the local pose shift at the crossing, not at a pre/post-roll frame.
        return tuple(val+float(np.interp(at,d_ref["t_s"],corrected-d_ref["gps_"+name]))
                     for val,corrected,name in zip(g,(e_ref,n_ref,h_ref),("east_m","north_m","heading_rad")))

    start_gate = shift_plane(base_sg, "start")
    finish_gate = shift_plane(base_fg, "finish")
    finish_gate_cones: Optional[List[str]] = None
    finish_gate_snapped = False
    # Display the reference pass's setup. Every measured pass keeps its
    # own tripod crossing and its matching world-plane consistency check.
    planes = {}
    pairs = static_pairs(beams)
    spans = {}
    for i, (key, setup) in enumerate(pairs):
        heads = lm_opt[n_cones+2*i:n_cones+2*i+2]
        planes.setdefault(key, {})[setup] = plane(heads)
        spans[key, setup] = float(np.linalg.norm(heads[1] - heads[0]))
    reference_setups = {}
    for key, choices in planes.items():
        if len(choices) > 1 and ref_rid not in beams[key]:
            raise ValueError(f"{key}: reference pass {ref_rid} has no identified tripod setup")
        setup = beams[key][ref_rid].get("setup") if ref_rid in beams[key] else next(iter(choices))
        reference_setups[key] = setup
        gate = choices[setup]
        sources = {row["source"] for row in beams[key].values()}
        source = next(iter(sources)) if len(sources) == 1 else "camera_tripods"
        if key == "start_gate":
            start_gate, sg_src = gate, source
        else:
            finish_gate, fg_src = gate, source
    if fg_src != "manual" and "finish_gate" not in beams:

        # Optional visual finish-gate snapping: only when auto-detected, high-confidence,
        # geometrically consistent, and crossed INSIDE every complete run's recorded trajectory.
        # Cache pair IDs in course_ref["gps_visual_finish_pair"] so re-runs are bit-exact idempotent.
        vis_pair = course_ref.get("gps_visual_finish_pair")
        if vis_pair is None:
            cm_path = out_dir / "cone_map.json"
            if cm_path.is_file():
                try:
                    cm_doc = json.loads(cm_path.read_text(encoding="utf-8"))
                    dg_fin = (cm_doc.get("detected_gates") or {}).get("finish")
                    if isinstance(dg_fin, dict) and dg_fin.get("left_cone_id") and dg_fin.get("right_cone_id"):
                        conf_map = {str(c.get("id")): float(c.get("confidence", 0.0)) for c in (cm_doc.get("cones") or [])}
                        lid = str(dg_fin["left_cone_id"])
                        rid_c = str(dg_fin["right_cone_id"])
                        vis_pair = {
                            "left_cone_id": lid,
                            "right_cone_id": rid_c,
                            "min_conf": round(min(conf_map.get(lid, 0.0), conf_map.get(rid_c, 0.0)), 4),
                        }
                except Exception:
                    vis_pair = {}
            else:
                vis_pair = {}

        if (
            isinstance(vis_pair, dict)
            and vis_pair.get("left_cone_id") in cone_to_idx
            and vis_pair.get("right_cone_id") in cone_to_idx
            and float(vis_pair.get("min_conf", 0.0)) >= 0.70
        ):
            li = cone_to_idx[vis_pair["left_cone_id"]]
            ri = cone_to_idx[vis_pair["right_cone_id"]]
            if active_cone_mask[li] and active_cone_mask[ri]:
                p_l = lm_opt[li]
                p_r = lm_opt[ri]
                width_m = float(math.hypot(p_l[0] - p_r[0], p_l[1] - p_r[1]))
                mid_e = 0.5 * float(p_l[0] + p_r[0])
                mid_n = 0.5 * float(p_l[1] + p_r[1])
                dist_auto = float(math.hypot(mid_e - finish_gate[0], mid_n - finish_gate[1]))
                # Gate normal perpendicular to (right - left): right = (cos h, -sin h) => fwd = (-dy, dx)
                dx_lr = float(p_r[0] - p_l[0])
                dy_lr = float(p_r[1] - p_l[1])
                if 2.5 <= width_m <= 10.0 and dist_auto <= 15.0:
                    # Two unit normals to the cone line; pick the one aligned with auto finish heading
                    cand_h1 = math.atan2(-dy_lr, dx_lr)
                    cand_h2 = cand_h1 + math.pi
                    auto_h = finish_gate[2]
                    d1 = abs(math.atan2(math.sin(cand_h1 - auto_h), math.cos(cand_h1 - auto_h)))
                    d2 = abs(math.atan2(math.sin(cand_h2 - auto_h), math.cos(cand_h2 - auto_h)))
                    vis_h = cand_h1 if d1 <= d2 else cand_h2
                    ang_err_deg = math.degrees(min(d1, d2))
                    # Unwrap vis_h near auto_h
                    vis_h = auto_h + math.atan2(math.sin(vis_h - auto_h), math.cos(vis_h - auto_h))
                    if ang_err_deg <= 25.0:
                        # Require EVERY complete run to cross strictly inside its recorded trajectory
                        comp_rids = [
                            r["run_id"]
                            for r in active_runs
                            if r.get("status") == "complete" and r["run_id"] in poses_opt
                        ]
                        all_crossed = bool(comp_rids)
                        for crid in comp_rids:
                            ec, nc, hc = poses_opt[crid]
                            dk = runs_kin[crid]
                            hits = find_gate_crossings(
                                dk["t_s"], np.column_stack([ec, nc]), hc, dk["speed_mps"], mid_e, mid_n, vis_h
                            )
                            if not hits:
                                all_crossed = False
                                break
                        if all_crossed:
                            finish_gate = (mid_e, mid_n, vis_h)
                            fg_src = "cone_slam_visual"
                            finish_gate_snapped = True
                            finish_gate_cones = [vis_pair["left_cone_id"], vis_pair["right_cone_id"]]

    # Rebuild 1.0 m course_reference on Cone-SLAM-locked reference run, then center across all complete runs
    t_ref_s = _gate_crossing_with_endpoint_extrap(
        d_ref["t_s"], np.column_stack([e_ref, n_ref]), h_ref, d_ref["speed_mps"], *start_gate, prefer="start"
    )
    t_ref_f = _gate_crossing_with_endpoint_extrap(
        d_ref["t_s"], np.column_stack([e_ref, n_ref]), h_ref, d_ref["speed_mps"], *finish_gate, prefer="finish"
    )
    t_ref_s = beams.get("start_gate",{}).get(ref_rid,{}).get("t_s",t_ref_s)
    t_ref_f = beams.get("finish_gate",{}).get(ref_rid,{}).get("t_s",t_ref_f)
    if t_ref_s is None:
        t_ref_s = float(d_ref["t_s"][0])
    if t_ref_f is None or t_ref_f <= t_ref_s + 5.0:
        t_ref_f = float(d_ref["t_s"][-1])

    new_cref = build_course_reference(
        origin_lat=float(course_ref["origin"]["lat"]),
        origin_lon=float(course_ref["origin"]["lon"]),
        reference_run_id=ref_rid,
        ref_t=d_ref["t_s"],
        ref_east=e_ref,
        ref_north=n_ref,
        ref_heading_rad=h_ref,
        ref_speed=d_ref["speed_mps"],
        t_start=max(float(d_ref["t_s"][0]), t_ref_s),
        t_finish=min(float(d_ref["t_s"][-1]), t_ref_f),
        start_gate_source=sg_src,
        finish_gate_source=fg_src,
        station_step_m=float(course_ref.get("station_step_m", 1.0)),
    )

    # A standing launch can run out of frames before the provisional GPS
    # finish even when both physical timing heads have passed the car.
    for r in active_runs:
        rid = r["run_id"]
        if r["activity_type"] == "partial" and rid in poses_opt and observed_pass(
            beams, rid, npz_full[rid], new_cref["course_length_m"]
        ):
            r.update(status="complete", activity_type="race", label=f"Run {r['run_number']}")

    complete_aligned = [
        (np.column_stack([poses_opt[r["run_id"]][0], poses_opt[r["run_id"]][1]]), poses_opt[r["run_id"]][2])
        for r in active_runs
        if r.get("status") == "complete" and r["run_id"] in poses_opt
    ]
    if len(complete_aligned) >= 3:
        new_cref = refine_consensus_centerline(new_cref, complete_aligned, station_step_m=float(course_ref.get("station_step_m", 1.0)))

    # Keep Stage-1 gps_start_gate / gps_finish_gate and visual pair metadata preserved for idempotency
    if base_sg:
        new_cref["gps_start_gate"] = dict(base_sg)
    if base_fg:
        new_cref["gps_finish_gate"] = dict(base_fg)
    if fg_src != "manual" and "finish_gate" not in beams:
        new_cref["gps_visual_finish_pair"] = vis_pair

    # Final Start/Finish gate coordinates: preserve exact visual finish cone gate when snapped,
    # otherwise use centered Cone-SLAM centerline gate (unless manual).
    for key,gate in (("start_gate",start_gate),("finish_gate",finish_gate)):
        if key in beams:
            new_cref[key].update(east_m=gate[0],north_m=gate[1],heading_rad=gate[2],
                                 source=sg_src if key == "start_gate" else fg_src, observed_runs=len(beams[key]),
                                 width_m=spans[key, reference_setups[key]])
            if reference_setups[key] is not None:
                new_cref[key]["reference_setup"] = reference_setups[key]
                new_cref[key]["setups"] = {
                    name: dict(east_m=x, north_m=y, heading_rad=h, width_m=spans[key, name],
                               run_ids=list(pairs[key, name]))
                    for name, (x, y, h) in planes[key].items()
                }
    if sg_src != "manual" and "start_gate" not in beams:
        sg_f = new_cref["start_gate"]
        start_gate = (float(sg_f["east_m"]), float(sg_f["north_m"]), float(sg_f["heading_rad"]))
    if finish_gate_snapped:
        new_cref["finish_gate"] = {
            "east_m": round(finish_gate[0], 4),
            "north_m": round(finish_gate[1], 4),
            "heading_rad": round(finish_gate[2], 6),
            "s_m": round(float(new_cref["course_length_m"]), 3),
            "source": "cone_slam_visual",
            "cones": finish_gate_cones,
        }
    elif fg_src != "manual" and "finish_gate" not in beams:
        fg_f = new_cref["finish_gate"]
        finish_gate = (float(fg_f["east_m"]), float(fg_f["north_m"]), float(fg_f["heading_rad"]))

    for key, base in (("start_gate",base_sg),("finish_gate",base_fg)):
        if base.get("source")=="manual":
            new_cref[key] = dict(base,s_m=new_cref[key]["s_m"])

    course_len = float(new_cref["course_length_m"])

    # 4. Re-time every run across the Cone-SLAM gates & write updated .npz trajectories atomically
    ct_meds_after = []
    for r in runs:
        rid = r["run_id"]
        if rid not in poses_opt:
            continue
        e_new, n_new, h_new = poses_opt[rid]
        d_full = npz_full[rid]
        xy_new = np.column_stack([e_new, n_new])
        ct_med, s_cov = _project_to_ref_med(xy_new, h_new, new_cref)
        ct_meds_after.append(ct_med)

        if r.get("status") == "complete":
            t = d_full["t_s"]
            half = DEFAULT_VEHICLE_LENGTH_M*.5
            bumper = xy_new+half*np.column_stack((np.sin(h_new),np.cos(h_new)))
            def crossing(key,gate,prefer):
                reading = beams.get(key,{}).get(rid)
                if reading:
                    gate = planes[key][reading.get("setup")]
                elif len(planes.get(key, {})) > 1:
                    return None,None,"unavailable"
                tc = _gate_crossing_with_endpoint_extrap(t,xy_new,h_new,d_full["speed_mps"],*gate,prefer=prefer)
                if reading:
                    per_run_qa[rid][key] = dict(reading,world_time_s=tc)
                    return reading["t_s"], reading["nose_t_s"], reading["source"]
                if tc is None:
                    return None,None,"unavailable"
                tn = _gate_crossing_with_endpoint_extrap(t,bumper,h_new,d_full["speed_mps"],*gate,prefer=prefer)
                if tn is None:
                    tn = nose_time_advance(t,d_full["speed_mps"],tc,half)
                j = np.searchsorted(t,tc)
                kind = "plane"
                if j==0 or j==len(t):
                    kind = "endpoint_estimate"
                elif d_full["is_gap_after"][j-1]:
                    kind = "gap_interpolation"
                return tc,tn,kind
            ts_c,t_ns,s_kind = crossing("start_gate",start_gate,"start")
            tf_c,t_nf,f_kind = crossing("finish_gate",finish_gate,"finish")
            if ts_c is not None and tf_c is not None and tf_c > ts_c + 5.0:
                r["timing"] = {"start_run_t":float(ts_c),"end_run_t":float(tf_c),
                               "start_source":s_kind,"finish_source":f_kind}
                r["elapsed_s"] = round(float(tf_c - ts_c), 4)
                r["nose_corrected_s"] = round(float(t_nf - t_ns), 4)
            r["covered_s_range"] = [0.0, round(course_len, 3)]
        else:
            r["covered_s_range"] = [round(s_cov[0], 3), round(s_cov[1], 3)]

        # Update fusion_qa & attach per-run cone_slam_qa
        fqa = dict(r.get("fusion_qa") or {})
        fqa["cross_track_med_m"] = round(ct_med, 4)
        fqa["cone_slam_locked"] = True
        r["fusion_qa"] = fqa
        r["cone_slam_qa"] = per_run_qa[rid]

        # Save atomically with Stage-1 GPS+IMU prior preserved
        d_out = dict(d_full)
        d_out["east_m"] = e_new
        d_out["north_m"] = n_new
        # The trajectory file stores the velocity bearing. Subtract beta once
        # to recover the body axis for the physical footprint and camera rays.
        d_out["heading_rad"] = h_new+runs_kin[rid]["sideslip_rad"]
        npz_path = traj_dir / f"{rid}.npz"
        tmp_npz = traj_dir / f"{rid}.tmp.npz"
        np.savez_compressed(tmp_npz, **d_out)
        tmp_npz.replace(npz_path)

    refined_cones: Dict[str, Dict[str, float]] = {
        cid: {
            "x": round(float(lm_opt[i, 0]), 4),
            "y": round(float(lm_opt[i, 1]), 4),
            "shift_m": round(float(math.hypot(lm_opt[i, 0] - lm_gps_init[i, 0], lm_opt[i, 1] - lm_gps_init[i, 1])), 4),
            "support_runs": int(len(cone_run_sets[cid])),
        }
        for i, cid in enumerate(cone_ids)
    }

    elapsed_wall = round(time.perf_counter() - t0_wall, 3)
    cone_slam_qa = {
        "status": "locked",
        "runs_optimized": len(poses_opt),
        "cones_total": n_cones,
        "cones_active": int(active_cone_mask.sum()),
        "observations_total": int(total_obs),
        "iterations": N_BA_ITERS,
        "heldout_reproj_before_m": val_before["med_m"],
        "heldout_reproj_after_m": val_after["med_m"],
        "heldout_reproj_p90_before_m": val_before["p90_m"],
        "heldout_reproj_p90_after_m": val_after["p90_m"],
        "heldout_obs_count": val_before["count"],
        "heldout_side_count": val_after["side_count"],
        "heldout_side_lat_before_m": val_before["side_lat_med_m"],
        "heldout_side_lat_after_m": val_after["side_lat_med_m"],
        "reproj_med_before_m": reproj_before["med_m"],
        "reproj_med_after_m": reproj_after["med_m"],
        "side_cam_lat_before_m": reproj_before["side_lat_med_m"],
        "side_cam_lat_after_m": reproj_after["side_lat_med_m"],
        "side_cam_obs_count": reproj_before["side_count"],
        "cone_scatter_before_m": scatter_med_before,
        "cone_scatter_after_m": scatter_med_after,
        "cone_scatter_p90_before_m": scatter_p90_before,
        "cone_scatter_p90_after_m": scatter_p90_after,
        "multi_run_cones": n_multi_cones,
        "pose_shift_rms_m": round(pose_shift_rms, 4),
        "pose_shift_max_m": round(pose_shift_max, 4),
        "max_kinematic_step_err_m": round(max_step_err_overall, 4),
        "cross_track_med_m": round(float(np.median(ct_meds_after)), 4) if ct_meds_after else 0.0,
        "beam_observations": {key:len(rows) for key,rows in beams.items()},
        "finish_gate_snapped": finish_gate_snapped,
        "finish_gate_cones": finish_gate_cones,
        "elapsed_s": elapsed_wall,
    }

    manifest["cone_slam_qa"] = cone_slam_qa
    atomic_write_json(cref_path, new_cref)
    manifest["trajectory_files"] = trajectory_files(out_dir, manifest)
    manifest.pop("vision_files", None)
    atomic_write_json(manifest_path, manifest)

    report = {
        "event_name": ev_dir.name,
        "qa": cone_slam_qa,
        "per_run": per_run_qa,
        "refined_cones": refined_cones,
    }
    atomic_write_json(out_dir / "cone_slam_report.json", report)

    _emit(progress_cb, 0.88, "Refreshing vision cone map, corridor & OBB clearances in Cone-SLAM frame")

    # 5. Refresh vision cone_map.json + clearances/*.json in the unified Cone-SLAM world frame
    vision_refresh_status = "skipped"
    try:
        from raceapp.vision import recompute_cone_outputs_from_poses  # type: ignore

        recompute_cone_outputs_from_poses(ev_dir, refined_cones=refined_cones)
        manifest["vision_files"] = vision_files(out_dir, manifest)
        vision_refresh_status = "ok"
    except Exception as exc:
        vision_refresh_status = f"error: {exc}"

    cone_slam_qa["vision_refresh"] = vision_refresh_status
    cone_slam_qa["elapsed_s"] = round(time.perf_counter() - t0_wall, 3)
    manifest["cone_slam_qa"] = cone_slam_qa
    report["qa"] = cone_slam_qa
    atomic_write_json(manifest_path, manifest)
    atomic_write_json(out_dir / "cone_slam_report.json", report)

    _emit(
        progress_cb,
        1.0,
        f"Cone-SLAM locked ({len(poses_opt)} runs, scatter {scatter_med_before:.2f}->{scatter_med_after:.2f} m, shift RMS {pose_shift_rms:.2f} m)",
    )
    return report
