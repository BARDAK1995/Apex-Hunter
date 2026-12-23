"""Background work for the dashboard, with a progress feed that a page can replay."""

from __future__ import annotations

import json
import threading
import traceback
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

HISTORY = 50
SNAPSHOT = ("job_id", "event_id", "mode", "status", "stage", "progress", "message",
            "created_at", "started_at", "finished_at", "result", "error")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Job:
    job_id: str
    event_id: str
    mode: str
    status: str = "queued"  # queued, running, done or error
    stage: str = "queued"
    progress: float = 0.0
    message: str = ""
    created_at: str = field(default_factory=_now)
    started_at: str | None = None
    finished_at: str | None = None
    result: dict[str, Any] | None = None
    error: str | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    changed: threading.Condition = field(default_factory=threading.Condition, repr=False)

    @property
    def finished(self) -> bool:
        return self.status in ("done", "error")

    def snapshot(self) -> dict[str, Any]:
        with self.changed:
            return {name: getattr(self, name) for name in SNAPSHOT}

    def push(self, status: str, stage: str, progress: float, message: str, **extra: Any) -> None:
        """Change the state and record its event together, so a listener never misses the last one."""
        with self.changed:
            self.status, self.stage, self.message = status, stage, message
            self.progress = round(max(0.0, min(100.0, progress)), 1)
            if status == "running" and self.started_at is None:
                self.started_at = _now()
            if self.finished:
                self.finished_at = _now()
                self.result, self.error = extra.get("result"), extra.get("error")
            self.events.append({
                "seq": len(self.events) + 1, "type": status if self.finished else "progress", "status": status,
                "stage": stage, "progress": self.progress, "message": message, "ts": _now(), **extra,
            })
            self.changed.notify_all()


class JobManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}

    def list_jobs(self, event_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            jobs = [j for j in self._jobs.values() if event_id in (None, j.event_id)]
        return [j.snapshot() for j in reversed(jobs)]

    def get_job(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def waiting(self, event_id: str, mode: str) -> Job | None:
        with self._lock:
            return next((j for j in self._jobs.values() if (j.event_id, j.mode, j.status) == (event_id, mode, "queued")), None)

    def start(self, event_id: str, mode: str, message: str,
              work: Callable[[Callable[[str, float, str], None]], tuple[dict[str, Any], str]]) -> Job:
        """Run `work` in the background. It receives a progress callback and returns a result with a closing line."""
        job = Job(uuid.uuid4().hex[:12], event_id, mode)
        job.push("queued", "queued", 0.0, message)
        with self._lock:
            self._jobs[job.job_id] = job
            spare = len(self._jobs) - HISTORY
            for old in [j for j in self._jobs.values() if j.finished][:max(0, spare)]:
                del self._jobs[old.job_id]

        def run() -> None:
            try:
                result, closing = work(lambda stage, pct, text: job.push("running", stage, float(pct), str(text)))
                job.push("done", "done", 100.0, closing, result=result)
            except Exception as exc:
                traceback.print_exc()
                job.push("error", job.stage, job.progress, str(exc), error=str(exc))

        threading.Thread(target=run, name=f"apexhunter-{job.job_id}", daemon=True).start()
        return job


def feed(job: Job, heartbeat_s: float = 15.0) -> Iterator[bytes]:
    """Yield every event of a job as server-sent events, from the first one until it ends."""
    sent = 0
    while True:
        with job.changed:
            if sent == len(job.events) and not job.finished:
                job.changed.wait(timeout=heartbeat_s)
            batch, finished = job.events[sent:], job.finished
        sent += len(batch)
        if not batch and not finished:
            yield b": keepalive\n\n"
        for event in batch:
            yield f"event: {event['type']}\ndata: {json.dumps(event, allow_nan=False)}\n\n".encode()
        if finished:
            return
