"""Compare measured loads and model estimates across runs on a common basis."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import numpy as np

from .ranking import eligible_segment
from .signals import STANDARD_GRAVITY, _continuous_blocks, sustained_scalar_peak

# Flat-road Model 3 wheel power estimate. No CAN torque, SoC or tire temperature.
VEHICLE_MASS_KG = 1850.0
HEAT_BREAK_MIN = 40.0
AERO_CDA_M2 = 0.51
AIR_DENSITY_KGM3 = 1.225
TIRE_CRR = 0.011
LOAD_WEIGHTS = {"comb_p98_g": 0.45, "lat_08s_top3_g": 0.40, "brake_05s_g": 0.15}


def _parse_run_wall_ts(start_wall_iso: str | None, clock_str: str | None) -> float | None:
    """Parse run wall-clock timestamp in seconds for chronological intervals between starts."""
    if start_wall_iso and isinstance(start_wall_iso, str):
        try:
            dt = datetime.fromisoformat(start_wall_iso.replace("Z", "+00:00"))
            # Naive recording clocks are local wall time, independent of the processing computer.
            return dt.timestamp() if dt.tzinfo else (dt - datetime(1970, 1, 1)).total_seconds()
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
    """Estimate sustained straight-line WOT wheel power (W/kg) across high/P90/mid speed bands.

    Requires pedal >= 98% continuously for >= 0.25 s strictly within gap-free blocks, using exact
    interior 0.25 s finite-difference dv/dt plus aerodynamic and rolling resistance.
    Demand straight travel throughout the window. Torque cuts, grade and wind are unobserved.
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
    a_drag = TIRE_CRR * STANDARD_GRAVITY + aero_k * (v**2)

    p_wkg = np.full(n, np.nan, dtype=np.float64)
    dv_arr = np.full(n, np.nan, dtype=np.float64)
    straight = (np.abs(lat) < 0.28) & (np.abs(steer) < 25.0) & (st_rate < 140.0)
    for blk in _continuous_blocks(n, valid_step):
        if len(blk) < 4:
            continue
        w = straight[blk] & (ped[blk] >= 98.0) & (t[blk] >= lo_t) & (t[blk] <= hi_t)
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

    straight_wot = np.isfinite(p_wkg) & (dv_arr >= 2.4)
    hi_mask = straight_wot & (v >= 20.12) & (v <= 26.5)  # 45-59 mph
    p90_mask = straight_wot & (v >= 13.86) & (v <= 26.5)  # 31-59 mph
    mid_mask = straight_wot & (v >= 13.41) & (v < 20.12)  # 30-45 mph

    p_hi = float(np.median(p_wkg[hi_mask])) if int(np.sum(hi_mask)) >= 2 else None
    p_p90 = float(np.percentile(p_wkg[p90_mask], 90.0)) if int(np.sum(p90_mask)) >= 4 else None
    p_mid = float(np.median(p_wkg[mid_mask])) if int(np.sum(mid_mask)) >= 3 else None
    return p_hi, p_p90, p_mid


def compute_session_trends(
    runs_data: list[dict[str, Any]],
    bundle_runs: list[dict[str, Any]],
    event_grip_envelope: dict[str, float] | None,
) -> dict[str, Any]:
    """Compare observed use of the car. Pace, line and surface can all change the index."""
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
    k_ack = env.get("ackermann_gain_deg_per_1pm")

    # Sight-lap threshold (>10% slower than fastest clean complete run when >= 4 clean complete runs exist)
    clean_complete_times = [
        float(r["telemetry_time_s"])
        for r in runs_data
        if r["eligible"] and not r.get("suspected_off_course") and r.get("telemetry_time_s") is not None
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

        # Wall-clock spacing & automatic heat detection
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
        edges = sig["valid_step"]
        supported = np.r_[edges, False] | np.r_[False, edges]
        in_lap = supported & (t >= lap_lo_t) & (t <= lap_hi_t)
        v = sig["speed_mps"]
        lat = sig["lat_g"]
        lon = sig["lon_g"]
        comb = sig["combined_g"]
        ped = sig["pedal_pct"]
        us = sig["understeer_deg"]

        # 1. Active combined G P98 (comb > 0.45g)
        comb_act = comb[in_lap & (comb > 0.45)]
        comb_p98 = float(np.percentile(comb_act, 98.0)) if len(comb_act) >= 5 else None

        # 2. Mean top-3 clean segment sustained 0.8s lateral G
        seg_lat_peaks = sorted(
            [
                float(sm["sustained_08s_peak_g"])
                for sm in r.get("segments", [])
                if eligible_segment(sm) and sm.get("sustained_08s_peak_g") is not None
            ],
            reverse=True,
        )
        lat_08s_top3 = float(np.mean(seg_lat_peaks[:3])) if seg_lat_peaks else None

        # 3. Gap-isolated maximum 0.5s continuous braking G
        brk_res = sustained_scalar_peak(
            t, np.maximum(0.0, -lon), sig["valid_step"], lap_lo_t, lap_hi_t, window=0.5
        )
        brake_05s = float(brk_res[1]) if (brk_res is not None and brk_res[1] > 0.05) else None

        # Steering response is a ratio to the neutral fit. Opposite lock is
        # meaningful in the signed residual but invalid for this positive ratio.
        steer_lag = sig["steering_at_response"]
        bite_mask = (
            in_lap & (v >= 10.0) & (np.abs(lat) >= 0.65) & (np.abs(steer_lag) >= 25.0) & (steer_lag * lat > 0)
        )
        front_bite = None
        if k_ack and int(np.sum(bite_mask)) >= 5:
            expected = v[bite_mask] ** 2 * np.abs(steer_lag[bite_mask]) / (k_ack * STANDARD_GRAVITY)
            front_bite = float(np.median(np.abs(lat[bite_mask]) / expected))

        # P90 of signed steering excess on supported high-load samples.
        push_mask = in_lap & (np.abs(lat) >= 0.70) & np.isfinite(us)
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
                "load_state": "unrated",
                "_eligible": r["eligible"],
            }
        )

    # All comparisons use the same denominator and the same three measurements.
    # Without braking data a weighted mean of only the other two is a different index.
    baseline = []
    for row in rows:
        eligible = row.pop("_eligible")
        if not eligible:
            continue
        if row["off_course"]:
            row["load_state"] = "incomplete"
        elif row["is_sight_lap"]:
            row["load_state"] = "slow"
        elif _has_loads(row):
            baseline.append(row)

    result = dict(empty_out, runs=rows)
    alerts = result["alerts"]
    if not baseline:
        alerts.append(
            _alert(
                "info",
                "No comparable load baseline",
                "A clean pass at competitive pace needs measured cornering and braking windows.",
            )
        )
        return result

    medians = {key: float(np.median([r[key] for r in baseline])) for key in LOAD_WEIGHTS}
    for row in rows:
        if _has_loads(row):
            index = sum(weight * row[key] / medians[key] for key, weight in LOAD_WEIGHTS.items())
            row["grip_index"] = round(100 * index, 1)

    result["baseline"] = {
        "run_ids": [r["run_id"] for r in baseline],
        "component_medians": medians,
        "weights": LOAD_WEIGHTS,
    }
    peak = max(baseline, key=lambda row: (row["grip_index"], row["is_best"]))
    result.update(
        peak_grip_run_id=peak["run_id"], peak_grip_label=peak["label"], peak_grip_index=peak["grip_index"]
    )

    if len(baseline) == 1:
        peak["load_state"] = "baseline"
        alerts.append(
            _alert(
                "info",
                f"{peak['label']} sets the baseline",
                "This pass defines 100 on the load index. A comparison needs a second eligible run.",
                peak,
            )
        )
        return result

    alerts.append(
        _alert(
            "peak",
            f"Highest load index · {peak['label']} ({peak['grip_index']:.1f})",
            f"Combined P98 {peak['comb_p98_g']:.2f}g · sustained lateral {peak['lat_08s_top3_g']:.2f}g"
            f" · sustained braking {peak['brake_05s_g']:.2f}g. Load also depends on line and speed.",
            peak,
        )
    )
    previous_peak = {}
    drops = []
    for row in baseline:
        high = previous_peak.get(row["heat"])
        row["load_state"] = "peak" if row is peak else "below" if row["grip_index"] < 100 else "above"
        if high is None or row["grip_index"] > high["grip_index"]:
            previous_peak[row["heat"]] = row
            continue
        drop = high["grip_index"] - row["grip_index"]
        steering = _change(high, row, "push_p90_deg")
        response = _change(high, row, "front_bite")
        if drop >= 2 and (
            (steering is not None and steering >= 3) or (response is not None and response <= -0.025)
        ):
            row["load_state"] = "drop"
            drops.append((drop, high, row))

    if drops:
        drop, high, low = max(drops, key=lambda d: d[0])
        changes = _steering_changes(high, low)
        alerts.append(
            _alert(
                "fade",
                f"{low['label']} · load index down {drop:.1f} points",
                f"Compared with {high['label']}, {changes}. Check the line, entry speed and pedal trace.",
                low,
            )
        )

    heats = sorted({r["heat"] for r in baseline})
    if len(heats) >= 2:
        early = [r for r in baseline if r["heat"] == heats[0]]
        late = [r for r in baseline if r["heat"] == heats[-1]]
        result["heat_comparison"] = _compare_heats(early, late, alerts)
    return result


def _has_loads(row):
    return all(row[k] is not None and np.isfinite(row[k]) and row[k] > 0 for k in LOAD_WEIGHTS)


def _alert(kind, title, detail, row=None):
    return {"type": kind, "title": title, "detail": detail, "run_id": row["run_id"] if row else None}


def _change(a, b, key, *, percent=False):
    start, end = a[key], b[key]
    if start is None or end is None:
        return None
    if percent:
        return None if start == 0 else 100.0 * (end - start) / start
    return end - start


def _steering_changes(a, b):
    bits = []
    ratio = _change(a, b, "front_bite", percent=True)
    residual = _change(a, b, "push_p90_deg")
    if ratio is not None:
        bits.append(f"response changed by {ratio:+.1f}%")
    if residual is not None:
        bits.append(f"P90 steering excess changed by {residual:+.1f}°")
    return " and ".join(bits)


def _compare_heats(early, late, alerts):
    h1, h2 = early[0]["heat"], late[0]["heat"]
    summary = {"early_heat": h1, "late_heat": h2, "sample_counts": {}}
    before, after = {}, {}
    for metric, key in (
        ("grip_delta_pct", "grip_index"),
        ("bite_delta_pct", "front_bite"),
        ("push_delta_deg", "push_p90_deg"),
        ("hi_power_delta_pct", "wot_power_hi_wkg"),
        ("mid_power_delta_pct", "wot_power_mid_wkg"),
    ):
        counts = []
        for pool, means in ((early, before), (late, after)):
            vals = [r[key] for r in pool if r[key] is not None]
            means[key] = float(np.mean(vals)) if vals else None
            counts.append(len(vals))
        change = _change(before, after, key, percent=metric.endswith("_pct"))
        summary["sample_counts"][metric] = counts
        summary[metric] = round(change, 1) if change is not None else None

    if abs(summary["bite_delta_pct"] or 0) >= 5 or abs(summary["push_delta_deg"] or 0) >= 8:
        alerts.append(
            _alert(
                "bite",
                f"Steering response · heats {h1} to {h2}",
                f"Across comparable runs, {_steering_changes(before, after)}. Review the same corner in each heat.",
            )
        )
    power = summary["hi_power_delta_pct"]
    if power is not None and abs(power) >= 2.5:
        a, b = (m["wot_power_hi_wkg"] * VEHICLE_MASS_KG / 1000 for m in (before, after))
        n, k = summary["sample_counts"]["hi_power_delta_pct"]
        alerts.append(
            _alert(
                "power",
                f"Estimated wheel power {power:+.1f}% · heats {h1} to {h2}",
                f"Full throttle at 45–59 mph averaged {a:.0f} → {b:.0f} kW ({n} → {k} runs). "
                "The estimate assumes level ground and still air. Battery state is unknown.",
            )
        )
    return summary
