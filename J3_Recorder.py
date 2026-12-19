"""J3 Edit Recorder for 3ds Max 2024. Run this file from Scripting > Run Script.

Track the initial selection and, if enabled, new geometry in this scene.
All writes go to the chosen folder. No scene edits or persistent callbacks.
"""
from collections import deque
import gzip
import hashlib
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
import time
import uuid

VERSION = "1.2.0"
SCHEMA = "j3-edit/1"
LIMIT = 50000
BUFFER_BYTES = 32 * 1024 * 1024
BUFFER_ENTRIES = 2000
READ_ERRORS = (RuntimeError, ValueError, AttributeError, TypeError, LookupError, ArithmeticError, OSError,
               ReferenceError, SystemError)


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

    def __init__(self, destination, host, clock=time.monotonic, **settings):
        self.clock = clock
        self.start = clock()
        self.paused_at = None
        self.breaks = 0
        self.count = 0
        self.last = {}
        self.hashes = {}
        self.closed = False
        self.outbox = deque()
        self.queued_bytes = 0
        self.offset = 0
        self.retry_at = 0
        self.write_error = None
        self.saved = set()
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.path = Path(destination) / "J3-recordings" / (stamp + "-" + uuid.uuid4().hex[:8])
        self.path.mkdir(parents=True, exist_ok=False)
        (self.path / "states").mkdir()
        (self.path / "timeline.jsonl").touch(exist_ok=False)
        self.log("start", schema=SCHEMA, recorder=VERSION, host=host, **settings)
        if self.write_error:
            raise self.write_error

    def seconds(self):
        t = self.clock() if self.paused_at is None else self.paused_at
        return round(t - self.start - self.breaks, 3)

    @property
    def full(self):
        return self.queued_bytes >= BUFFER_BYTES or len(self.outbox) >= BUFFER_ENTRIES

    def _persist(self, line, digest, payload):
        # A partial gzip must never be mistaken for a completed state on retry.
        if payload and digest not in self.saved:
            path = self.path / "states" / (digest + ".json.gz")
            temp = path.with_suffix(".tmp")
            if temp.write_bytes(payload) != len(payload):
                raise OSError("Incomplete geometry write")
            temp.replace(path)
            self.saved.add(digest)

        # The last append might have failed after writing some or all bytes.
        # Finish only our own matching prefix. Never truncate an unrelated edit.
        with (self.path / "timeline.jsonl").open("r+b") as stream:
            extra = stream.seek(0, 2) - self.offset
            if not 0 <= extra <= len(line):
                raise OSError("Timeline length changed outside the recorder")
            if extra:
                stream.seek(self.offset)
                if stream.read(extra) != line[:extra]:
                    raise OSError("Timeline changed outside the recorder")
                stream.seek(self.offset + extra)
            if stream.write(line[extra:]) != len(line) - extra:
                raise OSError("Incomplete timeline write")
        self.offset += len(line)

    def drain(self, force=False):
        if not self.outbox or (not force and time.monotonic() < self.retry_at):
            return
        deadline = time.monotonic() + 0.025
        while self.outbox:
            line, digest, payload = self.outbox[0]
            try:
                self._persist(line, digest, payload)
            except OSError as error:
                self.write_error = error.with_traceback(None)
                self.retry_at = time.monotonic() + 2.0
                return
            self.write_error = None
            self.retry_at = 0
            self.outbox.popleft()
            self.queued_bytes -= len(line) + len(payload)
            if not force and time.monotonic() >= deadline:
                return

    def log(self, event, *, payload=b"", **fields):
        if self.closed:
            raise RuntimeError("Session closed")
        row = dict(event=event, seq=self.count, utc=utc(), seconds=self.seconds(), **fields)
        line = encode(row) + b"\n"
        self.outbox.append((line, fields.get("state"), payload))
        self.queued_bytes += len(line) + len(payload)
        self.count += 1
        if len(self.outbox) == 1:
            self.drain()

    def record(self, node, state, reasons, context=None):
        if self.paused_at is not None or self.closed:
            return False
        extra = {"input": context} if context else {}
        if state is None:
            if node in self.last:
                self.log("absent", node=node, previous=self.hashes[node], reasons=sorted(reasons), **extra)
                del self.last[node], self.hashes[node]
                return True
            return False
        raw = encode(state)
        digest = hashlib.sha256(raw).hexdigest()
        if self.hashes.get(node) == digest:
            return False
        payload = b"" if digest in self.saved else gzip.compress(raw, compresslevel=2, mtime=0)
        self.log("state", payload=payload, node=node, previous=self.hashes.get(node), state=digest,
                 reasons=sorted(reasons), diff=summary(self.last.get(node), state), **extra)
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

    def finish(self, reason, **details):
        if not self.closed:
            self.log("stop", reason=reason, **details)
            self.closed = True
            self.last.clear()
            self.drain(force=True)


def vec(value):
    point = [float(value.x), float(value.y), float(value.z)]
    if not all(map(math.isfinite, point)):
        raise ValueError("Non-finite mesh coordinate")
    return point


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


def read_polygons(poly, obj):
    """Dead face slots can still be counted after a poly edit or Undo."""
    loops, missing = [], []
    for i in range(1, int(poly.getNumFaces(obj)) + 1):
        corners = poly.getFaceVerts(obj, i)
        if corners is None:
            missing.append(i - 1)
            continue
        loops.append([int(v) - 1 for v in corners])
    result = {"polygons": loops}
    if missing:
        result["omitted_polygon_slots"] = missing
    return result


class DenseMesh(ValueError):
    """A reference object too large for the low/mid poly recorder."""


def snapshot(rt, obj, limit=LIMIT):
    """Read an evaluated temporary TriMesh. Never collapse the artist's stack."""
    mesh = rt.snapshotAsMesh(obj)
    if mesh is None:
        raise RuntimeError("Mesh evaluation is not ready")
    try:
        nv, nf = int(mesh.numverts), int(mesh.numfaces)
        if max(nv, nf) > limit:
            raise DenseMesh("Dense mesh. Track the low/mid rebuild instead of its guide.")
        vertex, face, mat, visible = rt.getVert, rt.getFace, rt.getFaceMatID, rt.getEdgeVis
        ids = range(1, nf + 1)
        triangles = [triangle(face(mesh, i)) for i in ids]
        if any(index < 0 or index >= nv for row in triangles for index in row):
            raise ValueError("Incomplete triangle indices")
        maps = {}
        for channel in (0, -2):
            data = read_channel(rt.meshop, mesh, channel, nf)
            if data:
                maps[str(channel)] = data
        tm = obj.objectTransform
        modifiers = obj.modifiers
        result = {
            "name": str(obj.name),
            "base": str(rt.classOf(obj.baseObject)),
            "modifier_classes": [] if modifiers is None else [str(rt.classOf(m)) for m in modifiers],
            "material": str(obj.material.name) if obj.material is not None else None,
            "object_tm": [vec(tm.row1), vec(tm.row2), vec(tm.row3), vec(tm.row4)],
            "xyz": [vec(vertex(mesh, i)) for i in range(1, nv + 1)],
            "tri": triangles,
            "edge_visibility": [sum(int(visible(mesh, i, k)) << (k-1) for k in (1, 2, 3)) for i in ids],
            "material_ids": [int(mat(mesh, i)) for i in ids],
            "smoothing_groups": [int(rt.getFaceSmoothGroup(mesh, i)) for i in ids],
            "channels": maps,
        }
        if result["base"].lower() == "editable_poly" and not result["modifier_classes"]:
            try:
                result.update(read_polygons(rt.polyOp, obj))
            except READ_ERRORS as error:
                # Keep evaluated triangles and corner masks during stack changes.
                result["polygon_read_error"] = type(error).__name__
        return result
    finally:
        rt.delete(mesh)


# Store only a fixed vocabulary of modelling operations. Max can return
# arbitrary macro names, file names and localized labels in notifications.
ACTIONS = re.compile(
    r"\b(extrude|bevel|chamfer|inset|bridge|weld|cut|slice|loop|ring|connect|"
    r"attach|detach|clone|mirror|symmetry|collapse|delete|remove|paint|"
    r"relax|smooth|tessellate|cap|align|move|rotate|scale|flip|split|"
    r"triangulate|quadrify|grow|shrink|subdivide|transform|shell)\b", re.I)
TOOLS = {"move", "select", "rotate", "uscale", "nuscale", "squash", "create", "modify"}


def action_tag(raw):
    match = ACTIONS.search(str(raw).replace("_", " "))
    return match.group(1).lower() if match else None


def input_mode(rt):
    tool = str(rt.toolMode.commandMode).lstrip("#").lower()
    return {"tool": tool if tool in TOOLS else "other",
            "subobject_level": int(rt.subObjectLevel or 0)}


def components(rt, node, level):
    """Zero-based indices on an unmodified, editable base, when available."""
    if not level or len(node.modifiers):
        return None
    kind = str(rt.classOf(node.baseObject)).lower()
    if kind == "editable_poly":
        ops = rt.polyOp
        levels = ("", "Vert", "Edge", "Edge", "Face", "Face")
    elif kind == "editable_mesh":
        ops = rt
        levels = ("", "Vert", "Edge", "Face", "Face", "Face")
    else:
        return None
    if not 0 < level < len(levels):
        return None
    domain = levels[level]
    selected = getattr(ops, "get" + domain + "Selection")(node)
    result = {"domain": domain.lower(), "count": int(selected.numberSet)}
    if result["count"] <= 256 and selected.count <= 8192:
        result["indices"] = [i for i, flag in enumerate(selected) if flag]
    return result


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
        self.follow_new = self.capture_input = False
        self.ignored = set()
        self.new = set()
        self.actions = {}
        self.retry = {}
        self.too_dense = set()
        self.poll_error = None
        self.overflow = False
        self.first_change = None

    @property
    def unsaved(self):
        return len(self.session.outbox) if self.session else 0

    @property
    def skipped(self):
        return len(self.retry) + len(self.too_dense)

    def _defer(self, handle, error):
        # One log entry per outage. Do not mark the last good mesh deleted.
        if handle not in self.retry:
            self.session.log("skip", node=handle, error=type(error).__name__,
                             retry=True, phase="snapshot" if handle in self.handles else "baseline")
        self.retry[handle] = time.monotonic() + 2.0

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

    def begin(self, path, objects, follow_new=False, capture_input=True):
        if self.running:
            raise RuntimeError("Already recording")
        if self.unsaved:
            raise RuntimeError("Waiting for the previous recording to finish saving.")
        ids = set() if follow_new and not objects else self._selection(objects)
        rt = self.rt
        self.follow_new, self.capture_input = follow_new, capture_input
        self.ignored = {int(rt.getHandleByAnim(o)) for o in rt.objects} if follow_new else set()
        self.new.clear()
        self.actions.clear()
        self.retry.clear()
        self.too_dense.clear()
        self.handles.clear()
        self.pending.clear()
        self.sweep.clear()
        self.last_reason = ""
        self.poll_error = self.first_change = None
        self.overflow = False
        self.session = Session(path, str(rt.maxVersion()), follow_new=follow_new,
                               capture_input=capture_input)
        try:
            if ids:
                self._include(ids)
            self.hook = rt.nodeEventCallback(polling=True, all=self._event)
            if follow_new:
                self._register("nodeCreated")
            if capture_input:
                self._register("actionItemExecutionStarted")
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
            if event == "nodeCreated":
                try:
                    obj = self.rt.callbacks.notificationParam()
                    if obj is not None:
                        self._created(int(self.rt.getHandleByAnim(obj)))
                except READ_ERRORS:
                    pass  # The added event can resolve the handle after construction.
            elif event == "actionItemExecutionStarted":
                if self.live and not self.capturing:
                    try:
                        self._action(self.rt.callbacks.notificationParam())
                    except READ_ERRORS:
                        pass
            elif event not in ("sceneUndo", "sceneRedo"):
                self.stop(event, flush=False)
            elif self.live:
                # A Max undo can concern an unrelated object. Only persist it
                # if a tracked object actually changed at the next sample.
                self.mark(self.handles, event)
        self.callbacks.append(notify)
        self.rt.callbacks.addScript(self.rt.name(event), notify, id=self.token)

    def _created(self, handle):
        if not self.live:
            self.ignored.add(handle)
        elif handle not in self.ignored and handle not in self.handles:
            self.new.add(handle)

    def _follow(self, single=False):
        # Do not inspect partially constructed objects inside a Max callback.
        while self.new and not self.session.full:
            handle = self.new.pop()
            if handle in self.handles or handle in self.ignored:
                continue
            try:
                obj = self.rt.getAnimByHandle(handle)
                if (obj is None or not self.rt.isValidNode(obj)
                        or self.rt.superClassOf(obj) != self.rt.GeometryClass):
                    self.retry.pop(handle, None)
                    continue
                state = snapshot(self.rt, obj)
            except DenseMesh as error:
                self.ignored.add(handle)
                self.retry.pop(handle, None)
                self.too_dense.add(handle)
                self.session.log("skip", node=handle, error=type(error).__name__)
            except READ_ERRORS as error:
                self._defer(handle, error)
            else:
                self._enroll({handle: state}, source="new_geometry")
            if single:
                break

    def _action(self, params):
        # Keep recognized action hints in memory only until the next sample.
        try:
            tag = action_tag(params[0]) if params is not None else None
            if tag:
                for obj in self.rt.selection:
                    handle = int(self.rt.getHandleByAnim(obj))
                    if handle in self.handles:
                        history = self.actions.setdefault(handle, [])
                        history.append((time.monotonic(), tag))
                        del history[:-8]
        except READ_ERRORS:
            return

    def _context(self, handle, node):
        if not self.capture_input:
            return None
        now = time.monotonic()
        hints = [tag for t, tag in self.actions.pop(handle, []) if now - t <= 8]
        context = {"recent_actions": hints} if hints else {}
        try:
            if node is not None and self.rt.isValidNode(node) and node.isSelected:
                context.update(input_mode(self.rt))
                selected = components(self.rt, node, context["subobject_level"])
                if selected:
                    context["selection"] = selected
        except READ_ERRORS:
            pass  # Some modifiers expose no readable component selection.
        return context

    def _include(self, ids, source="selection"):
        ids = ids - self.handles
        if not ids:
            raise ValueError("Selection is already tracked")
        # Enroll first so a single incomplete baseline can be retried even
        # when automatic inclusion of new objects is switched off.
        self._track(ids, source)
        self.mark(ids, "baseline")
        self._scan(complete=True)

    def _track(self, ids, source):
        self.session.log("include", nodes=sorted(ids), source=source)
        self.handles.update(ids)
        self.new.difference_update(ids)
        self.too_dense.difference_update(ids)

    def _enroll(self, states, source):
        self._track(set(states), source)
        for k, state in states.items():
            self.retry.pop(k, None)
            self.session.record(k, state, {"baseline"})

    def include(self, objects):
        if not self.live:
            raise RuntimeError("Start or resume first")
        self._check_storage()
        self._include(self._selection(objects))

    def mark(self, handles, reason):
        for k in handles:
            if k in self.handles:
                self.pending.setdefault(k, set()).add(reason)
                self.last_change = time.monotonic()
                if self.first_change is None:
                    self.first_change = self.last_change

    def _event(self, event, handles):
        if self.running and not self.capturing and handles is not None:
            name = str(event).lstrip("#")
            if self.too_dense and name.lower() == "deleted":
                self.too_dense.difference_update(int(k) for k in handles)
            if self.follow_new and name.lower() == "added":
                for handle in handles:
                    self._created(int(handle))
            if self.live and name.lower() not in ("selectionchanged", "subobjectselectionchanged",
                                    "wirecolorchanged", "hidechanged", "freezechanged"):
                self.mark((int(k) for k in handles), name)

    def _poll_transforms(self):
        # A transform can change without a NodeEvent notification in batch mode.
        for handle in self.handles - self.pending.keys() - self.retry.keys():
            try:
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
            except READ_ERRORS as error:
                self._defer(handle, error)

    def _scan(self, reason=None, only=None, complete=False):
        if not self.live or self.capturing:
            return
        self.capturing = True
        try:
            deadline = time.monotonic() + 0.035
            if reason:
                self.mark(self.handles, reason)
                self.new.update(self.retry.keys() - self.handles)
                self._follow()
                self.sweep.clear()
                self.last_scan = time.monotonic()
            # Restore newly returned objects first, even on a large scene undo.
            work = sorted(self.pending.items(), key=lambda item: item[0] in self.session.last)
            for handle, reasons in work:
                if self.session.full:
                    self.overflow = True
                    break
                if only is not None and handle != only:
                    continue
                try:
                    node = self.rt.getAnimByHandle(handle)
                    state = None
                    if node is not None and self.rt.isValidNode(node):
                        state = snapshot(self.rt, node)
                except READ_ERRORS as error:
                    self._defer(handle, error)
                else:
                    self.session.record(handle, state, reasons, self._context(handle, node))
                    self.retry.pop(handle, None)
                self.pending.pop(handle)
                # Share a multi-part edit over several ticks. Explicit saves
                # always flush the complete selection.
                if not complete and reason is None and time.monotonic() >= deadline:
                    break
            if not self.pending:
                self.first_change = None
        finally:
            self.capturing = False

    def _pump(self):
        try:
            self.rt.triggerNodeEventCallback(self.hook)
        except READ_ERRORS as error:
            # Polling transforms and periodic geometry checks can still run.
            if self.poll_error is None:
                self.session.log("capture_error", error=type(error).__name__,
                                 function="triggerNodeEventCallback", line=0, retry=True)
            self.poll_error = type(error).__name__
        else:
            if self.poll_error:
                self.mark(self.handles, "poll_recovered")
                self.poll_error = None

    def _check_storage(self):
        if self.session.full:
            self.session.drain(force=True)
            if self.session.full:
                self.overflow = True
                raise RuntimeError("Recording buffer full. Restore access to the case folder.")

    def _flush(self, reason):
        """Explicit actions must scan all parts or leave capture live for retry."""
        self._check_storage()
        self._pump()
        self._resync()
        self._scan(reason)
        if self.pending or self.new:
            self._check_storage()
            raise RuntimeError("Still sampling parts. Try the action again.")

    def _resync(self):
        if self.overflow:
            self.session.log("resync", reason="buffer_full")
            self.mark(self.handles, "resync")
            self.overflow = False

    def tick(self, mouse_down=False):
        if self.capturing or self.session is None:
            return
        self.session.drain()
        if not self.live:
            return
        if self.session.full:
            self.overflow = True
            return
        self._pump()
        if mouse_down:
            return
        self._resync()
        now = time.monotonic()
        for handle, at in self.retry.items():
            if now >= at:
                if handle in self.handles:
                    self.pending.setdefault(handle, set()).add("retry")
                else:
                    self.new.add(handle)
        if self.new:
            self._follow(single=True)
        self._poll_transforms()
        now = time.monotonic()
        if self.pending and (now - self.last_change >= 0.35 or
                             (self.first_change is not None and now - self.first_change >= 2)):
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
        self._flush("checkpoint")
        self.session.log("checkpoint", note=text, states=dict(self.session.hashes),
                         pending_nodes=sorted(self.retry))

    def pause(self):
        if self.live:
            self._flush("pause")
            self.actions.clear()
            self.session.pause()

    def resume(self):
        if self.running and not self.live:
            self._check_storage()
            self._pump()
            self.session.resume()
            self._scan("resume_baseline")

    def stop(self, reason="stop", flush=True):
        if not self.running:
            return
        if self.live and flush:
            self._flush(reason)
        pending = sorted(set(self.retry).union(self.pending, self.new))
        try:
            self.last_reason = reason
            if self.hook is not None:
                self.hook.enabled = False
                self.hook = None
        finally:
            try:
                self.rt.callbacks.removeScripts(id=self.token)
            finally:
                self.callbacks.clear()
                self.actions.clear()
                self.new.clear()
                self.ignored.clear()
                self.pending.clear()
                try:
                    self.session.finish(reason, pending_nodes=pending)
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
        previous.tiny = False
        previous.refresh()
        previous.show()
        previous.raise_()
        previous.activateWindow()
        return previous

    class Window(QtWidgets.QDialog):
        def __init__(self):
            super().__init__(parent, QtCore.Qt.Tool | QtCore.Qt.FramelessWindowHint)
            self.setObjectName(key)
            self.setAttribute(QtCore.Qt.WA_DeleteOnClose)
            self.setWindowTitle("J3 Edit Recorder " + VERSION)
            self.engine = Recorder(rt)
            self.destination = None
            self.drag = None
            self.tiny = False
            self.tick_error = ""
            self.next_tick = 0
            self.setToolTip("Drag to move. Click REC to hide or restore the controls.")
            self.setStyleSheet("""
                QDialog { background: #161c23; border: 1px solid #3b4956; }
                QLabel, QCheckBox { color: #d8e5ef; }
                QLabel#state { font-weight: bold; padding: 0 5px; }
                QLabel#caption { font-size: 11px; color: #e7c189; }
                QPushButton, QLineEdit { color: #e1eaf2; padding: 4px 7px;
                    background: #222d39; border: 1px solid #344452; border-radius: 3px; }
                QPushButton:disabled { color: #6f8191; background: #171f27; }
                QPushButton:hover:enabled, QLineEdit:focus { border-color: #83b8dd; }
                QPushButton#primary:enabled { color: #83d4ff; border-color: #4583a3; }
            """)
            panel = QtWidgets.QVBoxLayout(self)
            panel.setContentsMargins(4, 4, 4, 4)
            panel.setSpacing(4)
            panel.setSizeConstraint(QtWidgets.QLayout.SetFixedSize)

            def row(container):
                layout = QtWidgets.QHBoxLayout()
                layout.setSpacing(4)
                container.addLayout(layout)
                return layout

            def block():
                widget = QtWidgets.QWidget()
                layout = QtWidgets.QVBoxLayout(widget)
                layout.setContentsMargins(6, 4, 6, 6)
                layout.setSpacing(7)
                panel.addWidget(widget)
                return widget, layout

            def button(layout, label, fn, tip=""):
                b = QtWidgets.QPushButton(label)
                b.setAutoDefault(False)
                b.setFocusPolicy(QtCore.Qt.NoFocus)
                b.clicked.connect(lambda: self.guard(fn))
                b.setToolTip(tip)
                layout.addWidget(b)
                return b

            strip = row(panel)
            self.status = QtWidgets.QLabel()
            self.status.setObjectName("state")
            self.status.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents)
            strip.addWidget(self.status, 1)
            self.write = button(strip, "Note", self.edit_note, "Optional decision or checkpoint")
            self.toggle = button(strip, "Pause", self.pause)
            self.stop_button = button(strip, "Stop", self.stop)
            self.more = button(strip, "…", self.details_toggle, "Parts, recording status and files")
            self.close_button = button(strip, "×", self.close, "Close recorder")

            self.editor, edit = block()
            entry = row(edit)
            self.note = QtWidgets.QLineEdit()
            self.note.setMaxLength(500)
            self.note.setPlaceholderText("Why this change?  Enter saves · Esc cancels")
            self.note.setMinimumWidth(248)
            qtmax.DisableMaxAcceleratorsOnFocus(self.note, True)
            self.note.returnPressed.connect(lambda: self.guard(self.checkpoint))
            entry.addWidget(self.note)
            self.mark = button(entry, "Save", self.checkpoint)
            tags = row(edit)
            for tag in ("Profile", "Topology", "Pigment", "Lines", "Detail"):
                button(tags, tag, lambda t=tag: self.checkpoint(t), "Save this label and any text")
            self.editor.hide()

            self.setup, options = block()
            self.setup.setFixedWidth(360)
            self.details = QtWidgets.QLabel()
            self.details.setWordWrap(True)
            options.addWidget(self.details)
            self.warning = QtWidgets.QLabel()
            self.warning.setWordWrap(True)
            self.warning.setTextFormat(QtCore.Qt.PlainText)
            self.warning.setStyleSheet("color: #efc080")
            options.addWidget(self.warning)
            self.location = QtWidgets.QLabel("Choose a folder for this prop.")
            self.location.setWordWrap(True)
            self.location.setTextFormat(QtCore.Qt.PlainText)
            options.addWidget(self.location)
            storage = row(options)
            self.folder = button(storage, "Choose folder…", self.choose)
            self.browse = button(storage, "Show files", self.browse_files)
            self.follow = QtWidgets.QCheckBox("Include all new geometry, including imports")
            self.inputs = QtWidgets.QCheckBox("Include Max tool and selection context")
            for checkbox in (self.follow, self.inputs):
                checkbox.setChecked(True)
                options.addWidget(checkbox)
            self.begin = button(options, "Start recording", self.start)
            self.begin.setObjectName("primary")
            self.include = button(options, "Add selected parts", self.add)
            self.tip = QtWidgets.QLabel()
            self.tip.setWordWrap(True)
            self.tip.setTextFormat(QtCore.Qt.PlainText)
            self.tip.setObjectName("caption")
            options.addWidget(self.tip)
            if rt.maxFilePath:
                self.set_folder(Path(str(rt.maxFilePath)))
            self.timer = QtCore.QTimer(self)
            self.feedback = QtCore.QTimer(self)
            self.feedback.setSingleShot(True)
            self.feedback.timeout.connect(self.reset_note_button)
            self.timer.setInterval(250)
            self.timer.timeout.connect(self.poll)
            self.refresh()

        def set_folder(self, path):
            self.destination = path
            self.location.setText(str(path))

        def choose(self):
            path = QtWidgets.QFileDialog.getExistingDirectory(self, "Choose a folder for this prop")
            if path:
                self.set_folder(Path(path))

        def browse_files(self):
            os.startfile(str(self.engine.session.path))

        def start(self):
            self.engine.begin(self.destination, list(rt.selection), self.follow.isChecked(),
                              self.inputs.isChecked())
            self.tick_error = ""
            self.next_tick = 0
            self.timer.start()
            self.tiny = False
            self.reset_note_button()
            self.tip.clear()
            self.setup.hide()
            self.refresh()
            self.return_focus()

        def add(self):
            self.engine.include(list(rt.selection))
            self.tip.setText("Selection added.")

        def pause(self):
            if self.engine.live:
                self.engine.pause()
            else:
                self.engine.resume()
            self.return_focus()

        def return_focus(self):
            if visible and parent is not None:
                parent.activateWindow()

        def details_toggle(self):
            self.setup.setVisible(self.setup.isHidden())

        def edit_note(self):
            if self.editor.isHidden():
                self.feedback.stop()
                self.write.setText("Cancel")
                self.editor.show()
                self.fit()
                self.activateWindow()
                self.note.setFocus()
            else:
                self.cancel_note()

        def cancel_note(self):
            self.editor.hide()
            self.note.clear()
            self.reset_note_button()
            self.fit()
            self.return_focus()

        def checkpoint(self, label=""):
            text = self.note.text().strip()
            self.engine.checkpoint(" · ".join(v for v in (label, text) if v))
            self.cancel_note()
            self.write.setText("Queued" if self.engine.unsaved else "Saved")
            self.feedback.start(1100)

        def reset_note_button(self):
            self.feedback.stop()
            self.write.setText("Note")

        def stop(self):
            if not self.editor.isHidden() and self.note.text().strip():
                self.checkpoint()
            self.engine.stop()
            if self.engine.unsaved:
                self.timer.start()
            else:
                self.timer.stop()
            self.cancel_note()
            self.setup.show()
            if self.engine.retry:
                self.tip.setText(f"Final read pending for {len(self.engine.retry)} part(s). "
                                 "Kept the last readable states. Save your Max scene separately.")
            else:
                self.tip.setText("Show files opens the session folder.")
            self.refresh()

        def refresh(self):
            e = self.engine
            warnings = []
            if e.unsaved:
                warnings.append(f"{e.unsaved} entries in memory. Retrying automatically. "
                                "Keep Max open and restore access to the case folder.")
                if e.session.full:
                    warnings.append("Buffer full. Sampling suspended until space is available.")
                if e.session.write_error:
                    warnings.append(str(e.session.write_error))
            if e.running and e.poll_error:
                warnings.append("Max events unavailable. Still checking meshes and retrying.")
            if e.running and self.tick_error:
                warnings.append(self.tick_error)
            self.warning.setText(" ".join(warnings))
            self.warning.setVisible(bool(warnings))
            if e.running:
                n = len(e.session.last)
                state = "● REC" if e.live else "Paused"
                if e.session.full or self.tick_error:
                    state = "WAIT"
                elif e.unsaved:
                    state = "REC · RAM" if e.live else "Paused · RAM"
                warning = "  !" if e.skipped or warnings else ""
                self.status.setText(f"{state}  {n}{warning}")
                self.status.setStyleSheet("color: #ff9386" if e.live and not warnings else "color: #efc080")
                if not self.setup.isHidden():
                    elapsed = int(e.session.seconds())
                    skipped = f" · {len(e.retry)} retrying" if e.retry else ""
                    if e.too_dense:
                        skipped += f" · {len(e.too_dense)} too dense"
                    self.details.setText(f"{elapsed//60:02d}:{elapsed%60:02d} · {n} parts · "
                                         f"{e.session.count} entries{skipped}")
            else:
                self.setup.show()
                self.editor.hide()
                self.status.setStyleSheet("color: #83d4ff")
                self.status.setText("J3  /  Stopped" if e.session else "J3  /  Edit recorder  " + VERSION)
                if e.unsaved:
                    self.status.setText("J3  /  Unsaved  !")
                self.details.setText("Select the parts to track. For a rebuild, select nothing "
                                     "and start with new geometry enabled.")
            for widget in (self.toggle, self.more, self.stop_button, self.write, self.include):
                widget.setVisible(e.running and not self.tiny)
            for widget in (self.close_button, self.begin, self.folder, self.follow, self.inputs):
                widget.setVisible(not e.running)
            self.begin.setEnabled(bool(self.destination) and not e.unsaved)
            self.toggle.setText("Resume" if e.running and not e.live else "Pause")
            self.toggle.setEnabled(self.editor.isHidden())
            self.browse.setEnabled(e.session is not None)
            self.write.setEnabled(e.live)
            self.include.setEnabled(e.live)
            self.tip.setVisible(bool(self.tip.text()))
            self.fit()

        def fit(self):
            self.layout().activate()
            if self.isVisible():
                # Keep the expanded editor on-screen near the right/bottom edge.
                area = self.screen().availableGeometry()
                x = max(area.left(), min(self.x(), area.right() - self.width() + 1))
                y = max(area.top(), min(self.y(), area.bottom() - self.height() + 1))
                if (x, y) != (self.x(), self.y()):
                    self.move(x, y)

        def mousePressEvent(self, event):
            if event.button() == QtCore.Qt.LeftButton:
                self.drag = event.globalPos() - self.pos()
                self.pressed = event.globalPos()
                event.accept()

        def mouseMoveEvent(self, event):
            if self.drag is not None:
                self.move(event.globalPos() - self.drag)
                event.accept()

        def mouseReleaseEvent(self, event):
            if (self.drag is not None and self.engine.running and self.editor.isHidden()
                    and self.status.geometry().contains(event.pos())
                    and (event.globalPos() - self.pressed).manhattanLength() < 4):
                self.tiny = not self.tiny
                self.setup.hide()
                self.refresh()
                self.return_focus()
            self.drag = None
            self.fit()

        def guard(self, fn):
            try:
                fn()
            except Exception as error:
                self.setup.show()
                self.tip.setText(str(error))
            self.refresh()

        def poll(self):
            e = self.engine
            if e.session is None or time.monotonic() < self.next_tick:
                return
            previous_counts = (len(e.session.last), e.skipped, e.unsaved, e.poll_error, self.tick_error)
            try:
                e.tick(bool(QtWidgets.QApplication.mouseButtons()))
                self.tick_error = ""
            except Exception as error:
                # A host error on one timer tick must not tear down the callbacks.
                # Report the first failure in a run, then retry at a lower rate.
                if not self.tick_error:
                    trace = error.__traceback__
                    while trace and trace.tb_next:
                        trace = trace.tb_next
                    where = trace.tb_frame.f_code.co_name if trace else "unknown"
                    line = trace.tb_lineno if trace else 0
                    self.tick_error = f"Retrying {type(error).__name__} in {where} at line {line}."
                    self.setup.show()
                    if e.running:
                        try:
                            e.session.log("capture_error", error=type(error).__name__,
                                          function=where, line=line, retry=True)
                        except Exception:
                            pass
                self.next_tick = time.monotonic() + 2.0
            if not e.running:
                if not e.unsaved:
                    self.timer.stop()
                if e.last_reason in ("systemPreNew", "systemPreReset", "filePreOpen"):
                    self.note.clear()
                    self.destination = None
                    self.location.setText("Choose a folder for the next prop.")
                    self.tip.setText("Stopped on scene change.")
            if (not e.running or not self.setup.isHidden() or
                    previous_counts != (len(e.session.last), e.skipped, e.unsaved, e.poll_error, self.tick_error)):
                self.refresh()

        def reject(self):
            if not self.editor.isHidden():
                self.cancel_note()
                self.refresh()
            elif self.engine.running:
                # Escape is routinely used to end modeling commands.
                self.setup.hide()
                self.return_focus()
            elif not self.engine.unsaved:
                self.close()

        def confirm_discard(self):
            self.refresh()
            self.timer.start()
            result = QtWidgets.QMessageBox.question(
                self, "Recording still in memory",
                "Close and discard unsaved recording entries? Choose No to keep retrying.",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No, QtWidgets.QMessageBox.No)
            return result == QtWidgets.QMessageBox.Yes

        def closeEvent(self, event):
            e = self.engine
            try:
                if e.unsaved:
                    e.session.drain(force=True)
                discard = bool(e.unsaved)
                if discard and not self.confirm_discard():
                    event.ignore()
                    return
                e.stop("window_closed", flush=not discard)
                if e.unsaved and not discard and not self.confirm_discard():
                    event.ignore()
                    return
            except Exception as exc:
                self.setup.show()
                self.tip.setText("Final checkpoint failed. " + str(exc))
                self.refresh()
                event.ignore()
                return
            self.setObjectName("")
            self.timer.stop()
            event.accept()

    window = Window()
    if visible:
        window.show()
        if parent is not None:
            area = parent.frameGeometry().intersected(parent.screen().availableGeometry())
            if area.isValid():
                window.move(area.right() - window.width() - 12, area.top() + 94)
                window.fit()
    return window


if __name__ == "__main__":
    show()
