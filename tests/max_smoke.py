"""Run with 3dsmaxbatch.exe in a fresh, disposable scene only."""
import gzip
import json
from pathlib import Path
import runpy
import tempfile

import pymxs
from pymxs import runtime as rt


def load_rows(session):
    data = (session.path / "timeline.jsonl").read_text(encoding="utf8")
    return [json.loads(line) for line in data.splitlines()]


def settle(rec):
    # Exercise the same two polls as the UI without sleeping in Max.
    rec.tick()
    rec.last_change -= 1.0
    rec.tick()


def smoke(root):
    app = runpy.run_path(str(Path(__file__).resolve().parents[1] / "J3_Recorder.py"))
    window = app["show"](visible=False)
    rec = window.engine
    obj = rt.box(width=2, length=3, height=4)
    rt.convertToPoly(obj)
    other = rt.box()
    handle = rt.getHandleByAnim(obj)
    rt.select(obj)
    window.destination = root
    window.start()
    window.timer.stop()
    session = rec.session
    assert set(session.last) == {handle}
    assert all(len(p) == 4 for p in session.last[handle]["polygons"])
    assert len(session.last[handle]["tri"]) == 12
    before = session.hashes[handle]
    rt.clearUndoBuffer()
    with pymxs.undo(True, "Move synthetic box"):
        obj.pos = rt.Point3(3, 2, 1)
    other.pos = rt.Point3(5, 0, 0)
    settle(rec)
    assert session.hashes[handle] != before, rec.pending
    assert session.last[handle]["object_tm"][3] == [3, 2, 1]
    assert set(session.last) == {handle}
    rt.execute("max undo")
    settle(rec)
    assert session.hashes.get(handle) == before, load_rows(session)[-1]
    assert "sceneUndo" in load_rows(session)[-1]["reasons"]
    rt.execute("max redo")
    settle(rec)
    assert session.last[handle]["object_tm"][3] == [3, 2, 1]
    assert "sceneRedo" in load_rows(session)[-1]["reasons"]
    window.pause()
    n = session.count
    obj.pos = rt.Point3(4, 3, 2)
    settle(rec)
    assert session.count == n
    window.pause()
    assert session.last[handle]["object_tm"][3] == [4, 3, 2]
    rt.convertToMesh(other)
    for channel in (0, -2):
        rt.meshop.setMapSupport(other, channel, True)
        rt.meshop.defaultMapFaces(other, channel)
        rt.meshop.setMapVert(other, channel, 1, rt.Point3(0.25, 0.75, 0.5))
    rt.setFaceMatID(other, 1, 7)
    rt.update(other)
    rt.select(other)
    window.add()
    second = rt.getHandleByAnim(other)
    state = session.last[second]
    assert state["material_ids"][0] == 7
    for key in ("0", "-2"):
        channel = state["channels"][key]
        assert channel["values"][0] == [0.25, 0.75, 0.5]
        assert len(channel["tri"]) == len(state["tri"])
    rt.meshop.setMapVert(other, -2, 1, rt.Point3(0.5, 0.5, 0.5))
    rt.update(other)
    settle(rec)
    print("Native color event observed", session.last[second] != state)
    rec.last_scan -= 7.0
    for _ in rec.handles:
        rec.tick()
    assert session.last[second]["channels"]["-2"]["values"][0] == [0.5] * 3
    assert load_rows(session)[-1]["diff"]["alpha_corners"] > 0
    # Assign a separate map vertex to just one face corner of a shared vertex.
    rgb = state["channels"]["0"]
    face = rgb["tri"][0]
    different = next(i for i, value in enumerate(rgb["values"]) if value != rgb["values"][face[0]])
    rt.meshop.setMapFace(other, 0, 1, rt.Point3(different + 1, face[1] + 1, face[2] + 1))
    rt.setFaceMatID(other, 1, 5)
    rt.setEdgeVis(other, 1, 1, not rt.getEdgeVis(other, 1, 1))
    rt.update(other)
    settle(rec)
    changed = load_rows(session)[-1]["diff"]
    assert changed.get("rgb_corners") == 1 and changed["alpha_corners"] == 0, changed
    assert changed["reassigned_faces"] == 1 and "edge_visibility" in changed["changed"]
    rt.meshop.deleteFaces(other, rt.execute("#{12}"), delIsoVerts=False)
    rt.update(other)
    settle(rec)
    assert load_rows(session)[-1]["diff"]["triangle_delta"] == -1
    assert len(session.last[second]["tri"]) == 11
    window.note.setText("Wider rim")
    window.checkpoint()
    assert load_rows(session)[-1]["note"] == "Wider rim"
    assert len(session.last) == 2
    rt.delete(other)
    settle(rec)
    assert second not in session.last
    assert rt.isValidNode(obj)
    window.stop()
    assert not rec.running and rec.hook is None and not rec.callbacks
    rows = load_rows(session)
    assert rows[-1]["event"] == "stop"
    checker = runpy.run_path(str(Path(__file__).resolve().parents[1] / "inspect_session.py"))
    checker["inspect"](session.path)
    for row in rows:
        if row["event"] == "state":
            filename = session.path / "states" / (row["state"] + ".json.gz")
            assert json.loads(gzip.decompress(filename.read_bytes()))["tri"]
    rec.begin(root, [obj])
    window.reject()
    assert not rec.running
    rec.begin(root, [obj])
    rt.resetMaxFile(rt.name("noPrompt"))
    assert not rec.running
    print("PASS J3 Max smoke test")


if not rt.maxOps.isInNonInteractiveMode(checkTestMode=False) or len(rt.objects):
    raise RuntimeError("Use 3dsmaxbatch with an empty scene.")
with tempfile.TemporaryDirectory() as folder:
    smoke(Path(folder))
