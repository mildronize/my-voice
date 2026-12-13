"""Spoken commands recognised without the model, only ever in the user's own speech.

The model decides about sending; this is a second, narrow path for an utterance that plainly ENDS
with a send phrase. A wrong send is worse than a missed one: whenever the words before the phrase
could make it part of the message, this says no and leaves the decision to the model."""
import re

_OK = r"(?:(?<![a-z])(?:okay|ok)|โอเค|ตกลง)[\s,]*"
_PARTICLES = r"(?:[\s,]*(?:ครับผม|ครับ|คับ|ค่ะ|คะ|นะ|น่ะ|จ้า|จ้ะ|จ๊ะ|ฮะ|(?<![a-z])please))*"
_SEND = re.compile(
    rf"(?:(?:{_OK})?ส่ง\s*(?:ได้\s*เลย|ไป\s*(?:ได้\s*)?เลย|เลย)"  # ส่งเลย, ส่งได้เลย, ส่งไปเลย
    rf"|{_OK}ส่ง(?:\s*ได้)?"                                      # a bare ส่ง needs โอเค/ตกลง
    rf"|(?:{_OK})?(?<![a-z])send\s+(?:it\s+now|it|now)"
    rf"|{_OK}send)"
    rf"{_PARTICLES}[\s.!…]*$", re.I)

# The guards read the words before the phrase.
_THAI_NEGATION = re.compile(r"ไม่|อย่า|ห้าม|ยัง")                # looked for in the last characters
_THAI_CONDITION = re.compile(r"ถ้า|หาก|เมื่อ(?!วาน|กี้|เช้า|คืน)")
_THAI_FOR_SOMEONE = re.compile(r"(?:ให้(?!หน่อย|ด้วย|ที(?!ม))|บอก(?!หน่อย)|สั่ง).{0,8}$")
_THAI_JOINED = re.compile(  # a word right before the phrase that makes it part of a sentence
    r"(?:ให้|จะ|ต้อง|เพิ่ง|พึ่ง|ค่อย|แล้ว|ก็|จัด|ขน|นำ|รับ|การ|ได้|ใคร|ยอม|เคย|เสร็จ|กด|ช่วย|ว่า|ที่|และ|หรือ"
    r"|ไป|มา|คน|กำลัง|อยาก|ควร|ลืม|เขา|มัน|เธอ|คุณ|เรา|ผม|ฉัน)$")
_ENGLISH_NEGATION = {"don't", "dont", "not", "never", "no", "can't", "cannot", "won't"}
_ENGLISH_CONDITION = {"if", "when", "once", "after", "unless", "before"}
_ENGLISH_JOINED = {"to", "and", "then", "you", "we", "i", "they", "he", "she", "it", "will", "would",
                   "should", "can", "could", "must"}


_CANCEL = re.compile(rf"\s*(?:ยกเลิก|เดี๋ยว(?:\s*ก่อน)?|cancel|wait){_PARTICLES}[\s.!…]*", re.I)


def is_cancel_word(utterance: str) -> bool:
    """The whole utterance is a word that stops an automatic send."""
    return bool(_CANCEL.fullmatch(utterance))


def _part_of_the_message(before: str) -> bool:
    flat = re.sub(r"[\s,.]+", "", before)
    words = re.findall(r"[a-z']+", before.lower().replace("’", "'"))
    ends_in_english = bool(re.search(r"[a-z'’]\W*$", before, re.I))
    return bool(
        _THAI_NEGATION.search(flat[-30:]) or _THAI_CONDITION.search(flat)
        or _THAI_FOR_SOMEONE.search(flat) or _THAI_JOINED.search(flat)
        or _ENGLISH_NEGATION.intersection(words[-5:]) or _ENGLISH_CONDITION.intersection(words)
        or (ends_in_english and words[-1] in _ENGLISH_JOINED))


def asks_to_send(utterance: str) -> bool:
    m = _SEND.search(utterance)
    return bool(m) and not _part_of_the_message(utterance[:m.start()])


def without_send_phrase(text: str) -> str:
    """`text` without a send phrase at its end; unchanged if there is none."""
    m = _SEND.search(text)
    return text[:m.start()].rstrip(" \n\t,.") if m else text
