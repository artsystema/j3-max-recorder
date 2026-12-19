# J3 Edit Recorder

A local 3ds Max panel for learning how a prop changes during a manual rebuild. Record the parts you choose, see where the silhouette or topology changed, and preserve pigment boundaries and hand-drawn line masks at face corners.

**Target** — 3ds Max 2024 on Windows with its bundled Python and PySide2. The panel is one file. It has no installer, account, startup script, network client or external Python dependencies.

## Update or resume an edit

Save the Max scene. If the old recorder is still active, click **Stop** when convenient and wait for any unsaved entries. Close the old panel with **×**. Select your current work, leaving existing guides unselected. Run the new `J3_Recorder.py` via **Scripting → Run Script**. Check for **1.2.0**, choose the same case folder and click **Start recording**. Keep all session folders together. Each start saves a fresh baseline. You can keep the scene open throughout.

A timeline refers to geometry files in the adjacent `states` folder. A stop with reason `capture_error` ends the timeline. Edits during the gap cannot be replayed. Save the Max file separately.

## When a warning appears

Click the badge to expand it and **…** for details. You can keep the scene open.

| Display | What to do |
| --- | --- |
| **REC !** | A mesh or Max event was unavailable, or a new object exceeded the size limit. The recorder continues with readable parts. It skips deleted polygon slots and retries temporary failures. |
| **REC · RAM** or **Queued** | Keep Max open. Check the recording folder, permissions and free space. Entries are waiting in memory. Saving retries automatically. |
| **WAIT** | Let the recorder catch up before making more changes. Open **…** to see whether a timer error or a full buffer is delaying capture. |
| **Unsaved !** after Stop | Leave the panel open until it shows **Stopped**. If asked to discard entries, choose **No** to keep retrying. |

For a temporary write failure, the recorder retains ordered entries in memory and retries about every two seconds. At 32 MiB of queued data or 2,000 entries it suspends sampling. Once space is available it checks the live geometry again and records a `resync` event. Intermediate operations during a suspension can be lost. RAM entries cannot survive a Max crash or forced exit. Use a writable local folder for long sessions.

## Record a prop

![Recording strip with Note, Pause, Stop and details](docs/strip.png)  →  ![Collapsed REC badge with one tracked object](docs/tiny.png)

1. Open **Scripting → Run Script** in Max and choose [J3_Recorder.py](J3_Recorder.py). Check the destination. A saved scene suggests its folder. For an unsaved scene, choose a case folder.
2. Select the pieces you plan to edit and click **Start recording**. **For a rebuild from scratch, select nothing** and leave new geometry enabled. Leave existing reference meshes unselected.
3. Model normally. The red **REC** count shows how many parts are present. Drag it to move the strip. Click **REC** once for a tiny badge and again to restore the controls.
4. Click **Stop** before changing scenes. **Show files** opens the recording. Save the finished model separately.

### Scope

**Include all new geometry** is on by default for a single-prop scene. New meshes, clones, detached pieces and imports can join automatically after mouse release. This can also include unrelated props and temporary geometry. Turn it off before starting if you work on several assets at once. Existing unselected objects stay out until you add them via **… → Add selected parts**. Selecting an existing part during modeling does not enroll it. Geometry attached to an enrolled mesh becomes part of that mesh.

**Include Max tool and selection context** adds the active tool and sub-object level to changed states when the part is selected. Plain Editable Poly and Editable Mesh objects can also report selected component counts and small index lists. When Max emits a recognized action, the next sample can include a short list of recent modeling terms. Localized tools, scripts and some buttons may supply no usable action. These are contextual hints. A tool can be active without causing the change. Turning this option off leaves geometry and masks enabled.

**Pause** flushes edits and suspends recording. New objects made while paused stay out. **Resume** samples tracked parts again, so their net changes during the break may appear together. Closing the recorder stops it. Opening, resetting or creating a scene ends the session without a final scan.

**!** indicates a skipped or temporarily unreadable mesh. Open **…** to check the counts. The recorder retries deferred reads and retains the last good state until a new one is available. Checkpoints list pending handles in `pending_nodes`. A partially readable polygon list can include `omitted_polygon_slots` with zero-based slot numbers. The evaluated triangles and available corner maps are saved independently of the polygon list.

### Optional decisions

![Optional note field with five one-click labels](docs/annotate.png)

Click **Note**, then choose **Profile**, **Topology**, **Pigment**, **Lines** or **Detail** to save a labeled checkpoint. You can also type a reason and hit Enter, or click a label to include it with your text. Escape cancels a draft or hides details and keeps recording. A blank note saves an unlabeled checkpoint.

A few words on why you made the change can explain something the geometry alone cannot show.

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
- Camera views, pointer paths, screen contents, raw keystrokes, full command histories, shader graphs, texture files, UVs and full modifier parameters are outside the capture. The recorder does not modify or save the scene.

**Privacy** — recordings contain geometry, names, timestamps, any enabled tool context and the notes you enter. Keep the case folder outside any public repository. The recorder writes only to the chosen destination. A synced folder or network share follows your own storage settings.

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
& "$env:ProgramFiles\Autodesk\3ds Max 2024\3dsmaxbatch.exe" (Resolve-Path .\tests\max_stress.py).Path -listenerlog "$PWD\max-stress.log"
```

Run each Max test in a fresh, empty batch process. They create disposable synthetic objects and reset their own test scenes. The stress test exercises poly edits, material IDs, modifiers, detach and attach, bulk deletion, Undo and Redo, folder outages, the Qt timer and repeated sessions. Check the listener logs for the final PASS messages.

Autodesk documents [action notifications](https://help.autodesk.com/cloudhelp/2024/ENU/MAXScript-Help/files/MAXScript-Tools-and-Interaction/Change-Handlers-and-Callbacks/General-Event-Callback-Mechanism/GUID-E67F6251-E084-4394-AD5E-547085406CAC.html), the [node event system](https://help.autodesk.com/cloudhelp/2024/ENU/MAXScript-Help/files/MAXScript-Tools-and-Interaction/Change-Handlers-and-Callbacks/GUID-7C91D285-5683-4606-9F7C-B8D3A7CA508B.html), [Python callbacks](https://help.autodesk.com/cloudhelp/2024/ENU/MAXDEV-Python/files/using_pymxs/MAXDEV_Python_using_pymxs_pymxs_registering_callbacks_html.html) and [3ds Max Batch](https://help.autodesk.com/cloudhelp/2024/ENU/3DSMax-Batch/files/GUID-48A78515-C24B-4E46-AC5F-884FBCF40D59.htm).
