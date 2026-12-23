"""A text summary of one event's times, coverage and open checks."""

from __future__ import annotations

from collections import Counter

from raceapp.analytics.ranking import raw_order


def report(bundle: dict) -> str:
    """Compact, human-readable evidence summary."""

    def clock(value):
        return f"{value:.4f}" if value is not None else "-"

    review = bundle.get("review") or {}
    rows = bundle["runs"]
    ranks = {r["id"]: str(i) for i, r in enumerate(raw_order(rows), 1)}
    best = bundle.get("best_clean_run_id")
    optimal = bundle.get("theoretical_optimal") or {}
    lines = [
        f"{bundle['name']}   {len(rows)} runs   {len(bundle['segments'])} segments   "
        f"{len(bundle['cones'])} cones",
        f"Best run  {best or 'none'}   Optimal lap  {clock(optimal.get('time_s'))}",
        "Run      Rank  Recorded  Official  Start / finish      Coverage   Notes",
    ]
    for r in rows:
        rid = r["id"]
        rev = r.get("review") or {}
        cues = []
        if r.get("dnf"):
            cues.append("DNF")
        if r.get("excluded"):
            cues.append("excluded")
        if r.get("is_partial"):
            cues.append("partial")
        if r.get("cone_penalties"):
            cues.append(f"{r['cone_penalties']} cones scored")
        if r.get("suspected_off_course"):
            cues.append("check line")
        if r["open_cones"]:
            cues.append("review " + " ".join(r["open_cones"]))
        if rev.get("gaps"):
            cues.append(f"max gap {max(g['duration_s'] for g in rev['gaps']):.3f}s")
        if rev.get("unusable_splits"):
            cues.append("not compared " + " ".join(rev["unusable_splits"]))
        timing = " / ".join(
            rev.get(k, "-").removesuffix("_tripods") for k in ("start_source", "finish_source")
        )
        pct = f"{rev['observed_pct']:.2f}%" if "observed_pct" in rev else "-"
        lines.append(
            f"{rid:<8} {ranks.get(rid, '-'):>3}  {clock(r.get('telemetry_time_s')):>7}  "
            f"{clock(r.get('official_time_s')):>8}   {timing:<19} {pct:>7}   {', '.join(cues)}".rstrip()
        )
    issues = bundle.get("issues") or []
    if issues:
        counts = Counter(issue.get("code", "other") for issue in issues)
        lines.append(
            "Recording checks   " + "   ".join(f"{code} × {count}" for code, count in sorted(counts.items()))
        )
        if not rows:
            for code in counts:
                issue = next(i for i in issues if i.get("code", "other") == code)
                lines.append(f"  {issue.get('relpath', '')}   {issue.get('message', code)}")
    if not review:
        lines.append("Reprocess from the original clips for timing and cone checks.")
    else:
        checks = review["official_check"]
        if "loo_median_abs_s" in checks:
            lines.append(
                f"Official timing   {checks['count']} clean pairs   "
                f"recorded minus official median {checks['median_raw_minus_official_s']:+.4f}s   "
                f"leave-one-out absolute median {checks['loo_median_abs_s']:.4f}s   "
                f"max {checks['loo_max_abs_s']:.4f}s ({checks['worst_run_id']})"
            )
        else:
            lines.append(
                f"Official timing   {checks['count']} clean pairs. Need at least 3 to check the offset."
            )
        if review["has_cone_map"]:
            lines.append(
                f"Slaloms   {review['slalom_checks']} checked   "
                f"{len(review['unverified_slaloms'])} unverified   {len(review['review_slaloms'])} flagged"
            )
            lines.append(
                f"Rear views   {review['rear_checks']}/{review['rear_candidates']} evaluated   "
                f"{review['review_passes']} flagged for visual review. Scores unchanged."
            )
        else:
            lines.append("No verified cone map. Full processing is needed for clearances.")
    return "\n".join(lines)
