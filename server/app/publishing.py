from __future__ import annotations

import json
import os
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from cryptography.fernet import Fernet, InvalidToken


GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels"


class PublishingConfigurationError(RuntimeError):
    pass


class PublishingProviderError(RuntimeError):
    pass


def _fernet() -> Fernet:
    key = os.getenv("PLAYFRAME_OAUTH_ENCRYPTION_KEY", "").strip()
    if not key:
        raise PublishingConfigurationError(
            "PLAYFRAME_OAUTH_ENCRYPTION_KEY must be configured before connecting publishing accounts"
        )
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise PublishingConfigurationError(
            "PLAYFRAME_OAUTH_ENCRYPTION_KEY is not a valid Fernet key"
        ) from exc


def encrypt_secret(value: str) -> str:
    if not value:
        raise ValueError("Cannot encrypt an empty publishing credential")
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_secret(value: str) -> str:
    try:
        return _fernet().decrypt(value.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise PublishingConfigurationError(
            "Stored publishing credentials cannot be decrypted; verify PLAYFRAME_OAUTH_ENCRYPTION_KEY"
        ) from exc


def _oauth_json_request(url: str, form: dict[str, str]) -> dict[str, Any]:
    body = urlencode(form).encode("utf-8")
    request = Request(
        url,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        detail = exc.read(1000).decode("utf-8", errors="replace")
        raise PublishingProviderError(
            f"Google OAuth returned HTTP {exc.code}: {detail}"
        ) from exc
    except (URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise PublishingProviderError(f"Google OAuth request failed: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("error"):
        detail = payload.get("error_description") or payload.get("error") if isinstance(payload, dict) else "invalid response"
        raise PublishingProviderError(f"Google OAuth request failed: {detail}")
    return payload


def exchange_google_code(
    *,
    code: str,
    code_verifier: str,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
) -> dict[str, Any]:
    return _oauth_json_request(
        GOOGLE_TOKEN_URL,
        {
            "code": code,
            "code_verifier": code_verifier,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        },
    )


def refresh_google_access_token(
    *,
    refresh_token: str,
    client_id: str,
    client_secret: str,
) -> dict[str, Any]:
    return _oauth_json_request(
        GOOGLE_TOKEN_URL,
        {
            "refresh_token": refresh_token,
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "refresh_token",
        },
    )


def get_google_channel_title(access_token: str) -> str:
    request = Request(
        GOOGLE_CHANNELS_URL + "?part=snippet&mine=true",
        headers={"Authorization": f"Bearer {access_token}"},
        method="GET",
    )
    try:
        with urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, json.JSONDecodeError):
        return "Connected YouTube channel"
    items = payload.get("items") if isinstance(payload, dict) else None
    if isinstance(items, list) and items:
        snippet = items[0].get("snippet") or {}
        title = str(snippet.get("title") or "").strip()
        if title:
            return title[:120]
    return "Connected YouTube channel"


def youtube_oauth_configured() -> bool:
    return bool(
        os.getenv("PLAYFRAME_YOUTUBE_CLIENT_ID", "").strip()
        and os.getenv("PLAYFRAME_YOUTUBE_CLIENT_SECRET", "").strip()
        and os.getenv("PLAYFRAME_YOUTUBE_REDIRECT_URI", "").strip()
    )


def publishing_encryption_configured() -> bool:
    try:
        _fernet()
        return True
    except PublishingConfigurationError:
        return False
