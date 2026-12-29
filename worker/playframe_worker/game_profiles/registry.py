from __future__ import annotations

import re

from .base import GameProfile
from .profiles.codm import PROFILE as CODM
from .profiles.generic import PROFILE as GENERIC
from .profiles.left_4_dead_2 import PROFILE as LEFT_4_DEAD_2
from .profiles.mlbb import PROFILE as MLBB
from .profiles.world_war_z import PROFILE as WORLD_WAR_Z


GAME_PROFILES: dict[str, GameProfile] = {
    profile.profile_id: profile
    for profile in (MLBB, CODM, WORLD_WAR_Z, LEFT_4_DEAD_2, GENERIC)
}


def normalize_profile_key(value: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().lower()).strip("_")


_ALIAS_TO_ID: dict[str, str] = {}
for _profile in GAME_PROFILES.values():
    _ALIAS_TO_ID[normalize_profile_key(_profile.profile_id)] = _profile.profile_id
    for _alias in _profile.aliases:
        _ALIAS_TO_ID[normalize_profile_key(_alias)] = _profile.profile_id
    _ALIAS_TO_ID[normalize_profile_key(_profile.display_name)] = _profile.profile_id


def resolve_profile_id(value: str | None) -> str | None:
    if normalize_profile_key(value) == "auto":
        return "auto"
    return _ALIAS_TO_ID.get(normalize_profile_key(value))


def get_game_profile(value: str | None) -> GameProfile:
    """Return a known profile; unknown values safely resolve to Generic."""
    profile_id = resolve_profile_id(value)
    return GAME_PROFILES.get(profile_id or "generic", GENERIC)


def list_game_profiles() -> list[dict[str, str]]:
    return [
        {"id": profile.profile_id, "name": profile.display_name}
        for profile in GAME_PROFILES.values()
    ]
