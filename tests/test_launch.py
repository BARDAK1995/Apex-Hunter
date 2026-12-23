"""How the launchers start."""

import contextlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

import launch_app
from launch_app import claim, open_server

ROOT = Path(__file__).resolve().parent.parent


class OpenServer(unittest.TestCase):
    def open(self, host, preferred):
        """A running server on a workspace of its own with one event."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        Path(directory.name, f"Event of {Path(directory.name).name}", "raw").mkdir(parents=True)
        server = open_server(Path(directory.name), host, preferred)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def test_a_taken_port_is_left_alone(self):
        for host in ("127.0.0.1", "0.0.0.0"):
            with self.subTest(host):
                first = self.open("127.0.0.1", 0)
                second = self.open(host, first.server_address[1])
                self.assertNotEqual(second.server_address[1], first.server_address[1])
                for server in (first, second):  # Each address reaches its own server.
                    with urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}/api/events", timeout=20) as answer:
                        (event,) = json.load(answer)["events"]
                    self.assertEqual(event["id"], f"Event of {server.workspace_root.name}")

    def test_a_port_of_another_program_is_left_alone(self):
        for host in ("127.0.0.1", "0.0.0.0"):
            with self.subTest(host), contextlib.closing(socket.socket()) as other:
                other.bind(("127.0.0.1", 0))
                other.listen()
                self.assertNotEqual(self.open(host, other.getsockname()[1]).server_address[1], other.getsockname()[1])


class SecondStart(unittest.TestCase):
    """The app already runs on a workspace with one analysed event."""

    EVENT = "CrazyTaxiway"

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.workspace = Path(directory.name).resolve()
        bundle = Path(self.EVENT) / "processed" / "raceapp" / "event_bundle.json"
        (self.workspace / bundle).parent.mkdir(parents=True)
        shutil.copy2(ROOT / bundle, self.workspace / bundle)
        self.app = subprocess.Popen(
            [sys.executable, "-B", "-c", "import sys, launch_app, pathlib; held = launch_app.claim(pathlib.Path(sys.argv[1])); "
             "print(bool(held), flush=True); sys.stdin.read()", str(self.workspace)],
            cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(self.app.communicate)
        self.addCleanup(self.app.kill)
        self.assertEqual(self.app.stdout.readline().strip(), "True")

    def launch(self, *args, workspace=None):
        """The exit code and the two outputs of `launch_app.py`, and whether it processed or served anything."""
        argv = ["launch_app.py", "--workspace", str(workspace or self.workspace), "--no-browser", *args]
        with (mock.patch.object(sys, "argv", argv), mock.patch("launch_app.open_server") as serve,
              mock.patch("launch_app.process") as process, contextlib.redirect_stdout(io.StringIO()) as out,
              contextlib.redirect_stderr(io.StringIO()) as err):
            serve.return_value.server_address = "127.0.0.1", 8765
            code = launch_app.main()
        return code, out.getvalue(), err.getvalue(), serve.called or process.called

    def review(self):
        """The line of each run in the printed review."""
        code, out, _, started = self.launch("--event", self.EVENT, "--review")
        self.assertEqual((code, started), (0, False))
        return {line.split()[0]: line for line in out.splitlines() if line.startswith("run_")}

    def test_a_second_start_does_nothing(self):
        for args in ((), ("--port", "9000"), ("--host", "0.0.0.0"), ("--event", self.EVENT), ("--process", self.EVENT),
                     ("--process", self.EVENT, "--review", "--process-only")):
            with self.subTest(args):
                code, out, err, started = self.launch(*args)
                self.assertEqual((code, out, started), (1, "", False))
                self.assertIn("already runs on this workspace", err)

    def test_another_workspace_can_start_beside_it(self):
        with tempfile.TemporaryDirectory() as other:
            code, _, err, started = self.launch(workspace=other)
        self.assertEqual((code, err, started), (0, "", True))

    def test_the_workspace_is_free_after_a_crash(self):
        self.app.kill()
        for _ in range(200):  # The system needs a moment.
            if held := claim(self.workspace):
                held.close()
                break
            time.sleep(0.05)
        for _ in range(2):  # A start also frees it at its end.
            code, _, err, started = self.launch()
            self.assertEqual((code, err, started), (0, "", True))

    def test_an_unknown_workspace_is_refused(self):
        with self.assertRaises(SystemExit):
            self.launch(workspace=self.workspace / "missing")
        self.assertFalse((self.workspace / "missing").exists())

    def test_the_library_can_be_refreshed_beside_it(self):
        code, out, err, started = self.launch("--event", self.EVENT, "--library")
        self.assertEqual((code, err, started), (0, "", False))
        self.assertTrue(out)

    def test_an_event_can_be_given_as_a_path(self):
        for name in (self.EVENT, f".{os.sep}{self.EVENT}{os.sep}"):
            with self.subTest(name), tempfile.TemporaryDirectory() as other:
                shutil.copytree(self.workspace / self.EVENT, Path(other) / self.EVENT)
                code, out, err, _ = self.launch("--event", name, workspace=other)
                self.assertEqual((code, err), (0, ""))
                self.assertIn(f"/?event={self.EVENT}\n", out)

    def test_the_review_shows_the_entries(self):
        before = self.review()
        self.assertEqual(len(before), 11)
        self.assertIn("review C022 C020", before["run_08"])
        (self.workspace / self.EVENT / "configs").mkdir()
        (self.workspace / self.EVENT / "configs" / "run_overrides.json").write_text(json.dumps({"runs": {
            "run_08": {"cone_penalties": 0}, "run_09": {"cone_penalties": 2}, "run_10": {"official_time_s": 49.9}, "run_03": {"dnf": True}}}))
        after = self.review()
        self.assertNotIn("review", after["run_08"])
        for rid, shown in (("run_09", "2 cones scored"), ("run_10", "49.9000"), ("run_03", "DNF")):
            self.assertNotIn(shown, before[rid])
            self.assertIn(shown, after[rid])


class MacScript(unittest.TestCase):
    def test_a_mac_can_read_it(self):
        # One Windows line end makes the first line name a shell that does not exist.
        self.assertNotIn(b"\r", (ROOT / "start_mac.sh").read_bytes())


if __name__ == "__main__":
    unittest.main()
