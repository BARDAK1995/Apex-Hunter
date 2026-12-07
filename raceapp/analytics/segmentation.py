"""Event-agnostic automatic autocross course segmentation and braking-zone detection."""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from .signals import MPH_PER_MPS, STANDARD_GRAVITY


def _smooth_1d(arr: np.ndarray, kernel: np.ndarray) -> np.ndarray:
    """NaN-safe symmetric 1D convolution with edge replication."""
    x = arr.astype(np.float64, copy=True)
    finite = np.isfinite(x)
    if not np.any(finite):
        return np.zeros_like(x)
    if not np.all(finite):
        idx = np.arange(len(x))
        x = np.interp(idx, idx[finite], x[finite])
    pad = len(kernel) // 2
    if pad == 0 or len(x) < 3:
        return x
    padded = np.pad(x, (pad, pad), mode="edge")
    return np.convolve(padded, kernel, mode="valid")


def build_consensus_profile(
    course_ref: dict[str, Any],
    projected_runs: list[dict[str, Any]],
    eligible_indices: list[int] | None = None,
) -> dict[str, np.ndarray]:
    """Compute robust per-meter median telemetry across clean runs along the reference grid."""
    s_m = np.asarray(course_ref["s_m"], dtype=np.float64)
    m = len(s_m)
    use_idx = eligible_indices if eligible_indices else list(range(len(projected_runs)))
    runs = [projected_runs[i] for i in use_idx if i < len(projected_runs)]
    if not runs:
        runs = projected_runs

    def nanmed(key: str, default: float = 0.0) -> np.ndarray:
        if not runs:
            return np.full(m, default, dtype=np.float64)
        mat = np.vstack([r[key] for r in runs])
        out = np.full(m, default, dtype=np.float64)
        for j in range(m):
            col = mat[:, j]
            ok = np.isfinite(col)
            if np.any(ok):
                out[j] = float(np.median(col[ok]))
        return out

    lat_med = nanmed("lat_g_smooth", 0.0)
    lon_med = nanmed("lon_g_smooth", 0.0)
    v_med = nanmed("speed_mps", 0.0)
    kap_med = nanmed("curvature_1pm", 0.0)
    steer_med = nanmed("steer_deg", 0.0)
    pedal_med = nanmed("throttle_pct", 0.0)
    # Fraction of runs applying mechanical brake at station s
    if runs:
        bmat = np.vstack([r["brake"] for r in runs])
        brk_frac = np.zeros(m, dtype=np.float64)
        for j in range(m):
            col = bmat[:, j]
            ok = np.isfinite(col)
            if np.any(ok):
                brk_frac[j] = float(np.mean(col[ok]))
    else:
        brk_frac = np.zeros(m, dtype=np.float64)

    # Also blend reference curvature when telemetry coverage is sparse
    ref_kap = np.asarray(course_ref.get("curvature_1pm", np.zeros(m)), dtype=np.float64)
    if len(ref_kap) == m:
        kap_blend = np.where(np.abs(kap_med) > 1e-5, kap_med, ref_kap)
    else:
        kap_blend = kap_med

    k5 = np.array([0.1, 0.2, 0.4, 0.2, 0.1], dtype=np.float64)
    lat_sm = _smooth_1d(lat_med, k5)
    lon_sm = _smooth_1d(lon_med, k5)
    kap_sm = _smooth_1d(kap_blend, k5)
    v_sm = np.maximum(0.0, _smooth_1d(v_med, k5))

    return {
        "s_m": s_m,
        "lat_med": lat_med,
        "lon_med": lon_med,
        "v_med": v_med,
        "kap_med": kap_blend,
        "steer_med": steer_med,
        "pedal_med": pedal_med,
        "brk_frac": brk_frac,
        "lat_sm": lat_sm,
        "lon_sm": lon_sm,
        "kap_sm": kap_sm,
        "v_sm": v_sm,
    }


def _detect_turn_atoms(prof: dict[str, np.ndarray]) -> list[dict[str, Any]]:
    """Hysteresis detection of signed Left/Right turn atoms from lateral G + curvature."""
    s = prof["s_m"]
    lat = prof["lat_sm"]
    kap = prof["kap_sm"]
    v = prof["v_sm"]
    m = len(s)
    if m < 10:
        return []

    # Signed intensity: primary is lat_g; at low speed (<11 m/s) allow geometric curvature to trigger tight turns
    core_sign = np.zeros(m, dtype=np.int8)
    for j in range(m):
        if abs(lat[j]) >= 0.30:
            core_sign[j] = 1 if lat[j] > 0 else -1
        elif v[j] < 11.0 and abs(kap[j]) >= 0.018:
            core_sign[j] = 1 if kap[j] > 0 else -1

    # Grow contiguous same-sign core regions outward until signal drops below sustain threshold or crosses zero
    atoms_raw: list[tuple[int, int, int]] = []
    i = 0
    while i < m:
        sgn = int(core_sign[i])
        if sgn == 0:
            i += 1
            continue
        j = i
        while j < m and core_sign[j] == sgn:
            j += 1
        # Expand left
        a = i
        while a > 0:
            prev_lat = lat[a - 1] * sgn
            prev_kap = kap[a - 1] * sgn
            if prev_lat <= 0.0:
                break
            if prev_lat >= 0.14 or (v[a - 1] < 11.0 and prev_kap >= 0.007):
                a -= 1
            else:
                break
        # Expand right
        b = j - 1
        while b + 1 < m:
            nxt_lat = lat[b + 1] * sgn
            nxt_kap = kap[b + 1] * sgn
            if nxt_lat <= 0.0:
                break
            if nxt_lat >= 0.14 or (v[b + 1] < 11.0 and nxt_kap >= 0.007):
                b += 1
            else:
                break
        # Prevent overlap with previous atom
        if atoms_raw and a <= atoms_raw[-1][1]:
            if atoms_raw[-1][2] == sgn:
                prev_a, prev_b, _ = atoms_raw.pop()
                a = prev_a
                b = max(prev_b, b)
            else:
                mid = (atoms_raw[-1][1] + a) // 2
                prev_a, _, prev_sgn = atoms_raw[-1]
                atoms_raw[-1] = (prev_a, max(prev_a, mid), prev_sgn)
                a = min(b, mid + 1)
        atoms_raw.append((a, b, sgn))
        i = max(j, b + 1)

    atoms: list[dict[str, Any]] = []
    for a, b, sgn in atoms_raw:
        length_m = float(s[b] - s[a])
        if length_m < 6.0:
            continue
        sl = slice(a, b + 1)
        # Integrated heading change from IMU lateral acceleration + geometric curvature
        v_safe = np.maximum(v[sl], 2.5)
        kap_imu = (prof["lat_med"][sl] * STANDARD_GRAVITY) / (v_safe ** 2)
        kap_use = np.where(np.abs(prof["kap_med"][sl]) > 1e-4, 0.5 * (prof["kap_med"][sl] + kap_imu), kap_imu)
        ds = np.diff(s[sl])
        if len(ds) == 0:
            continue
        dpsi_rad = float(np.sum(0.5 * (kap_use[:-1] + kap_use[1:]) * ds))
        dpsi_deg = math.degrees(dpsi_rad)
        peak_lat = float(np.max(np.abs(prof["lat_med"][sl])))

        if abs(dpsi_deg) < 8.0 and peak_lat < 0.48:
            continue
        # Ignore small steering corrections during standing launch acceleration (< 30 m from start)
        if float(s[a]) < 30.0 and abs(dpsi_deg) < 12.0 and peak_lat < 0.65:
            continue

        v_seg = v[sl] * MPH_PER_MPS
        entry_mph = float(v_seg[0])
        exit_mph = float(v_seg[-1])
        v_min_rel = int(np.argmin(v_seg))
        v_min_mph = float(v_seg[v_min_rel])
        # Apex: speed minimum if there is a genuine speed dip (>1.8 mph below entry/exit), else peak lateral G
        if min(entry_mph, exit_mph) - v_min_mph >= 1.8:
            apex_idx = a + v_min_rel
        else:
            apex_idx = a + int(np.argmax(np.abs(lat[sl])))
        kap_peak = float(np.max(np.abs(kap_use)))
        min_radius_m = float(np.clip(1.0 / max(kap_peak, 1e-4), 5.0, 500.0)) if kap_peak > 0.002 else None

        atoms.append(
            {
                "start_idx": a,
                "end_idx": b,
                "start_m": float(s[a]),
                "end_m": float(s[b]),
                "length_m": round(length_m, 1),
                "sign": sgn,
                "direction": "right" if sgn > 0 else "left",
                "heading_change_deg": round(dpsi_deg, 1),
                "apex_m": float(s[apex_idx]),
                "entry_mph": round(entry_mph, 1),
                "apex_mph": round(v_min_mph, 1),
                "exit_mph": round(exit_mph, 1),
                "peak_lat_g": round(peak_lat, 2),
                "apex_radius_m": round(min_radius_m, 1) if min_radius_m is not None else None,
            }
        )

    # Merge consecutive same-direction double-apex atoms separated by <= 12 m
    merged: list[dict[str, Any]] = []
    for atom in atoms:
        if merged and merged[-1]["sign"] == atom["sign"] and (atom["start_m"] - merged[-1]["end_m"]) <= 12.0:
            prev = merged[-1]
            sub = prev.get("_atoms", [prev.copy()]) + [atom.copy()]
            a = prev["start_idx"]
            b = atom["end_idx"]
            v_seg = v[a : b + 1] * MPH_PER_MPS
            apex_rel = int(np.argmin(v_seg))
            prev.update(
                {
                    "end_idx": b,
                    "end_m": atom["end_m"],
                    "length_m": round(float(s[b] - s[a]), 1),
                    "heading_change_deg": round(prev["heading_change_deg"] + atom["heading_change_deg"], 1),
                    "apex_m": float(s[a + apex_rel]),
                    "apex_mph": round(float(v_seg[apex_rel]), 1),
                    "exit_mph": atom["exit_mph"],
                    "peak_lat_g": round(max(prev["peak_lat_g"], atom["peak_lat_g"]), 2),
                    "apex_radius_m": min(
                        (r for r in (prev["apex_radius_m"], atom["apex_radius_m"]) if r is not None),
                        default=None,
                    ),
                    "_atoms": sub,
                }
            )
        else:
            item = atom.copy()
            item["_atoms"] = [atom.copy()]
            merged.append(item)
    return merged


def _slalom_run_length(atoms: list[dict[str, Any]], start: int) -> int:
    """Count maximal alternating rhythmic slalom turns starting at `start`."""
    n = len(atoms)
    if start >= n:
        return 0
    first = atoms[start]
    if abs(first["heading_change_deg"]) > 60.0 or first["length_m"] > 42.0:
        return 0
    cnt = 1
    while start + cnt < n:
        prev = atoms[start + cnt - 1]
        cur = atoms[start + cnt]
        if cur["sign"] == prev["sign"]:
            break
        if (cur["start_m"] - prev["end_m"]) > 18.0:
            break
        if abs(cur["heading_change_deg"]) > 60.0 or cur["length_m"] > 42.0:
            break
        cnt += 1
    if cnt < 3:
        return 0
    # Verify mean heading swing fits rhythmic slalom/weave (not huge consecutive corners)
    mean_dpsi = sum(abs(atoms[k]["heading_change_deg"]) for k in range(start, start + cnt)) / cnt
    if mean_dpsi > 55.0:
        return 0
    return cnt


def _clean_sub_turn(atom: dict[str, Any], idx: int) -> dict[str, Any]:
    return {
        "index": idx,
        "direction": atom["direction"],
        "start_m": round(atom["start_m"], 1),
        "end_m": round(atom["end_m"], 1),
        "apex_m": round(atom["apex_m"], 1),
        "heading_change_deg": atom["heading_change_deg"],
        "apex_mph": atom["apex_mph"],
        "peak_lat_g": atom["peak_lat_g"],
        "apex_radius_m": atom["apex_radius_m"],
    }


def _group_features(atoms: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Apply autocross grammar to group atomic turns into racing features."""
    features: list[dict[str, Any]] = []
    i = 0
    n = len(atoms)
    while i < n:
        # Rule 1: Slalom (3+ alternating rhythmic turns)
        sl_len = _slalom_run_length(atoms, i)
        if sl_len >= 3:
            grp = atoms[i : i + sl_len]
            min_v_atom = min(grp, key=lambda a: a["apex_mph"])
            radii = [a["apex_radius_m"] for a in grp if a["apex_radius_m"] is not None]
            features.append(
                {
                    "type": "slalom",
                    "subtype": "slalom",
                    "start_m": grp[0]["start_m"],
                    "end_m": grp[-1]["end_m"],
                    "apex_m": min_v_atom["apex_m"],
                    "direction": "alternating",
                    "heading_change_deg": round(sum(a["heading_change_deg"] for a in grp), 1),
                    "total_abs_heading_deg": round(sum(abs(a["heading_change_deg"]) for a in grp), 1),
                    "apex_radius_m": round(min(radii), 1) if radii else None,
                    "turn_count": sl_len,
                    "sub_turns": [_clean_sub_turn(a, k + 1) for k, a in enumerate(grp)],
                }
            )
            i += sl_len
            continue

        cur = atoms[i]
        abs_dpsi = abs(cur["heading_change_deg"])

        # Rule 2: Hairpin / Turnaround
        if abs_dpsi >= 130.0:
            sub_atoms = cur.get("_atoms", [cur])
            features.append(
                {
                    "type": "corner",
                    "subtype": "turnaround" if abs_dpsi >= 165.0 else "hairpin",
                    "start_m": cur["start_m"],
                    "end_m": cur["end_m"],
                    "apex_m": cur["apex_m"],
                    "direction": cur["direction"],
                    "heading_change_deg": cur["heading_change_deg"],
                    "apex_radius_m": cur["apex_radius_m"],
                    "sub_turns": [_clean_sub_turn(a, k + 1) for k, a in enumerate(sub_atoms)],
                }
            )
            i += 1
            continue

        # Rule 3: Chicane / S-Bends (2 opposite-sign turns close together, unless the 2nd starts a slalom!)
        if i + 1 < n and _slalom_run_length(atoms, i + 1) == 0:
            nxt = atoms[i + 1]
            nxt_abs = abs(nxt["heading_change_deg"])
            gap = nxt["start_m"] - cur["end_m"]
            if (
                cur["sign"] != nxt["sign"]
                and gap <= 16.0
                and abs_dpsi < 130.0
                and nxt_abs < 130.0
                and cur["length_m"] <= 42.0
                and nxt["length_m"] <= 42.0
            ):
                is_hard_chicane = (abs_dpsi >= 45.0 and nxt_abs >= 45.0) or (
                    max(abs_dpsi, nxt_abs) >= 65.0 and min(abs_dpsi, nxt_abs) >= 32.0
                )
                is_s_bends = abs_dpsi >= 25.0 and nxt_abs >= 25.0
                if is_hard_chicane or is_s_bends:
                    min_v_atom = cur if cur["apex_mph"] <= nxt["apex_mph"] else nxt
                    radii = [r for r in (cur["apex_radius_m"], nxt["apex_radius_m"]) if r is not None]
                    features.append(
                        {
                            "type": "chicane",
                            "subtype": "chicane" if is_hard_chicane else "s_bends",
                            "start_m": cur["start_m"],
                            "end_m": nxt["end_m"],
                            "apex_m": min_v_atom["apex_m"],
                            "direction": f"{cur['direction']}_{nxt['direction']}",
                            "heading_change_deg": round(cur["heading_change_deg"] + nxt["heading_change_deg"], 1),
                            "apex_radius_m": round(min(radii), 1) if radii else None,
                            "sub_turns": [_clean_sub_turn(cur, 1), _clean_sub_turn(nxt, 2)],
                        }
                    )
                    i += 2
                    continue

        # Rule 4: Sweeper (long sustained single-direction corner)
        if cur["length_m"] >= 42.0 and abs_dpsi >= 40.0:
            sub_atoms = cur.get("_atoms", [cur])
            features.append(
                {
                    "type": "corner",
                    "subtype": "sweeper",
                    "start_m": cur["start_m"],
                    "end_m": cur["end_m"],
                    "apex_m": cur["apex_m"],
                    "direction": cur["direction"],
                    "heading_change_deg": cur["heading_change_deg"],
                    "apex_radius_m": cur["apex_radius_m"],
                    "sub_turns": [_clean_sub_turn(a, k + 1) for k, a in enumerate(sub_atoms)],
                }
            )
            i += 1
            continue

        # Rule 5: Corner vs Offset
        subtype = "offset" if (abs_dpsi < 32.0 and cur["length_m"] < 32.0) else "corner"
        features.append(
            {
                "type": "corner",
                "subtype": subtype,
                "start_m": cur["start_m"],
                "end_m": cur["end_m"],
                "apex_m": cur["apex_m"],
                "direction": cur["direction"],
                "heading_change_deg": cur["heading_change_deg"],
                "apex_radius_m": cur["apex_radius_m"],
                "sub_turns": [_clean_sub_turn(cur, 1)],
            }
        )
        i += 1

    return features


def _tile_course_contiguously(features: list[dict[str, Any]], prof: dict[str, np.ndarray]) -> list[dict[str, Any]]:
    """Partition [0, L] contiguously without gaps or overlaps, snapping boundaries to curvature inflections."""
    s = prof["s_m"]
    lat = prof["lat_sm"]
    v = prof["v_sm"]
    total_len = float(s[-1]) if len(s) else 0.0
    if total_len <= 0.0:
        return []

    if not features:
        return [
            {
                "type": "straight",
                "subtype": "launch" if v[0] < 12.0 else "straight",
                "start_m": 0.0,
                "end_m": total_len,
                "apex_m": None,
                "direction": "straight",
                "heading_change_deg": 0.0,
                "apex_radius_m": None,
                "sub_turns": [],
            }
        ]

    tiled: list[dict[str, Any]] = []

    # Opening straight / launch
    first_start = features[0]["start_m"]
    if first_start >= 18.0:
        tiled.append(
            {
                "type": "straight",
                "subtype": "launch" if v[0] < 12.0 else "straight",
                "start_m": 0.0,
                "end_m": first_start,
                "apex_m": None,
                "direction": "straight",
                "heading_change_deg": 0.0,
                "apex_radius_m": None,
                "sub_turns": [],
            }
        )
    else:
        features[0]["start_m"] = 0.0

    for idx, feat in enumerate(features):
        tiled.append(feat)
        if idx + 1 < len(features):
            nxt = features[idx + 1]
            gap = nxt["start_m"] - feat["end_m"]
            if gap >= 22.0:
                tiled.append(
                    {
                        "type": "straight",
                        "subtype": "straight",
                        "start_m": feat["end_m"],
                        "end_m": nxt["start_m"],
                        "apex_m": None,
                        "direction": "straight",
                        "heading_change_deg": 0.0,
                        "apex_radius_m": None,
                        "sub_turns": [],
                    }
                )
            elif gap > 0.0:
                # Snap boundary to minimum |lat_g| (inflection / straightest point) between features
                i0 = int(np.searchsorted(s, feat["end_m"]))
                i1 = min(len(s) - 1, int(np.searchsorted(s, nxt["start_m"])))
                if i1 > i0:
                    split_idx = i0 + int(np.argmin(np.abs(lat[i0 : i1 + 1])))
                    b_m = float(s[split_idx])
                else:
                    b_m = 0.5 * (feat["end_m"] + nxt["start_m"])
                feat["end_m"] = b_m
                nxt["start_m"] = b_m
            elif gap < 0.0:
                b_m = 0.5 * (feat["end_m"] + nxt["start_m"])
                feat["end_m"] = b_m
                nxt["start_m"] = b_m

    # Terminal straight / finish chute
    tail = total_len - tiled[-1]["end_m"]
    if tail >= 18.0:
        tiled.append(
            {
                "type": "straight",
                "subtype": "chute",
                "start_m": tiled[-1]["end_m"],
                "end_m": total_len,
                "apex_m": None,
                "direction": "straight",
                "heading_change_deg": 0.0,
                "apex_radius_m": None,
                "sub_turns": [],
            }
        )
    else:
        tiled[-1]["end_m"] = total_len

    # Filter any zero-length artifacts and assign clean IDs + descriptive names
    final: list[dict[str, Any]] = []
    slalom_num = 0
    corner_num = 0
    straight_num = 0
    for seg in tiled:
        length = round(float(seg["end_m"] - seg["start_m"]), 1)
        if length <= 0.5:
            continue
        seg["start_m"] = round(float(seg["start_m"]), 1)
        seg["end_m"] = round(float(seg["end_m"]), 1)
        seg["length_m"] = length
        seg["index"] = len(final) + 1
        seg["id"] = f"seg_{seg['index']:02d}"

        sub = seg["subtype"]
        d = seg["direction"]
        d_title = "Left" if d == "left" else ("Right" if d == "right" else "")
        dpsi_abs = abs(round(seg.get("heading_change_deg", 0.0)))

        if sub == "launch":
            name = "Launch Straight"
        elif sub == "chute":
            name = "Finish Chute"
        elif sub == "straight":
            straight_num += 1
            name = f"Straight {straight_num}"
        elif sub == "slalom":
            slalom_num += 1
            tc = seg.get("turn_count", len(seg.get("sub_turns", [])))
            name = f"Slalom {slalom_num} ({tc}-turn)"
        elif sub == "turnaround":
            name = f"{d_title} Turnaround ({dpsi_abs}°)"
        elif sub == "hairpin":
            name = f"{d_title} Hairpin ({dpsi_abs}°)"
        elif sub == "chicane":
            lr = "L/R" if d == "left_right" else "R/L"
            name = f"Hard {lr} Chicane"
        elif sub == "s_bends":
            lr = "L/R" if d == "left_right" else "R/L"
            name = f"{lr} S-Bends"
        elif sub == "sweeper":
            name = f"{d_title} Sweeper ({dpsi_abs}°)"
        elif sub == "offset":
            corner_num += 1
            name = f"{d_title} Offset ({dpsi_abs}°)"
        else:
            corner_num += 1
            name = f"{d_title} Corner ({dpsi_abs}°)"

        seg["name"] = name
        seg["braking_zone"] = None
        seg.pop("turn_count", None)
        seg.pop("total_abs_heading_deg", None)
        final.append(seg)

    # Guarantee exact contiguous endpoints [0.0 .. total_len]
    if final:
        final[0]["start_m"] = 0.0
        final[-1]["end_m"] = round(total_len, 1)
        for k in range(len(final) - 1):
            final[k + 1]["start_m"] = final[k]["end_m"]
        for seg in final:
            seg["length_m"] = round(seg["end_m"] - seg["start_m"], 1)
    return final


def detect_braking_zones(
    prof: dict[str, np.ndarray],
    segments: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Detect consensus braking/heavy-deceleration zones and link each to its target segment."""
    s = prof["s_m"]
    lon = prof["lon_sm"]
    lat = prof["lat_sm"]
    v = prof["v_sm"] * MPH_PER_MPS
    brk = prof["brk_frac"]
    m = len(s)
    if m < 6:
        return []

    in_brk = (brk >= 0.35) | (lon <= -0.24)
    # Bridge micro-gaps <= 6 m
    idx_true = np.flatnonzero(in_brk)
    if len(idx_true) == 0:
        return []
    bridged = in_brk.copy()
    for a, b in zip(idx_true, idx_true[1:]):
        if 1 < b - a <= 6:
            bridged[a : b + 1] = True

    changes = np.diff(np.r_[0, bridged.astype(np.int8), 0])
    starts = np.flatnonzero(changes == 1)
    ends = np.flatnonzero(changes == -1) - 1

    zones: list[dict[str, Any]] = []
    for a, b in zip(starts, ends):
        length_m = float(s[b] - s[a])
        v_entry = float(v[a])
        v_end = float(v[b])
        speed_drop = v_entry - v_end
        peak_decel_g = float(-np.min(prof["lon_med"][a : b + 1]))
        if length_m < 4.0 and speed_drop < 3.5:
            continue
        if peak_decel_g < 0.22 and float(np.max(brk[a : b + 1])) < 0.35:
            continue

        # Link to target corner/feature: prefer non-straight segment containing end_m or starting within 25 m
        end_m = float(s[b])
        start_m = float(s[a])
        linked_seg = None
        for seg in segments:
            if seg["type"] != "straight" and seg["start_m"] - 6.0 <= end_m <= seg["end_m"] + 2.0:
                linked_seg = seg
                break
        if linked_seg is None:
            for seg in segments:
                if seg["type"] != "straight" and 0.0 <= seg["start_m"] - end_m <= 28.0:
                    linked_seg = seg
                    break
        if linked_seg is None:
            for seg in segments:
                if seg["start_m"] <= end_m <= seg["end_m"]:
                    linked_seg = seg
                    break

        z_num = len(zones) + 1
        linked_id = linked_seg["id"] if linked_seg else None
        linked_name = linked_seg["name"] if linked_seg else f"{start_m:.0f}–{end_m:.0f} m"
        trail_mask = (lon[a : b + 1] <= -0.18) & (np.abs(lat[a : b + 1]) >= 0.30)
        trail_m = float(np.sum(trail_mask)) * (float(s[1] - s[0]) if m > 1 else 1.0)
        zone = {
            "id": f"brk_{z_num:02d}",
            "index": z_num,
            "name": f"Brake Zone {z_num} ({linked_name})",
            "linked_segment_id": linked_id,
            "linked_segment_name": linked_name,
            "start_m": round(start_m, 1),
            "end_m": round(end_m, 1),
            "length_m": round(length_m, 1),
            "median_entry_mph": round(v_entry, 1),
            "median_end_mph": round(v_end, 1),
            "median_speed_drop_mph": round(max(0.0, speed_drop), 1),
            "median_peak_decel_g": round(peak_decel_g, 2),
            "median_trail_brake_m": round(trail_m, 1),
            "mech_brake_dominant": bool(float(np.max(brk[a : b + 1])) >= 0.40),
        }
        zones.append(zone)
        if linked_seg is not None and linked_seg.get("braking_zone") is None:
            linked_seg["braking_zone"] = {
                "id": zone["id"],
                "start_m": zone["start_m"],
                "end_m": zone["end_m"],
                "median_peak_decel_g": zone["median_peak_decel_g"],
                "median_trail_brake_m": zone["median_trail_brake_m"],
            }

    return zones


def segment_course(
    course_ref: dict[str, Any],
    projected_runs: list[dict[str, Any]],
    eligible_indices: list[int] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, np.ndarray]]:
    """Automatically segment any autocross course into contiguous racing features + braking zones."""
    prof = build_consensus_profile(course_ref, projected_runs, eligible_indices=eligible_indices)
    atoms = _detect_turn_atoms(prof)
    features = _group_features(atoms)
    segments = _tile_course_contiguously(features, prof)
    braking_zones = detect_braking_zones(prof, segments)
    return segments, braking_zones, prof
