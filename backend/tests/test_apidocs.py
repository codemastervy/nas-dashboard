"""The API docs page and how secret files are created."""
import os
import re

import pytest
from fastapi.testclient import TestClient

from app import auth, main
from app.services import store


@pytest.fixture()
def docs(monkeypatch):
    monkeypatch.setattr(main, "AUTH_ENABLED", False)
    monkeypatch.setitem(main.app.dependency_overrides, auth.require_auth,
                        lambda: None)
    return TestClient(main.app).get("/api/docs")


def test_docs_page_only_runs_files_that_match_their_hash(docs):
    assert docs.status_code == 200
    loaded = re.findall(r"<(?:script|link)[^>]*https://[^>]*>", docs.text)
    assert len(loaded) == 2
    for tag in loaded:
        assert 'integrity="sha384-' in tag
        assert re.search(r"swagger-ui-dist@\d+\.\d+\.\d+/", tag)


def test_docs_page_has_its_own_strict_policy(docs):
    policy = docs.headers["Content-Security-Policy"]
    assert "default-src 'none'" in policy
    scripts = re.search(r"script-src ([^;]*)", policy)[1]
    assert "unsafe" not in scripts


def test_saved_settings_are_private_from_the_first_byte(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA_DIR", tmp_path)
    monkeypatch.setattr(os, "chmod", lambda *a, **k: None)
    before = os.umask(0)
    try:
        saved = store.JsonStore("x.json", {})
        monkeypatch.setattr(saved, "path", tmp_path / "x.json")
        saved.write({"a": 1})
    finally:
        os.umask(before)
    assert (tmp_path / "x.json").stat().st_mode & 0o777 == 0o600
    assert saved.read() == {"a": 1}
