"""Theoretical Optimal ('purple sectors') composite lap, feasibility checks, and virtual _optimal run stitch."""
from __future__ import annotations

import math
from typing import Any

import numpy as np


def _round_series(arr: np.ndarray, digits: int = 3) -> list[float | None]:
    out: list[float | None] = []
    for v in arr:
        fv = float(v)
        out.append(round(fv, digits) if math.isfinite(fv) else None)
    return out


def compute_theoretical_optimal(
    runs_data: list[dict[str, Any]],
    segments: list[dict[str, Any]],
    course_ref: dict[str, Any],
    best_clean_run_id: str | None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Compute purple-sector Theoretical Optimal composite lap + virtual runs/_optimal.json payload."""
    by_id = {r["id"]: r for r in runs_data}
    best_run = by_id.get(best_clean_run_id) if best_clean_run_id else None

    # Allow clean partial runs to compete on segments they completely cover (e.g. BacktoSchool Run 1),
    # while excluding DNF, cone-penalty, and excluded runs.
    eligible = [r for r in runs_data if (not r["dnf"]) and (r["cone_penalties"] == 0) and (not r["excluded"])]
    if not eligible:
        eligible = runs_data

    best_run_by_segment: dict[str, str] = {}
    by_segment: list[dict[str, Any]] = []
    purple_runs_per_seg: list[dict[str, Any] | None] = []
    total_purple_s = 0.0
    all_covered = True

    for i, seg in enumerate(segments):
        # Prefer eligible complete, on-course segments with >= 90% telemetry coverage
        cands = [
            r for r in eligible
            if r["segments"][i]["complete"]
            and not r["segments"][i].get("off_course")
            and (r["segments"][i]["coverage_pct"] or 0.0) >= 90.0
            and (r["segments"][i]["split_s"] or 0.0) > 0.0
        ]
        if not cands:
            cands = [
                r for r in runs_data
                if r["segments"][i]["complete"]
                and not r["segments"][i].get("off_course")
                and (r["segments"][i]["split_s"] or 0.0) > 0.0
            ]
        if not cands:
            cands = [
                r for r in runs_data
                if r["segments"][i]["complete"] and (r["segments"][i]["split_s"] or 0.0) > 0.0
            ]
        if not cands:
            all_covered = False
            purple_runs_per_seg.append(None)
            seg["purple_run_id"] = None
            seg["purple_run_label"] = None
            seg["purple_time_s"] = None
            seg["best_run_time_s"] = None
            by_segment.append(
                {
                    "segment_id": seg["id"],
                    "segment_name": seg["name"],
                    "run_id": None,
                    "run_label": None,
                    "split_s": None,
                    "best_run_split_s": None,
                    "gain_vs_best_s": None,
                    "entry_mph": None,
                    "exit_mph": None,
                    "next_purple_entry_mph": None,
                    "boundary_speed_gap_mph": None,
                    "boundary_tradeoff_flag": False,
                    "boundary_note": None,
                }
            )
            continue

        winner = min(cands, key=lambda r: r["segments"][i]["split_s"])
        wm = winner["segments"][i]
        bm = best_run["segments"][i] if best_run is not None else None
        best_split = bm["split_s"] if (bm and bm["complete"]) else None
        gain_vs_best = round(best_split - wm["split_s"], 4) if best_split is not None else 0.0

        total_purple_s += wm["split_s"]
        best_run_by_segment[seg["id"]] = winner["id"]
        purple_runs_per_seg.append(winner)

        seg["purple_run_id"] = winner["id"]
        seg["purple_run_label"] = winner["label"]
        seg["purple_time_s"] = round(wm["split_s"], 4)
        seg["best_run_time_s"] = round(best_split, 4) if best_split is not None else None

        # Annotate delta_vs_purple_s on every run
        for r in runs_data:
            rm = r["segments"][i]
            if rm["complete"] and rm["split_s"] is not None:
                rm["delta_vs_purple_s"] = round(rm["split_s"] - wm["split_s"], 4)

        by_segment.append(
            {
                "segment_id": seg["id"],
                "segment_name": seg["name"],
                "run_id": winner["id"],
                "run_label": winner["label"],
                "split_s": round(wm["split_s"], 4),
                "best_run_split_s": round(best_split, 4) if best_split is not None else None,
                "gain_vs_best_s": gain_vs_best,
                "entry_mph": wm["entry_mph"],
                "exit_mph": wm["exit_mph"],
                "next_purple_entry_mph": None,
                "boundary_speed_gap_mph": None,
                "boundary_tradeoff_flag": False,
                "boundary_note": None,
            }
        )

    # Boundary-speed feasibility check between adjacent purple segments
    for i in range(len(by_segment) - 1):
        cur = by_segment[i]
        nxt = by_segment[i + 1]
        if cur["run_id"] and nxt["run_id"] and cur["exit_mph"] is not None and nxt["entry_mph"] is not None:
            gap = round(nxt["entry_mph"] - cur["exit_mph"], 1)
            cur["next_purple_entry_mph"] = nxt["entry_mph"]
            cur["boundary_speed_gap_mph"] = gap
            if cur["run_id"] != nxt["run_id"] and gap > 2.0:
                cur["boundary_tradeoff_flag"] = True
                cur["boundary_note"] = (
                    f"{nxt['run_label']} entered {nxt['segment_name']} +{gap:.1f} mph faster than "
                    f"{cur['run_label']} exited {cur['segment_name']} — check exit-priority tradeoff."
                )

    # Coupled pair optimal (corner + following segment) to catch entry-vs-exit compromise corners
    coupled_pairs: list[dict[str, Any]] = []
    for i in range(len(segments) - 1):
        s_cur, s_nxt = segments[i], segments[i + 1]
        if s_cur["type"] == "straight":
            continue
        pair_cands = [
            r for r in eligible
            if r["segments"][i]["complete"] and r["segments"][i + 1]["complete"]
        ]
        if not pair_cands:
            continue
        best_pair_r = min(pair_cands, key=lambda r: r["segments"][i]["split_s"] + r["segments"][i + 1]["split_s"])
        pair_time = best_pair_r["segments"][i]["split_s"] + best_pair_r["segments"][i + 1]["split_s"]
        p_sum = (
            (by_segment[i]["split_s"] + by_segment[i + 1]["split_s"])
            if (by_segment[i]["split_s"] is not None and by_segment[i + 1]["split_s"] is not None)
            else None
        )
        coupled_pairs.append(
            {
                "segment_ids": [s_cur["id"], s_nxt["id"]],
                "label": f"{s_cur['name']} -> {s_nxt['name']}",
                "best_single_run_id": best_pair_r["id"],
                "best_single_run_label": best_pair_r["label"],
                "best_pair_time_s": round(pair_time, 4),
                "purple_pair_sum_s": round(p_sum, 4) if p_sum is not None else None,
                "tradeoff_gap_s": round(pair_time - p_sum, 4) if p_sum is not None else None,
            }
        )

    best_clean_time = best_run["telemetry_time_s"] if best_run is not None else None
    purple_time = round(total_purple_s, 4) if (all_covered and total_purple_s > 0.0) else best_clean_time
    potential_gain = (
        round(max(0.0, best_clean_time - purple_time), 4)
        if (best_clean_time is not None and purple_time is not None)
        else 0.0
    )

    opt_summary = {
        "id": "_optimal",
        "time_s": purple_time,
        "purple_time_s": purple_time,
        "best_clean_run_id": best_clean_run_id,
        "best_clean_time_s": best_clean_time,
        "potential_gain_s": potential_gain,
        "best_run_by_segment": best_run_by_segment,
        "by_segment": by_segment,
        "coupled_pairs": coupled_pairs,
    }

    # Build virtual runs/_optimal.json stitched along the 1 m course grid
    if not segments or not any(r is not None for r in purple_runs_per_seg):
        return opt_summary, None

    s_grid = np.asarray(course_ref["s_m"], dtype=np.float64)
    m = len(s_grid)
    float_keys = (
        "x", "y", "heading_deg", "speed_mps", "speed_mph", "lat_g", "lon_g", "combined_g",
        "throttle_pct", "brake", "steer_deg", "curvature_1pm", "radius_m",
        "understeer_deg", "line_offset_m", "path_extra_m",
        "clearance_left_m", "clearance_right_m", "clearance_min_m",
    )
    stitched: dict[str, np.ndarray] = {k: np.full(m, np.nan, dtype=np.float64) for k in float_keys}
    stitched_t = np.full(m, np.nan, dtype=np.float64)
    stitched_state: list[str | None] = [None] * m
    stitched_cone: list[str | None] = [None] * m
    stitched_part: list[str | None] = [None] * m
    stitched_gap = [False] * m
    stitched_source_run: list[str | None] = [None] * m
    opt_segments: list[dict[str, Any]] = []

    t_cursor = 0.0
    for i, (seg, src_r) in enumerate(zip(segments, purple_runs_per_seg)):
        if src_r is None:
            continue
        p = src_r["_proj"]
        clr = src_r["_clr"]
        i0 = int(np.clip(np.searchsorted(s_grid, seg["start_m"]), 0, m - 1))
        i1 = int(np.clip(np.searchsorted(s_grid, seg["end_m"]), 0, m - 1))
        sl = slice(i0, i1 + 1)

        t_seg = p["t"][sl]
        ok = np.isfinite(t_seg)
        if np.any(ok):
            t_base = float(t_seg[int(np.flatnonzero(ok)[0])])
            t_local = t_seg - t_base
            stitched_t[sl] = np.where(ok, t_cursor + t_local, np.nan)
            t_cursor += float(src_r["segments"][i]["split_s"] or 0.0)

        for k in float_keys:
            src_arr = clr[k] if k.startswith("clearance_") else p[k]
            stitched[k][sl] = src_arr[sl]

        for j in range(i0, i1 + 1):
            stitched_state[j] = p["brake_state"][j]
            stitched_cone[j] = clr["nearest_cone_id"][j]
            stitched_part[j] = clr["nearest_part"][j]
            stitched_gap[j] = bool(p["is_gap"][j])
            stitched_source_run[j] = src_r["id"]

        seg_copy = dict(src_r["segments"][i])
        seg_copy["source_run_id"] = src_r["id"]
        seg_copy["source_run_label"] = src_r["label"]
        seg_copy["delta_vs_purple_s"] = 0.0
        opt_segments.append(seg_copy)

    # Compute cum_delta_best_s for _optimal vs best clean run (negative = optimal is ahead of best!)
    cum_delta = np.full(m, np.nan, dtype=np.float64)
    if best_run is not None:
        bt = best_run["_proj"]["t_rel"]
        both = np.isfinite(stitched_t) & np.isfinite(bt)
        if np.any(both):
            first = int(np.flatnonzero(both)[0])
            off = float(stitched_t[first] - bt[first])
            cum_delta[both] = (stitched_t[both] - bt[both]) - off

    # Synthesize G-G stats from stitched optimal dist_series
    valid_opt = np.isfinite(stitched["lat_g"]) & np.isfinite(stitched["lon_g"])
    lat_o = stitched["lat_g"][valid_opt]
    lon_o = stitched["lon_g"][valid_opt]
    comb_o = np.hypot(lat_o, lon_o) if len(lat_o) else np.array([0.0])
    # Reuse best run's envelope if available or compute directly
    angles = np.arctan2(lon_o, lat_o) if len(lat_o) else np.array([])
    bins = np.linspace(-math.pi, math.pi, 37)
    env_xy = []
    if len(lat_o):
        for k in range(36):
            in_b = (angles >= bins[k]) & (angles < bins[k + 1])
            cnt = int(np.sum(in_b))
            if cnt == 0:
                continue
            th = 0.5 * (bins[k] + bins[k + 1])
            rv = float(np.percentile(comb_o[in_b], 95.0)) if cnt >= 2 else float(np.max(comb_o[in_b]))
            if rv > 0.05:
                env_xy.append([round(rv * math.cos(th), 3), round(rv * math.sin(th), 3)])

    peak_mph_o = float(np.nanmax(stitched["speed_mph"])) if np.any(np.isfinite(stitched["speed_mph"])) else 0.0
    avg_mph_o = float(np.nanmean(stitched["speed_mph"])) if np.any(np.isfinite(stitched["speed_mph"])) else 0.0

    opt_run_doc: dict[str, Any] = {
        "id": "_optimal",
        "run_id": "_optimal",
        "label": "Theoretical Optimal (Purple Sectors)",
        "is_optimal": True,
        "is_partial": False,
        "covered_s_range": [float(s_grid[0]), float(s_grid[-1])] if m else [0.0, 0.0],
        "summary": {
            "telemetry_time_s": purple_time,
            "best_clean_time_s": best_clean_time,
            "potential_gain_s": potential_gain,
            "peak_mph": round(peak_mph_o, 1),
            "avg_mph": round(avg_mph_o, 1),
            "peak_lat_g": round(float(np.max(np.abs(lat_o))), 3) if len(lat_o) else 0.0,
            "peak_brake_g": round(float(max(0.0, -np.min(lon_o))), 3) if len(lon_o) else 0.0,
            "peak_combined_g": round(float(np.max(comb_o)), 3) if len(comb_o) else 0.0,
            "best_run_by_segment": best_run_by_segment,
        },
        "distance_grid_m": [round(float(x), 2) for x in s_grid],
        "dist_series": {
            "t": _round_series(stitched_t, 4),
            "cum_delta_best_s": _round_series(cum_delta, 4),
            "x": _round_series(stitched["x"], 3),
            "y": _round_series(stitched["y"], 3),
            "heading_deg": _round_series(stitched["heading_deg"], 2),
            "speed_mps": _round_series(stitched["speed_mps"], 3),
            "speed_mph": _round_series(stitched["speed_mph"], 2),
            "lat_g": _round_series(stitched["lat_g"], 3),
            "lon_g": _round_series(stitched["lon_g"], 3),
            "combined_g": _round_series(stitched["combined_g"], 3),
            "throttle_pct": _round_series(stitched["throttle_pct"], 1),
            "brake": _round_series(stitched["brake"], 1),
            "brake_state": stitched_state,
            "steer_deg": _round_series(stitched["steer_deg"], 1),
            "curvature_1pm": _round_series(stitched["curvature_1pm"], 5),
            "radius_m": _round_series(stitched["radius_m"], 1),
            "understeer_deg": _round_series(stitched["understeer_deg"], 1),
            "line_offset_m": _round_series(stitched["line_offset_m"], 3),
            "path_extra_m": _round_series(stitched["path_extra_m"], 3),
            "clearance_left_m": _round_series(stitched["clearance_left_m"], 3),
            "clearance_right_m": _round_series(stitched["clearance_right_m"], 3),
            "clearance_min_m": _round_series(stitched["clearance_min_m"], 3),
            "nearest_cone_id": stitched_cone,
            "nearest_part": stitched_part,
            "is_gap": stitched_gap,
            "source_run_id": stitched_source_run,
        },
        "time_series": None,
        "cameras": {"primary_camera": None, "clips": []},
        "segments": opt_segments,
        "braking_zones": [],
        "gg_stats": {
            "peak_combined_g": round(float(np.max(comb_o)), 3) if len(comb_o) else 0.0,
            "p95_combined_g": round(float(np.percentile(comb_o, 95.0)), 3) if len(comb_o) else 0.0,
            "peak_lat_left_g": round(float(max(0.0, -np.min(lat_o))), 3) if len(lat_o) else 0.0,
            "peak_lat_right_g": round(float(max(0.0, np.max(lat_o))), 3) if len(lat_o) else 0.0,
            "peak_brake_g": round(float(max(0.0, -np.min(lon_o))), 3) if len(lon_o) else 0.0,
            "peak_accel_g": round(float(max(0.0, np.max(lon_o))), 3) if len(lon_o) else 0.0,
            "sustained_g": round(float(np.percentile(comb_o, 90.0)), 3) if len(comb_o) else 0.0,
            "traction_util_pct": best_run["gg_stats"]["traction_util_pct"] if best_run else 0.0,
            "trail_brake_pct": best_run["gg_stats"]["trail_brake_pct"] if best_run else 0.0,
            "quadrants_pct": best_run["gg_stats"]["quadrants_pct"] if best_run else {},
            "envelope_xy": env_xy,
        },
        "tightest_passes": [],
        "coaching": [],
    }
    return opt_summary, opt_run_doc
