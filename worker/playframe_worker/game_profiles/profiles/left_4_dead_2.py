from ..base import GameProfile

PROFILE = GameProfile(
    profile_id="left_4_dead_2",
    display_name="Left 4 Dead 2",
    short_name="Left 4 Dead 2",
    aliases=("left 4 dead 2", "left_4_dead_2", "l4d2"),
    identification_patterns=(
        ("LEFT 4 DEAD 2", r"\bLEFT\s+4\s+DEAD\s*2\b|\bL4D2\b", 0.99),
    ),
    event_patterns=(
        ("TANK", r"\bTANK\b", 0.84),
        ("WITCH", r"\bWITCH\b", 0.82),
        ("HUNTER", r"\bHUNTER\b", 0.74),
        ("SMOKER", r"\bSMOKER\b", 0.74),
        ("BOOMER", r"\bBOOMER\b", 0.74),
        ("SPITTER", r"\bSPITTER\b", 0.74),
        ("JOCKEY", r"\bJOCKEY\b", 0.74),
        ("CHARGER", r"\bCHARGER\b", 0.74),
        ("INCAPACITATED", r"\bINCAPACITATED\b", 0.82),
        ("REVIVED", r"\bREVIVED\b", 0.68),
        ("RESCUED", r"\bRESCUED\b", 0.64),
        ("SAFE ROOM", r"\bSAFE\s+ROOM\b", 0.62),
        ("WITCH CR0WNED", r"\bWITCH\s+CROWNED\b", 0.92),
        ("VICTORY", r"\bVICTORY\b", 0.40),
        ("DEFEAT", r"\bDEFEAT\b", 0.36),
    ),
    highlight_priorities=(
        "special infected encounters and team callouts",
        "rescues, revives and incapacitations",
        "Tank and Witch encounters when the UI confirms them",
        "horde pressure, safe-room pushes and escapes",
        "co-op mishaps and recoveries supported by evidence",
    ),
    caption_guidance="Use Left 4 Dead 2 co-op and special-infected terminology. Keep the tone playful when the evidence supports a mishap; do not invent dialogue or team actions.",
    hashtag_guidance=("Left4Dead2", "L4D2", "CoopGaming"),
)
