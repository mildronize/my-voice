"""A send the target holds for later (contract sections 7 and 8): my-voice says so, keeps the
conversation, and speaks the reply when the message is let in, however late."""
import pytest
from conftest import bearer, new_session, of
from test_events import drain_reply, post_event, reply

from my_voice import retention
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


def test_a_held_send_does_not_count_as_waiting_for_a_reply(client, connect, world):
    hold(world)
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn = send(v)
        assert turn[-1]["state"] == "idle" and state_of(client, sid, token) == "idle"   # the mic stays open
        post_event(client, reply(of(turn, "sent")[0]["ref"]))
        assert drain_reply(v)[-1]["state"] == "idle"


def test_a_send_that_was_delivered_counts_as_waiting(client, connect):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        assert send(v)[-1]["state"] == "awaiting_reply"


@pytest.mark.parametrize("second_is_held", [True, False])
def test_a_second_draft_can_be_sent_while_the_first_is_held(client, connect, world, second_is_held):
    hold(world)
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        first = of(send(v), "sent")[0]["ref"]
        if not second_is_held:
            (world.plugin_dir / "deliver-held").unlink()
        v.say_utterance("check the logs")
        turn = v.say_utterance("send it")
        second = of(turn, "sent")[0]["ref"]
        assert turn[-1]["state"] == ("idle" if second_is_held else "awaiting_reply")
        replies = []
        for ref, text in [(second, "the logs are clean"), (first, "restarted")]:
            post_event(client, reply(ref, text))
            replies += drain_reply(v)
            post_event(client, reply(ref, text))        # a second event for a ref says nothing
        replies += v.say_utterance("thanks")             # anything more that was queued comes with it
    got = of(replies, "reply")
    assert [r["ref"] for r in got] == [second, first]
    assert [m["text"] for m in of(replies, "speech") if m["kind"] == "reply"] == [r["spoken"] for r in got]
    assert [c["args"]["text"] for c in world.calls("deliver")] == ["restart the service", "check the logs"]


def test_that_a_send_was_held_survives_a_restart(client, connect, world):
    hold(world)
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        send(v)
    again = Store(client.app.state.core.config.data_dir / "my-voice.db")
    assert again.awaited_refs(sid) == 0
    again.close()


def test_a_session_with_a_held_send_is_not_purged_before_its_reply(client, connect, world):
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


GONE = "ข้อความยังไม่ถึง crew ค่ะ ปลายทางไม่อยู่แล้ว"
NO_TEXT = "ปลายทางหยุดหรือว่างอยู่ แต่ไม่มีคำตอบที่อ่านได้ค่ะ"


@pytest.mark.parametrize("extra, spoken", [({"undelivered": True}, GONE), ({}, NO_TEXT),
                                           ({"undelivered": False}, NO_TEXT), ({"undelivered": "true"}, NO_TEXT),
                                           ({"undelivered": 1}, NO_TEXT), ({"undelivered": None}, NO_TEXT)])
def test_a_message_that_never_arrived_is_said_so_only_on_a_true_flag(client, connect, world, extra, spoken):
    hold(world)
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        ref = of(send(v), "sent")[0]["ref"]
        event = reply(ref, None, source="status", status="stopped") | extra
        assert post_event(client, event).status_code == 200
        got = drain_reply(v)
    assert of(got, "say")[0]["text"] == spoken and of(got, "reply")[0]["spoken"] == spoken
    assert of(got, "speech")[0]["text"] == spoken and got[-1]["state"] == "idle"
