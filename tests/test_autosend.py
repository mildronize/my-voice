"""Converse with `autosend` on (contract section 11.5): the draft is sent after a countdown that any
speech, cancel word, draft change or tap stops."""
import base64
import logging
import time

import pytest
from conftest import World, bearer, new_session, of
from test_events import drain_reply, post_event, reply, send_one

from my_voice.prompt import parse_user_turn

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


# A crew reply during a countdown never cancels the countdown, and the draft is
# never sent while the reply is being rewritten or read aloud; then a fresh countdown starts.
def turn_on_after_a_send(client, v, ms=MS):
    """One draft sent by voice with auto-send off, then auto-send on: its ref, for a reply."""
    ref = send_one(v)
    v.ws.send_json({"type": "set_voice", "autosend": True, "autosend_ms": ms})
    v.until("voice_settings", saved=True)
    return ref


def until_any(v, *kinds):
    """Messages up to and including the first one of `kinds`, each with the time it arrived."""
    got = []
    while True:
        m = v.ws.receive_json()
        v.seen.append(m)
        got.append((time.monotonic(), m))
        if m["type"] in kinds:
            return got


def readback_end(start: float, timed) -> float:
    """When the reply's audio in `timed` ends if played back to back from `start`."""
    end = start
    for at, m in timed:
        if m["type"] == "audio" and m["kind"] == "reply":
            end = max(end, at) + (len(base64.b64decode(m["wav_b64"])) - 44) / 2 / m["sample_rate"]
    return end


def test_a_reply_during_a_countdown_does_not_cancel_it(client, connect, world):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        ref = turn_on_after_a_send(client, v, 1500)
        (armed,) = of(v.say_utterance("a new draft"), "autosend")
        post_event(client, reply(ref))
        timed = until_any(v, "sent", "autosend_cancel")
    got = [m for _, m in timed]
    assert of(got, "reply") and not of(got, "autosend_cancel") and not of(got, "autosend")
    assert of(got, "sent")[0]["draft_version"] == armed["draft_version"]
    assert [c["args"]["text"] for c in world.calls("deliver")] == ["restart the service", "a new draft"]


@pytest.mark.parametrize("world, raw", [(0.01, "slow:1.5 done"),     # still rewriting when it ends
                                        (1.0, "done, restarted")],   # still reading it aloud
                         indirect=["world"])
def test_a_countdown_that_ends_during_a_reply_waits_and_starts_again(client, connect, world, raw):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        ref = turn_on_after_a_send(client, v)
        (armed,) = of(v.say_utterance("a new draft"), "autosend")
        began = time.monotonic()
        post_event(client, reply(ref, raw))
        timed = until_any(v, "sent", "autosend_cancel")
    got = [m for _, m in timed]
    kinds = [m["type"] for m in got]
    assert not of(got, "autosend_cancel") and kinds.count("autosend") == 1
    assert kinds.index("reply") < kinds.index("autosend") < kinds.index("sent")
    again = of(got, "autosend")[0]
    assert again["draft_version"] == armed["draft_version"] and again["in_ms"] >= MS
    spoken = readback_end(began + (armed["in_ms"] - MS) / 1000, timed)
    sent_at = next(at for at, m in timed if m["type"] == "sent")
    assert sent_at >= spoken + MS / 1000 - 0.15          # the whole reply, then a full countdown
    assert [c["args"]["text"] for c in world.calls("deliver")] == ["restart the service", "a new draft"]


@pytest.mark.parametrize("stop, reason", [({"type": "utterance_start"}, "speech"),
                                          ({"type": "autosend_cancel"}, "tap"),
                                          ({"type": "set_mode", "mode": "talk-through"}, "tap")])
def test_the_countdown_started_again_after_a_reply_still_cancels(client, connect, world, stop, reason):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        ref = turn_on_after_a_send(client, v)
        v.say_utterance("a new draft")
        post_event(client, reply(ref, "slow:1.5 done"))
        assert until_any(v, "autosend", "sent", "autosend_cancel")[-1][1]["type"] == "autosend"
        v.ws.send_json(stop)
        assert v.until("autosend_cancel")["reason"] == reason
        time.sleep(MS / 1000 + 0.6)
    assert [c["args"]["text"] for c in world.calls("deliver")] == ["restart the service"]


# The model decides whether a countdown starts: only "arm" does.
NOT_ARM = ['"hold"', "absent", '"ARM"', '"arm "', "true", "1", "null", '["arm"]', '{"arm": true}']


@pytest.mark.parametrize("value", NOT_ARM)
def test_only_arm_starts_a_countdown(client, connect, world, value):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn_on(v)
        turn = v.say_utterance(f"autosend={value}")
        nothing_is_sent(client, sid, world)
    assert of(turn, "draft") and not of(turn, "autosend")


def test_arm_starts_a_countdown(client, connect):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn_on(v, 5000)
        assert of(v.say_utterance('autosend="arm"'), "autosend")


@pytest.mark.parametrize("answer, arm", [('{"autosend": "arm"}', True), ('{"autosend": "hold"}', False),
                                         ('{"autosend": true}', False), ('{"autosend": "Arm"}', False),
                                         ("{}", False), ("arm", False)])
def test_parse_user_turn_reads_arm_only_from_the_exact_word(answer, arm):
    assert parse_user_turn(answer).arm is arm


def test_a_hold_after_a_stopped_countdown_leaves_the_draft_unsent(client, connect, world):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn_on(v, 1000)
        v.say_utterance("restart the db")
        turn = v.say_utterance('autosend="hold"')
        nothing_is_sent(client, sid, world, 1000)
    assert of(turn, "autosend_cancel") == [] and of(v.seen, "autosend_cancel")[0]["reason"] == "speech"
    assert not of(turn, "autosend")


def test_the_brake_holds_content_that_looks_like_a_hold_back(client, connect, world):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn_on(v)
        turn = v.say_utterance("ยังไม่ได้ส่งรายงานเมื่อวาน")   # decided: the brake wins over "arm"
        nothing_is_sent(client, sid, world)
    assert of(turn, "draft") and not of(turn, "autosend")


# One log line for each send, naming what caused it and nothing that was said.
@pytest.mark.parametrize("cause, words", [("model", ["restart zebra", "ship it"]),
                                          ("phrase", ["restart zebra ส่งเลย"]),
                                          ("model+phrase", ["restart zebra", "send it"]),
                                          ("button", ['autosend="hold"']),
                                          ("countdown", ["restart zebra"])])
def test_each_send_logs_its_cause_and_no_text(client, connect, world, caplog, cause, words):
    caplog.set_level(logging.DEBUG, logger="my_voice")
    sid, token, _ = new_session(client, target="ship:okapi")
    with connect(sid, token) as v:
        turn_on(v)
        for text in words:
            v.say_utterance(text)
        if cause == "button":
            assert client.post(f"/v1/sessions/{sid}/send", headers=bearer(token)).status_code == 200
        if not of(v.seen, "sent"):
            v.until("sent")
    (call,) = world.calls("deliver")
    ours = [r.getMessage() for r in caplog.records if r.name.startswith("my_voice")]
    assert [m for m in ours if m.startswith("sent ")] == [f"sent ref={call['args']['ref']} cause={cause}"]
    for said in ("zebra", "autosend=", "okapi", "ส่งเลย"):
        assert not [m for m in ours if said in m]
