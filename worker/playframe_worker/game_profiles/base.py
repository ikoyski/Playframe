from __future__ import annotations

from dataclasses import dataclass


Pattern = tuple[str, str, float]


@dataclass(frozen=True)
class GameProfile:
    """Declarative game-specific evidence and creative guidance."""

    profile_id: str
    display_name: str
    short_name: str
    aliases: tuple[str, ...]
    identification_patterns: tuple[Pattern, ...]
    event_patterns: tuple[Pattern, ...]
    highlight_priorities: tuple[str, ...]
    caption_guidance: str
    hashtag_guidance: tuple[str, ...]
