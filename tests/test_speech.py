"""Speech out in chunks over the real WebSocket: one `speech` announce, then `audio` per chunk,
sent as each is synthesized, and a session's texts never interleaved."""
import pytest
from conftest import World, new_session, of
from test_events import drain_reply, post_event, reply, send_one

from my_voice.chunking import split

LONG = "ข้อแรกค่ะ ข้อที่สองค่ะ ข้อที่สามค่ะ ข้อที่สี่ค่ะ ข้อที่ห้าค่ะ ข้อที่หกค่ะ"
OPTIONS = 'options = { chunk = "whitespace", max_chars = 20, first_chars = 10, delay = %s }'


@pytest.fixture
def world(tmp_path, request):
    return World(tmp_path, OPTIONS % getattr(request, "param", 0))


def speech_of(messages):
    return [m for m in messages if m["type"] in ("say", "speech", "audio")]


def check_one_text(messages, text, kind, ref=None):
    """`say`, then `speech`, then every chunk in order under that one id."""
    chunks = split(text, "whitespace", 20, 10)
    assert len(chunks) > 1
    say, announce, *audio = messages
    assert say == {"type": "say", "text": text, "kind": kind}
    about = {"id": announce["id"], "kind": kind, "total": len(chunks), "pause_ms": 0,
             "join_silence_ms": 220} | ({"ref": ref} if ref else {})
    assert announce == {"type": "speech", **about, "text": text} and announce["id"]
    assert [{k: m[k] for k in (*about, "seq", "last")} for m in audio] == \
        [{**about, "seq": i, "last": i == len(chunks) - 1} for i in range(len(chunks))]
    assert all(m["wav_b64"] and m["sample_rate"] == 24000 for m in audio)
    return announce["id"]


def test_a_long_text_is_announced_then_spoken_chunk_by_chunk(client, connect):
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as v:
        turn = v.say_utterance("say:" + LONG)
    check_one_text(speech_of(turn), LONG, "voice")
    assert client.app.state.core.tts.texts == split(LONG, "whitespace", 20, 10)


@pytest.mark.parametrize("world", [0.2], indirect=True)
def test_a_sessions_texts_are_spoken_whole_and_in_the_order_asked(client, connect):
    # "done:" with no draft: the voice line is still being synthesized when the notice asks to speak
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as v:
        turn = v.say_utterance("done:" + LONG)
    said = speech_of(turn)
    voice = [m for m in said if m.get("kind") == "voice"]
    notice = [m for m in said if m.get("kind") == "notice"]
    first = check_one_text(voice, LONG, "voice")
    assert [m["type"] for m in notice] == ["say", "speech", "audio"] and notice[-1]["last"]
    assert notice[1]["id"] != first
    # every chunk of the voice line went out before the notice's speech began
    assert said.index(notice[1]) > max(said.index(m) for m in voice)


def test_reply_speech_carries_the_reply_ref(client, connect):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        ref = send_one(v)
        post_event(client, reply(ref, "x " * 30))
        got = drain_reply(v)
    spoken = of(got, "reply")[0]["spoken"]
    said = [m for m in speech_of(got) if m["type"] != "say" or m["kind"] == "reply"]
    check_one_text(said, spoken, "reply", ref)


@pytest.mark.parametrize("world", [0.3], indirect=True)
def test_turning_speech_off_stops_the_rest_of_a_text(client, connect):
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as v:
        v.ws.send_json({"type": "utterance_start"})
        v.ws.send_bytes(("say:" + LONG).encode() + b"\0" * (len(("say:" + LONG).encode()) % 2))
        v.ws.send_json({"type": "utterance_end"})
        first = v.until("audio")
        v.ws.send_json({"type": "set_voice", "tts_enabled": False})
        v.until("state")
    audio = of(v.seen, "audio")
    assert first.get("total") == len(split(LONG, "whitespace", 20, 10)) >= 5
    assert 1 <= len(audio) <= 2 and not audio[-1]["last"]


# ---- a pause between the chunks of one text: chosen on the server, kept by the widget's player

def test_pause_defaults_to_none_and_is_sent_with_every_chunk(client, connect):
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as v:
        turn = v.say_utterance("say:" + LONG)
    said = [m for m in turn if m["type"] in ("speech", "audio")]
    assert len(said) > 2 and all(m["pause_ms"] == 0 for m in said)


@pytest.mark.parametrize("world", ["0, pause_ms = 700"], indirect=True)
def test_the_configured_pause_and_a_sessions_own(client, connect):
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as v:
        assert v.ready["session"]["voice_settings"] == {}
        first = v.say_utterance("say:" + LONG)
        v.ws.send_json({"type": "set_voice", "pause_ms": 9000})
        v.ws.send_json({"type": "set_voice", "pause_ms": 1500})
        second = v.say_utterance("say:" + LONG)
    assert {"type": "error", "message": "pause_ms must be a whole number from 0 to 5000",
            "code": "setting-rejected"} in v.seen
    assert {m["pause_ms"] for m in first if m["type"] in ("speech", "audio")} == {700}
    assert {m["pause_ms"] for m in second if m["type"] in ("speech", "audio")} == {1500}
    with connect(sid, token) as v:
        assert v.ready["session"]["voice_settings"] == {"pause_ms": 1500}


@pytest.mark.parametrize("bad", ["-1", "5001", '"500"', "true", "1.5"])
def test_a_bad_configured_pause_is_refused_at_startup(tmp_path, bad):
    from my_voice.config import load_config
    world = World(tmp_path, f"options = {{ pause_ms = {bad} }}")
    with pytest.raises(ValueError, match="pause_ms"):
        load_config(world.config_path)
    (tmp_path / "ok").mkdir()
    ok = World(tmp_path / "ok", "options = { pause_ms = 5000 }")
    assert load_config(ok.config_path).tts_pause_ms == 5000


# ---- the silence the voice already puts at each join, taken off the pause (server config only)

def test_join_silence_defaults_to_220_and_is_sent_with_every_chunk(client, connect):
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as v:
        turn = v.say_utterance("say:" + LONG)
    said = [m for m in turn if m["type"] in ("speech", "audio")]
    assert len(said) > 2 and all(m["join_silence_ms"] == 220 for m in said)


@pytest.mark.parametrize("world", ["0, join_silence_ms = 0"], indirect=True)
def test_join_silence_can_be_configured(client, connect):
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as v:
        turn = v.say_utterance("say:" + LONG)
    assert {m["join_silence_ms"] for m in turn if m["type"] in ("speech", "audio")} == {0}


@pytest.mark.parametrize("bad", ["-1", "2001", '"220"', "true", "0.2"])
def test_a_bad_join_silence_is_refused_at_startup(tmp_path, bad):
    from my_voice.config import load_config
    with pytest.raises(ValueError, match="join_silence_ms"):
        load_config(World(tmp_path, f"options = {{ join_silence_ms = {bad} }}").config_path)
    (tmp_path / "ok").mkdir()
    assert load_config(World(tmp_path / "ok", "options = { join_silence_ms = 2000 }").config_path) \
        .tts_join_silence_ms == 2000
