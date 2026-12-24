"""Converse with `autosend` on (contract section 11.5): the draft is sent after a countdown that any
speech, cancel word, draft change or tap stops."""
import time

import pytest
from conftest import World, bearer, new_session, of
from test_events import drain_reply, post_event, reply, send_one

MS = 500


@pytest.fixture
def world(tmp_path, request):
    return World(tmp_path, "options = { seconds = %s }" % getattr(request, "param", 0.01))


def turn_on(v, ms=MS):
    v.until("voice_owner")
    v.ws.send_json({"type": "set_voice", "autosend": True, "autosend_ms": ms})
    v.until("voice_settings", saved=True)


def nothing_is_sent(client, sid, world, ms=MS):
    time.sleep(ms / 1000 + 0.6)
    # A send records its ref before the plugin is asked, so a slow plugin cannot hide it.
    assert client.app.state.core.store.pending_refs(sid) == 0
    assert world.calls("deliver") == []


def test_autosend_is_off_by_default(client, connect, world):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        settings = v.until("voice_settings")["voice_settings"]
        turn = v.say_utterance("hello")
        nothing_is_sent(client, sid, world, 1500)
    assert settings["autosend"] is False and settings["autosend_ms"] == 1500
    assert not of(turn, "autosend")


def test_the_draft_is_sent_once_when_the_countdown_ends(client, connect, world):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn_on(v)
        turn = v.say_utterance("restart it")
        (armed,) = of(turn, "autosend")
        began = time.monotonic()
        sent = v.until("sent")
        took = time.monotonic() - began
        assert v.until("state")["state"] == "awaiting_reply"
    assert armed["draft_version"] == sent["draft_version"] == 1 and MS <= armed["in_ms"] < MS + 200
    assert took >= MS / 1000 - 0.1
    assert [c["args"]["text"] for c in world.calls("deliver")] == ["restart it"]


@pytest.mark.parametrize("bad", [{"autosend": "yes"}, {"autosend_ms": 499}, {"autosend_ms": 5001},
                                 {"autosend_ms": 1500.5}, {"autosend_ms": True}, {"autosend_ms": "1500"}])
def test_bad_autosend_settings_are_refused(client, connect, bad):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        v.until("voice_owner")
        v.ws.send_json({"type": "set_voice", **bad})
        assert v.until("error")["code"] == "setting-rejected"


@pytest.mark.parametrize("ms", [500, 5000])
def test_the_ends_of_the_range_are_accepted(client, connect, ms):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn_on(v, ms)


def test_speaking_again_stops_the_countdown_and_the_new_draft_gets_its_own(client, connect, world):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn_on(v, 1000)
        v.say_utterance("one")
        v.ws.send_json({"type": "utterance_start"})
        assert v.until("autosend_cancel") == {"type": "autosend_cancel", "reason": "speech"}
        nothing_is_sent(client, sid, world, 1000)
        turn = v.say_utterance("two")        # its own utterance_start: nothing left to cancel
        assert of(turn, "autosend")[0]["draft_version"] == 2
        v.until("sent")
    assert [c["args"]["text"] for c in world.calls("deliver")] == ["one two"]


@pytest.mark.parametrize("word", ["ยกเลิก", "เดี๋ยวก่อนครับ", "cancel", "Wait."])
def test_a_cancel_word_stops_it_and_stays_out_of_the_draft(client, connect, world, word):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn_on(v, 1000)
        v.say_utterance("keep this")
        turn = v.say_utterance(word)
        nothing_is_sent(client, sid, world, 1000)
    assert not of(turn, "draft") and not of(turn, "autosend") and not of(turn, "say")
    assert [t["payload"]["text"] for t in world.claude("turn")] == ["keep this"]
    assert client.get(f"/v1/sessions/{sid}", headers=bearer(token)).json()["draft"]["text"] == "keep this"


@pytest.mark.parametrize("word", ["อย่าเพิ่งส่ง", "ยังไม่ส่งนะครับ", "don't send it yet", "Not yet.",
                                  "อย่าเพิ่งนะ", "hold on"])
def test_a_hold_back_stops_it_for_good_and_stays_out_of_the_draft(client, connect, world, word):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn_on(v, 1000)
        v.say_utterance("keep this")
        turn = v.say_utterance(word)
        nothing_is_sent(client, sid, world, 1000)
    assert not of(turn, "draft") and not of(turn, "autosend") and not of(turn, "say")
    assert [t["payload"]["text"] for t in world.claude("turn")] == ["keep this"]
    assert client.get(f"/v1/sessions/{sid}", headers=bearer(token)).json()["draft"]["text"] == "keep this"


@pytest.mark.parametrize("text", ["restart the db, อย่าเพิ่งส่งนะ", "add the logs but don't send it yet"])
def test_a_turn_that_holds_back_starts_no_countdown(client, connect, world, text):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn_on(v)
        turn = v.say_utterance(text)
        nothing_is_sent(client, sid, world)
    assert of(turn, "draft")[0]["text"] == text and not of(turn, "autosend")


def test_a_hold_back_inside_a_sentence_over_a_countdown_starts_no_new_one(client, connect, world):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn_on(v, 1000)
        v.say_utterance("restart the db")
        turn = v.say_utterance("and the cache, but not yet")
        nothing_is_sent(client, sid, world, 1000)
    assert of(turn, "draft")[0]["text"] == "restart the db and the cache, but not yet"
    assert not of(turn, "autosend")


def test_a_cancel_word_inside_a_sentence_is_ordinary_speech(client, connect, world):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn_on(v, 5000)
        v.say_utterance("deploy")
        turn = v.say_utterance("wait for the build")
    assert of(turn, "draft")[0]["text"] == "deploy wait for the build" and of(turn, "autosend")


def test_a_cancel_word_with_no_countdown_is_ordinary_speech(client, connect, world):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn_on(v, 5000)
        assert of(v.say_utterance("wait"), "draft")[0]["text"] == "wait"


def test_a_tap_cancels(client, connect, world):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn_on(v)
        v.say_utterance("hello")
        v.ws.send_json({"type": "autosend_cancel"})
        assert v.until("autosend_cancel")["reason"] == "tap"
        nothing_is_sent(client, sid, world)


@pytest.mark.parametrize("change", [{"type": "set_voice", "autosend": False},
                                    {"type": "set_mode", "mode": "talk-through"}])
def test_turning_it_off_or_leaving_converse_cancels(client, connect, world, change):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn_on(v)
        v.say_utterance("hello")
        v.ws.send_json(change)
        v.until("autosend_cancel")
        nothing_is_sent(client, sid, world)


def test_leaving_cancels(client, connect, world):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn_on(v)
        v.say_utterance("hello")
    nothing_is_sent(client, sid, world)


def test_the_send_button_cancels_and_sends_once(client, connect, world):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn_on(v)
        v.say_utterance("hello")
        assert client.post(f"/v1/sessions/{sid}/send", headers=bearer(token)).status_code == 200
        assert v.until("autosend_cancel")["reason"] == "draft"
        time.sleep(1.1)
    assert len(world.calls("deliver")) == 1


def test_a_spoken_send_needs_no_countdown(client, connect, world):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn_on(v)
        v.say_utterance("hello")
        turn = v.say_utterance("send it")
        time.sleep(1.1)
    assert of(turn, "sent") and not of(turn, "autosend") and len(world.calls("deliver")) == 1


def test_speech_that_starts_while_a_turn_is_processed_stops_the_countdown_too(client, connect, world):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn_on(v)
        v.ws.send_json({"type": "utterance_start"})
        v.ws.send_bytes(b"slow:1:" + b"x")
        v.ws.send_json({"type": "utterance_end"})
        v.until("user_final")
        v.ws.send_json({"type": "utterance_start"})       # before the first turn is done
        v.until("state")
        nothing_is_sent(client, sid, world)
        v.ws.send_bytes(b"wait")
        v.ws.send_json({"type": "utterance_end"})
        v.until("user_final")
        v.until("state")
        nothing_is_sent(client, sid, world)
    assert not of(v.seen, "autosend") and len(world.claude("turn")) == 1


def test_unreadable_model_output_starts_no_countdown(client, connect, world):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn_on(v)
        v.say_utterance("hello")
        turn = v.say_utterance("garbage")
        nothing_is_sent(client, sid, world)
    assert not of(turn, "autosend")


def test_a_reply_never_starts_a_countdown(client, connect, world):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn_on(v, 5000)
        v.say_utterance("first")
        v.say_utterance("send it")
        ref = world.calls("deliver")[0]["args"]["ref"]
        v.say_utterance("a new draft")                   # something a countdown could send
        v.ws.send_json({"type": "autosend_cancel"})
        v.until("autosend_cancel")
        v.ws.send_json({"type": "set_voice", "autosend_ms": MS})
        v.until("voice_settings", saved=True)
        post_event(client, reply(ref))
        drain_reply(v)
        time.sleep(MS / 1000 + 0.6)
    assert client.app.state.core.store.pending_refs(sid) == 0      # the one send was answered
    draft = client.get(f"/v1/sessions/{sid}", headers=bearer(token)).json()["draft"]
    assert draft["text"] == "a new draft" and len(world.calls("deliver")) == 1


@pytest.mark.parametrize("world", [1.0], indirect=True)
def test_the_countdown_starts_after_the_read_back(client, connect, world):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn_on(v)
        (armed,) = of(v.say_utterance("hello"), "autosend")     # the read-back is one second long
        v.ws.send_json({"type": "autosend_cancel"})
    assert MS + 700 <= armed["in_ms"] <= MS + 1000
