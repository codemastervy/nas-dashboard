"""Filesystem browsing and file operations.

Path model
----------
The API speaks in *virtual* paths, always of the form `/<volume>/<rest>`, where
`<volume>` is the name of an immediate child of STORAGE_ROOT. The browser never
sees or sends a host path. Every virtual path is resolved to a real path and
then checked for containment before anything touches the disk -- this is the
single chokepoint that stops `../../etc/shadow` and symlink escapes, so all
filesystem access in this app goes through `resolve()`.
"""
from __future__ import annotations

import errno
import io
import logging
import os
import shutil
import stat
import time
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Iterator, Optional

from ..config import STORAGE_ROOT

log = logging.getLogger(__name__)


TRASH_DIR = ".nasdash-trash"


class FsError(Exception):
    """A filesystem problem that should become a clean HTTP error."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass(frozen=True)
class Resolved:
    virtual: str
    real: Path
    volume: str


def volumes() -> list[dict[str, Any]]:
    """Top-level drives. Each is a separate mount, never a flattened tree."""
    out = []
    try:
        children = sorted(p for p in STORAGE_ROOT.iterdir())
    except OSError as exc:
        raise FsError(f"storage root {STORAGE_ROOT} is not readable: {exc}", 500)

    for child in children:
        if not child.is_dir():
            continue
        entry: dict[str, Any] = {"name": child.name, "path": f"/{child.name}"}
        try:
            usage = shutil.disk_usage(child)
            entry.update(total=usage.total, used=usage.used, free=usage.free)
        except OSError:
            entry.update(total=None, used=None, free=None)
        entry["writable"] = os.access(child, os.W_OK)
        out.append(entry)
    return out


def _showable(name: str) -> bool:
    """Can this name be sent to a browser?

    A disk that has been through Windows or an old Linux can hold names that
    are not UTF-8. One of them used to make its whole folder fail to open.
    """
    try:
        name.encode()
    except UnicodeEncodeError:
        return False
    return True


def refuse_volume_root(node: Resolved, verb: str) -> None:
    if node.real == (STORAGE_ROOT / node.volume).resolve():
        raise FsError(f"refusing to {verb} a volume root", 403)


def _normalise(virtual: str) -> PurePosixPath:
    if not virtual or not virtual.startswith("/"):
        virtual = "/" + (virtual or "")
    # PurePosixPath collapses '.' and duplicate slashes but deliberately keeps
    # '..' -- we reject those outright rather than trying to normalise them,
    # because normalising before resolution is exactly where traversal bugs live.
    parts = [p for p in PurePosixPath(virtual).parts if p != "/"]
    if any(p == ".." for p in parts):
        raise FsError("path may not contain '..'", 400)
    if any("\x00" in p for p in parts):
        raise FsError("path contains a null byte", 400)
    return PurePosixPath("/", *parts)


def resolve_entry(virtual: str) -> Resolved:
    """Like `resolve`, but does not follow a symlink in the final component.

    For operations that act on the directory entry itself. Deleting a symlink
    must remove the link, not empty out whatever it points at.
    """
    norm = _normalise(virtual)
    if len([p for p in norm.parts if p != "/"]) < 2:
        return resolve(virtual)
    parent = resolve(str(norm.parent))
    real = parent.real / norm.name
    if not os.path.lexists(real):
        raise FsError("no such file or directory", 404)
    return Resolved(virtual=str(norm), real=real, volume=parent.volume)


def resolve(virtual: str, must_exist: bool = True) -> Resolved:
    """Turn a virtual path into a real one, refusing anything outside a volume."""
    norm = _normalise(virtual)
    parts = [p for p in norm.parts if p != "/"]
    if not parts:
        raise FsError("a volume must be given", 400)

    volume = parts[0]
    volume_root = STORAGE_ROOT / volume
    # Resolve the volume root itself so a symlinked mount is handled correctly.
    try:
        real_root = volume_root.resolve(strict=True)
    except (OSError, RuntimeError):
        raise FsError(f"no such volume: {volume}", 404)
    if not real_root.is_dir():
        raise FsError(f"no such volume: {volume}", 404)

    candidate = volume_root.joinpath(*parts[1:])
    try:
        # strict=False so we can resolve destinations that don't exist yet
        # (an upload target, a new folder). Containment is checked either way.
        real = candidate.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise FsError(f"cannot resolve path: {exc}", 400)

    # The containment check. `is_relative_to` compares the *resolved* paths, so
    # a symlink inside the volume pointing at /etc is caught here.
    if real != real_root and not real.is_relative_to(real_root):
        raise FsError("path escapes its volume", 403)

    if must_exist and not real.exists():
        raise FsError("no such file or directory", 404)

    return Resolved(virtual=str(norm), real=real, volume=volume)


def _kind(entry_stat: os.stat_result) -> str:
    mode = entry_stat.st_mode
    if stat.S_ISDIR(mode):
        return "directory"
    if stat.S_ISLNK(mode):
        return "symlink"
    if stat.S_ISREG(mode):
        return "file"
    return "special"


def _stays_in_volume(path: Path, virtual: str) -> bool:
    """Does this link end inside the volume it is listed in?"""
    try:
        root = (STORAGE_ROOT / PurePosixPath(virtual).parts[1]).resolve()
        return path.resolve().is_relative_to(root)
    except (OSError, RuntimeError, IndexError):
        return False


def describe(path: Path, virtual_parent: str, name: Optional[str] = None
             ) -> Optional[dict[str, Any]]:
    name = name or path.name
    virtual = str(PurePosixPath(virtual_parent) / name)
    try:
        # lstat first: we want to know a symlink is a symlink, and we must not
        # follow a dangling one.
        link_stat = path.lstat()
        is_link = stat.S_ISLNK(link_stat.st_mode)
        target_stat = path.stat() if is_link else link_stat
    except OSError:
        return None
    if is_link and not _stays_in_volume(path, virtual):
        # It can't be opened (see resolve), so don't tell its size, date or
        # permissions either: describe the link itself.
        target_stat = link_stat

    kind = _kind(target_stat)
    return {
        "name": name,
        "path": virtual,
        "type": kind,
        "is_dir": kind == "directory",
        "is_symlink": is_link,
        "size": target_stat.st_size if kind != "directory" else None,
        "modified": target_stat.st_mtime,
        "mode": stat.filemode(target_stat.st_mode),
        "hidden": name.startswith("."),
    }


def listdir(virtual: str, show_hidden: bool = False) -> dict[str, Any]:
    node = resolve(virtual)
    if not node.real.is_dir():
        raise FsError("not a directory", 400)

    entries = []
    unreadable = 0
    try:
        with os.scandir(node.real) as it:
            for entry in it:
                if entry.name == TRASH_DIR:
                    continue
                if not show_hidden and entry.name.startswith("."):
                    continue
                if not _showable(entry.name):
                    unreadable += 1
                    continue
                described = describe(Path(entry.path), node.virtual, entry.name)
                if described:
                    entries.append(described)
    except PermissionError:
        raise FsError("permission denied", 403)
    except OSError as exc:
        raise FsError(f"cannot list directory: {exc}", 500)

    return {
        "path": node.virtual,
        "volume": node.volume,
        "writable": os.access(node.real, os.W_OK),
        "entries": entries,
        "unreadable_names": unreadable,
    }


def search(virtual: str, query: str, limit: int = 500,
           show_hidden: bool = False) -> dict[str, Any]:
    """Recursive substring search from a starting directory.

    Bounded by `limit` and by not following symlinks, so a loop or a huge tree
    cannot make this run forever.
    """
    node = resolve(virtual)
    if not node.real.is_dir():
        raise FsError("not a directory", 400)
    needle = query.strip().lower()
    if not needle:
        return {"path": node.virtual, "query": query, "entries": [],
                "truncated": False}

    results: list[dict[str, Any]] = []
    truncated = False
    deadline = time.monotonic() + 15.0

    for root, dirnames, filenames in os.walk(node.real, followlinks=False):
        if time.monotonic() > deadline:
            truncated = True
            break
        dirnames[:] = [d for d in dirnames if d != TRASH_DIR and _showable(d)]
        filenames = [f for f in filenames if _showable(f)]
        if not show_hidden:
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            filenames = [f for f in filenames if not f.startswith(".")]

        rel_root = Path(root).relative_to(node.real)
        virtual_root = str(PurePosixPath(node.virtual) / rel_root) \
            if str(rel_root) != "." else node.virtual

        for name in dirnames + filenames:
            if needle not in name.lower():
                continue
            described = describe(Path(root) / name, virtual_root, name)
            if described:
                results.append(described)
            if len(results) >= limit:
                truncated = True
                break
        if truncated:
            break

    return {"path": node.virtual, "query": query, "entries": results,
            "truncated": truncated}


def mkdir(parent: str, name: str) -> dict[str, Any]:
    _reject_bad_name(name)
    node = resolve(parent)
    target = resolve(str(PurePosixPath(node.virtual) / name), must_exist=False)
    try:
        target.real.mkdir(parents=False, exist_ok=False)
    except FileExistsError:
        raise FsError("a file or folder with that name already exists", 409)
    except PermissionError:
        raise FsError("permission denied", 403)
    except OSError as exc:
        raise FsError(f"cannot create folder: {exc}", 500)
    adopt(target.real)
    return describe(target.real, node.virtual, name) or {}


def rename(virtual: str, new_name: str) -> dict[str, Any]:
    _reject_bad_name(new_name)
    # The entry itself: renaming a link must not rename what it points at.
    node = resolve_entry(virtual)
    refuse_volume_root(node, "rename")
    parent_virtual = str(PurePosixPath(node.virtual).parent)
    target = node.real.with_name(new_name)
    if os.path.lexists(target) and not _same_entry(node.real, target):
        raise FsError("a file or folder with that name already exists", 409)
    try:
        node.real.rename(target)
    except PermissionError:
        raise FsError("permission denied", 403)
    except OSError as exc:
        raise FsError(f"cannot rename: {exc}", 500)
    return describe(target, parent_virtual, new_name) or {}


def _same_entry(a: Path, b: Path) -> bool:
    """On a disk that ignores case, `Photo.JPG` and `photo.jpg` are one file."""
    return a.name.lower() == b.name.lower() and os.path.samestat(a.lstat(), b.lstat())


def adopt(path: Path) -> None:
    """Give something new the group access of the folder it was put in.

    This app runs as root, so what it creates belongs to root. Inside a shared
    folder that would leave family members able to see a file uploaded from
    the dashboard but not to change it. Sharing marks its folders setgid and
    group-writable; only below such a folder does this do anything.
    """
    try:
        parent = path.parent.stat()
        if not (parent.st_mode & stat.S_ISGID and parent.st_mode & stat.S_IWGRP):
            return
        items = [path]
        if path.is_dir() and not path.is_symlink():
            for root, dirs, files in os.walk(path):
                items += [Path(root) / name for name in dirs + files]
        for item in items:
            info = item.lstat()
            if stat.S_ISLNK(info.st_mode):
                continue
            os.chown(item, -1, parent.st_gid)
            extra = 0o2070 if stat.S_ISDIR(info.st_mode) else 0o060
            os.chmod(item, stat.S_IMODE(info.st_mode) | extra)
    except OSError as exc:
        # exFAT and friends have no owners to set. The file is still fine.
        log.info("could not adjust ownership of %s: %s", path, exc)


def _reject_bad_name(name: str) -> None:
    if not name or name in {".", ".."}:
        raise FsError("invalid name", 400)
    if "/" in name or "\x00" in name:
        raise FsError("a name may not contain '/'", 400)
    # A newline in a folder name would later end up inside smb.conf if the
    # folder were shared; there is no legitimate use for control characters.
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise FsError("a name may not contain control characters", 400)
    if len(name.encode()) > 255:
        raise FsError("name is too long", 400)


def unique_destination(directory: Path, name: str, is_dir: bool = False) -> Path:
    """`report.pdf` -> `report 2.pdf` rather than overwriting.

    lexists, not exists: a link whose target is gone is still in the way.
    """
    candidate = directory / name
    # A leading dot is not an extension, and neither is the dot in a folder
    # called `v1.2`. Both halves of `.tar.gz` stay together.
    lead = len(name) - len(name.lstrip("."))
    stem, dot, suffix = name[lead:].partition(".")
    counter = 2
    while os.path.lexists(candidate):
        candidate = directory / (
            f"{name} {counter}" if is_dir or not dot
            else f"{name[:lead]}{stem} {counter}.{suffix}")
        counter += 1
    return candidate


def transfer(sources: list[str], destination: str, move: bool,
             overwrite: bool = False) -> dict[str, Any]:
    """Copy or move a batch. Partial success is reported, not hidden."""
    dest = resolve(destination)
    if not dest.real.is_dir():
        raise FsError("destination is not a directory", 400)

    done, failed = [], []
    for src_virtual in sources:
        try:
            src = resolve_entry(src_virtual)
            verb = "move" if move else "copy"
            # Moving a drive would copy it and then empty the original.
            refuse_volume_root(src, verb)
            is_dir = src.real.is_dir() and not src.real.is_symlink()
            # Copying or moving a directory into itself or its own child would
            # either never end or eat the tree; refuse it up front.
            if is_dir and dest.real.is_relative_to(src.real):
                raise FsError(f"cannot {verb} a folder into itself", 400)

            target = dest.real / src.real.name
            if move and target == src.real:
                # Already where it should be.
                done.append({"source": src_virtual, "name": target.name})
                continue
            if overwrite and os.path.lexists(target):
                # The thing being replaced may be the source, or hold it.
                # Removing it first would destroy both.
                if src.real.is_relative_to(target):
                    raise FsError("cannot replace an item with itself", 400)
                _remove(target)
            elif not overwrite:
                target = unique_destination(dest.real, src.real.name, is_dir)

            if move:
                shutil.move(str(src.real), str(target))
            elif is_dir:
                shutil.copytree(src.real, target, symlinks=True)
            elif src.real.is_symlink() or src.real.is_file():
                shutil.copy2(src.real, target, follow_symlinks=False)
            else:
                raise FsError("only files and folders can be copied", 400)
            adopt(target)
            done.append({"source": src_virtual, "name": target.name})
        except FsError as exc:
            failed.append({"source": src_virtual, "error": exc.message})
        except shutil.Error as exc:
            # copytree collects one entry per file that failed.
            problems = exc.args[0] if exc.args else []
            failed.append({"source": src_virtual, "error":
                           f"{len(problems)} item(s) inside could not be copied"
                           if isinstance(problems, list) else str(exc)})
        except OSError as exc:
            failed.append({"source": src_virtual,
                           "error": os.strerror(exc.errno) if exc.errno
                           else str(exc)})

    return {"moved" if move else "copied": done, "failed": failed}


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


def delete(paths: list[str], discard=None) -> dict[str, Any]:
    """Delete for good, or hand each item to `discard` (the trash)."""
    deleted, failed = [], []
    for virtual in paths:
        try:
            node = resolve_entry(virtual)
            refuse_volume_root(node, "delete")
            if discard:
                discard(virtual)
            else:
                _remove(node.real)
            deleted.append(virtual)
        except FsError as exc:
            failed.append({"path": virtual, "error": exc.message})
        except OSError as exc:
            failed.append({"path": virtual,
                           "error": os.strerror(exc.errno) if exc.errno
                           else str(exc)})
    return {"deleted": deleted, "failed": failed}


def make_folders(parent: str, relative: str) -> str:
    """Create `a/b/c` under `parent` where missing; used by folder upload."""
    current = resolve(parent)
    for segment in relative.split("/"):
        if not segment:
            continue
        _reject_bad_name(segment)
        target = resolve(f"{current.virtual}/{segment}", must_exist=False)
        if not target.real.is_dir():
            try:
                target.real.mkdir(exist_ok=True)
            except FileExistsError:
                raise FsError(f"'{segment}' is a file, not a folder", 409)
            except OSError as exc:
                raise FsError(f"cannot create folder: {exc}", 500)
            adopt(target.real)
        current = target
    return current.virtual


def save_upload(parent: str, filename: str, stream, overwrite: bool = False,
                relative: str = "") -> dict[str, Any]:
    """Stream an upload to disk without buffering it all in memory."""
    _reject_bad_name(filename)
    node = resolve(make_folders(parent, relative))
    if not node.real.is_dir():
        raise FsError("upload target is not a directory", 400)

    target = (node.real / filename) if overwrite \
        else unique_destination(node.real, filename)
    # Write to a temp name and rename into place, so an interrupted upload
    # never leaves a half-file that looks complete. The random part keeps two
    # uploads of the same name from writing into one file.
    tmp = node.real / f".upload-{uuid.uuid4().hex}.part"
    written = 0
    try:
        with open(tmp, "wb") as fh:
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                fh.write(chunk)
                written += len(chunk)
        if not overwrite:
            # Somebody may have taken the name while this was uploading.
            target = unique_destination(node.real, filename)
        elif target.is_dir():
            raise IsADirectoryError(errno.EISDIR, "a folder has that name")
        tmp.replace(target)
        adopt(target)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        if exc.errno == errno.ENOSPC:
            raise FsError("the drive is full", 507)
        raise FsError(f"upload failed: {exc}", 500)

    return {"name": target.name,
            "path": str(PurePosixPath(node.virtual) / target.name),
            "size": written}


def normalise(virtual: str) -> str:
    return str(_normalise(virtual))


def read_span(path: Path, start: int, length: int) -> Iterator[bytes]:
    """`length` bytes from `start`. Opened here, so a refusal is an error
    page and not a download that stops at once."""
    source = open(path, "rb")

    def chunks() -> Iterator[bytes]:
        left = length
        with source:
            source.seek(start)
            while left > 0 and (chunk := source.read(min(left, 1024 * 512))):
                left -= len(chunk)
                yield chunk

    return chunks()


def regular_file(virtual: str) -> Resolved:
    """A file that can be sent to a browser.

    Opening a named pipe would hang the request for ever, so it has to be a
    real file and not merely "not a folder".
    """
    node = resolve(virtual)
    if node.real.is_dir():
        raise FsError("cannot download a folder directly; use "
                      "/api/files/zip", 400)
    if not node.real.is_file():
        raise FsError("that is not a regular file", 400)
    return node


def properties(virtual: str) -> dict[str, Any]:
    """Size and contents of an item. Adding up a folder is time-limited."""
    node = resolve(virtual)
    info = node.real.stat()
    is_dir = node.real.is_dir()
    files = folders = 0
    size = 0 if is_dir else info.st_size
    partial = False
    deadline = time.monotonic() + 20.0

    def denied(_exc: OSError) -> None:
        nonlocal partial
        partial = True

    if is_dir:
        for root, dirnames, filenames in os.walk(node.real, onerror=denied):
            if time.monotonic() > deadline:
                partial = True
                break
            if TRASH_DIR in dirnames:
                dirnames.remove(TRASH_DIR)
            folders += len(dirnames)
            for name in filenames:
                files += 1
                try:
                    size += os.lstat(os.path.join(root, name)).st_size
                except OSError:
                    partial = True
    return {"path": node.virtual, "name": node.real.name, "is_dir": is_dir,
            "size": size, "files": files, "folders": folders,
            "partial": partial, "modified": info.st_mtime,
            "mode": stat.filemode(info.st_mode)}


class _Sink(io.RawIOBase):
    """A write-only, unseekable buffer that zipfile streams into."""

    def __init__(self) -> None:
        self._parts: list[bytes] = []

    def writable(self) -> bool:
        return True

    def write(self, data) -> int:  # type: ignore[override]
        self._parts.append(bytes(data))
        return len(data)

    def drain(self) -> bytes:
        data = b"".join(self._parts)
        self._parts.clear()
        return data


def zip_stream(paths: list[str]) -> Iterator[bytes]:
    """Zip files and folders on the fly; nothing is stored on the way.

    Stored, not compressed: most big things on a NAS do not compress, and
    trying would only slow the download down. Links and special files are left
    out, as is anything that cannot be read.
    """
    roots = [resolve(p) for p in paths]
    sink = _Sink()
    used: set[str] = set()

    def add(archive: zipfile.ZipFile, real: Path, arcname: str
            ) -> Iterator[bytes]:
        try:
            source = open(real, "rb")
        except OSError as exc:
            log.warning("left out of the zip: %s (%s)", real, exc)
            return
        with source:
            when = time.localtime(os.fstat(source.fileno()).st_mtime)[:6]
            # The zip format cannot express anything before 1980.
            item = zipfile.ZipInfo(arcname, max(when, (1980, 1, 1, 0, 0, 0)))
            with archive.open(item, "w", force_zip64=True) as out:
                while chunk := source.read(1024 * 512):
                    out.write(chunk)
                    yield sink.drain()

    with zipfile.ZipFile(sink, "w", zipfile.ZIP_STORED) as archive:
        for node in roots:
            base, counter = node.real.name, 2
            name = base
            while name.lower() in used:
                name, counter = f"{base} {counter}", counter + 1
            used.add(name.lower())
            if not node.real.is_dir():
                yield from add(archive, node.real, name)
                continue
            for root, dirnames, filenames in os.walk(node.real):
                dirnames[:] = sorted(d for d in dirnames
                                     if d != TRASH_DIR and _showable(d))
                rel = os.path.relpath(root, node.real)
                folder = name if rel == "." else f"{name}/{rel}"
                archive.writestr(zipfile.ZipInfo(folder + "/"), b"")
                for filename in sorted(filter(_showable, filenames)):
                    real = Path(root) / filename
                    if real.is_file() and not real.is_symlink():
                        yield from add(archive, real, f"{folder}/{filename}")
                yield sink.drain()
    yield sink.drain()
