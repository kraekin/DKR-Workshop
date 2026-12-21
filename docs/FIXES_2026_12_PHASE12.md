# Phase 12 of 15: new object types and object models (2026-12-20)

Phase 12 lets a project add object types and object models of its own. A new
type is a named copy of an existing object definition under an object ID the
game leaves unused; a new model is a copy of a stock static model that can
then be reshaped or rebuilt from an OBJ. Every rule below comes from the code
that reads the data (`objects.c`, `object_models.c`, `object_functions.c`).

## What a new type is

Behaviour code is compiled into the game, so a new type cannot have new
behaviour. It acts exactly like the definition it was copied from, with its
own name, artwork, scale, lighting, shadow, water effect, draw distance and the
other fields Global Object Properties already edits. It is placed like any
object, from Add Objects, and is used only where it is placed.

The game checks the object ID of five stock objects, and copies of these
don't get those extras (the New object type window says so):
- PolyGoldBaloon (179): the Adventure Two model swap (`objects.c:2041`).
- LevelDoor (75): Adventure Two models and part of the opening check
  (`objects.c:2048`, `object_functions.c:3654`). A copy also loads all ten
  models.
- BossDoor (78), bigbossdoor (79): boss-door handling (`object_functions.c:3639-3683`).
- OctoBomb (293): `object_functions.c:245/281`.

## Format and limits (`src/core/object_types.py`)

- **Header table (sections 33/34).** `objects.c:740` counts the header table
  at boot with a −1 scan and allocates the header caches and the u8 reference
  counters from that count, so headers can be appended. `ASSET_OBJECTS_COUNT`
  only types the pointer. New headers are appended with the table's −1 tail
  kept; every stock header offset is a multiple of 8, so copies are padded to
  8 bytes (the padding is never read).
- **Object IDs (section 35).** A map entry's 9-bit ID (bit 8 is the size
  byte's top bit) indexes the 512-entry translation table (`objects.c:1943`).
  208 stock IDs hold 512, "unmapped"; the lowest is 301. A new type takes one
  of these, and only these can change. Each new header is reached by exactly
  one ID, and the header count stays at 512 or below so 512 keeps meaning
  unmapped. The table length the game computes is only used by two functions
  that are never called.
- **Header contents.** A copy starts byte for byte, so every header-relative
  offset (`load_object_header`) stays valid. Edits follow the same rules as
  the shared-property editor, checked against the stock header the type was
  copied from: same size, behaviour, counts, pointers and tail data kept. The
  name at 0x60 is free text (1 to 15 printable ASCII characters); the game
  never reads it.
- **Memory.** A placed new type loads its own header into the object pool
  next to the source's (0x15800 bytes, `OBJECT_POOL_SIZE`). The existing
  per-level pool check counts each distinct header, so it covers new types.

## New object models

- `object_models.c:49` counts the model table with a −1 scan too. A model's
  clips are `gAnimationTable[id]` to `gAnimationTable[id+1]`
  (`object_models.c:905`), so each new model adds one value to ANIMATION_IDS
  (section 30) equal to the end value: no clips. The stock zero padding is
  kept and the section is padded to 16 bytes.
- A new model starts as a copy of a stock static model (no clips). Its
  baseline is that model: the model editor's reshape, OBJ import and static
  rebuild check it with the same rules, and Restore original goes back to the
  copy. Animated models can't be copied (clips are Phase 13).
- Models are compressed with the same in-place inflate check as edited
  models (decoded size + 0x80).

## Editor

- **Global Object Properties:** New type from this… opens a small window
  (name, object ID, what the copy keeps and loses, how many definitions and
  IDs are left). Rename… and Remove newest type work on new types only;
  removing is refused while a course places the type, an animation spawns it
  or a level uses it as its sky. Restore original on a new type goes back to
  the copied definition. The artwork lists include new models, sprites and
  2D textures.
- **Object Models & Animation:** New model from this (static models only) and
  Remove newest model (refused while a definition uses it).
- **Add Objects:** new types appear with a "new type" label and their own
  category. Their template is a stock placement of the object they were
  copied from, with the new ID.
- Every step is one undoable edit. Export rewrites only sections 33/34/35
  (and 28/29/30 for models); undoing everything exports the original ROM.

## Projects

Version 19, only when a project has new types or models:
- `object_models`: the stock source of each new model (with its SHA-1). Edits
  to new models are saved like any model edit.
- `object_types`: object ID, stock source (SHA-1) and the full header bytes of
  each new type.

Older projects load unchanged; version 18 or lower with these records is
refused.

## Fix found while testing

Opening a project kept the object-model library the main window had built
for the plain ROM, so models a project adds failed to draw ("Model outside
animation ID table"). `load_project`
now clears the model and special-object libraries and the map cache when it
installs the project's session.

## Tests

`tests/test_phase12_object_types.py` (10 tests): translation checks, export of
exactly the right sections, undo to the original ROM, protected bytes, name
rules, free IDs, placement through the catalog and the 9-bit ID, refusal to
remove used types and models, the shared-properties plan with a new type,
project round trips and the version gate, new models with clip-less
ANIMATION_IDS rows, the two windows, and opening a project that draws a new
model (fails without the fix above).

Test ROM: `artifacts/phase12-test/DKR_phase12_object_types.z64` with
`CHECKLIST.md`: a giant banana, a giant weapon balloon and a leaning
lighthouse (new model) at the start of Ancient Lake.
