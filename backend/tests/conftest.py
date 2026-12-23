"""Every test gets its own drives, state folder and Samba include folder."""
import os
import tempfile

# Read when app.config is first imported, so set before anything imports it.
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="nasdash-data-"))
os.environ.setdefault("SMB_SHARES_DIR", tempfile.mkdtemp(prefix="nasdash-smb-"))

import pytest
from fastapi.testclient import TestClient

from app import auth, main
from app.services import fs, samba, sampler, store


@pytest.fixture()
def drives(tmp_path, monkeypatch):
    root = tmp_path / "drives"
    for name in ("data", "media"):
        (root / name).mkdir(parents=True)
    (root / "data" / "docs").mkdir()
    (root / "data" / "docs" / "a.txt").write_text("alpha")
    (root / "data" / "film.mp4").write_bytes(bytes(range(256)) * 4)
    monkeypatch.setattr(fs, "STORAGE_ROOT", root)
    return root


@pytest.fixture()
def state(tmp_path, monkeypatch):
    """Empty registries, and a Samba that accepts everything."""
    folder = tmp_path / "state"
    folder.mkdir()
    monkeypatch.setattr(store, "DATA_DIR", folder)
    for item in (store.shares_store, store.users_store, store.settings_store):
        monkeypatch.setattr(item, "path", folder / item.path.name)
    monkeypatch.setattr(samba, "SMB_SHARES_DIR", folder)
    monkeypatch.setattr(samba, "GENERATED_CONF", folder / "shares.conf")
    monkeypatch.setattr(samba, "_validate", lambda _path: (True, ""))
    monkeypatch.setattr(samba, "reload_samba",
                        lambda: {"ok": True, "detail": "", "method": "test"})
    monkeypatch.setattr(samba, "user_exists", lambda _name: True)
    closed = []
    monkeypatch.setattr(samba, "_close_sessions", closed.append)
    return closed


@pytest.fixture()
def api(drives, state, monkeypatch):
    monkeypatch.setattr(auth, "ADMIN_PASSWORD", "correct horse")
    monkeypatch.setattr(main, "ADMIN_PASSWORD", "correct horse")
    monkeypatch.setattr(auth, "_failures", {})
    monkeypatch.setattr(sampler, "_latest", None)
    # Not a context manager, so start-up jobs do not run.
    client = TestClient(main.app)
    assert client.post("/api/auth/login",
                       json={"password": "correct horse"}).status_code == 200
    return client
