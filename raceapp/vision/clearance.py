"""Dual-layer Model 3 car-body clearance calculation (world OBB + GPS-free side-camera passage)."""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from .calibration import MODEL3_SPECS, SideGroundModel


HALF_LEN = float(MODEL3_SPECS["half_length_m"])       # 2.360 m
HALF_WID = float(MODEL3_SPECS["half_body_width_m"])   # 0.9245 m
CONE_RAD = float(MODEL3_SPECS["cone_base_half_m"])    # 0.175 m
MIRROR_X0, MIRROR_X1 = MODEL3_SPECS["mirror_x_range_m"]


def _obb_clearance(x_b: float, y_b: float) -> tuple[float, str, str]:
    """Exact signed clearance (m) from cone center (x_b, y_b) to Model 3 body rectangle minus cone radius.

    Returns (clearance_m, side, nearest_part).
    """
    side = "left" if y_b < 0.0 else "right"
    dx = abs(x_b) - HALF_LEN
    dy = abs(y_b) - HALF_WID
    if dx <= 0.0 and dy <= 0.0:
        raw_dist = 0.0
    else:
        raw_dist = math.hypot(max(dx, 0.0), max(dy, 0.0))
    clearance = max(0.0, raw_dist - CONE_RAD)

    if x_b > 1.2:
        part = "FL" if side == "left" else "FR"
    elif x_b < -1.2:
        part = "RL" if side == "left" else "RR"
    elif MIRROR_X0 <= x_b <= MIRROR_X1:
        part = "left_mirror" if side == "left" else "right_mirror"
    else:
        part = "left_side" if side == "left" else "right_side"
    return clearance, side, part


def _map_traj_to_station(
    traj: dict[str, np.ndarray],
    ref_s: np.ndarray,
    ref_e: np.ndarray,
    ref_n: np.ndarray,
    ref_h: np.ndarray,
) -> np.ndarray:
    """Direction-aware projection of each trajectory sample onto course_reference station s_m."""
    e = traj["east_m"].astype(np.float32)
    n = traj["north_m"].astype(np.float32)
    h = traj["heading_rad"]
    re32 = ref_e.astype(np.float32)
    rn32 = ref_n.astype(np.float32)
    sin_ref = np.sin(ref_h).astype(np.float32)
    cos_ref = np.cos(ref_h).astype(np.float32)
    sin_h = np.sin(h).astype(np.float32)
    cos_h = np.cos(h).astype(np.float32)
    out = np.empty(len(e), dtype=float)
    # Vectorized in small chunks so memory stays tiny
    chunk = 256
    for i0 in range(0, len(e), chunk):
        i1 = min(len(e), i0 + chunk)
        dx = e[i0:i1, None] - re32[None, :]
        dy = n[i0:i1, None] - rn32[None, :]
        d2 = dx * dx + dy * dy
        cos_a = sin_h[i0:i1, None] * sin_ref[None, :] + cos_h[i0:i1, None] * cos_ref[None, :]
        score = d2 + np.where(cos_a > np.float32(0.25), np.float32(0.0), np.float32(225.0))
        idx = np.argmin(score, axis=1)
        along = (e[i0:i1] - re32[idx]) * sin_ref[idx] + (n[i0:i1] - rn32[idx]) * cos_ref[idx]
        out[i0:i1] = np.clip(ref_s[idx] + along, ref_s[0], ref_s[-1])
    return out


def compute_run_clearance(
    run_id: str,
    traj: dict[str, np.ndarray],
    course_ref: dict[str, Any],
    cones: list[dict[str, Any]],
    slam_shift: dict[str, np.ndarray] | None = None,
    side_models: dict[str, SideGroundModel] | None = None,
    side_detections_for_run: dict[str, list[dict[str, Any]]] | None = None,
    covered_s_range: tuple[float, float] | None = None,
    precomputed_side_verified: list[dict[str, Any]] | None = None,
    s_traj: np.ndarray | None = None,
) -> dict[str, Any]:
    """Compute continuous Model 3 world-frame clearance + GPS-free side-camera passage verifications."""
    ref_s = np.asarray(course_ref["s_m"], dtype=float)
    ref_e = np.asarray(course_ref["east_m"], dtype=float)
    ref_n = np.asarray(course_ref["north_m"], dtype=float)
    ref_h = np.asarray(course_ref["heading_rad"], dtype=float)
    n_st = len(ref_s)

    c_left: list[float | None] = [None] * n_st
    c_right: list[float | None] = [None] * n_st
    c_min: list[float | None] = [None] * n_st
    nearest_id: list[str | None] = [None] * n_st
    nearest_part: list[str | None] = [None] * n_st

    if len(traj["t_s"]) == 0 or not cones:
        return {
            "run_id": run_id,
            "s_m": [round(float(v), 2) for v in ref_s],
            "clearance_left_m": c_left,
            "clearance_right_m": c_right,
            "clearance_min_m": c_min,
            "nearest_cone_id": nearest_id,
            "nearest_part": nearest_part,
            "side_cam_verified": [],
            "tightest_passes": [],
        }

    if s_traj is None:
        s_traj = _map_traj_to_station(traj, ref_s, ref_e, ref_n, ref_h)
    e_traj = traj["east_m"].astype(float).copy()
    n_traj = traj["north_m"].astype(float).copy()
    h_traj = traj["heading_rad"].astype(float)
    lat_g = traj.get("lat_g", np.zeros_like(e_traj)).astype(float)

    # Apply the same smooth SLAM-lite cone-alignment shift used to build the cone map
    if slam_shift is not None:
        e_traj += np.interp(s_traj, slam_shift["s_m"], slam_shift["de_m"])
        n_traj += np.interp(s_traj, slam_shift["s_m"], slam_shift["dn_m"])

    # Pre-extract cone coordinates & IDs
    cone_xy = np.array([[c["x"], c["y"]] for c in cones], dtype=float)
    cone_x = cone_xy[:, 0]
    cone_y = cone_xy[:, 1]
    cone_ids = [c["id"] for c in cones]
    cone_s = np.array([c["s_m"] for c in cones], dtype=float)

    # Evaluate clearance at every native sample, then take the tightest instant within each 1 m station bin
    s0_cov = float(covered_s_range[0]) if covered_s_range is not None else float(s_traj.min())
    s1_cov = float(covered_s_range[1]) if covered_s_range is not None else float(s_traj.max())
    step = float(course_ref.get("station_step_m", 1.0))

    # Map native samples to nearest station index
    bin_idx = np.rint((s_traj - ref_s[0]) / max(step, 1e-6)).astype(int)
    valid_bins = (bin_idx >= 0) & (bin_idx < n_st) & (s_traj >= s0_cov - 1.0) & (s_traj <= s1_cov + 1.0)

    # Accumulate tightest left/right clearance per station bin across all ~36 Hz instants
    best_l = np.full(n_st, np.inf, dtype=float)
    best_r = np.full(n_st, np.inf, dtype=float)
    best_min = np.full(n_st, np.inf, dtype=float)
    best_cid: list[str | None] = [None] * n_st
    best_part: list[str | None] = [None] * n_st
    bin_touched = np.zeros(n_st, dtype=bool)

    valid_idx = np.flatnonzero(valid_bins)
    if len(valid_idx) > 0:
        bins_v = bin_idx[valid_idx]
        bin_touched[bins_v] = True
        e_v = e_traj[valid_idx]
        n_v = n_traj[valid_idx]
        s_v = s_traj[valid_idx]
        # Small physical body slip-angle estimate (~2 deg per g outward) for rear-quarter accuracy
        ch_v = h_traj[valid_idx] + np.clip(-0.032 * lat_g[valid_idx], -0.10, 0.10)
        sin_v = np.sin(ch_v)
        cos_v = np.cos(ch_v)

        chunk = 256
        for c0 in range(0, len(valid_idx), chunk):
            c1 = min(len(valid_idx), c0 + chunk)
            ec = e_v[c0:c1]
            nc = n_v[c0:c1]
            sc = s_v[c0:c1]
            dx = cone_x[None, :] - ec[:, None]
            dy = cone_y[None, :] - nc[:, None]
            near = (np.abs(dx) < 11.0) & (np.abs(dy) < 11.0) & (np.abs(cone_s[None, :] - sc[:, None]) <= 35.0)
            rows, cols = np.nonzero(near)
            if len(rows) == 0:
                continue
            dx_p = dx[rows, cols]
            dy_p = dy[rows, cols]
            sh_p = sin_v[c0 + rows]
            ch_p = cos_v[c0 + rows]
            xb = dx_p * sh_p + dy_p * ch_p
            yb = dx_p * ch_p - dy_p * sh_p
            ok = (xb >= -2.85) & (xb <= 2.85) & (np.abs(yb) <= 10.0)
            if not np.any(ok):
                continue
            ok_rows = rows[ok]
            ok_cols = cols[ok]
            xb_ok = xb[ok]
            yb_ok = yb[ok]
            adx = np.abs(xb_ok) - HALF_LEN
            ady = np.abs(yb_ok) - HALF_WID
            raw_d = np.where((adx <= 0.0) & (ady <= 0.0), 0.0, np.hypot(np.maximum(adx, 0.0), np.maximum(ady, 0.0)))
            clr_arr = np.maximum(0.0, raw_d - CONE_RAD)
            b_arr = bins_v[c0 + ok_rows]

            for idx_p in range(len(clr_arr)):
                b = int(b_arr[idx_p])
                clr = float(clr_arr[idx_p])
                y_val = float(yb_ok[idx_p])
                is_left = y_val < 0.0
                if is_left:
                    if clr < best_l[b]:
                        best_l[b] = clr
                else:
                    if clr < best_r[b]:
                        best_r[b] = clr
                if clr < best_min[b]:
                    best_min[b] = clr
                    best_cid[b] = cone_ids[int(ok_cols[idx_p])]
                    x_val = float(xb_ok[idx_p])
                    if x_val > 1.2:
                        best_part[b] = "FL" if is_left else "FR"
                    elif x_val < -1.2:
                        best_part[b] = "RL" if is_left else "RR"
                    elif MIRROR_X0 <= x_val <= MIRROR_X1:
                        best_part[b] = "left_mirror" if is_left else "right_mirror"
                    else:
                        best_part[b] = "left_side" if is_left else "right_side"

    # Direct GPS-free side-camera passage verification
    side_verified: list[dict[str, Any]] = []
    if precomputed_side_verified is not None:
        t_arr = traj["t_s"]
        cone_by_id = {c["id"]: c for c in cones}
        for sv in precomputed_side_verified:
            item = dict(sv)
            t_sv = item.get("t_s")
            if t_sv is not None and len(t_arr) > 0:
                item["s_m"] = round(float(np.interp(float(t_sv), t_arr, s_traj)), 2)
            elif item.get("cone_id") in cone_by_id:
                item["s_m"] = round(float(cone_by_id[item["cone_id"]]["s_m"]), 2)
            item.pop("t_s", None)
            side_verified.append(item)
        side_verified.sort(key=lambda p: p["s_m"])
    elif side_models and side_detections_for_run:
        side_verified = _extract_side_cam_clearances(
            traj=traj,
            s_traj=s_traj,
            e_traj=e_traj,
            n_traj=n_traj,
            h_traj=h_traj,
            cones=cones,
            cone_xy=cone_xy,
            cone_s=cone_s,
            side_models=side_models,
            side_detections_for_run=side_detections_for_run,
        )

    # Populate final arrays (rounding cleanly, preserving None where no cone is within 10 m)
    for b in range(n_st):
        if not bin_touched[b]:
            continue
        if np.isfinite(best_l[b]):
            c_left[b] = round(float(best_l[b]), 3)
        if np.isfinite(best_r[b]):
            c_right[b] = round(float(best_r[b]), 3)
        if np.isfinite(best_min[b]):
            c_min[b] = round(float(best_min[b]), 3)
            nearest_id[b] = best_cid[b]
            nearest_part[b] = best_part[b]

    # Identify top tightest passes (local minima separated by >= 8 m or distinct cone_id)
    tightest = _find_tightest_passes(ref_s, c_left, c_right, c_min, nearest_id, nearest_part)

    return {
        "run_id": run_id,
        "s_m": [round(float(v), 2) for v in ref_s],
        "clearance_left_m": c_left,
        "clearance_right_m": c_right,
        "clearance_min_m": c_min,
        "nearest_cone_id": nearest_id,
        "nearest_part": nearest_part,
        "side_cam_verified": side_verified,
        "tightest_passes": tightest,
    }


def _extract_side_cam_clearances(
    traj: dict[str, np.ndarray],
    s_traj: np.ndarray,
    e_traj: np.ndarray,
    n_traj: np.ndarray,
    h_traj: np.ndarray,
    cones: list[dict[str, Any]],
    cone_xy: np.ndarray,
    cone_s: np.ndarray,
    side_models: dict[str, SideGroundModel],
    side_detections_for_run: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Measure GPS-free lateral body clearance directly from side cameras as cones pass abeam."""
    t_arr = traj["t_s"]
    raw_passes: list[dict[str, Any]] = []

    for camera, dets in side_detections_for_run.items():
        smodel = side_models.get(camera)
        if smodel is None or not dets:
            continue
        # Only trust calibrated side homographies for verified clearances
        if not smodel.calibrated:
            continue
        side = smodel.side

        # Collect abeam sightings in body frame (vectorized pose interpolation)
        t_min, t_max = float(t_arr[0]), float(t_arr[-1])
        cand_rows: list[tuple[dict[str, Any], float, float, float]] = []
        for det in dets:
            t = det["t_s"]
            if t < t_min or t > t_max:
                continue
            proj = smodel.project_to_body(det["un"], det["vn"])
            if proj is None:
                continue
            x_b, y_b = proj
            # Must be right alongside the car body
            if not (-3.0 <= x_b <= 3.0 and abs(y_b) <= 5.5):
                continue
            clr, _, _ = _obb_clearance(x_b, y_b)
            if clr < -0.35 or clr > 4.5:
                continue
            cand_rows.append((det, x_b, y_b, clr))

        if not cand_rows:
            continue

        t_c = np.array([r[0]["t_s"] for r in cand_rows], dtype=float)
        sv_c = np.interp(t_c, t_arr, s_traj)
        ce_c = np.interp(t_c, t_arr, e_traj)
        cn_c = np.interp(t_c, t_arr, n_traj)
        ch_c = np.interp(t_c, t_arr, h_traj)
        sin_c = np.sin(ch_c)
        cos_c = np.cos(ch_c)

        abeam: list[dict[str, Any]] = []
        for idx_r, (det, x_b, y_b, clr) in enumerate(cand_rows):
            sh = float(sin_c[idx_r])
            chv = float(cos_c[idx_r])
            pw_e = float(ce_c[idx_r]) + sh * x_b + chv * y_b
            pw_n = float(cn_c[idx_r]) + chv * x_b - sh * y_b
            abeam.append(
                {
                    "t_s": float(t_c[idx_r]),
                    "s_m": float(sv_c[idx_r]),
                    "x_b": x_b,
                    "y_b": y_b,
                    "clearance_m": clr,
                    "pw": (pw_e, pw_n),
                    "camera": camera,
                    "side": side,
                    "relpath": det["relpath"],
                    "pts_s": det["pts_s"],
                }
            )
        # Group temporally adjacent abeam sightings of the same passing cone
        abeam.sort(key=lambda a: a["t_s"])
        groups: list[list[dict[str, Any]]] = []
        for a in abeam:
            if groups and (a["t_s"] - groups[-1][-1]["t_s"] <= 0.45) and abs(a["y_b"] - groups[-1][-1]["y_b"]) <= 1.2:
                groups[-1].append(a)
            else:
                groups.append([a])

        for grp in groups:
            # Pick the instant closest to longitudinal center of car (most abeam)
            best = min(grp, key=lambda g: abs(g["x_b"]))
            # Match to nearest world cone within 4.0 m
            pe, pn = best["pw"]
            dists = np.hypot(cone_xy[:, 0] - pe, cone_xy[:, 1] - pn)
            best_ci = int(np.argmin(dists))
            matched_cid = cones[best_ci]["id"] if dists[best_ci] <= 4.0 else None
            raw_passes.append(
                {
                    "s_m": round(float(best["s_m"]), 2),
                    "t_s": round(float(best["t_s"]), 4),
                    "side": side,
                    "clearance_m": round(float(best["clearance_m"]), 3),
                    "cone_id": matched_cid,
                    "camera": camera,
                    "relpath": best["relpath"],
                    "pts_s": round(float(best["pts_s"]), 4),
                    "_abs_xb": abs(best["x_b"]),
                }
            )

    # Deduplicate by (cone_id, side) when both pillar and repeater saw the same cone;
    # for unmatched detections keep only close passes (<= 2.5 m) deduplicated per 8 m station bin.
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    unmatched_bins: dict[tuple[str, int], dict[str, Any]] = {}
    for p in raw_passes:
        cid = p["cone_id"]
        if cid is None:
            if p["clearance_m"] <= 2.5:
                ukey = (p["side"], int(p["s_m"] // 8.0))
                if ukey not in unmatched_bins or p["clearance_m"] < unmatched_bins[ukey]["clearance_m"]:
                    unmatched_bins[ukey] = p
        else:
            key = (cid, p["side"])
            if key not in by_key or p["_abs_xb"] < by_key[key]["_abs_xb"]:
                by_key[key] = p

    merged = list(by_key.values()) + list(unmatched_bins.values())
    merged.sort(key=lambda p: p["s_m"])
    for p in merged:
        p.pop("_abs_xb", None)
    return merged


def _find_tightest_passes(
    ref_s: np.ndarray,
    c_left: list[float | None],
    c_right: list[float | None],
    c_min: list[float | None],
    nearest_id: list[str | None],
    nearest_part: list[str | None],
    max_items: int = 12,
) -> list[dict[str, Any]]:
    """Extract distinct tightest cone passes along the lap with hit-risk classification."""
    cands = []
    for i, val in enumerate(c_min):
        if val is None or val >= 2.8:
            continue
        cid = nearest_id[i]
        side = "left" if (c_left[i] is not None and (c_right[i] is None or c_left[i] <= c_right[i])) else "right"
        cands.append((val, i, float(ref_s[i]), side, cid, nearest_part[i]))

    cands.sort(key=lambda t: t[0])
    chosen: list[dict[str, Any]] = []
    seen_cones: set[str] = set()
    for val, _i, sv, side, cid, part in cands:
        if cid is not None and cid in seen_cones:
            continue
        if any(abs(sv - ch["s_m"]) < 7.5 for ch in chosen):
            continue
        if val < 0.25:
            risk = "high"
        elif val < 0.55:
            risk = "medium"
        else:
            risk = "low"
        chosen.append(
            {
                "s_m": round(sv, 2),
                "clearance_m": round(float(val), 3),
                "side": side,
                "cone_id": cid,
                "nearest_part": part,
                "hit_risk": risk,
            }
        )
        if cid is not None:
            seen_cones.add(cid)
        if len(chosen) >= max_items:
            break

    chosen.sort(key=lambda x: x["s_m"])
    return chosen


def compute_world_vs_sidecam_agreement(clearances_by_run: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Compare world-frame OBB clearance against GPS-free side-camera passage clearance across runs."""
    errs: list[float] = []
    for clr in clearances_by_run.values():
        s_arr = np.asarray(clr.get("s_m") or [], dtype=float)
        if len(s_arr) == 0:
            continue
        cl_l = clr.get("clearance_left_m") or []
        cl_r = clr.get("clearance_right_m") or []
        for sv in clr.get("side_cam_verified") or []:
            if sv.get("cone_id") is None:
                continue
            sv_s = float(sv["s_m"])
            sv_c = float(sv["clearance_m"])
            arr = cl_l if sv.get("side") == "left" else cl_r
            idx0 = int(np.argmin(np.abs(s_arr - sv_s)))
            # Take tightest matching-side world clearance within +/- 3 m window of passage station
            lo = max(0, idx0 - 3)
            hi = min(len(arr), idx0 + 4)
            vals = [float(v) for v in arr[lo:hi] if v is not None]
            if vals:
                world_c = min(vals)
                errs.append(abs(world_c - sv_c))
    return {
        "matched_pairs": len(errs),
        "median_abs_err_m": round(float(np.median(errs)), 3) if errs else None,
        "p90_abs_err_m": round(float(np.percentile(errs, 90)), 3) if errs else None,
    }
