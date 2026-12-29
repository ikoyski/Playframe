from ..base import GameProfile

PROFILE = GameProfile(
    profile_id="mlbb",
    display_name="Mobile Legends: Bang Bang",
    short_name="MLBB",
    aliases=("mlbb", "mobile_legends", "mobile_legends_bang_bang", "mobile legends", "mobile legends bang bang"),
    identification_patterns=(
        ("MOBILE LEGENDS", r"\bMOBILE\s+LEGENDS(?:\s*[:\-]?\s*BANG\s+BANG)?\b", 0.99),
        ("MLBB", r"\bMLBB\b", 0.98),
    ),
    event_patterns=(
        ("SAVAGE", r"\bSAVAGE\b", 0.99),
        ("MANIAC", r"\bMANIAC\b", 0.96),
        ("GODLIKE", r"\bGODLIKE\b", 0.88),
        ("LEGENDARY", r"\bLEGENDARY\b", 0.84),
        ("TRIPLE KILL", r"\bTRIPLE\s+KILL\b", 0.84),
        ("WIPED OUT", r"\bWIPED\s+OUT\b", 0.82),
        ("KILLING SPREE", r"\bKILLING\s+SPREE\b", 0.76),
        ("DOUBLE KILL", r"\bDOUBLE\s+KILL\b", 0.72),
        ("SHUT DOWN", r"\bSHUT\s+DOWN\b", 0.70),
        ("FIRST BLOOD", r"\bFIRST\s+BLOOD\b", 0.66),
        ("HAS SLAIN", r"\bHAS\s+SLAIN\b", 0.57),
        ("VICTORY", r"\bVICTORY\b", 0.42),
        ("DEFEAT", r"\bDEFEAT\b", 0.38),
    ),
    highlight_priorities=(
        "Maniac and Savage announcements",
        "multi-kill and shutdown sequences",
        "team fights and clutch escapes",
        "Lord, Turtle and turret objectives",
        "match result and decisive ending",
    ),
    caption_guidance="Use MOBA language naturally. Keep hero, skill and objective claims grounded in OCR evidence; never invent a hero or ability.",
    hashtag_guidance=("MobileLegends", "MLBB", "MobileLegendsBangBang"),
)
