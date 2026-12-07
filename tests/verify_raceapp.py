"""Comprehensive ground-truth verification & benchmark suite for Apex Hunter (`raceapp`).

Stages:
  telemetry - Pure-Python SEI parity vs ffprobe, synthetic Tesla TTV encrypted detection,
              no-activity FP check, Salem TestnTune 12/12 complete runs,
              BacktoSchool Run 1 & 2, CrazyTaxiway 11/11 SavedClips dedup, and cross-camera sync.
  vision    - Cone recall, multi-run scatter, corridor envelope, car-to-cone clearance,
              cone thumbnail extraction, BacktoSchool 2-run & Heat-1 single-run tests.
  slam      - Joint visual-inertial Cone-SLAM BA quality, world-vs-sidecam agreement,
              2-pass idempotency, and race-day workflow.
  analytics - Signal conditioning, exact 0.8s sustained lateral G cross-check,
              auto-segmentation, EV regen & trail-braking, G-G friction circle,
              theoretical optimal, coaching determinism, Heat Playbook & Session Health.
  server    - ThreadingHTTPServer API, RFC 7233 HTTP 206 byte-range video streaming,
              path-traversal confinement, upload/SSE process/meta/gate/export roundtrip.
  browser   - Headless Chrome/Edge CDP verification: zero JS/console/HTTP errors,
              non-blank Canvas 2D renders (map/telemetry/G-G/Session Health), and HTTP 206 <video>.
  video     - 1-click MP4 video export E2E (three_views, compare_ab) + 2.9K Master checks.
  all       - Run all stages in order and emit a structured benchmark report.

Usage:
  python -B tests/verify_raceapp.py --stage telemetry
  python -B tests/verify_raceapp.py --stage all
"""
from __future__ import annotations

import argparse
import dataclasses
import http.client
import io
import json
import math
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path
from statistics import median
from typing import Any, Callable

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
TESTNTUNE_DIR = REPO_ROOT / "Salem TestnTune"
BACKTOSCHOOL_DIR = REPO_ROOT / "BacktoSchool"
CRAZYTAXIWAY_DIR = REPO_ROOT / "CrazyTaxiway"
PYTHON_EXE = sys.executable

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


# ---------------------------------------------------------------------------
# Ground-truth fixtures (Salem TestnTune)
# ---------------------------------------------------------------------------

# Run whose clips (15-16-44 and 15-17-45) the cross-camera sync check and the Heat-1 tests use
TESTNTUNE_SYNC_RUN = "run_10"


@dataclasses.dataclass
class CheckResult:
    stage: str
    name: str
    passed: bool
    duration_s: float
    summary: str
    metrics: dict[str, Any] = dataclasses.field(default_factory=dict)
    error: str | None = None
    skipped: bool = False


class SuiteRunner:
    def __init__(self) -> None:
        self.results: list[CheckResult] = []

    def skip(self, stage: str, name: str, reason: str) -> CheckResult:
        res = CheckResult(stage=stage, name=name, passed=True, duration_s=0.0, summary=f"SKIP: {reason}", skipped=True)
        self.results.append(res)
        print(f"[SKIP] ({res.stage:9s}) {res.name} [0.00s] -- {reason}", flush=True)
        return res

    def check(self, stage: str, name: str, fn: Callable[[], dict[str, Any] | str | None]) -> CheckResult:
        t0 = time.perf_counter()
        try:
            out = fn()
            dt = time.perf_counter() - t0
            if isinstance(out, dict):
                summary = str(out.pop("_summary", "OK"))
                metrics = out
            elif isinstance(out, str):
                summary, metrics = out, {}
            else:
                summary, metrics = "OK", {}
            res = CheckResult(stage=stage, name=name, passed=True, duration_s=dt, summary=summary, metrics=metrics)
        except Exception as exc:
            dt = time.perf_counter() - t0
            res = CheckResult(
                stage=stage,
                name=name,
                passed=False,
                duration_s=dt,
                summary=f"FAIL: {type(exc).__name__}: {exc}",
                error=f"{type(exc).__name__}: {exc}",
            )
        self.results.append(res)
        status = "PASS" if res.passed else "FAIL"
        print(f"[{status}] ({res.stage:9s}) {res.name} [{res.duration_s:.2f}s] -- {res.summary}", flush=True)
        return res


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _load_json_strict(path: Path) -> Any:
    def _reject_const(val: str) -> Any:
        raise ValueError(f"Non-standard JSON constant {val!r} in {path}")
    return json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_const)


def _hhmmss_to_s(s: str) -> float:
    parts = [float(p) for p in s.strip().split(":")]
    return parts[0] * 3600 + parts[1] * 60 + parts[2]


def _link_or_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _rolling_sustained_g(t: np.ndarray, val: np.ndarray, is_gap_after: np.ndarray, window_s: float = 0.8) -> float:
    """Exact piecewise-linear rolling average peak over continuous positive intervals."""
    if len(t) < 2:
        return 0.0
    # Split into continuous positive segments (break on gap > 0.15s or is_gap_after or val <= 0)
    best = 0.0
    n = len(t)
    seg_start = 0
    for i in range(n):
        end_seg = (i == n - 1) or (val[i] <= 0) or (
            i < n - 1 and ((t[i + 1] - t[i]) >= 0.15 or int(is_gap_after[i]) != 0)
        )
        if end_seg:
            hi = i if val[i] <= 0 else i + 1
            if hi - seg_start >= 2:
                ts = t[seg_start:hi]
                vs = np.maximum(val[seg_start:hi], 0.0)
                if ts[-1] - ts[0] >= window_s:
                    grid = np.arange(ts[0], ts[-1] + 1e-9, 0.005)
                    vg = np.interp(grid, ts, vs)
                    k = int(round(window_s / 0.005))
                    if len(vg) > k:
                        cs = np.r_[0.0, np.cumsum(vg)]
                        means = (cs[k:] - cs[:-k]) / k
                        best = max(best, float(np.max(means)))
            seg_start = i + 1
    return best


def _find_ffprobe() -> str | None:
    fp_exe = shutil.which("ffprobe")
    if fp_exe:
        return fp_exe
    for cand in (
        Path(r"C:\Program Files\ffmpeg\bin\ffprobe.exe"),
        Path("/opt/homebrew/bin/ffprobe"),
        Path("/usr/local/bin/ffprobe"),
    ):
        if cand.is_file():
            return str(cand)
    return None


def _has_raw_mp4s(event_dir: Path) -> bool:
    raw = event_dir / "raw"
    return raw.is_dir() and any(raw.rglob("*.mp4"))


# ---------------------------------------------------------------------------
# Stage 1: Telemetry, Sensor Fusion, Cross-Camera Sync & Run Detection
# ---------------------------------------------------------------------------

def _ensure_telemetry(event_dir: Path, force_run: bool) -> float | None:
    out_dir = event_dir / "processed" / "raceapp"
    needed = [
        out_dir / "telemetry_index.json",
        out_dir / "course_reference.json",
        out_dir / "runs_manifest.json",
    ]
    if force_run or not all(p.exists() for p in needed):
        from raceapp.telemetry import run_telemetry_stage
        t0 = time.perf_counter()
        run_telemetry_stage(event_dir)
        return time.perf_counter() - t0
    return None


def _extract_sei_pure(clip_path: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Call raceapp.telemetry.mp4_sei extractor flexibly and return (pts, seq, speed, steer)."""
    from raceapp.telemetry import mp4_sei
    for fn_name in ("extract_mp4_sei", "extract_clip_telemetry", "read_clip_sei", "extract_sei", "parse_mp4_sei", "index_clip"):
        fn = getattr(mp4_sei, fn_name, None)
        if callable(fn):
            res = fn(clip_path)
            if isinstance(res, tuple):
                res = res[0]
            if isinstance(res, dict) and isinstance(res.get("arrays"), dict):
                res = res["arrays"]
            if isinstance(res, dict):
                pts = np.asarray(res.get("t_s", res.get("pts_s", res.get("pts", res.get("t", [])))), dtype=float)
                seq = np.asarray(res.get("seq", res.get("frame_seq_no", [])), dtype=np.int64)
                spd = np.asarray(res.get("speed_mps", res.get("vehicle_speed_mps", [])), dtype=float)
                st = np.asarray(res.get("steer_deg", res.get("steering_wheel_angle", [])), dtype=float)
                if len(pts):
                    return pts, seq, spd, st
            elif isinstance(res, list) and res and isinstance(res[0], dict):
                pts = np.asarray([r.get("t_s", r.get("pts_s", r.get("t", 0.0))) for r in res], dtype=float)
                seq = np.asarray([r.get("seq", r.get("frame_seq_no", -1)) for r in res], dtype=np.int64)
                spd = np.asarray([r.get("speed_mps", r.get("vehicle_speed_mps", 0.0)) for r in res], dtype=float)
                st = np.asarray([r.get("steer_deg", r.get("steering_wheel_angle", 0.0)) for r in res], dtype=float)
                return pts, seq, spd, st
    raise AttributeError(f"Could not find compatible extractor function in raceapp.telemetry.mp4_sei: {dir(mp4_sei)}")


def run_telemetry_stage_checks(suite: SuiteRunner, force_run: bool = False) -> None:
    def check_sei_parity() -> dict[str, Any]:
        fp = _find_ffprobe()
        test_clips = [
            TESTNTUNE_DIR / "raw/by_date/2026-11-15/front/2026-11-15_15-17-45-front.mp4",
            BACKTOSCHOOL_DIR / "raw/run1/part1/2026-09-13_15-42-04-front.mp4",
        ]
        max_pts_err = 0.0
        total_frames = 0
        for clip in test_clips:
            pts_new, seq_new, spd_new, st_new = _extract_sei_pure(clip)
            assert len(pts_new) >= 1000, f"{clip.name}: too few SEI frames ({len(pts_new)})"
            assert np.all(np.diff(pts_new) > 0), f"{clip.name}: PTS not strictly increasing"
            assert np.all(np.diff(seq_new) > 0), f"{clip.name}: frame_seq_no not strictly increasing"
            assert np.all(np.isfinite(spd_new)) and np.all((spd_new >= -0.5) & (spd_new < 65.0)), f"{clip.name}: invalid speed"
            assert np.all(np.isfinite(st_new)) and np.all(np.abs(st_new) < 900.0), f"{clip.name}: invalid steering"
            if fp:
                raw_pts = subprocess.check_output(
                    [fp, "-v", "error", "-select_streams", "v:0",
                     "-show_entries", "packet=pts_time", "-of", "csv=p=0", str(clip)],
                    text=True,
                    timeout=30,
                )
                pts_ffp = np.asarray(
                    sorted(float(x.strip().rstrip(",")) for x in raw_pts.splitlines() if x.strip()),
                    dtype=float,
                )
                assert len(pts_new) == len(pts_ffp), f"{clip.name}: SEI count {len(pts_new)} != ffprobe {len(pts_ffp)}"
                pts_err = float(np.max(np.abs(pts_new - pts_ffp)))
                assert pts_err < 1e-4, f"{clip.name}: max PTS err {pts_err:.6f}s >= 0.1ms"
                max_pts_err = max(max_pts_err, pts_err)
            total_frames += len(pts_new)
        ffp_note = f"max PTS err={max_pts_err*1e6:.1f}us vs ffprobe" if fp else "monotonic/range verified (ffprobe not on PATH)"
        return {
            "_summary": f"{len(test_clips)} clips ({total_frames} frames) {ffp_note}",
            "total_frames": total_frames,
            "max_pts_err_us": max_pts_err * 1e6,
        }

    def check_ttv_encrypted() -> dict[str, Any]:
        from raceapp.telemetry import mp4_sei, run_telemetry_stage
        with tempfile.TemporaryDirectory(prefix="raceapp_ttv_") as td:
            ev = Path(td) / "ttv_test_event"
            raw_dir = ev / "raw"
            raw_dir.mkdir(parents=True, exist_ok=True)
            # Synthesize 3 realistic Tesla encrypted clip headers (0x00 00 00 00 02 without ftyp)
            fake_names = (
                "2026-11-15_11-06-29-front.mp4",
                "2026-11-15_11-06-29-back.mp4",
                "2026-11-15_11-06-29-left_repeater.mp4",
            )
            for idx_f, fname in enumerate(fake_names):
                payload = b"\x00\x00\x00\x00\x02" + bytes([(idx_f * 37 + k) % 256 for k in range(4091)])
                fp = raw_dir / fname
                fp.write_bytes(payload)
                raised = False
                try:
                    mp4_sei.extract_mp4_sei(fp)
                except mp4_sei.EncryptedTTVError:
                    raised = True
                assert raised, f"{fname}: extract_mp4_sei did not raise EncryptedTTVError"

            run_telemetry_stage(ev)
            idx = _load_json_strict(ev / "processed/raceapp/telemetry_index.json")
            issues = idx.get("issues", [])
            ttv_issues = [i for i in issues if i.get("code") == "encrypted_ttv"]
            assert len(ttv_issues) == len(fake_names), (
                f"Expected {len(fake_names)} encrypted_ttv issues, got {len(ttv_issues)}: {issues}"
            )
            mf = _load_json_strict(ev / "processed/raceapp/runs_manifest.json")
            assert len(mf.get("runs", [])) == 0, f"Encrypted clips produced runs: {mf['runs']}"
            return {"_summary": f"{len(ttv_issues)}/{len(fake_names)} synthetic Tesla TTV clips cleanly flagged, 0 crash, 0 bogus runs"}

    def check_no_activity_fp() -> dict[str, Any]:
        from raceapp.telemetry import run_telemetry_stage
        no_act = sorted((TESTNTUNE_DIR / "excluded/no_activity").glob("*-front.mp4"))[:10]
        assert no_act, "No excluded/no_activity clips found"
        with tempfile.TemporaryDirectory(prefix="raceapp_noact_") as td:
            ev = Path(td) / "no_activity_test"
            for f in no_act:
                _link_or_copy(f, ev / "raw" / f.name)
            run_telemetry_stage(ev)
            mf = _load_json_strict(ev / "processed/raceapp/runs_manifest.json")
            races = [r for r in mf.get("runs", []) if r.get("activity_type") == "race"]
            assert len(races) == 0, f"False positive race(s) on no_activity clips: {[r.get('run_id') for r in races]}"
            return {"_summary": f"0 false-positive races across {len(no_act)} no_activity clips"}

    def check_testntune_telemetry() -> dict[str, Any]:
        rt = _ensure_telemetry(TESTNTUNE_DIR, force_run)
        out = TESTNTUNE_DIR / "processed/raceapp"
        idx = _load_json_strict(out / "telemetry_index.json")
        ref = _load_json_strict(out / "course_reference.json")
        mf = _load_json_strict(out / "runs_manifest.json")

        # Reference contract
        assert ref["station_step_m"] == 1.0
        s_m = np.asarray(ref["s_m"], dtype=float)
        assert len(s_m) > 400 and np.all(np.diff(s_m) > 0)
        assert 450.0 <= float(ref["course_length_m"]) <= 700.0, f"Unexpected Salem TestnTune length: {ref['course_length_m']}"

        runs = mf["runs"]
        complete_races = [r for r in runs if r.get("activity_type") == "race" and r.get("status") == "complete"]
        partials = [r for r in runs if r.get("activity_type") == "partial" or str(r.get("status", "")).startswith("partial")]
        warmups = [r for r in runs if r.get("activity_type") == "warmup_slalom"]

        assert len(complete_races) == 12, (
            f"Expected 12 complete Salem TestnTune races, got {len(complete_races)}: "
            f"{[(r.get('run_id'), r.get('clock_str'), r.get('status')) for r in runs]}"
        )
        assert not partials, f"Expected no partial Salem TestnTune runs, got {[r.get('run_id') for r in partials]}"
        labels = [r.get("label") for r in complete_races]
        assert labels == [f"Run {k}" for k in range(1, 13)], f"Unexpected Salem TestnTune run labels: {labels}"

        # Check every complete run's .npz schema, signs, NaN-freedom & smoothness
        req_cols = [
            "t_s", "seq", "clip_idx", "clip_pts_s", "east_m", "north_m",
            "raw_east_m", "raw_north_m", "heading_rad", "speed_mps",
            "lat_g", "lon_g", "vert_g", "pedal_pct", "brake_flag", "steer_deg", "is_gap_after",
        ]
        max_cont_step_err = 0.0
        min_lat_corr = 1.0
        min_lon_corr = 1.0
        total_jumps_fixed = 0
        for r in complete_races:
            rid = r["run_id"]
            npz_path = out / "trajectories" / f"{rid}.npz"
            assert npz_path.exists(), f"Missing trajectory npz: {npz_path}"
            d = np.load(npz_path)
            n = len(d["t_s"])
            assert n > 500, f"{rid}: too few samples ({n})"
            for c in req_cols:
                assert c in d, f"{rid}: missing column {c}"
                assert len(d[c]) == n, f"{rid}: column {c} len {len(d[c])} != {n}"
                if np.issubdtype(d[c].dtype, np.floating):
                    assert np.all(np.isfinite(d[c])), f"{rid}: non-finite values in {c}"
            t = d["t_s"]
            assert np.all(np.diff(t) > 0), f"{rid}: t_s not strictly increasing"
            cont = d["is_gap_after"][:-1] == 0
            # Unwrapped heading continuity
            dpsi = np.abs(np.diff(d["heading_rad"])[cont])
            assert float(np.max(dpsi)) < 0.8, f"{rid}: heading discontinuity {np.max(dpsi):.3f} rad (not unwrapped?)"
            # Fused step smoothness (no GPS teleports!)
            dt = np.diff(t)[cont]
            de = np.diff(d["east_m"])[cont]
            dn = np.diff(d["north_m"])[cont]
            v_mid = 0.5 * (d["speed_mps"][:-1][cont] + d["speed_mps"][1:][cont])
            psi_mid = 0.5 * (d["heading_rad"][:-1][cont] + d["heading_rad"][1:][cont])
            step_err = np.hypot(de - v_mid * dt * np.sin(psi_mid), dn - v_mid * dt * np.cos(psi_mid))
            max_cont_step_err = max(max_cont_step_err, float(np.max(step_err)))
            # Sign conventions: lat_g vs steer_deg (+right), lon_g vs dv/dt (+accel)
            moving = d["speed_mps"] > 5.0
            lat_c = float(np.corrcoef(d["lat_g"][moving], d["steer_deg"][moving])[0, 1])
            dv_dt = np.gradient(d["speed_mps"], t)
            lon_c = float(np.corrcoef(d["lon_g"][moving], dv_dt[moving])[0, 1])
            min_lat_corr = min(min_lat_corr, lat_c)
            min_lon_corr = min(min_lon_corr, lon_c)
            assert lat_c > 0.75, f"{rid}: lat_g vs steer_deg corr={lat_c:.3f} (wrong sign?)"
            assert lon_c > 0.65, f"{rid}: lon_g vs dv/dt corr={lon_c:.3f} (forgot -ay/g sign flip?)"
            qa = r.get("fusion_qa") or {}
            total_jumps_fixed += int(qa.get("raw_jumps_fixed", 0))

        assert max_cont_step_err < 1.5, f"Fused trajectory still has teleport step err {max_cont_step_err:.2f}m"

        # Empirical cross-camera sync check across ALL available cameras on one Salem TestnTune run
        cam_sync = idx.get("camera_sync") or {}
        assert "back" in cam_sync, f"Missing back camera sync in telemetry_index.json: {cam_sync}"
        r_sync = next(r for r in complete_races if r["run_id"] == TESTNTUNE_SYNC_RUN)
        c0 = r_sync["clips"][0]
        front_p = TESTNTUNE_DIR / c0["files"]["front"]
        f_pts, _, _, f_st = _extract_sei_pure(front_p)
        t_eval = f_pts[(f_pts > 5.0) & (f_pts < f_pts[-1] - 5.0)]
        f_interp = np.interp(t_eval, f_pts, f_st)

        cam_corrs: dict[str, dict[str, float]] = {}
        for cam_name, rel_cam in c0["files"].items():
            if cam_name == "front":
                continue
            off_s = float(c0["cam_offsets_s"].get(cam_name, 0.0))
            b_pts, _, _, b_st = _extract_sei_pure(TESTNTUNE_DIR / rel_cam)
            b_synced = np.interp(t_eval + off_s, b_pts, b_st)
            b_naive = np.interp(t_eval, b_pts, b_st)
            c_sync = float(np.corrcoef(f_interp, b_synced)[0, 1])
            c_naive = float(np.corrcoef(f_interp, b_naive)[0, 1])
            cam_corrs[cam_name] = {"offset_s": off_s, "sync_corr": c_sync, "naive_corr": c_naive}
            assert c_sync > 0.96, (
                f"Salem TestnTune front-vs-{cam_name} synced steer corr={c_sync:.4f} <= 0.96 (offset={off_s:.3f}s)"
            )

        offset_s = cam_corrs["back"]["offset_s"]
        corr_synced = cam_corrs["back"]["sync_corr"]
        corr_naive = cam_corrs["back"]["naive_corr"]
        back_seq_off = int(cam_sync["back"].get("seq_offset", 0))
        assert abs(back_seq_off) >= 15, f"Expected Salem TestnTune back seq_offset ~+17, got {back_seq_off}"
        assert corr_synced > 0.99, f"Salem TestnTune front-vs-back synced steer corr={corr_synced:.4f} <= 0.99 (offset={offset_s:.3f}s)"

        return {
            "_summary": (
                f"12/12 complete + {len(warmups)} warmups; "
                f"back sync={offset_s:+.3f}s (corr {corr_naive:.3f}->{corr_synced:.4f}); "
                f"max step err={max_cont_step_err:.3f}m"
            ),
            "runtime_s": rt,
            "complete_races": len(complete_races),
            "warmups": len(warmups),
            "cam_sync_verified": cam_corrs,
            "min_lat_corr": min_lat_corr,
            "min_lon_corr": min_lon_corr,
            "max_cont_step_err_m": max_cont_step_err,
            "total_jumps_fixed": total_jumps_fixed,
        }

    def check_backtoschool_telemetry() -> dict[str, Any]:
        rt = _ensure_telemetry(BACKTOSCHOOL_DIR, force_run)
        out = BACKTOSCHOOL_DIR / "processed/raceapp"
        idx = _load_json_strict(out / "telemetry_index.json")
        ref = _load_json_strict(out / "course_reference.json")
        mf = _load_json_strict(out / "runs_manifest.json")

        runs = mf["runs"]
        complete = [r for r in runs if r.get("activity_type") == "race" and r.get("status") == "complete"]
        partials = [r for r in runs if r.get("activity_type") == "partial" or str(r.get("status", "")).startswith("partial")]
        assert len(complete) >= 1, f"BacktoSchool Run 1 not recovered as complete: {runs}"
        assert len(complete) + len(partials) == 2, f"Expected 2 BacktoSchool runs (1 complete + 1 partial), got {len(runs)}"

        r1 = complete[0]
        assert len(r1.get("join_gaps", [])) >= 1, f"Expected Part1->Part2 join gap on BacktoSchool Run 1: {r1}"
        if partials:
            r2 = partials[0]
            s_r1 = r1.get("covered_s_range") or [0.0, ref["course_length_m"]]
            s_r2 = r2.get("covered_s_range") or [0.0, 0.0]
            assert float(s_r2[1]) < float(s_r1[1]) - 1.0, (
                f"Expected BacktoSchool Run 2 to end before Run 1 finish: R1={s_r1}, R2={s_r2}"
            )
        back_seq_off = int((idx.get("camera_sync") or {}).get("back", {}).get("seq_offset", 0))
        assert abs(back_seq_off) >= 14, f"Expected BacktoSchool back seq_offset ~+16, got {back_seq_off}"
        # Empirical back sync on BacktoSchool Run 1 part 1
        c0 = r1["clips"][0]
        offset_s = float(c0["cam_offsets_s"]["back"])
        f_pts, _, _, f_st = _extract_sei_pure(BACKTOSCHOOL_DIR / c0["files"]["front"])
        b_pts, _, _, b_st = _extract_sei_pure(BACKTOSCHOOL_DIR / c0["files"]["back"])
        t_eval = f_pts[(f_pts > 25.0) & (f_pts < f_pts[-1] - 3.0)]
        corr_synced = float(np.corrcoef(np.interp(t_eval, f_pts, f_st), np.interp(t_eval + offset_s, b_pts, b_st))[0, 1])
        assert corr_synced > 0.96, f"BacktoSchool front-vs-back synced steer corr={corr_synced:.4f} <= 0.96"

        return {
            "_summary": (
                f"Run1 complete (len={ref['course_length_m']:.0f}m, gaps={len(r1['join_gaps'])}) + "
                f"{len(partials)} partial; back sync={offset_s:+.3f}s (corr={corr_synced:.4f})"
            ),
            "runtime_s": rt,
            "course_length_m": ref["course_length_m"],
            "complete": len(complete),
            "partials": len(partials),
            "back_sync_offset_s": offset_s,
            "back_sync_corr": corr_synced,
        }

    def check_zip_ingest() -> dict[str, Any]:
        from raceapp.telemetry import run_telemetry_stage
        zsrc = TESTNTUNE_DIR / "raw/dashcam-clips.zip"
        assert zsrc.exists(), "Salem TestnTune dashcam-clips.zip missing"
        with tempfile.TemporaryDirectory(prefix="raceapp_zip_") as td:
            ev = Path(td) / "zip_test"
            _link_or_copy(zsrc, ev / "raw" / zsrc.name)
            run_telemetry_stage(ev)
            idx = _load_json_strict(ev / "processed/raceapp/telemetry_index.json")
            mf = _load_json_strict(ev / "processed/raceapp/runs_manifest.json")
            assert len(idx.get("clips", [])) >= 7, f"Expected >=7 clips extracted from ZIP, got {len(idx.get('clips', []))}"
            races = [r for r in mf.get("runs", []) if r.get("activity_type") == "race"]
            assert len(races) >= 2, f"Expected >=2 runs (Run 8 & Run 9) from dashcam-clips.zip, got {len(races)}"
            return {"_summary": f"ZIP ingested cleanly: {len(idx['clips'])} clips -> {len(races)} runs"}

    def check_crazytaxiway_telemetry() -> dict[str, Any]:
        rt = _ensure_telemetry(CRAZYTAXIWAY_DIR, force_run)
        out = CRAZYTAXIWAY_DIR / "processed/raceapp"
        idx = _load_json_strict(out / "telemetry_index.json")
        ref = _load_json_strict(out / "course_reference.json")
        mf = _load_json_strict(out / "runs_manifest.json")

        assert len(idx["clips"]) == 522, f"Expected 522 deduplicated clips (12 event.mp4 skipped), got {len(idx['clips'])}"
        bad_issues = [i for i in idx.get("issues", []) if i.get("code") != "no_sei"]
        assert not bad_issues, f"Unexpected non-parked issues on CrazyTaxiway: {bad_issues}"
        runs = mf["runs"]
        complete = [r for r in runs if r.get("activity_type") == "race" and r.get("status") == "complete"]
        assert len(complete) == 11, f"Expected 11 complete runs on CrazyTaxiway, got {len(complete)}"

        clocks = [_hhmmss_to_s(r["clock_str"]) for r in complete]
        min_sep = min(b - a for a, b in zip(clocks, clocks[1:]))
        assert min_sep >= 120.0, f"Possible duplicate run in CrazyTaxiway: min launch gap {min_sep:.1f}s"

        max_step_err = 0.0
        for r in complete:
            d = np.load(out / "trajectories" / f"{r['run_id']}.npz")
            t = d["t_s"]
            assert np.all(np.diff(t) > 0)
            cont = d["is_gap_after"][:-1] == 0
            dt = np.diff(t)[cont]
            de, dn = np.diff(d["east_m"])[cont], np.diff(d["north_m"])[cont]
            vm = 0.5 * (d["speed_mps"][:-1][cont] + d["speed_mps"][1:][cont])
            pm = 0.5 * (d["heading_rad"][:-1][cont] + d["heading_rad"][1:][cont])
            max_step_err = max(max_step_err, float(np.max(np.hypot(de - vm * dt * np.sin(pm), dn - vm * dt * np.cos(pm)))))
        assert max_step_err < 1.5, f"CrazyTaxiway fused step err too large: {max_step_err:.2f}m"

        # Empirical AM (+16) and PM (+17) adaptive back-camera sync check
        am_pm_corrs = {}
        for idx_r, label in ((1, "AM"), (7, "PM")):
            c0 = complete[idx_r]["clips"][0]
            f_pts, _, _, f_st = _extract_sei_pure(CRAZYTAXIWAY_DIR / c0["files"]["front"])
            b_pts, _, _, b_st = _extract_sei_pure(CRAZYTAXIWAY_DIR / c0["files"]["back"])
            off = float(c0["cam_offsets_s"]["back"])
            t0 = max(5.0, float(c0["clip_pts_start"]))
            t1 = min(float(f_pts[-1]) - 3.0, float(c0["clip_pts_end"]))
            t_eval = f_pts[(f_pts > t0) & (f_pts < t1)]
            corr = float(np.corrcoef(np.interp(t_eval, f_pts, f_st), np.interp(t_eval + off, b_pts, b_st))[0, 1])
            assert corr > 0.995, f"CrazyTaxiway {label} back sync corr={corr:.4f} <= 0.995"
            am_pm_corrs[label] = corr

        return {
            "_summary": (
                f"522 clips (12 event.mp4 skipped), 11/11 complete runs (len={ref['course_length_m']:.0f}m, "
                f"min gap={min_sep:.0f}s), max step err={max_step_err:.3f}m, "
                f"back sync AM={am_pm_corrs['AM']:.4f} / PM={am_pm_corrs['PM']:.4f}"
            ),
            "runtime_s": rt,
            "clips": len(idx["clips"]),
            "runs": len(complete),
            "course_length_m": ref["course_length_m"],
            "max_step_err_m": max_step_err,
            "am_pm_sync_corr": am_pm_corrs,
        }

    if _has_raw_mp4s(TESTNTUNE_DIR) and _has_raw_mp4s(BACKTOSCHOOL_DIR):
        suite.check("telemetry", "Pure-Python MP4+SEI parity vs ffprobe", check_sei_parity)
    else:
        suite.skip("telemetry", "Pure-Python MP4+SEI parity vs ffprobe", "local raw/ MP4s not present")
    suite.check("telemetry", "TTV encrypted clip detection (synthetic)", check_ttv_encrypted)
    if (TESTNTUNE_DIR / "excluded/no_activity").is_dir() and any((TESTNTUNE_DIR / "excluded/no_activity").glob("*-front.mp4")):
        suite.check("telemetry", "Zero false positives on excluded/no_activity", check_no_activity_fp)
    else:
        suite.skip("telemetry", "Zero false positives on excluded/no_activity", "local excluded/no_activity clips not present")
    if (TESTNTUNE_DIR / "raw/dashcam-clips.zip").is_file():
        suite.check("telemetry", "ZIP archive ingestion (dashcam-clips.zip)", check_zip_ingest)
    else:
        suite.skip("telemetry", "ZIP archive ingestion (dashcam-clips.zip)", "local raw/dashcam-clips.zip not present")
    if _has_raw_mp4s(TESTNTUNE_DIR) and (TESTNTUNE_DIR / "processed/raceapp/trajectories").is_dir():
        suite.check("telemetry", "Salem TestnTune 12/12 complete + fusion + sync", check_testntune_telemetry)
    else:
        suite.skip("telemetry", "Salem TestnTune 12/12 complete + fusion + sync", "local raw/ MP4s not present")
    if _has_raw_mp4s(BACKTOSCHOOL_DIR) and (BACKTOSCHOOL_DIR / "processed/raceapp/trajectories").is_dir():
        suite.check("telemetry", "BacktoSchool 1 complete + 1 partial run + sync", check_backtoschool_telemetry)
    else:
        suite.skip("telemetry", "BacktoSchool 1 complete + 1 partial run + sync", "local raw/ MP4s not present")
    if _has_raw_mp4s(CRAZYTAXIWAY_DIR):
        suite.check("telemetry", "CrazyTaxiway 11/11 SavedClips dedup + fusion + AM/PM sync", check_crazytaxiway_telemetry)
    else:
        suite.skip("telemetry", "CrazyTaxiway 11/11 SavedClips dedup + fusion + AM/PM sync", "local raw/ MP4s not present")


# ---------------------------------------------------------------------------
# Stage 3: Computer Vision, Cone Mapping & Car-to-Cone Clearance
# ---------------------------------------------------------------------------

def _ensure_vision(event_dir: Path, force_run: bool) -> float | None:
    cm = event_dir / "processed/raceapp/cone_map.json"
    if force_run or not cm.exists():
        from raceapp.vision import run_vision_stage
        t0 = time.perf_counter()
        run_vision_stage(event_dir)
        return time.perf_counter() - t0
    return None


def run_vision_stage_checks(suite: SuiteRunner, force_run: bool = False) -> None:
    def _verify_event_vision(event_dir: Path, min_cones: int, max_med_spread: float) -> dict[str, Any]:
        rt = _ensure_vision(event_dir, force_run)
        out = event_dir / "processed/raceapp"
        cm = _load_json_strict(out / "cone_map.json")
        mf = _load_json_strict(out / "runs_manifest.json")

        cones = cm["cones"]
        assert len(cones) >= min_cones, f"Expected >= {min_cones} mapped cones, got {len(cones)}"
        cone_ids = {c["id"] for c in cones}
        spreads = [float(c["spread_m"]) for c in cones if c.get("support_runs", 1) >= 2 and c.get("spread_m") is not None]
        med_spread = float(median(spreads)) if spreads else 0.0
        if spreads:
            assert med_spread <= max_med_spread, f"Median multi-run cone spread {med_spread:.2f}m > {max_med_spread}m"

        # Corridor sanity
        corr = cm.get("corridor") or {}
        d_l = np.asarray(corr.get("d_left_m", []), dtype=float)
        d_r = np.asarray(corr.get("d_right_m", []), dtype=float)
        assert len(d_l) > 50 and len(d_l) == len(d_r), "Corridor envelope missing or short"
        widths = np.abs(d_l - d_r)
        finite_w = widths[np.isfinite(widths)]
        assert len(finite_w) > 20 and 2.0 <= float(np.median(finite_w)) <= 45.0, (
            f"Unrealistic corridor width median: {np.median(finite_w) if len(finite_w) else 'empty'}"
        )

        # Clearance checks on every race/partial run
        race_runs = [r for r in mf["runs"] if r.get("activity_type") in ("race", "partial")]
        min_clearances = []
        side_verified_total = 0
        for r in race_runs:
            cp = out / "clearances" / f"{r['run_id']}.json"
            assert cp.exists(), f"Missing clearance file {cp}"
            cl = _load_json_strict(cp)
            cmin = np.asarray([x if x is not None else np.nan for x in cl["clearance_min_m"]], dtype=float)
            valid = cmin[np.isfinite(cmin)]
            assert len(valid) > 20, f"{r['run_id']}: too few finite clearance samples"
            neg_frac = float(np.mean(valid < 0.0))
            assert neg_frac == 0.0, (
                f"{r['run_id']}: {int(np.sum(valid < 0.0))}/{len(valid)} stations have negative clearance "
                f"(min={float(np.min(valid)):.3f}m)"
            )
            min_clearances.append(float(np.min(valid)))
            for tp in cl.get("tightest_passes", []):
                assert tp["cone_id"] in cone_ids, f"{r['run_id']}: tightest_pass references unknown cone {tp['cone_id']}"
            side_verified_total += len(cl.get("side_cam_verified", []))

        # Thumbnail extraction test (only when local raw MP4s exist)
        thumb_note = "thumb=skip(no raw)"
        if _has_raw_mp4s(event_dir):
            from raceapp.vision import extract_cone_thumb
            from PIL import Image
            ev_cone = next((c for c in cones if c.get("evidence")), None)
            assert ev_cone is not None, "No cone has evidence metadata for thumbnail extraction"
            jpg = extract_cone_thumb(event_dir, ev_cone["evidence"])
            assert isinstance(jpg, (bytes, bytearray)) and jpg[:3] == b"\xff\xd8\xff", "extract_cone_thumb did not return valid JPEG"
            im = Image.open(io.BytesIO(jpg))
            assert im.width >= 32 and im.height >= 32, f"Thumbnail too small: {im.size}"
            thumb_note = f"thumb={im.width}x{im.height}"

        return {
            "_summary": (
                f"{len(cones)} cones, med spread={med_spread:.2f}m, corridor med width={float(np.median(finite_w)):.1f}m, "
                f"{len(race_runs)} clearances (min={min(min_clearances):.2f}m, side_cam={side_verified_total}), "
                f"{thumb_note}" + (f", {rt:.1f}s" if rt is not None else "")
            ),
            "runtime_s": rt,
            "cones": len(cones),
            "med_spread_m": med_spread,
            "corridor_med_width_m": float(np.median(finite_w)),
            "side_cam_verified": side_verified_total,
            "min_clearance_m": min(min_clearances),
        }

    def check_heat1_single_run() -> dict[str, Any]:
        from raceapp.telemetry import run_telemetry_stage
        from raceapp.vision import run_vision_stage
        # Run 10 clips: 15-16-44 and 15-17-45 (front + repeaters + back)
        stamps = ("2026-11-15_15-16-44", "2026-11-15_15-17-45")
        cams = ("front", "left_repeater", "right_repeater", "back")
        with tempfile.TemporaryDirectory(prefix="raceapp_heat1_") as td:
            ev = Path(td) / "heat1_single_run"
            for st in stamps:
                for cam in cams:
                    src = TESTNTUNE_DIR / "raw/by_date/2026-11-15" / cam / f"{st}-{cam}.mp4"
                    _link_or_copy(src, ev / "raw" / src.name)
            t0 = time.perf_counter()
            run_telemetry_stage(ev)
            t_tel = time.perf_counter() - t0
            t1 = time.perf_counter()
            run_vision_stage(ev)
            t_vis = time.perf_counter() - t1
            mf = _load_json_strict(ev / "processed/raceapp/runs_manifest.json")
            cm = _load_json_strict(ev / "processed/raceapp/cone_map.json")
            races = [r for r in mf["runs"] if r.get("activity_type") == "race"]
            assert len(races) == 1, f"Heat-1 single run expected 1 race, got {len(races)}"
            assert len(cm["cones"]) >= 10, f"Heat-1 single run expected >=10 cones, got {len(cm['cones'])}"
            cp = ev / "processed/raceapp/clearances" / f"{races[0]['run_id']}.json"
            assert cp.exists(), "Heat-1 single run missing clearance output"
            return {
                "_summary": f"1/1 run, {len(cm['cones'])} cones on N=1, tel={t_tel:.1f}s vis={t_vis:.1f}s",
                "cones": len(cm["cones"]),
                "telemetry_s": t_tel,
                "vision_s": t_vis,
            }

    suite.check("vision", "Salem TestnTune cone map, scatter, corridor, clearance & thumb",
                lambda: _verify_event_vision(TESTNTUNE_DIR, min_cones=25, max_med_spread=1.13))
    suite.check("vision", "BacktoSchool 2-run cone map, corridor & clearance",
                lambda: _verify_event_vision(BACKTOSCHOOL_DIR, min_cones=15, max_med_spread=2.0))
    if (CRAZYTAXIWAY_DIR / "processed/raceapp/runs_manifest.json").exists():
        suite.check("vision", "CrazyTaxiway 11-run cone map, corridor, side-cam & thumb",
                    lambda: _verify_event_vision(CRAZYTAXIWAY_DIR, min_cones=50, max_med_spread=1.0))
    if _has_raw_mp4s(TESTNTUNE_DIR):
        suite.check("vision", "Heat-1 single-run (N=1) end-to-end telemetry + vision", check_heat1_single_run)
    else:
        suite.skip("vision", "Heat-1 single-run (N=1) end-to-end telemetry + vision", "local raw/ MP4s not present")


# ---------------------------------------------------------------------------
# Stage 4: Racing Analytics, Segmentation, Braking, G-G, Optimal & Coaching
# ---------------------------------------------------------------------------

def _ensure_analytics(event_dir: Path, force_run: bool) -> float | None:
    eb = event_dir / "processed/raceapp/event_bundle.json"
    if force_run or not eb.exists():
        from raceapp.analytics import run_analytics_stage
        t0 = time.perf_counter()
        run_analytics_stage(event_dir)
        return time.perf_counter() - t0
    return None


def run_analytics_stage_checks(suite: SuiteRunner, force_run: bool = False) -> None:
    def _verify_event_analytics(
        event_dir: Path, min_segs: int, max_segs: int, *, n_complete: int, n_partial: int, best_run_id: str,
    ) -> dict[str, Any]:
        rt = _ensure_analytics(event_dir, force_run)
        out = event_dir / "processed/raceapp"
        eb = _load_json_strict(out / "event_bundle.json")

        segs = eb["segments"]
        assert min_segs <= len(segs) <= max_segs, f"Segment count {len(segs)} outside [{min_segs}, {max_segs}]"
        # Monotonic coverage
        for a, b in zip(segs, segs[1:]):
            assert float(a["end_m"]) > float(a["start_m"]), f"Non-positive segment span: {a}"
            assert float(b["start_m"]) >= float(a["end_m"]) - 1.5, f"Overlapping segments: {a['id']} vs {b['id']}"

        runs = eb["runs"]
        complete_runs = [r for r in runs if not r.get("is_partial") and r.get("activity_type", "race") == "race"]
        partial_runs = [r for r in runs if r.get("is_partial")]
        assert (len(complete_runs), len(partial_runs)) == (n_complete, n_partial), (
            f"Expected {n_complete} complete + {n_partial} partial runs, got {len(complete_runs)} + {len(partial_runs)}"
        )
        for k, r in enumerate(runs, 1):
            want = f"Run {k} (partial)" if r.get("is_partial") else f"Run {k}"
            assert r.get("id") == f"run_{k:02d}" and r.get("label") == want, (
                f"Run {k}: expected id run_{k:02d} label {want!r}, got {r.get('id')!r} {r.get('label')!r}"
            )

        # Forwarded cone_slam_qa check when Cone-SLAM has run on this event
        if (out / "cone_slam_report.json").exists():
            cqa = eb.get("cone_slam_qa") or {}
            assert cqa.get("status") == "locked", f"event_bundle.json missing locked cone_slam_qa: {cqa}"

        # Theoretical optimal contract
        opt = eb["theoretical_optimal"]
        opt_path = out / "runs/_optimal.json"
        assert opt_path.exists(), "Missing virtual runs/_optimal.json"
        opt_run = _load_json_strict(opt_path)
        assert "dist_series" in opt_run and "segments" in opt_run
        best_clean_t = float(opt["best_clean_time_s"])
        purple_t = float(opt["purple_time_s"])
        pot_gain = float(opt["potential_gain_s"])
        assert purple_t <= best_clean_t + 1e-4, f"Purple {purple_t} > best clean {best_clean_t}"
        assert abs((best_clean_t - purple_t) - pot_gain) < 0.05, "potential_gain_s inconsistent"

        # Per-run deep checks + independent 0.8s lateral-G verification
        best_id = opt["best_clean_run_id"]
        assert best_id == best_run_id, f"Expected best clean run {best_run_id}, got {best_id}"
        run_json = _load_json_strict(out / "runs" / f"{best_id}.json")
        ds = run_json["dist_series"]
        assert len(run_json["distance_grid_m"]) > 200
        # Check EV regen / braking states present
        b_states = set(ds.get("brake_state", []))
        assert len(run_json.get("braking_zones", [])) >= 1, f"{best_id}: no braking_zones detected"
        assert any(s in b_states for s in ("lift_regen", "trail_brake", "mech_brake")), (
            f"{best_id}: unexpected brake_state vocabulary {b_states}"
        )

        # G-G stats sanity (incl. #77 0.25s centered window filter & no (0,0) spoke artifacts)
        env = eb.get("event_grip_envelope") or {}
        assert abs(float(env.get("g_filter_window_s") or 0.0) - 0.25) < 1e-6, (
            f"Expected event_grip_envelope.g_filter_window_s == 0.25, got {env.get('g_filter_window_s')}"
        )
        gg = run_json["gg_stats"]
        assert 0.8 <= float(gg["peak_combined_g"]) <= 1.45, f"Unrealistic 0.25s-filtered peak_combined_g: {gg['peak_combined_g']}"
        # Verify combined_g == hypot(lat_g, lon_g) on both dist_series & time_series
        for sname, sdict in (("dist_series", ds), ("time_series", run_json.get("time_series") or {})):
            if all(k in sdict for k in ("lat_g", "lon_g", "combined_g")):
                la = np.asarray(sdict["lat_g"], dtype=float)
                lo = np.asarray(sdict["lon_g"], dtype=float)
                co = np.asarray(sdict["combined_g"], dtype=float)
                mask = np.isfinite(la) & np.isfinite(lo) & np.isfinite(co)
                if np.any(mask):
                    max_cg_err = float(np.max(np.abs(co[mask] - np.hypot(la[mask], lo[mask]))))
                    assert max_cg_err <= 0.005, f"{best_id}/{sname}: combined_g != hypot(lat_g, lon_g) (max err {max_cg_err:.4f}g)"
        assert 5.0 <= float(gg["traction_util_pct"]) <= 100.0
        quads = gg.get("quadrants_pct") or {}
        if quads:
            qsum = sum(float(v) for v in quads.values())
            assert 95.0 <= qsum <= 105.0, f"G-G quadrants sum to {qsum:.1f}%, expected ~100%"
        env_xy = gg.get("envelope_xy") or []
        assert len(env_xy) >= 6, f"G-G envelope_xy too sparse: {len(env_xy)}"
        origin_spokes = sum(1 for pt in env_xy if abs(float(pt[0])) < 1e-4 and abs(float(pt[1])) < 1e-4)
        assert origin_spokes == 0, f"G-G envelope_xy contains {origin_spokes} (0,0) origin spikes"

        # Independent 0.8s sustained lateral-G verification against raw unsmoothed .npz (when local trajectories exist)
        rep_r = max((float(s.get("sustained_08s_right_g") or 0.0) for s in run_json["segments"]), default=0.0)
        rep_l = max((float(s.get("sustained_08s_left_g") or 0.0) for s in run_json["segments"]), default=0.0)
        npz_path = out / "trajectories" / f"{best_id}.npz"
        if npz_path.is_file():
            npz = np.load(npz_path)
            indep_r = _rolling_sustained_g(npz["t_s"], npz["lat_g"], npz["is_gap_after"], 0.8)
            indep_l = _rolling_sustained_g(npz["t_s"], -npz["lat_g"], npz["is_gap_after"], 0.8)
            assert abs(indep_r - rep_r) <= 0.02, f"Sustained 0.8s right G parity drifted: indep={indep_r:.3f}, rep={rep_r:.3f}"
            assert abs(indep_l - rep_l) <= 0.02, f"Sustained 0.8s left G parity drifted: indep={indep_l:.3f}, rep={rep_l:.3f}"
        else:
            indep_r, indep_l = rep_r, rep_l

        # Segment split additivity + line-choice metrics check
        seg_splits = [float(s["split_s"]) for s in run_json["segments"] if s.get("split_s") is not None]
        assert len(seg_splits) == len(segs), f"{best_id}: missing segment splits ({len(seg_splits)}/{len(segs)})"
        split_sum = sum(seg_splits)
        assert abs(split_sum - best_clean_t) < 0.25, f"Sum of splits {split_sum:.3f}s != run time {best_clean_t:.3f}s"
        for seg_m in run_json["segments"]:
            for k in ("entry_mph", "apex_mph", "exit_mph", "path_length_m"):
                assert seg_m.get(k) is not None and math.isfinite(float(seg_m[k])), f"{best_id}/{seg_m.get('id')}: bad {k}"

        # Verify event-specific turn anatomy (hairpin/turnaround exists on both Salem TestnTune & BacktoSchool)
        has_turnaround = any(
            abs(float(s.get("heading_change_deg") or 0.0)) >= 120.0
            or str(s.get("subtype") or s.get("type") or "").lower() in ("hairpin", "turnaround")
            for s in segs
        )
        assert has_turnaround, f"No turnaround/hairpin detected in segments: {[ (s.get('name'), s.get('subtype'), s.get('heading_change_deg')) for s in segs ]}"

        # Coaching quality, straight-copy & heat_playbook checks
        cards = eb.get("coaching_summary", [])
        assert len(cards) >= 1, "coaching_summary is empty"
        seg_id_set = {s["id"] for s in segs}
        seg_by_id = {s["id"]: s for s in segs}
        course_len = float(eb["course"]["length_m"])
        for c in cards:
            assert c.get("headline") and c.get("detail"), f"Empty coaching text: {c}"
            assert any(ch.isdigit() for ch in f"{c['headline']} {c['detail']}"), f"Coaching lacks numeric evidence: {c}"
            if c.get("segment_id") is not None:
                assert c["segment_id"] in seg_id_set, f"Invalid coaching segment_id: {c['segment_id']}"
                sub = str(seg_by_id[c["segment_id"]].get("subtype") or "").lower()
                if sub in ("launch", "straight", "chute"):
                    assert "open steering" not in f"{c['headline']} {c['detail']}".lower(), (
                        f"Straight/launch segment emitted corner steering cue: {c}"
                    )
            fm = float(c.get("focus_m", 0.0))
            assert -5.0 <= fm <= course_len + 5.0, f"Coaching focus_m {fm} out of course [0, {course_len}]"

        # heat_playbook contract (ranked consequential corners)
        pb = eb.get("heat_playbook")
        assert isinstance(pb, list) and len(pb) == len(segs), (
            f"Expected heat_playbook covering all {len(segs)} segments, got {len(pb) if isinstance(pb, list) else type(pb)}"
        )
        for idx_p, item in enumerate(pb, 1):
            assert item["rank"] == idx_p and item["segment_id"] in seg_id_set
            assert item.get("strategy_tag") and item.get("prescription") and item.get("why")
            assert isinstance(item.get("target_recipe"), dict) and isinstance(item.get("per_run"), dict)
            if idx_p > 1:
                assert float(pb[idx_p - 2]["consequence_s"]) >= float(item["consequence_s"]) - 1e-4, (
                    "heat_playbook not sorted by consequence_s descending"
                )
        for seg_m in run_json["segments"]:
            sub = str(seg_by_id.get(seg_m["id"], {}).get("subtype") or "").lower()
            if sub in ("launch", "straight", "chute"):
                for cue in seg_m.get("coaching", []):
                    assert "open steering" not in str(cue).lower(), f"Straight segment {seg_m['id']} has apex steering cue: {cue}"

        # Phase 6 session_trends (Tire Grip, Front Bite & EV Power) contract
        st = eb.get("session_trends")
        assert isinstance(st, dict), "event_bundle.json missing session_trends dict"
        assert abs(float(st.get("vehicle_mass_kg", 0.0)) - 1850.0) < 1e-3
        assert abs(float(st.get("heat_break_min", 0.0)) - 40.0) < 1e-3
        st_runs = st.get("runs") or []
        assert len(st_runs) == len(runs), f"session_trends.runs ({len(st_runs)}) != bundle runs ({len(runs)})"
        valid_states = {"cold", "warming", "optimal", "peak", "fading", "sight_lap", "off_course"}
        run_id_set = {r["id"] for r in runs}
        assert st.get("peak_grip_run_id") in run_id_set, f"Invalid peak_grip_run_id: {st.get('peak_grip_run_id')}"
        assert float(st.get("peak_grip_index") or 0.0) >= 100.0 - 1e-6, f"Bad peak_grip_index: {st.get('peak_grip_index')}"
        for sr in st_runs:
            assert sr.get("run_id") in run_id_set, f"Unknown run_id in session_trends: {sr.get('run_id')}"
            assert sr.get("tire_state") in valid_states, f"Invalid tire_state: {sr.get('tire_state')}"
            if not sr.get("off_course"):
                for mk in ("comb_p98_g", "lat_08s_top3_g", "brake_05s_g", "grip_index"):
                    assert sr.get(mk) is not None and math.isfinite(float(sr[mk])), f"{sr['run_id']}: bad {mk}={sr.get(mk)}"
        alerts = st.get("alerts") or []
        assert isinstance(alerts, list) and len(alerts) >= 1, f"session_trends.alerts empty: {alerts}"
        for al in alerts:
            assert al.get("type") in {"peak", "bite", "fade", "power", "info"} and al.get("title") and al.get("detail")
        heats_seen = {int(sr["heat"]) for sr in st_runs}
        if len(heats_seen) >= 2:
            hc = st.get("heat_comparison") or {}
            for hk in ("early_heat", "late_heat", "grip_delta_pct", "bite_delta_pct", "push_delta_deg", "hi_power_delta_pct", "mid_power_delta_pct"):
                assert hk in hc and (hc[hk] is None or math.isfinite(float(hc[hk]))), f"Bad heat_comparison.{hk}: {hc}"

        return {
            "_summary": (
                f"{len(segs)} segs, {len(runs)} runs, "
                f"best={best_clean_t:.3f}s purple={purple_t:.3f}s (gain={pot_gain:.3f}s), "
                f"0.8sG L/R={rep_l:.2f}/{rep_r:.2f} (indep {indep_l:.2f}/{indep_r:.2f}), "
                f"{len(run_json['braking_zones'])} brake zones, {len(cards)} coach cards, "
                f"playbook #{pb[0]['rank']}={pb[0]['segment_name']} (±{pb[0]['consequence_s']:.2f}s)"
                + (f", {rt:.2f}s" if rt is not None else "")
            ),
            "runtime_s": rt,
            "segments": len(segs),
            "runs": len(runs),
            "best_clean_s": best_clean_t,
            "purple_s": purple_t,
            "potential_gain_s": pot_gain,
            "sustained_08s_left_g": rep_l,
            "sustained_08s_right_g": rep_r,
            "indep_08s_left_g": indep_l,
            "indep_08s_right_g": indep_r,
            "braking_zones": len(run_json["braking_zones"]),
            "coaching_cards": len(cards),
        }

    def check_coaching_determinism_and_no_vision() -> dict[str, Any]:
        from raceapp.analytics import run_analytics_stage
        # Copy only telemetry artifacts (NO cone_map.json, NO clearances/) into temp dir and run twice
        src_ra = BACKTOSCHOOL_DIR / "processed/raceapp"
        with tempfile.TemporaryDirectory(prefix="raceapp_novis_") as td:
            ev = Path(td) / "backtoschool_no_vision"
            dst_ra = ev / "processed/raceapp"
            dst_ra.mkdir(parents=True)
            for fname in ("telemetry_index.json", "course_reference.json", "runs_manifest.json"):
                shutil.copy2(src_ra / fname, dst_ra / fname)
            shutil.copytree(src_ra / "trajectories", dst_ra / "trajectories")
            run_analytics_stage(ev)
            eb1 = _load_json_strict(dst_ra / "event_bundle.json")
            run_analytics_stage(ev)
            eb2 = _load_json_strict(dst_ra / "event_bundle.json")
            assert eb1["coaching_summary"] == eb2["coaching_summary"], "Coaching output is non-deterministic!"
            assert eb1["segments"] == eb2["segments"], "Segmentation is non-deterministic!"
            return {
                "_summary": f"No-vision fallback OK ({len(eb1['segments'])} segs, {len(eb1['coaching_summary'])} cards); 100% deterministic"
            }

    def check_dnf_cone_exclusion() -> dict[str, Any]:
        from raceapp.analytics import run_analytics_stage
        src_ra = TESTNTUNE_DIR / "processed/raceapp"
        eb_orig = _load_json_strict(src_ra / "event_bundle.json")
        orig_best = eb_orig["theoretical_optimal"]["best_clean_run_id"]
        with tempfile.TemporaryDirectory(prefix="raceapp_dnf_") as td:
            ev = Path(td) / "testntune_dnf_test"
            dst_ra = ev / "processed/raceapp"
            dst_ra.mkdir(parents=True)
            for fname in ("telemetry_index.json", "course_reference.json", "runs_manifest.json"):
                shutil.copy2(src_ra / fname, dst_ra / fname)
            shutil.copytree(src_ra / "trajectories", dst_ra / "trajectories")
            cfg_dir = ev / "configs"
            cfg_dir.mkdir(parents=True)
            (cfg_dir / "run_overrides.json").write_text(
                json.dumps({"runs": {orig_best: {"cone_penalties": 2, "dnf": True}}}),
                encoding="utf-8",
            )
            run_analytics_stage(ev)
            eb_new = _load_json_strict(dst_ra / "event_bundle.json")
            new_opt = eb_new["theoretical_optimal"]
            assert new_opt["best_clean_run_id"] != orig_best, (
                f"DNF/penalized run {orig_best} still chosen as best_clean_run_id!"
            )
            purple_holders = {s.get("run_id") for s in new_opt.get("by_segment", [])}
            assert orig_best not in purple_holders, (
                f"DNF/penalized run {orig_best} leaked into purple sectors: {purple_holders}"
            )
            return {
                "_summary": f"DNF+cone override excluded {orig_best}; clean best shifted to {new_opt['best_clean_run_id']}"
            }

    suite.check("analytics", "Salem TestnTune runs, segmentation, braking, G-G, optimal & coaching",
                lambda: _verify_event_analytics(TESTNTUNE_DIR, min_segs=5, max_segs=18,
                                                n_complete=12, n_partial=0, best_run_id="run_10"))
    suite.check("analytics", "BacktoSchool runs, segmentation, braking, G-G, optimal & coaching",
                lambda: _verify_event_analytics(BACKTOSCHOOL_DIR, min_segs=8, max_segs=24,
                                                n_complete=1, n_partial=1, best_run_id="run_02"))
    if (CRAZYTAXIWAY_DIR / "processed/raceapp/runs_manifest.json").exists():
        suite.check("analytics", "CrazyTaxiway runs, segmentation, braking, G-G, optimal & playbook",
                    lambda: _verify_event_analytics(CRAZYTAXIWAY_DIR, min_segs=8, max_segs=20,
                                                    n_complete=11, n_partial=0, best_run_id="run_08"))
    if (BACKTOSCHOOL_DIR / "processed/raceapp/trajectories").is_dir():
        suite.check("analytics", "Analytics graceful no-vision fallback + coaching determinism",
                    check_coaching_determinism_and_no_vision)
    else:
        suite.skip("analytics", "Analytics graceful no-vision fallback + coaching determinism", "local trajectories/ not present")
    if (TESTNTUNE_DIR / "processed/raceapp/trajectories").is_dir():
        suite.check("analytics", "DNF & cone-penalty exclusion from clean best / purple optimal",
                    check_dnf_cone_exclusion)
    else:
        suite.skip("analytics", "DNF & cone-penalty exclusion from clean best / purple optimal", "local trajectories/ not present")


# ---------------------------------------------------------------------------
# Stage 5: HTTP Server, RFC 7233 Byte-Range 206, Security & Race-Day Roundtrip
# ---------------------------------------------------------------------------

def _start_test_server(workspace_root: Path):
    """Instantiate raceapp.server on an ephemeral localhost port without blocking."""
    from raceapp import server as srv_mod
    port = _find_free_port()
    for factory_name in ("create_server", "make_server", "build_server"):
        fn = getattr(srv_mod, factory_name, None)
        if callable(fn):
            httpd = fn(host="127.0.0.1", port=port, workspace_root=workspace_root)
            th = threading.Thread(target=httpd.serve_forever, daemon=True)
            th.start()
            return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"
    raise AttributeError(f"Expected create_server(host, port, workspace_root) in raceapp.server: {dir(srv_mod)}")


def _http_req(
    base_url: str,
    method: str,
    path: str,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> tuple[int, dict[str, str], bytes]:
    parsed = urllib.parse.urlparse(base_url)
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, hdrs, data
    finally:
        conn.close()


def run_server_stage_checks(suite: SuiteRunner) -> None:
    httpd, base_url = _start_test_server(REPO_ROOT)
    try:
        testntune_id_holder: dict[str, str] = {}

        def check_api_discovery_and_bundles() -> dict[str, Any]:
            st, hdrs, body = _http_req(base_url, "GET", "/")
            assert st == 200 and b"<html" in body.lower(), f"GET / failed: {st}"

            st, _, body = _http_req(base_url, "GET", "/api/events")
            assert st == 200, f"GET /api/events failed: {st}"
            evs = json.loads(body)
            ev_list = evs["events"] if isinstance(evs, dict) else evs
            testntune_ev = next((e for e in ev_list if "Salem TestnTune" in (e.get("name", "") + e.get("id", ""))), None)
            backtoschool_ev = next((e for e in ev_list if "BacktoSchool" in (e.get("name", "") + e.get("id", "")) or "backtoschool" in e.get("id", "").lower()), None)
            crazy_ev = next((e for e in ev_list if "CrazyTaxiway" in e.get("name", "") or "crazytaxiway" in e.get("id", "").lower()), None)
            assert testntune_ev and backtoschool_ev, f"Expected both Salem TestnTune and BacktoSchool in /api/events: {ev_list}"
            assert crazy_ev, f"Expected CrazyTaxiway in /api/events for race day: {ev_list}"
            q_cz = urllib.parse.quote(crazy_ev["id"], safe="")
            st_cz, _, b_cz = _http_req(base_url, "GET", f"/api/events/{q_cz}/bundle")
            assert st_cz == 200, f"GET bundle for CrazyTaxiway returned {st_cz}"
            mac_sh = REPO_ROOT / "start_mac.sh"
            assert mac_sh.is_file() and b"\r" not in mac_sh.read_bytes(), "start_mac.sh missing or has Windows CRLF line endings"
            testntune_id = testntune_ev["id"]
            backtoschool_id = backtoschool_ev["id"]
            testntune_id_holder["testntune"] = testntune_id
            testntune_id_holder["backtoschool"] = backtoschool_id

            for eid in (testntune_id, backtoschool_id):
                q = urllib.parse.quote(eid, safe="")
                st, _, b = _http_req(base_url, "GET", f"/api/events/{q}/bundle")
                assert st == 200, f"GET bundle for {eid} returned {st}"
                bun = json.loads(b)
                assert len(bun["runs"]) >= 1 and len(bun["segments"]) >= 1
                rid = bun["runs"][0]["id"]
                st, _, rb = _http_req(base_url, "GET", f"/api/events/{q}/runs/{urllib.parse.quote(rid, safe='')}")
                assert st == 200, f"GET run {rid} returned {st}"
                st, _, ob = _http_req(base_url, "GET", f"/api/events/{q}/runs/_optimal")
                assert st == 200, f"GET _optimal returned {st}"

                # Cone thumb endpoint if cones and raw footage exist
                ev_dir_check = TESTNTUNE_DIR if eid == testntune_id else BACKTOSCHOOL_DIR
                if bun.get("cones") and _has_raw_mp4s(ev_dir_check):
                    cid = bun["cones"][0]["id"]
                    st, th_h, tb = _http_req(base_url, "GET", f"/api/events/{q}/cone-thumb/{urllib.parse.quote(str(cid), safe='')}")
                    assert st == 200 and tb[:3] == b"\xff\xd8\xff", f"Cone thumb failed: {st}"

            return {"_summary": f"Discovered {len(ev_list)} events; Salem TestnTune & BacktoSchool bundles, runs, _optimal & cone-thumb 200 OK"}

        def check_http206_and_security() -> dict[str, Any]:
            sid = testntune_id_holder["testntune"]
            q_sid = urllib.parse.quote(sid, safe="")
            rel = "raw/by_date/2026-11-15/front/2026-11-15_15-17-45-front.mp4"
            real_size = (TESTNTUNE_DIR / rel).stat().st_size
            media_path = f"/api/media/{q_sid}/{urllib.parse.quote(rel, safe='/')}"

            # Safari macOS 2-byte initial probe (Range: bytes=0-1)
            st_saf, h_saf, b_saf = _http_req(base_url, "GET", media_path, headers={"Range": "bytes=0-1"})
            assert st_saf == 206 and len(b_saf) == 2, f"Safari 0-1 probe failed: {st_saf}, len={len(b_saf)}"
            assert h_saf.get("content-range") == f"bytes 0-1/{real_size}", f"Bad Safari Content-Range: {h_saf.get('content-range')}"
            assert "video/mp4" in h_saf.get("content-type", ""), f"Bad MP4 Content-Type for Safari: {h_saf.get('content-type')}"

            # Head range (0..65535)
            st, h, body = _http_req(base_url, "GET", media_path, headers={"Range": "bytes=0-65535"})
            assert st == 206, f"Expected 206 Partial Content, got {st}"
            assert h.get("accept-ranges") == "bytes", f"Missing Accept-Ranges: bytes ({h})"
            assert len(body) == 65536, f"Expected 65536 bytes, got {len(body)}"
            assert b"ftyp" in body[:32], "MP4 head chunk missing ftyp"
            assert h.get("content-range") == f"bytes 0-65535/{real_size}", f"Bad Content-Range: {h.get('content-range')}"

            # Tail range (moov-at-EOF seeking)
            tail_start = real_size - 4096
            st, h2, body2 = _http_req(base_url, "GET", media_path, headers={"Range": f"bytes={tail_start}-{real_size - 1}"})
            assert st == 206 and len(body2) == 4096, f"Tail 206 failed: {st}, len={len(body2)}"

            # Unsatisfiable range
            st416, _, _ = _http_req(base_url, "GET", media_path, headers={"Range": f"bytes={real_size + 1000}-"})
            assert st416 == 416, f"Expected 416 for OOB range, got {st416}"

            # Path traversal confinement
            for attack in (
                f"/api/media/{q_sid}/../../README.md",
                f"/api/media/{q_sid}/%2e%2e/%2e%2e/README.md",
                f"/api/media/{q_sid}/..\\..\\README.md",
            ):
                st_a, _, _ = _http_req(base_url, "GET", attack)
                assert st_a in (400, 403, 404), f"Path traversal NOT blocked ({st_a}): {attack}"

            return {"_summary": f"HTTP 206 head+tail ({real_size}B), 416 OOB, and 3 path-traversal attacks blocked"}

        def check_race_day_roundtrip() -> dict[str, Any]:
            # Spin up an isolated server rooted in a TemporaryDirectory so repo stays 100% clean!
            with tempfile.TemporaryDirectory(prefix="raceapp_srv_rt_") as td:
                tmp_root = Path(td)
                srv2, url2 = _start_test_server(tmp_root)
                try:
                    # 1. Create event
                    st, _, b = _http_req(
                        url2, "POST", "/api/events",
                        body=json.dumps({"name": "QA Race Day Event"}).encode(),
                        headers={"Content-Type": "application/json"},
                    )
                    assert st in (200, 201), f"POST /api/events failed: {st} {b!r}"
                    ev_obj = json.loads(b)
                    eid = ev_obj["id"]
                    q_eid = urllib.parse.quote(eid, safe="")

                    # 2. Upload 2 real Run 10 front clips via HTTP streaming upload
                    src_clips = [
                        TESTNTUNE_DIR / "raw/by_date/2026-11-15/front/2026-11-15_15-16-44-front.mp4",
                        TESTNTUNE_DIR / "raw/by_date/2026-11-15/front/2026-11-15_15-17-45-front.mp4",
                    ]
                    for sc in src_clips:
                        data = sc.read_bytes()
                        st, _, ub = _http_req(
                            url2, "POST", f"/api/events/{q_eid}/upload",
                            body=data,
                            headers={"X-Filename": sc.name, "Content-Type": "application/octet-stream"},
                            timeout=60.0,
                        )
                        assert st in (200, 201), f"Upload {sc.name} failed: {st} {ub!r}"

                    # 3. Trigger async /process and follow SSE progress to completion
                    st, _, pb = _http_req(
                        url2, "POST", f"/api/events/{q_eid}/process",
                        body=json.dumps({"fast_mode": True}).encode(),
                        headers={"Content-Type": "application/json"},
                    )
                    assert st in (200, 202), f"POST /process failed: {st} {pb!r}"
                    job_id = json.loads(pb)["job_id"]

                    sse_events = []
                    with urllib.request.urlopen(f"{url2}/api/jobs/{job_id}/events", timeout=120) as resp:
                        for raw_line in resp:
                            line = raw_line.decode("utf-8", errors="replace").strip()
                            if line.startswith("data:"):
                                payload = json.loads(line[5:].strip())
                                sse_events.append(payload)
                                ev_type = payload.get("type") or payload.get("status") or payload.get("stage")
                                if ev_type in ("done", "completed", "complete", "error", "failed"):
                                    break
                    assert sse_events, "No SSE progress events received"
                    last_ev = sse_events[-1]
                    assert last_ev.get("type") not in ("error", "failed") and last_ev.get("status") not in ("error", "failed"), (
                        f"Pipeline job failed: {last_ev}"
                    )
                    # Verify Phase 5 stage_timings_s in SSE done payload
                    done_res = last_ev.get("result") if isinstance(last_ev.get("result"), dict) else last_ev
                    st_timings = (done_res or {}).get("stage_timings_s") or {}
                    for tk in ("telemetry", "vision", "cone_slam", "analytics", "total"):
                        assert tk in st_timings, f"Missing {tk} in SSE done stage_timings_s: {done_res}"

                    # 4. Fetch bundle and verify run detected + last_run_timings injected
                    st, _, bb = _http_req(url2, "GET", f"/api/events/{q_eid}/bundle")
                    assert st == 200, f"GET bundle after process failed: {st}"
                    bun = json.loads(bb)
                    assert len(bun["runs"]) >= 1, "Uploaded Run 10 clips produced 0 runs"
                    lrt = bun.get("last_run_timings") or {}
                    lrt_st = lrt.get("stage_timings_s") if isinstance(lrt.get("stage_timings_s"), dict) else lrt
                    for tk in ("telemetry", "vision", "cone_slam", "analytics", "total"):
                        assert tk in lrt_st, f"GET bundle missing last_run_timings.{tk}: {lrt}"
                    rid = bun["runs"][0]["id"]

                    # 5. PUT /runs/<rid>/meta (inline official time + cone penalty edit)
                    st, _, mb = _http_req(
                        url2, "PUT", f"/api/events/{q_eid}/runs/{urllib.parse.quote(rid, safe='')}/meta",
                        body=json.dumps({"official_time_s": 45.25, "cone_penalties": 1, "dnf": False, "notes": "QA verified"}).encode(),
                        headers={"Content-Type": "application/json"},
                    )
                    assert st == 200, f"PUT meta failed: {st} {mb!r}"
                    st, _, bb2 = _http_req(url2, "GET", f"/api/events/{q_eid}/bundle")
                    r_upd = next(r for r in json.loads(bb2)["runs"] if r["id"] == rid)
                    assert abs(float(r_upd["official_time_s"]) - 45.25) < 1e-4 and int(r_upd["cone_penalties"]) == 1

                    # 6. PUT /gates (fine-tune gate & fast recompute)
                    sg = dict(bun["course"]["start_gate"])
                    fg = dict(bun["course"]["finish_gate"])
                    sg["east_m"] = float(sg["east_m"]) - 1.5
                    st, _, gb = _http_req(
                        url2, "PUT", f"/api/events/{q_eid}/gates",
                        body=json.dumps({"start_gate": sg, "finish_gate": fg}).encode(),
                        headers={"Content-Type": "application/json"},
                        timeout=60.0,
                    )
                    assert st in (200, 202), f"PUT gates failed: {st} {gb!r}"

                    # 7. POST /export (portable offline snapshot)
                    st, _, eb_exp = _http_req(
                        url2, "POST", f"/api/events/{q_eid}/export",
                        body=b"{}",
                        headers={"Content-Type": "application/json"},
                    )
                    assert st == 200, f"POST export failed: {st} {eb_exp!r}"
                    exp_res = json.loads(eb_exp)
                    return {
                        "_summary": f"Create -> Upload(2 MP4s) -> SSE({len(sse_events)} msgs) -> Meta edit -> Gate tune -> Export OK",
                        "sse_events": len(sse_events),
                        "export": exp_res,
                    }
                finally:
                    srv2.shutdown()
                    srv2.server_close()

        def check_cross_site_protection() -> dict[str, Any]:
            # Isolated workspace, so a POST that is wrongly accepted cannot create an event in the repo.
            with tempfile.TemporaryDirectory(prefix="raceapp_srv_xsite_") as td:
                tmp_root = Path(td)
                srv3, url3 = _start_test_server(tmp_root)
                try:
                    port = urllib.parse.urlparse(url3).port
                    body = json.dumps({"name": "Cross Site Probe"}).encode()
                    json_hdr = {"Content-Type": "application/json"}

                    st, _, b = _http_req(url3, "POST", "/api/events", body=body, headers={**json_hdr, "Origin": "http://evil.example"})
                    assert st == 403, f"Cross-origin POST not refused: {st} {b!r}"
                    st, _, b = _http_req(url3, "PUT", "/api/events/x/gates", body=b"{}", headers={**json_hdr, "Origin": "http://evil.example"})
                    assert st == 403, f"Cross-origin PUT not refused: {st} {b!r}"
                    assert not any(tmp_root.iterdir()), f"Refused POST still wrote to the workspace: {list(tmp_root.iterdir())}"

                    st, _, b = _http_req(url3, "POST", "/api/events", body=body, headers={**json_hdr, "Origin": url3})
                    assert st in (200, 201), f"Same-origin POST refused: {st} {b!r}"
                    st, _, b = _http_req(
                        url3, "POST", "/api/events",
                        body=json.dumps({"name": "Loopback Alias Probe"}).encode(),
                        headers={**json_hdr, "Origin": f"http://localhost:{port}"},
                    )
                    assert st in (200, 201), f"Same-origin POST from the localhost alias refused: {st} {b!r}"

                    for bad_host in ("evil.example", f"evil.example:{port}", f"127.0.0.1:{port + 1}"):
                        st, _, b = _http_req(url3, "GET", "/api/health", headers={"Host": bad_host})
                        assert st in (403, 421), f"Bad Host {bad_host!r} not refused: {st} {b!r}"
                    st, _, _ = _http_req(url3, "GET", "/api/health", headers={"Host": f"localhost:{port}"})
                    assert st == 200, f"Host localhost:{port} refused: {st}"

                    st, _, hb = _http_req(url3, "GET", "/api/health")
                    assert st == 200, f"GET /api/health failed: {st}"
                    health = json.loads(hb)
                    assert "workspace" not in health, f"/api/health still reports the workspace: {health}"
                    abs_vals = [v for v in health.values() if isinstance(v, str) and os.path.isabs(v)]
                    assert not abs_vals, f"/api/health leaks an absolute path: {abs_vals}"
                    return {"_summary": "Cross-origin POST/PUT 403, same-origin and localhost-alias POST 201, 3 bad Hosts refused, /api/health without absolute path"}
                finally:
                    srv3.shutdown()
                    srv3.server_close()

        suite.check("server", "API discovery, Salem TestnTune+BacktoSchool bundles, runs, _optimal & cone-thumb", check_api_discovery_and_bundles)
        suite.check("server", "Cross-site protection (Origin on POST/PUT, Host check) & /api/health without workspace path", check_cross_site_protection)
        if _has_raw_mp4s(TESTNTUNE_DIR):
            suite.check("server", "RFC 7233 HTTP 206 streaming (head/tail/416) & path-traversal security", check_http206_and_security)
            suite.check("server", "Race-day roundtrip (create -> upload -> SSE -> meta -> gates -> export)", check_race_day_roundtrip)
        else:
            suite.skip("server", "RFC 7233 HTTP 206 streaming (head/tail/416) & path-traversal security", "local raw/ MP4s not present")
            suite.skip("server", "Race-day roundtrip (create -> upload -> SSE -> meta -> gates -> export)", "local raw/ MP4s not present")
    finally:
        httpd.shutdown()
        httpd.server_close()


# ---------------------------------------------------------------------------
# Stage 6: Headless Browser (Chrome/Edge CDP via Node 24 built-in WebSocket)
# ---------------------------------------------------------------------------

def _find_browser() -> Path | None:
    for cand in (
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
        Path("/usr/bin/google-chrome"),
        Path("/usr/bin/chromium"),
        Path("/usr/bin/chromium-browser"),
    ):
        if cand.exists():
            return cand
    return None


CDP_NODE_SCRIPT = r"""
const [cdpPort, targetUrl] = process.argv.slice(1);
async function sleep(ms) { return new Promise(r => setTimeout(r, ms)); }

async function getTargets() {
  for (let i = 0; i < 40; i++) {
    try {
      const r = await fetch(`http://127.0.0.1:${cdpPort}/json/list`);
      if (r.ok) {
        const list = await r.json();
        const page = list.find(t => t.type === 'page' && t.webSocketDebuggerUrl);
        if (page) return page;
      }
    } catch {}
    await sleep(150);
  }
  throw new Error('Timed out waiting for CDP page target');
}

async function main() {
  const page = await getTargets();
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });

  let seq = 0;
  const pending = new Map();
  const exceptions = [];
  const consoleErrors = [];
  const httpErrors = [];

  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.id && pending.has(msg.id)) {
      const { res, rej } = pending.get(msg.id);
      pending.delete(msg.id);
      if (msg.error) rej(new Error(msg.error.message));
      else res(msg.result);
    } else if (msg.method === 'Runtime.exceptionThrown') {
      const d = msg.params.exceptionDetails;
      exceptions.push(d.exception?.description || d.text || JSON.stringify(d));
    } else if (msg.method === 'Runtime.consoleAPICalled' && msg.params.type === 'error') {
      consoleErrors.push(msg.params.args.map(a => a.value ?? a.description ?? '').join(' '));
    } else if (msg.method === 'Network.responseReceived') {
      const st = msg.params.response.status;
      const url = msg.params.response.url;
      if (st >= 400 && !url.endsWith('/favicon.ico')) {
        httpErrors.push(`${st} ${url}`);
      }
    }
  };

  function send(method, params = {}) {
    return new Promise((res, rej) => {
      const id = ++seq;
      pending.set(id, { res, rej });
      ws.send(JSON.stringify({ id, method, params }));
    });
  }

  async function evalJS(expression) {
    const r = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
    return r.result?.value;
  }

  await send('Page.enable');
  await send('Runtime.enable');
  await send('Network.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false });
  await send('Page.navigate', { url: targetUrl });

  // Wait for app boot & bundle/canvas render
  const boot = await evalJS(`(async () => {
    for (let i = 0; i < 80; i++) {
      const canvases = [...document.querySelectorAll('canvas')];
      const sized = canvases.filter(c => c.width > 50 && c.height > 50);
      if (sized.length >= 2) {
        await new Promise(r => setTimeout(r, 900));
        return { ready: true, canvases: canvases.length, sized: sized.length };
      }
      await new Promise(r => setTimeout(r, 150));
    }
    return { ready: false, canvases: document.querySelectorAll('canvas').length, title: document.title };
  })()`);

  const domStats = await evalJS(`(async () => {
    const canvases = [...document.querySelectorAll('canvas')].map(c => {
      const rect = c.getBoundingClientRect();
      let nonZero = 0;
      try {
        const ctx = c.getContext('2d');
        if (ctx && c.width > 0 && c.height > 0) {
          const d = ctx.getImageData(0, 0, Math.min(c.width, 300), Math.min(c.height, 300)).data;
          let firstR = d[0], firstG = d[1], firstB = d[2];
          for (let i = 0; i < d.length; i += 16) {
            if (Math.abs(d[i]-firstR) + Math.abs(d[i+1]-firstG) + Math.abs(d[i+2]-firstB) > 15) nonZero++;
          }
        }
      } catch {}
      return { id: c.id || c.className || 'canvas', w: Math.round(rect.width), h: Math.round(rect.height), nonUniformSamples: nonZero };
    });

    // Check video element metadata loading
    const videos = [...document.querySelectorAll('video')];
    for (const v of videos) {
      if (v.src && v.readyState < 1) {
        await new Promise(res => {
          const done = () => res();
          v.addEventListener('loadedmetadata', done, { once: true });
          setTimeout(done, 3000);
        });
      }
    }
    const videoStats = videos.map(v => ({
      src: v.currentSrc || v.src || '',
      readyState: v.readyState,
      videoWidth: v.videoWidth,
      videoHeight: v.videoHeight,
      duration: Number.isFinite(v.duration) ? v.duration : null,
      error: v.error ? v.error.code : null,
    }));

    const kpis = {
      runATime: document.getElementById('kpiRunATime')?.textContent?.trim() || '',
      delta: document.getElementById('kpiDelta')?.textContent?.trim() || '',
      grip: document.getElementById('kpiGrip')?.textContent?.trim() || '',
      clearance: document.getElementById('kpiClearance')?.textContent?.trim() || '',
      topFix: document.getElementById('kpiTopFixHeadline')?.textContent?.trim() || '',
    };

    // Interactive walkthrough: switch views, inspect Paddock Session Health canvas, toggle theme/units & event switch
    const interactions = {};
    const views = ['map', 'telemetry', 'video', 'paddock', 'cockpit'];
    for (const v of views) {
      const btn = document.querySelector('.tab-btn[data-view="' + v + '"]');
      if (btn) { btn.click(); await new Promise(r => setTimeout(r, v === 'paddock' ? 280 : 120)); }
      if (v === 'paddock') {
        const tc = document.getElementById('sessionTrendsCanvas');
        let nonZero = 0;
        let cw = 0, ch = 0;
        if (tc) {
          const rect = tc.getBoundingClientRect();
          cw = Math.round(rect.width);
          ch = Math.round(rect.height);
          try {
            const ctx = tc.getContext('2d');
            if (ctx && tc.width > 0 && tc.height > 0) {
              const d = ctx.getImageData(0, 0, Math.min(tc.width, 600), Math.min(tc.height, 300)).data;
              const r0 = d[0], g0 = d[1], b0 = d[2];
              for (let i = 0; i < d.length; i += 16) {
                if (Math.abs(d[i]-r0) + Math.abs(d[i+1]-g0) + Math.abs(d[i+2]-b0) > 15) nonZero++;
              }
            }
          } catch {}
        }
        const lapToggle = document.querySelector('#trendsSeriesToggles button[data-series="lap"]');
        if (lapToggle) { lapToggle.click(); await new Promise(r => setTimeout(r, 80)); lapToggle.click(); await new Promise(r => setTimeout(r, 60)); }
        interactions.trendsCanvas = { w: cw, h: ch, nonUniformSamples: nonZero };
        interactions.trendsAlerts = document.querySelectorAll('#sessionTrendsAlerts > *').length;
        interactions.trendsPeakBadge = document.getElementById('trendsPeakBadge')?.textContent?.trim() || '';
      }
    }
    interactions.viewsVisited = views.length;

    // Theme & units toggle + verify macOS Cmd+T does NOT hijack theme
    const btnTheme = document.getElementById('btnTheme');
    const themeBefore = document.body.className;
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 't', metaKey: true, bubbles: true }));
    await new Promise(r => setTimeout(r, 40));
    interactions.cmdTIgnored = document.body.className === themeBefore;
    if (btnTheme) { btnTheme.click(); await new Promise(r => setTimeout(r, 80)); }
    const themeAfter = document.body.className;
    if (btnTheme) { btnTheme.click(); await new Promise(r => setTimeout(r, 80)); }
    interactions.themeToggled = themeBefore !== themeAfter;

    // Cone-SLAM badge check
    const slamBadge = document.getElementById('mapSlamBadge');
    interactions.slamBadgeText = slamBadge && !slamBadge.hidden ? slamBadge.textContent.trim() : '';

    // Auto-process upload checkboxes (checked by default & synced)
    const chkA = document.getElementById('chkAutoProcess');
    const chkE = document.getElementById('chkEmptyAutoProcess');
    interactions.autoProcessDefault = !!(chkA?.checked && chkE?.checked);
    if (chkA && chkE) {
      chkA.checked = false;
      chkA.dispatchEvent(new Event('change', { bubbles: true }));
      const syncedOff = chkE.checked === false;
      chkA.checked = true;
      chkA.dispatchEvent(new Event('change', { bubbles: true }));
      interactions.autoProcessSynced = syncedOff && chkE.checked === true;
    }

    // Ensure recorded Run B (non-_optimal) is selected for auto A vs B gate-sync checks
    const runBSel = document.getElementById('runBSelect');
    if (runBSel && (!runBSel.value || runBSel.value === '_optimal')) {
      const realOpt = [...runBSel.options].find(o => o.value && o.value !== '_optimal');
      if (realOpt) {
        runBSel.value = realOpt.value;
        runBSel.dispatchEvent(new Event('change', { bubbles: true }));
        await new Promise(r => setTimeout(r, 300));
      }
    }
    const singleBtn = document.querySelector('#videoLayoutPills button[data-layout="single"]');
    const activeLayout = () => document.querySelector('#videoLayoutPills button.active')?.dataset?.layout || '';

    // Heat Playbook + Auto Side-by-Side A vs B on Ghost Race Sync Gate checks (#77)
    const pbCards = document.querySelectorAll('#heatPlaybookList .playbook-card, #heatPlaybookList button');
    interactions.playbookItems = pbCards.length;
    if (singleBtn) { singleBtn.click(); await new Promise(r => setTimeout(r, 120)); }
    const ghostBtn = document.querySelector('#heatPlaybookList button[data-action="ghost"], #heatPlaybookList .btn-ghost-race, #heatPlaybookList button');
    if (ghostBtn) { ghostBtn.click(); await new Promise(r => setTimeout(r, 250)); }
    interactions.syncAfterGhostBtn = document.getElementById('compareSyncSelect')?.value || '';
    interactions.autoCompareAfterGhost = activeLayout() === 'compare' && document.querySelectorAll('#videoTiles video').length >= 2;

    if (singleBtn) { singleBtn.click(); await new Promise(r => setTimeout(r, 120)); }
    document.getElementById('btnSyncHere')?.click();
    await new Promise(r => setTimeout(r, 250));
    interactions.syncAfterPin = document.getElementById('compareSyncSelect')?.value || '';
    interactions.autoCompareAfterPin = activeLayout() === 'compare' && document.querySelectorAll('#videoTiles video').length >= 2;

    if (singleBtn) { singleBtn.click(); await new Promise(r => setTimeout(r, 120)); }
    const syncSel = document.getElementById('compareSyncSelect');
    if (syncSel) {
      const segOpt = [...syncSel.options].find(o => o.value.startsWith('seg:'));
      if (segOpt) {
        syncSel.value = segOpt.value;
        syncSel.dispatchEvent(new Event('change', { bubbles: true }));
        await new Promise(r => setTimeout(r, 250));
      }
    }
    interactions.autoCompareAfterDropdown = activeLayout() === 'compare' && document.querySelectorAll('#videoTiles video').length >= 2;
    interactions.compareVideos = document.querySelectorAll('#videoTiles video').length;

    const btnUnits = document.getElementById('btnUnits');
    const unitBefore = btnUnits?.textContent?.trim();
    if (btnUnits) { btnUnits.click(); await new Promise(r => setTimeout(r, 80)); }
    const unitAfter = btnUnits?.textContent?.trim();
    if (btnUnits) { btnUnits.click(); await new Promise(r => setTimeout(r, 80)); }
    interactions.unitsToggled = unitBefore !== unitAfter;

    if (singleBtn) { singleBtn.click(); await new Promise(r => setTimeout(r, 150)); }

    // Switch to second event (e.g. BacktoSchool <-> Salem TestnTune) and verify clean load
    const evSel = document.getElementById('eventSelect');
    interactions.eventCount = evSel ? evSel.options.length : 0;
    if (evSel && evSel.options.length >= 2) {
      const otherIdx = evSel.selectedIndex === 0 ? 1 : 0;
      evSel.selectedIndex = otherIdx;
      evSel.dispatchEvent(new Event('change', { bubbles: true }));
      await new Promise(r => setTimeout(r, 900));
      interactions.switchedEvent = evSel.options[otherIdx].textContent.trim();
      interactions.switchedRunATime = document.getElementById('kpiRunATime')?.textContent?.trim() || '';
    }

    return { title: document.title, bodyLen: document.body.innerText.length, kpis, canvases, videoStats, interactions };
  })()`);

  ws.close();
  console.log(JSON.stringify({ boot, domStats, exceptions, consoleErrors, httpErrors }));
}

main().catch(err => { console.error(err); process.exit(1); });
"""


def run_browser_stage_checks(suite: SuiteRunner) -> None:
    browser = _find_browser()
    if browser is None:
        suite.check("browser", "Headless browser availability", lambda: (_ for _ in ()).throw(RuntimeError("No Chrome/Edge found")))
        return

    httpd, base_url = _start_test_server(REPO_ROOT)
    cdp_port = _find_free_port()
    with tempfile.TemporaryDirectory(prefix="raceapp_cdp_", ignore_cleanup_errors=True) as profile_dir:
        proc = subprocess.Popen(
            [
                str(browser),
                "--headless=new",
                "--disable-gpu",
                "--no-sandbox",
                "--autoplay-policy=no-user-gesture-required",
                f"--remote-debugging-port={cdp_port}",
                "--remote-allow-origins=*",
                f"--user-data-dir={profile_dir}",
                "about:blank",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            def check_headless_ui() -> dict[str, Any]:
                p = subprocess.run(
                    ["node", "-e", CDP_NODE_SCRIPT, str(cdp_port), base_url],
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                if p.returncode != 0:
                    raise RuntimeError(f"CDP script failed (rc={p.returncode}): {p.stderr.strip() or p.stdout.strip()}")
                data = json.loads(p.stdout.strip().splitlines()[-1])
                assert not data["exceptions"], f"Uncaught JS exceptions: {data['exceptions']}"
                assert not data["consoleErrors"], f"Console errors: {data['consoleErrors']}"
                assert not data["httpErrors"], f"HTTP >=400 errors: {data['httpErrors']}"
                canvases = data["domStats"]["canvases"]
                drawn = [c for c in canvases if c["w"] > 50 and c["h"] > 50 and c["nonUniformSamples"] > 10]
                assert len(drawn) >= 2, f"Expected >=2 non-blank rendered canvases, got {canvases}"
                vids = data["domStats"]["videoStats"]
                loaded_vids = [v for v in vids if v["readyState"] >= 1 and v["videoWidth"] > 0 and not v["error"]]
                has_any_raw = any(_has_raw_mp4s(d) for d in (TESTNTUNE_DIR, BACKTOSCHOOL_DIR, CRAZYTAXIWAY_DIR))
                if has_any_raw:
                    assert len(loaded_vids) >= 1, f"Expected >=1 loaded <video> over HTTP 206, got {vids}"
                inter = data["domStats"].get("interactions") or {}
                assert inter.get("cmdTIgnored"), f"macOS Cmd+T hijacked theme shortcut: {inter}"
                assert inter.get("themeToggled"), f"Daylight theme toggle failed: {inter}"
                assert inter.get("unitsToggled"), f"Units toggle failed: {inter}"
                assert inter.get("playbookItems", 0) >= 2, f"Heat Playbook did not render items: {inter}"
                assert "Cone-SLAM" in (inter.get("slamBadgeText") or ""), f"Missing Cone-SLAM badge: {inter}"
                tc = inter.get("trendsCanvas") or {}
                assert tc.get("w", 0) > 250 and tc.get("h", 0) > 120 and tc.get("nonUniformSamples", 0) > 20, (
                    f"Session Health #sessionTrendsCanvas blank or too small: {tc}"
                )
                assert inter.get("trendsAlerts", 0) >= 1, f"Session Health alerts missing: {inter}"
                assert inter.get("autoProcessDefault") and inter.get("autoProcessSynced"), (
                    f"Auto-process upload checkboxes missing or out of sync: {inter}"
                )
                assert inter.get("autoCompareAfterGhost"), f"Ghost Race Corner did not auto-switch to A vs B compare: {inter}"
                assert inter.get("autoCompareAfterPin"), f"Pin Sync Here did not auto-switch to A vs B compare: {inter}"
                assert inter.get("autoCompareAfterDropdown"), f"Ghost sync dropdown did not auto-switch to A vs B compare: {inter}"
                assert inter.get("syncAfterPin") == "custom", f"Pin Sync Here did not activate custom sync: {inter}"
                assert inter.get("compareVideos", 0) >= 2, f"A vs B compare layout expected >=2 videos, got {inter}"
                assert inter.get("eventCount", 0) >= 2 and inter.get("switchedRunATime") not in ("", "—"), (
                    f"Event switch check failed: {inter}"
                )
                vid_note = (
                    f"video {loaded_vids[0]['videoWidth']}x{loaded_vids[0]['videoHeight']}"
                    if loaded_vids
                    else "video=demo-no-raw"
                )
                return {
                    "_summary": (
                        f"0 JS/console/HTTP errors; {len(drawn)}/{len(canvases)} non-blank canvases + SessionTrends({tc['w']}x{tc['h']}, {inter['trendsAlerts']} alerts); "
                        f"{vid_note} + auto A/B({inter['compareVideos']}v on 3 triggers); "
                        f"Ghost Sync ({inter.get('syncAfterGhostBtn')}->{inter.get('syncAfterPin')}) + AutoProcess + Playbook + Cmd+T safe + event switch OK"
                    ),
                    "kpis": data["domStats"].get("kpis"),
                    "canvases": canvases,
                    "videos": vids,
                    "interactions": inter,
                }

            suite.check("browser", f"Headless {browser.stem} DOM, Canvas 2D & HTTP 206 video check", check_headless_ui)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            httpd.shutdown()
            httpd.server_close()


# ---------------------------------------------------------------------------
# Stage 7: 1-Click MP4 Video Export E2E (POST /export-video -> SSE -> HTTP 206 -> FFmpeg decode)
# ---------------------------------------------------------------------------

def _check_mp4_valid_faststart(mp4_path: Path) -> dict[str, Any]:
    """Verify H.264 yuv420p even dims, +faststart (moov before mdat), and 0-error full decode."""
    assert mp4_path.is_file() and mp4_path.stat().st_size > 50_000, f"Invalid MP4 file: {mp4_path}"
    # Check top-level box order for +faststart (moov before mdat)
    import struct
    moov_pos = mdat_pos = None
    with mp4_path.open("rb") as fp:
        size_total = mp4_path.stat().st_size
        pos = 0
        while pos + 8 <= size_total:
            fp.seek(pos)
            hdr = fp.read(8)
            if len(hdr) < 8:
                break
            bsize, btype = struct.unpack(">I4s", hdr)
            if bsize == 1:
                ext = fp.read(8)
                bsize = struct.unpack(">Q", ext)[0]
            elif bsize == 0:
                bsize = size_total - pos
            if btype == b"moov" and moov_pos is None:
                moov_pos = pos
            elif btype == b"mdat" and mdat_pos is None:
                mdat_pos = pos
            if bsize < 8:
                break
            pos += bsize
    assert moov_pos is not None and mdat_pos is not None, f"Missing moov/mdat in {mp4_path.name}"
    assert moov_pos < mdat_pos, f"MP4 missing +faststart (moov@{moov_pos} > mdat@{mdat_pos})"

    # Locate ffmpeg & ffprobe
    import imageio_ffmpeg
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    fp_exe = _find_ffprobe()

    width = height = 0
    codec = pix_fmt = ""
    duration_s = 0.0
    fps_val = 0.0
    bit_rate_kbps = 0.0
    if fp_exe:
        raw = subprocess.check_output(
            [fp_exe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_name,pix_fmt,width,height,r_frame_rate,avg_frame_rate:format=duration,bit_rate",
             "-of", "json", str(mp4_path)],
            text=True,
            timeout=20,
        )
        info = json.loads(raw)
        st = info["streams"][0]
        codec = str(st.get("codec_name", ""))
        pix_fmt = str(st.get("pix_fmt", ""))
        width = int(st.get("width", 0))
        height = int(st.get("height", 0))
        duration_s = float(info["format"]["duration"])
        bit_rate_kbps = float(info["format"].get("bit_rate", 0.0)) / 1000.0
        rate_str = str(st.get("r_frame_rate") or st.get("avg_frame_rate") or "0/1")
        if "/" in rate_str:
            num, den = rate_str.split("/", 1)
            fps_val = float(num) / max(float(den), 1e-9)
        else:
            fps_val = float(rate_str)
        assert codec == "h264", f"Expected h264 codec, got {codec}"
        assert pix_fmt == "yuv420p", f"Expected yuv420p pix_fmt, got {pix_fmt}"
        assert width > 0 and height > 0 and width % 2 == 0 and height % 2 == 0, f"Bad dims {width}x{height}"
        assert duration_s >= 1.5, f"Exported MP4 too short: {duration_s:.2f}s"

    # Full zero-error decode
    dec = subprocess.run(
        [ff, "-v", "error", "-xerror", "-i", str(mp4_path), "-f", "null", "-"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert dec.returncode == 0 and not dec.stderr.strip(), (
        f"FFmpeg decode failed (rc={dec.returncode}): {dec.stderr.strip()}"
    )
    return {
        "size_bytes": mp4_path.stat().st_size,
        "codec": codec or "h264",
        "pix_fmt": pix_fmt or "yuv420p",
        "width": width,
        "height": height,
        "fps": round(fps_val, 2),
        "bit_rate_kbps": round(bit_rate_kbps, 1),
        "duration_s": round(duration_s, 2),
        "faststart": True,
    }


def run_video_stage_checks(suite: SuiteRunner) -> None:
    httpd, base_url = _start_test_server(REPO_ROOT)
    created_files: list[Path] = []
    try:
        def _run_export_e2e(event_dir: Path, event_slug: str, payload: dict[str, Any]) -> dict[str, Any]:
            q_eid = urllib.parse.quote(event_slug, safe="")
            exports_dir = event_dir / "processed/raceapp/exports"
            before_files = set(exports_dir.glob("*.mp4")) if exports_dir.is_dir() else set()

            st, _, body = _http_req(
                base_url, "POST", f"/api/events/{q_eid}/export-video",
                body=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                timeout=30.0,
            )
            assert st in (200, 202), f"POST /export-video failed: {st} {body!r}"
            job_id = json.loads(body)["job_id"]

            sse_events = []
            with urllib.request.urlopen(f"{base_url}/api/jobs/{job_id}/events", timeout=180) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if line.startswith("data:"):
                        ev = json.loads(line[5:].strip())
                        sse_events.append(ev)
                        ev_type = ev.get("type") or ev.get("status") or ev.get("stage")
                        if ev_type in ("done", "completed", "complete", "error", "failed"):
                            break
            assert sse_events, "No SSE events received for export-video"
            last = sse_events[-1]
            assert last.get("type") != "error" and last.get("status") != "error", f"Video export job failed: {last}"
            res = last.get("result") or last
            fname = res.get("filename")
            assert fname and str(fname).endswith(".mp4"), f"Missing filename in SSE done payload: {last}"

            out_mp4 = exports_dir / fname
            if out_mp4 not in before_files:
                created_files.append(out_mp4)

            # Verify GET /exports lists the file
            st_l, _, lb = _http_req(base_url, "GET", f"/api/events/{q_eid}/exports")
            assert st_l == 200, f"GET /exports returned {st_l}"
            listed = [x["filename"] for x in json.loads(lb).get("exports", [])]
            assert fname in listed, f"{fname} not listed in /exports: {listed}"

            # Verify HTTP 206 streaming + ?download=1 Content-Disposition
            exp_url = f"/api/events/{q_eid}/exports/{urllib.parse.quote(fname, safe='')}"
            st_r, h_r, b_r = _http_req(base_url, "GET", exp_url, headers={"Range": "bytes=0-16383"})
            assert st_r == 206 and len(b_r) == 16384 and "video/mp4" in h_r.get("content-type", ""), (
                f"HTTP 206 export stream failed: st={st_r}, len={len(b_r)}, hdrs={h_r}"
            )
            st_d, h_d, _ = _http_req(base_url, "HEAD", f"{exp_url}?download=1")
            assert st_d == 200 and "attachment" in h_d.get("content-disposition", "").lower(), (
                f"?download=1 missing attachment header: st={st_d}, hdrs={h_d}"
            )

            qa = _check_mp4_valid_faststart(out_mp4)
            return {
                "_summary": (
                    f"{payload['layout']} {qa['width']}x{qa['height']} {qa['codec']}/{qa['pix_fmt']} "
                    f"dur={qa['duration_s']}s size={qa['size_bytes']/1e6:.2f}MB +faststart 0-err decode SSE({len(sse_events)}) OK"
                ),
                **qa,
                "sse_events": len(sse_events),
                "filename": fname,
            }

        def check_testntune_three_views() -> dict[str, Any]:
            eb = _load_json_strict(TESTNTUNE_DIR / "processed/raceapp/event_bundle.json")
            best_id = eb["theoretical_optimal"]["best_clean_run_id"]
            seg_id = eb["segments"][2]["id"]  # S3 Hard L/R Chicane (~6s)
            # Also confirm invalid quality is rejected with HTTP 400
            st_bad, _, _ = _http_req(
                base_url, "POST", "/api/events/salem-testntune/export-video",
                body=json.dumps({"run_id": best_id, "layout": "three_views", "quality": "bogus_8k"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            assert st_bad == 400, f"Expected 400 for invalid quality, got {st_bad}"
            return _run_export_e2e(
                TESTNTUNE_DIR,
                "salem-testntune",
                {
                    "run_id": best_id,
                    "layout": "three_views",
                    "quality": "fast_720p",
                    "side_cameras": "auto",
                    "units": "imperial",
                    "segment_id": seg_id,
                    "include_maps": True,
                    "fps": 30,
                },
            )

        def check_testntune_compare_ab() -> dict[str, Any]:
            eb = _load_json_strict(TESTNTUNE_DIR / "processed/raceapp/event_bundle.json")
            best_id = eb["theoretical_optimal"]["best_clean_run_id"]
            other_id = next(r["id"] for r in eb["runs"] if r["id"] != best_id and not r.get("is_partial"))
            seg = eb["segments"][2]
            return _run_export_e2e(
                TESTNTUNE_DIR,
                "salem-testntune",
                {
                    "run_id": other_id,
                    "compare_run_id": best_id,
                    "layout": "compare_ab",
                    "quality": "fast_720p",
                    "compare_sync": "ghost",
                    "sync_gate_m": float(seg["start_m"]),
                    "units": "metric",
                    "segment_id": seg["id"],
                    "include_maps": True,
                    "fps": 30,
                },
            )

        if _has_raw_mp4s(TESTNTUNE_DIR):
            suite.check("video", "Export MP4 E2E: Salem TestnTune three_views + maps (SSE + HTTP 206 + FFmpeg 0-err)", check_testntune_three_views)
            suite.check("video", "Export MP4 E2E: Salem TestnTune compare_ab Ghost Race (SSE + HTTP 206 + FFmpeg 0-err)", check_testntune_compare_ab)
        else:
            suite.skip("video", "Export MP4 E2E: Salem TestnTune three_views + maps", "local raw/ MP4s not present")
            suite.skip("video", "Export MP4 E2E: Salem TestnTune compare_ab Ghost Race", "local raw/ MP4s not present")
        if _has_raw_mp4s(CRAZYTAXIWAY_DIR) and (CRAZYTAXIWAY_DIR / "processed/raceapp/event_bundle.json").exists():
            def check_crazytaxiway_three_views() -> dict[str, Any]:
                eb = _load_json_strict(CRAZYTAXIWAY_DIR / "processed/raceapp/event_bundle.json")
                best_id = eb["theoretical_optimal"]["best_clean_run_id"]
                seg_id = eb["segments"][4]["id"]  # S5 Right Turnaround
                return _run_export_e2e(
                    CRAZYTAXIWAY_DIR,
                    "crazytaxiway",
                    {
                        "run_id": best_id,
                        "layout": "three_views",
                        "quality": "fast_720p",
                        "side_cameras": "auto",
                        "units": "imperial",
                        "segment_id": seg_id,
                        "include_maps": True,
                        "fps": 30,
                    },
                )
            suite.check("video", "Export MP4 E2E: CrazyTaxiway three_views (SSE + HTTP 206 + FFmpeg 0-err)", check_crazytaxiway_three_views)

            master_files = [
                "run_08_three_views_imperial.mp4",
                "run_10_three_views_imperial.mp4",
            ]
            exports_dir_ct = CRAZYTAXIWAY_DIR / "processed/raceapp/exports"
            if all((exports_dir_ct / fn).is_file() for fn in master_files):
                def check_crazytaxiway_master_29k() -> dict[str, Any]:
                    info_map = {}
                    for fn in master_files:
                        mp4 = exports_dir_ct / fn
                        qa = _check_mp4_valid_faststart(mp4)
                        assert qa["width"] == 2896 and qa["height"] == 1628, (
                            f"{fn}: expected 2896x1628 2.9K master, got {qa['width']}x{qa['height']}"
                        )
                        assert abs(qa["fps"] - 36.0) < 0.1, f"{fn}: expected 36 fps, got {qa['fps']}"
                        assert qa["duration_s"] >= 50.0, f"{fn}: expected full-run >=50s, got {qa['duration_s']}s"
                        info_map[fn] = qa
                    sizes_mb = [round(v["size_bytes"] / 1e6, 1) for v in info_map.values()]
                    rates = [round(v["bit_rate_kbps"] / 1000.0, 1) for v in info_map.values()]
                    return {
                        "_summary": (
                            f"{len(master_files)}/{len(master_files)} MPH master MP4s verified 2896x1628 @ 36fps "
                            f"h264/yuv420p +faststart 0-err decode (sizes={sizes_mb} MB, bitrates={rates} Mbps)"
                        ),
                        "files": info_map,
                    }
                suite.check("video", "CrazyTaxiway 2x 2.9K Native Master MPH MP4s (2896x1628 @ 36fps)", check_crazytaxiway_master_29k)
    finally:
        httpd.shutdown()
        httpd.server_close()
        for fp in created_files:
            try:
                fp.unlink(missing_ok=True)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Stage 8: Joint Visual-Inertial Cone-SLAM Bundle Adjustment & Re-Timing QA
# ---------------------------------------------------------------------------

def _measure_world_vs_sidecam_clearance(out_dir: Path, mf: dict[str, Any]) -> tuple[int, float, float, float]:
    """Compare Cone-SLAM world OBB vs side-cam clearance (both cone_map QA and independent pre-vs-post check)."""
    cm = _load_json_strict(out_dir / "cone_map.json")
    wsc_qa = (cm.get("calibration") or {}).get("qa", {}).get("world_vs_sidecam") or {}
    qa_n = int(wsc_qa.get("matched_pairs", 0))
    qa_med = float(wsc_qa.get("median_abs_err_m", float("nan")))

    ref = _load_json_strict(out_dir / "course_reference.json")
    ref_s = np.asarray(ref["s_m"], dtype=float)
    ref_e = np.asarray(ref["east_m"], dtype=float)
    ref_n = np.asarray(ref["north_m"], dtype=float)
    ref_h = np.asarray(ref["heading_rad"], dtype=float)
    cones_by_id = {c["id"]: (float(c["x"]), float(c["y"])) for c in cm.get("cones", [])}

    diffs_pre: list[float] = []
    diffs_post: list[float] = []
    half_len, half_wid, cone_rad = 2.360, 0.9245, 0.175
    for r in mf.get("runs", []):
        cp = out_dir / "clearances" / f"{r['run_id']}.json"
        tp = out_dir / "trajectories" / f"{r['run_id']}.npz"
        if not cp.is_file() or not tp.is_file():
            continue
        cl = _load_json_strict(cp)
        tr = np.load(tp)
        e, n, h = tr["east_m"], tr["north_m"], tr["heading_rad"]
        ge, gn, gh = tr["gps_east_m"], tr["gps_north_m"], tr["gps_heading_rad"]
        lat_g = tr["lat_g"]
        dx_r = e[:, None] - ref_e[None, :]
        dy_r = n[:, None] - ref_n[None, :]
        score = dx_r * dx_r + dy_r * dy_r + np.where(np.cos(h[:, None] - ref_h[None, :]) > 0.25, 0.0, 225.0)
        s_tr = ref_s[np.argmin(score, axis=1)]
        for sv in cl.get("side_cam_verified", []):
            cid = sv.get("cone_id")
            if cid not in cones_by_id:
                continue
            cx, cy = cones_by_id[cid]
            sm = float(sv["s_m"])
            win = np.flatnonzero(np.abs(s_tr - sm) <= 8.0)
            if len(win) == 0:
                continue
            for arr_e, arr_n, arr_h, bucket in ((ge, gn, gh, diffs_pre), (e, n, h, diffs_post)):
                d2 = (cx - arr_e[win]) ** 2 + (cy - arr_n[win]) ** 2
                k = int(win[int(np.argmin(d2))])
                ch = float(arr_h[k]) + float(np.clip(-0.032 * lat_g[k], -0.10, 0.10))
                sh, csh = math.sin(ch), math.cos(ch)
                xb = float(cx - arr_e[k]) * sh + float(cy - arr_n[k]) * csh
                yb = float(cx - arr_e[k]) * csh - float(cy - arr_n[k]) * sh
                odx = abs(xb) - half_len
                ody = abs(yb) - half_wid
                raw_d = 0.0 if (odx <= 0.0 and ody <= 0.0) else math.hypot(max(odx, 0.0), max(ody, 0.0))
                bucket.append(abs(max(0.0, raw_d - cone_rad) - float(sv["clearance_m"])))
    indep_pre = float(median(diffs_pre)) if diffs_pre else float("nan")
    indep_post = float(median(diffs_post)) if diffs_post else float("nan")
    return qa_n, qa_med, indep_pre, indep_post


def run_slam_stage_checks(suite: SuiteRunner) -> None:
    def _verify_event_slam(
        event_dir: Path,
        *,
        pre_world_sidecam_med_m: float,
    ) -> dict[str, Any]:
        out = event_dir / "processed/raceapp"
        obs = _load_json_strict(out / "cone_observations.json")
        rep = _load_json_strict(out / "cone_slam_report.json")
        mf = _load_json_strict(out / "runs_manifest.json")
        qa = rep["qa"]

        # 1. cone_observations.json contract
        assert obs.get("version") == 1, f"Expected cone_observations version=1, got {obs.get('version')}"
        obs_runs = obs.get("runs") or {}
        all_obs = [o for lst in obs_runs.values() for o in lst]
        side_obs = [o for o in all_obs if o.get("is_side_cam")]
        assert len(all_obs) >= 100 and len(side_obs) >= 20, (
            f"Too few cone observations: total={len(all_obs)}, side={len(side_obs)}"
        )
        for o in all_obs[:50]:
            assert math.isfinite(float(o["x_b_m"])) and math.isfinite(float(o["y_b_m"]))
            assert float(o["sigma_x_m"]) > 0 and float(o["sigma_y_m"]) > 0 and float(o["weight"]) > 0

        # 2. Cone-SLAM QA metrics strictly improve
        assert qa.get("status") == "locked", f"Cone-SLAM not locked: {qa}"
        assert qa.get("vision_refresh") == "ok", f"Cone-SLAM vision refresh not ok: {qa}"
        assert float(qa["heldout_reproj_after_m"]) < float(qa["heldout_reproj_before_m"]), (
            f"Held-out reproj did not improve: {qa['heldout_reproj_before_m']} -> {qa['heldout_reproj_after_m']}"
        )
        assert float(qa["cone_scatter_after_m"]) < float(qa["cone_scatter_before_m"]), (
            f"Cone scatter did not improve: {qa['cone_scatter_before_m']} -> {qa['cone_scatter_after_m']}"
        )
        assert float(qa["side_cam_lat_after_m"]) < float(qa["side_cam_lat_before_m"]), (
            f"Side-cam lat err did not improve: {qa['side_cam_lat_before_m']} -> {qa['side_cam_lat_after_m']}"
        )
        assert float(qa["max_kinematic_step_err_m"]) < 0.03, (
            f"Cone-SLAM kinematic step err {qa['max_kinematic_step_err_m']}m >= 0.03m"
        )

        # 3. Independently check every .npz trajectory preserves gps_* prior & kinematic smoothness < 0.03m
        max_step = 0.0
        max_shift = 0.0
        for r in mf["runs"]:
            d = np.load(out / "trajectories" / f"{r['run_id']}.npz")
            for k in ("gps_east_m", "gps_north_m", "gps_heading_rad"):
                assert k in d, f"{r['run_id']}: missing Stage-1 prior column {k}"
                assert np.all(np.isfinite(d[k])), f"{r['run_id']}: non-finite in {k}"
            shift = np.hypot(d["east_m"] - d["gps_east_m"], d["north_m"] - d["gps_north_m"])
            max_shift = max(max_shift, float(np.max(shift)))
            t = d["t_s"]
            cont = d["is_gap_after"][:-1] == 0
            dt = np.diff(t)[cont]
            de, dn = np.diff(d["east_m"])[cont], np.diff(d["north_m"])[cont]
            vm = 0.5 * (d["speed_mps"][:-1][cont] + d["speed_mps"][1:][cont])
            pm = 0.5 * (d["heading_rad"][:-1][cont] + d["heading_rad"][1:][cont])
            max_step = max(max_step, float(np.max(np.hypot(de - vm * dt * np.sin(pm), dn - vm * dt * np.cos(pm)))))
        assert max_shift > 0.05, f"Cone-SLAM did not meaningfully adjust poses (max shift {max_shift:.4f}m)"
        assert max_step < 0.03, f"Independent kinematic step err {max_step:.4f}m >= 0.03m"

        # 4. World-OBB vs GPS-free side-cam clearance agreement (apples-to-apples QA + independent pre-vs-post check)
        n_pairs, wsc_med, indep_pre, indep_post = _measure_world_vs_sidecam_clearance(out, mf)
        assert n_pairs >= 15, f"Too few world-vs-sidecam pairs: {n_pairs}"
        assert wsc_med < pre_world_sidecam_med_m, (
            f"world_vs_sidecam med {wsc_med:.3f}m did not beat pre-SLAM {pre_world_sidecam_med_m:.3f}m"
        )
        if len(mf["runs"]) >= 3:
            assert indep_post < indep_pre, (
                f"Independent post-SLAM OBB vs side-cam ({indep_post:.3f}m) did not beat pre-SLAM ({indep_pre:.3f}m)"
            )

        return {
            "_summary": (
                f"heldout {qa['heldout_reproj_before_m']:.2f}->{qa['heldout_reproj_after_m']:.2f}m, "
                f"scatter {qa['cone_scatter_before_m']:.2f}->{qa['cone_scatter_after_m']:.2f}m, "
                f"world-vs-sidecam={wsc_med:.3f}m (<{pre_world_sidecam_med_m:.3f}m, n={n_pairs}), "
                f"kin_step={max_step:.4f}m"
            ),
            "qa": qa,
            "indep_max_step_m": max_step,
            "world_vs_sidecam_med_m": wsc_med,
            "indep_pre_med_m": indep_pre,
            "indep_post_med_m": indep_post,
        }

    def check_cone_slam_idempotency() -> dict[str, Any]:
        from raceapp.telemetry import run_cone_slam_stage
        src_ra = BACKTOSCHOOL_DIR / "processed/raceapp"
        with tempfile.TemporaryDirectory(prefix="raceapp_slam_idem_") as td:
            ev = Path(td) / "backtoschool_idem"
            dst_ra = ev / "processed/raceapp"
            shutil.copytree(src_ra, dst_ra)
            if (BACKTOSCHOOL_DIR / "configs").is_dir():
                shutil.copytree(BACKTOSCHOOL_DIR / "configs", ev / "configs")
            run_cone_slam_stage(ev)
            rep1 = _load_json_strict(dst_ra / "cone_slam_report.json")
            trajs1 = {p.name: dict(np.load(p)) for p in sorted((dst_ra / "trajectories").glob("*.npz"))}

            run_cone_slam_stage(ev)
            rep2 = _load_json_strict(dst_ra / "cone_slam_report.json")
            trajs2 = {p.name: dict(np.load(p)) for p in sorted((dst_ra / "trajectories").glob("*.npz"))}

            max_pos_diff = 0.0
            max_hdg_diff = 0.0
            for name, d1 in trajs1.items():
                d2 = trajs2[name]
                assert np.array_equal(d1["gps_east_m"], d2["gps_east_m"]), f"{name}: gps_east_m mutated on pass 2!"
                assert np.array_equal(d1["gps_north_m"], d2["gps_north_m"]), f"{name}: gps_north_m mutated on pass 2!"
                max_pos_diff = max(
                    max_pos_diff,
                    float(np.max(np.abs(d1["east_m"] - d2["east_m"]))),
                    float(np.max(np.abs(d1["north_m"] - d2["north_m"]))),
                )
                max_hdg_diff = max(max_hdg_diff, float(np.max(np.abs(d1["heading_rad"] - d2["heading_rad"]))))
            assert max_pos_diff < 1e-6 and max_hdg_diff < 1e-6, (
                f"Cone-SLAM not idempotent: pos_diff={max_pos_diff:.2e}m, hdg_diff={max_hdg_diff:.2e}rad"
            )
            qa1 = {k: v for k, v in rep1["qa"].items() if k != "elapsed_s"}
            qa2 = {k: v for k, v in rep2["qa"].items() if k != "elapsed_s"}
            assert qa1 == qa2, f"Cone-SLAM QA changed on pass 2: {qa1} != {qa2}"
            return {"_summary": f"2-pass idempotency exact: pos_diff={max_pos_diff:.1e}m, hdg_diff={max_hdg_diff:.1e}rad, gps prior immutable"}

    def check_race_day_heat1_heat2_and_gate_tune() -> dict[str, Any]:
        """Verify Phase 5 official 4-stage workflow: Cold Heat-1 -> Incremental Heat-2 -> Fast Gate-Tune preserving Cone-SLAM lock."""
        from raceapp.pipeline import run_pipeline

        cams = ("front", "left_repeater", "right_repeater", "back")
        heat1_stamps = ("2026-11-15_15-16-44", "2026-11-15_15-17-45")  # Run 10
        heat2_stamps = ("2026-11-15_15-12-27", "2026-11-15_15-13-27")  # Run 9

        with tempfile.TemporaryDirectory(prefix="raceapp_raceday_") as td:
            ev = Path(td) / "raceday_workflow_test"
            for st in heat1_stamps:
                for cam in cams:
                    src = TESTNTUNE_DIR / "raw/by_date/2026-11-15" / cam / f"{st}-{cam}.mp4"
                    _link_or_copy(src, ev / "raw" / src.name)

            # 1. Cold Heat-1 (N=1) official 4-stage run
            t0 = time.perf_counter()
            res1 = run_pipeline(ev, mode="full")
            dt1 = time.perf_counter() - t0
            st1 = res1.get("stage_timings_s") or {}
            for k in ("telemetry", "vision", "cone_slam", "analytics", "total"):
                assert k in st1, f"Heat-1 missing stage_timings_s.{k}: {res1}"
            lrt1 = _load_json_strict(ev / "processed/raceapp/last_run_timings.json")
            assert "stage_timings_s" in lrt1 or "total" in lrt1, f"Invalid last_run_timings.json: {lrt1}"
            eb1 = _load_json_strict(ev / "processed/raceapp/event_bundle.json")
            assert len(eb1["runs"]) == 1, f"Heat-1 expected 1 run, got {len(eb1['runs'])}"
            assert len(eb1.get("cones", [])) >= 10, f"Heat-1 expected >=10 cones, got {len(eb1.get('cones', []))}"
            assert abs(float((eb1.get("event_grip_envelope") or {}).get("g_filter_window_s") or 0.0) - 0.25) < 1e-6

            # 2. Incremental Heat-2 (+1 new run -> N=2) full 4-stage run
            for st in heat2_stamps:
                for cam in cams:
                    src = TESTNTUNE_DIR / "raw/by_date/2026-11-15" / cam / f"{st}-{cam}.mp4"
                    _link_or_copy(src, ev / "raw" / src.name)
            t1 = time.perf_counter()
            res2 = run_pipeline(ev, mode="full")
            dt2 = time.perf_counter() - t1
            st2 = res2.get("stage_timings_s") or {}
            eb2 = _load_json_strict(ev / "processed/raceapp/event_bundle.json")
            assert len(eb2["runs"]) == 2, f"Heat-2 expected 2 runs, got {len(eb2['runs'])}"
            cqa2 = eb2.get("cone_slam_qa") or {}
            assert cqa2.get("status") == "locked", f"Heat-2 Cone-SLAM did not lock on N=2 runs: {cqa2}"

            # 3. Gate-Tune Fast Recompute (mode="fast"): skips video vision, preserves Cone-SLAM lock!
            cfg_dir = ev / "configs"
            cfg_dir.mkdir(parents=True, exist_ok=True)
            sg = dict(eb2["course"]["start_gate"])
            fg = dict(eb2["course"]["finish_gate"])
            sg["east_m"] = float(sg["east_m"]) - 1.0
            (cfg_dir / "course_gates.json").write_text(
                json.dumps({"start_gate": sg, "finish_gate": fg}, indent=2),
                encoding="utf-8",
            )
            t2 = time.perf_counter()
            res3 = run_pipeline(ev, mode="fast")
            dt3 = time.perf_counter() - t2
            st3 = res3.get("stage_timings_s") or {}
            assert st3.get("vision") is None, f"Gate-Tune fast mode did not skip vision: {st3}"
            assert dt3 < 6.0, f"Gate-Tune fast recompute took {dt3:.2f}s >= 6.0s"
            eb3 = _load_json_strict(ev / "processed/raceapp/event_bundle.json")
            cqa3 = eb3.get("cone_slam_qa") or {}
            assert cqa3.get("status") == "locked", f"Gate-Tune fast recompute dropped Cone-SLAM lock: {cqa3}"

            return {
                "_summary": (
                    f"Heat-1 N=1 cold={dt1:.2f}s (tel={st1['telemetry']:.2f} vis={st1['vision']:.2f} an={st1['analytics']:.2f}); "
                    f"Heat-2 +1 inc={dt2:.2f}s (tel={st2['telemetry']:.2f} vis={st2['vision']:.2f} slam={st2['cone_slam']:.2f} an={st2['analytics']:.2f}, Cone-SLAM locked); "
                    f"Gate-Tune fast={dt3:.2f}s (vis=skipped, slam={st3['cone_slam']:.2f}s, Cone-SLAM locked!)"
                ),
                "heat1_cold_s": round(dt1, 3),
                "heat1_stages_s": st1,
                "heat2_inc_s": round(dt2, 3),
                "heat2_stages_s": st2,
                "gate_tune_fast_s": round(dt3, 3),
                "gate_tune_stages_s": st3,
            }

    if (TESTNTUNE_DIR / "processed/raceapp/cone_slam_report.json").is_file() and (TESTNTUNE_DIR / "processed/raceapp/trajectories").is_dir():
        suite.check("slam", "Salem TestnTune Cone-SLAM BA (held-out, scatter, sidecam & step smoothness)",
                    lambda: _verify_event_slam(TESTNTUNE_DIR, pre_world_sidecam_med_m=0.528))
    else:
        suite.skip("slam", "Salem TestnTune Cone-SLAM BA", "local cone_slam_report.json / trajectories not present")
    if (BACKTOSCHOOL_DIR / "processed/raceapp/cone_slam_report.json").is_file() and (BACKTOSCHOOL_DIR / "processed/raceapp/trajectories").is_dir():
        suite.check("slam", "BacktoSchool Race 1 Cone-SLAM BA (held-out, scatter, sidecam & step smoothness)",
                    lambda: _verify_event_slam(BACKTOSCHOOL_DIR, pre_world_sidecam_med_m=0.364))
    else:
        suite.skip("slam", "BacktoSchool Race 1 Cone-SLAM BA", "local cone_slam_report.json / trajectories not present")
    if (CRAZYTAXIWAY_DIR / "processed/raceapp/cone_slam_report.json").is_file() and (CRAZYTAXIWAY_DIR / "processed/raceapp/trajectories").is_dir():
        suite.check("slam", "CrazyTaxiway Cone-SLAM BA (held-out, scatter, sidecam & step smoothness)",
                    lambda: _verify_event_slam(CRAZYTAXIWAY_DIR, pre_world_sidecam_med_m=0.464))
    else:
        suite.skip("slam", "CrazyTaxiway Cone-SLAM BA", "local cone_slam_report.json / trajectories not present")
    if (BACKTOSCHOOL_DIR / "processed/raceapp/cone_observations.json").is_file() and (BACKTOSCHOOL_DIR / "processed/raceapp/trajectories").is_dir():
        suite.check("slam", "Cone-SLAM 2-pass strict idempotency & Stage-1 prior immutability", check_cone_slam_idempotency)
    else:
        suite.skip("slam", "Cone-SLAM 2-pass strict idempotency", "local cone_observations.json / trajectories not present")
    if _has_raw_mp4s(TESTNTUNE_DIR):
        suite.check("slam", "Race-Day 4-Stage Workflow (Cold Heat-1 -> Incremental Heat-2 -> Fast Gate-Tune Lock)", check_race_day_heat1_heat2_and_gate_tune)
    else:
        suite.skip("slam", "Race-Day 4-Stage Workflow", "local raw/ MP4s not present")


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description="Verify Apex Hunter (`raceapp`) end-to-end against ground-truth benchmarks.")
    parser.add_argument(
        "--stage",
        choices=("telemetry", "vision", "slam", "analytics", "server", "browser", "video", "all"),
        default="all",
        help="Verification stage to run.",
    )
    parser.add_argument(
        "--run-pipeline",
        action="store_true",
        help="Force re-running telemetry/vision/analytics stages even if processed/raceapp outputs already exist.",
    )
    parser.add_argument("--json-out", type=Path, default=None, help="Optional path to write full JSON results.")
    args = parser.parse_args()

    suite = SuiteRunner()
    stages = (
        ["telemetry", "vision", "slam", "analytics", "server", "browser", "video"]
        if args.stage == "all"
        else [args.stage]
    )

    for st in stages:
        if st == "telemetry":
            run_telemetry_stage_checks(suite, force_run=args.run_pipeline)
        elif st == "vision":
            run_vision_stage_checks(suite, force_run=args.run_pipeline)
        elif st == "slam":
            run_slam_stage_checks(suite)
        elif st == "analytics":
            run_analytics_stage_checks(suite, force_run=args.run_pipeline)
        elif st == "server":
            run_server_stage_checks(suite)
        elif st == "browser":
            run_browser_stage_checks(suite)
        elif st == "video":
            run_video_stage_checks(suite)

    passed = sum(1 for r in suite.results if r.passed and not r.skipped)
    skipped = sum(1 for r in suite.results if r.skipped)
    failed = sum(1 for r in suite.results if not r.passed)
    skip_note = f", {skipped} skipped" if skipped else ""
    print(f"\n=== SUMMARY: {passed}/{len(suite.results) - skipped} checks passed{skip_note}, {failed} failed ===", flush=True)

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps([dataclasses.asdict(r) for r in suite.results], indent=2),
            encoding="utf-8",
        )
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
