"""Dual-layer Model 3 car-body clearance calculation (world OBB + GPS-free side-camera passage)."""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from .calibration import MODEL3_SPECS, SideGroundModel


HALF_LEN = float(MODEL3_SPECS["half_length_m"])       # 2.360 m
HALF_WID = float(MODEL3_SPECS["half_body_width_m"])   # 0.9245 m
CONE_RAD = float(MODEL3_SPECS["cone_base_half_m"])    # 0.175 m
FRONT_AXLE = HALF_LEN - MODEL3_SPECS["front_overhang_m"]


def _signed_gap(x, y):
    """Signed distance to a rounded plan-view vehicle envelope, in metres.

    A negative value flags a pass for video review. A cone's elastic base
    may pass under the sill, and the mirrors sit above the cone. This
    calculation alone cannot establish a contact or a penalty.
    """
    dx, dy = abs(x) - HALF_LEN, abs(y) - HALF_WID
    return (np.hypot(np.maximum(dx, 0.), np.maximum(dy, 0.))
            + np.minimum(np.maximum(dx, dy), 0.) - CONE_RAD)


def _obb_clearance(x_b: float, y_b: float) -> tuple[float, str, str]:
    side = "left" if y_b < 0.0 else "right"
    part = _body_part(x_b, side == "left")
    return max(0., float(_signed_gap(x_b, y_b))), side, part


def _body_part(x, left):
    if x > 1.2:
        return "FL" if left else "FR"
    if x < -1.2:
        return "RL" if left else "RR"
    return "left_side" if left else "right_side"


def _axle_time(traj, xy, closest):
    """Clock a pass by the front axle, independent of vehicle yaw and travel direction."""
    t = traj["t_s"]
    d = xy - np.column_stack([traj["east_m"], traj["north_m"]])
    h = traj["heading_rad"]
    along = d[:, 0]*np.sin(h) + d[:, 1]*np.cos(h) - FRONT_AXLE
    crossing = (along[:-1] >= 0) & (along[1:] < 0)
    # Never move a review to a different pass, or through a clip gap.
    crossing &= (np.diff(t) < .12) & (abs(t[:-1]-t[closest]) < 1.)
    if "is_gap_after" in traj:
        crossing &= traj["is_gap_after"][:-1] == 0
    possible = np.flatnonzero(crossing)
    if not len(possible):
        return None
    i = possible[np.argmin(np.abs(possible - closest))]
    ratio = along[i] / (along[i] - along[i+1])
    return round(float(t[i] + ratio*(t[i+1]-t[i])), 5)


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

    # Pre-extract cone coordinates & IDs
    cone_xy = np.array([[c["x"], c["y"]] for c in cones], dtype=float)
    cone_x = cone_xy[:, 0]
    cone_y = cone_xy[:, 1]
    cone_ids = [c["id"] for c in cones]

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
    best_sample = np.full(n_st, -1, dtype=int)
    best_cid: list[str | None] = [None] * n_st
    best_part: list[str | None] = [None] * n_st
    bin_touched = np.zeros(n_st, dtype=bool)

    valid_idx = np.flatnonzero(valid_bins)
    if len(valid_idx) > 0:
        bins_v = bin_idx[valid_idx]
        bin_touched[bins_v] = True
        e_v = e_traj[valid_idx]
        n_v = n_traj[valid_idx]
        # h_traj is the body axis. The velocity vector may point elsewhere.
        ch_v = h_traj[valid_idx]
        sin_v = np.sin(ch_v)
        cos_v = np.cos(ch_v)

        chunk = 256
        for c0 in range(0, len(valid_idx), chunk):
            c1 = min(len(valid_idx), c0 + chunk)
            ec = e_v[c0:c1]
            nc = n_v[c0:c1]
            dx = cone_x[None, :] - ec[:, None]
            dy = cone_y[None, :] - nc[:, None]
            near = (np.abs(dx) < 11.0) & (np.abs(dy) < 11.0)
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
            clr_arr = _signed_gap(xb_ok, yb_ok)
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
                    best_sample[b] = valid_idx[c0 + ok_rows[idx_p]]
                    best_part[b] = _body_part(xb_ok[idx_p], is_left)

    # Direct GPS-free side-camera passage verification
    side_verified: list[dict[str, Any]] = []
    if precomputed_side_verified is not None:
        for sv in precomputed_side_verified:
            k = int(sv.get("sample_idx",-1))
            if 0<=k<len(s_traj):
                side_verified.append(dict(sv,s_m=round(float(s_traj[k]),2)))
        side_verified.sort(key=lambda p: p["s_m"])
    elif side_models and side_detections_for_run:
        side_verified = _extract_side_cam_clearances(
            traj,s_traj,side_models,side_detections_for_run)

    # Compare the very same physical cone and exposure. The tightest
    # clearance on that side within a few metres is often a different
    # member of the row, particularly at the ends of a slalom.
    sites = dict(zip(cone_ids,cone_xy))
    for sv in side_verified:
        sv["t_s"] = round(float(traj["t_s"][sv["sample_idx"]]), 5)
        site = sites.get(sv["cone_id"])
        if site is None:
            continue
        k = sv["sample_idx"]
        dx,dy = site-[e_traj[k],n_traj[k]]
        sine,cosine = math.sin(h_traj[k]),math.cos(h_traj[k])
        clear,side,_ = _obb_clearance(dx*sine+dy*cosine,dx*cosine-dy*sine)
        sv["world_clearance_m"] = round(float(clear),3)
        sv["world_side"] = side

    # Populate final arrays (rounding cleanly, preserving None where no cone is within 10 m)
    for b in range(n_st):
        if not bin_touched[b]:
            continue
        if np.isfinite(best_l[b]):
            c_left[b] = round(max(0., float(best_l[b])), 3)
        if np.isfinite(best_r[b]):
            c_right[b] = round(max(0., float(best_r[b])), 3)
        if np.isfinite(best_min[b]):
            c_min[b] = round(max(0., float(best_min[b])), 3)
            nearest_id[b] = best_cid[b]
            nearest_part[b] = best_part[b]

    tightest = _find_tightest_passes(ref_s, best_l, best_r, best_min, nearest_id, nearest_part)
    for passage in tightest:
        j = best_sample[passage.pop("bin_idx")]
        passage["t_s"] = round(float(traj["t_s"][j]), 5)
        passage["front_axle_time_s"] = _axle_time(traj, sites[passage["cone_id"]], j)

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
    side_models: dict[str, SideGroundModel],
    side_detections_for_run: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Measure GPS-free lateral body clearance directly from side cameras as cones pass abeam."""
    # A temporal group alone merges successive cones in a wall. Keep a
    # different observation for every physical base and return passage.
    sightings = {}
    for camera,dets in side_detections_for_run.items():
        model = side_models.get(camera)
        if model is None or not model.calibrated:
            continue
        for det in dets:
            if "cone_id" not in det:
                continue
            x,y = det["body"]
            if abs(x)>3. or abs(y)>5.5:
                continue
            k = det["sample_idx"]
            clear,side,_ = _obb_clearance(x,y)
            cid = det["cone_id"]
            key = cid,side
            sightings.setdefault(key,[]).append((abs(x),dict(
                s_m=round(float(s_traj[k]),2),t_s=round(float(traj["t_s"][k]),4),
                sample_idx=k,side=side,clearance_m=round(clear,3),cone_id=cid,
                camera=camera,relpath=det["relpath"],pts_s=round(float(det["pts_s"]),4))))
    passes = []
    for observations in sightings.values():
        group = []
        for score,ob in sorted(observations,key=lambda pair:pair[1]["t_s"]):
            if group and ob["t_s"]-group[-1][1]["t_s"]>1.:
                passes.append(min(group,key=lambda pair:pair[0])[1])
                group = []
            group.append((score,ob))
        if group:
            passes.append(min(group,key=lambda pair:pair[0])[1])
    return sorted(passes,key=lambda ob:ob["s_m"])


def _find_tightest_passes(
    ref_s: np.ndarray,
    c_left: np.ndarray,
    c_right: np.ndarray,
    c_min: np.ndarray,
    nearest_id: list[str | None],
    nearest_part: list[str | None],
    max_items: int = 12,
) -> list[dict[str, Any]]:
    """Extract distinct tightest cone passes along the lap with hit-risk classification."""
    cands = []
    for i, val in enumerate(c_min):
        if not np.isfinite(val) or val >= 2.8:
            continue
        cid = nearest_id[i]
        side = "left" if c_left[i] <= c_right[i] else "right"
        cands.append((val, i, float(ref_s[i]), side, cid, nearest_part[i]))

    cands.sort(key=lambda t: t[0])
    chosen: list[dict[str, Any]] = []
    for val, _i, sv, side, cid, part in cands:
        # A physical marker may be passed again on the way back.
        if any(ch["cone_id"] == cid and abs(sv - ch["s_m"]) < 7.5 for ch in chosen):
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
                "bin_idx": _i,
                "clearance_m": round(max(0., float(val)), 3),
                "signed_envelope_m": round(float(val), 3),
                "side": side,
                "cone_id": cid,
                "nearest_part": part,
                "hit_risk": risk,
            }
        )
        if len(chosen) >= max_items:
            break

    chosen.sort(key=lambda x: x["s_m"])
    return chosen


def compute_world_vs_sidecam_agreement(clearances_by_run: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Compare world-frame OBB clearance against GPS-free side-camera passage clearance across runs."""
    errs: list[float] = []
    conflicts = 0
    for clr in clearances_by_run.values():
        for sv in clr.get("side_cam_verified") or []:
            if "world_clearance_m" in sv:
                conflicts += int(sv["world_side"] != sv["side"])
                errs.append(abs(sv["world_clearance_m"]-sv["clearance_m"]))
    return {
        "matched_pairs": len(errs),
        "side_conflicts": conflicts,
        "median_abs_err_m": round(float(np.median(errs)), 3) if errs else None,
        "p90_abs_err_m": round(float(np.percentile(errs, 90)), 3) if errs else None,
    }
