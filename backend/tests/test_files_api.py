import io
import os
import shutil
import stat
import zipfile

import pytest

from app.routes.files import parse_range
from app.services import fs, trash


def test_a_range_lets_a_video_seek(api):
    url = "/api/files/download?path=/data/film.mp4"
    whole = api.get(url)
    assert whole.status_code == 200 and len(whole.content) == 1024
    part = api.get(url, headers={"Range": "bytes=10-13"})
    assert part.status_code == 206
    assert part.content == bytes([10, 11, 12, 13])
    assert part.headers["content-range"] == "bytes 10-13/1024"
    assert api.get(url, headers={"Range": "bytes=5000-"}).status_code == 416
    # The file changed since the first part was fetched: send all of it.
    stale = api.get(url, headers={"Range": "bytes=0-1", "If-Range": '"old"'})
    assert stale.status_code == 200


@pytest.mark.parametrize("header,expected", [
    (None, None), ("bytes=0-", (0, 99)), ("bytes=-10", (90, 99)),
    ("bytes=5-500", (5, 99)), ("bytes=9-5", None), ("bytes=0-1,5-6", None),
])
def test_parse_range(header, expected):
    assert parse_range(header, 100) == expected


def test_a_pipe_is_refused_instead_of_hanging(api, drives):
    os.mkfifo(drives / "data" / "pipe")
    r = api.get("/api/files/download", params={"path": "/data/pipe"})
    assert r.status_code == 400


def test_zip_holds_folders_and_skips_links_that_lead_outside(api, drives):
    os.symlink("/etc/passwd", drives / "data" / "docs" / "leak")
    (drives / "data" / "docs" / "empty").mkdir()
    r = api.post("/api/files/zip", data={"path": ["/data/docs", "/data/film.mp4"]})
    archive = zipfile.ZipFile(io.BytesIO(r.content))
    assert archive.testzip() is None
    assert sorted(archive.namelist()) == [
        "docs/", "docs/a.txt", "docs/empty/", "film.mp4"]
    assert archive.read("docs/a.txt") == b"alpha"


def test_upload_into_a_folder_that_is_not_there_yet(api, drives):
    r = api.post("/api/files/upload", files={"file": ("x.txt", b"hi")},
                 data={"path": "/data", "relative": "new/deep"})
    assert r.json()["path"] == "/data/new/deep/x.txt"
    assert (drives / "data/new/deep/x.txt").read_text() == "hi"
    bad = api.post("/api/files/upload", files={"file": ("x.txt", b"hi")},
                   data={"path": "/data", "relative": "../../etc"})
    assert bad.status_code == 400


def test_uploads_never_overwrite_and_leave_nothing_behind(api, drives):
    for _ in range(2):
        api.post("/api/files/upload", files={"file": ("a.txt", b"new")},
                 data={"path": "/data/docs"})
    assert sorted(os.listdir(drives / "data/docs")) == ["a 2.txt", "a 3.txt", "a.txt"]
    assert (drives / "data/docs/a.txt").read_text() == "alpha"


@pytest.mark.parametrize("name,is_dir,expected", [
    ("a.txt", False, "a 2.txt"), ("a.tar.gz", False, "a 2.tar.gz"),
    (".env", False, ".env 2"), ("v1.2", True, "v1.2 2"),
])
def test_names_for_a_second_copy(tmp_path, name, is_dir, expected):
    (tmp_path / name).touch()
    assert fs.unique_destination(tmp_path, name, is_dir).name == expected


def test_copying_a_folder_into_itself_is_refused(drives):
    result = fs.transfer(["/data/docs"], "/data/docs", move=False)
    assert "into itself" in result["failed"][0]["error"]


def test_moving_to_where_it_already_is_changes_nothing(drives):
    assert fs.transfer(["/data/docs"], "/data", move=True)["failed"] == []
    assert sorted(os.listdir(drives / "data")) == ["docs", "film.mp4"]


def test_overwriting_an_item_with_itself_does_not_destroy_it(drives):
    result = fs.transfer(["/data/docs"], "/data", move=False, overwrite=True)
    assert result["failed"]
    assert (drives / "data/docs/a.txt").read_text() == "alpha"


def test_a_whole_drive_cannot_be_moved_or_renamed(drives):
    assert fs.transfer(["/data"], "/media", move=True)["failed"]
    with pytest.raises(fs.FsError):
        fs.rename("/data", "other")
    assert (drives / "data/docs/a.txt").exists()


def test_renaming_a_link_leaves_its_target_alone(drives):
    os.symlink(drives / "data" / "docs", drives / "data" / "link")
    fs.rename("/data/link", "shortcut")
    assert (drives / "data/shortcut").is_symlink()
    assert (drives / "data/docs").is_dir()


def test_changing_only_the_case_of_a_name(drives):
    fs.rename("/data/docs", "Docs")
    assert (drives / "data/Docs/a.txt").exists()


def test_a_name_that_is_not_utf8_does_not_break_its_folder(api, drives):
    try:
        os.mkdir(os.fsencode(drives / "data") + b"/caf\xe9")
    except OSError:
        pytest.skip("this filesystem only takes UTF-8 names")
    body = api.get("/api/files/list?path=/data").json()
    assert {e["name"] for e in body["entries"]} == {"docs", "film.mp4"}
    assert body["unreadable_names"] == 1
    assert api.get("/api/files/search?path=/data&q=a").status_code == 200


def test_new_files_in_a_shared_folder_belong_to_the_group(drives):
    """Uploaded as root, but family members must be able to change them."""
    shared = drives / "data" / "docs"
    shared.chmod(0o2770)
    fs.save_upload("/data/docs", "up.txt", io.BytesIO(b"x"), relative="sub")
    assert (shared / "sub/up.txt").stat().st_mode & stat.S_IWGRP
    assert (shared / "sub").stat().st_mode & stat.S_ISGID
    # Outside a shared folder nothing is touched.
    os.umask(0o022)
    fs.save_upload("/data", "own.txt", io.BytesIO(b"x"))
    assert not (drives / "data/own.txt").stat().st_mode & stat.S_IWGRP


def test_properties_add_up_a_folder(api):
    body = api.get("/api/files/properties?path=/data").json()
    assert (body["size"], body["files"], body["folders"]) == (1029, 2, 1)


# ---------------------------------------------------------------- trash

def test_deleting_can_be_undone(api, drives):
    assert api.post("/api/files/delete", json={"paths": ["/data/docs"]}
                    ).json()["deleted"] == ["/data/docs"]
    assert not (drives / "data/docs").exists()
    [item] = api.get("/api/files/trash").json()["items"]
    assert item["path"] == "/data/docs"
    r = api.post("/api/files/trash/restore",
                 json={"volume": item["volume"], "id": item["id"]})
    assert r.json()["path"] == "/data/docs"
    assert (drives / "data/docs/a.txt").read_text() == "alpha"
    assert api.get("/api/files/trash").json()["items"] == []


def test_restoring_never_overwrites_and_recreates_the_folder(drives):
    item = trash.discard("/data/docs/a.txt")
    shutil.rmtree(drives / "data" / "docs")
    assert trash.restore("data", item["id"])["path"] == "/data/docs/a.txt"
    item = trash.discard("/data/docs/a.txt")
    (drives / "data/docs/a.txt").write_text("newer")
    assert trash.restore("data", item["id"])["name"] == "a 2.txt"
    assert (drives / "data/docs/a.txt").read_text() == "newer"


def test_the_trash_is_hidden_everywhere(api, drives):
    api.post("/api/files/delete", json={"paths": ["/data/docs/a.txt"]})
    listed = api.get("/api/files/list?path=/data&show_hidden=true").json()
    assert ".nasdash-trash" not in {e["name"] for e in listed["entries"]}
    found = api.get("/api/files/search?path=/data&q=item&show_hidden=true").json()
    assert found["entries"] == []
    assert (drives / "data/.nasdash-trash").stat().st_mode & 0o777 == 0o700


def test_deleting_for_good_skips_the_trash(api, drives):
    api.post("/api/files/delete", json={"paths": ["/data/docs"], "permanent": True})
    assert not (drives / "data/docs").exists()
    assert trash.listing() == []


def test_trash_ids_cannot_point_somewhere_else(api, drives):
    for bad in ("..", "../../docs", "x" * 32):
        assert api.post("/api/files/trash/purge",
                        json={"volume": "data", "id": bad}).status_code == 422
        with pytest.raises(fs.FsError):
            trash.purge("data", bad)
    assert (drives / "data/docs").exists()


def test_old_trash_is_cleared_and_new_is_kept(drives, monkeypatch):
    monkeypatch.setattr(trash, "TRASH_DAYS", 30)
    item = trash.discard("/data/docs")
    assert trash.expire() == 0
    assert trash.expire(now=item["deleted_at"] + 31 * 86400) == 1
    assert trash.listing() == []
    trash.discard("/data/film.mp4")
    monkeypatch.setattr(trash, "TRASH_DAYS", 0)
    assert trash.expire(now=1e12) == 0
