"""A draft left open in one mode must not go out unseen in another."""
import time

import pytest
from conftest import bearer, new_session, of


def change_mode(v, mode):
    """Everything the change published, up to and including `state`."""
    v.ws.send_json({"type": "set_mode", "mode": mode})
    got = []
    while True:
        m = v.ws.receive_json()
        v.seen.append(m)
        got.append(m)
        if m["type"] == "state" and m["mode"] == mode:
            return got


def draft_of(client, sid, token):
    d = client.get(f"/v1/sessions/{sid}", headers=bearer(token)).json()["draft"]
    return d and d["text"]


@pytest.mark.parametrize("to", ["converse", "dictate"])
def test_leaving_talk_through_closes_the_draft_as_final_before_the_state(client, connect, to):
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as v:
        v.say_utterance("move the meeting")
        got = change_mode(v, to)
    assert [m["type"] for m in got if m["type"] in ("final", "state")] == ["final", "state"]
    assert of(got, "final") == [{"type": "final", "text": "move the meeting"}]
    assert got[-1]["state"] == "idle" and draft_of(client, sid, token) is None


def test_converse_after_talk_through_sends_only_the_new_words(client, connect, world):
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as v:
        v.say_utterance("move the meeting")
        change_mode(v, "converse")
        v.say_utterance("three plus four")
        v.say_utterance("send it")
    assert [c["args"]["text"] for c in world.calls("deliver")] == ["three plus four"]


def test_a_talk_through_with_no_draft_gives_no_final(client, connect):
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as v:
        assert not of(change_mode(v, "converse"), "final")


def test_the_same_mode_again_changes_nothing(client, connect):
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as v:
        v.say_utterance("still writing")
        got = change_mode(v, "talk-through")
    assert not of(got, "final") and draft_of(client, sid, token) == "still writing"


@pytest.mark.parametrize("frm,to", [("converse", "talk-through"), ("converse", "dictate"),
                                    ("dictate", "converse"), ("dictate", "talk-through")])
def test_other_changes_keep_the_draft_open(client, connect, world, frm, to):
    """Today's behaviour, unchanged: only leaving talk-through closes a draft."""
    sid, token, _ = new_session(client, mode=frm)
    with connect(sid, token) as v:
        v.say_utterance("keep me")
        got = change_mode(v, to)
    assert not of(got, "final") and got[-1]["state"] == "drafting"
    assert draft_of(client, sid, token) == "keep me" and world.calls("deliver") == []


def test_a_new_connection_sees_the_open_draft_and_closes_it_by_changing_mode(client, connect):
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as v:
        v.say_utterance("from before")
    with connect(sid, token) as v:
        assert v.ready["draft"]["text"] == "from before"
        assert of(change_mode(v, "converse"), "final") == [{"type": "final", "text": "from before"}]


def test_a_mode_given_when_the_session_is_opened_closes_it_in_front_of_the_new_connection(client, connect, world):
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as v:
        v.say_utterance("from before")
    sid, token, _ = new_session(client, mode="converse")
    with connect(sid, token) as v:
        change_mode(v, "converse")  # the same mode again: whatever the opening published has arrived by now
        assert of(v.seen, "final") == [{"type": "final", "text": "from before"}]
        v.say_utterance("new words")
        v.say_utterance("send it")
    assert [c["args"]["text"] for c in world.calls("deliver")] == ["new words"]


def test_a_change_while_a_turn_is_thinking_waits_for_it(client, connect, world):
    """Or the turn would write a new draft after the old one was closed, and Converse would send it."""
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as v:
        v.say_utterance("first")
        v.ws.send_json({"type": "utterance_start"})
        v.ws.send_bytes(b"slow:1.0")
        v.ws.send_json({"type": "utterance_end"})
        v.until("user_final")
        time.sleep(0.2)
        got = change_mode(v, "converse")
        assert of(got, "final") == [{"type": "final", "text": "first slow:1.0"}]
        v.say_utterance("new words")
        v.say_utterance("send it")
    assert [c["args"]["text"] for c in world.calls("deliver")] == ["new words"]


def test_going_back_before_the_turn_ends_closes_nothing(client, connect):
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as v:
        v.ws.send_json({"type": "utterance_start"})
        v.ws.send_bytes(b"slow:1.0")
        v.ws.send_json({"type": "utterance_end"})
        v.until("user_final")
        v.ws.send_json({"type": "set_mode", "mode": "converse"})
        v.ws.send_json({"type": "set_mode", "mode": "talk-through"})
        v.until("state", mode="talk-through")
        time.sleep(0.3)
        got = change_mode(v, "talk-through")
    assert not of(v.seen, "final") and got[-1]["state"] == "drafting"
