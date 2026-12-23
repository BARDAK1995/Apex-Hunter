"""Run the stages of the reconstruction in order."""
from __future__ import annotations

import json
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable


ProgressCallback = Callable[[str, float, str], None]

_EVENT_LOCKS_GUARD = threading.Lock()
_EVENT_LOCKS: dict[str, threading.Lock] = {}


def get_event_lock(event_dir: Path) -> threading.Lock:
    key = str(event_dir.resolve()).lower()
    with _EVENT_LOCKS_GUARD:
        lock = _EVENT_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _EVENT_LOCKS[key] = lock
        return lock


def _load_stage(stage: str, attr: str):
    mod = __import__(f"raceapp.{stage}", fromlist=[attr])
    fn = getattr(mod, attr, None)
    if not callable(fn):
        raise RuntimeError(f"Stage raceapp.{stage}.{attr} is not available yet.")
    return fn


def run_pipeline(
    event_dir: str | Path,
    *,
    mode: str = "full",
    skip_vision: bool = False,
    fast_mode: bool = False,
    gate_overrides: dict[str, Any] | None = None,
    progress_cb: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Run telemetry -> vision -> cone_slam -> analytics pipeline synchronously for an event directory.

    Modes:
      - "full": telemetry -> vision -> cone_slam -> analytics (vision/cone_slam failures are warnings so analytics still lands)
      - "fast": telemetry -> cone_slam (if cone_observations.json exists) -> analytics (skips video-decoding vision; ideal for gate tuning)
      - "analytics_only": analytics only (ideal for official time / cone penalty / DNF edits)
      - "vision_only": vision -> cone_slam -> analytics
    """
    if mode not in ("full", "fast", "vision_only", "analytics_only"):
        raise ValueError(f"Unknown processing mode {mode!r}")
    event_path = Path(event_dir).resolve()
    if not event_path.is_dir():
        raise FileNotFoundError(f"Event directory not found: {event_path}")

    def emit(stage: str, pct: float, msg: str) -> None:
        if progress_cb is not None:
            try:
                progress_cb(stage, max(0.0, min(100.0, float(pct))), str(msg))
            except Exception:
                pass

    t0 = time.perf_counter()
    summary: dict[str, Any] = {
        "event_dir": str(event_path),
        "event_name": event_path.name,
        "mode": mode,
        "stages": {},
        "stage_timings_s": {
            "telemetry": None,
            "vision": None,
            "cone_slam": None,
            "analytics": None,
            "total": 0.0,
        },
        "warnings": [],
        "ok": False,
    }

    lock = get_event_lock(event_path)
    with lock:
        run_telemetry = mode in ("full", "fast")
        run_vision = (mode in ("full", "vision_only")) and not skip_vision
        run_cone_slam = (mode == "fast") or ((mode in ("full", "vision_only")) and not skip_vision)
        run_analytics = mode in ("full", "fast", "analytics_only", "vision_only")

        # Weight progress ranges cleanly across active stages
        if run_telemetry and run_vision and run_analytics:
            ranges = {
                "telemetry": (2.0, 32.0),
                "vision": (32.0, 68.0),
                "cone_slam": (68.0, 78.0),
                "analytics": (78.0, 99.0),
            }
        elif run_telemetry and run_analytics:
            ranges = {
                "telemetry": (2.0, 50.0),
                "cone_slam": (50.0, 74.0),
                "analytics": (74.0, 99.0),
            }
        elif run_vision and run_analytics:
            ranges = {
                "vision": (2.0, 58.0),
                "cone_slam": (58.0, 72.0),
                "analytics": (72.0, 99.0),
            }
        else:
            ranges = {"analytics": (5.0, 99.0)}

        def make_stage_cb(stage_name: str) -> Callable[..., None]:
            lo, hi = ranges.get(stage_name, (0.0, 100.0))

            def _cb(*args: Any, **kwargs: Any) -> None:
                # Tolerate (pct, msg) or (stage, pct, msg) or (frac, msg)
                if len(args) == 2:
                    raw_pct, msg = args
                elif len(args) >= 3:
                    raw_pct, msg = args[1], args[2]
                elif len(args) == 1:
                    raw_pct, msg = 0.5, str(args[0])
                else:
                    raw_pct = kwargs.get("progress", kwargs.get("pct", 0.0))
                    msg = kwargs.get("message", kwargs.get("msg", ""))
                try:
                    val = float(raw_pct)
                except (TypeError, ValueError):
                    val = 0.0
                # Accept either 0..1 fraction or 0..100 percent
                frac = val / 100.0 if val > 1.0 else max(0.0, val)
                mapped = lo + frac * (hi - lo)
                emit(stage_name, mapped, str(msg))

            return _cb

        if run_telemetry:
            st0 = time.perf_counter()
            emit("telemetry", ranges["telemetry"][0], "Extracting SEI telemetry, syncing cameras & fusing trajectories…")
            tel_fn = _load_stage("telemetry", "run_telemetry_stage")
            tel_res = tel_fn(event_path, progress_cb=make_stage_cb("telemetry"), gate_overrides=gate_overrides)
            tel_dt = round(time.perf_counter() - st0, 2)
            summary["stage_timings_s"]["telemetry"] = tel_dt
            summary["stages"]["telemetry"] = {
                "ok": True,
                "elapsed_s": tel_dt,
                "result": _compact_result(tel_res),
            }
            emit("telemetry", ranges["telemetry"][1], f"Telemetry & trajectory fusion complete ({tel_dt:.1f}s).")

        if run_vision:
            st0 = time.perf_counter()
            emit("vision", ranges["vision"][0], "Calibrating cameras, mapping cones & measuring car clearance…")
            try:
                vis_fn = _load_stage("vision", "run_vision_stage")
                vis_res = vis_fn(event_path, progress_cb=make_stage_cb("vision"), fast_mode=fast_mode)
                vis_dt = round(time.perf_counter() - st0, 2)
                summary["stage_timings_s"]["vision"] = vis_dt
                summary["stages"]["vision"] = {
                    "ok": True,
                    "elapsed_s": vis_dt,
                    "result": _compact_result(vis_res),
                }
                if vis_res.get("calibration", {}).get("qa", {}).get("status") == "no_active_runs":
                    run_cone_slam = False
                emit("vision", ranges["vision"][1], f"Cone mapping & clearance analysis complete ({vis_dt:.1f}s).")
            except Exception as exc:
                vis_dt = round(time.perf_counter() - st0, 2)
                summary["stage_timings_s"]["vision"] = vis_dt
                warn = f"Vision stage skipped/degraded: {exc}"
                summary["warnings"].append(warn)
                summary["stages"]["vision"] = {
                    "ok": False,
                    "elapsed_s": vis_dt,
                    "error": str(exc),
                }
                # A previous scan may be on disk even if this one never produced a single ray.
                run_cone_slam = False
                summary["stages"]["cone_slam"] = {"ok": False, "skipped": True, "reason": "vision failed"}
                emit("vision", ranges["vision"][1], f"Vision warning (continuing with telemetry analytics): {exc}")

        if run_cone_slam:
            obs_path = event_path / "processed" / "raceapp" / "cone_observations.json"
            if obs_path.is_file():
                st0 = time.perf_counter()
                emit("cone_slam", ranges["cone_slam"][0], "Locking trajectories to static cones via visual-inertial Cone-SLAM…")
                try:
                    slam_fn = _load_stage("telemetry", "run_cone_slam_stage")
                    slam_res = slam_fn(event_path, progress_cb=make_stage_cb("cone_slam"))
                    slam_dt = round(time.perf_counter() - st0, 2)
                    summary["stage_timings_s"]["cone_slam"] = slam_dt
                    reason = None
                    if slam_res.get("status") == "skipped":
                        reason = "Cone alignment skipped. " + slam_res["reason"].replace("_", " ")
                    elif slam_res.get("qa", {}).get("vision_refresh") != "ok":
                        reason = f"Cone map refresh failed. {slam_res.get('qa', {}).get('vision_refresh')}"
                    summary["stages"]["cone_slam"] = {
                        "ok": reason is None,
                        "skipped": slam_res.get("status") == "skipped",
                        "elapsed_s": slam_dt,
                        "result": _compact_result(slam_res),
                    }
                    if reason:
                        summary["warnings"].append(reason)
                    emit("cone_slam", ranges["cone_slam"][1],
                         reason or f"Cone-SLAM trajectory lock & re-timing complete ({slam_dt:.1f}s).")
                except Exception as exc:
                    slam_dt = round(time.perf_counter() - st0, 2)
                    summary["stage_timings_s"]["cone_slam"] = slam_dt
                    warn = f"Cone-SLAM stage skipped/degraded: {exc}"
                    summary["warnings"].append(warn)
                    summary["stages"]["cone_slam"] = {
                        "ok": False,
                        "elapsed_s": slam_dt,
                        "error": str(exc),
                    }
                    emit("cone_slam", ranges["cone_slam"][1], f"Cone-SLAM warning (continuing with GPS+IMU): {exc}")
            else:
                summary["stages"]["cone_slam"] = {
                    "ok": False,
                    "skipped": True,
                    "reason": "cone_observations.json not present",
                }

        if run_analytics:
            st0 = time.perf_counter()
            emit("analytics", ranges["analytics"][0], "Segmenting course, computing braking/G-G/lines & coaching…")
            ana_fn = _load_stage("analytics", "run_analytics_stage")
            ana_res = ana_fn(event_path, progress_cb=make_stage_cb("analytics"))
            ana_dt = round(time.perf_counter() - st0, 2)
            summary["stage_timings_s"]["analytics"] = ana_dt
            summary["stages"]["analytics"] = {
                "ok": True,
                "elapsed_s": ana_dt,
                "result": _compact_result(ana_res),
            }
            if ana_res.get("runs") and not ana_res.get("has_cones") and not summary["warnings"]:
                summary["warnings"].append("No verified cone map. Use full processing to include cone clearances.")
            emit("analytics", ranges["analytics"][1], f"Analytics & coaching bundle ready ({ana_dt:.1f}s).")

        total_dt = round(time.perf_counter() - t0, 2)
        summary["elapsed_s"] = total_dt
        summary["stage_timings_s"]["total"] = total_dt
        summary["ok"] = True
        summary["degraded"] = bool(summary["warnings"])

        # Persist stage timings atomically for Paddock Diagnostics & race-day benchmarking
        try:
            timings_dir = event_path / "processed" / "raceapp"
            timings_dir.mkdir(parents=True, exist_ok=True)
            timings_path = timings_dir / "last_run_timings.json"
            tmp_timings = timings_dir / f".last_run_timings.{uuid.uuid4().hex[:8]}.tmp"
            tmp_timings.write_text(
                json.dumps(
                    {
                        "mode": mode,
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                        "stage_timings_s": summary["stage_timings_s"],
                        "warnings": summary["warnings"],
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            tmp_timings.replace(timings_path)
        except OSError:
            pass

    st_parts = []
    for lbl, key in (("Tel", "telemetry"), ("Vis", "vision"), ("SLAM", "cone_slam"), ("Ana", "analytics")):
        v = summary["stage_timings_s"].get(key)
        if v is not None:
            st_parts.append(f"{lbl} {v:.1f}s")
    breakdown = f" ({' · '.join(st_parts)})" if st_parts else ""
    warning = " " + " ".join(summary["warnings"]) if summary["warnings"] else ""
    emit("done", 100.0, f"Processing complete in {summary['elapsed_s']:.1f}s{breakdown}.{warning}")
    return summary


def _compact_result(val: Any) -> Any:
    if isinstance(val, dict):
        out = {}
        for k, v in val.items():
            if isinstance(v, (str, int, float, bool)) or v is None:
                out[k] = v
            elif isinstance(v, (list, tuple)):
                out[k] = f"<{len(v)} items>"
            elif isinstance(v, dict):
                out[k] = f"<{len(v)} keys>"
        return out
    return str(val)[:200] if val is not None else None
