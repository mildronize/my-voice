"""The spoken words that stop an automatic send. None of them, and no other words, send by
themselves: a send is the model's call or the Send button's."""
import pytest
from conftest import new_session, of
from test_events import drain_reply, post_event, reply, send_one

from my_voice import commands

HOLD_BACKS = [
    "อย่าเพิ่งส่ง", "อย่าพึ่งส่งนะ", "ยังไม่ส่งนะครับ", "ยังไม่ต้องส่ง", "ไม่ต้องส่ง", "ห้ามส่งนะ", "อย่าส่ง",
    "อย่าเพิ่งส่งเลย", "เดี๋ยว อย่าเพิ่งส่งก่อนค่ะ", "ยังอย่าเพิ่งส่ง", "don't send it yet", "Don’t send it.",
    "do not send", "never send it", "not yet", "Not yet, please.", "wait, don't send it", "do not ever send it",
    "please don't send it yet", "not sending it yet",
]
# Said over a countdown these only stop it, though they do not name sending.
WHOLE_HOLD_BACKS = HOLD_BACKS + ["อย่าเพิ่งนะ", "อย่าพึ่ง", "ยังก่อน", "ยังก่อนครับ", "not now", "hold on.", "Hold on please"]

NOT_HOLD_BACKS = [
    "", "อย่าลืมส่งรายงาน", "อย่าลืมส่ง", "ส่งเลย", "ส่ง", "send it", "send it now", "ยกเลิก", "wait", "hello",
]
# A hold-back inside a longer utterance: never auto-send after it.
HOLDS_BACK_INSIDE = ["restart the db, อย่าเพิ่งส่งนะ", "แก้ข้อความนี้ แต่ยังไม่ต้องส่ง",
                     "add the logs but don't send it yet", "fix the typo, not yet",
                     "tell him not to send it"]


@pytest.mark.parametrize("text", HOLD_BACKS)
def test_a_hold_back_says_not_to_send(text):
    assert commands.holds_back_send(text)


@pytest.mark.parametrize("text", WHOLE_HOLD_BACKS)
def test_a_whole_hold_back_is_recognised(text):
    assert commands.is_hold_back(text)


@pytest.mark.parametrize("text", NOT_HOLD_BACKS)
def test_other_words_are_not_a_hold_back(text):
    assert not commands.is_hold_back(text) and not commands.holds_back_send(text)


@pytest.mark.parametrize("text", HOLDS_BACK_INSIDE)
def test_a_hold_back_inside_a_sentence_holds_back_but_is_not_whole(text):
    assert commands.holds_back_send(text) and not commands.is_hold_back(text)


@pytest.mark.parametrize("text", ["ส่งรายงานเมื่อวาน", "อย่าลืมส่งรายงานนะ", "restart the server, send it",
                                  "send the report"])
def test_content_without_a_hold_back_does_not_hold_back(text):
    assert not commands.holds_back_send(text)


@pytest.mark.parametrize("words", ["ส่งเลย", "restart the server ส่งเลย", "restart the server, send it now"])
def test_only_the_model_decides_that_spoken_words_send(client, connect, world, words):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        v.say_utterance("keep me")
        turn = v.say_utterance(words)               # the fake model answers send=false
    assert not of(turn, "sent") and world.calls("deliver") == []
    assert of(turn, "draft")[0]["text"] == f"keep me {words}"      # nothing is cut from it either


def test_a_reply_ending_in_a_send_phrase_never_sends(client, connect, world):
    sid, token, _ = new_session(client)
    with connect(sid, token) as v:
        ref = send_one(v)
        v.say_utterance("a new draft")
        post_event(client, reply(ref, "เรียบร้อย ส่งเลย"))
        got = drain_reply(v)
    assert not of(got, "sent") and len(world.calls("deliver")) == 1
