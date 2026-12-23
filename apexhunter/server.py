"""The local HTTP server behind the dashboard, on the Python standard library.

It streams camera files with byte ranges, takes MP4 and ZIP uploads, runs the
shared reconstruction in the background, stores race-day results, gates and
next-run plans, and writes a standalone HTML report.
"""
from __future__ import annotations

import filecmp
import ipaddress
import json
import mimetypes
import os
import re
import socket
import sys
import tempfile
import threading
import traceback
import uuid
import zipfile
import zlib
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

from raceapp.analytics.bundle import BUNDLE_SCHEMA
from raceapp.analytics.ranking import rank_runs
from raceapp.analytics.results import bind_overrides, official_seconds, recording_key, result_integer
from raceapp.artifacts import fingerprint, published_runs
from raceapp.pipeline import get_event_lock, run_pipeline
from raceapp.telemetry import is_encrypted_ttv_header
from raceapp.vision import extract_cone_thumb

from . import next_run, replay
from .jobs import Job, JobManager, feed
from .library import movies, page
from .video_export import (
    VALID_COMPARE_SYNCS, VALID_LAYOUTS, VALID_SIDE_MODES, VALID_UNITS, normalize_quality, render_run_video,
)


WEB_DIR = Path(__file__).resolve().parent / "web"

IGNORED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "apexhunter",
    "docs",
    "tests",
    "encripted",
    "encrypted",
    "node_modules",
}

OVERRIDES = "configs/run_overrides.json"
PLANS = "configs/next_run_plans.json"
RACE_DAY_FORMAT = 2  # web/race_day.html reads this format.
CONFIG_LOCK = threading.RLock()  # For the files that hold the driver's entries. Processing can hold an event's lock for minutes.
UPLOAD_LOCK = threading.Lock()
# How the reconstruction reads these entries. A file written by hand can hold a number as text.
NUMBERS = {
    "official_time_s": official_seconds,
    "cone_penalties": lambda value: result_integer(value, "cone_penalties"),
    "run_number": lambda value: result_integer(value, "run_number"),
}

CHUNK_SIZE = 256 * 1024  # 256 KB streaming chunks for smooth video scrubbing
UPLOAD_CHUNK_SIZE = 1024 * 1024  # 1 MB streaming upload chunks

mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("application/javascript", ".mjs")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("video/mp4", ".mp4")
mimetypes.add_type("video/webm", ".webm")
mimetypes.add_type("image/svg+xml", ".svg")


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return slug or "event"


def atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, allow_nan=False)
            f.write("\n")
        tmp_path.replace(path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def safe_resolve(base_dir: Path, relpath: str) -> Path | None:
    """Resolve relpath strictly inside base_dir; return None on any traversal attempt."""
    if not relpath or "\x00" in relpath:
        return None
    cleaned = relpath.replace("\\", "/").lstrip("/")
    if not cleaned:
        return None
    # Reject Windows drive prefixes or raw traversal segments
    parts = cleaned.split("/")
    if any(p in ("", ".", "..") or ":" in p for p in parts):
        return None
    base_resolved = base_dir.resolve()
    try:
        candidate = (base_resolved / Path(*parts)).resolve()
    except OSError:
        return None
    if not candidate.is_relative_to(base_resolved):
        return None
    return candidate


def _read_config(path: Path) -> dict:
    with CONFIG_LOCK:
        return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}


def _run_loader(event_dir: Path):
    runs = event_dir / "processed" / "raceapp" / "runs"
    return lambda rid: json.loads((runs / f"{rid}.json").read_bytes())


def _is_current(bundle: dict) -> bool:
    """Whether this version of the app can use an analysis. An earlier version wrote other fields."""
    return bundle.get("schema_version") == BUNDLE_SCHEMA


def read_analysis(event_dir: Path) -> tuple[dict, list[dict]]:
    """The published analysis with the driver's entries applied, and the recordings behind its runs.

    The analysis is older than an entry until its recalculation ends, so the entries and
    the ranking are applied here. A cleared entry keeps its last value until then, because
    the analysis does not hold the posted value beside it.

    Every answer that belongs to an analysis carries its `generated_iso`, because a page can
    hold an older one.

    A rear-camera flag is open until somebody gives a cone count. The driver can enter a
    zero. A zero in the posted results looks like no count, so it leaves the flag open.
    """
    path = event_dir / "processed" / "raceapp" / "event_bundle.json"
    bundle = json.loads(path.read_bytes()) if path.is_file() else {}
    if not _is_current(bundle):
        raise FileNotFoundError("Process this event first.")
    # The manifest is no source here. A running job replaces it long before it publishes the bundle.
    recorded = [{"run_id": r["id"], "clips": r["video_clips"]} for r in bundle["runs"]]
    edits = _read_config(event_dir / OVERRIDES).get("runs", {})
    keys, _ = bind_overrides(edits, recorded)
    for row in bundle["runs"]:
        entry = edits.get(keys.get(row["id"]), {})
        row.update({key: NUMBERS[key](value) if key in NUMBERS else value for key, value in entry.items()})
        settled = "cone_penalties" in entry or row["cone_penalties"]
        row["open_cones"] = [] if settled else (row.get("review") or {}).get("review_cones") or []
    bundle["best_clean_run_id"] = rank_runs(bundle["runs"])
    return bundle, recorded


def _with_plans(event_dir: Path) -> tuple[dict, Any, list[dict]]:
    bundle, recorded = read_analysis(event_dir)
    load = _run_loader(event_dir)
    return bundle, load, next_run.located(_read_config(event_dir / PLANS).get("plans", []), bundle, recorded, load)


def next_run_brief(event_dir: Path, run_id: str | None = None) -> dict | None:
    bundle, load, plans = _with_plans(event_dir)
    brief = next_run.brief(bundle, load, run_id=run_id, plans=plans)
    return brief and {"generated_iso": bundle["generated_iso"], **brief}


def race_day_copy(event_dir: Path) -> dict:
    """One event for the race-day page, which runs outside this computer. It holds no picture and no coordinates of the place."""
    bundle, load, plans = _with_plans(event_dir)
    event = next_run.race_day(bundle, load, plans)
    replays = {r["id"]: replay.replay(load(r["id"])) for r in event["runs"]}
    return {"race_day": RACE_DAY_FORMAT, "name": event_dir.name, "date": bundle["date"], "generated_iso": bundle["generated_iso"],
            **event, **replay.scene(bundle), "replays": {run_id: motion for run_id, motion in replays.items() if motion}}


def _recording_names(event_dir: Path) -> set[str]:
    """Every clip that processing can find, also inside a ZIP or set aside in `excluded`."""
    names = set()
    for folder in (event_dir / "raw", event_dir / "excluded"):
        for path in folder.rglob("*"):
            names.add(path.name.lower())
            if path.suffix.lower() == ".zip" and zipfile.is_zipfile(path):
                with zipfile.ZipFile(path) as archive:
                    names.update(PurePosixPath(n).name.lower() for n in archive.namelist())
    return names


def require_recordings(event_dir: Path) -> None:
    """Refuse when a clip of a published run is not on this computer. A new analysis would lose that camera or the whole run."""
    analysis = event_dir / "processed" / "raceapp" / "event_bundle.json"
    if not analysis.is_file():
        return
    names = _recording_names(event_dir)
    lost = [r["label"] for r in json.loads(analysis.read_bytes())["runs"]
            if any(PurePosixPath(path).name.lower() not in names for c in r["video_clips"] for path in c["files"].values())]
    if lost:
        raise ValueError(f"This would lose evidence of {', '.join(lost)}, because not all of the clips are on this computer. "
                         "Put the clips back, or create a new event for new recordings.")


def require_finished(event_dir: Path) -> None:
    """Refuse a recalculation without the caches of a complete processing. After one that stopped halfway it would lose the cone map."""
    out = event_dir / "processed" / "raceapp"
    manifest, analysis = out / "runs_manifest.json", out / "event_bundle.json"
    with get_event_lock(event_dir):  # A processing that still runs finishes first.
        published = json.loads(analysis.read_bytes()) if analysis.is_file() else None
        if published and not _is_current(published):
            raise ValueError("An earlier version of the app processed this event. Process it again from its clips.")
        if not manifest.is_file():
            return
        saved = json.loads(manifest.read_bytes())
        if "vision_files" not in saved and published and published["cones"]:
            raise ValueError("The last processing did not finish. Process the event again.")
        if any(not (out / "trajectories" / f"{run}.npz").is_file() for run in saved.get("trajectory_files", {}).get("runs", ())):
            raise ValueError("The caches of the last processing are not on this computer. Process the event again from its clips.")


def process(event_dir: Path, mode: str = "full", **options: Any) -> dict[str, Any]:
    if mode == "analytics_only":
        require_finished(event_dir)
    else:
        require_recordings(event_dir)
    return run_pipeline(event_dir, mode=mode, **options)


def _cone_thumb_path(event_dir: Path, cone_id: str, evidence: dict) -> Path:
    # A rebuilt course can reassign C001 to a different marker.
    safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", cone_id)
    name = f"{safe_id}_{fingerprint(evidence)[:16]}.jpg"
    return event_dir / "processed" / "raceapp" / "thumbs" / name


def _local_media(event_dir: Path, bundle: dict) -> dict:
    """Resolve the current machine's recordings without changing saved evidence."""
    paths = set()
    for run in bundle.get("runs") or []:
        for clip in run.get("video_clips") or []:
            paths.add(clip.get("relpath"))
            paths.update((clip.get("files") or {}).values())

    qa = (bundle.get("calibration") or {}).get("qa") or {}
    reviews = (qa.get("rear_review") or {}).get("runs") or {}
    for cues in reviews.values():
        paths.update(cue.get("relpath") for cue in cues)

    thumbnails = []
    for cone in bundle.get("cones") or []:
        evidence = cone.get("evidence")
        if evidence:
            paths.add(evidence.get("relpath"))
            if _cone_thumb_path(event_dir, cone["id"], evidence).is_file():
                thumbnails.append(cone["id"])

    clips = []
    for rel in paths:
        if not rel:
            continue
        target = safe_resolve(event_dir, rel)
        if target and target.is_file():
            clips.append(rel)
    return {"clips": sorted(clips), "thumbnails": thumbnails}


def _is_event(folder: Path) -> bool:
    if not folder.is_dir() or folder.name.startswith(".") or folder.name.lower() in IGNORED_DIRS:
        return False
    return any((folder / name).exists() for name in ("raw", "configs", "processed/raceapp/event_bundle.json"))


def resolve_event_dir(workspace_root: Path, name: str) -> Path | None:
    """The folder of an event. The folder name is the event's ID."""
    return next((p for p in workspace_root.iterdir() if p.name == name and _is_event(p)), None)


def discover_events(workspace_root: Path) -> list[dict[str, Any]]:
    """Describe every event of the workspace, the newest first."""
    events = []
    for folder in sorted(filter(_is_event, workspace_root.iterdir()), key=lambda p: p.name.lower()):
        clips = {p.name.lower() for p in (folder / "raw").rglob("*") if p.suffix.lower() in (".mp4", ".zip")}
        clips = {name for name in clips if not name.startswith(".") and name != "event.mp4"}  # Tesla's own summary film.
        path = folder / "processed" / "raceapp" / "event_bundle.json"
        row = {"id": folder.name, "name": folder.name, "raw_clip_count": len(clips), "has_bundle": path.is_file(),
               "run_count": 0, "best_time_s": None, "date": None}
        try:
            row["date"] = _read_config(folder / "configs" / "event.json").get("date")
            if row["has_bundle"]:
                bundle, _ = read_analysis(folder)
                best = next((r for r in bundle["runs"] if r["id"] == bundle["best_clean_run_id"]), None)
                row.update(run_count=len(bundle["runs"]), date=bundle.get("date") or row["date"],
                           best_time_s=best and round(best.get("official_time_s") or best["telemetry_time_s"], 3))
        except FileNotFoundError:
            row["has_bundle"] = False
        except Exception:
            pass  # A damaged file of one event must not hide the others, whatever is wrong with it. Opening the event tells.
        events.append(row)
    return sorted(events, key=lambda e: e["date"] or "", reverse=True)


def parse_byte_range(range_header: str, file_size: int) -> tuple[int, int] | None:
    """Parse RFC 7233 single byte range. Returns (start, end) inclusive, or None if unsatisfiable."""
    if not range_header or not range_header.startswith("bytes="):
        return None
    spec = range_header[6:].split(",")[0].strip()
    if "-" not in spec:
        return None
    start_s, end_s = spec.split("-", 1)
    start_s, end_s = start_s.strip(), end_s.strip()
    if file_size <= 0:
        return None
    try:
        if start_s == "":
            # Suffix range: bytes=-N
            suffix = int(end_s)
            if suffix <= 0:
                return None
            start = max(0, file_size - suffix)
            end = file_size - 1
        else:
            start = int(start_s)
            end = file_size - 1 if end_s == "" else int(end_s)
    except ValueError:
        return None
    if start < 0 or start >= file_size or end < start:
        return None
    end = min(end, file_size - 1)
    return start, end


def _has_encrypted_clip(path: Path) -> bool:
    """Whether an uploaded clip, or a clip inside an uploaded ZIP, is encrypted by Tesla."""
    if not zipfile.is_zipfile(path):
        with path.open("rb") as clip:
            return is_encrypted_ttv_header(clip.read(32))
    try:
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                if name.lower().endswith(".mp4"):
                    with archive.open(name) as clip:
                        if is_encrypted_ttv_header(clip.read(32)):
                            return True
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError, RuntimeError):
        pass  # Processing reports a damaged ZIP and one with a password.
    return False


def _store_upload(part: Path, dest: Path) -> Path:
    """Move an upload into place. It never replaces another recording, so a second SavedClips.zip gets its own folder."""
    folder, number = dest.parent, 1
    with UPLOAD_LOCK:
        while dest.exists():
            if filecmp.cmp(part, dest, shallow=False):
                part.unlink()
                return dest
            number += 1
            dest = folder / str(number) / dest.name
        dest.parent.mkdir(exist_ok=True)
        part.replace(dest)
    return dest


def build_offline_export_html(event_dir: Path) -> Path:
    """Create a compact standalone offline HTML+JSON snapshot (no base64 video bloat)."""
    raceapp_dir = event_dir / "processed" / "raceapp"
    bundle, _ = read_analysis(event_dir)
    runs_data: dict[str, Any] = {}
    runs_dir = raceapp_dir / "runs"
    for rid in sorted(published_runs(bundle)):
        path = safe_resolve(runs_dir, f"{rid}.json")
        if path is None or not path.is_file():
            raise FileNotFoundError(f"The event is missing {rid}. Reprocess before exporting.")
        runs_data[rid] = json.loads(path.read_bytes())

    snapshot = {
        "offline": True,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "event_id": event_dir.name,
        "event_name": event_dir.name,
        "bundle": bundle,
        "runs": runs_data,
        "next_run": next_run_brief(event_dir),
    }
    payload_js = json.dumps(snapshot, allow_nan=False, separators=(",", ":")).replace("</", "<\\/")

    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    css = (WEB_DIR / "styles.css").read_text(encoding="utf-8")

    # Inline CSS and bundle all ES module JS cleanly into one self-contained script
    js_order = [
        "measure.js",
        "brief.js",
        "store.js",
        "map_view.js",
        "telemetry_view.js",
        "gg_view.js",
        "video_deck.js",
        "segments_view.js",
        "paddock_view.js",
        "next_run_view.js",
        "export_video.js",
        "main.js",
    ]
    js_chunks = [f"window.__OFFLINE_SNAPSHOT__ = {payload_js};", "const __M = {};"]
    import_re = re.compile(r"^\s*import\s*\{([^}]+)\}\s*from\s*['\"]\.\/([^'\"]+)['\"];?\s*$", re.M | re.S)
    export_decl_re = re.compile(r"^export\s+(async\s+function|function|const|let|var|class)\s+([A-Za-z0-9_$]+)", re.M)

    for name in js_order:
        src = (WEB_DIR / "js" / name).read_text(encoding="utf-8")
        # Rewrite multi-line ES module imports into destructuring from __M
        def _repl_import(m: re.Match[str]) -> str:
            names_clean = re.sub(r"\s+as\s+", ": ", m.group(1))
            mod_name = m.group(2)
            return f'const {{{names_clean}}} = __M["{mod_name}"];'

        src = import_re.sub(_repl_import, src)
        exported: list[str] = []

        def _repl_export(m: re.Match[str]) -> str:
            exported.append(m.group(2))
            return f"{m.group(1)} {m.group(2)}"

        src = export_decl_re.sub(_repl_export, src)
        ret_stmt = f"return {{{', '.join(exported)}}};" if exported else "return {};"
        js_chunks.append(f'__M["{name}"] = (() => {{\n"use strict";\n{src}\n{ret_stmt}\n}})();')

    bundled_js = "\n\n".join(js_chunks).replace("</script>", "<\\/script>")
    html = html.replace('<link rel="stylesheet" href="/styles.css">', f"<style>\n{css}\n</style>")
    html = html.replace('<script type="module" src="/js/main.js"></script>', f"<script>\n{bundled_js}\n</script>")

    export_dir = raceapp_dir / "export"
    export_dir.mkdir(parents=True, exist_ok=True)
    out_path = export_dir / f"{slugify(event_dir.name)}_report.html"
    tmp = out_path.with_suffix(".html.tmp")
    tmp.write_text(html, encoding="utf-8")
    tmp.replace(out_path)
    return out_path


class RaceAppServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"  # On Windows this option lets two servers share one port.

    def __init__(self, server_address: tuple[str, int], workspace_root: Path) -> None:
        self.workspace_root = workspace_root.resolve()
        self.jobs = JobManager()
        super().__init__(server_address, RaceAppRequestHandler)

    def server_bind(self) -> None:
        if os.name == "nt":  # Otherwise a server on 0.0.0.0 can take the port of one on 127.0.0.1.
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def handle_error(self, request: Any, client_address: Any) -> None:
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


EVENT = r"/api/events/([^/]+)"
ROUTES = {
    "GET": (
        (r"/api/events", "_get_events"),
        (r"/api/jobs", "_get_jobs"),
        (r"/api/jobs/([^/]+)", "_get_job"),
        (r"/api/jobs/([^/]+)/events", "_get_job_feed"),
        (EVENT + r"/bundle", "_get_bundle"),
        (EVENT + r"/runs/([^/]+)", "_get_run"),
        (EVENT + r"/next-run", "_get_next_run"),
        (EVENT + r"/race-day", "_get_race_day"),
        (EVENT + r"/cone-thumb/([^/]+)", "_get_cone_thumb"),
        (EVENT + r"/export/([^/]+)", "_get_report"),
        (EVENT + r"/exports", "_get_films"),
        (EVENT + r"/exports/([^/]+)", "_get_film"),
        (r"/api/media/([^/]+)/(.+)", "_get_media"),
    ),
    "POST": (
        (r"/api/events", "_post_event"),
        (EVENT + r"/upload", "_post_upload"),
        (EVENT + r"/process", "_post_process"),
        (EVENT + r"/export", "_post_report"),
        (EVENT + r"/export-video", "_post_film"),
    ),
    "PUT": (
        (EVENT + r"/runs/([^/]+)/meta", "_put_run_meta"),
        (EVENT + r"/gates", "_put_gates"),
        (EVENT + r"/next-run", "_put_plan"),
    ),
}


class RaceAppRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: RaceAppServer

    def log_message(self, format: str, *args: Any) -> None:
        # Quiet normal polling/range noise unless RACEAPP_DEBUG=1
        if os.environ.get("RACEAPP_DEBUG") == "1":
            super().log_message(format, *args)

    # ---------- Requests and responses ----------
    def _refusal(self) -> str | None:
        """Any page that the driver opens can send requests to this computer. Accept only the dashboard's own."""
        host = self.headers.get("Host", "")
        name = urlsplit(f"//{host}").hostname or ""
        if name != "localhost":
            try:
                ipaddress.ip_address(name)
            except ValueError:
                return "Open the dashboard as localhost or by its IP address."
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc != host:
            return "This request came from another site."
        return None

    def _dispatch(self) -> None:
        url = urlsplit(self.path)
        path = url.path.rstrip("/")
        self.query = {key: values[0] for key, values in parse_qs(url.query).items()}
        self.unread = max(0, int(self.headers.get("Content-Length") or 0))
        try:
            if refusal := self._refusal():
                self.send_error_json(403, refusal)
                return
            for pattern, name in ROUTES["GET" if self.command == "HEAD" else self.command]:
                if match := re.fullmatch(pattern, path):
                    getattr(self, name)(*map(unquote, match.groups()))
                    return
            if self.command in ("GET", "HEAD") and not path.startswith("/api/"):
                self._get_page(unquote(url.path))
            else:
                self.send_error_json(404, f"Unknown address {path}.")
        except ConnectionError:
            self.close_connection = True
        except FileNotFoundError as exc:
            self.send_error_json(404, str(exc))
        except ValueError as exc:
            self.send_error_json(400, str(exc))
        except Exception as exc:
            traceback.print_exc()
            self.send_error_json(500, str(exc))
        finally:
            # A refused request can still be sending. Closing now would lose the answer, and the rest would pass for the next request.
            while not self.close_connection and self.read_body(UPLOAD_CHUNK_SIZE):
                pass

    def read_body(self, size: int) -> bytes:
        chunk = self.rfile.read(min(size, self.unread))
        self.unread -= len(chunk)
        return chunk

    do_GET = do_HEAD = do_POST = do_PUT = _dispatch

    def send_body(self, body: bytes, content_type: str, status: int = 200, **headers: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in {"Cache-Control": "no-store", **headers}.items():
            self.send_header(key.replace("_", "-"), value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, allow_nan=False, separators=(",", ":")).encode("utf-8")
        self.send_body(body, "application/json; charset=utf-8", status)

    def send_error_json(self, status: int, message: str) -> None:
        self.send_json({"ok": False, "error": message}, status)

    def read_json_body(self, max_bytes: int = 5 * 1024 * 1024) -> dict[str, Any]:
        if self.unread > max_bytes:
            raise ValueError("JSON payload too large")
        return json.loads(self.read_body(max_bytes) or b"{}")

    def _event(self, name: str) -> Path:
        event_dir = resolve_event_dir(self.server.workspace_root, name)
        if event_dir is None:
            raise FileNotFoundError(f"There is no event named {name}.")
        return event_dir

    def _start_pipeline(self, event_dir: Path, mode: str, **options: Any) -> Job:
        def work(report):
            result = process(event_dir, mode, progress_cb=report, **options)
            return result, " ".join([f"Complete in {result['elapsed_s']:.1f} s.", *result["warnings"]])

        return self.server.jobs.start(event_dir.name, mode, f"Processing {event_dir.name}…", work)

    # ---------- Events ----------
    def _get_events(self) -> None:
        self.send_json({"events": discover_events(self.server.workspace_root)})

    def _post_event(self) -> None:
        payload = self.read_json_body()
        name = re.sub(r'[<>:"/\\|?*\s\x00-\x1f]+', " ", str(payload.get("name") or "")).strip(" .")
        if not name or name.startswith(".") or name.lower() in IGNORED_DIRS or PureWindowsPath(name).is_reserved():
            raise ValueError("Choose another event name.")
        event_dir = (self.server.workspace_root / name).resolve()  # Also finds a folder that differs only in case.
        if _is_event(event_dir):
            raise ValueError(f"The event {event_dir.name} exists already. Select it in the list.")
        for folder in ("raw", "configs", "processed"):
            (event_dir / folder).mkdir(parents=True, exist_ok=True)
        atomic_write_json(event_dir / "configs" / "event.json", {"name": name, "date": datetime.now().date().isoformat()})
        self.send_json({"ok": True, "id": event_dir.name, "name": event_dir.name}, status=201)

    def _get_bundle(self, event: str) -> None:
        event_dir = self._event(event)
        try:
            bundle, _ = read_analysis(event_dir)
        except FileNotFoundError:
            self.send_json({"event_id": event_dir.name, "name": event_dir.name, "status": "unprocessed", "runs": [],
                            "cones": [], "segments": [], "coaching_summary": [], "issues": []})
            return
        bundle["local_media"] = _local_media(event_dir, bundle)
        bundle["last_run_timings"] = _read_config(event_dir / "processed" / "raceapp" / "last_run_timings.json")
        self.send_json(bundle)

    def _get_run(self, event: str, run_id: str) -> None:
        event_dir = self._event(event)
        bundle, _ = read_analysis(event_dir)
        if run_id not in published_runs(bundle):
            raise FileNotFoundError(f"{run_id} is not in this analysis.")
        self.send_json({"generated_iso": bundle["generated_iso"], **_run_loader(event_dir)(run_id)})

    def _post_upload(self, event: str) -> None:
        event_dir = self._event(event)
        size = self.unread
        if not size:
            raise ValueError("The upload is empty.")
        name = PurePosixPath(self.query.get("filename", "").replace("\\", "/")).name
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name).strip(" .")
        if PurePosixPath(name).suffix.lower() not in (".mp4", ".zip"):
            raise ValueError(f"{name or 'This file'} is no MP4 or ZIP file.")
        folder = event_dir / "raw" / "uploads"
        folder.mkdir(parents=True, exist_ok=True)
        part = folder / f"{uuid.uuid4().hex}.part"
        try:
            with part.open("wb") as out:
                while chunk := self.read_body(UPLOAD_CHUNK_SIZE):
                    out.write(chunk)
            if self.unread:
                raise ValueError(f"The upload of {name} stopped after {size - self.unread} of {size} bytes.")
            encrypted = _has_encrypted_clip(part)
            dest = _store_upload(part, folder / name)
        finally:
            part.unlink(missing_ok=True)
        self.send_json({"ok": True, "event_id": event_dir.name, "files": [{
            "filename": dest.name, "relpath": dest.relative_to(event_dir).as_posix(), "bytes": size,
            "warning": "encrypted_ttv" if encrypted else None,
        }]}, status=201)

    def _post_process(self, event: str) -> None:
        event_dir = self._event(event)
        mode = str(self.read_json_body().get("mode", "full"))
        if mode not in ("full", "fast", "analytics_only"):
            raise ValueError(f"Unsupported mode {mode}.")
        self.send_json({"ok": True, "job_id": self._start_pipeline(event_dir, mode).job_id}, status=202)

    # ---------- Jobs ----------
    def _get_jobs(self) -> None:
        self.send_json({"jobs": self.server.jobs.list_jobs(self.query.get("event_id"))})

    def _job(self, job_id: str) -> Job:
        job = self.server.jobs.get_job(job_id)
        if job is None:
            raise FileNotFoundError("This job is no longer known.")
        return job

    def _get_job(self, job_id: str) -> None:
        self.send_json(self._job(job_id).snapshot())

    def _get_job_feed(self, job_id: str) -> None:
        job = self._job(job_id)
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command == "HEAD":
            return
        for chunk in feed(job):
            self.wfile.write(chunk)
            self.wfile.flush()

    # ---------- What the driver enters ----------
    def _put_run_meta(self, event: str, run_id: str) -> None:
        event_dir = self._event(event)
        payload = self.read_json_body()
        with CONFIG_LOCK:
            _, recorded = read_analysis(event_dir)
            # The page can be older than the analysis. Its recording key still finds the run after a renumbering.
            found, _ = bind_overrides({payload.get("recording_key", run_id): None}, recorded)
            run = next((r for r in recorded if r["run_id"] in found), None)
            if run is None:
                raise ValueError("The recording of this run is no longer in the analysis. Reload the event.")
            doc = _read_config(event_dir / OVERRIDES)
            entries = doc.setdefault("runs", {})
            saved_as = bind_overrides(entries, recorded)[0].get(run["run_id"])
            entry = dict(entries.pop(saved_as)) if saved_as else {}

            allowed = {
                "official_time_s": (int, float),
                "cone_penalties": (int, float),
                "dnf": bool,
                "notes": str,
                "excluded": bool,
            }
            for key, types in allowed.items():
                if key not in payload:
                    continue
                value = payload[key]
                if value is None or value == "":
                    entry.pop(key, None)
                    continue
                if not isinstance(value, types):
                    raise ValueError(f"Invalid value for {key}.")
                entry[key] = NUMBERS[key](value) if key in NUMBERS else value.strip()[:240] if types is str else value
            if entry:
                entries[recording_key(run["clips"])] = entry
            doc["updated_at"] = datetime.now(timezone.utc).isoformat()
            atomic_write_json(event_dir / OVERRIDES, doc)

        # The entry shows at once. The sections, the coaching and the optimal lap follow when this job ends.
        # A job that still waits has not read the entries yet, so it can serve this one too.
        job = self.server.jobs.waiting(event_dir.name, "analytics_only") or self._start_pipeline(event_dir, "analytics_only")
        self.send_json({"ok": True, "run_id": run["run_id"], "override": entry, "job_id": job.job_id})

    def _put_gates(self, event: str) -> None:
        event_dir = self._event(event)
        payload = self.read_json_body()
        require_recordings(event_dir)
        path = event_dir / "configs" / "course_gates.json"
        with CONFIG_LOCK:
            if payload.get("reset"):
                path.unlink(missing_ok=True)
                gates = None
            else:
                gates = _read_config(path)
                for key in ("start_gate", "finish_gate"):
                    gate = payload.get(key)
                    if gate is None:
                        continue
                    if not isinstance(gate, dict):
                        raise ValueError(f"{key} must be an object")
                    saved = {
                        "east_m": float(gate["east_m"]),
                        "north_m": float(gate["north_m"]),
                        "heading_rad": float(gate.get("heading_rad", 0.0)),
                        "source": str(gate.get("source", "manual")),
                    }
                    for name, kind in (("s_m", float), ("clip_relpath", str), ("pts_s", float)):
                        if gate.get(name) not in (None, ""):
                            saved[name] = kind(gate[name])
                    gates[key] = saved
                gates["updated_at"] = datetime.now(timezone.utc).isoformat()
                atomic_write_json(path, gates)
        job = self._start_pipeline(event_dir, "fast", gate_overrides=gates)
        self.send_json({"ok": True, "gates": gates, "job_id": job.job_id})

    def _get_next_run(self, event: str) -> None:
        event_dir = self._event(event)
        try:
            self.send_json(next_run_brief(event_dir, self.query.get("run")))
        except ValueError as exc:  # An unknown or excluded run.
            self.send_error_json(404, str(exc))

    def _get_race_day(self, event: str) -> None:
        self.send_json(race_day_copy(self._event(event)))

    def _put_plan(self, event: str) -> None:
        event_dir = self._event(event)
        payload = self.read_json_body()
        with CONFIG_LOCK:
            bundle, recorded = read_analysis(event_dir)
            plans = next_run.with_plan(_read_config(event_dir / PLANS).get("plans", []), bundle, recorded,
                                       _run_loader(event_dir), payload, datetime.now(timezone.utc).isoformat())
            atomic_write_json(event_dir / PLANS, {"plans": plans})
            found, _ = bind_overrides({payload["after"]: None}, recorded)
        self.send_json(next_run_brief(event_dir, next(iter(found))))

    # ---------- Pictures, films and reports ----------
    def _get_cone_thumb(self, event: str, cone_id: str) -> None:
        event_dir = self._event(event)
        bundle, _ = read_analysis(event_dir)
        evidence = next((c.get("evidence") for c in bundle["cones"] if c["id"] == cone_id), None)
        if not evidence:
            raise FileNotFoundError(f"No camera saw cone {cone_id}.")
        path = _cone_thumb_path(event_dir, cone_id, evidence)
        if not path.is_file():
            picture = extract_cone_thumb(event_dir, evidence)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(picture)
        self.send_body(path.read_bytes(), "image/jpeg", Cache_Control="no-cache")

    def _post_report(self, event: str) -> None:
        event_dir = self._event(event)
        path = build_offline_export_html(event_dir)
        self.send_json({"ok": True, "filename": path.name, "size_bytes": path.stat().st_size,
                        "download_url": f"/api/events/{quote(event_dir.name, safe='')}/export/{quote(path.name)}"})

    def _get_report(self, event: str, filename: str) -> None:
        path = safe_resolve(self._event(event) / "processed" / "raceapp" / "export", filename)
        if not path or not path.is_file():
            raise FileNotFoundError("Export the report again.")
        self.send_body(path.read_bytes(), "text/html; charset=utf-8",
                       Content_Disposition=f'attachment; filename="{path.name}"')

    def _post_film(self, event: str) -> None:
        event_dir = self._event(event)
        payload = self.read_json_body()

        def choice(key: str, default: str, allowed) -> str:
            value = str(payload.get(key) or default)
            if value not in allowed:
                raise ValueError(f"Unsupported {key} {value}.")
            return value

        run_id, other = (str(payload.get(key) or "") for key in ("run_id", "compare_run_id"))
        layout = choice("layout", "three_views", VALID_LAYOUTS)
        if run_id in ("", "_optimal") or (layout == "compare_ab" and other in ("", "_optimal")):
            raise ValueError("Choose recorded runs. The theoretical lap has no film.")
        # Every layout shows the front camera.
        for run in read_analysis(event_dir)[0]["runs"]:
            if run["id"] == run_id or (layout == "compare_ab" and run["id"] == other):
                if not any((event_dir / c["files"].get("front", "")).is_file() for c in run["video_clips"]):
                    raise ValueError(f"The front-camera clips of {run['label']} are not on this computer.")
        fps = int(payload.get("fps") or 0) or None
        if fps not in (None, 24, 30, 36):
            raise ValueError("Choose 24, 30 or 36 fps.")
        options = {
            "layout": layout,
            "compare_run_id": other or None,
            "sync_gate_m": float(payload.get("sync_gate_m") or 0.0),
            "compare_sync": choice("compare_sync", "ghost", VALID_COMPARE_SYNCS),
            "side_cameras": choice("side_cameras", "auto", VALID_SIDE_MODES),
            "units": choice("units", "imperial", VALID_UNITS),
            "segment_id": payload.get("segment_id") or None,
            "include_maps": bool(payload.get("include_maps", True)),
            "quality": normalize_quality(payload.get("quality", "master")),
            "fps": fps,
        }

        def work(report):
            movie = render_run_video(event_dir, run_id, progress_cb=report, **options)
            url = f"/api/events/{quote(event_dir.name, safe='')}/exports/{quote(movie['filename'], safe='')}"
            result = {**movie, "output_url": url, "download_url": f"{url}?download=1"}
            return result, f"Rendered {movie['filename']} ({movie['duration_s']:.1f} s)"

        job = self.server.jobs.start(event_dir.name, "film", f"Queued {layout} for {run_id}…", work)
        self.send_json({"ok": True, "job_id": job.job_id}, status=202)

    def _get_films(self, event: str) -> None:
        event_dir = self._event(event)
        folder = event_dir / "processed" / "raceapp" / "exports"
        items = movies(folder, f"/api/events/{quote(event_dir.name, safe='')}/exports/")
        if self.query.get("library") == "1":
            self.send_body(page(folder, event_dir.name, items), "text/html; charset=utf-8")
        else:
            self.send_json({"exports": items})

    def _get_film(self, event: str, filename: str) -> None:
        path = safe_resolve(self._event(event) / "processed" / "raceapp" / "exports", filename)
        saved = {"Content-Disposition": f'attachment; filename="{filename}"'}
        self._send_file(path, saved if self.query.get("download") == "1" else {})

    def _get_media(self, event: str, relpath: str) -> None:
        self._send_file(safe_resolve(self._event(event), relpath), {})

    def _send_file(self, path: Path | None, headers: dict[str, str]) -> None:
        """Stream a recording or a film. A video player asks for byte ranges."""
        if not path or not path.is_file():
            raise FileNotFoundError("This file is not on this computer.")
        size = path.stat().st_size
        start, end, status = 0, size - 1, HTTPStatus.OK
        if wanted := self.headers.get("Range"):
            span = parse_byte_range(wanted, size)
            if span is None:
                self.send_body(b"", "text/plain", HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE, Content_Range=f"bytes */{size}")
                return
            (start, end), status = span, HTTPStatus.PARTIAL_CONTENT
            headers = {**headers, "Content-Range": f"bytes {start}-{end}/{size}"}
        self.send_response(status)
        self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        for key, value in {"Cache-Control": "public, max-age=3600", **headers}.items():
            self.send_header(key, value)
        self.end_headers()
        if self.command == "HEAD":
            return
        with path.open("rb") as f:
            f.seek(start)
            left = end - start + 1
            while left and (chunk := f.read(min(CHUNK_SIZE, left))):
                self.wfile.write(chunk)
                left -= len(chunk)

    def _get_page(self, path: str) -> None:
        file = safe_resolve(WEB_DIR, path.strip("/") or "index.html")
        if not file or not file.is_file():
            raise FileNotFoundError(f"There is no page {path}.")
        kind = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        if kind.startswith("text/") or kind == "application/javascript":
            kind += "; charset=utf-8"
        self.send_body(file.read_bytes(), kind, Cache_Control="no-cache")


def create_server(
    workspace_root: str | Path,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> RaceAppServer:
    """Create a configured RaceAppServer (use port=0 for ephemeral port in tests)."""
    return RaceAppServer((host, port), Path(workspace_root).resolve())


def start_background_server(
    workspace_root: str | Path,
    host: str = "127.0.0.1",
    port: int = 0,
) -> tuple[RaceAppServer, threading.Thread, str]:
    """Start server in a daemon thread and return (server, thread, base_url)."""
    srv = create_server(workspace_root, host=host, port=port)
    actual_port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
    t.start()
    return srv, t, f"http://{host}:{actual_port}"
