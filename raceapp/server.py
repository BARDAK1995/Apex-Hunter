"""Local-first Motorsport Analysis HTTP/API server (Python 3.10+ stdlib only).

Features:
- Strict path-confined RFC 7233 HTTP 206 byte-range video streaming for native H.264 TeslaCam MP4s.
- Streaming MP4/ZIP upload with immediate Tesla encrypted TTV header detection.
- Async pipeline processing with Server-Sent Events (SSE) progress feed.
- Atomic persistence for race-day official times, cone penalties, DNFs, and start/finish gate tuning.
- On-demand cone evidence thumbnail extraction and compact offline HTML+JSON report export.
- Cross-site protection: the Host header must name this server, and a state-changing request
  that carries an Origin header must come from this server's own origin.
"""
from __future__ import annotations

import ipaddress
import json
import mimetypes
import os
import re
import shutil
import tempfile
import threading
import time
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse, urlsplit

from raceapp import __version__
from raceapp.pipeline import JobManager, check_available_stages, run_pipeline


WEB_DIR = Path(__file__).resolve().parent / "web"

IGNORED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "raceapp",
    "docs",
    "tests",
    "encripted",
    "encrypted",
    "node_modules",
}

# Bind addresses that listen on every interface of the machine.
WILDCARD_HOSTS = {"", "0.0.0.0", "::"}
STATE_CHANGING_METHODS = {"POST", "PUT", "DELETE", "PATCH"}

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


def is_loopback_host(host: str) -> bool:
    """True when host names the loopback interface (localhost, 127.0.0.0/8 or ::1)."""
    name = host.strip("[]").lower()
    if name == "localhost":
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def _split_netloc(netloc: str) -> tuple[str, int] | None:
    """Split a Host header or URL authority into (lowercase host name, port); None if malformed."""
    try:
        parts = urlsplit("//" + netloc)
        name, port = parts.hostname, parts.port
    except ValueError:
        return None
    if not name:
        return None
    return name, 80 if port is None else port


def _same_origin(origin: str, host: str) -> bool:
    """True when the Origin header names the same server as the Host header.

    Loopback names are equivalent, so a page opened as localhost may post to 127.0.0.1.
    """
    try:
        parts = urlsplit(origin)
    except ValueError:
        return False
    if parts.scheme != "http":
        return False
    a, b = _split_netloc(parts.netloc), _split_netloc(host)
    if a is None or b is None:
        return False
    return a == b or (a[1] == b[1] and is_loopback_host(a[0]) and is_loopback_host(b[0]))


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


def mark_clip_files_on_disk(run_doc: dict[str, Any], event_dir: Path) -> None:
    """Add to each camera clip of run_doc the list "files_on_disk" of its video relpaths that exist.

    The media endpoint serves exactly these files, so the UI requests no clip that is missing
    (for example in a copy of the repository without raw/ video).
    """
    for clip in (run_doc.get("cameras") or {}).get("clips") or []:
        relpaths = {clip.get("relpath"), *(clip.get("files") or {}).values()}
        on_disk = []
        for rp in relpaths:
            target = safe_resolve(event_dir, rp) if isinstance(rp, str) else None
            if target is not None and target.is_file():
                on_disk.append(rp)
        clip["files_on_disk"] = sorted(on_disk)


def detect_ttv_encrypted(path: Path) -> bool:
    """Detect proprietary encrypted Tesla dashcam files before ffprobe/extraction.

    All real encrypted Tesla clips start with the 5-byte prefix \\x00\\x00\\x00\\x00\\x02
    (followed by random IV/nonce bytes), whereas standard decrypted MP4s have
    head[4:8] == b'ftyp'.
    """
    try:
        with path.open("rb") as f:
            head = f.read(32)
    except OSError:
        return False
    if len(head) < 12:
        return False
    if head[4:8] == b"ftyp":
        return False
    if head[:5] == b"\x00\x00\x00\x00\x02":
        return True
    if b"\x02TTV" in head[:16] or b"TTV" in head[:12]:
        return True
    return False


def discover_events(workspace_root: Path) -> list[dict[str, Any]]:
    """Discover event directories under workspace_root."""
    root = workspace_root.resolve()
    events: list[dict[str, Any]] = []
    used_ids: set[str] = set()

    if not root.is_dir():
        return events

    for child in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if not child.is_dir():
            continue
        if child.name.startswith(".") or child.name.lower() in IGNORED_DIRS:
            continue
        has_raw = (child / "raw").is_dir()
        bundle_path = child / "processed" / "raceapp" / "event_bundle.json"
        has_bundle = bundle_path.is_file()
        event_meta_path = child / "configs" / "event.json"
        has_event_meta = event_meta_path.is_file()
        has_configs = (child / "configs").is_dir()
        if not (has_raw or has_bundle or has_event_meta or has_configs):
            continue

        base_id = slugify(child.name)
        eid = base_id
        suffix = 2
        while eid in used_ids:
            eid = f"{base_id}-{suffix}"
            suffix += 1
        used_ids.add(eid)

        raw_count = 0
        if has_raw:
            seen_raw_names: set[str] = set()
            for dirpath, dirnames, files in os.walk(child / "raw"):
                dirnames[:] = [d for d in dirnames if not d.startswith(".") and d != "__MACOSX"]
                for fn in files:
                    if fn.startswith(".") or fn.startswith("._"):
                        continue
                    low = fn.lower()
                    # Skip Tesla SavedClips summary file (event.mp4) and deduplicate overlapping SavedClips copies
                    if low == "event.mp4":
                        continue
                    if low.endswith(".mp4") or low.endswith(".zip"):
                        seen_raw_names.add(low)
            raw_count = len(seen_raw_names)

        run_count = 0
        best_time_s = None
        last_processed = None
        event_date = None
        event_location = None
        cone_count = 0
        if has_event_meta:
            try:
                em = json.loads(event_meta_path.read_text(encoding="utf-8"))
                event_date = em.get("date")
                event_location = em.get("location")
            except Exception:
                pass
        if has_bundle:
            try:
                st = bundle_path.stat()
                last_processed = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat()
                bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
                runs = bundle.get("runs") or []
                run_count = len(runs)
                event_date = bundle.get("date") or event_date
                cone_count = len(bundle.get("cones") or [])
                opt = bundle.get("theoretical_optimal") or {}
                best_time_s = opt.get("best_clean_time_s")
                if best_time_s is None and runs:
                    times = [
                        r.get("official_time_s") or r.get("telemetry_time_s") or r.get("elapsed_s")
                        for r in runs
                        if not r.get("dnf") and not r.get("is_partial") and (r.get("activity_type", "race") == "race")
                    ]
                    times = [t for t in times if isinstance(t, (int, float)) and t > 0]
                    if times:
                        best_time_s = min(times)
            except Exception:
                pass

        events.append(
            {
                "id": eid,
                "name": child.name,
                "dir_name": child.name,
                "path": str(child),
                "has_bundle": has_bundle,
                "raw_clip_count": raw_count,
                "run_count": run_count,
                "cone_count": cone_count,
                "best_time_s": round(best_time_s, 3) if isinstance(best_time_s, (int, float)) else None,
                "date": event_date,
                "location": event_location,
                "last_processed_iso": last_processed,
                "status": "ready" if has_bundle else ("needs_processing" if raw_count > 0 else "empty"),
            }
        )
    # List processed/ready events first, then unprocessed events alphabetically
    events.sort(key=lambda e: (not e["has_bundle"], e["name"].lower()))
    return events


def resolve_event_dir(workspace_root: Path, event_ref: str) -> tuple[str, Path] | None:
    """Resolve an event by slug ID or exact folder name."""
    ref_clean = unquote(event_ref).strip()
    ref_low = ref_clean.lower()
    for ev in discover_events(workspace_root):
        if ev["id"] == ref_clean or ev["id"].lower() == ref_low or ev["dir_name"].lower() == ref_low:
            return ev["id"], Path(ev["path"])
    return None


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


def _parse_multipart_files(content_type: str, body: bytes) -> list[tuple[str, bytes]]:
    """Minimal RFC 7578 multipart/form-data file extractor (Python 3.12+ stdlib)."""
    m = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', content_type, re.I)
    if not m:
        return []
    boundary = (m.group(1) or m.group(2)).encode("latin-1")
    delim = b"--" + boundary
    parts = body.split(delim)
    files: list[tuple[str, bytes]] = []
    for part in parts[1:]:
        if part.startswith(b"--"):
            break
        part = part.lstrip(b"\r\n")
        sep_idx = part.find(b"\r\n\r\n")
        if sep_idx < 0:
            continue
        header_blob = part[:sep_idx].decode("utf-8", errors="replace")
        payload = part[sep_idx + 4 :]
        if payload.endswith(b"\r\n"):
            payload = payload[:-2]
        fn_match = re.search(r'filename="([^"]+)"', header_blob, re.I)
        if not fn_match:
            fn_match = re.search(r"filename=([^;\r\n]+)", header_blob, re.I)
        if fn_match:
            files.append((fn_match.group(1).strip().strip('"'), payload))
    return files


def _fallback_extract_frame_jpeg(video_path: Path, pts_s: float, bbox_norm: list[float] | None = None) -> bytes | None:
    """Fallback OpenCV single-frame extractor (used if vision.extract_cone_thumb is unavailable)."""
    try:
        import cv2
    except Exception:
        return None
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return None
    try:
        cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, float(pts_s) * 1000.0))
        ok, frame = cap.read()
        if not ok or frame is None:
            return None
        h, w = frame.shape[:2]
        if bbox_norm and len(bbox_norm) == 4:
            x0, y0, x1, y1 = [float(v) for v in bbox_norm]
            px0, py0 = int(max(0, x0 * w)), int(max(0, y0 * h))
            px1, py1 = int(min(w, x1 * w)), int(min(h, y1 * h))
            # Draw orange highlight box and pad crop for visual context
            cv2.rectangle(frame, (px0, py0), (px1, py1), (60, 155, 255), max(2, w // 450))
            cx, cy = (px0 + px1) // 2, (py0 + py1) // 2
            bw, bh = max(px1 - px0, 24), max(py1 - py0, 24)
            pad_w, pad_h = max(bw * 3, 220), max(bh * 3, 160)
            cx0, cy0 = max(0, cx - pad_w), max(0, cy - pad_h)
            cx1, cy1 = min(w, cx + pad_w), min(h, cy + pad_h)
            frame = frame[cy0:cy1, cx0:cx1]
        elif w > 960:
            scale = 960.0 / w
            frame = cv2.resize(frame, (960, int(round(h * scale))), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 86])
        return buf.tobytes() if ok else None
    finally:
        cap.release()


def build_offline_export_html(event_id: str, event_dir: Path) -> Path:
    """Create a compact standalone offline HTML+JSON snapshot (no base64 video bloat)."""
    raceapp_dir = event_dir / "processed" / "raceapp"
    bundle_path = raceapp_dir / "event_bundle.json"
    if not bundle_path.is_file():
        raise FileNotFoundError("Event has not been processed yet (missing event_bundle.json).")

    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    runs_data: dict[str, Any] = {}
    runs_dir = raceapp_dir / "runs"
    if runs_dir.is_dir():
        for rp in sorted(runs_dir.glob("*.json")):
            try:
                runs_data[rp.stem] = json.loads(rp.read_text(encoding="utf-8"))
            except Exception:
                pass

    snapshot = {
        "offline": True,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "event_id": event_id,
        "event_name": event_dir.name,
        "bundle": bundle,
        "runs": runs_data,
    }
    payload_js = json.dumps(snapshot, allow_nan=False, separators=(",", ":")).replace("</", "<\\/")

    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    css = (WEB_DIR / "styles.css").read_text(encoding="utf-8")

    # Inline CSS and bundle all ES module JS cleanly into one self-contained script
    js_order = [
        "store.js",
        "map_view.js",
        "telemetry_view.js",
        "gg_view.js",
        "video_deck.js",
        "segments_view.js",
        "paddock_view.js",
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
    out_path = export_dir / f"{event_id}_report.html"
    tmp = out_path.with_suffix(".html.tmp")
    tmp.write_text(html, encoding="utf-8")
    tmp.replace(out_path)
    return out_path


class RaceAppServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], workspace_root: Path) -> None:
        self.workspace_root = workspace_root.resolve()
        self.jobs = JobManager()
        self.bind_host = server_address[0].strip("[]").lower()
        super().__init__(server_address, RaceAppRequestHandler)

    def is_own_host(self, host_header: str) -> bool:
        """True when a Host header names this server: a loopback name or the bound host, with the bound port.

        A wildcard bind serves every address of the machine, so any IP literal is accepted then.
        Any other host name is refused, which blocks DNS rebinding.
        """
        parts = _split_netloc(host_header)
        if parts is None or parts[1] != self.server_address[1]:
            return False
        name = parts[0]
        if is_loopback_host(name) or name == self.bind_host:
            return True
        if self.bind_host in WILDCARD_HOSTS:
            try:
                ipaddress.ip_address(name)
                return True
            except ValueError:
                return False
        return False

    def handle_error(self, request: Any, client_address: Any) -> None:
        import sys
        _, exc, _ = sys.exc_info()
        if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
            return
        super().handle_error(request, client_address)


class RaceAppRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: RaceAppServer

    def log_message(self, format: str, *args: Any) -> None:
        # Quiet normal polling/range noise unless RACEAPP_DEBUG=1
        if os.environ.get("RACEAPP_DEBUG") == "1":
            super().log_message(format, *args)

    # ---------- Response Helpers ----------
    def send_json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, allow_nan=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_error_json(self, status: int, message: str, code: str | None = None) -> None:
        payload: dict[str, Any] = {"ok": False, "error": message}
        if code:
            payload["code"] = code
        self.send_json(payload, status=status)

    def read_json_body(self, max_bytes: int = 5 * 1024 * 1024) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        if length > max_bytes:
            raise ValueError("JSON payload too large")
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    # ---------- Dispatch ----------
    def parse_request(self) -> bool:
        """Parse the request line and headers, then refuse requests from other sites."""
        if not super().parse_request():
            return False
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        if not self.server.is_own_host(host):
            status, message = 421, f"Host header does not name this server: {host!r}"
        elif self.command in STATE_CHANGING_METHODS and origin is not None and not _same_origin(origin, host):
            status, message = 403, f"Cross-origin {self.command} refused from {origin!r}"
        else:
            return True
        self.close_connection = True
        self.send_error_json(status, message)
        return False

    def do_HEAD(self) -> None:
        self._handle_get_or_head(head_only=True)

    def do_GET(self) -> None:
        self._handle_get_or_head(head_only=False)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)
        try:
            if path == "/api/events":
                self._api_create_event()
                return

            m = re.fullmatch(r"/api/events/([^/]+)/upload", path)
            if m:
                self._api_upload(m.group(1), qs)
                return

            m = re.fullmatch(r"/api/events/([^/]+)/process", path)
            if m:
                self._api_process(m.group(1))
                return

            m = re.fullmatch(r"/api/events/([^/]+)/export", path)
            if m:
                self._api_export(m.group(1))
                return

            m = re.fullmatch(r"/api/events/([^/]+)/export-video", path)
            if m:
                self._api_export_video(m.group(1))
                return

            self.send_error_json(404, f"Unknown POST endpoint: {path}")
        except ValueError as exc:
            self.send_error_json(400, str(exc))
        except FileNotFoundError as exc:
            self.send_error_json(404, str(exc))
        except Exception as exc:
            self.send_error_json(500, str(exc))

    def do_PUT(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)
        try:
            m = re.fullmatch(r"/api/events/([^/]+)/runs/([^/]+)/meta", path)
            if m:
                self._api_put_run_meta(m.group(1), unquote(m.group(2)), qs)
                return

            m = re.fullmatch(r"/api/events/([^/]+)/gates", path)
            if m:
                self._api_put_gates(m.group(1), qs)
                return

            self.send_error_json(404, f"Unknown PUT endpoint: {path}")
        except ValueError as exc:
            self.send_error_json(400, str(exc))
        except FileNotFoundError as exc:
            self.send_error_json(404, str(exc))
        except Exception as exc:
            self.send_error_json(500, str(exc))

    def _handle_get_or_head(self, head_only: bool) -> None:
        parsed = urlparse(self.path)
        raw_path = parsed.path
        path = raw_path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)

        try:
            if path == "/api/health":
                self.send_json(
                    {
                        "ok": True,
                        "version": __version__,
                        "stages": check_available_stages(),
                    }
                )
                return

            if path == "/api/events":
                self.send_json({"events": discover_events(self.server.workspace_root)})
                return

            if path == "/api/jobs":
                ev_filter = qs.get("event_id", [None])[0]
                self.send_json({"jobs": self.server.jobs.list_jobs(ev_filter)})
                return

            m = re.fullmatch(r"/api/jobs/([^/]+)", path)
            if m:
                job = self.server.jobs.get_job(m.group(1))
                if not job:
                    self.send_error_json(404, "Job not found")
                    return
                self.send_json(job.snapshot())
                return

            m = re.fullmatch(r"/api/jobs/([^/]+)/events", path)
            if m:
                self._api_job_sse(m.group(1))
                return

            m = re.fullmatch(r"/api/events/([^/]+)/bundle", path)
            if m:
                self._api_get_bundle(m.group(1))
                return

            m = re.fullmatch(r"/api/events/([^/]+)/runs/([^/]+)", path)
            if m:
                self._api_get_run(m.group(1), unquote(m.group(2)))
                return

            m = re.fullmatch(r"/api/events/([^/]+)/cone-thumb/([^/]+)", path)
            if m:
                self._api_cone_thumb(m.group(1), unquote(m.group(2)), head_only=head_only)
                return

            m = re.fullmatch(r"/api/events/([^/]+)/frame", path)
            if m:
                self._api_frame_snapshot(m.group(1), qs, head_only=head_only)
                return

            m = re.fullmatch(r"/api/events/([^/]+)/export/([^/]+)", path)
            if m:
                self._api_download_export(m.group(1), unquote(m.group(2)), head_only=head_only)
                return

            m = re.fullmatch(r"/api/events/([^/]+)/exports", path)
            if m:
                self._api_list_video_exports(m.group(1))
                return

            m = re.fullmatch(r"/api/events/([^/]+)/exports/([^/]+)", path)
            if m:
                self._api_stream_video_export(m.group(1), unquote(m.group(2)), qs, head_only=head_only)
                return

            # Byte-range video & media streaming (both URL styles supported)
            m = re.fullmatch(r"/api/media/([^/]+)/(.+)", raw_path)
            if not m:
                m = re.fullmatch(r"/api/events/([^/]+)/media/(.+)", raw_path)
            if m:
                self._api_stream_media(m.group(1), unquote(m.group(2)), qs, head_only=head_only)
                return

            # Static SPA files
            self._serve_static(raw_path, head_only=head_only)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as exc:
            try:
                self.send_error_json(500, str(exc))
            except Exception:
                pass

    # ---------- API Handlers ----------
    def _api_create_event(self) -> None:
        payload = self.read_json_body()
        raw_name = str(payload.get("name", "")).strip()
        if not raw_name:
            raise ValueError("Event name is required.")
        safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", raw_name).strip(" .")
        if not safe_name or safe_name.lower() in IGNORED_DIRS:
            raise ValueError("Invalid event folder name.")
        event_dir = (self.server.workspace_root / safe_name).resolve()
        if not event_dir.is_relative_to(self.server.workspace_root):
            raise ValueError("Event folder escapes workspace.")
        (event_dir / "raw").mkdir(parents=True, exist_ok=True)
        (event_dir / "configs").mkdir(parents=True, exist_ok=True)
        (event_dir / "processed").mkdir(parents=True, exist_ok=True)
        event_meta = event_dir / "configs" / "event.json"
        if not event_meta.exists():
            atomic_write_json(
                event_meta,
                {
                    "name": safe_name,
                    "date": datetime.now().date().isoformat(),
                    "location": str(payload.get("location", "")).strip(),
                },
            )
        resolved = resolve_event_dir(self.server.workspace_root, safe_name)
        eid = resolved[0] if resolved else slugify(safe_name)
        self.send_json({"ok": True, "id": eid, "name": safe_name, "path": str(event_dir)}, status=201)

    def _api_get_bundle(self, event_ref: str) -> None:
        resolved = resolve_event_dir(self.server.workspace_root, event_ref)
        if not resolved:
            self.send_error_json(404, f"Event not found: {event_ref}")
            return
        eid, event_dir = resolved
        # Auto-ensure raw/ and processed/ exist (git pull on MacBook omits gitignored raw/ & processed/)
        (event_dir / "raw").mkdir(parents=True, exist_ok=True)
        (event_dir / "processed").mkdir(parents=True, exist_ok=True)
        bundle_path = event_dir / "processed" / "raceapp" / "event_bundle.json"
        if not bundle_path.is_file():
            # Return structured unprocessed state so the UI renders clean empty/upload state
            ev_meta = next((e for e in discover_events(self.server.workspace_root) if e["id"] == eid), {})
            self.send_json(
                {
                    "event_id": eid,
                    "name": event_dir.name,
                    "status": "unprocessed",
                    "raw_clip_count": ev_meta.get("raw_clip_count", 0),
                    "runs": [],
                    "cones": [],
                    "segments": [],
                    "coaching_summary": [],
                    "issues": [],
                }
            )
            return
        timings_path = event_dir / "processed" / "raceapp" / "last_run_timings.json"
        if timings_path.is_file():
            try:
                bundle_doc = json.loads(bundle_path.read_text(encoding="utf-8"))
                bundle_doc["last_run_timings"] = json.loads(timings_path.read_text(encoding="utf-8"))
                raw_bytes = json.dumps(bundle_doc, ensure_ascii=False).encode("utf-8")
            except Exception:
                raw_bytes = bundle_path.read_bytes()
        else:
            raw_bytes = bundle_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw_bytes)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(raw_bytes)

    def _api_get_run(self, event_ref: str, run_id: str) -> None:
        resolved = resolve_event_dir(self.server.workspace_root, event_ref)
        if not resolved:
            self.send_error_json(404, f"Event not found: {event_ref}")
            return
        _, event_dir = resolved
        if not re.fullmatch(r"[A-Za-z0-9._-]+", run_id):
            self.send_error_json(400, "Invalid run_id")
            return
        run_path = safe_resolve(event_dir / "processed" / "raceapp" / "runs", f"{run_id}.json")
        if not run_path or not run_path.is_file():
            self.send_error_json(404, f"Run data not found: {run_id}")
            return
        run_doc = json.loads(run_path.read_text(encoding="utf-8"))
        mark_clip_files_on_disk(run_doc, event_dir)
        self.send_json(run_doc)

    def _api_upload(self, event_ref: str, qs: dict[str, list[str]]) -> None:
        resolved = resolve_event_dir(self.server.workspace_root, event_ref)
        if not resolved:
            self.send_error_json(404, f"Event not found: {event_ref}")
            return
        eid, event_dir = resolved
        raw_dir = event_dir / "raw"
        raw_dir.mkdir(parents=True, exist_ok=True)

        content_type = self.headers.get("Content-Type", "")
        content_len = int(self.headers.get("Content-Length", "0") or "0")
        if content_len <= 0:
            raise ValueError("Empty upload body")

        saved_files: list[dict[str, Any]] = []

        def sanitize_dest(filename: str, subdir: str = "") -> Path:
            base = Path(filename.replace("\\", "/")).name
            base = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", base).strip(" .")
            if not base:
                raise ValueError("Invalid filename")
            ext = Path(base).suffix.lower()
            if ext not in (".mp4", ".zip", ".json", ".csv"):
                raise ValueError(f"Unsupported upload file type: {ext or 'none'} (expected .mp4 or .zip)")
            target_dir = raw_dir
            if subdir:
                clean_sub = "/".join(p for p in subdir.replace("\\", "/").split("/") if p and p not in (".", "..") and ":" not in p)
                if clean_sub:
                    target_dir = raw_dir / clean_sub
            target_dir.mkdir(parents=True, exist_ok=True)
            resolved_target = (target_dir / base).resolve()
            if not resolved_target.is_relative_to(raw_dir.resolve()):
                raise ValueError("Upload target escapes raw/")
            return resolved_target

        if "multipart/form-data" in content_type.lower():
            # Bounded multipart read (suitable for curl / form uploads; browser uses raw streaming mode)
            if content_len > 1500 * 1024 * 1024:
                raise ValueError("Multipart upload exceeds 1.5 GB; use raw streaming upload header X-Filename.")
            body = self.rfile.read(content_len)
            files = _parse_multipart_files(content_type, body)
            if not files:
                raise ValueError("No files found in multipart payload")
            subdir = qs.get("subdir", ["uploads"])[0]
            for fn, data in files:
                dest = sanitize_dest(fn, subdir)
                tmp = dest.with_suffix(dest.suffix + ".part")
                tmp.write_bytes(data)
                tmp.replace(dest)
                warning = "encrypted_ttv" if dest.suffix.lower() == ".mp4" and detect_ttv_encrypted(dest) else None
                saved_files.append(
                    {
                        "filename": dest.name,
                        "relpath": dest.relative_to(event_dir).as_posix(),
                        "bytes": len(data),
                        "warning": warning,
                    }
                )
        else:
            raw_fn = qs.get("filename", [None])[0] or self.headers.get("X-Filename")
            if not raw_fn:
                raise ValueError("Provide filename query param or X-Filename header for streaming upload.")
            subdir = qs.get("subdir", [self.headers.get("X-Subdir", "uploads")])[0]
            dest = sanitize_dest(unquote(raw_fn), subdir)
            tmp = dest.with_suffix(dest.suffix + ".part")
            remaining = content_len
            written = 0
            try:
                with tmp.open("wb") as out:
                    while remaining > 0:
                        chunk = self.rfile.read(min(UPLOAD_CHUNK_SIZE, remaining))
                        if not chunk:
                            break
                        out.write(chunk)
                        written += len(chunk)
                        remaining -= len(chunk)
                if written != content_len:
                    tmp.unlink(missing_ok=True)
                    raise ValueError(f"Incomplete upload ({written}/{content_len} bytes)")
                tmp.replace(dest)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
            warning = "encrypted_ttv" if dest.suffix.lower() == ".mp4" and detect_ttv_encrypted(dest) else None
            saved_files.append(
                {
                    "filename": dest.name,
                    "relpath": dest.relative_to(event_dir).as_posix(),
                    "bytes": written,
                    "warning": warning,
                }
            )

        self.send_json({"ok": True, "event_id": eid, "files": saved_files}, status=201)

    def _api_process(self, event_ref: str) -> None:
        resolved = resolve_event_dir(self.server.workspace_root, event_ref)
        if not resolved:
            self.send_error_json(404, f"Event not found: {event_ref}")
            return
        eid, event_dir = resolved
        payload = self.read_json_body()
        mode = str(payload.get("mode", "full"))
        if mode not in ("full", "fast", "analytics_only", "vision_only"):
            raise ValueError(f"Unsupported mode: {mode}")
        skip_vision = bool(payload.get("skip_vision", False))
        fast_mode = bool(payload.get("fast_mode", False))
        gate_overrides = payload.get("gate_overrides")
        job = self.server.jobs.start_job(
            eid,
            event_dir,
            mode=mode,
            skip_vision=skip_vision,
            fast_mode=fast_mode,
            gate_overrides=gate_overrides,
        )
        self.send_json({"ok": True, "job_id": job.job_id, "job": job.snapshot()}, status=202)

    def _api_job_sse(self, job_id: str) -> None:
        job = self.server.jobs.get_job(job_id)
        if not job:
            self.send_error_json(404, "Job not found")
            return
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        if self.command == "HEAD":
            return
        for chunk in self.server.jobs.iter_sse(job_id):
            self.wfile.write(chunk)
            self.wfile.flush()

    def _api_put_run_meta(self, event_ref: str, run_id: str, qs: dict[str, list[str]]) -> None:
        resolved = resolve_event_dir(self.server.workspace_root, event_ref)
        if not resolved:
            self.send_error_json(404, f"Event not found: {event_ref}")
            return
        eid, event_dir = resolved
        if not re.fullmatch(r"[A-Za-z0-9._-]+", run_id):
            raise ValueError("Invalid run_id")
        payload = self.read_json_body()

        overrides_path = event_dir / "configs" / "run_overrides.json"
        if overrides_path.is_file():
            try:
                doc = json.loads(overrides_path.read_text(encoding="utf-8"))
            except Exception:
                doc = {}
        else:
            doc = {}
        runs_map = doc.setdefault("runs", {})
        entry = dict(runs_map.get(run_id, {}))

        allowed = {
            "official_time_s": (int, float, type(None)),
            "cone_penalties": (int, float, type(None)),
            "dnf": (bool, type(None)),
            "label": (str, type(None)),
            "notes": (str, type(None)),
            "excluded": (bool, type(None)),
            "run_number": (int, type(None)),
        }
        for key, types in allowed.items():
            if key in payload:
                val = payload[key]
                if val is None or val == "":
                    entry.pop(key, None)
                else:
                    if key == "official_time_s":
                        val = float(val)
                        if val <= 0 or val > 3600:
                            raise ValueError("official_time_s must be between 0 and 3600")
                    elif key == "cone_penalties":
                        val = int(val)
                        if val < 0 or val > 50:
                            raise ValueError("cone_penalties must be between 0 and 50")
                    elif key == "run_number":
                        val = int(val)
                    elif key in ("dnf", "excluded"):
                        val = bool(val)
                    elif key in ("label", "notes"):
                        val = str(val).strip()[:240]
                    entry[key] = val

        if entry:
            runs_map[run_id] = entry
        else:
            runs_map.pop(run_id, None)
        doc["updated_at"] = datetime.now(timezone.utc).isoformat()
        atomic_write_json(overrides_path, doc)

        recompute_flag = qs.get("recompute", ["1"])[0].lower() not in ("0", "false", "no")
        recomputed = False
        recompute_warning = None
        if recompute_flag and (event_dir / "processed" / "raceapp" / "runs_manifest.json").is_file():
            if check_available_stages().get("analytics"):
                try:
                    run_pipeline(event_dir, mode="analytics_only")
                    recomputed = True
                except Exception as exc:
                    recompute_warning = str(exc)

        self.send_json(
            {
                "ok": True,
                "event_id": eid,
                "run_id": run_id,
                "override": entry,
                "recomputed": recomputed,
                "warning": recompute_warning,
            }
        )

    def _api_put_gates(self, event_ref: str, qs: dict[str, list[str]]) -> None:
        resolved = resolve_event_dir(self.server.workspace_root, event_ref)
        if not resolved:
            self.send_error_json(404, f"Event not found: {event_ref}")
            return
        eid, event_dir = resolved
        payload = self.read_json_body()
        gates_path = event_dir / "configs" / "course_gates.json"

        if payload.get("reset"):
            gates_path.unlink(missing_ok=True)
            saved: dict[str, Any] | None = None
        else:
            existing = {}
            if gates_path.is_file():
                try:
                    existing = json.loads(gates_path.read_text(encoding="utf-8"))
                except Exception:
                    existing = {}
            for gate_key in ("start_gate", "finish_gate"):
                if gate_key in payload and payload[gate_key] is not None:
                    g = payload[gate_key]
                    if not isinstance(g, dict):
                        raise ValueError(f"{gate_key} must be an object")
                    east = float(g["east_m"])
                    north = float(g["north_m"])
                    heading = float(g.get("heading_rad", 0.0))
                    clean_gate: dict[str, Any] = {
                        "east_m": east,
                        "north_m": north,
                        "heading_rad": heading,
                        "source": str(g.get("source", "manual")),
                    }
                    if "s_m" in g and g["s_m"] is not None:
                        clean_gate["s_m"] = float(g["s_m"])
                    if g.get("clip_relpath"):
                        clean_gate["clip_relpath"] = str(g["clip_relpath"])
                    if g.get("pts_s") is not None:
                        clean_gate["pts_s"] = float(g["pts_s"])
                    existing[gate_key] = clean_gate
            existing["updated_at"] = datetime.now(timezone.utc).isoformat()
            atomic_write_json(gates_path, existing)
            saved = existing

        recompute_flag = qs.get("recompute", ["1"])[0].lower() not in ("0", "false", "no")
        async_flag = qs.get("async", ["0"])[0].lower() in ("1", "true", "yes")
        job_snap = None
        recomputed = False
        recompute_warning = None

        if recompute_flag and check_available_stages().get("telemetry"):
            if async_flag:
                job = self.server.jobs.start_job(eid, event_dir, mode="fast", gate_overrides=saved)
                job_snap = job.snapshot()
            else:
                try:
                    run_pipeline(event_dir, mode="fast", gate_overrides=saved)
                    recomputed = True
                except Exception as exc:
                    recompute_warning = str(exc)

        self.send_json(
            {
                "ok": True,
                "event_id": eid,
                "gates": saved,
                "recomputed": recomputed,
                "job": job_snap,
                "warning": recompute_warning,
            }
        )

    def _api_cone_thumb(self, event_ref: str, cone_id: str, *, head_only: bool) -> None:
        resolved = resolve_event_dir(self.server.workspace_root, event_ref)
        if not resolved:
            self.send_error_json(404, f"Event not found: {event_ref}")
            return
        _, event_dir = resolved
        safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", cone_id)
        thumb_dir = event_dir / "processed" / "raceapp" / "thumbs"
        thumb_path = thumb_dir / f"{safe_id}.jpg"

        jpeg_bytes: bytes | None = None
        if thumb_path.is_file():
            jpeg_bytes = thumb_path.read_bytes()
        else:
            evidence = None
            for cand in (
                event_dir / "processed" / "raceapp" / "cone_map.json",
                event_dir / "processed" / "raceapp" / "event_bundle.json",
            ):
                if not cand.is_file():
                    continue
                try:
                    data = json.loads(cand.read_text(encoding="utf-8"))
                    for c in data.get("cones") or []:
                        if str(c.get("id")) == str(cone_id):
                            evidence = c.get("evidence")
                            break
                    if evidence:
                        break
                except Exception:
                    continue
            if not evidence:
                self.send_error_json(404, f"No visual evidence for cone: {cone_id}")
                return

            try:
                from raceapp.vision import extract_cone_thumb

                jpeg_bytes = extract_cone_thumb(event_dir, evidence)
            except Exception:
                jpeg_bytes = None

            if not jpeg_bytes and evidence.get("relpath"):
                media_path = safe_resolve(event_dir, str(evidence["relpath"]))
                if media_path and media_path.is_file():
                    jpeg_bytes = _fallback_extract_frame_jpeg(
                        media_path,
                        float(evidence.get("pts_s", 0.0)),
                        evidence.get("bbox_norm"),
                    )

            if jpeg_bytes:
                try:
                    thumb_dir.mkdir(parents=True, exist_ok=True)
                    thumb_path.write_bytes(jpeg_bytes)
                except OSError:
                    pass

        if not jpeg_bytes:
            self.send_error_json(404, f"Could not extract thumbnail for cone: {cone_id}")
            return

        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(jpeg_bytes)))
        self.send_header("Cache-Control", "public, max-age=3600")
        self.end_headers()
        if not head_only:
            self.wfile.write(jpeg_bytes)

    def _api_frame_snapshot(self, event_ref: str, qs: dict[str, list[str]], *, head_only: bool) -> None:
        resolved = resolve_event_dir(self.server.workspace_root, event_ref)
        if not resolved:
            self.send_error_json(404, f"Event not found: {event_ref}")
            return
        _, event_dir = resolved
        relpath = qs.get("relpath", [None])[0]
        t_s = float(qs.get("t", ["0"])[0])
        if not relpath:
            self.send_error_json(400, "Missing relpath query parameter")
            return
        target = safe_resolve(event_dir, unquote(relpath))
        if not target or not target.is_file():
            self.send_error_json(404, "Video file not found")
            return
        jpeg = _fallback_extract_frame_jpeg(target, t_s)
        if not jpeg:
            self.send_error_json(500, "Failed to decode frame")
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(jpeg)))
        self.send_header("Cache-Control", "public, max-age=300")
        self.end_headers()
        if not head_only:
            self.wfile.write(jpeg)

    def _api_export(self, event_ref: str) -> None:
        resolved = resolve_event_dir(self.server.workspace_root, event_ref)
        if not resolved:
            self.send_error_json(404, f"Event not found: {event_ref}")
            return
        eid, event_dir = resolved
        out_path = build_offline_export_html(eid, event_dir)
        self.send_json(
            {
                "ok": True,
                "event_id": eid,
                "filename": out_path.name,
                "size_bytes": out_path.stat().st_size,
                "path": str(out_path),
                "download_url": f"/api/events/{quote(eid)}/export/{quote(out_path.name)}",
            }
        )

    def _api_download_export(self, event_ref: str, filename: str, *, head_only: bool) -> None:
        resolved = resolve_event_dir(self.server.workspace_root, event_ref)
        if not resolved:
            self.send_error_json(404, f"Event not found: {event_ref}")
            return
        _, event_dir = resolved
        target = safe_resolve(event_dir / "processed" / "raceapp" / "export", filename)
        if not target or not target.is_file():
            self.send_error_json(404, "Export file not found")
            return
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Disposition", f'attachment; filename="{target.name}"')
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def _api_export_video(self, event_ref: str) -> None:
        resolved = resolve_event_dir(self.server.workspace_root, event_ref)
        if not resolved:
            self.send_error_json(404, f"Event not found: {event_ref}")
            return
        eid, event_dir = resolved
        payload = self.read_json_body()

        run_id = str(payload.get("run_id") or "").strip()
        if not run_id or not re.fullmatch(r"[A-Za-z0-9._-]+", run_id):
            raise ValueError("Valid run_id is required for video export.")
        if run_id == "_optimal":
            raise ValueError("Select a recorded run (not Theoretical Optimal) as the primary export run.")

        layout = str(payload.get("layout", "three_views")).strip()
        if layout not in ("three_views", "four_views", "front_hud", "compare_ab"):
            raise ValueError(f"Unsupported video layout: {layout}")

        compare_run_id = payload.get("compare_run_id")
        if compare_run_id is not None:
            compare_run_id = str(compare_run_id).strip() or None
            if compare_run_id and not re.fullmatch(r"[A-Za-z0-9._-]+", compare_run_id):
                raise ValueError("Invalid compare_run_id.")
        if layout == "compare_ab" and (not compare_run_id or compare_run_id == "_optimal"):
            raise ValueError("compare_ab layout requires a recorded compare_run_id.")

        compare_sync = str(payload.get("compare_sync", "ghost")).strip()
        if compare_sync not in ("ghost", "distance"):
            raise ValueError(f"Unsupported compare_sync: {compare_sync}")

        side_cameras = str(payload.get("side_cameras", "auto")).strip()
        if side_cameras not in ("auto", "repeaters", "pillars"):
            raise ValueError(f"Unsupported side_cameras: {side_cameras}")

        units = str(payload.get("units", "imperial")).strip()
        if units not in ("imperial", "metric"):
            raise ValueError(f"Unsupported units: {units}")

        segment_id = payload.get("segment_id")
        if segment_id is not None:
            segment_id = str(segment_id).strip() or None

        raw_quality = str(payload.get("quality", "master")).strip().lower()
        quality_aliases = {
            "master": "master",
            "2.9k": "master",
            "native": "master",
            "high_1080p": "high_1080p",
            "1080p": "high_1080p",
            "fast_720p": "fast_720p",
            "720p": "fast_720p",
        }
        quality = quality_aliases.get(raw_quality)
        if not quality:
            raise ValueError(f"Unsupported quality: {raw_quality!r} (expected master, high_1080p, or fast_720p).")

        raw_fps = payload.get("fps")
        if raw_fps is None or raw_fps == "":
            fps = 30 if quality == "fast_720p" else 36
        else:
            fps = int(raw_fps)
            if fps not in (24, 30, 36):
                raise ValueError("fps must be 24, 30, or 36.")

        params = {
            "run_id": run_id,
            "layout": layout,
            "compare_run_id": compare_run_id,
            "sync_gate_m": float(payload.get("sync_gate_m", 0.0) or 0.0),
            "compare_sync": compare_sync,
            "side_cameras": side_cameras,
            "units": units,
            "segment_id": segment_id,
            "include_maps": bool(payload.get("include_maps", True)),
            "quality": quality,
            "fps": fps,
        }
        job = self.server.jobs.start_video_export_job(eid, event_dir, params)
        self.send_json({"ok": True, "job_id": job.job_id, "job": job.snapshot()}, status=202)

    def _api_list_video_exports(self, event_ref: str) -> None:
        resolved = resolve_event_dir(self.server.workspace_root, event_ref)
        if not resolved:
            self.send_error_json(404, f"Event not found: {event_ref}")
            return
        eid, event_dir = resolved
        exports_dir = event_dir / "processed" / "raceapp" / "exports"
        items: list[dict[str, Any]] = []
        if exports_dir.is_dir():
            for fp in exports_dir.glob("*.mp4"):
                if not fp.is_file() or fp.name.startswith("."):
                    continue
                try:
                    st = fp.stat()
                except OSError:
                    continue
                base_url = f"/api/events/{quote(eid, safe='')}/exports/{quote(fp.name, safe='')}"
                items.append(
                    {
                        "filename": fp.name,
                        "size_bytes": st.st_size,
                        "mtime": st.st_mtime,
                        "mtime_iso": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
                        "url": base_url,
                        "download_url": f"{base_url}?download=1",
                    }
                )
        items.sort(key=lambda x: x["mtime"], reverse=True)
        self.send_json({"event_id": eid, "exports": items})

    def _api_stream_video_export(
        self,
        event_ref: str,
        filename: str,
        qs: dict[str, list[str]],
        *,
        head_only: bool,
    ) -> None:
        resolved = resolve_event_dir(self.server.workspace_root, event_ref)
        if not resolved:
            self.send_error_json(404, f"Event not found: {event_ref}")
            return
        _, event_dir = resolved
        target = safe_resolve(event_dir / "processed" / "raceapp" / "exports", filename)
        if not target or not target.is_file():
            self.send_error_json(404, f"Rendered video export not found: {filename}")
            return
        extra = {}
        if qs.get("download", ["0"])[0] in ("1", "true", "yes"):
            extra["Content-Disposition"] = f'attachment; filename="{target.name}"'
        self._send_file_with_ranges(target, head_only=head_only, extra_headers=extra or None)

    def _api_stream_media(self, event_ref: str, relpath: str, qs: dict[str, list[str]], *, head_only: bool) -> None:
        resolved = resolve_event_dir(self.server.workspace_root, event_ref)
        if not resolved:
            self.send_error_json(404, f"Event not found: {event_ref}")
            return
        _, event_dir = resolved
        target = safe_resolve(event_dir, relpath)
        if not target or not target.is_file():
            self.send_error_json(404, f"Media not found: {relpath}")
            return

        rectified_origin_us = 0
        if qs.get("prefer_rectified", ["0"])[0] == "1" and target.name.lower().endswith("-back.mp4"):
            for cand_dir in (
                event_dir / "processed" / "raceapp" / "rectified-back",
                event_dir / "processed" / "cameras" / "rectified-back",
            ):
                cand = cand_dir / target.name
                if cand.is_file():
                    receipt = cand.with_suffix(".json")
                    origin_us = 0
                    if receipt.is_file():
                        try:
                            origin_us = int(json.loads(receipt.read_text(encoding="utf-8")).get("source_origin_us", 0))
                        except Exception:
                            origin_us = -1
                    # Only substitute rectified back seamlessly when origin matches raw PTS (0) and file is readable
                    if origin_us == 0:
                        try:
                            with cand.open("rb") as _probe:
                                _probe.read(8)
                            target = cand
                            rectified_origin_us = 0
                            break
                        except OSError:
                            continue

        self._send_file_with_ranges(target, head_only=head_only, extra_headers={"X-Rectified-Origin-Us": str(rectified_origin_us)})

    def _send_file_with_ranges(
        self,
        file_path: Path,
        *,
        head_only: bool,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        stat = file_path.stat()
        file_size = stat.st_size
        ctype, _ = mimetypes.guess_type(str(file_path))
        if not ctype:
            ctype = "application/octet-stream"

        range_header = self.headers.get("Range")
        if range_header:
            parsed = parse_byte_range(range_header, file_size)
            if parsed is None:
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{file_size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start, end = parsed
            length = end - start + 1
            self.send_response(HTTPStatus.PARTIAL_CONTENT)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", "public, max-age=3600")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            if head_only:
                return
            with file_path.open("rb") as f:
                f.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = f.read(min(CHUNK_SIZE, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        else:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(file_size))
            self.send_header("Cache-Control", "public, max-age=3600")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            if head_only:
                return
            with file_path.open("rb") as f:
                while True:
                    chunk = f.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    self.wfile.write(chunk)

    def _serve_static(self, raw_path: str, *, head_only: bool) -> None:
        rel = unquote(raw_path).lstrip("/")
        if not rel or rel == "/":
            rel = "index.html"
        target = safe_resolve(WEB_DIR, rel)
        if not target or not target.is_file():
            # SPA fallback for clean paths (excluding /api/ or asset extensions)
            if not rel.startswith("api/") and "." not in Path(rel).name:
                target = WEB_DIR / "index.html"
            else:
                self.send_error_json(404, f"Asset not found: {rel}")
                return
        data = target.read_bytes()
        ctype, _ = mimetypes.guess_type(str(target))
        if not ctype:
            ctype = "application/octet-stream"
        if ctype.startswith("text/") or ctype == "application/javascript":
            ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        if not head_only:
            self.wfile.write(data)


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
