"""SQLite: sessions, drafts (every version), turns, sent refs and widget tokens.

A "draft" is a chain of versions sharing `draft_no`; it stays open until it is sent or
finalised. Audio is never stored."""
import json
import os
import sqlite3
import threading
import uuid
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(
  id TEXT PRIMARY KEY, owner TEXT NOT NULL, consumer TEXT NOT NULL, target TEXT NOT NULL,
  mode TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'idle',
  provider TEXT NOT NULL DEFAULT 'claude-code', profile TEXT, alias TEXT, account_id TEXT,
  agent_session_id TEXT, agent_started INTEGER NOT NULL DEFAULT 0, profile_used TEXT, agent_prompt TEXT,
  voice_settings TEXT NOT NULL DEFAULT '{}', stt TEXT NOT NULL DEFAULT '{}',
  created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, expires_at INTEGER,
  UNIQUE(owner, consumer, target));
CREATE TABLE IF NOT EXISTS drafts(
  id INTEGER PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  draft_no INTEGER NOT NULL, version INTEGER NOT NULL, text TEXT NOT NULL,
  created_at INTEGER NOT NULL, sent_at INTEGER, finalized_at INTEGER, delivery_ref TEXT);
CREATE TABLE IF NOT EXISTS turns(
  id INTEGER PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  kind TEXT NOT NULL CHECK(kind IN ('user_speech','voice','sent','reply_raw','reply_spoken')),
  text TEXT NOT NULL, ts INTEGER NOT NULL, draft_version INTEGER, engine TEXT);
CREATE TABLE IF NOT EXISTS refs(
  ref TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  consumer TEXT NOT NULL, draft_version INTEGER NOT NULL, created_at INTEGER NOT NULL, replied_at INTEGER);
CREATE TABLE IF NOT EXISTS held_refs(
  ref TEXT PRIMARY KEY REFERENCES refs(ref) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS tokens(
  hash TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  expires_at INTEGER NOT NULL);
"""
SESSION_PUBLIC = ("id", "owner", "consumer", "target", "mode", "state", "provider", "profile",
                  "alias", "account_id", "created_at", "updated_at")
SESSION_MUTABLE = {"mode", "state", "profile", "alias", "account_id", "agent_session_id",
                   "agent_started", "agent_prompt", "profile_used", "voice_settings", "stt", "expires_at", "updated_at"}


class Store:
    def __init__(self, path: Path):
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        if "agent_prompt" not in [c["name"] for c in self.db.execute("PRAGMA table_info(sessions)")]:
            self.db.execute("ALTER TABLE sessions ADD COLUMN agent_prompt TEXT")  # a database from before it

    def close(self):
        self.db.close()

    def _all(self, sql, *args):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def _one(self, sql, *args):
        rows = self._all(sql, *args)
        return rows[0] if rows else None

    def _tx(self, fn):
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                out = fn()
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            self.db.execute("COMMIT")
            return out

    # sessions
    def open_session(self, *, owner, consumer, target, now, mode=None, provider="claude-code",
                     profile=None, alias=None, account_id=None) -> dict:
        """The one session of owner+consumer+target, created if missing."""
        def tx():
            row = self.db.execute("SELECT id FROM sessions WHERE owner=? AND consumer=? AND target=?",
                                  (owner, consumer, target)).fetchone()
            if row is None:
                sid = uuid.uuid4().hex
                self.db.execute(
                    "INSERT INTO sessions(id,owner,consumer,target,mode,provider,profile,alias,account_id,"
                    "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (sid, owner, consumer, target, mode or "dictate", provider, profile, alias,
                     account_id, int(now), int(now)))
                return sid
            sid = row["id"]
            given = {"mode": mode, "profile": profile, "alias": alias, "account_id": account_id}
            self._update(sid, updated_at=int(now), **{k: v for k, v in given.items() if v is not None})
            return sid
        return self.get_session(self._tx(tx))

    def find_session(self, owner, consumer, target) -> dict | None:
        return self._one("SELECT * FROM sessions WHERE owner=? AND consumer=? AND target=?", owner, consumer, target)

    def get_session(self, sid) -> dict | None:
        row = self._one("SELECT * FROM sessions WHERE id=?", sid)
        if row:
            row["voice_settings"] = json.loads(row["voice_settings"])
            row["stt"] = json.loads(row["stt"])
        return row

    def _update(self, sid, **fields):
        assert set(fields) <= SESSION_MUTABLE
        for key in ("voice_settings", "stt"):
            if key in fields:
                fields[key] = json.dumps(fields[key])
        if fields:
            columns = ",".join(f"{k}=?" for k in fields)
            self.db.execute(f"UPDATE sessions SET {columns} WHERE id=?", (*fields.values(), sid))

    def update_session(self, sid, **fields):
        with self.lock:
            self._update(sid, **fields)

    # drafts
    def current_draft(self, sid) -> dict | None:
        """The open draft: the newest version, unless it was sent or finalised."""
        row = self._one("SELECT * FROM drafts WHERE session_id=? ORDER BY version DESC LIMIT 1", sid)
        if row is None or row["sent_at"] is not None or row["finalized_at"] is not None:
            return None
        return row

    def set_draft(self, sid, text, now) -> int:
        def tx():
            last = self.db.execute("SELECT * FROM drafts WHERE session_id=? ORDER BY version DESC LIMIT 1",
                                   (sid,)).fetchone()
            version = last["version"] + 1 if last else 1
            if last is None:
                draft_no = 1
            else:
                closed = last["sent_at"] is not None or last["finalized_at"] is not None
                draft_no = last["draft_no"] + 1 if closed else last["draft_no"]
            self.db.execute("INSERT INTO drafts(session_id,draft_no,version,text,created_at) VALUES(?,?,?,?,?)",
                            (sid, draft_no, version, text, int(now)))
            self._update(sid, updated_at=int(now))
            return version
        return self._tx(tx)

    def draft_texts(self, sid) -> list[str]:
        return [r["text"] for r in self._all("SELECT text FROM drafts WHERE session_id=? ORDER BY version", sid)]

    def finalize(self, sid, now):
        draft = self.current_draft(sid)
        if draft:
            with self.lock:
                self.db.execute("UPDATE drafts SET finalized_at=? WHERE id=?", (int(now), draft["id"]))
                self._update(sid, updated_at=int(now))

    # sending and replies
    def mark_sent(self, sid, ref, consumer, now) -> int:
        """Record the ref and close the open draft, before the plugin is asked to deliver:
        the reply may arrive before `deliver` returns."""
        def tx():
            draft = self.current_draft(sid)
            assert draft is not None
            self.db.execute("UPDATE drafts SET sent_at=?, delivery_ref=? WHERE id=?",
                            (int(now), ref, draft["id"]))
            self.db.execute("INSERT INTO refs(ref,session_id,consumer,draft_version,created_at) VALUES(?,?,?,?,?)",
                            (ref, sid, consumer, draft["version"], int(now)))
            self._update(sid, updated_at=int(now))
            return draft["version"]
        return self._tx(tx)

    def unsend(self, sid, ref):
        """Undo mark_sent after a failed delivery, unless a reply proves it did arrive."""
        def tx():
            gone = self.db.execute("DELETE FROM refs WHERE ref=? AND replied_at IS NULL", (ref,)).rowcount
            if gone:
                self.db.execute("UPDATE drafts SET sent_at=NULL, delivery_ref=NULL "
                                "WHERE session_id=? AND delivery_ref=?", (sid, ref))
        self._tx(tx)

    def get_ref(self, ref, consumer) -> dict | None:
        return self._one("SELECT * FROM refs WHERE ref=? AND consumer=?", ref, consumer)

    def claim_ref(self, ref, consumer, now) -> bool:
        """True for the first reply to a ref only."""
        with self.lock:
            return self.db.execute("UPDATE refs SET replied_at=? WHERE ref=? AND consumer=? AND replied_at IS NULL",
                                   (int(now), ref, consumer)).rowcount == 1

    def mark_held(self, ref):
        """The target said it keeps this message for later."""
        with self.lock:
            self.db.execute("INSERT OR IGNORE INTO held_refs(ref) SELECT ref FROM refs WHERE ref=?", (ref,))

    def pending_refs(self, sid) -> int:
        return self._one("SELECT COUNT(*) AS n FROM refs WHERE session_id=? AND replied_at IS NULL", sid)["n"]

    def awaited_refs(self, sid) -> int:
        """Pending refs the user waits on: not those the target keeps for later."""
        return self._one("SELECT COUNT(*) AS n FROM refs WHERE session_id=? AND replied_at IS NULL "
                         "AND ref NOT IN (SELECT ref FROM held_refs)", sid)["n"]

    # turns
    def add_turn(self, sid, kind, text, now, draft_version=None, engine=None):
        with self.lock:
            self.db.execute("INSERT INTO turns(session_id,kind,text,ts,draft_version,engine) VALUES(?,?,?,?,?,?)",
                            (sid, kind, text, int(now), draft_version, engine))
            self._update(sid, updated_at=int(now))

    def turns(self, sid, limit=100) -> list[dict]:
        rows = self._all("SELECT kind,text,ts,draft_version,engine FROM turns WHERE session_id=? "
                         "ORDER BY id DESC LIMIT ?", sid, limit)
        return rows[::-1]

    # tokens
    def add_token(self, token_hash, sid, expires_at):
        with self.lock:
            self.db.execute("INSERT INTO tokens(hash,session_id,expires_at) VALUES(?,?,?)",
                            (token_hash, sid, int(expires_at)))

    def token_session(self, token_hash, now) -> str | None:
        row = self._one("SELECT session_id FROM tokens WHERE hash=? AND expires_at>?", token_hash, now)
        return row["session_id"] if row else None

    # retention
    def purge(self, now, sent_before, unsent_before):
        def tx():
            self.db.execute("DELETE FROM tokens WHERE expires_at<=?", (now,))
            self.db.execute(
                "DELETE FROM drafts WHERE (session_id, draft_no) IN ("
                " SELECT session_id, draft_no FROM drafts GROUP BY session_id, draft_no HAVING"
                " CASE WHEN MAX(sent_at) IS NOT NULL THEN MAX(sent_at) < ?"
                " ELSE MAX(MAX(created_at), COALESCE(MAX(finalized_at), 0)) < ? END)",
                (sent_before, unsent_before))
            self.db.execute(
                "DELETE FROM sessions WHERE updated_at < ?"
                " AND NOT EXISTS (SELECT 1 FROM drafts d WHERE d.session_id=sessions.id)"
                " AND NOT EXISTS (SELECT 1 FROM refs r WHERE r.session_id=sessions.id AND r.replied_at IS NULL)",
                (unsent_before,))
        self._tx(tx)
