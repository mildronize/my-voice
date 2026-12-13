"""Server side of the headless widget API (contract section 11.5): confirmed voice settings,
`speech_cancel`, `speech.text`, `reply.id`, and one voice owner per session."""
import pytest
from conftest import World, audio, new_session, of
from test_events import drain_reply, post_event, reply, send_one

from my_voice.chunking import split

LONG = "ข้อแรกค่ะ ข้อที่สองค่ะ ข้อที่สามค่ะ ข้อที่สี่ค่ะ ข้อที่ห้าค่ะ ข้อที่หกค่ะ"
OPTIONS = 'options = { chunk = "whitespace", max_chars = 20, first_chars = 10, delay = %s }'
DEFAULTS = {"voice": "fake_a", "speed": 1.0, "tts_enabled": True, "pause_ms": 0,
            "barge": False, "handsfree": False, "autosend": False, "autosend_ms": 1500}


@pytest.fixture
def world(tmp_path, request):
    return World(tmp_path, OPTIONS % getattr(request, "param", 0))


def drain_to_state(v):
    """Everything up to and including the next `state`."""
    got = []
    while True:
        m = v.ws.receive_json()
        v.seen.append(m)
        got.append(m)
        if m["type"] == "state":
            return got


# ---- voice settings: stored, confirmed, rejected

def test_after_ready_the_effective_settings_and_the_owner_are_sent(client, connect):
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as v:
        settings = v.until("voice_settings")
        owner = v.until("voice_owner")
    assert settings == {"type": "voice_settings", "voice_settings": DEFAULTS, "saved": False}
    assert owner == {"type": "voice_owner", "owner": True}


def test_set_voice_is_stored_and_confirmed_with_barge_and_handsfree(client, connect):
    sid, token, _ = new_session(client, mode="converse")
    with connect(sid, token) as v:
        v.until("voice_owner")
        v.ws.send_json({"type": "set_voice", "voice": "fake_b", "speed": 1.2, "barge": True, "handsfree": True})
        got = v.until("voice_settings")
    want = DEFAULTS | {"voice": "fake_b", "speed": 1.2, "barge": True, "handsfree": True}
    assert got == {"type": "voice_settings", "voice_settings": want, "saved": True}
    with connect(sid, token) as v:
        assert v.ready["session"]["voice_settings"] == {"voice": "fake_b", "speed": 1.2,
                                                         "barge": True, "handsfree": True}
        assert v.until("voice_settings")["voice_settings"] == want


@pytest.mark.parametrize("bad", [{"barge": "yes"}, {"handsfree": 1}, {"tts_enabled": "false"},
                                 {"speed": 3}, {"voice": "nobody"}, {"pause_ms": 9000}])
def test_a_rejected_setting_saves_nothing_of_that_message(client, connect, bad):
    sid, token, _ = new_session(client, mode="converse")
    with connect(sid, token) as v:
        v.until("voice_owner")
        v.ws.send_json({"type": "set_voice", "speed": 0.8, **bad})
        err = v.until("error")
        v.ws.send_json({"type": "set_voice", "speed": 1.4})      # a good one after: confirmed
        ok = v.until("voice_settings")
    assert err["code"] == "setting-rejected" and err["message"]
    assert not any(m["type"] == "voice_settings" and m["saved"] for m in v.seen[:-1])
    assert ok["voice_settings"] == DEFAULTS | {"speed": 1.4}


def test_every_connection_hears_the_confirmation(client, connect):
    sid, token, _ = new_session(client, mode="converse")
    with connect(sid, token) as a, connect(sid, token) as b:
        a.until("voice_owner")
        b.until("voice_owner")
        b.ws.send_json({"type": "set_voice", "voice": "fake_b"})
        assert a.until("voice_settings")["voice_settings"]["voice"] == "fake_b"
        assert b.until("voice_settings")["saved"] is True


# ---- speech carries its text; a reply names its speech id

def test_speech_carries_the_whole_text(client, connect):
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as v:
        turn = v.say_utterance("say:" + LONG)
    assert of(turn, "speech")[0]["text"] == LONG


def test_a_reply_names_the_id_of_its_speech(client, connect):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        ref = send_one(v)
        post_event(client, reply(ref, "x " * 30))
        got = drain_reply(v)
    r = of(got, "reply")[0]
    speech = [m for m in of(got, "speech") if m.get("ref") == ref][0]
    assert r["id"] and r["id"] == speech["id"] and speech["text"] == r["spoken"]


def test_a_reply_spoken_with_tts_off_still_has_an_id_for_replay(client, connect):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        ref = send_one(v)
        v.ws.send_json({"type": "set_voice", "tts_enabled": False})
        v.until("voice_settings", saved=True)
        post_event(client, reply(ref, "done"))
        got = drain_reply(v)
    assert of(got, "reply")[0]["id"] and not of(got, "speech")


# ---- speech_cancel: only that text

@pytest.mark.parametrize("world", [0.3], indirect=True)
def test_speech_cancel_stops_that_text_only(client, connect):
    # "done:" with no draft: the voice line, then a notice, two texts in a row
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as v:
        v.ws.send_json({"type": "utterance_start"})
        v.ws.send_bytes(audio("done:" + LONG))
        v.ws.send_json({"type": "utterance_end"})
        first = v.until("audio", seq=0)
        v.ws.send_json({"type": "speech_cancel", "id": first["id"]})
        v.ws.send_json({"type": "speech_cancel", "id": "not-a-text"})   # ignored
        drain_to_state(v)
    voice_chunks = [m for m in of(v.seen, "audio") if m["id"] == first["id"]]
    assert first["total"] == len(split(LONG, "whitespace", 20, 10)) >= 5
    assert 1 <= len(voice_chunks) <= 2 and not voice_chunks[-1]["last"]
    notice = [m for m in v.seen if m.get("kind") == "notice"]   # its `say` may come before the cancel
    assert [m["type"] for m in notice] == ["say", "speech", "audio"] and notice[-1]["last"]
    assert not of(v.seen, "error")


# ---- one voice owner per session

def test_a_second_connection_is_an_observer_that_gets_text_but_no_audio(client, connect):
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as a, connect(sid, token) as b:
        assert a.until("voice_owner")["owner"] is True
        assert b.until("voice_owner")["owner"] is False
        b.ws.send_json({"type": "utterance_start"})
        assert b.until("error")["code"] == "not-owner"
        turn = a.say_utterance("say:" + LONG)
        seen_by_b = drain_to_state(b)
    assert of(turn, "speech") and of(turn, "audio")
    assert of(seen_by_b, "say") and of(seen_by_b, "user_final")
    assert not of(seen_by_b, "speech") and not of(seen_by_b, "audio")


def test_an_observers_frames_are_ignored(client, connect):
    sid, token, _ = new_session(client, mode="dictate")
    with connect(sid, token) as a, connect(sid, token) as b:
        a.until("voice_owner")
        b.until("voice_owner")
        b.ws.send_json({"type": "utterance_start"})
        b.ws.send_bytes(audio("from the observer"))
        b.ws.send_json({"type": "utterance_end"})
        b.until("error")
        a.say_utterance("from the owner")
    with connect(sid, token) as v:
        assert v.ready["draft"]["text"] == "from the owner"


def test_claim_moves_the_owner_and_disconnect_hands_it_on(client, connect):
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as a:
        a.until("voice_owner")
        with connect(sid, token) as b, connect(sid, token) as c:
            b.until("voice_owner")
            c.until("voice_owner")
            b.ws.send_json({"type": "claim"})
            assert b.until("voice_owner") == {"type": "voice_owner", "owner": True}
            assert a.until("voice_owner") == {"type": "voice_owner", "owner": False}
            # the old owner is refused now, the new one speaks
            a.ws.send_json({"type": "utterance_start"})
            assert a.until("error")["code"] == "not-owner"
            turn = b.say_utterance("say:" + LONG)
            assert of(turn, "audio")
            assert not of(drain_to_state(a), "audio")
        # b (the owner) and c left: a, the only one remaining, is told it owns the voice again
        assert a.until("voice_owner") == {"type": "voice_owner", "owner": True}
        assert of(a.say_utterance("say:" + LONG), "audio")


def test_when_the_owner_leaves_the_oldest_remaining_connection_owns(client, connect):
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as b:
        b.until("voice_owner")
        with connect(sid, token) as a:
            a.until("voice_owner")
            with connect(sid, token) as c:
                c.until("voice_owner")
                b.ws.send_json({"type": "claim"})     # already the owner: nothing changes
                a.ws.send_json({"type": "claim"})
                assert a.until("voice_owner")["owner"] is True
            # c left: not the owner, nobody is told anything new
        assert b.until("voice_owner")["owner"] is False
    # a and b are gone; a new connection is the first and owns
    with connect(sid, token) as d:
        assert d.until("voice_owner")["owner"] is True
