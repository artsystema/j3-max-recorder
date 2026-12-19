"""Disposable 3ds Max batch test. Never run in an artist's scene."""
import json
from pathlib import Path
import runpy
import tempfile
import time
from unittest.mock import patch

import pymxs
from PySide2 import QtCore
from pymxs import runtime as rt


ROOT = Path(__file__).resolve().parents[1]
app = runpy.run_path(str(ROOT / "J3_Recorder.py"))
inspect = runpy.run_path(str(ROOT / "inspect_session.py"))["inspect"]


def exercise(folder):
    win = app["show"](visible=False)
    rec = win.engine
    guide = rt.box()
    rt.clearSelection()
    win.destination = folder
    win.start()
    win.timer.stop()  # Advance the actual UI poll deterministically.
    sess = rec.session

    def settle():
        for _ in range(60):
            win.poll()
            assert rec.live and not win.tick_error, win.tick_error
            if not rec.pending and not rec.new:
                return
            rec.last_change -= 1
        raise AssertionError((rec.pending, rec.new))

    def handle(node):
        return int(rt.getHandleByAnim(node))

    obj = rt.box(width=10, length=14, height=6)
    rt.convertToPoly(obj)
    rt.select(obj)
    h = handle(obj)
    rec.tick(mouse_down=True)
    assert not sess.last
    settle()
    assert set(sess.last) == {h}
    win.reject()
    assert rec.live
    rt.clearUndoBuffer()
    original = sess.hashes[h]
    face = rt.execute("#{1}")
    with pymxs.undo(True, "Extrude"):
        rt.polyOp.extrudeFaces(obj, face, 1.5)
    settle()
    assert len(sess.last[h]["polygons"]) > 6
    after = sess.hashes[h]
    for _ in range(10):
        rt.execute("max undo")
        settle()
        assert sess.hashes[h] == original
        rt.execute("max redo")
        settle()
        assert sess.hashes[h] == after
    for i in range(120):
        before = sess.hashes[h]
        rt.polyOp.setVert(obj, 1, rt.Point3(-4, -6, (i % 11) * 0.1))
        rt.polyOp.setFaceMatID(obj, face, i % 4 + 1)
        rt.update(obj)
        settle()
        assert sess.hashes[h] != before, i
        if i % 12 == 0:
            rec.checkpoint("Profile " + str(i))
    print("PASS 20 undo/redo operations and 120 vertex/material edits")
    rt.addModifier(obj, rt.Bend(angle=15))
    rec.checkpoint("Bend")
    assert sess.last[h]["modifier_classes"] and len(obj.modifiers) == 1
    rt.collapseStack(obj)
    rt.convertToPoly(obj)
    rec.checkpoint("Collapse")
    assert not sess.last[h]["modifier_classes"]
    rt.polyOp.detachFaces(obj, face, asNode=True, name="StressPiece")
    settle()
    part = rt.getNodeByName("StressPiece")
    assert handle(part) in sess.last
    rt.polyOp.attach(obj, part)
    settle()
    assert set(sess.last) == {h}
    print("PASS modifier, collapse, detach and attach")
    copies = [rt.copy(obj) for _ in range(24)]
    settle()
    assert len(sess.last) == 25
    rt.clearUndoBuffer()
    before = dict(sess.hashes)
    with pymxs.undo(True, "Remove copies"):
        rt.delete(rt.Array(*copies))
    settle()
    assert set(sess.last) == {h}
    rt.execute("max undo")
    settle()
    assert sess.hashes == before
    rt.execute("max redo")
    settle()
    assert set(sess.last) == {h}
    rec.pause()
    ignored = rt.box()
    rec.resume()
    rt.freeCamera()
    rt.delete(guide)
    settle()
    assert handle(ignored) not in rec.handles
    assert set(sess.last) == {h}
    print("PASS 24 clones, bulk delete, undo/redo, pause, camera and guide exclusion")
    dense = rt.plane(lengthsegs=180, widthsegs=180)
    settle()
    assert handle(dense) in rec.too_dense and handle(dense) not in sess.last
    rt.delete(dense)
    prev = sess.hashes[h]
    obj.pos = rt.Point3(1, 2, 3)
    settle()
    assert sess.hashes[h] != prev
    # A transient host failure must leave the window and its callbacks alive.
    with patch.object(rec, "tick", side_effect=RuntimeError("synthetic timer failure")):
        win.poll()
        assert rec.live and win.tick_error
    win.next_tick = 0
    settle()
    assert rec.live and not win.tick_error
    # Simulate loss of the recording destination, not the artist's scene.
    offline = sess.path.with_name(sess.path.name + "-offline")
    sess.path.rename(offline)
    try:
        for i in range(20):
            obj.pos = rt.Point3(i, 2, 3)
            settle()
        win.note.setText("offline note")
        win.checkpoint()
        assert rec.unsaved == 21 and win.write.text() == "Queued", rec.unsaved
        win.poll()
        assert "RAM" in win.status.text()
    finally:
        offline.rename(sess.path)
    sess.retry_at = 0
    for _ in range(20):
        win.poll()
        if not rec.unsaved:
            break
    assert not rec.unsaved and rec.live
    assert sess.last[h]["object_tm"][3] == [19, 2, 3]
    win.stop()
    assert not rec.running and rec.hook is None and not rec.callbacks
    inspect(sess.path, lambda s: None)
    lines = (sess.path / "timeline.jsonl").read_text(encoding="utf8").splitlines()
    rows = [json.loads(line) for line in lines]
    assert sum(r["event"] == "capture_error" for r in rows) == 1
    assert rows[-2]["note"] == "offline note"
    assert all(r["event"] == "state" for r in rows[-22:-2])
    print("PASS dense guide, timer fault, outage and recovery", len(rows), "entries verified")
    rt.select(obj)
    win.start()
    win.timer.stop()
    capped = rec.session
    offline = capped.path.with_name(capped.path.name + "-full")
    capped.path.rename(offline)
    try:
        with patch.dict(app["Session"].full.fget.__globals__, BUFFER_ENTRIES=2):
            for i in (81, 82):
                obj.pos = rt.Point3(i, 2, 3)
                settle()
            assert rec.unsaved == 2 and "WAIT" in win.status.text()
            obj.pos = rt.Point3(83, 2, 3)
            win.poll()
            assert rec.overflow and rec.unsaved == 2
            win.stop_button.click()
            assert rec.live
            with patch.object(win, "confirm_discard", return_value=False):
                assert not win.close()
            assert rec.live and rec.unsaved == 2
    finally:
        offline.rename(capped.path)
    capped.retry_at = 0
    settle()
    assert not rec.overflow and not rec.unsaved
    assert capped.last[h]["object_tm"][3] == [83, 2, 3]
    win.stop()
    inspect(capped.path, lambda s: None)
    print("PASS full buffer, refused discard and resync")
    for i in range(20):
        rt.select(obj)
        win.start()
        win.timer.stop()
        obj.pos = rt.Point3(i, 5, 6)
        settle()
        win.stop()
        inspect(rec.session.path, lambda s: None)
        assert not rec.callbacks and rec.hook is None
    # Use Max's real Qt timer for the last run. No fake clock or manual polls.
    def wait_for(condition, timeout_ms=6000):
        deadline = time.monotonic() + timeout_ms / 1000
        while not condition() and time.monotonic() < deadline:
            loop = QtCore.QEventLoop()
            QtCore.QTimer.singleShot(100, loop.quit)
            loop.exec_()
        assert condition(), (win.status.text(), win.warning.text())

    win.start()
    live = rec.session
    offline = live.path.with_name(live.path.name + "-timer-offline")
    live.path.rename(offline)
    try:
        obj.pos = rt.Point3(7, 8, 9)
        wait_for(lambda: rec.unsaved and "RAM" in win.status.text())
    finally:
        offline.rename(live.path)
    wait_for(lambda: not rec.unsaved and "RAM" not in win.status.text())
    assert live.last[h]["object_tm"][3] == [7, 8, 9]
    extra = rt.copy(obj)
    wait_for(lambda: handle(extra) in live.last)
    assert win.timer.isActive() and rec.live
    print("PASS Qt timer recovered from a real folder outage and enrolled a clone")
    win.timer.stop()
    rt.resetMaxFile(rt.name("noPrompt"))
    win.poll()
    assert not rec.running and win.destination is None
    inspect(rec.session.path, lambda s: None)
    win.close()
    print("PASS 20 restarts and scene reset")
    print("PASS J3 Max stress test")


if not rt.maxOps.isInNonInteractiveMode(checkTestMode=False) or len(rt.objects):
    raise RuntimeError("Use 3dsmaxbatch with an empty scene.")
with tempfile.TemporaryDirectory() as destination:
    exercise(Path(destination))
