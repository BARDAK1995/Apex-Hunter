"""Counter, motion and review invariants of the reconstruction."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from raceapp.media import get_ffmpeg_exe
from raceapp.telemetry.cone_slam import _joint_contacts, _pack_run_observations, _with_beams
from raceapp.telemetry.fusion import GRAVITY_MPS2, motion_steps
from raceapp.vision.calibration import _track_split, side_mount, build_nominal_side_model, level_ray, side_origin
from raceapp.vision.beams import observe, registration_anchors
from raceapp.vision.course_map import _opening_edges
from raceapp.vision.landmarks import combine_review, rear_base
from raceapp.vision.postpass import _rear_vertical, review


class FFmpegTests(unittest.TestCase):
    def test_the_bundled_version_wins_over_path_and_the_environment_wins_over_both(self):
        with tempfile.TemporaryDirectory() as folder:
            bundled = Path(folder) / "binaries" / "ffmpeg-test"
            bundled.parent.mkdir()
            bundled.touch()
            with patch.dict(os.environ, IMAGEIO_FFMPEG_EXE=""), patch("shutil.which", return_value="on-path"), \
                    patch("imageio_ffmpeg.__file__", str(Path(folder) / "__init__.py")), \
                    patch("imageio_ffmpeg.get_ffmpeg_exe", return_value="ffmpeg"):  # The answer after a failed check.
                self.assertEqual(get_ffmpeg_exe(), str(bundled))
                os.environ["IMAGEIO_FFMPEG_EXE"] = "my-ffmpeg"
                self.assertEqual(get_ffmpeg_exe(), "my-ffmpeg")
                del os.environ["IMAGEIO_FFMPEG_EXE"]
                bundled.unlink()
                self.assertEqual(get_ffmpeg_exe(), "on-path")


class GateSetupTests(unittest.TestCase):
    def test_distinct_tripods_do_not_share_positions_or_registration_offsets(self):
        tr = dict(heading_rad=[0.], east_m=[0.], north_m=[0.])
        points = {"a": 0., "b": 1., "c": 10., "d": 11.}
        beams = {"finish_gate": {
            rid: dict(sample_idx=0, setup="early" if x < 5 else "late", heads_m=[[x, -3.], [x, 3.]])
            for rid, x in points.items()
        }}
        offsets = registration_anchors(beams, dict.fromkeys(points, tr), [0., 100.])
        np.testing.assert_allclose([offsets[r][0][1][1] for r in points], [.5, -.5, .5, -.5])
        packed = {rid: _pack_run_observations([], np.array([0.]), {}) for rid in points}
        observations, active = _with_beams(packed, np.ones(1, bool), beams)
        self.assertEqual(len(active), 5)
        for rid in points:
            np.testing.assert_array_equal(observations[rid]["cone_idx"], [1, 2] if rid in "ab" else [3, 4])
        for reading in beams["finish_gate"].values():
            del reading["setup"]
        _, active = _with_beams(packed, np.ones(1, bool), beams)
        self.assertEqual(len(active), 3)

    def test_closest_upright_defines_each_edge_of_a_double(self):
        for side in (-1, 1):
            inner = dict(x=2 * side, y=1., d_m=2 * side)
            outer = dict(x=2.32 * side, y=1.04, d_m=2.32 * side)
            down_course = dict(x=2.1 * side, y=1.4, d_m=2.1 * side)
            self.assertEqual(_opening_edges([outer, inner, down_course], 0.), [inner, down_course])


class MotionTests(unittest.TestCase):
    def test_join_integration_resolves_velocity_direction_and_yaw_derivatives(self):
        t = np.array([0., .5])
        r, speed = 25., 15.
        h = t * speed / r
        steps = motion_steps(np.array([0]), np.diff(t), np.array([True]), t*0+speed, t*0, t*0,
                             t*0 + speed**2/(r*GRAVITY_MPS2), .01)
        e, n = steps.world(h)
        want = [r * (1-np.cos(h[-1])), r * np.sin(h[-1])]
        np.testing.assert_allclose([e.sum(), n.sum()], want, atol=.0001)
        de, dn = steps.world(h + 1.e-6)
        np.testing.assert_allclose((de-e)/1.e-6, n, atol=3.e-6)
        np.testing.assert_allclose((dn-n)/1.e-6, -e, atol=3.e-6)


class CameraTests(unittest.TestCase):
    def test_production_mounts_match_gate_blind_field_fit(self):
        report = json.loads(Path(__file__).with_name("side-fit.json").read_bytes())
        for cam, fit in report["mounts"].items():
            active = side_mount(cam)
            self.assertEqual(list(active["image_size_px"]), fit["image_size_px"])
            for k in ("focal_px", "k", "yaw_deg", "pitch_deg", "bank_deg"):
                self.assertAlmostEqual(active[k], fit[k], delta=.0001)

    def test_within_run_holdout_has_no_shared_detection(self):
        q = np.zeros((14, 8))
        i, j = np.array([0, 1, 2, 4, 5]), np.array([1, 2, 3, 5, 6])
        train = _track_split(q, i, j)
        self.assertTrue(train.any() and (~train).any())
        self.assertFalse(set(np.r_[i[train], j[train]]) & set(np.r_[i[~train], j[~train]]))

    def test_timing_and_cone_rays_share_mirrored_mount(self):
        for side, sign in (("left", -1), ("right", 1)):
            for kind in ("pillar", "repeater"):
                cam = side + "_" + kind
                model = build_nominal_side_model(cam)
                m = side_mount(cam)
                w, h = m["image_size_px"]
                origin = side_origin(cam, sign*.025, .01)
                f, r, d = level_ray(m, .63*w, .79*h, sign*.025, .01)
                x, y, _ = model.project(.5 + sign*.13, .79 + .08*model.foot_fraction, .08, .025, .01)
                np.testing.assert_allclose([x, y*sign], np.array(origin[:2]) + origin[2]*np.array([f,r])/d)

    def test_wide_physical_beam_and_degenerate_observations(self):
        from scipy.optimize import brentq
        t = np.arange(-1., 1., .025)
        z = np.zeros_like(t)
        tr = dict(t_s=t, speed_mps=z+15., seq=np.arange(t.size), clip_idx=z,
                  heading_rad=z, sideslip_rad=z, roll_rad=z, pitch_rad=z, is_gap_after=z)
        marks = {}
        for cam in ("left_pillar", "right_pillar"):
            mount = side_mount(cam)
            x, y, _ = side_origin(cam, 0., 0.)
            points = []
            for i in range(26, 44, 2):
                def distance(u):
                    f, r, _ = level_ray(mount, u, 245., 0., 0.)
                    return x + 15*t[i] + (6.5-y)*f/r
                points.append([i, brentq(distance, 0., 723.), 245.])
            marks[cam] = points
        obs = observe(tr, 0, marks)
        self.assertAlmostEqual(obs["width_m"], 13.)
        self.assertAlmostEqual(obs["t_s"], 0.)
        for pts in marks.values():
            del pts[3:]
        self.assertIsNone(observe(tr, 0, marks))


class LandmarkTests(unittest.TestCase):
    def test_equator_and_invalid_contacts(self):
        mount = dict(image_size_px=[800, 500], focal_px=260, yaw_deg=180, pitch_deg=-45,
                     bank_deg=0, k=0, z_m=.9)
        x, y, ray, distance = rear_base(mount, 400, 250, 0., 0.)
        np.testing.assert_allclose([x, y, abs(ray), distance], [-3.22, 0., np.pi, .9], atol=1.e-8)
        for u, v in [(-1, 10), (800, 30), (400, 0)]:
            with self.assertRaises(ValueError):
                rear_base(mount, u, v, 0., 0.)

    def test_rear_mount_roundtrip_away_from_optical_axis(self):
        mount = dict(image_size_px=[1448, 938], focal_px=459., yaw_deg=181.6, pitch_deg=-34.,
                     bank_deg=-1., k=0., z_m=.895)
        lens = dict(mount=mount, focal_length_px=mount["focal_px"], center_px=[724., 469.])
        for roll, pitch in ((0., 0.), (.043, -.022), (-.034, .012)):
            for u, v in [(1105., 485.), (250., 533.), (662., 347.)]:
                xb, yb, *_ = rear_base(mount, u, v, roll, pitch)
                pixel, _ = _rear_vertical(xb, yb, roll, pitch, lens)
                np.testing.assert_allclose(pixel, [u, v], atol=1.e-7)

    def test_contact_vectors_stay_in_their_exposure(self):
        frames = np.array([1, 1, 2, 1, 1])
        rear = np.array([True, False, True, True, True])
        xb, yb = np.array([-4., 0., 18., -3.5, -3.]), np.array([1., 0., 2., 1.2, .9])
        count, left, right, dx, dy, sigma = _joint_contacts(frames, rear, xb, yb, np.full(5, .12))
        np.testing.assert_array_equal(count, [3, 1, 1, 3, 3])
        np.testing.assert_array_equal(left, [0, 0, 3])
        np.testing.assert_array_equal(right, [3, 4, 4])
        np.testing.assert_allclose(dx, [.5, 1., .5])
        np.testing.assert_allclose(dy, [.2, -.1, -.3])
        self.assertTrue(np.all(sigma > 0.))

    def test_height_review_uses_other_frames_and_withholds_postpass_only(self):
        run = dict(run_id="r")
        base = dict(cone_id="a", cam="back", sample_idx=7, t_s=.25)
        observations = [dict(base, cam="front", t_s=-.1), base, dict(base, cam="right_repeater"),
                        dict(base, cone_id="b"), dict(base, t_s=5., sample_idx=99)]
        clr = dict(tightest_passes=[dict(cone_id="a", hit_risk="high", front_axle_time_s=0.)],
                   side_cam_verified=[observations[2]])
        with patch("raceapp.vision.postpass._check", return_value={"review": True}) as check:
            report = review(None, [run], {"r": {}}, [dict(id="a", x=0., y=0.)], {"r": clr},
                            {"runs": {"r": observations}}, {})
        self.assertEqual(check.call_args.args[-1], {7, 99})
        self.assertEqual(report["runs"]["r"][0]["withheld"], 2)
        self.assertEqual([o["t_s"] for o in observations], [-.1, .25, 5.])
        self.assertEqual(clr["side_cam_verified"], [])

    def test_review_does_not_remove_adjacent_front_cones(self):
        a = dict(relpath="clip", pts_s=.65, bbox_norm=[.2,.4,.22,.45])
        b = dict(a, bbox_norm=[.23,.4,.26,.45])
        clusters = [[dict(evidence=a), dict(evidence=b)]]
        review = ({"one": [dict(run_id="r", obs_points=[dict(sample_idx=0, x_b_m=-4.)], x=1., y=2.)]},
                  {("clip", .65, tuple(a["bbox_norm"])): None})
        qa = {}
        result = combine_review(clusters, review, {"r": [13.]}, {}, qa)
        self.assertEqual(result[0], [dict(evidence=b)])
        self.assertEqual(result[1][0]["station"], 9.)
        self.assertEqual(qa["reviewed_bases"]["replaced_tracks"], 1)
        with self.assertRaises(ValueError):
            combine_review([[dict(evidence=b)]], review, {"r":[13.]}, {}, {})
