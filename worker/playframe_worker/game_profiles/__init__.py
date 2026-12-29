"""Modular game intelligence profiles for Playframe's shared analyzer."""
from .detector import detect_game_profile, extract_profile_events, resolve_game_profile
from .registry import GAME_PROFILES, get_game_profile, list_game_profiles

__all__ = [
    "GAME_PROFILES",
    "detect_game_profile",
    "extract_profile_events",
    "get_game_profile",
    "list_game_profiles",
    "resolve_game_profile",
]
