"""Pipeline orchestrator and thread-safe async job manager with SSE progress streaming."""
from __future__ import annotations

import json
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote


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


def check_available_stages() -> dict[str, bool]:
    avail = {}
    for name, module_name, attr in (
        ("telemetry", "telemetry", "run_telemetry_stage"),
        ("vision", "vision", "run_vision_stage"),
        ("cone_slam", "telemetry", "run_cone_slam_stage"),
        ("analytics", "analytics", "run_analytics_stage"),
        ("video_export", "video_export", "render_run_video"),
    ):
        try:
            mod = __import__(f"raceapp.{module_name}", fromlist=[attr])
            avail[name] = callable(getattr(mod, attr, None))
        except Exception:
            avail[name] = False
    return avail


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
                    summary["stages"]["cone_slam"] = {
                        "ok": True,
                        "elapsed_s": slam_dt,
                        "result": _compact_result(slam_res),
                    }
                    emit("cone_slam", ranges["cone_slam"][1], f"Cone-SLAM trajectory lock & re-timing complete ({slam_dt:.1f}s).")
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
            emit("analytics", ranges["analytics"][1], f"Analytics & coaching bundle ready ({ana_dt:.1f}s).")

        total_dt = round(time.perf_counter() - t0, 2)
        summary["elapsed_s"] = total_dt
        summary["stage_timings_s"]["total"] = total_dt
        summary["ok"] = True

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
    emit("done", 100.0, f"Processing complete in {summary['elapsed_s']:.1f}s{breakdown}.")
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


@dataclass
class JobRecord:
    job_id: str
    event_id: str
    event_name: str
    mode: str
    status: str = "queued"  # queued | running | done | error
    stage: str = "queued"
    progress: float = 0.0
    message: str = "Queued…"
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    started_at: str | None = None
    finished_at: str | None = None
    result: dict[str, Any] | None = None
    error: str | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    cond: threading.Condition = field(default_factory=threading.Condition, repr=False)

    def snapshot(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "event_id": self.event_id,
            "event_name": self.event_name,
            "mode": self.mode,
            "status": self.status,
            "stage": self.stage,
            "progress": round(self.progress, 1),
            "message": self.message,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "result": self.result,
            "error": self.error,
            "log_count": len(self.events),
        }

    def push_event(self, ev_type: str, stage: str, progress: float, message: str, extra: dict[str, Any] | None = None) -> None:
        with self.cond:
            self.stage = stage
            self.progress = progress
            self.message = message
            entry: dict[str, Any] = {
                "seq": len(self.events) + 1,
                "type": ev_type,
                "status": self.status,
                "stage": stage,
                "progress": round(progress, 1),
                "message": message,
                "ts": datetime.now(timezone.utc).isoformat(),
            }
            if extra:
                entry.update(extra)
            self.events.append(entry)
            self.cond.notify_all()


class JobManager:
    """Thread-safe background job runner with SSE event replay & live notification."""

    def __init__(self, max_history: int = 50) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, JobRecord] = {}
        self._max_history = max_history

    def list_jobs(self, event_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            jobs = list(self._jobs.values())
        if event_id:
            jobs = [j for j in jobs if j.event_id == event_id]
        jobs.sort(key=lambda j: j.created_at, reverse=True)
        return [j.snapshot() for j in jobs]

    def get_job(self, job_id: str) -> JobRecord | None:
        with self._lock:
            return self._jobs.get(job_id)

    def start_job(
        self,
        event_id: str,
        event_dir: Path,
        *,
        mode: str = "full",
        skip_vision: bool = False,
        fast_mode: bool = False,
        gate_overrides: dict[str, Any] | None = None,
    ) -> JobRecord:
        job_id = uuid.uuid4().hex[:12]
        job = JobRecord(
            job_id=job_id,
            event_id=event_id,
            event_name=event_dir.name,
            mode=mode,
        )
        with self._lock:
            self._jobs[job_id] = job
            if len(self._jobs) > self._max_history:
                oldest = sorted(self._jobs.values(), key=lambda j: j.created_at)[: len(self._jobs) - self._max_history]
                for old in oldest:
                    if old.status in ("done", "error"):
                        self._jobs.pop(old.job_id, None)

        job.push_event("progress", "queued", 0.0, f"Starting {mode} pipeline for {event_dir.name}…")

        def worker() -> None:
            job.status = "running"
            job.started_at = datetime.now(timezone.utc).isoformat()
            try:
                res = run_pipeline(
                    event_dir,
                    mode=mode,
                    skip_vision=skip_vision,
                    fast_mode=fast_mode,
                    gate_overrides=gate_overrides,
                    progress_cb=lambda st, pct, msg: job.push_event("progress", st, pct, msg),
                )
                job.status = "done"
                job.result = res
                job.finished_at = datetime.now(timezone.utc).isoformat()
                timings = res.get("stage_timings_s") or {}
                parts = [
                    f"{lbl} {timings[k]:.1f}s"
                    for lbl, k in (("Tel", "telemetry"), ("Vis", "vision"), ("SLAM", "cone_slam"), ("Ana", "analytics"))
                    if timings.get(k) is not None
                ]
                detail = f" ({' · '.join(parts)})" if parts else ""
                job.push_event(
                    "done",
                    "done",
                    100.0,
                    f"Complete in {res.get('elapsed_s', 0):.1f}s{detail}",
                    {"result": res, "stage_timings_s": timings},
                )
            except Exception as exc:
                job.status = "error"
                job.error = str(exc)
                job.finished_at = datetime.now(timezone.utc).isoformat()
                tb = traceback.format_exc()
                job.push_event("error", job.stage, job.progress, f"Pipeline error: {exc}", {"error": str(exc), "traceback": tb[-1200:]})

        t = threading.Thread(target=worker, name=f"raceapp-job-{job_id}", daemon=True)
        t.start()
        return job

    def start_video_export_job(
        self,
        event_id: str,
        event_dir: Path,
        params: dict[str, Any],
    ) -> JobRecord:
        """Start an async MP4 video render job calling raceapp.video_export.render_run_video."""
        job_id = uuid.uuid4().hex[:12]
        layout = str(params.get("layout", "three_views"))
        quality = str(params.get("quality", "master"))
        run_id = str(params["run_id"])
        raw_fps = params.get("fps")
        fps_val = int(raw_fps) if raw_fps is not None else None
        job = JobRecord(
            job_id=job_id,
            event_id=event_id,
            event_name=event_dir.name,
            mode=f"video_export:{layout}:{quality}",
        )
        with self._lock:
            self._jobs[job_id] = job
            if len(self._jobs) > self._max_history:
                oldest = sorted(self._jobs.values(), key=lambda j: j.created_at)[: len(self._jobs) - self._max_history]
                for old in oldest:
                    if old.status in ("done", "error"):
                        self._jobs.pop(old.job_id, None)

        job.push_event("progress", "video_export", 0.0, f"Queued MP4 render ({layout} · {quality}) for {run_id}…")

        def _progress_adapter(*args: Any, **kwargs: Any) -> None:
            if len(args) >= 3:
                st, raw_pct, msg = str(args[0]), args[1], str(args[2])
            elif len(args) == 2:
                st, raw_pct, msg = "video_export", args[0], str(args[1])
            elif len(args) == 1:
                st, raw_pct, msg = "video_export", 50.0, str(args[0])
            else:
                st = str(kwargs.get("stage", "video_export"))
                raw_pct = kwargs.get("pct", kwargs.get("progress", 0.0))
                msg = str(kwargs.get("msg", kwargs.get("message", "")))
            try:
                val = float(raw_pct)
            except (TypeError, ValueError):
                val = 0.0
            pct = val * 100.0 if 0.0 < val < 1.0 else val
            job.push_event("progress", st, max(0.0, min(99.5, pct)), msg)

        def worker() -> None:
            job.status = "running"
            job.started_at = datetime.now(timezone.utc).isoformat()
            try:
                render_fn = _load_stage("video_export", "render_run_video")
                res = render_fn(
                    event_dir,
                    run_id,
                    layout=layout,
                    compare_run_id=params.get("compare_run_id"),
                    sync_gate_m=float(params.get("sync_gate_m", 0.0)),
                    compare_sync=str(params.get("compare_sync", "ghost")),
                    side_cameras=str(params.get("side_cameras", "auto")),
                    units=str(params.get("units", "imperial")),
                    segment_id=params.get("segment_id"),
                    include_maps=bool(params.get("include_maps", True)),
                    quality=quality,
                    fps=fps_val,
                    progress_cb=_progress_adapter,
                )
                filename = str(res.get("filename") or Path(res["output_path"]).name)
                output_url = f"/api/events/{quote(event_id, safe='')}/exports/{quote(filename, safe='')}"
                payload = {
                    "output_url": output_url,
                    "download_url": f"{output_url}?download=1",
                    "filename": filename,
                    "relpath": str(res.get("relpath", f"processed/raceapp/exports/{filename}")),
                    "size_bytes": int(res.get("size_bytes", 0)),
                    "duration_s": float(res.get("duration_s", 0.0)),
                    "width": int(res.get("width", 0)),
                    "height": int(res.get("height", 0)),
                    "fps": int(res.get("fps", fps_val or (30 if quality == "fast_720p" else 36))),
                    "layout": str(res.get("layout", layout)),
                    "quality": str(res.get("quality", quality)),
                    "units": str(res.get("units", params.get("units", "imperial"))),
                }
                job.status = "done"
                job.result = payload
                job.finished_at = datetime.now(timezone.utc).isoformat()
                size_mb = payload["size_bytes"] / (1024 * 1024)
                job.push_event(
                    "done",
                    "done",
                    100.0,
                    f"Rendered {filename} ({size_mb:.1f} MB, {payload['duration_s']:.1f}s)",
                    {**payload, "result": payload},
                )
            except Exception as exc:
                job.status = "error"
                job.error = str(exc)
                job.finished_at = datetime.now(timezone.utc).isoformat()
                tb = traceback.format_exc()
                job.push_event(
                    "error",
                    job.stage,
                    job.progress,
                    f"Video export failed: {exc}",
                    {"error": str(exc), "traceback": tb[-1200:]},
                )

        t = threading.Thread(target=worker, name=f"raceapp-vid-{job_id}", daemon=True)
        t.start()
        return job

    def iter_sse(self, job_id: str, heartbeat_s: float = 15.0):
        """Yield SSE-formatted byte chunks for a job until completion."""
        job = self.get_job(job_id)
        if job is None:
            yield f"event: error\ndata: {json.dumps({'error': 'Job not found'})}\n\n".encode("utf-8")
            return

        cursor = 0
        while True:
            with job.cond:
                while cursor >= len(job.events) and job.status in ("queued", "running"):
                    notified = job.cond.wait(timeout=heartbeat_s)
                    if not notified:
                        break
                batch = job.events[cursor:]
                cursor = len(job.events)
                finished = job.status in ("done", "error")

            if not batch:
                if finished:
                    break
                yield b": keepalive\n\n"
                continue

            for ev in batch:
                ev_type = ev.get("type", "progress")
                payload = json.dumps(ev, allow_nan=False)
                yield f"event: {ev_type}\ndata: {payload}\n\n".encode("utf-8")
            if finished:
                break
