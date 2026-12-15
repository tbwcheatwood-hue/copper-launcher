"""Shared pytest fixtures: isolated user directories and headless Qt settings."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def isolated_user_env(tmp_path, monkeypatch):
    """Keep every test away from the real user's config, state and runtime dirs."""
    home = tmp_path / "home"
    config = tmp_path / "config" / "copper-launcher"
    state = tmp_path / "state" / "copper-launcher"
    runtime = tmp_path / "runtime"
    for path in (home, config.parent, state.parent, runtime):
        path.mkdir(parents=True, exist_ok=True)
    runtime.chmod(0o700)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("COPPER_LAUNCHER_CONFIG_DIR", str(config))
    monkeypatch.setenv("COPPER_LAUNCHER_STATE_DIR", str(state))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.delenv("COPPER_LAUNCHER_SOCKET", raising=False)
    yield {
        "tmp": tmp_path,
        "home": home,
        "config_dir": config,
        "state_dir": state,
        "runtime_dir": runtime,
    }
    try:
        from copper_launcher.config.resolvers import clear_resolved_cache

        clear_resolved_cache()
    except Exception:  # pragma: no cover - optional during partial checkouts
        pass


@pytest.fixture
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture
def clean_subprocess_env(tmp_path):
    """Environment for subprocess tests with temporary HOME/XDG paths."""
    home = tmp_path / "sub-home"
    runtime = tmp_path / "sub-runtime"
    home.mkdir(parents=True, exist_ok=True)
    runtime.mkdir(parents=True, exist_ok=True)
    runtime.chmod(0o700)
    env = os.environ.copy()
    env.update(
        {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(tmp_path / "sub-xdg-config"),
            "XDG_DATA_HOME": str(tmp_path / "sub-xdg-data"),
            "XDG_STATE_HOME": str(tmp_path / "sub-xdg-state"),
            "XDG_RUNTIME_DIR": str(runtime),
            "PYTHONPATH": str(REPO_ROOT),
            "QT_QPA_PLATFORM": "offscreen",
        }
    )
    for key in ("COPPER_LAUNCHER_CONFIG_DIR", "COPPER_LAUNCHER_STATE_DIR", "COPPER_LAUNCHER_SOCKET"):
        env.pop(key, None)
    return env
