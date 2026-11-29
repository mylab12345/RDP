"""Unit tests for the modern UI design tokens."""

from __future__ import annotations

import pytest

from rdpstudio.ui.design.tokens import RADIUS, SPACING, TYPOGRAPHY

pytestmark = pytest.mark.unit


def test_spacing_scale_is_monotonic():
    assert SPACING.xs < SPACING.sm < SPACING.md < SPACING.lg < SPACING.xl < SPACING.xxl


def test_radius_and_typography_defaults():
    assert RADIUS.sm < RADIUS.md < RADIUS.lg < RADIUS.pill
    assert "Inter" in TYPOGRAPHY.ui_family
    assert TYPOGRAPHY.caption_px < TYPOGRAPHY.body_px < TYPOGRAPHY.section_px < TYPOGRAPHY.title_px
