"""One shared reading of the machine, however many people are looking.

CPU and network figures are differences since the previous reading. When every
open tab took its own, two tabs cut each other's interval short and both showed
nonsense. Everyone now gets the same sample, taken at most once per interval.

A reading is also kept every HISTORY_STEP seconds, in memory, for the graphs.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import deque
from typing import Any

from ..config import STATS_INTERVAL
from . import gpu, stats

log = logging.getLogger(__name__)

HISTORY_STEP = 30.0
HISTORY_HOURS = 24

_lock = threading.Lock()
_latest: tuple[float, dict[str, Any]] | None = None
_history: deque[dict[str, float | None]] = deque(
    maxlen=int(HISTORY_HOURS * 3600 / HISTORY_STEP))


def _take() -> dict[str, Any]:
    return {
        "host": stats.host_info(),
        "cpu": stats.cpu_stats(),
        "memory": stats.memory_stats(),
        "network": stats.network_stats(),
        "storage": stats.storage_stats(),
        "gpu": gpu.gpu_stats(),
    }


def snapshot() -> dict[str, Any]:
    """The current reading, at most STATS_INTERVAL old."""
    global _latest
    with _lock:
        now = time.monotonic()
        if _latest and now - _latest[0] < STATS_INTERVAL * 0.9:
            return _latest[1]
        if _latest is None:
            # The first difference has nothing to compare with and is always 0.
            stats.cpu_stats()
            stats.network_stats()
            time.sleep(0.2)
        reading = _take()
        _latest = (time.monotonic(), reading)
        return reading


def remember(reading: dict[str, Any]) -> None:
    nics = [n for n in reading["network"]["interfaces"] if n["kind"] != "virtual"]
    _history.append({
        "t": round(time.time()),
        "cpu": reading["cpu"]["percent"],
        "memory": reading["memory"]["percent"],
        "temperature": reading["cpu"]["temperature_c"],
        "rx": sum(n["rx_rate"] for n in nics),
        "tx": sum(n["tx_rate"] for n in nics),
    })


def history(hours: float = HISTORY_HOURS, points: int = 240
            ) -> list[dict[str, float | None]]:
    """Recent readings, thinned by averaging so a graph stays small."""
    since = time.time() - hours * 3600
    rows = [r for r in list(_history) if r["t"] >= since]
    if len(rows) <= points:
        return rows
    out = []
    for i in range(points):
        chunk = rows[i * len(rows) // points:(i + 1) * len(rows) // points]
        merged: dict[str, float | None] = {"t": chunk[-1]["t"]}
        for key in ("cpu", "memory", "temperature", "rx", "tx"):
            values = [r[key] for r in chunk if r[key] is not None]
            merged[key] = round(sum(values) / len(values), 1) if values else None
        out.append(merged)
    return out


async def record_forever() -> None:
    while True:
        try:
            remember(await asyncio.to_thread(snapshot))
        except Exception:  # noqa: BLE001 - one bad sample must not end it
            log.exception("could not record a history sample")
        await asyncio.sleep(HISTORY_STEP)
