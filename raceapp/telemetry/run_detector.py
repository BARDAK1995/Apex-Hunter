"""Zero-manual-intervention run detection, consensus course discovery, and multi-run alignment.

Automatically detects standing launches, finish gates, complete runs, and partial runs
(partial_start / partial_finish) without hardcoded event coordinates, while honoring
optional manual gate overrides in configs/course_gates.json.
"""
from __future__ import annotations

import json
import math
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np
from scipy.spatial import cKDTree

from .fusion import (
    DEFAULT_VEHICLE_LENGTH_M,
    FusedStream,
    align_trajectory_se2,
    build_course_reference,
    find_gate_crossings,
    fuse_stream,
    nose_time_advance,
    refine_consensus_centerline,
)
from raceapp.artifacts import trajectory_files

from .ingest import ChainedStream, atomic_write_json

# Standard SCCA autocross start-beam setback (~31 ft past standing launch rollout)
AUTO_START_SETBACK_M = 9.5
MIN_RUN_DURATION_S = 14.0
MIN_RUN_DISTANCE_M = 140.0
MIN_RUN_PEAK_SPEED_MPS = 14.5
MIN_PARTIAL_COVER_FRAC = 0.25
MIN_PARTIAL_COVER_M = 100.0
GATE_GUARD_S = 1.5


@dataclass
class LaunchCandidate:
    stream_idx: int
    launch_idx: int
    start_beam_idx: int
    finish_idx: int
    cool_idx: int
    ended_at_clip_end: bool
    length_m: float
    duration_s: float
    peak_speed_mps: float


def matches_course_span(duration_s, distance_m, course_m):
    """Require the same plausible pass length for geometric and observed gates."""
    return duration_s > 8.0 and 0.78 * course_m <= distance_m <= 1.25 * course_m


def _detect_standing_launches(fs: FusedStream, stream_idx: int) -> List[LaunchCandidate]:
    """Find standing-launch autocross run candidates inside one FusedStream."""
    st = fs.stream
    t = st.t_s
    v = np.maximum(st.speed_mps, 0.0)
    ped = st.pedal_pct
    lon_g = fs.lon_g
    lat_g = fs.lat_g
    dist = fs.dist_m
    h = fs.heading_rad
    n = len(t)
    if n < 60:
        return []

    # Trigger when speed crosses 1.0 m/s upward
    crossings = np.flatnonzero((v[:-1] < 1.0) & (v[1:] >= 1.0)) + 1
    candidates: List[LaunchCandidate] = []
    last_launch_t = -1e9

    for i in crossings:
        ti = float(t[i])
        if ti - last_launch_t < 15.0:
            continue
        # Must have been essentially stopped within the preceding 4.0 s
        pre_lo = int(np.searchsorted(t, ti - 4.0))
        if float(v[pre_lo:i].min(initial=99.0)) > 0.6:
            continue
        # Must accelerate briskly within the next 5.0 s
        post_hi = int(np.searchsorted(t, ti + 5.0))
        if post_hi <= i + 5:
            continue
        if float(v[i:post_hi].max()) < 10.0:
            continue
        if float(ped[i:post_hi].max()) < 65.0 and float(lon_g[i:post_hi].max()) < 0.30:
            continue

        # Backtrack slightly to first rollout / hard pedal from standstill
        l_idx = int(i)
        while l_idx > pre_lo and v[l_idx - 1] > 0.35:
            l_idx -= 1

        # Start beam ~9.5 m past launch standstill
        target_d = float(dist[l_idx]) + AUTO_START_SETBACK_M
        sb_idx = int(np.searchsorted(dist, target_d))
        if sb_idx >= n - 20:
            continue

        # Walk forward to find post-finish cooldown (up to +150 s)
        max_end_idx = int(np.searchsorted(t, float(t[l_idx]) + 150.0))
        max_end_idx = min(max_end_idx, n - 1)
        min_race_idx = int(np.searchsorted(t, float(t[l_idx]) + 10.0))
        if min_race_idx >= max_end_idx:
            continue

        cool_idx = max_end_idx
        ended_at_clip_end = True
        v_peak_so_far = float(v[l_idx:min_race_idx].max())

        # Scan in 0.25 s steps for sustained non-racing cooldown
        k = min_race_idx
        while k < max_end_idx:
            vk = float(v[k])
            if vk > v_peak_so_far:
                v_peak_so_far = vk
            tk = float(t[k])
            w4_end = int(np.searchsorted(t, tk + 4.0))
            w6_end = int(np.searchsorted(t, tk + 6.0))
            if w4_end > max_end_idx:
                break

            max_ped_4 = float(ped[k:w4_end].max())
            max_lat_4 = float(np.max(np.abs(lat_g[k:w4_end])))
            min_v_4 = float(v[k:w4_end].min())

            # Condition 1: Car came to a stop (>=1.5s standstill)
            if min_v_4 < 0.5 and float(v[k : min(n, k + 40)].mean()) < 1.5:
                cool_idx = k
                ended_at_clip_end = False
                break
            # Condition 2: Speed dropped into return/cooldown speed with no hard throttle or high cornering G
            if vk < max(9.5, 0.42 * v_peak_so_far) and max_ped_4 < 65.0 and max_lat_4 < 0.62:
                cool_idx = k
                ended_at_clip_end = False
                break
            # Condition 3: Sustained 6 s low-effort coasting/return lane (catches a coast-down before a warm-up slalom)
            if w6_end <= max_end_idx:
                max_ped_6 = float(ped[k:w6_end].max())
                max_lat_6 = float(np.max(np.abs(lat_g[k:w6_end])))
                if max_ped_6 < 45.0 and max_lat_6 < 0.50:
                    cool_idx = k
                    ended_at_clip_end = False
                    break
            k = int(np.searchsorted(t, tk + 0.25))

        # Locate auto finish gate inside [min_race_idx, cool_idx]:
        # Last sustained high-speed WOT point followed by its immediate peak speed (within +0.65 s).
        # If immediate threshold braking (brake_flag & lon_g <= -0.5g) begins right after peak speed
        # (chute stop-box), advance slightly to braking onset (~0.25s) so finish sits cleanly at chute entry.
        if ended_at_clip_end:
            fin_idx = max_end_idx
        else:
            search_seg_ped = ped[min_race_idx : cool_idx + 1]
            search_seg_v = v[min_race_idx : cool_idx + 1]
            wot_hits = np.flatnonzero((search_seg_ped >= 75.0) & (search_seg_v >= 12.0))
            if len(wot_hits) > 0:
                last_wot = min_race_idx + int(wot_hits[-1])
                if float(t[cool_idx] - t[last_wot]) <= 6.0:
                    pk_hi = min(cool_idx, int(np.searchsorted(t, float(t[last_wot]) + 0.65)))
                    fin_idx = last_wot + int(np.argmax(v[last_wot : pk_hi + 1]))
                    # Check for immediate stop-box threshold braking within 0.6s after peak speed
                    brk_hi = min(cool_idx, int(np.searchsorted(t, float(t[fin_idx]) + 0.60)))
                    hard_brk = np.flatnonzero((st.brake_flag[fin_idx : brk_hi + 1] != 0) & (lon_g[fin_idx : brk_hi + 1] <= -0.50))
                    if len(hard_brk) > 0:
                        fin_idx = fin_idx + int(hard_brk[0])
                else:
                    fin_idx = cool_idx
            else:
                fin_idx = cool_idx

        run_dur = float(t[fin_idx] - t[sb_idx])
        run_dist = float(dist[fin_idx] - dist[sb_idx])
        peak_v = float(v[l_idx : fin_idx + 1].max())
        max_lat = float(np.max(np.abs(lat_g[l_idx : fin_idx + 1])))
        tot_turn_deg = float(np.sum(np.abs(np.diff(np.rad2deg(h[l_idx : fin_idx + 1])))))

        if (
            run_dur < MIN_RUN_DURATION_S
            or run_dist < MIN_RUN_DISTANCE_M
            or peak_v < MIN_RUN_PEAK_SPEED_MPS
            or (max_lat < 0.55 and tot_turn_deg < 150.0)
        ):
            continue

        candidates.append(
            LaunchCandidate(
                stream_idx=stream_idx,
                launch_idx=l_idx,
                start_beam_idx=sb_idx,
                finish_idx=fin_idx,
                cool_idx=cool_idx,
                ended_at_clip_end=ended_at_clip_end,
                length_m=run_dist,
                duration_s=run_dur,
                peak_speed_mps=peak_v,
            )
        )
        last_launch_t = float(t[fin_idx])

    return candidates


def _candidate_shape(fs: FusedStream, c: LaunchCandidate, n_pts: int = 40) -> Tuple[np.ndarray, np.ndarray]:
    d0 = float(fs.dist_m[c.start_beam_idx])
    d1 = float(fs.dist_m[c.finish_idx])
    ds = np.linspace(d0, d1, n_pts)
    e = np.interp(ds, fs.dist_m, fs.east_m)
    n = np.interp(ds, fs.dist_m, fs.north_m)
    h = np.interp(ds, fs.dist_m, fs.heading_rad)
    xy = np.column_stack([e, n])
    return xy - xy.mean(axis=0), np.column_stack([np.sin(h), np.cos(h)])


def _select_reference_candidate(
    fused_streams: List[FusedStream],
    candidates: List[LaunchCandidate],
) -> LaunchCandidate:
    """Cluster standing-launch candidates by shape and choose the cleanest consensus reference run."""
    complete = [c for c in candidates if not c.ended_at_clip_end]
    pool = complete if complete else candidates
    if len(pool) == 1:
        return pool[0]

    shapes = [_candidate_shape(fused_streams[c.stream_idx], c) for c in pool]
    # Find largest cluster of mutually shape-consistent candidates
    best_cluster: List[int] = [0]
    for i in range(len(pool)):
        members = [i]
        xy_i, h_i = shapes[i]
        len_i = pool[i].length_m
        for j in range(len(pool)):
            if j == i:
                continue
            len_j = pool[j].length_m
            if not (0.78 <= len_j / max(len_i, 1.0) <= 1.28):
                continue
            xy_j, h_j = shapes[j]
            err = float(np.median(np.linalg.norm(xy_i - xy_j, axis=1)))
            dot = float(np.percentile(np.sum(h_i * h_j, axis=1), 15))
            if err <= 14.0 and dot >= 0.55:
                members.append(j)
        if len(members) > len(best_cluster):
            best_cluster = members

    cluster = [pool[i] for i in best_cluster]
    cluster_shapes = [shapes[i][0] for i in best_cluster]
    med_len = float(np.median([c.length_m for c in cluster]))

    # Compute multi-run medoid deviation (especially p90, max, and start/finish endpoints)
    # so a single run with residual drift at start/finish (even with few raw jumps) is never chosen!
    med_shape = np.median(np.stack(cluster_shapes, axis=0), axis=0) if len(cluster) >= 3 else None

    def score(item_idx: int) -> Tuple[int, int, float]:
        c = cluster[item_idx]
        fs = fused_streams[c.stream_idx]
        st = fs.stream
        ts, tf = float(st.t_s[c.start_beam_idx]), float(st.t_s[c.finish_idx])
        in_gaps = [g["gap_s"] for g in st.join_gaps if ts - 1.5 < g["stream_t"] < tf + 1.5]
        total_gap_s = float(sum(in_gaps))
        has_gap = 1 if total_gap_s > 0.05 else 0
        near_gap = 1 if any(abs(g["stream_t"] - ts) < 1.5 or abs(g["stream_t"] - tf) < 1.5 for g in st.join_gaps) else 0
        if med_shape is not None:
            errs = np.linalg.norm(cluster_shapes[item_idx] - med_shape, axis=1)
            end_err = 0.5 * (float(errs[0]) + float(errs[-1]))
            # Pure medoid shape fidelity (p90 + max + start/finish endpoints), strictly preferring
            # uninterrupted zero-gap passes so clip join gaps never distort the reference frame.
            medoid_cost = float(np.percentile(errs, 90)) + 0.35 * float(errs.max()) + 0.50 * end_err + 2.0 * total_gap_s
            return (near_gap, has_gap, medoid_cost)
        return (near_gap, has_gap, 2.0 * total_gap_s + abs(c.length_m - med_len) / 20.0 + c.duration_s * 0.01)

    best_local = min(range(len(cluster)), key=score)
    return cluster[best_local]


def _resolve_manual_gate(
    gate_cfg: dict,
    fused_streams: List[FusedStream],
) -> Optional[Tuple[float, float, float]]:
    """Resolve a manual gate spec to (east_m, north_m, heading_rad)."""
    if not gate_cfg:
        return None
    # Explicit clip_relpath + pts_s takes precedence if coordinates are omitted
    if "east_m" in gate_cfg and "north_m" in gate_cfg and "heading_rad" in gate_cfg:
        coords = tuple(float(gate_cfg[k]) for k in ("east_m", "north_m", "heading_rad"))
        if not all(math.isfinite(value) for value in coords):
            raise ValueError("Gate coordinates and heading must be finite.")
        return coords
    clip_rel = gate_cfg.get("clip_relpath") or gate_cfg.get("file")
    pts_s = gate_cfg.get("pts_s") if "pts_s" in gate_cfg else gate_cfg.get("pts")
    if clip_rel and pts_s is not None:
        pts_val = float(pts_s)
        clip_name = Path(str(clip_rel)).name.casefold()
        for fs in fused_streams:
            for pi, piece in enumerate(fs.stream.pieces):
                all_paths = [piece.clip.relpath] + list(piece.files_by_cam.values())
                if any(Path(p).name.casefold() == clip_name for p in all_paths):
                    mask = fs.stream.clip_idx == pi
                    ts_p = fs.stream.clip_pts_s[mask]
                    if len(ts_p) >= 2:
                        # Adjust pts_val if specified on a secondary camera
                        cam_off = 0.0
                        for cam_k, p_rel in piece.files_by_cam.items():
                            if Path(p_rel).name.casefold() == clip_name:
                                cam_off = float(piece.cam_offsets_s.get(cam_k, 0.0))
                                break
                        primary_pts = pts_val - cam_off
                        if not ts_p[0] <= primary_pts <= ts_p[-1]:
                            continue
                        e = float(np.interp(primary_pts, ts_p, fs.east_m[mask]))
                        n = float(np.interp(primary_pts, ts_p, fs.north_m[mask]))
                        h = float(np.interp(primary_pts, ts_p, np.unwrap(fs.heading_rad[mask])))
                        return e, n, h
    raise ValueError(f"Cannot locate gate {gate_cfg!r} in the available recordings.")


def _project_onto_course(
    xy: np.ndarray,
    heading_rad: np.ndarray,
    course_ref: dict,
    max_dist_m: float = 12.0,
    min_cos: float = 0.65,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Project (xy, heading_rad) onto 1.0 m course_reference centerline.

    Returns (s_matched, valid_mask, cross_track_abs_m).
    """
    ref_s = np.asarray(course_ref["s_m"], dtype=np.float64)
    ref_xy = np.column_stack([course_ref["east_m"], course_ref["north_m"]])
    ref_h = np.asarray(course_ref["heading_rad"], dtype=np.float64)
    ref_hv = np.column_stack([np.sin(ref_h), np.cos(ref_h)])

    tree = cKDTree(np.column_stack([ref_xy, 25.0 * ref_hv]))
    hv = np.column_stack([np.sin(heading_rad), np.cos(heading_rad)])
    _, nn = tree.query(np.column_stack([xy, 25.0 * hv]))

    dvec = xy - ref_xy[nn]
    dist_2d = np.linalg.norm(dvec, axis=1)
    dot_h = np.sum(hv * ref_hv[nn], axis=1)
    ct = np.abs(dvec[:, 0] * ref_hv[nn, 1] - dvec[:, 1] * ref_hv[nn, 0])
    along = dvec[:, 0] * ref_hv[nn, 0] + dvec[:, 1] * ref_hv[nn, 1]
    s_proj = np.clip(ref_s[nn] + along, 0.0, float(course_ref["course_length_m"]))
    valid = (dist_2d <= max_dist_m) & (dot_h >= min_cos)
    return s_proj, valid, ct


def _extract_unclaimed_moving_intervals(
    fs: FusedStream,
    claimed: List[Tuple[float, float]],
) -> List[Tuple[int, int]]:
    """Find contiguous high-speed driving intervals not overlapping claimed complete runs."""
    t = fs.stream.t_s
    v = np.maximum(fs.stream.speed_mps, 0.0)
    n = len(t)
    if n < 60:
        return []

    free = np.ones(n, dtype=bool)
    for lo, hi in claimed:
        free &= ~((t >= lo - 3.0) & (t <= hi + 3.0))

    moving = free & (v >= 5.0)
    if int(moving.sum()) < 60:
        return []

    # Bridge brief slow corners (< 3.5 s) inside an active partial run
    idx_m = np.flatnonzero(moving)
    intervals: List[Tuple[int, int]] = []
    start = int(idx_m[0])
    prev = start
    for cur in idx_m[1:]:
        cur_i = int(cur)
        if float(t[cur_i] - t[prev]) > 4.0:
            intervals.append((start, prev))
            start = cur_i
        prev = cur_i
    intervals.append((start, prev))

    kept: List[Tuple[int, int]] = []
    for a, b in intervals:
        if float(t[b] - t[a]) >= 7.0 and float(v[a : b + 1].max()) >= 14.0:
            kept.append((a, b))
    return kept


def _build_run_entry_and_npz(
    run_id: str,
    run_number: int,
    activity_type: str,
    status: str,
    fs: FusedStream,
    i_lo: int,
    i_hi: int,
    t_origin: float,
    elapsed_s: Optional[float],
    nose_corrected_s: Optional[float],
    covered_s_range: Tuple[float, float],
    xy_aligned: np.ndarray,
    heading_aligned: np.ndarray,
    se2_align: Dict[str, float],
    cross_track_med_m: float,
    primary_camera: str,
    traj_dir: Path,
) -> dict:
    """Keep real samples on both sides of a provisional race interval.

    Geometry refinement can move a gate across several samples. Retain the
    surrounding exposures under the very same rigid alignment as the run.
    The guard samples are for re-timing and playback, never extra race time.
    """
    st = fs.stream
    wall_start = st.wall_epoch(i_lo) + (t_origin - st.t_s[i_lo])
    # A missing provisional finish does not invalidate the start. Keep
    # pre-start exposures so both timing heads can still be triangulated.
    if status in ("complete", "partial_finish"):
        anchor = i_lo
        i_lo = min(i_lo, int(np.searchsorted(st.t_s, t_origin - GATE_GUARD_S)))
        if elapsed_s is not None:
            end = t_origin + elapsed_s + GATE_GUARD_S
            i_hi = max(i_hi, int(np.searchsorted(st.t_s, end, side="right")) - 1)
        angle = heading_aligned[0] - fs.heading_rad[anchor]
        c, s = math.cos(angle), math.sin(angle)
        xy = np.column_stack((fs.east_m[i_lo:i_hi+1], fs.north_m[i_lo:i_hi+1]))
        xy_aligned = (xy-xy[anchor-i_lo]) @ np.array([[c,-s],[s,c]]) + xy_aligned[0]
        heading_aligned = fs.heading_rad[i_lo:i_hi+1] + angle
    sl = slice(i_lo, i_hi + 1)

    t_s = st.t_s[sl] - t_origin
    seq = st.seq[sl].astype(np.int64)
    src_clip_idx = st.clip_idx[sl]
    clip_pts_s = st.clip_pts_s[sl]
    east_m = xy_aligned[:, 0]
    north_m = xy_aligned[:, 1]
    raw_east_m = st.raw_east_m[sl]
    raw_north_m = st.raw_north_m[sl]
    heading_rad = heading_aligned
    speed_mps = np.maximum(st.speed_mps[sl], 0.0)
    lat_g = fs.lat_g[sl]
    lon_g = fs.lon_g[sl]
    vert_g = fs.vert_g[sl]
    pedal_pct = st.pedal_pct[sl]
    brake_flag = st.brake_flag[sl].astype(np.uint8)
    steer_deg = st.steer_deg[sl]
    is_gap_after = st.is_gap_after[sl].astype(np.uint8).copy()
    if len(is_gap_after):
        is_gap_after[-1] = 0

    # Remap stream clip indices to local 0..M-1 indices into this run's clips[] list
    unique_pieces: List[int] = []
    for ci in src_clip_idx:
        cii = int(ci)
        if not unique_pieces or unique_pieces[-1] != cii:
            if cii not in unique_pieces:
                unique_pieces.append(cii)
    remap = {old_i: new_i for new_i, old_i in enumerate(unique_pieces)}
    local_clip_idx = np.array([remap[int(ci)] for ci in src_clip_idx], dtype=np.int32)

    clips_meta: List[dict] = []
    for new_i, old_i in enumerate(unique_pieces):
        piece = st.pieces[old_i]
        m = local_clip_idx == new_i
        clips_meta.append(
            {
                "clip_idx": new_i,
                "stamp": piece.clip.stamp,
                "relpath": piece.clip.relpath,
                "start_run_t": round(float(t_s[m][0]), 6),
                "end_run_t": round(float(t_s[m][-1]), 6),
                "clip_pts_start": round(float(clip_pts_s[m][0]), 6),
                "clip_pts_end": round(float(clip_pts_s[m][-1]), 6),
                "files": dict(piece.files_by_cam),
                "cam_offsets_s": dict(piece.cam_offsets_s),
            }
        )

    # Join gaps strictly inside this run window
    t_lo_abs, t_hi_abs = float(st.t_s[i_lo]), float(st.t_s[i_hi])
    run_gaps = [
        {
            "run_t": round(float(g["stream_t"] - t_origin), 4),
            "gap_s": round(float(g["gap_s"]), 4),
            "seq_delta": int(g["seq_delta"]),
        }
        for g in st.join_gaps
        if t_lo_abs < g["stream_t"] < t_hi_abs
    ]

    # Wall clock at run start
    wall_dt = datetime(1970, 1, 1) + timedelta(seconds=float(wall_start))
    start_wall_iso = wall_dt.isoformat(timespec="seconds")
    clock_str = wall_dt.strftime("%H:%M:%S")

    # Compute per-run raw jump stats strictly within this run slice
    dt_r = np.diff(t_s)
    h_raw_r = np.deg2rad(st.heading_deg[sl])
    res_r = np.hypot(
        np.diff(raw_east_m) - dt_r * 0.5 * (speed_mps[:-1] * np.sin(h_raw_r[:-1]) + speed_mps[1:] * np.sin(h_raw_r[1:])),
        np.diff(raw_north_m) - dt_r * 0.5 * (speed_mps[:-1] * np.cos(h_raw_r[:-1]) + speed_mps[1:] * np.cos(h_raw_r[1:])),
    )
    cont_r = (dt_r < 0.12) & (is_gap_after[:-1] == 0)
    if elapsed_s is not None:
        cont_r &= (t_s[:-1]>=0) & (t_s[1:]<=elapsed_s)
    run_jumps = int((res_r[cont_r] > 1.0).sum()) if int(cont_r.sum()) else 0
    run_max_jump = float(res_r[cont_r].max()) if int(cont_r.sum()) else 0.0

    # Save trajectories/<run_id>.npz atomically
    traj_dir.mkdir(parents=True, exist_ok=True)
    npz_path = traj_dir / f"{run_id}.npz"
    tmp_npz = traj_dir / f"{run_id}.tmp.npz"
    np.savez_compressed(
        tmp_npz,
        t_s=t_s,
        seq=seq,
        clip_idx=local_clip_idx,
        clip_pts_s=clip_pts_s,
        east_m=east_m,
        north_m=north_m,
        raw_east_m=raw_east_m,
        raw_north_m=raw_north_m,
        heading_rad=heading_rad,
        speed_mps=speed_mps,
        lat_g=lat_g,
        lon_g=lon_g,
        vert_g=vert_g,
        pedal_pct=pedal_pct,
        brake_flag=brake_flag,
        steer_deg=steer_deg,
        is_gap_after=is_gap_after,
    )
    tmp_npz.replace(npz_path)

    label = f"Run {run_number}" if status == "complete" else f"Run {run_number} (partial)"
    return {
        "run_id": run_id,
        "label": label,
        "run_number": run_number,
        "activity_type": activity_type,
        "status": status,
        "start_wall_iso": start_wall_iso,
        "clock_str": clock_str,
        "timing": {"start_run_t": 0., "end_run_t": elapsed_s} if elapsed_s is not None else None,
        "elapsed_s": round(float(elapsed_s), 4) if elapsed_s is not None else None,
        "nose_corrected_s": round(float(nose_corrected_s), 4) if nose_corrected_s is not None else None,
        "covered_s_range": [round(float(covered_s_range[0]), 3), round(float(covered_s_range[1]), 3)],
        "primary_camera": primary_camera,
        "clips": clips_meta,
        "join_gaps": run_gaps,
        "se2_align": se2_align,
        "fusion_qa": {
            "raw_jumps_fixed": run_jumps,
            "max_raw_jump_m": round(run_max_jump, 3),
            "cross_track_med_m": round(float(cross_track_med_m), 4),
            "roll_alpha": float(fs.qa["roll_alpha"]),
            "ax_bias": float(fs.qa["ax_bias"]),
            "ay_bias": float(fs.qa["ay_bias"]),
            "imu_delay_frames": int(fs.qa["imu_delay_frames"]),
        },
    }


def _empty_detection(out_dir: Path, index: dict, reason: str) -> Tuple[dict, dict]:
    # A copied event often contains portable results without local TeslaCam clips.
    # Scanning an empty folder must leave that event fully browsable.
    for name in ("runs_manifest.json", "event_bundle.json"):
        old = out_dir / name
        if old.is_file() and json.loads(old.read_bytes()).get("runs"):
            raise ValueError(f"{reason} Kept prior results. Restore the originals in raw/ "
                             "or use --event with --review to inspect the saved analysis.")
    index["issues"].append({"relpath": "raw/", "code": "no_passes", "message": reason})
    reference = {
        "origin": index["origin"], "course_length_m": 0.0, "station_step_m": 1.0,
        "reference_run_id": None, "s_m": [], "east_m": [], "north_m": [],
        "heading_rad": [], "curvature_1pm": [], "start_gate": None, "finish_gate": None,
    }
    manifest = {"runs": []}
    atomic_write_json(out_dir / "telemetry_index.json", index)
    atomic_write_json(out_dir / "course_reference.json", reference)
    atomic_write_json(out_dir / "runs_manifest.json", manifest)
    return reference, manifest


def detect_and_align_runs(
    event_dir: Path,
    index_obj: dict,
    streams: List[ChainedStream],
    gate_overrides: Optional[dict] = None,
    progress_cb: Optional[Callable[[str, float, str], None]] = None,
) -> Tuple[dict, dict]:
    """Fuse all streams, auto-detect course/gates/runs (complete + partial), align SE(2), write outputs."""
    event_dir = Path(event_dir).resolve()
    out_dir = event_dir / "processed" / "raceapp"
    traj_dir = out_dir / "trajectories"
    traj_dir.mkdir(parents=True, exist_ok=True)

    origin_lat = float(index_obj["origin"]["lat"])
    origin_lon = float(index_obj["origin"]["lon"])
    primary_camera = str(index_obj.get("primary_camera", "front"))

    if not streams:
        return _empty_detection(out_dir, index_obj, "No usable TeslaCam telemetry was found.")

    if progress_cb:
        progress_cb("telemetry", 0.56, f"Running kinematic-IMU-GPS trajectory fusion on {len(streams)} streams")

    # Estimate global stationary IMU bias across event as fallback for partial/rolling streams
    stat_ax_all = []
    stat_ay_all = []
    for st in streams:
        m = st.speed_mps < 0.2
        if int(m.sum()) >= 20:
            stat_ax_all.append(float(np.median(st.ax[m])))
            stat_ay_all.append(float(np.median(st.ay[m])))
    fb_ax = float(np.clip(np.median(stat_ax_all), -0.45, 0.45)) if stat_ax_all else 0.0
    fb_ay = float(np.clip(np.median(stat_ay_all), -0.45, 0.45)) if stat_ay_all else 0.0

    fused_streams = [fuse_stream(st, fallback_ax_bias=fb_ax, fallback_ay_bias=fb_ay) for st in streams]

    if progress_cb:
        progress_cb("telemetry", 0.68, "Detecting standing launches and consensus course geometry")

    all_launches: List[LaunchCandidate] = []
    for s_idx, fs in enumerate(fused_streams):
        all_launches.extend(_detect_standing_launches(fs, s_idx))

    # Load optional manual gate overrides (arg or configs/course_gates.json)
    cfg_gates = gate_overrides
    if cfg_gates is None:
        gates_file = event_dir / "configs" / "course_gates.json"
        if gates_file.is_file():
            cfg_gates = json.loads(gates_file.read_text(encoding="utf-8-sig"))
    if cfg_gates is not None and (not isinstance(cfg_gates, dict) or
                                  (cfg_gates and not {"start_gate", "finish_gate"}.intersection(cfg_gates))):
        raise ValueError("Expected start_gate or finish_gate in configs/course_gates.json.")

    manual_start = _resolve_manual_gate((cfg_gates or {}).get("start_gate"), fused_streams)
    manual_finish = _resolve_manual_gate((cfg_gates or {}).get("finish_gate"), fused_streams)

    if not all_launches and not (manual_start and manual_finish):
        return _empty_detection(out_dir, index_obj, "No standing launch or complete pair of manual gates.")

    # Establish reference run & start/finish gates
    if all_launches:
        ref_cand = _select_reference_candidate(fused_streams, all_launches)
        ref_fs = fused_streams[ref_cand.stream_idx]
        ref_st = ref_fs.stream
        auto_start = (
            float(ref_fs.east_m[ref_cand.start_beam_idx]),
            float(ref_fs.north_m[ref_cand.start_beam_idx]),
            float(ref_fs.heading_rad[ref_cand.start_beam_idx]),
        )
        auto_finish = (
            float(ref_fs.east_m[ref_cand.finish_idx]),
            float(ref_fs.north_m[ref_cand.finish_idx]),
            float(ref_fs.heading_rad[ref_cand.finish_idx]),
        )
        start_gate = manual_start if manual_start is not None else auto_start
        finish_gate = manual_finish if manual_finish is not None else auto_finish
        start_src = "manual" if manual_start is not None else "auto"
        finish_src = "manual" if manual_finish is not None else "auto"

        # Find exact reference start/finish crossing times
        ref_xy_full = np.column_stack([ref_fs.east_m, ref_fs.north_m])
        if manual_start is not None:
            s_hits = find_gate_crossings(ref_st.t_s, ref_xy_full, ref_fs.heading_rad, ref_st.speed_mps, *start_gate)
            t_ref_s = min(s_hits, key=lambda h: abs(h[0] - float(ref_st.t_s[ref_cand.start_beam_idx])))[0] if s_hits else float(ref_st.t_s[ref_cand.start_beam_idx])
        else:
            t_ref_s = float(ref_st.t_s[ref_cand.start_beam_idx])

        if manual_finish is not None:
            f_hits = [h for h in find_gate_crossings(ref_st.t_s, ref_xy_full, ref_fs.heading_rad, ref_st.speed_mps, *finish_gate) if h[0] > t_ref_s + 5.0]
            t_ref_f = min(f_hits, key=lambda h: abs(h[0] - float(ref_st.t_s[ref_cand.finish_idx])))[0] if f_hits else float(ref_st.t_s[ref_cand.finish_idx])
        else:
            t_ref_f = float(ref_st.t_s[ref_cand.finish_idx])
    else:
        # Both gates manually provided, no standing launch found (e.g. rolling start event)
        start_gate = manual_start
        finish_gate = manual_finish
        start_src = finish_src = "manual"
        ref_fs = None
        t_ref_s = t_ref_f = 0.0
        for fs in fused_streams:
            xy_f = np.column_stack([fs.east_m, fs.north_m])
            sh = find_gate_crossings(fs.stream.t_s, xy_f, fs.heading_rad, fs.stream.speed_mps, *start_gate)
            fh = find_gate_crossings(fs.stream.t_s, xy_f, fs.heading_rad, fs.stream.speed_mps, *finish_gate)
            pairs = [(s[0], f[0]) for s in sh for f in fh if 10.0 <= f[0] - s[0] <= 180.0]
            if pairs:
                ref_fs = fs
                t_ref_s, t_ref_f = pairs[0]
                break
        if ref_fs is None:
            raise ValueError("Manual start/finish gates did not match any pass in the uploaded footage")

    # Initial 1.0 m course reference built on the reference run
    course_ref = build_course_reference(
        origin_lat=origin_lat,
        origin_lon=origin_lon,
        reference_run_id="pending",
        ref_t=ref_fs.stream.t_s,
        ref_east=ref_fs.east_m,
        ref_north=ref_fs.north_m,
        ref_heading_rad=ref_fs.heading_rad,
        ref_speed=ref_fs.stream.speed_mps,
        t_start=t_ref_s,
        t_finish=t_ref_f,
        start_gate_source=start_src,
        finish_gate_source=finish_src,
        station_step_m=1.0,
    )
    course_len = float(course_ref["course_length_m"])
    ref_center_xy = np.column_stack([course_ref["east_m"], course_ref["north_m"]])
    ref_center_h = np.asarray(course_ref["heading_rad"], dtype=np.float64)

    if progress_cb:
        progress_cb("telemetry", 0.78, "Aligning runs via 4D SE(2) ICP and recovering partial passes")

    # Match all standing-launch candidates against reference course (complete or partial_finish)
    matched_records = []  # tuples before final chronological numbering
    claimed_by_stream: Dict[int, List[Tuple[float, float]]] = {i: [] for i in range(len(fused_streams))}

    def add_claimed(s_idx: int, t0: float, t1: float) -> None:
        claimed_by_stream[s_idx].append((t0, t1))

    # First pass: standing-launch candidates
    for cand in all_launches:
        fs = fused_streams[cand.stream_idx]
        st = fs.stream
        t = st.t_s
        # Take generous window around candidate for ICP alignment
        win_lo = max(0, int(np.searchsorted(t, float(t[cand.launch_idx]) - 1.5)))
        win_hi = min(len(t) - 1, int(np.searchsorted(t, float(t[cand.finish_idx]) + 5.0)))
        win_xy = np.column_stack([fs.east_m[win_lo : win_hi + 1], fs.north_m[win_lo : win_hi + 1]])
        win_h = fs.heading_rad[win_lo : win_hi + 1]
        win_t = t[win_lo : win_hi + 1]
        win_v = np.maximum(st.speed_mps[win_lo : win_hi + 1], 0.0)

        is_ref_cand = (fs is ref_fs) and abs(float(t[cand.start_beam_idx]) - t_ref_s) < 2.0
        if is_ref_cand:
            xy_al, h_al = win_xy.copy(), win_h.copy()
            se2 = {"dx": 0.0, "dy": 0.0, "dtheta_deg": 0.0}
            ct_med, ct_p90 = 0.0, 0.0
        else:
            xy_al, h_al, se2, ct_med, ct_p90 = align_trajectory_se2(win_xy, win_h, ref_center_xy, ref_center_h)

        # Verify course overlap on the aligned trajectory
        s_proj, valid_p, ct_arr = _project_onto_course(xy_al, h_al, course_ref, max_dist_m=12.0, min_cos=0.60)
        if int(valid_p.sum()) < 40:
            continue
        ct_med_v = float(np.median(ct_arr[valid_p]))
        ct_p90_v = float(np.percentile(ct_arr[valid_p], 90))
        if ct_med_v > 5.5 or ct_p90_v > 10.5:
            continue

        # Find exact directional crossings of Start and Finish gates on the aligned trajectory
        s_hits = find_gate_crossings(win_t, xy_al, h_al, win_v, *start_gate)
        f_hits = find_gate_crossings(win_t, xy_al, h_al, win_v, *finish_gate)

        best_pair = None
        for ts_c, _, _ in s_hits:
            for tf_c, _, _ in f_hits:
                d0, d1 = np.interp([ts_c, tf_c], t, fs.dist_m)
                if matches_course_span(tf_c - ts_c, d1 - d0, course_len):
                    if best_pair is None or abs((d1 - d0) - course_len) < abs(best_pair[2] - course_len):
                        best_pair = (ts_c, tf_c, d1 - d0)

        if best_pair is not None and not (cand.ended_at_clip_end and best_pair[1] >= float(win_t[-1]) - 0.25):
            ts_c, tf_c, _ = best_pair
            # Bracketing sample indices inside [win_lo..win_hi]
            li0 = max(0, int(np.searchsorted(win_t, ts_c)) - 1)
            li1 = min(len(win_t) - 1, int(np.searchsorted(win_t, tf_c)))
            i_lo = win_lo + li0
            i_hi = win_lo + li1

            # Front-bumper nose-time advance on full stream clock
            t_nose_s = nose_time_advance(t, st.speed_mps, ts_c, DEFAULT_VEHICLE_LENGTH_M / 2.0)
            t_nose_f = nose_time_advance(t, st.speed_mps, tf_c, DEFAULT_VEHICLE_LENGTH_M / 2.0)
            elapsed = tf_c - ts_c
            nose_elapsed = t_nose_f - t_nose_s

            matched_records.append(
                {
                    "is_ref": is_ref_cand,
                    "ended_at_clip_end": cand.ended_at_clip_end,
                    "wall_epoch": st.wall_epoch(i_lo),
                    "activity_type": "race",
                    "status": "complete",
                    "fs": fs,
                    "i_lo": i_lo,
                    "i_hi": i_hi,
                    "t_origin": ts_c,
                    "t_finish": tf_c,
                    "elapsed_s": elapsed,
                    "nose_corrected_s": nose_elapsed,
                    "covered_s_range": (0.0, course_len),
                    "xy_al": xy_al[li0 : li1 + 1],
                    "h_al": h_al[li0 : li1 + 1],
                    "se2": se2,
                    "ct_med": ct_med_v,
                }
            )
            add_claimed(cand.stream_idx, ts_c, tf_c)
        else:
            # Provisional partial finish. Both recorded timing heads may supersede this estimate.
            v_ids = np.flatnonzero(valid_p)
            s_lo = float(s_proj[v_ids[0]])
            s_hi = float(s_proj[v_ids[-1]])
            if s_hi - s_lo < max(MIN_PARTIAL_COVER_M, MIN_PARTIAL_COVER_FRAC * course_len):
                continue
            ts_c = s_hits[0][0] if s_hits else float(win_t[v_ids[0]])
            li0 = max(0, int(np.searchsorted(win_t, ts_c)) - 1) if s_hits else int(v_ids[0])
            li1 = int(v_ids[-1])
            if li1 <= li0 + 20:
                continue
            i_lo = win_lo + li0
            i_hi = win_lo + li1
            matched_records.append(
                {
                    "is_ref": False,
                    "wall_epoch": st.wall_epoch(i_lo),
                    "activity_type": "partial",
                    "status": "partial_finish",
                    "fs": fs,
                    "i_lo": i_lo,
                    "i_hi": i_hi,
                    "t_origin": ts_c,
                    "elapsed_s": None,
                    "nose_corrected_s": None,
                    "covered_s_range": (0.0 if s_hits else s_lo, s_hi),
                    "xy_al": xy_al[li0 : li1 + 1],
                    "h_al": h_al[li0 : li1 + 1],
                    "se2": se2,
                    "ct_med": ct_med_v,
                }
            )
            add_claimed(cand.stream_idx, float(t[i_lo]), float(t[i_hi]))

    # Multi-run consensus auto-finish refinement:
    # Across N >= 2 complete runs, some drivers hold WOT 15-25m past the timing beam while
    # others lift right at the beam. Placing auto finish_gate at the 15th percentile of last-WOT
    # positions is a provisional estimate only, subject to a measured gate override.
    complete_recs = [r for r in matched_records if r["status"] == "complete" and not r.get("ended_at_clip_end")]
    if finish_src == "auto" and len(complete_recs) >= 2:
        ref_s_arr = np.asarray(course_ref["s_m"], dtype=np.float64)
        wot_s_vals: List[float] = []
        for rec in complete_recs:
            fs_r = rec["fs"]
            sl_r = slice(rec["i_lo"], rec["i_hi"] + 1)
            ped_r = fs_r.stream.pedal_pct[sl_r]
            v_r = np.maximum(fs_r.stream.speed_mps[sl_r], 0.0)
            hits = np.flatnonzero((ped_r >= 80.0) & (v_r >= 12.0))
            if len(hits) > 0:
                k_last = int(hits[-1])
                d_to_ref = np.hypot(ref_center_xy[:, 0] - rec["xy_al"][k_last, 0], ref_center_xy[:, 1] - rec["xy_al"][k_last, 1])
                s_k = float(ref_s_arr[int(np.argmin(d_to_ref))])
                if s_k >= 0.80 * course_len:
                    wot_s_vals.append(s_k)
        if len(wot_s_vals) >= 2:
            # Restrict to the true finish-straight WOT cluster (within 32m and 35 deg heading of
            # the 65th-percentile WOT) so cautious sight-laps or off-course coasting runs that never
            # hit 80% pedal after the final corner can NEVER pull the finish gate back across a turn!
            anchor_s = float(np.percentile(wot_s_vals, 65))
            ref_h_arr = np.asarray(course_ref["heading_rad"], dtype=np.float64)
            anchor_h = float(np.interp(anchor_s, ref_s_arr, ref_h_arr))
            min_cos_fin = math.cos(math.radians(35.0))
            inlier_wots = [
                s_k
                for s_k in wot_s_vals
                if abs(s_k - anchor_s) <= 32.0
                and math.cos(float(np.interp(s_k, ref_s_arr, ref_h_arr)) - anchor_h) >= min_cos_fin
            ]
            if len(inlier_wots) < 2:
                inlier_wots = wot_s_vals
            s_fin_cons = float(np.percentile(inlier_wots, 15))
            if 0.85 * course_len <= s_fin_cons <= course_len - 2.0:
                e_fin = float(np.interp(s_fin_cons, ref_s_arr, course_ref["east_m"]))
                n_fin = float(np.interp(s_fin_cons, ref_s_arr, course_ref["north_m"]))
                h_fin = float(np.interp(s_fin_cons, ref_s_arr, course_ref["heading_rad"]))
                finish_gate = (e_fin, n_fin, h_fin)
                # Re-trim reference course & all already-matched complete runs to consensus finish gate
                ref_xy_full = np.column_stack([ref_fs.east_m, ref_fs.north_m])
                f_hits_ref = [h for h in find_gate_crossings(ref_fs.stream.t_s, ref_xy_full, ref_fs.heading_rad, ref_fs.stream.speed_mps, *finish_gate) if h[0] > t_ref_s + 8.0]
                if f_hits_ref:
                    t_ref_f = f_hits_ref[0][0]
                    course_ref = build_course_reference(
                        origin_lat=origin_lat,
                        origin_lon=origin_lon,
                        reference_run_id="pending",
                        ref_t=ref_fs.stream.t_s,
                        ref_east=ref_fs.east_m,
                        ref_north=ref_fs.north_m,
                        ref_heading_rad=ref_fs.heading_rad,
                        ref_speed=ref_fs.stream.speed_mps,
                        t_start=t_ref_s,
                        t_finish=t_ref_f,
                        start_gate_source=start_src,
                        finish_gate_source=finish_src,
                        station_step_m=1.0,
                    )
                    course_len = float(course_ref["course_length_m"])
                    ref_center_xy = np.column_stack([course_ref["east_m"], course_ref["north_m"]])
                    ref_center_h = np.asarray(course_ref["heading_rad"], dtype=np.float64)
                    for rec in matched_records:
                        if rec["status"] != "complete":
                            continue
                        fs_r = rec["fs"]
                        t_r = fs_r.stream.t_s[rec["i_lo"] : rec["i_hi"] + 1]
                        v_r = np.maximum(fs_r.stream.speed_mps[rec["i_lo"] : rec["i_hi"] + 1], 0.0)
                        fh_r = [h for h in find_gate_crossings(t_r, rec["xy_al"], rec["h_al"], v_r, *finish_gate) if h[0] > rec["t_origin"] + 8.0]
                        if fh_r:
                            tf_new = fh_r[0][0]
                            li1_new = min(len(t_r) - 1, int(np.searchsorted(t_r, tf_new)))
                            rec["i_hi"] = rec["i_lo"] + li1_new
                            rec["xy_al"] = rec["xy_al"][: li1_new + 1]
                            rec["h_al"] = rec["h_al"][: li1_new + 1]
                            t_ns = nose_time_advance(fs_r.stream.t_s, fs_r.stream.speed_mps, rec["t_origin"], DEFAULT_VEHICLE_LENGTH_M / 2.0)
                            t_nf = nose_time_advance(fs_r.stream.t_s, fs_r.stream.speed_mps, tf_new, DEFAULT_VEHICLE_LENGTH_M / 2.0)
                            rec["t_finish"] = tf_new
                            rec["elapsed_s"] = tf_new - rec["t_origin"]
                            rec["nose_corrected_s"] = t_nf - t_ns
                            rec["covered_s_range"] = (0.0, course_len)

    # A timed plane can be oblique to the trajectory. Preserve the specified
    # plane, rather than regenerating its normal from the reference car.
    for name, gate in (("start_gate",manual_start), ("finish_gate",manual_finish)):
        if gate is not None:
            course_ref[name].update(east_m=gate[0], north_m=gate[1], heading_rad=gate[2])

    # Multi-run trimmed-median centerline refinement (N >= 3 complete runs):
    # Centers course_reference.json onto the smooth median lateral path across all aligned
    # complete runs so the reference centerline & start/finish gates sit dead-center through
    # the course corridor without disturbing Pass-1 SE(2) gate timings.
    complete_for_center = [r for r in matched_records if r["status"] == "complete"]
    if len(complete_for_center) >= 3:
        course_ref = refine_consensus_centerline(
            course_ref,
            [(r["xy_al"], r["h_al"]) for r in complete_for_center],
            station_step_m=1.0,
        )
        course_len = float(course_ref["course_length_m"])
        ref_center_xy = np.column_stack([course_ref["east_m"], course_ref["north_m"]])
        ref_center_h = np.asarray(course_ref["heading_rad"], dtype=np.float64)
        sg_c = course_ref["start_gate"]
        fg_c = course_ref["finish_gate"]
        start_gate = (float(sg_c["east_m"]), float(sg_c["north_m"]), float(sg_c["heading_rad"]))
        finish_gate = (float(fg_c["east_m"]), float(fg_c["north_m"]), float(fg_c["heading_rad"]))
        for rec in matched_records:
            if rec["status"] == "complete":
                rec["covered_s_range"] = (0.0, course_len)
            _, vp, ct_new = _project_onto_course(rec["xy_al"], rec["h_al"], course_ref, max_dist_m=12.0, min_cos=0.60)
            if int(vp.sum()) >= 20:
                rec["ct_med"] = float(np.median(ct_new[vp]))

    # Second pass: recover rolling/partial runs from unclaimed high-speed intervals (e.g. a recording that starts late)
    for s_idx, fs in enumerate(fused_streams):
        st = fs.stream
        t = st.t_s
        for a_idx, b_idx in _extract_unclaimed_moving_intervals(fs, claimed_by_stream[s_idx]):
            win_xy = np.column_stack([fs.east_m[a_idx : b_idx + 1], fs.north_m[a_idx : b_idx + 1]])
            win_h = fs.heading_rad[a_idx : b_idx + 1]
            win_t = t[a_idx : b_idx + 1]
            win_v = np.maximum(st.speed_mps[a_idx : b_idx + 1], 0.0)

            xy_al, h_al, se2, _, _ = align_trajectory_se2(win_xy, win_h, ref_center_xy, ref_center_h)
            s_proj, valid_p, ct_arr = _project_onto_course(xy_al, h_al, course_ref, max_dist_m=11.0, min_cos=0.68)
            if int(valid_p.sum()) < 60:
                continue

            # Extract longest contiguous valid on-course block
            v_ids = np.flatnonzero(valid_p)
            blocks = []
            bs = int(v_ids[0])
            bp = bs
            for cur in v_ids[1:]:
                ci = int(cur)
                if float(win_t[ci] - win_t[bp]) > 2.0:
                    blocks.append((bs, bp))
                    bs = ci
                bp = ci
            blocks.append((bs, bp))

            for bs, bp in blocks:
                if bp - bs < 60:
                    continue
                s_blk = s_proj[bs : bp + 1]
                # Require forward course progression & substantial coverage (excludes return-lane warm-up slaloms!)
                ds_net = float(s_blk[-1] - s_blk[0])
                if ds_net < max(MIN_PARTIAL_COVER_M, MIN_PARTIAL_COVER_FRAC * course_len):
                    continue
                if float(np.median(ct_arr[bs : bp + 1])) > 5.0:
                    continue
                if float(np.mean(np.diff(s_blk) >= -0.2)) < 0.80:
                    continue
                # Must exhibit genuine cornering load or high speed on-course
                if float(np.max(np.abs(fs.lat_g[a_idx + bs : a_idx + bp + 1]))) < 0.65:
                    continue

                # Check if it actually crossed both gates (e.g. rolling start complete pass)
                sh = find_gate_crossings(win_t[bs : bp + 1], xy_al[bs : bp + 1], h_al[bs : bp + 1], win_v[bs : bp + 1], *start_gate)
                fh = find_gate_crossings(win_t[bs : bp + 1], xy_al[bs : bp + 1], h_al[bs : bp + 1], win_v[bs : bp + 1], *finish_gate)

                if sh and fh and fh[-1][0] > sh[0][0] + 8.0:
                    ts_c, tf_c = sh[0][0], fh[-1][0]
                    li0 = bs + max(0, int(np.searchsorted(win_t[bs : bp + 1], ts_c)) - 1)
                    li1 = bs + min(bp - bs, int(np.searchsorted(win_t[bs : bp + 1], tf_c)))
                    t_ns = nose_time_advance(t, st.speed_mps, ts_c, DEFAULT_VEHICLE_LENGTH_M / 2.0)
                    t_nf = nose_time_advance(t, st.speed_mps, tf_c, DEFAULT_VEHICLE_LENGTH_M / 2.0)
                    matched_records.append(
                        {
                            "is_ref": False,
                            "wall_epoch": st.wall_epoch(a_idx + li0),
                            "activity_type": "race",
                            "status": "complete",
                            "fs": fs,
                            "i_lo": a_idx + li0,
                            "i_hi": a_idx + li1,
                            "t_origin": ts_c,
                            "elapsed_s": tf_c - ts_c,
                            "nose_corrected_s": t_nf - t_ns,
                            "covered_s_range": (0.0, course_len),
                            "xy_al": xy_al[li0 : li1 + 1],
                            "h_al": h_al[li0 : li1 + 1],
                            "se2": se2,
                            "ct_med": float(np.median(ct_arr[li0 : li1 + 1])),
                        }
                    )
                else:
                    # Trim cleanly at finish gate if crossed
                    li0 = bs
                    li1 = bp
                    s0, s1 = float(s_blk[0]), float(s_blk[-1])
                    if fh:
                        tf_c = fh[0][0]
                        li1 = bs + min(bp - bs, int(np.searchsorted(win_t[bs : bp + 1], tf_c)))
                        s1 = course_len
                        p_status = "partial_start"
                    elif sh:
                        ts_c = sh[0][0]
                        li0 = bs + max(0, int(np.searchsorted(win_t[bs : bp + 1], ts_c)) - 1)
                        s0 = 0.0
                        p_status = "partial_finish"
                    else:
                        p_status = "partial_start" if s0 > 20.0 else "partial_finish"
                    matched_records.append(
                        {
                            "is_ref": False,
                            "wall_epoch": st.wall_epoch(a_idx + li0),
                            "activity_type": "partial",
                            "status": p_status,
                            "fs": fs,
                            "i_lo": a_idx + li0,
                            "i_hi": a_idx + li1,
                            "t_origin": float(t[a_idx + li0]),
                            "elapsed_s": None,
                            "nose_corrected_s": None,
                            "covered_s_range": (s0, s1),
                            "xy_al": xy_al[li0 : li1 + 1],
                            "h_al": h_al[li0 : li1 + 1],
                            "se2": se2,
                            "ct_med": float(np.median(ct_arr[li0 : li1 + 1])),
                        }
                    )
                add_claimed(s_idx, float(t[a_idx + bs]), float(t[a_idx + bp]))

    # Sort all detected runs chronologically and assign clean run_ids (run_01, run_02, ...)
    matched_records.sort(key=lambda r: r["wall_epoch"])

    if not matched_records:
        return _empty_detection(out_dir, index_obj, "No passes matched the detected course.")

    # Finish building every run before replacing any published trajectory.
    # The manifest lists the active files, so older unused files need no deletion.
    with tempfile.TemporaryDirectory(dir=out_dir, prefix=".detect-") as stage_name:
        stage = Path(stage_name)
        runs_out: List[dict] = []
        reference_run_id: Optional[str] = None
        for idx, rec in enumerate(matched_records, 1):
            run_id = f"run_{idx:02d}"
            if rec["is_ref"]:
                reference_run_id = run_id
            entry = _build_run_entry_and_npz(
                run_id=run_id,
                run_number=idx,
                activity_type=rec["activity_type"],
                status=rec["status"],
                fs=rec["fs"],
                i_lo=rec["i_lo"],
                i_hi=rec["i_hi"],
                t_origin=rec["t_origin"],
                elapsed_s=rec["elapsed_s"],
                nose_corrected_s=rec["nose_corrected_s"],
                covered_s_range=rec["covered_s_range"],
                xy_aligned=rec["xy_al"],
                heading_aligned=rec["h_al"],
                se2_align=rec["se2"],
                cross_track_med_m=rec["ct_med"],
                primary_camera=primary_camera,
                traj_dir=stage / "trajectories",
            )
            runs_out.append(entry)

        if reference_run_id is None and runs_out:
            reference_run_id = runs_out[0]["run_id"]
        course_ref["reference_run_id"] = reference_run_id

        manifest = {"runs": runs_out}
        atomic_write_json(stage / "course_reference.json", course_ref)
        manifest["trajectory_files"] = trajectory_files(stage, manifest)
        for source in (stage / "trajectories").glob("*.npz"):
            source.replace(traj_dir / source.name)
        (stage / "course_reference.json").replace(out_dir / "course_reference.json")
        atomic_write_json(out_dir / "telemetry_index.json", index_obj)
        atomic_write_json(out_dir / "runs_manifest.json", manifest)

    if progress_cb:
        n_comp = sum(1 for r in runs_out if r["status"] == "complete")
        n_part = len(runs_out) - n_comp
        progress_cb("telemetry", 1.0, f"Detected {n_comp} complete + {n_part} partial runs ({course_len:.0f} m course)")

    return course_ref, manifest
