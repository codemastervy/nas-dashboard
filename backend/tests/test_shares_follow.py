"""Shares stay correct when their folders, members or names change."""
import pytest

from app.services import samba, smbusers, store


@pytest.fixture()
def share(api):
    r = api.post("/api/shares", json={
        "path": "/data/docs", "name": "Docs",
        "members": [{"username": "sam", "access": "rw"},
                    {"username": "alex", "access": "ro"}]})
    assert r.status_code == 200, r.text
    return r.json()


def only(api):
    [share] = api.get("/api/shares").json()["shares"]
    return share


def test_renaming_a_shared_folder_takes_the_share_along(api, share, drives):
    r = api.post("/api/files/rename", json={"path": "/data/docs", "new_name": "papers"})
    assert r.json()["shares_changed"] == ["Docs"]
    assert only(api)["path"] == "/data/papers"
    assert f"path = {drives}/data/papers" in samba.GENERATED_CONF.read_text()


def test_moving_a_parent_folder_takes_the_share_along(api, share, drives):
    api.post("/api/files/mkdir", json={"parent": "/media", "name": "old"})
    api.post("/api/files/move", json={"sources": ["/data/docs"],
                                      "destination": "/media/old"})
    assert only(api)["path"] == "/media/old/docs"
    # /media/older must not count as inside /media/old
    assert samba.paths_moved([("/media/ol", "/x")]) == []


def test_deleting_a_shared_folder_ends_the_share(api, share, state):
    r = api.post("/api/files/delete", json={"paths": ["/data/docs"]})
    assert r.json()["shares_changed"] == ["Docs"]
    assert api.get("/api/shares").json()["shares"] == []
    assert state == ["Docs"]


@pytest.mark.parametrize("change,disconnects", [
    ({"members": [{"username": "sam", "access": "rw"}]}, True),
    ({"members": [{"username": "sam", "access": "ro"},
                  {"username": "alex", "access": "ro"}]}, True),
    ({"read_only": True}, True),
    ({"comment": "hello"}, False),
    ({"guest_ok": True}, False),
])
def test_taking_access_away_disconnects_people(api, share, state, change, disconnects):
    assert api.patch(f"/api/shares/{share['id']}", json=change).status_code == 200
    assert state == (["Docs"] if disconnects else [])


def test_a_refused_change_leaves_the_registry_as_it_was(api, share, monkeypatch):
    monkeypatch.setattr(samba, "_validate", lambda _p: (False, "no"))
    r = api.patch(f"/api/shares/{share['id']}", json={"members": []})
    assert r.status_code == 500
    assert len(only(api)["members"]) == 2


def test_unsharing_while_samba_is_down_still_removes_the_share(api, share, monkeypatch):
    monkeypatch.setattr(samba, "reload_samba", lambda: {
        "ok": False, "detail": "no smbd", "method": "smbcontrol"})
    assert api.delete(f"/api/shares/{share['id']}").status_code == 200
    assert "[Docs]" not in samba.GENERATED_CONF.read_text()


def test_a_backslash_cannot_swallow_the_next_line():
    text = samba._render_share({
        "name": "x", "real_path": "/mnt/x", "comment": "oops \\", "members": []})
    assert "comment = oops\n" in text


@pytest.mark.parametrize("name", ["a%U", "a\x01b", "-x", "a/b", "global", "[x]"])
def test_share_names_samba_would_misread_are_refused(api, name):
    r = api.post("/api/shares", json={"path": "/data/docs", "name": name})
    assert r.status_code in (400, 422)


# ---------------------------------------------------------------- users

class FakeUnix:
    """Stands in for id, useradd, smbpasswd and friends."""

    def __init__(self, accounts):
        self.accounts, self.calls = dict(accounts), []

    def run(self, argv, **_kw):
        from app.services.shellout import Result
        self.calls.append(argv)
        ok, out = True, ""
        if argv[0] == "id":
            ok = argv[2] in self.accounts
            out = str(self.accounts.get(argv[2], ""))
        elif argv[:2] == ["getent", "passwd"]:
            ok = int(argv[2]) in self.accounts.values()
        elif argv[0] == "useradd":
            self.accounts[argv[-1]] = int(argv[argv.index("--uid") + 1])
        elif argv[0] == "userdel":
            self.accounts.pop(argv[-1], None)
        return Result(ok, 0 if ok else 1, out, "")


@pytest.fixture()
def unix(state, monkeypatch):
    fake = FakeUnix({"root": 0, "www-data": 33, "nobody": 65534})
    monkeypatch.setattr(smbusers, "run", fake.run)
    monkeypatch.setattr(smbusers, "have", lambda _t: True)
    monkeypatch.setattr(smbusers, "user_exists", lambda n: n in {
        u["username"] for u in store.users_store.read()["users"]})
    return fake


@pytest.mark.parametrize("name", ["root", "www-data", "nobody"])
def test_system_accounts_cannot_become_smb_users(unix, name):
    with pytest.raises(smbusers.UserError, match="system account"):
        smbusers.create_user(name, "pw")
    assert not any(c[0] == "smbpasswd" for c in unix.calls)


def test_a_deleted_users_number_is_never_given_to_someone_else(unix):
    first = smbusers.create_user("sam", "pw")["uid"]
    smbusers.delete_user("sam")
    assert "sam" not in unix.accounts
    assert smbusers.create_user("alex", "pw")["uid"] == first + 1
