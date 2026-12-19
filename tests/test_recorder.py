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
