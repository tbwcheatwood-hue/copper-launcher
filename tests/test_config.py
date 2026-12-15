"""Config schema validation and atomic persistence tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from copper_launcher.config.catalog import DEFAULT_APPS
from copper_launcher.config.schema import (
    AppSettings,
    SchemaError,
    SequenceEntry,
    deserialize_sequence,
    serialize_sequence,
    validate_sequence,
    validate_sequence_entry,
)
from copper_launcher.config.store import (
    atomic_write_json,
    atomic_write_text,
    backup_corrupt,
    load_sequence,
    save_sequence,
)


def test_default_catalog_includes_all_programs():
    keys = [app["key"] for app in DEFAULT_APPS]
    assert keys == [
        "lmstudio",
        "ollama",
        "lemonade",
        "youtube",
        "brave",
        "cursor",
        "cline",
        "zcode",
    ]


def test_validate_builtin_entry_minimal_and_overrides():
    entry = validate_sequence_entry(
        {
            "key": "ollama",
            "port": 11435,
            "timeout": 12,
            "verify": "http",
            "http_path": "/api/tags",
        }
    )
    assert entry["key"] == "ollama"
    assert entry["port"] == 11435
    assert entry["timeout"] == 12
    assert entry["custom"] is False


@pytest.mark.parametrize(
    "payload, message",
    [
        (None, "object"),
        ({"name": "NoKey"}, "key"),
        ({"key": "ollama", "port": "abc"}, "port"),
        ({"key": "ollama", "port": 70000}, "port"),
        ({"key": "ollama", "port": 0}, "port"),
        ({"key": "ollama", "verify": "smoke"}, "verify"),
        ({"key": "ollama", "timeout": 0}, "timeout"),
        ({"key": "ollama", "timeout": -3}, "timeout"),
        ({"key": "ollama", "timeout": True}, "timeout"),
        ({"key": "ollama", "alt_ports": "1234"}, "alt_ports"),
        ({"key": "ollama", "alt_ports": [99999]}, "alt_ports"),
        ({"key": "ollama", "basenames": "ollama"}, "basenames"),
        ({"key": "ollama", "custom": "yes"}, "custom"),
    ],
)
def test_validate_entry_rejects_bad_values(payload, message):
    with pytest.raises(SchemaError) as excinfo:
        validate_sequence_entry(payload)
    assert message in str(excinfo.value).lower()


def test_custom_entry_requires_name_command_and_port_for_http():
    valid = validate_sequence_entry(
        {
            "key": "custom-1",
            "custom": True,
            "name": "My Server",
            "command": "python3 -m http.server 8080",
            "port": 8080,
            "verify": "http",
            "http_path": "/",
        }
    )
    assert valid["custom"] is True
    assert valid["port"] == 8080

    with pytest.raises(SchemaError, match="name"):
        validate_sequence_entry({"key": "c", "custom": True, "command": "true"})
    with pytest.raises(SchemaError, match="command"):
        validate_sequence_entry({"key": "c", "custom": True, "name": "Thing"})
    with pytest.raises(SchemaError, match="port"):
        validate_sequence_entry(
            {"key": "c", "custom": True, "name": "Thing", "command": "true", "verify": "http"}
        )
    with pytest.raises(SchemaError, match="verify"):
        validate_sequence_entry(
            {"key": "c", "custom": True, "name": "Thing", "command": "true", "verify": "nope"}
        )


def test_sequence_entry_dataclass_roundtrip():
    entry = SequenceEntry.from_dict(
        {"key": "ollama", "name": "Ollama", "verify": "http", "port": 11434, "http_path": "/api/tags"}
    )
    app = entry.to_app_dict()
    assert app["key"] == "ollama"
    assert app["port"] == 11434
    assert app["http_path"] == "/api/tags"


def test_strict_and_lenient_deserialization_preserve_extensions():
    payload = [
        {
            "key": "ollama",
            "readiness": [{"type": "http", "port": 11434, "path": "/api/tags"}],
            "on_failure": {"action": "retry", "max_attempts": 2, "backoff_sec": 0.1},
            "stage": 1,
            "depends_on": ["lmstudio"],
            "telemetry": {"enabled": True, "interval_sec": 4},
        },
        {"key": "ollama"},
        {"key": "does-not-exist"},
        {"key": "bad", "port": 99999},
        "not-an-object",
    ]
    warnings: list[str] = []
    loaded = deserialize_sequence(payload, strict=False, on_warning=warnings.append)
    assert [app["key"] for app in loaded] == ["ollama"]
    ollama = loaded[0]
    assert ollama["readiness"] == [{"type": "http", "port": 11434, "path": "/api/tags"}]
    assert ollama["on_failure"]["action"] == "retry"
    assert ollama["stage"] == 1
    assert ollama["depends_on"] == ["lmstudio"]
    assert ollama["telemetry"]["interval_sec"] == 4
    assert len(warnings) >= 3

    with pytest.raises(SchemaError):
        validate_sequence([{"key": "unknown-builtin"}])
    with pytest.raises(SchemaError):
        validate_sequence([{"key": "ollama", "port": 99999}])


def test_deserialize_accepts_steps_and_sequence_wrappers():
    wrapped = {"steps": [{"key": "brave"}, {"key": "cursor"}]}
    loaded = deserialize_sequence(wrapped, strict=True)
    assert [app["key"] for app in loaded] == ["brave", "cursor"]
    assert deserialize_sequence({"sequence": [{"key": "zcode"}]}, strict=True)[0]["key"] == "zcode"
    with pytest.raises(SchemaError):
        deserialize_sequence({"other": []}, strict=True)


def test_custom_roundtrip_serialization_keeps_extensions():
    apps = deserialize_sequence(
        [
            {
                "key": "custom-abc",
                "custom": True,
                "name": "Tiny Server",
                "command": "python3 -m http.server 8765",
                "process": "python3",
                "port": 8765,
                "verify": "http",
                "http_path": "/",
                "telemetry_command": "echo up",
                "stage": "after",
            }
        ],
        strict=True,
    )
    payload = serialize_sequence(apps)
    assert payload[0]["key"] == "custom-abc"
    assert payload[0]["custom"] is True
    assert payload[0]["command"] == "python3 -m http.server 8765"
    assert payload[0]["telemetry_command"] == "echo up"
    assert payload[0]["stage"] == "after"


def test_atomic_write_and_backup_corrupt(tmp_path):
    target = tmp_path / "nested" / "data.json"
    atomic_write_json(target, {"hello": "world"})
    assert json.loads(target.read_text(encoding="utf-8")) == {"hello": "world"}
    assert list(target.parent.glob("*.tmp")) == []

    atomic_write_text(target, "plain text")
    assert target.read_text(encoding="utf-8") == "plain text"

    backup = backup_corrupt(target)
    assert backup is not None and backup.is_file()
    assert backup.name.startswith("data.json.corrupt-")
    assert backup.read_text(encoding="utf-8") == "plain text"


def test_atomic_write_leaves_original_on_failure(tmp_path, monkeypatch):
    target = tmp_path / "keep.json"
    atomic_write_json(target, {"version": 1})
    original = target.read_text(encoding="utf-8")

    def broken_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr("copper_launcher.config.store.os.replace", broken_replace)
    with pytest.raises(OSError):
        atomic_write_json(target, {"version": 2})
    assert target.read_text(encoding="utf-8") == original
    assert list(tmp_path.glob("*.tmp")) == []


def test_load_sequence_missing_and_corrupt_recovery(tmp_path):
    path = tmp_path / "sequence.json"
    defaults = load_sequence(path)
    assert [app["key"] for app in defaults] == [app["key"] for app in DEFAULT_APPS]

    path.write_text("{not json", encoding="utf-8")
    warnings: list[str] = []
    recovered = load_sequence(path, on_warning=warnings.append)
    assert len(recovered) == len(DEFAULT_APPS)
    backups = list(tmp_path.glob("sequence.json.corrupt-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "{not json"
    assert warnings and "corrupt" in warnings[0].lower()


def test_load_sequence_with_bad_payload_restores_defaults(tmp_path):
    path = tmp_path / "sequence.json"
    path.write_text("123", encoding="utf-8")
    warnings: list[str] = []
    loaded = load_sequence(path, on_warning=warnings.append)
    assert len(loaded) == len(DEFAULT_APPS)
    assert warnings


def test_save_and_load_sequence_roundtrip(tmp_path):
    path = tmp_path / "sequence.json"
    apps = deserialize_sequence(
        [
            {"key": "ollama", "stage": 1},
            {
                "key": "custom-x",
                "custom": True,
                "name": "Worker",
                "command": "sleep 1",
                "verify": "process",
                "telemetry": {"command": "echo 1", "interval_sec": 2},
            },
        ],
        strict=True,
    )
    assert save_sequence(apps, path) is None
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw[0] == {"key": "ollama", "stage": 1}
    assert raw[1]["custom"] is True and raw[1]["telemetry"]["interval_sec"] == 2
    loaded = load_sequence(path)
    assert [app["key"] for app in loaded] == ["ollama", "custom-x"]
    assert loaded[0]["stage"] == 1
    assert loaded[1]["command"] == "sleep 1"


def test_save_sequence_reports_write_errors(tmp_path):
    directory_as_file = tmp_path / "blocked"
    directory_as_file.mkdir()
    error = save_sequence([], directory_as_file)
    assert error is not None


def test_app_settings_validation_and_roundtrip():
    settings = AppSettings(stop_on_failure=True, launch_gap_sec=1.5, telemetry_interval_ms=500)
    assert AppSettings.from_dict(settings.to_dict()) == settings
    with pytest.raises(SchemaError):
        AppSettings(stop_on_failure="yes")
    with pytest.raises(SchemaError):
        AppSettings(launch_gap_sec=-1)
    with pytest.raises(SchemaError):
        AppSettings(telemetry_interval_ms=0)
    with pytest.raises(SchemaError):
        AppSettings(telemetry_interval_ms=True)


def test_config_paths_follow_xdg_environment(tmp_path):
    from copper_launcher.config.paths import config_dir, log_dir, state_dir

    assert config_dir() == Path(tmp_path / "config" / "copper-launcher")
    assert state_dir() == Path(tmp_path / "state" / "copper-launcher")
    assert log_dir() == Path(tmp_path / "state" / "copper-launcher" / "logs")
