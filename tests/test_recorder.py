"""Run from the project root with python -m unittest discover -s tests."""
import copy
import gzip
import hashlib
import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import J3_Recorder as j3
from inspect_session import inspect


def example():
    return {
        "xyz": [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]],
        "tri": [[0, 1, 2], [2, 3, 0]],
        "channels": {
            "0": {"values": [[0, 0, 0], [1, 0, 0]], "tri": [[0, 0, 0], [1, 1, 1]]},
            "-2": {"values": [[0.25] * 3, [1] * 3], "tri": [[1, 0, 1], [1, 1, 1]]},
        },
        "material_ids": [3, 9],
        "smoothing_groups": [1, 1],
        "edge_visibility": [3, 3],
    }


class TimelineTests(unittest.TestCase):
    def setUp(self):
        dest = tempfile.TemporaryDirectory()
        self.addCleanup(dest.cleanup)
        self.now = 0.0
        self.session = j3.Session(dest.name, "test", clock=lambda: self.now)
        self.root = self.session.path

    def rows(self):
        return [json.loads(line) for line in
                (self.root / "timeline.jsonl").read_text(encoding="utf8").splitlines()]

    def test_corner_seams_and_state_reuse(self):
        original = example()
        s = self.session
        self.assertTrue(s.record(1, original, ["baseline"]))
        self.assertFalse(s.record(1, example(), ["periodic"]))
        first = s.hashes[1]
        location = self.root / "states" / (first + ".json.gz")
        data = gzip.decompress(location.read_bytes())
        self.assertEqual(hashlib.sha256(data).hexdigest(), first)
        self.assertEqual(original, json.loads(data))
        painted = copy.deepcopy(original)
        painted["channels"]["-2"]["values"][0] = [0.5] * 3
        s.record(1, painted, ["mappingChanged"])
        self.assertEqual(self.rows()[-1]["diff"]["changed"], ["channels"])
        self.assertEqual(self.rows()[-1]["diff"]["alpha_corners"], 1)
        self.assertEqual(self.rows()[-1]["diff"]["rgb_corners"], 0)
        s.record(1, original, ["sceneUndo"])
        self.assertEqual(s.hashes[1], first)
        self.assertEqual(len(list((self.root / "states").iterdir())), 2)
        self.assertEqual(self.rows()[-1]["previous"], self.rows()[-2]["state"])

    def test_pause_excludes_time_and_writes(self):
        s = self.session
        self.now = 2
        s.pause()
        self.now = 50
        self.assertFalse(s.record(1, example(), ["test"]))
        self.assertEqual(s.seconds(), 2)
        s.resume()
        self.now = 53
        s.log("checkpoint", note="金縁", states={})
        s.finish("stop")
        s.finish("again")
        self.assertFalse(s.record(1, example(), ["test"]))
        rows = self.rows()
        self.assertEqual([r["seq"] for r in rows], list(range(5)))
        self.assertEqual([r["seconds"] for r in rows], [0, 2, 2, 5, 5])
        self.assertEqual(rows[-2]["note"], "金縁")
        with self.assertRaises(RuntimeError):
            s.log("extra")

    def test_deleted_then_restored(self):
        s = self.session
        s.record(2, example(), ["baseline"])
        first = s.hashes[2]
        self.assertTrue(s.record(2, None, ["deleted"]))
        self.assertFalse(s.record(2, None, ["deleted"]))
        self.assertFalse(s.last)
        self.assertTrue(s.record(2, example(), ["sceneUndo"]))
        self.assertEqual(s.hashes[2], first)
        self.assertEqual(self.rows()[-2]["event"], "absent")
        self.assertIsNone(self.rows()[-1]["previous"])

    def test_point_and_edge_changes(self):
        a, b = example(), example()
        b["xyz"][0][0] = 0.1
        self.assertEqual(j3.summary(a, b)["moved_indices"], 1)
        b = example()
        b["tri"] = [[0, 1, 3], [1, 2, 3]]
        change = j3.summary(a, b)
        self.assertEqual(change["edges_removed"], [(0, 2)])
        self.assertEqual(change["edges_added"], [(1, 3)])
        self.assertNotIn("moved_indices", change)

    def test_inspector(self):
        s = self.session
        s.log("include", nodes=[2])
        s.record(2, example(), ["baseline"])
        s.log("checkpoint", note="rim", states=s.hashes)
        with self.assertRaisesRegex(ValueError, "Missing stop"):
            inspect(self.root, lambda _: None)
        s.finish("stop")
        output = []
        inspect(self.root, output.append)
        self.assertIn("Verified 5 entries", output[-1])
        file = next((self.root / "states").iterdir())
        file.write_bytes(gzip.compress(b"bad"))
        with self.assertRaisesRegex(ValueError, "checksum"):
            inspect(self.root, lambda _: None)

    def test_corner_count_uses_face_mapping(self):
        a, b = example(), example()
        b["channels"]["0"]["tri"][1] = [1, 0, 0]
        b["material_ids"][0] = 9
        change = j3.summary(a, b)
        self.assertEqual(change["rgb_corners"], 2)
        self.assertEqual(change["reassigned_faces"], 1)

    def test_action_vocabulary(self):
        self.assertEqual(j3.action_tag("Editable Poly: Inset"), "inset")
        self.assertEqual(j3.action_tag("Chamfer_Edges"), "chamfer")
        self.assertIsNone(j3.action_tag("Open File"))
        self.assertIsNone(j3.action_tag("Unrecognized macro 123"))

    def test_inputs_only_on_changes(self):
        s = self.session
        s.log("skip", node=7, error="ValueError")
        s.log("include", nodes=[1], source="new_geometry")
        context = {"tool": "move", "subobject_level": 1, "recent_actions": ["inset"],
                   "selection": {"count": 1, "domain": "vert", "indices": [3]}}
        s.record(1, example(), ["test"], context)
        self.assertFalse(s.record(1, example(), ["test"], {"tool": "select"}))
        self.assertEqual(self.rows()[-1]["input"], context)
        s.finish("stop")
        output = []
        inspect(self.root, output.append)
        self.assertIn("recent actions inset", output[3])
        self.assertIn("skipped new object 7", output[1])


    def test_dead_polygon_slot(self):
        faces = [[1, 2, 3], None, [3, 4, 1]]
        poly = SimpleNamespace(getNumFaces=lambda obj: 3, getFaceVerts=lambda obj, i: faces[i-1])
        self.assertEqual(j3.read_polygons(poly, object()),
                         {"polygons": [[0, 1, 2], [2, 3, 0]], "omitted_polygon_slots": [1]})

    def engine(self):
        rt = SimpleNamespace(name=str, getAnimByHandle=lambda h: h, isValidNode=bool,
                             GeometryClass="geo", superClassOf=lambda obj: "geo",
                             triggerNodeEventCallback=lambda hook: None)
        rec = j3.Recorder(rt)
        rec.session = self.session
        return rec

    def test_retry_does_not_block_other_parts(self):
        rec = self.engine()
        rec._enroll({1: example(), 2: example()}, "selection")
        original = self.session.hashes.copy()
        changed = example()
        changed["xyz"][0][0] = 1
        with patch.object(j3, "snapshot", side_effect=[TypeError("missing"), changed]):
            rec.checkpoint("During edit")
        self.assertTrue(rec.live)
        self.assertEqual(self.rows()[-1]["pending_nodes"], [1])
        self.assertEqual(self.session.hashes[1], original[1])
        self.assertNotEqual(self.session.hashes[2], original[2])
        rec.retry[1] = 0
        rec.last_change -= 1
        with patch.object(j3, "snapshot", return_value=changed), patch.object(rec, "_poll_transforms"):
            rec.tick()
        self.assertFalse(rec.retry)
        self.assertEqual(self.session.hashes[1], self.session.hashes[2])
        self.assertNotIn("absent", [row["event"] for row in self.rows()])
        self.session.finish("test")
        inspect(self.root, lambda _: None)

    def test_bad_baseline_with_follow_disabled_can_rejoin(self):
        rec = self.engine()
        with patch.object(j3, "snapshot", side_effect=[ReferenceError(), example()]):
            rec._include({1, 2})
        self.assertEqual(len(rec.retry), 1)
        self.assertEqual(len(self.session.hashes), 1)
        with patch.object(j3, "snapshot", return_value=example()):
            rec.checkpoint("Recovered")
        self.assertEqual(rec.skipped, 0)
        self.assertEqual(set(self.session.hashes), {1, 2})
        self.session.finish("stop")
        inspect(self.root, lambda _: None)

    def test_nonfinite_coordinate_is_transient(self):
        with self.assertRaises(ValueError):
            j3.vec(SimpleNamespace(x=1.0, y=float("nan"), z=2.0))

    def test_host_event_failure_keeps_sampling(self):
        rec = self.engine()
        rec._enroll({1: example()}, "selection")
        rec.rt.triggerNodeEventCallback = unittest.mock.Mock(
            side_effect=[RuntimeError("host"), TypeError("host"), None])
        changed = example()
        changed["xyz"][0][0] = 4.0
        with patch.object(j3, "snapshot", return_value=changed):
            rec.checkpoint("1")
            self.assertEqual(self.session.last[1], changed)
            self.assertTrue(rec.poll_error)
            rec.checkpoint("2")
            rec.checkpoint("3")
        self.assertTrue(rec.live)
        self.assertIsNone(rec.poll_error)
        self.assertEqual(sum(r["event"] == "capture_error" for r in self.rows()), 1)
        self.session.finish("stop")
        inspect(self.root, lambda _: None)

    def test_outage_across_pause_stop_and_retry(self):
        rec = self.engine()
        rec._enroll({1: example()}, "selection")
        s = self.session
        offline = self.root.with_name("offline")
        self.root.rename(offline)
        try:
            for i in range(1, 31):
                state = example()
                state["xyz"][0][0] = i
                s.record(1, state, ["move"])
            s.pause()
            s.resume()
            s.record(1, example(), ["undo"])
            s.log("checkpoint", note="線", states=dict(s.hashes))
            s.finish("stop")
            self.assertEqual(rec.unsaved, 35)
            self.assertIsInstance(s.write_error, OSError)
            with self.assertRaisesRegex(RuntimeError, "previous recording"):
                rec.begin(self.root, [], follow_new=True)
        finally:
            offline.rename(self.root)
        s.retry_at = 0
        for _ in range(rec.unsaved):
            rec.tick()
        self.assertFalse(rec.unsaved)
        self.assertIsNone(s.write_error)
        self.assertEqual(s.queued_bytes, 0)
        self.assertEqual(self.rows()[-2]["note"], "線")
        inspect(self.root, lambda _: None)

    def test_partial_or_ack_lost_append_resumes_without_duplicates(self):
        s = self.session
        for length in [1, 8, 34, -1]:
            with patch.object(s, "_persist", side_effect=OSError("interrupted")):
                s.log("checkpoint", note="金縁", states={})
            line = s.outbox[0][0]
            with (s.path / "timeline.jsonl").open("ab") as f:
                f.write(line if length == -1 else line[:length])
            s.drain(force=True)
            self.assertFalse(s.outbox)
        s.finish("stop")
        self.assertEqual(len(self.rows()), 6)
        inspect(self.root, lambda _: None)

    def test_refuse_overwriting_unexpected_tail(self):
        s = self.session
        path = s.path / "timeline.jsonl"
        original = path.read_bytes()
        path.write_bytes(original + b"unknown")
        s.log("checkpoint", note="kept", states={})
        self.assertEqual(path.read_bytes(), original + b"unknown")
        self.assertTrue(s.outbox)
        path.write_bytes(original)
        s.drain(force=True)
        s.finish("stop")
        inspect(self.root, lambda _: None)

    def test_partial_geometry_cannot_be_referenced(self):
        s = self.session
        s.log("include", nodes=[1])
        with patch.object(j3.Path, "replace", side_effect=PermissionError("locked")):
            s.record(1, example(), ["baseline"])
        self.assertEqual(self.rows()[-1]["event"], "include")
        self.assertFalse(list((s.path / "states").glob("*.gz")))
        temp = next((s.path / "states").glob("*.tmp"))
        temp.write_bytes(b"short")
        s.drain(force=True)
        self.assertFalse(temp.exists())
        s.finish("stop")
        inspect(self.root, lambda _: None)

    def test_queue_limit_waits_then_resyncs(self):
        rec = self.engine()
        rec._enroll({1: example()}, "selection")
        s = self.session
        changed = example()
        changed["xyz"][0][0] = 3
        with patch.object(j3, "BUFFER_ENTRIES", 1), patch.object(
                s, "_persist", side_effect=OSError("full")):
            s.log("checkpoint", note="last", states=dict(s.hashes))
            for _ in range(20):
                rec.tick()
            self.assertTrue(rec.overflow)
            self.assertEqual(rec.unsaved, 1)
            with self.assertRaisesRegex(RuntimeError, "buffer full"):
                rec.checkpoint("cannot save")
            with self.assertRaisesRegex(RuntimeError, "buffer full"):
                rec.stop()
            self.assertTrue(rec.live)
        s.retry_at = 0
        with patch.object(rec, "_poll_transforms"), patch.object(j3, "snapshot", return_value=changed):
            rec.tick()
            rec.last_change -= 1
            rec.tick()
        self.assertFalse(rec.overflow)
        self.assertEqual(s.last[1], changed)
        self.assertEqual(sum(r["event"] == "resync" for r in self.rows()), 1)
        s.finish("stop")
        inspect(self.root, lambda _: None)

    def test_busy_events_cannot_starve_edits(self):
        rec = self.engine()
        rec._enroll({1: example()}, "selection")
        changed = example()
        changed["xyz"][0][0] = 3
        rec.mark([1], "first")
        rec.first_change -= 3
        rec.mark([1], "another")
        with patch.object(rec, "_poll_transforms"), patch.object(j3, "snapshot", return_value=changed):
            rec.tick(mouse_down=True)
            self.assertNotEqual(self.session.last[1], changed)
            rec.tick()
        self.assertEqual(self.session.last[1], changed)
        self.assertIsNone(rec.first_change)

    def test_retry_new_part_and_preserve_disk_errors(self):
        rec = self.engine()
        rec.new.add(1)
        with patch.object(j3, "snapshot", side_effect=AttributeError("unready")):
            rec._follow()
        self.assertEqual(rec.skipped, 1)
        self.assertFalse(rec.handles)
        with patch.object(j3, "snapshot", return_value=example()):
            rec.checkpoint("Retry")
        self.assertEqual(rec.handles, {1})
        self.assertEqual(rec.skipped, 0)
        with patch.object(j3, "snapshot", return_value=example()), patch.object(
                self.session, "record", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                rec._scan("checkpoint")


if __name__ == "__main__":
    unittest.main()
