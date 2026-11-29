"""Reusable empty-state placeholder primitive."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget

from ..design.tokens import SPACING, TYPOGRAPHY


class EmptyState(QWidget):
    """Centered empty-state view with title, subtitle, and optional CTA."""

    action_triggered = Signal()

    def __init__(
        self,
        title: str,
        description: str = "",
        *,
        action_label: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(SPACING.sm)

        title_lbl = QLabel(title)
        title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title_lbl.setStyleSheet(
            f"font-size: {TYPOGRAPHY.section_px}px; font-weight: 600;"
        )
        layout.addWidget(title_lbl)

        if description:
            desc_lbl = QLabel(description)
            desc_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            desc_lbl.setWordWrap(True)
            layout.addWidget(desc_lbl)

        if action_label:
            btn = QPushButton(action_label)
            btn.clicked.connect(self.action_triggered.emit)
            layout.addWidget(btn, alignment=Qt.AlignmentFlag.AlignCenter)
