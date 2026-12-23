"""System monitoring endpoints."""
from __future__ import annotations

import asyncio
import json
import logging

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse

from ..auth import require_auth, session_valid, COOKIE_NAME, auth_required
from ..config import STATS_INTERVAL
from ..services import alerts, sampler, smart

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/system", tags=["system"])


@router.get("/stats", dependencies=[Depends(require_auth)])
async def get_stats() -> dict:
    return await asyncio.to_thread(sampler.snapshot)


@router.get("/stream")
async def stream_stats(request: Request):
    """Server-sent events, so widgets update without polling or a reload.

    SSE rather than WebSockets: the data only flows one way, it survives
    proxies that mangle upgrades, and the browser reconnects on its own.
    """
    if auth_required() and not session_valid(request.cookies.get(COOKIE_NAME)):
        # EventSource cannot read a 401 body, but the status still reaches
        # the onerror handler, which is enough for the UI to redirect.
        from fastapi import HTTPException
        raise HTTPException(status_code=401, detail="authentication required")

    token = request.cookies.get(COOKIE_NAME)

    async def events():
        while True:
            if await request.is_disconnected():
                break
            # Checked every time: signing out elsewhere, or the session
            # running out, has to end a stream that is already open.
            if auth_required() and not session_valid(token):
                break
            try:
                payload = await asyncio.to_thread(sampler.snapshot)
                yield f"data: {json.dumps(payload)}\n\n"
            except Exception:  # noqa: BLE001 - one bad sample must not end
                # the stream. A comment line, because an event named "error"
                # looks to the browser like a lost connection.
                log.exception("stats sample failed")
                yield ": sample failed\n\n"
            await asyncio.sleep(STATS_INTERVAL)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",   # stops nginx buffering the stream
        },
    )


@router.get("/smart", dependencies=[Depends(require_auth)])
async def get_smart() -> dict:
    return await asyncio.to_thread(smart.cached_report)


@router.post("/smart/scan", dependencies=[Depends(require_auth)])
async def run_smart_scan(device: str | None = None) -> dict:
    cap = await asyncio.to_thread(smart.capability)
    if not cap["available"]:
        return {"available": False, "reason": cap["reason"], "drives": []}
    devices = smart.list_devices()
    if device:
        if device not in devices:
            return {"available": True, "error": f"unknown device: {device}",
                    "drives": []}
        devices = [device]
    return {"available": True,
            "drives": await asyncio.to_thread(smart.scan, devices)}


@router.get("/history", dependencies=[Depends(require_auth)])
async def get_history(hours: float = Query(24, gt=0, le=24)) -> dict:
    return {"points": sampler.history(hours)}


@router.get("/alerts", dependencies=[Depends(require_auth)])
async def get_alerts() -> dict:
    def collect() -> list[dict]:
        return alerts.find(sampler.snapshot(), smart.cached_drives())
    return {"alerts": await asyncio.to_thread(collect)}
