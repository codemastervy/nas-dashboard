"""A small JSON-file store with atomic writes and a process-wide lock.

Not a database on purpose: the state here is a handful of shares and users,
it must survive a container restart, and it must be readable (and repairable)
by a human with a text editor when something goes wrong at 2am.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from typing import Any

from ..config import DATA_DIR

log = logging.getLogger(__name__)

_lock = threading.RLock()


def _private(path: str, flags: int) -> int:
    """Create the file readable by the service user only, from the start."""
    return os.open(path, flags, 0o600)


class JsonStore:
    def __init__(self, filename: str, default: Any):
        self.path = DATA_DIR / filename
        self._default = default

    def read(self) -> Any:
        with _lock:
            try:
                return json.loads(self.path.read_text())
            except FileNotFoundError:
                return json.loads(json.dumps(self._default))
            except ValueError as exc:
                # Never silently reset a corrupt file -- keep it aside so the
                # data can be recovered by hand.
                broken = self.path.with_suffix(".corrupt")
                log.error("%s is not valid JSON (%s); moved to %s",
                          self.path, exc, broken)
                try:
                    self.path.replace(broken)
                except OSError:
                    pass
                return json.loads(json.dumps(self._default))

    def write(self, data: Any) -> None:
        with _lock:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            with open(tmp, "w", opener=_private) as fh:
                json.dump(data, fh, indent=2, sort_keys=True)
                fh.flush()
                os.fsync(fh.fileno())
            # settings.json holds the key that signs login cookies, and ./data
            # is an ordinary folder on the host: anyone with an account there
            # could read it and sign themselves in.
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            tmp.replace(self.path)

    def update(self, mutator) -> Any:
        with _lock:
            data = self.read()
            result = mutator(data)
            self.write(data)
            return result


shares_store = JsonStore("shares.json", {"shares": []})
users_store = JsonStore("users.json", {"users": []})
settings_store = JsonStore("settings.json", {})
