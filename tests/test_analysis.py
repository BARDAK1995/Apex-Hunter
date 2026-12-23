"""Small counterexamples for clocks, coverage, retrospective comparisons and course evidence."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from raceapp.analytics.metrics import split_components
from raceapp.analytics.ranking import eligible_segment, rank_runs, raw_order
from raceapp.analytics.results import bind_overrides, recording_key, results_for
from raceapp.analytics.review import sampling, timing_check
from raceapp.analytics.signals import (
    _lag_within_blocks,
    compute_understeer_proxy,
    sustained_scalar_peak,
)
from raceapp.analytics.trends import _compute_run_wot_power, compute_session_trends
from raceapp.artifacts import (
    current_map,
    file_digest,
    observation_key,
    verify_observations,
    vision_files,
)
from raceapp.telemetry import run_telemetry_stage
from raceapp.telemetry.exposures import camera_clock
from raceapp.telemetry.ingest import _sample_clock
from raceapp.vision.beams import _observed_frames, beam_readings, observed_pass, reference_gate
from raceapp.vision.clearance import (
    CONE_RAD,
    FRONT_AXLE,
    HALF_WID,
    _axle_time,
    _signed_gap,
)
from raceapp.vision.motion import match_evidence
from raceapp.vision.postpass import _height
from raceapp.vision.slalom import evaluate


class TimingTests(unittest.TestCase):
    def test_requires_two_local_ordered_crossings_and_plausible_distance(self):
        tr = dict(t_s=np.arange(0, 52, 0.1), speed_mps=np.full(520, 16.0))
        start = {"run": {"nose_t_s": 0.85, "t_s": 1.00}}
        finish = {"run": {"nose_t_s": 50.15, "t_s": 50.30}}
        readings = dict(start_gate=start, finish_gate=finish)
        self.assertTrue(observed_pass(readings, "run", tr, 800))
        for wrong in (
            dict(start_gate=start),
            dict(finish_gate=finish),
            dict(start_gate=finish, finish_gate=start),
            dict(start_gate=start, finish_gate={"run": {"nose_t_s": 50, "t_s": 53}}),
            dict(start_gate=start, finish_gate={"run": {"nose_t_s": 49, "t_s": 48}}),
        ):
            self.assertFalse(observed_pass(wrong, "run", tr, 800))
        for length in (100, 1100):
            self.assertFalse(observed_pass(readings, "run", tr, length))
        self.assertFalse(observed_pass(readings, "another", tr, 800))

    def test_manual_plane_survives_preexisting_automatic_reference(self):
        fixed = dict(source="manual", east_m=3.0)
        course = dict(start_gate=fixed, gps_start_gate=dict(source="auto", east_m=1.0))
        self.assertIs(reference_gate(course, "start_gate"), fixed)
        with tempfile.TemporaryDirectory() as folder:
            event = Path(folder)
            (event / "configs").mkdir()
            (event / "configs/timing_sightings.json").write_text('{"start_gate":{"s":{"left_pillar":[]}}}')
            runs = [dict(run_id="r", clips=[dict(stamp="s")])]
            with patch("raceapp.vision.beams._observed_frames") as match:
                self.assertEqual(beam_readings(event, course, runs, {"r": {"yaw_correction_rad": 0}}), {})
                match.assert_not_called()
            with self.assertRaisesRegex(ValueError, "no camera pose"):
                beam_readings(event, {}, runs, {})
            with self.assertRaisesRegex(ValueError, "unmatched exposures"):
                beam_readings(event, {}, runs, {"r": {"yaw_correction_rad": 0}})

    def test_sightings_use_exact_camera_counters_and_reject_missing_primary(self):
        cam = "right_repeater"
        clip = dict(clip_idx=0, stamp="sample", relpath="front", files={cam: "right"})
        tr = dict(seq=np.array([100, 101, 103, 104]), clip_idx=np.zeros(4),
                  clip_pts_s=np.array([0., 0.03, 0.09, 0.12]), t_s=np.array([0., 0.03, 0.09, 0.12]))
        with tempfile.TemporaryDirectory() as folder:
            event = Path(folder)
            index = event / "processed/raceapp/telemetry_index.json"
            index.parent.mkdir(parents=True)
            index.write_text(json.dumps({"pair_sync_cache": {"sample|" + cam: {"used_sh": 16}}}))
            table = (0.031 * np.arange(5), np.arange(116, 121))
            marks = np.array([[116, 120, 25], [117, 150, 24], [120, 180, 25]])
            with patch("raceapp.telemetry.exposures._table", return_value=table):
                aligned = _observed_frames(event, clip, tr, {cam: marks})
                np.testing.assert_array_equal(aligned[cam][:, 0], [100, 101, 104])
                self.assertEqual(marks[0, 0], 116)
                for missing in (115, 118, 121):
                    marks[1, 0] = missing
                    self.assertIsNone(_observed_frames(event, clip, tr, {cam: marks}))
                self.assertIsNone(_observed_frames(event, clip, tr, {cam: marks[:2]}))


class ClockTests(unittest.TestCase):
    def test_counter_honors_a_lost_packet_but_rejects_drift(self):
        seq = np.arange(100)
        seq[42:] += 2
        pts = seq / 36 + 0.004 * np.sin(seq)
        ids = np.zeros_like(seq)
        regular = _sample_clock(pts, seq, ids)
        np.testing.assert_allclose(regular, seq / 36)
        self.assertAlmostEqual(regular[42] - regular[41], 3 / 36)
        pts[40:50] += np.sin(np.linspace(0, np.pi, 10)) * 0.045
        np.testing.assert_array_equal(_sample_clock(pts, seq, ids), pts)

    def test_each_camera_uses_its_exposure_counter(self):
        clip = dict(
            clip_idx=0,
            stamp="start",
            relpath="a",
            files={"front": "a", "back": "b"},
            cam_offsets_s={"back": 0.011},
        )
        tr = dict(
            seq=np.arange(4), clip_idx=np.zeros(4), clip_pts_s=np.arange(4) * 0.03, t_s=2 + np.arange(4) / 36
        )
        rear = np.array([0.01, 0.04, 0.061, 0.099])
        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace)
            index = root / "processed" / "raceapp" / "telemetry_index.json"
            index.parent.mkdir(parents=True)
            index.write_text(json.dumps({"pair_sync_cache": {"start|back": {"used_sh": 16}}}))
            with patch("raceapp.telemetry.exposures._table", return_value=(rear, tr["seq"] + 16)):
                primary = camera_clock(root, clip, "front", tr)
                other = camera_clock(root, clip, "back", tr)
                self.assertTrue(other.counter_aligned)
                np.testing.assert_allclose(primary.to_run(tr["clip_pts_s"]), tr["t_s"])
                np.testing.assert_allclose(other.to_run(rear), tr["t_s"])
                np.testing.assert_allclose(other.to_media(tr["t_s"]), rear)
            with patch("raceapp.telemetry.exposures._table", return_value=None):
                sparse = camera_clock(root, clip, "back", tr)
                self.assertFalse(sparse.counter_aligned)
                np.testing.assert_allclose(sparse.to_media(tr["t_s"]), tr["clip_pts_s"] + 0.011)

    def test_lag_and_sustained_windows_never_bridge_a_gap(self):
        t = np.array([0, 0.05, 0.10, 0.60, 0.65, 0.70])
        valid = np.array([True, True, False, True, True])
        values = np.array([1.0, 2.0, 3.0, -1.0, -2.0, -3.0])
        lagged = _lag_within_blocks(t, values, valid, 0.025)
        np.testing.assert_allclose(lagged, [np.nan, 1.5, 2.5, np.nan, -1.5, -2.5])
        self.assertIsNone(sustained_scalar_peak(t, values, valid, 0, 0.70, window=0.25))
        sig = dict(
            t_s=t,
            steering_at_response=lagged,
            kappa=np.sign(values) * 0.01,
            speed_smooth=np.full(6, 15.0),
            lat_g_smooth=np.sign(values) * 0.8,
        )
        np.testing.assert_allclose(
            compute_understeer_proxy(sig, 200.0), [np.nan, -0.5, 0.5, np.nan, -0.5, 0.5], atol=1e-10
        )

    def test_boundary_coverage_includes_unsampled_gate_edges(self):
        trace = {"t_s": [1.0, 2.0, 3.0, 4.0, 5.0], "valid_step": [True, False, False, True]}
        q = sampling(trace, 0.5, 5.5)
        self.assertEqual(q["observed_pct"], 40.0)
        self.assertEqual([gap["duration_s"] for gap in q["gaps"]], [0.5, 2.0, 0.5])
        self.assertEqual(sampling(trace, 0.0, 0.4)["observed_pct"], 0)
        with self.assertRaises(ValueError):
            sampling({**trace, "t_s": [1, 2, 2, 3, 4]}, 0.0, 5.0)


def sector(length=40.0, time=2.0, **kw):
    return dict({"complete": True, "coverage_pct": 100.0, "path_length_m": length, "split_s": time}, **kw)


def pass_row(rid, duration, **flags):
    return dict({"id": rid, "telemetry_time_s": duration, "official_time_s": None}, **flags)


class ResultsTests(unittest.TestCase):
    @staticmethod
    def run_info(number, clock, start=0):
        clip = dict(
            stamp="minute",
            relpath="raw/Minute-front.mp4",
            clip_idx=2,
            clip_pts_start=start,
            clip_pts_end=start + 15,
        )
        return dict(run_id=f"run_{number:02}", run_number=number, clock_str=clock, clips=[clip])

    def test_counter_is_scoped_to_the_file_and_pass(self):
        runs = [self.run_info(1, "12:00:00"), self.run_info(2, "12:00:30", start=30)]
        explicit = dict(start_file=r"raw\minute-front.mp4", start_seq=20, reported_seconds="32.40", run=5)
        clock = dict(launch="12:00:01", reported_seconds="31.60", run=4)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "trajectories").mkdir()
            for r, seq in zip(runs, [10, 20]):
                # Counter 20 also exists on an unrelated clip in the first pass.
                np.savez(root / "trajectories" / (r["run_id"] + ".npz"), clip_idx=[1, 2], seq=[20, seq])
            expected, issues = results_for(runs, {"runs": [clock, explicit]}, {}, root)
            self.assertEqual(issues, [])
            self.assertEqual(expected["run_02"]["official_time_s"], 32.4)
            self.assertEqual(expected["run_02"]["official_source"], "file+counter")
            self.assertEqual(expected["run_01"]["official_source"], "launch")
            self.assertEqual(results_for(runs, {"runs": [explicit, clock]}, {}, root), (expected, []))
            for key, code in ((None, "ambiguous_result"), (999, "unmatched_result")):
                row = dict(explicit, start_seq=key, launch="12:00:01")
                result, issues = results_for(runs, {"runs": [row]}, {}, root)
                self.assertEqual([i["code"] for i in issues], [code])
                self.assertTrue(all(v["official_time_s"] is None for v in result.values()))

    def test_nearest_launch_must_be_unique_even_across_midnight(self):
        first = self.run_info(1, "23:59:57")
        second = self.run_info(2, "00:00:03", start=30)
        row = dict(launch="00:00:00", reported_seconds=34)
        merged, issues = results_for([first, second], {"runs": [row]}, {}, None)
        self.assertEqual([i["code"] for i in issues], ["ambiguous_result"])
        self.assertTrue(all(x["official_time_s"] is None for x in merged.values()))
        merged, issues = results_for([first], {"runs": [row, {"posted": "08:00"}]}, {}, None)
        self.assertEqual(issues, [])
        self.assertEqual(merged["run_01"]["official_time_s"], 34)

    def test_overrides_follow_recordings_and_reject_malformed_values(self):
        first = self.run_info(1, "11:12:13")
        anchor = recording_key(first["clips"])
        renumbered = dict(first, run_id="run_07")
        saved = {"runs": {anchor: {"official_time_s": 32.3}, "missing@1": {"excluded": True}}}
        merged, issues = results_for([renumbered], {}, saved, None)
        self.assertEqual(merged["run_07"]["official_time_s"], 32.3)
        self.assertEqual([i["code"] for i in issues], ["unmatched_edit"])
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            bind_overrides({anchor: {}, "run_01": {}}, [first])
        for bad in ("minute@nan", "minute@-3", "minute@inf"):
            with self.assertRaises(ValueError):
                bind_overrides({bad: {}}, [first])
        for fields in ({"start_seq": 10}, {"start_file": "minute-front.mp4", "start_seq": 10.9},
                       {"run": True}, {"run": 1.1}, {"run": 0}, {"cone_penalties": 0.2},
                       {"reported_seconds": float("nan")}, {"dnf": "yes"}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                results_for([first], {"runs": [dict(fields, launch=first["clock_str"])]}, {}, None)


class Comparisons(unittest.TestCase):
    def test_raw_and_clean_are_distinct_and_never_invent_a_benchmark(self):
        rows = [
            pass_row("c", 42.0),
            pass_row("p", 40.0, cone_penalties=1),
            pass_row("d", 20.0, dnf=True),
            pass_row("b", 41.0),
            pass_row("e", 30.0, excluded=True),
            pass_row("h", 10.0, is_partial=True),
        ]
        self.assertEqual(rank_runs(rows), "b")
        self.assertEqual([r["id"] for r in raw_order(rows)], ["p", "b", "c"])
        for r in rows:
            r["cone_penalties"] = 1
        self.assertIsNone(rank_runs(rows))
        self.assertFalse(any(r["is_best"] or r["eligible"] for r in rows))

    def test_official_calibration_is_leave_one_out(self):
        rows = [
            pass_row(str(i), 30 + dt, official_time_s=30.0, eligible=True)
            for i, dt in enumerate([0.1, 0.11, 0.3])
        ]
        rows.append(pass_row("bad", 55, official_time_s=30.0, eligible=False))
        check = timing_check(rows)
        self.assertEqual(check["count"], 3)
        self.assertAlmostEqual(check["loo_max_abs_s"], 0.195)
        self.assertEqual(check["worst_run_id"], "2")
        self.assertNotIn("loo_median_abs_s", timing_check(rows[:2]))

    def test_split_identity_is_pair_specific_and_symmetric(self):
        a, b = sector(34.0, 2.3), sector(35.0, 2.0)
        length, speed = split_components(a, b)
        self.assertLess(length, 0.0)
        self.assertAlmostEqual(length + speed, 0.3)
        np.testing.assert_allclose(split_components(b, a), [-length, -speed])
        for invalid in (
            sector(off_course=True),
            sector(coverage_pct=89.9),
            sector(complete=False),
            sector(time=0),
        ):
            self.assertFalse(eligible_segment(invalid))
            self.assertIsNone(split_components(a, invalid))

    def test_power_needs_a_whole_straight_full_throttle_window(self):
        t = np.arange(15) * 0.025
        sig = dict(
            t_s=t,
            speed_mps=21.0 + 4 * t,
            lat_g=0 * t,
            pedal_pct=0 * t + 100,
            steer_deg=0 * t,
            steer_rate_deg_s=0 * t,
            valid_step=np.ones(14, bool),
        )
        self.assertGreater(_compute_run_wot_power(sig, 0, 0.35)[0], 80)
        for channel, value in (("lat_g", 1.0), ("valid_step", False), ("pedal_pct", 40.0)):
            bad = {k: v.copy() for k, v in sig.items()}
            bad[channel][6] = value
            self.assertEqual(_compute_run_wot_power(bad, 0, 0.35), (None, None, None))

    def test_single_or_sparse_session_cannot_identify_tire_state(self):
        t = np.arange(100) * 0.025
        sig = dict(
            t_s=t,
            speed_mps=12 + t,
            lat_g=t * 0 + 0.8,
            lon_g=t * 0 - 0.6,
            combined_g=t * 0 + 1,
            pedal_pct=0 * t,
            steer_deg=0 * t,
            steer_rate_deg_s=0 * t,
            steering_at_response=0 * t + 90.0,
            understeer_deg=t * 0 + 12,
            valid_step=np.ones(len(t) - 1, bool),
        )
        r = dict(
            id="one",
            label="Test",
            _sig=sig,
            _proj={"t": t, "valid_mask": t >= 0},
            segments=[sector(sustained_08s_peak_g=0.8)],
            eligible=False,
            telemetry_time_s=2.5,
        )
        empty = compute_session_trends([r], [], {})
        self.assertIsNone(empty["peak_grip_run_id"])
        self.assertIsNone(empty["runs"][0]["grip_index"])
        r["eligible"] = True
        sparse = {**r, "id": "two", "_sig": {**sig, "lon_g": t * 0}}
        report = compute_session_trends([r, sparse], [], {})
        self.assertEqual(report["baseline"]["run_ids"], ["one"])
        self.assertEqual(report["runs"][0]["load_state"], "baseline")
        self.assertIsNone(report["runs"][1]["grip_index"])
        self.assertIsNone(report["heat_comparison"])


class VisionEvidence(unittest.TestCase):
    def test_exact_stamp_and_counter_match_survives_a_gate_edit(self):
        source = dict(
            stamps=["a", "b"], clip_idx=[0, 0, 1], seq=[1, 2, 1], motion={"roll_rad": [0.01, 0.02, 0.03]}
        )
        observations = [{"sample_idx": i} for i in (-1, 0, 1, 2, 3)]
        doc = dict(sources={"r": source}, runs={"r": observations}, side_evidence={"r": observations})
        run = {"run_id": "r", "clips": [{"clip_idx": 0, "stamp": "b"}]}
        tr = dict(clip_idx=np.zeros(2, int), seq=np.arange(1, 3), t_s=np.array([1.0, 1.03]))
        match_evidence(doc, run, tr)
        for channel in ("runs", "side_evidence"):
            self.assertEqual(doc[channel]["r"], [{"sample_idx": 0, "t_s": 1.0}])
        np.testing.assert_allclose(tr["roll_rad"], [0.03, 0.0])

    def test_preserve_a_real_stagger_and_flag_a_false_alignment(self):
        cones = [dict(id=str(i), x=x, y=y) for i, (x, y) in enumerate([(0.0, 0.0), (0.8, 15.0), (0.0, 30.0)])]
        ids = ["0", "1", "2"]
        chord = {"ids": ids, "camera_m": 0.79, "run_mad_m": 0.04}
        rows = [{"ids": ids, "chords": [chord]}]
        evaluate(cones, rows)
        self.assertAlmostEqual(chord["map_m"], 0.8)
        self.assertFalse(chord["review"])
        cones[1]["x"] = 0.0
        evaluate(cones, rows)
        self.assertTrue(chord["review"])

    def test_upright_beside_pointer_and_a_fallen_cone_are_distinct(self):
        img = np.full((170, 210, 3), 175, np.uint8)
        base, tip = np.array([90.0, 110.0]), np.array([90.0, 60.0])
        self.assertIsNone(_height(img, base, tip))
        img[98:111, 80:136] = (10, 60, 220)
        self.assertLess(_height(img, base, tip), 0.4)
        img[60:110, 84:97] = (10, 60, 220)
        self.assertGreater(_height(img, base, tip), 0.95)

    def test_axle_clock_stops_at_a_gap_and_overlap_is_signed(self):
        self.assertAlmostEqual(_signed_gap(0.0, HALF_WID + CONE_RAD), 0.0)
        self.assertLess(_signed_gap(0.0, -HALF_WID), 0.0)
        tr = {
            "t_s": np.array([5.0, 5.05]),
            "heading_rad": np.zeros(2),
            "east_m": np.ones(2),
            "north_m": np.arange(2.0),
        }
        site = np.array([0.0, FRONT_AXLE + 0.5])
        self.assertAlmostEqual(_axle_time(tr, site, 0), 5.025)
        tr["is_gap_after"] = np.array([1, 0])
        self.assertIsNone(_axle_time(tr, site, 0))


class DataIntegrity(unittest.TestCase):
    def test_processing_an_offline_demo_preserves_all_analyses(self):
        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace)
            (root / "raw").mkdir()
            out = root / "processed" / "raceapp"
            out.mkdir(parents=True)
            saved = {
                "runs_manifest.json": '{"runs":[{"run_id":"run_02"}]}',
                "event_bundle.json": '{"runs":[{"id":"run_02"}]}',
                "course_reference.json": "{}",
                "telemetry_index.json": '{"clips":[]}',
            }
            for name, content in saved.items():
                (out / name).write_text(content)
            with self.assertRaisesRegex(ValueError, "Kept prior results"):
                run_telemetry_stage(root)
            for name, content in saved.items():
                self.assertEqual((out / name).read_text(), content)

    def test_optical_evidence_is_bound_to_recordings_and_lens(self):
        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace)
            out = root / "processed" / "raceapp"
            out.mkdir(parents=True)
            (root / "configs").mkdir()
            spec = dict(relpath="raw/front.mp4", size=42, mtime_ns=18, seq_start=0, seq_end=10)
            (out / "telemetry_index.json").write_text(json.dumps({"clips": [spec]}))
            clip = dict(stamp="a", relpath=spec["relpath"], cam_offsets_s={}, files={})
            run = dict(activity_type="race", primary_camera="front", run_id="r", clips=[clip])
            manifest = dict(runs=[run])
            key = observation_key(out, manifest)
            clip["start_run_t"] = 3.0
            self.assertEqual(key, observation_key(out, manifest))
            clip["stamp"] = "b"
            self.assertNotEqual(key, observation_key(out, manifest))
            clip["stamp"] = "a"
            observations = {"sources": {"r": {}}, "input_key": key}
            rays = out / "cone_observations.json"
            rays.write_text(json.dumps(observations))
            (out / "cone_map.json").write_text(json.dumps({"observations_sha256": file_digest(rays)}))
            verify_observations(out, manifest, observations)
            marks = root / "configs" / "timing_sightings.json"
            marks.write_text('{"start_gate":{}}')
            with self.assertRaises(ValueError):
                verify_observations(out, manifest, observations)
            marks.unlink()
            (root / "configs" / "rear-lens.json").write_text("{}")
            with self.assertRaises(ValueError):
                verify_observations(out, manifest, observations)
            self.assertIsNone(current_map(out, manifest))
            (out / "clearances").mkdir()
            gap = out / "clearances" / "r.json"
            gap.write_text("{}")
            manifest["vision_files"] = vision_files(out, manifest)
            self.assertIsNotNone(current_map(out, manifest))
            gap.write_text('{"old":true}')
            with self.assertRaises(ValueError):
                current_map(out, manifest)
