from ..base import GameProfile

PROFILE = GameProfile(
    profile_id="generic",
    display_name="Generic gameplay",
    short_name="Gameplay",
    aliases=("generic", "other", "unknown"),
    identification_patterns=(),
    event_patterns=(
        ("MISSION COMPLETE", r"\bMISSION\s+COMPLETE\b", 0.56),
        ("VICTORY", r"\bVICTORY\b", 0.44),
        ("DEFEAT", r"\bDEFEAT\b", 0.40),
        ("LEVEL COMPLETE", r"\bLEVEL\s+COMPLETE\b", 0.52),
    ),
    highlight_priorities=(
        "corroborated audio peaks and sequences of visual activity",
        "clear round, mission and level outcomes when visible",
        "distinct scene and action changes near other evidence",
    ),
    caption_guidance="Use neutral gaming language. Describe only visible, corroborated activity and avoid game-specific mechanics or terminology.",
    hashtag_guidance=("Gameplay", "GamingHighlights", "Gaming"),
)
