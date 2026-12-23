"""The index of exported films."""

import json
import os
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

from apexhunter.library import movies, page, write_library


class Films(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.event = Path(directory.name) / "Local event"
        self.exports = self.event / "processed" / "raceapp" / "exports"
        self.exports.mkdir(parents=True)

    def film(self, name, saved_at=1_000_000_000):
        """Half a second of picture."""
        path = self.exports / name
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 30.0, (64, 48))
        for _ in range(15):
            writer.write(np.full((48, 64, 3), 90, np.uint8))
        writer.release()
        os.utime(path, (saved_at, saved_at))

    @staticmethod
    def catalog(html):
        text = html.decode("utf-8")
        return json.JSONDecoder().raw_decode(text, text.index('{"event"'))[0]

    def test_exports_are_grouped_by_what_they_show(self):
        names = {
            "run_10_three_views_imperial_1628p36.mp4": "Full runs",
            "run_10_three_views_imperial_720p30_20261222-070350.mp4": "Full runs",
            "run_10_vs_run_08_ghost_imperial_720p30.mp4": "Full runs",
            "run_10_front_hud_metric_seg_04_720p30_20261222-070350.mp4": "Segments",
            "run_10_vs_run_08_distance_metric_seg_04_720p30.mp4": "Segments",
            "paddock walk.mp4": "Other",
        }
        for name in (*names, ".pending_take.mp4"):
            self.film(name)
        (self.exports / "notes.txt").touch()
        items = {m["filename"]: m for m in movies(self.exports, "/exports/")}
        self.assertEqual({name: m["group"] for name, m in items.items()}, names)
        walk = items["paddock walk.mp4"]
        self.assertEqual((walk["width"], walk["height"], walk["fps"], walk["duration_s"]), (64, 48, 30.0, 0.5))
        self.assertEqual(walk["url"], "/exports/paddock%20walk.mp4")
        self.assertEqual(walk["download_url"], "/exports/paddock%20walk.mp4?download=1")

    def test_the_page_opens_the_newest_full_run(self):
        self.film("run_01_three_views_imperial.mp4", 1_000_000_000)
        self.film("run_02_three_views_imperial.mp4", 1_000_000_100)
        self.film("run_02_three_views_imperial_seg_04.mp4", 1_000_000_200)
        html = page(self.exports, "Race </script> 1", movies(self.exports))
        self.assertNotIn(b"Race </script>", html)
        data = self.catalog(html)
        self.assertEqual(data["event"], "Race </script> 1")
        self.assertEqual([m["filename"] for m in data["movies"]], [
            "run_02_three_views_imperial.mp4", "run_01_three_views_imperial.mp4", "run_02_three_views_imperial_seg_04.mp4"])
        self.assertTrue(data["poster"].startswith("data:image/jpeg;base64,"))

    def test_the_local_index_links_to_the_films_beside_it(self):
        self.assertIsNone(write_library(self.event))
        self.assertEqual(list(self.exports.iterdir()), [])
        self.film("paddock walk.mp4")
        index = write_library(self.event)
        self.assertEqual(index.parent, self.exports)
        self.assertEqual({p.name for p in self.exports.iterdir()}, {"paddock walk.mp4", index.name})
        (item,) = self.catalog(index.read_bytes())["movies"]
        self.assertEqual((item["url"], item["download_url"]), ("paddock%20walk.mp4", "paddock%20walk.mp4"))


if __name__ == "__main__":
    unittest.main()
