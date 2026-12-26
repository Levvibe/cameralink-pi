from pathlib import Path

from app.presets import BUILTIN_PRESETS, PresetStore


def test_builtin_ids_are_unique():
    ids = [preset["id"] for preset in BUILTIN_PRESETS]
    assert len(ids) == len(set(ids))


def test_custom_preset_round_trip(tmp_path: Path):
    store = PresetStore(tmp_path / "presets.json")
    created = store.create({"name": "Test", "description": "", "required_mode": "M", "values": {"iso": "100"}, "notes": []})
    assert store.get(created["id"])["values"]["iso"] == "100"
    assert store.delete(created["id"]) is True
    assert store.get(created["id"]) is None


def test_builtin_presets_cannot_be_deleted(tmp_path: Path):
    store = PresetStore(tmp_path / "presets.json")
    assert store.delete("builtin-stars") is False


def test_indoor_soft_lighting_preset_is_included():
    preset = next(item for item in BUILTIN_PRESETS if item["id"] == "builtin-indoor-soft")
    assert preset["required_mode"] == "Av"
    assert preset["values"]["iso"] == "800"
    assert preset["values"]["aperture"] == "4"
