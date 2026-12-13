"""The deterministic send check (item: an utterance that ENDS with a send phrase).

A wrong send is worse than a missed one: anything doubtful must be left to the model."""
import pytest
from conftest import new_session, of
from test_events import drain_reply, post_event, reply, send_one

from my_voice import commands

SENDS = [
    "ส่งเลย", "ส่งได้เลย", "ส่งไปเลย", "ส่งไปได้เลย", "ส่งเลยครับ", "ส่ง เลย นะ คะ", "โอเค ส่ง", "โอเคส่งเลย",
    "ตกลงส่งได้", "send it", "Send it now.", "okay, send it", "ok send", "send now please",
    "รีสตาร์ทเซิร์ฟเวอร์ ส่งเลย", "รีสตาร์ทเซิร์ฟเวอร์ให้หน่อยส่งเลยครับ", "ช่วยสรุปงานเมื่อวาน ส่งได้เลย",
    "restart the server, send it",
]

NOT_SENDS = [
    "", "ส่ง", "ช่วยส่งอีเมลให้หน่อย", "ส่งรายงานเมื่อวาน", "สถานะการจัดส่ง", "จัดส่งเลย", "ส่งเลยไหม", "send it?",
    "อย่าเพิ่งส่งเลย", "อย่าส่งเลย", "ยังไม่ได้ส่งเลย", "ไม่ต้องส่งเลย", "ไม่มีใครส่งเลย", "เขาไม่ยอมส่งเลย",
    "บอกเขาให้ส่งเลย", "ให้ทีมงานส่งเลย", "บอกว่าส่งเลย", "ทำเสร็จแล้วส่งเลย", "ถ้าเทสต์ผ่านส่งเลย",
    "เขาจะส่งเลย", "don't send it", "do not ever send it", "tell him to send it", "can you send it",
    "when it passes send it", "build it and send it", "resend it", "send it to the team", "send the report",
]


@pytest.mark.parametrize("text", SENDS)
def test_a_trailing_send_phrase_is_a_command(text):
    assert commands.asks_to_send(text)


@pytest.mark.parametrize("text", NOT_SENDS)
def test_send_words_in_content_are_not_a_command(text):
    assert not commands.asks_to_send(text)


@pytest.mark.parametrize("text,left", [
    ("รีสตาร์ทเซิร์ฟเวอร์ ส่งเลยครับ", "รีสตาร์ทเซิร์ฟเวอร์"),
    ("Restart the server. OK, send it.", "Restart the server"),
    ("ส่งเลย", ""),
    ("ช่วยส่งอีเมลให้หน่อย", "ช่วยส่งอีเมลให้หน่อย"),
])
def test_the_phrase_is_stripped_from_the_draft(text, left):
    assert commands.without_send_phrase(text) == left


def test_converse_sends_on_a_trailing_phrase_the_model_missed(client, connect, world):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        turn = v.say_utterance("restart the server ส่งเลย")
    assert of(turn, "sent")
    assert [c["args"]["text"] for c in world.calls("deliver")] == ["restart the server"]


def test_the_phrase_alone_sends_the_draft_as_it_was(client, connect, world):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        v.say_utterance("บอกเขาให้ส่งเลย")           # content that happens to end like a command
        v.say_utterance("ส่งได้เลยครับ")
    assert [c["args"]["text"] for c in world.calls("deliver")] == ["บอกเขาให้ส่งเลย"]


def test_the_check_does_nothing_outside_converse_or_on_unreadable_output(client, connect, world):
    sid, token, _ = new_session(client, mode="talk-through")
    with connect(sid, token) as v:
        turn = v.say_utterance("hello ส่งเลย")
    assert not of(turn, "sent") and not of(turn, "final")

    sid, token, _ = new_session(client, target="ship:zoe")
    with connect(sid, token) as v:
        v.say_utterance("keep me")
        turn = v.say_utterance("garbage ส่งเลย")      # unreadable output: do nothing
    assert not of(turn, "sent") and world.calls("deliver") == []


def test_a_reply_ending_in_a_send_phrase_never_sends(client, connect, world):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        ref = send_one(v)
        v.say_utterance("a new draft")
        post_event(client, reply(ref, "เรียบร้อย ส่งเลย"))
        got = drain_reply(v)
    assert not of(got, "sent") and len(world.calls("deliver")) == 1
