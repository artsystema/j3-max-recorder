"""J3 Edit Recorder for 3ds Max 2024. Run this file from Scripting > Run Script.

Only explicitly enrolled objects are observed. All writes go to a new local
session folder. No scene changes, network access or persistent callbacks.
"""
import gzip
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
import time
import uuid

VERSION = "1.0.0"
SCHEMA = "j3-edit/1"
LIMIT = 50000


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True,
                      allow_nan=False).encode("utf8")


def edges(faces):
    return {tuple(sorted((a, b))) for face in faces for a, b in zip(face, face[1:] + face[:1])}


def corner_changes(first, second):
    return sum(first["values"][a] != second["values"][b]
               for left, right in zip(first["tri"], second["tri"])
               for a, b in zip(left, right))


def summary(old, new):
    """Report index deltas only where index correspondence is plausible."""
    now = {"points": len(new["xyz"]), "triangles": len(new["tri"]),
           "rgb": "0" in new["channels"], "alpha": "-2" in new["channels"]}
    if old is None:
        return now
    now.update(point_delta=now["points"] - len(old["xyz"]),
               triangle_delta=now["triangles"] - len(old["tri"]),
               changed=[k for k in new if new[k] != old.get(k)])
    if old["tri"] == new["tri"] and len(old["xyz"]) == now["points"]:
        now["moved_indices"] = sum(a != b for a, b in zip(old["xyz"], new["xyz"]))
        now["reassigned_faces"] = sum(a != b for a, b in
                                      zip(old["material_ids"], new["material_ids"]))
        for key, label in (("0", "rgb_corners"), ("-2", "alpha_corners")):
            if key in old["channels"] and key in new["channels"]:
                now[label] = corner_changes(old["channels"][key], new["channels"][key])
    elif old["xyz"] == new["xyz"]:
        before, after = edges(old["tri"]), edges(new["tri"])
        now.update(edges_removed=sorted(before - after), edges_added=sorted(after - before))
    return now


class Session:
    """An append-only timeline referencing compressed, content-addressed states."""

    def __init__(self, destination, host, clock=time.monotonic):
        self.clock = clock
        self.start = clock()
        self.paused_at = None
        self.breaks = 0
        self.count = 0
        self.last = {}
        self.hashes = {}
        self.closed = False
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.path = Path(destination) / "J3-recordings" / (stamp + "-" + uuid.uuid4().hex[:8])
        self.path.mkdir(parents=True, exist_ok=False)
        (self.path / "states").mkdir()
        self.log("start", schema=SCHEMA, recorder=VERSION, host=host)

    def seconds(self):
        t = self.clock() if self.paused_at is None else self.paused_at
        return round(t - self.start - self.breaks, 3)

    def log(self, event, **fields):
        if self.closed:
            raise RuntimeError("Session closed")
        row = dict(event=event, seq=self.count, utc=utc(), seconds=self.seconds(), **fields)
        with (self.path / "timeline.jsonl").open("ab") as f:
            f.write(encode(row) + b"\n")
        self.count += 1

    def record(self, node, state, reasons):
        if self.paused_at is not None or self.closed:
            return False
        if state is None:
            if node in self.last:
                self.log("absent", node=node, previous=self.hashes[node], reasons=sorted(reasons))
                del self.last[node], self.hashes[node]
                return True
            return False
        raw = encode(state)
        digest = hashlib.sha256(raw).hexdigest()
        if self.hashes.get(node) == digest:
            return False
        file = self.path / "states" / (digest + ".json.gz")
        if not file.exists():
            encoded = gzip.compress(raw, compresslevel=2, mtime=0)
            with file.open("xb") as stream:
                stream.write(encoded)
        self.log("state", node=node, previous=self.hashes.get(node), state=digest,
                 reasons=sorted(reasons), diff=summary(self.last.get(node), state))
        self.hashes[node] = digest
        self.last[node] = state
        return True

    def pause(self):
        if self.paused_at is None:
            self.paused_at = self.clock()
            self.log("pause")

    def resume(self):
        if self.paused_at is not None:
            self.breaks += self.clock() - self.paused_at
            self.paused_at = None
            self.log("resume")

    def finish(self, reason):
        if not self.closed:
            self.log("stop", reason=reason)
            self.closed = True
            self.last.clear()


def vec(value):
    return [float(value.x), float(value.y), float(value.z)]


def triangle(value):
    return [int(value.x) - 1, int(value.y) - 1, int(value.z) - 1]


def read_channel(ops, mesh, channel, faces):
    if not ops.getMapSupport(mesh, channel):
        return None
    size = int(ops.getNumMapVerts(mesh, channel))
    if not size:
        return None
    if ops.getNumMapFaces(mesh, channel) != faces:
        raise ValueError("Incomplete corner mapping on channel " + str(channel))
    get_v, get_f = ops.getMapVert, ops.getMapFace
    samples = [vec(get_v(mesh, channel, i)) for i in range(1, size + 1)]
    indices = [triangle(get_f(mesh, channel, i)) for i in range(1, faces + 1)]
    if any(v < 0 or v >= size for row in indices for v in row):
        raise ValueError("Out-of-range map index on channel " + str(channel))
    return {"values": samples, "tri": indices}


def snapshot(rt, obj, limit=LIMIT):
    """Read an evaluated temporary TriMesh. Never collapse the artist's stack."""
    mesh = rt.snapshotAsMesh(obj)
    try:
        nv, nf = int(mesh.numverts), int(mesh.numfaces)
        if max(nv, nf) > limit:
            raise ValueError("Dense mesh. Track the low/mid rebuild instead of its guide.")
        vertex, face, mat, visible = rt.getVert, rt.getFace, rt.getFaceMatID, rt.getEdgeVis
        ids = range(1, nf + 1)
        maps = {}
        for channel in (0, -2):
            data = read_channel(rt.meshop, mesh, channel, nf)
            if data:
                maps[str(channel)] = data
        tm = obj.objectTransform
        result = {
            "name": str(obj.name),
            "base": str(rt.classOf(obj.baseObject)),
            "modifier_classes": [str(rt.classOf(m)) for m in obj.modifiers],
            "material": str(obj.material.name) if obj.material is not None else None,
            "object_tm": [vec(tm.row1), vec(tm.row2), vec(tm.row3), vec(tm.row4)],
            "xyz": [vec(vertex(mesh, i)) for i in range(1, nv + 1)],
            "tri": [triangle(face(mesh, i)) for i in ids],
            "edge_visibility": [sum(int(visible(mesh, i, k)) << (k-1) for k in (1, 2, 3)) for i in ids],
            "material_ids": [int(mat(mesh, i)) for i in ids],
            "smoothing_groups": [int(rt.getFaceSmoothGroup(mesh, i)) for i in ids],
            "channels": maps,
        }
        if result["base"].lower() == "editable_poly" and not result["modifier_classes"]:
            poly = rt.polyOp
            get_face = poly.getFaceVerts
            result["polygons"] = [[int(v)-1 for v in get_face(obj, i)]
                                  for i in range(1, poly.getNumFaces(obj)+1)]
        return result
    finally:
        rt.delete(mesh)


class Recorder:
    """UI-thread observer. A NodeEventCallback marks handles, then the UI timer samples them."""

    def __init__(self, rt):
        self.rt = rt
        self.session = None
        self.handles = set()
        self.pending = {}
        self.hook = None
        self.callbacks = []
        self.token = rt.name("J3Edit_" + uuid.uuid4().hex[:12])
        self.last_change = self.last_scan = time.monotonic()
        self.sweep = []
        self.last_reason = ""
        self.capturing = False

    @property
    def running(self):
        return self.session is not None and not self.session.closed

    @property
    def live(self):
        return self.running and self.session.paused_at is None

    def _selection(self, objects):
        ids = set()
        for obj in objects:
            if not self.rt.isValidNode(obj) or self.rt.superClassOf(obj) != self.rt.GeometryClass:
                raise ValueError("Select only mesh or poly objects.")
            ids.add(int(self.rt.getHandleByAnim(obj)))
        if not ids:
            raise ValueError("Select the parts you want to track in Max.")
        return ids

    def begin(self, path, objects):
        if self.running:
            raise RuntimeError("Already recording")
        ids = self._selection(objects)
        rt = self.rt
        self.handles.clear()
        self.pending.clear()
        self.sweep.clear()
        self.last_reason = ""
        self.session = Session(path, str(rt.maxVersion()))
        try:
            self._include(ids)
            self.hook = rt.nodeEventCallback(polling=True, all=self._event)
            for event in ("sceneUndo", "sceneRedo", "systemPreNew", "systemPreReset", "filePreOpen"):
                self._register(event)
            self.last_scan = time.monotonic()
        except Exception:
            self.stop("start_error", flush=False)
            raise

    def _register(self, event):
        def notify():
            if not self.running:
                return
            if event not in ("sceneUndo", "sceneRedo"):
                self.stop(event, flush=False)
            elif self.live:
                # A Max undo can concern an unrelated object. Only persist it
                # if a tracked object actually changed at the next sample.
                self.mark(self.handles, event)
        self.callbacks.append(notify)
        self.rt.callbacks.addScript(self.rt.name(event), notify, id=self.token)

    def _include(self, ids):
        ids = ids - self.handles
        if not ids:
            raise ValueError("Selection is already tracked")
        states = {k: snapshot(self.rt, self.rt.getAnimByHandle(k)) for k in sorted(ids)}
        self.session.log("include", nodes=sorted(ids))
        self.handles.update(ids)
        for k, state in states.items():
            self.session.record(k, state, {"baseline"})

    def include(self, objects):
        if not self.live:
            raise RuntimeError("Start or resume first")
        self._include(self._selection(objects))

    def mark(self, handles, reason):
        for k in handles:
            if k in self.handles:
                self.pending.setdefault(k, set()).add(reason)
                self.last_change = time.monotonic()

    def _event(self, event, handles):
        if self.live and not self.capturing and handles is not None:
            name = str(event).lstrip("#")
            if name.lower() not in ("selectionchanged", "subobjectselectionchanged",
                                    "wirecolorchanged", "hidechanged", "freezechanged"):
                self.mark((int(k) for k in handles), name)

    def _poll_transforms(self):
        # A transform can change without a NodeEvent notification in batch mode.
        for handle in self.handles - self.pending.keys():
            obj = self.rt.getAnimByHandle(handle)
            old = self.session.last.get(handle)
            if obj is None or not self.rt.isValidNode(obj):
                if old is not None:
                    self.mark([handle], "missing")
            elif old is None:
                self.mark([handle], "restored")
            else:
                tm = obj.objectTransform
                if old["object_tm"] != [vec(tm.row1), vec(tm.row2), vec(tm.row3), vec(tm.row4)]:
                    self.mark([handle], "transform")

    def _scan(self, reason=None, only=None):
        if not self.live or self.capturing:
            return
        self.capturing = True
        try:
            if reason:
                self.mark(self.handles, reason)
                self.sweep.clear()
                self.last_scan = time.monotonic()
            for handle, reasons in list(self.pending.items()):
                if only is not None and handle != only:
                    continue
                node = self.rt.getAnimByHandle(handle)
                state = None
                if node is not None and self.rt.isValidNode(node):
                    state = snapshot(self.rt, node)
                self.session.record(handle, state, reasons)
                self.pending.pop(handle)
        finally:
            self.capturing = False

    def tick(self, mouse_down=False):
        if not self.live or self.capturing:
            return
        self.rt.triggerNodeEventCallback(self.hook)
        if mouse_down:
            return
        self._poll_transforms()
        now = time.monotonic()
        if self.pending and now - self.last_change >= 0.35:
            self._scan()
        elif not self.pending or now - self.last_scan >= 6.0:
            # Spread fallback reads across idle polls for multi-part props.
            if not self.sweep and now - self.last_scan >= 6.0:
                self.sweep = sorted(self.handles, reverse=True)
                self.last_scan = now
            if self.sweep:
                handle = self.sweep.pop()
                self.pending.setdefault(handle, set()).add("periodic")
                self._scan(only=handle)

    def checkpoint(self, text):
        if not self.live:
            raise RuntimeError("Start or resume first")
        self.rt.triggerNodeEventCallback(self.hook)
        self._scan("checkpoint")
        self.session.log("checkpoint", note=text, states=dict(self.session.hashes))

    def pause(self):
        if self.live:
            self.rt.triggerNodeEventCallback(self.hook)
            self._scan("pause")
            self.session.pause()

    def resume(self):
        if self.running and not self.live:
            self.rt.triggerNodeEventCallback(self.hook)
            self.session.resume()
            self._scan("resume_baseline")

    def stop(self, reason="stop", flush=True):
        if not self.running:
            return
        try:
            if self.live and flush:
                self.rt.triggerNodeEventCallback(self.hook)
                self._scan(reason)
        finally:
            self.last_reason = reason
            try:
                if self.hook is not None:
                    self.hook.enabled = False
                    self.hook = None
                self.rt.callbacks.removeScripts(id=self.token)
            finally:
                self.callbacks.clear()
                self.pending.clear()
                try:
                    self.session.finish(reason)
                finally:
                    self.session.closed = True
                    self.session.last.clear()


def show(visible=True):
    import os
    import qtmax
    from PySide2 import QtCore, QtWidgets
    from pymxs import runtime as rt

    parent = qtmax.GetQMaxMainWindow()
    key = "J3EditRecorderWindow"
    previous = parent.findChild(QtWidgets.QDialog, key) if parent is not None else None
    if previous:
        previous.show()
        previous.raise_()
        previous.activateWindow()
        return previous

    class Window(QtWidgets.QDialog):
        def __init__(self):
            super().__init__(parent, QtCore.Qt.Tool)
            self.setObjectName(key)
            self.setAttribute(QtCore.Qt.WA_DeleteOnClose)
            self.setWindowTitle("J3  /  Edit recorder")
            qtmax.DisableMaxAcceleratorsOnFocus(self, True)
            self.setMinimumWidth(390)
            self.engine = Recorder(rt)
            self.destination = None
            self.setStyleSheet("""
                QDialog { background: #10151c; color: #e2ecf6; }
                QLabel { color: #bdcbd8; }
                QLabel#state { font-size: 15px; font-weight: bold; color: #83d4ff; }
                QLabel#caption { font-size: 11px; color: #efc080; }
                QPushButton, QLineEdit { color: #e2ecf6; padding: 7px 9px;
                    background: #141d26; border: 1px solid #344452; border-radius: 4px; }
                QPushButton:disabled, QLineEdit:disabled { color: #6f8191; background: #10151c; }
                QPushButton:hover:enabled, QLineEdit:focus { border-color: #6e9bb8; }
                QPushButton#primary:enabled { color: #72d3ff; background: rgba(56,189,248,20);
                    border-color: rgba(56,189,248,76); }
            """)
            panel = QtWidgets.QVBoxLayout(self)
            panel.setContentsMargins(16, 16, 16, 16)
            panel.setSpacing(10)

            def row():
                layout = QtWidgets.QHBoxLayout()
                panel.addLayout(layout)
                return layout

            def button(layout, label, fn):
                b = QtWidgets.QPushButton(label)
                b.setAutoDefault(False)
                b.clicked.connect(lambda: self.guard(fn))
                layout.addWidget(b)
                return b

            self.status = QtWidgets.QLabel()
            self.status.setObjectName("state")
            self.status.setWordWrap(True)
            panel.addWidget(self.status)
            self.details = QtWidgets.QLabel()
            panel.addWidget(self.details)
            choose = row()
            self.folder = button(choose, "Choose case folder…", self.choose)
            self.browse = button(choose, "Show files", self.browse_files)
            self.location = QtWidgets.QLabel("Select only the parts you want to record.")
            self.location.setWordWrap(True)
            self.location.setTextFormat(QtCore.Qt.PlainText)
            panel.addWidget(self.location)
            actions = row()
            self.begin = button(actions, "Start selection", self.start)
            self.begin.setObjectName("primary")
            self.toggle = button(actions, "Pause", self.pause)
            self.stop_button = button(actions, "Stop", self.stop)
            self.include = button(panel, "Add selected parts", self.add)
            self.note = QtWidgets.QLineEdit()
            self.note.setMaxLength(500)
            self.note.setPlaceholderText("Optional reason for this checkpoint")
            self.note.returnPressed.connect(lambda: self.guard(self.checkpoint))
            panel.addWidget(self.note)
            self.mark = button(panel, "Save checkpoint", self.checkpoint)
            self.tip = QtWidgets.QLabel("Automatic snapshots after edits. Add any new or detached pieces explicitly.")
            self.tip.setWordWrap(True)
            self.tip.setTextFormat(QtCore.Qt.PlainText)
            self.tip.setObjectName("caption")
            panel.addWidget(self.tip)
            self.timer = QtCore.QTimer(self)
            self.timer.setInterval(250)
            self.timer.timeout.connect(self.poll)
            self.refresh()

        def choose(self):
            path = QtWidgets.QFileDialog.getExistingDirectory(self, "Choose a folder for this prop")
            if path:
                self.destination = Path(path)
                self.location.setText(str(self.destination))

        def browse_files(self):
            os.startfile(str(self.engine.session.path))

        def start(self):
            self.engine.begin(self.destination, list(rt.selection))
            self.timer.start()
            self.tip.setText("Track new pieces with Add selected parts. Existing tracks stay active.")

        def add(self):
            self.engine.include(list(rt.selection))
            self.tip.setText("Selection added. Already tracked parts were skipped.")

        def pause(self):
            if self.engine.live:
                self.engine.pause()
                self.tip.setText("Paused. Resume takes a new snapshot of the tracked parts.")
            else:
                self.engine.resume()
                self.tip.setText("Resumed. The paused interval is excluded from the timer.")

        def checkpoint(self):
            self.engine.checkpoint(self.note.text().strip())
            self.note.clear()
            self.tip.setText("Checkpoint saved.")

        def stop(self):
            self.timer.stop()
            self.engine.stop()
            self.note.clear()
            self.tip.setText("Stopped. Show files opens the session folder.")

        def refresh(self):
            e = self.engine
            if e.running:
                status = "Recording" if e.live else "Paused"
                elapsed = int(e.session.seconds())
                self.status.setText(f"{status}    {elapsed//60:02d}:{elapsed%60:02d}")
                self.details.setText(f"{len(e.handles)} tracked   ·   {e.session.count} entries")
            else:
                self.status.setText("Stopped" if e.session else "Ready")
                self.details.setText("Nothing is being recorded.")
            self.begin.setEnabled(bool(self.destination) and not e.running)
            self.folder.setEnabled(not e.running)
            self.toggle.setEnabled(e.running)
            self.toggle.setText("Resume" if e.running and not e.live else "Pause")
            self.stop_button.setEnabled(e.running)
            self.browse.setEnabled(e.session is not None)
            for widget in (self.mark, self.note, self.include):
                widget.setEnabled(e.live)

        def guard(self, fn):
            try:
                fn()
            except Exception as error:
                self.tip.setText(str(error))
            self.refresh()

        def poll(self):
            if not self.engine.running:
                self.timer.stop()
                self.tip.setText("Stopped on scene change. Start a new session for the next prop.")
            else:
                try:
                    self.engine.tick(bool(QtWidgets.QApplication.mouseButtons()))
                except Exception as error:
                    self.timer.stop()
                    try:
                        self.engine.stop("capture_error", flush=False)
                    except Exception:
                        pass
                    self.tip.setText("Capture stopped. " + str(error))
            self.refresh()

        def reject(self):
            self.close()

        def closeEvent(self, event):
            self.timer.stop()
            try:
                self.engine.stop("window_closed")
            except Exception as exc:
                QtWidgets.QMessageBox.warning(self, "Final checkpoint failed", str(exc))
            event.accept()

    window = Window()
    if visible:
        window.show()
    return window


if __name__ == "__main__":
    show()
