from fastapi.testclient import TestClient

from app import auth, main
from app.services import store


def test_a_wrong_password_is_refused_and_throttled(api):
    guest = TestClient(main.app)
    codes = [guest.post("/api/auth/login", json={"password": "x"}).status_code
             for _ in range(9)]
    assert codes == [401] * 8 + [429]


def test_old_failures_are_forgotten_for_every_address(monkeypatch):
    monkeypatch.setattr(auth, "_failures", {f"10.0.0.{i}": [-1e9] for i in range(50)})
    auth.throttled("10.0.0.1")
    assert auth._failures == {}


def test_a_copied_cookie_stops_working_after_signing_out(api):
    cookie = api.cookies[auth.COOKIE_NAME]
    api.post("/api/auth/logout")
    thief = TestClient(main.app, cookies={auth.COOKIE_NAME: cookie})
    assert thief.get("/api/files/volumes").status_code == 401


def test_changing_the_password_signs_everyone_out(api, monkeypatch):
    assert api.get("/api/files/volumes").status_code == 200
    monkeypatch.setattr(auth, "ADMIN_PASSWORD", "another")
    assert api.get("/api/files/volumes").status_code == 401


def test_the_api_description_needs_a_login(api):
    guest = TestClient(main.app)
    for path in ("/api/docs", "/api/openapi.json"):
        assert guest.get(path).status_code == 401
        assert api.get(path).status_code == 200


def test_every_route_except_these_needs_a_login(api):
    guest = TestClient(main.app)
    open_paths = {"/api/health", "/api/auth/status", "/api/auth/login",
                  "/api/auth/logout"}
    for path, methods in main.app.openapi()["paths"].items():
        if path in open_paths or not path.startswith("/api/"):
            continue
        for method in methods:
            url = path.replace("{", "").replace("}", "")
            assert guest.request(method, url).status_code == 401, (method, path)


def test_the_signing_key_is_private_to_the_app(api):
    assert store.settings_store.path.stat().st_mode & 0o077 == 0
