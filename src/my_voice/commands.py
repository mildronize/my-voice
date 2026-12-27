"""Spoken words recognised without the model, only ever in the user's own speech.

They only stop an automatic send and never send: a cancel word, and a hold-back ("don't send
yet"). A doubtful case counts, since a missed send is the safe side. Whether to send is the model's
call (contract section 7), or the Send button's."""
import re

_PARTICLES = r"(?:[\s,]*(?:ครับผม|ครับ|คับ|ค่ะ|คะ|นะ|น่ะ|จ้า|จ้ะ|จ๊ะ|ฮะ|(?<![a-z])please))*"
_CANCEL = re.compile(rf"\s*(?:ยกเลิก|เดี๋ยว(?:\s*ก่อน)?|cancel|wait){_PARTICLES}[\s.!…]*", re.I)


def is_cancel_word(utterance: str) -> bool:
    """The whole utterance is a word that stops an automatic send."""
    return bool(_CANCEL.fullmatch(utterance))


# Not sending yet. A hold-back only ever stops an automatic send; it never sends.
_THAI_HOLD = r"(?:อย่า|ยัง|ไม่|ห้าม)(?:\s*(?:ไม่|เพิ่ง|พึ่ง|ต้อง|ได้))*\s*ส่ง"   # อย่าเพิ่งส่ง, ยังไม่ต้องส่ง
_ENGLISH_HOLD = (r"(?<![a-z'’])(?:(?:don['’]?t|do\s+not|never)\s+(?:ever\s+|yet\s+)?send(?![a-z])"
                 r"|not\s+(?:to\s+)?send(?:ing)?(?![a-z])|not\s+yet(?![a-z]))")
_HOLD_ANYWHERE = re.compile(rf"{_THAI_HOLD}|{_ENGLISH_HOLD}", re.I)
# Only as a whole utterance: short ways to say "not yet" that do not name sending.
_THAI_WAIT = r"(?:อย่า\s*(?:เพิ่ง|พึ่ง)|ยัง\s*ก่อน)"
_ENGLISH_WAIT = r"(?:not\s+now|hold\s+on)(?![a-z])"
_HOLD_WHOLE = re.compile(
    rf"\s*(?:(?:เดี๋ยว|wait|no|please)[\s,]*)?(?:ยัง\s*)?"
    rf"(?:(?:{_THAI_HOLD}|{_THAI_WAIT})(?:\s*(?:เลย|ก่อน))*|(?:{_ENGLISH_HOLD}|{_ENGLISH_WAIT})(?:\s+it)?(?:\s+yet)?)"
    rf"{_PARTICLES}[\s.!…]*", re.I)


def holds_back_send(utterance: str) -> bool:
    """Somewhere in the utterance the user says not to send (yet)."""
    return bool(_HOLD_ANYWHERE.search(utterance))


def is_hold_back(utterance: str) -> bool:
    """The whole utterance says not to send yet, like `is_cancel_word`."""
    return bool(_HOLD_WHOLE.fullmatch(utterance))
