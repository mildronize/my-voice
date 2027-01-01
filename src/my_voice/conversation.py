"""What a session does: utterances, send, final, replies. One lock per session keeps these in
order; only this module changes drafts and only `_deliver` asks a plugin to send."""
import asyncio
import base64
import io
import logging
import threading
import time
import uuid
import wave
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import commands, prompt, retention
from .auth import TOKEN_TTL, mint_token, token_hash
from .config import Config, Consumer, pause_ms
from .drivers.claude_code import ClaudeProcess, DriverError, DriverExited
from .engines import load_stt, load_tts
from .plugins.mcp_client import Context, Plugin, PluginError
from .store import SESSION_PUBLIC, Store

log = logging.getLogger("my_voice")

MODES = ("dictate", "talk-through", "converse")
VOICE_KEYS = ("voice", "speed", "tts_enabled", "pause_ms", "barge", "handsfree", "autosend", "autosend_ms")
OWNER_ONLY = ("speech", "audio")  # what only the session's voice owner receives
SPEED = (0.6, 1.4)
AUTOSEND_MS = (500, 5000)
IDLE_AGENT_SECS = 900
PURGE_EVERY = 3600
CONTEXT_TTL = 600

SENT = "ส่งแล้วค่ะ"
HELD = "ส่งแล้ว รอ crew ว่างอยู่ค่ะ"   # the target keeps the message until it is let in
NOTHING = "ยังไม่มีข้อความค่ะ"
SEND_FAILED = "ส่งไม่สำเร็จค่ะ ข้อความยังอยู่นะคะ"
UNDELIVERED = "ข้อความยังไม่ถึง crew ค่ะ ปลายทางไม่อยู่แล้ว"
NO_TEXT = "ปลายทางหยุดหรือว่างอยู่ แต่ไม่มีคำตอบที่อ่านได้ค่ะ"
NOT_SUMMARISED = "มีคำตอบกลับมาแล้ว แต่สรุปเป็นเสียงไม่ได้ ดูข้อความได้เลยค่ะ"


class ConversationError(Exception):
    def __init__(self, status: int, message: str, code: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code  # for the widget (contract 11.5), e.g. "setting-rejected"


@dataclass
class Agent:
    process: ClaudeProcess
    key: tuple
    used: float


def wav_bytes(samples: np.ndarray, rate: int) -> bytes:
    pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


class Core:
    def __init__(self, config: Config):
        self.config = config
        self.clock = time.time
        self.widget_path = Path(__file__).parent / "static" / "my-voice.js"
        self.plugins = {c.name: Plugin(c.manifest) for c in config.consumers.values() if c.manifest}
        self.stt = self.tts = self.store = None
        self.stt_lock, self.tts_lock = threading.Lock(), threading.Lock()
        self._locks = defaultdict(asyncio.Lock)        # one per session: turns, send, final, replies
        self._speech_tail: dict[str, asyncio.Future] = {}  # per session: done when its last text is spoken
        self._agent_locks = defaultdict(asyncio.Lock)
        self._agents: dict[str, Agent] = {}
        self._subscribers: dict[str, list[asyncio.Queue]] = defaultdict(list)  # in connection order
        self._owner: dict[str, asyncio.Queue] = {}   # per session: the one connection that gets speech
        self._speaking: dict[str, str] = {}          # speech id -> session, while its chunks are made
        self._cancelled: set[str] = set()            # speech ids whose remaining chunks are not made
        self._autosend: dict[str, asyncio.Task] = {}  # per session: the countdown that is running
        self._interrupted: set[str] = set()          # ...the user spoke over one: a cancel word may follow
        self._starts: dict[str, int] = defaultdict(int)  # per session: utterances the user has started
        self._readback: dict[str, float] = {}        # per session: loop time when the speech sent ends
        self._replying: dict[str, int] = {}          # per session: replies waiting or being handled
        self._composing: dict[str, int] = {}         # per session: utterances waiting or being handled
        self._next_mode: dict[str, str] = {}         # per session: a mode change that is not applied yet
        self._contexts: dict[tuple, tuple[float, Context]] = {}
        self._tasks: set[asyncio.Task] = set()
        self._loops: list[asyncio.Task] = []

    # lifecycle
    async def start(self):
        self.config.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.store = Store(self.config.data_dir / "my-voice.db")
        retention.purge(self.store, self.config.retention, self.clock())
        self.stt = await asyncio.to_thread(load_stt, self.config.stt)
        self.tts = await asyncio.to_thread(load_tts, self.config.tts)
        self._loops = [asyncio.create_task(self._purge_loop()), asyncio.create_task(self._reap_loop())]

    async def stop(self):
        for task in [*self._loops, *self._autosend.values()]:
            task.cancel()
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=10)
        for task in list(self._tasks):
            task.cancel()
        for sid in list(self._agents):
            await self._close_agent(sid)
        self.store.close()

    async def _purge_loop(self):
        while True:
            await asyncio.sleep(PURGE_EVERY)
            try:
                retention.purge(self.store, self.config.retention, self.clock())
            except Exception:
                log.exception("retention purge failed")

    async def _reap_loop(self):
        while True:
            await asyncio.sleep(60)
            for sid, agent in list(self._agents.items()):
                if not self._locks[sid].locked() and self.clock() - agent.used > IDLE_AGENT_SECS:
                    await self._close_agent(sid)

    def spawn(self, coroutine) -> asyncio.Task:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._finished)
        return task

    def _finished(self, task: asyncio.Task):
        self._tasks.discard(task)
        if not task.cancelled() and task.exception():
            log.error("background task failed", exc_info=task.exception())

    # sessions and tokens
    def open_session(self, consumer: Consumer, *, owner, target, provider, profile, mode, alias, account_id):
        if provider != "claude-code":
            raise ConversationError(400, f"unsupported provider {provider!r}")
        if mode == "converse" and consumer.name not in self.plugins:
            raise ConversationError(400, "converse needs a plugin for this consumer")
        now = self.clock()
        # Leaving talk-through closes the draft, and somebody has to be there to be told what it was: the mode
        # given here is applied when a connection is.
        held = self.store.find_session(owner, consumer.name, target)
        if held and mode and self._closes_draft(held["id"], mode):
            self._next_mode[held["id"]], mode = mode, None
        session = self.store.open_session(owner=owner, consumer=consumer.name, target=target, mode=mode,
                                          provider=provider, profile=profile, alias=alias,
                                          account_id=account_id, now=now)
        self.store.update_session(session["id"], stt={"engine": self.stt.id, "model": self.stt.model},
                                  expires_at=int(now + self.config.retention.unsent_days * retention.DAY))
        token, hashed = mint_token()
        expires_at = int(now) + TOKEN_TTL
        self.store.add_token(hashed, session["id"], expires_at)
        return {"session": self.public(self.session(session["id"])), "token": token, "expires_at": expires_at}

    def token_session(self, token: str) -> str | None:
        return self.store.token_session(token_hash(token), self.clock())

    def session(self, sid: str) -> dict:
        s = self.store.get_session(sid)
        if s is None or s["consumer"] not in self.config.consumers:
            raise ConversationError(404, "no such session")
        return s

    @staticmethod
    def public(session: dict) -> dict:
        # voice_settings also records the TTS engine and model path, which stay private
        stored = session["voice_settings"]
        return {k: session[k] for k in SESSION_PUBLIC} | {
            "voice_settings": {k: stored[k] for k in VOICE_KEYS if k in stored}}

    def effective_settings(self, sid) -> dict:
        """What the session will do: the stored settings over the defaults (contract 11.5)."""
        stored = self.session(sid)["voice_settings"]
        defaults = {"voice": self.tts.default_voice, "speed": 1.0, "tts_enabled": True,
                    "pause_ms": self.config.tts_pause_ms, "barge": False, "handsfree": False,
                    "autosend": False, "autosend_ms": 1500}
        return {k: stored.get(k, v) for k, v in defaults.items()}

    def settings_message(self, sid, saved: bool) -> dict:
        return {"type": "voice_settings", "voice_settings": self.effective_settings(sid), "saved": saved}

    def draft(self, sid) -> dict | None:
        d = self.store.current_draft(sid)
        return {"version": d["version"], "text": d["text"]} if d else None

    def draft_text(self, sid) -> str:
        d = self.draft(sid)
        return d["text"] if d else ""

    def snapshot(self, sid) -> dict:
        return {"session": self.public(self.session(sid)), "draft": self.draft(sid),
                "turns": self.store.turns(sid)}

    def state_message(self, sid) -> dict:
        """Recomputes the state, so it can never drift from the refs and draft it describes."""
        s = self.session(sid)
        if self.store.awaited_refs(sid):
            state = "awaiting_reply"
        else:
            state = "drafting" if self.draft_text(sid).strip() else "idle"
        if state != s["state"]:
            self.store.update_session(sid, state=state)
        return {"type": "state", "state": state, "mode": s["mode"],
                "profile_used": None if s["mode"] == "dictate" else s["profile_used"]}

    # events to connected widgets
    def subscribe(self, sid) -> asyncio.Queue:
        """A new connection. The first one of a session is its voice owner."""
        q = asyncio.Queue()
        self._subscribers[sid].append(q)
        self._owner.setdefault(sid, q)
        return q

    def unsubscribe(self, sid, q):
        conns = self._subscribers.get(sid, [])
        if q in conns:
            conns.remove(q)
        if self._owner.get(sid) is q:
            self.cancel_autosend(sid, "tap")  # nobody is left to stop it, or they did not see it start
            del self._owner[sid]
            if conns:  # the oldest remaining connection takes over
                self._owner[sid] = conns[0]
                conns[0].put_nowait({"type": "voice_owner", "owner": True})

    def is_owner(self, sid, q) -> bool:
        return self._owner.get(sid) is q

    def owner_message(self, sid, q) -> dict:
        return {"type": "voice_owner", "owner": self.is_owner(sid, q)}

    def claim(self, sid, q):
        """`claim`: this connection gets the voice; the previous owner is told it lost it."""
        old = self._owner.get(sid)
        if old is q or q not in self._subscribers.get(sid, []):
            return
        self.cancel_autosend(sid, "tap")
        self._owner[sid] = q
        if old is not None:
            old.put_nowait({"type": "voice_owner", "owner": False})
        q.put_nowait({"type": "voice_owner", "owner": True})

    def publish(self, sid, message: dict):
        if message["type"] in OWNER_ONLY:
            owner = self._owner.get(sid)
            if owner is not None:
                owner.put_nowait(message)
            return
        for q in self._subscribers.get(sid, ()):
            q.put_nowait(message)

    # auto-send (contract 11.5)
    def user_started(self, sid):
        """The user began to speak: playback stops in the widget, and so does the countdown."""
        self._starts[sid] += 1
        self._readback.pop(sid, None)
        if self.cancel_autosend(sid, "speech"):
            self._interrupted.add(sid)

    def cancel_autosend(self, sid, reason: str) -> bool:
        task = self._autosend.pop(sid, None)
        if task is None:
            return False
        task.cancel()
        self.publish(sid, {"type": "autosend_cancel", "reason": reason})
        return True

    def _arm_autosend(self, sid, started: int):
        """After a turn: count down to sending the draft, from the end of the read-back."""
        settings, draft = self.effective_settings(sid), self.draft(sid)
        if not settings["autosend"] or sid not in self._owner or not draft or not draft["text"].strip():
            return
        if self._starts[sid] != started:  # the user is already speaking again
            self._interrupted.add(sid)
            return
        in_ms = round(self._readback_left(sid) * 1000) + settings["autosend_ms"]
        self.publish(sid, {"type": "autosend", "in_ms": in_ms, "draft_version": draft["version"]})
        self._autosend[sid] = self.spawn(self._autosend_after(sid, in_ms / 1000, draft["version"]))

    def _readback_left(self, sid) -> float:
        """Seconds until the speech already sent to the widget has been played."""
        return max(0.0, self._readback.get(sid, 0.0) - asyncio.get_running_loop().time())

    async def _autosend_after(self, sid, seconds: float, version: int):
        await asyncio.sleep(seconds)
        replying = sid in self._replying  # read before waiting for the lock a reply may hold
        async with self._locks[sid]:
            if self._autosend.get(sid) is not asyncio.current_task():
                return
            del self._autosend[sid]  # from here on it can no longer be cancelled
            draft = self.draft(sid)
            if not (draft and draft["version"] == version and self.session(sid)["mode"] == "converse"):
                return
            if replying or self._readback_left(sid):
                # Never send over a reply being rewritten or read aloud: count down again after it.
                self._arm_autosend(sid, self._starts[sid])
                return
            await self._send_by_voice(sid, "countdown")
            self.publish(sid, self.state_message(sid))

    # speech out
    def voice_settings(self, session: dict) -> tuple[str, float, bool]:
        v = session["voice_settings"]
        enabled = session["mode"] != "dictate" and v.get("tts_enabled", True)
        return v.get("voice") or self.tts.default_voice, v.get("speed", 1.0), enabled

    def voice_gender(self, sid) -> str | None:
        """The gender of the voice this session speaks with, if the engine knows it."""
        voice = self.voice_settings(self.session(sid))[0]
        return next((v.gender for v in self.tts.voices() if v.id == voice), None)

    def synth(self, text: str, voice: str, speed: float) -> bytes:
        with self.tts_lock:
            return wav_bytes(self.tts.synth(text, voice, speed), self.tts.sample_rate)

    def _listening(self, sid) -> bool:
        return sid in self._owner and self.voice_settings(self.session(sid))[2]

    def cancel_speech(self, sid, speech_id):
        """`speech_cancel`: the rest of that one text is not synthesized. Unknown ids are ignored."""
        if self._speaking.get(speech_id) == sid:
            self._cancelled.add(speech_id)

    def _audio(self, sid, text: str, kind: str, ref: str | None = None, speech_id: str | None = None):
        """Speak `text`: a `speech` message announcing how many chunks it has, then one `audio`
        message per chunk with the same id, each sent as soon as it is synthesized. `ref` ties a
        reply's speech to the reply. Returns a coroutine that must be awaited or run as a task.

        A session's texts go out whole and in the order `_audio` was called. The place in line is
        taken here, at the call, not when the coroutine first runs: a task created earlier may
        start after a text that is awaited directly, and must still be spoken first."""
        before = self._speech_tail.get(sid)
        done = self._speech_tail[sid] = asyncio.get_running_loop().create_future()
        return self._speak(sid, text, kind, ref, speech_id or uuid.uuid4().hex, before, done)

    async def _speak(self, sid, text, kind, ref, speech_id, before: asyncio.Future | None, done: asyncio.Future):
        self._speaking[speech_id] = sid
        try:
            if before is not None:
                await asyncio.shield(before)
            session = self.session(sid)
            voice, speed, _ = self.voice_settings(session)
            if not text.strip() or not self._listening(sid):
                return
            chunks = self.config.tts_chunking.split(text)
            pause = session["voice_settings"].get("pause_ms", self.config.tts_pause_ms)
            about = {"id": speech_id, "kind": kind, "total": len(chunks), "pause_ms": pause,
                     "join_silence_ms": self.config.tts_join_silence_ms} | \
                ({"ref": ref} if ref else {})
            self.publish(sid, {"type": "speech", **about, "text": text})
            for seq, chunk in enumerate(chunks):
                if seq and not self._listening(sid):   # left, or turned speech off, mid-text
                    return
                if speech_id in self._cancelled:       # speech_cancel
                    return
                try:
                    wav = await asyncio.to_thread(self.synth, chunk, voice, speed)
                except Exception:
                    log.exception("tts failed")
                    self.publish(sid, {"type": "error", "message": "text to speech failed", "code": "tts-failed",
                                       "id": speech_id})
                    return
                if speech_id in self._cancelled:       # cancelled while this chunk was made
                    return
                self.publish(sid, {"type": "audio", **about, "wav_b64": base64.b64encode(wav).decode(),
                                   "sample_rate": self.tts.sample_rate, "seq": seq,
                                   "last": seq == len(chunks) - 1})
                # When the widget will have played this: after what is queued, plus the pause.
                gap = max(0, pause - self.config.tts_join_silence_ms) / 1000 if seq else 0
                queued = self._readback.get(sid, 0.0) + gap
                self._readback[sid] = max(queued, asyncio.get_running_loop().time()) + \
                    (len(wav) - 44) / 2 / self.tts.sample_rate
        finally:
            self._speaking.pop(speech_id, None)
            self._cancelled.discard(speech_id)
            done.set_result(None)
            if self._speech_tail.get(sid) is done:
                del self._speech_tail[sid]

    async def _notice(self, sid, text: str, ref: str | None = None):
        self.publish(sid, {"type": "say", "text": text, "kind": "notice"})
        await self._audio(sid, text, "notice", ref)

    def set_mode(self, sid, mode: str):
        s = self.session(sid)
        if mode not in MODES:
            raise ConversationError(400, f"unknown mode {mode!r}")
        if mode == "converse" and s["consumer"] not in self.plugins:
            raise ConversationError(409, "converse needs a plugin for this consumer")
        if sid in self._next_mode:  # a change is waiting for a turn: the latest choice is the one applied
            self._next_mode[sid] = mode
        elif self._composing.get(sid) and s["mode"] == "talk-through" and mode != "talk-through":
            # a turn under way writes the draft when it ends: closing it now would let that reopen it
            self._next_mode[sid] = mode
            self.spawn(self._change_after_turns(sid))
        else:
            self._change_mode(sid, mode)

    def _closes_draft(self, sid, mode: str) -> bool:
        """A draft made in talk-through does not go on into another mode, where it would be sent unseen."""
        return self.session(sid)["mode"] == "talk-through" and mode != "talk-through" \
            and bool(self.draft_text(sid).strip())

    def connected(self, sid):
        """A connection can now be told what a waiting mode change closes."""
        if sid in self._next_mode:
            self.spawn(self._change_after_turns(sid))

    async def _change_after_turns(self, sid):
        async with self._locks[sid]:  # first come, first served: behind every utterance already waiting
            self.apply_next_mode(sid)

    def apply_next_mode(self, sid):
        mode = self._next_mode.pop(sid, None)
        if mode:
            self._change_mode(sid, mode)

    def _change_mode(self, sid, mode: str):
        if self._closes_draft(sid, mode):
            self._finalize(sid)  # `final` before `state`: the host puts the words in its box
        self.store.update_session(sid, mode=mode, updated_at=int(self.clock()))
        if mode != "converse":
            self.cancel_autosend(sid, "tap")
        self.publish(sid, self.state_message(sid))

    def set_voice(self, sid, change: dict) -> dict:
        """Check every value first, then store them all, or none (contract 11.5). Returns the
        `voice_settings` confirmation, which the caller publishes."""
        settings = dict(self.session(sid)["voice_settings"])

        def rejected(message):
            return ConversationError(400, message, "setting-rejected")

        voice, speed = change.get("voice"), change.get("speed")
        if voice is not None:
            if voice not in {v.id for v in self.tts.voices()}:
                raise rejected("unknown voice")
            settings["voice"] = voice
        if speed is not None:
            if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not SPEED[0] <= speed <= SPEED[1]:
                raise rejected(f"speed must be between {SPEED[0]} and {SPEED[1]}")
            settings["speed"] = float(speed)
        if change.get("autosend_ms") is not None:
            ms = change["autosend_ms"]
            if type(ms) is not int or not AUTOSEND_MS[0] <= ms <= AUTOSEND_MS[1]:
                raise rejected(f"autosend_ms must be a whole number {AUTOSEND_MS[0]}..{AUTOSEND_MS[1]}")
            settings["autosend_ms"] = ms
        for key in ("tts_enabled", "barge", "handsfree", "autosend"):
            if change.get(key) is not None:
                if not isinstance(change[key], bool):
                    raise rejected(f"{key} must be true or false")
                settings[key] = change[key]
        if change.get("pause_ms") is not None:
            try:
                settings["pause_ms"] = pause_ms(change["pause_ms"])
            except ValueError as e:
                raise rejected(str(e)) from None
        settings.update(tts_engine=self.tts.id, tts_model=self.tts.model)
        self.store.update_session(sid, voice_settings=settings)
        if settings.get("autosend") is False:
            self.cancel_autosend(sid, "tap")
        return self.settings_message(sid, saved=True)

    # plugin context and the claude process
    async def context(self, sid) -> Context:
        s = self.session(sid)
        plugin = self.plugins.get(s["consumer"])
        if plugin is None:
            return Context()
        key = (s["consumer"], s["target"])
        cached = self._contexts.get(key)
        if cached and self.clock() < cached[0]:
            return cached[1]
        try:
            ctx, ttl = await plugin.context(s["target"]), CONTEXT_TTL
        except PluginError as e:
            log.warning("%s", e)
            ctx, ttl = Context(), 30
        self._contexts[key] = (self.clock() + ttl, ctx)
        return ctx

    async def boost(self, sid) -> list[str]:
        return [] if self.session(sid)["mode"] == "dictate" else (await self.context(sid)).boost

    async def _agent(self, sid) -> Agent:
        """The session's claude process, (re)started if it is gone or no longer fits the mode."""
        async with self._agent_locks[sid]:
            s = self.session(sid)
            with_tools = s["mode"] == "converse"
            key = (with_tools, s["profile"])
            agent = self._agents.get(sid)
            if agent and agent.process.alive and agent.key == key:
                agent.used = self.clock()
                return agent
            await self._close_agent(sid)
            command, env, tools, profile_used = ["claude"], {}, None, None
            plugin = self.plugins.get(s["consumer"])
            if plugin:
                runner = await plugin.resolve_runner(s["provider"], s["profile"], s["target"], s["owner"])
                command, env, profile_used = runner.command, runner.env, runner.profile_used
                tools = runner.tools if with_tools else None
            elif with_tools:
                raise ConversationError(409, "converse needs a plugin for this consumer")
            context = await self.context(sid)
            agent_id, started = s["agent_session_id"], bool(s["agent_started"])
            if started and s["agent_prompt"] != prompt.version():
                agent_id, started = None, False  # only the model's memory is new: draft and turns are ours
            agent_id = agent_id or str(uuid.uuid4())
            process = ClaudeProcess(command, env, system_prompt=prompt.system_prompt(context.system_prompt),
                                    session_id=agent_id, resume=started, tools=tools,
                                    model=self.config.claude_model, cwd=self.config.data_dir / "claude-cwd")
            await process.start()
            self.store.update_session(sid, agent_session_id=agent_id, agent_started=int(started),
                                      agent_prompt=prompt.version(), profile_used=profile_used)
            agent = self._agents[sid] = Agent(process, key, self.clock())
            return agent

    async def _close_agent(self, sid):
        agent = self._agents.pop(sid, None)
        if agent:
            await agent.process.close()

    async def prewarm(self, sid):
        """Start claude while the user is still talking."""
        if self.session(sid)["mode"] == "dictate" or self._locks[sid].locked():
            return
        try:
            await self._agent(sid)
        except (DriverError, PluginError, ConversationError) as e:
            log.warning("prewarm: %s", e)

    async def _ask(self, sid, content: str, on_say=None) -> str:
        agent = await self._agent(sid)
        said = []

        def heard(text):
            said.append(text)
            if on_say:
                on_say(text)

        try:
            result = await agent.process.ask(content, heard)
        except DriverError as e:
            await self._close_agent(sid)
            if not (isinstance(e, DriverExited) and agent.process.resumed and agent.process.turns == 0
                    and not said):
                raise
            # The old conversation cannot be resumed (purged, other account): start a new one.
            self.store.update_session(sid, agent_session_id=None, agent_started=0)
            agent = await self._agent(sid)
            result = await agent.process.ask(content, heard)
        agent.used = self.clock()
        self.store.update_session(sid, agent_started=1)
        return result

    # what the user does
    async def utterance(self, sid, text: str):
        """One finished utterance. `state` is always the last message of the turn."""
        started = self._starts[sid]  # read before waiting: a later start supersedes this turn
        self._composing[sid] = self._composing.get(sid, 0) + 1
        try:
            await self._turn(sid, text, started)
        finally:
            self._composing[sid] -= 1
            if not self._composing[sid]:
                del self._composing[sid]

    async def _turn(self, sid, text: str, started: int):
        async with self._locks[sid]:
            try:
                await self._utterance(sid, text.strip(), started)
            except (ConversationError, DriverError, PluginError) as e:
                log.warning("turn failed: %s", e)
                self.publish(sid, {"type": "error", "message": str(e)})
            except Exception:
                log.exception("turn failed")
                self.publish(sid, {"type": "error", "message": "internal error"})
            self.publish(sid, self.state_message(sid))

    async def _utterance(self, sid, text: str, started: int):
        mode = self.session(sid)["mode"]
        self.publish(sid, {"type": "user_final", "text": text})
        if not text:
            return
        current = self.draft(sid)
        before = current["text"] if current else ""
        self.store.add_turn(sid, "user_speech", text, self.clock(),
                            draft_version=current["version"] if current else None, engine=self.stt.id)
        if mode == "dictate":
            self._set_draft(sid, f"{before} {text}".strip())
            return
        interrupted = sid in self._interrupted
        self._interrupted.discard(sid)
        if interrupted and mode == "converse" and self.effective_settings(sid)["autosend"] \
                and (commands.is_cancel_word(text) or commands.is_hold_back(text)):
            return  # it only stops the countdown: not part of the draft, nothing to ask the model
        speaking: list[asyncio.Task] = []

        def say(words):
            self.publish(sid, {"type": "say", "text": words, "kind": "voice"})
            speaking.append(asyncio.create_task(self._audio(sid, words, "voice")))

        try:
            turn = prompt.parse_user_turn(await self._ask(sid, prompt.user_speech(mode, before, text), say))
            if not speaking:
                say(turn.say)
            self.store.add_turn(sid, "voice", turn.say, self.clock(), engine=self.tts.id)
            send, draft = turn.send, turn.draft
            closing = send or turn.final
            # A turn that closes the draft must not also empty it.
            if draft is not None and draft != before and not (closing and not draft.strip()):
                self._set_draft(sid, draft)
            # The mode may have been switched while claude was thinking: both must agree.
            now_mode = self.session(sid)["mode"]
            if mode == now_mode == "converse" and send:
                await asyncio.gather(*speaking)
                await self._send_by_voice(sid, "model")
            elif mode == now_mode == "talk-through" and closing:
                if self.draft_text(sid).strip():
                    self._finalize(sid)
                else:
                    await self._notice(sid, NOTHING)
            elif mode == now_mode == "converse" and turn.arm and turn.draft is not None \
                    and not commands.holds_back_send(text):  # "don't send yet" never leads to a send
                await asyncio.gather(*speaking)
                self._arm_autosend(sid, started)
        finally:
            await asyncio.gather(*speaking)

    def _set_draft(self, sid, text: str):
        self.cancel_autosend(sid, "draft")
        version = self.store.set_draft(sid, text, self.clock())
        self.publish(sid, {"type": "draft", "version": version, "text": text})

    async def _send_by_voice(self, sid, cause: str):
        try:
            await self._deliver(sid, cause)
        except ConversationError as e:
            if e.status == 409:
                await self._notice(sid, NOTHING)
                return
            self.publish(sid, {"type": "error", "message": str(e)})
            await self._notice(sid, SEND_FAILED)

    async def _deliver(self, sid, cause: str) -> dict:
        """The only place a plugin is asked to send. Reached from the user's speech, a countdown or
        the Send button; `cause` says which, for the log."""
        s = self.session(sid)
        text = self.draft_text(sid)
        if s["mode"] != "converse":
            raise ConversationError(409, "send is only available in converse mode")
        if not text.strip():
            raise ConversationError(409, "there is no draft to send")
        self.cancel_autosend(sid, "draft")  # sent another way first
        plugin = self.plugins[s["consumer"]]
        ref = f"mv-{uuid.uuid4().hex}"
        version = self.store.mark_sent(sid, ref, s["consumer"], self.clock())
        try:
            held = await plugin.deliver(s["target"], text, s["owner"], sid, ref)
        except BaseException as e:
            self.store.unsend(sid, ref)
            if isinstance(e, PluginError):
                raise ConversationError(502, str(e)) from None
            raise
        if held:
            self.store.mark_held(ref)
        log.info("sent ref=%s cause=%s", ref, cause)  # never the text, the draft or the target
        self.store.add_turn(sid, "sent", text, self.clock(), draft_version=version)
        sent = {"ref": ref, "draft_version": version}
        self.publish(sid, {"type": "sent", **sent})
        await self._notice(sid, HELD if held else SENT)
        return sent

    async def send(self, sid) -> dict:
        async with self._locks[sid]:
            sent = await self._deliver(sid, "button")
            self.publish(sid, self.state_message(sid))
            return sent

    def _finalize(self, sid) -> str:
        text = self.draft_text(sid)
        if not text.strip():
            raise ConversationError(409, "there is no draft")
        self.store.finalize(sid, self.clock())
        self.publish(sid, {"type": "final", "text": text})
        return text

    async def final(self, sid) -> dict:
        async with self._locks[sid]:
            if self.session(sid)["mode"] == "converse":
                raise ConversationError(409, "final is for dictate and talk-through")
            text = self._finalize(sid)
            self.publish(sid, self.state_message(sid))
            return {"text": text}

    # what the target does
    async def reply(self, sid, ref: str, raw: str | None, source: str, undelivered: bool = False):
        """Speak a target's reply. The reply is untrusted: this path can only produce words. It
        never reads or writes the draft and cannot reach `_deliver`. It does not stop a countdown,
        but one that ends meanwhile waits and starts again (`_autosend_after`)."""
        self._replying[sid] = self._replying.get(sid, 0) + 1
        try:
            async with self._locks[sid]:
                await self._reply(sid, ref, raw, source, undelivered)
        finally:
            self._replying[sid] -= 1
            if not self._replying[sid]:
                del self._replying[sid]

    async def _reply(self, sid, ref: str, raw: str | None, source: str, undelivered: bool):
        mode = self.session(sid)["mode"]
        spoken, kind = None, "reply"
        if mode != "dictate":
            if not raw:
                spoken, kind = UNDELIVERED if undelivered else NO_TEXT, "notice"
            else:
                try:
                    asked = prompt.target_reply(raw, self.voice_gender(sid))
                    spoken = prompt.parse_reply_turn(await self._ask(sid, asked))
                except (DriverError, PluginError, ConversationError) as e:
                    log.warning("reply rewrite failed: %s", e)
                    self.publish(sid, {"type": "error", "message": str(e)})
        speech_id = uuid.uuid4().hex if spoken else None  # named in `reply`, so it can be replayed
        if spoken:
            self.store.add_turn(sid, "reply_spoken", spoken, self.clock(), engine=self.tts.id)
            self.publish(sid, {"type": "say", "text": spoken, "kind": kind})
        self.publish(sid, {"type": "reply", "ref": ref, "raw": raw, "spoken": spoken, "source": source} |
                     ({"id": speech_id} if speech_id else {}))
        if spoken:
            await self._audio(sid, spoken, kind, ref, speech_id)
        elif mode != "dictate":
            await self._notice(sid, NOT_SUMMARISED, ref)
        self.publish(sid, self.state_message(sid))
