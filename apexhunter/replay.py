"""The recorded motion of a run for the replay on the race-day page.

Every value is a sample or a measure of the analysis. The replay keeps every second sample, which is about 18 a second,
and the page draws the car between them."""

from __future__ import annotations

from apexhunter.next_run import Trace
from raceapp.analytics.ranking import eligible_segment

THROTTLE_ON_PCT = 50.0  # As in the reconstruction.

# The name in the replay, the name in time_series, and the digits.
SAMPLES = (("s_m", "s_m", 2), ("x", "x", 2), ("y", "y", 2), ("heading_deg", "heading_deg", 1), ("roll_deg", "roll_deg", 2),
           ("pitch_deg", "pitch_deg", 2), ("mps", "speed_mps", 2), ("lat_g", "lat_g", 2), ("lon_g", "lon_g", 2),
           ("throttle_pct", "throttle_pct", 0), ("brake", "brake", 0), ("steer_deg", "steer_deg", 0))


def _round(value, digits: int):
    return None if value is None else round(value, digits) if digits else round(value)


def _throttle_on(trace: Trace, row: dict) -> float | None:
    """Where the pedal went down for the way out of a section. It is None when the driver kept it down since before the entry, or when that place was not recorded."""
    if row["throttle_on_m"] is None:
        return None
    pedal, first = trace.doc["dist_series"]["throttle_pct"], trace.index(row["start_m"])
    i = trace.index(row["throttle_on_m"])
    while i > first and pedal[i - 1] >= THROTTLE_ON_PCT:
        i -= 1
    return None if trace.gap[i] or (i == first and pedal[i] >= THROTTLE_ON_PCT) else trace.s[i]


def _section(trace: Trace, row: dict) -> dict:
    """The measures of one section. A speed at a place that was not recorded is None. `fault` says why the time does not count, as in the ranking."""
    first, final = trace.index(row["start_m"]), trace.index(row["end_m"])
    speeds = {i: round(trace.v[i], 2) for i in range(first, final + 1) if not trace.gap[i]}
    slowest = min(speeds, key=speeds.get, default=None)
    return {
        "split_s": round(row["split_s"], 4), "fault": None if eligible_segment(row) else "path" if row["off_course"] else "recording",
        "entry_mps": speeds.get(first), "exit_mps": speeds.get(final),
        "slowest_mps": speeds.get(slowest), "slowest_m": None if slowest is None else trace.s[slowest],
        "path_m": row["path_length_m"], "throttle_on_m": _throttle_on(trace, row),
    }


def _brakings(trace: Trace) -> list[dict]:
    """Every time the brake pedal was down.

    The analysis measures the brakings at the places where most runs brake, and it says for which section each one was.
    The others have no ID, and they belong to the section that holds most of them.
    """
    def most(start: float, release: float) -> str:
        return max(trace.doc["segments"], key=lambda row: min(release, row["end_m"]) - max(start, row["start_m"]))["id"]

    found = [(*trace.braking(z), z["id"], z["linked_segment_id"]) for z in trace.doc["braking_zones"] if z["mech_brake_used"]]
    found += [(*p, None, most(*p)) for p in trace.presses if not any(start <= p[0] and p[1] <= release for start, release, *_ in found)]
    return [{"id": zone, "section": section, "start_m": start, "release_m": release} for start, release, zone, section in sorted(found, key=lambda b: b[0])]


def replay(run: dict) -> dict | None:
    """The motion of one run. The time is zero when the car crosses the start, and s_m is empty before the start and after the finish.
    time_at_m holds the time at every metre of the course, so two runs compare by a difference.
    A recording that misses a part of the course has no replay, because its clock does not begin at the start."""
    series, by_metre, trace = run["time_series"], run["dist_series"], Trace(run)
    if None in by_metre["t_rel"]:
        return None
    start_s = by_metre["t"][0] - by_metre["t_rel"][0]
    count = len(series["t"])
    ends = [i for i in range(count - 1) if series["is_gap"][i]]  # The last sample before each gap in the recording.
    kept = sorted({*range(0, count, 2), count - 1, *ends, *(i + 1 for i in ends)})
    return {
        "t": [round(series["t"][i] - start_s, 3) for i in kept],
        **{name: [_round(series[source][i], digits) for i in kept] for name, source, digits in SAMPLES},
        "gaps": [[round(series["t"][i] - start_s, 3), round(series["t"][i + 1] - start_s, 3)] for i in ends],
        "time_at_m": [round(t, 3) for t in by_metre["t_rel"]],
        "sections": {s["id"]: _section(trace, s) for s in run["segments"] if s["complete"]},
        "braking": _brakings(trace),
    }


def scene(bundle: dict) -> dict:
    """The cones, the gates and the best time of every section."""
    best = bundle["theoretical_optimal"]
    return {
        "cones": [{"id": c["id"], "x": round(c["x"], 2), "y": round(c["y"], 2), "s_m": c["s_m"], "role": c["role"],
                   "lying": c["type"] == "pointer", "points_rad": c["pointer_dir_rad"]} for c in bundle["cones"]],
        "gates": {name: {"x": g["east_m"], "y": g["north_m"], "heading_deg": g["heading_deg"], "width_m": round(g["width_m"], 2)}
                  for name in ("start", "finish") for g in [bundle["course"][f"{name}_gate"]]},
        "best_sections": {"time_s": best["time_s"], "run_ids": best["best_run_by_segment"]} if best else None,
    }
