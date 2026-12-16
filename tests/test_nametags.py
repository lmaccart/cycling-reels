"""Name tags that follow riders. What matters most: a name never moves to another rider. The detections are made up here
(what vision.swift `people` would report), so the following is tested without macOS, footage or Vision."""

from __future__ import annotations

import json
import math
import os
import unittest
from pathlib import Path
from unittest import mock

from helpers import TempProject
from reels import look, nametags as nt, overlay, render
from reels.editor import timing
from reels.editor.document import editing_snapshot
from reels.editor.schema import inspector_schema
from reels.util import ReelsError

W, H = nt.W, nt.H
BLUE = [1.0] + [0.0] * 15
RED = [0.0] * 6 + [1.0] + [0.0] * 9


def person(x: float, y: float, w: float = 200, h: float = 500, colours=BLUE, head: bool = True) -> dict:
    """Someone whose box's top centre is at (x, y) px; `head` = Vision also found their face."""
    return {"box": [(x - w / 2) / W, y / H, w / W, h / H], "conf": 0.9, "colours": list(colours), "_head": (x, y + 0.14 * h) if head else None}


def scene(n: int, *riders, shift=None) -> dict[int, dict]:
    """{frame: row}; a rider = f(frame) -> person() or None (not found there)."""
    rows = {}
    for i in range(n):
        people = [p for p in (r(i) for r in riders) if p]
        heads = [{"x": p["_head"][0] / W, "y": p["_head"][1] / H, "neck": [p["_head"][0] / W, p["_head"][1] / H + 0.02]} for p in people if p["_head"]]
        sx, sy = shift(i) if shift else (0, 0)
        rows[i] = {"i": i, "shift": [sx / W, sy / H], "people": [{k: v for k, v in p.items() if k != "_head"} for p in people], "heads": heads}
    return rows


def track(rows: dict[int, dict], start: int, x: float, step: int = 1):
    rows = [rows[i] for i in sorted(rows)]
    frames = nt.sightings(rows)
    rider = min(frames[start], key=lambda s: abs(s["x"] - x))
    return nt.follow(frames, nt.shifts(rows), start, rider, step)


class FollowTests(unittest.TestCase):
    def test_stays_on_a_moving_rider_both_ways(self):
        rows = scene(60, lambda i: person(200 + 8 * i, 600), lambda i: person(900, 600))
        ahead, why = track(rows, 20, 360)
        self.assertEqual((max(ahead), why), (59, ""))
        back, why = track(rows, 20, 360, -1)
        self.assertEqual((min(back), why), (0, ""))
        self.assertTrue(all(abs(s["x"] - (200 + 8 * i)) < 1 for i, s in {**ahead, **back}.items()))

    def test_teammates_crossing_end_the_track_instead_of_swapping(self):
        """Same kit, same size, meeting in the middle: from either side, at any speed, the track may only hold its own rider."""
        for speed in (4, 9, 15):
            for start, x0, v in ((0, 200, speed), (0, 200 + speed * 60, -speed)):
                with self.subTest(speed=speed, v=v):
                    a, b = (lambda i: person(200 + speed * i, 600)), (lambda i: person(200 + speed * 60 - speed * i, 600))
                    got, why = track(scene(61, a, b), start, x0)
                    self.assertTrue(why)
                    self.assertTrue(all(abs(s["x"] - (x0 + v * i)) < 1 for i, s in got.items()))
                    self.assertLess(max(got), 30)

    def test_a_hidden_rider_is_not_picked_up_as_the_one_in_front(self):
        """Vision only reports the rider in front while they overlap: the one behind ends there."""
        def behind(i):
            return None if 24 <= i <= 40 else person(500, 600)

        got, why = track(scene(70, behind, lambda i: person(1000 - 16 * i, 600)), 0, 500)
        self.assertLess(max(got), 30)
        self.assertTrue(why)
        self.assertTrue(all(abs(s["x"] - 500) < 1 for s in got.values()))

    def test_a_different_jersey_in_the_same_place_is_someone_else(self):
        got, why = track(scene(40, lambda i: person(500, 600, colours=BLUE if i < 20 else RED)), 0, 500)
        self.assertEqual(max(got), 19)
        self.assertTrue(why)

    def test_a_short_gap_is_bridged_and_a_long_one_is_not(self):
        got, why = track(scene(40, lambda i: None if i in (10, 11, 12) else person(500 + i, 600)), 0, 500)
        self.assertEqual((max(got), why), (39, ""))
        got, why = track(scene(60, lambda i: None if 10 <= i < 25 else person(500 + i, 600)), 0, 500)
        self.assertEqual((max(got), why), (9, nt.LOST))

    def test_leaving_the_frame_is_said_so(self):
        got, why = track(scene(60, lambda i: person(700 + 20 * i, 600) if 700 + 20 * i < 1060 else None), 0, 700)
        self.assertEqual((max(got), why), (17, nt.GONE))

    def test_a_camera_jolt_does_not_lose_or_swap_riders(self):
        """Everything jumps 180 px in one frame, which puts the neighbour where our rider was."""
        def jolt(i):
            return 0 if i < 20 else 180

        rows = scene(40, lambda i: person(300 + jolt(i), 600), lambda i: person(480 + 3 + jolt(i), 600, w=150),
                     shift=lambda i: (180 if i == 20 else 0, 0))  # fmt: skip
        got, why = track(rows, 0, 300)
        self.assertEqual(max(got), 39, why)
        self.assertTrue(all(abs(s["x"] - 300 - jolt(i)) < 1 for i, s in got.items()))

    def test_picking_between_two_overlapping_riders_is_refused(self):
        frames = nt.sightings(list(scene(1, lambda i: person(500, 600), lambda i: person(560, 600)).values()))
        self.assertEqual(nt.pick(frames[0], 530, 750), (None, "two riders overlap at that spot"))
        self.assertEqual(nt.pick(frames[0], 100, 100)[1], "nobody found at that spot")
        self.assertEqual(round(nt.pick(nt.sightings(list(scene(1, lambda i: person(500, 600)).values()))[0], 500, 750)[0]["x"]), 500)


class SteadyTests(unittest.TestCase):
    def test_detection_jitter_is_smoothed_without_lagging_behind(self):
        rows = scene(60, lambda i: person(200 + 10 * i + 9 * math.sin(i * 2.4), 600 + 9 * math.cos(i * 2.9)))
        ahead, _ = track(rows, 0, 200)
        path = nt.steady(ahead, nt.shifts([rows[i] for i in range(60)]), 0, 60)
        self.assertLess(max(abs(p[0] - (200 + 10 * i)) for i, p in enumerate(path[8:52], 8)), 4)
        steps = [b[0] - a[0] for a, b in zip(path[8:52], path[9:52])]
        self.assertLess(max(steps) - min(steps), 4)  # 9 px of jitter each way went in

    def test_a_jolt_of_the_picture_moves_the_tag_in_the_same_frame(self):
        rows = scene(40, lambda i: person(300 + (0 if i < 20 else 120), 600), shift=lambda i: (120 if i == 20 else 0, 0))
        ahead, _ = track(rows, 0, 300)
        path = nt.steady(ahead, nt.shifts([rows[i] for i in range(40)]), 0, 40)
        self.assertAlmostEqual(path[19][0], 300, delta=1)
        self.assertAlmostEqual(path[20][0], 420, delta=1)

    def test_a_jolt_the_registration_missed_still_follows_the_rider(self):
        rows = scene(40, lambda i: person(300 + (0 if i < 20 else 80), 600))
        ahead, _ = track(rows, 0, 300)
        path = nt.steady(ahead, nt.shifts([rows[i] for i in range(40)]), 0, 40)
        self.assertAlmostEqual(path[19][0], 300, delta=2)
        self.assertAlmostEqual(path[20][0], 380, delta=2)


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.temp = TempProject(self)
        self.temp.asset("ride", duration=20)
        self.temp.asset("other", duration=20)
        self.rows = scene(300, lambda i: person(500 + i, 700))

    def build(self, tags, *, seg=None, rows=None, **plan):
        found = lambda project, sg, windows, fps: [{i: r for i, r in (rows or self.rows).items() if lo <= i < hi} for lo, hi in windows]  # noqa: E731
        path = self.temp.plan("tags", [{"asset": "ride", "in": 0, "out": 6, **({"nameTags": tags} if tags is not None else {}), **(seg or {})}], music=False, **plan)
        with mock.patch.object(nt, "detections", side_effect=found):
            return render.build(self.temp.project, render.load_plan(self.temp.project, path))

    def tag(self, **over):
        return {"name": "Owen", "at": 1, "for": 1.5, "x": 0.49, "y": 0.45, **over}

    def test_the_tag_sits_above_the_head_and_moves_with_the_rider(self):
        built = self.build([self.tag()])
        (t,) = built["props"]["nameTags"]
        self.assertEqual((t["name"], t["startFrame"], t["endFrame"], len(t["path"])), ("owen", 30, 75, 45))
        for k, (x, y) in enumerate(t["path"]):
            self.assertAlmostEqual(x, 530 + k, delta=2)
            self.assertTrue(700 - 60 < y <= 700)
        self.assertIn("on the rider 1.50s of 1.50s", nt.check_lines(built)[0])
        self.assertFalse([w for w in built["warnings"] if "name tag" in w])
        self.assertIn((36, "name tag"), look.events(built))

    def test_a_plan_without_tags_has_no_new_props(self):
        self.assertNotIn("nameTags", self.build(None)["props"])
        with mock.patch.object(nt, "detections", side_effect=AssertionError("looked at footage")):
            render.build(self.temp.project, render.load_plan(self.temp.project, self.temp.plan("p", [{"asset": "ride", "in": 0, "out": 3}], music=False)))

    def test_losing_the_rider_fades_early_and_warns(self):
        rows = scene(300, lambda i: person(500 + i, 700) if i < 55 else None)
        built = self.build([self.tag()], rows=rows)
        (t,) = built["props"]["nameTags"]
        self.assertEqual(t["endFrame"], 55 - nt.SAFETY)
        self.assertTrue(any("fades" in w and nt.LOST in w for w in built["warnings"]))

    def test_nobody_there_means_no_tag_and_a_warning(self):
        built = self.build([self.tag(x=0.05, y=0.9)])
        self.assertNotIn("nameTags", built["props"])
        self.assertTrue(any("no tag" in w for w in built["warnings"]))

    def test_pick_says_where_the_rider_is_at_another_moment(self):
        (t,) = self.build([self.tag(x=0.65, pick=6 - 1 / 30)])["props"]["nameTags"]
        self.assertAlmostEqual(t["path"][0][0], 530, delta=2)

    def test_it_follows_punch_ins(self):
        (t,) = self.build([self.tag()], seg={"punch": [{"at": 0, "for": 5.9, "scale": 1.4, "x": 0.5, "y": 0.5}]}, rows=scene(300, lambda i: person(640, 700)))["props"]["nameTags"]
        self.assertAlmostEqual(t["path"][20][0], 540 + 100 * 1.4, delta=3)

    def test_it_keeps_off_the_apps_bars_and_buttons(self):
        self.assertIn("top bar", self.build([self.tag(y=0.25)], rows=scene(300, lambda i: person(540, 230)))["nameTags"][0]["note"])
        self.assertIn("buttons", self.build([self.tag(x=0.95, y=0.8)], rows=scene(300, lambda i: person(1030, 1300, w=90)))["nameTags"][0]["note"])
        (t,) = self.build([self.tag(x=0.06)], rows=scene(300, lambda i: person(80, 700, w=140)))["props"]["nameTags"]
        self.assertGreaterEqual(t["path"][5][0] - nt.tag_width("owen") / 2, nt.EDGE - 0.1)  # nudged in, still over the head

    def test_it_gives_way_to_text_on_screen(self):
        built = self.build([self.tag(y=0.6)], seg={"text": [{"text": "a line of text up here", "at": 0, "for": 5, "position": "center"}]},
                           rows=scene(300, lambda i: person(540, 960)))  # fmt: skip
        self.assertIn("other text", built["nameTags"][0]["note"])

    def test_two_tags_never_cover_each_other(self):
        rows = scene(300, lambda i: person(400, 700, w=120), lambda i: person(480, 700, w=90))
        built = self.build([self.tag(x=0.36, y=0.5), self.tag(name="carter", x=0.45, y=0.5)], rows=rows)
        self.assertEqual(len(built["props"]["nameTags"]), 1)
        self.assertIn("another tag", built["nameTags"][1]["note"])

    def test_a_rider_cut_off_at_the_side_with_no_head_gets_no_tag(self):
        built = self.build([self.tag(x=0.95, y=0.5)], rows=scene(300, lambda i: person(1000, 700, w=170, head=False)))
        self.assertIn("head is out of the frame", built["nameTags"][0]["note"])

    def test_cutaways_have_their_own_tags_and_hide_the_segments(self):
        cut = {"asset": "other", "in": 2, "out": 5, "at": 2, "nameTags": [self.tag(name="annika", at=0.5, **{"for": 1})]}
        built = self.build([self.tag(**{"for": 3})], seg={"cutaways": [cut]})
        by = {t["name"]: t for t in built["props"]["nameTags"]}
        self.assertEqual((by["annika"]["startFrame"], by["annika"]["endFrame"]), (75, 105))
        self.assertEqual((by["owen"]["startFrame"], by["owen"]["endFrame"]), (30, 60))
        self.assertEqual([t["path"] for t in built["nameTags"]], ["/segments/0/nameTags/0", "/segments/0/cutaways/0/nameTags/0"])

    def test_mistakes_are_plan_problems(self):
        for tags, word in (([{"at": 1, "x": 0.5, "y": 0.5}], "name"), ([self.tag(x=2)], "x must be"), ([self.tag(who=1)], "unknown field"),
                           ([self.tag(at=9)], "past the end"), ([self.tag(name="a very long name indeed")], "too long"),
                           ([self.tag(name="../../owen")], "slashes"), ([self.tag(name="..\\owen")], "slashes"), ([self.tag(name="ow\x00en")], "slashes"), ("owen", "must be a list")):  # fmt: skip
            with self.subTest(word), self.assertRaisesRegex(ReelsError, word):
                self.build(tags)
        with self.assertRaisesRegex(ReelsError, "not on the plan"):
            self.build(None, nameTags=[self.tag()])

    def test_tags_go_to_chrome_frame_by_frame_on_the_fast_path(self):
        props = self.build([self.tag()])["props"]
        self.assertIsNone(overlay.why_not(props))
        full, over, why = overlay.chrome_frames(props)
        self.assertTrue(set(range(30, 75)) <= over)
        self.assertEqual((full, why["name tags"]), (set(), 45))


class LookingTests(unittest.TestCase):
    def setUp(self):
        self.temp = TempProject(self)
        self.temp.asset("ride", duration=20)
        path = self.temp.plan("p", [{"asset": "ride", "in": 2, "out": 10}], music=False)
        self.sg = render.build(self.temp.project, render.load_plan(self.temp.project, path))["segs"][0]

    def test_the_clip_is_staged_once_from_its_start_and_the_result_is_kept(self):
        asked = []

        def people(project, clip, lo, hi):
            return {"rows": [{"i": i, "people": [], "heads": []} for i in range(lo, hi)]}

        with mock.patch.object(nt.vision, "available", return_value=None), mock.patch.object(nt.vision, "people", side_effect=people) as found, \
             mock.patch.object(render, "stage_video", side_effect=lambda p, sg, dest, fps, audio: asked.append((sg.frames, sg.spec["in"]))):  # fmt: skip
            for _ in range(2):
                rows = nt.detections(self.temp.project, self.sg, [(30, 60), (90, 150)], 30)
            self.assertEqual([(min(r), max(r)) for r in rows], [(30, 59), (90, 149)])
            self.assertEqual(asked, [(150, 2)])
            self.assertEqual(found.call_count, 2)
            self.sg.spec["in"] = 2.5  # another stretch of footage: the old tracks don't count
            nt.detections(self.temp.project, self.sg, [(30, 60)], 30)
            self.assertEqual(len(asked), 2)

    def test_inside_the_editor_only_kept_tracks_are_used(self):
        with mock.patch.dict(os.environ, {"REELS_TRACKING": "off"}), self.assertRaisesRegex(ReelsError, "reels check"):
            nt.detections(self.temp.project, self.sg, [(0, 30)], 30)


class EditorTests(unittest.TestCase):
    TAG = {"name": "owen", "at": 2, "for": 2, "x": 0.4, "y": 0.5}

    def slice(self, start, end, rebase=True, **over):
        seg = {"asset": "ride", "in": 0, "out": 10, "nameTags": [{**self.TAG, **over}]}
        return timing.slice_local_events(seg, start, end, piece_bounds={"in": start, "out": end}, rebase=rebase)["nameTags"]

    def test_trimming_keeps_the_picked_moment(self):
        self.assertEqual(self.slice(1, 10), [{**self.TAG, "at": 1}])
        self.assertEqual(self.slice(3, 10, pick=3.5), [{**self.TAG, "at": 0, "for": 1, "pick": 0.5}])
        self.assertEqual(self.slice(0, 3, rebase=False), [{**self.TAG, "for": 1}])

    def test_a_tag_whose_pick_is_cut_away_is_dropped(self):
        self.assertEqual(self.slice(3, 10), [])  # x/y was the rider at 2 s: at 3 s it could be anybody

    def test_moving_the_start_pins_the_pick(self):
        self.assertEqual(timing.pin_name_tag(self.TAG)["pick"], 2)
        self.assertEqual(timing.pin_name_tag({**self.TAG, "at": 3, "pick": 2.5})["pick"], 2.5)

    def test_a_split_cutaway_keeps_its_tags_on_the_same_footage(self):
        cut = {"asset": "other", "in": 0, "out": 6, "at": 1, "nameTags": [self.TAG]}
        seg = {"asset": "ride", "in": 0, "out": 10, "cutaways": [cut]}
        right = timing.slice_local_events(seg, 2, 10, piece_bounds={"in": 2, "out": 10}, rebase=True)["cutaways"][0]
        self.assertEqual((right["in"], right["nameTags"]), (1, [{**self.TAG, "at": 1}]))

    def test_the_schema_and_timeline_know_tags(self):
        schema = inspector_schema()
        self.assertEqual({f["id"] for f in schema["targets"]["nameTag"]["groups"][0]["fields"]}, nt.KEYS)
        plan = {"slug": "p", "segments": [{"asset": "ride", "in": 0, "out": 10, "nameTags": [self.TAG, {**self.TAG, "name": "annika"}]}]}
        seg = {"index": 0, "kind": "video", "asset": {"id": "ride"}, "spec": {}, "frames": 300, "trans": 0, "start": 0, "cutaways": []}
        shown = {"name": "annika", "startFrame": 70, "endFrame": 100, "path": [], "_editorPath": "/segments/0/nameTags/1"}
        compiled = {"fps": 30, "total": 300, "segs": [seg], "warnings": [], "props": {"nameTags": [shown]}, "sound": {}}
        nodes = {n["raw"]["name"]: n for n in editing_snapshot(plan, compiled, {"renderer": "r", "document": "d"})["nodes"] if n["kind"] == "name_tag"}
        self.assertEqual((nodes["annika"]["startFrame"], nodes["annika"]["timingState"]), (70, "resolved"))
        self.assertEqual(nodes["owen"]["timingState"], "dropped")

    def test_the_editors_compiler_uses_kept_tracks_and_says_when_there_are_none(self):
        from reels.editor.transactions import DocumentStore
        from test_editor_transactions import Workspace

        temp = TempProject(self)
        temp.asset("ride", duration=20)
        path = temp.plan("tags", [{"asset": "ride", "in": 0, "out": 6, "nameTags": [{**self.TAG, "x": 0.5}]}], music=False)
        store = DocumentStore(Workspace(temp.project), path)
        self.addCleanup(store.close)
        self.assertTrue(any("reels check" in w for w in store.snapshot()["warnings"]))

        rows = scene(180, lambda i: person(540, 700))
        with mock.patch.object(nt.vision, "available", return_value=None), mock.patch.object(render, "stage_video"), \
             mock.patch.object(nt.vision, "people", side_effect=lambda p, c, lo, hi: {"rows": [rows[i] for i in range(lo, hi)]}):  # fmt: skip
            render.build(temp.project, render.load_plan(temp.project, path))  # what ./reels check does
        self.assertTrue(list((Path(temp.root) / "library/telemetry/riders").glob("ride-*.json")))
        again = DocumentStore(Workspace(temp.project), path)
        self.addCleanup(again.close)
        node = next(n for n in again.snapshot()["nodes"] if n["kind"] == "name_tag")
        self.assertEqual((node["timingState"], node["startFrame"], node["endFrame"]), ("resolved", 60, 120))
        json.dumps(node, allow_nan=False)
        result = again.apply({"expected": again.snapshot()["revisions"], "operations": [{"op": "move_overlay", "id": node["id"], "at": 2.5}]})
        self.assertTrue(result)
        self.assertEqual(json.loads(path.read_text())["segments"][0]["nameTags"][0]["pick"], 2)


if __name__ == "__main__":
    unittest.main()
