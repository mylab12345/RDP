"""Semantic status badge primitive."""

from __future__ import annotations

from PySide6.QtWidgets import QLabel

from ..design.tokens import RADIUS, SPACING, TYPOGRAPHY


class StatusBadge(QLabel):
    """Compact pill badge for connection/health states."""

    def __init__(self, text: str = "", *, tone: str = "info", parent=None) -> None:
        super().__init__(text, parent)
        self.setObjectName("StatusBadge")
        self.setProperty("tone", tone)
        self.setStyleSheet(
            f"#StatusBadge {{ "
            f"border-radius: {RADIUS.sm}px; "
            f"padding: 2px {SPACING.sm}px; "
            f"font-size: {TYPOGRAPHY.caption_px}px; "
            f"font-weight: 600; }}"
        )

    def set_tone(self, tone: str) -> None:
        self.setProperty("tone", tone)
        self.style().unpolish(self)
        self.style().polish(self)
