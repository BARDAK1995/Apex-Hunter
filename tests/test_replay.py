"""The motion that the race-day page draws, compared with the analysis of the demo events."""

import json
import unittest
from bisect import bisect_right
from pathlib import Path

from apexhunter.replay import replay, scene
from raceapp.analytics.ranking import eligible_segment

ROOT = Path(__file__).resolve().parent.parent
EVENTS = "CrazyTaxiway", "BacktoSchool", "Salem TestnTune"


def analysis(event):
    folder = ROOT / event / "processed" / "raceapp"
    bundle = json.loads((folder / "event_bundle.json").read_text(encoding="utf-8"))
    return bundle, {r["id"]: json.loads((folder / "runs" / f"{r['id']}.json").read_text(encoding="utf-8")) for r in bundle["runs"]}


def between(t, times, values):
    """The value at time t on the straight line between two samples, as the page draws it."""
    i = min(max(bisect_right(times, t), 1), len(times) - 1)
    share = (t - times[i - 1]) / (times[i] - times[i - 1])
    return values[i - 1] + share * (values[i] - values[i - 1])


class Replay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runs = [(event, row, runs[row["id"]]) for event in EVENTS for bundle, runs in [analysis(event)] for row in bundle["runs"]]

    def test_the_car_is_where_the_analysis_has_it(self):
        for event, row, run in self.runs:
            with self.subTest(event=event, run=row["label"]):
                shown, series, start = replay(run), run["time_series"], run["dist_series"]["t"][0]
                for t, x, y in zip(series["t"], series["x"], series["y"]):
                    self.assertAlmostEqual(between(t - start, shown["t"], shown["x"]), x, delta=0.02)
                    self.assertAlmostEqual(between(t - start, shown["t"], shown["y"]), y, delta=0.02)

    def test_the_clock_starts_at_the_start_and_ends_with_the_lap_time(self):
        for event, row, run in self.runs:
            with self.subTest(event=event, run=row["label"]):
                times = replay(run)["time_at_m"]
                self.assertEqual(times[0], 0)
                self.assertAlmostEqual(times[-1], row["telemetry_time_s"], delta=0.001)

    def test_both_ends_of_a_gap_stay(self):
        gaps = 0
        for event, row, run in self.runs:
            with self.subTest(event=event, run=row["label"]):
                shown, series = replay(run), run["time_series"]
                self.assertEqual(len(shown["gaps"]), sum(series["is_gap"][:-1]))
                for before, after in shown["gaps"]:
                    self.assertEqual(shown["t"][shown["t"].index(before) + 1], after)
                gaps += len(shown["gaps"])
        self.assertGreater(gaps, 0)

    def test_the_slowest_speed_of_a_section_includes_its_ends(self):
        for event, row, run in self.runs:
            with self.subTest(event=event, run=row["label"]):
                for section in replay(run)["sections"].values():
                    self.assertLessEqual(section["slowest_mps"], min(v for v in (section["entry_mps"], section["exit_mps"], 99) if v is not None))

    def test_a_pedal_is_where_the_recording_has_it(self):
        brakes = pedals = 0
        for event, row, run in self.runs:
            with self.subTest(event=event, run=row["label"]):
                series, s_m, shown = run["dist_series"], run["distance_grid_m"], replay(run)
                for braking in shown["braking"]:
                    i = s_m.index(braking["start_m"])
                    self.assertTrue(series["brake"][i] >= 0.5 and (i == 0 or series["brake"][i - 1] < 0.5), braking)
                    self.assertLess(braking["start_m"], braking["release_m"] + 1)
                    brakes += 1
                pressed = {s for s, down in zip(s_m, series["brake"]) if down is not None and down >= 0.5}
                self.assertFalse([s for s in pressed if not any(b["start_m"] <= s <= b["release_m"] for b in shown["braking"])], "A braking is missing.")
                for section in shown["sections"].values():
                    if section["throttle_on_m"] is not None:
                        i = s_m.index(section["throttle_on_m"])
                        self.assertGreaterEqual(series["throttle_pct"][i], 50)
                        self.assertLess(series["throttle_pct"][i - 1], 50)
                        self.assertFalse(series["is_gap"][i])
                        pedals += 1
        self.assertGreater(min(brakes, pedals), 100)

    def test_a_section_that_does_not_count_says_why(self):
        faults = {}
        for event, row, run in self.runs:
            for name, section in replay(run)["sections"].items():
                (source,) = [s for s in run["segments"] if s["id"] == name]
                self.assertEqual(section["fault"] is None, eligible_segment(source))
                faults[section["fault"]] = faults.get(section["fault"], 0) + 1
        self.assertGreater(min(faults["path"], faults["recording"]), 0)

    def test_a_recording_that_misses_a_part_has_no_replay(self):
        _, _, run = self.runs[0]
        times = [None, *run["dist_series"]["t_rel"][1:]]
        self.assertIsNone(replay({**run, "dist_series": {**run["dist_series"], "t_rel": times}}))

    def test_the_scene_has_every_cone_and_both_gates(self):
        for event in EVENTS:
            with self.subTest(event):
                bundle, _ = analysis(event)
                shown = scene(bundle)
                self.assertEqual([c["id"] for c in shown["cones"]], [c["id"] for c in bundle["cones"]])
                self.assertEqual(set(shown["gates"]), {"start", "finish"})
                self.assertEqual(shown["best_sections"]["time_s"], bundle["theoretical_optimal"]["time_s"])


if __name__ == "__main__":
    unittest.main()
