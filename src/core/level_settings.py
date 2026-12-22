"""Verified fixed LevelHeader editing metadata and validation, without Qt/GL.

Local sources: structs.h:LevelHeader; tools/fileTypes/levelHeader.hpp;
game.c:load_level/aitable_init/level_music_start; camera.c:cam_set_fov;
tracks.c:set_fog/skydome_spawn; weather.c:weather_reset; audio.c:audio_init.
"""
from __future__ import annotations

from dataclasses import dataclass
import struct

from src.core.level_header import LevelCatalog, LevelHeader
from src.core.objects import ObjectDatabase
from src.core.rom import AssetError, AssetType, RomImage

SettingValue = int | float | tuple[int, ...]
Choices = tuple[tuple[int, str], ...]

# Names from local include/sequence_ids.h, in its implicit enum order.
SEQUENCE_NAMES: tuple[str, ...] = (
    "None", "None 2", "Amulet Theme", "Victory Theme", "Trophy Theme", "Ambient Grass",
    "Intro Cutscene", "Title Theme", "Darkmoon Caverns", "Jungle Falls", "Ancient Lake",
    "Frosty Village", "Secret Tune", "Fossil Canyon", "Hot Top Volcano", "Whale Bay",
    "Walrus Cove", "No Trophy For You", "Gold Balloons", "Collection Tune", "Main Lobby Area",
    "Party Pooper", "Everfrost Peak", "Wizpig Attacks", "Main Menu", "First Place",
    "Choose Your Racer", "Unknown 27", "Boss Challenge Victory", "Taj's Races",
    "Race Start Fanfare", "Greenwood Village", "Entranced", "Ambient Night", "Battle Theme",
    "Ambient Beach", "T.T.'s Theme", "Crescent Island", "Boss Challenge Failure", "Star City",
    "Boulder Canyon", "Ambient Unknown", "Spaceport Alpha", "Silver Coin 1", "Silver Coin 2",
    "Silver Coin 3", "Silver Coin 4", "Silver Coin 5", "Silver Coin 6", "Silver Coin 7",
    "Silver Coin 8", "Wizpig's Terror", "Boss Door Unlocked", "Wizpig's Final Challenge",
    "Key Collect", "Wizpig's Races", "Wizpig's Defeat", "Boss Challenges",
    "Wizpig Is Blasted Off", "Ending Party 1", "Ending Party 2", "Battle Victory",
    "Battle Lose", "Haunted Woods", "Ambient Haunted Woods", "Pirate Lagoon",
)


@dataclass(frozen=True)
class LevelField:
    key: str
    label: str
    group: str
    offset: int
    format: str
    minimum: int
    maximum: int
    description: str
    choices: Choices = ()

    @property
    def size(self) -> int:
        return struct.calcsize(">" + self.format)

    @property
    def is_float(self) -> bool:
        return "f" in self.format

    def read(self, data: bytes) -> SettingValue:
        values = struct.unpack_from(">" + self.format, data, self.offset)
        if self.is_float:
            values = tuple(round(v, 4) for v in values)
        return values[0] if len(values) == 1 else values


VEHICLE_CHOICES: Choices = ((0, "Car"), (1, "Hovercraft"), (2, "Plane"))
RACE_TYPE_CHOICES: Choices = ((0, "Race"), (1, "Unused type 1"), (3, "Race (Horseshoe Gulch type)"), (5, "Hub world"),
                              (6, "Cutscene"), (7, "Cutscene 2"), (8, "Boss race"), (64, "Battle challenge"),
                              (65, "Banana challenge"), (66, "Egg challenge"))
WORLD_CHOICES: Choices = ((-1, "None (keep previous)"), (0, "Central Area"), (1, "Dino Domain"), (2, "Sherbet Island"),
                          (3, "Snowflake Mountain"), (4, "Dragon Forest"), (5, "Future Fun Land"))
BOSS_CHOICES: Choices = ((0, "Tricky 1"), (1, "Bluey 1"), (2, "Smokey 1"), (3, "Tricky 2"), (4, "Bluey 2"),
                         (5, "Bubbler 1"), (6, "Bubbler 2"), (7, "Smokey 2"), (8, "Wizpig 1"), (9, "Wizpig 2"))
PROGRESS_LEVELS = 34  # save_data.c:379-398: 2 bits each in a 68-bit field.
TIME_RECORDS = 47  # save_data.c:498-546: 4 bytes per (race x vehicle) in a 190-byte block.
COLOUR_CYCLE_ENTRIES = range(57, 64)
PULSE_LIGHT_ENTRY = 64


def progress_level(raw: bytes) -> bool:
    kind = raw[0x4C]
    return kind == 0 or bool(kind & 0x40) or kind == 8


def time_record_slots(raw: bytes) -> int:
    return bin(raw[0x4E] & 7).count("1") if raw[0x4C] == 0 else 0


def save_layout(headers: tuple[bytes, ...]) -> tuple[tuple[int, ...], tuple[tuple[int, int], ...]]:
    """Which levels own progress bits and time-record slots, in save order."""
    return (tuple(i for i, raw in enumerate(headers) if progress_level(raw)),
            tuple((i, raw[0x4E] & 7) for i, raw in enumerate(headers) if raw[0x4C] == 0))
VEHICLE_MASK_CHOICES: Choices = tuple((mask, " + ".join(name for bit, name in VEHICLE_CHOICES if mask & (1 << bit))) for mask in range(1, 8))
LEVEL_FIELDS: tuple[LevelField, ...] = (
    LevelField("laps", "Laps", "Race and vehicles", 0x4B, "b", 1, 3,
               "Race length: 1–3 laps. The game result/save paths store three lap times.", ((1, "1 lap"), (2, "2 laps"), (3, "3 laps"))),
    LevelField("vehicle", "Default vehicle", "Race and vehicles", 0x4D, "b", 0, 2,
               "Default player vehicle. Keep it included in Allowed vehicles. Menus/modes can override this default.", VEHICLE_CHOICES),
    LevelField("available_vehicles", "Allowed vehicles", "Race and vehicles", 0x4E, "B", 1, 7,
               "Bit mask: Car=1, Hovercraft=2, Plane=4. Keep the default vehicle included.", VEHICLE_MASK_CHOICES),
    LevelField("checkpoint_sets", "Checkpoint sets: Car, Hover, Plane", "Race and vehicles", 0x4F, "3b", 0, 127,
               "Three comma-separated checkpoint set IDs, not AI lane numbers. Changed IDs must exist among this level's main checkpoints."),
    LevelField("ai_adv1", "Adventure 1 AI presets", "AI difficulty", 0x20, "5b", 0, 127,
               "Five AI preset IDs: first visit, race won, silver coins won, Tracks mode, trophy race (game.c:705 aitable_init). These select existing AI presets, not a percentage."),
    LevelField("ai_adv2", "Adventure 2 AI presets", "AI difficulty", 0x25, "5b", 0, 127,
               "Same five modes for Adventure 2. IDs are checked against the actual AI behavior table."),
    LevelField("skybox_id", "Skybox header ID", "Environment", 0x38, "h", -1, 255,
               "Existing stock skybox header ID. skydome_spawn uses the direct-header flag, bypassing object translation. -1 means no skydome. Refreshes the optional environment preview."),
    LevelField("fog_near", "Fog near", "Environment", 0x3A, "h", 0, 1023,
               "N64 fog position, not world distance. The game swaps reversed near/far, caps far at 1023 and ensures a minimum gap of 5."),
    LevelField("fog_far", "Fog far", "Environment", 0x3C, "h", 0, 1023,
               "N64 fog position. All five fog values zero disables default fog. Fog trigger objects can override defaults in-game."),
    LevelField("fog_color", "Fog RGB", "Environment", 0x3E, "3h", 0, 255,
               "Red, green, blue (0–255 each), stored as three big-endian signed16 fields. Enable Saved fog in the environment toolbar to preview these defaults."),
    LevelField("camera_fov", "Camera field of view (degrees)", "Environment", 0x9C, "b", 1, 89,
               "The game's cam_set_fov accepts strictly 0 < FOV < 90. Optional FOV preview uses this value without changing camera speed."),
    LevelField("background_color", "Background RGB", "Environment", 0x9D, "3B", 0, 255,
               "Default background clear color, RGB 0–255. Used behind the saved sky in the optional environment preview."),
    LevelField("background_bottom", "Multiplayer gradient bottom RGB", "Environment", 0xBE, "3B", 0, 255,
               "Multiplayer background gradient bottom color."),
    LevelField("background_top", "Multiplayer gradient top RGB", "Environment", 0xC1, "3B", 0, 255,
               "Multiplayer background gradient top color."),
    LevelField("music", "Music sequence", "Music", 0x52, "B", 0, 255,
               "Existing sequence ID, checked against the ROM's ALSeqFile count. 0 skips level music start; event objects can override it. Edit → Audio Browser plays every song."),
    LevelField("instruments", "Music channel mask", "Music", 0x54, "H", 0, 65535,
               "Raw 16-channel mask passed to music_dynamic_set. Accepts decimal, 0x hex or 0b binary. The Audio Browser plays the song with these channels."),
    LevelField("weather_density", "Weather density / enable", "Weather", 0x90, "h", 0, 32767,
               "0 disables initial weather. Positive values allocate snow particles (or enable rain). Editor caps new values at the largest stock header density to limit extra allocations."),
    LevelField("weather_type", "Weather type", "Weather", 0x92, "h", 0, 1,
               "0 Snow, 1 Rain. Used when density/enable is positive. Weather changes apply in-game; viewport weather preview is unavailable.", ((0, "Snow"), (1, "Rain"))),
    LevelField("weather_intensity", "Weather intensity", "Weather", 0x94, "B", 0, 255,
               "Raw byte; game multiplies it by 257 to obtain a weather intensity in 0–65535."),
    LevelField("weather_opacity", "Weather opacity", "Weather", 0x95, "B", 0, 255,
               "Raw byte; game multiplies it by 257 for weather opacity."),
    LevelField("weather_velocity", "Weather velocity X, Y, Z", "Weather", 0x96, "3h", -32768, 32767,
               "Three signed16 values, passed to weather_reset shifted left by 8. These are raw game units, not editor camera speed."),
    # Phase 6: the rest of the header (decomp readers in docs/FIXES_2026_12_PHASE6.md).
    LevelField("race_type", "Level type", "Race and vehicles", 0x4C, "B", 0, 66,
               "What the game does here: race, hub, boss, battle, cutscene (enums.h RaceType). Races, challenges and bosses each "
               "take 2 bits of the 68-bit progress save (34 levels, already full), so one can only become a race if another "
               "stops being one. Boss levels must be listed in MISC 67. Changing the set moves other levels' save bits.",
               RACE_TYPE_CHOICES),
    LevelField("world", "World", "Race and vehicles", 0x00, "b", -1, 5,
               "World the level belongs to: balloons, keys, trophies and silver coins count for it, and hubs show its "
               "key-door scene. -1 keeps the previous world (cutscenes). Races need a world from Dino Domain to Future Fun Land.",
               WORLD_CHOICES),
    LevelField("boss_race", "Boss setup", "Race and vehicles", 0xB8, "b", 0, 9,
               "Boss vehicle, AI and sounds for a boss-type level (objects.c:1236 gBossVehicles).", BOSS_CHOICES),
    LevelField("course_height", "Height ceiling", "Race and vehicles", 0x08, "f", -10000, 10000,
               "Racers are held below this height; planes stop climbing 50 units under it (racer.c:2744, 6642)."),
    LevelField("speed_cap", "Racer speed cap", "Race and vehicles", 0x4A, "b", 0, 127,
               "0 = off. Otherwise every racer's velocity is clamped to this value each frame (racer.c:4449). Stock: 0 everywhere."),
    LevelField("float_drag", "Floating racers lose distance", "Race and vehicles", 0x02, "b", 0, 1,
               "When on, a floating racer's race distance drops a little each frame, as on frozen water (racer.c:4810). "
               "Purpose uncertain; stock 0 everywhere."),
    LevelField("ai_skill", "AI skill per character", "AI difficulty", 0x0C, "10B", 0, 4,
               "Krunch, Bumper, Tiptup, Conker, Timber, Banjo, Drumstick, Pipsy, T.T., Diddy: 0 Master, 1 Expert, 2 Hard, "
               "3 Medium, 4 Easy (racer.c:309). Used in boss and Taj races and races with 7+ AI racers."),
    LevelField("trophy_ai_skill", "Trophy race AI skill per character", "AI difficulty", 0x16, "10B", 0, 4,
               "Same ten characters and values, used in trophy races (racer.c:307)."),
    LevelField("ai_chances", "Challenge AI chances (%)", "AI difficulty", 0x2A, "10b", 0, 100,
               "Percent chances for battle, banana and egg challenge AI (racer.c:709-803, 1079-1121): 1 attack, 2 pick the "
               "richest/poorest target, 3 target player 1, 4 go for a balloon, 6 egg, 7 bank or steal. 5, 8, 9 and 10 are unread."),
    LevelField("frame_caps", "Lowest frame rate per player count", "Performance", 0x04, "4B", 1, 6,
               "1-4 players. The game may slow its update to this many video frames per update when busy (video.c:309): "
               "2 = 30 fps, 3 = 20, 4 = 15. Lower values keep the frame rate up but can cause slowdown instead."),
    LevelField("sky_mode", "Sky mode", "Environment", 0x49, "b", -1, 1,
               "-1: flat scrolling sky texture (single player). 0: the skybox follows the camera. 1: the skybox stays where it spawns.",
               ((-1, "Flat textured sky"), (0, "Skybox follows camera"), (1, "Skybox stays fixed"))),
    LevelField("flat_sky_texture", "Flat sky texture", "Environment", 0xA4, "i", -1, 0xFFFF,
               "Texture ID for the flat sky (only with Sky mode -1). Add 32768 (0x8000) for a 3D texture; otherwise a 2D texture."),
    LevelField("flat_sky_repeat", "Flat sky repeat X, Y", "Environment", 0xA0, "2B", 1, 255,
               "Texture repeat for the flat sky. Must be at least 1 (the game divides by it)."),
    LevelField("flat_sky_scroll", "Flat sky scroll X, Y", "Environment", 0xA2, "2b", -128, 127, "Flat sky scroll speed per frame."),
    LevelField("colour_cycles", "Colour cycles (MISC entries)", "Environment", 0x74, "7i", -1, 63,
               "Seven MISC colour cycles (entries 57-63) used by track batches with an environment colour, the flat sky tint "
               "(first two) and lights. -1 = none. A cycle the level already uses cannot be removed: the game would read "
               "address 0xFFFFFFFF."),
    LevelField("pulse_light", "Pulsing light (MISC entry)", "Environment", 0xAC, "i", -1, 64,
               "MISC 64 pulsing light for track batches with the pulsing-light flag (Spaceport Alpha). -1 = none; an existing "
               "one cannot be removed."),
    LevelField("void_colour", "Void colour RGB", "Environment", 0xB4, "3B", 0, 255, "Colour drawn in the void below the track."),
    LevelField("use_void", "Draw the void", "Environment", 0xB7, "B", 0, 1, "1 draws the void colour (tracks.c:273).",
               ((0, "Off"), (1, "On"))),
    LevelField("force_aa", "Force anti-aliasing", "Environment", 0xBD, "b", 0, 1, "Nonzero turns on anti-aliasing for every track batch (tracks.c:326).",
               ((0, "Off"), (1, "On"))),
    LevelField("hud_flags", "HUD", "Environment", 0xBC, "B", 0, 3, "Bit 0 hides the minimap, bit 1 hides the whole player HUD (game_ui.c:692, 3585).",
               ((0, "Normal"), (1, "No minimap"), (2, "No HUD"), (3, "No HUD or minimap"))),
    LevelField("voice_limit", "Music voice limit", "Music", 0xB3, "B", 1, 32,
               "Voices the music may use (the player has 24; stock 18-28)."),
    LevelField("wave_subdivisions", "Wave grid subdivisions", "Water waves", 0x56, "B", 1, 8,
               "Wave mesh detail per block (two players always use 4). Sizes the wave memory, so it is capped at the stock maximum."),
    LevelField("wave_tiles", "Wave phase tiles", "Water waves", 0x57, "B", 1, 20,
               "Phase tile grid size. Sizes wave memory; capped at the stock maximum."),
    LevelField("wave1_step", "Wave 1 sine step", "Water waves", 0x58, "B", 0, 255, "Speed of the first sine wave."),
    LevelField("wave1_start", "Wave 1 phase start", "Water waves", 0x59, "B", 0, 255, "Starting phase of the first sine wave."),
    LevelField("wave1_height", "Wave 1 height", "Water waves", 0x5A, "h", -32768, 32767, "Amplitude in 1/256 units."),
    LevelField("wave2_step", "Wave 2 sine step", "Water waves", 0x5C, "B", 0, 255, "Speed of the second sine wave."),
    LevelField("wave2_start", "Wave 2 phase start", "Water waves", 0x5D, "B", 0, 255, "Starting phase of the second sine wave."),
    LevelField("wave2_height", "Wave 2 height", "Water waves", 0x5E, "h", -32768, 32767, "Amplitude in 1/256 units."),
    LevelField("wave_seed", "Wave height table size", "Water waves", 0x60, "h", 2, 187,
               "Height samples (rounded down to even). Sizes wave memory; capped at the stock maximum."),
    LevelField("wave_power", "Wave power", "Water waves", 0x62, "h", -32768, 32767, "Overall wave magnitude in 1/256 units."),
    LevelField("wave_min", "Wave edge damping", "Water waves", 0x64, "h", -32768, 32767, "Minimum amplitude factor near edges, 1/256 units."),
    LevelField("wave_shade", "Wave height shading", "Water waves", 0x66, "h", -32768, 32767, "How much height darkens or lightens vertex colours, 1/256 units."),
    LevelField("wave_texture", "Wave texture", "Water waves", 0x68, "H", 0, 0xFFFF, "Texture ID; add 32768 (0x8000) for a 3D texture."),
    LevelField("wave_uv_scale", "Wave texture repeat X, Y", "Water waves", 0x6A, "2B", 1, 255, "Texture repeat across the water."),
    LevelField("wave_uv_scroll", "Wave texture scroll X, Y", "Water waves", 0x6C, "2b", -128, 127, "Texture scroll speed."),
    LevelField("wave_view", "Wave view distance", "Water waves", 0x6E, "h", 3, 5, "Blocks drawn around the camera: 3 or 5 (two players always 3).",
               ((3, "3 blocks"), (5, "5 blocks"))),
    LevelField("wave_xlu", "Translucent water", "Water waves", 0x70, "B", 0, 1, "1 draws the waves translucent.", ((0, "Off"), (1, "On"))),
    LevelField("wave_double", "Double wave density", "Water waves", 0x71, "B", 0, 1, "1 doubles wave density and height.", ((0, "Off"), (1, "On"))),
)
FIELD_BY_KEY: dict[str, LevelField] = {field.key: field for field in LEVEL_FIELDS}


@dataclass(frozen=True)
class LevelReferences:
    ai_count: int
    music: Choices
    skyboxes: Choices
    max_weather_density: int
    checkpoint_sets: tuple[int, ...]
    index: int = -1
    headers: tuple[bytes, ...] = ()  # Every level's current header (budgets across levels).
    boss_levels: frozenset[int] = frozenset()  # Boss race levels in MISC 67.
    texture_counts: tuple[int, int] = (0, 0)  # 2D, 3D.


def base_references(rom: RomImage, catalog: LevelCatalog, database: ObjectDatabase) -> LevelReferences:
    # audio.c loads its sequence file from ASSET_AUDIO_TABLE entry4.
    audio_index = rom.section(AssetType.AUDIO_TABLE)
    sequence_offset = struct.unpack_from(">I", audio_index, 4 * 4)[0]
    audio = rom.section(AssetType.AUDIO)
    if sequence_offset + 4 > len(audio):
        raise AssetError("Music sequence header is outside the audio section")
    count = struct.unpack_from(">h", audio, sequence_offset + 2)[0]
    if not 1 <= count <= 256 or sequence_offset + 4 + count * 8 > len(audio):
        raise AssetError("Invalid music sequence count")
    music = tuple((i, SEQUENCE_NAMES[i] if i < len(SEQUENCE_NAMES) else f"Sequence {i}") for i in range(count))
    sky_ids = sorted({level.header.skybox_id for level in catalog.levels})
    skies = tuple((i, "None" if i == -1 else database.definitions[i].name) for i in sky_ids)
    density = max(struct.unpack_from(">h", level.header.raw_data, 0x90)[0] for level in catalog.levels)
    return LevelReferences(rom.count(AssetType.AI_BEHAVIOUR), music, skies, density, (),
                           texture_counts=(rom.count(AssetType.TEXTURES_2D), rom.count(AssetType.TEXTURES_3D)))


def texture_problem(value: int, references: LevelReferences) -> str:
    count = references.texture_counts[1] if value & 0x8000 else references.texture_counts[0]
    if not 0 <= value <= 0xFFFF or count and (value & 0x7FFF) >= count:
        return f"texture {value & 0x7FFF} is outside the {'3D' if value & 0x8000 else '2D'} texture table"
    return ""


def field_choices(field: LevelField, references: LevelReferences) -> Choices:
    if field.key == "music":
        return references.music
    if field.key == "skybox_id":
        return references.skyboxes
    return field.choices


def validate_header_edit(base: bytes, raw: bytes, references: LevelReferences) -> None:
    if len(raw) != 0xC8 or len(base) != 0xC8:
        raise AssetError("Editing requires the full 0xC8 serialized LevelHeader")
    LevelHeader.from_bytes(raw)
    allowed = {offset for field in LEVEL_FIELDS for offset in range(field.offset, field.offset + field.size)}
    if any(a != b and i not in allowed for i, (a, b) in enumerate(zip(base, raw))):
        raise AssetError("Protected or unknown LevelHeader bytes must stay unchanged")
    for field in LEVEL_FIELDS:
        old, new = field.read(base), field.read(raw)
        before = old if isinstance(old, tuple) else (old,)
        after = new if isinstance(new, tuple) else (new,)
        for a, b in zip(before, after):
            if a == b:
                continue  # Preserve unsupported original values in unrelated fields.
            if not field.minimum <= b <= field.maximum:
                raise AssetError(f"{field.label}: expected {field.minimum}..{field.maximum}")
            choices = field_choices(field, references)
            if choices and b not in {value for value, _ in choices}:
                raise AssetError(f"{field.label}: choose an existing supported reference")
            if field.key.startswith("ai_") and not 0 <= b < references.ai_count:
                raise AssetError(f"AI preset ID must be in 0..{references.ai_count - 1}")
            if field.key == "checkpoint_sets" and b not in references.checkpoint_sets:
                raise AssetError("Checkpoint set does not exist among this level's main checkpoints")
            if field.key == "weather_density" and b > references.max_weather_density:
                raise AssetError(f"Weather density is capped at stock maximum {references.max_weather_density}")
            if field.key == "colour_cycles" and b != -1 and b not in COLOUR_CYCLE_ENTRIES:
                raise AssetError("Colour cycles must be MISC entries 57-63 or -1")
            if field.key == "pulse_light" and b not in (-1, PULSE_LIGHT_ENTRY):
                raise AssetError("The pulsing light must be MISC entry 64 or -1")
            if field.key in ("colour_cycles", "pulse_light") and b == -1:
                raise AssetError(f"{field.label}: an existing reference cannot be removed (the track model may use it)")
            if field.key in ("flat_sky_texture", "wave_texture") and not (field.key == "flat_sky_texture" and b == -1):
                problem = texture_problem(b, references)
                if problem:
                    raise AssetError(f"{field.label}: {problem}")
    if base[0x4D:0x4F] != raw[0x4D:0x4F]:
        vehicle, mask = raw[0x4D:0x4F]
        if vehicle > 2 or not 1 <= mask <= 7 or not mask & (1 << vehicle):
            raise AssetError("Allowed vehicles must include the default vehicle")
    _check_level_role(base, raw, references)


def _check_level_role(base: bytes, raw: bytes, references: LevelReferences) -> None:
    """Cross-level rules for type, world, sky and the save budgets (only for changed values)."""
    world = struct.unpack_from(">b", raw, 0)[0]
    if raw[0x49] != base[0x49] or raw[0xA4:0xA8] != base[0xA4:0xA8]:
        if struct.unpack_from(">b", raw, 0x49)[0] == -1:
            texture = struct.unpack_from(">i", raw, 0xA4)[0]
            if texture == -1 or texture_problem(texture, references):
                raise AssetError("The flat sky (Sky mode -1) needs a valid flat sky texture")
    if raw[0x4C] != base[0x4C] and raw[0x4C] == 8 and references.index >= 0 \
            and references.index not in references.boss_levels:
        raise AssetError("A boss level must be listed in MISC 67 (Boss cutscene levels); the game searches it without a bound")
    if (raw[0x4C] != base[0x4C] or raw[0:1] != base[0:1]) and raw[0x4C] == 0 and world <= 0:
        raise AssetError("A race needs a world from Dino Domain to Future Fun Land (the results screen indexes by world)")
    if not references.headers or not 0 <= references.index < len(references.headers):
        return
    headers = list(references.headers)
    old = headers[references.index]
    headers[references.index] = raw
    if progress_level(raw) and not progress_level(old):
        used = sum(progress_level(h) for h in headers)
        if used > PROGRESS_LEVELS:
            raise AssetError(f"The progress save holds {PROGRESS_LEVELS} races, challenges and bosses, and {used} would "
                             "need it. Change another level to a hub or cutscene first.")
    if time_record_slots(raw) > time_record_slots(old):
        used = sum(time_record_slots(h) for h in headers)
        if used > TIME_RECORDS:
            raise AssetError(f"The time-record save holds {TIME_RECORDS} race and vehicle pairs, and {used} would need "
                             "it. Remove a vehicle from another race first.")


def write_field(raw: bytes, key: str, value: SettingValue) -> bytes:
    field = FIELD_BY_KEY.get(key)
    if field is None:
        raise AssetError("This level field is protected or unknown")
    values = value if isinstance(value, tuple) else (value,)
    expected = len(struct.unpack_from(">" + field.format, raw, field.offset))
    if field.is_float:
        if len(values) != expected or any(type(v) not in (int, float) or v != v or abs(v) == float("inf") for v in values):
            raise AssetError(f"{field.label} needs {expected} number(s)")
        values = tuple(float(v) for v in values)
    elif len(values) != expected or any(type(v) is not int for v in values):
        raise AssetError(f"{field.label} needs {expected} integer value(s)")
    result = bytearray(raw)
    try:
        struct.pack_into(">" + field.format, result, field.offset, *values)
    except struct.error as error:
        raise AssetError(str(error)) from error
    return bytes(result)
