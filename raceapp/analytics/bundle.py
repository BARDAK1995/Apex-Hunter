"""Orchestrator for raceapp.analytics: merges telemetry + vision + configs and emits unified JSON bundles."""
from __future__ import annotations

import json
import math
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np

from .coach import build_heat_playbook, generate_coaching
from .metrics import (
    attach_clearance,
    compute_event_grip_envelope,
    compute_gg_stats,
    compute_segment_metrics,
    compute_session_trends,
    enrich_cross_run_comparisons,
    measure_run_braking_zones,
)
from .optimal import compute_theoretical_optimal
from .segmentation import segment_course
from .signals import (
    MPH_PER_MPS,
    compute_understeer_proxy,
    fit_ackermann_gain,
    prepare_run_signals,
    project_run_to_course,
)


def _sanitize_json(obj: Any) -> Any:
    """Recursively convert numpy types and replace any non-finite floats with None."""
    if obj is None or isinstance(obj, (bool, str, int)):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.floating):
        fv = float(obj)
        return fv if math.isfinite(fv) else None
    if isinstance(obj, np.ndarray):
        return [_sanitize_json(v) for v in obj.tolist()]
    if isinstance(obj, dict):
        return {str(k): _sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_json(v) for v in obj]
    return obj


def _write_json_atomic(path: Path, payload: Any) -> None:
    """Atomically write JSON with allow_nan=False, inheriting destination folder ACLs on Windows."""
    path.parent.mkdir(parents=True, exist_ok=True)
    clean = _sanitize_json(payload)
    encoded = json.dumps(clean, allow_nan=False, separators=(",", ":")).encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(encoded)
        tmp_path.replace(path)
    finally:
        tmp_path.unlink(missing_ok=True)


def _read_json_optional(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return None


def _round_list(arr: np.ndarray, digits: int = 3) -> list[float | None]:
    out: list[float | None] = []
    for v in arr:
        fv = float(v)
        out.append(round(fv, digits) if math.isfinite(fv) else None)
    return out


def _hms_to_seconds(hms: str | None) -> float | None:
    if not hms or not isinstance(hms, str):
        return None
    parts = hms.strip().split(":")
    if len(parts) != 3:
        return None
    try:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    except ValueError:
        return None


def _iso_to_hms_seconds(iso_str: str | None) -> float | None:
    if not iso_str or not isinstance(iso_str, str):
        return None
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        return dt.hour * 3600 + dt.minute * 60 + dt.second + dt.microsecond / 1e6
    except ValueError:
        # Fallback: extract HH:MM:SS substring
        if "T" in iso_str:
            return _hms_to_seconds(iso_str.split("T", 1)[1][:8])
        return _hms_to_seconds(iso_str[:8])


def _parse_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        fv = float(val)
        return fv if math.isfinite(fv) else None
    except (TypeError, ValueError):
        return None


def _match_reported_and_overrides(
    event_dir: Path,
    manifest_runs: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Merge optional configs/reported-results.json + user configs/run_overrides.json per run_id."""
    reported_doc = _read_json_optional(event_dir / "configs" / "reported-results.json") or {}
    overrides_doc = _read_json_optional(event_dir / "configs" / "run_overrides.json") or {}
    reported_rows = reported_doc.get("runs") or []
    overrides_by_id = overrides_doc.get("runs") or {}

    # Associate reported-results rows uniquely to manifest runs
    matched_row: dict[str, dict[str, Any]] = {}
    used_rows: set[int] = set()

    # Pass 1: exact (start_file, start_seq) match if present
    for rm in manifest_runs:
        rid = rm["run_id"]
        clips = rm.get("clips") or []
        clip_names = {Path(c.get("relpath", "")).name for c in clips}
        for idx, row in enumerate(reported_rows):
            if idx in used_rows:
                continue
            sf = row.get("start_file")
            if sf and sf in clip_names:
                matched_row[rid] = row
                used_rows.add(idx)
                break

    # Pass 2: unique launch/finish wall-clock match within ±30 s
    candidates: list[tuple[float, str, int]] = []
    for rm in manifest_runs:
        rid = rm["run_id"]
        if rid in matched_row:
            continue
        start_sec = _iso_to_hms_seconds(rm.get("start_wall_iso")) or _hms_to_seconds(rm.get("clock_str"))
        if start_sec is None:
            continue
        dur = float(rm.get("elapsed_s") or 0.0)
        end_sec = start_sec + dur
        is_partial_start = rm.get("status") == "partial_start"
        for idx, row in enumerate(reported_rows):
            if idx in used_rows:
                continue
            l_sec = _hms_to_seconds(row.get("launch"))
            f_sec = _hms_to_seconds(row.get("finish_proxy"))
            if l_sec is not None and not is_partial_start:
                diff = abs(start_sec - l_sec)
                if diff <= 30.0:
                    candidates.append((diff, rid, idx))
            elif l_sec is None and f_sec is not None and is_partial_start:
                diff = abs(end_sec - f_sec)
                if diff <= 40.0:
                    candidates.append((diff, rid, idx))
            elif l_sec is None and f_sec is not None:
                diff = abs(end_sec - f_sec)
                if diff <= 25.0:
                    candidates.append((diff, rid, idx))

    candidates.sort(key=lambda x: x[0])
    for _, rid, idx in candidates:
        if rid not in matched_row and idx not in used_rows:
            matched_row[rid] = reported_rows[idx]
            used_rows.add(idx)

    merged: dict[str, dict[str, Any]] = {}
    for pos, rm in enumerate(manifest_runs, 1):
        rid = rm["run_id"]
        rep = matched_row.get(rid) or {}
        ovr = overrides_by_id.get(rid) or {}

        run_number = ovr.get("run_number", rep.get("run"))
        if run_number is None and not reported_rows:
            run_number = rm.get("run_number")
        is_part_flag = rm.get("activity_type") == "partial" or str(rm.get("status", "")).startswith("partial")
        if rep.get("run") is not None and not ovr.get("label"):
            default_label = f"Run {rep['run']}" + (" (partial)" if is_part_flag else "")
        elif reported_rows and not rep and not ovr.get("label"):
            default_label = f"Unmatched Pass {pos}" + (" (partial)" if is_part_flag else "")
        else:
            default_label = rm.get("label") or (f"Run {run_number}" if run_number is not None else f"Pass {pos}")
        label = ovr.get("label") or default_label

        official_time = _parse_float(ovr.get("official_time_s"))
        if official_time is None and "official_time_s" not in ovr:
            official_time = _parse_float(rep.get("reported_seconds"))

        cone_penalties = int(ovr.get("cone_penalties", rep.get("cone_penalties", 0)) or 0)
        dnf = bool(ovr.get("dnf", rep.get("dnf", False)))
        excluded = bool(ovr.get("excluded", False))
        notes = str(ovr.get("notes", rep.get("notes", "")) or "")

        merged[rid] = {
            "label": str(label),
            "run_number": int(run_number) if run_number is not None else None,
            "official_time_s": official_time,
            "cone_penalties": max(0, cone_penalties),
            "dnf": dnf,
            "excluded": excluded,
            "notes": notes,
        }
    return merged


def _extract_event_date(telemetry_index: dict[str, Any], manifest_runs: list[dict[str, Any]]) -> str:
    for r in manifest_runs:
        iso = r.get("start_wall_iso") or ""
        if len(iso) >= 10 and iso[4] == "-":
            return iso[:10]
    for c in telemetry_index.get("clips") or []:
        st = c.get("stamp") or ""
        if len(st) >= 10 and st[4] == "-":
            return st[:10]
    return datetime.now().strftime("%Y-%m-%d")


def _build_empty_bundle(
    event_dir: Path,
    telemetry_index: dict[str, Any] | None,
    course_ref: dict[str, Any] | None,
    cone_map: dict[str, Any] | None,
) -> dict[str, Any]:
    ti = telemetry_index or {}
    origin = ti.get("origin") or (course_ref or {}).get("origin") or {"lat": 0.0, "lon": 0.0}
    return {
        "schema_version": "2.0",
        "generated_iso": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "event_id": event_dir.name,
        "name": ti.get("event_name") or event_dir.name,
        "date": _extract_event_date(ti, []),
        "origin_latlon": [float(origin.get("lat", 0.0)), float(origin.get("lon", 0.0))],
        "origin": {"lat": float(origin.get("lat", 0.0)), "lon": float(origin.get("lon", 0.0))},
        "primary_camera": ti.get("primary_camera", "front"),
        "camera_sync": ti.get("camera_sync") or {},
        "calibration": (cone_map or {}).get("calibration"),
        "cone_slam_qa": None,
        "issues": ti.get("issues") or [],
        "course": {
            "reference_run_id": None,
            "length_m": 0.0,
            "station_step_m": 1.0,
            "s_m": [],
            "centerline_xy": [],
            "heading_deg": [],
            "curvature_1pm": [],
            "envelope_left_xy": [],
            "envelope_right_xy": [],
            "start_gate": None,
            "finish_gate": None,
        },
        "corridor": (cone_map or {}).get("corridor"),
        "cones": (cone_map or {}).get("cones") or [],
        "segments": [],
        "braking_zones": [],
        "runs": [],
        "other_activities": [],
        "best_clean_run_id": None,
        "theoretical_optimal": None,
        "event_grip_envelope": None,
        "session_trends": None,
        "coaching_summary": [],
        "heat_playbook": [],
    }


def _format_gate(gate: dict[str, Any] | None) -> dict[str, Any] | None:
    if not gate:
        return None
    h_rad = float(gate.get("heading_rad", 0.0))
    out = dict(gate)
    out["east_m"] = round(float(gate.get("east_m", 0.0)), 3)
    out["north_m"] = round(float(gate.get("north_m", 0.0)), 3)
    out["heading_rad"] = round(h_rad, 5)
    out["heading_deg"] = round(math.degrees(h_rad) % 360.0, 2)
    if gate.get("s_m") is not None:
        out["s_m"] = round(float(gate["s_m"]), 2)
    return out


def run_analytics_stage(
    event_dir: str | Path,
    progress_cb: Callable[[float, str], None] | None = None,
) -> dict[str, Any]:
    """Run the complete racing analytics & coaching stage and emit event_bundle.json + runs/*.json."""
    t0 = time.perf_counter()
    ev_path = Path(event_dir).resolve()
    out_dir = ev_path / "processed" / "raceapp"
    runs_out_dir = out_dir / "runs"
    runs_out_dir.mkdir(parents=True, exist_ok=True)

    def emit(pct: float, msg: str) -> None:
        if progress_cb is not None:
            try:
                progress_cb(pct, msg)
            except Exception:
                pass

    emit(5.0, "Loading fused telemetry, course reference & optional cone map…")
    telemetry_index = _read_json_optional(out_dir / "telemetry_index.json") or {}
    course_ref = _read_json_optional(out_dir / "course_reference.json")
    runs_manifest = _read_json_optional(out_dir / "runs_manifest.json") or {"runs": []}
    cone_map = _read_json_optional(out_dir / "cone_map.json")
    cone_slam_report = _read_json_optional(out_dir / "cone_slam_report.json")
    cone_slam_qa = runs_manifest.get("cone_slam_qa")
    if cone_slam_qa is None and isinstance(cone_slam_report, dict):
        cone_slam_qa = cone_slam_report.get("qa") or cone_slam_report

    all_manifest_runs = runs_manifest.get("runs") or []
    race_manifest_runs = [r for r in all_manifest_runs if r.get("activity_type") != "warmup_slalom"]
    warmup_manifest_runs = [r for r in all_manifest_runs if r.get("activity_type") == "warmup_slalom"]

    if not race_manifest_runs or not course_ref or not course_ref.get("s_m"):
        empty = _build_empty_bundle(ev_path, telemetry_index, course_ref, cone_map)
        _write_json_atomic(out_dir / "event_bundle.json", empty)
        emit(100.0, "Analytics finished (no matched course runs).")
        return {
            "runs": 0,
            "segments": 0,
            "braking_zones": 0,
            "coaching_items": 0,
            "elapsed_s": round(time.perf_counter() - t0, 3),
        }

    # 1. Load & condition native trajectories
    emit(15.0, f"Conditioning {len(race_manifest_runs)} run trajectories…")
    meta_merged = _match_reported_and_overrides(ev_path, race_manifest_runs)
    prepared: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for rm in race_manifest_runs:
        rid = rm["run_id"]
        npz_path = out_dir / "trajectories" / f"{rid}.npz"
        if not npz_path.is_file():
            continue
        with np.load(npz_path, allow_pickle=False) as zf:
            traj = {k: zf[k] for k in zf.files}
        sig = prepare_run_signals(traj, rm)
        prepared.append((rm, sig))

    if not prepared:
        empty = _build_empty_bundle(ev_path, telemetry_index, course_ref, cone_map)
        _write_json_atomic(out_dir / "event_bundle.json", empty)
        emit(100.0, "Analytics finished (no trajectory arrays found).")
        return {"runs": 0, "segments": 0, "braking_zones": 0, "coaching_items": 0, "elapsed_s": round(time.perf_counter() - t0, 3)}

    # 2. Event-wide Ackermann steering calibration + grip envelope + understeer proxy
    emit(28.0, "Calibrating event grip envelope & Ackermann steering balance…")
    sigs_only = [sig for _, sig in prepared]
    ackermann = fit_ackermann_gain(sigs_only)
    grip_envelope = compute_event_grip_envelope(sigs_only, ackermann)
    g_cap = float(grip_envelope["p98_combined_g"])
    k_ack = float(ackermann["ackermann_gain_deg_per_1pm"])
    for sig in sigs_only:
        compute_understeer_proxy(sig, k_ack)

    # 3. Project every run onto the 1.0 m course centerline + attach cone clearance
    emit(40.0, "Projecting runs onto 1.0 m course centerline & aligning clearances…")
    projected_list: list[dict[str, Any]] = []
    clearance_list: list[dict[str, Any]] = []
    eligible_for_consensus: list[int] = []
    for idx, (rm, sig) in enumerate(prepared):
        rid = rm["run_id"]
        proj = project_run_to_course(sig, course_ref, covered_s_range=rm.get("covered_s_range"))
        clr_doc = _read_json_optional(out_dir / "clearances" / f"{rid}.json")
        clr = attach_clearance(proj, clr_doc, cone_map)
        projected_list.append(proj)
        clearance_list.append(clr)
        m_info = meta_merged[rid]
        is_part = (rm.get("activity_type") == "partial") or str(rm.get("status", "")).startswith("partial")
        if not is_part and not m_info["dnf"] and not m_info["excluded"]:
            eligible_for_consensus.append(idx)

    # 4. Automatic event-agnostic course segmentation + braking zones
    emit(55.0, "Auto-segmenting corners, slaloms, sweepers, hairpins & braking zones…")
    segments, event_braking_zones, _ = segment_course(course_ref, projected_list, eligible_indices=eligible_for_consensus)

    # 5. Compute full per-segment, braking-zone & G-G metrics for every run
    emit(68.0, "Computing per-segment speeds, braking, sustained G, line offsets & G-G stats…")
    runs_data: list[dict[str, Any]] = []
    for (rm, sig), proj, clr in zip(prepared, projected_list, clearance_list):
        rid = rm["run_id"]
        m_info = meta_merged[rid]
        is_partial = (rm.get("activity_type") == "partial") or str(rm.get("status", "")).startswith("partial")
        eligible = (not is_partial) and (not m_info["dnf"]) and (m_info["cone_penalties"] == 0) and (not m_info["excluded"])

        seg_metrics = [
            compute_segment_metrics(
                sig,
                proj,
                seg,
                segments[i + 1] if i + 1 < len(segments) else None,
                g_cap,
                clr,
            )
            for i, seg in enumerate(segments)
        ]
        run_bz = measure_run_braking_zones(sig, proj, event_braking_zones)

        # Full-lap time: sum of complete segment splits if all covered, else manifest elapsed_s
        all_seg_ok = bool(seg_metrics) and all(sm["complete"] and sm["split_s"] is not None for sm in seg_metrics)
        if all_seg_ok:
            telem_time_s = round(sum(float(sm["split_s"]) for sm in seg_metrics), 4)
        else:
            telem_time_s = round(float(rm.get("elapsed_s") or (sig["t_s"][-1] - sig["t_s"][0])), 4)

        # Active lap window for full-lap G-G stats
        valid_t = proj["t"][proj["valid_mask"]]
        lap_lo_t = float(valid_t[0]) if len(valid_t) else float(sig["t_s"][0])
        lap_hi_t = float(valid_t[-1]) if len(valid_t) else float(sig["t_s"][-1])
        gg_stats = compute_gg_stats(sig, g_cap, lo_t=lap_lo_t, hi_t=lap_hi_t)

        # Peak sustained 0.8 s lateral G across all segments
        sust_vals = [sm["sustained_08s_peak_g"] for sm in seg_metrics if sm["sustained_08s_peak_g"] is not None]
        sust_08_max = max(sust_vals) if sust_vals else None

        cm_arr = clr["clearance_min_m"]
        min_clr = round(float(np.nanmin(cm_arr)), 3) if np.any(np.isfinite(cm_arr)) else None

        v_lap = proj["speed_mph"][proj["valid_mask"]]
        peak_mph = round(float(np.nanmax(v_lap)), 1) if len(v_lap) else round(float(np.max(sig["speed_mph"])), 1)
        avg_mph = round(float(np.nanmean(v_lap)), 1) if len(v_lap) else round(float(np.mean(sig["speed_mph"])), 1)

        runs_data.append(
            {
                "id": rid,
                "run_id": rid,
                "label": m_info["label"],
                "run_number": m_info["run_number"],
                "activity_type": rm.get("activity_type", "race"),
                "status": rm.get("status", "complete"),
                "start_wall_iso": rm.get("start_wall_iso"),
                "clock": rm.get("clock_str") or (rm.get("start_wall_iso") or "")[11:19],
                "telemetry_time_s": telem_time_s,
                "nose_corrected_s": round(float(rm["nose_corrected_s"]), 4) if rm.get("nose_corrected_s") is not None else None,
                "official_time_s": m_info["official_time_s"],
                "cone_penalties": m_info["cone_penalties"],
                "dnf": m_info["dnf"],
                "excluded": m_info["excluded"],
                "eligible": eligible,
                "notes": m_info["notes"],
                "is_best": False,
                "is_partial": is_partial,
                "covered_s_range": [round(float(x), 1) for x in proj["covered_s_range"]],
                "peak_mph": peak_mph,
                "avg_mph": avg_mph,
                "peak_lat_g": round(max(gg_stats["peak_lat_left_g"], gg_stats["peak_lat_right_g"]), 3),
                "sustained_08s_lat_g": round(sust_08_max, 3) if sust_08_max is not None else None,
                "peak_brake_g": gg_stats["peak_brake_g"],
                "peak_accel_g": gg_stats["peak_accel_g"],
                "peak_combined_g": gg_stats["peak_combined_g"],
                "traction_util_pct": gg_stats["traction_util_pct"],
                "min_clearance_m": min_clr,
                "sector_times_s": [sm["split_s"] for sm in seg_metrics],
                "delta_vs_best_s": None,
                "potential_gain_s": None,
                "video_clips": rm.get("clips") or [],
                "primary_camera": rm.get("primary_camera") or telemetry_index.get("primary_camera", "front"),
                "join_gaps": rm.get("join_gaps") or [],
                "se2_align": rm.get("se2_align"),
                "fusion_qa": rm.get("fusion_qa"),
                "cone_slam_qa": rm.get("cone_slam_qa"),
                "segments": seg_metrics,
                "braking_zones": run_bz,
                "gg_stats": gg_stats,
                "tightest_passes": clr["tightest_passes"],
                "side_cam_verified": clr["side_cam_verified"],
                "coaching": [],
                "_sig": sig,
                "_proj": proj,
                "_clr": clr,
            }
        )

    # Sort chronologically by start_wall_iso / run_number
    runs_data.sort(key=lambda r: (r["start_wall_iso"] or "", r["run_number"] if r["run_number"] is not None else 9999))

    # Select Best Clean Run:
    # Prefer adjusted official time (official_time_s + 2 * cone_penalties) when official times exist,
    # falling back to telemetry_time_s (offset-adjusted when mixing timed & untimed runs).
    clean_complete = [r for r in runs_data if r["eligible"] and not r["is_partial"]]
    if not clean_complete:
        clean_complete = [r for r in runs_data if not r["is_partial"] and not r["excluded"]]
    timed_offsets = [
        float(r["official_time_s"]) - float(r["telemetry_time_s"])
        for r in clean_complete
        if r["official_time_s"] is not None and r["telemetry_time_s"] is not None
    ]
    med_off = float(np.median(timed_offsets)) if timed_offsets else 0.0

    def _rank_key(r: dict[str, Any]) -> tuple[float, float]:
        telem = float(r["telemetry_time_s"]) if r["telemetry_time_s"] is not None else 1e9
        if timed_offsets:
            if r["official_time_s"] is not None:
                adj = float(r["official_time_s"]) + 2.0 * int(r["cone_penalties"] or 0)
                return (adj, telem)
            return (telem + med_off + 2.0 * int(r["cone_penalties"] or 0), telem)
        return (telem + 2.0 * int(r["cone_penalties"] or 0), telem)

    best_run = min(clean_complete, key=_rank_key) if clean_complete else None
    best_clean_run_id = best_run["id"] if best_run is not None else (runs_data[0]["id"] if runs_data else None)
    if best_run is not None:
        best_run["is_best"] = True
        for r in runs_data:
            if not r["is_partial"] and r["telemetry_time_s"] is not None:
                r["delta_vs_best_s"] = round(r["telemetry_time_s"] - best_run["telemetry_time_s"], 4)

    # 6. Cross-run comparison (exact path-vs-speed Δt, braking deltas, tight-vs-wide lines)
    emit(78.0, "Computing run-to-run line tradeoffs & braking-point comparisons…")
    enrich_cross_run_comparisons(runs_data, segments, event_braking_zones, best_clean_run_id)

    # 7. Theoretical Optimal ("purple sectors") + virtual runs/_optimal.json
    emit(84.0, "Building Theoretical Optimal ('purple sectors') composite lap…")
    optimal_summary, optimal_run_doc = compute_theoretical_optimal(runs_data, segments, course_ref, best_clean_run_id)
    purple_time = optimal_summary.get("purple_time_s")
    if purple_time is not None:
        for r in runs_data:
            if not r["is_partial"] and r["telemetry_time_s"] is not None:
                r["potential_gain_s"] = round(max(0.0, r["telemetry_time_s"] - purple_time), 4)

    # 8. Prioritized Coaching Engine & Consequential-Corner Heat Playbook
    emit(90.0, "Generating prioritized coaching & Heat Playbook…")
    coaching_summary = generate_coaching(
        runs_data,
        segments,
        event_braking_zones,
        optimal_summary,
        grip_envelope,
        best_clean_run_id,
    )
    heat_playbook, playbook_deltas = build_heat_playbook(
        runs_data,
        segments,
        event_braking_zones,
        optimal_summary,
        best_clean_run_id,
    )

    # 9. Emit runs/<run_id>.json, runs/_optimal.json, and event_bundle.json
    emit(94.0, "Writing unified event_bundle.json and per-run analytics payloads…")
    s_grid_list = [round(float(x), 2) for x in course_ref["s_m"]]
    for r in runs_data:
        sig = r["_sig"]
        proj = r["_proj"]
        clr = r["_clr"]

        # Rebase time_series.t to run-relative 0 at first sample (matching manifest clip start_run_t!)
        ts_t = sig["t_s"]
        run_payload = {
            "id": r["id"],
            "run_id": r["id"],
            "label": r["label"],
            "run_number": r["run_number"],
            "is_optimal": False,
            "is_partial": r["is_partial"],
            "covered_s_range": r["covered_s_range"],
            "summary": {
                "telemetry_time_s": r["telemetry_time_s"],
                "nose_corrected_s": r["nose_corrected_s"],
                "official_time_s": r["official_time_s"],
                "cone_penalties": r["cone_penalties"],
                "dnf": r["dnf"],
                "eligible": r["eligible"],
                "is_best": r["is_best"],
                "delta_vs_best_s": r["delta_vs_best_s"],
                "potential_gain_s": r["potential_gain_s"],
                "peak_mph": r["peak_mph"],
                "avg_mph": r["avg_mph"],
                "peak_lat_g": r["peak_lat_g"],
                "sustained_08s_lat_g": r["sustained_08s_lat_g"],
                "peak_brake_g": r["peak_brake_g"],
                "peak_accel_g": r["peak_accel_g"],
                "peak_combined_g": r["peak_combined_g"],
                "traction_util_pct": r["traction_util_pct"],
                "min_clearance_m": r["min_clearance_m"],
                "notes": r["notes"],
            },
            "distance_grid_m": s_grid_list,
            "dist_series": {
                "t": _round_list(proj["t"], 4),
                "t_rel": _round_list(proj["t_rel"], 4),
                "cum_delta_best_s": _round_list(proj["cum_delta_best_s"], 4),
                "x": _round_list(proj["x"], 3),
                "y": _round_list(proj["y"], 3),
                "heading_deg": _round_list(proj["heading_deg"], 2),
                "speed_mps": _round_list(proj["speed_mps"], 3),
                "speed_mph": _round_list(proj["speed_mph"], 2),
                "lat_g": _round_list(proj["lat_g"], 3),
                "lon_g": _round_list(proj["lon_g"], 3),
                "combined_g": _round_list(proj["combined_g"], 3),
                "throttle_pct": _round_list(proj["throttle_pct"], 1),
                "brake": _round_list(proj["brake"], 1),
                "brake_state": proj["brake_state"],
                "steer_deg": _round_list(proj["steer_deg"], 1),
                "curvature_1pm": _round_list(proj["curvature_1pm"], 5),
                "radius_m": _round_list(proj["radius_m"], 1),
                "understeer_deg": _round_list(proj["understeer_deg"], 1),
                "line_offset_m": _round_list(proj["line_offset_m"], 3),
                "path_extra_m": _round_list(proj["path_extra_m"], 3),
                "clearance_left_m": _round_list(clr["clearance_left_m"], 3),
                "clearance_right_m": _round_list(clr["clearance_right_m"], 3),
                "clearance_min_m": _round_list(clr["clearance_min_m"], 3),
                "nearest_cone_id": clr["nearest_cone_id"],
                "nearest_part": clr["nearest_part"],
                "is_gap": [bool(g) for g in proj["is_gap"]],
            },
            "time_series": {
                "t": _round_list(ts_t, 4),
                "s_m": _round_list(proj["s_of_t"], 2),
                "x": _round_list(sig["east_m"], 3),
                "y": _round_list(sig["north_m"], 3),
                "raw_x": _round_list(sig["raw_east_m"], 3),
                "raw_y": _round_list(sig["raw_north_m"], 3),
                **(
                    {
                        "gps_x": _round_list(sig["gps_east_m"], 3),
                        "gps_y": _round_list(sig["gps_north_m"], 3),
                    }
                    if (sig.get("gps_east_m") is not None and sig.get("gps_north_m") is not None)
                    else {}
                ),
                "heading_deg": _round_list(sig["heading_deg"], 2),
                "speed_mps": _round_list(sig["speed_mps"], 3),
                "speed_mph": _round_list(sig["speed_mph"], 2),
                "lat_g": _round_list(sig["lat_g"], 3),
                "lon_g": _round_list(sig["lon_g"], 3),
                "combined_g": _round_list(sig["combined_g"], 3),
                "throttle_pct": _round_list(sig["pedal_pct"], 1),
                "brake": [int(b) for b in sig["brake_flag"]],
                "steer_deg": _round_list(sig["steer_deg"], 1),
                "clip_idx": [int(c) for c in sig["clip_idx"]],
                "clip_pts_s": _round_list(sig["clip_pts_s"], 4),
                "seq": [int(q) for q in sig["seq"]],
                "is_gap": [bool(g) for g in sig["is_gap_after"]],
            },
            "cameras": {
                "primary_camera": r["primary_camera"],
                "clips": r["video_clips"],
            },
            "segments": r["segments"],
            "braking_zones": [z for z in r["braking_zones"] if z.get("braked")],
            "gg_stats": r["gg_stats"],
            "tightest_passes": r["tightest_passes"],
            "side_cam_verified": r["side_cam_verified"],
            "coaching": r["coaching"],
            "playbook_delta": playbook_deltas.get(r["id"]),
        }
        _write_json_atomic(runs_out_dir / f"{r['id']}.json", run_payload)

    if optimal_run_doc is not None:
        _write_json_atomic(runs_out_dir / "_optimal.json", optimal_run_doc)

    # Build lightweight run summaries for event_bundle.json
    bundle_runs = []
    for r in runs_data:
        bundle_runs.append(
            {
                "id": r["id"],
                "run_id": r["id"],
                "label": r["label"],
                "run_number": r["run_number"],
                "activity_type": r["activity_type"],
                "status": r["status"],
                "clock": r["clock"],
                "start_wall_iso": r["start_wall_iso"],
                "telemetry_time_s": r["telemetry_time_s"],
                "nose_corrected_s": r["nose_corrected_s"],
                "official_time_s": r["official_time_s"],
                "cone_penalties": r["cone_penalties"],
                "dnf": r["dnf"],
                "excluded": r["excluded"],
                "eligible": r["eligible"],
                "notes": r["notes"],
                "is_best": r["is_best"],
                "is_partial": r["is_partial"],
                "suspected_off_course": bool(r.get("suspected_off_course", False)),
                "covered_s_range": r["covered_s_range"],
                "peak_mph": r["peak_mph"],
                "avg_mph": r["avg_mph"],
                "peak_lat_g": r["peak_lat_g"],
                "sustained_08s_lat_g": r["sustained_08s_lat_g"],
                "peak_brake_g": r["peak_brake_g"],
                "peak_accel_g": r["peak_accel_g"],
                "peak_combined_g": r["peak_combined_g"],
                "traction_util_pct": r["traction_util_pct"],
                "min_clearance_m": r["min_clearance_m"],
                "sector_times_s": r["sector_times_s"],
                "delta_vs_best_s": r["delta_vs_best_s"],
                "potential_gain_s": r["potential_gain_s"],
                "video_clips": r["video_clips"],
                "join_gaps": r["join_gaps"],
                "fusion_qa": r["fusion_qa"],
                "cone_slam_qa": r.get("cone_slam_qa"),
                "top_coaching": r["coaching"][:2],
                "playbook_delta": playbook_deltas.get(r["id"]),
            }
        )

    # Session Health trends (Tire Grip, Front Bite & EV Power across chronological runs/heats)
    session_trends = compute_session_trends(runs_data, bundle_runs, grip_envelope)

    # Course geometry & corridor envelope
    corridor = (cone_map or {}).get("corridor")
    origin = course_ref.get("origin") or telemetry_index.get("origin") or {"lat": 0.0, "lon": 0.0}
    c_east = course_ref.get("east_m") or []
    c_north = course_ref.get("north_m") or []
    c_head = course_ref.get("heading_rad") or []
    c_kap = course_ref.get("curvature_1pm") or []
    centerline_xy = [[round(float(x), 3), round(float(y), 3)] for x, y in zip(c_east, c_north)]

    event_bundle = {
        "schema_version": "2.0",
        "generated_iso": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "event_id": ev_path.name,
        "name": telemetry_index.get("event_name") or ev_path.name,
        "date": _extract_event_date(telemetry_index, race_manifest_runs),
        "origin_latlon": [float(origin.get("lat", 0.0)), float(origin.get("lon", 0.0))],
        "origin": {"lat": float(origin.get("lat", 0.0)), "lon": float(origin.get("lon", 0.0))},
        "primary_camera": telemetry_index.get("primary_camera", "front"),
        "camera_sync": telemetry_index.get("camera_sync") or {},
        "calibration": (cone_map or {}).get("calibration"),
        "cone_slam_qa": cone_slam_qa,
        "issues": telemetry_index.get("issues") or [],
        "course": {
            "reference_run_id": course_ref.get("reference_run_id"),
            "length_m": round(float(course_ref.get("course_length_m", s_grid_list[-1] if s_grid_list else 0.0)), 2),
            "station_step_m": float(course_ref.get("station_step_m", 1.0)),
            "s_m": s_grid_list,
            "centerline_xy": centerline_xy,
            "heading_deg": [round(math.degrees(float(h)) % 360.0, 2) for h in c_head],
            "curvature_1pm": [round(float(k), 5) for k in c_kap],
            "envelope_left_xy": (corridor or {}).get("left_xy") or [],
            "envelope_right_xy": (corridor or {}).get("right_xy") or [],
            "start_gate": _format_gate(course_ref.get("start_gate")),
            "finish_gate": _format_gate(course_ref.get("finish_gate")),
        },
        "corridor": corridor,
        "cones": (cone_map or {}).get("cones") or [],
        "segments": segments,
        "braking_zones": event_braking_zones,
        "runs": bundle_runs,
        "other_activities": [
            {
                "id": w["run_id"],
                "label": w.get("label", w["run_id"]),
                "activity_type": w.get("activity_type", "warmup_slalom"),
                "start_wall_iso": w.get("start_wall_iso"),
                "elapsed_s": w.get("elapsed_s"),
                "video_clips": w.get("clips") or [],
            }
            for w in warmup_manifest_runs
        ],
        "best_clean_run_id": best_clean_run_id,
        "theoretical_optimal": optimal_summary,
        "event_grip_envelope": grip_envelope,
        "session_trends": session_trends,
        "coaching_summary": coaching_summary,
        "heat_playbook": heat_playbook,
    }
    _write_json_atomic(out_dir / "event_bundle.json", event_bundle)

    elapsed_s = round(time.perf_counter() - t0, 3)
    emit(100.0, f"Analytics complete: {len(bundle_runs)} runs, {len(segments)} segments, {len(coaching_summary)} coaching insights in {elapsed_s:.2f}s.")
    return {
        "runs": len(bundle_runs),
        "other_activities": len(warmup_manifest_runs),
        "segments": len(segments),
        "braking_zones": len(event_braking_zones),
        "best_clean_run_id": best_clean_run_id,
        "purple_time_s": optimal_summary.get("purple_time_s"),
        "potential_gain_s": optimal_summary.get("potential_gain_s"),
        "coaching_items": len(coaching_summary),
        "playbook_corners": len(heat_playbook),
        "has_cones": bool((cone_map or {}).get("cones")),
        "cone_slam_locked": bool(
            isinstance(cone_slam_qa, dict)
            and (cone_slam_qa.get("status") == "locked" or cone_slam_qa.get("applied") is True)
        ),
        "elapsed_s": elapsed_s,
    }
