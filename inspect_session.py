"""Check a local recording and print its saved edits. Python 3.10+."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import re
import sys
import zlib


def validate_mesh(state):
    def check_indices(faces, bound):
        for face in faces:
            if len(face) != 3 or any(type(i) is not int or i < 0 or i >= bound for i in face):
                raise ValueError("Invalid triangle indices")
    n = len(state["tri"])
    check_indices(state["tri"], len(state["xyz"]))
    for field in ("material_ids", "edge_visibility", "smoothing_groups"):
        if len(state[field]) != n:
            raise ValueError("Face count mismatch in " + field)
    for key, channel in state["channels"].items():
        if len(channel["tri"]) != n:
            raise ValueError("Face count mismatch on map " + key)
        check_indices(channel["tri"], len(channel["values"]))


def describe(diff):
    info = [f"{diff['points']} vertices", f"{diff['triangles']} triangles"]
    for flag in ("rgb", "alpha"):
        if diff[flag]:
            info.append(flag.upper())
    for name, label in (("moved_indices", "moved vertices"), ("reassigned_faces", "reassigned faces"),
                        ("rgb_corners", "changed RGB corners"), ("alpha_corners", "changed alpha corners")):
        if diff.get(name):
            info.append(f"{label} {diff[name]}")
    if "changed" in diff:
        info.append("changed " + ", ".join(diff["changed"]))
    return " | ".join(info)


def inspect(folder, emit=print):
    checked, nodes, active = set(), set(), {}
    stopped = False
    line = 0
    with (Path(folder) / "timeline.jsonl").open(encoding="utf8") as stream:
        for line, raw in enumerate(stream, 1):
            row = json.loads(raw)
            event = row["event"]
            if row["seq"] != line - 1 or stopped:
                raise ValueError(f"Unexpected sequence at line {line}")
            if line == 1 and (event != "start" or row["schema"] != "j3-edit/1"):
                raise ValueError("Unrecognized session")
            detail = ""
            if event == "include":
                nodes.update(row["nodes"])
                detail = f"{row.get('source', 'selection')} {row['nodes']}"
            elif event == "skip":
                label = "deferred object" if row.get("retry") else "skipped new object"
                detail = f"{label} {row['node']} ({row['error']})"
            elif event == "capture_error":
                detail = f"{row['error']} in {row['function']} at line {row['line']}"
                if row.get("retry"):
                    detail += " | retrying"
            elif event == "resync":
                detail = f"Sampling resumed after {row['reason']}. Intermediate edits may be missing."
            elif event in ("state", "absent"):
                node = row["node"]
                if node not in nodes or row["previous"] != active.get(str(node)):
                    raise ValueError(f"Broken state history at line {line}")
                detail = f"object {node}"
                if event == "absent":
                    del active[str(node)]
                else:
                    digest = row["state"]
                    if not re.fullmatch("[0-9a-f]{64}", digest):
                        raise ValueError(f"Invalid state reference at line {line}")
                    if digest not in checked:
                        path = Path(folder) / "states" / (digest + ".json.gz")
                        data = gzip.decompress(path.read_bytes())
                        if hashlib.sha256(data).hexdigest() != digest:
                            raise ValueError(f"State checksum mismatch at line {line}")
                        validate_mesh(json.loads(data))
                        checked.add(digest)
                    active[str(node)] = digest
                    detail += " | " + ", ".join(row["reasons"]) + " | " + describe(row["diff"])
                context = row.get("input", {})
                if "tool" in context:
                    detail += f" | tool {context['tool']} | level {context['subobject_level']}"
                if "selection" in context:
                    selection = context["selection"]
                    detail += f" | {selection['domain']} selection {selection['count']}"
                if context.get("recent_actions"):
                    detail += " | recent actions " + ", ".join(context["recent_actions"])
            elif event == "checkpoint":
                if row["states"] != active:
                    raise ValueError(f"Checkpoint mismatch at line {line}")
                detail = json.dumps(row["note"], ensure_ascii=False)
                if row.get("pending_nodes"):
                    detail += f" | pending {row['pending_nodes']}"
            elif event == "stop":
                stopped = True
                detail = row["reason"]
                if row.get("pending_nodes"):
                    detail += f" | final reads incomplete {row['pending_nodes']}"
            elif event not in ("pause", "resume") and line > 1:
                raise ValueError(f"Unexpected event at line {line}")
            emit(f"{row['seconds']:8.2f}s  {event:11} {detail}".rstrip())
    if not stopped:
        raise ValueError("Missing stop event. The recording may be in progress or interrupted.")
    emit(f"Verified {line} entries | tracked objects {len(nodes)} | unique states {len(checked)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="Directory containing timeline.jsonl")
    try:
        inspect(parser.parse_args().folder)
    except (KeyError, TypeError, ValueError, OSError, EOFError, zlib.error) as error:
        print("Recording check failed.", error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
