"""A recycle bin on every drive.

Deleting moves the item into a hidden folder at the top of the *same* drive,
so it is instant and needs no extra space, whatever its size. Each item gets a
folder of its own holding the item and a note of where it came from:

    /mnt/storage/data/.nasdash-trash/<id>/info.json
    /mnt/storage/data/.nasdash-trash/<id>/item

The folder is 0700 and owned by root, so it cannot be opened over SMB even
when the whole drive is shared.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import time
import uuid
from pathlib import Path, PurePosixPath
from typing import Any

from ..config import TRASH_DAYS
from . import fs

log = logging.getLogger(__name__)

TRASH_DIR = fs.TRASH_DIR
_ID_RE = re.compile(r"[0-9a-f]{32}")


def _bin(volume: str) -> Path:
    return fs.resolve(f"/{volume}").real / TRASH_DIR


def discard(virtual: str) -> dict[str, Any]:
    """Move one item to its drive's trash."""
    node = fs.resolve_entry(virtual)
    fs.refuse_volume_root(node, "delete")
    trash = _bin(node.volume)
    if node.real.is_relative_to(trash):
        raise fs.FsError("that is already in the trash", 400)
    trash.mkdir(mode=0o700, exist_ok=True)

    item_id = uuid.uuid4().hex
    slot = trash / item_id
    slot.mkdir(mode=0o700)
    info = {"id": item_id, "name": node.real.name, "path": node.virtual,
            "volume": node.volume, "deleted_at": time.time(),
            "is_dir": node.real.is_dir() and not node.real.is_symlink()}
    try:
        # The note first: an item without one could not be put back.
        (slot / "info.json").write_text(json.dumps(info))
        # rename, never a copy. Something mounted inside the drive is another
        # filesystem and fails here, which beats quietly copying terabytes.
        os.rename(node.real, slot / "item")
    except OSError:
        shutil.rmtree(slot, ignore_errors=True)
        raise
    return info


def _read(slot: Path) -> dict[str, Any] | None:
    try:
        info = json.loads((slot / "info.json").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(info, dict) or not os.path.lexists(slot / "item"):
        return None
    return info


def listing() -> list[dict[str, Any]]:
    items = []
    for volume in fs.volumes():
        try:
            slots = list(_bin(volume["name"]).iterdir())
        except (OSError, fs.FsError):
            continue
        for slot in slots:
            info = _read(slot)
            if info:
                if not info.get("is_dir"):
                    info["size"] = (slot / "item").lstat().st_size
                info["expires_at"] = (info["deleted_at"] + TRASH_DAYS * 86400
                                      if TRASH_DAYS > 0 else None)
                items.append(info)
    return sorted(items, key=lambda i: i["deleted_at"], reverse=True)


def _slot(volume: str, item_id: str) -> Path:
    # The id becomes a path that may be deleted, so only our own shape passes.
    if not _ID_RE.fullmatch(item_id):
        raise fs.FsError("no such item in the trash", 404)
    slot = _bin(volume) / item_id
    if not slot.is_dir():
        raise fs.FsError("no such item in the trash", 404)
    return slot


def restore(volume: str, item_id: str) -> dict[str, Any]:
    """Put an item back, re-creating its folder if that has gone too."""
    slot = _slot(volume, item_id)
    info = _read(slot)
    if not info:
        raise fs.FsError("that item can no longer be restored", 410)
    original = PurePosixPath(info["path"])
    parent = fs.resolve(str(original.parent), must_exist=False)
    if parent.volume != volume:
        raise fs.FsError("that item belongs to another drive", 400)
    parent.real.mkdir(parents=True, exist_ok=True)
    target = fs.unique_destination(parent.real, original.name,
                                   bool(info.get("is_dir")))
    os.rename(slot / "item", target)
    shutil.rmtree(slot, ignore_errors=True)
    return {"path": str(original.parent / target.name), "name": target.name}


def purge(volume: str, item_id: str) -> None:
    shutil.rmtree(_slot(volume, item_id))


def empty() -> int:
    items = listing()
    for item in items:
        purge(item["volume"], item["id"])
    return len(items)


def expire(now: float | None = None) -> int:
    """Remove what has been in the trash longer than TRASH_DAYS."""
    if TRASH_DAYS <= 0:
        return 0
    limit = (now or time.time()) - TRASH_DAYS * 86400
    old = [i for i in listing() if i["deleted_at"] < limit]
    for item in old:
        try:
            purge(item["volume"], item["id"])
        except (OSError, fs.FsError) as exc:
            log.warning("could not clear %s from the trash: %s",
                        item["name"], exc)
    return len(old)
