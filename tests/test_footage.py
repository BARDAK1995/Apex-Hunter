"""Which local recordings the dashboard and the exporter use, and how a held frame is marked."""

import json
import shutil
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from apexhunter.server import _cone_thumb_path, _local_media
from apexhunter.video_export import _FontBook, _mark_frame_holds, _resolve_side_cameras, render_run_video

ROOT = Path(__file__).resolve().parent.parent


class LocalFootage(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.event = Path(directory.name)

    def touch(self, relpath):
        path = self.event / relpath
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    def test_only_local_clips_and_matching_thumbnails_are_offered(self):
        front, rear = "raw/heat/front.mp4", "processed/raceapp/extracted/heat/back.mp4"
        evidence = {"relpath": front, "pts_s": 1.25}
        bundle = {
            "runs": [{"video_clips": [{"relpath": front, "files": {"front": front, "back": rear}}]}],
            "cones": [{"id": "C001", "evidence": evidence}],
            "calibration": {"qa": {"rear_review": {"runs": {"run_01": [{"relpath": "raw/review.mp4"}]}}}},
        }
        original = json.dumps(bundle)
        self.touch("raw/front.mp4")  # The same name in another folder is another recording.
        self.assertEqual(_local_media(self.event, bundle), {"clips": [], "thumbnails": []})

        self.touch(rear)
        self.touch(_cone_thumb_path(self.event, "C001", evidence).relative_to(self.event))
        self.assertEqual(_local_media(self.event, bundle), {"clips": [rear], "thumbnails": ["C001"]})
        self.assertEqual(json.dumps(bundle), original)

        self.touch(front)
        self.touch("raw/review.mp4")
        evidence["pts_s"] = 2.25  # New evidence for C001 makes the saved picture of it stale.
        self.assertEqual(_local_media(self.event, bundle),
                         {"clips": [rear, front, "raw/review.mp4"], "thumbnails": []})

    def test_auto_prefers_a_complete_pair_of_side_cameras(self):
        pillars, repeaters = ("left_pillar", "right_pillar", False), ("left_repeater", "right_repeater", True)
        clips = [{"files": {camera: f"{i}-{camera}.mp4" for camera in pillars[:2] + repeaters[:2]}} for i in (0, 1)]
        for clip in clips:
            for path in clip["files"].values():
                self.touch(path)
        self.assertEqual(_resolve_side_cameras(self.event, clips, "auto"), repeaters)
        (self.event / "1-right_repeater.mp4").unlink()
        self.assertEqual(_resolve_side_cameras(self.event, clips, "auto"), pillars)
        self.assertEqual(_resolve_side_cameras(self.event, clips, "repeaters"), repeaters)


class FilmName(unittest.TestCase):
    def test_each_render_gets_its_own_file(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        event = Path(directory.name) / "Race 1"
        out = Path("processed") / "raceapp"
        (event / out / "runs").mkdir(parents=True)
        for name in ("event_bundle.json", "runs/run_10.json", "runs/run_11.json"):
            shutil.copy2(ROOT / "CrazyTaxiway" / out / name, event / out / name)

        class Encoding(Exception):
            """The render has opened its file."""

        def render(clock, **options):
            with (mock.patch("apexhunter.video_export.datetime", mock.Mock(now=lambda: clock)),
                  mock.patch("apexhunter.video_export._encoder", side_effect=Encoding) as encoder,
                  self.assertRaises(Encoding)):
                render_run_video(event, "run_11", compare_run_id="run_10", segment_id="seg_01", quality="fast_720p", **options)
            return encoder.call_args.args[0].name

        first, second = datetime(2026, 12, 22, 7, 3, 50), datetime(2026, 12, 22, 7, 3, 51)
        self.assertEqual([render(first), render(second)], [
            "run_11_three_views_imperial_seg_01_720p30_20261222-070350.mp4",
            "run_11_three_views_imperial_seg_01_720p30_20261222-070351.mp4"])
        self.assertEqual(render(first, layout="compare_ab"),
                         "run_11_vs_run_10_ghost_imperial_seg_01_720p30_20261222-070350.mp4")


class HeldFrame(unittest.TestCase):
    def test_the_mark_stays_inside_the_held_view(self):
        fonts = _FontBook()
        for count in (1, 2, 3, 4):
            with self.subTest(views=count):
                canvas = np.zeros((count * 100, 320, 3), np.uint8)
                views = [(SimpleNamespace(holding=i == count - 1), 0, i * 100, 320, 100, "A") for i in range(count)]
                _mark_frame_holds(canvas, views, fonts, 1.0)
                self.assertFalse(canvas[:-100].any())
                self.assertTrue(canvas[-100:].any())
                views[-1][0].holding = False
                canvas.fill(0)
                _mark_frame_holds(canvas, views, fonts, 1.0)
                self.assertFalse(canvas.any())


if __name__ == "__main__":
    unittest.main()
