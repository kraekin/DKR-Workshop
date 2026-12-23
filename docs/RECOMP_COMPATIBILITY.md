# Exporting mods for DKR-R, the recompiled game

Checked 2026-12-22 against DKR-R v1.0.22, commit `3be6b91`. The October study is
further down.

**Result: a custom course can be exported as a DKR-R track mod (`.dkrmap`).** It is
added next to the original courses, up to the game's limit of 128 levels, instead of
replacing one. The Workshop does not have this export yet. A throwaway script made the
packages for the checks below, and nothing has been run in DKR-R itself.

## The two ways in

| | `.dkrmap` track package | `.xdelta` patch (already in the Workshop) |
| --- | --- | --- |
| Edited original course | Accepted | Accepted (9 of 9 in the Phase 11 test ROM) |
| Imported track with its own textures | Accepted | **Refused** |
| Course using new object types | No place for them in the format | **Refused** |
| Custom music | MP3, WAV or a converted MIDI song | **Refused** when the instruments differ |
| Edited racer data, text, particles, ghosts | Not part of the format | Not imported |

## How it was checked

DKR-R's own `custom_tracks.cpp` (`inspect_package`, `prepare_tracks`) was compiled
outside the game. Its ZIP reader and Windows long-path prefix were stubbed out, and
zlib stood in for miniz. Four courses were packaged from Workshop projects: the guide's
example track, Whale Bay, Greenwood Village and Crescent Island.

- All four were accepted, for offline and online use, as level 65.
- For the example track, the model DKR-R would serve is byte-identical to the one in
  the Workshop ROM, apart from the minimap sprite number. Its five textures got the same
  numbers, 1416 to 1420. In the header only the three model and map numbers differ.
- The patch route used `legacy_mod_format.cpp` (`analyze`) and
  `legacy_track_materialize.cpp` (`prepare_track_bank`) on whole test ROMs. It looks
  assets up by their original numbers, so anything the Workshop adds past the end of a
  table is "absent".

## What an exporter has to do

Sources: DKR-R `docs/CUSTOM_TRACKS.md`, `tools/blender/track_lab/dkrmap.py` and
`level_model_encoder.py`.

1. Take the final level header, both object maps, the name and the track model from the
   export, after props are merged.
2. Header: set world (0x00) to 6, and zero 0x34, 0x36 and 0xBA, which DKR-R fills in.
3. Model: renumber its own textures to `0x7000 + n` in the order they are listed. Store
   the header and texture table in one uncompressed DEFLATE block, and check that the
   result still unpacks in place (`geometry.verify_geometry_stream`).
4. A changed minimap goes in as one 2D texture and one sprite, also from `0x7000`.
   An unchanged one keeps its number.
5. Original textures with edited pixels must be turned into textures of the package.
6. Refuse, with a reason, courses that use new object types or models, and list the
   project's other edits that a track package cannot carry.
7. Songs: convert to DKR-R's `.cseq` or ship a recording. Not tried.

## Open points

- **Game version.** The Workshop uses USA 1.1, and DKR-R also accepts USA 1.0. Version
  1.0 has fewer original textures (1,401 against 1,416), so original texture numbers may
  not match there. A course's own textures are not affected. DKR-R's code does not read
  the `builtFrom` note, so nothing would warn the player.
- **Sharing.** DKR-R's `ASSET_POLICY.md` rules out extracted game data. An edited original
  course carries that course's model and maps. The example track has its own model and
  textures, but its header still starts from the original.
- New textures and minimaps only appear after DKR-R is restarted.

## Code mods

DKR-R loads code mods (`.nrm`), written in C with the kit in its `modding/` folder. That
is a possible home for new items or behaviours, without the Workshop patching the game
program. Extra courses need no code: `.dkrmap` already does that. DKR-R's own custom HUD
editor is switched off in current builds (`docs/HUD-WORKSHOP.md`). None of this was tried.

# October study and the whole-ROM fork

> **History.** Written for v1.0.12. The fork and its previews are not in this folder any more.

Research date: 2026-10-30. User confirmed ThatGuyMcd/DKR-R.
Upstream main inspected at commit d457741b57afff8d2ec96b2307f11c1340a4162f
(reported v1.0.12). This is a source-based feasibility assessment, not a runtime
compatibility claim. No implementation phase, fork, test ROM or emulator run.

## Workshop export behavior

src/core/rom.py requires clean USA Rev1/us.v80, SHA-1
6d96743d46f8c0cd0edb0ec5600b003c89b93755. Its master asset table starts at
0xED0E0, and section data starts at 0xED1B0.
src/core/editing.py::_assemble_rom rebuilds asset sections and master offsets,
retains original ROM length and writes N64 checksums at 0x10..0x17. It preserves
the program preceding the asset table. Local authoritative reference:
research/Diddy-Kong-Racing/src/asset_loading.c; pi_init loads the master table,
and asset loads resolve section starts relative to __ASSETS_LUT_END.

## What upstream already supports

- ROM_SETUP.md: original US v77 and v80 only; legacy patches belong in Mods /
  Hacks, not the game ROM picker.
- rom_revision.cpp::inspect: normalized whole-ROM XXH3 identity selects native
  v77/v80 CPU payloads; an edited ROM is rejected.
- legacy_mod_import.cpp: accepts .xdelta or ZIP containing .xdelta; reconstructs
  target bytes against a user's original ROM with xdelta3.
- legacy_mod_format.cpp::AssetImage: supports both source layouts, reads the
  actual master offsets, and can discover a relocated valid asset directory.
- analyze compares records, including decoded compressed records. Program-byte
  comparison explicitly excludes checksum bytes 0x10..0x17. Unknown patches
  can be structurally detected; this is not a fixed patch-hash whitelist.
- Track roots require race type 0 or bit 0x40 and a changed model, either object
  map, or header. A name/texture/shared-model-only edit does not itself identify
  a track root. Hubs and whole-game Adventure replacement are not implied.
- legacy_mod_dependencies.cpp traverses track geometry, maps, object headers,
  sprites, textures, object models and animation dependencies. Format and size
  checks can refuse content (e.g. combined maps over 512 placements).
- legacy_track_materialize.cpp prepares isolated course banks and reports
  excluded changed records; other stock courses/global state stay original.
- CUSTOM_TRACKS.md: .dkrmap adds courses through data/table hooks. Covers level
  headers, maps, names, models, 3D/2D textures and sprites; uses runtime ID
  fixups, explicit structure/collectables map slots and patchable model prefix.
  It is not a general shared object-header/model/animation overlay format.

## Recommended sequence

1. Small offline compatibility proof using the existing xdelta importer:
   original v80 + Workshop project -> edited bytes -> xdelta patch. Validate
   patch reconstruction and upstream analysis/dependency reports headlessly.
   User performs any in-game verification, following project preferences.
2. If that succeeds, scope a Workshop Export for DKR-R action, initially with
   explicit supported edit categories and excluded-edit reporting. A .dkrmap
   exporter is an alternative for standalone additive courses, requiring ID,
   map-slot, texture, minimap and compression-prefix conversion.
3. For whole edited-ROM/Adventure fidelity, investigate an upstream extension
   or compatibility fork. Validate the original base, compare protected program
   bytes (allow checksum changes), bind the v80 CPU payload explicitly, serve
   the edited asset tables/data consistently, audit native stock assumptions,
   isolate saves and identify content for caches and any later online work.
   Merely removing one ROM hash check does not prove compatibility.

No path is verified to reproduce all Workshop changes yet. Next requires a
separately authorized implementation milestone; research itself is complete.

## Primary sources

- https://github.com/ThatGuyMcd/DKR-R/blob/main/docs/ROM_SETUP.md
- https://github.com/ThatGuyMcd/DKR-R/blob/main/docs/ARCHITECTURE.md
- https://github.com/ThatGuyMcd/DKR-R/blob/main/docs/CUSTOM_TRACKS.md
- https://github.com/ThatGuyMcd/DKR-R/blob/main/runtime-recomp/src/game/rom_revision.cpp
- https://github.com/ThatGuyMcd/DKR-R/blob/main/runtime-recomp/src/game/mods/legacy_mod_import.cpp
- https://github.com/ThatGuyMcd/DKR-R/blob/main/runtime-recomp/src/game/mods/legacy_mod_format.cpp
- https://github.com/ThatGuyMcd/DKR-R/blob/main/runtime-recomp/src/game/mods/legacy_mod_dependencies.cpp
- https://github.com/ThatGuyMcd/DKR-R/blob/main/runtime-recomp/src/game/mods/legacy_track_materialize.cpp

## Selected route and implemented preview

The user selected the whole-ROM fork route and required approval before any
Workshop code change. Workshop code remains unchanged. A separate local fork is
at research/DKR-R-workshop, branch workshop-whole-rom. It now builds a Windows
x64 preview using a reviewed v80 ELF prepared from the authoritative LOCAL
source. All 3,829 functions were generated with existing native hooks.

The fork validates original v80/program provenance, installs the complete edited
cartridge before guest entry, retains IDs and relocated tables, and scopes its
profile to the edited image. It has an offline Windows ROM picker and CLI.

Preview: artifacts/DKR-R-Workshop-preview/DKR-R-Workshop.exe. See the fork's
docs/WORKSHOP_ROM.md and docs/notes/2026-10-30-workshop-rom.md for exact tests,
limitations and the outstanding historical snapshot-pin tooling result.
Native parser/actual PI/in-memory Workshop export checks pass. Gameplay/GPU
acceptance is reserved for the user; no gameplay/test ROM was generated and no
game/emulator was launched. The earlier xdelta recommendation is superseded by
this user-selected implementation route.

## Stock-client direction (user follow-up)

The user reports the preview works with an edited ROM and now prefers official
DKR-R compatibility for sharing hacks. Current upstream ROM setup still requires
clean cartridge identities. Exporter changes alone cannot make a changed whole
ROM match the original whole-ROM hash. Standard .xdelta/.dkrmap imports are the
existing stock-client routes, with the previously documented selective-course
limitations. Full edited-game fidelity should target an upstream whole-asset
mode, using the local fork as working evidence if a contribution is requested.
No upstream contact/submission or Workshop code change is authorized by this
assessment alone; preserve the existing proof and ask before Workshop changes.


## Minimal preview after user gameplay confirmation

At the user's request, removed the optional Windows Workshop picker source,
target and executable. The separate minimal package is
artifacts/DKR-R-Workshop-minimal; its existing DKR-R.exe takes --rom (original
USA 1.1) and --workshop-rom (Workshop export). The prior working preview remains
preserved. Retained only the runtime validation/cartridge handoff and profile/
offline/mod-isolation integration, plus necessary local v80-only build support
and host-only tests. The user has no v77 original; Workshop targets v80 only.

Windows x64 was rebuilt as 1.0.12-workshop-minimal.1. The repeated 62 native ROM
checks, actual librecomp PI DMA/PIO/reload, four real in-memory Workshop exports
and four packaged executable startup refusals pass. No Workshop application
code, generated guest code, dependency pins or user ROM files changed. The
historical frozen-source tooling mismatch remains explicit. See the minimal
package README and fork investigation notes for launch and final host results.
No game was launched; fresh gameplay confirmation belongs to the user.
