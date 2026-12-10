"""Behaviour of the three modes over the real WebSocket, with fake engines, claude and plugin."""
from conftest import OTHER_KEY, bearer, new_session, of


def test_dictate_appends_with_no_llm_tts_or_plugin(client, connect, world):
    sid, token, _ = new_session(client, mode="dictate")
    with connect(sid, token) as v:
        first = v.say_utterance("hello")
        second = v.say_utterance("world")
    assert of(first, "user_final")[0]["text"] == "hello"
    assert of(second, "draft")[0] == {"type": "draft", "version": 2, "text": "hello world"}
    assert not of(first + second, "say") and not of(first + second, "audio")
    assert world.calls() == [] and world.claude() == []


def test_talk_through_refines_speaks_and_finalises_without_plugin_tools(client, connect, world):
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as v:
        turn = v.say_utterance("hello")
        done = v.say_utterance("done")
    assert of(turn, "say")[0]["kind"] == "voice"
    assert of(turn, "audio")[0]["wav_b64"] and of(turn, "audio")[0]["sample_rate"] == 24000
    assert of(turn, "draft")[0]["text"] == "hello"
    assert of(done, "final") == [{"type": "final", "text": "hello"}]
    assert world.calls("deliver") == []
    argv = world.claude("start")[0]["argv"]
    assert "--allowedTools" not in argv and "--mcp-config" not in argv
    assert argv[argv.index("--tools") + 1] == ""


def test_send_it_in_talk_through_is_final_never_deliver(client, connect, world):
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as v:
        v.say_utterance("hello")
        done = v.say_utterance("send it")
    assert of(done, "final") == [{"type": "final", "text": "hello"}]
    assert world.calls("deliver") == []


def test_converse_spoken_send_delivers_once(client, connect, world):
    sid, token, _ = new_session(client, mode="converse", profile="missing")
    with connect(sid, token) as v:
        v.say_utterance("please restart")
        turn = v.say_utterance("send it")
    sent = of(turn, "sent")[0]
    (call,) = world.calls("deliver")
    assert call["args"] == {"target": "ship:raven", "text": "please restart", "owner": "mild",
                            "session_id": sid, "ref": sent["ref"]}
    assert sent["ref"].startswith("mv-") and sent["draft_version"] == 1
    assert of(turn, "state")[-1] == {"type": "state", "state": "awaiting_reply", "mode": "converse",
                                     "profile_used": "fake-default"}
    assert [m for m in of(turn, "say") if m["kind"] == "notice"]
    argv = world.claude("start")[0]["argv"]
    assert argv[argv.index("--tools") + 1] == "Bash"
    assert argv[argv.index("--allowedTools") + 1] == "Bash(ship peek:*),mcp__x__y"
    assert argv[argv.index("--disallowedTools") + 1] == "Write"
    assert "PLUGIN-FRAGMENT for ship:raven" in argv[argv.index("--system-prompt") + 1]


def test_send_button_and_final_button(client, connect, world):
    sid, token, _ = new_session(client, mode="converse")
    assert client.post(f"/v1/sessions/{sid}/send", headers=bearer(token)).status_code == 409
    with connect(sid, token) as v:
        v.say_utterance("ping")
        assert client.post(f"/v1/sessions/{sid}/final", headers=bearer(token)).status_code == 409
        r = client.post(f"/v1/sessions/{sid}/send", headers=bearer(token))
        assert r.status_code == 200
        assert v.until("sent") == {"type": "sent", **r.json()}
    assert len(world.calls("deliver")) == 1
    assert client.post(f"/v1/sessions/{sid}/send", headers=bearer(token)).status_code == 409

    sid, token, _ = new_session(client, mode="dictate", target="ship:zoe")
    with connect(sid, token) as v:
        v.say_utterance("note")
        assert client.post(f"/v1/sessions/{sid}/send", headers=bearer(token)).status_code == 409
        assert client.post(f"/v1/sessions/{sid}/final", headers=bearer(token)).json() == {"text": "note"}
        assert v.until("final")["text"] == "note"
        assert of(v.say_utterance("next"), "draft")[0]["text"] == "next"


def test_failed_deliver_keeps_the_draft(client, connect, world):
    (world.plugin_dir / "deliver-fails").write_text("")
    sid, token, _ = new_session(client, mode="converse")
    with connect(sid, token) as v:
        v.say_utterance("keep me")
        turn = v.say_utterance("send it")
    assert not of(turn, "sent") and "not running" in of(turn, "error")[0]["message"]
    assert of(turn, "state")[-1]["state"] == "drafting"
    d = client.get(f"/v1/sessions/{sid}", headers=bearer(token)).json()
    assert d["draft"]["text"] == "keep me" and d["session"]["state"] == "drafting"
    assert client.post(f"/v1/sessions/{sid}/send", headers=bearer(token)).status_code == 502


def test_send_and_final_flags_must_be_real_booleans(client, connect, world):
    sid, token, _ = new_session(client, mode="converse")
    with connect(sid, token) as v:
        turn = v.say_utterance("stringly send")
    assert not of(turn, "sent") and world.calls("deliver") == []


def test_unparseable_model_output_keeps_the_draft(client, connect, world):
    sid, token, _ = new_session(client, mode="converse")
    with connect(sid, token) as v:
        v.say_utterance("keep me")
        turn = v.say_utterance("garbage")
    assert not of(turn, "draft") and world.calls("deliver") == []
    assert client.get(f"/v1/sessions/{sid}", headers=bearer(token)).json()["draft"]["text"] == "keep me"


def test_claude_crash_reports_error_and_recovers(client, connect, world):
    sid, token, _ = new_session(client, mode="converse")
    with connect(sid, token) as v:
        v.say_utterance("one")
        turn = v.say_utterance("crash")
        assert of(turn, "error")
        assert of(v.say_utterance("two"), "draft")[0]["text"] == "one two"
    starts = world.claude("start")
    assert "--session-id" in starts[0]["argv"] and "--resume" in starts[1]["argv"]


def test_ready_reports_the_stored_voice_settings(client, connect):
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as v:
        assert v.ready["session"]["voice_settings"] == {}
        v.ws.send_json({"type": "set_voice", "speed": 0.8, "tts_enabled": False})
        v.say_utterance("hello")
    with connect(sid, token) as v:
        assert v.ready["session"]["voice_settings"] == {"speed": 0.8, "tts_enabled": False}


def test_set_voice_can_turn_tts_off(client, connect):
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as v:
        v.ws.send_json({"type": "set_voice", "tts_enabled": False})
        turn = v.say_utterance("quiet")
    assert of(turn, "say") and not of(turn, "audio")


def test_set_mode_changes_behaviour_and_refuses_converse_without_plugin(client, connect, world):
    sid, token, _ = new_session(client, mode="dictate", key=OTHER_KEY)
    with connect(sid, token) as v:
        v.ws.send_json({"type": "set_mode", "mode": "converse"})
        assert "plugin" in v.until("error")["message"]
        v.ws.send_json({"type": "set_mode", "mode": "talk-through"})
        assert v.until("state")["mode"] == "talk-through"


def test_silence_produces_no_turn(client, connect, world):
    sid, token, _ = new_session(client, mode="converse")
    with connect(sid, token) as v:
        turn = v.say_utterance("")
    assert of(turn, "user_final")[0]["text"] == "" and not of(turn, "say")
    assert world.claude("turn") == []


def test_a_conversation_that_cannot_be_resumed_starts_a_new_one(client, connect, world, monkeypatch):
    sid, token, _ = new_session(client, mode="converse")
    with connect(sid, token) as v:
        v.say_utterance("one")
        monkeypatch.setenv("FAKE_CLAUDE_NO_RESUME", "1")
        v.ws.send_json({"type": "set_mode", "mode": "talk-through"})  # forces a restart with --resume
        v.until("state")
        turn = v.say_utterance("two")
    assert not of(turn, "error") and of(turn, "draft")[0]["text"] == "one two"
    argvs = [s["argv"] for s in world.claude("start")]
    assert "--resume" in argvs[-2] and "--session-id" in argvs[-1]
    assert argvs[-1][argvs[-1].index("--session-id") + 1] != argvs[0][argvs[0].index("--session-id") + 1]


def test_boost_words_reach_stt_except_in_dictate(client, connect, app, world):
    seen = []
    real = app.state.core.stt.stream
    app.state.core.stt.stream = lambda boost: (seen.append(list(boost)), real(boost))[1]
    sid, token, _ = new_session(client, mode="dictate")
    with connect(sid, token) as v:
        v.say_utterance("a")
        v.ws.send_json({"type": "set_mode", "mode": "converse"})
        v.until("state")
        v.say_utterance("b")
    assert seen == [[], ["เรเว่น"]]


def test_events_arrive_while_the_next_utterance_waits(client, connect, world):
    """Send pressed while claude is still working: it waits, then sends what was just said."""
    sid, token, _ = new_session(client, mode="converse")
    with connect(sid, token) as v:
        v.say_utterance("first")
        v.ws.send_json({"type": "utterance_start"})
        v.ws.send_bytes(b"slow:1:" + b"x")
        v.ws.send_json({"type": "utterance_end"})
        v.until("user_final")
        r = client.post(f"/v1/sessions/{sid}/send", headers=bearer(token))
    assert r.status_code == 200 and r.json()["draft_version"] == 2
    assert world.calls("deliver")[0]["args"]["text"] == "first slow:1:x"


def test_an_api_error_after_a_restart_keeps_the_conversation(client, connect, world):
    sid, token, _ = new_session(client, mode="converse")
    with connect(sid, token) as v:
        v.say_utterance("one")
        v.ws.send_json({"type": "set_mode", "mode": "talk-through"})  # forces a restart with --resume
        v.until("state")
        assert "overloaded" in of(v.say_utterance("overloaded"), "error")[0]["message"]
        v.say_utterance("two")
    argvs = [s["argv"] for s in world.claude("start")]
    assert len(argvs) == 3 and all("--resume" in a for a in argvs[1:])
