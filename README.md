# J3 Edit Recorder

A local 3ds Max panel for learning how a prop changes during a manual rebuild. Record the parts you choose, see where the silhouette or topology changed, and preserve pigment boundaries and hand-drawn line masks at face corners.

**Target** — 3ds Max 2024 on Windows with its bundled Python and PySide2. The panel is one file. It has no installer, account, startup script, network client or external Python dependencies.

## Record a prop

1. Save a working copy of your scene. Open **Scripting → Run Script** in Max and choose [J3_Recorder.py](J3_Recorder.py).
2. Click **Choose case folder** and pick a writable folder for this prop. Use a separate folder per case.
3. Select only the low or mid poly objects you plan to edit and click **Start selection**. Wait for **Recording**. The first state of each part is now saved. For a rebuild from scratch, start on the first blockout and leave the reference mesh unselected.
4. Model normally. Changing your selection leaves the original parts enrolled. After a detach, clone or new piece, select it and click **Add selected parts** before refining it. An attach can make the old node disappear. Make sure the receiving node is tracked.
5. At a decision you want to teach, type a short reason and press Enter or **Save checkpoint**. A blank checkpoint also works. Use a checkpoint before and after a change if both states matter.
6. Click **Stop** before opening another file. **Show files** opens the saved session. Save the finished scene separately. Keep your input, finished model and session together.

**Pause** first records any pending edits, then stops sampling and excludes that interval from elapsed time. **Resume** records the current state, so edits made while paused can appear together on resume. Use **Stop** to end collection. Closing the panel stops it. Opening, resetting or creating a scene ends the session without a final scan.

### Useful checkpoints

A few notes per prop are enough. Give the visual reason you made a change. These examples describe decisions that geometry alone cannot explain.

| Moment | Example note |
| --- | --- |
| Profile | Kept the lower bend because it changes the silhouette from the front. |
| Construction | Welded this joint so the gold rim stays continuous. |
| Ornament | Gave the corner plate thickness. The small engraving stays in the mask. |
| Pigment | Widened the gold band to read clearly at gameplay distance. |
| Lines | Darkened the seam with vertex alpha and kept the center of the panel clean. |

## What the capture means

This is a sequence of observed mesh states. It cannot replay every tool invocation or infer an artist’s intent. Closely spaced edits, slider changes and undo/redo pairs can merge into one sample or cancel each other between samples. A checkpoint forces a scan of all tracked objects and writes a note even when the geometry is unchanged.

The panel polls Max events every 250 ms and waits for a short quiet period after edits. It defers automatic snapshots while a mouse button is down. A periodic sweep checks for missed notifications one part at a time. Reads run on Max’s main thread. Large selections or slow storage can cause pauses. A single evaluated mesh over 50,000 vertices or 50,000 triangles is refused. This limit protects the editor during recording and is independent of the desired asset budget.

- The evaluated mesh includes world positions, triangle indices, visible edge flags, face material IDs, smoothing groups, object transform, object and material names, base type and modifier class names.
- An unmodified Editable Poly also includes original polygon loops. Stacks and Editable Mesh objects supply evaluated triangles. A change in triangulation can affect the reported edge changes.
- Map channel `0` stores the raw color values used for black, red, green and blue regions. Channel `-2` stores the raw vertex alpha values used for line work. Each map has its own face indices so coincident corners can retain distinct values. Missing maps stay absent.
- Camera views, screen contents, keystrokes, command histories, shader graphs, texture files, UVs and full modifier parameters are outside the capture. The recorder does not modify or save the scene.

**Privacy** — recordings contain geometry, names, timestamps and the notes you enter. Keep the case folder outside any public repository. The recorder writes only to the chosen destination. A synced folder or network share follows your own storage settings.

## Recording format and local checks

Each start creates a new folder named `J3-recordings/<date>-<time>-<id>/`.

- `timeline.jsonl` contains ordered events with UTC time, elapsed unpaused seconds, a session-local node handle when applicable and references to changed states. `absent` means a tracked node could no longer be resolved. A restored handle can reappear. A checkpoint maps currently present handles to their state hashes.
- `states/<sha256>.json.gz` contains a complete state. The hash covers the uncompressed UTF-8 JSON. Identical states in one session share a file. Position and map indices start at zero. Material IDs retain Max numbering. The low three bits of each edge flag correspond to triangle edges 1, 2 and 3.
- On unchanged triangulation, the summary counts moved world positions, reassigned triangle material IDs and changed RGB or alpha corners. Rigid transforms can move every world position. When positions stay identical and triangles change, it reports added and removed triangle edges. Vertex indices can change after rebuilding topology.

To check one completed session, run the optional reader from this repository with Python 3.10 or later. Give it the folder that contains `timeline.jsonl`.

```powershell
python inspect_session.py "path\to\session"
```

The reader checks file hashes, mesh indices, state references and session completion. A missing stop event may mean the session is still active or was interrupted. A successful check confirms the stored data is internally consistent. Always review the final model separately.

## Development

```powershell
python -m unittest discover -s tests
& "$env:ProgramFiles\Autodesk\3ds Max 2024\3dsmaxbatch.exe" (Resolve-Path .\tests\max_smoke.py).Path -listenerlog "$PWD\max-smoke.log"
```

The second command requires Max. Use a fresh, empty batch process only. The test creates disposable synthetic objects, uses undo and redo, and resets its test scene. Check the listener log for the final test result.

Autodesk documents the [node event system](https://help.autodesk.com/cloudhelp/2024/ENU/MAXScript-Help/files/MAXScript-Tools-and-Interaction/Change-Handlers-and-Callbacks/GUID-7C91D285-5683-4606-9F7C-B8D3A7CA508B.html), [Python callbacks](https://help.autodesk.com/cloudhelp/2024/ENU/MAXDEV-Python/files/using_pymxs/MAXDEV_Python_using_pymxs_pymxs_registering_callbacks_html.html) and [3ds Max Batch](https://help.autodesk.com/cloudhelp/2024/ENU/3DSMax-Batch/files/GUID-48A78515-C24B-4E46-AC5F-884FBCF40D59.htm).
