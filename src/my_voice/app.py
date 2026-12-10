"""The FastAPI application (contract section 5)."""
import asyncio
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request, Response, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from . import __version__, ws
from .auth import same
from .config import Config, Consumer
from .conversation import MODES, SPEED, ConversationError, Core
from .events import MAX_BODY, accept_event


class SessionBody(BaseModel):
    owner: str = Field(min_length=1, max_length=200)
    target: str = Field(min_length=1, max_length=200)
    provider: str = "claude-code"
    profile: str | None = Field(None, max_length=100)
    mode: str | None = Field(None, pattern="^(" + "|".join(MODES) + ")$")
    alias: str | None = Field(None, max_length=100)
    account_id: str | None = Field(None, max_length=200)


class TtsBody(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    voice: str | None = None
    speed: float = Field(1.0, ge=SPEED[0], le=SPEED[1])


def create_app(config: Config) -> FastAPI:
    core = Core(config)

    @asynccontextmanager
    async def lifespan(app):
        await core.start()
        try:
            yield
        finally:
            await core.stop()

    app = FastAPI(title="my-voice", version=__version__, lifespan=lifespan)
    app.state.core = core
    app.add_middleware(CORSMiddleware, allow_origins=config.cors_origins, allow_methods=["GET", "POST"],
                       allow_headers=["Authorization", "Content-Type"])

    @app.exception_handler(ConversationError)
    async def failed(request, e: ConversationError):
        return JSONResponse({"detail": str(e)}, status_code=e.status)

    def bearer(request: Request) -> str:
        scheme, _, value = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not value:
            raise ConversationError(401, "missing bearer credential")
        return value.strip()

    def consumer_of(key: str) -> Consumer | None:
        return next((c for c in config.consumers.values() if same(c.api_key, key)), None)

    def consumer(key: str = Depends(bearer)) -> Consumer:
        found = consumer_of(key)
        if found is None:
            raise ConversationError(401, "unknown API key")
        return found

    def any_token(token: str = Depends(bearer)) -> str:
        sid = core.token_session(token)
        if sid is None:
            raise ConversationError(401, "token is unknown or expired")
        return sid

    def own_session(session_id: str, sid: str = Depends(any_token)) -> str:
        if sid != session_id:
            raise ConversationError(403, "token belongs to another session")
        return sid

    def token_or_key(credential: str = Depends(bearer)):
        if core.token_session(credential) is None and consumer_of(credential) is None:
            raise ConversationError(401, "unknown or expired credential")

    @app.post("/v1/sessions")
    async def sessions(body: SessionBody, who: Consumer = Depends(consumer)):
        return core.open_session(who, **body.model_dump())

    @app.get("/v1/sessions/{session_id}")
    async def session(sid: str = Depends(own_session)):
        return core.snapshot(sid)

    @app.post("/v1/sessions/{session_id}/send")
    async def send(sid: str = Depends(own_session)):
        return await core.send(sid)

    @app.post("/v1/sessions/{session_id}/final")
    async def final(sid: str = Depends(own_session)):
        return await core.final(sid)

    @app.websocket("/v1/sessions/{session_id}/stream")
    async def stream(socket: WebSocket, session_id: str):
        await ws.stream(socket, core, session_id)

    @app.post("/v1/tts")
    async def tts(body: TtsBody, sid: str = Depends(any_token)):
        voice = body.voice or core.tts.default_voice
        if voice not in {v.id for v in core.tts.voices()}:
            raise ConversationError(400, "unknown voice")
        wav = await asyncio.to_thread(core.synth, body.text, voice, body.speed)
        return Response(wav, media_type="audio/wav")

    @app.get("/v1/engines", dependencies=[Depends(token_or_key)])
    async def engines():
        return {kind: {"engine": e.id, "model": e.model, "capabilities": e.capabilities}
                for kind, e in (("stt", core.stt), ("tts", core.tts))}

    @app.get("/v1/voices", dependencies=[Depends(token_or_key)])
    async def voices():
        return {"default": core.tts.default_voice,
                "voices": [{"id": v.id, "label": v.label, "language": v.language, "gender": v.gender,
                            "engine": core.tts.id} for v in core.tts.voices()]}

    @app.post("/v1/events")
    async def events(request: Request):
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_BODY:
                raise ConversationError(413, "event too large")
        return accept_event(core, request.headers, bytes(body))

    @app.get("/v1/health")
    async def health():
        return {"ok": True, "version": __version__,
                "engines_loaded": {"stt": core.stt and core.stt.id, "tts": core.tts and core.tts.id}}

    @app.get("/widget/my-voice.js")
    async def widget():
        if not core.widget_path.is_file():
            raise ConversationError(404, "widget is not built (see README)")
        return FileResponse(core.widget_path, media_type="text/javascript",
                            headers={"Cache-Control": "no-cache"})

    return app
