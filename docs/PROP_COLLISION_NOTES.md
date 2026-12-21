# Solid new objects and merging props into tracks (deferred phase)

Status: researched 2026-12-21, deferred by the user to a later phase.
Nothing here is implemented yet.

## Why copies of scenery are not solid

- `obj_init_property_flags(BHV_SCENERY)` (objects.c:10465) gives scenery no
  `OBJECT_BEHAVIOUR_COLLIDABLE`, so the game never builds triangle collision
  for it.
- The only solidity scenery has is a post set per placement by the entry's
  `solid` byte (0x0B) in `obj_init_scenery` (object_functions.c:113-132):
  radius 20 (not scaled), from 50 below the base to `solid * 10` above it
  (objects.c:4684, 4737). 0 means no post. Hitting it makes the object wobble.
- `radius` (0x09) is really the size: scale = header scale * max(radius,10)/64.

## Collision options for new object types

| Use | Method | Notes |
|---|---|---|
| Big static set pieces | Merge into the track (below) | exact collision, no object limits |
| Small bumpable decorations | Scenery + `solid` post | wobble and twang like stock trees |
| Solid things that must stay objects | Copy of `pigheadcolours` (header 143, `BHV_DYNAMIC_LIGHT_OBJECT_2`) | see below |
| Interactive things | Copy a stock object with that behaviour | Phase 12 |

Behaviours with triangle collision (`OBJECT_BEHAVIOUR_COLLIDABLE`, then
`obj_init_collision` -> `model_init_collision`, object_models.c:388, which
uses every model triangle outside `RENDER_NO_COLLISION` batches): door,
T.T. door, log, bridge/whale ramp, hit testers, snowballs, trophy cabinet,
`BHV_DYNAMIC_LIGHT_OBJECT_2`, both rocket signposts.

- `lighthouse1` (162, `BHV_ROCKET_SIGNPOST`): static, size and angle per
  placement, but every object of this behaviour is refused at spawn once the
  save has `CUTSCENE_LIGHTHOUSE_ROCKET` (objects.c:1967), so props would vanish
  on finished saves. Not usable.
- `pigheadcolours` (143, `BHV_DYNAMIC_LIGHT_OBJECT_2`): no loop, never
  removed. Catches: model index = Wizpig amulet pieces and that many + 1
  models load (objects.c:2015), so a copy needs all 5 model slots filled; the
  init ignores the entry (object_functions.c:1991), so size is the header
  scale and there is no per-placement angle. Not yet tested in game.
- Only 20 nearby solid objects are checked per frame (objects.c:4601,
  `OBJECT_COLLISION_COUNT`). The model's collision radius (0x3C) is the broad
  check (objects.c:4994).

Possible editor support: a Collision choice in the New object type dialog
(none/post, solid shape) and clear inspector labels for scenery `solid` and
`radius` (no `parameter_labels.py` entries yet).

## Merge props into the track (planned phase)

Design agreed with the user as the method for decorations:

- The user places a prop as a normal object and ticks "Merge into track".
- On export, starting from the original track every time, the prop model's
  triangles (transformed by the placement's position, angle and size) are
  added only to the segments they touch, clipped at segment bounds, and only
  those segments' collision, bounds and query capacity are rebuilt. The
  object is left out of the exported map. Placements stay editable and
  undoable; the rest of the track stays byte-identical.
- Existing pieces to reuse: `exporter.export_object_obj` (model to mesh),
  `track_segments` clipping (`_clip`, `_partition`), `collision_facets`,
  `query_capacity`, texture matching, draw-budget checks, `track_visibility`.
  Object models and tracks share the 3D texture table; textures missing from
  the level's texture list must be appended.
- Limits: merged props are static (no wobble, animation or save-dependent
  visibility). Tall props may pop in because drawing is per segment from the
  stock visibility rows; widen visibility for segments that gain a prop.
  Draw-budget warnings apply.
