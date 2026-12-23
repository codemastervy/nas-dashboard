"""Session authentication for the dashboard itself.

This app can browse, move and delete everything on every disk, and can hand
out SMB credentials. On a home LAN that is reachable by every guest phone and
every IoT device on the same subnet, so it is gated by default rather than
open by default.

One admin password, supplied by environment variable, exchanged for a signed
session cookie. Deliberately not a user database: the SMB users managed by
this app are for file access, not for administering the NAS.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import threading
import time
from typing import Optional

from fastapi import Cookie, HTTPException, Response
from itsdangerous import BadSignature, URLSafeTimedSerializer

from .config import (ADMIN_PASSWORD, AUTH_ENABLED, SESSION_SECRET,
                     SESSION_TTL_SECONDS)
from .services.store import settings_store

log = logging.getLogger(__name__)

COOKIE_NAME = "nasdash_session"

# Failed-login throttle, per source address. Small and in-memory on purpose:
# it exists to make online password guessing impractical, not to survive a
# restart.
_lock = threading.Lock()
_failures: dict[str, list[float]] = {}
_MAX_FAILURES = 8
_WINDOW = 300.0


def _secret() -> str:
    if SESSION_SECRET:
        return SESSION_SECRET
    # Persist a generated secret so sessions survive a container restart.
    # Without this, every restart would silently log everyone out.
    data = settings_store.read()
    secret = data.get("session_secret")
    if not secret:
        secret = secrets.token_urlsafe(48)
        data["session_secret"] = secret
        settings_store.write(data)
        log.info("generated a session secret and stored it in the data volume")
    return secret


def _serializer() -> URLSafeTimedSerializer:
    # The password is part of the signing key, so changing it signs every
    # browser out. That is what someone changing a leaked password expects.
    key = hmac.new(_secret().encode(), ADMIN_PASSWORD.encode(),
                   hashlib.sha256).hexdigest()
    return URLSafeTimedSerializer(key, salt="nasdash-session")


def auth_configured() -> bool:
    return bool(ADMIN_PASSWORD)


def auth_required() -> bool:
    return AUTH_ENABLED and auth_configured()


def throttled(client: str) -> bool:
    now = time.monotonic()
    with _lock:
        # Forget every address whose window has passed, not only this one:
        # otherwise the table grows for as long as the app runs.
        for key in list(_failures):
            recent = [t for t in _failures[key] if now - t < _WINDOW]
            if recent:
                _failures[key] = recent
            else:
                del _failures[key]
        return len(_failures.get(client, [])) >= _MAX_FAILURES


def record_failure(client: str) -> None:
    with _lock:
        _failures.setdefault(client, []).append(time.monotonic())


def clear_failures(client: str) -> None:
    with _lock:
        _failures.pop(client, None)


def verify_password(candidate: str) -> bool:
    if not ADMIN_PASSWORD:
        return False
    # Constant-time: a timing oracle on the admin password would be a real
    # weakness on a LAN where an attacker can make thousands of attempts.
    return hmac.compare_digest(
        hashlib.sha256(candidate.encode()).digest(),
        hashlib.sha256(ADMIN_PASSWORD.encode()).digest(),
    )


def issue_session(response: Response, secure: bool = False) -> None:
    token = _serializer().dumps({"sub": "admin", "jti": secrets.token_urlsafe(12)})
    response.set_cookie(
        COOKIE_NAME, token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,          # not readable from JS, so XSS cannot lift it
        samesite="lax",         # blocks cross-site form posts
        secure=secure,          # only over HTTPS when the app knows it has it
        path="/",
    )


def clear_session(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/")


def _claims(token: Optional[str]) -> Optional[dict]:
    if not token:
        return None
    try:
        claims = _serializer().loads(token, max_age=SESSION_TTL_SECONDS)
    except BadSignature:  # SignatureExpired is a subclass
        return None
    return claims if isinstance(claims, dict) else None


def revoke_session(token: Optional[str]) -> None:
    """Make a signed-out token useless, across restarts as well."""
    claims = _claims(token)
    if not claims or not claims.get("jti"):
        return
    now = time.time()

    def mutate(data):
        revoked = {jti: until for jti, until
                   in data.get("revoked_sessions", {}).items() if until > now}
        # After this the token has expired on its own.
        revoked[claims["jti"]] = now + SESSION_TTL_SECONDS
        data["revoked_sessions"] = revoked

    settings_store.update(mutate)


def session_valid(token: Optional[str]) -> bool:
    claims = _claims(token)
    if not claims or not claims.get("jti"):
        return False
    return claims["jti"] not in settings_store.read().get("revoked_sessions", {})


async def require_auth(
    nasdash_session: Optional[str] = Cookie(default=None),
) -> None:
    """FastAPI dependency guarding every mutating and data-bearing route."""
    if not auth_required():
        return
    if not session_valid(nasdash_session):
        raise HTTPException(status_code=401, detail="authentication required")
