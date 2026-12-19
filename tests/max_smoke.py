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
    assert window.setup.isHidden() and window.editor.isHidden()
    print("Compact recorder size", window.sizeHint())
    assert window.sizeHint().width() <= 330 and window.sizeHint().height() <= 55
    window.tiny = True
    window.refresh()
    print("Minimal recorder size", window.sizeHint())
    assert window.sizeHint().width() < 110 and window.stop_button.isHidden()
    window.tiny = False
    window.refresh()
    window.write.click()
    window.note.setText("draft")
    window.reject()
    assert not window.note.text() and window.editor.isHidden() and rec.live
    window.write.click()
    window.note.setText("lower foot")
    window.checkpoint("Profile")
    assert load_rows(session)[-1]["note"] == "Profile · lower foot"
    assert window.editor.isHidden()
    window.write.click()
    assert window.write.text() == "Cancel"
    window.write.click()
    assert window.write.text() == "Note" and rec.live
    assert set(session.last) == {handle}
    assert all(len(p) == 4 for p in session.last[handle]["polygons"])
    assert len(session.last[handle]["tri"]) == 12
    before = session.hashes[handle]
    rt.polyOp.setVertSelection(obj, rt.execute("#{1,3}"))
    assert app["components"](rt, obj, 1)["indices"] == [0, 2]
    rec._action(["Editable Poly: Chamfer", 123])
    rt.clearUndoBuffer()
    with pymxs.undo(True, "Move synthetic box"):
        obj.pos = rt.Point3(3, 2, 1)
    other.pos = rt.Point3(5, 0, 0)
    settle(rec)
    assert session.hashes[handle] != before, rec.pending
    context = load_rows(session)[-1]["input"]
    assert "tool" in context and "chamfer" in context["recent_actions"]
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
    window.write.click()
    window.note.setText("Final trim")
    window.stop_button.click()
    assert not rec.running and rec.hook is None and not rec.callbacks
    rows = load_rows(session)
    assert rows[-2]["note"] == "Final trim"
    assert rows[-1]["event"] == "stop"
    checker = runpy.run_path(str(Path(__file__).resolve().parents[1] / "inspect_session.py"))
    checker["inspect"](session.path)
    for row in rows:
        if row["event"] == "state":
            filename = session.path / "states" / (row["state"] + ".json.gz")
            assert json.loads(gzip.decompress(filename.read_bytes()))["tri"]
    # A deleted slot remains in the count while getFaceVerts returns None.
    # Exercise the same polling path as an edit following an Undo.
    rec.begin(root, [obj], follow_new=True)
    previous = rec.session.hashes[handle]
    flag = rt.execute("#{2}")
    try:
        rt.polyOp.setFaceFlags(obj, flag, 2)
        assert rt.polyOp.getFaceVerts(obj, 2) is None
        rec.mark([handle], "sceneUndo")
        rec.last_change -= 1.0
        window.poll()
        settle(rec)
        assert rec.live and rt.polyOp.isFaceDead(obj, 2)
        state = rec.session.last[handle]
        assert state["omitted_polygon_slots"] == [1]
        assert len(state["polygons"]) == 5 and state["tri"]
        rec.checkpoint("During topology change")
    finally:
        rt.polyOp.setFaceFlags(obj, flag, 0, mask=2)
    rec.checkpoint("After restore")
    assert rec.session.hashes[handle] == previous
    rec.stop()
    checker["inspect"](rec.session.path)
    print("PASS Editable Poly dead face, capture continued")
    rec.begin(root, [], follow_new=True)
    new_part = rt.copy(obj)
    rec.tick(mouse_down=True)
    assert not rec.session.last
    settle(rec)
    assert set(rec.session.last) == {rt.getHandleByAnim(new_part)}
    rec.pause()
    rt.box()
    rec.resume()
    rt.freeCamera()
    settle(rec)
    assert len(rec.session.last) == 1
    rt.box()
    rec.stop()
    assert len(rec.session.hashes) == 2
    checker["inspect"](rec.session.path)
    rec.begin(root, [obj], follow_new=False, capture_input=False)
    rt.select(obj)
    rt.copy(obj)
    obj.pos = rt.Point3(4, 8, 12)
    settle(rec)
    assert set(rec.session.last) == {handle}
    assert all("input" not in row for row in load_rows(rec.session))
    window.reject()
    assert rec.live
    window.stop()
    assert not rec.running
    rec.begin(root, [obj])
    rt.resetMaxFile(rt.name("noPrompt"))
    assert not rec.running
    print("PASS J3 Max smoke test")


if not rt.maxOps.isInNonInteractiveMode(checkTestMode=False) or len(rt.objects):
    raise RuntimeError("Use 3dsmaxbatch with an empty scene.")
with tempfile.TemporaryDirectory() as folder:
    smoke(Path(folder))
