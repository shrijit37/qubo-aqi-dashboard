"""Small, dependency-free session helpers for the AQI dashboard.

The dashboard is a single-user app. A successful login receives an
HMAC-signed, HttpOnly cookie that lasts for ``AQI_SESSION_DAYS`` (30 by
default). Keeping the signing key stable across restarts means an installed
PWA stays signed in instead of asking for the password again every time the
container is redeployed.

This module intentionally uses only the standard library so the token logic can
be unit-tested without installing aiohttp/qubopy.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from typing import Any

LOG = logging.getLogger("aqi")
SESSION_COOKIE = "aqi_session"
DEFAULT_SESSION_DAYS = 30
MAX_SESSION_DAYS = 365
_PARTIAL_CONFIG_WARNED = False
_NO_CREDENTIALS_WARNED = False
_FALLBACK_SECRET = secrets.token_bytes(32)
_FALLBACK_SECRET_WARNED = False


def auth_enabled() -> bool:
    """Authentication is on when both credentials are configured.

    A half-configured deployment (only one of the two variables present) fails
    closed and keeps the API protected instead of silently exposing it.
    """
    global _PARTIAL_CONFIG_WARNED, _NO_CREDENTIALS_WARNED
    user = os.getenv("AQI_USERNAME")
    password = os.getenv("AQI_PASSWORD")
    if bool(user) != bool(password):
        if not _PARTIAL_CONFIG_WARNED:
            LOG.error(
                "AQI_USERNAME and AQI_PASSWORD must both be set; "
                "refusing to expose the private API"
            )
            _PARTIAL_CONFIG_WARNED = True
        return True
    if user and password:
        return True
    if os.getenv("AQI_AUTH_DISABLED") == "1":
        return False
    if not _NO_CREDENTIALS_WARNED:
        LOG.error(
            "No dashboard credentials configured; refusing to expose the private API. "
            "Set AQI_AUTH_DISABLED=1 only for local development."
        )
        _NO_CREDENTIALS_WARNED = True
    return True


def session_days() -> int:
    try:
        days = int(os.getenv("AQI_SESSION_DAYS", str(DEFAULT_SESSION_DAYS)))
    except (TypeError, ValueError):
        days = DEFAULT_SESSION_DAYS
    return max(1, min(days, MAX_SESSION_DAYS))


def session_ttl_seconds() -> int:
    return session_days() * 86_400


def session_secret() -> bytes:
    """Return the cookie signing key.

    Production resolves a high-entropy key at startup (``AQI_SESSION_SECRET``
    or one generated and persisted in the database). The random per-process
    fallback keeps tokens unforgeable even when that wiring is skipped; the
    only cost is that sessions do not survive a restart.
    """
    global _FALLBACK_SECRET_WARNED
    explicit = os.getenv("AQI_SESSION_SECRET")
    if explicit:
        return explicit.encode("utf-8")
    if not _FALLBACK_SECRET_WARNED:
        LOG.warning(
            "AQI_SESSION_SECRET is unset; using a random per-process key. "
            "Installed apps will need to sign in again after a restart."
        )
        _FALLBACK_SECRET_WARNED = True
    return _FALLBACK_SECRET


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def create_session_token(
    user: str,
    *,
    now: float | None = None,
    ttl: int | None = None,
    secret: bytes | None = None,
    version: int = 0,
    kind: str = "session",
) -> tuple[str, int]:
    """Create ``(token, expires_at)`` for a user.

    ``kind`` separates browser cookie sessions from mobile bearer tokens;
    revoking the session generation invalidates both.
    """
    issued_at = time.time() if now is None else now
    lifetime = session_ttl_seconds() if ttl is None else ttl
    payload = {
        "sub": user,
        "iat": issued_at,
        "exp": issued_at + lifetime,
        "ver": int(version),
        "kind": kind,
    }
    encoded = _b64encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    signature = hmac.new(
        secret or session_secret(), encoded.encode("ascii"), hashlib.sha256
    ).digest()
    return f"{encoded}.{_b64encode(signature)}", payload["exp"]


def verify_session_token(
    token: str | None,
    *,
    now: float | None = None,
    secret: bytes | None = None,
    min_version: int = 0,
) -> dict[str, Any] | None:
    """Return the token payload when the signature, expiry and version are valid."""
    if not token or token.count(".") != 1:
        return None
    encoded, supplied_signature = token.split(".", 1)
    try:
        expected = hmac.new(
            secret or session_secret(), encoded.encode("ascii"), hashlib.sha256
        ).digest()
        supplied = _b64decode(supplied_signature)
    except (ValueError, UnicodeError, binascii.Error):
        return None
    if not hmac.compare_digest(expected, supplied):
        return None
    try:
        payload = json.loads(_b64decode(encoded).decode("utf-8"))
    except (ValueError, UnicodeError, binascii.Error, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    subject = payload.get("sub")
    expires_at = payload.get("exp")
    if not isinstance(subject, str) or not isinstance(expires_at, (int, float)):
        return None
    # Use the untruncated time so a token stops being valid the instant its
    # exp passes, not up to a second later.
    current_time = time.time() if now is None else now
    if expires_at <= current_time:
        return None
    version = payload.get("ver", 0)
    if not isinstance(version, int) or version < min_version:
        return None
    return payload


def credentials_match(username: str, password: str) -> bool:
    expected_user = os.getenv("AQI_USERNAME", "")
    expected_password = os.getenv("AQI_PASSWORD", "")
    if not expected_user or not expected_password:
        return False
    # compare_digest accepts ASCII str only, so compare UTF-8 bytes. This keeps
    # non-ASCII credentials working and turns bad input into a normal failure.
    user_ok = hmac.compare_digest(
        username.encode("utf-8"), expected_user.encode("utf-8")
    )
    password_ok = hmac.compare_digest(
        password.encode("utf-8"), expected_password.encode("utf-8")
    )
    return user_ok and password_ok


def basic_auth_username(header: str) -> str | None:
    """Username carried by a Basic header, for per-account throttling."""
    if not header.startswith("Basic "):
        return None
    try:
        decoded = base64.b64decode(header[6:]).decode("utf-8")
    except (ValueError, UnicodeDecodeError, binascii.Error):
        return None
    return decoded.partition(":")[0] or None


def basic_token_matches(header: str) -> bool:
    """Validate an ``Authorization: Basic ...`` header, if present."""
    if not header.startswith("Basic "):
        return False
    try:
        decoded = base64.b64decode(header[6:]).decode("utf-8")
    except (ValueError, UnicodeDecodeError, binascii.Error):
        return False
    username, _, password = decoded.partition(":")
    return credentials_match(username, password)
