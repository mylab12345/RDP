"""Reusable Card container primitive."""

from __future__ import annotations

from PySide6.QtWidgets import QFrame, QVBoxLayout

from ..design.tokens import RADIUS, SPACING


class Card(QFrame):
    """Elevated surface container with consistent padding and radius."""

    def __init__(self, parent=None, *, padding: int = SPACING.lg) -> None:
        super().__init__(parent)
        self.setObjectName("ModernCard")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setStyleSheet(
            f"#ModernCard {{ border-radius: {RADIUS.md}px; padding: {padding}px; }}"
        )
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(padding, padding, padding, padding)
        self._layout.setSpacing(SPACING.sm)

    @property
    def body_layout(self) -> QVBoxLayout:
        return self._layout
