"""Discovery helpers for installed apps, running processes, and commands."""

from __future__ import annotations

import os
import shlex
import sys
from pathlib import Path

import pytest

from copper_launcher.config.catalog import make_custom_app
from copper_launcher.config.schema import deserialize_sequence, serialize_sequence
from copper_launcher.core.discovery import (
    DesktopApp,
    discover_desktop_apps,
    discover_running_processes,
    parse_desktop_exec,
    suggest_command,
)


def _write_desktop(base: Path, name: str, text: str) -> Path:
    path = base / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_discover_desktop_apps_filters_and_parses_exec(tmp_path):
    user_dir = tmp_path / "user"
    system_dir = tmp_path / "system"
    _write_desktop(
        user_dir,
        "notes.desktop",
        "[Desktop Entry]\nType=Application\nName=Notes\nExec=gedit %U\nIcon=gedit\n",
    )
    _write_desktop(
        user_dir,
        "hidden.desktop",
        "[Desktop Entry]\nType=Application\nName=Hidden\nExec=hidden\nNoDisplay=true\n",
    )
    _write_desktop(
        system_dir,
        "notes.desktop",
        "[Desktop Entry]\nType=Application\nName=Notes System\nExec=notes-system\n",
    )
    _write_desktop(
        user_dir,
        "code.desktop",
        "[Desktop Entry]\nType=Application\nName=Code\n"
        "Exec=env FOO=1 /usr/bin/code --new-window %F\nIcon=/tmp/code.png\n",
    )
    _write_desktop(
        user_dir,
        "link.desktop",
        "[Desktop Entry]\nType=Link\nName=Link\nExec=xdg-open https://example.com\n",
    )

    apps = discover_desktop_apps([user_dir, system_dir])
    assert [app.name for app in apps] == ["Code", "Notes"]
    notes = next(app for app in apps if app.name == "Notes")
    assert notes.command == "gedit"
    assert notes.process == "gedit"
    assert notes.icon == "gedit"
    code = next(app for app in apps if app.name == "Code")
    assert code.command == "/usr/bin/code --new-window"
    assert code.process == "code"
    assert len(parse_desktop_exec("")) == 0
    parsed = parse_desktop_exec('"/opt/My App/app" %F')
    assert shlex.split(parsed) == ["/opt/My App/app"]


def test_discover_running_processes_dedupes_and_skips_children(monkeypatch):
    class Proc:
        def __init__(self, info):
            self.info = info
            self.pid = info.get("pid")

    rows = [
        {"pid": os.getpid(), "name": "python3", "exe": "/usr/bin/python3", "cmdline": ["python3"]},
        {
            "pid": 4001,
            "name": "brave",
            "exe": "/usr/bin/brave",
            "cmdline": ["brave", "--user-data"],
        },
        {
            "pid": 4002,
            "name": "brave",
            "exe": "/usr/bin/brave",
            "cmdline": ["brave", "--type=renderer"],
        },
        {
            "pid": 4003,
            "name": "brave",
            "exe": "/usr/bin/brave",
            "cmdline": ["brave", "--other"],
        },
        {"pid": 5000, "name": "notes", "exe": "", "cmdline": ["notes", "file.txt"]},
    ]
    entries = discover_running_processes(proc_iter=lambda _fields: [Proc(row) for row in rows])
    assert [item.process for item in entries] == ["brave", "notes"]
    assert entries[0].command == "brave --user-data"
    assert entries[1].command == "notes file.txt"


def test_suggest_command_fills_process_port_and_desktop_match():
    command = f"{sys.executable} -m http.server 8080"
    suggestion = suggest_command(command)
    assert suggestion.process == Path(sys.executable).name
    assert suggestion.port == 8080
    assert suggestion.http_path == "/"
    assert suggestion.verify == "process_or_port"
    assert "Port 8080 suggested." in suggestion.message

    missing = suggest_command("copper-demo-app --port=9000")
    assert missing.port == 9000
    assert missing.process == "copper-demo-app"
    assert "not found" in missing.message.lower()

    apps = [DesktopApp("Notes", "gedit notes.txt", "gedit", "org.gnome.Notes", "notes.desktop")]
    desktop = suggest_command("Notes", desktop_apps=apps)
    assert desktop.name == "Notes"
    assert desktop.command == "gedit notes.txt"
    assert desktop.process == "gedit"
    assert desktop.icon == "org.gnome.Notes"
    assert desktop.verify == "process"

    with pytest.raises(ValueError):
        suggest_command("   ")
    with pytest.raises(ValueError):
        suggest_command('gedit "unclosed')


def test_custom_icon_roundtrip_through_schema():
    app = make_custom_app(name="Notes", command="gedit", icon="org.gnome.Notes")
    assert app["icon"] == "org.gnome.Notes"
    payload = serialize_sequence([app])
    assert payload[0]["icon"] == "org.gnome.Notes"
    loaded = deserialize_sequence(payload, strict=True)
    assert loaded[0]["icon"] == "org.gnome.Notes"
