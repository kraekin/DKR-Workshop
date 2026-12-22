"""Artwork pickers, named reference lists and the particle preview's artwork and movement."""
from __future__ import annotations

from pathlib import Path
import struct

import pytest

from src.core import id_lists, particles, references
from src.core.editing import EditSession
from src.core.rom import AssetType, RomImage

DESC, BEH = particles.DESCRIPTORS, particles.BEHAVIOURS


@pytest.fixture(scope="module")
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob("*.z64")))


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


# Named lists ------------------------------------------------------------------------------------

def test_hud_portrait_names_match_the_pictures(rom: RomImage) -> None:
    """The game draws slot HUD_SPRITE_PORTRAIT + characterId (game_ui.c:1218); names checked against the pictures."""
    pictures = {122: "Krunch", 123: "Bumper", 124: "Tiptup", 126: "Conker", 125: "Timber", 127: "Banjo",
                128: "Drumstick", 129: "Pipsy", 130: "T.T.", 131: "Diddy"}
    ids = struct.unpack_from(">66H", rom.section(AssetType.HUD_ELEMENT_IDS))
    names = {slot: name for slot, name in enumerate(id_lists.HUD_SLOTS) if name.startswith("Portrait: ")}
    assert names == {slot: f"Portrait: {pictures[ids[slot] & 0x3FFF]}" for slot in range(56, 66)}


def test_reference_lists_name_every_choice(rom: RomImage) -> None:
    session = EditSession(rom)
    texts = references.game_text_choices(session)
    assert texts[0] == (255, "255: None") and len(texts) == 86 and "Door: balloons needed" in dict(texts)[42]
    objects = dict(references.object_choices(session))
    assert objects[-1] == "-1: None" and any(name.endswith("LevelDoor") for name in objects.values())
    emitters = dict(references.particle_choices(session, "behaviour"))
    assert "SmartieTree" in emitters[26] and emitters[1].endswith("unused")
    assert len(references.particle_choices(session, "descriptor")) == 70
    assert dict(references.colour_cycle_choices())[-1] == "-1: None"
    assert references.parameter_choices(session, "messageId", "", 255)[0] == (255, "255: None")
    assert references.parameter_choices(session, "unkB", "Message ID", -1)[0] == (-1, "-1: None")
    assert references.parameter_choices(session, "objectIdToSpawn", "", 5)[0][0] == -1
    assert references.parameter_choices(session, "scale", "", 5) == []
    assert references.choice_value("26: Emitter · used by X") == "26" and references.choice_value("abc") == "abc"
    assert references.encode_texture(references.TEXTURE_3D, 5) == 0x8005
    assert references.decode_texture(0x8005) == (references.TEXTURE_3D, 5)


# Game Data -------------------------------------------------------------------------------------

def test_particle_texture_is_chosen_by_picture(app, rom: RomImage) -> None:
    from src.ui.data_editor import GameDataWindow
    session = EditSession(rom)
    window = GameDataWindow(session)
    row = [f.key for f in particles.DESCRIPTOR.fields].index("texture")
    window.select_entry(DESC, 0)
    field = window.field_at(row, 0)
    assert window.picker(field, row) == {"kinds": (references.SPRITE,), "current": (references.SPRITE, 170)}
    assert window.table.item(row, 0).text() == "Sprite 170"
    asked = []
    window._pick = lambda spec, title: asked.append(spec) or (references.SPRITE, 171)
    assert window.pick_cell(row, 0) and particles.DESCRIPTOR.value(session.current_asset(DESC, 0), 0, "texture") == 171
    window.select_entry(DESC, 13)
    assert window.picker(field, row)["kinds"] == references.TEXTURES
    window._pick = lambda spec, title: (references.TEXTURE_3D, 5)
    assert window.pick_cell(row, 0) and particles.DESCRIPTOR.value(session.current_asset(DESC, 13), 0, "texture") == 0x8005
    window.select_entry(DESC, 11)  # a line: "no texture" is allowed
    assert window.picker(field, row)["allow_none"] and window.table.item(row, 0).text() == "No texture"
    window._pick = lambda spec, title: None  # cancelled
    assert not window.pick_cell(row, 0)
    window.close()


def test_id_lists_pick_by_picture_and_keep_their_rules(app, rom: RomImage) -> None:
    from src.ui.data_editor import GameDataWindow
    session = EditSession(rom)
    window = GameDataWindow(session)
    window.select_entry(AssetType.HUD_ELEMENT_IDS)
    ident = id_lists.HUD.fields[1]
    assert window.picker(ident, 0) == {"kinds": (references.TEXTURE_2D,), "current": (references.TEXTURE_2D, 294),
                                       "minimum_frames": 8}
    assert window.picker(ident, 20) is None and window.choices(ident, 20)[0][1].endswith("dome")
    window._pick = lambda spec, title: (references.TEXTURE_2D, 292)
    assert not window.pick_cell(0, 1) and "8 frame" in window.status.text()
    window.select_entry(AssetType.WEATHER_PARTICLES)
    window._pick = lambda spec, title: (references.TEXTURE_3D, 7)
    assert window.pick_cell(0, 1)
    weather = session.current_asset(AssetType.WEATHER_PARTICLES, 0)
    assert id_lists.WEATHER.value(weather, 0, "table") == 1 and id_lists.WEATHER.value(weather, 0, "id") == 7
    assert window.picker(id_lists.WEATHER.fields[1], 3)["kinds"] == (references.SPRITE,)
    window.select_entry(BEH, 10)
    loop = [f.key for f in particles.BEHAVIOUR.fields].index("colour_loop")
    assert window.table.item(loop, 0).text() == "-1: None"
    assert window.commit_cell(loop, 0, "59: Colour cycle") and \
        particles.BEHAVIOUR.value(session.current_asset(BEH, 10), 0, "colour_loop") == 59
    window.select_entry(AssetType.FONTS)
    slot = window.choices(window.field_at(0, 0), 0)
    assert slot[0] == (0, "0: texture 89") and slot[-1] == (255, "255: No glyph")
    window.close()


def test_asset_picker_grid_filters_and_returns_a_choice(app, rom: RomImage) -> None:
    from src.ui.asset_picker import NONE, AssetPicker
    session = EditSession(rom)
    dialog = AssetPicker(session, (references.SPRITE,), (references.SPRITE, 170))
    assert dialog.grid.count() == rom.count(AssetType.SPRITES) and dialog.grid.currentRow() == 170
    dialog.search.setText("17")
    shown = [dialog.grid.item(i).data(256) for i in range(dialog.grid.count()) if not dialog.grid.item(i).isHidden()]
    assert 170 in shown and 5 not in shown
    dialog._choose()
    assert dialog.result_value == (references.SPRITE, 170)
    textures = AssetPicker(session, references.TEXTURES, (references.TEXTURE_2D, 294), minimum_frames=8, allow_none=True)
    visible = [textures.grid.item(i).data(256) for i in range(textures.grid.count()) if not textures.grid.item(i).isHidden()]
    assert 294 in visible and all(textures.art.info(references.TEXTURE_2D, i)[2] >= 8 for i in visible)
    textures.table.setCurrentIndex(1)
    assert textures.kind == references.TEXTURE_3D and textures.grid.count() == rom.count(AssetType.TEXTURES_3D)
    textures._choose_none()
    assert textures.result_value == NONE


# Other editors ---------------------------------------------------------------------------------

def test_level_settings_and_global_objects_offer_pictures_and_names(app, rom: RomImage, monkeypatch) -> None:
    from src.ui import asset_picker
    from src.ui.global_objects import GlobalObjectsDialog
    from src.ui.object_inspector import CHOICES_ROLE, PICKER_ROLE, LevelSettingsPanel
    session = EditSession(rom)
    panel = LevelSettingsPanel()
    panel.session = session
    level = next(level for level in session._catalog.levels if level.index == 8)
    panel.show_level(level)
    items = {}
    for g in range(panel.tree.topLevelItemCount()):
        group = panel.tree.topLevelItem(g)
        for c in range(group.childCount()):
            items[group.child(c).text(0).split(" · ")[0]] = group.child(c)
    wave = items["Wave texture"]
    spec = wave.data(1, PICKER_ROLE)
    assert spec["kinds"] == references.TEXTURES and "texture" in wave.text(1)
    assert items["Flat sky texture"].data(1, PICKER_ROLE)["allow_none"]
    edits = []
    panel.edit_requested.connect(lambda *args: edits.append(args))
    monkeypatch.setattr(asset_picker, "pick_asset", lambda *a, **k: (references.TEXTURE_3D, 3))
    delegate = panel.tree.itemDelegate()
    from PySide6.QtCore import QPersistentModelIndex
    delegate.pick(QPersistentModelIndex(panel.tree.indexFromItem(wave, 1)), spec, session)
    app.processEvents()
    assert edits and edits[-1][1] == "wave_texture" and edits[-1][2] == 0x8003
    dialog = GlobalObjectsDialog(session, 42)
    found = {}
    for g in range(dialog.properties.topLevelItemCount()):
        group = dialog.properties.topLevelItem(g)
        for c in range(group.childCount()):
            item = group.child(c)
            found[item.data(1, 257)] = item
    assert found["shadow_texture"].data(1, PICKER_ROLE)["kinds"] == references.TEXTURES
    assert "SmartieTree" in found["particle_0_behaviour"].text(1)
    assert found["particle_0_descriptor"].data(1, CHOICES_ROLE)[13][1].startswith("13: Particle")
    assert found["misc_0"].data(1, CHOICES_ROLE)[0][0] == 0
    dialog.close()


# Particle preview --------------------------------------------------------------------------------

def test_preview_animates_frames_and_moves_forward_particles(rom: RomImage) -> None:
    smoke = rom.read_asset(DESC, 0)  # sprite 170, animates forward, no loop
    exhaust = rom.read_asset(BEH, 10)
    preview = particles.ParticlePreview(smoke, exhaust, frames=16)
    preview.step(12)
    step = particles.DESCRIPTOR.value(smoke, 0, "frame_step")
    assert preview.particles and all(p.frame == pytest.approx(min(step * p.age, 16 - 0.001)) for p in preview.particles)
    assert max(p.frame for p in preview.particles) > 0
    preview.step(200)
    assert all(0 <= p.frame < 16 for p in preview.particles)
    leaves = particles.ParticlePreview(rom.read_asset(DESC, 13), rom.read_asset(BEH, 26), seed=3)
    leaves.step(60)
    falling = particles.ParticlePreview(struct.pack(">B", 2) + struct.pack(">B", 1) + rom.read_asset(DESC, 13)[2:],
                                        rom.read_asset(BEH, 26), seed=3)
    falling.step(60)
    # Forward particles lose height at a steady rate; ordinary ones accelerate downwards.
    assert min(p.y for p in leaves.particles) > min(p.y for p in falling.particles)
    trail = particles.ParticlePreview(rom.read_asset(DESC, 11), rom.read_asset(BEH, 23), moving=True)
    trail.step(10)
    assert len({round(p.x, 3) for p in trail.particles}) > 5


def test_window_preview_uses_the_particle_artwork(app, rom: RomImage) -> None:
    from src.ui.data_editor import GameDataWindow
    session = EditSession(rom)
    window = GameDataWindow(session)
    window.select_entry(DESC, 8)
    preview = window.preview
    assert preview.art_key == (references.SPRITE, 100) and preview.model is not None
    assert preview.model.frames == window.art.info(references.SPRITE, 100)[2]
    preview._tick()
    image = preview._image(0, (255, 255, 255), 0.0)
    assert image is not None and not image.isNull()
    window.select_entry(DESC, 11)
    assert preview.art_key is None and preview.model.moving
    window.close()


def test_preview_is_resizable_and_keeps_its_height(app, rom: RomImage) -> None:
    from src.ui.data_editor import GameDataWindow
    window = GameDataWindow(EditSession(rom))
    window.resize(1400, 1000)
    window.show()
    app.processEvents()
    window.select_entry(DESC, 4)
    first = window.record_split.sizes()
    assert first[0] == 0 and first[1] >= 300  # the preview starts at about half the page
    window.record_split.setSizes([0, first[1] + 150, first[2] - 150])
    window.record_split.splitterMoved.emit(first[1] + 150, 2)
    window.select_entry(AssetType.HUD_ELEMENT_IDS)  # no preview here
    app.processEvents()
    assert window.record_split.sizes()[1] == 0
    window.select_entry(BEH, 10)
    app.processEvents()
    assert window.record_split.sizes()[1] == first[1] + 150
    window.close()
