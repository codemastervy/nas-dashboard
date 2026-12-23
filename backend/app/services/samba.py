"""On-demand SMB share management.

Design
------
Nothing is shared unless a person explicitly shares it. There is no scan, no
auto-export, no "share everything under /mnt". The registry starts empty and
only grows when someone chooses a folder in the file browser and confirms.

The main smb.conf is never rewritten by this app. It carries exactly one line:

    include = /etc/samba/shares.d/dashboard-shares.conf

and this module owns that one generated file, rebuilding it in full from the
JSON registry on every change. Regenerating beats patching because the file
can never drift out of step with the registry, and a hand-edit to smb.conf
proper is never clobbered.

Every regeneration is validated with `testparm` before it is applied, and
rolled back if it does not parse -- a bad write would otherwise take Samba
down for every existing connection.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from ..config import SMB_SHARES_DIR
from . import fs
from .shellout import have, run
from .smbusers import SMB_GROUP, user_exists
from .store import shares_store

log = logging.getLogger(__name__)

GENERATED_CONF = SMB_SHARES_DIR / "dashboard-shares.conf"

_HEADER = """\
# ---------------------------------------------------------------------------
# GENERATED FILE -- DO NOT EDIT BY HAND
#
# Written by nas-dashboard from its share registry (/data/shares.json).
# Any manual change here is lost the next time a share is added or removed.
# To change a share, use the dashboard's Shares page.
# ---------------------------------------------------------------------------

"""


# One change at a time: each is "edit the registry, render it, reload Samba".
_change_lock = threading.RLock()


class ShareError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


# --------------------------------------------------------------------------
# Registry
# --------------------------------------------------------------------------

def list_shares() -> list[dict[str, Any]]:
    data = shares_store.read()
    return sorted(data.get("shares", []), key=lambda s: s.get("name", ""))


def get_share(share_id: str) -> Optional[dict[str, Any]]:
    for share in list_shares():
        if share["id"] == share_id:
            return share
    return None


def _name_taken(name: str, exclude_id: Optional[str] = None) -> bool:
    lowered = name.lower()
    return any(s["name"].lower() == lowered and s["id"] != exclude_id
               for s in list_shares())


def _reserved(name: str) -> bool:
    # These have defined meanings in Samba; reusing them breaks clients.
    return name.lower() in {"global", "homes", "printers", "print$", "ipc$"}


# --------------------------------------------------------------------------
# Config generation
# --------------------------------------------------------------------------

def _escape(value: str) -> str:
    """smb.conf is line-oriented; a newline would inject a directive.

    So would a backslash at the end of a line, which joins it to the next one:
    a comment ending in one used to swallow the share's `path`.
    """
    clean = "".join(" " if ord(c) < 32 or ord(c) == 127 else c for c in value)
    return clean.strip().rstrip("\\").strip()


def _render_share(share: dict[str, Any]) -> str:
    members = share.get("members") or []
    readers = [m["username"] for m in members if m.get("access") == "ro"]
    writers = [m["username"] for m in members if m.get("access") == "rw"]
    everyone = [m["username"] for m in members]

    lines = [f"[{_escape(share['name'])}]"]
    if share.get("comment"):
        lines.append(f"   comment = {_escape(share['comment'])}")
    lines.append(f"   path = {_escape(share['real_path'])}")
    lines.append("   browseable = yes")

    if share.get("guest_ok"):
        # Guest access is opt-in per share and never the default.
        lines.append("   guest ok = yes")
        lines.append("   public = yes")
    else:
        lines.append("   guest ok = no")
        if everyone:
            # `valid users` is the allow-list: nobody outside it can attach,
            # which is what makes "who has access" in the UI actually binding.
            lines.append(f"   valid users = {' '.join(sorted(everyone))}")
        else:
            # A share with no members and no guest access is intentionally
            # unreachable. `@nasusers` here would mean the opposite: every SMB
            # user on the machine. `nobody` has no SMB password, and
            # `available` turns the share off outright.
            lines.append("   valid users = nobody")
            lines.append("   available = no")

    if share.get("read_only") or not (everyone or share.get("guest_ok")):
        lines.append("   read only = yes")
    else:
        # Base the share read-only and grant write per user. With no explicit
        # writers this still yields a working read-write share for members.
        if writers or readers:
            lines.append("   read only = yes")
            if writers:
                lines.append(f"   write list = {' '.join(sorted(writers))}")
        else:
            lines.append("   read only = no")

    # Whatever was deleted from a shared drive stays out of reach over SMB.
    lines.append(f"   veto files = /{fs.TRASH_DIR}/")
    lines.append("   create mask = 0664")
    lines.append("   directory mask = 0775")
    lines.append("   force group = " + SMB_GROUP)
    lines.append("   vfs objects = catia fruit streams_xattr")
    # Without this, macOS Finder copies leave AppleDouble turds everywhere.
    lines.append("   fruit:metadata = stream")
    lines.append("   fruit:posix_rename = yes")
    lines.append("")
    return "\n".join(lines)


def render_config(shares: list[dict[str, Any]]) -> str:
    body = "".join(_render_share(s) + "\n" for s in shares)
    if not body:
        body = "# No shares. Nothing is exported until someone shares a folder.\n"
    return _HEADER + body


def _validate(candidate: Path) -> tuple[bool, str]:
    """Ask Samba itself whether the config is acceptable."""
    if not have("testparm"):
        return True, "testparm unavailable; skipped validation"
    res = run(["testparm", "--suppress-prompt", "-s", str(candidate)],
              timeout=20, ok_codes=(0, 1))
    if res.code != 0:
        return False, res.output[:500]
    # testparm reports some problems on stderr while still exiting 0.
    for line in res.stderr.splitlines():
        if re.search(r"^(ERROR|Error)", line.strip()):
            return False, line.strip()
    return True, res.stderr[:300]


def apply_config(shares: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
    """Regenerate the include file, validate it, then reload Samba.

    Reload rather than restart: `smbcontrol all reload-config` makes running
    smbd processes re-read the config, so clients with an open session keep it.
    A restart would drop every connection, which is exactly what you don't want
    when someone is mid-copy on another share.
    """
    shares = list_shares() if shares is None else shares
    SMB_SHARES_DIR.mkdir(parents=True, exist_ok=True)

    rendered = render_config(shares)

    staging = GENERATED_CONF.with_suffix(".conf.staging")
    staging.write_text(rendered)

    # testparm needs a whole config to parse, so validate a throwaway that
    # includes the fragment exactly as the real smb.conf does.
    probe = SMB_SHARES_DIR / ".validate.conf"
    probe.write_text("[global]\n   workgroup = WORKGROUP\n"
                     f"   security = user\ninclude = {staging}\n")
    ok, detail = _validate(probe)
    probe.unlink(missing_ok=True)

    if not ok:
        staging.unlink(missing_ok=True)
        raise ShareError(f"generated Samba config is invalid, not applied: {detail}",
                         500)

    staging.replace(GENERATED_CONF)

    # testparm has already accepted this file. A reload that fails now means
    # smbd is not running or not answering, and it will read the new file when
    # it starts. Putting the old file back would be wrong: after an unshare it
    # would export a folder the dashboard says is private.
    reload_result = reload_samba()
    if not reload_result["ok"]:
        log.warning("Samba did not confirm the reload: %s",
                    reload_result["detail"])

    return {"applied": True, "shares": len(shares), "reload": reload_result}


def reload_samba() -> dict[str, Any]:
    if not have("smbcontrol"):
        return {"ok": False, "detail": "smbcontrol not present in this container",
                "method": None}
    res = run(["smbcontrol", "all", "reload-config"], timeout=20)
    if res.ok:
        return {"ok": True, "detail": "reloaded without dropping connections",
                "method": "smbcontrol"}
    # smbd not running yet (first boot, or shares created before start).
    return {"ok": False, "detail": res.output[:300] or f"exit {res.code}",
            "method": "smbcontrol"}


# --------------------------------------------------------------------------
# Mutations
# --------------------------------------------------------------------------

def _change(mutate) -> None:
    """Edit the registry and apply it, or leave both as they were."""
    with _change_lock:
        before = shares_store.read()
        shares_store.update(mutate)
        try:
            apply_config()
        except Exception:
            shares_store.write(before)
            raise


def _close_sessions(name: str) -> None:
    """Disconnect whoever is using a share right now.

    Samba checks who may use a share when they connect and not again, so
    without this a person who was just removed keeps their access until they
    happen to disconnect. Everyone still allowed reconnects by themselves.
    """
    if have("smbcontrol"):
        run(["smbcontrol", "smbd", "close-share", name], timeout=15)


def _access(share: dict[str, Any]) -> dict[str, int]:
    """How much each user may do: 1 read, 2 write. "" stands for guests."""
    read_only = share.get("read_only")
    out = {m["username"]: 1 if read_only or m.get("access") == "ro" else 2
           for m in share.get("members") or []}
    if share.get("guest_ok"):
        out[""] = 1 if read_only or share.get("members") else 2
    return out


def _reduced(before: dict[str, Any], after: dict[str, Any]) -> bool:
    now = _access(after)
    return any(now.get(who, 0) < level for who, level in _access(before).items())


def _within(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def paths_moved(moves: list[tuple[str, str]]) -> list[str]:
    """Keep shares pointing at folders that were renamed or moved.

    Otherwise the share breaks, and worse, starts exporting whatever is next
    given the old name.
    """
    changed: list[str] = []

    def mutate(data):
        for share in data.get("shares", []):
            for old, new in moves:
                if not _within(share["path"], old):
                    continue
                path = new + share["path"][len(old):]
                try:
                    share["real_path"] = _safe_real_path(fs.resolve(path).real)
                except (fs.FsError, ShareError) as exc:
                    log.warning("share %s could not follow its folder: %s",
                                share["name"], exc)
                    continue
                share["path"] = path
                changed.append(share["name"])
                break

    with _change_lock:
        if any(_within(s["path"], old) for s in list_shares()
               for old, _ in moves):
            _change(mutate)
    return changed


def paths_deleted(paths: list[str]) -> list[str]:
    """Stop sharing folders that no longer exist."""
    with _change_lock:
        gone = [s for s in list_shares()
                if any(_within(s["path"], p) for p in paths)]
        for share in gone:
            delete_share(share["id"])
    return [s["name"] for s in gone]


def _safe_real_path(real: Path) -> str:
    """The path as smb.conf can carry it, or a refusal.

    smb.conf is line-oriented, expands %-macros in `path` and joins lines that
    end in a backslash. A folder named with a newline could smuggle in a
    directive (`root preexec`, say), so such a path is refused, not escaped.
    """
    path = str(real)
    if (any(ord(c) < 32 or ord(c) == 127 for c in path)
            or "%" in path or path.endswith("\\")):
        raise ShareError("this folder's path contains characters that cannot "
                         "be shared safely (control characters, '%' or a "
                         "backslash at the end); rename it first", 400)
    return path


def create_share(virtual_path: str, name: str, members: list[dict[str, Any]],
                 read_only: bool = False, guest_ok: bool = False,
                 comment: str = "") -> dict[str, Any]:
    node = fs.resolve(virtual_path)
    if not node.real.is_dir():
        raise ShareError("only a folder can be shared", 400)
    if fs.TRASH_DIR in node.real.parts:
        raise ShareError("the trash cannot be shared", 400)

    name = name.strip()
    if _reserved(name):
        raise ShareError(f"'{name}' is a name Samba reserves", 400)
    if _name_taken(name):
        raise ShareError(f"a share called '{name}' already exists", 409)

    for member in members:
        if not user_exists(member["username"]):
            raise ShareError(f"no such user: {member['username']}", 400)

    # The container's path is what smbd will open, since smbd runs here.
    real_path = _safe_real_path(node.real)
    if any(s["real_path"] == real_path for s in list_shares()):
        raise ShareError("that folder is already shared", 409)

    share = {
        "id": uuid.uuid4().hex[:12],
        "name": name,
        "path": node.virtual,
        "real_path": real_path,
        "members": [{"username": m["username"],
                     "access": m.get("access", "rw")} for m in members],
        "read_only": bool(read_only),
        "guest_ok": bool(guest_ok),
        "comment": comment.strip(),
        "created_at": time.time(),
    }

    _prepare_directory(node.real)

    def mutate(data):
        data.setdefault("shares", []).append(share)

    _change(mutate)

    log.info("shared %s as [%s]", node.virtual, name)
    return share


def _prepare_directory(path: Path) -> None:
    """Make a folder usable over SMB by the nasusers group.

    Best-effort: on a filesystem without Unix permissions (an exFAT USB disk,
    say) chown/chmod simply won't stick, and that is not a reason to refuse
    the share.
    """
    import grp
    import os
    try:
        gid = grp.getgrnam(SMB_GROUP).gr_gid
    except KeyError:
        return
    try:
        os.chown(path, -1, gid)
        mode = path.stat().st_mode
        # setgid so new files inherit the group
        os.chmod(path, (mode & 0o777) | 0o2770 & 0o7775 | 0o770)
    except OSError as exc:
        log.info("could not adjust ownership on %s (%s); sharing anyway",
                 path, exc)


def update_share(share_id: str, members: Optional[list[dict[str, Any]]] = None,
                 read_only: Optional[bool] = None,
                 guest_ok: Optional[bool] = None,
                 comment: Optional[str] = None) -> dict[str, Any]:
    share = get_share(share_id)
    if not share:
        raise ShareError("no such share", 404)

    if members is not None:
        for member in members:
            if not user_exists(member["username"]):
                raise ShareError(f"no such user: {member['username']}", 400)

    def mutate(data):
        for entry in data.get("shares", []):
            if entry["id"] != share_id:
                continue
            if members is not None:
                entry["members"] = [{"username": m["username"],
                                     "access": m.get("access", "rw")}
                                    for m in members]
            if read_only is not None:
                entry["read_only"] = bool(read_only)
            if guest_ok is not None:
                entry["guest_ok"] = bool(guest_ok)
            if comment is not None:
                entry["comment"] = comment.strip()

    _change(mutate)
    updated = get_share(share_id) or {}
    if _reduced(share, updated):
        _close_sessions(share["name"])
    return updated


def delete_share(share_id: str) -> dict[str, Any]:
    """Remove a share for real: gone from the config and from Samba's memory.

    Deleting the registry entry and regenerating is what actually revokes
    access -- the section disappears from the config Samba reloads, so the
    share stops resolving. The files themselves are never touched.
    """
    share = get_share(share_id)
    if not share:
        raise ShareError("no such share", 404)

    def mutate(data):
        data["shares"] = [s for s in data.get("shares", [])
                          if s["id"] != share_id]

    _change(mutate)

    # Close any session still attached to the removed share, so "unshared"
    # means disconnected now and not merely "disconnected next time".
    _close_sessions(share["name"])

    log.info("unshared [%s] (%s)", share["name"], share["path"])
    return {"removed": share["name"], "path": share["path"]}


def share_for_path(virtual_path: str) -> Optional[dict[str, Any]]:
    for share in list_shares():
        if share["path"] == virtual_path:
            return share
    return None


def status() -> dict[str, Any]:
    """Is Samba actually running, and does it agree with our registry?"""
    running = False
    detail = "smbd status unknown"
    if have("smbcontrol"):
        res = run(["smbcontrol", "smbd", "ping"], timeout=10)
        running = res.ok
        detail = "responding" if res.ok else (res.output[:200] or "not responding")

    active_names: list[str] = []
    if have("testparm"):
        res = run(["testparm", "--suppress-prompt", "-s"], timeout=20,
                  ok_codes=(0, 1))
        # Section headers in the effective config are the ground truth for
        # what Samba is really exporting right now.
        active_names = [m for m in re.findall(r"^\[([^\]]+)\]", res.stdout,
                                              re.MULTILINE)
                        if m.lower() not in {"global", "homes", "printers",
                                             "print$"}]

    return {
        "running": running,
        "detail": detail,
        "registry_shares": [s["name"] for s in list_shares()],
        "active_shares": sorted(active_names),
        "config_file": str(GENERATED_CONF),
    }


def sessions() -> dict[str, Any]:
    """Who is connected right now, and to which share."""
    if not have("smbstatus"):
        return {"available": False, "connections": []}
    res = run(["smbstatus", "--json"], timeout=15)
    try:
        data = json.loads(res.stdout)
    except ValueError:
        return {"available": False, "connections": []}
    people = data.get("sessions") or {}
    files = data.get("open_files") or {}
    out = []
    for tcon in (data.get("tcons") or {}).values():
        if tcon.get("service") == "IPC$":
            continue
        person = people.get(str(tcon.get("session_id")), {})
        share = next((s for s in list_shares()
                      if s["name"].lower() == str(tcon.get("service")).lower()),
                     None)
        root = share["real_path"] if share else None
        out.append({
            "share": tcon.get("service"),
            "username": person.get("username") or "guest",
            "machine": tcon.get("machine") or person.get("remote_machine"),
            "since": tcon.get("connected_at"),
            "encrypted": (tcon.get("encryption") or {}).get("degree") == "full",
            "open_files": sum(1 for f in files.values()
                              if root and f.get("service_path") == root),
        })
    return {"available": True, "connections":
            sorted(out, key=lambda c: (c["share"] or "", c["username"]))}
