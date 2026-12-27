"""A send the target holds for later (contract sections 7 and 8): my-voice says so, keeps the
conversation, and speaks the reply when the message is let in, however late."""
import pytest
from conftest import bearer, new_session, of
from test_events import drain_reply, post_event, reply

from my_voice import conversation, retention
from my_voice.store import Store

HELD = "ส่งแล้ว รอ crew ว่างอยู่ค่ะ"
SENT = "ส่งแล้วค่ะ"
DAY = 86400


def hold(world, value="true"):
    (world.plugin_dir / "deliver-held").write_text(value)


def notices(messages):
    return [m["text"] for m in of(messages, "say") if m["kind"] == "notice"]


def send(v):
    v.say_utterance("restart the service")
    return v.say_utterance("send it")


def state_of(client, sid, token):
    return client.get(f"/v1/sessions/{sid}", headers=bearer(token)).json()["session"]["state"]


def test_a_held_send_says_it_is_waiting_for_the_crew(client, connect, world):
    hold(world)
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn = send(v)
        after = v.say_utterance("and one more thing")   # the conversation goes on
    assert notices(turn) == [HELD] and of(turn, "sent") and not of(turn, "error")
    assert of(after, "draft")[0]["text"] == "and one more thing"


@pytest.mark.parametrize("value", [None, "false", "1", '"true"', "null"])
def test_only_a_true_flag_means_held(client, connect, world, value):
    if value is not None:                               # None: an older plugin has no such field
        hold(world, value)
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        assert notices(send(v)) == [SENT]


def test_the_send_button_says_held_too(client, connect, world):
    hold(world)
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        v.say_utterance("restart the service")
        assert client.post(f"/v1/sessions/{sid}/send", headers=bearer(token)).status_code == 200
        v.until("state")
    assert notices(v.seen) == [HELD]


@pytest.mark.parametrize("counts, state", [(True, "awaiting_reply"), (False, "idle")])
def test_whether_a_held_send_counts_as_waiting_is_one_setting(client, connect, world, monkeypatch,
                                                              counts, state):
    monkeypatch.setattr(conversation, "HELD_COUNTS_AS_WAITING", counts)
    hold(world)
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn = send(v)
        assert turn[-1]["state"] == state and state_of(client, sid, token) == state
        post_event(client, reply(of(turn, "sent")[0]["ref"]))
        assert drain_reply(v)[-1]["state"] == "idle"


@pytest.mark.parametrize("counts", [True, False])
def test_a_send_that_was_delivered_always_counts_as_waiting(client, connect, monkeypatch, counts):
    monkeypatch.setattr(conversation, "HELD_COUNTS_AS_WAITING", counts)
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        assert send(v)[-1]["state"] == "awaiting_reply"


def test_that_a_send_was_held_survives_a_restart(client, connect, world):
    hold(world)
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        send(v)
    core = client.app.state.core
    again = Store(core.config.data_dir / "my-voice.db")
    assert again.pending_refs(sid) == 1 and again.pending_refs(sid, held=False) == 0
    again.close()


@pytest.mark.parametrize("counts", [True, False])
def test_a_session_with_a_held_send_is_not_purged_before_its_reply(client, connect, world,
                                                                   monkeypatch, counts):
    monkeypatch.setattr(conversation, "HELD_COUNTS_AS_WAITING", counts)
    hold(world)
    sid, token, _ = new_session(client)
    core = client.app.state.core
    with connect(sid, token) as v:
        ref = of(send(v), "sent")[0]["ref"]
        later = core.clock() + 30 * DAY             # past both retention limits
        retention.purge(core.store, core.config.retention, later)
        core.clock = lambda: later
        assert post_event(client, reply(ref)).status_code == 200
        got = drain_reply(v)
    assert of(got, "reply")[0]["spoken"] and of(got, "audio")
