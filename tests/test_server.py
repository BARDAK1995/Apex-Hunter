"""The HTTP API in a temporary workspace. No footage and no cache is copied."""

import contextlib
import hashlib
import http.client
import io
import json
import re
import shutil
import socket
import tempfile
import threading
import time
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock
from urllib.parse import quote

from apexhunter.server import WEB_DIR, race_day_copy, start_background_server
from raceapp.pipeline import get_event_lock

ROOT = Path(__file__).resolve().parent.parent
BACK_TO_SCHOOL = "BacktoSchool"
CRAZY_TAXIWAY = "CrazyTaxiway"
OUT = Path("processed") / "raceapp"
BUNDLE = OUT / "event_bundle.json"
ANALYSIS = "event_bundle.json", "cone_map.json", "course_reference.json", "runs_manifest.json"
EDITS = "run_overrides.json", "next_run_plans.json", "course_gates.json"  # What the driver enters is not part of the snapshot.


def wait_until(condition, what):
    deadline = time.monotonic() + 20.0
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(f"{what} did not happen within 20 s.")
        time.sleep(0.01)


def files(folder):
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in folder.rglob("*") if p.is_file()}


class Server(unittest.TestCase):
    """A dashboard on an empty workspace."""

    def setUp(self):
        self.enter(contextlib.redirect_stderr(io.StringIO()))  # A failed job prints its traceback.
        self.workspace = Path(self.enter(tempfile.TemporaryDirectory())).resolve()
        self.server, _, _ = start_background_server(self.workspace)
        self.address = self.server.server_address
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.finish_jobs)

    def enter(self, context):
        value = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        return value

    def request(self, method, path, body=None, headers=(), connection=None):
        """The status, the body and the headers of an answer. A dict goes out as JSON."""
        own = connection or http.client.HTTPConnection(*self.address, timeout=20)
        try:
            own.request(method, path, json.dumps(body) if isinstance(body, dict) else body, dict(headers))
            response = own.getresponse()
            return response.status, response.read(), response.headers
        finally:
            if connection is None:
                own.close()

    def ok(self, method, path, body=None):
        status, data, _ = self.request(method, path, body)
        self.assertIn(status, (200, 201, 202), data[:500])
        return json.loads(data)

    def refused(self, expected, method, path, body=None, headers=()):
        """Every failure has the same form. The sentence comes back."""
        status, data, _ = self.request(method, path, body, headers)
        self.assertEqual(status, expected, data[:500])
        answer = json.loads(data)
        self.assertEqual((set(answer), answer["ok"]), ({"ok", "error"}, False))
        self.assertTrue(answer["error"].strip())
        return answer["error"]

    def statuses(self):
        return {job["job_id"]: job["status"] for job in self.ok("GET", "/api/jobs")["jobs"]}

    def finish_jobs(self):
        wait_until(lambda: set(self.statuses().values()) <= {"done", "error"}, "The end of all jobs")

    def feed(self, job_id):
        """The events of a job, read by a client that connects after its end."""
        wait_until(lambda: self.statuses()[job_id] in ("done", "error"), "The end of the job")
        status, data, _ = self.request("GET", f"/api/jobs/{job_id}/events")
        self.assertEqual(status, 200)
        return [json.loads(line.removeprefix("data: ")) for line in data.decode().splitlines() if line.startswith("data: ")]

    def create(self, name):
        return self.ok("POST", "/api/events", {"name": name})["id"]

    def upload(self, event, name, data):
        return self.ok("POST", f"/api/events/{quote(event, safe='')}/upload?filename={quote(name, safe='')}", data)


class Requests(Server):
    def test_only_the_dashboard_itself_gets_an_answer(self):
        here = f"localhost:{self.address[1]}"
        for i, (host, origin) in enumerate((
            (here, None),
            (here, f"http://{here}"),
            ("127.0.0.1:8765", "http://127.0.0.1:8765"),
            ("192.168.1.20:8765", "http://192.168.1.20:8765"),  # The page on a phone in the local network.
            ("[::1]:8765", "http://[::1]:8765"),
        )):
            with self.subTest(host=host, origin=origin):
                headers = {"Host": host} | ({"Origin": origin} if origin else {})
                self.assertEqual(self.request("GET", "/api/events", headers=headers)[0], 200)
                self.assertEqual(self.request("POST", "/api/events", {"name": f"Race {i}"}, headers)[0], 201)

        for host, origin in (
            ("evil.example", None),
            ("evil.example", "http://evil.example"),
            ("127.0.0.1.evil.example:8765", None),
            (here, "http://evil.example"),
            (here, "http://localhost:1"),  # Another server on this computer.
            (here, "null"),
        ):
            with self.subTest(host=host, origin=origin):
                headers = {"Host": host} | ({"Origin": origin} if origin else {})
                self.refused(403, "GET", "/api/events", headers=headers)
                self.refused(403, "POST", "/api/events/Race%200/process", headers=headers)
                self.refused(403, "PUT", "/api/events/Race%200/gates", headers=headers)
        self.assertEqual(self.statuses(), {})  # Each of these writes would have started a job.

    def test_a_refused_post_does_not_break_the_next_request(self):
        for name, headers in (("tests", {}), ("Race 1", {"Origin": "http://evil.example"})):
            connection = http.client.HTTPConnection(*self.address, timeout=20)
            with self.subTest(name), contextlib.closing(connection):
                status = self.request("POST", "/api/events", {"name": name}, headers, connection)[0]
                self.assertIn(status, (400, 403))
                status, data, _ = self.request("GET", "/api/events", connection=connection)
                self.assertEqual((status, json.loads(data)), (200, {"events": []}))

    def test_every_failure_is_explained(self):
        self.create("Race 1")
        for status, method, path, body in (
            (404, "GET", "/api/nothing", None),
            (404, "GET", "/nothing.html", None),
            (404, "GET", "/api/events/Race%202/bundle", None),
            (404, "GET", "/api/events/Race%201/next-run", None),
            (404, "GET", "/api/events/Race%201/runs/run_01", None),
            (404, "GET", "/api/jobs/unknown/events", None),
            (400, "POST", "/api/events/Race%201/process", {"mode": "quick"}),
            (400, "POST", "/api/events/Race%201/process", {"mode": "vision_only"}),
            (400, "POST", "/api/events/Race%201/process", "{"),
            (404, "PUT", "/api/events/Race%201/runs/run_01/meta", {"dnf": True}),
        ):
            with self.subTest(method=method, path=path):
                self.refused(status, method, path, body)


class Events(Server):
    def test_names_that_differ_in_punctuation_are_two_events(self):
        names = ["Race 1", "Race-1", "Race_1", "100% wet & cold #1"]
        self.assertEqual([self.create(name) for name in names], names)
        self.upload("Race-1", "one.mp4", b"one")
        listed = {e["id"]: e["raw_clip_count"] for e in self.ok("GET", "/api/events")["events"]}
        self.assertEqual(listed, {name: int(name == "Race-1") for name in names})
        for name in names:
            self.assertEqual(self.ok("GET", f"/api/events/{quote(name, safe='')}/bundle")["event_id"], name)

    def test_a_new_event_cannot_take_a_used_or_reserved_name(self):
        self.create("Race 1")
        self.upload("Race 1", "one.mp4", b"one")
        before = files(self.workspace)
        for name in ("Race 1", "RACE 1", "race 1", " Race 1. ", "apexhunter", "Docs", "tests", ".venv", " __pycache__ ",
                     "CON", "con", "NUL", "COM1", "", "..", "?"):
            with self.subTest(name):
                self.refused(400, "POST", "/api/events", {"name": name})
        self.assertEqual([p.name for p in self.workspace.iterdir()], ["Race 1"])
        self.assertEqual(files(self.workspace), before)

    def test_two_spaces_in_a_name_become_one(self):
        self.assertEqual(self.create("Race  1   wet"), "Race 1 wet")
        self.refused(400, "POST", "/api/events", {"name": "Race 1  wet"})
        self.assertEqual([p.name for p in self.workspace.iterdir()], ["Race 1 wet"])

    def test_a_new_event_takes_only_a_name(self):
        self.ok("POST", "/api/events", {"name": "Race 1", "location": "Airfield", "date": "2001-01-01"})
        saved = json.loads((self.workspace / "Race 1" / "configs" / "event.json").read_bytes())
        self.assertEqual((set(saved), saved["name"]), ({"name", "date"}, "Race 1"))
        self.assertNotEqual(saved["date"], "2001-01-01")

    def test_the_newest_event_comes_first(self):
        for name, date in (("B", "2026-09-13"), ("C", "2026-11-21"), ("A", "2026-11-15")):
            self.create(name)
            (self.workspace / name / "configs" / "event.json").write_text(json.dumps({"date": date}))
        self.assertEqual([e["id"] for e in self.ok("GET", "/api/events")["events"]], ["C", "A", "B"])


class Uploads(Server):
    def setUp(self):
        super().setUp()
        self.create("Race 1")
        self.raw = self.workspace / "Race 1" / "raw"

    def names(self):
        return [p.name for p in self.raw.rglob("*") if p.is_file()]

    def stored(self):
        return sorted(p.read_bytes() for p in self.raw.rglob("*") if p.is_file())

    def test_no_upload_replaces_another(self):
        first, second = b"first heat", b"second heat"
        for data in (first, second, first, second):
            (saved,) = self.upload("Race 1", "SavedClips.zip", data)["files"]
            self.assertEqual((self.workspace / "Race 1" / saved["relpath"]).read_bytes(), data)
        self.assertEqual(self.stored(), [first, second])

    def test_an_encrypted_clip_is_named_also_inside_a_zip(self):
        encrypted, plain = bytes([0, 0, 0, 0, 2]) + bytes(40), bytes([0, 0, 0, 32]) + b"ftypmp42" + bytes(40)
        for clip, warning in ((encrypted, "encrypted_ttv"), (plain, None)):
            packed = io.BytesIO()
            with zipfile.ZipFile(packed, "w") as archive:
                archive.writestr("SavedClips/2026-11-22_10-00-00-back.mp4", plain)
                archive.writestr("SavedClips/2026-11-22_10-00-00-front.mp4", clip)
            for name, data in (("front.mp4", clip), ("SavedClips.zip", packed.getvalue()), ("damaged.zip", b"PK" + clip)):
                with self.subTest(name, warning=warning):
                    expected = None if name == "damaged.zip" else warning
                    self.assertEqual(self.upload("Race 1", name, data)["files"][0]["warning"], expected)

    def test_a_zip_with_a_damaged_clip_is_kept_and_named_by_processing(self):
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("2026-11-22_10-00-00-front.mp4", bytes(range(256)) * 40)
        data = bytearray(packed.getvalue())
        start = data.index(b".mp4") + 4  # The compressed clip follows its name.
        data[start:start + 60] = b"\xff" * 60
        (saved,) = self.upload("Race 1", "SavedClips.zip", bytes(data))["files"]
        self.assertIsNone(saved["warning"])
        job = self.ok("POST", "/api/events/Race%201/process", {"mode": "full"})["job_id"]
        self.assertEqual(self.feed(job)[-1]["type"], "done")
        issues = [i["message"] for i in self.ok("GET", "/api/events/Race%201/bundle")["issues"]]
        self.assertTrue(any("Failed reading ZIP archive" in message for message in issues), issues)

    def test_uploads_at_the_same_time_all_survive(self):
        # Two phones and a laptop can send a SavedClips.zip each.
        for _ in range(3):
            shutil.rmtree(self.raw)
            heats = [bytes([65 + i]) * 200_000 for i in range(8)]
            with ThreadPoolExecutor(len(heats)) as pool:
                answers = list(pool.map(lambda data: self.request(
                    "POST", "/api/events/Race%201/upload?filename=SavedClips.zip", data)[:2], heats))
            self.assertEqual([status for status, _ in answers], [201] * len(heats), answers)
            self.assertEqual([data[:1] for data in self.stored()], [data[:1] for data in heats])

    def test_an_interrupted_upload_leaves_nothing_behind(self):
        head = b"POST /api/events/Race%201/upload?filename=clip.mp4 HTTP/1.1\r\nHost: localhost\r\nContent-Length: 5000000\r\n\r\n"
        with socket.create_connection(self.address, timeout=20) as phone:
            phone.sendall(head + b"x" * 1000)
            phone.shutdown(socket.SHUT_WR)
            answer = http.client.HTTPResponse(phone)
            answer.begin()
            self.assertEqual(answer.status, 400)
            self.assertFalse(json.loads(answer.read())["ok"])
        self.assertEqual(self.names(), [])

        with socket.create_connection(self.address, timeout=20) as phone:
            phone.sendall(head + b"x" * 2_000_000)
            wait_until(self.names, "The start of the upload")
        wait_until(lambda: not self.names(), "The removal of the unfinished file")

    def test_only_recordings_are_taken(self):
        for name in ("notes.txt", "clip.mp4.exe", "clip.mov", "clip", ".mp4", ""):
            with self.subTest(name):
                self.refused(400, "POST", f"/api/events/Race%201/upload?filename={quote(name)}", b"data")
        self.refused(400, "POST", "/api/events/Race%201/upload?filename=clip.mp4", b"")
        self.assertEqual(self.names(), [])

    def test_a_large_file_is_refused_with_a_reason(self):
        self.refused(400, "POST", "/api/events/Race%201/upload?filename=clip.mov", bytes(20_000_000))

    def test_a_name_cannot_leave_the_upload_folder(self):
        before = set(files(self.workspace))
        for name in ("../../escape.mp4", "..\\..\\escape.mp4", "/escape.mp4", "C:\\escape.mp4", "C:escape.mp4", "a/../../../escape.mp4"):
            self.request("POST", f"/api/events/Race%201/upload?filename={quote(name, safe='')}", name.encode())
        added = set(files(self.workspace)) - before
        self.assertTrue(added)
        for path in added:
            self.assertTrue(path.startswith("Race 1/raw/uploads/"), path)


class Media(Server):
    CLIP = bytes(range(250)) * 4
    ADDRESS = "/api/media/Race%201/raw/clip.mp4"

    def setUp(self):
        super().setUp()
        self.create("Race 1")
        (self.workspace / "Race 1" / "raw" / "clip.mp4").write_bytes(self.CLIP)

    def test_a_player_gets_the_bytes_that_it_asks_for(self):
        status, data, headers = self.request("GET", self.ADDRESS)
        self.assertEqual((status, data, headers["Content-Type"], headers["Accept-Ranges"]), (200, self.CLIP, "video/mp4", "bytes"))
        for wanted, start, end in (("0-1", 0, 1), ("100-199", 100, 199), ("990-", 990, 999), ("-10", 990, 999), ("995-5000", 995, 999)):
            with self.subTest(wanted):
                status, data, headers = self.request("GET", self.ADDRESS, headers={"Range": f"bytes={wanted}"})
                self.assertEqual((status, data), (206, self.CLIP[start:end + 1]))
                self.assertEqual(headers["Content-Range"], f"bytes {start}-{end}/1000")
        for wanted in ("1000-", "2000-3000"):
            with self.subTest(wanted):
                status, _, headers = self.request("GET", self.ADDRESS, headers={"Range": f"bytes={wanted}"})
                self.assertEqual((status, headers["Content-Range"]), (416, "bytes */1000"))

    def test_head_has_no_body(self):
        with contextlib.closing(http.client.HTTPConnection(*self.address, timeout=20)) as connection:
            for headers, expected in (({}, (200, "1000")), ({"Range": "bytes=0-9"}, (206, "10"))):
                status, _, answer = self.request("HEAD", self.ADDRESS, headers=headers, connection=connection)
                self.assertEqual((status, answer["Content-Length"]), expected)
                # A body would be read as the start of the next answer.
                self.assertEqual(self.request("GET", self.ADDRESS, connection=connection)[1], self.CLIP)

    def test_no_path_leaves_the_event(self):
        self.create("Race 2")
        for place in (self.workspace, self.workspace / "Race 2" / "raw"):
            (place / "secret.mp4").write_bytes(b"secret")
        absolute = (self.workspace / "secret.mp4").as_posix()
        for path in ("../secret.mp4", "raw/../../secret.mp4", "%2e%2e/secret.mp4", "..%2fsecret.mp4", "..%5csecret.mp4",
                     "..\\secret.mp4", "../Race%202/raw/secret.mp4", quote(absolute), quote(absolute, safe=""), "/" + quote(absolute)):
            for area in ("/api/media/Race%201/", "/api/events/Race%201/exports/", "/api/events/Race%201/export/"):
                with self.subTest(area + path):
                    self.refused(404, "GET", area + path)
        self.refused(404, "GET", "/%2e%2e/server.py")
        self.refused(404, "GET", "/api/media/..%2f/secret.mp4")


class Dashboard(Server):
    """The dashboard with one tracked analysis."""

    event = BACK_TO_SCHOOL

    def setUp(self):
        super().setUp()
        self.folder = self.workspace / self.event
        source = ROOT / self.event
        shutil.copytree(source / "configs", self.folder / "configs", ignore=shutil.ignore_patterns(*EDITS))
        for name in ("runs", "clearances"):
            shutil.copytree(source / OUT / name, self.folder / OUT / name)
        for name in ANALYSIS:
            shutil.copy2(source / OUT / name, self.folder / OUT / name)
        self.bundle = json.loads((self.folder / BUNDLE).read_bytes())
        self.keys = {r["id"]: r["recording_key"] for r in self.bundle["runs"]}

    def at(self, action):
        return f"/api/events/{quote(self.event)}/{action}"

    def add_caches(self):
        """The files that only the computer has that processed the event. The server asks for their names."""
        manifest = json.loads((self.folder / OUT / "runs_manifest.json").read_bytes())
        (self.folder / OUT / "trajectories").mkdir()
        for run in manifest["trajectory_files"]["runs"]:
            (self.folder / OUT / "trajectories" / f"{run}.npz").touch()

    def rows(self):
        return {r["id"]: r for r in self.ok("GET", self.at("bundle"))["runs"]}

    def enter_result(self, run_id, **fields):
        return self.ok("PUT", self.at(f"runs/{run_id}/meta"), {"recording_key": self.keys[run_id], **fields})

    def run_document(self, run_id):
        return json.loads((self.folder / OUT / "runs" / f"{run_id}.json").read_bytes())

    def split(self, run_id, segment_ids):
        """The reconstruction's own section times, which the brief does not read."""
        return sum(row["split_s"] for row in self.run_document(run_id)["segments"] if row["id"] in segment_ids)

    def add_clips(self, run_id, folder="raw", cameras=None):
        """Files with the names of a run's clips. Their content does not matter before processing starts."""
        (run,) = [r for r in self.bundle["runs"] if r["id"] == run_id]
        for clip in run["video_clips"]:
            for camera, relpath in clip["files"].items():
                if cameras is None or camera in cameras:
                    path = self.folder / folder / Path(relpath).name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b"clip")


class NextRun(Dashboard):
    SECTIONS = ["seg_10", "seg_11"]  # 588 to 622 m and 622 to 672 m.
    TEXT = "Look past the second cone."

    def plan(self, after="run_02", target="run_01"):
        """A plan for these sections, which cost Run 2 time and gained Run 1 the same time."""
        brief = self.ok("GET", self.at(f"next-run?run={after}"))
        (place,) = [s for s in (brief["fix"], brief["keep"]) if s["segment_ids"] == self.SECTIONS]
        return {"after": self.keys[after], "target": self.keys[target], "from": place["from"], "to": place["to"], "text": self.TEXT}

    def test_the_newest_and_a_named_run(self):
        # Run 1 took 49.4492 s and Run 2, the newest, took 49.3436 s.
        newest = self.ok("GET", self.at("next-run"))
        self.assertEqual((newest["last"]["run_id"], newest["target"]["run_id"]), ("run_02", "run_01"))
        self.assertEqual((newest["last"]["time_s"], newest["target"]["time_s"]), (49.3436, 49.4492))
        self.assertTrue(newest["leads"])

        named = self.ok("GET", self.at("next-run?run=run_01"))
        self.assertEqual((named["last"]["run_id"], named["target"]["run_id"]), ("run_01", "run_02"))
        self.assertFalse(named["leads"])
        fix = named["fix"]
        measured = self.split("run_01", fix["segment_ids"]) - self.split("run_02", fix["segment_ids"])
        self.assertAlmostEqual(fix["time_s"], measured, delta=0.001)
        self.refused(404, "GET", self.at("next-run?run=run_99"))

    def test_every_answer_names_its_analysis(self):
        self.bundle["generated_iso"] = "2026-12-20T10:00:00+00:00"
        (self.folder / BUNDLE).write_text(json.dumps(self.bundle))
        for reply in (self.ok("GET", self.at("bundle")), self.ok("GET", self.at("runs/run_01")), self.ok("GET", self.at("next-run")),
                      self.ok("PUT", self.at("next-run"), self.plan())):
            self.assertEqual(reply["generated_iso"], "2026-12-20T10:00:00+00:00")

    def test_a_plan_is_saved_read_and_cleared(self):
        path = self.folder / "configs" / "next_run_plans.json"
        for reply in (self.ok("PUT", self.at("next-run"), self.plan()), self.ok("GET", self.at("next-run"))):
            plan = reply["plan"]
            self.assertEqual((plan["text"], plan["target_run_id"], plan["segment_ids"]), (self.TEXT, "run_01", self.SECTIONS))
        (saved,) = json.loads(path.read_bytes())["plans"]
        # The reconstruction wrote the camera frame of every sample. The plan names the frame at 588 m.
        run = self.run_document("run_02")
        frames = run["time_series"]
        i = min(range(len(frames["s_m"])), key=lambda k: abs((frames["s_m"][k] or 0.0) - 588.0))
        stamp, _, frame_s = saved["from"].partition("@")
        self.assertEqual(stamp, run["cameras"]["clips"][frames["clip_idx"][i]]["stamp"])
        self.assertAlmostEqual(float(frame_s), frames["clip_pts_s"][i], delta=0.05)

        for refused in ({"to": saved["from"]}, {"after": "2026-09-13_08-00-00@10.0"}):
            self.refused(400, "PUT", self.at("next-run"), self.plan() | refused)
            self.assertEqual(json.loads(path.read_bytes())["plans"], [saved])

        self.assertIsNone(self.ok("PUT", self.at("next-run"), self.plan() | {"text": ""})["plan"])
        self.assertIsNone(self.ok("GET", self.at("next-run"))["plan"])

    def test_the_next_run_reports_how_the_plan_went(self):
        self.ok("PUT", self.at("next-run"), self.plan("run_01", "run_02"))
        outcome = self.ok("GET", self.at("next-run"))["outcome"]
        self.assertEqual((outcome["after_run_id"], outcome["after_label"], outcome["text"], outcome["segment_ids"]),
                         ("run_01", "Run 1", self.TEXT, self.SECTIONS))
        change = self.split("run_02", self.SECTIONS) - self.split("run_01", self.SECTIONS)
        self.assertAlmostEqual(outcome["change_s"], change, delta=0.001)

    def test_the_copy_for_the_race_day_page_holds_the_same_brief(self):
        self.ok("PUT", self.at("next-run"), self.plan())
        copy = self.ok("GET", self.at("race-day"))
        self.assertEqual((copy["race_day"], copy["name"], copy["generated_iso"]), (2, self.event, self.bundle["generated_iso"]))
        self.assertEqual({"generated_iso": copy["generated_iso"], **copy["briefs"]["run_02"]}, self.ok("GET", self.at("next-run")))

    def test_every_demo_event_fits_into_the_documents_of_the_page(self):
        for name in (CRAZY_TAXIWAY, "BacktoSchool", "Salem TestnTune"):
            with self.subTest(name):
                event = race_day_copy(ROOT / name)
                for document in (*event.pop("replays").values(), event):  # The page stores each run on its own.
                    self.assertLess(len(json.dumps(document, separators=(",", ":"))), 200_000)  # Claude takes 256 KiB.

    def test_a_plan_is_saved_while_the_event_is_processing(self):
        with get_event_lock(self.folder):
            self.assertEqual(self.ok("PUT", self.at("next-run"), self.plan())["plan"]["text"], self.TEXT)


class Analysis(Dashboard):
    def test_an_analysis_of_an_earlier_version_counts_as_not_processed(self):
        (self.folder / BUNDLE).write_text(json.dumps(self.bundle | {"schema_version": "2.0"}))
        (event,) = self.ok("GET", "/api/events")["events"]
        self.assertEqual((event["id"], event["has_bundle"], event["run_count"]), (self.event, False, 0))
        opened = self.ok("GET", self.at("bundle"))
        self.assertEqual((opened["status"], opened["runs"]), ("unprocessed", []))
        for path in ("next-run", "runs/run_01"):
            with self.subTest(path):
                self.assertIn("Process this event first.", self.refused(404, "GET", self.at(path)))
        job = self.ok("POST", self.at("process"), {"mode": "analytics_only"})["job_id"]
        self.assertIn("An earlier version of the app", self.feed(job)[-1]["error"])

    def test_reprocessing_without_footage_changes_nothing(self):
        before = files(self.folder)
        for mode in ("full", "fast", "analytics_only"):
            with self.subTest(mode):
                last = self.feed(self.ok("POST", self.at("process"), {"mode": mode})["job_id"])[-1]
                self.assertEqual(last["type"], "error")
                self.assertTrue(last["error"])
                self.assertEqual(files(self.folder), before)

    def test_a_damaged_file_does_not_hide_the_other_events(self):
        self.create("Race 1")
        for path, content in (
            ("configs/event.json", "{"),
            ("configs/event.json", "[]"),
            ("configs/run_overrides.json", ""),
            ("configs/run_overrides.json", '{"runs": {'),
            ("configs/run_overrides.json", '{"runs": []}'),
            ("configs/run_overrides.json", json.dumps({"runs": {self.keys["run_01"]: {"official_time_s": "49.9 s"}}})),
            ("configs/run_overrides.json", json.dumps({"runs": {self.keys["run_01"]: {"cone_penalties": "one"}}})),
            (BUNDLE, '{"runs": ['),
            (BUNDLE, "{}"),
        ):
            with self.subTest(path=str(path), content=content):
                target = self.folder / path
                saved = target.read_bytes() if target.is_file() else None
                target.write_text(content)
                try:
                    listed = [e["id"] for e in self.ok("GET", "/api/events")["events"]]
                    self.assertCountEqual(listed, ["Race 1", self.event])
                finally:
                    target.unlink() if saved is None else target.write_bytes(saved)

    def test_a_number_that_is_written_as_text_counts(self):
        # Run 2 is the best run until Run 1 gets a faster official time and Run 2 gets a cone.
        self.assertEqual(self.ok("GET", self.at("bundle"))["best_clean_run_id"], "run_02")
        (self.folder / "configs" / "run_overrides.json").write_text(json.dumps({"runs": {
            self.keys["run_01"]: {"official_time_s": "48.5"}, self.keys["run_02"]: {"cone_penalties": "1"}}}))
        rows = self.rows()
        self.assertEqual((rows["run_01"]["official_time_s"], rows["run_02"]["cone_penalties"]), (48.5, 1))
        self.assertEqual(self.ok("GET", self.at("bundle"))["best_clean_run_id"], "run_01")
        self.assertEqual(self.ok("GET", self.at("next-run"))["target"]["official_time_s"], 48.5)

    def test_an_export_with_a_body_does_not_break_the_next_request(self):
        with contextlib.closing(http.client.HTTPConnection(*self.address, timeout=20)) as connection:
            for _ in range(2):
                status, data, _ = self.request("POST", self.at("export"), {"format": "html"}, connection=connection)
                self.assertEqual((status, json.loads(data)["ok"]), (200, True))
                self.assertEqual(self.request("GET", self.at("bundle"), connection=connection)[0], 200)

    def test_the_offline_report_is_complete(self):
        self.enter_result("run_01", official_time_s=49.0)
        exported = self.ok("POST", self.at("export"))
        status, data, _ = self.request("GET", exported["download_url"])
        self.assertEqual(status, 200)
        html = data.decode("utf-8")
        (line,) = [x for x in html.splitlines() if x.startswith("window.__OFFLINE_SNAPSHOT__ = ")]
        snapshot = json.loads(line.partition(" = ")[2].rstrip(";"))
        self.assertEqual(snapshot["next_run"], self.ok("GET", self.at("next-run")))
        self.assertEqual({r["id"]: r["official_time_s"] for r in snapshot["bundle"]["runs"]}, {"run_01": 49.0, "run_02": None})
        self.assertEqual(set(snapshot["runs"]), {"run_01", "run_02", "_optimal"})

        # Every script is inlined, each one after those that it imports.
        defined = []
        for name, assigned in re.findall(r'__M\["([^"]+)"\]( = \(\(\) =>)?', html):
            if assigned:
                defined.append(name)
            else:
                self.assertIn(name, defined)
        self.assertEqual(sorted(defined), sorted(p.name for p in (WEB_DIR / "js").iterdir()))
        self.assertNotRegex(html, r"(?m)^(import|export)\b")
        self.assertNotRegex(html, r"<script[^>]*\ssrc=")
        self.assertNotRegex(html, r"<link[^>]*\shref=\"(?!data:)")


class Entries(Dashboard):
    """Run 8 is the fastest run and has two open rear-camera flags. Run 10 is the best settled one."""

    event = CRAZY_TAXIWAY

    def test_zero_cones_settles_the_flag(self):
        before = self.ok("GET", self.at("next-run"))
        self.assertEqual(before["target"]["run_id"], "run_10")
        ((open_run),) = before["unsettled"]
        self.assertEqual(open_run["run_id"], "run_08")
        self.assertEqual([c["cone_id"] for c in open_run["open_cones"]], ["C022", "C020"])

        self.enter_result("run_08", cone_penalties=0)
        after = self.ok("GET", self.at("next-run"))
        self.assertEqual(after["target"]["run_id"], "run_08")
        self.assertEqual(after["unsettled"], [])

    def test_a_hit_cone_never_makes_the_run_a_target(self):
        self.enter_result("run_08", cone_penalties=2)
        after = self.ok("GET", self.at("next-run"))
        self.assertEqual(after["target"]["run_id"], "run_10")
        self.assertEqual(after["unsettled"], [])

    def test_a_posted_count_settles_the_flag_unless_it_is_zero(self):
        def flags():
            brief = self.ok("GET", self.at("next-run?run=run_08"))
            return self.rows()["run_08"]["open_cones"], brief["flagged_sections"]

        (posted,) = [r for r in self.bundle["runs"] if r["id"] == "run_08"]
        # C022 stands at 580 m and C020 at 622 m. Section 8 goes from 524 to 639 m.
        for count, expected in ((0, ["C022", "C020"]), (2, [])):
            with self.subTest(posted=count):
                posted["cone_penalties"] = count
                (self.folder / BUNDLE).write_text(json.dumps(self.bundle))
                self.assertEqual(flags(), (expected, ["seg_08"]))
        self.enter_result("run_08", cone_penalties=0)  # The driver corrects the posted count.
        self.assertEqual(flags(), ([], []))

    def test_only_the_known_fields_of_an_entry_are_saved(self):
        path = self.folder / "configs" / "run_overrides.json"
        path.write_text(json.dumps({"runs": {self.keys["run_08"]: {"run_number": 12}}}))  # Written by hand.
        reply = self.enter_result("run_08", notes="Wet", label="Mine", run_number=7, colour="red")
        self.assertEqual(reply["override"], {"run_number": 12, "notes": "Wet"})
        row = self.rows()["run_08"]
        self.assertEqual((row["run_number"], row["notes"], row["label"]), (12, "Wet", "Run 8"))

    def test_the_dashboard_ranks_with_what_the_driver_entered(self):
        def ranking():
            bundle = self.ok("GET", self.at("bundle"))
            # The coaching still compares with the best run of the saved analysis.
            self.assertEqual(bundle["theoretical_optimal"]["best_clean_run_id"], "run_08")
            (best,) = [r["id"] for r in bundle["runs"] if r["is_best"]]
            self.assertEqual(best, bundle["best_clean_run_id"])
            return best, {r["id"]: r for r in bundle["runs"]}

        with get_event_lock(self.folder):  # No recalculation can have run.
            best, rows = ranking()
            self.assertEqual((best, rows["run_08"]["open_cones"], rows["run_08"]["raw_rank"]), ("run_08", ["C022", "C020"], 1))
            self.enter_result("run_08", cone_penalties=1)
            best, rows = ranking()
            self.assertEqual((best, rows["run_08"]["open_cones"], rows["run_08"]["cone_penalties"]), ("run_10", [], 1))
            self.enter_result("run_10", dnf=True)
            best, rows = ranking()
            # Run 11 took 50.0116 s and Run 3 took 50.2314 s.
            self.assertEqual((best, rows["run_10"]["raw_rank"], rows["run_11"]["raw_rank"]), ("run_11", None, 2))
            # Run 3 is slower on the recording and faster on the posted times.
            self.enter_result("run_11", official_time_s=50.3)
            self.enter_result("run_03", official_time_s=50.2)
            best, _ = ranking()
            self.assertEqual(best, "run_03")
            (listed,) = self.ok("GET", "/api/events")["events"]
            self.assertEqual(listed["best_time_s"], 50.2)

    def test_entries_belong_to_the_published_runs(self):
        # A running job replaces the manifest long before it publishes its analysis.
        path = self.folder / OUT / "runs_manifest.json"
        manifest = json.loads(path.read_bytes())
        for run, other in zip(manifest["runs"], [r["run_id"] for r in reversed(manifest["runs"])]):
            run["run_id"] = other
        path.write_text(json.dumps(manifest))

        self.assertEqual(self.enter_result("run_08", cone_penalties=2)["run_id"], "run_08")
        self.assertEqual({rid: r["cone_penalties"] for rid, r in self.rows().items() if r["cone_penalties"]}, {"run_08": 2})
        fix = self.ok("GET", self.at("next-run?run=run_10"))["fix"]
        plan = {"after": self.keys["run_10"], "target": self.keys["run_08"], "from": fix["from"], "to": fix["to"], "text": "Look up"}
        reply = self.ok("PUT", self.at("next-run"), plan)
        self.assertEqual((reply["last"]["run_id"], reply["plan"]["target_run_id"]), ("run_10", "run_08"))

    def test_an_entry_finds_its_recording_after_a_new_analysis(self):
        self.enter_result("run_06", notes="Second gear")
        self.finish_jobs()
        # The start gate moved by 0.1 s, and Run 6 and Run 7 changed their numbers.
        numbers = {"run_06": "run_07", "run_07": "run_06"}
        for run in self.bundle["runs"]:
            run["id"] = run["run_id"] = numbers.get(run["id"], run["id"])
            if run["id"] == "run_07":
                run["video_clips"][0]["clip_pts_start"] += 0.1
        (self.folder / BUNDLE).write_text(json.dumps(self.bundle))
        self.assertEqual(self.rows()["run_07"]["notes"], "Second gear")

        reply = self.enter_result("run_06", cone_penalties=1)  # The page still shows the old numbers.
        self.assertEqual((reply["run_id"], reply["override"]), ("run_07", {"notes": "Second gear", "cone_penalties": 1}))
        rows = self.rows()
        self.assertEqual((rows["run_07"]["notes"], rows["run_07"]["cone_penalties"]), ("Second gear", 1))
        self.assertEqual((rows["run_06"]["notes"], rows["run_06"]["cone_penalties"]), ("", 0))

    def test_an_entry_that_cannot_be_right_is_refused(self):
        before = files(self.folder)
        for payload in ({"recording_key": "2026-11-21_08-00-00@10.0"}, {"recording_key": "2026-11-21_12-50-26@59.0"},
                        {"cone_penalties": 0.5}, {"cone_penalties": -1}, {"official_time_s": -49.9}, {"official_time_s": True},
                        {"dnf": "no"}):
            with self.subTest(payload):
                body = {"recording_key": self.keys["run_08"], "notes": "New"} | payload
                self.refused(400, "PUT", self.at("runs/run_08/meta"), body)
        self.assertEqual(files(self.folder), before)
        self.assertEqual(self.statuses(), {})

    def test_an_entry_does_not_wait_for_a_running_job(self):
        with get_event_lock(self.folder):
            started = time.monotonic()
            first = self.enter_result("run_08", cone_penalties=1)
            second = self.enter_result("run_10", cone_penalties=2)
            self.assertLess(time.monotonic() - started, 2.0)
            rows = self.rows()
            self.assertEqual((rows["run_08"]["cone_penalties"], rows["run_10"]["cone_penalties"]), (1, 2))
            # The waiting recalculation has read nothing yet, so it serves both entries.
            self.assertEqual(self.statuses(), {first["job_id"]: "queued"})
            self.assertEqual(second["job_id"], first["job_id"])

    def test_an_entry_during_a_recalculation_starts_another_one(self):
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        self.add_caches()

        def recalculate(event_dir, *, progress_cb, **options):
            progress_cb("analytics", 5.0, "Reading the entries.")
            started.set()
            release.wait(20.0)
            return {"elapsed_s": 1.0, "warnings": []}

        with mock.patch("apexhunter.server.run_pipeline", recalculate):
            first = self.enter_result("run_08", cone_penalties=1)["job_id"]
            self.assertTrue(started.wait(20.0))
            second = self.enter_result("run_10", cone_penalties=2)["job_id"]
            release.set()
            self.finish_jobs()
        self.assertEqual(self.statuses(), {first: "done", second: "done"})
        self.assertNotEqual(first, second)

    def test_quick_entries_all_survive(self):
        fields = {"official_time_s": 50.5, "cone_penalties": 1, "notes": "Wet"}
        with get_event_lock(self.folder), ThreadPoolExecutor(8) as pool:
            sent = [pool.submit(self.enter_result, rid, **{name: value}) for rid in self.keys for name, value in fields.items()]
            for entry in sent:
                entry.result()
        for rid, row in self.rows().items():
            self.assertEqual({name: row[name] for name in fields}, fields, rid)

    def test_a_failed_recalculation_keeps_the_analysis_and_the_entry(self):
        before = files(self.folder / OUT)
        last = self.feed(self.enter_result("run_08", cone_penalties=2)["job_id"])[-1]
        self.assertEqual((last["type"], last["error"]), ("error", "The caches of the last processing are not on this computer. "
                                                         "Process the event again from its clips."))
        self.assertEqual(files(self.folder / OUT), before)
        self.assertEqual(self.rows()["run_08"]["cone_penalties"], 2)


class Processing(Dashboard):
    """Run 1 has one clip and Run 2 has two."""

    WARNING = "No verified cone map. Use full processing to include cone clearances."
    GATE = {"start_gate": {"east_m": 8.5, "north_m": -1.0, "heading_rad": 1.7}}

    def record_pipeline(self):
        calls = []

        def pipeline(event_dir, *, progress_cb, **options):
            calls.append((event_dir, options))
            progress_cb("telemetry", 50.0, "Reading clips.")
            return {"elapsed_s": 2.0, "warnings": [self.WARNING]}

        self.enter(mock.patch("apexhunter.server.run_pipeline", pipeline))
        self.addCleanup(self.finish_jobs)
        return calls

    def test_missing_clips_are_named_before_anything_changes(self):
        calls = self.record_pipeline()
        self.add_clips("run_01")
        self.add_clips("run_02", cameras=["front"])
        before = files(self.folder)
        for mode in ("full", "fast"):
            with self.subTest(mode):
                last = self.feed(self.ok("POST", self.at("process"), {"mode": mode})["job_id"])[-1]
                self.assertEqual(last["type"], "error")
                self.assertIn("Run 2", last["error"])
                self.assertNotIn("Run 1", last["error"])
        for gates in (self.GATE, {"reset": True}):
            self.assertIn("Run 2", self.refused(400, "PUT", self.at("gates"), gates))
        self.assertEqual((files(self.folder), calls), (before, []))

    def test_each_camera_of_each_clip_is_needed(self):
        self.record_pipeline()
        self.add_clips("run_01")
        self.add_clips("run_02")
        clips = [path for path in (self.folder / "raw").iterdir()]
        self.assertEqual(len(clips), 12)
        for clip in clips:
            with self.subTest(clip.name):
                clip.unlink()
                self.refused(400, "PUT", self.at("gates"), self.GATE)
                clip.write_bytes(b"clip")
        self.ok("PUT", self.at("gates"), self.GATE)

    def test_clips_in_a_zip_or_set_aside_count_as_present(self):
        calls = self.record_pipeline()
        self.add_clips("run_01", "excluded")
        self.add_clips("run_02", "elsewhere")
        (self.folder / "raw").mkdir()
        with zipfile.ZipFile(self.folder / "raw" / "SavedClips.zip", "w") as archive:
            for clip in (self.folder / "elsewhere").iterdir():
                archive.write(clip, f"SavedClips/2026-09-13_15-44-10/{clip.name}")
        shutil.rmtree(self.folder / "elsewhere")

        events = self.feed(self.ok("POST", self.at("process"), {"mode": "full"})["job_id"])
        self.assertEqual([e["type"] for e in events], ["progress", "progress", "done"])
        self.assertEqual(events[-1]["result"]["warnings"], [self.WARNING])
        self.assertEqual(calls, [(self.folder, {"mode": "full"})])

    def test_gates_are_saved_and_used(self):
        calls = self.record_pipeline()
        self.add_clips("run_01")
        self.add_clips("run_02")
        path = self.folder / "configs" / "course_gates.json"
        reply = self.ok("PUT", self.at("gates"), self.GATE)
        self.assertEqual(self.feed(reply["job_id"])[-1]["type"], "done")
        self.assertLessEqual(self.GATE["start_gate"].items(), reply["gates"]["start_gate"].items())
        self.assertEqual(json.loads(path.read_bytes()), reply["gates"])
        self.assertEqual(calls[-1][1]["gate_overrides"], reply["gates"])
        # The finish gate is another edit. It keeps the start gate.
        self.ok("PUT", self.at("gates"), {"finish_gate": {"east_m": 1.0, "north_m": 2.0}})
        self.assertLessEqual({"start_gate", "finish_gate"}, set(json.loads(path.read_bytes())))
        reply = self.ok("PUT", self.at("gates"), {"reset": True})
        self.assertIsNone(reply["gates"])
        self.assertFalse(path.exists())

    MISSING = "The caches of the last processing are not on this computer. Process the event again from its clips."
    UNFINISHED = "The last processing did not finish. Process the event again."

    def write_analysis(self, manifest, bundle):
        """Replace the two files that a recalculation starts from. None removes one."""
        for name, doc in ((OUT / "runs_manifest.json", manifest), (BUNDLE, bundle)):
            (self.folder / name).unlink(missing_ok=True)
            if doc is not None:
                (self.folder / name).write_text(json.dumps(doc))

    def test_a_recalculation_needs_a_finished_processing(self):
        calls = self.record_pipeline()
        job = self.ok("POST", self.at("process"), {"mode": "analytics_only"})["job_id"]
        self.assertEqual((self.feed(job)[-1]["error"], calls), (self.MISSING, []))
        self.add_caches()
        finished = json.loads((self.folder / OUT / "runs_manifest.json").read_bytes())
        # Processing writes the manifest first and adds vision_files after the cone map.
        interrupted = {key: value for key, value in finished.items() if key != "vision_files"}
        self.write_analysis(interrupted, self.bundle)
        published = files(self.folder / OUT)
        for job in (self.ok("POST", self.at("process"), {"mode": "analytics_only"}), self.enter_result("run_01", notes="Wet")):
            last = self.feed(job["job_id"])[-1]
            self.assertEqual((last["type"], last["error"]), ("error", self.UNFINISHED))
        self.assertEqual((files(self.folder / OUT), calls), (published, []))
        self.assertEqual(self.rows()["run_01"]["notes"], "Wet")

        self.add_clips("run_01")
        self.add_clips("run_02")
        for name, mode, manifest, bundle in (
            ("the whole processing again", "full", interrupted, self.bundle),
            ("an event without cones", "analytics_only", interrupted, self.bundle | {"cones": []}),
            ("a finished processing", "analytics_only", finished, self.bundle),
            ("no manifest", "analytics_only", None, self.bundle),
            ("no analysis", "analytics_only", interrupted, None),
        ):
            with self.subTest(name):
                calls.clear()
                self.write_analysis(manifest, bundle)
                last = self.feed(self.ok("POST", self.at("process"), {"mode": mode})["job_id"])[-1]
                self.assertEqual((last["type"], calls), ("done", [(self.folder, {"mode": mode})]))

    def test_a_recalculation_judges_the_files_after_a_running_processing(self):
        calls = self.record_pipeline()
        self.add_caches()
        finished = json.loads((self.folder / OUT / "runs_manifest.json").read_bytes())
        with get_event_lock(self.folder):
            self.write_analysis({key: value for key, value in finished.items() if key != "vision_files"}, self.bundle)
            job = self.ok("POST", self.at("process"), {"mode": "analytics_only"})["job_id"]
            time.sleep(0.3)  # A check that does not wait has failed by now.
            self.assertNotIn(self.statuses()[job], ("done", "error"))
            self.write_analysis(finished, self.bundle)
        self.assertEqual(self.feed(job)[-1]["type"], "done")
        self.assertEqual(len(calls), 1)

    def add_films(self, run_id, camera="front"):
        """One camera file of a run at its recorded place."""
        (run,) = [r for r in self.bundle["runs"] if r["id"] == run_id]
        path = self.folder / run["video_clips"][0]["files"][camera]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"clip")

    def test_a_film_plays_in_the_page_and_is_saved_on_request(self):
        folder = self.folder / OUT / "exports"
        folder.mkdir()
        (folder / "run_01.mp4").write_bytes(b"film")
        for query, saved in (("", None), ("?download=1", 'attachment; filename="run_01.mp4"')):
            status, data, headers = self.request("GET", self.at("exports/run_01.mp4") + query)
            self.assertEqual((status, data, headers["Content-Disposition"]), (200, b"film", saved))

    def test_a_film_needs_the_clips_of_its_runs(self):
        self.enter(mock.patch("apexhunter.server.render_run_video",
                              lambda *args, **options: {"filename": "run_01.mp4", "duration_s": 1.0}))
        one, both = {"run_id": "run_01"}, {"run_id": "run_01", "compare_run_id": "run_02", "layout": "compare_ab"}
        self.add_films("run_01", "back")  # Every layout shows the front camera.
        self.assertIn("clips of Run 1 are", self.refused(400, "POST", self.at("export-video"), one))
        self.add_films("run_01")
        self.assertIn("clips of Run 2 are", self.refused(400, "POST", self.at("export-video"), both))
        # Run 2 gives only its times to a film of Run 1.
        self.ok("POST", self.at("export-video"), both | {"layout": "three_views"})
        self.add_films("run_02")
        self.ok("POST", self.at("export-video"), both)
        self.assertEqual([j["mode"] for j in self.ok("GET", "/api/jobs")["jobs"]], ["film", "film"])

    def test_the_job_list(self):
        self.record_pipeline()
        self.add_caches()
        self.enter(mock.patch("apexhunter.server.render_run_video",
                              lambda *args, **options: {"filename": "run_01.mp4", "duration_s": 1.0}))
        self.create("Race & 1")
        self.add_films("run_01")
        first = self.ok("POST", self.at("process"), {"mode": "analytics_only"})["job_id"]
        other = self.ok("POST", "/api/events/Race%20%26%201/process", {"mode": "fast"})["job_id"]
        film = self.ok("POST", self.at("export-video"), {"run_id": "run_01"})["job_id"]
        self.finish_jobs()

        def listed(query=""):
            return [(j["job_id"], j["event_id"], j["mode"], j["status"], j["progress"])
                    for j in self.ok("GET", f"/api/jobs{query}")["jobs"]]

        rows = [(film, self.event, "film", "done", 100.0), (other, "Race & 1", "fast", "done", 100.0),
                (first, self.event, "analytics_only", "done", 100.0)]
        self.assertEqual(listed(), rows)
        self.assertEqual(listed(f"?event_id={quote(self.event)}"), [rows[0], rows[2]])
        self.assertEqual(listed("?event_id=Race%20%26%201"), [rows[1]])


if __name__ == "__main__":
    unittest.main()
