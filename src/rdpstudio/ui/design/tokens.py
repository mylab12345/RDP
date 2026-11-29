"""Modern design system tokens for RDP Studio (KB-Remote).

Pure Python constants and dataclasses (no Qt imports) so tokens can be
imported and tested headlessly.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SpacingTokens:
    xs: int = 4
    sm: int = 8
    md: int = 12
    lg: int = 16
    xl: int = 24
    xxl: int = 32


@dataclass(frozen=True)
class RadiusTokens:
    sm: int = 6
    md: int = 10
    lg: int = 14
    pill: int = 999


@dataclass(frozen=True)
class TypographyTokens:
    ui_family: str = "Inter, 'Segoe UI', system-ui, -apple-system, sans-serif"
    mono_family: str = "'JetBrains Mono', 'Cascadia Code', Consolas, monospace"
    caption_px: int = 11
    body_px: int = 13
    section_px: int = 15
    title_px: int = 20


SPACING = SpacingTokens()
RADIUS = RadiusTokens()
TYPOGRAPHY = TypographyTokens()
