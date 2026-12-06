"""Self-contained Remote Computer backend for Hermes Mini.

Manages Hermes Mini's own isolated Xvnc + Chrome virtual browser via ``computer_runtime.py``,
with zero dependency on Hermes's internal ``bot_desktop`` module.

All routes are mounted under ``/api/plugins/hermes-mini/computer/`` (protected by Hermes's
dashboard auth and ``PluginApiWebSocketGate``). The RFB WebSocket additionally requires a
single-use 30-second ``display_ticket`` minted by ``POST /computer/observe``.
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import sys
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse

log = logging.getLogger(__name__)

router = APIRouter()

CLIPBOARD_MAX_BYTES = 256 * 1024
IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif")
IMAGE_MAX_BYTES = 15 * 1024 * 1024


def _load_runtime():
    name = "hermes_mini_computer_runtime"
    mod = sys.modules.get(name)
    if mod is not None:
        return mod
    path = Path(__file__).resolve().parent.parent / "computer_runtime.py"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load computer runtime from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _computer():
    return _load_runtime().get_computer()


async def _json_body(request: Request) -> dict[str, Any]:
    try:
        raw = await request.body()
        if not raw:
            return {}
        import json
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


@router.get("/status")
async def computer_status():
    return JSONResponse(_computer().status_snapshot())


@router.post("/start")
async def computer_start():
    try:
        snap = await _computer().start()
        return JSONResponse(snap)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"detail": str(exc)}, status_code=503)


@router.post("/stop")
async def computer_stop():
    snap = await _computer().stop()
    return JSONResponse(snap)


@router.post("/observe")
async def computer_observe(request: Request):
    body = await _json_body(request)
    vid = body.get("viewer_id")
    vid_str = str(vid).strip() if isinstance(vid, str) and vid.strip() else None
    try:
        return JSONResponse(_computer().mint_observe(vid_str))
    except RuntimeError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=409)


@router.post("/lease/acquire")
async def computer_lease_acquire(request: Request):
    body = await _json_body(request)
    vid = str(body.get("viewer_id") or "").strip()
    if not vid:
        return JSONResponse({"detail": "viewer_id is required"}, status_code=400)
    return JSONResponse(await _computer().acquire_lease(vid))


@router.post("/lease/release")
async def computer_lease_release(request: Request):
    body = await _json_body(request)
    vid = str(body.get("viewer_id") or "").strip()
    if not vid:
        return JSONResponse({"detail": "viewer_id is required"}, status_code=400)
    return JSONResponse(await _computer().release_lease(vid))


@router.get("/clipboard")
async def computer_clipboard_get(which: str = "clipboard"):
    if which not in ("clipboard", "primary"):
        return JSONResponse({"detail": "which must be clipboard or primary"}, status_code=400)
    comp = _computer()
    if not comp.human_holds():
        return JSONResponse(
            {"detail": "Take control of the computer before reading its clipboard."},
            status_code=403,
        )
    try:
        text = await asyncio.to_thread(comp.read_clipboard_sync, which)
    except Exception as exc:  # noqa: BLE001
        log.warning("computer clipboard read failed: %s", exc)
        return JSONResponse({"detail": "Could not read the remote clipboard."}, status_code=502)
    return JSONResponse({"text": text})


@router.post("/clipboard-image")
async def computer_clipboard_image(request: Request):
    mime = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if mime not in IMAGE_TYPES:
        return JSONResponse({"detail": "Unsupported image type."}, status_code=415)
    comp = _computer()
    if not comp.human_holds():
        return JSONResponse(
            {"detail": "Take control of the computer before pasting an image."},
            status_code=403,
        )
    chunks = bytearray()
    async for chunk in request.stream():
        if not chunk:
            continue
        if len(chunks) + len(chunk) > IMAGE_MAX_BYTES:
            return JSONResponse({"detail": "Image is too large (15 MB max)."}, status_code=413)
        chunks.extend(chunk)
    body = bytes(chunks)
    if not body:
        return JSONResponse({"detail": "Empty image."}, status_code=400)
    try:
        await asyncio.to_thread(comp.write_clipboard_image_sync, body, mime)
    except Exception as exc:  # noqa: BLE001
        log.warning("computer clipboard image write failed: %s", exc)
        return JSONResponse({"detail": "Could not paste image to the remote clipboard."}, status_code=502)
    return JSONResponse({"ok": True})


@router.websocket("/ws")
async def computer_rfb_ws(ws: WebSocket):
    comp = _computer()
    ticket = ws.query_params.get("display_ticket", "")
    viewer_id = comp.consume_ticket(ticket)
    if not viewer_id:
        await ws.close(code=4401, reason="invalid or expired ticket")
        return
    if not comp.is_running():
        await ws.close(code=4409, reason="computer not running")
        return
    try:
        reader, writer = await asyncio.open_unix_connection(str(comp.rfb_sock))
    except OSError as exc:
        log.warning("computer RFB socket connect failed: %s", exc)
        await ws.close(code=4409, reason="display socket unavailable")
        return

    await ws.accept()
    comp.viewer_connected(viewer_id)

    async def _rfb_to_ws() -> None:
        try:
            while True:
                try:
                    data = await asyncio.wait_for(reader.read(65536), timeout=25.0)
                except asyncio.TimeoutError:
                    # Keep-alive frame while the screen is static so proxies (e.g. Cloudflare)
                    # never drop the idle connection; noVNC ignores 0-byte binary frames cleanly.
                    await ws.send_bytes(b"")
                    continue
                if not data:
                    break
                await ws.send_bytes(data)
        except Exception:
            pass

    async def _ws_to_rfb() -> None:
        try:
            while True:
                msg = await ws.receive()
                if msg.get("type") == "websocket.disconnect":
                    break
                raw = msg.get("bytes")
                if raw:
                    comp.touch_activity()
                    writer.write(raw)
                    await writer.drain()
        except WebSocketDisconnect:
            pass
        except Exception:
            pass

    t1 = asyncio.create_task(_rfb_to_ws())
    t2 = asyncio.create_task(_ws_to_rfb())
    try:
        done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
        for p in pending:
            p.cancel()
        for d in done:
            try:
                d.result()
            except Exception:
                pass
    finally:
        comp.viewer_disconnected(viewer_id)
        try:
            writer.close()
        except Exception:
            pass
        try:
            await ws.close()
        except Exception:
            pass
