"""Bundled Inter and JetBrains Mono font loading."""

from __future__ import annotations

from PySide6.QtGui import QFont, QFontDatabase

from ..config.paths import fonts_dir


def load_bundled_fonts() -> list[str]:
    """Register bundled TTF faces with Qt and return loaded family names."""
    loaded: list[str] = []
    directory = fonts_dir()
    if not directory.is_dir():
        return loaded
    for face in sorted(directory.glob("*.ttf")):
        font_id = QFontDatabase.addApplicationFont(str(face))
        if font_id != -1:
            loaded.extend(QFontDatabase.applicationFontFamilies(font_id))
    return loaded


def resolve_font_families(loaded: list[str] | None = None) -> tuple[str, str]:
    families = set(QFontDatabase.families()) | set(loaded or [])
    ui_family = "Inter" if "Inter" in families else "Noto Sans"
    mono_family = "JetBrains Mono" if "JetBrains Mono" in families else "DejaVu Sans Mono"
    return ui_family, mono_family


def configure_app_font(app) -> tuple[str, str]:
    """Load bundled fonts and set the application UI font."""
    loaded = load_bundled_fonts()
    ui_family, mono_family = resolve_font_families(loaded)
    app.setFont(QFont(ui_family, 11))
    return ui_family, mono_family


def make_ui_font(size: int = 11, bold: bool = True) -> QFont:
    families = set(QFontDatabase.families())
    family = "Inter" if "Inter" in families else "Noto Sans"
    font = QFont(family, size)
    font.setBold(bold)
    return font


def make_mono_font(size: int = 10) -> QFont:
    families = set(QFontDatabase.families())
    family = "JetBrains Mono" if "JetBrains Mono" in families else "DejaVu Sans Mono"
    return QFont(family, size)
