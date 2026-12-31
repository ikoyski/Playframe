from ..base import GameProfile

PROFILE = GameProfile(
    profile_id="world_war_z",
    display_name="World War Z",
    short_name="World War Z",
    aliases=("world war z", "world_war_z", "wwz"),
    identification_patterns=(
        ("WORLD WAR Z", r"\bWORLD\s+WAR\s*:?\s*Z\b", 0.99),
        ("WWZ", r"\bWWZ\b", 0.96),
        ("SWARM INCOMING", r"\bSWARM\s+(?:IS\s+)?INCOMING\b", 0.88),
        ("SPECIAL INFECTED", r"\bSPECIAL\s+INFECTED\b", 0.86),
        ("AUTOTURRET", r"\bAUTO\s*TURRET\b", 0.84),
        ("BREACH", r"\bBREACH\b", 0.72),
    ),
    event_patterns=(
        ("SWARM INCOMING", r"\bSWARM\s+(?:IS\s+)?(?:INCOMING|APPROACHING)\b", 0.96),
        ("HORDE", r"\bHORDE\b", 0.84),
        ("SWARM", r"\bSWARM\b", 0.78),
        ("SPECIAL INFECTED", r"\bSPECIAL\s+INFECTED\b", 0.88),
        ("BREACH", r"\bBREACH\b", 0.64),
        ("DEFEND", r"\bDEFEND\b", 0.58),
        ("EXTRACTION", r"\bEXTRACTION\b|\bEXTRACT\b", 0.68),
        ("TEAMMATE DOWN", r"\b(?:TEAMMATE|ALLY)\s+DOWN\b", 0.72),
        ("RESCUE", r"\bRESCUE\b", 0.56),
        ("VICTORY", r"\bVICTORY\b", 0.42),
        ("DEFEAT", r"\bDEFEAT\b", 0.38),
    ),
    highlight_priorities=(
        "large swarm encounters and escalating horde pressure",
        "special infected threats when explicitly identified",
        "defensive holds, breaches and objective pressure",
        "rescues, escapes and extraction sequences",
        "team survival and mission outcomes",
    ),
    caption_guidance="Use cooperative zombie-survival language. Do not claim a special infected type or a horde size without supporting evidence.",
    hashtag_guidance=("WorldWarZ", "WWZ", "ZombieSurvival"),
)
