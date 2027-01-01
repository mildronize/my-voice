"""A model conversation copies its own earlier answers, so one started under another system prompt
is not resumed (contract 11.5). What my-voice itself stores stays."""
import json
import sqlite3
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from my_voice import prompt
from my_voice.app import create_app
from my_voice.config import load_config
from my_voice.store import Store

from conftest import ORIGIN, Voice, new_session


@contextmanager
def server(world, mode="talk-through"):
    """One run of the server on the world's database, with a widget connected."""
    with TestClient(create_app(load_config(world.config_path))) as client:
        sid, token, _ = new_session(client, mode=mode)
        with client.websocket_connect(f"/v1/sessions/{sid}/stream", headers={"origin": ORIGIN}) as ws:
            ws.send_json({"type": "auth", "token": token})
            v = Voice(ws)
            v.until("state")
            yield v


def conversations(world):
    """(flag, id) of every claude process started, in order."""
    return [next((a, s["argv"][i + 1]) for i, a in enumerate(s["argv"]) if a in ("--resume", "--session-id"))
            for s in world.claude("start")]


def last_turn(world):
    return world.claude("turn")[-1]["payload"]


def speak(world, text, mode="talk-through"):
    with server(world, mode) as v:
        v.say_utterance(text)


def test_an_unchanged_prompt_resumes_the_conversation(world):
    speak(world, "one")
    speak(world, "two")
    (first, a), (second, b) = conversations(world)
    assert (first, second) == ("--session-id", "--resume") and a == b


def test_a_changed_prompt_starts_a_new_conversation_and_keeps_the_draft(world, monkeypatch):
    speak(world, "one")
    monkeypatch.setattr(prompt, "SYSTEM", prompt.SYSTEM + "\nA new rule.")
    speak(world, "two")
    (_, a), (flag, b) = conversations(world)
    assert flag == "--session-id" and b != a
    assert last_turn(world)["current_draft"] == "one"  # the new conversation is told the draft
    speak(world, "three")
    assert conversations(world)[-1] == ("--resume", b)
    assert last_turn(world)["current_draft"] == "one two"


def test_a_failing_plugin_context_does_not_start_a_new_conversation(world):
    speak(world, "one")
    (world.plugin_dir / "fail-context").write_text("x")
    speak(world, "two")
    assert conversations(world)[-1][0] == "--resume"


def drop_column(db):
    if "agent_prompt" in [c[1] for c in db.execute("PRAGMA table_info(sessions)")]:
        db.execute("ALTER TABLE sessions DROP COLUMN agent_prompt")


def old_database(world):
    """The database as it was before the column: rows of a session with a conversation and a draft."""
    db = sqlite3.connect(world.root / "data" / "my-voice.db")
    drop_column(db)
    db.commit()
    db.close()


def test_a_session_from_before_gets_one_new_conversation(world):
    speak(world, "one")
    old_database(world)
    speak(world, "two")
    speak(world, "three")
    (_, a), (flag, b), third = conversations(world)
    assert flag == "--session-id" and b != a
    assert third == ("--resume", b)
    assert last_turn(world)["current_draft"] == "one two"


def test_the_column_is_added_without_losing_rows(tmp_path):
    path = tmp_path / "db"
    old = Store(path)
    sid = old.open_session(owner="o", consumer="c", target="t", now=1)["id"]
    old.update_session(sid, agent_session_id="abc", agent_started=1)
    old.set_draft(sid, "words", 2)
    drop_column(old.db)
    old.close()
    new = Store(path)
    row = new.get_session(sid)
    assert (row["agent_session_id"], row["agent_started"], row["agent_prompt"]) == ("abc", 1, None)
    assert new.current_draft(sid)["text"] == "words"
    new.close()
    Store(path).close()  # opening it again is fine
