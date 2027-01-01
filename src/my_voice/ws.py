"""WebSocket /v1/sessions/{id}/stream (contract section 6)."""
import asyncio
import json
import logging

import numpy as np
from fastapi import WebSocket, WebSocketDisconnect

from .conversation import ConversationError, Core

log = logging.getLogger("my_voice")

AUTH_TIMEOUT = 10.0
MAX_UTTERANCE_BYTES = 16000 * 2 * 120  # two minutes of 16 kHz s16le


async def stream(ws: WebSocket, core: Core, sid: str):
    await ws.accept()
    origin = ws.headers.get("origin")
    if origin is not None and origin not in core.config.cors_origins:
        await ws.close(4403, "origin not allowed")
        return
    try:
        first = json.loads(await asyncio.wait_for(ws.receive_text(), AUTH_TIMEOUT))
        ok = first["type"] == "auth" and core.token_session(first["token"]) == sid
        if ok:
            core.session(sid)
    except WebSocketDisconnect:
        return
    except Exception:
        ok = False
    if not ok:
        await ws.close(4401, "unauthorized")
        return

    queue = core.subscribe(sid)
    queue.put_nowait({"type": "ready", **core.snapshot(sid)})
    queue.put_nowait(core.state_message(sid))
    queue.put_nowait(core.settings_message(sid, saved=False))
    queue.put_nowait(core.owner_message(sid, queue))
    core.connected(sid)
    sender = asyncio.create_task(_send(ws, queue))
    try:
        await _receive(ws, core, sid, queue)
    except (WebSocketDisconnect, ConversationError):
        pass
    finally:
        core.unsubscribe(sid, queue)
        sender.cancel()


async def _send(ws: WebSocket, queue: asyncio.Queue):
    try:
        while True:
            await ws.send_json(await queue.get())
    except (WebSocketDisconnect, RuntimeError):
        pass


async def _receive(ws: WebSocket, core: Core, sid: str, queue: asyncio.Queue):
    live, size, partial = None, 0, ""

    def locked(fn, *args):
        with core.stt_lock:
            return fn(*args)

    def fail(message, code=None):
        queue.put_nowait({"type": "error", "message": message} | ({"code": code} if code else {}))

    def owner():
        return core.is_owner(sid, queue)

    while True:
        msg = await ws.receive()
        if msg["type"] == "websocket.disconnect":
            return
        try:
            if (chunk := msg.get("bytes")) is not None:
                if live is None:
                    continue
                if not owner():  # the voice moved to another connection mid-utterance
                    live = None
                    continue
                size += len(chunk)
                if len(chunk) % 2 or size > MAX_UTTERANCE_BYTES:
                    live = None
                    fail("utterance dropped: too long or not 16-bit audio")
                    continue
                pcm = np.frombuffer(chunk, dtype="<i2").astype(np.float32) / 32768
                text = await asyncio.to_thread(locked, live.feed, pcm)
                if text != partial:
                    partial = text
                    queue.put_nowait({"type": "partial", "text": text})
                continue
            data = json.loads(msg["text"])
            kind = data.get("type")
            if kind == "utterance_start":
                if not owner():
                    live = None
                    fail("another connection of this session has the voice", "not-owner")
                    continue
                core.user_started(sid)
                core.spawn(core.prewarm(sid))
                boost = await core.boost(sid)
                live, size, partial = await asyncio.to_thread(locked, core.stt.stream, boost), 0, ""
            elif kind == "utterance_end":
                if live is not None and not owner():
                    live = None
                if live is not None:
                    text = await asyncio.to_thread(locked, live.finish)
                    live = None
                    core.spawn(core.utterance(sid, text))  # outlives this connection
            elif kind == "set_mode":
                core.set_mode(sid, data.get("mode"))
            elif kind == "set_voice":
                core.publish(sid, core.set_voice(sid, data))
            elif kind == "autosend_cancel":
                core.cancel_autosend(sid, "tap")
            elif kind == "speech_cancel":
                core.cancel_speech(sid, data.get("id"))
            elif kind == "claim":
                core.claim(sid, queue)
            else:
                fail("unknown message")
        except ConversationError as e:
            if e.status == 404:
                raise
            fail(str(e), e.code)
        except (ValueError, KeyError, AttributeError, TypeError):
            fail("bad message")
        except Exception:
            log.exception("speech recognition failed")
            live = None
            fail("speech recognition failed")
