# Phase 16: solid objects and props merged into tracks

Background and game research: `docs/PROP_COLLISION_NOTES.md`.

## Merge into track

Objects tab → **Merge into track**. The object stays in the editor as before; on
export its model becomes track triangles (solid, with its real shape) and the
object is left out of the exported map.

- Works for scenery (`BHV_SCENERY`) and solid types (`BHV_DYNAMIC_LIGHT_OBJECT_2`)
  with a 3D model that isn't animated. Most stock trees and plants are flat
  pictures; they can't be merged and keep the solid post.
- `core/prop_merge.py` cuts the triangles along the track's own segment planes,
  and rebuilds vertices, triangles, batches, collision and bounds of only the
  segments they land in. All other segments keep their data. It appends the
  textures it needs and widens visibility, so a prop never shows only half.
- `core/session_merges.py` keeps the marks (undo, copies, deletes), builds each
  export from the unmerged track, and re-aims texture animators at the surface
  they moved before.
- Merged tracks are packed with `compress_segmented_track`; plain
  `compress_asset` can leave the game's inflater too little spare input.

Light: the game lights objects from the camera (`obj_shade_fancy`). A track
stores one colour per vertex, so the merge stores the average over level cameras
all around the prop. The editor's object preview uses a neutral light and can
look darker than both.

Thin parts: the game collides only a racer's four wheels (a car's are 20 units
apart), so a narrow post slips between them and traps the racer. The user got
stuck in the first test ROM's large sign this way. Parts narrower than 40 units
and shorter than 72 at wheel height (`thin_posts`) now get a hidden post 40 units
wide, like the one on the game's trees (hitbox radius 20). The visible faces stay
solid too, because weapons ignore hidden ones. In a simulation of
`resolve_collisions`, 73 of 800 random approaches to that sign trapped a car
before, and 3 after. Not detected: a thin pole joined to a wide base.

Limits, refused with a message when ticking the box and again on export:
- at most 10 surfaces above one another in a segment that gains triangles, or as
  many as it already had (the smallest arrays given to `collision_get_y` hold 8-10);
- the segment's collision query and vertex/triangle limits;
- 255 texture slots per track.

Tracks shared by several levels show the prop in all of them (warning in the report).

## Solid object types

New type from this… → Collision → **Solid, with the shape of its model**. The new
type is a copy of header 143 (`pigheadcolours`) with the source's model in all
five slots, its scale and its light. Size and direction are the same for every
copy placed. Only for 3D models without clips, and without thin parts at their
size (see above; a type made too small later gives an export warning). Unlit models are allowed: the game
skips shading when a model has no normals (`object_models.c:233`).

## Projects

Version 22, written only when a project has merged props: `track_merges`, a list
of `{"map_id", "entry_index"}`.

## Checks

- `tests/test_phase16_prop_merge.py`: untouched segments identical, area kept,
  undo, move, duplicate, delete, projects, limits, animators, shared and imported
  tracks, solid types, editor controls.
- A boulder and a lighthouse merged at sample places in all 55 track models.
- Test ROM: `artifacts/phase16-test/DKR_phase16_solid_props.z64` (CHECKLIST.md).
