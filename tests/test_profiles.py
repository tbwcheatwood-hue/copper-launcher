"""Multi-profile store, switching, and import/export tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from copper_launcher.config import profiles as profiles_module
from copper_launcher.config.profiles import (
    ProfileError,
    ProfileStore,
    ProfileValidationError,
    export_bundle,
    import_bundle,
    migrate_payload,
)

REQUIRED_PROFILES = {"Default", "Dev", "Gaming", "Homelab"}


def _profile_steps(profile) -> list:
    if isinstance(profile, dict):
        for key in ("steps", "apps", "sequence", "entries"):
            if isinstance(profile.get(key), list):
                return profile[key]
        raise AssertionError(f"Profile dict has no steps: {sorted(profile)}")
    for key in ("steps", "apps", "sequence", "entries"):
        value = getattr(profile, key, None)
        if isinstance(value, list):
            return value
    raise AssertionError(f"Profile object has no steps: {profile!r}")


def _make_profile(name: str, steps: list[dict]):
    profile_cls = getattr(profiles_module, "Profile", None)
    if isinstance(profile_cls, type):
        try:
            return profile_cls(name=name, steps=steps)
        except TypeError:
            pass
    return {"name": name, "steps": steps}


def test_ensure_defaults_seeds_expected_profiles():
    store = ProfileStore()
    store.ensure_defaults()
    names = set(store.list_profiles())
    assert REQUIRED_PROFILES <= names
    assert store.get_active_profile() in names
    for name in REQUIRED_PROFILES:
        profile = store.load_profile(name)
        steps = _profile_steps(profile)
        assert isinstance(steps, list) and steps
        assert all(isinstance(step, dict) and step.get("key") for step in steps)


def test_switch_profile_updates_active_and_returns_steps():
    store = ProfileStore()
    store.ensure_defaults()
    result = store.switch_profile("Dev")
    steps = result if isinstance(result, list) else _profile_steps(store.load_profile("Dev"))
    assert isinstance(steps, list) and steps
    assert store.get_active_profile() == "Dev"
    assert ProfileStore().get_active_profile() == "Dev"
    with pytest.raises(ProfileError):
        store.switch_profile("NoSuchProfile")


def test_set_active_profile_rejects_unknown():
    store = ProfileStore()
    store.ensure_defaults()
    store.set_active_profile("Gaming")
    assert store.get_active_profile() == "Gaming"
    with pytest.raises(ProfileError):
        store.set_active_profile("Missing")


def test_save_load_and_delete_profile():
    store = ProfileStore()
    store.ensure_defaults()
    steps = [{"key": "ollama"}, {"key": "brave"}]
    store.save_profile(_make_profile("Custom", steps))
    assert "Custom" in store.list_profiles()
    loaded = store.load_profile("Custom")
    assert [s["key"] for s in _profile_steps(loaded)][:2] == ["ollama", "brave"]
    store.delete_profile("Custom")
    assert "Custom" not in store.list_profiles()
    with pytest.raises(ProfileError):
        store.delete_profile("Custom-again")
    with pytest.raises(ProfileError):
        store.load_profile("Missing")


def test_export_import_json_bundle_roundtrip(tmp_path, monkeypatch):
    store = ProfileStore()
    store.ensure_defaults()
    store.set_active_profile("Dev")
    bundle_path = tmp_path / "copper-profiles.json"
    exported = export_bundle(bundle_path)
    assert exported == bundle_path or Path(exported) == bundle_path
    raw = json.loads(bundle_path.read_text(encoding="utf-8"))
    assert raw.get("schema_version") == 1
    assert isinstance(raw.get("profiles"), dict)
    assert REQUIRED_PROFILES <= set(raw["profiles"])

    # Import into a clean user config directory.
    fresh = tmp_path / "fresh-config" / "copper-launcher"
    monkeypatch.setenv("COPPER_LAUNCHER_CONFIG_DIR", str(fresh))
    fresh_store = ProfileStore()
    result = import_bundle(bundle_path, overwrite=True)
    assert result is not None
    fresh_store.ensure_defaults()
    names = set(fresh_store.list_profiles())
    assert REQUIRED_PROFILES <= names
    assert fresh_store.get_active_profile() == "Dev"
    assert fresh_store.load_profile("Dev") is not None


def test_import_validation_error_reports_paths_and_keeps_existing(tmp_path, monkeypatch):
    fresh = tmp_path / "bad-config" / "copper-launcher"
    monkeypatch.setenv("COPPER_LAUNCHER_CONFIG_DIR", str(fresh))
    store = ProfileStore()
    store.ensure_defaults()
    before = set(store.list_profiles())

    bad_bundle = tmp_path / "bad.json"
    bad_bundle.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "profiles": {
                    "Broken": {
                        "name": "Broken",
                        "steps": [{"key": "ollama", "port": 99999}],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ProfileValidationError) as excinfo:
        import_bundle(bad_bundle, overwrite=True)
    errors = excinfo.value.errors
    assert isinstance(errors, list) and errors
    assert any("port" in str(item).lower() or "entry" in str(item).lower() for item in errors)
    assert set(store.list_profiles()) == before


def test_import_invalid_json_raises_profile_error(tmp_path):
    bad = tmp_path / "not-json.json"
    bad.write_text("{broken", encoding="utf-8")
    with pytest.raises(ProfileError):
        import_bundle(bad, overwrite=True)


def test_migrate_legacy_payloads():
    legacy_list = [{"key": "ollama"}, {"key": "brave"}]
    migrated = migrate_payload(legacy_list)
    assert isinstance(migrated, dict)
    assert migrated.get("schema_version", 1) >= 1
    assert isinstance(migrated.get("profiles"), dict) and migrated["profiles"]

    legacy_single = {"name": "Solo", "steps": [{"key": "zcode"}]}
    migrated_single = migrate_payload(legacy_single)
    assert isinstance(migrated_single, dict)
    assert "profiles" in migrated_single or "steps" in migrated_single


def test_export_yaml_when_pyyaml_available(tmp_path):
    yaml = pytest.importorskip("yaml")
    store = ProfileStore()
    store.ensure_defaults()
    path = tmp_path / "bundle.yaml"
    export_bundle(path)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict) and "profiles" in data
    assert hasattr(profiles_module, "export_bundle")
