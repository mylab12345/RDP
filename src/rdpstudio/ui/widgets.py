"""Small reusable UI pieces — the shared component kit.

Design tokens match the global QSS (theme_qss.py): 6 px control radius,
8 px card radius, 999 px pills, 2 px accent focus rings, layered neutral
surfaces. Components bake their palette into inline stylesheets and
re-style themselves on ``StyleChange`` so a live theme switch re-tints
them without touching session state.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QPropertyAnimation,
    QRect,
    QSize,
    Qt,
    QTimer,
)
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGraphicsDropShadowEffect,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .theme import current_theme, is_dark_theme, palette, palette_color, solid_on, tint
from .theme import icon as theme_icon

_FONT = '"Segoe UI", "Inter", "Noto Sans", "DejaVu Sans", "Liberation Sans", sans-serif'


class StateChip(QLabel):
    """Status pill — soft tinted background, dot + label, fully rounded.

    The palette is baked into an inline stylesheet, so the chip re-styles
    itself on :meth:`event` ``StyleChange`` — a live theme switch re-tints
    every chip without touching session state.
    """

    def __init__(self, text: str = "", color: str = "fg_dim", parent=None) -> None:
        super().__init__(parent)
        self._color_key = color
        self._dot = True
        self.set_color(color)
        self.setText(text)

    def _chip_stylesheet(self, color: str) -> str:
        pal = palette()
        hexcolor = pal.get(color, color)

        # Background mapping with subtle tint for natural depth. The tints
        # are pre-blended into solid colours — Qt's QSS parser mangles
        # 8-digit hex values (alpha byte order).
        bg_map = {
            "good": tint(hexcolor, 0x1F),
            "warn": tint(hexcolor, 0x1F),
            "bad": tint(hexcolor, 0x1A),
            "info": tint(hexcolor, 0x1C),
            "fg_dim": pal["bg3"],
            "accent": solid_on(pal["accent_subtle"], pal["bg2"]),
        }
        bg = bg_map.get(color, tint(hexcolor, 0x18))

        border_map = {
            "good": tint(hexcolor, 0x4D),
            "warn": tint(hexcolor, 0x4D),
            "bad": tint(hexcolor, 0x4D),
            "info": tint(hexcolor, 0x4D),
            "fg_dim": pal["border"],
            "accent": tint(pal["accent"], 0x40),
        }
        border = border_map.get(color, tint(hexcolor, 0x30))

        text_color = {
            "good": pal.get("good", hexcolor),
            "warn": pal.get("warn", hexcolor),
            "bad": pal.get("bad", hexcolor),
            "info": pal.get("info", hexcolor),
            "fg_dim": pal["fg_dim"],
            "accent": pal["accent"],
        }.get(color, hexcolor if color != "fg_dim" else pal["fg_dim"])

        classic = current_theme() == "mremoteng"
        radius = "2px" if classic else "9px"
        padding = "1px 7px" if classic else "2px 10px 2px 8px"
        font_size = "10px" if classic else "10.5px"
        letter_spacing = "0px" if classic else "0.3px"
        return f"""
            QLabel {{
                background: {bg};
                color: {text_color};
                border: 1px solid {border};
                border-radius: {radius};
                padding: {padding};
                font-size: {font_size};
                font-weight: 600;
                letter-spacing: {letter_spacing};
                font-family: {_FONT};
            }}
            """

    def set_color(self, color: str) -> None:
        self._color_key = color
        desired = self._chip_stylesheet(color)
        if desired != self.styleSheet():
            self.setStyleSheet(desired)

    def refresh_theme(self) -> None:
        """Re-resolve the palette (called after a live theme switch)."""
        self.set_color(self._color_key)

    def event(self, ev) -> bool:  # noqa: N802
        if ev.type() == QEvent.Type.StyleChange:
            # Guarded (only re-set when the sheet actually differs) so this
            # never loops.
            self.refresh_theme()
        return super().event(ev)

    def setText(self, text: str) -> None:  # noqa: N802
        if text and self._color_key in (
            "good",
            "warn",
            "bad",
            "info",
            "accent",
            "connected",
            "connecting",
            "reconnecting",
            "closed",
            "failed",
        ):
            display = text.upper() if len(text) < 20 else text
            super().setText(f"●  {display}")
        else:
            super().setText(text)


STATE_COLORS = {
    "connecting": "info",
    "connected": "good",
    "reconnecting": "warn",
    "closed": "fg_dim",
    "failed": "bad",
}


def format_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} PB"


# How many samples the sparklines keep.
HISTORY = 120


class Sparkline(QWidget):
    """Tiny history plot; values are percentages (0-100) unless scaled."""

    def __init__(self, color: str = "accent", parent=None) -> None:
        super().__init__(parent)
        self._values: list[float] = []
        self._color = color
        self.setMinimumHeight(38)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

    def push(self, value: float) -> None:
        self._values.append(float(value))
        if len(self._values) > HISTORY:
            del self._values[: len(self._values) - HISTORY]
        self.update()

    def clear(self) -> None:
        self._values.clear()
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        pal = palette()
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(pal["bg2"]))
        values = self._values
        if len(values) < 2:
            painter.end()
            return
        peak = max(max(values), 1.0)
        width, height = self.width(), self.height()
        step = width / (HISTORY - 1)
        offset = width - step * (len(values) - 1)
        color = QColor(pal.get(self._color, pal["accent"]))

        points = [
            (offset + i * step, height - 2 - (v / peak) * (height - 5))
            for i, v in enumerate(values)
        ]
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(color, 1.6))
        for (x1, y1), (x2, y2) in zip(points, points[1:], strict=False):
            painter.drawLine(int(x1), int(y1), int(x2), int(y2))
        painter.end()


class Toast(QWidget):
    """Transient notification — white card, tinted icon tile, soft shadow."""

    def __init__(self, parent: QWidget, text: str, kind: str = "info") -> None:
        super().__init__(parent)
        pal = palette()
        border_map = {"info": "info", "good": "good", "bad": "bad", "warn": "warn"}
        border_key = border_map.get(kind, "info")
        border = pal.get(border_key, pal["info"])

        icons = {"info": "✦", "good": "✓", "bad": "✕", "warn": "⚠"}
        icon_char = icons.get(kind, "✦")
        icon_bg = tint(border, 0x1F, pal["bg2"])

        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.ToolTip)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)

        self.setStyleSheet(
            f"""
            QWidget#toastCard {{
                background: {pal['bg2']};
                border: 1px solid {pal['border_strong']};
                border-radius: 8px;
                padding: 0px;
            }}
            QLabel#toastIcon {{
                background: {icon_bg};
                color: {border};
                border-radius: 6px;
                padding: 7px;
                font-weight: 700;
                font-size: 13px;
                min-width: 20px;
                min-height: 20px;
            }}
            QLabel#toastText {{
                color: {pal['fg']};
                font-size: 12.5px;
                font-weight: 500;
                line-height: 1.4;
            }}
            """
        )

        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 8)
        shadow.setColor(palette_color(pal["shadow"] or "#10182838"))
        self.setGraphicsEffect(shadow)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QWidget()
        card.setObjectName("toastCard")
        outer.addWidget(card)

        lay = QHBoxLayout(card)
        lay.setContentsMargins(12, 10, 14, 10)
        lay.setSpacing(10)

        icon_label = QLabel(icon_char)
        icon_label.setObjectName("toastIcon")
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(icon_label)

        label = QLabel(text)
        label.setObjectName("toastText")
        label.setWordWrap(True)
        label.setMinimumWidth(200)
        label.setMaximumWidth(380)
        lay.addWidget(label, 1)

        self.adjustSize()
        if parent is not None:
            x = max(12, parent.width() - self.width() - 20)
            y = max(12, parent.height() - self.height() - 56)
            self.move(parent.mapToGlobal(QPoint(x, y)))
        self.show()
        self.raise_()

        self._anim = QPropertyAnimation(self, b"windowOpacity")
        self._anim.setDuration(280)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        QTimer.singleShot(3600, self._start_hide)

    def _start_hide(self):
        self._anim.setStartValue(1.0)
        self._anim.setEndValue(0.0)
        self._anim.finished.connect(self.deleteLater)
        self._anim.start()


def toast(parent: QWidget, text: str, kind: str = "info") -> None:
    Toast(parent, text, kind)


class ElidedLabel(QLabel):
    """A label that elides its text instead of forcing the layout wider.

    Used for variable-length chrome text (session identity, host summaries):
    the row keeps its buttons at full size and the sentence shortens with a
    proper ellipsis, with the untruncated value available as a tooltip.
    """

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._full = text
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(40)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802 — Qt naming
        self._full = text or ""
        self.setToolTip(self._full)
        self._apply_elide()

    def full_text(self) -> str:
        return self._full

    def _apply_elide(self) -> None:
        width = max(self.width() - 2, 0)
        if not self._full:
            super().setText("")
            return
        shown = self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideRight, width)
        super().setText(shown)

    def resizeEvent(self, event) -> None:  # noqa: N802 — Qt naming
        super().resizeEvent(event)
        self._apply_elide()


class ModernCard(QWidget):
    """Reusable surface card container (12 px radius, gradient face).

    The face, hairline and hover elevation all come from the global
    stylesheet (``QWidget#card``), so a live theme or accent switch re-paints
    the card without touching this class. It stays as a named component
    because dialogs and the dashboard construct cards through it.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("card")


class PillBadge(QLabel):
    """Small pill badge for counts, tags, etc.

    Re-styles itself on StyleChange so live theme switches stay in sync.
    """

    def __init__(self, text: str = "", kind: str = "default", parent=None):
        super().__init__(text, parent)
        self._kind = kind
        self._apply_kind(kind)

    def _apply_kind(self, kind: str) -> None:
        pal = palette()
        # Pre-blended solid tints — Qt's QSS parser mangles 8-digit hex.
        bg = {
            "default": pal["bg3"],
            "accent": solid_on(pal["accent_subtle"], pal["bg2"]),
            "good": tint(pal["good"], 0x1F),
            "warn": tint(pal["warn"], 0x1F),
        }.get(kind, pal["bg3"])
        fg = {
            "default": pal["fg_dim"],
            "accent": pal["accent"],
            "good": pal["good"],
            "warn": pal["warn"],
        }.get(kind, pal["fg_dim"])
        border = {
            "default": pal["border"],
            "accent": tint(pal["accent"], 0x40),
            "good": tint(pal["good"], 0x40),
            "warn": tint(pal["warn"], 0x40),
        }.get(kind, pal["border"])

        classic = current_theme() == "mremoteng"
        radius = "2px" if classic else "8px"
        padding = "1px 6px" if classic else "1px 9px"
        letter_spacing = "0px" if classic else "0.2px"
        desired = f"""
            QLabel {{
                background: {bg};
                color: {fg};
                border: 1px solid {border};
                border-radius: {radius};
                padding: {padding};
                font-size: 11px;
                font-weight: 600;
                letter-spacing: {letter_spacing};
            }}
            """
        if desired != self.styleSheet():
            self.setStyleSheet(desired)

    def set_kind(self, kind: str) -> None:
        self._kind = kind
        self._apply_kind(kind)

    def refresh_theme(self) -> None:
        self._apply_kind(self._kind)

    def event(self, ev) -> bool:  # noqa: N802
        if ev.type() == QEvent.Type.StyleChange:
            self.refresh_theme()
        return super().event(ev)


# ───────────────────────────────────────────────────────────────
# Reusable UI components — ops-console design system
# ───────────────────────────────────────────────────────────────


class ModernButton(QPushButton):
    """Styled button with primary/ghost/subtle/danger variants and sm/md/lg sizes."""

    def __init__(
        self,
        text: str = "",
        icon_name: str = "",
        variant: str = "primary",
        size: str = "md",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(text, parent)
        self._variant = variant
        self._size = size
        if icon_name:
            self.setIcon(theme_icon(icon_name))
        self._apply_style()

    def _apply_style(self) -> None:
        pal = palette()
        v = self._variant

        size_map = {
            "sm": ("11.5px", "4px 12px", "26px"),
            "md": ("12.5px", "7px 16px", "32px"),
            "lg": ("13.5px", "9px 20px", "40px"),
        }
        font_size, padding, min_h = size_map.get(self._size, size_map["md"])

        if v == "primary":
            bg, fg, border = pal["accent"], pal["accent_text"], pal["accent"]
            bg_h, bg_p = pal["accent_hover"], pal["accent_active"]
            bd_h, bd_p = bg_h, bg_p
            fw = "600"
        elif v == "ghost":
            bg, fg, border = "transparent", pal["fg_dim"], "transparent"
            bg_h, bg_p = pal["bg3"], pal["panel2"]
            bd_h, bd_p = "transparent", "transparent"
            fw = "500"
        elif v == "subtle":
            bg, fg, border = pal["bg2"], pal["fg"], pal["border_strong"]
            bg_h, bg_p = pal["panel"], solid_on(pal["accent_subtle"], pal["panel"])
            bd_h, bd_p = pal["accent"], pal["accent"]
            fw = "500"
        elif v == "danger":
            bg, fg, border = "transparent", pal["bad"], tint(pal["bad"], 0x55)
            bg_h, bg_p = pal["bad"], pal["bad"]
            bd_h, bd_p = pal["bad"], pal["bad"]
            fg = pal["bad"]
            fw = "500"
        else:
            bg, fg, border = pal["bg2"], pal["fg"], pal["border_strong"]
            bg_h, bg_p = pal["panel"], solid_on(pal["accent_subtle"], pal["panel"])
            bd_h, bd_p = pal["accent"], pal["accent"]
            fw = "500"

        # Danger variant: hover flips to solid red with white text.
        hover_fg = pal["bad_text"] if v == "danger" else fg
        pressed_fg = pal["bad_text"] if v == "danger" else fg

        self.setStyleSheet(
            f"""
            QPushButton {{
                background: {bg};
                color: {fg};
                border: 1px solid {border};
                border-radius: 6px;
                padding: {padding};
                font-size: {font_size};
                font-weight: {fw};
                min-height: {min_h};
                font-family: {_FONT};
            }}
            QPushButton:hover {{
                background: {bg_h};
                border-color: {bd_h};
                color: {hover_fg};
            }}
            QPushButton:pressed {{
                background: {bg_p};
                border-color: {bd_p};
                color: {pressed_fg};
            }}
            QPushButton:focus {{
                outline: 2px solid {pal['accent']};
                outline-offset: -2px;
            }}
            QPushButton:disabled {{
                color: {pal['fg_muted']};
                background: {pal['bg3']};
                border-color: {pal['border_subtle']};
            }}
            """
        )


class ModernLineEdit(QLineEdit):
    """Styled line edit with optional prefix icon and password mode."""

    def __init__(
        self,
        placeholder: str = "",
        prefix_icon: str = "",
        password: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._prefix_icon = prefix_icon
        if placeholder:
            self.setPlaceholderText(placeholder)
        if password:
            self.setEchoMode(QLineEdit.EchoMode.Password)
        if prefix_icon:
            self.setTextMargins(34, 0, 0, 0)
        self._apply_style()

    def _apply_style(self) -> None:
        pal = palette()
        left_pad = "34px" if self._prefix_icon else "12px"
        self.setStyleSheet(
            f"""
            QLineEdit {{
                background: {pal['bg2']};
                border: 1px solid {pal['border_strong']};
                border-radius: 6px;
                padding: 7px 12px 7px {left_pad};
                color: {pal['fg']};
                font-size: 12.5px;
                font-family: {_FONT};
                min-height: 20px;
                selection-background-color: {pal['accent']};
                selection-color: {pal['accent_text']};
            }}
            QLineEdit:hover {{
                border-color: {pal['fg_muted']};
            }}
            QLineEdit:focus {{
                border: 1px solid {pal['accent']};
            }}
            QLineEdit:disabled {{
                background: {pal['bg3']};
                color: {pal['fg_muted']};
                border-color: {pal['border_subtle']};
            }}
            """
        )

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if self._prefix_icon:
            from PySide6.QtGui import QPainter

            painter = QPainter(self)
            painter.setPen(QColor(palette()["fg_dim"]))
            painter.drawText(
                10, 0, 22, self.height(),
                int(Qt.AlignmentFlag.AlignCenter), self._prefix_icon,
            )
            painter.end()


class ModernComboBox(QComboBox):
    """Styled combo box with accent border on focus."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._apply_style()

    def _apply_style(self) -> None:
        pal = palette()
        self.setStyleSheet(
            f"""
            QComboBox {{
                background: {pal['bg2']};
                border: 1px solid {pal['border_strong']};
                border-radius: 6px;
                padding: 7px 32px 7px 12px;
                color: {pal['fg']};
                font-size: 12.5px;
                font-family: {_FONT};
                min-height: 20px;
            }}
            QComboBox:hover {{
                border-color: {pal['fg_muted']};
            }}
            QComboBox:focus {{
                border: 1px solid {pal['accent']};
            }}
            QComboBox::drop-down {{
                border: none;
                width: 28px;
                border-left: 1px solid {pal['border_subtle']};
                border-top-right-radius: 5px;
                border-bottom-right-radius: 5px;
            }}
            QComboBox::down-arrow {{
                image: none;
                width: 0; height: 0;
                border-left: 4px solid transparent;
                border-right: 4px solid transparent;
                border-top: 5px solid {pal['fg_dim']};
                margin-right: 10px;
                margin-top: 1px;
            }}
            QComboBox QAbstractItemView {{
                background: {pal['bg2']};
                border: 1px solid {pal['border_strong']};
                border-radius: 8px;
                padding: 4px;
                selection-background-color: {solid_on(pal['accent_subtle'], pal['bg2'])};
                selection-color: {pal['fg']};
                outline: none;
                font-family: {_FONT};
            }}
            QComboBox:disabled {{
                background: {pal['bg3']};
                color: {pal['fg_muted']};
                border-color: {pal['border_subtle']};
            }}
            """
        )


class SectionHeader(QWidget):
    """Reusable section header with title and optional action button."""

    def __init__(
        self,
        title: str,
        action_text: str = "",
        action_callback: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        pal = palette()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Title row
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)

        title_label = QLabel(title.upper())
        title_label.setStyleSheet(
            f"""
            QLabel {{
                font-size: 11px;
                font-weight: 600;
                color: {pal['fg_muted']};
                letter-spacing: 0.6px;
                font-family: {_FONT};
                background: transparent;
            }}
            """
        )
        row.addWidget(title_label)

        if action_text and action_callback:
            action_btn = QPushButton(action_text)
            action_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            action_btn.setStyleSheet(
                f"""
                QPushButton {{
                    background: transparent;
                    color: {pal['accent']};
                    border: none;
                    font-size: 12px;
                    font-weight: 600;
                    padding: 2px 6px;
                    font-family: {_FONT};
                }}
                QPushButton:hover {{
                    color: {pal['accent_hover']};
                }}
                """
            )
            action_btn.clicked.connect(action_callback)
            row.addWidget(action_btn)

        row.addStretch()
        layout.addLayout(row)

        # Hairline underline
        underline = QFrame()
        underline.setFixedHeight(1)
        underline.setStyleSheet(
            f"background: {pal['border']}; border: none;"
        )
        layout.addWidget(underline)


class StatusIndicator(QWidget):
    """Connection status indicator with animated pulse dot."""

    _COLORS = {
        "connected": "good",
        "connecting": "warn",
        "failed": "bad",
        "disconnected": "fg_muted",
    }

    def __init__(
        self, status: str = "disconnected", parent=None,
    ) -> None:
        super().__init__(parent)
        self._status = status

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # Pulse dot
        self._dot = QLabel("●")
        self._dot.setFixedSize(10, 10)
        self._dot.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._opacity_effect = QGraphicsOpacityEffect(self._dot)
        self._dot.setGraphicsEffect(self._opacity_effect)
        layout.addWidget(self._dot)

        # Status text
        self._label = QLabel(status.upper())
        self._label.setStyleSheet(
            f"""
            QLabel {{
                font-size: 11px;
                font-weight: 600;
                letter-spacing: 0.5px;
                font-family: {_FONT};
                background: transparent;
            }}
            """
        )
        layout.addWidget(self._label)

        layout.addStretch()

        # Pulse animation — theme-aware opacity range
        pulse_min = 0.3 if is_dark_theme(None) else 0.4
        self._pulse_anim = QPropertyAnimation(self._opacity_effect, b"opacity")
        self._pulse_anim.setDuration(2000)
        self._pulse_anim.setStartValue(pulse_min)
        self._pulse_anim.setKeyValueAt(0.5, 1.0)
        self._pulse_anim.setEndValue(pulse_min)
        self._pulse_anim.setLoopCount(-1)

        self.set_status(status)

    def set_status(self, status: str) -> None:
        self._status = status
        self._restyle()

    def _restyle(self) -> None:
        pal = palette()
        status = self._status
        color_key = self._COLORS.get(status, "fg_muted")
        color = pal.get(color_key, pal["fg_muted"])

        self._label.setText(status.upper())
        self._label.setStyleSheet(
            f"""
            QLabel {{
                color: {color};
                font-size: 11px;
                font-weight: 600;
                letter-spacing: 0.5px;
                font-family: {_FONT};
                background: transparent;
            }}
            """
        )
        self._dot.setStyleSheet(
            f"""
            QLabel {{
                color: {color};
                font-size: 10px;
                background: transparent;
            }}
            """
        )

        if status in ("connected", "connecting"):
            self._opacity_effect.setOpacity(1.0)
            self._pulse_anim.start()
        else:
            self._pulse_anim.stop()
            self._opacity_effect.setOpacity(1.0)

    def refresh_theme(self) -> None:
        """Re-resolve palette colours after a live theme switch."""
        self._restyle()

    def event(self, ev) -> bool:  # noqa: N802
        if ev.type() == QEvent.Type.StyleChange:
            self.refresh_theme()
        return super().event(ev)


class EmptyState(QWidget):
    """Centered empty state with icon tile, title, subtitle, and action."""

    def __init__(
        self,
        icon_name: str = "",
        title: str = "",
        subtitle: str = "",
        action_text: str = "",
        action_callback: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        pal = palette()

        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(10)

        if icon_name:
            tile = QLabel()
            tile.setFixedSize(56, 56)
            tile.setStyleSheet(
                f"background: {pal['bg3']}; border: 1px solid {pal['border']}; "
                f"border-radius: 14px;"
            )
            tile.setAlignment(Qt.AlignmentFlag.AlignCenter)
            inner = QLabel()
            inner.setPixmap(theme_icon(icon_name, pal["fg_dim"]).pixmap(28, 28))
            tile.layout = QHBoxLayout(tile)
            tile.layout.setContentsMargins(0, 0, 0, 0)
            tile.layout.addWidget(inner)
            layout.addWidget(tile, 0, Qt.AlignmentFlag.AlignCenter)

        if title:
            title_label = QLabel(title)
            title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            title_label.setStyleSheet(
                f"""
                QLabel {{
                    color: {pal['fg']};
                    font-size: 15px;
                    font-weight: 600;
                    font-family: {_FONT};
                    background: transparent;
                }}
                """
            )
            layout.addWidget(title_label)

        if subtitle:
            subtitle_label = QLabel(subtitle)
            subtitle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            subtitle_label.setWordWrap(True)
            subtitle_label.setStyleSheet(
                f"""
                QLabel {{
                    color: {pal['fg_muted']};
                    font-size: 12px;
                    font-family: {_FONT};
                    background: transparent;
                    max-width: 340px;
                }}
                """
            )
            layout.addWidget(subtitle_label)

        if action_text and action_callback:
            action_btn = ModernButton(action_text, variant="primary", size="md")
            action_btn.clicked.connect(action_callback)
            btn_row = QHBoxLayout()
            btn_row.setAlignment(Qt.AlignmentFlag.AlignCenter)
            btn_row.addWidget(action_btn)
            layout.addLayout(btn_row)


class InfoRow(QWidget):
    """Horizontal row with label and value for displaying connection details."""

    def __init__(
        self,
        label: str = "",
        value: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        pal = palette()

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 6)
        layout.setSpacing(8)

        label_widget = QLabel(label)
        label_widget.setStyleSheet(
            f"""
            QLabel {{
                color: {pal['fg_dim']};
                font-size: 12px;
                font-family: {_FONT};
                background: transparent;
            }}
            """
        )
        layout.addWidget(label_widget)

        layout.addStretch()

        self._value = QLabel(value)
        self._value.setStyleSheet(
            f"""
            QLabel {{
                color: {pal['fg']};
                font-size: 12px;
                font-weight: 600;
                font-family: {_FONT};
                background: transparent;
            }}
            """
        )
        layout.addWidget(self._value)

        self.setStyleSheet(
            f"""
            InfoRow {{
                border-bottom: 1px solid {pal['border_subtle']};
            }}
            """
        )

    def set_value(self, value: str) -> None:
        self._value.setText(value)


class SearchInput(QWidget):
    """Search bar with magnifying glass prefix and clear button."""

    def __init__(
        self,
        placeholder: str = "Search...",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        pal = palette()

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Search icon
        self._icon = QLabel("\u2315")
        self._icon.setFixedSize(32, 32)
        self._icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._icon.setStyleSheet(
            f"""
            QLabel {{
                color: {pal['fg_dim']};
                font-size: 14px;
                background: transparent;
            }}
            """
        )
        layout.addWidget(self._icon)

        # Line edit
        self._edit = QLineEdit()
        self._edit.setPlaceholderText(placeholder)
        self._edit.setStyleSheet(
            f"""
            QLineEdit {{
                background: {pal['bg2']};
                border: 1px solid {pal['border_strong']};
                border-radius: 6px;
                padding: 7px 34px 7px 4px;
                color: {pal['fg']};
                font-size: 12.5px;
                font-family: {_FONT};
                min-height: 20px;
            }}
            QLineEdit:hover {{
                border-color: {pal['fg_muted']};
            }}
            QLineEdit:focus {{
                border-color: {pal['accent']};
            }}
            """
        )
        layout.addWidget(self._edit, 1)

        # Clear button
        self._clear_btn = QPushButton("\u2715")
        self._clear_btn.setFixedSize(24, 24)
        self._clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._clear_btn.setStyleSheet(
            f"""
            QPushButton {{
                background: transparent;
                color: {pal['fg_dim']};
                border: none;
                border-radius: 6px;
                font-size: 12px;
                font-weight: 700;
            }}
            QPushButton:hover {{
                background: {pal['bg3']};
                color: {pal['fg']};
            }}
            """
        )
        self._clear_btn.clicked.connect(self._edit.clear)
        self._clear_btn.hide()
        layout.addWidget(self._clear_btn)

        self._edit.textChanged.connect(self._update_clear)

    def _update_clear(self, text: str) -> None:
        self._clear_btn.setVisible(bool(text))

    def text(self) -> str:
        return self._edit.text()

    def setText(self, text: str) -> None:  # noqa: N802
        self._edit.setText(text)

    def setPlaceholderText(self, text: str) -> None:  # noqa: N802
        self._edit.setPlaceholderText(text)

    def textChanged(self):  # noqa: N802
        return self._edit.textChanged


class CollapsibleCard(QWidget):
    """Card that can expand/collapse with animated height transition."""

    def __init__(
        self,
        title: str,
        content_widget: QWidget,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._expanded = False
        pal = palette()

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # Card wrapper
        self._card = QWidget()
        self._card.setObjectName("card")
        self._card.setStyleSheet(
            f"""
            QWidget#card {{
                background: {pal['bg2']};
                border: 1px solid {pal['border']};
                border-radius: 8px;
            }}
            """
        )
        card_layout = QVBoxLayout(self._card)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)

        # Header
        self._header = QWidget()
        self._header.setCursor(Qt.CursorShape.PointingHandCursor)
        self._header.setStyleSheet(
            f"""
            QWidget {{
                background: transparent;
                border-top-left-radius: 7px;
                border-top-right-radius: 7px;
            }}
            QWidget:hover {{
                background: {pal['bg3']};
            }}
            """
        )
        header_layout = QHBoxLayout(self._header)
        header_layout.setContentsMargins(14, 10, 14, 10)

        self._title_label = QLabel(title)
        self._title_label.setStyleSheet(
            f"""
            QLabel {{
                color: {pal['fg']};
                font-size: 13px;
                font-weight: 600;
                font-family: {_FONT};
                background: transparent;
            }}
            """
        )
        header_layout.addWidget(self._title_label)
        header_layout.addStretch()

        self._chevron = QLabel("\u25b8")
        self._chevron.setStyleSheet(
            f"""
            QLabel {{
                color: {pal['fg_dim']};
                font-size: 12px;
                background: transparent;
            }}
            """
        )
        header_layout.addWidget(self._chevron)

        # Content container (animated max-height)
        self._content_container = QWidget()
        self._content_container.setMaximumHeight(0)
        self._content_container.setStyleSheet("background: transparent;")
        content_layout = QVBoxLayout(self._content_container)
        content_layout.setContentsMargins(14, 0, 14, 14)
        content_layout.addWidget(content_widget)

        card_layout.addWidget(self._header)
        card_layout.addWidget(self._content_container)

        main_layout.addWidget(self._card)

        # Animation
        self._anim = QPropertyAnimation(self._content_container, b"maximumHeight")
        self._anim.setEasingCurve(QEasingCurve.Type.InOutCubic)

        self._header.mousePressEvent = self._toggle

    def _toggle(self, event=None) -> None:
        if self._expanded:
            self._collapse()
        else:
            self._expand()

    def _expand(self) -> None:
        self._expanded = True
        self._chevron.setText("\u25be")
        self._content_container.setMaximumHeight(16777215)
        self._content_container.adjustSize()
        target = self._content_container.sizeHint().height()
        self._content_container.setMaximumHeight(0)
        self._anim.setDuration(250)
        self._anim.setStartValue(0)
        self._anim.setEndValue(target)
        self._anim.start()

    def _collapse(self) -> None:
        self._expanded = False
        self._chevron.setText("\u25b8")
        self._anim.setDuration(200)
        self._anim.setStartValue(self._content_container.height())
        self._anim.setEndValue(0)
        self._anim.start()

    def toggle(self) -> None:
        """Programmatically toggle expanded state."""
        self._toggle()


class ConnectionStatusBar(QWidget):
    """Thin status bar showing connection state, latency, protocol, and display mode."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(32)
        pal = palette()

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # Gradient accent line
        accent_line = QFrame()
        accent_line.setFixedHeight(2)
        accent_line.setStyleSheet(
            f"QFrame {{ background: {pal['accent_gradient']}; border: none; }}"
        )
        main_layout.addWidget(accent_line)

        # Content area
        content = QWidget()
        content.setStyleSheet(f"QWidget {{ background: {pal['panel']}; }}")
        content_layout = QHBoxLayout(content)
        content_layout.setContentsMargins(12, 0, 12, 0)
        content_layout.setSpacing(16)

        self._status = StatusIndicator("disconnected")
        content_layout.addWidget(self._status)

        content_layout.addStretch()

        self._latency = QLabel("-- ms")
        self._latency.setStyleSheet(
            f"""
            QLabel {{
                color: {pal['fg_dim']};
                font-size: 11px;
                font-family: {_FONT};
                background: transparent;
            }}
            """
        )
        content_layout.addWidget(self._latency)

        self._protocol = QLabel("RDP")
        self._protocol.setStyleSheet(
            f"""
            QLabel {{
                color: {pal['fg_dim']};
                font-size: 11px;
                font-weight: 600;
                font-family: {_FONT};
                background: transparent;
            }}
            """
        )
        content_layout.addWidget(self._protocol)

        self._display = QLabel("")
        self._display.setStyleSheet(
            f"""
            QLabel {{
                color: {pal['fg_dim']};
                font-size: 11px;
                font-family: {_FONT};
                background: transparent;
            }}
            """
        )
        content_layout.addWidget(self._display)

        main_layout.addWidget(content)

    def set_status(self, status: str) -> None:
        self._status.set_status(status)

    def set_latency(self, latency: str) -> None:
        self._latency.setText(latency)

    def set_protocol(self, protocol: str) -> None:
        self._protocol.setText(protocol)

    def set_display_mode(self, mode: str) -> None:
        self._display.setText(mode)


# ----------------------------------------------------------------------
# Dialog scaffolding — the page/card chrome every tool dialog repeats
# ----------------------------------------------------------------------
#: Margins and spacing shared by every tabbed tool page.
PAGE_MARGINS = (8, 8, 8, 8)
PAGE_SPACING = 10
#: Margins and spacing shared by every "card" surface inside a page.
CARD_MARGINS = (12, 10, 12, 10)
CARD_SPACING = 8


def tab_page(*, spacing: int = PAGE_SPACING) -> tuple[QWidget, QVBoxLayout]:
    """A blank page for a ``QTabWidget`` plus its vertical layout.

    Returns ``(page, layout)``; the tool dialogs build their content into
    ``layout`` instead of restating the same margins six times over.
    """
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setContentsMargins(*PAGE_MARGINS)
    layout.setSpacing(spacing)
    return page, layout


def card(
    layout_cls: type = QHBoxLayout,
    *,
    margins: tuple[int, int, int, int] = CARD_MARGINS,
    spacing: int = CARD_SPACING,
) -> tuple[QWidget, Any]:
    """A ``card``-styled container widget plus its layout.

    ``card`` is the object name the stylesheet paints as a raised surface;
    pass ``layout_cls`` to pick the arrangement (``QHBoxLayout`` by default,
    ``QVBoxLayout``/``QFormLayout`` where a dialog needs them).
    """
    widget = QWidget()
    widget.setObjectName("card")
    layout = layout_cls(widget)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return widget, layout


# ----------------------------------------------------------------------
# Dialog shell — header, section card and action bar
#
# Every tool dialog (session editor, settings, SFTP, network tools …) shares
# the same three-part anatomy: an identity header, a stack of labelled
# section cards, and a persistent action bar. Building it once here keeps the
# alignment, spacing rhythm and affordances identical everywhere.
# ----------------------------------------------------------------------
class DialogHeader(QWidget):
    """Identity header for a dialog: tinted glyph tile, title, subtitle."""

    def __init__(
        self,
        title: str,
        subtitle: str = "",
        icon_name: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("dialogHeader")
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)

        self._icon = QLabel()
        self._icon.setObjectName("dialogGlyph")
        self._icon.setFixedSize(38, 38)
        self._icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if icon_name:
            self._icon.setPixmap(theme_icon(icon_name, palette()["accent"], 19).pixmap(19, 19))
        row.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignTop)

        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(2)

        self.title_label = QLabel(title)
        self.title_label.setObjectName("dialogTitle")
        col.addWidget(self.title_label)

        self.subtitle_label = QLabel(subtitle)
        self.subtitle_label.setObjectName("dialogSubtitle")
        self.subtitle_label.setWordWrap(True)
        self.subtitle_label.setVisible(bool(subtitle))
        col.addWidget(self.subtitle_label)
        row.addLayout(col, 1)

    def set_subtitle(self, text: str) -> None:
        self.subtitle_label.setText(text)
        self.subtitle_label.setVisible(bool(text))


class SectionCard(QWidget):
    """A titled card: accent rule + heading, hairline, then the fields.

    ``content`` is the widget to parent fields to — pass it to a form/box
    layout. ``add`` is a convenience for a vertical field stack.
    """

    def __init__(
        self,
        title: str,
        description: str = "",
        parent: QWidget | None = None,
        *,
        spacing: int = 9,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("sectionCard")
        # A plain QWidget only paints a stylesheet background when it is told
        # to; the app-wide sheet cannot set that attribute for us.
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        head = QWidget()
        head.setObjectName("sectionCardHead")
        hl = QHBoxLayout(head)
        hl.setContentsMargins(14, 8, 14, 8)
        hl.setSpacing(8)

        rule = QFrame()
        rule.setObjectName("sectionRule")
        rule.setFixedSize(3, 13)
        hl.addWidget(rule, 0, Qt.AlignmentFlag.AlignVCenter)

        label = QLabel(title)
        label.setObjectName("sectionCardTitle")
        hl.addWidget(label)

        if description:
            desc = QLabel(description)
            desc.setObjectName("sectionCardHint")
            hl.addWidget(desc)
        hl.addStretch(1)
        outer.addWidget(head)

        line = QFrame()
        line.setObjectName("hairline")
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFixedHeight(1)
        outer.addWidget(line)

        self.content = QWidget()
        self.content.setObjectName("sectionCardBody")
        self.fields = QVBoxLayout(self.content)
        self.fields.setContentsMargins(14, 11, 14, 12)
        self.fields.setSpacing(spacing)
        outer.addWidget(self.content)


class DialogActionBar(QWidget):
    """One row of dialog buttons with a clear primary on the right.

    ``add_left`` items sit at the far edge (destructive/secondary such as
    *Test* or *Delete*), ``add`` items cluster right, and ``primary`` is
    visually last so the default action is where the eye finishes.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("dialogActions")
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.setSpacing(8)
        self._right: list[QWidget] = []
        self._stretch = None
        self.primary: QPushButton | None = None

    def add_left(self, button: QPushButton) -> QPushButton:
        button.setMinimumHeight(34)
        self._row.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        self._ensure_stretch()
        return button

    def add(self, button: QPushButton, *, primary: bool = False) -> QPushButton:
        button.setMinimumHeight(34)
        self._ensure_stretch()
        self._row.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        self._right.append(button)
        if primary:
            button.setDefault(True)
            button.setObjectName("primary")
            self.primary = button
        return button

    def _ensure_stretch(self) -> None:
        if self._stretch is None:
            self._stretch = self._row.count()
            self._row.addStretch(1)


# ----------------------------------------------------------------------
# Motion, shadows and shimmer — polish layer (all optional via
# Settings → UI; see theme.MOTIONS_ENABLED)
# ----------------------------------------------------------------------
def _motion_on() -> bool:
    from .theme import MOTIONS_ENABLED

    return MOTIONS_ENABLED


def _run_opacity_animation(
    widget: QWidget, duration: int, configure, *, initial_opacity: float | None = None
) -> None:
    """Drive one opacity animation on ``widget`` and clean up after itself.

    ``configure`` receives the :class:`QPropertyAnimation` and sets the
    keyframes that distinguish a fade-in from a pulse. ``initial_opacity``
    pre-dims the widget so the very first painted frame already matches the
    animation's start value.

    Lifetime: the animation is a child of ``widget`` and is *not*
    deleteLater()'d — a deferred deletion of an animation whose parent was
    already torn down by the Python GC is a use-after-free. It simply stops
    when done, drops the graphics effect, and is released with the widget.
    """
    if not _motion_on():
        return
    effect = QGraphicsOpacityEffect(widget)
    widget.setGraphicsEffect(effect)
    if initial_opacity is not None:
        effect.setOpacity(initial_opacity)
    anim = QPropertyAnimation(effect, b"opacity", widget)
    anim.setDuration(duration)
    configure(anim)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)
    widget._kb_anim = anim  # keep a reference so the loop owns it

    def _cleanup() -> None:
        try:
            anim.disconnect(_cleanup)
        except (TypeError, RuntimeError):
            pass
        if widget.graphicsEffect() is effect:
            widget.setGraphicsEffect(None)
        widget._kb_anim = None

    anim.finished.connect(_cleanup)
    anim.start()


def animate_in(widget: QWidget, duration: int = 140) -> None:
    """Fade a dialog/panel in (opacity 0.55 → 1, ease-out).

    Skipped entirely when animations are disabled in Settings.
    """

    def configure(anim: QPropertyAnimation) -> None:
        anim.setStartValue(0.55)
        anim.setEndValue(1.0)

    _run_opacity_animation(widget, duration, configure, initial_opacity=0.55)


def pulse(widget: QWidget, duration: int = 320) -> None:
    """One soft opacity pulse — used when a session connects."""

    def configure(anim: QPropertyAnimation) -> None:
        anim.setKeyValueAt(0.0, 1.0)
        anim.setKeyValueAt(0.5, 0.45)
        anim.setKeyValueAt(1.0, 1.0)

    _run_opacity_animation(widget, duration, configure)


def soft_shadow(widget: QWidget, blur: int = 14, dy: int = 3, alpha: int = 90) -> None:
    """Soft drop shadow on floating surfaces (menus, cards)."""
    shadow = QGraphicsDropShadowEffect(widget)
    shadow.setBlurRadius(blur)
    shadow.setOffset(0, dy)
    shadow.setColor(QColor(0, 0, 0, alpha))
    widget.setGraphicsEffect(shadow)


class _HoverShadowFilter(QObject):
    """Event filter that lifts a card with a soft shadow while hovered.

    Subtle interactive feedback (suggestion: *interactive elements*) — the
    elevation appears on mouse-enter and disappears on leave. It is static
    styling, not motion, so it stays on even with animations disabled.
    """

    def __init__(self, widget: QWidget, blur: int, dy: int, alpha: int) -> None:
        super().__init__(widget)
        self._blur = blur
        self._dy = dy
        self._alpha = alpha

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 — Qt naming
        if event.type() == QEvent.Type.Enter:
            if obj.graphicsEffect() is None:
                soft_shadow(obj, blur=self._blur, dy=self._dy, alpha=self._alpha)
        elif event.type() == QEvent.Type.Leave:
            if obj.graphicsEffect() is not None:
                obj.setGraphicsEffect(None)
        return False


def install_hover_shadow(widget: QWidget, blur: int = 18, dy: int = 4, alpha: int = 70) -> None:
    """Give ``widget`` a soft drop shadow that appears while hovered."""
    hover_filter = _HoverShadowFilter(widget, blur, dy, alpha)
    widget.installEventFilter(hover_filter)
    widget._hover_shadow_filter = hover_filter  # keep the filter alive


class FlowLayout(QLayout):
    """Left-to-right flow that wraps to a new row when the width runs out.

    Used for the dashboard launcher tiles and shortcut chips so the welcome
    page stays usable on narrow windows (responsive design) instead of
    overflowing off-screen.
    """

    def __init__(self, parent=None, margin: int = 0, spacing: int = -1) -> None:
        super().__init__(parent)
        self._item_list: list = []
        self._h_spacing = spacing
        self._v_spacing = spacing
        if margin >= 0:
            self.setContentsMargins(margin, margin, margin, margin)

    # NB: no __del__ — calling back into Qt from a Python finalizer is a
    # segfault risk (the C++ layout may already be gone); Qt deletes the
    # layout with its parent widget and the items are owned by the widget.

    def addItem(self, item) -> None:  # noqa: N802 — Qt naming
        self._item_list.append(item)

    def count(self) -> int:
        return len(self._item_list)

    def itemAt(self, index: int):  # noqa: N802 — Qt naming
        if 0 <= index < len(self._item_list):
            return self._item_list[index]
        return None

    def takeAt(self, index: int):  # noqa: N802 — Qt naming
        if 0 <= index < len(self._item_list):
            return self._item_list.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802 — Qt naming
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._item_list:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QSize(margins.left() + margins.right(), margins.top() + margins.bottom())
        return size

    def horizontalSpacing(self) -> int:
        if self._h_spacing >= 0:
            return self._h_spacing
        parent = self.parentWidget()
        if parent is not None and parent.isWidgetType():
            from PySide6.QtWidgets import QStyle

            return parent.style().pixelMetric(
                QStyle.PixelMetric.PM_LayoutHorizontalSpacing, None, parent
            )
        return 8

    def verticalSpacing(self) -> int:
        if self._v_spacing >= 0:
            return self._v_spacing
        parent = self.parentWidget()
        if parent is not None and parent.isWidgetType():
            from PySide6.QtWidgets import QStyle

            return parent.style().pixelMetric(
                QStyle.PixelMetric.PM_LayoutVerticalSpacing, None, parent
            )
        return 8

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        margins = self.contentsMargins()
        effective = rect.adjusted(
            margins.left(), margins.top(), -margins.right(), -margins.bottom()
        )
        x = effective.x()
        y = effective.y()
        line_height = 0
        for item in self._item_list:
            space_x = self.horizontalSpacing()
            space_y = self.verticalSpacing()
            next_x = x + item.sizeHint().width() + space_x
            if next_x - space_x > effective.right() and line_height > 0:
                x = effective.x()
                y = y + line_height + space_y
                next_x = x + item.sizeHint().width() + space_x
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), item.sizeHint()))
            x = next_x
            line_height = max(line_height, item.sizeHint().height())
        return y + line_height - rect.y() + margins.bottom()


class ShimmerProgressBar(QProgressBar):
    """Progress bar with a moving highlight band while a transfer runs."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setTextVisible(False)
        self.setRange(0, 1000)
        self.setValue(0)
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._tick)

    def set_percent(self, pct: float) -> None:
        self.setValue(int(max(0.0, min(100.0, pct)) * 10))

    def start_shimmer(self) -> None:
        if _motion_on():
            self._timer.start()

    def stop_shimmer(self) -> None:
        self._timer.stop()
        self.setStyleSheet("")

    def _tick(self) -> None:
        from .theme import palette

        pal = palette()
        self._phase = (self._phase + 0.12) % 1.0
        s = f"{self._phase:.2f}"
        self.setStyleSheet(
            "QProgressBar { background: transparent; border: none; }"
            f"QProgressBar::chunk {{ border-radius: 4px;"
            f" background: qlineargradient(x1:0, y1:0, x2:1, y2:0,"
            f" stop:0 {pal['accent']}, stop:{s} {pal['accent_hover']},"
            f" stop:1 {pal['accent']}); }}"
        )
