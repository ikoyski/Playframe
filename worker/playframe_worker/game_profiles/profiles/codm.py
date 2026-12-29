from ..base import GameProfile

PROFILE = GameProfile(
    profile_id="codm",
    display_name="Call of Duty: Mobile",
    short_name="CODM",
    aliases=("call_of_duty_mobile", "call of duty mobile", "callofdutymobile", "cod mobile"),
    identification_patterns=(
        ("CALL OF DUTY MOBILE", r"\bCALL\s+OF\s+DUTY\s*[:\-]?\s*MOBILE\b", 0.99),
        ("CODM", r"\bCODM\b", 0.97),
    ),
    event_patterns=(
        ("NUCLEAR", r"\bNUCLEAR\b", 0.99),
        ("FURY KILL", r"\bFURY\s+KILL\b", 0.96),
        ("MERCILESS", r"\bMERCILESS\b", 0.91),
        ("UNSTOPPABLE", r"\bUNSTOPPABLE\b", 0.88),
        ("HEADSHOT", r"\bHEAD\s*SHOT\b", 0.84),
        ("QUAD KILL", r"\bQUAD\s+KILL\b", 0.86),
        ("TRIPLE KILL", r"\bTRIPLE\s+KILL\b", 0.82),
        ("DOUBLE KILL", r"\bDOUBLE\s+KILL\b", 0.76),
        ("KILL STREAK", r"\bKILL\s+STREAK\b", 0.78),
        ("FIRST BLOOD", r"\bFIRST\s+BLOOD\b", 0.68),
        ("KILL CONFIRMED", r"\bKILL\s+CONFIRMED\b", 0.66),
        ("CAPTURED", r"\bCAPTURED\b", 0.58),
        ("MVP", r"\bMVP\b", 0.56),
        ("VICTORY", r"\bVICTORY\b", 0.46),
        ("DEFEAT", r"\bDEFEAT\b", 0.40),
    ),
    highlight_priorities=(
        "kill-feed sequences and verified eliminations",
        "multi-kills, headshots and kill-streak announcements",
        "objective captures and objective-mode turning points",
        "clutch plays and close match endings",
        "victory, defeat and MVP screens",
    ),
    caption_guidance="Use FPS and CODM terminology. Distinguish a confirmed multi-kill or streak from a generic firefight; do not infer weapon, rank or mode unless evidence supports it.",
    hashtag_guidance=("CallOfDutyMobile", "CODM", "CODMobile"),
)
