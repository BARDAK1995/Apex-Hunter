"""What to do on the next run, from evidence the reconstruction already published.

One pass to beat, one stretch to fix, one stretch to keep and a check of what the
driver was to do after the pass before. That is the plan saved after it, or else its
stretch to fix. A stretch counts only when the sections beside it do not give the
time back, because copying a split that costs time later makes the lap slower.
Distances are metres, speeds metres per second and times seconds.

A plan is saved with positions in the recording of the pass that it follows.
Stations count from the start gate, so they change when a gate moves.
"""

from __future__ import annotations

import math
from bisect import bisect_left
from functools import lru_cache
from statistics import median

from raceapp.analytics.ranking import eligible_segment, eligible_source, raw_finish, raw_order
from raceapp.analytics.results import bind_overrides

MIN_LOSS_S = 0.10  # About twice the largest gate-timing error found against posted times (0.057 s).
MAX_SECTIONS = 3  # A driver can work on one place at a time.
SPEED_STEP_MPS = 0.7  # 1.5 mph.
RATE_SPAN = 4  # Metres. One metre alone can hold a small step in the clock.
BRAKE_STEP_M = 5.0
PEDAL_DOWN = 0.5  # As in the reconstruction. The pedal channel is 0 or 1.
CHART_LEAD_M = 20.0  # A speed chart starts this far before its stretch, so that the entry is in it.


class Trace:
    """One pass on the course's 1 m stations. A station without evidence is NaN."""

    def __init__(self, doc: dict) -> None:
        self.doc = doc
        series = doc["dist_series"]
        self.s = doc["distance_grid_m"]
        self.gap = series["is_gap"]
        self.t, self.v, self.brake = (
            [math.nan if x is None else float(x) for x in series[key]] for key in ("t", "speed_mps", "brake"))
        self.sections = {row["id"]: row for row in doc["segments"]}
        self.clips = doc["cameras"]["clips"]

    def index(self, s_m: float) -> int:
        after = bisect_left(self.s, s_m)
        return min((i for i in (after - 1, after) if 0 <= i < len(self.s)), key=lambda i: abs(self.s[i] - s_m))

    def usable(self, sections: list[dict], start_m: float, end_m: float) -> bool:
        """Whether the evidence covers these sections and both ends of the stretch."""
        rows = [self.sections.get(s["id"]) for s in sections]
        ends = (self.index(start_m), self.index(end_m))
        return (all(row is not None and eligible_segment(row) for row in rows)
                and all(math.isfinite(self.t[i]) and not self.gap[i] for i in ends))

    def pressed(self, zone: dict) -> float:
        """Where the pedal went down for a braking. The zone begins where the car slows, which can be at the lift."""
        i = next(i for i in range(self.index(zone["brake_start_m"]), len(self.s)) if self.brake[i] >= PEDAL_DOWN)
        while i and self.brake[i - 1] >= PEDAL_DOWN:
            i -= 1
        return self.s[i]

    def elapsed(self, start_m: float, end_m: float) -> float:
        return self.t[self.index(end_m)] - self.t[self.index(start_m)]

    def moment(self, s_m: float) -> str:
        """The frame time at a station, written like a recording key."""
        t = self.t[self.index(s_m)]
        if not math.isfinite(t):
            raise ValueError(f"The recording has no time at {s_m} m.")
        clip = next((c for c in self.clips if t <= c["end_run_t"]), self.clips[-1])
        return f"{clip['stamp']}@{clip['clip_pts_start'] + t - clip['start_run_t']:.4f}"

    def station(self, moment: str) -> float:
        """Where the car was at that frame. A moment outside the pass gives the nearer end of the course."""
        stamp, _, pts = moment.partition("@")
        clip = next((c for c in self.clips if c["stamp"] == stamp), None)
        if clip is None:
            return self.s[0 if stamp < self.clips[0]["stamp"] else -1]
        t = clip["start_run_t"] + float(pts) - clip["clip_pts_start"]
        return self.s[min((i for i, x in enumerate(self.t) if math.isfinite(x)), key=lambda i: abs(self.t[i] - t))]


def _cone_sightings(bundle: dict, trace: Trace, cone_ids: list[str]) -> list[dict]:
    """Where to look. A course can pass one cone twice, so match the pass by time."""
    qa = (bundle.get("calibration") or {}).get("qa") or {}
    cues = ((qa.get("rear_review") or {}).get("runs") or {}).get(trace.doc["id"]) or []
    cones = {c["id"]: c for c in bundle.get("cones") or []}
    found = []
    for cue in cues:
        if cue["cone_id"] not in cone_ids or not cue.get("review"):
            continue
        clip = next((c for c in trace.clips if cue["relpath"] in (c.get("files") or {}).values()), None)
        s_m = None
        if clip:
            seen = clip["start_run_t"] + cue["pts_s"] - clip["clip_pts_start"]
            seen -= (clip.get("cam_offsets_s") or {}).get(cue["camera"]) or 0.0
            passed = [s for s, t in zip(trace.s, trace.t) if t <= seen]
            stations = [a["s_m"] for a in (cones.get(cue["cone_id"]) or {}).get("approaches") or []]
            if passed and stations:
                s_m = min(stations, key=lambda s: abs(s - passed[-1]))
        found.append({"cone_id": cue["cone_id"], "s_m": s_m, "camera": cue["camera"],
                      "relpath": cue["relpath"], "pts_s": cue["pts_s"]})
    return found


def _section_at(sections: list[dict], s_m: float) -> dict:
    """The section that holds a station. The reconstruction rounds the end of the course, so the last one has no end here."""
    return next(r for r in reversed(sections) if r["start_m"] <= s_m)


def _stretches(bundle: dict, a: Trace, b: Trace):
    """Joined sections with the time that `a` lost to `b` and still had lost beside them."""
    rows = bundle["segments"]
    usable = [all(t.usable([row], row["start_m"], row["end_m"]) for t in (a, b)) for row in rows]

    def lost(i: int, j: int) -> float:
        span = rows[i]["start_m"], rows[j]["end_m"]
        return a.elapsed(*span) - b.elapsed(*span)

    for i in range(len(rows)):
        for j in range(i, min(i + MAX_SECTIONS, len(rows))):
            if not usable[j]:
                break
            starts = [i] + ([i - 1] if i and usable[i - 1] else [])
            ends = [j] + ([j + 1] if j + 1 < len(rows) and usable[j + 1] else [])
            unchecked = [rows[k]["id"] for k in (i - 1, j + 1) if 0 <= k < len(rows) and not usable[k]]
            yield rows[i:j + 1], lost(i, j), [lost(x, y) for x in starts for y in ends], unchecked


def _braking(last: Trace, other: Trace, place_m: float) -> dict | None:
    """The braking during which both passes were at `place_m`, or None.

    The reconstruction measures each pass in the braking zones of the event. Two brakings
    in one zone that do not overlap are different ones, so they are not compared.
    """
    found = None
    zones = {z["id"]: z for z in other.doc["braking_zones"]}
    for own in last.doc["braking_zones"]:
        theirs = zones.get(own["id"])
        if theirs and own["mech_brake_used"] and theirs["mech_brake_used"]:
            starts = last.pressed(own), other.pressed(theirs)
            ends = own["brake_release_m"], theirs["brake_release_m"]
            if max(starts) <= min(ends) and min(starts) <= place_m <= max(ends):
                found = {"last": starts[0], "target": starts[1], "segment_id": own["linked_segment_id"]}
    return found


def _describe(sections: list[dict], lost: float, kept: float, unchecked: list[str], last: Trace, other: Trace) -> dict:
    """State what differed. `slow` is the pass that lost the time, `fast` the one that did not."""
    slow, fast = (last, other) if lost > 0 else (other, last)
    start, end = sections[0]["start_m"], sections[-1]["end_m"]
    first, final = last.index(start), last.index(end)
    half = RATE_SPAN // 2
    seen = [i for i in range(first + half, final - half + 1)
            if not any(t.gap[k] for t in (slow, fast) for k in (i - half, i, i + half))]
    # Where the clocks parted fastest. That counts a longer line as well as a lower speed.
    worst = max(seen, key=lambda i: slow.t[i + half] - slow.t[i - half] - fast.t[i + half] + fast.t[i - half])
    # The car enters the section where the time went, not the stretch, with the speed that matters there.
    place = _section_at(sections, last.s[worst])
    braking = _braking(last, other, last.s[worst])
    paths = {name: sum(t.sections[r["id"]]["path_length_m"] for r in sections)
             for name, t in (("last", last), ("target", other))}

    def speeds(i: int) -> dict:
        return {"s_m": last.s[i], "last_mps": last.v[i], "target_mps": other.v[i]}

    result = {
        "start_m": start, "end_m": end, "segment_ids": [r["id"] for r in sections],
        "from": last.moment(start), "to": last.moment(end),
        "time_s": round(abs(lost), 4), "kept_s": round(abs(kept), 4),
        "unchecked_sections": unchecked, "entry": speeds(last.index(place["start_m"])), "widest": speeds(worst),
        "braking": braking, "path_m": {k: round(v, 2) for k, v in paths.items()},
    }
    if lost > 0:
        entry, there = result["entry"], result["widest"]
        extra_path_s = (paths["last"] - paths["target"]) / max(there["target_mps"], 1.0)
        early = braking is not None and braking["target"] - braking["last"] >= BRAKE_STEP_M
        if (entry["last_mps"] - entry["target_mps"] >= SPEED_STEP_MPS
                and there["target_mps"] - there["last_mps"] >= SPEED_STEP_MPS):
            result["change"] = "arrive_slower"
        # A car that was not slower where the time went must have driven a longer way there.
        elif extra_path_s >= lost / 2 or there["last_mps"] >= there["target_mps"]:
            result["change"] = "shorter_line"
        elif early:
            result["change"] = "brake_later"
        else:
            result["change"] = "carry_speed"
    return result


def _pick(bundle: dict, last: Trace, target: Trace, sign: int, without: list[str] = ()) -> dict | None:
    """The largest loss (sign 1) or gain (sign -1) that its neighbours leave standing, on the fewest sections."""
    found = [(min(sign * x for x in nearby), sections, lost, unchecked)
             for sections, lost, nearby, unchecked in _stretches(bundle, last, target)
             if not any(r["id"] in without for r in sections)]
    kept, sections, lost, unchecked = max(found, key=lambda f: (round(f[0], 6), -len(f[1])), default=(0.0, None, None, None))
    return _describe(sections, lost, kept, unchecked, last, target) if kept >= MIN_LOSS_S else None


def _outcome(bundle: dict, plan: dict, load, last: Trace) -> dict:
    """Did the planned stretch get faster? Compare with the run that the plan followed."""
    rows = {r["id"]: r for r in bundle["runs"]}
    before = rows[plan["after_run_id"]]
    covered = [r for r in bundle["segments"] if r["id"] in plan["segment_ids"]]
    result = {"text": plan["text"], "segment_ids": plan["segment_ids"], "after_run_id": before["id"],
              "after_label": before["label"], "change_s": None, "to_target_s": None, "target_label": None}

    def difference(other: Trace) -> float | None:
        span = plan["start_m"], plan["end_m"]
        if not covered or not all(t.usable(covered, *span) for t in (last, other)):
            return None
        return round(last.elapsed(*span) - other.elapsed(*span), 4)

    result["change_s"] = difference(load(before["id"]))
    goal = rows.get(plan["target_run_id"])
    if goal is not None and goal["id"] != last.doc["id"]:
        result["target_label"] = goal["label"]
        result["to_target_s"] = difference(load(goal["id"]))
    return result


def _race_times(rows: list[dict]) -> dict[str, float]:
    """The time by which each clean run ranks, with a missing official time estimated as in the reconstruction's `rank_runs`.

    `rank_runs` takes the estimate from the rows that it ranks. The brief ranks parts of the
    field, and those must keep the estimate of the whole field.
    """
    clean = [r for r in rows if raw_finish(r) and eligible_source(r)]
    offsets = [r["official_time_s"] - r["telemetry_time_s"] for r in clean if r["official_time_s"] is not None]
    offset = median(offsets) if offsets else 0.0
    return {r["id"]: r["telemetry_time_s"] + offset if r["official_time_s"] is None else r["official_time_s"]
            for r in clean}


def _flagged_sections(bundle: dict, row: dict, trace: Trace) -> list[str]:
    """Sections where this pass may have hit a cone. A pass that was settled with zero cones has none."""
    if not (row["open_cones"] or row["cone_penalties"]):
        return []
    sightings = _cone_sightings(bundle, trace, (row.get("review") or {}).get("review_cones") or [])
    places = {_section_at(bundle["segments"], c["s_m"])["id"] for c in sightings if c["s_m"] is not None}
    return [s["id"] for s in bundle["segments"] if s["id"] in places]


def _field(passes: list[dict], row: dict) -> tuple[dict | None, list[dict], bool]:
    """The pass to beat for `row`, the passes that would replace it if their open flags are cleared, and whether `row` leads."""
    times = _race_times(passes)

    def counts(r: dict) -> bool:
        return r["id"] in times and not r.get("suspected_off_course")

    def fastest(rows: list[dict]) -> dict | None:
        return min(raw_order(rows), key=lambda r: times[r["id"]], default=None)

    # A lap that a flag may still change is no target yet. Name it when settling its flag would make it one.
    rivals = [r for r in passes if r is not row and counts(r)]
    goal = fastest([r for r in rivals if not r["open_cones"]])
    unsettled = [r for r in rivals if r["open_cones"] and fastest([goal, r] if goal else [r]) is r]
    return goal, unsettled, goal is not None and counts(row) and fastest([goal, row]) is row


def _asked(bundle: dict, passes: list[dict], load) -> dict | None:
    """The stretch to fix after the newest of these passes, in the form of a plan without words.

    It uses only these passes, with the entries of today. An entry that came later can
    therefore name another stretch than the driver saw at that time.
    """
    row = passes[-1]
    goal, _, _ = _field(passes, row)
    fix = goal and _pick(bundle, load(row["id"]), load(goal["id"]), 1)
    return fix and {"text": None, "after_run_id": row["id"], "target_run_id": goal["id"],
                    **{key: fix[key] for key in ("start_m", "end_m", "segment_ids")}}


def brief(bundle: dict, load_run, *, run_id: str | None = None, plans: list[dict] = ()) -> dict | None:
    """Build the brief for the newest pass, or for `run_id`.

    Each run in `bundle` lists its unsettled rear-camera flags in `open_cones`.
    `load_run` maps a run ID to its run document. `plans` come from `located`.
    """
    load = lru_cache(maxsize=None)(lambda rid: Trace(load_run(rid)))

    passes = sorted((r for r in bundle["runs"] if not r.get("excluded")), key=lambda r: r["start_wall_iso"])
    if run_id is not None:
        row = next((r for r in passes if r["id"] == run_id), None)
        if row is None:
            raise ValueError(f"{run_id} is not a recorded run in this comparison.")
    elif passes:
        row = passes[-1]
    else:
        return None
    last = load(row["id"])

    def entry(r: dict) -> dict:
        cones = r["open_cones"]
        return {"run_id": r["id"], "label": r["label"], "recording_key": r["recording_key"],
                "time_s": r["telemetry_time_s"] if raw_finish(r) else None,
                "official_time_s": r.get("official_time_s"), "cone_penalties": r.get("cone_penalties") or 0,
                "open_cones": _cone_sightings(bundle, load(r["id"]), cones) if cones else []}

    goal, unsettled, leads = _field(passes, row)
    result = {"last": entry(row), "target": None, "leads": leads,
              "unsettled": [entry(r) for r in unsettled],
              "fix": None, "keep": None, "flagged_sections": _flagged_sections(bundle, row, last),
              "short_sections": [s["id"] for s in bundle["segments"] if last.sections.get(s["id"], {}).get("off_course")],
              "plan": None, "outcome": None}
    result["plan"] = next((p for p in plans if p["after_run_id"] == row["id"]), None)
    before = passes[:passes.index(row)]
    if before:
        asked = next((p for p in plans if p["after_run_id"] == before[-1]["id"]), None) or _asked(bundle, before, load)
        result["outcome"] = asked and _outcome(bundle, asked, load, last)
    if goal is None:
        return result

    result["target"] = entry(goal)
    other = load(goal["id"])
    result["fix"] = _pick(bundle, last, other, 1)
    result["keep"] = _pick(bundle, last, other, -1, without=result["flagged_sections"])
    return result


def _speeds(stretch: dict, last: Trace, other: Trace) -> dict:
    """Both speeds over a stretch and its approach, for a chart. A station without evidence is None."""
    rows = range(last.index(stretch["start_m"] - CHART_LEAD_M), last.index(stretch["end_m"]) + 1)

    def speed(trace: Trace, i: int) -> float | None:
        return None if trace.gap[i] or not math.isfinite(trace.v[i]) else trace.v[i]

    return {"s_m": [last.s[i] for i in rows],
            "last_mps": [speed(last, i) for i in rows], "target_mps": [speed(other, i) for i in rows]}


def race_day(bundle: dict, load_run, plans: list[dict]) -> dict:
    """What the race-day page shows of one event. It has the brief of every pass and the names and times that the words need."""
    load_run = lru_cache(maxsize=None)(load_run)
    rows = sorted((r for r in bundle["runs"] if not r.get("excluded")), key=lambda r: r["start_wall_iso"])
    briefs = {}
    for row in rows:
        found = briefs[row["id"]] = brief(bundle, load_run, run_id=row["id"], plans=plans)
        for flagged in (found["last"], *found["unsettled"]):  # The page has no clips, so it needs no file names.
            flagged["open_cones"] = [{key: cue[key] for key in ("cone_id", "s_m")} for cue in flagged["open_cones"]]
        if found["fix"]:
            found["fix"]["speeds"] = _speeds(found["fix"], *(Trace(load_run(found[r]["run_id"])) for r in ("last", "target")))
    return {
        "best_clean_run_id": bundle["best_clean_run_id"],
        "course": {"s_m": bundle["course"]["s_m"],
                   "centerline_xy": [[round(v, 2) for v in point] for point in bundle["course"]["centerline_xy"]]},
        "segments": [{key: s[key] for key in ("id", "name", "start_m", "end_m")} for s in bundle["segments"]],
        "runs": [{**{key: r[key] for key in ("id", "label", "recording_key", "telemetry_time_s", "official_time_s",
                                            "cone_penalties", "dnf", "is_partial", "suspected_off_course", "open_cones")},
                  "video_clips": [{key: c[key] for key in ("stamp", "clip_pts_start", "clip_pts_end")} for c in r["video_clips"]]}
                 for r in rows],
        "briefs": briefs,
    }


def _run_of(key: str | None, recorded: list[dict]) -> str | None:
    return next(iter(bind_overrides({key: None}, recorded)[0]), None) if key else None


def _sections_between(bundle: dict, start_m: float, end_m: float) -> list[str]:
    """The sections that name a stretch. A new analysis can divide the course anew, so each shares at least half of the shorter of the two."""
    found = []
    for r in bundle["segments"]:
        shared = min(end_m, r["end_m"]) - max(start_m, r["start_m"])
        if shared > 0 and 2 * shared >= min(end_m - start_m, r["end_m"] - r["start_m"]):
            found.append(r["id"])
    return found


def located(plans: list[dict], bundle: dict, recorded: list[dict], load_run) -> list[dict]:
    """Attach today's run IDs, stations and sections to the saved plans."""
    found = []
    for p in plans:
        after = _run_of(p["after"], recorded)
        if after:
            trace = Trace(load_run(after))
            start, end = trace.station(p["from"]), trace.station(p["to"])
            found.append({**p, "after_run_id": after, "target_run_id": _run_of(p["target"], recorded),
                          "start_m": start, "end_m": end, "segment_ids": _sections_between(bundle, start, end)})
    return found


def with_plan(plans: list[dict], bundle: dict, recorded: list[dict], load_run, payload: dict, now: str) -> list[dict]:
    """Save one plan per run. An empty text clears it.

    `after` and `target` are recording keys, `from` and `to` are moments of the run. They
    hold in every analysis, so a page can send them from an older one.
    """
    after = _run_of(payload.get("after"), recorded)
    if after is None:
        raise ValueError("The recording of this run is no longer in the analysis. Reload the event.")
    kept = [p for p in plans if _run_of(p["after"], recorded) != after]
    text = str(payload.get("text") or "").strip()[:240]
    if not text:
        return kept
    trace = Trace(load_run(after))
    start, end = str(payload.get("from")), str(payload.get("to"))
    if not _sections_between(bundle, trace.station(start), trace.station(end)):
        raise ValueError("The plan names no segment of this run.")
    return [*kept, {"after": payload["after"], "target": payload.get("target"),
                    "from": start, "to": end, "text": text, "saved_at": now}]
