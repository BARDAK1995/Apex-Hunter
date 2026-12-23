"""Multi-view cone triangulation, pass association, and corridor mapping."""
from __future__ import annotations

import json
import math
from typing import Any

import numpy as np

from .association import associate
from .calibration import MODEL3_SPECS, FrontGroundModel, SideGroundModel, front_tracks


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


def _front_obs_sigmas(distance):
    """Range variance grows quadratically, image bearing variance linearly."""
    return .09+.003*distance**2, .036+.0045*distance


def _fit_track(tr):
    """Triangulate a static base in local odometry with anisotropic ray errors.

    A shared image row error mostly moves a far cone *along* the viewing ray.
    Its transverse evidence is still valuable even at the far end of a slalom.
    """
    pts = np.array([[o["ox"],o["oy"]] for o in tr])
    distances = np.array([o["range_m"] for o in tr])
    angles = np.array([o["heading_rad"]+o["ray_rad"] for o in tr])
    axis = np.column_stack([np.sin(angles),np.cos(angles)])
    normal = np.column_stack([axis[:,1],-axis[:,0]])
    sx,sy = _front_obs_sigmas(distances)
    center = pts[np.argmin(distances)]
    for _ in range(4):
        r = pts-center
        u = np.sum(r*axis,axis=1)/sx
        v = np.sum(r*normal,axis=1)/sy
        residual = np.hypot(u,v)
        robust = 1./(1.+(residual/2.)**2)
        wx = robust/sx**2
        wy = robust/sy**2
        matrix = (axis.T*wx)@axis + (normal.T*wy)@normal
        rhs = axis.T@(wx*sx*u)+normal.T@(wy*sy*v)
        center = center+np.linalg.solve(matrix,rhs)
    good = residual<=3.25
    if good.sum()<max(2,.60*len(tr)):
        return
    keep = [o for o,m in zip(tr,good) if m]
    if min(o["range_m"] for o in keep)>24.:
        return
    anchor = min(keep,key=lambda o:o["range_m"])
    world = center+[anchor["wx"]-anchor["ox"],anchor["wy"]-anchor["oy"]]
    return keep,world,np.linalg.norm(pts[good]-center,axis=1),robust[good]/sx[good]


def _side_obs_sigmas(x_b: float, y_b: float) -> tuple[float, float, float]:
    """Empirical errors for short-range, calibrated Tesla side-camera bases.

    Same-base repeatability over 2-7 exposures on alternate CrazyTaxiway
    runs was 10-15 cm longitudinal and 3-10 cm transverse. Allow extra
    transverse uncertainty near the body for common lens/attitude error.
    """
    x, y = abs(x_b), abs(y_b)
    sx = .10 + .009*y + .003*x*x
    sy = max(.055, .028 + .013*y + .0015*x)
    # Beyond the close abeam calibration set, range sensitivity to
    # camera tilt grows with distance squared.
    extra = max(0.,x*x + y*y - 6.5**2)
    sx += .006*extra
    sy += .009*extra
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
    summaries: list[dict[str, Any]] = []
    for tr in front_tracks(samples,model):
        min_range = min(o["range_m"] for o in tr)
        if len(tr) < 2:
            continue
        if len(tr) == 2 and min_range > 16.5:
            continue

        result = _fit_track(tr)
        if result is None:
            continue
        tr,center_w,od_dists,weights = result
        min_range = min(o["range_m"] for o in tr)
        drift_m = float(np.median(od_dists))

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

        obs_points = []
        for o in tr:
            xb,yb = _shift_body_for_dt(o["x_b"],o["y_b"],o["speed_mps"],o["dt_to_sample"],o["dpsi_to_sample"])
            sx,sy = _front_obs_sigmas(o["range_m"])
            obs_points.append(
                {
                    "sample_idx": int(o["sample_idx"]),
                    "t_s": round(float(o["sample_t_s"]), 4),
                    "cam": "front",
                    "is_side_cam": False,
                    "x_b_m": round(float(xb), 4),
                    "y_b_m": round(float(yb), 4),
                    "sigma_x_m": round(sx,4),
                    "sigma_y_m": round(sy,4),
                    "ray_rad": round(float(o["ray_rad"]-o["dpsi_to_sample"]),6),
                    "weight": round(min(1.,6./len(tr)),4),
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


def _project_point_to_course(
    x: float,
    y: float,
    obs_heading_rad: float | None,
    ref_s: np.ndarray,
    ref_e: np.ndarray,
    ref_n: np.ndarray,
    ref_h: np.ndarray,
    station_hint: float | None = None,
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
    if station_hint is not None:
        score = score + np.maximum(abs(ref_s-station_hint)-28.,0.)**2
    idx = int(np.argmin(score))
    h = float(ref_h[idx])
    # Signed lateral offset: +right, -left
    r_e, r_n = math.cos(h), -math.sin(h)
    f_e, f_n = math.sin(h), math.cos(h)
    d_m = float((x - ref_e[idx]) * r_e + (y - ref_n[idx]) * r_n)
    along = float((x - ref_e[idx]) * f_e + (y - ref_n[idx]) * f_n)
    s_m = float(np.clip(ref_s[idx] + along, ref_s[0], ref_s[-1]))
    return s_m, d_m, idx



def _approaches(x, y, votes, ref_s, ref_e, ref_n, ref_h):
    """Group sightings at the registered cone, not at the camera's station.

    A distant front view and a close repeater view can have quite different
    initial station hints. Keep the hints to separate actual return visits.
    """
    by_station = []
    for v in votes:
        s, _, _ = _project_point_to_course(
            x, y, v["heading_rad"], ref_s, ref_e, ref_n, ref_h, v["station"])
        by_station.append((s, v))
    passes = []
    for s, v in sorted(by_station, key=lambda pair: pair[0]):
        if not passes or s - passes[-1][0] > 30.0:
            passes.append((s, []))
        passes[-1][1].append(v)
    return [_approach(x, y, group, ref_s, ref_e, ref_n, ref_h) for _, group in passes]


def _approach(x,y,group,ref_s,ref_e,ref_n,ref_h):
    heading = _circular_mean([v["heading_rad"] for v in group])
    station = float(np.median([v["station"] for v in group]))
    s,d,_ = _project_point_to_course(x,y,heading,ref_s,ref_e,ref_n,ref_h,station)
    return dict(s_m=round(s,2),d_m=round(d,3),heading_rad=round(heading,5),
                support_runs=len({v["run_id"] for v in group}))


def fuse_and_map_course(
    origin: dict[str, float],
    course_ref: dict[str, Any],
    run_tracks: dict[str, list[dict[str, Any]]],
    run_covered_s: dict[str, tuple[float, float]],
    calibration_payload: dict[str, Any],
    trajectories: dict[str, dict[str, np.ndarray]] | None = None,
    beams=None,
    review=None,
    side_detections=None,
    side_models=None,
) -> tuple[Any, ...]:
    """Associate multi-run tracks, close observed return passes, and build a corridor.

    Returns the provisional map, aligned body poses and source tracks by marker.
    """
    ref_s = np.asarray(course_ref["s_m"], dtype=float)
    ref_e = np.asarray(course_ref["east_m"], dtype=float)
    ref_n = np.asarray(course_ref["north_m"], dtype=float)
    ref_h = np.asarray(course_ref["heading_rad"], dtype=float)

    def _local_run_coverage(s_val: float) -> int:
        cnt = 0
        for rid, (s0, s1) in run_covered_s.items():
            if run_tracks.get(rid) and (s0 - 8.0 <= s_val <= s1 + 8.0):
                cnt += 1
        return max(1, cnt)

    flat_tracks = [tr for trs in run_tracks.values() for tr in trs]
    if not flat_tracks:
        empty = {
            "origin": origin,
            "calibration": calibration_payload,
            "cones": [],
            "corridor": {"s_m": ref_s.tolist(), "d_left_m": [None] * len(ref_s), "d_right_m": [None] * len(ref_s), "left_xy": [], "right_xy": []},
            "detected_gates": {"start": None, "finish": None},
        }
        return empty,trajectories,{}

    # Associate by approach before joining shared out-and-back landmarks.
    # Approximate distance along the run disambiguates nearby end points.
    hints = {}
    for rid,tr in (trajectories or {}).items():
        t = tr["t_s"]
        low,high = run_covered_s.get(rid,(ref_s[0],ref_s[-1]))
        if len(t):
            dist = np.r_[0.,np.cumsum(np.hypot(np.diff(tr["east_m"]),np.diff(tr["north_m"])))]
            hints[rid] = low+(high-low)*dist/max(.01,dist[-1])
    stations = []
    for tr in flat_tracks:
        hint = None
        if tr["run_id"] in hints:
            ob = min(tr["obs_points"],key=lambda o:o["x_b_m"])
            hint = hints[tr["run_id"]][ob["sample_idx"]]+ob["x_b_m"]
        stations.append(_project_point_to_course(tr["x"],tr["y"],tr["heading_rad"],
                         ref_s,ref_e,ref_n,ref_h,hint)[0])
    from .beams import registration_anchors
    anchors = registration_anchors(beams,trajectories,ref_s) if beams else {}
    clusters,slam_shifts,loop_matches = associate(flat_tracks,stations,ref_s,anchors)

    from .rows import survey, recover_rows, assign_side
    samples = [p for p in survey(side_detections, trajectories, hints, slam_shifts) if p.close]
    clusters,rows = recover_rows(clusters,samples)
    if review:
        from .landmarks import combine_review
        clusters = combine_review(clusters, review, hints, slam_shifts, calibration_payload.setdefault("qa", {}))

    def _landmarks(clusters):
        prelim: list[dict[str, Any]] = []
        for votes in clusters:
            support = len({v["run_id"] for v in votes})
            pts = np.array([[v["x"], v["y"]] for v in votes], dtype=float)
            wts = np.array([v["weight"] for v in votes], dtype=float)
            center = _weighted_median_2d(pts, wts)
            cx, cy = float(center[0]), float(center[1])
            dists_c = np.linalg.norm(pts - center, axis=1)
            spread_m = float(np.median(dists_c)) if len(pts) >= 2 else float(votes[0]["drift_m"])
            if "registered_xy" in votes[0]:
                cx,cy = map(float,votes[0]["registered_xy"])
            spread_p90 = float(np.percentile(dists_c, 90)) if len(pts) >= 2 else float(votes[0]["drift_m"])
            approaches = _approaches(cx, cy, votes, ref_s, ref_e, ref_n, ref_h)
            primary = approaches[0]
            s_m, d_m = primary["s_m"],primary["d_m"]
            h_obs = primary["heading_rad"]
            ref_idx = int(np.argmin(abs(ref_s-s_m)))
            if min(abs(p["d_m"]) for p in approaches)>18.:
                continue
            cov = max(_local_run_coverage(p["s_m"]) for p in approaches)
            # Sparse or distant fragments must agree across more runs.
            near = [v for v in votes if v["min_range_m"]<13. and v["n"]>=3]
            fraction = .27 if len(near)>=2 else .40
            if support<min(cov,max(2,math.ceil(fraction*cov))):
                continue
            ptr_votes = [v for v in votes if v["has_pointer"] and v["pointer_dir_rad"] is not None]
            # A two-contact measurement resolves the actual ground direction.
            # Front left/right classifications only approximate it from yaw.
            measured = [v for v in ptr_votes if "pointer_uv" in v["evidence"]]
            direction_votes = votes
            if len({v["run_id"] for v in measured}) >= 2:
                ptr_votes = measured
                direction_votes = [v for v in votes if v["camera"] == "back"]
            dirs = [v["pointer_dir_rad"] for v in ptr_votes]
            has_ptr = len(dirs)>=.55*len(direction_votes) and abs(np.mean(np.exp(1j*np.array(dirs))))>.72
            pointer_dir = _circular_mean(dirs, [v["weight"] for v in ptr_votes]) if has_ptr else None
            pair_votes = sum(1 for v in votes if v["is_gate_pair"])
            ctype = "pointer" if has_ptr else "gate_pair" if pair_votes>=.6*len(votes) else "upright"

            support_frac = support/float(cov)
            sightings_count = int(sum(v["n"] for v in votes))
            spread_factor = max(0.25, 1.0 - spread_m / 2.5)
            conf = float(np.clip(0.25 + 0.55 * min(1.0, support_frac) + 0.20 * min(1.0, sightings_count / 12.0), 0.1, 1.0) * spread_factor)

            best_vote = max(votes, key=lambda v: (bool(v["evidence"].get("label")), v["camera"] == "front", v["weight"]))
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
                    "support_runs": support,
                    "approaches": approaches,
                    "sightings_count": sightings_count,
                    "spread_m": round(spread_m, 3),
                    "spread_p90_m": round(spread_p90, 3),
                    "evidence": best_vote["evidence"],
                    "votes_count": len(votes),
                    "_votes": votes,
                    **{k:votes[0][k] for k in ("row","ordinal") if k in votes[0]},
                }
            )

        merged_cones = prelim

        # Sort along course station s_m and assign stable IDs
        merged_cones.sort(key=lambda c: (c["s_m"], c["d_m"]))
        cone_votes_by_id: dict[str, list[dict[str, Any]]] = {}
        for idx, c in enumerate(merged_cones, 1):
            cid = f"C{idx:03d}"
            c["id"] = cid
            cone_votes_by_id[cid] = c.get("_votes", [])
        return merged_cones,cone_votes_by_id

    merged_cones,cone_votes_by_id = _landmarks(clusters)
    assign_side(samples,merged_cones,cone_votes_by_id)
    reconciliation = {}
    registered = dict(trajectories or {})
    if len(hints) >= 2 and merged_cones and (review or (samples and side_models)):
        # A pass through the static markers puts the cameras in a common
        # frame accurate enough to identify near duplicates and holes.
        # Retain identities only. SLAM starts afresh from raw measurements.
        from raceapp.telemetry.cone_slam import register_for_association
        from .rows import reconcile, assign_registered, low_sightings
        seeds = build_cone_observations_payload(
            {"cones":merged_cones},cone_votes_by_id,trajectories,
            side_models,side_detections)
        registered,xy = register_for_association(
            trajectories,seeds["runs"],list(cone_votes_by_id),beams)
        samples = survey(side_detections,registered,hints,{})
        if len(hints) >= 3 and samples:
            low = low_sightings(side_detections, registered)
            clusters, reconciliation = reconcile(merged_cones, xy, samples, low)
        else:
            # Even two passes need a common pose for the rear height test.
            # They cannot supply a third vote to change identities.
            clusters = []
            for c, position in zip(merged_cones, xy):
                group = c["_votes"]
                group[0]["registered_xy"] = position
                clusters.append(group)
        merged_cones, cone_votes_by_id = _landmarks(clusters)
        assign_registered(samples, merged_cones)
        if len(hints) >= 3 and samples:
            from .pointers import recover_pointers
            recover_pointers(merged_cones, low, samples)
    else:
        for rid,shift in slam_shifts.items():
            if rid in hints:
                z = trajectories[rid]
                de,dn = [np.interp(hints[rid],shift["s_m"],shift[key]) for key in ("de_m","dn_m")]
                registered[rid] = dict(z,east_m=z["east_m"]+de,north_m=z["north_m"]+dn)
    detected_gates, corridor = _classify_and_build_corridor(merged_cones, course_ref, registered)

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
                "approaches": c["approaches"],
                **{k:c[k] for k in ("row","ordinal","pointers") if k in c},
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
    qa["loop_matches"] = loop_matches
    qa["paired_rows"] = rows
    qa["reconciliation"] = reconciliation
    qa["shared_markers"] = sum(len(c["approaches"])>1 for c in cones_out)
    qa["pointer_cones"] = sum(1 for c in cones_out if c["pointer_dir_rad"] is not None)
    qa["gate_pair_cones"] = sum(1 for c in cones_out if c["type"] == "gate_pair")

    cone_map = {
        "origin": origin,
        "calibration": calibration_payload,
        "cones": cones_out,
        "corridor": corridor,
        "detected_gates": detected_gates,
    }
    return cone_map,registered,cone_votes_by_id


def _opening_edges(candidates, center):
    """The inside upright of a touching double defines the driving opening.

    Keep both physical bases in the map. Only exclude an outer candidate
    from gate selection when there is an upright inward within a base
    diagonal and their separation runs across, not along, the lane.
    """
    diagonal = 2 * math.sqrt(2) * MODEL3_SPECS["cone_base_half_m"]
    result = []
    for base in candidates:
        for other in candidates:
            if abs(other["d_m"] - center) >= abs(base["d_m"] - center):
                continue
            distance = math.hypot(other["x"] - base["x"], other["y"] - base["y"])
            if distance <= diagonal and abs(other["d_m"] - base["d_m"]) > distance / math.sqrt(2):
                break
        else:
            result.append(base)
    return result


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
        left_cands = _opening_edges(left_cands, d_ctr)
        right_cands = _opening_edges(right_cands, d_ctr)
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

    approaches = [p for c in cones for p in c.get("approaches",[c])]
    left_cones = [(c["s_m"], c["d_m"]) for c in approaches if -12.5 <= c["d_m"] <= -0.75]
    right_cones = [(c["s_m"], c["d_m"]) for c in approaches if 0.75 <= c["d_m"] <= 12.5]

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


def build_cone_observations_payload(
    cone_map: dict[str, Any],
    cone_votes_by_id: dict[str, list[dict[str, Any]]],
    trajectories: dict[str, dict[str, np.ndarray]],
    side_models: dict[str, SideGroundModel] | None = None,
    side_dets_by_cam_run: dict[str, dict[str, list[dict[str, Any]]]] | None = None,
) -> dict[str, Any]:
    """Build cone_observations.json from front tracks, reviewed bases and calibrated sides."""
    cones = cone_map.get("cones", [])
    runs_obs: dict[str, list[dict[str, Any]]] = {rid: [] for rid in sorted(trajectories.keys())}
    seen_keys: set[tuple[str, str, str, int]] = set()

    # Harvest matched inlier front-camera sightings from each retained cone's contributing tracks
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
                        "ray_rad": float(ob.get("ray_rad",0.)),
                        "x_b_m": float(ob["x_b_m"]),
                        "y_b_m": float(ob["y_b_m"]),
                        "sigma_x_m": float(ob["sigma_x_m"]),
                        "sigma_y_m": float(ob["sigma_y_m"]),
                        "weight": float(ob["weight"]),
                    }
                )

    # Use the same unique assignments for the fit and the clearance check.
    # Take at most three spaced frames of a base per passage and camera.
    for cam,by_run in (side_dets_by_cam_run or {}).items():
        model = (side_models or {}).get(cam)
        if model is None or not model.calibrated:
            continue
        for rid,records in by_run.items():
            tr = trajectories[rid]
            candidates = {}
            for det in records:
                if "cone_id" not in det:
                    continue
                x,y = det["body"]
                k = det["sample_idx"]
                cid = det["cone_id"]
                sx,sy,weight = _side_obs_sigmas(x,y)
                candidates.setdefault(cid,[]).append(dict(
                    cone_id=cid,sample_idx=k,t_s=round(float(tr["t_s"][k]),4),
                    cam=cam,is_side_cam=True,x_b_m=round(x,4),y_b_m=round(y,4),
                    sigma_x_m=sx,sigma_y_m=sy,weight=weight))
            for cid,views in candidates.items():
                used = []
                for view in sorted(views,key=lambda v:abs(v["x_b_m"])):
                    nearby = [abs(view["t_s"]-t) for t in used if abs(view["t_s"]-t)<1.5]
                    if len(nearby)>=3 or any(dt<.10 for dt in nearby):
                        continue
                    used.append(view["t_s"])
                    runs_obs[rid].append(view)

    for rid in runs_obs:
        runs_obs[rid].sort(key=lambda o: (o["sample_idx"], o["cone_id"], o["cam"]))

    return {"version": 1, "runs": runs_obs, "side_evidence": {}}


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

        approaches = []
        for p in c.get("approaches") or [dict(heading_rad=obs_h,s_m=c["s_m"],support_runs=c["support_runs"])]:
            h = p.get("heading_rad")
            s,d,idx = _project_point_to_course(cx,cy,h,ref_s,ref_e,ref_n,ref_h,p["s_m"])
            approaches.append(dict(p,s_m=round(s,2),d_m=round(d,3)))
        c["approaches"] = approaches
        s_m,d_m = approaches[0]["s_m"],approaches[0]["d_m"]
        obs_h = approaches[0]["heading_rad"]
        ref_idx = int(np.argmin(abs(ref_s-s_m)))
        c["x"] = cx
        c["y"] = cy
        c["s_m"] = s_m
        c["d_m"] = d_m
        c["ref_idx"] = ref_idx
        if obs_h is not None:
            c["obs_heading_rad"] = obs_h
        c["view_side"] = view_side
        updated_cones.append(c)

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
                "approaches": c["approaches"],
                **{k:c[k] for k in ("row","ordinal","pointers") if k in c},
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
    from .slalom import evaluate
    evaluate(cones_out,qa.get("slaloms",[]))
    qa["cone_slam_locked"] = True

    return {
        "origin": origin,
        "calibration": calibration,
        "cones": cones_out,
        "corridor": corridor,
        "detected_gates": detected_gates,
    }
