"""Check Apex Hunter end to end against the three recorded events.

  server   a race day through the HTTP API, from the first upload to the report
  browser  the dashboard and the race-day page in headless Chrome, Edge or Chromium, with browser_check.mjs
  video    MP4 exports, decoded in full

    python -B tests/verify_app.py
    python -B tests/verify_app.py --footage CHECKOUT_WITH_RAW_CLIPS

The checks run on disposable copies. This repository does not hold the original clips,
so name the folder that does. Without them the checks that need clips are skipped.
"""
from __future__ import annotations

import argparse
import collections
import contextlib
import http.client
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from apexhunter.server import start_background_server

SALEM = "Salem TestnTune"
BACK_TO_SCHOOL = "BacktoSchool"
CRAZYTAXIWAY = "CrazyTaxiway"
EVENTS = (CRAZYTAXIWAY, SALEM, BACK_TO_SCHOOL)  # The newest first.
OUT = Path("processed") / "raceapp"

SALEM_FRONT = "raw/by_date/2026-11-15/front/"
RUN_10 = "2026-11-15_15-16-44-front.mp4", "2026-11-15_15-17-45-front.mp4"  # One run in two files.
RUN_11 = "2026-11-15_15-21-46-front.mp4"


class Suite:
    def __init__(self, footage: Path) -> None:
        self.footage = footage
        self.filmed = all(any((footage / name / "raw").rglob("*.mp4")) for name in EVENTS)
        self.outcomes = collections.Counter()

    def report(self, stage: str, name: str, outcome: str, note: str, seconds: float = 0.0) -> None:
        self.outcomes[outcome] += 1
        print(f"[{outcome}] ({stage}) {name} [{seconds:.1f}s] {note}".rstrip(), flush=True)

    def check(self, stage: str, name: str, fn, *args, needs_clips: bool = False) -> None:
        """Run one check. It fails by an exception and can return a note."""
        if needs_clips and not self.filmed:
            self.report(stage, name, "SKIP", "It needs the clips.")
            return
        started = time.perf_counter()
        try:
            outcome, note = "PASS", fn(*args) or ""
        except Exception as exc:
            traceback.print_exc()
            outcome, note = "FAIL", f"{type(exc).__name__}: {exc}"
        self.report(stage, name, outcome, note, time.perf_counter() - started)

    @contextlib.contextmanager
    def workspace(self):
        """The three events as they are committed, without the entries of the driver, with links to their clips."""
        with tempfile.TemporaryDirectory(prefix="apexhunter-check-") as directory:
            root = Path(directory).resolve()
            committed = subprocess.run(["git", "archive", "HEAD", *EVENTS], cwd=REPO_ROOT, capture_output=True, check=True).stdout
            with tarfile.open(fileobj=io.BytesIO(committed)) as archive:
                archive.extractall(root, filter="data")
            for name in EVENTS:
                for clip in (self.footage / name / "raw").rglob("*") if self.filmed else ():
                    if clip.suffix.lower() in (".mp4", ".zip"):
                        link_or_copy(clip, root / name / clip.relative_to(self.footage / name))
            yield root


def link_or_copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)


class Api:
    """The server of one workspace, called over HTTP."""

    def __init__(self, workspace: Path) -> None:
        self.server, _, self.url = start_background_server(workspace)

    def __enter__(self) -> Api:
        return self

    def __exit__(self, *_) -> None:
        # After a failed check a job can still hold files, and Windows then cannot delete the workspace.
        while any(j["status"] in ("queued", "running") for j in self.ok("GET", "/api/jobs")["jobs"]):
            time.sleep(0.5)
        self.server.shutdown()
        self.server.server_close()

    def request(self, method: str, path: str, body=None, headers=None) -> tuple[int, bytes, http.client.HTTPMessage]:
        """A dict goes out as JSON."""
        with contextlib.closing(http.client.HTTPConnection(*self.server.server_address, timeout=300)) as connection:
            connection.request(method, path, json.dumps(body) if isinstance(body, dict) else body, headers or {})
            answer = connection.getresponse()
            return answer.status, answer.read(), answer.headers

    def ok(self, method: str, path: str, body=None) -> dict:
        status, data, _ = self.request(method, path, body)
        assert status in (200, 201, 202), f"{method} {path} answered {status} {data[:300]!r}"
        return json.loads(data)

    def result(self, job_id: str) -> dict:
        """Follow a job to its end."""
        _, data, _ = self.request("GET", f"/api/jobs/{job_id}/events")
        last = json.loads(data.decode().strip().splitlines()[-1].removeprefix("data: "))
        assert last["type"] == "done", f"The job ended with {last}"
        return last["result"]


def at(event: str, action: str) -> str:
    return f"/api/events/{quote(event, safe='')}/{action}"


# ---------- Server ----------
def check_events(api: Api) -> str:
    events = api.ok("GET", "/api/events")["events"]
    assert [e["id"] for e in events] == [e["name"] for e in events] == list(EVENTS), events
    for event in events:
        bundle = api.ok("GET", at(event["id"], "bundle"))
        assert len(bundle["runs"]) == event["run_count"] > 1 and bundle["segments"]
        for run_id in [*(r["id"] for r in bundle["runs"]), "_optimal"]:
            assert api.ok("GET", at(event["id"], f"runs/{run_id}"))["dist_series"]["t"]
        newest = max(bundle["runs"], key=lambda r: r["start_wall_iso"])
        brief = api.ok("GET", at(event["id"], "next-run"))
        assert brief["last"]["run_id"] == newest["id"] and brief["fix"], brief
    return ", ".join(f"{e['name']} with {e['run_count']} runs" for e in events)


def check_streaming(api: Api) -> str:
    """A player reads the head and the tail of a clip before it seeks."""
    clip = f"/api/media/{quote(SALEM)}/{SALEM_FRONT}{RUN_11}"
    size = int(api.request("HEAD", clip)[2]["Content-Length"])
    for start, end in ((0, 1), (0, 65535), (size - 4096, size - 1)):
        status, data, headers = api.request("GET", clip, headers={"Range": f"bytes={start}-{end}"})
        assert (status, len(data)) == (206, end - start + 1), (status, len(data))
        assert headers["Content-Range"] == f"bytes {start}-{end}/{size}", headers["Content-Range"]
        assert headers["Content-Type"] == "video/mp4", headers["Content-Type"]
        assert start or data[4:8] == b"ftyp"[:len(data[4:8])], data[:12]
    assert api.request("GET", clip, headers={"Range": f"bytes={size}-"})[0] == 416
    return f"{size / 1e6:.0f} MB"


def check_cone_pictures(api: Api) -> str:
    for event in EVENTS:
        cone = next(c for c in api.ok("GET", at(event, "bundle"))["cones"] if c.get("evidence"))
        status, picture, _ = api.request("GET", at(event, f"cone-thumb/{cone['id']}"))
        assert status == 200 and picture.startswith(b"\xff\xd8\xff"), (event, status, picture[:200])
    return ""


def check_race_day(api: Api, clips: Path) -> str:
    """Two runs of Salem as a driver would bring them, with a plan and an entry in between."""
    event = api.ok("POST", "/api/events", {"name": "Race day"})["id"]

    def upload(name: str) -> None:
        (saved,) = api.ok("POST", at(event, f"upload?filename={name}"), (clips / name).read_bytes())["files"]
        assert saved["filename"] == name and saved["warning"] is None, saved

    def process() -> dict:
        result = api.result(api.ok("POST", at(event, "process"), {"mode": "fast"})["job_id"])
        # A fast job maps no cones, and the driver has to know.
        assert any("cone map" in warning for warning in result["warnings"]), result["warnings"]
        return api.ok("GET", at(event, "bundle"))

    def rows() -> dict:
        return {r["id"]: r for r in api.ok("GET", at(event, "bundle"))["runs"]}

    for name in RUN_10:
        upload(name)
    bundle = process()
    (first,) = bundle["runs"]
    assert bundle["last_run_timings"]["mode"] == "fast", bundle["last_run_timings"]
    assert api.ok("GET", at(event, "next-run"))["target"] is None

    middle = first["recording_key"]  # A frame in the middle of the recording.
    api.ok("PUT", at(event, "next-run"), {"after": middle, "target": None, "from": middle.split("@")[0] + "@0", "to": middle, "text": "Look up"})
    upload(RUN_11)
    bundle = process()
    assert [r["id"] for r in bundle["runs"]] == ["run_01", "run_02"], bundle["runs"]
    brief = api.ok("GET", at(event, "next-run"))
    assert (brief["last"]["run_id"], brief["target"]["run_id"]) == ("run_02", "run_01"), brief
    outcome = brief["outcome"]
    assert (outcome["after_run_id"], outcome["text"]) == ("run_01", "Look up"), outcome
    # The plan goes from the place of Run 1 at the first frame of this file to its place at the middle frame.
    one, two = (api.ok("GET", at(event, f"runs/{rid}")) for rid in ("run_01", "run_02"))
    stamp, _, frame_s = middle.partition("@")
    (clip,) = [c for c in one["cameras"]["clips"] if c["stamp"] == stamp]
    clock = [doc["dist_series"]["t"] for doc in (one, two)]
    start, end = (min(range(len(clock[0])), key=lambda i: abs(clock[0][i] - clip["start_run_t"] - seen + clip["clip_pts_start"]))
                  for seen in (0.0, float(frame_s)))
    first_s, second_s = (t[end] - t[start] for t in clock)
    assert outcome["segment_ids"] and abs(outcome["change_s"] - second_s + first_s) < 0.002, (outcome, first_s, second_s)

    # A cone on the best run changes the ranking at once. After the recalculation that run holds no best section.
    best = bundle["best_clean_run_id"]
    (other,) = {"run_01", "run_02"} - {best}
    assert best in [s["purple_run_id"] for s in bundle["segments"]], bundle["segments"]
    key = rows()[best]["recording_key"]
    reply = api.ok("PUT", at(event, f"runs/{best}/meta"), {"recording_key": key, "official_time_s": 29.5, "cone_penalties": 1})
    assert set(reply) == {"ok", "run_id", "override", "job_id"} and reply["run_id"] == best, reply
    assert reply["override"] == {"official_time_s": 29.5, "cone_penalties": 1}, reply
    row = rows()[best]
    assert (row["official_time_s"], row["cone_penalties"]) == (29.5, 1), row
    assert api.ok("GET", at(event, "bundle"))["best_clean_run_id"] == other
    api.result(reply["job_id"])
    assert best not in [s["purple_run_id"] for s in api.ok("GET", at(event, "bundle"))["segments"]]

    # A start gate 3 m further down the course makes both runs shorter. The entry and the plan keep their run.
    before = rows()
    east, north = bundle["course"]["centerline_xy"][3]
    reply = api.ok("PUT", at(event, "gates"), {"start_gate": bundle["course"]["start_gate"] | {"east_m": east, "north_m": north}})
    assert set(reply) == {"ok", "gates", "job_id"}, reply
    api.result(reply["job_id"])
    after = rows()
    assert all(0 < before[rid]["telemetry_time_s"] - after[rid]["telemetry_time_s"] < 2 for rid in before), (before, after)
    assert (after[best]["official_time_s"], after[best]["cone_penalties"]) == (29.5, 1), after[best]
    plan = api.ok("GET", at(event, "next-run?run=run_01"))["plan"]
    assert plan["text"] == "Look up" and plan["segment_ids"], plan

    report = api.ok("POST", at(event, "export"))
    assert b"Look up" in api.request("GET", report["download_url"])[1]
    return f"Runs of {before['run_01']['telemetry_time_s']} and {before['run_02']['telemetry_time_s']} s"


def run_server_stage(suite: Suite) -> None:
    with suite.workspace() as root, Api(root) as api:
        suite.check("server", "Three events, the newest first", check_events, api)
        suite.check("server", "A clip plays by byte ranges", check_streaming, api, needs_clips=True)
        suite.check("server", "A mapped cone has a picture", check_cone_pictures, api, needs_clips=True)
        suite.check("server", "A race day from the first upload to the report", check_race_day, api,
                    root / SALEM / SALEM_FRONT, needs_clips=True)


# ---------- Browser ----------
def find_browser() -> Path:
    for path in map(Path, (
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/usr/bin/google-chrome",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
    )):
        if path.exists():
            return path
    raise FileNotFoundError("No Chrome or Edge was found.")


def drive_browser(suite: Suite, api: Api, folder: Path) -> None:
    """Report each line of browser_check.mjs as one check."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    browser = subprocess.Popen(
        [find_browser(), "--headless=new", "--enable-unsafe-swiftshader", "--no-sandbox", "--no-first-run",
         "--autoplay-policy=no-user-gesture-required", f"--remote-debugging-port={port}",
         f"--user-data-dir={folder / 'profile'}", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        script = Path(__file__).with_name("browser_check.mjs")
        with subprocess.Popen(["node", script, str(port), api.url, api.server.workspace_root, folder, "clips" if suite.filmed else ""],
                              stdout=subprocess.PIPE, encoding="utf-8") as node:
            for line in node.stdout:
                suite.report("browser", **json.loads(line))
        assert node.returncode == 0, f"browser_check.mjs stopped with {node.returncode}."
    finally:
        browser.terminate()
        browser.wait(timeout=20)


def run_browser_stage(suite: Suite) -> None:
    with suite.workspace() as root, tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        if suite.filmed:  # An event that nobody has processed yet.
            for name in (*RUN_10, RUN_11):
                link_or_copy(root / SALEM / SALEM_FRONT / name, root / "Race day" / "raw" / name)
        with Api(root) as api:
            suite.check("browser", "Every check of the dashboard ran", drive_browser, suite, api, Path(folder))


# ---------- Video ----------
def render(api: Api, event: str, **options) -> tuple[Path, dict]:
    """Render a film, decode every frame and compare the file with its name and its result."""
    import cv2
    import imageio_ffmpeg

    began = datetime.now().replace(microsecond=0)
    job_id = api.ok("POST", at(event, "export-video"), options)["job_id"]
    film = api.result(job_id)
    (job,) = [j for j in api.ok("GET", f"/api/jobs?event_id={quote(event)}")["jobs"] if j["job_id"] == job_id]
    assert job["mode"] == "film", job
    assert film["filename"] in [m["filename"] for m in api.ok("GET", at(event, "exports"))["exports"]]
    _, _, headers = api.request("HEAD", film["download_url"])
    assert headers["Content-Disposition"] == f'attachment; filename="{film["filename"]}"', headers["Content-Disposition"]

    path = api.server.workspace_root / event / OUT / "exports" / film["filename"]
    data = path.read_bytes()
    assert 0 < data.find(b"moov") < data.find(b"mdat"), "A browser cannot start this film before it has all of it."
    probe = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-xerror", "-i", path, "-f", "null", "-"], capture_output=True, text=True)
    assert probe.returncode == 0, probe.stderr[-500:]
    assert re.search(r"Video: h264.* yuv420p", probe.stderr), probe.stderr
    reader = cv2.VideoCapture(str(path))
    height, fps, frames = (round(reader.get(p)) for p in (cv2.CAP_PROP_FRAME_HEIGHT, cv2.CAP_PROP_FPS, cv2.CAP_PROP_FRAME_COUNT))
    reader.release()
    assert kind(path).endswith(f"_{height}p{fps}"), f"{path.name} has {height} lines and {fps} frames per second."
    rendered = datetime.strptime(path.stem.rpartition("_")[2], "%Y%m%d-%H%M%S")
    assert began <= rendered <= datetime.now(), f"{path.name} began at {began}."
    assert abs(frames / fps - film["duration_s"]) < 0.1, (frames, fps, film["duration_s"])
    return path, film


def kind(path: Path) -> str:
    """The name of a film without the time of its render."""
    return path.stem.rpartition("_")[0]


def check_renders_of_one_section(api: Api) -> str:
    bundle = api.ok("GET", at(SALEM, "bundle"))
    run, section = bundle["best_clean_run_id"], bundle["segments"][0]["id"]
    options = {"run_id": run, "layout": "three_views", "units": "imperial", "segment_id": section}
    small, _ = render(api, SALEM, **options, quality="fast_720p")
    with small.open("rb") as viewer:  # Windows does not replace a file that somebody reads.
        data = viewer.read()
        again, _ = render(api, SALEM, **options, quality="fast_720p")
    large, _ = render(api, SALEM, **options, quality="high_1080p")
    name = f"{run}_three_views_imperial_{section}"
    assert [kind(p) for p in (small, again, large)] == [f"{name}_720p30", f"{name}_720p30", f"{name}_1080p36"], (small, again, large)
    assert again != small and small.read_bytes() == data, f"The second film replaced {small.name}."
    status, _, _ = api.request("POST", at(SALEM, "export-video"), options | {"quality": "bogus_8k"})
    assert status == 400, status
    return ", ".join(p.name for p in (small, again, large))


def printed(path: Path, text: str) -> float:
    """How well the first frame of a film matches a text in the film's own typeface, 1 for a perfect match."""
    import cv2
    import numpy as np
    from PIL import Image, ImageDraw

    from apexhunter.video_export import _FontBook

    reader = cv2.VideoCapture(str(path))
    picture = cv2.cvtColor(reader.read()[1], cv2.COLOR_BGR2GRAY)
    reader.release()
    scores = []
    for size in range(10, 31):
        font = _FontBook().get(size, bold=True)
        image = Image.new("L", (round(font.getlength(text)), size), 0)
        ImageDraw.Draw(image).text((0, size / 2), text, font=font, fill=255, anchor="lm")
        scores.append(cv2.matchTemplate(picture, np.asarray(image), cv2.TM_CCOEFF_NORMED).max())
    return float(max(scores))


def check_film_of_two_runs(api: Api) -> str:
    bundle = api.ok("GET", at(SALEM, "bundle"))
    best, section = bundle["best_clean_run_id"], bundle["segments"][2]
    second = next(r["id"] for r in bundle["runs"] if r["raw_rank"] == 2)
    path, _ = render(api, SALEM, run_id=second, compare_run_id=best, layout="compare_ab", quality="fast_720p", units="imperial",
                     sync_gate_m=section["start_m"], segment_id=section["id"])
    assert kind(path) == f"{second}_vs_{best}_ghost_imperial_{section['id']}_720p30", path.name
    feet, metres = f"({section['start_m'] / 0.3048:.0f} ft)", f"({section['start_m']:.0f} m)"
    scores = {text: round(printed(path, text), 2) for text in (feet, metres)}
    assert scores[feet] > 0.8 > scores[metres], f"The film should show {feet}. The matches are {scores}."
    return f"{path.name} shows {feet}, matches {scores}"


def check_film_of_crazytaxiway(api: Api) -> str:
    """The clips of this event have another folder layout."""
    bundle = api.ok("GET", at(CRAZYTAXIWAY, "bundle"))
    path, film = render(api, CRAZYTAXIWAY, run_id=bundle["best_clean_run_id"], layout="three_views", quality="fast_720p",
                        units="imperial", segment_id=bundle["segments"][4]["id"])
    return f"{path.name}, {film['duration_s']:.1f} s"


def run_video_stage(suite: Suite) -> None:
    with suite.workspace() as root, Api(root) as api:
        for name, fn in (("Three renders of one section are three files", check_renders_of_one_section),
                         ("A film of two runs names its sync point in feet", check_film_of_two_runs),
                         ("A film from CrazyTaxiway", check_film_of_crazytaxiway)):
            suite.check("video", name, fn, api, needs_clips=True)


STAGES = {"server": run_server_stage, "browser": run_browser_stage, "video": run_video_stage}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--stage", choices=STAGES, action="append", help="run only this stage (repeatable)")
    parser.add_argument("--footage", type=Path, help="folder that holds the event folders with raw clips")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")  # A pipe on Windows takes no ▶ otherwise, and a failed check can quote the page.

    suite = Suite((args.footage or REPO_ROOT).resolve())
    if args.footage and not suite.filmed:
        parser.error(f"{args.footage} does not hold the clips of all three events.")
    for stage in args.stage or STAGES:
        STAGES[stage](suite)
    print("\n{PASS} passed, {SKIP} skipped, {FAIL} failed".format_map(suite.outcomes), flush=True)
    return 1 if suite.outcomes["FAIL"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
