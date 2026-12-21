# Deferred phase: automatic UV rescaling (research notes, 2026-12-20)

Goal: let textures used by track and object models change size by scaling the
models' UVs, so the texture looks the same with more or fewer texels. The user
deferred this to a later phase after Phase 10. Nothing is implemented yet.

## How the game uses UVs

- Track and object models store UVs per triangle corner as s16 in 1/32 texel
  (s10.5). Keeping the look means scaling them by new size ÷ old size per axis.
  The editor's 3D view divides by the texture header's size (`model_uvs`), so
  it would show the result correctly.
- Each model's texture list (`TextureInfo`, 8 bytes) keeps a copy of width,
  height and format. The game reads only `surfaceType` from it, but
  `validate_material_edit` locks the copy, so a rescale must update it.
- Snow, rain, waves, flash skies, particles, shadows, menu backgrounds, fish and
  butterflies all build UVs from the texture size at runtime (weather.c:318,
  waves.c:259, tracks.c:1395, particles.c:579, objects.c:487, menu.c:8657).
- Existing writers: track UVs via `materials.edit_materials` kind `"uv"`;
  object-model UVs via `model_editing.edit_mesh` kind `'uv'`. UV edits on
  imported tracks are saved (the project stores their `current` geometry).

## Stock survey (`research/uv_survey.py`, not committed)

- 1257 3D textures are used by models. 634 are shared by more than one asset:
  median 2 assets, 95th percentile 16, maximum 83. 51 are shared between track
  geometry and object models.
- Sizes: mostly 32×32 (545), 64×32 (247), 16×16 (199) and 32×64 (139).
- UV headroom: shift each triangle by whole repeats on wrapping axes only.
  After that, 1155 textures can grow 4× or more, 102 less than 4×, and 27
  can't double. The 4 KB TMEM limits most textures to about 1.4–2× growth
  anyway.
- 721 model textures have both clamp flags set, yet many of their UVs reach
  past one repeat (up to 62×). Clamped axes must be scaled exactly, never
  shifted.

## Rules a rescale must follow

1. Rewrite every user (geometry slots and object-model slots) in one undo step,
   and update each `TextureInfo` size copy.
2. Results must fit s16. Shift each triangle by whole repeats only on axes
   that wrap (power of two up to 64, no clamp flag).
3. **Environment-mapped object batches** (`RENDER_ENVMAP`, 49 stock textures):
   the UVs come from objects.c:8099 `calc_env_mapping_for_object`, which only
   handles 128, 64 and 32 per side; anything else uses the 16 case. These
   textures keep 16/32/64/128 sides, and their stored UVs don't matter.
4. **Scrolling** (all in texel units, so speeds must scale with the size):
   - TexScroll objects (object_functions.c:5522): per-level map entries.
     Speed is s8 `unkA`/`unkB`. UVs wrap at 8 widths/heights. 3 stock
     textures, all 32×32.
   - Animator objects (object_functions.c:1690): wrap U and V by 4 texture
     *widths*, so 4×width must be a multiple of the height. None in stock maps.
   - Object header UV scroll (0x72–0x75, objects.c:4172): masks with size − 1;
     speeds are shared s8. 2 stock headers: 159 and 216.
   - Scrolled textures stay a power of two up to 64.
5. The opaque/translucent class rule stays.

## Proposed implementation

- `src/core/uv_rescale.py`: plan a resize. For each user, compute the new UVs,
  the size copies and the scroll speed edits, plus the problems.
- `EditSession.rebuild_texture(..., rescale_uvs=True)`: texture, models and
  speeds as one compound step. This lifts the "model textures keep their size"
  rule.
- Edit texture… dialog: size becomes editable for model textures, with
  "Rescales UVs in N models", the users, and the largest size that fits.
- Optional: the same rescale in the Materials panel when a different-size
  texture is assigned to one track slot (today the tiling changes silently).
- Tests: scaling up then down restores UVs exactly; overflow, env-map and
  scroll refusals; speed scaling; undo; project round trip; export.
