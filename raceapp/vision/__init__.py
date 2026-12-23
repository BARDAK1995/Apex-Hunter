"""Automated Tesla Model 3 camera self-calibration, cone/course mapping, and car-body clearance."""
from __future__ import annotations

import inspect
import json
import math
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np

from raceapp.artifacts import file_digest, observation_key, verify_observations, verify_trajectories

from .calibration import (
    BACK_LENS_DEFAULT,
    MODEL3_SPECS,
    FrontGroundModel,
    SideGroundModel,
    _build_local_odometry,
    build_nominal_side_model,
    calibrate_front_camera,
    calibrate_side_cameras,
    estimate_front_foe,
)
from .clearance import compute_run_clearance, compute_world_vs_sidecam_agreement
from .motion import analyse_run, frame_evidence, match_evidence
from .course_map import (
    build_cone_observations_payload,
    fuse_and_map_course,
    recompute_cone_map_from_poses,
    track_run_front_cones,
)
from .detector import (
    extract_cone_thumb,
    extract_foe_pairs,
    load_cached_foe,
    save_cached_foe,
    scan_clip_interval,
)

__all__ = [
    "BACK_LENS_DEFAULT",
    "MODEL3_SPECS",
    "FrontGroundModel",
    "SideGroundModel",
    "extract_cone_thumb",
    "recompute_cone_outputs_from_poses",
    "run_vision_stage",
]


def _emit(progress_cb: Callable[..., Any] | None, pct: float, message: str) -> None:
    if progress_cb is None:
        return
    try:
        params = list(inspect.signature(progress_cb).parameters.values())
        positional = [
            p for p in params if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
        if not has_varargs and len(positional) == 2:
            progress_cb(float(pct), message)
        else:
            progress_cb("vision", float(pct), message)
    except Exception:
        try:
            progress_cb(float(pct), message)
        except Exception:
            pass


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, separators=(",", ":"), allow_nan=False), encoding="utf-8")
    tmp.replace(path)


def _load_back_lens(event_dir: Path) -> dict[str, Any]:
    cfg_path = event_dir / "configs" / "rear-lens.json"
    if cfg_path.is_file():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            if data.get("focal_length_px") and data.get("image_size_px"):
                return data
        except Exception:
            pass
    return dict(BACK_LENS_DEFAULT)


def _load_trajectory(npz_path: Path) -> dict[str, np.ndarray]:
    with np.load(npz_path) as data:
        return {k: data[k].copy() for k in data.files}


def _select_side_cameras(clips: list[dict[str, Any]], fast_mode: bool) -> list[str]:
    if fast_mode:
        return []
    avail: set[str] = set()
    for c in clips:
        avail.update((c.get("files") or {}).keys())
    # The repeater sees the wheel-side base. The pillar resolves the
    # adjacent row before it leaves the repeater's field of view.
    return sorted(avail & {"left_repeater","right_repeater","left_pillar","right_pillar"})


def _write_cone_geojson(path: Path, cone_map: dict[str, Any]) -> None:
    origin = cone_map.get("origin") or {}
    lat0 = float(origin.get("lat", 0.0))
    lon0 = float(origin.get("lon", 0.0))
    deg_e = 111320.0 * math.cos(math.radians(lat0))
    features = []
    for c in cone_map.get("cones", []):
        lon = lon0 + (c["x"] / deg_e if abs(deg_e) > 1e-6 else 0.0)
        lat = lat0 + c["y"] / 111320.0
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [round(lon, 7), round(lat, 7)]},
                "properties": {k: v for k, v in c.items() if k != "evidence"},
            }
        )
    _write_json(path, {"type": "FeatureCollection", "features": features})


def run_vision_stage(
    event_dir: str | Path,
    progress_cb: Callable[..., Any] | None = None,
    fast_mode: bool = False,
) -> dict[str, Any]:
    """Run automated camera self-calibration, multi-run cone mapping, and car-body clearance.

    Reads telemetry artifacts from <event_dir>/processed/raceapp/ and writes:
      - processed/raceapp/cone_map.json
      - processed/raceapp/cone_sites.geojson
      - processed/raceapp/clearances/<run_id>.json
    """
    t0_wall = time.perf_counter()
    ev_dir = Path(event_dir).resolve()
    out_dir = ev_dir / "processed" / "raceapp"
    traj_dir = out_dir / "trajectories"
    clr_dir = out_dir / "clearances"
    cache_dir = out_dir / "vision_cache"

    manifest_path = out_dir / "runs_manifest.json"
    course_ref_path = out_dir / "course_reference.json"
    if not manifest_path.is_file() or not course_ref_path.is_file():
        raise FileNotFoundError(f"Telemetry outputs missing in {out_dir}; run telemetry stage first")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    course_ref = json.loads(course_ref_path.read_text(encoding="utf-8"))
    verify_trajectories(out_dir, manifest)
    if manifest.pop("vision_files", None) is not None:
        _write_json(manifest_path, manifest)
    origin = course_ref.get("origin") or {"lat": 0.0, "lon": 0.0}
    back_lens = _load_back_lens(ev_dir)

    all_runs = manifest.get("runs", [])
    active_runs = [r for r in all_runs if r.get("activity_type") in ("race", "partial")]

    _emit(progress_cb, 0.05, f"Loaded {len(active_runs)} active runs for vision mapping")

    if not active_runs:
        empty_map = {
            "origin": origin,
            "calibration": {
                "front": FrontGroundModel().to_dict(),
                "left_repeater": build_nominal_side_model("left_repeater").to_dict(),
                "right_repeater": build_nominal_side_model("right_repeater").to_dict(),
                "back": back_lens,
                "qa": {"status": "no_active_runs", "cones_total": 0, "elapsed_s": round(time.perf_counter() - t0_wall, 2)},
            },
            "cones": [],
            "corridor": {
                "s_m": course_ref.get("s_m", []),
                "d_left_m": [None] * len(course_ref.get("s_m", [])),
                "d_right_m": [None] * len(course_ref.get("s_m", [])),
                "left_xy": [],
                "right_xy": [],
            },
            "detected_gates": {"start": None, "finish": None},
        }
        _write_json(out_dir / "cone_map.json", empty_map)
        _emit(progress_cb, 1.0, "Vision stage complete (no active race runs)")
        return empty_map

    # Load trajectories + build continuous local odometry for every active run
    trajectories: dict[str, dict[str, np.ndarray]] = {}
    odometries: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
    clip_by_key = {}
    run_covered_s: dict[str, tuple[float, float]] = {}

    for r in active_runs:
        rid = r["run_id"]
        npz = traj_dir / f"{rid}.npz"
        if not npz.is_file():
            continue
        tr = _load_trajectory(npz)
        if len(tr["t_s"]) < 5:
            continue
        trajectories[rid] = tr
        for clip in r["clips"]:
            clip_by_key[rid,clip["clip_idx"]] = clip
        cov = r.get("covered_s_range")
        if cov and len(cov) == 2:
            run_covered_s[rid] = (float(cov[0]), float(cov[1]))
        else:
            ref_s = course_ref.get("s_m") or [0.0, 1.0]
            run_covered_s[rid] = (float(ref_s[0]), float(ref_s[-1]))

    active_runs = [r for r in active_runs if r["run_id"] in trajectories]

    # Step 1: Queue all (run, clip, camera) scan jobs in parallel
    # An inspected front keyframe is tied to the full detector cadence.
    reviewed = (ev_dir / "configs" / "landmark_sightings.json").is_file()
    stride_front = 5 if fast_mode and not reviewed else 4
    stride_side = 2
    scan_tasks: list[tuple[str, int, str, str, float, float, float, int]] = []
    # Tuple: (run_id, clip_idx, camera, relpath, t_start_cam, t_end_cam, cam_offset_s, stride)

    for r in active_runs:
        rid = r["run_id"]
        clips = r.get("clips") or []
        side_cams = _select_side_cameras(clips, fast_mode=fast_mode)
        for c_info in clips:
            cidx = int(c_info["clip_idx"])
            files = c_info.get("files") or {}
            offsets = c_info.get("cam_offsets_s") or {}
            pts0 = float(c_info["clip_pts_start"])
            pts1 = float(c_info["clip_pts_end"])
            if pts1 <= pts0 + 0.05:
                continue

            # Front camera
            front_rel = files.get("front")
            if front_rel is None and r.get("primary_camera") == "front":
                front_rel = c_info.get("relpath")
            if front_rel:
                off = float(offsets.get("front", 0.0))
                scan_tasks.append((rid, cidx, "front", front_rel, max(0.0, pts0 + off), max(0.0, pts1 + off), off, stride_front))

            # Side cameras
            for scam in side_cams:
                srel = files.get(scam)
                if srel:
                    off = float(offsets.get(scam, 0.0))
                    scan_tasks.append((rid, cidx, scam, srel, max(0.0, pts0 + off), max(0.0, pts1 + off), off, stride_side))

    # Collect straight-driving FOE candidates before launching the pool so cold FOE runs in parallel
    # with clip scanning, while warm/incremental runs hit vision_cache/foe_*.json in <1 ms (zero FFmpeg!).
    foe_candidates: list[tuple[str, list[float]]] = []
    for r in active_runs[:3]:
        rid = r["run_id"]
        tr = trajectories[rid]
        dt_arr = np.maximum(1e-3, np.gradient(tr["t_s"]))
        yaw_rate = np.abs(np.gradient(tr["heading_rad"]) / dt_arr)
        straight_mask = (
            (tr["speed_mps"] > 8.0)
            & (np.abs(tr["steer_deg"]) < 5.0)
            & (np.abs(tr["lat_g"]) < 0.10)
            & (yaw_rate < 0.045)
        )
        if straight_mask.sum() < 12:
            continue
        for c_info in r.get("clips") or []:
            cidx = int(c_info["clip_idx"])
            files = c_info.get("files") or {}
            front_rel = files.get("front") or (c_info.get("relpath") if r.get("primary_camera") == "front" else None)
            if not front_rel:
                continue
            off = float((c_info.get("cam_offsets_s") or {}).get("front", 0.0))
            sub_mask = straight_mask & (tr["clip_idx"] == cidx)
            if sub_mask.sum() < 8:
                continue
            pts_cands = [float(p) + off for p in tr["clip_pts_s"][sub_mask]]
            foe_candidates.append((front_rel, pts_cands))

    # Fast cache check for FOE prior (zero FFmpeg on warm & Heat 2+ incremental runs!)
    foe_prior: tuple[float, float, int] | None = None
    foe_needs_compute = False
    for front_rel, _pts_cands in foe_candidates:
        hit, val = load_cached_foe(ev_dir, front_rel, cache_dir)
        if hit:
            if val is not None:
                foe_prior = val
                break
        else:
            foe_needs_compute = True
            break

    def _compute_foe_prior() -> tuple[float, float, int] | None:
        for front_rel, pts_cands in foe_candidates:
            hit, val = load_cached_foe(ev_dir, front_rel, cache_dir)
            if hit:
                if val is not None:
                    return val
                continue
            pairs = extract_foe_pairs(ev_dir / front_rel, pts_cands, max_pairs=8)
            est = estimate_front_foe(pairs)
            save_cached_foe(ev_dir, front_rel, cache_dir, est)
            if est is not None:
                return est
        return None

    # Deduplicate identical clip/interval scans in case two runs share a clip slice (rare, safe)
    _emit(progress_cb, 0.12, f"Scanning {len(scan_tasks)} camera clip slices across {len(active_runs)} runs")
    cpu_cnt = os.cpu_count() or 8
    max_workers = min(12, max(2, cpu_cnt // 2))
    # Adaptive FFmpeg decode threads: 2 on 8-12 core laptops, up to 4 for 2.9K front clips on high-core desktops
    ff_threads_front = min(4, max(2, cpu_cnt // max(1, min(max_workers, max(1, len(scan_tasks))))))
    ff_threads_side = 2

    def _run_scan(task: tuple[str, int, str, str, float, float, float, int]) -> tuple[tuple[str, int, str, str, float], list[dict[str, Any]]]:
        rid, cidx, cam, relpath, ts0, ts1, off, stride = task
        nt = ff_threads_front if cam == "front" else ff_threads_side
        frames = scan_clip_interval(
            ev_dir, relpath, cam, ts0, ts1, stride=stride, cache_dir=cache_dir, threads=nt
        )
        return (rid, cidx, cam, relpath, off), frames

    scanned_results: list[tuple[tuple[str, int, str, str, float], list[dict[str, Any]]]] = []
    # Pin OpenCV internal thread pool to 1 inside multi-threaded decode+detect to prevent thread oversubscription
    prev_cv_threads = cv2.getNumThreads()
    try:
        cv2.setNumThreads(1)
        if scan_tasks or foe_needs_compute:
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                foe_future = pool.submit(_compute_foe_prior) if foe_needs_compute else None
                if scan_tasks:
                    done_cnt = 0
                    for res in pool.map(_run_scan, scan_tasks):
                        scanned_results.append(res)
                        done_cnt += 1
                        if done_cnt % max(1, len(scan_tasks) // 6) == 0:
                            _emit(
                                progress_cb,
                                0.12 + 0.45 * (done_cnt / len(scan_tasks)),
                                f"Scanned {done_cnt}/{len(scan_tasks)} camera slices",
                            )
                if foe_future is not None:
                    _emit(progress_cb, 0.60, "Finalizing straight-motion optical horizon (FOE)")
                    foe_prior = foe_future.result()
    finally:
        cv2.setNumThreads(prev_cv_threads)

    # Associate cones in the car frame. Travel and body yaw diverge during a slide.
    motion_qa = {}
    def motion_job(run):
        rid = run["run_id"]
        return rid, analyse_run(ev_dir, cache_dir, run, trajectories[rid], back_lens)

    try:
        cv2.setNumThreads(1)
        with ThreadPoolExecutor(max_workers=min(8,max_workers)) as pool:
            for i,(rid,qa) in enumerate(pool.map(motion_job,active_runs),1):
                motion_qa[rid] = qa
                odometries[rid] = _build_local_odometry(trajectories[rid])
                _emit(progress_cb,.60+.065*i/len(active_runs),f"Measuring body motion · {i}/{len(active_runs)}")
    finally:
        cv2.setNumThreads(prev_cv_threads)

    # Step 3: Synchronize detections by exposure counter and native media PTS
    from raceapp.telemetry.exposures import camera_clock
    front_samples_by_run: dict[str, list[dict[str, Any]]] = {r["run_id"]: [] for r in active_runs}
    side_dets_by_cam_run: dict[str, dict[str, list[dict[str, Any]]]] = {}

    for (rid, cidx, cam, relpath, off), frames in scanned_results:
        if not frames or rid not in trajectories:
            continue
        tr = trajectories[rid]
        clip = clip_by_key[rid,cidx]
        clock = camera_clock(ev_dir,clip,cam,tr)
        valid_frs = []
        for fr in frames:
            if fr["boxes"]:
                pts_c = float(fr["pts_s"])
                t_run = float(clock.to_run(pts_c))
                if clip["start_run_t"]-.001<=t_run<=clip["end_run_t"]+.001:
                    valid_frs.append((fr,pts_c,t_run))
        if not valid_frs:
            continue
        t_full = tr["t_s"]
        n_full = len(t_full)
        t_run_arr = np.array([v[2] for v in valid_frs])

        if cam == "front":
            odom_arr, _fwd_arr, seg_arr = odometries[rid]
            k_arr = np.searchsorted(t_full, t_run_arr)
            k_arr = np.minimum(k_arr, n_full - 1)
            prev_k = np.maximum(0, k_arr - 1)
            use_prev = (k_arr > 0) & (np.abs(t_full[prev_k] - t_run_arr) < np.abs(t_full[k_arr] - t_run_arr))
            k_arr = np.where(use_prev, prev_k, k_arr)

            spd_arr = np.interp(t_run_arr, t_full, tr["speed_mps"])
            h_full = np.unwrap(tr["heading_rad"])
            h_arr = np.interp(t_run_arr, t_full, h_full)
            we_arr = np.interp(t_run_arr, t_full, tr["east_m"])
            wn_arr = np.interp(t_run_arr, t_full, tr["north_m"])
            ox_arr = np.interp(t_run_arr, t_full, odom_arr[:, 0])
            oy_arr = np.interp(t_run_arr, t_full, odom_arr[:, 1])
            lg_arr = np.interp(t_run_arr, t_full, tr["lat_g"])
            ag_arr = np.interp(t_run_arr, t_full, tr["lon_g"])
            sin_h_arr = np.sin(h_arr)
            cos_h_arr = np.cos(h_arr)

            bucket_f = front_samples_by_run[rid]
            for idx_v, (fr,pts_c,t_run) in enumerate(valid_frs):
                spd = float(spd_arr[idx_v])
                if spd < 1.5 and t_run > 2.0:
                    continue
                k = int(k_arr[idx_v])
                h_rad = float(h_arr[idx_v])
                sh = float(sin_h_arr[idx_v])
                ch = float(cos_h_arr[idx_v])
                bucket_f.append(
                    {
                        "t_s": t_run,
                        "sample_idx": k,
                        "sample_t_s": float(t_full[k]),
                        "dt_to_sample": float(t_full[k] - t_run),
                        "dpsi_to_sample": float(h_full[k] - h_rad),
                        "pts_s": pts_c,
                        "relpath": relpath,
                        "seg_id": int(seg_arr[k]),
                        "heading_rad": h_rad,
                        "fwd": np.array([sh, ch], dtype=float),
                        "right": np.array([ch, -sh], dtype=float),
                        "odom": np.array([float(ox_arr[idx_v]), float(oy_arr[idx_v])], dtype=float),
                        "world": np.array([float(we_arr[idx_v]), float(wn_arr[idx_v])], dtype=float),
                        "lat_g": float(lg_arr[idx_v]),
                        "lon_g": float(ag_arr[idx_v]),
                        "roll_rad": float(tr["roll_rad"][k]),
                        "pitch_rad": float(tr["pitch_rad"][k]),
                        "speed_mps": spd,
                        "boxes": fr["boxes"],
                    }
                )
        else:
            cam_bucket = side_dets_by_cam_run.setdefault(cam, {}).setdefault(rid, [])
            for idx_v, (fr,pts_c,t_run) in enumerate(valid_frs):
                for b in fr["boxes"]:
                    cam_bucket.append(
                        {
                            "is_pointer": bool(b.get("is_pointer")),
                            "t_s": t_run,
                            "pts_s": pts_c,
                            "relpath": relpath,
                            "un": b["un"],
                            "vn": b["vn"],
                            "wn": b["wn"],
                            "hn": b["hn"],
                            "bbox_norm": b["bbox_norm"],
                            "orange_score": b["orange_score"],
                        }
                    )

    for rid in front_samples_by_run:
        front_samples_by_run[rid].sort(key=lambda s: s["t_s"])

    # Step 4: Self-calibrate front ground-plane + dynamic pitch/roll
    _emit(progress_cb, 0.68, "Self-calibrating front camera ground projection and dynamic pitch/roll")
    front_model, front_qa = calibrate_front_camera(front_samples_by_run, foe_prior=foe_prior)

    # Step 5: Track front cones per run
    _emit(progress_cb, 0.74, "Tracking stationary cones across runs")
    front_tracks_by_run: dict[str, list[dict[str, Any]]] = {}
    for rid, samples in front_samples_by_run.items():
        front_tracks_by_run[rid] = track_run_front_cones(rid, samples, front_model)

    # Stationarity is tested without the front map or its initial GPS alignment.
    _emit(progress_cb, 0.80, "Calibrating side cameras against stationary cone passages")
    side_models = calibrate_side_cameras(side_dets_by_cam_run, trajectories)

    # Establish IDs from triangulated front tracks. The calibrated side
    # passages verify them and supply separate measurements during the fit.
    # Build calibration payload conforming strictly to schema
    calib_payload: dict[str, Any] = {
        "motion": motion_qa,
        "front": front_model.to_dict(),
        "left_repeater": (
            side_models["left_repeater"].to_dict()
            if "left_repeater" in side_models
            else build_nominal_side_model("left_repeater").to_dict()
        ),
        "right_repeater": (
            side_models["right_repeater"].to_dict()
            if "right_repeater" in side_models
            else build_nominal_side_model("right_repeater").to_dict()
        ),
        "back": back_lens,
        "qa": front_qa,
    }
    for extra_cam in ("left_pillar", "right_pillar"):
        if extra_cam in side_models:
            calib_payload[extra_cam] = side_models[extra_cam].to_dict()

    # Step 7: Multi-run cone fusion, SLAM-lite alignment, semantic roles & driveable corridor
    _emit(progress_cb, 0.86, "Fusing multi-run cone map and driveable corridor")
    from .beams import beam_readings
    from .landmarks import reviewed_bases
    beams = beam_readings(ev_dir,course_ref,active_runs,trajectories)
    cone_map, registered, cone_votes_by_id = fuse_and_map_course(
        beams=beams,
        review=reviewed_bases(ev_dir, active_runs, trajectories, back_lens),
        side_models=side_models,
        side_detections=side_dets_by_cam_run,
        origin=origin,
        course_ref=course_ref,
        run_tracks=front_tracks_by_run,
        run_covered_s=run_covered_s,
        calibration_payload=calib_payload,
        trajectories=trajectories,
    )

    # Step 8: Dual-layer Model 3 car-body clearance per run
    _emit(progress_cb, 0.92, "Computing Model 3 car-body clearances and tightest passes")
    clr_dir.mkdir(parents=True, exist_ok=True)
    clearance_summary: dict[str, Any] = {}
    clearances_raw_by_run: dict[str, dict[str, Any]] = {}

    for r in active_runs:
        rid = r["run_id"]
        side_for_run = {
            cam: by_run[rid]
            for cam, by_run in side_dets_by_cam_run.items()
            if rid in by_run and by_run[rid]
        }
        clr = compute_run_clearance(
            run_id=rid,
            traj=registered[rid],
            course_ref=course_ref,
            cones=cone_map["cones"],
            side_models=side_models,
            side_detections_for_run=side_for_run,
            covered_s_range=run_covered_s.get(rid),
        )
        clearances_raw_by_run[rid] = clr

    # Step 9: Emit body-frame cone observations for Visual-Inertial Cone-SLAM bundle adjustment
    cone_obs = build_cone_observations_payload(
        cone_map=cone_map,
        cone_votes_by_id=cone_votes_by_id,
        trajectories=trajectories,
        side_models=side_models,
        side_dets_by_cam_run=side_dets_by_cam_run,
    )
    from .slalom import refine
    _emit(progress_cb, .95, "Checking slaloms against full-resolution front views")
    calib_payload["qa"]["slaloms"] = refine(
        ev_dir,cache_dir,stride_front,front_samples_by_run,front_model,registered,cone_map["cones"],cone_obs)
    from .postpass import review
    _emit(progress_cb, .97, "Checking close passes in the rear camera")
    calib_payload["qa"]["rear_review"] = review(
        ev_dir, active_runs, registered, cone_map["cones"], clearances_raw_by_run, cone_obs, back_lens)
    for rid, clr in clearances_raw_by_run.items():
        cone_obs["side_evidence"][rid] = clr["side_cam_verified"]
        _write_json(clr_dir / f"{rid}.json", clr)
        valid_mins = [v for v in clr["clearance_min_m"] if v is not None]
        clearance_summary[rid] = {
            "min_clearance_m": round(min(valid_mins), 3) if valid_mins else None,
            "tightest_passes": len(clr["tightest_passes"]),
            "side_cam_verified": len(clr["side_cam_verified"]),
        }
    cone_obs["sources"] = {run["run_id"]:frame_evidence(trajectories[run["run_id"]],run)
                           for run in active_runs}
    cone_obs["input_key"] = observation_key(out_dir, manifest)
    _write_json(out_dir / "cone_observations.json", cone_obs)
    cone_map["observations_sha256"] = file_digest(out_dir / "cone_observations.json")

    w_vs_s = compute_world_vs_sidecam_agreement(clearances_raw_by_run)
    obs_total = sum(len(v) for v in cone_obs["runs"].values())
    obs_side = sum(1 for v in cone_obs["runs"].values() for o in v if o["is_side_cam"])

    elapsed = round(time.perf_counter() - t0_wall, 2)
    cone_map["calibration"]["qa"]["elapsed_s"] = elapsed
    cone_map["calibration"]["qa"]["fast_mode"] = bool(fast_mode)
    cone_map["calibration"]["qa"]["clearance_summary"] = clearance_summary
    cone_map["calibration"]["qa"]["world_vs_sidecam"] = w_vs_s
    cone_map["calibration"]["qa"]["cone_observations_total"] = obs_total
    cone_map["calibration"]["qa"]["cone_observations_side_cam"] = obs_side

    _write_json(out_dir / "cone_map.json", cone_map)
    _write_cone_geojson(out_dir / "cone_sites.geojson", cone_map)

    _emit(
        progress_cb,
        1.0,
        f"Mapped {len(cone_map['cones'])} cones ({obs_total} obs) across {len(active_runs)} runs in {elapsed:.1f}s",
    )
    return cone_map


def recompute_cone_outputs_from_poses(
    event_dir: str | Path,
    refined_cones: dict[str, Any] | list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Fast (<1s, zero video decode) post-Cone-SLAM recomputation of cone_map, corridor, and clearances.

    Loads newly Cone-SLAM-locked trajectories/*.npz and course_reference.json, applies refined_cones
    (or re-triangulates from cone_observations.json), runs gate/role classification
    + corridor envelope + per-run OBB clearances & side-cam cross-check, and writes atomic outputs.
    """
    t0 = time.perf_counter()
    ev_dir = Path(event_dir).resolve()
    out_dir = ev_dir / "processed" / "raceapp"
    traj_dir = out_dir / "trajectories"
    clr_dir = out_dir / "clearances"

    cone_map_path = out_dir / "cone_map.json"
    manifest_path = out_dir / "runs_manifest.json"
    course_ref_path = out_dir / "course_reference.json"
    if not (cone_map_path.is_file() and manifest_path.is_file() and course_ref_path.is_file()):
        raise FileNotFoundError(f"Required raceapp artifacts missing in {out_dir}")

    old_cone_map = json.loads(cone_map_path.read_text(encoding="utf-8"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    course_ref = json.loads(course_ref_path.read_text(encoding="utf-8"))

    obs_path = out_dir / "cone_observations.json"
    cone_obs = json.loads(obs_path.read_text(encoding="utf-8"))
    verify_observations(out_dir, manifest, cone_obs)
    verify_trajectories(out_dir, manifest)

    active_runs = [r for r in manifest.get("runs", []) if r.get("activity_type") in ("race", "partial")]
    trajectories: dict[str, dict[str, np.ndarray]] = {}
    run_covered_s: dict[str, tuple[float, float]] = {}
    ref_s = course_ref.get("s_m") or [0.0, 1.0]

    for r in active_runs:
        rid = r["run_id"]
        npz = traj_dir / f"{rid}.npz"
        if not npz.is_file():
            continue
        tr = _load_trajectory(npz)
        if len(tr["t_s"]) < 5:
            continue
        match_evidence(cone_obs, r, tr)
        tr["heading_rad"] = tr["heading_rad"]-tr.get("sideslip_rad",0.)
        trajectories[rid] = tr
        cov = r.get("covered_s_range")
        run_covered_s[rid] = (float(cov[0]), float(cov[1])) if (cov and len(cov) == 2) else (float(ref_s[0]), float(ref_s[-1]))

    updated_map = recompute_cone_map_from_poses(
        cone_map=old_cone_map,
        cone_observations=cone_obs,
        course_ref=course_ref,
        trajectories=trajectories,
        refined_cones=refined_cones,
    )

    # Recompute per-run clearances directly in the unified world frame.
    clr_dir.mkdir(parents=True, exist_ok=True)
    side_ev_map = cone_obs.get("side_evidence") or {}
    clearance_summary: dict[str, Any] = {}
    clearances_by_run: dict[str, dict[str, Any]] = {}

    for r in active_runs:
        rid = r["run_id"]
        if rid not in trajectories:
            continue
        pre_sv = side_ev_map.get(rid)
        clr = compute_run_clearance(
            run_id=rid,
            traj=trajectories[rid],
            course_ref=course_ref,
            cones=updated_map["cones"],
            covered_s_range=run_covered_s.get(rid),
            precomputed_side_verified=pre_sv or [],
        )
        clearances_by_run[rid] = clr
        _write_json(clr_dir / f"{rid}.json", clr)
        valid_mins = [v for v in clr["clearance_min_m"] if v is not None]
        clearance_summary[rid] = {
            "min_clearance_m": round(min(valid_mins), 3) if valid_mins else None,
            "tightest_passes": len(clr["tightest_passes"]),
            "side_cam_verified": len(clr["side_cam_verified"]),
        }

    w_vs_s = compute_world_vs_sidecam_agreement(clearances_by_run)
    qa = updated_map["calibration"].setdefault("qa", {})
    qa["clearance_summary"] = clearance_summary
    qa["world_vs_sidecam"] = w_vs_s
    qa["recompute_elapsed_s"] = round(time.perf_counter() - t0, 3)

    updated_map["observations_sha256"] = old_cone_map["observations_sha256"]
    _write_json(cone_map_path, updated_map)
    _write_cone_geojson(out_dir / "cone_sites.geojson", updated_map)
    return updated_map
