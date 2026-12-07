"""Per-run cone tracking, adaptive multi-run fusion, SLAM-lite alignment, and corridor mapping."""
from __future__ import annotations

import json
import math
from typing import Any

import numpy as np

from .calibration import MODEL3_SPECS, FrontGroundModel, SideGroundModel

_HALF_LEN = float(MODEL3_SPECS["half_length_m"])
_HALF_WID = float(MODEL3_SPECS["half_body_width_m"])
_CONE_RAD = float(MODEL3_SPECS["cone_base_half_m"])


def _angle_diff(a: float, b: float) -> float:
    d = (a - b + math.pi) % (2.0 * math.pi) - math.pi
    return d


def _circular_mean(angles: list[float], weights: list[float] | None = None) -> float:
    if weights is None:
        weights = [1.0] * len(angles)
    s = sum(w * math.sin(a) for a, w in zip(angles, weights))
    c = sum(w * math.cos(a) for a, w in zip(angles, weights))
    return float(math.atan2(s, c))


def _weighted_median_2d(pts: np.ndarray, weights: np.ndarray) -> np.ndarray:
    """Weighted geometric median (Weiszfeld iterations) for robust 2D cone localization."""
    w = np.asarray(weights, dtype=float)
    w = np.maximum(w, 1e-9)
    w /= w.sum()
    p = np.sum(pts * w[:, None], axis=0)
    if len(pts) <= 2:
        return p
    for _ in range(8):
        dx = pts[:, 0] - p[0]
        dy = pts[:, 1] - p[1]
        d = np.hypot(dx, dy)
        inv = w / np.maximum(d, 0.05)
        inv_s = float(inv.sum())
        nx = float(np.dot(pts[:, 0], inv)) / inv_s
        ny = float(np.dot(pts[:, 1], inv)) / inv_s
        if abs(nx - p[0]) + abs(ny - p[1]) < 2e-3:
            return np.array([nx, ny], dtype=float)
        p = np.array([nx, ny], dtype=float)
    return p


def _front_obs_sigmas(x_b: float, y_b: float) -> tuple[float, float, float]:
    """Anisotropic body-frame uncertainty (sigma_x_m, sigma_y_m, weight) for a front-camera cone sighting."""
    r = math.hypot(x_b, y_b)
    sx = math.hypot(0.18, 0.024 * x_b + 0.0014 * x_b * x_b)
    lat_from_range = (abs(y_b) / max(x_b, 2.0)) * 0.45 * sx
    sy = math.sqrt(0.12 * 0.12 + (0.015 * x_b) ** 2 + lat_from_range * lat_from_range)
    w = float(np.clip(1.0 / (0.25 + 0.08 * r), 0.15, 1.0))
    return round(sx, 3), round(sy, 3), round(w, 3)


def _side_obs_sigmas(x_b: float, y_b: float, cal_err_m: float | None) -> tuple[float, float, float]:
    """Anisotropic body-frame uncertainty for a calibrated side-camera abeam cone sighting."""
    ce = float(np.clip(cal_err_m if cal_err_m is not None else 0.30, 0.15, 0.45))
    sy = 0.14 + 0.03 * abs(y_b) + 0.20 * ce
    sx = 0.22 + 0.04 * abs(x_b) + 0.25 * ce
    return round(sx, 3), round(sy, 3), 1.0


def _shift_body_for_dt(x_b: float, y_b: float, speed_mps: float, dt_s: float, dpsi_rad: float) -> tuple[float, float]:
    """Compensate body-frame (x_b, y_b) to exact trajectory sample_idx timestamp via local kinematics."""
    if abs(dt_s) < 1e-5 and abs(dpsi_rad) < 1e-5:
        return x_b, y_b
    x0 = x_b - speed_mps * dt_s
    c = math.cos(dpsi_rad)
    s = math.sin(dpsi_rad)
    return x0 * c + y_b * s, -x0 * s + y_b * c


def track_run_front_cones(
    run_id: str,
    samples: list[dict[str, Any]],
    model: FrontGroundModel,
) -> list[dict[str, Any]]:
    """Track front-camera cone detections across frames of one run and summarize each stationary cone."""
    u0_n = float(model.u0_n)
    vh0_n = float(model.vh0_n)
    dep_n = float(model.depth_n)
    lat_n = float(model.lateral_n)
    kp_n = float(model.k_pitch)
    kr_n = float(model.k_roll)
    xcam_m = float(model.x_cam_m)
    hcam_eff = float(model.cam_height_eff_m)

    active: list[list[dict[str, Any]]] = []
    done: list[list[dict[str, Any]]] = []

    for s in samples:
        t = s["t_s"]
        seg = s["seg_id"]
        keep = []
        for tr in active:
            if t - tr[-1]["t_s"] <= 0.42 and tr[-1]["seg_id"] == seg:
                keep.append(tr)
            else:
                done.append(tr)
        active = keep

        fwd = s["fwd"]
        right = s["right"]
        odom = s["odom"]
        world = s["world"]
        fx, fy = float(fwd[0]), float(fwd[1])
        rx, ry = float(right[0]), float(right[1])
        ox0, oy0 = float(odom[0]), float(odom[1])
        wx0, wy0 = float(world[0]), float(world[1])
        lat_g = s["lat_g"]
        lon_g = s["lon_g"]
        vh_base = vh0_n + kp_n * lon_g
        kr_lg = kr_n * lat_g
        heading = s["heading_rad"]
        speed_mps = float(s.get("speed_mps", 0.0))
        sample_idx = int(s.get("sample_idx", -1))
        sample_t_s = float(s.get("sample_t_s", t))
        dt_to_sample = float(s.get("dt_to_sample", 0.0))
        dpsi_to_sample = float(s.get("dpsi_to_sample", 0.0))

        obs: list[dict[str, Any]] = []
        for b in s["boxes"]:
            if b.get("is_pointer"):
                continue
            un = b["un"]
            if not (0.015 <= un <= 0.985):
                continue
            vn = b["vn"]
            du = un - u0_n
            dv = vn - (vh_base + kr_lg * du)
            if not (0.058 < dv < 0.45):
                continue
            inv_dv = 1.0 / dv
            x_b = xcam_m + dep_n * inv_dv
            y_b = lat_n * du * inv_dv
            if not (2.4 <= x_b <= 29.5 and -17.5 <= y_b <= 17.5):
                continue
            hn = b["hn"]
            h_est = hn * inv_dv * hcam_eff
            if not (0.18 <= h_est <= 1.05):
                continue
            range_m = math.hypot(x_b, y_b)
            dx_w = fx * x_b + rx * y_b
            dy_w = fy * x_b + ry * y_b
            xb_s, yb_s = _shift_body_for_dt(x_b, y_b, speed_mps, dt_to_sample, dpsi_to_sample)
            obs.append(
                {
                    "t_s": t,
                    "sample_idx": sample_idx,
                    "sample_t_s": sample_t_s,
                    "pts_s": s["pts_s"],
                    "relpath": s["relpath"],
                    "seg_id": seg,
                    "heading_rad": heading,
                    "x_b": x_b,
                    "y_b": y_b,
                    "x_b_sample": xb_s,
                    "y_b_sample": yb_s,
                    "range_m": range_m,
                    "ox": ox0 + dx_w,
                    "oy": oy0 + dy_w,
                    "wx": wx0 + dx_w,
                    "wy": wy0 + dy_w,
                    "un": un,
                    "vn": vn,
                    "hn": hn,
                    "bbox_norm": b["bbox_norm"],
                    "has_pointer": bool(b.get("has_pointer", False)),
                    "pointer_img_dir": int(b.get("pointer_img_dir", 0)),
                    "near_pair": bool(b.get("near_pair", False)),
                    "orange_score": float(b.get("orange_score", 0.5)),
                }
            )

        choices = []
        for i, tr in enumerate(active):
            last = tr[-1]
            lx, ly = last["ox"], last["oy"]
            gate = min(2.3, max(1.05, 0.085 * last["range_m"]))
            for j, o in enumerate(obs):
                ddx = lx - o["ox"]
                ddy = ly - o["oy"]
                if abs(ddx) < gate and abs(ddy) < gate:
                    dist = math.hypot(ddx, ddy)
                    if dist < gate:
                        choices.append((dist, i, j))

        used_tr, used_obs = set(), set()
        for _, i, j in sorted(choices):
            if i not in used_tr and j not in used_obs:
                active[i].append(obs[j])
                used_tr.add(i)
                used_obs.add(j)
        for j, o in enumerate(obs):
            if j not in used_obs:
                active.append([o])

    summaries: list[dict[str, Any]] = []
    for tr in done + active:
        min_range = min(o["range_m"] for o in tr)
        if len(tr) < 2:
            continue
        if len(tr) == 2 and min_range > 16.5:
            continue

        pts_w = np.array([[o["wx"], o["wy"]] for o in tr], dtype=float)
        pts_o = np.array([[o["ox"], o["oy"]] for o in tr], dtype=float)
        ranges = np.array([o["range_m"] for o in tr], dtype=float)
        # Close sightings are dramatically more accurate than distant sightings
        weights = 1.0 / np.square(0.15 + 0.045 * ranges)

        center_w = _weighted_median_2d(pts_w, weights)
        center_o = _weighted_median_2d(pts_o, weights)
        od_dists = np.linalg.norm(pts_o - center_o, axis=1)
        # Robust drift (use 85th pct when >=5 frames so 1 shadowed glitch doesn't kill a real cone)
        drift_m = float(np.percentile(od_dists, 85)) if len(tr) >= 5 else float(od_dists.max())
        if drift_m > 1.75:
            continue

        # Pointer direction in world radians (0=North, +CW East)
        ptr_angles = []
        ptr_weights = []
        for o, w_i in zip(tr, weights):
            if o["has_pointer"] and o["pointer_img_dir"] != 0:
                ptr_world_dir = o["heading_rad"] + (math.pi * 0.5 if o["pointer_img_dir"] > 0 else -math.pi * 0.5)
                ptr_angles.append(ptr_world_dir)
                ptr_weights.append(float(w_i))
        has_pointer = len(ptr_angles) >= 1 and (len(ptr_angles) >= 2 or len(tr) <= 4)
        pointer_dir_rad = _circular_mean(ptr_angles, ptr_weights) if has_pointer else None

        near_pair_frac = sum(1 for o in tr if o["near_pair"]) / float(len(tr))

        # Pick best visual evidence frame: crisp close view cleanly away from frame edges
        def _ev_rank(o: dict[str, Any]) -> tuple[int, float]:
            margin_ok = 1 if (0.06 <= o["un"] <= 0.94 and 4.0 <= o["x_b"] <= 16.0) else 0
            ideal = abs(o["x_b"] - 8.5)
            return (-margin_ok, ideal)

        best_o = min(tr, key=_ev_rank)
        med_y_b = float(np.median([o["y_b"] for o in tr]))
        med_heading = _circular_mean([o["heading_rad"] for o in tr])

        # Harvest crisp inlier body-frame observations (closest <= 8 sightings within 22 m) for Cone-SLAM
        obs_points: list[dict[str, Any]] = []
        inlier_obs = [
            (o, float(d_o))
            for o, d_o in zip(tr, od_dists)
            if o["sample_idx"] >= 0 and d_o <= 1.35 and 2.4 <= o["x_b"] <= 22.0
        ]
        inlier_obs.sort(key=lambda pair: pair[0]["range_m"])
        for o, _ in inlier_obs[:8]:
            sx, sy, ow = _front_obs_sigmas(o["x_b_sample"], o["y_b_sample"])
            obs_points.append(
                {
                    "sample_idx": int(o["sample_idx"]),
                    "t_s": round(float(o["sample_t_s"]), 4),
                    "cam": "front",
                    "is_side_cam": False,
                    "x_b_m": round(float(o["x_b_sample"]), 4),
                    "y_b_m": round(float(o["y_b_sample"]), 4),
                    "sigma_x_m": sx,
                    "sigma_y_m": sy,
                    "weight": ow,
                }
            )

        summaries.append(
            {
                "run_id": run_id,
                "camera": "front",
                "x": float(center_w[0]),
                "y": float(center_w[1]),
                "t_first": float(tr[0]["t_s"]),
                "t_last": float(tr[-1]["t_s"]),
                "n": len(tr),
                "min_range_m": float(min_range),
                "drift_m": float(drift_m),
                "heading_rad": float(med_heading),
                "y_b_med": float(med_y_b),
                "has_pointer": bool(has_pointer),
                "pointer_dir_rad": pointer_dir_rad,
                "is_gate_pair": bool(near_pair_frac >= 0.35),
                "orange_score": float(np.median([o["orange_score"] for o in tr])),
                "weight": float(np.sum(weights)),
                "obs_points": obs_points,
                "evidence": {
                    "run_id": run_id,
                    "camera": "front",
                    "relpath": best_o["relpath"],
                    "pts_s": round(float(best_o["pts_s"]), 4),
                    "bbox_norm": best_o["bbox_norm"],
                },
            }
        )
    return summaries


def track_run_side_cones(
    run_id: str,
    camera: str,
    detections: list[dict[str, Any]],
    side_model: SideGroundModel,
    traj: dict[str, np.ndarray],
) -> list[dict[str, Any]]:
    """Track ultra-close abeam cones from a well-calibrated side camera (below horizon only)."""
    if not side_model.calibrated or not detections:
        return []
    if side_model.median_err_m is not None and side_model.median_err_m > 0.36:
        return []
    t_arr = traj["t_s"]
    e_arr = traj["east_m"]
    n_arr = traj["north_m"]
    h_arr = traj["heading_rad"]
    t_min, t_max = float(t_arr[0]), float(t_arr[-1])

    # Pre-filter detections and vectorize trajectory pose interpolation
    cand_dets: list[tuple[dict[str, Any], float, float]] = []
    for det in sorted(detections, key=lambda d: d["t_s"]):
        if det["vn"] < 0.62:
            continue
        t = det["t_s"]
        if t < t_min or t > t_max:
            continue
        proj = side_model.project_to_body(det["un"], det["vn"])
        if proj is None:
            continue
        x_b, y_b = proj
        if not (-3.5 <= x_b <= 3.5 and 0.95 <= abs(y_b) <= 4.0):
            continue
        cand_dets.append((det, x_b, y_b))

    if not cand_dets:
        return []

    t_c = np.array([d[0]["t_s"] for d in cand_dets], dtype=float)
    ce_c = np.interp(t_c, t_arr, e_arr)
    cn_c = np.interp(t_c, t_arr, n_arr)
    ch_c = np.interp(t_c, t_arr, h_arr)
    sin_c = np.sin(ch_c)
    cos_c = np.cos(ch_c)

    active: list[list[dict[str, Any]]] = []
    done: list[list[dict[str, Any]]] = []

    for idx_d, (det, x_b, y_b) in enumerate(cand_dets):
        t = float(t_c[idx_d])
        sh = float(sin_c[idx_d])
        chv = float(cos_c[idx_d])
        pw_x = float(ce_c[idx_d]) + sh * x_b + chv * y_b
        pw_y = float(cn_c[idx_d]) + chv * x_b - sh * y_b

        keep = []
        for tr in active:
            if t - tr[-1]["t_s"] <= 0.35:
                keep.append(tr)
            else:
                done.append(tr)
        active = keep

        obs = {
            "t_s": t,
            "pts_s": det["pts_s"],
            "relpath": det["relpath"],
            "heading_rad": float(ch_c[idx_d]),
            "x_b": x_b,
            "y_b": y_b,
            "range_m": math.hypot(x_b, y_b),
            "wx": pw_x,
            "wy": pw_y,
            "bbox_norm": det["bbox_norm"],
            "orange_score": det.get("orange_score", 0.5),
        }
        best_i = -1
        best_d = 1.4
        for i, tr in enumerate(active):
            last = tr[-1]
            d = math.hypot(last["wx"] - pw_x, last["wy"] - pw_y)
            if d < best_d:
                best_d = d
                best_i = i
        if best_i >= 0:
            active[best_i].append(obs)
        else:
            active.append([obs])

    out: list[dict[str, Any]] = []
    for tr in done + active:
        if len(tr) < 2:
            continue
        pts = np.array([[o["wx"], o["wy"]] for o in tr], dtype=float)
        center = np.median(pts, axis=0)
        drift = float(np.linalg.norm(pts - center, axis=1).max())
        if drift > 1.2:
            continue
        best_o = min(tr, key=lambda o: abs(o["x_b"]))
        out.append(
            {
                "run_id": run_id,
                "camera": camera,
                "x": float(center[0]),
                "y": float(center[1]),
                "t_first": float(tr[0]["t_s"]),
                "t_last": float(tr[-1]["t_s"]),
                "n": len(tr),
                "min_range_m": float(min(o["range_m"] for o in tr)),
                "drift_m": drift,
                "heading_rad": float(_circular_mean([o["heading_rad"] for o in tr])),
                "y_b_med": float(np.median([o["y_b"] for o in tr])),
                "has_pointer": False,
                "pointer_dir_rad": None,
                "is_gate_pair": False,
                "orange_score": float(np.median([o["orange_score"] for o in tr])),
                "weight": float(len(tr) * 1.5),
                "evidence": {
                    "run_id": run_id,
                    "camera": camera,
                    "relpath": best_o["relpath"],
                    "pts_s": round(float(best_o["pts_s"]), 4),
                    "bbox_norm": best_o["bbox_norm"],
                },
            }
        )
    return out


def _project_point_to_course(
    x: float,
    y: float,
    obs_heading_rad: float | None,
    ref_s: np.ndarray,
    ref_e: np.ndarray,
    ref_n: np.ndarray,
    ref_h: np.ndarray,
) -> tuple[float, float, int]:
    """Direction-aware projection of (x, y) onto course_reference centerline -> (s_m, d_m, idx)."""
    dx = x - ref_e
    dy = y - ref_n
    dist2 = dx * dx + dy * dy
    if obs_heading_rad is not None:
        # Penalize opposite-direction lanes so out-and-back cones stay on their own lane
        cos_a = np.cos(ref_h - obs_heading_rad)
        penalty = np.where(cos_a > 0.25, 0.0, 144.0)  # +12 m equivalent penalty
        score = dist2 + penalty
    else:
        score = dist2
    idx = int(np.argmin(score))
    h = float(ref_h[idx])
    # Signed lateral offset: +right, -left
    r_e, r_n = math.cos(h), -math.sin(h)
    f_e, f_n = math.sin(h), math.cos(h)
    d_m = float((x - ref_e[idx]) * r_e + (y - ref_n[idx]) * r_n)
    along = float((x - ref_e[idx]) * f_e + (y - ref_n[idx]) * f_n)
    s_m = float(np.clip(ref_s[idx] + along, ref_s[0], ref_s[-1]))
    return s_m, d_m, idx


def _cluster_tracks(
    all_tracks: list[dict[str, Any]],
    min_support_fn: Any,
) -> list[dict[str, Any]]:
    """Vectorized multi-run cone clustering with view-side and pass-direction awareness."""
    if not all_tracks:
        return []
    n = len(all_tracks)
    coords = np.array([[t["x"], t["y"]] for t in all_tracks], dtype=float)
    headings = np.array([t["heading_rad"] for t in all_tracks], dtype=float)
    yb = np.array([t["y_b_med"] for t in all_tracks], dtype=float)
    weights_arr = np.array([t["weight"] for t in all_tracks], dtype=float)

    uniq_run_list = sorted({t["run_id"] for t in all_tracks})
    run_to_idx = {r: i for i, r in enumerate(uniq_run_list)}
    n_r = len(uniq_run_list)
    run_onehot = np.zeros((n, n_r), dtype=np.float32)
    for idx, t in enumerate(all_tracks):
        run_onehot[idx, run_to_idx[t["run_id"]]] = 1.0

    # Pairwise distance matrix in float32 using fast sin/cos outer products (eliminates N^2 trig calls!)
    c32 = coords.astype(np.float32)
    dx = c32[None, :, 0] - c32[:, None, 0]
    dy = c32[None, :, 1] - c32[:, None, 1]
    sh32 = np.sin(headings).astype(np.float32)
    ch32 = np.cos(headings).astype(np.float32)
    along = dx * sh32[:, None] + dy * ch32[:, None]
    across = dx * ch32[:, None] - dy * sh32[:, None]
    euclid2 = dx * dx + dy * dy
    cos_dh = sh32[:, None] * sh32[None, :] + ch32[:, None] * ch32[None, :]

    yb32 = yb.astype(np.float32)
    same_dir = cos_dh >= np.float32(0.55)
    opp_side = (yb32[:, None] * yb32[None, :] < np.float32(0.0)) & (np.abs(yb32[:, None] - yb32[None, :]) > np.float32(2.2))

    norm_d2 = np.where(
        same_dir,
        along * along * np.float32(1.0 / (1.85 * 1.85)) + across * across * np.float32(1.0 / (2.15 * 2.15)),
        euclid2 * np.float32(1.0 / (1.45 * 1.45)),
    )
    norm_d2[same_dir & opp_side] = np.float32(np.inf)

    inside_full = (norm_d2 < np.float32(1.0)).astype(np.float32)
    remaining = np.ones(n, dtype=bool)
    # Precompute unique-run hit counts & total neighbor weights ONCE, then decrement incrementally on consumption
    run_hit_counts = inside_full @ run_onehot  # (N, R)
    tot_w = inside_full @ weights_arr.astype(np.float32)  # (N,)
    clusters: list[dict[str, Any]] = []

    while True:
        if not np.any(remaining):
            break
        uniq_counts = (run_hit_counts > 0.5).sum(axis=1)
        scores = np.where(remaining & (uniq_counts > 0), uniq_counts * 1e6 + np.minimum(tot_w, 9e5), -1.0)
        seed = int(np.argmax(scores))
        if scores[seed] < 0.0:
            break
        nbr_mask = remaining & (norm_d2[seed] < np.float32(1.0))
        member_ids = np.flatnonzero(nbr_mask)

        by_run: dict[str, dict[str, Any]] = {}
        for idx in sorted(member_ids, key=lambda k: norm_d2[seed, k]):
            tr = all_tracks[int(idx)]
            rid = tr["run_id"]
            if rid not in by_run or tr["weight"] > by_run[rid]["weight"]:
                by_run[rid] = tr

        pts = np.array([[tr["x"], tr["y"]] for tr in by_run.values()], dtype=float)
        wts = np.array([tr["weight"] for tr in by_run.values()], dtype=float)
        center = _weighted_median_2d(pts, wts)
        support_runs = len(by_run)
        min_req = min_support_fn(
            float(center[0]),
            float(center[1]),
            _circular_mean([tr["heading_rad"] for tr in by_run.values()]),
        )

        consumed = np.flatnonzero(remaining & (norm_d2[seed] < np.float32(1.25 * 1.25)))
        remaining[consumed] = False
        if len(consumed) > 0:
            sub_col = inside_full[:, consumed]
            run_hit_counts -= sub_col @ run_onehot[consumed]
            tot_w -= sub_col @ weights_arr[consumed].astype(np.float32)

        if support_runs >= min_req:
            keep_cluster = True
            if support_runs == 1:
                only = next(iter(by_run.values()))
                keep_cluster = (only["n"] >= 3 and only["drift_m"] <= 1.0) or (
                    only["n"] >= 2 and only["min_range_m"] <= 13.0 and only["drift_m"] <= 0.75
                )
            else:
                # Reject low-support far-only phantom clusters
                med_min_r = float(np.median([v["min_range_m"] for v in by_run.values()]))
                if med_min_r > 23.5 and support_runs < min_req + 1:
                    keep_cluster = False
            if keep_cluster:
                clusters.append({"center": center, "votes": by_run})

    return clusters


def _estimate_slam_shifts(
    clusters: list[dict[str, Any]],
    ref_s: np.ndarray,
    ref_e: np.ndarray,
    ref_n: np.ndarray,
    ref_h: np.ndarray,
    sigma_s: float = 22.0,
    cap_m: float = 2.4,
) -> dict[str, dict[str, np.ndarray]]:
    """Compute smooth piecewise (delta_E(s), delta_N(s)) alignment per run from multi-run cones."""
    by_run_obs: dict[str, list[tuple[float, float, float, float]]] = {}
    for cl in clusters:
        if len(cl["votes"]) < 2:
            continue
        cx, cy = float(cl["center"][0]), float(cl["center"][1])
        h_cl = _circular_mean([v["heading_rad"] for v in cl["votes"].values()])
        s_cl, _, _ = _project_point_to_course(cx, cy, h_cl, ref_s, ref_e, ref_n, ref_h)
        for rid, tr in cl["votes"].items():
            dx = cx - tr["x"]
            dy = cy - tr["y"]
            mag = math.hypot(dx, dy)
            if mag > 3.5:
                continue
            scale = min(1.0, 2.0 / max(mag, 1e-6))
            by_run_obs.setdefault(rid, []).append((s_cl, dx * scale, dy * scale, tr["weight"]))

    shifts: dict[str, dict[str, np.ndarray]] = {}
    for rid, obs in by_run_obs.items():
        if len(obs) < 4:
            continue
        arr = np.asarray(obs, dtype=float)
        obs_s = arr[:, 0]
        obs_dx = arr[:, 1]
        obs_dy = arr[:, 2]
        obs_w = np.sqrt(np.maximum(arr[:, 3], 0.1))

        diff = ref_s[:, None] - obs_s[None, :]
        K = np.exp(-0.5 * (diff / sigma_s) ** 2) * obs_w[None, :]
        wsum = K.sum(axis=1) + 0.25
        de = (K @ obs_dx) / wsum
        dn = (K @ obs_dy) / wsum
        norm = np.hypot(de, dn)
        cap = np.minimum(1.0, cap_m / np.maximum(norm, 1e-6))
        shifts[rid] = {"s_m": ref_s, "de_m": de * cap, "dn_m": dn * cap}
    return shifts


def fuse_and_map_course(
    origin: dict[str, float],
    course_ref: dict[str, Any],
    run_tracks: dict[str, list[dict[str, Any]]],
    run_covered_s: dict[str, tuple[float, float]],
    calibration_payload: dict[str, Any],
    trajectories: dict[str, dict[str, np.ndarray]] | None = None,
    return_votes: bool = False,
    precomputed_s_by_run: dict[str, np.ndarray] | None = None,
) -> tuple[Any, ...]:
    """Fuse multi-run cone tracks, perform 2-pass SLAM-lite alignment, classify roles, and build corridor.

    Returns (cone_map_dict, slam_shifts_by_run) or (cone_map_dict, slam_shifts_by_run, cone_votes_by_id).
    """
    ref_s = np.asarray(course_ref["s_m"], dtype=float)
    ref_e = np.asarray(course_ref["east_m"], dtype=float)
    ref_n = np.asarray(course_ref["north_m"], dtype=float)
    ref_h = np.asarray(course_ref["heading_rad"], dtype=float)
    ref_k = np.asarray(course_ref.get("curvature_1pm", np.zeros_like(ref_s)), dtype=float)

    n_runs = len([rid for rid, trs in run_tracks.items() if trs])

    def _local_run_coverage(s_val: float) -> int:
        cnt = 0
        for rid, (s0, s1) in run_covered_s.items():
            if run_tracks.get(rid) and (s0 - 8.0 <= s_val <= s1 + 8.0):
                cnt += 1
        return max(1, cnt)

    def _min_support(x: float, y: float, h: float) -> int:
        if n_runs <= 1:
            return 1
        s_val, _, _ = _project_point_to_course(x, y, h, ref_s, ref_e, ref_n, ref_h)
        cov = _local_run_coverage(s_val)
        if cov <= 1:
            return 1
        if cov <= 4:
            return 2
        return max(2, min(3, int(round(0.22 * cov))))

    flat_tracks = [tr for trs in run_tracks.values() for tr in trs]
    if not flat_tracks:
        empty = {
            "origin": origin,
            "calibration": calibration_payload,
            "cones": [],
            "corridor": {"s_m": ref_s.tolist(), "d_left_m": [None] * len(ref_s), "d_right_m": [None] * len(ref_s), "left_xy": [], "right_xy": []},
            "detected_gates": {"start": None, "finish": None},
        }
        return (empty, {}, {}) if return_votes else (empty, {})

    # Precompute each track's station s_tr once for fast 2-pass SLAM-lite alignment
    track_s = [
        _project_point_to_course(tr["x"], tr["y"], tr["heading_rad"], ref_s, ref_e, ref_n, ref_h)[0]
        for tr in flat_tracks
    ]

    # Pass 1 clustering
    clusters = _cluster_tracks(flat_tracks, _min_support)

    # 2-pass SLAM-lite residual alignment when >= 2 runs exist
    slam_shifts: dict[str, dict[str, np.ndarray]] = {}
    if n_runs >= 2 and len(clusters) >= 6:
        cur_tracks = flat_tracks
        for _slam_pass in range(2):
            step_shifts = _estimate_slam_shifts(clusters, ref_s, ref_e, ref_n, ref_h, sigma_s=22.0, cap_m=2.4)
            if not step_shifts:
                break
            for rid, sh in step_shifts.items():
                if rid not in slam_shifts:
                    slam_shifts[rid] = {"s_m": ref_s, "de_m": sh["de_m"].copy(), "dn_m": sh["dn_m"].copy()}
                else:
                    slam_shifts[rid]["de_m"] = slam_shifts[rid]["de_m"] + sh["de_m"]
                    slam_shifts[rid]["dn_m"] = slam_shifts[rid]["dn_m"] + sh["dn_m"]
                    norm = np.hypot(slam_shifts[rid]["de_m"], slam_shifts[rid]["dn_m"])
                    cap = np.minimum(1.0, 2.8 / np.maximum(norm, 1e-6))
                    slam_shifts[rid]["de_m"] *= cap
                    slam_shifts[rid]["dn_m"] *= cap

            shifted_tracks = []
            for tr, s_tr in zip(flat_tracks, track_s):
                rid = tr["run_id"]
                if rid in slam_shifts:
                    sh = slam_shifts[rid]
                    de = float(np.interp(s_tr, sh["s_m"], sh["de_m"]))
                    dn = float(np.interp(s_tr, sh["s_m"], sh["dn_m"]))
                    t2 = dict(tr)
                    t2["x"] = tr["x"] + de
                    t2["y"] = tr["y"] + dn
                    shifted_tracks.append(t2)
                else:
                    shifted_tracks.append(tr)
            cur_tracks = shifted_tracks
            clusters = _cluster_tracks(cur_tracks, _min_support)

    # Convert clusters into preliminary cone entries
    prelim: list[dict[str, Any]] = []
    for cl in clusters:
        votes = list(cl["votes"].values())
        pts = np.array([[v["x"], v["y"]] for v in votes], dtype=float)
        wts = np.array([v["weight"] for v in votes], dtype=float)
        center = _weighted_median_2d(pts, wts)
        cx, cy = float(center[0]), float(center[1])
        dists_c = np.linalg.norm(pts - center, axis=1)
        spread_m = float(np.median(dists_c)) if len(pts) >= 2 else float(votes[0]["drift_m"])
        spread_p90 = float(np.percentile(dists_c, 90)) if len(pts) >= 2 else float(votes[0]["drift_m"])
        h_obs = _circular_mean([v["heading_rad"] for v in votes])
        s_m, d_m, ref_idx = _project_point_to_course(cx, cy, h_obs, ref_s, ref_e, ref_n, ref_h)

        if abs(d_m) > 18.0:
            continue

        ptr_votes = [v for v in votes if v["has_pointer"] and v["pointer_dir_rad"] is not None]
        has_ptr = len(ptr_votes) >= max(1, int(math.ceil(0.25 * len(votes))))
        pointer_dir = _circular_mean([v["pointer_dir_rad"] for v in ptr_votes], [v["weight"] for v in ptr_votes]) if has_ptr else None

        pair_votes = sum(1 for v in votes if v["is_gate_pair"])
        is_gate_pair = pair_votes >= max(1, int(math.ceil(0.30 * len(votes))))

        if is_gate_pair:
            ctype = "gate_pair"
        elif has_ptr:
            ctype = "pointer"
        else:
            ctype = "upright"

        cov = _local_run_coverage(s_m)
        support_frac = len(votes) / float(max(1, cov))
        sightings_count = int(sum(v["n"] for v in votes))
        spread_factor = max(0.25, 1.0 - spread_m / 2.5)
        conf = float(np.clip(0.25 + 0.55 * min(1.0, support_frac) + 0.20 * min(1.0, sightings_count / 12.0), 0.1, 1.0) * spread_factor)

        best_vote = max(votes, key=lambda v: (1 if v["camera"] == "front" else 0, v["weight"]))
        med_yb = float(np.median([v["y_b_med"] for v in votes]))
        prelim.append(
            {
                "x": cx,
                "y": cy,
                "s_m": s_m,
                "d_m": d_m,
                "ref_idx": ref_idx,
                "obs_heading_rad": h_obs,
                "view_side": -1.0 if med_yb < 0.0 else 1.0,
                "type": ctype,
                "role": "course",
                "pointer_dir_rad": None if pointer_dir is None else round(float(pointer_dir), 4),
                "confidence": round(conf, 3),
                "support_runs": len(votes),
                "sightings_count": sightings_count,
                "spread_m": round(spread_m, 3),
                "spread_p90_m": round(spread_p90, 3),
                "evidence": best_vote["evidence"],
                "votes_count": len(votes),
                "_votes": votes,
            }
        )

    # Merge double-stacked cones sitting within 0.85 m of each other into one gate_pair marker
    prelim.sort(key=lambda c: (-c["support_runs"], -c["confidence"]))
    merged_cones: list[dict[str, Any]] = []
    used = [False] * len(prelim)
    for i, a in enumerate(prelim):
        if used[i]:
            continue
        used[i] = True
        group = [a]
        for j in range(i + 1, len(prelim)):
            if used[j]:
                continue
            b = prelim[j]
            if math.hypot(a["x"] - b["x"], a["y"] - b["y"]) < 0.85 and abs(a["s_m"] - b["s_m"]) < 1.5:
                used[j] = True
                group.append(b)
        if len(group) == 1:
            merged_cones.append(a)
        else:
            w_tot = sum(g["support_runs"] for g in group)
            cx = sum(g["x"] * g["support_runs"] for g in group) / w_tot
            cy = sum(g["y"] * g["support_runs"] for g in group) / w_tot
            s_m, d_m, ref_idx = _project_point_to_course(cx, cy, None, ref_s, ref_e, ref_n, ref_h)
            best = dict(group[0])
            all_v = [v for g in group for v in g.get("_votes", [])]
            best.update(
                x=cx,
                y=cy,
                s_m=s_m,
                d_m=d_m,
                ref_idx=ref_idx,
                type="gate_pair",
                support_runs=max(g["support_runs"] for g in group),
                sightings_count=sum(g["sightings_count"] for g in group),
                confidence=round(min(0.99, max(g["confidence"] for g in group) + 0.08), 3),
                _votes=all_v,
            )
            merged_cones.append(best)

    # Physical non-penetration refinement: stationary course cones cannot sit inside the car's
    # 1.85 m footprint across clean passes.
    if trajectories:
        merged_cones = _enforce_non_penetration(
            merged_cones,
            trajectories=trajectories,
            slam_shifts=slam_shifts,
            ref_s=ref_s,
            ref_e=ref_e,
            ref_n=ref_n,
            ref_h=ref_h,
            n_runs=n_runs,
            precomputed_s_by_run=precomputed_s_by_run,
        )

    # Sort along course station s_m and assign stable IDs
    merged_cones.sort(key=lambda c: (c["s_m"], c["d_m"]))
    cone_votes_by_id: dict[str, list[dict[str, Any]]] = {}
    for idx, c in enumerate(merged_cones, 1):
        cid = f"C{idx:03d}"
        c["id"] = cid
        cone_votes_by_id[cid] = c.get("_votes", [])

    detected_gates, corridor = _classify_and_build_corridor(merged_cones, course_ref, trajectories)

    # Clean up internal helper keys & round coordinates
    cones_out = []
    for c in merged_cones:
        cones_out.append(
            {
                "id": c["id"],
                "x": round(float(c["x"]), 3),
                "y": round(float(c["y"]), 3),
                "s_m": round(float(c["s_m"]), 2),
                "d_m": round(float(c["d_m"]), 3),
                "type": c["type"],
                "role": c["role"],
                "pointer_dir_rad": c["pointer_dir_rad"],
                "confidence": c["confidence"],
                "support_runs": int(c["support_runs"]),
                "sightings_count": int(c["sightings_count"]),
                "spread_m": c["spread_m"],
                "evidence": c["evidence"],
            }
        )

    qa = calibration_payload.setdefault("qa", {})
    multi_spreads = [c["spread_m"] for c in cones_out if c["support_runs"] >= 2]
    qa["cones_total"] = len(cones_out)
    qa["cones_multi_run"] = len(multi_spreads)
    qa["multi_run_spread_median_m"] = round(float(np.median(multi_spreads)), 3) if multi_spreads else None
    qa["multi_run_spread_p90_m"] = round(float(np.percentile(multi_spreads, 90)), 3) if multi_spreads else None
    qa["slam_aligned_runs"] = len(slam_shifts)
    qa["pointer_cones"] = sum(1 for c in cones_out if c["pointer_dir_rad"] is not None)
    qa["gate_pair_cones"] = sum(1 for c in cones_out if c["type"] == "gate_pair")

    cone_map = {
        "origin": origin,
        "calibration": calibration_payload,
        "cones": cones_out,
        "corridor": corridor,
        "detected_gates": detected_gates,
    }
    return (cone_map, slam_shifts, cone_votes_by_id) if return_votes else (cone_map, slam_shifts)


def _classify_and_build_corridor(
    merged_cones: list[dict[str, Any]],
    course_ref: dict[str, Any],
    trajectories: dict[str, dict[str, np.ndarray]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Assign semantic cone roles (gates, pointer apexes, slalom, wall, outer boundary) & build corridor."""
    ref_s = np.asarray(course_ref["s_m"], dtype=float)
    ref_e = np.asarray(course_ref["east_m"], dtype=float)
    ref_n = np.asarray(course_ref["north_m"], dtype=float)
    ref_h = np.asarray(course_ref["heading_rad"], dtype=float)
    ref_k = np.asarray(course_ref.get("curvature_1pm", np.zeros_like(ref_s)), dtype=float)

    for c in merged_cones:
        c["role"] = "course"

    start_gate_ref = course_ref.get("start_gate") or {}
    finish_gate_ref = course_ref.get("finish_gate") or {}
    s_start = float(start_gate_ref.get("s_m", ref_s[0]))
    s_finish = float(finish_gate_ref.get("s_m", ref_s[-1]))

    def _median_run_d_at(gate_s: float) -> float:
        if not trajectories:
            return 0.0
        idx = int(np.argmin(np.abs(ref_s - gate_s)))
        ge, gn, gh = float(ref_e[idx]), float(ref_n[idx]), float(ref_h[idx])
        re, rn = math.cos(gh), -math.sin(gh)
        ds_runs = []
        for tr in trajectories.values():
            e_arr = tr["east_m"]
            n_arr = tr["north_m"]
            h_arr = tr["heading_rad"]
            dx = e_arr - ge
            dy = n_arr - gn
            d2 = dx * dx + dy * dy + np.where(np.cos(h_arr - gh) > 0.35, 0.0, 900.0)
            j = int(np.argmin(d2))
            if d2[j] < 144.0:
                ds_runs.append(float(dx[j] * re + dy[j] * rn))
        return float(np.median(ds_runs)) if ds_runs else 0.0

    detected_gates: dict[str, Any] = {"start": None, "finish": None}
    for gate_key, gate_s, role_name in (
        ("start", s_start, "start_gate"),
        ("finish", s_finish, "finish_gate"),
    ):
        d_ctr = _median_run_d_at(gate_s)
        h_ref_g = float(np.interp(gate_s, ref_s, ref_h))
        fg_e, fg_n = math.sin(h_ref_g), math.cos(h_ref_g)
        s_lo, s_hi = (gate_s - 6.0, gate_s + 18.0) if gate_key == "start" else (gate_s - 18.0, gate_s + 12.0)
        left_cands = [c for c in merged_cones if s_lo <= c["s_m"] <= s_hi and (d_ctr - 9.5) <= c["d_m"] <= (d_ctr - 0.7)]
        right_cands = [c for c in merged_cones if s_lo <= c["s_m"] <= s_hi and (d_ctr + 0.7) <= c["d_m"] <= (d_ctr + 9.5)]
        best_pair = None
        best_score = float("inf")
        for lc in left_cands:
            for rc in right_cands:
                width = math.hypot(rc["x"] - lc["x"], rc["y"] - lc["y"])
                if not (2.5 <= width <= 15.0):
                    continue
                ds_pair = abs((rc["x"] - lc["x"]) * fg_e + (rc["y"] - lc["y"]) * fg_n)
                if ds_pair > 4.2:
                    continue
                mid_s = 0.5 * (lc["s_m"] + rc["s_m"])
                mid_d = 0.5 * (lc["d_m"] + rc["d_m"])
                pair_bonus = -4.0 * ((1 if lc["type"] == "gate_pair" else 0) + (1 if rc["type"] == "gate_pair" else 0))
                score = abs(mid_s - gate_s) + 1.8 * ds_pair + 0.8 * abs(mid_d - d_ctr) + pair_bonus
                if score < best_score:
                    best_score = score
                    best_pair = (lc, rc)
        if best_pair is not None:
            lc, rc = best_pair
            lc["role"] = role_name
            rc["role"] = role_name
            mid_x = 0.5 * (lc["x"] + rc["x"])
            mid_y = 0.5 * (lc["y"] + rc["y"])
            mid_s = 0.5 * (lc["s_m"] + rc["s_m"])
            h_gate = float(np.interp(mid_s, ref_s, ref_h))
            detected_gates[gate_key] = {
                "east_m": round(mid_x, 3),
                "north_m": round(mid_y, 3),
                "s_m": round(mid_s, 2),
                "heading_rad": round(h_gate, 4),
                "width_m": round(math.hypot(rc["x"] - lc["x"], rc["y"] - lc["y"]), 2),
                "left_cone_id": lc["id"],
                "right_cone_id": rc["id"],
                "source": "visual",
            }

    for c in merged_cones:
        if c["role"] == "course" and c["type"] == "pointer":
            c["role"] = "pointer_apex"

    near_center = [c for c in merged_cones if c["role"] in ("course", "pointer_apex") and abs(c["d_m"]) <= 3.8]
    i = 0
    while i < len(near_center):
        chain = [near_center[i]]
        j = i + 1
        while j < len(near_center):
            prev = chain[-1]
            cur = near_center[j]
            ds = cur["s_m"] - prev["s_m"]
            if ds > 38.0:
                break
            if 7.5 <= ds <= 38.0 and (cur["d_m"] * prev["d_m"] < 0):
                chain.append(cur)
            j += 1
        if len(chain) >= 3:
            for c in chain:
                if c["role"] == "course":
                    c["role"] = "slalom"
            i = j
        else:
            i += 1

    for side_sign in (-1.0, 1.0):
        side_cones = [c for c in merged_cones if c["role"] == "course" and c["d_m"] * side_sign > 1.2]
        k = 0
        while k < len(side_cones):
            chain = [side_cones[k]]
            m = k + 1
            while m < len(side_cones):
                ds = side_cones[m]["s_m"] - chain[-1]["s_m"]
                dd = abs(side_cones[m]["d_m"] - chain[-1]["d_m"])
                if ds > 13.5:
                    break
                if 1.8 <= ds <= 13.5 and dd <= 2.8:
                    chain.append(side_cones[m])
                m += 1
            if len(chain) >= 3:
                for c in chain:
                    c["role"] = "wall"
                k = m
            else:
                k += 1

    for c in merged_cones:
        if c["role"] == "course":
            ridx = int(c.get("ref_idx", 0))
            curv = float(ref_k[ridx]) if 0 <= ridx < len(ref_k) else 0.0
            if (c["d_m"] * curv < 0 and abs(curv) > 0.014 and abs(c["d_m"]) > 2.2) or abs(c["d_m"]) > 4.5:
                c["role"] = "outer_boundary"

    corridor = _build_corridor_envelope(merged_cones, ref_s, ref_e, ref_n, ref_h)
    return detected_gates, corridor


def _build_corridor_envelope(
    cones: list[dict[str, Any]],
    ref_s: np.ndarray,
    ref_e: np.ndarray,
    ref_n: np.ndarray,
    ref_h: np.ndarray,
) -> dict[str, Any]:
    """Compute left/right driveable boundary polylines (d_left_m, d_right_m, left_xy, right_xy)."""
    n = len(ref_s)
    raw_left = np.full(n, np.nan, dtype=float)
    raw_right = np.full(n, np.nan, dtype=float)

    left_cones = [(c["s_m"], c["d_m"]) for c in cones if -12.5 <= c["d_m"] <= -0.75]
    right_cones = [(c["s_m"], c["d_m"]) for c in cones if 0.75 <= c["d_m"] <= 12.5]

    for i, sv in enumerate(ref_s):
        # Innermost cone within +/- 9 m along station defines local usable corridor edge
        lc = [d for s, d in left_cones if abs(s - sv) <= 9.0]
        if lc:
            raw_left[i] = float(max(lc))  # closest to 0 on negative side
        rc = [d for s, d in right_cones if abs(s - sv) <= 9.0]
        if rc:
            raw_right[i] = float(min(rc))  # closest to 0 on positive side

    def _smooth_interp(arr: np.ndarray, default_val: float) -> np.ndarray:
        valid = np.isfinite(arr)
        if valid.sum() == 0:
            return np.full(n, default_val, dtype=float)
        idx = np.flatnonzero(valid)
        interp = np.interp(ref_s, ref_s[idx], arr[idx])
        # Fade gently toward default_val when > 30 m away from any cone on that side
        dist_to_nearest = np.min(np.abs(ref_s[:, None] - ref_s[idx][None, :]), axis=1)
        alpha = np.clip((dist_to_nearest - 22.0) / 28.0, 0.0, 1.0)
        blended = (1.0 - alpha) * interp + alpha * default_val
        # Mild Gaussian smoothing (sigma = 5 m) for clean visual boundary ribbon
        win = np.arange(-12, 13, dtype=float)
        kern = np.exp(-0.5 * (win / 5.0) ** 2)
        kern /= kern.sum()
        pad = np.pad(blended, 12, mode="edge")
        return np.convolve(pad, kern, mode="valid")

    d_left = np.clip(_smooth_interp(raw_left, -6.5), -12.0, -1.1)
    d_right = np.clip(_smooth_interp(raw_right, 6.5), 1.1, 12.0)

    r_e = np.cos(ref_h)
    r_n = -np.sin(ref_h)
    left_xy = [[round(float(ref_e[i] + r_e[i] * d_left[i]), 2), round(float(ref_n[i] + r_n[i] * d_left[i]), 2)] for i in range(n)]
    right_xy = [[round(float(ref_e[i] + r_e[i] * d_right[i]), 2), round(float(ref_n[i] + r_n[i] * d_right[i]), 2)] for i in range(n)]

    return {
        "s_m": [round(float(v), 2) for v in ref_s],
        "d_left_m": [round(float(v), 2) for v in d_left],
        "d_right_m": [round(float(v), 2) for v in d_right],
        "left_xy": left_xy,
        "right_xy": right_xy,
    }


def _enforce_non_penetration(
    cones: list[dict[str, Any]],
    trajectories: dict[str, dict[str, np.ndarray]],
    slam_shifts: dict[str, dict[str, np.ndarray]],
    ref_s: np.ndarray,
    ref_e: np.ndarray,
    ref_n: np.ndarray,
    ref_h: np.ndarray,
    n_runs: int,
    allow_drop: bool = True,
    precomputed_s_by_run: dict[str, np.ndarray] | None = None,
) -> list[dict[str, Any]]:
    """Keep stationary cones physically outside the multi-run car body envelope along view-side normal."""
    # Precompute SLAM-aligned (e, n, hs, sin_hs, cos_hs, ridx) concatenated across all runs for fast vectorized scan
    e_parts: list[np.ndarray] = []
    n_parts: list[np.ndarray] = []
    hs_parts: list[np.ndarray] = []
    ridx_parts: list[np.ndarray] = []
    sin_ref = np.sin(ref_h)
    cos_ref = np.cos(ref_h)
    for r_i, (rid, tr) in enumerate(trajectories.items()):
        e = tr["east_m"].astype(float).copy()
        n = tr["north_m"].astype(float).copy()
        h = tr["heading_rad"].astype(float)
        if len(e) == 0:
            continue
        lat_g = tr.get("lat_g", np.zeros_like(e)).astype(float)
        h_slip = h + np.clip(-0.032 * lat_g, -0.10, 0.10)
        sh = slam_shifts.get(rid)
        if sh is not None:
            s_full = precomputed_s_by_run.get(rid) if precomputed_s_by_run is not None else None
            if s_full is None:
                step = max(1, len(e) // 400)
                idx_sub = np.arange(0, len(e), step)
                dx0 = e[idx_sub, None] - ref_e[None, :]
                dy0 = n[idx_sub, None] - ref_n[None, :]
                cos0 = np.sin(h[idx_sub])[:, None] * sin_ref[None, :] + np.cos(h[idx_sub])[:, None] * cos_ref[None, :]
                sc0 = dx0 * dx0 + dy0 * dy0 + np.where(cos0 > 0.25, 0.0, 225.0)
                s_sub = ref_s[np.argmin(sc0, axis=1)]
                s_full = np.interp(np.arange(len(e)), idx_sub, s_sub)
            e += np.interp(s_full, sh["s_m"], sh["de_m"])
            n += np.interp(s_full, sh["s_m"], sh["dn_m"])
        e_parts.append(e)
        n_parts.append(n)
        hs_parts.append(h_slip)
        ridx_parts.append(np.full(len(e), r_i, dtype=np.int32))

    if not e_parts:
        return list(cones)

    all_e = np.concatenate(e_parts)
    all_n = np.concatenate(n_parts)
    all_hs = np.concatenate(hs_parts)
    all_sin = np.sin(all_hs)
    all_cos = np.cos(all_hs)
    all_ridx = np.concatenate(ridx_parts)

    body_half_clearance = _HALF_WID + _CONE_RAD  # 1.0995 m from vehicle centerline to cone center
    kept: list[dict[str, Any]] = []

    def _run_obb_penetration(px: float, py: float, obs_h: float, view_side: float) -> tuple[list[float], list[float], list[float]]:
        """Return (same_dir_signed_clrs, any_dir_obb_clrs, pass_headings) across all runs."""
        dx = px - all_e
        dy = py - all_n
        ids = np.flatnonzero((np.abs(dx) < 6.0) & (np.abs(dy) < 6.0))
        if len(ids) == 0:
            return [], [], []
        dx_i = dx[ids]
        dy_i = dy[ids]
        sin_i = all_sin[ids]
        cos_i = all_cos[ids]
        xb = dx_i * sin_i + dy_i * cos_i
        abeam = np.abs(xb) <= (_HALF_LEN + 0.35)
        if not np.any(abeam):
            return [], [], []
        ab_ids = ids[abeam]
        ab_xb = xb[abeam]
        ab_yb = dx_i[abeam] * cos_i[abeam] - dy_i[abeam] * sin_i[abeam]
        ab_sin = sin_i[abeam]
        ab_cos = cos_i[abeam]
        ab_ridx = all_ridx[ab_ids]

        # Exact OBB distance (signed inside body) matching clearance.py
        ox = np.abs(ab_xb) - _HALF_LEN
        oy = np.abs(ab_yb) - _HALF_WID
        raw_d = np.where((ox <= 0.0) & (oy <= 0.0), np.maximum(ox, oy), np.hypot(np.maximum(ox, 0.0), np.maximum(oy, 0.0)))
        obb_c = raw_d - _CONE_RAD

        sin_obs = math.sin(obs_h)
        cos_obs = math.cos(obs_h)
        same_mask = (ab_sin * sin_obs + ab_cos * cos_obs) > 0.35
        clr_vals = view_side * ab_yb - body_half_clearance

        same_signed: list[float] = []
        any_obb: list[float] = []
        pass_h: list[float] = []
        for r_i in np.unique(ab_ridx):
            rmask = ab_ridx == r_i
            any_obb.append(float(np.min(obb_c[rmask])))
            smask = rmask & same_mask
            if np.any(smask):
                s_pos = np.flatnonzero(smask)
                j_rel = int(np.argmin(clr_vals[s_pos]))
                best_pos = int(s_pos[j_rel])
                same_signed.append(float(clr_vals[best_pos]))
                pass_h.append(float(all_hs[ab_ids[best_pos]]))
        return same_signed, any_obb, pass_h

    for c in cones:
        cx, cy = float(c["x"]), float(c["y"])
        obs_h = float(c.get("obs_heading_rad", ref_h[c["ref_idx"]]))
        view_side = float(c.get("view_side", -1.0 if c["d_m"] < 0.0 else 1.0))

        signed_clrs, any_clrs, pass_headings = _run_obb_penetration(cx, cy, obs_h, view_side)
        if not signed_clrs and not any_clrs:
            kept.append(c)
            continue

        # Rule 1: Drop low-support phantom cones sitting deeply inside clean car paths
        if allow_drop and signed_clrs:
            med_clr = float(np.median(signed_clrs))
            if med_clr < -0.45 and c["support_runs"] <= max(3, int(round(0.30 * n_runs))) and c["spread_m"] > 0.45:
                continue

        # Rule 2: Nudge stationary cones outward along guaranteed view-side normal so clean
        # passes clear the cone base realistically (preserving exact run-to-run line deltas!)
        if signed_clrs:
            med_s = float(np.median(signed_clrs))
            # Anchor tightest clean pass (robust against >1.20 m wild outlier) to >= 0.22 m
            tight_clr = max(med_s - 1.20, float(min(signed_clrs)))
            target_clr = 0.24
            if tight_clr < target_clr:
                push = min(1.55, target_clr - tight_clr)
                h_pass = _circular_mean(pass_headings)
                nx = view_side * math.cos(h_pass)
                ny = view_side * (-math.sin(h_pass))
                cx_new = cx + nx * push
                cy_new = cy + ny * push
                # Check we didn't push into an opposite-direction lane on an out-and-back course
                _, post_any, _ = _run_obb_penetration(cx_new, cy_new, obs_h, view_side)
                if not post_any or min(post_any) >= min(any_clrs or [0.0]) - 0.05:
                    cx, cy = cx_new, cy_new
                    s_new, d_new, idx_new = _project_point_to_course(cx, cy, obs_h, ref_s, ref_e, ref_n, ref_h)
                    c = dict(c)
                    c["x"] = cx
                    c["y"] = cy
                    c["s_m"] = s_new
                    c["d_m"] = d_new
                    c["ref_idx"] = idx_new
                    any_clrs = post_any

        # Rule 3: Drop stray/ambiguous cones that STILL overlap clean passes after outward nudge
        if allow_drop and any_clrs and sum(1 for v in any_clrs if v <= 0.05) >= max(2, int(math.ceil(0.35 * len(any_clrs)))):
            if c["role"] not in ("start_gate", "finish_gate"):
                continue

        kept.append(c)

    return kept


def build_cone_observations_payload(
    cone_map: dict[str, Any],
    cone_votes_by_id: dict[str, list[dict[str, Any]]],
    trajectories: dict[str, dict[str, np.ndarray]],
    slam_shifts: dict[str, dict[str, np.ndarray]],
    course_ref: dict[str, Any],
    side_models: dict[str, SideGroundModel] | None = None,
    side_dets_by_cam_run: dict[str, dict[str, list[dict[str, Any]]]] | None = None,
    clearances_by_run: dict[str, dict[str, Any]] | None = None,
    precomputed_s_by_run: dict[str, np.ndarray] | None = None,
) -> dict[str, Any]:
    """Build cone_observations.json (schema v1) with matched front & calibrated side-cam body-frame observations."""
    cones = cone_map.get("cones", [])
    runs_obs: dict[str, list[dict[str, Any]]] = {rid: [] for rid in sorted(trajectories.keys())}
    seen_keys: set[tuple[str, str, str, int]] = set()

    # 1. Harvest matched inlier front-camera sightings from each retained cone's contributing tracks
    for c in cones:
        cid = c["id"]
        for tr in cone_votes_by_id.get(cid, []):
            rid = tr.get("run_id")
            if rid not in runs_obs:
                continue
            for ob in tr.get("obs_points", []):
                s_idx = int(ob["sample_idx"])
                cam = str(ob["cam"])
                key = (rid, cid, cam, s_idx)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                runs_obs[rid].append(
                    {
                        "cone_id": cid,
                        "sample_idx": s_idx,
                        "t_s": float(ob["t_s"]),
                        "cam": cam,
                        "is_side_cam": bool(ob["is_side_cam"]),
                        "x_b_m": float(ob["x_b_m"]),
                        "y_b_m": float(ob["y_b_m"]),
                        "sigma_x_m": float(ob["sigma_x_m"]),
                        "sigma_y_m": float(ob["sigma_y_m"]),
                        "weight": float(ob["weight"]),
                    }
                )

    # 2. Harvest calibrated side-camera abeam passages matched to retained world cones
    if cones and side_models and side_dets_by_cam_run:
        cone_xy = np.array([[c["x"], c["y"]] for c in cones], dtype=float)
        cone_ids = [c["id"] for c in cones]
        cone_s = np.array([c["s_m"] for c in cones], dtype=float)
        ref_s = np.asarray(course_ref["s_m"], dtype=float)
        ref_e = np.asarray(course_ref["east_m"], dtype=float)
        ref_n = np.asarray(course_ref["north_m"], dtype=float)
        ref_h = np.asarray(course_ref["heading_rad"], dtype=float)
        sin_ref = np.sin(ref_h)
        cos_ref = np.cos(ref_h)

        # Precompute SLAM-lite shifted world pose ONCE per run (reused across left & right side cameras!)
        shifted_pose_by_run: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray | None]] = {}
        for rid, tr in trajectories.items():
            if rid not in runs_obs:
                continue
            t_arr = tr["t_s"]
            e_arr = tr["east_m"].astype(float).copy()
            n_arr = tr["north_m"].astype(float).copy()
            h_arr = tr["heading_rad"].astype(float)
            v_arr = tr["speed_mps"].astype(float)
            sh = slam_shifts.get(rid)
            s_full = precomputed_s_by_run.get(rid) if precomputed_s_by_run is not None else None
            if sh is not None and len(e_arr) > 0:
                if s_full is None:
                    step = max(1, len(e_arr) // 400)
                    idx_sub = np.arange(0, len(e_arr), step)
                    dx0 = e_arr[idx_sub, None] - ref_e[None, :]
                    dy0 = n_arr[idx_sub, None] - ref_n[None, :]
                    cos0 = np.sin(h_arr[idx_sub])[:, None] * sin_ref[None, :] + np.cos(h_arr[idx_sub])[:, None] * cos_ref[None, :]
                    sc0 = dx0 * dx0 + dy0 * dy0 + np.where(cos0 > 0.25, 0.0, 225.0)
                    s_sub = ref_s[np.argmin(sc0, axis=1)]
                    s_full = np.interp(np.arange(len(e_arr)), idx_sub, s_sub)
                e_arr += np.interp(s_full, sh["s_m"], sh["de_m"])
                n_arr += np.interp(s_full, sh["s_m"], sh["dn_m"])
            shifted_pose_by_run[rid] = (t_arr, e_arr, n_arr, h_arr, v_arr, s_full)

        for cam, by_run in side_dets_by_cam_run.items():
            smodel = side_models.get(cam)
            if smodel is None or not smodel.calibrated:
                continue
            side_sign = -1.0 if smodel.side == "left" else 1.0
            for rid, dets in by_run.items():
                pose = shifted_pose_by_run.get(rid)
                if pose is None or not dets:
                    continue
                t_arr, e_arr, n_arr, h_arr, v_arr, s_full = pose
                n_t = len(t_arr)
                if n_t == 0:
                    continue
                t_min, t_max = float(t_arr[0]), float(t_arr[-1])

                # Collect abeam calibrated side observations
                per_cone_cands: dict[str, list[tuple[float, dict[str, Any]]]] = {}
                for det in dets:
                    if det["vn"] < 0.54:
                        continue
                    t = float(det["t_s"])
                    if t < t_min or t > t_max:
                        continue
                    proj = smodel.project_to_body(det["un"], det["vn"])
                    if proj is None:
                        continue
                    x_b, y_b = proj
                    if not (-4.0 <= x_b <= 4.0 and 0.80 <= abs(y_b) <= 5.5):
                        continue
                    if y_b * side_sign <= 0.0:
                        continue
                    s_idx = int(np.searchsorted(t_arr, t))
                    if s_idx >= n_t:
                        s_idx = n_t - 1
                    elif s_idx > 0 and abs(t_arr[s_idx - 1] - t) < abs(t_arr[s_idx] - t):
                        s_idx -= 1
                    dt_s = float(t_arr[s_idx] - t)
                    h_at_t = float(np.interp(t, t_arr, h_arr))
                    dpsi = float(h_arr[s_idx] - h_at_t)
                    xb_s, yb_s = _shift_body_for_dt(x_b, y_b, float(v_arr[s_idx]), dt_s, dpsi)

                    # Match to nearest world cone on same pass
                    ce, cn, ch = float(e_arr[s_idx]), float(n_arr[s_idx]), float(h_arr[s_idx])
                    pe = ce + math.sin(ch) * xb_s + math.cos(ch) * yb_s
                    pn = cn + math.cos(ch) * xb_s - math.sin(ch) * yb_s
                    dists = np.hypot(cone_xy[:, 0] - pe, cone_xy[:, 1] - pn)
                    if s_full is not None:
                        dists = np.where(np.abs(cone_s - float(s_full[s_idx])) <= 35.0, dists, 999.0)
                    best_ci = int(np.argmin(dists))
                    if dists[best_ci] > 2.8:
                        continue
                    cid = cone_ids[best_ci]
                    sx, sy, ow = _side_obs_sigmas(xb_s, yb_s, smodel.median_err_m)
                    per_cone_cands.setdefault(cid, []).append(
                        (
                            abs(xb_s),
                            {
                                "cone_id": cid,
                                "sample_idx": s_idx,
                                "t_s": round(float(t_arr[s_idx]), 4),
                                "cam": cam,
                                "is_side_cam": True,
                                "x_b_m": round(float(xb_s), 4),
                                "y_b_m": round(float(yb_s), 4),
                                "sigma_x_m": sx,
                                "sigma_y_m": sy,
                                "weight": ow,
                            },
                        )
                    )

                # Keep up to 3 well-spaced abeam frames per (run, cone, cam)
                for cid, cand_list in per_cone_cands.items():
                    cand_list.sort(key=lambda pair: pair[0])
                    picked_t: list[float] = []
                    for _, ob in cand_list:
                        if any(abs(ob["t_s"] - pt) < 0.10 for pt in picked_t):
                            continue
                        key = (rid, cid, cam, int(ob["sample_idx"]))
                        if key in seen_keys:
                            continue
                        seen_keys.add(key)
                        runs_obs[rid].append(ob)
                        picked_t.append(ob["t_s"])
                        if len(picked_t) >= 3:
                            break

    for rid in runs_obs:
        runs_obs[rid].sort(key=lambda o: (o["sample_idx"], o["cone_id"], o["cam"]))

    # Store compact side-camera passage metadata so recompute_cone_outputs_from_poses works with zero video decode
    side_evidence: dict[str, list[dict[str, Any]]] = {}
    if clearances_by_run:
        for rid, clr in clearances_by_run.items():
            sv_list = clr.get("side_cam_verified") or []
            if sv_list:
                side_evidence[rid] = sv_list

    return {
        "version": 1,
        "runs": runs_obs,
        "side_evidence": side_evidence,
    }


def recompute_cone_map_from_poses(
    cone_map: dict[str, Any],
    cone_observations: dict[str, Any] | None,
    course_ref: dict[str, Any],
    trajectories: dict[str, dict[str, np.ndarray]],
    refined_cones: dict[str, Any] | list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Recompute cone_map coordinates, post-SLAM spread, roles, gates, and corridor from updated poses.

    Zero video decoding; deterministic and idempotent.
    """
    ref_s = np.asarray(course_ref["s_m"], dtype=float)
    ref_e = np.asarray(course_ref["east_m"], dtype=float)
    ref_n = np.asarray(course_ref["north_m"], dtype=float)
    ref_h = np.asarray(course_ref["heading_rad"], dtype=float)
    origin = course_ref.get("origin") or cone_map.get("origin") or {"lat": 0.0, "lon": 0.0}

    # Normalize refined_cones input (supports None, dict[id -> (x,y)|dict], or list[dict])
    refined_lookup: dict[str, tuple[float, float]] = {}
    if isinstance(refined_cones, dict):
        for cid, val in refined_cones.items():
            if isinstance(val, dict) and "x" in val and "y" in val:
                refined_lookup[str(cid)] = (float(val["x"]), float(val["y"]))
            elif isinstance(val, (list, tuple)) and len(val) >= 2:
                refined_lookup[str(cid)] = (float(val[0]), float(val[1]))
    elif isinstance(refined_cones, list):
        for item in refined_cones:
            if isinstance(item, dict) and "id" in item and "x" in item and "y" in item:
                refined_lookup[str(item["id"])] = (float(item["x"]), float(item["y"]))

    # Project all raw body-frame observations onto the new trajectories to get exact post-SLAM scatter & view metadata
    obs_by_cone: dict[str, dict[str, list[tuple[float, float, float, float, float]]]] = {}
    # cid -> rid -> list of (px, py, weight, heading_rad, y_b_m)
    if cone_observations and isinstance(cone_observations.get("runs"), dict):
        for rid, obs_list in cone_observations["runs"].items():
            tr = trajectories.get(rid)
            if tr is None or len(tr["t_s"]) == 0:
                continue
            e_arr = tr["east_m"]
            n_arr = tr["north_m"]
            h_arr = tr["heading_rad"]
            n_samp = len(e_arr)
            for ob in obs_list:
                idx = int(ob["sample_idx"])
                if not (0 <= idx < n_samp):
                    continue
                ce, cn, ch = float(e_arr[idx]), float(n_arr[idx]), float(h_arr[idx])
                xb, yb = float(ob["x_b_m"]), float(ob["y_b_m"])
                px = ce + math.sin(ch) * xb + math.cos(ch) * yb
                py = cn + math.cos(ch) * xb - math.sin(ch) * yb
                sx = max(0.08, float(ob.get("sigma_x_m", 0.4)))
                sy = max(0.08, float(ob.get("sigma_y_m", 0.25)))
                wt = float(ob.get("weight", 1.0)) / (sx * sy)
                obs_by_cone.setdefault(str(ob["cone_id"]), {}).setdefault(rid, []).append((px, py, wt, ch, yb))

    updated_cones: list[dict[str, Any]] = []
    for old_c in cone_map.get("cones", []):
        cid = str(old_c["id"])
        c = dict(old_c)
        by_run = obs_by_cone.get(cid, {})

        # Determine world (cx, cy)
        if cid in refined_lookup:
            cx, cy = refined_lookup[cid]
        elif by_run:
            # Cauchy-weighted geometric median across per-run medians on the updated trajectories
            run_pts = []
            run_wts = []
            for pts_list in by_run.values():
                arr = np.array([[p[0], p[1]] for p in pts_list], dtype=float)
                wts = np.array([p[2] for p in pts_list], dtype=float)
                run_pts.append(_weighted_median_2d(arr, wts))
                run_wts.append(float(np.sum(wts)))
            center = _weighted_median_2d(np.asarray(run_pts), np.asarray(run_wts))
            cx, cy = float(center[0]), float(center[1])
        else:
            cx, cy = float(old_c["x"]), float(old_c["y"])

        # Compute true post-SLAM multi-run scatter & observation heading/side
        obs_h = None
        view_side = -1.0 if float(old_c.get("d_m", 0.0)) < 0.0 else 1.0
        if by_run:
            per_run_centers = []
            all_h = []
            all_yb = []
            for pts_list in by_run.values():
                arr = np.array([[p[0], p[1]] for p in pts_list], dtype=float)
                wts = np.array([p[2] for p in pts_list], dtype=float)
                per_run_centers.append(_weighted_median_2d(arr, wts))
                all_h.extend(p[3] for p in pts_list)
                all_yb.extend(p[4] for p in pts_list)
            obs_h = _circular_mean(all_h)
            view_side = -1.0 if float(np.median(all_yb)) < 0.0 else 1.0
            if len(per_run_centers) >= 2:
                pts_r = np.asarray(per_run_centers, dtype=float)
                dists = np.linalg.norm(pts_r - np.array([cx, cy]), axis=1)
                c["spread_m"] = round(float(np.median(dists)), 3)

        s_m, d_m, ref_idx = _project_point_to_course(cx, cy, obs_h, ref_s, ref_e, ref_n, ref_h)
        c["x"] = cx
        c["y"] = cy
        c["s_m"] = s_m
        c["d_m"] = d_m
        c["ref_idx"] = ref_idx
        if obs_h is not None:
            c["obs_heading_rad"] = obs_h
        c["view_side"] = view_side
        updated_cones.append(c)

    # Non-penetration check against Cone-SLAM-locked trajectories (preserve all cone IDs cleanly)
    n_runs = len(trajectories)
    if trajectories and updated_cones:
        updated_cones = _enforce_non_penetration(
            updated_cones,
            trajectories=trajectories,
            slam_shifts={},
            ref_s=ref_s,
            ref_e=ref_e,
            ref_n=ref_n,
            ref_h=ref_h,
            n_runs=max(1, n_runs),
            allow_drop=False,
        )

    detected_gates, corridor = _classify_and_build_corridor(updated_cones, course_ref, trajectories)

    cones_out = []
    for c in updated_cones:
        cones_out.append(
            {
                "id": c["id"],
                "x": round(float(c["x"]), 3),
                "y": round(float(c["y"]), 3),
                "s_m": round(float(c["s_m"]), 2),
                "d_m": round(float(c["d_m"]), 3),
                "type": c["type"],
                "role": c["role"],
                "pointer_dir_rad": c.get("pointer_dir_rad"),
                "confidence": c["confidence"],
                "support_runs": int(c["support_runs"]),
                "sightings_count": int(c["sightings_count"]),
                "spread_m": round(float(c["spread_m"]), 3),
                "evidence": c["evidence"],
            }
        )

    calibration = json.loads(json.dumps(cone_map.get("calibration") or {}))
    qa = calibration.setdefault("qa", {})
    multi_spreads = [c["spread_m"] for c in cones_out if c["support_runs"] >= 2]
    qa["cones_total"] = len(cones_out)
    qa["cones_multi_run"] = len(multi_spreads)
    qa["multi_run_spread_median_m"] = round(float(np.median(multi_spreads)), 3) if multi_spreads else None
    qa["multi_run_spread_p90_m"] = round(float(np.percentile(multi_spreads, 90)), 3) if multi_spreads else None
    qa["cone_slam_locked"] = True

    return {
        "origin": origin,
        "calibration": calibration,
        "cones": cones_out,
        "corridor": corridor,
        "detected_gates": detected_gates,
    }
