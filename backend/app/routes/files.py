"""File browser endpoints."""
from __future__ import annotations

import asyncio
import logging
import mimetypes
import re
import urllib.parse
from pathlib import Path
from typing import Optional

from fastapi import (APIRouter, Depends, File, Form, HTTPException, Query,
                     Request, UploadFile)
from fastapi.responses import Response, StreamingResponse

from ..auth import require_auth
from ..config import TRASH_DAYS
from ..models import (DeleteRequest, MkdirRequest, RenameRequest,
                      TransferRequest, TrashItem)
from ..services import fs, samba, trash

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/files", tags=["files"],
                   dependencies=[Depends(require_auth)])


# Types a browser can display without running anything. Everything else is
# forced to download: HTML or SVG served inline from this origin would run
# script with the admin session, and anyone who can write to a share can put
# such a file there.
_INLINE_PREFIXES = ("image/", "video/", "audio/")
_INLINE_EXACT = {"application/pdf", "text/plain"}
_NEVER_INLINE = {"image/svg+xml"}


def _inline_safe(media_type: str) -> bool:
    if media_type in _NEVER_INLINE:
        return False
    return media_type in _INLINE_EXACT or media_type.startswith(_INLINE_PREFIXES)


def _wrap(exc: fs.FsError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=exc.message)


@router.get("/volumes")
async def get_volumes() -> dict:
    """Top-level drives, each its own entry -- never a flattened tree."""
    try:
        volumes = await asyncio.to_thread(fs.volumes)
    except fs.FsError as exc:
        raise _wrap(exc)

    # Mark which volumes contain shares, so the UI can badge them.
    shared_paths = {s["path"] for s in samba.list_shares()}
    for volume in volumes:
        volume["has_shares"] = any(p == volume["path"] or
                                   p.startswith(volume["path"] + "/")
                                   for p in shared_paths)
    return {"volumes": volumes}


@router.get("/list")
async def list_directory(path: str = Query(...),
                         show_hidden: bool = Query(False)) -> dict:
    try:
        result = await asyncio.to_thread(fs.listdir, path, show_hidden)
    except fs.FsError as exc:
        raise _wrap(exc)

    # Annotate entries that are themselves shared, so the browser can show it.
    shares = {s["path"]: s for s in samba.list_shares()}
    for entry in result["entries"]:
        share = shares.get(entry["path"])
        if share:
            entry["share"] = {"id": share["id"], "name": share["name"]}
    return result


@router.get("/search")
async def search_files(path: str = Query(...), q: str = Query(...),
                       show_hidden: bool = Query(False)) -> dict:
    try:
        return await asyncio.to_thread(fs.search, path, q, 500, show_hidden)
    except fs.FsError as exc:
        raise _wrap(exc)


@router.post("/mkdir")
async def make_directory(req: MkdirRequest) -> dict:
    try:
        return await asyncio.to_thread(fs.mkdir, req.parent, req.name)
    except fs.FsError as exc:
        raise _wrap(exc)


@router.get("/properties")
async def get_properties(path: str = Query(...)) -> dict:
    try:
        return await asyncio.to_thread(fs.properties, path)
    except fs.FsError as exc:
        raise _wrap(exc)


async def _follow(change, *args) -> dict:
    """Update the shares after their folders changed.

    The files have already moved by now, so trouble here is reported next to
    the result instead of making it look as if nothing happened.
    """
    try:
        return {"shares_changed": await asyncio.to_thread(change, *args)}
    except samba.ShareError as exc:
        log.error("shares not updated: %s", exc.message)
        return {"shares_changed": [], "share_error": exc.message}


@router.post("/rename")
async def rename_entry(req: RenameRequest) -> dict:
    try:
        result = await asyncio.to_thread(fs.rename, req.path, req.new_name)
    except fs.FsError as exc:
        raise _wrap(exc)
    old = fs.normalise(req.path)
    return {**result, **await _follow(
        samba.paths_moved, [(old, f"{old.rpartition('/')[0]}/{req.new_name}")])}


@router.post("/copy")
async def copy_entries(req: TransferRequest) -> dict:
    try:
        return await asyncio.to_thread(fs.transfer, req.sources,
                                       req.destination, False, req.overwrite)
    except fs.FsError as exc:
        raise _wrap(exc)


@router.post("/move")
async def move_entries(req: TransferRequest) -> dict:
    try:
        result = await asyncio.to_thread(fs.transfer, req.sources,
                                         req.destination, True, req.overwrite)
    except fs.FsError as exc:
        raise _wrap(exc)
    dest = fs.normalise(req.destination)
    return {**result, **await _follow(
        samba.paths_moved, [(fs.normalise(item["source"]),
                             f"{dest}/{item['name']}")
                            for item in result["moved"]])}


@router.post("/delete")
async def delete_entries(req: DeleteRequest) -> dict:
    try:
        result = await asyncio.to_thread(
            fs.delete, req.paths, None if req.permanent else trash.discard)
    except fs.FsError as exc:
        raise _wrap(exc)
    return {**result, **await _follow(
        samba.paths_deleted, [fs.normalise(p) for p in result["deleted"]])}


@router.get("/trash")
async def get_trash() -> dict:
    return {"items": await asyncio.to_thread(trash.listing),
            "days": TRASH_DAYS}


@router.post("/trash/restore")
async def restore_from_trash(req: TrashItem) -> dict:
    try:
        return await asyncio.to_thread(trash.restore, req.volume, req.id)
    except fs.FsError as exc:
        raise _wrap(exc)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"cannot restore: {exc}")


@router.post("/trash/purge")
async def purge_from_trash(req: TrashItem) -> dict:
    try:
        await asyncio.to_thread(trash.purge, req.volume, req.id)
    except fs.FsError as exc:
        raise _wrap(exc)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"cannot delete: {exc}")
    return {"purged": 1}


@router.post("/trash/empty")
async def empty_trash() -> dict:
    try:
        return {"purged": await asyncio.to_thread(trash.empty)}
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"cannot empty: {exc}")


@router.post("/upload")
async def upload_file(path: str = Form(...), overwrite: bool = Form(False),
                      relative: str = Form(""),
                      file: UploadFile = File(...)) -> dict:
    filename = Path(file.filename or "upload").name
    try:
        return await asyncio.to_thread(fs.save_upload, path, filename,
                                       file.file, overwrite, relative)
    except fs.FsError as exc:
        raise _wrap(exc)
    finally:
        await file.close()


def parse_range(header: Optional[str], size: int
                ) -> Optional[tuple[int, int]]:
    """(first, last) for a single `bytes=` range, or None to send it all.

    Raises ValueError when the range lies outside the file. Several ranges at
    once are legal but nobody needs them here; a full reply is a valid answer.
    """
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", (header or "").strip())
    if not match or match.groups() == ("", ""):
        return None
    first, last = match.groups()
    if first == "":
        if int(last) == 0 or size == 0:
            raise ValueError("unsatisfiable")
        return max(0, size - int(last)), size - 1
    start = int(first)
    end = min(int(last), size - 1) if last else size - 1
    if start >= size:
        raise ValueError("unsatisfiable")
    return (start, end) if start <= end else None


@router.post("/zip")
async def download_zip(path: list[str] = Form(...)):
    """Several items, or a folder, as one zip."""
    try:
        roots = [await asyncio.to_thread(fs.resolve, p) for p in path]
    except fs.FsError as exc:
        raise _wrap(exc)
    name = roots[0].real.name if len(roots) == 1 else "files"
    return StreamingResponse(
        fs.zip_stream(path), media_type="application/zip",
        headers={"Content-Disposition": _disposition("attachment",
                                                     f"{name}.zip")})


def _disposition(kind: str, name: str) -> str:
    # RFC 5987 encoding so non-ASCII filenames survive the round trip.
    return f"{kind}; filename*=UTF-8''{urllib.parse.quote(name)}"


@router.get("/download")
async def download_file(request: Request, path: str = Query(...),
                        inline: bool = Query(False)):
    try:
        node = await asyncio.to_thread(fs.regular_file, path)
    except fs.FsError as exc:
        raise _wrap(exc)
    info = node.real.stat()
    size = info.st_size
    etag = f'"{info.st_mtime_ns:x}-{size:x}"'
    wanted = request.headers.get("range")
    # A resumed download must not be stitched onto a file that has changed.
    if request.headers.get("if-range", etag) != etag:
        wanted = None
    try:
        span = parse_range(wanted, size)
    except ValueError:
        return Response(status_code=416,
                        headers={"Content-Range": f"bytes */{size}"})
    start, end = span or (0, size - 1)
    length = max(0, end - start + 1)
    try:
        body = fs.read_span(node.real, start, length)
    except OSError as exc:
        raise HTTPException(status_code=403, detail=f"cannot read: {exc}")

    media_type = mimetypes.guess_type(node.real.name)[0] \
        or "application/octet-stream"
    show_inline = inline and _inline_safe(media_type)
    disposition = "inline" if show_inline else "attachment"
    headers = {
        "Content-Disposition": _disposition(disposition, node.real.name),
        "Content-Length": str(length),
        "Accept-Ranges": "bytes",
        "ETag": etag,
        "X-Content-Type-Options": "nosniff",
    }
    if span:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    if media_type != "application/pdf":
        # Belt and braces: even if a browser were to render this as a
        # document, it gets no script, no network and a sandboxed origin.
        # PDFs are exempt because the built-in viewer refuses a sandbox.
        headers["Content-Security-Policy"] = (
            "sandbox; default-src 'none'; style-src 'unsafe-inline'; "
            "img-src 'self' data:; media-src 'self'")
    if not show_inline and media_type.startswith("text/"):
        media_type = "application/octet-stream"
    return StreamingResponse(body, media_type=media_type, headers=headers,
                             status_code=206 if span else 200)
