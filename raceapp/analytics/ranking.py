"""Different questions have different denominators: clock, scored laps and usable sectors."""

from __future__ import annotations

import math
from statistics import median


def raw_finish(run):
    """A complete recorded finish. Cone penalties never change a raw clock."""
    time = run.get("telemetry_time_s")
    return (
        not run.get("is_partial")
        and not run.get("dnf")
        and not run.get("excluded")
        and run.get("activity_type", "race") == "race"
        and not run.get("is_optimal")
        and time is not None
        and math.isfinite(time)
        and time > 0.0
    )


def eligible_source(run):
    """Clean partial passes can contribute the sectors they actually covered."""
    return not (run.get("dnf") or run.get("excluded") or run.get("cone_penalties"))


def eligible_segment(segment):
    return (
        segment["complete"]
        and not segment.get("off_course")
        and (segment.get("coverage_pct") or 0.0) >= 90.0
        and (segment.get("split_s") or 0.0) > 0.0
    )


def raw_order(rows):
    # Stable chronological tie break even if a caller has sorted a UI table.
    return sorted(
        (r for r in rows if raw_finish(r)),
        key=lambda r: (r["telemetry_time_s"], r.get("start_wall_iso") or "", r["id"]),
    )


def rank_runs(rows):
    """Set the two rankings once for the dashboard, coaching and export."""
    podium = raw_order(rows)
    ranks = {r["id"]: i for i, r in enumerate(podium, 1)}
    clean = [r for r in podium if eligible_source(r)]
    # Existing official-time policy for a partially timed field. Keep the
    # correction out of the raw order and out of the telemetry time series.
    offsets = [
        r["official_time_s"] - r["telemetry_time_s"] for r in clean if r.get("official_time_s") is not None
    ]
    adjustment = median(offsets) if offsets else 0.0

    def key(r):
        official = r.get("official_time_s")
        return official if official is not None else r["telemetry_time_s"] + adjustment

    best = min(clean, key=key, default=None)
    for r in rows:
        r["raw_rank"] = ranks.get(r["id"])
        r["eligible"] = r["raw_rank"] is not None and eligible_source(r)
        r["is_best"] = r is best
        r["delta_vs_best_s"] = (
            round(r["telemetry_time_s"] - best["telemetry_time_s"], 4)
            if best and r["raw_rank"] is not None
            else None
        )
    return best["id"] if best else None
