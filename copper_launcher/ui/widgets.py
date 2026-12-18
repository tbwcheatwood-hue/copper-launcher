"""Custom-painted mechanical controls and decorative widgets."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve,
    QPoint,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QConicalGradient,
    QFont,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPen,
    QPolygon,
)
from PySide6.QtWidgets import QSizePolicy, QWidget

from .fonts import make_mono_font, make_ui_font


def load_app_icon(name: str) -> QIcon | None:
    """Load a file path or theme icon name, returning None when unavailable."""
    value = (name or "").strip()
    if not value:
        return None
    path = Path(value).expanduser()
    icon = QIcon(str(path)) if path.is_file() else QIcon.fromTheme(value)
    return None if icon.isNull() else icon


class _Mechanical(QWidget):
    """Shared press travel for the control-deck switches."""

    def _arm(self, down_ms: int, up_ms: int) -> None:
        self._depth = 0.0
        self._hover = False
        self._held = False
        self._down_ms = down_ms
        self._up_ms = up_ms
        self._anim = QVariantAnimation(self)
        self._anim.valueChanged.connect(self._set_depth)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleDescription("Press Space or Enter to activate.")
        self.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)

    def _set_depth(self, value) -> None:
        self._depth = max(0.0, min(1.0, float(value)))
        self.update()

    def _travel_to(self, target: float) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._depth)
        self._anim.setEndValue(target)
        self._anim.setDuration(self._down_ms if target > self._depth else self._up_ms)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.start()

    def setEnabled(self, enabled: bool) -> None:  # noqa: N802
        super().setEnabled(enabled)
        self.setCursor(
            Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor
        )
        self.update()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        if self._held:
            self._held = False
            self._release_travel()
        self.update()
        super().leaveEvent(event)

    def _release_travel(self) -> None:
        self._travel_to(0.0)

    def _ui_font(self, size: int, bold: bool = True) -> QFont:
        return make_ui_font(size, bold)

    def _mono_font(self, size: int) -> QFont:
        return make_mono_font(size)


class GlowSwitch(_Mechanical):
    """Primary tactile switch with a cycling lavender/sage rim."""

    clicked = Signal()
    _live: list["GlowSwitch"] = []
    _clock: QTimer | None = None

    def __init__(self, text: str, parent: QWidget | None = None):
        super().__init__(parent)
        self._text = text
        self._angle = 0.0
        self._border_key = None
        self._border = None
        self._arm(90, 140)
        self.setAccessibleName(text)
        self.setAccessibleDescription("Primary action button. Press Space or Enter to activate.")
        self.setMinimumHeight(56)
        hint = self.sizeHint()
        self.setMinimumWidth(max(168, hint.width()))

    def text(self) -> str:
        return self._text

    def sizeHint(self) -> QSize:  # noqa: N802
        width = self.fontMetrics().horizontalAdvance(self._text) + 56
        return QSize(max(168, width), 56)

    def showEvent(self, event) -> None:  # noqa: N802
        if self not in GlowSwitch._live:
            GlowSwitch._live.append(self)
        if GlowSwitch._clock is None:
            GlowSwitch._clock = QTimer()
            GlowSwitch._clock.timeout.connect(GlowSwitch._spin)
            GlowSwitch._clock.start(32)
        elif not GlowSwitch._clock.isActive():
            GlowSwitch._clock.start(32)
        super().showEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        if self in GlowSwitch._live:
            GlowSwitch._live.remove(self)
        if not GlowSwitch._live and GlowSwitch._clock is not None:
            GlowSwitch._clock.stop()
        super().hideEvent(event)

    @staticmethod
    def _spin() -> None:
        for switch in list(GlowSwitch._live):
            switch._angle = (switch._angle + 2.2) % 360.0
            switch.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self._held = True
            self._travel_to(1.0)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._held and event.button() == Qt.MouseButton.LeftButton:
            self._held = False
            self._travel_to(0.0)
            if self.isEnabled() and self.rect().contains(event.position().toPoint()):
                self.clicked.emit()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if self.isEnabled() and event.key() in {
            Qt.Key.Key_Return,
            Qt.Key.Key_Enter,
            Qt.Key.Key_Space,
        }:
            if not self._held:
                self._held = True
                self._travel_to(1.0)
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event) -> None:  # noqa: N802
        if self._held and event.key() in {
            Qt.Key.Key_Return,
            Qt.Key.Key_Enter,
            Qt.Key.Key_Space,
        }:
            self._held = False
            self._travel_to(0.0)
            if self.isEnabled():
                self.clicked.emit()
            return
        super().keyReleaseEvent(event)

    def _ring(self, rect: QRectF) -> QPainterPath:
        key = (round(rect.width()), round(rect.height()))
        if key != self._border_key:
            local = QPainterPath()
            local.addRoundedRect(QRectF(0, 0, rect.width(), rect.height()), 11, 11)
            stroker = QPainterPathStroker()
            stroker.setWidth(1.6)
            self._border = stroker.createStroke(local)
            self._border_key = key
        return self._border

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        depth = self._depth
        lip_h = 4.0 - 3.0 * depth
        travel = 3.0 * depth
        body = QRectF(8, 6, self.width() - 16, self.height() - 12)
        cap = QRectF(body.x(), body.y() + travel, body.width(), body.height() - 4)
        lip = QRectF(body.x() + 2, body.bottom() - lip_h, body.width() - 4, lip_h)
        enabled = self.isEnabled()
        if enabled and (self._hover or depth > 0.05):
            glow = QColor("#9D7BFF")
            glow.setAlpha(64 if depth > 0.4 else 36 if self._hover else 16)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(glow)
            painter.drawRoundedRect(body.adjusted(-3, -2, 3, 2), 14, 14)
            sage = QColor("#7A9E7E")
            sage.setAlpha(28 if self._hover else 10)
            painter.setBrush(sage)
            painter.drawRoundedRect(body.adjusted(-6, -4, 6, 4), 16, 16)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#08090C"))
        painter.drawRoundedRect(lip, 5, 5)
        face = QPainterPath()
        face.addRoundedRect(cap, 11, 11)
        painter.setClipPath(face)
        metal = QLinearGradient(cap.topLeft(), cap.bottomLeft())
        if enabled:
            metal.setColorAt(0.0, QColor("#32384A"))
            metal.setColorAt(0.16, QColor("#1C2130"))
            metal.setColorAt(0.55, QColor("#141822"))
            metal.setColorAt(1.0, QColor("#10131B"))
        else:
            metal.setColorAt(0.0, QColor("#23262E"))
            metal.setColorAt(1.0, QColor("#15181F"))
        painter.fillRect(cap, metal)
        if enabled:
            painter.setPen(QPen(QColor(255, 255, 255, 16), 1))
            streak = cap.top() + 5
            while streak < cap.bottom() - 3:
                painter.drawLine(
                    QPoint(int(cap.left() + 10), int(streak)),
                    QPoint(int(cap.right() - 10), int(streak)),
                )
                streak += 3
        painter.setClipping(False)
        painter.setPen(QPen(QColor(255, 255, 255, 51 if enabled else 18), 1))
        painter.drawLine(
            QPoint(int(cap.left() + 12), int(cap.top() + 1.4)),
            QPoint(int(cap.right() - 12), int(cap.top() + 1.4)),
        )
        if enabled:
            cone = QConicalGradient(cap.center(), -self._angle)
            cone.setColorAt(0.0, QColor("#9D7BFF"))
            cone.setColorAt(0.5, QColor("#7A9E7E"))
            cone.setColorAt(1.0, QColor("#9D7BFF"))
            painter.save()
            painter.translate(cap.topLeft())
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(cone)
            painter.drawPath(self._ring(cap))
            painter.restore()
        else:
            painter.setPen(QPen(QColor(255, 255, 255, 28), 1.4))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(cap, 11, 11)
        painter.setPen(QColor("#E7E9F2") if enabled else QColor("#8E93A3"))
        painter.setFont(self._ui_font(11))
        painter.drawText(cap, Qt.AlignmentFlag.AlignCenter, self._text)
        painter.end()


class DetentToggle(_Mechanical):
    """Latching rocker with an embedded LED. ON stays slightly depressed."""

    toggled = Signal(bool)

    def __init__(
        self,
        label: str,
        checked: bool = False,
        led: str = "sage",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._label = label
        self._on = bool(checked)
        self._led = led
        self._arm(70, 120)
        self._depth = 1.0 if self._on else 0.0
        self.setAccessibleName(label)
        self._update_accessible_state()
        self.setMinimumSize(150, 52)
        self.setMinimumWidth(150)

    def _update_accessible_state(self) -> None:
        state = "on" if self._on else "off"
        self.setAccessibleDescription(
            f"Toggle button, currently {state}. Press Space or Enter to switch."
        )

    def text(self) -> str:
        return self._label

    def isChecked(self) -> bool:  # noqa: N802
        return self._on

    def setChecked(self, checked: bool) -> None:  # noqa: N802
        checked = bool(checked)
        if checked == self._on:
            self._travel_to(1.0 if checked else 0.0)
            return
        self._on = checked
        self._update_accessible_state()
        self._travel_to(1.0 if checked else 0.0)
        self.toggled.emit(self._on)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(max(150, self.fontMetrics().horizontalAdvance(self._label) + 64), 52)

    def _release_travel(self) -> None:
        self._travel_to(1.0 if self._on else 0.0)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self._held = True
            self._travel_to(1.0)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._held and event.button() == Qt.MouseButton.LeftButton:
            self._held = False
            inside = self.rect().contains(event.position().toPoint())
            if self.isEnabled() and inside:
                self.setChecked(not self._on)
            else:
                self._release_travel()
        super().mouseReleaseEvent(event)

    def keyReleaseEvent(self, event) -> None:  # noqa: N802
        if self.isEnabled() and event.key() in {
            Qt.Key.Key_Return,
            Qt.Key.Key_Enter,
            Qt.Key.Key_Space,
        }:
            self.setChecked(not self._on)
            return
        super().keyReleaseEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QRectF(2, 6, self.width() - 4, self.height() - 10)
        painter.setPen(QPen(QColor(255, 255, 255, 20), 1))
        painter.setBrush(QColor("#08090C"))
        painter.drawRoundedRect(track, 12, 12)
        painter.setPen(QPen(QColor(0, 0, 0, 140), 2))
        painter.drawLine(
            QPoint(int(track.left() + 10), int(track.top() + 2)),
            QPoint(int(track.right() - 10), int(track.top() + 2)),
        )
        depth = self._depth
        cap = track.adjusted(5, 5 + 2.5 * depth, -5, -7 + 1.2 * depth)
        if self._on and self.isEnabled():
            bloom = QColor("#7A9E7E" if self._led == "sage" else "#9D7BFF")
            bloom.setAlpha(70)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bloom)
            painter.drawRoundedRect(cap.adjusted(-2, -2, 2, 2), 10, 10)
        bevel = 2.0 * (1.0 - depth)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#08090C"))
        painter.drawRoundedRect(
            QRectF(cap.x(), cap.bottom() - bevel, cap.width(), bevel + 1), 4, 4
        )
        face = QLinearGradient(cap.topLeft(), cap.bottomLeft())
        face.setColorAt(0.0, QColor("#2A3040") if self.isEnabled() else QColor("#23262E"))
        face.setColorAt(1.0, QColor("#161A24"))
        painter.setBrush(face)
        painter.drawRoundedRect(cap, 9, 9)
        painter.setPen(QPen(QColor(255, 255, 255, 46 if self.isEnabled() else 16), 1))
        painter.drawLine(
            QPoint(int(cap.left() + 8), int(cap.top() + 1)),
            QPoint(int(cap.right() - 8), int(cap.top() + 1)),
        )
        led = QRectF(cap.left() + 8, cap.center().y() - 3.5, 16, 7)
        if self._on and self.isEnabled():
            color = QColor("#B7D7BA" if self._led == "sage" else "#D4C6FF")
            painter.setPen(Qt.PenStyle.NoPen)
            halo = QColor(color)
            halo.setAlpha(90)
            painter.setBrush(halo)
            painter.drawEllipse(led.adjusted(-4, -4, 4, 4))
            painter.setBrush(color)
            painter.drawRoundedRect(led, 3, 3)
        else:
            painter.setBrush(QColor("#2A2E38"))
            painter.setPen(QPen(QColor(255, 255, 255, 24), 1))
            painter.drawRoundedRect(led, 3, 3)
        painter.setPen(QColor("#E7E9F2") if self.isEnabled() else QColor("#8E93A3"))
        painter.setFont(self._ui_font(9))
        label_rect = QRectF(
            led.right() + 6, cap.top(), cap.right() - led.right() - 12, cap.height() * 0.62
        )
        painter.drawText(
            label_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self._label,
        )
        painter.setPen(QColor("#7A9E7E") if self._on else QColor("#6E7484"))
        painter.setFont(self._mono_font(8))
        state_rect = QRectF(
            led.right() + 6, cap.center().y(), cap.right() - led.right() - 12, cap.height() * 0.42
        )
        painter.drawText(
            state_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            "ON" if self._on else "OFF",
        )
        painter.end()


class UtilityKeycap(_Mechanical):
    """Compact mechanical keycap for secondary actions and shortcuts."""

    clicked = Signal()

    def __init__(self, label: str, shortcut: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self._label = label
        self._shortcut = shortcut
        self._arm(50, 80)
        self.setAccessibleName(label)
        if len(shortcut) == 1 and shortcut.isalpha():
            self.setAccessibleDescription(f"Button. Shortcut key {shortcut}.")
        self.setMinimumHeight(46)
        self.setMinimumWidth(self.sizeHint().width())

    def text(self) -> str:
        return self._label

    def sizeHint(self) -> QSize:  # noqa: N802
        width = self.fontMetrics().horizontalAdvance(self._label) + (
            28 if self._shortcut else 24
        )
        return QSize(max(58, width), 46)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self._held = True
            self._travel_to(1.0)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._held and event.button() == Qt.MouseButton.LeftButton:
            self._held = False
            self._travel_to(0.0)
            if self.isEnabled() and self.rect().contains(event.position().toPoint()):
                self.clicked.emit()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if self.isEnabled() and event.key() in {
            Qt.Key.Key_Return,
            Qt.Key.Key_Enter,
            Qt.Key.Key_Space,
        }:
            if not self._held:
                self._held = True
                self._travel_to(1.0)
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event) -> None:  # noqa: N802
        if self._held and event.key() in {
            Qt.Key.Key_Return,
            Qt.Key.Key_Enter,
            Qt.Key.Key_Space,
        }:
            self._held = False
            self._travel_to(0.0)
            if self.isEnabled():
                self.clicked.emit()
            return
        super().keyReleaseEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        depth = self._depth
        bevel = 2.0 * (1.0 - depth)
        body = QRectF(2, 2, self.width() - 4, self.height() - 4)
        cap = QRectF(body.x(), body.y() + 2.0 * depth, body.width(), body.height() - 2)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#08090C"))
        painter.drawRoundedRect(
            QRectF(cap.x(), body.bottom() - bevel, cap.width(), bevel + 1), 3, 3
        )
        face = QLinearGradient(cap.topLeft(), cap.bottomLeft())
        if self.isEnabled():
            face.setColorAt(0.0, QColor("#262B38") if self._hover else QColor("#222733"))
            face.setColorAt(1.0, QColor("#151922"))
        else:
            face.setColorAt(0.0, QColor("#1C2028"))
            face.setColorAt(1.0, QColor("#14171E"))
        painter.setBrush(face)
        painter.setPen(QPen(QColor(255, 255, 255, 20), 1))
        painter.drawRoundedRect(cap, 8, 8)
        painter.setPen(QPen(QColor(255, 255, 255, 48 if self.isEnabled() else 16), 1))
        painter.drawLine(
            QPoint(int(cap.left() + 7), int(cap.top() + 1)),
            QPoint(int(cap.right() - 7), int(cap.top() + 1)),
        )
        painter.setPen(QColor("#E7E9F2") if self.isEnabled() else QColor("#8E93A3"))
        painter.setFont(self._ui_font(9))
        painter.drawText(
            cap.adjusted(0, -2 if self._shortcut else 0, -8 if self._shortcut else 0, 0),
            Qt.AlignmentFlag.AlignCenter,
            self._label,
        )
        if self._shortcut:
            painter.setPen(QColor("#9D7BFF") if self.isEnabled() else QColor("#6E7484"))
            painter.setFont(self._mono_font(7))
            painter.drawText(
                cap.adjusted(0, 0, -6, -3),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom,
                self._shortcut,
            )
        painter.end()


class Sparkle(QWidget):
    """Gemini-style sparkle. Draws the shipped SVG, then a vector fallback."""

    def __init__(self, icon_path: Path, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedSize(36, 36)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._icon = QIcon(str(icon_path)) if Path(icon_path).is_file() else QIcon()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#9D7BFF"))
        painter.drawPolygon(
            QPolygon(
                [
                    QPoint(18, 3),
                    QPoint(22, 14),
                    QPoint(33, 18),
                    QPoint(22, 22),
                    QPoint(18, 33),
                    QPoint(14, 22),
                    QPoint(3, 18),
                    QPoint(14, 14),
                ]
            )
        )
        painter.setBrush(QColor("#7A9E7E"))
        painter.drawPolygon(
            QPolygon(
                [
                    QPoint(28, 5),
                    QPoint(29, 9),
                    QPoint(33, 10),
                    QPoint(29, 11),
                    QPoint(28, 15),
                    QPoint(27, 11),
                    QPoint(23, 10),
                    QPoint(27, 9),
                ]
            )
        )
        painter.end()


class Monogram(QWidget):
    def __init__(self, letters: str, patina: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        self.letters = letters
        self._fill = QColor("#7A9E7E" if patina else "#9D7BFF")
        self._ink = QColor("#0E1015")
        self.setFixedSize(40, 40)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._fill)
        painter.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 12, 12)
        painter.setPen(self._ink)
        font = QFont("Ubuntu", 9)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.letters)
        painter.end()
