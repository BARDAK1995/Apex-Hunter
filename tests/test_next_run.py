"""The next-run brief on a synthetic course, where every time follows from speed and distance.

The course is 100 m long and the base speed is 10 m/s. A stretch of n metres at
v m/s therefore costs n / v - n / 10 seconds more than the base, and a detour of
n metres costs n / v seconds.
"""

import copy
import random
import unittest

from apexhunter.next_run import Trace, brief, located, race_day, with_plan
from raceapp.analytics.ranking import rank_runs


def course(*bounds):
    return [{"id": f"S{i}", "name": f"Section {i}", "start_m": float(a), "end_m": float(b)}
            for i, (a, b) in enumerate(zip(bounds, bounds[1:]), 1)]


QUARTERS = course(0, 25, 50, 75, 100)


def clip(stamp, frame_s, start_s, end_s):
    """A camera file from `start_s` to `end_s` on the run's clock. `frame_s` is its frame time at the start."""
    return {"stamp": stamp, "clip_pts_start": frame_s, "clip_pts_end": frame_s + end_s - start_s,
            "start_run_t": start_s, "end_run_t": end_s}


FILM = clip("A", 7.0, -1.5, 40.0)


def press(zone, start=None, release=None, section="S1", pedal=True, slows=None):
    """What the reconstruction measured of a run in one braking zone of the event, and the stations with the pedal down.

    Without a start the run did not brake there. The car can slow from another station on than the pedal goes down.
    """
    pressed = range(start, release + 1) if pedal and start is not None else ()
    return {"id": zone, "linked_segment_id": section, "braked": start is not None, "mech_brake_used": bool(pressed),
            "brake_start_m": start if slows is None else slows, "brake_release_m": release}, pressed


def drive(rid, sections, *pieces, brakes=(), detours=(), extra_path_m=0.0, clips=(FILM,)):
    """A run document. Each piece (start, end, speed) replaces the base speed on those metres.

    Each detour (start, end, metres) drives that much more path between two stations.
    """
    speed, path = [10.0] * 100, [1.0] * 100
    for start, end, v in pieces:
        speed[start:end] = [v] * (end - start)
    for start, end, metres in detours:
        path[start:end] = [1.0 + metres / (end - start)] * (end - start)
    t = [0.0]
    for metres, v in zip(path, speed):
        t.append(t[-1] + metres / v)
    down = {s for _, pressed in brakes for s in pressed}
    return {
        "id": rid,
        "distance_grid_m": [float(s) for s in range(101)],
        "dist_series": {"t": t, "speed_mps": [*speed, speed[-1]], "is_gap": [False] * 101,
                        "brake": [float(s in down) for s in range(101)]},
        "braking_zones": [zone for zone, _ in brakes],
        "segments": [{**row, "complete": True, "off_course": False, "coverage_pct": 100.0,
                      "split_s": t[int(row["end_m"])] - t[int(row["start_m"])],
                      "path_length_m": sum(path[int(row["start_m"]):int(row["end_m"])]) + extra_path_m}
                     for row in sections],
        "cameras": {"clips": list(clips)},
    }


def result(rid, clock, time_s=10.0, cones=(), **changes):
    return {"id": rid, "label": rid, "recording_key": f"{rid}@1.0", "start_wall_iso": f"2026-12-13T{clock}:00",
            "telemetry_time_s": time_s, "official_time_s": None, "cone_penalties": 0, "dnf": False,
            "excluded": False, "is_partial": False, "suspected_off_course": False,
            "open_cones": list(cones), **changes}


def field(*runs, **options):
    """The brief for a field in which every pass drove the base speed. Only the result rows differ."""
    return brief({"runs": list(runs), "segments": QUARTERS}, lambda rid: drive(rid, QUARTERS), **options)


def duel(last, target, sections=QUARTERS):
    bundle = {"runs": [result("target", "09:00"), result("last", "10:00")], "segments": sections}
    return brief(bundle, {"last": last, "target": target}.__getitem__)


class PassToBeat(unittest.TestCase):
    def test_only_a_settled_clean_lap_becomes_the_target(self):
        got = field(
            result("newest", "12:00", 10.5),
            result("excluded", "13:00", 9.0, excluded=True),
            result("partial", "09:10", 9.1, is_partial=True),
            result("dnf", "09:20", 9.2, dnf=True),
            result("cone", "09:30", 9.3, cone_penalties=1),
            result("off_course", "09:40", 9.4, suspected_off_course=True),
            result("flagged", "09:50", 9.5, cones=["C001"]),
            result("clean", "09:00", 10.0),
            result("slow_flagged", "10:00", 10.2, cones=["C001"]),
            result("slow", "11:00", 10.4),
        )
        self.assertEqual(got["last"]["run_id"], "newest")
        self.assertEqual(got["target"]["run_id"], "clean")
        self.assertEqual((got["last"]["time_s"], got["target"]["time_s"]), (10.5, 10.0))
        self.assertEqual([r["run_id"] for r in got["unsettled"]], ["flagged"])
        self.assertFalse(got["leads"])

    def test_a_flagged_pass_is_named_when_settling_it_would_change_the_target(self):
        last = result("last", "11:00", 10.5)
        only = result("flagged", "09:00", 10.4, cones=["C001"])
        got = field(only, last)
        self.assertIsNone(got["target"])
        self.assertEqual([r["run_id"] for r in got["unsettled"]], ["flagged"])
        # Slower on the recording clock and faster officially. The official time decides.
        clean = result("clean", "09:30", 10.10, official_time_s=10.20)
        posted = result("posted", "10:00", 10.15, official_time_s=10.15, cones=["C001"])
        self.assertEqual([r["run_id"] for r in field(clean, posted, last)["unsettled"]], ["posted"])
        # Settling the flag cannot help a pass that left the course.
        self.assertEqual(field(clean, {**posted, "suspected_off_course": True}, last)["unsettled"], [])

    def test_every_brief_follows_the_ranking_of_the_whole_field(self):
        # The first field has the estimate 50.05 + 0.15 = 50.20 s for its third run.
        # In the second one the median difference is 0.0 s and the mean is 0.3 s, so 49.9 s stays the best time.
        fields = [[(50.0, 50.4), (50.6, 50.5), (50.05, None)],
                  [(50.0, 50.0), (50.4, 50.4), (51.0, 51.9), (49.9, None)]]
        chance = random.Random(8)
        for _ in range(40):
            times = [50 + chance.randrange(10) / 20 for _ in range(5)]
            fields.append([(t, chance.choice((None, round(t + chance.randrange(-5, 6) / 10, 2)))) for t in times])
        for flags in (False, True):
            for times in fields:
                rows = [result(f"run_{i}", f"{9 + i:02}:00", t, official_time_s=official,
                               cones=["C001"] if flags and chance.random() < 0.4 else [],
                               cone_penalties=int(chance.random() < 0.1)) for i, (t, official) in enumerate(times)]
                rows.append(result("slowest", "20:00", 60.0))
                saved = copy.deepcopy(rows)
                best = rank_runs(copy.deepcopy(rows))
                (flagged,) = [bool(r["open_cones"]) for r in rows if r["id"] == best]
                for rid in [r["id"] for r in rows]:
                    with self.subTest(times=times, flags=[r["open_cones"] for r in rows], run=rid):
                        got = field(*rows, run_id=rid)
                        unsettled = [r["run_id"] for r in got["unsettled"]]
                        if rid == best:
                            self.assertTrue(got["leads"] or got["target"] is None)
                        elif flagged:
                            self.assertIn(best, unsettled)
                        else:
                            self.assertEqual((got["target"]["run_id"], got["leads"], unsettled), (best, False, []))
                self.assertEqual(rows, saved)

    def test_an_estimate_does_not_change_with_the_runs_that_are_compared(self):
        a, b = result("a", "09:00", 50.0, official_time_s=50.4), result("b", "10:00", 50.6, official_time_s=50.5)
        c, d = result("c", "11:00", 50.05), result("d", "12:00", 50.55)  # They rank with 50.20 and 50.70 s.
        c_flagged, d_flagged = c | {"open_cones": ["C001"]}, d | {"open_cones": ["C001"]}
        for name, rows, run_id, expected in (
            ("50.45 s without b, behind a", (a, b, c), "b", ("c", False, [])),
            ("50.45 s without b, so it would not lead a", (a, b, c), "c", ("a", True, [])),
            ("50.45 s without b, so nobody would name it", (a, b, c_flagged), "b", ("a", False, ["c"])),
            ("50.45 s without a, so it would pass b", (a, b, d_flagged), "a", ("b", True, [])),
        ):
            with self.subTest(name):
                got = field(*rows, run_id=run_id)
                self.assertEqual((got["target"]["run_id"], got["leads"], [r["run_id"] for r in got["unsettled"]]), expected)

    def test_the_pass_leads_when_it_would_rank_first(self):
        others = result("clean", "09:00", 10.0), result("flagged", "09:30", 9.5, cones=["C001"])
        got = field(*others, result("last", "10:00", 9.8))
        self.assertTrue(got["leads"])
        self.assertEqual(got["target"]["run_id"], "clean")
        for spoiled in ({"cone_penalties": 1}, {"suspected_off_course": True}, {"dnf": True}, {"is_partial": True}):
            with self.subTest(spoiled):
                self.assertFalse(field(*others, result("last", "10:00", 9.8, **spoiled))["leads"])

    def test_a_named_pass_and_an_unknown_one(self):
        runs = result("a", "09:00", 10.0), result("b", "10:00", 9.0)
        got = field(*runs, run_id="a")
        self.assertEqual((got["last"]["run_id"], got["target"]["run_id"]), ("a", "b"))
        with self.assertRaises(ValueError):
            field(*runs, run_id="c")

    def test_the_first_pass_of_the_day_has_nothing_to_beat(self):
        self.assertIsNone(field())
        got = field(result("a", "09:00"))
        self.assertEqual(got["last"]["run_id"], "a")
        self.assertIsNone(got["target"])
        self.assertIsNone(got["fix"])


class Stretch(unittest.TestCase):
    # Against the base, S1 loses 1.5 s and S2 returns 1.25 s of it. S3 gains 0.1 s and S4 loses 0.625 s.
    GIVEN_BACK = (0, 25, 6.25), (25, 50, 20.0), (50, 55, 12.5), (75, 100, 8.0)

    def test_a_loss_that_the_next_section_returns_does_not_count(self):
        got = duel(drive("last", QUARTERS, *self.GIVEN_BACK), drive("target", QUARTERS))["fix"]
        self.assertEqual(got["segment_ids"], ["S4"])
        self.assertEqual((got["start_m"], got["end_m"]), (75.0, 100.0))
        self.assertAlmostEqual(got["time_s"], 0.625)
        self.assertAlmostEqual(got["kept_s"], 0.525)
        self.assertEqual(got["unchecked_sections"], [])

    def test_keep_is_the_mirror(self):
        got = duel(drive("last", QUARTERS), drive("target", QUARTERS, *self.GIVEN_BACK))["keep"]
        self.assertEqual(got["segment_ids"], ["S4"])
        self.assertAlmostEqual(got["time_s"], 0.625)
        self.assertAlmostEqual(got["kept_s"], 0.525)

    def test_at_most_three_sections_join(self):
        # Every section loses. S1 and S2 lose 0.125 s each, S3 and S4 lose 0.625 s each.
        last = drive("last", QUARTERS, (0, 5, 8.0), (25, 30, 8.0), (50, 100, 8.0))
        got = duel(last, drive("target", QUARTERS))
        self.assertEqual(got["fix"]["segment_ids"], ["S2", "S3", "S4"])
        self.assertAlmostEqual(got["fix"]["time_s"], 1.375)
        self.assertIsNone(got["keep"])

    def test_a_section_that_adds_no_loss_does_not_join(self):
        # S2 loses 0.625 s. S1 gains 0.1 s, or equals the target.
        for before in ([(0, 5, 12.5)], []):
            with self.subTest(before=before):
                got = duel(drive("last", QUARTERS, *before, (25, 50, 8.0)), drive("target", QUARTERS))["fix"]
                self.assertEqual(got["segment_ids"], ["S2"])
                self.assertAlmostEqual(got["time_s"], 0.625)
                self.assertAlmostEqual(got["kept_s"], 0.525 if before else 0.625)

    def test_a_loss_under_a_tenth_is_not_reported(self):
        lap = course(0, 100)
        for metres, loss in ((3, None), (5, 0.125)):
            with self.subTest(metres=metres):
                got = duel(drive("last", lap, (0, metres, 8.0)), drive("target", lap), lap)["fix"]
                self.assertEqual(got and got["time_s"], loss)

    def test_a_section_without_evidence_is_left_out_and_named(self):
        def unfit(**changes):
            return lambda doc: doc["segments"][1].update(changes)

        def series(key, station, value):
            return lambda doc: doc["dist_series"][key].__setitem__(station, value)

        # S1 loses 0.625 s and S2 loses 1.5 s. S3 and S4 gain 0.1 s each.
        pieces = (0, 25, 8.0), (25, 50, 6.25), (50, 55, 12.5), (75, 80, 12.5)
        both, first = (["S1", "S2"], 2.125, []), (["S1"], 0.625, ["S2"])
        for name, damage, expected in (
            ("complete evidence", lambda doc: None, both),
            ("interpolated between the ends", series("is_gap", 40, True), both),
            ("interpolated at an end", series("is_gap", 50, True), first),
            ("no time at an end", series("t", 50, None), first),
            ("incomplete", unfit(complete=False), first),
            ("off course", unfit(off_course=True), first),
            ("low coverage", unfit(coverage_pct=89.0), first),
        ):
            for damaged in ("last", "target"):
                with self.subTest(name, damaged=damaged):
                    docs = {"last": drive("last", QUARTERS, *pieces), "target": drive("target", QUARTERS)}
                    damage(docs[damaged])
                    got = duel(**docs)["fix"]
                    self.assertEqual(
                        (got["segment_ids"], round(got["time_s"], 3), got["unchecked_sections"]), expected)

    def test_what_to_change(self):
        # One section from 40 to 80 m. The braking for it may begin before 40 m.
        lap = course(40, 80)
        late = (70, 80, 8.0)  # Loses 0.25 s, so half of the loss is 0.125 s.

        def braked(start):
            return [press("B1", start, 80)]

        for name, expected, last, target in (
            ("entered 1 m/s faster, then 2 m/s slower", "arrive_slower",
             dict(pieces=[(40, 45, 11.0), (45, 80, 8.0)], brakes=braked(42), extra_path_m=20.0), dict(brakes=braked(50))),
            ("entered 0.8 m/s faster, then 0.8 m/s slower", "arrive_slower",
             dict(pieces=[(40, 45, 10.8), (45, 80, 9.2)]), {}),
            ("entered only 0.6 m/s faster", "shorter_line",
             dict(pieces=[(40, 45, 10.6), (45, 80, 8.0)], brakes=braked(42), extra_path_m=20.0), dict(brakes=braked(50))),
            ("only 0.6 m/s slower where the time went", "carry_speed",
             dict(pieces=[(40, 45, 11.0), (45, 80, 9.4)]), {}),
            ("1.5 m more path costs 0.15 s", "shorter_line",
             dict(pieces=[late], brakes=braked(55), extra_path_m=1.5), dict(brakes=braked(60))),
            ("the path is priced where the time went, not at the entry", "shorter_line",
             dict(pieces=[(40, 70, 20.0), late], extra_path_m=1.5), dict(pieces=[(40, 70, 20.0)])),
            ("1 m more path costs 0.10 s, and braking began 5 m early", "brake_later",
             dict(pieces=[late], brakes=braked(55), extra_path_m=1.0), dict(brakes=braked(60))),
            ("braking began 4 m early", "carry_speed",
             dict(pieces=[late], brakes=braked(56)), dict(brakes=braked(60))),
            ("no slower where the time went, although the whole paths are equal and braking began 10 m early", "shorter_line",
             dict(detours=[(60, 65, 1.5)], extra_path_m=-1.5, brakes=braked(50)), dict(brakes=braked(60))),
        ):
            with self.subTest(name):
                docs = [drive(rid, lap, *how.pop("pieces", ()), **how)
                        for rid, how in (("last", dict(last)), ("target", dict(target)))]
                self.assertEqual(duel(*docs, lap)["fix"]["change"], expected)

    def test_one_gap_station_in_each_run_of_a_short_stretch(self):
        # S2 has 16 m, as short as the shortest section of the three events. It loses 0.4 s.
        lap = course(0, 40, 56, 100)
        for in_last in range(41, 56):
            for in_target in range(41, 56):
                with self.subTest(last=in_last, target=in_target):
                    last, target = drive("last", lap, (40, 56, 8.0)), drive("target", lap)
                    last["dist_series"]["is_gap"][in_last] = target["dist_series"]["is_gap"][in_target] = True
                    fix = duel(last, target, lap)["fix"]
                    self.assertEqual((fix["segment_ids"], round(fix["time_s"], 3), fix["change"]), (["S2"], 0.4, "carry_speed"))
                    self.assertTrue(40 <= fix["widest"]["s_m"] <= 56, fix["widest"])

    def test_a_longer_line_counts_at_equal_speed(self):
        # 1.5 m of detour at 10 m/s cost 0.15 s. The clocks part by 0.05 s on one metre and by 0.10 s on five.
        lap = course(0, 100)
        last = drive("last", lap, detours=[(30, 31, 0.5), (60, 65, 1.0)])
        fix = duel(last, drive("target", lap), lap)["fix"]
        self.assertAlmostEqual(fix["time_s"], 0.15)
        self.assertTrue(60 <= fix["widest"]["s_m"] <= 65, fix["widest"])
        self.assertEqual((fix["widest"]["last_mps"], fix["widest"]["target_mps"]), (10.0, 10.0))
        self.assertEqual(fix["change"], "shorter_line")
        # A lower speed costs 0.056 s on five other metres. The detour still costs more.
        fix = duel(drive("last", lap, (20, 25, 9.0), detours=[(60, 65, 1.0)]), drive("target", lap), lap)["fix"]
        self.assertTrue(60 <= fix["widest"]["s_m"] <= 65, fix["widest"])

    def test_the_entry_is_that_of_the_section_where_the_time_went(self):
        lap = course(0, 50, 100)
        for name, pieces, entry, change in (
            ("too fast into the first section, lost in the second",
             [(0, 5, 11.0), (20, 30, 9.0), (70, 80, 8.0)], (50.0, 10.0, 10.0), "carry_speed"),
            ("too fast into the second section, lost there",
             [(20, 30, 9.0), (50, 55, 11.0), (70, 80, 8.0)], (50.0, 11.0, 10.0), "arrive_slower"),
            ("too fast into the first section, lost there",
             [(0, 5, 11.0), (20, 30, 8.0), (70, 80, 9.0)], (0.0, 11.0, 10.0), "arrive_slower"),
        ):
            with self.subTest(name):
                fix = duel(drive("last", lap, *pieces), drive("target", lap), lap)["fix"]
                self.assertEqual(fix["segment_ids"], ["S1", "S2"])
                self.assertEqual(tuple(fix["entry"][key] for key in ("s_m", "last_mps", "target_mps")), entry)
                self.assertEqual(fix["change"], change)

    def test_only_one_braking_at_the_lost_place_is_compared(self):
        # The slower run loses 0.5 s between 80 and 85 m and nothing elsewhere.
        lap = course(0, 100)
        for name, slow, fast, expected, change in (
            ("both braked there", [press("B1", 70, 86)], [press("B1", 76, 88)], (70, 76), "brake_later"),
            ("the slower run braked last", [press("B1", 76, 88)], [press("B1", 70, 86)], (76, 70), "carry_speed"),
            ("only the slower run still braked there", [press("B1", 60, 86)], [press("B1", 70, 75)], (60, 70), "brake_later"),
            ("only the faster run braked there", [press("B1", 60, 75)], [press("B1", 70, 86)], (60, 70), "brake_later"),
            ("the faster run braked only after it", [press("B1", 76, 90)], [press("B1", 87, 92)], (76, 87), "brake_later"),
            ("both released before it", [press("B1", 60, 76)], [press("B1", 70, 78)], None, "carry_speed"),
            ("both began after it", [press("B1", 87, 95)], [press("B1", 93, 97)], None, "carry_speed"),
            ("two presses in one zone, one before and one after it", [press("B1", 60, 76)], [press("B1", 87, 92)], None, "carry_speed"),
            ("two presses in one zone, one of them there", [press("B1", 60, 70)], [press("B1", 78, 88)], None, "carry_speed"),
            ("two zones", [press("B1", 70, 86), press("B2")], [press("B1"), press("B2", 76, 88)], None, "carry_speed"),
            ("a zone that the faster run did not cover", [press("B1", 70, 86)], [], None, "carry_speed"),
            ("a zone that the slower run did not cover", [], [press("B1", 76, 88)], None, "carry_speed"),
            ("the slower run only lifted", [press("B1", 70, 86, pedal=False)], [press("B1", 76, 88)], None, "carry_speed"),
            ("the faster run only lifted", [press("B1", 70, 86)], [press("B1", 76, 88, pedal=False)], None, "carry_speed"),
            ("early for the zone before, on time for this one", [press("B1", 40, 60), press("B2", 78, 88)],
             [press("B1", 52, 60), press("B2", 79, 88)], (78, 79), "carry_speed"),
            ("early in the first of two zones that fit", [press("B1", 60, 78), press("B2", 80, 90)],
             [press("B1", 70, 82), press("B2", 84, 92)], (80, 84), "carry_speed"),
            ("the slower run only lifted earlier", [press("B1", 76, 88, slows=66)], [press("B1", 76, 88)], (76, 76), "carry_speed"),
            ("the slower run slowed only after it braked", [press("B1", 70, 86, slows=74)], [press("B1", 76, 88)], (70, 76), "brake_later"),
            ("both only lifted before it", [press("B1", 87, 95, slows=76)], [press("B1", 93, 97, slows=78)], None, "carry_speed"),
            ("not in the same row", [press("B2", 70, 86)], [press("B1", 40, 60), press("B2", 76, 88)], (70, 76), "brake_later"),
        ):
            with self.subTest(name):
                loses = (80, 85, 5.0)
                fix = duel(drive("last", lap, loses, brakes=slow), drive("target", lap, brakes=fast), lap)["fix"]
                own, other = expected or (None, None)
                self.assertEqual(fix["braking"], expected and {"last": own, "target": other, "segment_id": "S1"})
                self.assertEqual(fix["change"], change)
                keep = duel(drive("last", lap, brakes=fast), drive("target", lap, loses, brakes=slow), lap)["keep"]
                self.assertEqual(keep["braking"], expected and {"last": other, "target": own, "segment_id": "S1"})

    def test_the_braking_can_belong_to_the_section_after_the_stretch(self):
        last = drive("last", QUARTERS, (40, 45, 5.0), brakes=[press("B1", 38, 60, "S3")])
        fix = duel(last, drive("target", QUARTERS, brakes=[press("B1", 44, 60, "S3")]))["fix"]
        self.assertEqual((fix["segment_ids"], fix["change"]), (["S2"], "brake_later"))
        self.assertEqual(fix["braking"], {"last": 38, "target": 44, "segment_id": "S3"})


class FlaggedCones(unittest.TestCase):
    """The run gains 0.625 s in S2 and 0.5 s in S4. It passes C001 in both sections."""

    FILM = "raw/A-back.mp4"
    CONES = {"C001": [30.0, 80.0], "C002": [60.0], "C003": [100.03], "C004": [50.0], "C005": [0.0]}
    FLAG = "C001", 33  # The rear camera sees a cone some metres after the car passed it.

    def brief(self, *flags, last=(), target=((25, 50, 8.0), (80, 100, 8.0)), **row):
        """Each flag names a cone and the place of the car when the camera saw it."""
        docs = {"last": drive("last", QUARTERS, *last, clips=[clip("A", 7.0, -1.5, 14.0) | {"files": {"back": self.FILM}}]),
                "target": drive("target", QUARTERS, *target)}

        def seen(cone, place_m, review=True):
            return {"cone_id": cone, "camera": "back", "relpath": self.FILM, "review": review,
                    "pts_s": 8.5 + docs["last"]["dist_series"]["t"][place_m]}

        flagged = [cone for cone, _ in flags]
        rows = [result("target", "09:00"), result("last", "10:00", review={"review_cones": flagged}, **{"cones": flagged} | row)]
        # C002 stood after this run. The flag of the other run says nothing about this one.
        sightings = {"last": [seen("C002", 63, review=False), *(seen(*flag) for flag in flags)], "target": [seen("C002", 63)]}
        return brief({"runs": rows, "segments": QUARTERS, "calibration": {"qa": {"rear_review": {"runs": sightings}}},
                      "cones": [{"id": name, "approaches": [{"s_m": s} for s in at]} for name, at in self.CONES.items()]},
                     docs.__getitem__)

    def test_a_gain_beside_a_cone_that_may_be_hit_is_not_kept(self):
        for name, row, flagged, kept in (
            ("an open flag", {}, ["S2"], ["S4"]),
            ("one cone counted", dict(cones=[], cone_penalties=1), ["S2"], ["S4"]),
            ("no cone counted", dict(cones=[]), [], ["S2", "S3", "S4"]),
        ):
            with self.subTest(name):
                got = self.brief(self.FLAG, **row)
                self.assertEqual((got["flagged_sections"], got["keep"]["segment_ids"]), (flagged, kept))

    def test_the_time_of_the_sighting_tells_which_pass_it_was(self):
        got = self.brief(("C001", 83))
        self.assertEqual((got["flagged_sections"], got["keep"]["segment_ids"]), (["S4"], ["S2"]))
        got = self.brief(self.FLAG, ("C001", 83))
        self.assertEqual((got["flagged_sections"], got["keep"]), (["S2", "S4"], None))

    def test_a_cone_at_the_finish_belongs_to_the_last_section(self):
        # The reconstruction rounds the end of a section to 0.1 m and the place of a cone to 0.01 m.
        # At BacktoSchool the course ends at 802.0 m, and 28 finish cones stand at 802.03 m.
        got = self.brief(("C003", 100))
        self.assertEqual((got["flagged_sections"], got["keep"]["segment_ids"]), (["S4"], ["S2"]))

    def test_a_cone_on_a_border_belongs_to_the_section_that_starts_there(self):
        self.assertEqual(self.brief(("C004", 53))["flagged_sections"], ["S3"])
        self.assertEqual(self.brief(("C005", 3))["flagged_sections"], ["S1"])

    def test_a_loss_beside_a_flagged_cone_is_still_fixed(self):
        got = self.brief(self.FLAG, last=[(25, 50, 8.0)], target=())
        self.assertEqual((got["flagged_sections"], got["fix"]["segment_ids"]), (["S2"], ["S2"]))


class PlanOutcome(unittest.TestCase):
    def setUp(self):
        # S2 takes 3.125 s, then 4.0 s, then 2.5 s.
        self.docs = {"run_01": drive("run_01", QUARTERS, (25, 50, 8.0)),
                     "run_02": drive("run_02", QUARTERS, (25, 50, 6.25)),
                     "run_03": drive("run_03", QUARTERS)}
        self.bundle = {"runs": [result("run_01", "09:00", 10.625), result("run_02", "10:00", 11.5),
                                result("run_03", "11:00", 10.0)], "segments": QUARTERS}
        self.plans = [{"after_run_id": rid, "target_run_id": "run_01", "start_m": 25.0, "end_m": 50.0,
                       "segment_ids": ["S2"], "text": f"after {rid}"}
                      for rid in ("run_02", "run_03", "run_01")]

    def brief(self, **options):
        return brief(self.bundle, self.docs.__getitem__, plans=self.plans, **options)

    def test_the_run_is_compared_with_the_one_that_the_latest_plan_followed(self):
        newest = self.brief()
        self.assertEqual(newest["plan"]["text"], "after run_03")
        outcome = newest["outcome"]
        self.assertEqual((outcome["text"], outcome["after_run_id"], outcome["segment_ids"]),
                         ("after run_02", "run_02", ["S2"]))
        self.assertAlmostEqual(outcome["change_s"], -1.5)
        self.assertEqual(outcome["target_label"], "run_01")
        self.assertAlmostEqual(outcome["to_target_s"], -0.625)
        middle = self.brief(run_id="run_02")
        self.assertEqual(middle["outcome"]["text"], "after run_01")
        self.assertAlmostEqual(middle["outcome"]["change_s"], 0.875)
        self.assertIsNone(self.brief(run_id="run_01")["outcome"])

    def test_without_a_plan_the_fix_of_the_run_before_is_checked(self):
        self.plans = []
        outcome = self.brief()["outcome"]
        # Only Run 1 was there to beat after Run 2, although Run 3 is faster now.
        self.assertEqual((outcome["text"], outcome["after_run_id"], outcome["segment_ids"], outcome["target_label"]),
                         (None, "run_02", ["S2"], "run_01"))
        self.assertAlmostEqual(outcome["change_s"], -1.5)
        self.assertAlmostEqual(outcome["to_target_s"], -0.625)
        for rid in ("run_01", "run_02"):  # Nothing was there to compare with before Run 2.
            self.assertIsNone(self.brief(run_id=rid)["outcome"])

    def test_the_brief_names_the_segments_with_a_short_path(self):
        self.docs["run_03"]["segments"][2]["off_course"] = True
        self.assertEqual(self.brief()["short_sections"], ["S3"])
        self.assertEqual(self.brief(run_id="run_02")["short_sections"], [])

    def test_an_older_plan_is_not_checked_again(self):
        self.plans = [p for p in self.plans if p["after_run_id"] == "run_01"]
        self.assertEqual(self.brief(run_id="run_02")["outcome"]["text"], self.plans[0]["text"])
        self.assertEqual((self.brief()["outcome"]["text"], self.brief()["outcome"]["after_run_id"]), (None, "run_02"))

    def test_the_time_is_that_of_the_saved_place(self):
        # The course is divided anew, so S2 also holds metres that the plan does not name.
        self.plans[0].update(start_m=30.0, end_m=45.0)
        outcome = self.brief()["outcome"]
        self.assertAlmostEqual(outcome["change_s"], 1.5 - 2.4)
        self.assertAlmostEqual(outcome["to_target_s"], 1.5 - 1.875)

    def test_no_change_is_claimed_without_evidence(self):
        def interpolated():
            self.docs["run_03"]["dist_series"]["is_gap"][30] = True
            self.plans[0]["start_m"] = 30.0

        def incomplete(rid):
            self.docs[rid]["segments"][1]["complete"] = False

        def gone():
            self.plans[0]["segment_ids"] = []

        for name, damage in (("the run before", lambda: incomplete("run_02")), ("this run", lambda: incomplete("run_03")),
                             ("this run at an end of the place", interpolated),
                             ("the course has no such place now", gone)):
            with self.subTest(name):
                self.setUp()
                damage()
                outcome = self.brief()["outcome"]
                self.assertEqual(outcome["text"], "after run_02")
                self.assertIsNone(outcome["change_s"])


class RaceDay(unittest.TestCase):
    def setUp(self):
        self.docs = {"run_01": drive("run_01", QUARTERS), "run_02": drive("run_02", QUARTERS, (50, 75, 8.0), (0, 25, 12.5)),
                     "run_03": drive("run_03", QUARTERS)}
        films = {"video_clips": [{**FILM, "relpath": "raw/A-front.mp4", "files": {}}]}
        self.bundle = {
            "runs": [result("run_02", "10:00", 10.125, **films), result("run_01", "09:00", 10.0, **films),
                     result("run_03", "11:00", 9.0, excluded=True, **films)],
            "segments": QUARTERS, "best_clean_run_id": "run_01",
            "course": {"s_m": [float(s) for s in range(101)], "centerline_xy": [[s + 0.123, 0.0] for s in range(101)]}}

    def test_every_run_has_the_brief_of_its_own_tab(self):
        plans = [{"after_run_id": "run_01", "target_run_id": None, "start_m": 50.0, "end_m": 75.0, "segment_ids": ["S3"], "text": "Look up"}]
        day = race_day(self.bundle, self.docs.__getitem__, plans)
        self.assertEqual([r["id"] for r in day["runs"]], ["run_01", "run_02"])  # In the order of the day, without the excluded run.
        self.assertEqual(set(day["briefs"]), {"run_01", "run_02"})
        for rid, found in day["briefs"].items():
            found["fix"].pop("speeds")
            self.assertEqual(found, brief(self.bundle, self.docs.__getitem__, run_id=rid, plans=plans))

    def test_a_cone_flag_leaves_without_its_file_name(self):
        cue = {"cone_id": "C1", "camera": "back", "relpath": "raw/My folder/A-back.mp4", "pts_s": 5.0, "review": True}
        self.bundle["runs"][0]["open_cones"] = ["C1"]
        self.bundle["calibration"] = {"qa": {"rear_review": {"runs": {"run_02": [cue]}}}}
        day = race_day(self.bundle, self.docs.__getitem__, [])
        self.assertEqual(day["briefs"]["run_02"]["last"]["open_cones"], [{"cone_id": "C1", "s_m": None}])
        self.assertEqual([r["open_cones"] for r in day["briefs"]["run_01"]["unsettled"]], [[{"cone_id": "C1", "s_m": None}]])
        self.assertNotIn("My folder", str(day))

    def test_the_speeds_begin_before_the_stretch_and_show_no_gap_as_a_speed(self):
        self.docs["run_01"]["dist_series"]["is_gap"][40] = True
        newest = race_day(self.bundle, self.docs.__getitem__, [])["briefs"]["run_02"]
        speeds = newest["fix"]["speeds"]
        self.assertEqual((newest["fix"]["segment_ids"], speeds["s_m"][0], speeds["s_m"][-1]), (["S3"], 30.0, 75.0))
        self.assertEqual((speeds["last_mps"][19:22], speeds["target_mps"][19:22]), ([10.0, 8.0, 8.0], [10.0, 10.0, 10.0]))
        self.assertEqual([s for s, v in zip(speeds["s_m"], speeds["target_mps"]) if v is None], [40.0])
        first = race_day(self.bundle, self.docs.__getitem__, [])["briefs"]["run_01"]["fix"]
        self.assertEqual((first["segment_ids"], first["speeds"]["s_m"][0]), (["S1"], 0.0))  # There is no course before the start.


class SavedPlans(unittest.TestCase):
    """Every run drives 10 m/s, so a start gate that moves by 10 m starts the clock 1 s later."""

    # Two recordings on the clock of the first start gate. The second one goes on in another file after 0.3 s.
    ONE = [clip("A", 7.0, -1.5, 11.5)]
    TWO = [clip("B", 40.0, -1.5, 4.0), clip("C", 0.0, 4.3, 11.5)]
    ADDED = [clip("0", 0.0, -1.5, 11.5)]
    KEY_ONE, KEY_TWO = "A@13.5", "C@3.6"  # A frame in the middle of the longest file.
    BEFORE = {"run_01": ONE, "run_02": TWO}
    RENUMBERED = {"run_01": ADDED, "run_02": ONE, "run_03": TWO}

    @staticmethod
    def analysis(runs, sections, gate_m=0.0):
        """What a plan needs of an analysis whose start gate stands `gate_m` further on."""
        docs = {rid: drive(rid, sections, clips=[
            clip(c["stamp"], c["clip_pts_start"], c["start_run_t"] - gate_m / 10, c["end_run_t"] - gate_m / 10)
            for c in files]) for rid, files in runs.items()}
        recorded = [{"run_id": rid, "clips": doc["cameras"]["clips"]} for rid, doc in docs.items()]
        return {"runs": [{"id": rid} for rid in docs], "segments": sections}, recorded, docs.__getitem__

    def save(self, plans, analysis, after, text, place=(25, 50), target=None):
        """Save a plan from `place`, two stations of the run in the analysis that the page shows."""
        bundle, recorded, load = analysis
        run = "run_01" if after == self.KEY_ONE else sorted(r["run_id"] for r in recorded)[-1]
        start, end = (Trace(load(run)).moment(s) for s in place)
        payload = {"after": after, "target": target, "from": start, "to": end, "text": text}
        return with_plan(plans, *analysis, payload, "2026-12-13T10:00:00+00:00")

    def test_a_place_is_named_by_its_frames(self):
        # The run is 2.5 s after the gate at 25 m, and 7.5 s after it at 75 m, in the second file.
        trace = Trace(self.analysis(self.BEFORE, QUARTERS)[2]("run_02"))
        for place, stamp, seconds in ((25, "B", 44.0), (75, "C", 3.2)):
            named, _, frame_s = trace.moment(place).partition("@")
            self.assertEqual(named, stamp)
            self.assertAlmostEqual(float(frame_s), seconds, places=3)

    def test_a_stretch_of_the_brief_can_be_planned(self):
        docs = {"last": drive("last", QUARTERS, (30, 70, 8.0), clips=self.TWO), "target": drive("target", QUARTERS, clips=self.ONE)}
        bundle = {"runs": [result("target", "09:00"), result("last", "10:00")], "segments": QUARTERS}
        recorded = [{"run_id": rid, "clips": doc["cameras"]["clips"]} for rid, doc in docs.items()]
        fix = brief(bundle, docs.__getitem__)["fix"]
        payload = {"after": self.KEY_TWO, "target": self.KEY_ONE, "from": fix["from"], "to": fix["to"], "text": " Brake later "}
        plans = with_plan([], bundle, recorded, docs.__getitem__, payload, "2026-12-13T10:00:00+00:00")
        self.assertEqual(plans, [{**payload, "text": "Brake later", "saved_at": "2026-12-13T10:00:00+00:00"}])
        (plan,) = located(plans, bundle, recorded, docs.__getitem__)
        self.assertEqual([plan[key] for key in ("start_m", "end_m", "segment_ids")],
                         [fix[key] for key in ("start_m", "end_m", "segment_ids")])

    def test_a_plan_keeps_its_place(self):
        renamed = [{**row, "id": f"T{i}"} for i, row in enumerate(QUARTERS, 1)]
        for name, planned, runs, sections, gate_m, expected in (
            ("the same analysis", (50, 75), self.BEFORE, QUARTERS, 0, ["S3"]),
            ("two sections across the two files", (25, 75), self.BEFORE, QUARTERS, 0, ["S2", "S3"]),
            ("new section IDs", (50, 75), self.BEFORE, renamed, 0, ["T3"]),
            ("the gate moved 4 m on", (50, 75), self.BEFORE, course(0, 21, 46, 71, 96), 4, ["S3"]),
            ("the gate moved 4 m back", (25, 50), self.BEFORE, course(0, 4, 29, 54, 79), -4, ["S3"]),
            ("the place became two sections", (50, 75), self.BEFORE, course(0, 21, 46, 58, 71, 96), 4, ["S3", "S4"]),
            ("the place lies in a much longer section", (50, 75), self.BEFORE, course(0, 10, 90, 100), 0, ["S2"]),
            ("the place is half in one section and half in the next", (25, 75), self.BEFORE, course(0, 50, 100), 0, ["S1", "S2"]),
            ("the runs renumbered as well", (50, 75), self.RENUMBERED, course(0, 21, 33, 46, 71, 96), 4, ["S4"]),
            ("the gate moved past the place", (0, 25), self.BEFORE, course(0, 30, 70), 30, []),
        ):
            with self.subTest(name):
                plans = self.save([], self.analysis(self.BEFORE, QUARTERS), self.KEY_TWO, "Look up", planned, self.KEY_ONE)
                (plan,) = located(plans, *self.analysis(runs, sections, gate_m))
                self.assertEqual(plan["segment_ids"], expected)
                two, one = ("run_03", "run_02") if runs is self.RENUMBERED else ("run_02", "run_01")
                self.assertEqual((plan["after_run_id"], plan["target_run_id"], plan["text"]), (two, one, "Look up"))

    def test_a_place_between_two_files_is_kept(self):
        # No file shows the car at 41 m, 4.1 s after the gate.
        plans = self.save([], self.analysis(self.BEFORE, course(0, 41, 100)), self.KEY_TWO, "Look up", (41, 100))
        (plan,) = located(plans, *self.analysis(self.BEFORE, course(0, 37, 96), 4))
        self.assertEqual(plan["segment_ids"], ["S2"])

    def test_a_plan_without_its_recording_is_not_shown_and_not_lost(self):
        plans = self.save([], self.analysis(self.BEFORE, QUARTERS), self.KEY_TWO, "Look up")
        without = self.analysis({"run_01": self.ONE}, QUARTERS)
        self.assertEqual(located(plans, *without), [])
        plans = self.save(plans, without, self.KEY_ONE, "other run")
        self.assertEqual([p["text"] for p in plans], ["Look up", "other run"])

    def test_each_run_keeps_one_plan(self):
        before, after = self.analysis(self.BEFORE, QUARTERS), self.analysis(self.RENUMBERED, QUARTERS, 1)
        plans = self.save([], before, self.KEY_ONE, "other run")
        plans = self.save(plans, before, self.KEY_TWO, "first")
        # The gate moved by 1 m, so the middle of the longest file is 0.05 s later.
        plans = self.save(plans, after, "C@3.65", "second")
        self.assertEqual([p["text"] for p in plans], ["other run", "second"])
        plans = self.save(plans, after, "C@3.65", "  ")
        self.assertEqual([p["text"] for p in plans], ["other run"])

    def test_an_unknown_recording_or_place_is_refused(self):
        event = self.analysis(self.BEFORE, QUARTERS)
        good = {"after": self.KEY_TWO, "from": "B@44.0", "to": "C@0.7", "text": "Look up"}
        self.assertEqual(len(with_plan([], *event, good, "now")), 1)
        for name, change in (
            ("no such recording", {"after": "Z@3.6"}), ("a moment after the run", {"after": "C@30.0"}), ("no run", {"after": None}),
            ("no place", {"from": None, "to": None}), ("no length", {"to": "B@44.0"}), ("backwards", {"from": "C@0.7", "to": "B@44.0"}),
            ("another recording", {"from": "Z@1.0", "to": "Z@2.0"}), ("no number", {"from": "B@soon"}),
        ):
            with self.subTest(name), self.assertRaises(ValueError):
                with_plan([], *event, good | change, "now")


if __name__ == "__main__":
    unittest.main()
