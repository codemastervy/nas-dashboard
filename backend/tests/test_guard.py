"""What is refused before a request body is read."""
import asyncio

import pytest
from fastapi.testclient import TestClient

from app import guard, main


def call(path, headers=(), chunks=(), method="POST"):
    """Speak ASGI directly. Returns (status, how many chunks were read)."""
    queue, read, status = list(chunks), [], []

    async def receive():
        read.append(1)
        body = queue.pop(0) if queue else b""
        return {"type": "http.request", "body": body, "more_body": bool(queue)}

    async def send(message):
        if message["type"] == "http.response.start":
            status.append(message["status"])

    async def inner(_scope, receive, send):
        await receive()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    scope = {"type": "http", "method": method, "path": path, "headers": [
        (k.encode(), v.encode()) for k, v in headers]}
    asyncio.run(guard.Guard(inner)(scope, receive, send))
    return status[0], len(read)


def test_an_upload_without_a_login_is_refused_unread(api):
    assert call("/api/files/upload", chunks=[b"x"] * 50) == (401, 0)


@pytest.mark.parametrize("headers", [(), [("content-length", "999999999")]])
def test_a_huge_login_is_refused_early(api, headers):
    status, read = call("/api/auth/login", headers, [b"x" * 40_000] * 50)
    assert status == 413 and read <= 2


def test_a_normal_login_body_still_arrives(api):
    assert call("/api/auth/login", chunks=[b"{", b"}"]) == (200, 2)


@pytest.mark.parametrize("headers,status", [
    ({}, 200),
    ({"Origin": "http://testserver"}, 200),
    ({"Origin": "http://testserver:9000"}, 403),
    ({"Origin": "null"}, 403),
    ({"Origin": "https://nas.example", "X-Forwarded-Host": "nas.example"}, 200),
    # A proxy may have rewritten Host; the browser's own word counts first.
    ({"Origin": "http://localhost:5173", "Sec-Fetch-Site": "same-origin"}, 200),
    ({"Origin": "http://testserver", "Sec-Fetch-Site": "same-site"}, 403),
])
def test_another_app_on_this_machine_cannot_use_the_session(api, headers, status):
    assert api.post("/api/files/trash/empty", headers=headers).status_code == status


def test_zip_works_from_a_form_that_hides_its_origin(api):
    r = api.post("/api/files/zip", data={"path": "/data/docs"},
                 headers={"Origin": "null"})
    assert r.status_code == 200


def test_refusals_carry_the_security_headers(api):
    r = TestClient(main.app).get("/api/files/volumes")
    assert r.status_code == 401 and "content-security-policy" in r.headers
