"""Associate results and manual edits with their recording, independent of pass numbering."""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime
from pathlib import PureWindowsPath

import numpy as np


def result_integer(value, field):
    """Parse counts and identifiers without silently truncating a recording key."""
    if isinstance(value, str) and value.strip().isdecimal():
        value = int(value)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    minimum = 1 if field == "run_number" else 0
    if type(value) is not int or value < minimum:
        raise ValueError(f"{field} must be a whole number of at least {minimum}.")
    if field == "cone_penalties" and value > 50:
        raise ValueError("cone_penalties cannot exceed 50.")
    return value


def recording_key(clips):
    """A frame time well inside the recording survives modest gate trims at either end."""
    clip = max(clips, key=lambda c: c["clip_pts_end"] - c["clip_pts_start"])
    midpoint = (clip["clip_pts_start"] + clip["clip_pts_end"]) / 2
    return f"{clip['stamp']}@{midpoint:.6f}"


def bind_overrides(entries, runs):
    """Resolve each key to exactly one pass. Explicit hand-written run IDs refer to that slot."""
    by_id = {}
    missing = []
    for key in entries:
        stamp, sep, offset = key.partition("@")
        if sep:
            at = float(offset)
            if not stamp or not math.isfinite(at) or at < 0:
                raise ValueError(f"Invalid recording key {key!r} in configs/run_overrides.json.")
            matches = [
                r["run_id"]
                for r in runs
                if any(
                    c["stamp"] == stamp and c["clip_pts_start"] <= at <= c["clip_pts_end"] for c in r["clips"]
                )
            ]
        else:
            matches = [r["run_id"] for r in runs if r["run_id"] == key]
        if not matches:
            missing.append(key)
        elif len(matches) > 1 or matches[0] in by_id:
            raise ValueError(
                f"Ambiguous edit {key} in configs/run_overrides.json. Check the source recording."
            )
        else:
            by_id[matches[0]] = key
    return by_id, missing


def _time(clock):
    if not clock:
        return None
    h, m, s = clock.split(":")
    hour, minute, sec = int(h), int(m), float(s)
    if not (0 <= hour < 24 and 0 <= minute < 60 and 0 <= sec < 60):
        raise ValueError(f"Invalid wall clock {clock!r}. Use HH:MM:SS.")
    return 3600 * hour + 60 * minute + sec


def _recorded_start(run):
    if run.get("start_wall_iso"):
        when = datetime.fromisoformat(run["start_wall_iso"].replace("Z", "+00:00"))
        return when.hour * 3600 + when.minute * 60 + when.second + when.microsecond / 1e6
    return _time(run.get("clock_str"))


def _file_matches(run, row, root):
    """A file may cover more than one pass. Use the exposure counter when provided."""
    # Event folders can move between Windows and macOS.
    wanted = PureWindowsPath(row["start_file"]).name.casefold()
    indices = [c["clip_idx"] for c in run["clips"] if PureWindowsPath(c["relpath"]).name.casefold() == wanted]
    if not indices:
        return False
    if row.get("start_seq") is None:
        return True
    with np.load(root / "trajectories" / (run["run_id"] + ".npz"), allow_pickle=False) as data:
        return bool(np.any(np.isin(data["clip_idx"], indices) & (data["seq"] == row["start_seq"])))


def _match_results(runs, reports, root, issues):
    # Match explicit records first. Wall-clock matches need reciprocal, unique
    # nearest neighbours, so reordering a results sheet cannot break a tie.
    chosen = {}
    for exact in (True, False):
        by_row = defaultdict(list)
        by_run = defaultdict(list)
        for i, row in enumerate(reports):
            if bool(row.get("start_file")) != exact:
                continue
            if row.get("start_seq") is not None:
                if not exact:
                    raise ValueError(f"Row {i + 1} needs a start_file to identify its start_seq.")
                row = dict(row, start_seq=result_integer(row["start_seq"], "start_seq"))
            if not exact:
                launch, finish = _time(row.get("launch")), _time(row.get("finish_proxy"))
                if launch is None and finish is None:
                    continue  # A posted result with no recording anchor is informational.
            for run in runs:
                rid = run["run_id"]
                if rid in chosen:
                    continue
                if exact:
                    if not _file_matches(run, row, root):
                        continue
                    delta = 0.0
                    method = "file+counter" if row.get("start_seq") is not None else "file"
                else:
                    start = _recorded_start(run)
                    missing_start = run.get("status") == "partial_start"
                    if start is None:
                        continue
                    if launch is not None and not missing_start:
                        target, recorded, tolerance, method = launch, start, 30.0, "launch"
                    elif finish is not None and (launch is None or missing_start):
                        target = finish
                        recorded = start + float(run.get("elapsed_s") or 0.0)
                        tolerance, method = (40.0 if missing_start else 25.0), "finish"
                    else:
                        continue
                    delta = abs((recorded - target + 43200.0) % 86400.0 - 43200.0)
                    if delta > tolerance:
                        continue
                by_row[i].append((delta, rid, method))
                by_run[rid].append((delta, i))
            if i not in by_row:
                issues.append(
                    {
                        "relpath": "configs/reported-results.json",
                        "code": "unmatched_result",
                        "message": f"Row {i + 1} matched no run. Check its launch time or start file.",
                    }
                )
        for i, options in by_row.items():
            options.sort()
            delta, rid, method = options[0]
            reverse = sorted(by_run[rid])
            if (
                (len(options) > 1 and options[1][0] == delta)
                or reverse[0][1] != i
                or (len(reverse) > 1 and reverse[1][0] == delta)
            ):
                issues.append(
                    {
                        "relpath": "configs/reported-results.json",
                        "code": "ambiguous_result",
                        "message": f"Row {i + 1} has no unique recording match. Check its launch time or source file.",
                    }
                )
                continue
            chosen[rid] = (reports[i], method)
    return chosen


def official_seconds(value):
    if value is None or value == "":
        return None
    if not isinstance(value, (int, float, str)):
        raise ValueError("Enter an official time in seconds.")
    seconds = float(value)
    if isinstance(value, bool) or not math.isfinite(seconds) or not 0 < seconds <= 3600:
        raise ValueError(f"Invalid official time {value!r}. Enter a positive number of seconds.")
    return seconds


def results_for(runs, reported, overrides, root):
    reports = reported.get("runs", [])
    entries = overrides.get("runs", {})
    if not isinstance(reports, list) or not isinstance(entries, dict):
        raise ValueError("Expected a list of reported runs and an object of overrides.")
    if not all(isinstance(row, dict) for row in reports) or not all(
        isinstance(entry, dict) for entry in entries.values()
    ):
        raise ValueError("Each reported result or saved edit must be an object.")
    keys, missing = bind_overrides(entries, runs)
    issues = [
        {
            "relpath": "configs/run_overrides.json",
            "code": "unmatched_edit",
            "message": f"Saved edit {k} has no recording in this analysis.",
        }
        for k in missing
    ]
    matched = _match_results(runs, reports, root, issues)
    merged = {}
    for i, run in enumerate(runs, 1):
        rid = run["run_id"]
        rep, method = matched.get(rid, ({}, None))
        edit = entries.get(keys.get(rid), {})
        number = edit.get("run_number", rep.get("run"))
        if number is None and not reports:
            number = run.get("run_number")
        partial = run.get("activity_type") == "partial" or str(run.get("status", "")).startswith("partial")
        if number is not None:
            number = result_integer(number, "run_number")
            label = f"Run {number}"
        elif reports:
            label = f"Unmatched Pass {i}"
        else:
            label = run.get("label") or f"Pass {i}"
        if partial and "(partial)" not in label:
            label += " (partial)"
        seconds = official_seconds(edit.get("official_time_s", rep.get("reported_seconds")))
        penalties = result_integer(edit.get("cone_penalties", rep.get("cone_penalties", 0)), "cone_penalties")
        dnf = edit.get("dnf", rep.get("dnf", False))
        excluded = edit.get("excluded", False)
        if not isinstance(dnf, bool) or not isinstance(excluded, bool):
            raise ValueError(f"Invalid DNF or exclusion for {rid}. Check the results and overrides.")
        merged[rid] = dict(
            label=str(edit.get("label") or label),
            run_number=number,
            official_time_s=seconds,
            cone_penalties=penalties,
            dnf=dnf,
            excluded=excluded,
            notes=str(edit.get("notes", rep.get("notes", "")) or ""),
            recording_key=recording_key(run["clips"]),
            official_source=("dashboard" if "official_time_s" in edit else method)
            if seconds is not None
            else None,
        )
    return merged, issues
