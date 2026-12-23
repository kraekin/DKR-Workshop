# Making a custom track in Blender

This guide takes you from an empty Blender file to a course you can race on.
[Part 1](#part-1-your-first-track) builds one simple track, step by step.
[Part 2](#part-2-make-it-your-own) covers water, hidden walls, solid props,
shortcuts and the rest. [Part 3](#part-3-look-things-up) has the settings, limits
and fixes to look up when you need them.

![The finished example track in DKR Workshop](images/track-guide/finished.png)

**You need**

- DKR Workshop and your own **USA Rev 1** ROM.
- [Blender](https://www.blender.org/download/). The steps were tested with 4.4.
- An emulator or a flash cart to play the result.

**How it fits together:** you model the *ground* in Blender (road, grass, walls,
water). Everything that *sits on it* is added in DKR Workshop: checkpoints, start
positions, trees, balloons and zippers. A new track replaces the ground of an
existing course; it doesn't add an extra slot to the game.

**Two rules to remember**

1. **1 Blender unit = 100 game units.** Leave every import and export scale at 1.
2. **Build with Z pointing up,** as Blender always does. The export settings turn it the right way for the game.

## Part 1: your first track

You will build an oval road with grass, walls, a small hill and a lake.

The example is in [`docs/samples/first-track`](samples/first-track): five small
textures and the finished Blender file. If you use the textures, copy them into your
own folder. If you get stuck, open `first_track.blend` and compare.

### Step 1: set up a folder

```text
MyTrack/
  MyTrack.blend
  road.png  grass.png  wall.png  lake.png  start.png
  export/
```

Open Blender, delete the default cube, camera and light, and save the file there.

If parts of your track vanish while you work, press **N**, open the **View** tab and
set **End** to 1000. That only changes what Blender shows.

### Step 2: make one piece of road

You only model a short slice. Blender repeats it around the whole track.

![One slice of the track: bank, wall, grass, road, grass, wall, bank](images/track-guide/piece.png)

1. Press **Shift+C** to put the 3D cursor in the middle, then **Shift+A → Mesh → Plane.** In the small panel at the bottom left, set **Size** to **4**.
2. Press **Tab** for Edit Mode, then **2** for edge select.
3. Click the edge on the green (+Y) side. Type each line and press **Enter** after it:

   | Type | Makes |
   | --- | --- |
   | `E` `Y` `3` | more road |
   | `E` `Y` `3` | a grass verge |
   | `E` `Z` `2` | a wall |
   | `E` `Y` `6` | a grass bank behind the wall |

4. Click the opposite edge of the plane (−Y side) and repeat with minus signs where you use Y: `E Y -3`, `E Y -3`, `E Z 2`, `E Y -6`.
5. Press **A** to select everything, then type `G` `X` `2` and **Enter**. The slice now starts exactly at the middle of the world, which the next steps rely on.
6. Still with everything selected, press **Shift+N**.

**Check the direction of the faces.** Turn on **Face Orientation** in the Viewport
Overlays menu (top right). The road and grass must be **blue from above**, and the
walls blue from the road side. Red faces are ones racers fall through. Select them
and use **Mesh → Normals → Flip**, then turn the overlay off again.

### Step 3: add textures

For each of `road`, `grass` and `wall`:

1. In the **Material** tab on the right, click **+**, then **New**, and name the material `road`, `grass` or `wall`.
2. Click the yellow dot next to **Base Color**, choose **Image Texture**, then open the PNG.

Now assign them. In Edit Mode press **3** for face select, click the faces, pick the
material and click **Assign**.

To fit the pictures to the faces, select everything with **A**, then choose
**U → Cube Projection** and set **Cube Size** to **4** in the panel at the bottom
left. The slice is 4 units long, so the pictures line up from one slice to the next.

Press **Tab** to leave Edit Mode, and **Z → Material Preview** to see the result.

### Step 4: draw the course

1. Press **Shift+C** to put the 3D cursor in the middle, then **Shift+A → Curve → Circle**. Set **Radius** to **36**. Rename it `Path`.
2. In its **Data** tab (the green curve icon), under **Shape**, set **Twist Method** to **Z-Up**. This keeps the road from leaning.
3. Select the slice, open the **Modifiers** tab (the wrench) and add **Generate → Array**:
   - **Fit Type:** Fit Curve, **Curve:** `Path`
   - **Merge:** on, and **First Last:** on. This closes the seams.
4. Add **Deform → Curve** *below* the Array, with **Curve Object:** `Path`.

You have a closed track. Now shape it: select `Path`, press **Tab**, and move its
points. In the example, one end was pulled out with `G X 24`, and the top point was
moved with `G Y 4` and `G Z 4` to make a hill.

Keep curves wide. If the slice folds over itself on the inside of a bend, make the
bend wider or the banks narrower.

### Step 5: add a lake and a start line

**Lake**

1. **Shift+A → Mesh → Circle**, and set **Fill Type** to **N-Gon** in the panel at the bottom left. Move it to **Z −2** and scale it until it fills the middle and its edge is hidden under the banks. The example is 104 × 84.
2. Give it a material named **`lake_water`** with the lake picture. The ending `_water` is what tells DKR Workshop it is water.
3. In the material settings, set **Alpha** to **0.8** to make it see-through.
4. Give it a **Cube Projection** with **Cube Size 8**.

**Start line**

1. Add a plane across the road, about **10 × 2**, at **Z 0.05** so it sits just above the road.
2. Name its material **`start_nocollide`**. Racers then drive over the road below instead of bumping into the line.
3. Give it a **Cube Projection** with **Cube Size 4**.

![The finished example in Blender](images/track-guide/blender.png)

### Step 6: export

1. In Object Mode, select each mesh you scaled and press **Ctrl+A → Scale**.
2. Select the track, lake and start line, but not `Path`.
3. **File → Export → Wavefront (.obj)**, into your `export` folder, with these settings:

   | Setting | Value |
   | --- | --- |
   | Selected Only | **On** |
   | Scale | **1.00** |
   | Forward Axis / Up Axis | **−Z / Y** |
   | Apply Modifiers | **On** |
   | UV Coordinates, Normals | **On** |
   | Colors | **Off** |
   | Triangulated Mesh | **On** |
   | Materials | **On**, with Path Mode **Copy** |

The **+** next to the presets at the top saves these settings for next time. The
folder should now hold an OBJ, an MTL and your PNGs. Keep them together.

### Step 7: import into DKR Workshop

1. Open your ROM and select the course to replace. The example uses **Ancient Lake**.
2. On the right, open **Geometry → Mesh** and click **Import OBJ…**, then **Open OBJ…**. A first preview is built right away.
3. On the **Materials** page, choose what each material feels like to drive on, in the **Surface** column:

   | Material | Surface |
   | --- | --- |
   | `road` | Default / road |
   | `grass` | Grass |
   | `wall` | Stone |
   | `lake_water` | Calm water |
   | `start_nocollide` | Default / road |

   This matters: a picture of grass drives like road until you choose Grass here.
4. Click **Build preview**, look around with the right mouse button and **WASD**, then click **Apply track import**.

![The import window with the example track](images/track-guide/import.png)

If the import is refused, the message says why. The [fixes](#when-something-goes-wrong)
at the end cover the usual reasons.

### Step 8: set up the race

The old course's trees, checkpoints and start positions are still there. Open
**Edit → Course Builder…** and replace them:

1. Click **Start fresh — clear all objects**. This clears the course in your project only.
2. Click **Place checkpoints**, then click along the middle of the road in driving order, starting at the start line. Use about 12 to 20 for a short track, closer together in bends. The loop closes by itself.
3. On the **Start grid** tab, click **Place grid on road, then aim it**. Click the road just *before* the start line, then click ahead in the driving direction.
4. Click **Fit whole grid on approach before CP0**. All eight racers must stand before checkpoint 0 and face it.
5. Read the **Readiness** tab. When it reports that the checks passed, click **Apply course**.

![Checkpoints and the start grid in the Course Builder](images/track-guide/course.png)

### Step 9: finish and play

1. **Minimap:** open **Tools → Minimap → Generate minimap from track…**. Click **Generate preview**, then **Apply artwork + alignment**.
2. **Name:** change it under **Edit → Course Names…**.
3. **Save the project** with **Ctrl+S**.
4. **File → Save As Edited ROM…** writes a ROM you can play.

Drive at least one full race. Check the start, every bend, the walls, the computer
racers and the lap counter.

To change the shape later, edit the Blender file, export and import again. Your
checkpoints and objects stay, so only the parts of the road you moved need new ones.

## Part 2: make it your own

### Special materials

Add these endings to a material's name in Blender. They can be combined, for example
`waterfall_anim_twosided`.

| Ending | What it does | Use it for |
| --- | --- | --- |
| `_water` | Makes it water | Lakes, rivers, sea |
| `_hidden` | Solid, but not drawn | Invisible walls |
| `_nocollide` | Drawn, but not solid | Start lines, grass tufts, banners |
| `_twosided` | Drawn from both sides | Fences, leaves, waterfalls |
| `_decal` | Drawn on top of the surface under it | Road markings, signs on walls |
| `_noshadow` | Racers and objects cast no shadow on it | |
| `_anim` | Plays the texture's frames | See below |
| `_anim_pingpong`, `_anim_backwards`, `_anim_random` | Other ways to play them | |

- **Solid is one-sided.** `_twosided` only changes what is drawn. A wall that racers can hit from both sides needs two faces, one facing each way.
- **`_anim` needs a texture with several frames.** An imported PNG has one, so choose one of the course's own animated textures in the **Artwork / slot** column.
- You can change most of this after importing, under **Geometry → Materials**. Click a surface in the view to select it. Its **Effects** tab also has pulsing lights, colour cycles and waves.

### Surfaces

You choose these in the import window, or later under **Geometry → Materials**.

| Surface | What it does |
| --- | --- |
| Default / road | Full speed and grip. Also used for many walls. |
| Grass | Slower and bumpy |
| Sand | Slower still, and bumpy |
| Snow | As fast as road, a little more slippery, with snow spray |
| Stone | For walls and cliffs. The more wheels touch it, the slower a car gets, down to a crawl. |
| Zip pad | Boosts racers |
| Calm water | Not solid. Racers pass through it, so it needs ground below. |
| Invisible wall | Stops cars and hovercraft. Planes fly through it. |

Avoid **Frozen water** for a road: the game bounces cars off it.

Zippers can also be placed as objects, which are easier to move around.

### Water racers can drive on

The example lake is out of reach. For water the hovercraft can use, or that cars
have to wade through:

- Model a **lake bed** below the surface, so there is ground under the water.
- Keep nearby water at **one height**. The game uses one water level for each section of the track. The import report warns you if dry ground would count as underwater.
- For moving waves, start from a course that already has them, such as Whale Bay or Crescent Island.

### Hills, tunnels and bridges

- Move curve points up and down for hills. Leave plenty of length for each climb.
- For a bridge or tunnel, use a second mesh, or a second slice with its own curve. The road above and the road below must be separate faces with clear space between them.
- To blend two road types, leave a gap between them and join the edges by hand after **applying** the modifiers. Give both edges the same number of points, so that they line up exactly.

### Trees, balloons and solid props

Add these in DKR Workshop, not in Blender: **Objects → Add…** opens a catalogue with
pictures. New objects land on the ground in the middle of the view.

- **Solid props:** select a 3D prop such as a boulder or a sign and tick **Merge into track**. It becomes solid with its real shape in the exported ROM, and you can still move it in the editor.
- **Flat trees** are pictures, so they can't be merged. They get a simple round post instead.
- **Your own props:** make a new model and object type first. See [object models](OBJECT_MODEL_EDITING.md) and [global object properties](GLOBAL_OBJECT_PROPERTIES.md).

### Shortcuts and the computer racers

Computer racers follow the checkpoints. In the **Course Builder**:

- **Alternate branches** (on the Checkpoints tab) add a second path, for example through a tunnel.
- **AI lanes** set four lines across the road, so racers spread out. **Fit lane heights to nearby road** helps on hills.

See [Course Builder](COURSE_BUILDING.md) for the details.

### Look and sound

- **Shading:** Blender's lights are not exported. Paint **Color Attributes** on the mesh and turn **Colors** on in the export settings. White leaves a texture unchanged, and darker colours shade it.
- **Sky, fog, laps and vehicles:** the **Settings** tab.
- **Music:** choose a song in **Settings**, or import your own from a MIDI file in **Edit → Audio Browser…**.
- **T.T.'s ghost** still drives the old route. Change it in **Edit → T.T. Ghosts…**, or import your own run. Until then, the export report reminds you.

### Building on an existing course

1. Select the course and choose **File → Export Wavefront .OBJ…**.
2. In Blender, import it with **Scale 1**, **Forward −Z**, **Up Y**.
3. Use it as a size guide in its own collection, or change it and import it back.

Keep the material names as they are if you import it back. They carry the original
textures and effects.

If you model over the old course and stay at its position, its trees and other
objects still fit. In Course Builder, **Replace race setup — keep other objects** then
clears only the checkpoints, starts and AI nodes.

## Part 3: look things up

### Sizes

| | Blender units |
| --- | --- |
| Example road | 10 wide, plus 3 of grass on each side |
| Example wall | 2 high |
| Start grid | 2 racers side by side, 1.2 apart |
| Ancient Lake | 59 × 105 |
| Central Area | 148 × 129 |

### Textures

- Save pictures as **PNG**. Sides must be **8, 16, 32 or 64** pixels. Other sizes are changed on import, and the window shows the result.
- **32×32** is a good default. 64×32 is the largest for normal textures, and 32×32 for ones with soft transparency. 64×64 does not fit.
- **Opaque** is for solid surfaces, **Cutout** for hard-edged holes such as fences, and **Blend** for soft transparency such as water.
- Repeating a texture is fine. A single triangle can't stretch over more than about 2,000 pixels of it; 32×32 pixels repeated 60 times is near the limit.
- Don't flip pictures upside down. The importer handles that.

### Limits

Aim for well under these. The import report shows where you are.

| | Limit |
| --- | --- |
| Triangles you export | 6,000 |
| Points you export | 20,000, in an OBJ of at most 4 MiB |
| Triangles after the importer has cut the track into sections | 10,000 |
| Track memory | 535,040 bytes. The largest course in the game uses 313,376. |
| New textures | 128 per project |
| Distance from the middle of the world | About 300 units in every direction |
| Surfaces above one another | 10 |

The example exports 1,274 triangles and uses about half of the track memory.

The importer cuts the track into sections, and works out which ones can be seen from
where (**Bake visibility**), so the game skips the rest. To adjust it, open
**Geometry → Mesh → Track visibility…**.

### When something goes wrong

| Problem | Fix |
| --- | --- |
| Racers fall through the road | The faces point down. Turn on Face Orientation in Blender and flip the red ones. |
| Racers go through a wall from one side | Walls are solid from the front only. Add a second face pointing the other way. |
| The whole track is upside down or on its side | Use Forward −Z and Up Y when exporting, and don't rotate the track yourself. |
| The track is far too big or small | Leave Blender's scale at 1 and the editor's at 100. Press Ctrl+A → Scale before exporting. |
| Gaps between slices | Turn on Merge and First Last in the Array, and check that the slice starts at X 0. |
| The road leans sideways | Set the curve's Twist Method to Z-Up. |
| A texture is missing | Save the PNG to disk and export with Path Mode Copy, or click Choose PNG… in the import window. |
| Grass drives like road | Set its Surface to Grass. |
| Water isn't see-through | Set the material's Alpha below 1, or choose Blend in the import window. |
| "Opacity map" problem | Click Choose PNG… for that material, pick the same picture and set Cutout or Blend. |
| Colours look too dark | Check the painted colours. They multiply the texture. |
| Dry ground counts as underwater | Nearby water has two heights. Bring them to the same height or move them apart. |
| Too many triangles or too much memory | Make slices longer, remove hidden faces, or shrink the water plane. |
| Unsupported OBJ statement | Something other than a mesh was exported. Leave out curves, text and loose edges. |
| Objects float or are missing | They belong to the old course. Move them, or start fresh in Course Builder. |
| Computer racers drive into a wall | Add checkpoints there and check the AI lanes. |

### More detail

- [Track import](CUSTOM_TRACK_IMPORT.md): every material flag, water and waves.
- [Large tracks](SEGMENTED_TRACK_IMPORT.md): how sections and collision work.
- [Track artwork](CUSTOM_TRACK_ARTWORK.md): texture formats.
- [Course Builder](COURSE_BUILDING.md) and [minimaps](CUSTOM_COURSE_FINISHING.md).
- [Materials and surfaces](TRACK_MATERIALS.md).
