from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import time
from math import ceil
from typing import Any

SESSION_COOKIE_NAME = "playframe.sid"
SESSION_TTL_SECONDS = 12 * 60 * 60
LOGIN_WINDOW_SECONDS = 15 * 60
MAX_LOGIN_ATTEMPTS = 5


class AppAuthGate:
    """Single-password browser login with signed, expiring server-side sessions."""

    def __init__(
        self,
        password_hash: str | None = None,
        session_secret: str | None = None,
        cookie_secure: bool | None = None,
    ) -> None:
        configured_hash = (
            os.getenv("PLAYFRAME_APP_PASSWORD_HASH", "") if password_hash is None else password_hash
        ).strip().lower()
        if configured_hash and not re.fullmatch(r"[a-f0-9]{64}", configured_hash):
            raise ValueError(
                "PLAYFRAME_APP_PASSWORD_HASH must be a 64-character hexadecimal SHA-256 hash."
            )
        self.password_hash = configured_hash
        self.enabled = bool(configured_hash)

        configured_secret = (
            os.getenv("PLAYFRAME_SESSION_SECRET", "") if session_secret is None else session_secret
        ).strip()
        if self.enabled and len(configured_secret) < 32:
            raise ValueError(
                "PLAYFRAME_SESSION_SECRET must contain at least 32 characters when password "
                "authentication is enabled."
            )
        self.session_secret = (configured_secret or secrets.token_urlsafe(48)).encode("utf-8")

        if cookie_secure is None:
            configured_cookie_secure = os.getenv("PLAYFRAME_COOKIE_SECURE", "").strip().lower()
            if configured_cookie_secure and configured_cookie_secure not in {"true", "false"}:
                raise ValueError("PLAYFRAME_COOKIE_SECURE must be true or false.")
            self.cookie_secure = (
                configured_cookie_secure == "true"
                if configured_cookie_secure
                else self.enabled
            )
        else:
            self.cookie_secure = cookie_secure

        self.sessions: dict[str, int] = {}
        self.login_attempts: dict[str, dict[str, float | int]] = {}

    def verify_password(self, password: Any) -> bool:
        if not self.enabled or not isinstance(password, str) or not password or len(password) > 1024:
            return False
        candidate = hashlib.sha256(password.encode("utf-8")).hexdigest()
        return hmac.compare_digest(candidate, self.password_hash)

    def create_session(self, now: float | None = None) -> str:
        issued_at = int(time.time() if now is None else now)
        expires_at = issued_at + SESSION_TTL_SECONDS
        self.sessions = {
            active_id: active_expiry
            for active_id, active_expiry in self.sessions.items()
            if active_expiry > issued_at
        }
        session_id = secrets.token_urlsafe(32)
        signed_value = f"{session_id}.{expires_at}"
        signature = hmac.new(
            self.session_secret, signed_value.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        self.sessions[session_id] = expires_at
        return f"{signed_value}.{signature}"

    def is_valid_session(self, cookie_value: str | None, now: float | None = None) -> bool:
        if not self.enabled:
            return True
        if not isinstance(cookie_value, str):
            return False

        parts = cookie_value.split(".")
        if len(parts) != 3:
            return False
        session_id, expires_text, supplied_signature = parts
        if not session_id or not expires_text.isdigit():
            return False

        expires_at = int(expires_text)
        current_time = int(time.time() if now is None else now)
        if expires_at <= current_time or self.sessions.get(session_id) != expires_at:
            self.sessions.pop(session_id, None)
            return False

        signed_value = f"{session_id}.{expires_at}"
        expected_signature = hmac.new(
            self.session_secret, signed_value.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(supplied_signature, expected_signature)

    def revoke_session(self, cookie_value: str | None) -> None:
        if not isinstance(cookie_value, str):
            return
        session_id = cookie_value.split(".", 1)[0]
        if session_id:
            self.sessions.pop(session_id, None)

    def login_retry_after(self, client_key: str, now: float | None = None) -> int:
        current_time = time.monotonic() if now is None else now
        record = self.login_attempts.get(client_key)
        if not record or current_time - float(record["window_started"]) >= LOGIN_WINDOW_SECONDS:
            self.login_attempts[client_key] = {
                "count": 0,
                "window_started": current_time,
                "blocked_until": 0,
            }
            return 0
        blocked_until = float(record["blocked_until"])
        return max(0, ceil(blocked_until - current_time))

    def record_failed_login(self, client_key: str, now: float | None = None) -> None:
        current_time = time.monotonic() if now is None else now
        record = self.login_attempts.get(client_key)
        if not record or current_time - float(record["window_started"]) >= LOGIN_WINDOW_SECONDS:
            record = {"count": 0, "window_started": current_time, "blocked_until": 0}
        record["count"] = int(record["count"]) + 1
        if int(record["count"]) >= MAX_LOGIN_ATTEMPTS:
            record["blocked_until"] = current_time + LOGIN_WINDOW_SECONDS
            record["count"] = 0
            record["window_started"] = current_time
        self.login_attempts[client_key] = record

    def clear_login_attempts(self, client_key: str) -> None:
        self.login_attempts.pop(client_key, None)


def get_client_key(request: Any) -> str:
    # Caddy appends the client address to X-Forwarded-For. Use the rightmost
    # address so a caller-supplied value at the start of the header is ignored.
    forwarded_for = request.headers.get("x-forwarded-for", "")
    if forwarded_for.strip():
        return forwarded_for.rsplit(",", 1)[-1].strip() or "unknown"
    client = getattr(request, "client", None)
    return getattr(client, "host", None) or "unknown"


def is_same_origin(origin: str | None, host: str | None) -> bool:
    if not origin:
        return True
    if not host:
        return False
    from urllib.parse import urlsplit

    try:
        parsed = urlsplit(origin)
        return parsed.scheme in {"http", "https"} and parsed.netloc.casefold() == host.casefold()
    except ValueError:
        return False
