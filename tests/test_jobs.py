"""Background jobs, read through the feed that a page listens to."""

import contextlib
import io
import json
import threading
import time
import unittest

from apexhunter.jobs import JobManager, feed


def nothing(report):
    return {}, "Finished."


class JobFeed(unittest.TestCase):
    def setUp(self):
        self.jobs = JobManager()

    def start(self, work, message="Queued."):
        return self.jobs.start("event", "full", message, work)

    def events(self, job, stream=None):
        """Read a feed to its end. A feed that never ends fails after 20 s."""
        deadline = time.monotonic() + 20.0
        found = []
        for chunk in stream or feed(job, heartbeat_s=0.05):
            if chunk.startswith(b"event:"):
                kind, data = chunk.decode().strip().split("\n")
                found.append(json.loads(data.removeprefix("data: ")))
                self.assertEqual(kind, f"event: {found[-1]['type']}")
            self.assertLess(time.monotonic(), deadline, "The feed did not end.")
        return found

    def test_a_late_listener_gets_every_event(self):
        def work(report):
            report("telemetry", 25.0, "Reading clips.")
            report("analytics", 80.0, "Measuring sections.")
            return {"runs": 3}, "Complete in 2.0 s."

        job = self.start(work, "Processing.")
        first = self.events(job)
        self.assertEqual([(e["seq"], e["type"], e["progress"], e["message"]) for e in first], [
            (1, "progress", 0.0, "Processing."),
            (2, "progress", 25.0, "Reading clips."),
            (3, "progress", 80.0, "Measuring sections."),
            (4, "done", 100.0, "Complete in 2.0 s."),
        ])
        self.assertEqual(first[-1]["result"], {"runs": 3})
        self.assertEqual(self.events(job), first)

    def test_a_waiting_listener_gets_the_last_event(self):
        release = threading.Event()

        def work(report):
            report("vision", 50.0, "Finding cones.")
            release.wait(20.0)
            return {}, "Finished."

        job = self.start(work)
        stream = feed(job, heartbeat_s=0.05)
        while b"Finding cones." not in next(stream):
            pass
        release.set()
        self.assertEqual([e["type"] for e in self.events(job, stream)], ["done"])

    def test_no_listener_loses_the_end_of_a_short_job(self):
        def work(report):
            report("analytics", 50.0, "Halfway.")
            return {}, "Finished."

        for _ in range(200):
            self.assertEqual([e["message"] for e in self.events(self.start(work))], ["Queued.", "Halfway.", "Finished."])

    def test_an_exception_ends_the_job_with_its_message(self):
        def work(report):
            report("telemetry", 10.0, "Reading clips.")
            raise RuntimeError("No clips found.")

        with contextlib.redirect_stderr(io.StringIO()):
            job = self.start(work)
            last = self.events(job)[-1]
        self.assertEqual((last["type"], last["error"], last["progress"]), ("error", "No clips found.", 10.0))
        (saved,) = self.jobs.list_jobs()
        self.assertEqual((saved["status"], saved["error"]), ("error", "No clips found."))
        self.assertIsNotNone(saved["finished_at"])

    def test_history_drops_old_finished_jobs_and_never_a_running_one(self):
        release = threading.Event()
        self.addCleanup(release.set)
        running = self.start(lambda report: (release.wait(20.0), nothing(report))[1])
        for _ in range(60):
            newest = self.start(nothing)
            self.events(newest)
        kept = self.jobs.list_jobs()
        self.assertLessEqual(sum(j["status"] == "done" for j in kept), 50)
        self.assertGreaterEqual(sum(j["status"] == "done" for j in kept), 49)
        self.assertEqual(kept[0]["job_id"], newest.job_id)
        self.assertIs(self.jobs.get_job(running.job_id), running)
        release.set()
        self.assertEqual(self.events(running)[-1]["type"], "done")


if __name__ == "__main__":
    unittest.main()
