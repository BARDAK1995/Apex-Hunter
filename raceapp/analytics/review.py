"""Explain what each time, estimate and review flag is supported by."""

from __future__ import annotations

from statistics import median

import numpy as np

from .ranking import eligible_segment, raw_order


def sampling(sig: dict, start: float, end: float) -> dict:
    """Measure time covered by valid adjacent samples, clipping at both gates.

    A gap is the interval between observations, including any extrapolation to
    a gate outside the available data. Report lap seconds, not file PTS.
    """
    t = np.asarray(sig["t_s"], dtype=float)
    if (
        not len(t)
        or not np.all(np.isfinite(t))
        or np.any(np.diff(t) <= 0)
        or not np.isfinite([start, end]).all()
        or end <= start
    ):
        raise ValueError("The run needs an increasing sample clock and a positive timing interval.")
    left, right = np.maximum(t[:-1], start), np.minimum(t[1:], end)
    dt = np.maximum(0.0, right - left)
    valid = np.asarray(sig["valid_step"], dtype=bool)
    spans = [(start, t[0])] if t[0] > start else []
    spans.extend(zip(left[~valid], right[~valid]))
    if t[-1] < end:
        spans.append((t[-1], end))
    gaps = []
    for a, b in spans:
        a, b = max(start, a) - start, min(end, b) - start
        if b <= a:
            continue
        if gaps and a <= gaps[-1][1]:
            gaps[-1][1] = b
        else:
            gaps.append([a, b])
    observed = dt[valid].sum()
    # Confidence is a continuous flow weight. It is neither an accuracy nor
    # the proportion of frames that directly measured the slip angle.
    support = np.asarray(sig.get("motion_support", np.zeros_like(t)))
    confidence = np.dot(dt[valid], ((support[:-1] + support[1:]) * 0.5)[valid])
    return {
        "observed_pct": round(float(100.0 * observed / (end - start)), 2),
        "gaps": [
            {"start_s": round(float(a), 4), "end_s": round(float(b), 4), "duration_s": round(float(b - a), 4)}
            for a, b in gaps
        ],
        "motion_weight": round(float(confidence / observed), 3) if observed else None,
    }


def run_review(row: dict, calibration: dict) -> dict:
    sig, proj = row["_sig"], row["_proj"]
    clock = proj["t"][proj["valid_mask"]]
    if len(clock) < 2:
        raise ValueError(f"Insufficient course coverage for {row['id']}. Check the timing gates.")
    timing = sig.get("timing") or {}
    fallback = "partial" if row["is_partial"] else "course_projection"
    rid = row["id"]
    motion = (calibration.get("motion") or {}).get(rid) or {}
    qa = calibration.get("qa") or {}
    checks = ((qa.get("rear_review") or {}).get("runs") or {}).get(rid, [])
    return {
        **sampling(sig, float(clock[0]), float(clock[-1])),
        "start_source": timing.get("start_source", fallback),
        "finish_source": timing.get("finish_source", fallback),
        "paired_frames": motion.get("paired_frames", 0),
        "camera_disagreement_median_deg": motion.get("camera_disagreement_median_deg"),
        "camera_disagreement_p90_deg": motion.get("camera_disagreement_p90_deg"),
        "unusable_splits": [s["id"] for s in row["segments"] if not eligible_segment(s)],
        "rear_checks": len(checks),
        "review_cones": [c["cone_id"] for c in checks if c["review"]],
    }


def timing_check(rows: list[dict]) -> dict:
    """Report raw residuals and predict each offset from *other* scored finishes."""
    offsets = {
        r["id"]: r["telemetry_time_s"] - r["official_time_s"]
        for r in rows
        if r["eligible"] and r["official_time_s"] is not None
    }
    result = {"count": len(offsets)}
    if offsets:
        result["median_raw_minus_official_s"] = round(median(offsets.values()), 4)
    if len(offsets) >= 3:
        residuals = {
            rid: round(dt - median(v for other, v in offsets.items() if other != rid), 4)
            for rid, dt in offsets.items()
        }
        worst = max(residuals, key=lambda x: abs(residuals[x]))
        result.update(
            loo_median_abs_s=round(median(map(abs, residuals.values())), 4),
            loo_max_abs_s=abs(residuals[worst]),
            worst_run_id=worst,
            loo_residual_s=residuals,
        )
    return result


def event_review(rows: list[dict], cone_map: dict | None) -> dict:
    calibration = (cone_map or {}).get("calibration") or {}
    qa = calibration.get("qa") or {}
    for row in rows:
        row["review"] = run_review(row, calibration)
    chords = [x for group in qa.get("slaloms", []) for x in group["chords"]]
    order = raw_order(rows)
    return {
        "raw_order": [r["id"] for r in order],
        "clean_finishes": sum(r["eligible"] for r in rows),
        "official_check": timing_check(rows),
        "has_cone_map": bool((cone_map or {}).get("cones")),
        "slalom_checks": sum("review" in x for x in chords),
        "unverified_slaloms": [x["ids"] for x in chords if "review" not in x],
        "review_slaloms": [x["ids"] for x in chords if x.get("review")],
        "rear_candidates": (qa.get("rear_review") or {}).get("candidates", 0),
        "rear_checks": sum(r["review"]["rear_checks"] for r in rows),
        "review_passes": sum(len(r["review"]["review_cones"]) for r in rows),
    }
