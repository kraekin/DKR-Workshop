# DKR Workshop

A desktop editor for **Diddy Kong Racing** on the Nintendo 64. Edit courses,
objects, artwork, models and the game's own data tables, then export a
patched ROM or a BPS/xdelta patch.

[![Latest release](https://img.shields.io/github/v/release/kraekin/DKR-Workshop?include_prereleases&label=release)](https://github.com/kraekin/DKR-Workshop/releases)
![Platform: Windows](https://img.shields.io/badge/platform-Windows%20x64-informational)
![Status: public beta](https://img.shields.io/badge/status-public%20beta-orange)

**[Download for Windows](https://github.com/kraekin/DKR-Workshop/releases)** ·
[What's new in v0.33.0](docs/RELEASE_NOTES_0.33.0.md) ·
[Guides](#guides)

You need your own **USA Rev 1 (USA 1.1, `us.v80`)** ROM. No game data is
included: all artwork is read from your ROM.

> [!NOTE]
> **AI disclosure:** DKR Workshop is made with the help of AI coding
> assistants. Much of the code, tests and documentation is written by AI, with
> the developer directing the work and reviewing and testing the results. If you
> prefer to avoid AI-assisted software, this note is here so you can decide
> before downloading.

| **Main window** | **Editing a track** |
| :---: | :---: |
| <img width="400" alt="Main window showing the starting hub" src="https://github.com/user-attachments/assets/e324a320-375d-4339-8795-064149c7830c" /> | <img width="400" alt="Editing Ancient Lake" src="https://github.com/user-attachments/assets/e3fbb68f-8071-4cd8-afb7-9e7b6fc66994" /> |
| The starting hub | Editing Ancient Lake |
| **Materials and textures** | **Object models and animation** |
| <img width="400" alt="Materials and textures" src="https://github.com/user-attachments/assets/41f6cd9c-ea47-436e-805b-b4e2a4c6002c" /> | <img width="400" alt="Object models and animation" src="https://github.com/user-attachments/assets/adf3ba94-c2b9-4696-aac7-8c5613ae8b5f" /> |
| Change track materials and driving surfaces, or use your own artwork | Preview animations and export models for Blender |

## What you can edit

**Courses**

- Place, move, rotate and configure objects. There is a visual catalog with thumbnails, and every parameter has a descriptive name taken from the game code.
- Edit checkpoints, alternate routes, all four AI lanes and the start grid in the **Course Builder**.
- Change level settings: laps, vehicles, fog, sky, waves, music, AI skill and more.
- Generate minimaps from the track, and edit cinematic camera and actor paths.

**Tracks and models**

- Edit track vertices and faces, or replace a whole track with your own model from Blender (OBJ).
- Change track materials, driving surfaces, UVs, vertex colours and render flags.
- Edit object models and their animation clips, and import static models.
- Add water, animated textures and pulsing lights to tracks, and set which parts of a track are drawn from where.
- Add, replace, reorder and remove animation clips, and move them to and from Blender (glTF or OBJ sequences).
- Give many animated models a new mesh with its own clips, through glTF.
- Add new object models, and new object types based on existing ones, including solid ones.
- Merge 3D props into a track, so they are solid with their real shape.

**Artwork**

- Swap textures and sprites through PNG, one at a time or in batches, including animation sheets.
- Resize textures, change their format, transparency, clamping and frames, and add new 2D textures and sprites.
- Edit sprite anchors, frame tables and frame timing.

**Audio** (Edit → Audio Browser…)

- Listen to every song, instrument and sound effect, mute channels, and hear a level's music with its own settings.
- Import your own songs from MIDI, choose a game instrument for each part, and use them in any level.
- Replace or add instruments and sound effects from WAV files, and change their volume, tuning, key ranges and fades.
- Change song volume and tempo, engine sounds and reverb.
- Export songs as WAV or MIDI, and sounds and samples as WAV.

**T.T. ghosts** (Edit → T.T. Ghosts…)

- Watch T.T.'s Time Trial runs on the track, and drag his path into a new shape.
- Change his time, and the time that unlocks him.
- Import and export runs as JSON or CSV, or import your own ghost from a Controller Pak file.

**Game data** (Edit → Game Data…)

- **MISC tables:** racer stats, acceleration curves (on a draggable graph), collision spheres, balloon weapons, T.T. times, fog and rumble presets, track lists and colour cycles.
- **Magic codes:** codes and their menu names.
- **Headers:** level headers, AI presets and shared object definitions.
- **Particles and emitters,** with a live preview that draws the real sprites.
- **Text:** menu text, textboxes and voice subtitles in English, French and German, previewed in the game's own font. Font metrics too.

Textures and sprites are chosen from a picture picker, and other references
(texts, objects, levels, particles) from named lists, so you rarely type an ID.

**Saving and sharing**

- A project file keeps all your edits. Undo history lasts until you close the project.
- Unsaved edits are kept every 30 seconds, and offered back after a crash.
- Each save is checked by opening it again, so a bad save can't replace a good one.
- Export an edited ROM, or a BPS or xdelta patch. Every export is checked against the game's limits, and a report lists what changed.
- The ROM can optionally grow to 16 or 32 MiB when your edits need the room.

## Getting started

### Windows download

1. Download the latest EXE from [Releases](https://github.com/kraekin/DKR-Workshop/releases). No installation or Python is needed.
2. Run `DKR Workshop.exe` and choose **File → Open ROM…**.
3. Pick a level on the left and start editing.

A desktop graphics driver with **OpenGL 3.3** is required.

### From source

Python 3.11 or newer (64-bit CPython 3.12 is the verified setup). In PowerShell,
from the project folder:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m src.main
```

If activation is blocked, run `.\.venv\Scripts\python.exe` in place of `python`.

### About ROMs

- `.z64`, `.v64` and `.n64` byte orders are all accepted.
- Editing needs the original USA Rev 1 ROM. Other versions open view-only.
- Opening an already-edited ROM does not bring back a project's editing history. Keep your project file and the original ROM.

## Saving and exporting

| Command | Shortcut | What it does |
| --- | --- | --- |
| Save Project | `Ctrl+S` | Saves your edits in a `.dkrproj` file. Keep it with the original ROM to carry on later. |
| Open Project | `Ctrl+Shift+O` | Restores a project's edits. If the ROM has moved, open the ROM first. |
| Recover Unsaved Edits… | | Opens edits that were not saved because the editor or the computer stopped. |
| Save As Edited ROM… | `Ctrl+Alt+S` | Writes a separate `.z64` with rebuilt assets and checksums. It never overwrites the original. |
| Export ROM patch… | | Writes a verified BPS or xdelta patch for the original big-endian `.z64`. |
| ROM Budget and Project Changes… | | Shows storage use, every changed asset, and what else shares it. |

Exporting a ROM does not save the project, so save both.

Undo and redo (`Ctrl+Z`, `Ctrl+Y`) cover objects, assets and levels. An
asterisk in the title means unsaved changes. Some assets are shared by several
courses, and the editor lists where before you apply a change.

## Viewport controls

| Control | Action |
| --- | --- |
| Right mouse + drag | Look around |
| Middle mouse + drag | Pan |
| Alt + right mouse | Orbit around the view target |
| W/S, A/D | Move forward/back, strafe |
| Q/E | Move down/up |
| Shift | Move 4× faster |
| Wheel | Zoom |
| F | Fit the course or the isolated segment |
| Esc | Cancel a drag or release the camera |
| Double-click an object row | Focus that object |

The camera toolbar switches between **Perspective**, **Top**, **Front** and
**Right**. The grid follows world coordinates and adapts its spacing as you
zoom; its menu can place it on a track surface or at the selection's height.
**Help → Camera Controls** lists everything.

**Help → Graphics / GPU…** shows the graphics device in use. If it isn't your
dedicated GPU, pick that GPU for the listed executable in Windows Graphics
Settings, then restart.

## Working with the editor

The right-hand inspector has **Level**, **Objects**, **Geometry**, **Settings**
and **Tools** tabs. Larger editors open in their own windows from the **Edit**
menu.

| Where | What it edits |
| --- | --- |
| Objects | Placed objects: position, parameters, raw bytes, add/duplicate/delete |
| Settings | Level defaults: laps, vehicles, fog, sky, waves, music and references |
| Geometry → Mesh | Track vertices and faces, linked seams, OBJ track replacement |
| Geometry → Materials | Batch materials, shared course materials, UVs, colours, render flags, water and effects |
| Geometry → Track visibility… | Which track segments are drawn from each segment |
| Tools → Placement | Group moves, snapping, alignment, placing on surfaces |
| Tools → Routes | AI lanes per checkpoint and AI-node links |
| Tools → Minimap | Generate map art, align markers, tint, PNG exchange |
| Tools → Cinematics | Camera and actor paths, timing, events, preview |
| Edit → Course Builder… | Checkpoints and branches, AI lanes, start grid, in one draft |
| Edit → Game Data… | MISC tables, level and object headers, particles, text, fonts |
| Edit → Course Names… | English, German and French course names |
| Edit → Texture & Sprite Browser… | PNG exchange, animation sheets, texture rebuilds, new textures and sprites, anchors and timing |
| Edit → Global Object Properties… | Shared object definitions and their artwork, new object types |
| Edit → Object Models & Animation… | Model vertices and UVs, new meshes, animation clips, new models |

### Objects

- **Adding objects:**
  - **Add…** opens the visual catalog. You can search by name, ID or category, and preview each object in 3D.
  - New objects land on the ground at the centre of the view.
- **Solid props:**
  - Tick **Merge into track** on a 3D prop. In the exported ROM it becomes part of the track, and you can keep moving it in the editor.
  - Flat picture scenery, like most trees, can't be merged. Give it a **Solid post height** instead.
- **Selecting and moving:**
  - Click artwork, a marker or a list row to select it. Ctrl-click selects a group.
  - Drag the arrows to move a selection, or type exact coordinates.
  - Ctrl-drag snaps to the step size. Each drag is one undo step.
- **Parameters:**
  - Double-click a parameter to edit it.
  - Names and tooltips come from the game code. Fields nobody has identified yet are marked **Unknown**, with their byte offset.
  - **Edit raw parameter bytes / bits** accepts decimal, `0x` hex or `0b` binary.

### Tracks and Blender

- **Exporting:** **File → Export Wavefront OBJ…** exports the track with its MTL file and PNG textures.
- **Importing:** to replace a track, select the course, open **Geometry → Import OBJ…**, review the report, and click Apply.
- **After replacing a track:** placed objects are not moved to fit the new layout. **Course Builder** can clear them, or rebuild checkpoints and starts.
- **Scale:**
  - OBJ files use a compact **×0.01** scale. Leave Blender's import and export **Scale at 1**.
  - The editor restores the game's scale when it imports.
- **Static models:** export and import OBJ. They can gain new faces.
- **Animated models:**
  - **Export model + clips (glTF)…** writes the model with every clip. Blender opens on the clip you had selected; the others are in the Action Editor.
  - **Add clip…** and **Replace…** bring an animation back.
  - **Import animated model (glTF)…** replaces the mesh and all its clips. It works for 90 of the 183 animated models. The others, racers among them, are split between moving parts and keep their mesh.

New to this? The [Blender track guide](docs/BLENDER_TRACK_GUIDE.md) goes from an empty Blender file to a finished race, with an example track to compare with.

### Preview limits

The viewport previews artwork, animation, paths, water and cinematics, but it
doesn't run the game. AI, physics, audio and scripted progression are not
simulated, and lighting and water are approximations. Test your exported ROM in
an emulator or on hardware.

## Guides

**Courses**

- [Course Builder](docs/COURSE_BUILDING.md) · [Course names](docs/COURSE_NAMES.md) · [Level settings](docs/LEVEL_SETTINGS.md)
- [Object placement](docs/PLACEMENT_TOOLS.md) · [Object creation](docs/OBJECT_EDITING.md) · [Visual object catalog](docs/VISUAL_OBJECT_CATALOG.md)
- [Checkpoint fields](docs/CHECKPOINT_FIELDS.md) · [AI nodes](docs/AI_NODES.md) · [Route fields](docs/ROUTE_RESEARCH.md) · [Parameter labels](docs/PARAMETER_LABELS.md)
- [Cinematic paths](docs/CINEMATIC_PATHS.md) · [Environment preview](docs/ENVIRONMENT_PREVIEW.md) · [Minimap settings](docs/MINIMAP_SETTINGS.md)

**Tracks, models and artwork**

- **[Blender track guide](docs/BLENDER_TRACK_GUIDE.md): make your first track, step by step**
- [Track import reference](docs/CUSTOM_TRACK_IMPORT.md) · [Track geometry](docs/GEOMETRY_EDITING.md) · [Segmented import](docs/SEGMENTED_TRACK_IMPORT.md) · [Custom track artwork](docs/CUSTOM_TRACK_ARTWORK.md)
- [Materials and driving surfaces](docs/TRACK_MATERIALS.md) · [Texture and sprite PNGs](docs/IMAGE_ASSETS.md)
- [Global object properties](docs/GLOBAL_OBJECT_PROPERTIES.md) · [Object models and animation](docs/OBJECT_MODEL_EDITING.md) · [Static model import](docs/STATIC_OBJECT_IMPORT.md) · [Object artwork export](docs/OBJECT_ARTWORK_EXPORT.md)

**Reference**

- [Runtime memory](docs/RUNTIME_CAPACITY.md) · [Project format](docs/PROJECT_FORMAT.md) · [Binary format reference](docs/FORMAT_REFERENCE.md)
- [Editing the Python code](docs/CODE_EDITING_GUIDE.md) · [Windows builds](docs/WINDOWS_BUILDS.md)

## Development

`src/core/` holds the data and editing logic, with no Qt or OpenGL.
`src/renderer/` holds OpenGL and the camera, and `src/ui/` holds the Qt widgets.

```powershell
python -m src.main --rom "your-original-rom.z64" --level 5
python -m src.main --project "my-course.dkrproj"
python -m pytest -q
```

- **ROM tests:** most tests use an original ROM placed in the project folder, and skip without one. About 550 run without it, and GitHub runs those on every push.
- **Decomp cross-checks:** these read `research/Diddy-Kong-Racing`, or the folder in `DKR_DECOMP`.
- **Optional checks:** these use `DKR_SAMPLES` and `DKR_BIZHAWK_LUA`.
- **Dependencies:** runtime versions are pinned in `requirements.txt`. The full hashed Windows toolchain is locked in `pylock.toml`; see [dependency locks](docs/WINDOWS_BUILDS.md#dependency-locks).
- **Status and records:** current verification is in [STATUS.md](STATUS.md). Plans and audit reports in `docs/` are development records. The [hashing](docs/HASHING_SAFETY.md) and [path safety](docs/PATH_SAFETY.md) reviews are there too.

Never commit ROMs or extracted game data.

## Credits

Special thanks to **DavidSM64 and everyone who contributed to the
[Diddy Kong Racing decompilation](https://github.com/DavidSM64/Diddy-Kong-Racing)**.
It is the reference for every format, limit and parameter name in this editor.

Built with Python, PySide6 / Qt, PyOpenGL, NumPy, Pillow and Zstandard, and
packaged with Nuitka. Developed with the help of AI coding assistants (see the
[AI disclosure](#dkr-workshop) at the top).

*Diddy Kong Racing* was developed by Rare and published by Nintendo. DKR
Workshop is an unofficial fan project, not affiliated with or endorsed by Rare
or Nintendo. No game ROM or assets are included.
