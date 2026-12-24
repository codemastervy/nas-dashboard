"""Checks that have to happen before a request body is read.

FastAPI parses the body before it runs a route's dependencies, so
`require_auth` on its own answers 401 only after the whole upload has been
written to the temp folder, or the whole JSON body held in memory. Anyone on
the network could fill the disk or the memory without a password. This sits in
front of the routes and refuses such a request on its headers alone.
"""
from __future__ import annotations

from urllib.parse import urlsplit

from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse

from . import auth

# Reachable without a session. Their bodies are at most a password.
OPEN_PATHS = {"/api/health", "/api/auth/status", "/api/auth/login",
              "/api/auth/logout"}
OPEN_BODY_LIMIT = 64 * 1024

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
# Changes nothing, and another site cannot read the reply. It is sent by a
# plain form, for which the no-referrer policy makes browsers say
# `Origin: null`, so it could not pass the check below on a plain-HTTP LAN.
_ANY_ORIGIN = {"/api/files/zip"}


def _foreign(conn: HTTPConnection) -> bool:
    """Was this sent by a page of another site?

    The cookie is SameSite=Lax, but a "site" ignores the port: a page of any
    other app on this same machine still gets the cookie sent along. Programs
    that are not browsers send neither header and are let through; they have
    no cookie to abuse.
    """
    fetch_site = conn.headers.get("sec-fetch-site")
    if fetch_site:
        return fetch_site not in {"same-origin", "none"}
    origin = conn.headers.get("origin")
    if not origin:
        return False
    own = {conn.headers.get("host", "").lower(),
           conn.headers.get("x-forwarded-host", "").lower()} - {""}
    return urlsplit(origin).netloc.lower() not in own


class Guard:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            return await self.app(scope, receive, send)
        conn = HTTPConnection(scope)
        path = scope["path"]

        async def refuse(status: int, detail: str) -> None:
            await JSONResponse({"detail": detail}, status)(scope, receive, send)

        if (scope["method"] not in _SAFE_METHODS and path not in _ANY_ORIGIN
                and _foreign(conn)):
            return await refuse(403, "this request came from another site")

        if path not in OPEN_PATHS:
            if auth.auth_required() and not auth.session_valid(
                    conn.cookies.get(auth.COOKIE_NAME)):
                return await refuse(401, "authentication required")
            return await self.app(scope, receive, send)

        length = conn.headers.get("content-length", "")
        if length.isdigit() and int(length) > OPEN_BODY_LIMIT:
            return await refuse(413, "request too large")
        # A chunked body has no length to look at, so it is counted.
        body, more = b"", True
        while more:
            message = await receive()
            if message["type"] != "http.request":
                return
            body += message.get("body", b"")
            more = message.get("more_body", False)
            if len(body) > OPEN_BODY_LIMIT:
                return await refuse(413, "request too large")
        sent = False

        async def replay():
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, replay, send)
