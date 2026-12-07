"""Deterministic, evidence-backed motorsport coaching engine ranked by recoverable time."""
from __future__ import annotations

from typing import Any

FT_PER_M = 3.280839895


def _fmt_room(meters: float) -> str:
    return f"{meters * FT_PER_M:.1f} ft ({meters:.2f} m)"


def _item(
    *,
    run_id: str,
    compare_run_id: str | None,
    segment_id: str,
    segment_name: str,
    category: str,
    severity: str,
    potential_gain_s: float,
    headline: str,
    detail: str,
    focus_m: float,
    metrics: dict[str, Any],
) -> dict[str, Any]:
    return {
        "rank": 0,
        "run_id": run_id,
        "compare_run_id": compare_run_id,
        "segment_id": segment_id,
        "segment_name": segment_name,
        "category": category,
        "severity": severity,
        "potential_gain_s": round(max(0.0, float(potential_gain_s)), 3),
        "headline": headline,
        "detail": detail,
        "focus_m": round(float(focus_m), 1),
        "metrics": metrics,
    }


def generate_coaching(
    runs_data: list[dict[str, Any]],
    segments: list[dict[str, Any]],
    event_braking_zones: list[dict[str, Any]],
    optimal_summary: dict[str, Any],
    grip_envelope: dict[str, float],
    best_clean_run_id: str | None,
) -> list[dict[str, Any]]:
    """Generate per-segment, per-run, and event-level prioritized coaching insights."""
    by_id = {r["id"]: r for r in runs_data}
    purple_map = optimal_summary.get("best_run_by_segment") or {}
    event_peak_brake = float(grip_envelope.get("peak_brake_g") or 1.0)
    event_p98_g = float(grip_envelope.get("p98_combined_g") or 1.1)

    # Map linked_segment_id -> event braking zone index
    bz_by_seg: dict[str, int] = {}
    for z_idx, z in enumerate(event_braking_zones):
        lid = z.get("linked_segment_id")
        if lid and lid not in bz_by_seg:
            bz_by_seg[lid] = z_idx

    sev_rank = {"high": 3, "medium": 2, "info": 1}

    for r in runs_data:
        run_items: list[dict[str, Any]] = []
        for i, seg in enumerate(segments):
            sm = r["segments"][i]
            sm["coaching"] = []
            if not sm["complete"]:
                continue
            if sm.get("off_course"):
                sm["coaching"] = [
                    _item(
                        run_id=r["id"],
                        compare_run_id=None,
                        segment_id=seg["id"],
                        segment_name=seg["name"],
                        category="line_clearance",
                        severity="info",
                        potential_gain_s=0.0,
                        headline=f"Possible off-course / shortcut detected in {seg['name']}",
                        detail=(
                            f"Path length ({sm['path_length_m']:.1f} m) was significantly shorter than consensus "
                            f"(max lateral deviation {sm.get('max_abs_offset_m') or 0.0:.1f} m). Excluded from purple optimal & target recipes."
                        ),
                        focus_m=sm.get("apex_m") or seg["start_m"],
                        metrics={"path_length_m": sm["path_length_m"], "max_abs_offset_m": sm.get("max_abs_offset_m")},
                    )
                ]
                sm["coaching"][0]["rank"] = 1
                continue

            seg_items: list[dict[str, Any]] = []
            # Reference to compare against: prefer purple holder for this segment if different from self,
            # else best_clean_run if different from self.
            ref_id = purple_map.get(seg["id"])
            if ref_id == r["id"] and best_clean_run_id and best_clean_run_id != r["id"]:
                ref_id = best_clean_run_id
            ref_r = by_id.get(ref_id) if (ref_id and ref_id != r["id"]) else None
            rm = ref_r["segments"][i] if (ref_r and ref_r["segments"][i]["complete"] and not ref_r["segments"][i].get("off_course")) else None
            ref_label = ref_r["label"] if ref_r else None

            dt_loss = float(sm["split_s"] - rm["split_s"]) if (rm and sm["split_s"] and rm["split_s"]) else 0.0
            apex_m = float(sm["apex_m"] if sm["apex_m"] is not None else 0.5 * (seg["start_m"] + seg["end_m"]))

            # --- 1. BRAKING POINT, ENTRY SPEED & TRAIL-BRAKING ---
            bz_idx = bz_by_seg.get(seg["id"])
            rbz = r["braking_zones"][bz_idx] if bz_idx is not None else None
            ref_bz = ref_r["braking_zones"][bz_idx] if (ref_r and bz_idx is not None) else None

            if rbz and rbz["braked"] and ref_bz and ref_bz["braked"] and dt_loss >= 0.04:
                early_m = (ref_bz["brake_start_m"] - rbz["brake_start_m"]) if (ref_bz["brake_start_m"] is not None and rbz["brake_start_m"] is not None) else 0.0
                dv_entry = (rbz["entry_mph"] - ref_bz["entry_mph"]) if (rbz["entry_mph"] is not None and ref_bz["entry_mph"] is not None) else 0.0
                dv_exit = (sm["exit_mph"] - rm["exit_mph"]) if (sm["exit_mph"] is not None and rm["exit_mph"] is not None) else 0.0

                if early_m >= 2.5 and dv_entry <= -0.8:
                    seg_items.append(
                        _item(
                            run_id=r["id"],
                            compare_run_id=ref_r["id"],
                            segment_id=seg["id"],
                            segment_name=seg["name"],
                            category="braking",
                            severity="high" if dt_loss >= 0.15 else "medium",
                            potential_gain_s=dt_loss,
                            headline=f"Brake {early_m:.1f} m later into {seg['name']} (+{dt_loss:.2f}s)",
                            detail=(
                                f"Compared to {ref_label}, you started braking {early_m:.1f} m earlier "
                                f"({rbz['brake_start_m']:.0f} m vs {ref_bz['brake_start_m']:.0f} m), "
                                f"dropping entry speed by {abs(dv_entry):.1f} mph "
                                f"(peak decel {rbz['peak_decel_g']:.2f}g vs {ref_bz['peak_decel_g']:.2f}g)."
                            ),
                            focus_m=rbz["brake_start_m"],
                            metrics={
                                "early_m": round(early_m, 1),
                                "brake_start_m": rbz["brake_start_m"],
                                "ref_brake_start_m": ref_bz["brake_start_m"],
                                "peak_decel_g": rbz["peak_decel_g"],
                                "ref_peak_decel_g": ref_bz["peak_decel_g"],
                                "dt_loss_s": round(dt_loss, 3),
                            },
                        )
                    )
                elif early_m <= -2.5 and dv_exit <= -1.2:
                    seg_items.append(
                        _item(
                            run_id=r["id"],
                            compare_run_id=ref_r["id"],
                            segment_id=seg["id"],
                            segment_name=seg["name"],
                            category="braking",
                            severity="high" if dt_loss >= 0.15 else "medium",
                            potential_gain_s=dt_loss,
                            headline=f"Over-drove entry into {seg['name']} — hurt exit by {abs(dv_exit):.1f} mph",
                            detail=(
                                f"Braked {abs(early_m):.1f} m later than {ref_label} "
                                f"({rbz['brake_start_m']:.0f} m vs {ref_bz['brake_start_m']:.0f} m), "
                                f"but exited {abs(dv_exit):.1f} mph slower ({sm['exit_mph']:.1f} vs {rm['exit_mph']:.1f} mph). "
                                f"Brake slightly earlier to rotate cleanly and get back to throttle sooner."
                            ),
                            focus_m=rbz["brake_start_m"],
                            metrics={
                                "late_m": round(abs(early_m), 1),
                                "exit_mph": sm["exit_mph"],
                                "ref_exit_mph": rm["exit_mph"],
                                "dt_loss_s": round(dt_loss, 3),
                            },
                        )
                    )
                elif ref_bz["trail_brake_dist_m"] >= 6.0 and rbz["trail_brake_dist_m"] <= ref_bz["trail_brake_dist_m"] - 4.0:
                    seg_items.append(
                        _item(
                            run_id=r["id"],
                            compare_run_id=ref_r["id"],
                            segment_id=seg["id"],
                            segment_name=seg["name"],
                            category="braking",
                            severity="medium",
                            potential_gain_s=dt_loss * 0.7,
                            headline=f"Carry trail-braking deeper into {seg['name']}",
                            detail=(
                                f"{ref_label} blended braking with cornering for {ref_bz['trail_brake_dist_m']:.0f} m "
                                f"vs your {rbz['trail_brake_dist_m']:.0f} m. Keeping light brake/regen pressure into turn-in "
                                f"loads the front tires for sharper rotation."
                            ),
                            focus_m=rbz["brake_release_m"] or seg["start_m"],
                            metrics={
                                "trail_brake_dist_m": rbz["trail_brake_dist_m"],
                                "ref_trail_brake_dist_m": ref_bz["trail_brake_dist_m"],
                            },
                        )
                    )

            # Absolute braking-strength opportunity (works even on Heat 1 Run 1!)
            if rbz and rbz["braked"] and rbz["speed_drop_mph"] >= 10.0 and rbz["peak_decel_g"] < 0.72 * event_peak_brake and rbz["peak_decel_g"] < 0.85:
                est_gain = min(0.25, max(0.04, 0.008 * rbz["braking_dist_m"] * (1.0 - rbz["peak_decel_g"] / max(event_peak_brake, 0.8))))
                seg_items.append(
                    _item(
                        run_id=r["id"],
                        compare_run_id=None,
                        segment_id=seg["id"],
                        segment_name=seg["name"],
                        category="braking",
                        severity="medium",
                        potential_gain_s=est_gain,
                        headline=f"Harder initial braking into {seg['name']} ({rbz['peak_decel_g']:.2f}g peak)",
                        detail=(
                            f"Decelerated {rbz['speed_drop_mph']:.1f} mph over {rbz['braking_dist_m']:.0f} m at "
                            f"{rbz['peak_decel_g']:.2f}g peak (car/surface capable of {event_peak_brake:.2f}g). "
                            f"Firmer initial brake hit lets you brake later and shorten the braking zone."
                        ),
                        focus_m=rbz["brake_start_m"],
                        metrics={"peak_decel_g": rbz["peak_decel_g"], "event_peak_brake_g": event_peak_brake},
                    )
                )

            # --- 2. THROTTLE PICKUP, EXIT SPEED & COASTING DEAD-TIME ---
            if rm is not None and dt_loss >= 0.04:
                dv_exit = (sm["exit_mph"] - rm["exit_mph"]) if (sm["exit_mph"] is not None and rm["exit_mph"] is not None) else 0.0
                d_wot = sm["full_throttle_pct"] - rm["full_throttle_pct"]
                d_t90 = (
                    (sm["throttle_90_m"] - rm["throttle_90_m"])
                    if (sm["throttle_90_m"] is not None and rm["throttle_90_m"] is not None)
                    else 0.0
                )
                if dv_exit <= -1.2 or d_wot <= -12.0 or d_t90 >= 4.0:
                    sub = seg.get("subtype") or ""
                    is_straight_like = seg.get("type") == "straight" or sub in ("launch", "straight", "chute")
                    extra_parts = []
                    if dv_exit <= -0.8:
                        extra_parts.append(f"exited {abs(dv_exit):.1f} mph slower ({sm['exit_mph']:.1f} vs {rm['exit_mph']:.1f} mph)")
                    if d_t90 >= 3.0:
                        extra_parts.append(f"reached 90%+ throttle {d_t90:.1f} m later")
                    if d_wot <= -10.0:
                        extra_parts.append(f"held full throttle {sm['full_throttle_pct']:.0f}% vs {rm['full_throttle_pct']:.0f}%")
                    if not is_straight_like and sm["steering_unwind_delay_s"] is not None and rm["steering_unwind_delay_s"] is not None:
                        d_unw = sm["steering_unwind_delay_s"] - rm["steering_unwind_delay_s"]
                        if d_unw >= 0.12:
                            extra_parts.append(f"unwound steering {d_unw:.2f}s later")

                    if sub == "launch":
                        headline = f"Stronger launch & immediate 100% throttle on {seg['name']} (+{dt_loss:.2f}s)"
                        advice = "Commit to 100% throttle immediately off the launch and hold full pedal cleanly through the gate."
                    elif sub == "chute":
                        headline = f"Stay flat to finish through {seg['name']} (+{dt_loss:.2f}s)"
                        advice = "Hold 100% throttle all the way past the finish beam — avoid an early lift before the line."
                    elif is_straight_like:
                        headline = f"Stay flat longer on {seg['name']} (+{dt_loss:.2f}s)"
                        advice = "Commit to 100% throttle immediately off the corner exit and stay flat until the braking marker."
                    else:
                        headline = f"Earlier throttle / faster exit out of {seg['name']} (+{dt_loss:.2f}s)"
                        advice = "Open steering slightly earlier past apex to commit to full throttle sooner."

                    seg_items.append(
                        _item(
                            run_id=r["id"],
                            compare_run_id=ref_r["id"],
                            segment_id=seg["id"],
                            segment_name=seg["name"],
                            category="throttle_exit",
                            severity="high" if dt_loss >= 0.15 else "medium",
                            potential_gain_s=dt_loss,
                            headline=headline,
                            detail=f"Vs {ref_label}: " + "; ".join(extra_parts) + ". " + advice,
                            focus_m=sm["throttle_90_m"] or (seg["start_m"] if is_straight_like else apex_m),
                            metrics={
                                "exit_mph": sm["exit_mph"],
                                "ref_exit_mph": rm["exit_mph"],
                                "full_throttle_pct": sm["full_throttle_pct"],
                                "ref_full_throttle_pct": rm["full_throttle_pct"],
                                "throttle_90_m": sm["throttle_90_m"],
                                "ref_throttle_90_m": rm["throttle_90_m"],
                                "dt_loss_s": round(dt_loss, 3),
                            },
                        )
                    )

            # Wasted coasting/hesitation dead time (works even on single-run events!)
            if sm["coast_s"] >= 0.30 and seg["type"] != "straight":
                est_gain = max(dt_loss * 0.5, min(0.25, sm["coast_s"] * 0.35))
                seg_items.append(
                    _item(
                        run_id=r["id"],
                        compare_run_id=ref_r["id"] if ref_r else None,
                        segment_id=seg["id"],
                        segment_name=seg["name"],
                        category="throttle_exit",
                        severity="medium" if sm["coast_s"] >= 0.45 else "info",
                        potential_gain_s=est_gain,
                        headline=f"Eliminate {sm['coast_s']:.2f}s coasting hesitation in {seg['name']}",
                        detail=(
                            f"Spent {sm['coast_s']:.2f}s off throttle and off brake below 0.48g lateral load. "
                            f"Transition directly from light trail-braking/regen into maintenance throttle to keep the car settled."
                        ),
                        focus_m=apex_m,
                        metrics={"coast_s": sm["coast_s"]},
                    )
                )

            # --- 3. LINE CHOICE & CONE CLEARANCE ("HOW MUCH ROOM" / "WHICH LINE DOES WHAT") ---
            if sm["near_hit"] and sm["min_clearance_m"] is not None:
                clr_m = sm["min_clearance_m"]
                clr_txt = "< 0.2 ft (tight graze/overlap)" if clr_m <= 0.05 else _fmt_room(clr_m)
                seg_items.append(
                    _item(
                        run_id=r["id"],
                        compare_run_id=None,
                        segment_id=seg["id"],
                        segment_name=seg["name"],
                        category="line_clearance",
                        severity="info",
                        potential_gain_s=0.0,
                        headline=f"Near-hit warning in {seg['name']}: {clr_txt} to cone",
                        detail=(
                            f"Car body passed within {clr_txt} on the {sm['clearance_side']} "
                            f"side (cone {sm['nearest_cone_id'] or 'nearby'}). Great commitment, watch +2s cone penalty risk."
                        ),
                        focus_m=apex_m,
                        metrics={"min_clearance_m": clr_m, "cone_id": sm["nearest_cone_id"]},
                    )
                )
            if sm["apex_inside_room_m"] is not None and sm["apex_inside_room_m"] >= 0.55 and seg["type"] != "straight":
                # Unused inside cone room at apex!
                room = sm["apex_inside_room_m"]
                est_gain = max(dt_loss, min(0.22, 0.08 * room)) if (dt_loss > 0.03 or rm is None) else min(0.15, 0.06 * room)
                seg_items.append(
                    _item(
                        run_id=r["id"],
                        compare_run_id=ref_r["id"] if ref_r else None,
                        segment_id=seg["id"],
                        segment_name=seg["name"],
                        category="line_clearance",
                        severity="high" if (room >= 0.90 and est_gain >= 0.12) else "medium",
                        potential_gain_s=est_gain,
                        headline=f"Left {_fmt_room(room)} unused inside room at {seg['name']} apex",
                        detail=(
                            f"Inside car-to-cone margin near apex ({apex_m:.0f} m) was {_fmt_room(room)}. "
                            f"Tightening closer to the inside apex cone shortens the arc and opens exit room for earlier throttle."
                        ),
                        focus_m=apex_m,
                        metrics={"apex_inside_room_m": room, "apex_m": apex_m},
                    )
                )
            elif seg["subtype"] == "slalom" and sm["min_clearance_m"] is not None and sm["min_clearance_m"] >= 0.65:
                room = sm["min_clearance_m"]
                est_gain = max(dt_loss, min(0.20, 0.08 * room)) if (dt_loss > 0.03 or rm is None) else min(0.12, 0.05 * room)
                seg_items.append(
                    _item(
                        run_id=r["id"],
                        compare_run_id=ref_r["id"] if ref_r else None,
                        segment_id=seg["id"],
                        segment_name=seg["name"],
                        category="line_clearance",
                        severity="medium" if room >= 0.90 else "info",
                        potential_gain_s=est_gain,
                        headline=f"Tighten slalom line in {seg['name']} — closest cone {_fmt_room(room)} away",
                        detail=(
                            f"Minimum clearance to slalom cones was {_fmt_room(room)}. "
                            f"Brushing closer to the cones straightens your path and raises slalom speed."
                        ),
                        focus_m=apex_m,
                        metrics={"min_clearance_m": room},
                    )
                )

            # Path-length vs speed line tradeoff vs reference run
            if rm is not None and dt_loss >= 0.05 and sm["dt_from_distance_s"] is not None and sm["dt_from_speed_s"] is not None:
                dt_d = sm["dt_from_distance_s"]
                dt_v = sm["dt_from_speed_s"]
                d_len = (sm["path_length_m"] - rm["path_length_m"]) if (sm["path_length_m"] and rm["path_length_m"]) else 0.0
                if abs(d_len) >= 0.9 and dt_d >= 0.04:
                    seg_items.append(
                        _item(
                            run_id=r["id"],
                            compare_run_id=ref_r["id"],
                            segment_id=seg["id"],
                            segment_name=seg["name"],
                            category="line_clearance",
                            severity="medium" if dt_d >= 0.10 else "info",
                            potential_gain_s=dt_d,
                            headline=f"Tighten line in {seg['name']} — drove +{d_len:.1f} m extra distance (+{dt_d:.2f}s)",
                            detail=(
                                f"Path length was {sm['path_length_m']:.1f} m vs {ref_label}'s {rm['path_length_m']:.1f} m "
                                f"(distance cost {dt_d:+.2f}s, speed difference {dt_v:+.2f}s, net {dt_loss:+.2f}s)."
                            ),
                            focus_m=apex_m,
                            metrics={
                                "extra_path_m": round(d_len, 2),
                                "dt_from_distance_s": dt_d,
                                "dt_from_speed_s": dt_v,
                            },
                        )
                    )

            # --- 4. CORNERING GRIP, APEX SPEED & UNDERSTEER/BALANCE ---
            if rm is not None and dt_loss >= 0.05 and seg["type"] != "straight":
                dv_apex = (sm["apex_mph"] - rm["apex_mph"]) if (sm["apex_mph"] is not None and rm["apex_mph"] is not None) else 0.0
                s_g = sm["sustained_08s_peak_g"]
                r_g = rm["sustained_08s_peak_g"]
                dg = (s_g - r_g) if (s_g is not None and r_g is not None) else 0.0
                if dv_apex <= -1.3 or dg <= -0.09:
                    grip_note = (
                        f"sustained 0.8s lateral load was {s_g:.2f}g vs {r_g:.2f}g"
                        if (s_g is not None and r_g is not None)
                        else f"peak lateral G was {sm['peak_lat_g']:.2f}g vs {rm['peak_lat_g']:.2f}g"
                    )
                    seg_items.append(
                        _item(
                            run_id=r["id"],
                            compare_run_id=ref_r["id"],
                            segment_id=seg["id"],
                            segment_name=seg["name"],
                            category="grip_balance",
                            severity="high" if dt_loss >= 0.15 else "medium",
                            potential_gain_s=dt_loss,
                            headline=f"Carry +{abs(dv_apex):.1f} mph higher mid-corner speed in {seg['name']} (+{dt_loss:.2f}s)",
                            detail=(
                                f"Minimum speed dropped to {sm['apex_mph']:.1f} mph vs {ref_label}'s {rm['apex_mph']:.1f} mph; "
                                f"{grip_note}. Trust front grip and roll more speed to the apex."
                            ),
                            focus_m=apex_m,
                            metrics={
                                "apex_mph": sm["apex_mph"],
                                "ref_apex_mph": rm["apex_mph"],
                                "sustained_08s_g": s_g,
                                "ref_sustained_08s_g": r_g,
                                "dt_loss_s": round(dt_loss, 3),
                            },
                        )
                    )

            # Front push / understeer diagnostic (works on single or multi-run!)
            if sm["understeer_p90_deg"] is not None and sm["understeer_p90_deg"] >= 22.0 and seg["type"] != "straight":
                us = sm["understeer_p90_deg"]
                est_gain = max(dt_loss * 0.5, 0.06) if dt_loss > 0 else 0.05
                seg_items.append(
                    _item(
                        run_id=r["id"],
                        compare_run_id=ref_r["id"] if ref_r else None,
                        segment_id=seg["id"],
                        segment_name=seg["name"],
                        category="grip_balance",
                        severity="medium" if us >= 30.0 else "info",
                        potential_gain_s=est_gain,
                        headline=f"Front tire push (+{us:.0f}° excess steering) in {seg['name']}",
                        detail=(
                            f"90th-percentile steering angle exceeded neutral Ackermann curve by +{us:.0f}° "
                            f"(peak wheel {sm['peak_steer_deg']:.0f}°). Avoid adding steering past front grip limit; "
                            f"slow entry slightly or trail light regen to rotate before adding throttle."
                        ),
                        focus_m=apex_m,
                        metrics={"understeer_p90_deg": us, "peak_steer_deg": sm["peak_steer_deg"]},
                    )
                )

            if sm["steer_reversals"] >= 3 and seg["direction"] in ("left", "right"):
                seg_items.append(
                    _item(
                        run_id=r["id"],
                        compare_run_id=None,
                        segment_id=seg["id"],
                        segment_name=seg["name"],
                        category="grip_balance",
                        severity="info",
                        potential_gain_s=max(0.03, dt_loss * 0.4),
                        headline=f"Smooth out {sm['steer_reversals']} mid-corner steering corrections in {seg['name']}",
                        detail=(
                            f"Detected {sm['steer_reversals']} steering reversals inside a single-direction turn. "
                            f"Look further ahead to the exit gate and hold one decisive steering arc."
                        ),
                        focus_m=apex_m,
                        metrics={"steer_reversals": sm["steer_reversals"]},
                    )
                )

            # Low absolute traction utilization fallback on major corners when single run
            if not seg_items and seg["type"] != "straight" and sm["traction_util_pct"] is not None and sm["traction_util_pct"] < 55.0 and sm["split_s"] >= 2.0:
                seg_items.append(
                    _item(
                        run_id=r["id"],
                        compare_run_id=None,
                        segment_id=seg["id"],
                        segment_name=seg["name"],
                        category="grip_balance",
                        severity="info",
                        potential_gain_s=0.05,
                        headline=f"Grip headroom available in {seg['name']} ({sm['traction_util_pct']:.0f}% G-G utilization)",
                        detail=(
                            f"Average combined load used {sm['traction_util_pct']:.0f}% of the event's {event_p98_g:.2f}g grip envelope "
                            f"(entry {sm['entry_mph']:.1f} -> apex {sm['apex_mph']:.1f} -> exit {sm['exit_mph']:.1f} mph)."
                        ),
                        focus_m=apex_m,
                        metrics={"traction_util_pct": sm["traction_util_pct"], "p98_g": event_p98_g},
                    )
                )

            # Rank segment coaching items
            seg_items.sort(key=lambda x: (x["potential_gain_s"], sev_rank.get(x["severity"], 0)), reverse=True)
            for k, it in enumerate(seg_items, 1):
                it["rank"] = k
            sm["coaching"] = seg_items[:4]
            run_items.extend(seg_items)

        # Deduplicate per-run coaching: prioritize top 1 item per distinct segment first so one
        # high-loss corner doesn't crowd out actionable fixes on other corners, then fill up to 6.
        run_items.sort(key=lambda x: (x["potential_gain_s"], sev_rank.get(x["severity"], 0)), reverse=True)
        dedup_run: list[dict[str, Any]] = []
        seen_sc: set[tuple[str, str]] = set()
        seen_seg_run: set[str] = set()
        for it in run_items:
            if it["segment_id"] in seen_seg_run:
                continue
            seen_seg_run.add(it["segment_id"])
            seen_sc.add((it["segment_id"], it["category"]))
            copy_it = dict(it)
            copy_it["rank"] = len(dedup_run) + 1
            dedup_run.append(copy_it)
            if len(dedup_run) >= 6:
                break
        if len(dedup_run) < 6:
            for it in run_items:
                key = (it["segment_id"], it["category"])
                if key in seen_sc:
                    continue
                seen_sc.add(key)
                copy_it = dict(it)
                copy_it["rank"] = len(dedup_run) + 1
                dedup_run.append(copy_it)
                if len(dedup_run) >= 6:
                    break

        # Guarantee at least one concrete coaching item on any complete run (never empty!)
        if not dedup_run:
            complete_segs = [sm for sm in r["segments"] if sm["complete"] and sm["split_s"]]
            if complete_segs:
                # Pick highest time-loss segment vs purple, else longest corner
                target = max(
                    complete_segs,
                    key=lambda sm: (sm["delta_vs_purple_s"] or 0.0, 1 if sm["type"] != "straight" else 0, sm["split_s"] or 0.0),
                )
                gain = max(0.0, target["delta_vs_purple_s"] or 0.0)
                dedup_run.append(
                    _item(
                        run_id=r["id"],
                        compare_run_id=purple_map.get(target["id"]) if purple_map.get(target["id"]) != r["id"] else None,
                        segment_id=target["id"],
                        segment_name=target["name"],
                        category="grip_balance",
                        severity="info",
                        potential_gain_s=gain,
                        headline=f"Focus on {target['name']} ({target['entry_mph']:.1f} -> {target['apex_mph']:.1f} -> {target['exit_mph']:.1f} mph)",
                        detail=(
                            f"Split {target['split_s']:.2f}s, peak lateral load {target['peak_lat_g']:.2f}g, "
                            f"full throttle {target['full_throttle_pct']:.0f}%. Compare video & traces to test an earlier throttle pickup."
                        ),
                        focus_m=target["apex_m"] or target["start_m"],
                        metrics={"split_s": target["split_s"], "peak_lat_g": target["peak_lat_g"]},
                    )
                )
                dedup_run[0]["rank"] = 1
        r["coaching"] = dedup_run

    # Build Session-Level Coaching Summary ("Top Fixes for Next Heat")
    # Prioritize the driver's best clean run (how to beat their PB!) + latest run + top session gains
    focus_runs: list[dict[str, Any]] = []
    if best_clean_run_id and best_clean_run_id in by_id:
        focus_runs.append(by_id[best_clean_run_id])
    eligible_ordered = [r for r in runs_data if r["eligible"] and not r["is_partial"]]
    if eligible_ordered and eligible_ordered[-1]["id"] not in {fr["id"] for fr in focus_runs}:
        focus_runs.append(eligible_ordered[-1])
    if not focus_runs and runs_data:
        focus_runs.append(runs_data[-1])

    pool: list[dict[str, Any]] = []
    for fr in focus_runs:
        for it in fr["coaching"]:
            copy_it = dict(it)
            copy_it["run_label"] = fr["label"]
            pool.append(copy_it)
    # If focus runs had fewer than 3 distinct segment items, enrich from other eligible runs
    if len({x["segment_id"] for x in pool}) < 3:
        seen_fr = {fr["id"] for fr in focus_runs}
        for r in reversed(eligible_ordered):
            if r["id"] in seen_fr:
                continue
            for it in r["coaching"]:
                if it["potential_gain_s"] >= 0.05 or it["severity"] == "high":
                    copy_it = dict(it)
                    copy_it["run_label"] = r["label"]
                    pool.append(copy_it)

    pool.sort(key=lambda x: (x["potential_gain_s"], sev_rank.get(x["severity"], 0)), reverse=True)

    summary: list[dict[str, Any]] = []
    seen_seg: set[str] = set()
    for it in pool:
        if it["segment_id"] in seen_seg:
            continue
        seen_seg.add(it["segment_id"])
        it["rank"] = len(summary) + 1
        summary.append(it)
        if len(summary) >= 5:
            break
    return summary


def build_heat_playbook(
    runs_data: list[dict[str, Any]],
    segments: list[dict[str, Any]],
    event_braking_zones: list[dict[str, Any]],
    optimal_summary: dict[str, Any],
    best_clean_run_id: str | None,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Rank every course segment by race-day Consequence (time swing + exit spillover) and build driver Playbook.

    Returns:
      heat_playbook: list of ranked corner cards for event_bundle.json
      per_run_deltas: { run_id: playbook_delta } summary for each run
    """
    import numpy as np

    clean_runs = [r for r in runs_data if (not r["dnf"]) and (r["cone_penalties"] == 0) and (not r["excluded"])]
    if not clean_runs:
        clean_runs = list(runs_data)

    # Filter out slow sight-lap / outlier runs (> 10% slower than session best) from playbook strategy contrasts
    # whenever >= 4 clean runs exist, so coaching reflects real competitive pace (sight laps still get per_run entries!).
    comp_runs = clean_runs
    complete_times = [
        float(r["telemetry_time_s"])
        for r in clean_runs
        if not r["is_partial"] and r["telemetry_time_s"] is not None
    ]
    if len(clean_runs) >= 4 and complete_times:
        best_lap_t = min(complete_times)
        filtered = [
            r for r in clean_runs
            if r["is_partial"] or (r["telemetry_time_s"] is not None and float(r["telemetry_time_s"]) <= best_lap_t * 1.10)
        ]
        if len(filtered) >= 2:
            comp_runs = filtered

    # Map linked segment -> braking zone index
    bz_by_seg: dict[str, int] = {}
    for z_idx, z in enumerate(event_braking_zones):
        lid = z.get("linked_segment_id")
        if lid and lid not in bz_by_seg:
            bz_by_seg[lid] = z_idx

    entries: list[dict[str, Any]] = []

    for i, seg in enumerate(segments):
        sub = seg.get("subtype") or ""
        is_straight_like = seg.get("type") == "straight" or sub in ("launch", "straight", "chute")
        cands = [
            r for r in comp_runs
            if r["segments"][i]["complete"]
            and not r["segments"][i].get("off_course")
            and (r["segments"][i]["split_s"] or 0.0) > 0.0
        ]
        if not cands:
            cands = [r for r in clean_runs if r["segments"][i]["complete"] and (r["segments"][i]["split_s"] or 0.0) > 0.0]
        if not cands:
            continue

        cands_by_split = sorted(cands, key=lambda r: r["segments"][i]["split_s"])
        best_seg_r = cands_by_split[0]
        worst_seg_r = cands_by_split[-1]
        split_spread_s = round(worst_seg_r["segments"][i]["split_s"] - best_seg_r["segments"][i]["split_s"], 4) if len(cands) >= 2 else 0.0

        # Evaluate coupled exit spillover onto the immediately following segment (requires >=2 competitive on-course runs covering BOTH)
        coupled_swing_s = 0.0
        coupled_winner_r = best_seg_r
        coupled_worst_r = worst_seg_r
        coupled_next_seg = segments[i + 1] if (i + 1 < len(segments) and not is_straight_like) else None
        pair_map: dict[str, float] = {}

        if coupled_next_seg is not None:
            pair_cands = [
                r for r in cands
                if r["segments"][i + 1]["complete"]
                and not r["segments"][i + 1].get("off_course")
                and (r["segments"][i + 1]["split_s"] or 0.0) > 0.0
            ]
            if len(pair_cands) >= 2:
                exits = np.array([float(r["segments"][i]["exit_mph"] or 0.0) for r in pair_cands], dtype=float)
                nxt_t = np.array([float(r["segments"][i + 1]["split_s"]) for r in pair_cands], dtype=float)
                exit_drives = False
                if len(pair_cands) >= 3 and np.std(exits) > 0.4 and np.std(nxt_t) > 0.01:
                    corr = float(np.corrcoef(exits, -nxt_t)[0, 1])
                    if corr >= 0.35:
                        exit_drives = True
                elif len(pair_cands) == 2:
                    fast_nxt = 0 if nxt_t[0] <= nxt_t[1] else 1
                    slow_nxt = 1 - fast_nxt
                    if exits[fast_nxt] - exits[slow_nxt] >= 1.5:
                        exit_drives = True
                if not exit_drives and coupled_next_seg["subtype"] in ("straight", "chute", "slalom") and (float(np.max(exits) - np.min(exits)) >= 2.0):
                    # Check if faster-exit run beat slower-exit run on the following stretch
                    hi_e = int(np.argmax(exits))
                    lo_e = int(np.argmin(exits))
                    if nxt_t[hi_e] < nxt_t[lo_e] - 0.05:
                        exit_drives = True

                if exit_drives:
                    for r in pair_cands:
                        pair_map[r["id"]] = float(r["segments"][i]["split_s"]) + float(r["segments"][i + 1]["split_s"])
                    pair_sorted = sorted(pair_cands, key=lambda r: pair_map[r["id"]])
                    coupled_winner_r = pair_sorted[0]
                    coupled_worst_r = pair_sorted[-1]
                    coupled_swing_s = round(pair_map[coupled_worst_r["id"]] - pair_map[coupled_winner_r["id"]], 4)

        consequence_s = round(max(split_spread_s, coupled_swing_s), 4)
        use_coupled = coupled_swing_s > split_spread_s + 0.02 and coupled_next_seg is not None
        win_r = coupled_winner_r if use_coupled else best_seg_r
        slow_r = coupled_worst_r if use_coupled else worst_seg_r
        wm = win_r["segments"][i]
        sm_slow = slow_r["segments"][i]

        # Braking info for winner vs slower run
        bz_idx = bz_by_seg.get(seg["id"])
        w_brk_m = wm.get("brake_start_m")
        s_brk_m = sm_slow.get("brake_start_m")
        if bz_idx is not None:
            wbz = win_r["braking_zones"][bz_idx]
            sbz = slow_r["braking_zones"][bz_idx]
            if wbz.get("braked") and wbz.get("brake_start_m") is not None:
                w_brk_m = wbz["brake_start_m"]
            if sbz.get("braked") and sbz.get("brake_start_m") is not None:
                s_brk_m = sbz["brake_start_m"]

        next_txt = f" into {coupled_next_seg['name']}" if (use_coupled and coupled_next_seg) else ""
        swing_disp = consequence_s if consequence_s > 0 else split_spread_s

        # Build Strategy Tag, Prescription, and 1-sentence Numeric Proof ("why")
        if len(cands) < 2:
            # Single-run Heat 1 Playbook (no multi-run spread yet — use physical headroom)
            top_c = wm["coaching"][0] if wm.get("coaching") else None
            consequence_s = round(float(top_c["potential_gain_s"]) if top_c else 0.0, 4)
            if sub == "launch":
                tag = "HARD LAUNCH"
                prescription = "Commit to 100% throttle immediately off the launch and hold flat through the gate."
            elif sub == "chute":
                tag = "FLAT TO FINISH"
                prescription = "Stay 100% throttle all the way past the finish beam."
            elif is_straight_like:
                tag = "FULL THROTTLE"
                prescription = "Stay 100% flat until the braking marker."
            elif wm.get("apex_inside_room_m") is not None and wm["apex_inside_room_m"] >= 0.55:
                tag = "STAY TIGHT INSIDE"
                prescription = f"Tighten closer to inside apex cone — left {_fmt_room(wm['apex_inside_room_m'])} unused inside room."
            elif top_c and top_c["category"] == "braking":
                tag = "BRAKE HARDER · LATER"
                prescription = top_c["headline"]
            elif sub == "slalom":
                tag = "RHYTHMIC SLALOM"
                prescription = f"Hold smooth cadence ({wm['apex_mph']:.1f} mph min, {wm['exit_mph']:.1f} mph exit) and commit to throttle early."
            else:
                tag = "BENCHMARK CORNER"
                prescription = f"Baseline {wm['entry_mph']:.1f} → {wm['apex_mph']:.1f} → {wm['exit_mph']:.1f} mph ({wm['split_s']:.2f}s); test earlier throttle on next run."
            why = (
                f"Heat 1 baseline ({win_r['label']}): {wm['split_s']:.2f}s split, "
                f"entry {wm['entry_mph']:.1f} / apex {wm['apex_mph']:.1f} / exit {wm['exit_mph']:.1f} mph"
                + (f", sustained {wm['sustained_08s_peak_g']:.2f}g" if wm.get("sustained_08s_peak_g") else "")
                + (f", inside room {_fmt_room(wm['apex_inside_room_m'])}" if wm.get("apex_inside_room_m") is not None else "")
                + "."
            )
        else:
            d_entry = float((wm["entry_mph"] or 0.0) - (sm_slow["entry_mph"] or 0.0))
            d_apex = float((wm["apex_mph"] or 0.0) - (sm_slow["apex_mph"] or 0.0))
            d_exit = float((wm["exit_mph"] or 0.0) - (sm_slow["exit_mph"] or 0.0))
            d_len = float((wm["path_length_m"] or 0.0) - (sm_slow["path_length_m"] or 0.0))
            d_wot = float((wm["full_throttle_pct"] or 0.0) - (sm_slow["full_throttle_pct"] or 0.0))
            d_in = (
                float(wm["inside_apex_offset_m"] - sm_slow["inside_apex_offset_m"])
                if (wm.get("inside_apex_offset_m") is not None and sm_slow.get("inside_apex_offset_m") is not None)
                else 0.0
            )
            d_brk_raw = (float(s_brk_m - w_brk_m)) if (w_brk_m is not None and s_brk_m is not None) else 0.0
            # Only compare braking markers that belong to the same braking zone (within 35 m)
            d_brk_early = d_brk_raw if abs(d_brk_raw) <= 35.0 else 0.0

            if sub == "launch":
                tag = "HARD LAUNCH"
                prescription = f"Hit 100% throttle immediately off the line ({wm['full_throttle_pct']:.0f}% WOT, −{swing_disp:.2f}s swing)."
            elif sub == "chute":
                tag = "FLAT TO FINISH"
                prescription = f"Hold 100% throttle all the way past the finish line ({wm['exit_mph']:.1f} mph exit, −{swing_disp:.2f}s)."
            elif is_straight_like:
                tag = "FULL THROTTLE"
                prescription = f"Maximize corner exit and stay flat until braking ({wm['exit_mph']:.1f} mph, −{swing_disp:.2f}s)."
            elif (d_brk_early >= 3.0 or d_entry <= -1.0) and d_exit >= 2.0:
                if d_in >= 0.40 or d_len <= -0.60:
                    tag = "SLOW ENTRY · STAY INSIDE"
                    brk_clause = f"Brake {d_brk_early:.0f}m earlier" if d_brk_early >= 3.0 else "Enter slightly slower"
                    prescription = f"{brk_clause} & stay tight inside to unlock +{d_exit:.1f} mph exit{next_txt} (−{swing_disp:.2f}s)."
                else:
                    tag = "SLOW ENTRY · OPEN EXIT"
                    brk_clause = f"Brake {d_brk_early:.0f}m earlier" if d_brk_early >= 3.0 else "Slow entry slightly"
                    prescription = f"{brk_clause} to rotate early and unlock +{d_exit:.1f} mph exit{next_txt} (−{swing_disp:.2f}s)."
            elif (d_len <= -1.2 or d_in >= 0.55) and (d_exit >= -0.8 or use_coupled or split_spread_s >= 0.15):
                if d_exit >= 2.0 and use_coupled:
                    tag = "STAY TIGHT · OPEN EXIT"
                    prescription = f"Hug the inside apex (−{abs(d_len):.1f}m shorter arc) for +{d_exit:.1f} mph exit{next_txt} (−{swing_disp:.2f}s)."
                else:
                    tag = "STAY TIGHT INSIDE"
                    exit_txt = f" & +{d_exit:.1f} mph exit" if d_exit >= 1.0 else ""
                    prescription = f"Stay tight inside — saved {abs(d_len):.1f}m path{exit_txt} (−{swing_disp:.2f}s)."
            elif d_wot >= 18.0 and d_exit >= 1.8:
                tag = "FULL THROTTLE EXIT"
                prescription = f"Commit to full throttle earlier ({wm['full_throttle_pct']:.0f}% vs {sm_slow['full_throttle_pct']:.0f}% WOT) for +{d_exit:.1f} mph exit (−{swing_disp:.2f}s)."
            elif d_brk_early <= -2.5 and d_exit >= -0.5:
                tag = "BRAKE LATER · TRAIL IN"
                prescription = f"Brake {abs(d_brk_early):.0f}m later (at {w_brk_m:.0f}m) and carry +{max(0.0, d_exit):.1f} mph through exit (−{swing_disp:.2f}s)."
            elif (d_len >= 0.7 or d_in <= -0.45) and (d_apex >= 1.0 or d_exit >= 1.5):
                tag = "WIDE ARC · CARRY SPEED"
                prescription = f"Use a slightly wider arc to carry +{max(d_apex, d_exit):.1f} mph through apex/exit (−{swing_disp:.2f}s)."
            elif sub == "slalom":
                tag = "RHYTHMIC SLALOM"
                prescription = f"Keep rhythm tight & stay on throttle ({wm['apex_mph']:.1f} mph min, {wm['exit_mph']:.1f} mph exit, −{swing_disp:.2f}s)."
            else:
                tag = "CARRY APEX SPEED"
                prescription = f"Roll +{max(0.5, d_apex):.1f} mph more apex speed ({wm['apex_mph']:.1f} mph min, {wm['exit_mph']:.1f} mph exit, −{swing_disp:.2f}s)."

            proof_bits = [
                f"{win_r['label']} beat {slow_r['label']} by {swing_disp:.2f}s"
                + (f" across {seg['name']} + {coupled_next_seg['name']}" if use_coupled and coupled_next_seg else "")
            ]
            proof_bits.append(
                f"entry {wm['entry_mph']:.1f}→apex {wm['apex_mph']:.1f}→exit {wm['exit_mph']:.1f} mph "
                f"(vs {sm_slow['entry_mph']:.1f}→{sm_slow['apex_mph']:.1f}→{sm_slow['exit_mph']:.1f})"
            )
            if abs(d_brk_early) >= 2.5 and w_brk_m is not None and s_brk_m is not None:
                proof_bits.append(f"brake @ {w_brk_m:.0f}m vs {s_brk_m:.0f}m")
            if abs(d_len) >= 0.8:
                proof_bits.append(f"path {wm['path_length_m']:.1f}m vs {sm_slow['path_length_m']:.1f}m")
            if wm.get("apex_inside_room_m") is not None and sm_slow.get("apex_inside_room_m") is not None and abs(wm["apex_inside_room_m"] - sm_slow["apex_inside_room_m"]) >= 0.25:
                proof_bits.append(f"inside room {_fmt_room(wm['apex_inside_room_m'])} vs {_fmt_room(sm_slow['apex_inside_room_m'])}")
            elif wm.get("apex_inside_room_m") is not None and wm["apex_inside_room_m"] >= 0.55:
                proof_bits.append(f"inside room {_fmt_room(wm['apex_inside_room_m'])}")
            why = "; ".join(proof_bits) + "."

        # Per-run breakdown on this segment (chronological previous-run delta + vs-best delta!)
        per_run: dict[str, dict[str, Any]] = {}
        best_split = best_seg_r["segments"][i]["split_s"]
        best_pair_val = pair_map.get(coupled_winner_r["id"])
        prev_r_seen: dict[str, Any] | None = None

        for r in runs_data:
            rm_seg = r["segments"][i]
            if not rm_seg["complete"] or rm_seg["split_s"] is None:
                per_run[r["id"]] = {
                    "split_s": None,
                    "delta_vs_best_s": None,
                    "delta_vs_prev_s": None,
                    "prev_run_id": prev_r_seen["id"] if prev_r_seen else None,
                    "prev_run_label": prev_r_seen["label"] if prev_r_seen else None,
                    "coupled_delta_s": None,
                    "entry_mph": None,
                    "apex_mph": None,
                    "exit_mph": None,
                    "status_note": "Not covered on this pass",
                }
                continue

            sp = float(rm_seg["split_s"])
            d_best = round(sp - best_split, 4)
            d_prev = round(sp - float(prev_r_seen["segments"][i]["split_s"]), 4) if prev_r_seen is not None else None
            c_delta = None
            if best_pair_val is not None and coupled_next_seg is not None and r["segments"][i + 1]["complete"]:
                c_delta = round((sp + float(r["segments"][i + 1]["split_s"])) - best_pair_val, 4)

            if rm_seg.get("off_course"):
                note = "Off-course / shortcut detected (excluded from target)"
            elif r["id"] == best_seg_r["id"]:
                note = "Purple best split!"
            elif d_prev is not None and d_prev <= -0.04:
                note = f"Gained {abs(d_prev):.2f}s vs {prev_r_seen['label']} ({d_best:+.2f}s vs best)"
            elif d_prev is not None and d_prev >= 0.04:
                note = f"Lost +{d_prev:.2f}s vs {prev_r_seen['label']} ({d_best:+.2f}s vs best)"
            elif d_best >= 0.04:
                note = f"+{d_best:.2f}s off {best_seg_r['label']} (exit {rm_seg['exit_mph']:.1f} vs {best_seg_r['segments'][i]['exit_mph']:.1f} mph)"
            else:
                note = f"Matched best pace ({d_best:+.2f}s)"

            per_run[r["id"]] = {
                "split_s": round(sp, 4),
                "delta_vs_best_s": d_best,
                "delta_vs_prev_s": d_prev,
                "prev_run_id": prev_r_seen["id"] if prev_r_seen else None,
                "prev_run_label": prev_r_seen["label"] if prev_r_seen else None,
                "coupled_delta_s": c_delta,
                "entry_mph": rm_seg["entry_mph"],
                "apex_mph": rm_seg["apex_mph"],
                "exit_mph": rm_seg["exit_mph"],
                "status_note": note,
            }
            if not r["excluded"]:
                prev_r_seen = r

        entries.append(
            {
                "rank": 0,
                "segment_id": seg["id"],
                "segment_name": seg["name"],
                "type": seg["type"],
                "subtype": sub,
                "start_m": seg["start_m"],
                "apex_m": seg.get("apex_m") if seg.get("apex_m") is not None else round(0.5 * (seg["start_m"] + seg["end_m"]), 1),
                "end_m": seg["end_m"],
                "consequence_s": consequence_s,
                "split_spread_s": split_spread_s,
                "coupled_swing_s": coupled_swing_s,
                "coupled_next_segment_id": coupled_next_seg["id"] if (use_coupled and coupled_next_seg) else None,
                "coupled_next_segment_name": coupled_next_seg["name"] if (use_coupled and coupled_next_seg) else None,
                "strategy_tag": tag,
                "prescription": prescription,
                "why": why,
                "target_recipe": {
                    "best_run_id": best_seg_r["id"],
                    "best_run_label": best_seg_r["label"],
                    "best_split_s": round(best_split, 4),
                    "worst_split_s": round(float(worst_seg_r["segments"][i]["split_s"]), 4),
                    "entry_mph": wm["entry_mph"],
                    "apex_mph": wm["apex_mph"],
                    "exit_mph": wm["exit_mph"],
                    "brake_m": round(float(w_brk_m), 1) if w_brk_m is not None else None,
                    "apex_room_m": wm.get("apex_inside_room_m"),
                    "path_length_m": wm.get("path_length_m"),
                    "full_throttle_pct": wm.get("full_throttle_pct"),
                    "coupled_winner_run_id": coupled_winner_r["id"],
                    "coupled_winner_label": coupled_winner_r["label"],
                },
                "per_run": per_run,
            }
        )

    # Rank by Consequence descending (tie-break by non-straight, then split_spread_s)
    entries.sort(
        key=lambda e: (e["consequence_s"], 1 if e["type"] != "straight" else 0, e["split_spread_s"]),
        reverse=True,
    )
    for idx, entry in enumerate(entries, 1):
        entry["rank"] = idx

    # Build per-run playbook_delta summaries (so each run instantly knows gain/loss vs previous & best!)
    per_run_deltas: dict[str, dict[str, Any]] = {}
    prev_full: dict[str, Any] | None = None
    best_r = next((r for r in runs_data if r["id"] == best_clean_run_id), None)

    for r in runs_data:
        rid = r["id"]
        prev_deltas = []
        best_deltas = []
        top_conseq = []
        for entry in entries:
            pr = entry["per_run"].get(rid)
            if not pr or pr["split_s"] is None:
                continue
            if pr["delta_vs_prev_s"] is not None:
                prev_deltas.append((pr["delta_vs_prev_s"], entry, pr))
            if pr["delta_vs_best_s"] is not None:
                best_deltas.append((pr["delta_vs_best_s"], entry, pr))
            if len(top_conseq) < 3:
                top_conseq.append(
                    {
                        "rank": entry["rank"],
                        "segment_id": entry["segment_id"],
                        "segment_name": entry["segment_name"],
                        "consequence_s": entry["consequence_s"],
                        "delta_vs_best_s": pr["delta_vs_best_s"],
                        "delta_vs_prev_s": pr["delta_vs_prev_s"],
                        "coupled_delta_s": pr["coupled_delta_s"],
                        "strategy_tag": entry["strategy_tag"],
                        "prescription": entry["prescription"],
                        "status_note": pr["status_note"],
                    }
                )

        biggest_gain = None
        biggest_loss = None
        if prev_deltas:
            g_val, g_ent, g_pr = min(prev_deltas, key=lambda x: x[0])
            if g_val < -0.005:
                biggest_gain = {
                    "segment_id": g_ent["segment_id"],
                    "segment_name": g_ent["segment_name"],
                    "delta_s": g_val,
                    "note": g_pr["status_note"],
                }
            l_val, l_ent, l_pr = max(prev_deltas, key=lambda x: x[0])
            if l_val > 0.005:
                biggest_loss = {
                    "segment_id": l_ent["segment_id"],
                    "segment_name": l_ent["segment_name"],
                    "delta_s": l_val,
                    "note": l_pr["status_note"],
                }

        biggest_opp = None
        if best_deltas:
            o_val, o_ent, _ = max(best_deltas, key=lambda x: x[0])
            if o_val > 0.005:
                biggest_opp = {
                    "segment_id": o_ent["segment_id"],
                    "segment_name": o_ent["segment_name"],
                    "delta_s": o_val,
                    "strategy_tag": o_ent["strategy_tag"],
                    "prescription": o_ent["prescription"],
                }

        total_vs_prev = (
            round(float(r["telemetry_time_s"]) - float(prev_full["telemetry_time_s"]), 4)
            if (prev_full is not None and not r["is_partial"] and r["telemetry_time_s"] is not None and prev_full["telemetry_time_s"] is not None)
            else None
        )
        total_vs_best = (
            round(float(r["telemetry_time_s"]) - float(best_r["telemetry_time_s"]), 4)
            if (best_r is not None and not r["is_partial"] and r["telemetry_time_s"] is not None and best_r["telemetry_time_s"] is not None)
            else None
        )

        per_run_deltas[rid] = {
            "prev_run_id": prev_full["id"] if prev_full else None,
            "prev_run_label": prev_full["label"] if prev_full else None,
            "total_vs_prev_s": total_vs_prev,
            "total_vs_best_s": total_vs_best,
            "biggest_gain_vs_prev": biggest_gain,
            "biggest_loss_vs_prev": biggest_loss,
            "biggest_opportunity_vs_best": biggest_opp,
            "top_consequential": top_conseq,
        }
        if not r["is_partial"] and not r["excluded"]:
            prev_full = r

    return entries, per_run_deltas
