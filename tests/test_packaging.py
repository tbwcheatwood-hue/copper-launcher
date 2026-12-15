"""Packaging metadata, bundled assets, desktop templates, and install scripts."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import tomllib

REPO_ROOT = Path(__file__).resolve().parents[1]


def _read_pyproject() -> dict:
    return tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def test_pyproject_metadata_and_entry_points():
    data = _read_pyproject()
    project = data["project"]
    assert project["name"] == "copper-launcher"
    assert project["requires-python"] == ">=3.10"
    deps = " ".join(project["dependencies"]).lower()
    for package in ("pyside6", "psutil", "requests"):
        assert package in deps
    scripts = project["scripts"]
    assert scripts["copper-launcher"] == "copper_launcher.cli:main"
    assert scripts["copper-launcher-gui"] == "copper_launcher.app:main"
    assert data["tool"]["setuptools"]["package-data"]["copper_launcher"]
    pytest_cfg = data["tool"]["pytest"]["ini_options"]
    assert pytest_cfg["testpaths"] == ["tests"]
    assert pytest_cfg["pythonpath"] == ["."]
    assert data["tool"]["ruff"]["line-length"] >= 100
    assert data["tool"]["ruff"]["lint"]["select"]


def test_bundled_assets_resolve_from_package_any_working_directory(tmp_path, monkeypatch):
    import copper_launcher
    from copper_launcher.config import paths

    package_assets = Path(copper_launcher.__file__).resolve().parent / "assets"
    for name in ("inter-400.ttf", "inter-600.ttf", "jb-400.ttf", "jb-500.ttf"):
        assert (package_assets / "fonts" / name).is_file()
        assert (REPO_ROOT / "fonts" / name).is_file()
    for name in ("copper-launcher.png", "copper-launcher.svg"):
        assert (package_assets / name).is_file()
        assert (REPO_ROOT / name).is_file()

    monkeypatch.chdir(tmp_path)
    fonts = paths.fonts_dir()
    assert fonts.is_dir()
    assert {p.name for p in fonts.glob("*.ttf")} >= {
        "inter-400.ttf",
        "inter-600.ttf",
        "jb-400.ttf",
        "jb-500.ttf",
    }
    assert (fonts / "OFL-Inter.txt").is_file()
    assert (fonts / "OFL-JetBrainsMono.txt").is_file()
    for icon in ("copper-launcher.png", "copper-launcher.svg"):
        icon_path = paths.asset_path(icon)
        assert icon_path.is_file(), icon_path
        assert icon_path.is_absolute()
        assert paths.asset_path(str(icon_path)) == icon_path

    from copper_launcher.ui.fonts import make_mono_font, make_ui_font

    assert callable(make_ui_font) and callable(make_mono_font)


def test_root_originals_and_licenses_are_preserved():
    for name in (
        "inter-400.ttf",
        "inter-600.ttf",
        "jb-400.ttf",
        "jb-500.ttf",
        "OFL-Inter.txt",
        "OFL-JetBrainsMono.txt",
    ):
        assert (REPO_ROOT / "fonts" / name).is_file()
    assert (REPO_ROOT / "copper-launcher.png").is_file()
    assert (REPO_ROOT / "copper-launcher.svg").is_file()


def test_desktop_templates_have_placeholders_and_valid_fields():
    main = (REPO_ROOT / "copper-launcher.desktop").read_text(encoding="utf-8")
    autostart = (REPO_ROOT / "copper-launcher-autostart.desktop").read_text(encoding="utf-8")
    for text in (main, autostart):
        assert "@EXEC@" in text
        assert "@ICON@" in text
        assert "/absolute/path/to" not in text
        assert "Name=Copper Launcher" in text
    assert "StartupWMClass=copper-launcher" in main
    assert "--auto-start" in autostart
    assert "X-GNOME-Autostart-enabled=true" in autostart
    assert "X-GNOME-Autostart-Delay=8" in autostart


def test_python_module_help_works_without_display(clean_subprocess_env, tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "copper_launcher", "--help"],
        cwd=tmp_path,
        env=clean_subprocess_env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert "Copper Launcher" in result.stdout or "Copper Launcher" in result.stderr


def test_scripts_are_executable_and_pass_bash_syntax_check():
    scripts = ["install.sh", "uninstall.sh", "build-package.sh"]
    for name in scripts:
        path = REPO_ROOT / "scripts" / name
        assert path.is_file(), path
        assert os.access(path, os.X_OK), f"{name} is not executable"
        result = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True, timeout=20)
        assert result.returncode == 0, result.stderr
        help_result = subprocess.run(
            ["bash", str(path), "--help"], capture_output=True, text=True, timeout=20
        )
        assert help_result.returncode == 0, help_result.stderr
        assert "Usage:" in help_result.stdout


def test_install_and_uninstall_smoke_in_temporary_home(tmp_path, clean_subprocess_env):
    env = clean_subprocess_env
    install = subprocess.run(
        ["bash", str(REPO_ROOT / "scripts" / "install.sh"), "--skip-install", "--autostart", "--quiet"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert install.returncode == 0, install.stderr

    wrapper = Path(env["HOME"]) / ".local" / "bin" / "copper-launcher"
    desktop = Path(env["XDG_DATA_HOME"]) / "applications" / "copper-launcher.desktop"
    autostart = Path(env["XDG_CONFIG_HOME"]) / "autostart" / "copper-launcher.desktop"
    png_icon = (
        Path(env["XDG_DATA_HOME"])
        / "icons"
        / "hicolor"
        / "256x256"
        / "apps"
        / "copper-launcher.png"
    )
    svg_icon = (
        Path(env["XDG_DATA_HOME"]) / "icons" / "hicolor" / "scalable" / "apps" / "copper-launcher.svg"
    )
    assert wrapper.is_file() and os.access(wrapper, os.X_OK)
    assert desktop.is_file()
    assert autostart.is_file()
    assert png_icon.is_file() and svg_icon.is_file()
    desktop_text = desktop.read_text(encoding="utf-8")
    assert "@EXEC@" not in desktop_text and "@ICON@" not in desktop_text
    assert str(wrapper) in desktop_text
    assert "StartupWMClass=copper-launcher" in desktop_text
    autostart_text = autostart.read_text(encoding="utf-8")
    assert "--auto-start" in autostart_text
    assert str(wrapper) in autostart_text

    help_result = subprocess.run(
        [str(wrapper), "--help"], env=env, capture_output=True, text=True, timeout=20
    )
    assert help_result.returncode == 0, help_result.stderr

    uninstall = subprocess.run(
        ["bash", str(REPO_ROOT / "scripts" / "uninstall.sh"), "--quiet"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert uninstall.returncode == 0, uninstall.stderr
    assert not wrapper.exists()
    assert not desktop.exists()
    assert not autostart.exists()
    assert not png_icon.exists()
    assert not svg_icon.exists()
    assert not (Path(env["XDG_DATA_HOME"]) / "copper-launcher").exists()


def test_ci_workflow_runs_lint_tests_and_package_build():
    workflow = REPO_ROOT / ".github" / "workflows" / "checks.yml"
    assert workflow.is_file()
    text = workflow.read_text(encoding="utf-8")
    assert "ruff check ." in text
    assert "pytest" in text
    assert "scripts/build-package.sh" in text


def test_build_package_script_produces_reproducible_deb(tmp_path):
    if shutil.which("dpkg-deb") is None:
        pytest.skip("dpkg-deb is not installed")
    out_a = tmp_path / "out-a"
    out_b = tmp_path / "out-b"
    env = os.environ.copy()
    env.pop("SOURCE_DATE_EPOCH", None)
    for out in (out_a, out_b):
        result = subprocess.run(
            ["bash", str(REPO_ROOT / "scripts" / "build-package.sh"), "--output", str(out)],
            env=env,
            capture_output=True,
            text=True,
            timeout=90,
        )
        assert result.returncode == 0, result.stderr
    debs_a = sorted(out_a.glob("copper-launcher_*.deb"))
    debs_b = sorted(out_b.glob("copper-launcher_*.deb"))
    assert len(debs_a) == 1 and len(debs_b) == 1
    assert debs_a[0].name.startswith("copper-launcher_")
    assert debs_a[0].name.endswith("_all.deb")
    assert debs_a[0].read_bytes() == debs_b[0].read_bytes()

    info = subprocess.run(
        ["dpkg-deb", "--info", str(debs_a[0])], capture_output=True, text=True, timeout=20
    )
    assert info.returncode == 0
    assert "Package: copper-launcher" in info.stdout
    assert "Version:" in info.stdout
    contents = subprocess.run(
        ["dpkg-deb", "--contents", str(debs_a[0])], capture_output=True, text=True, timeout=20
    )
    assert contents.returncode == 0
    for expected in (
        "./usr/bin/copper-launcher",
        "./usr/share/applications/copper-launcher.desktop",
        "./usr/share/icons/hicolor/256x256/apps/copper-launcher.png",
        "./usr/share/icons/hicolor/scalable/apps/copper-launcher.svg",
        "./etc/xdg/autostart/copper-launcher.desktop",
        "./usr/lib/copper-launcher/copper_launcher/__main__.py",
        "./usr/lib/copper-launcher/copper_launcher/assets/fonts/inter-400.ttf",
    ):
        assert expected in contents.stdout, expected
