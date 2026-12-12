"""The text splitter for speech: pure, so tested directly."""
import random
import unicodedata

import pytest

from my_voice.chunking import Chunking, split

T1 = ("ครูว์แจ้งว่า storage เหลือประมาณ 48 กิกะไบต์ จากทั้งหมด 226 ใช้ไปแล้วประมาณ 78 เปอร์เซ็นต์ค่ะ "
      "ตัวเลขเท่ากับที่เช็กไว้ก่อนหน้านี้ค่ะ")
THAI_MARKS = {0x0E31, *range(0x0E34, 0x0E3B), *range(0x0E47, 0x0E4F)}


def squash(s):
    return "".join(s.split())


def test_off_is_the_whole_text():
    assert split("  hello there.  ", "off", 10, 10) == ["hello there."]
    assert split("   ", "off") == [] and split("", "sentence") == [] and split("\n \t", "whitespace") == []


def test_sentence_breaks_after_end_marks_and_newlines_then_packs():
    text = "One two. Three four! Five? Six…\nSeven eight"
    assert split(text, "sentence", 1000, 1000) == [text]
    assert split(text, "sentence", 12, 12) == ["One two.", "Three four!", "Five? Six…", "Seven eight"]
    assert split("aa bb\ncc dd ee ff", "sentence", 12, 12) == ["aa bb", "cc dd ee ff"]   # a line break alone


def test_sentence_does_not_break_inside_numbers_or_at_thai_word_marks():
    text = "เวอร์ชัน 3.5 ที่กรุงเทพฯ ดีๆ ค่ะ"
    assert split(text, "sentence", 20, 20) == ["เวอร์ชัน 3.5", "ที่กรุงเทพฯ ดีๆ ค่ะ"]
    assert split("a.b c.d", "sentence", 3, 3) == ["a.b", "c.d"]


def test_a_long_sentence_falls_back_to_spaces():
    text = "aa bb cc dd ee ff. Gg."
    assert split(text, "sentence", 10, 10) == ["aa bb cc", "dd ee ff.", "Gg."]
    assert split(text, "sentence", 14, 14) == ["aa bb cc dd ee", "ff. Gg."]   # the tail takes the next one
    # a sentence that has to be cut starts its own chunk
    assert split("Hi. aa bb cc dd ee ff gg.", "sentence", 10, 10) == ["Hi.", "aa bb cc", "dd ee ff", "gg."]


def test_whitespace_packs_words_greedily():
    assert split("aa bb cc dd ee", "whitespace", 5, 5) == ["aa bb", "cc dd", "ee"]
    assert split("aa bb. cc dd", "whitespace", 9, 9) == ["aa bb. cc", "dd"]


def test_first_chunk_is_smaller():
    words = " ".join(["คำ"] * 30)                     # 89 chars
    chunks = split(words, "whitespace", 40, 10)
    assert len(chunks[0]) <= 10 and all(len(c) <= 40 for c in chunks[1:])
    assert [len(c) for c in chunks] == [8, 38, 38, 2]
    s = split("Hi there. " + "x " * 30, "sentence", 40, 10)
    assert s[0] == "Hi there."


def test_a_first_word_over_first_chars_but_under_max_is_not_cut():
    assert split("ตัวเลขเท่ากับที่เช็กไว้ ค่ะ", "whitespace", 40, 10) == ["ตัวเลขเท่ากับที่เช็กไว้", "ค่ะ"]


def test_a_run_with_no_space_is_cut_but_never_off_its_marks():
    text = "ที่นี่" * 20                                         # every letter carries a mark
    chunks = split(text, "whitespace", 10, 10)
    assert "".join(chunks) == text and len(chunks) > 1
    for c in chunks:
        assert 0 < len(c) <= 10
        assert ord(c[0]) not in THAI_MARKS and not unicodedata.category(c[0]).startswith("M")
        assert c[-1] not in "เแโใไ"
    assert split("กำกำกำกำ", "whitespace", 3, 3) == ["กำ", "กำ", "กำ", "กำ"]
    assert split("เกเกเกเก", "whitespace", 3, 3) == ["เก", "เก", "เก", "เก"]
    assert split("x" * 25, "whitespace", 10, 4) == ["xxxx", "x" * 10, "x" * 10, "x"]


def test_property_chunks_keep_all_the_text_in_order_and_are_never_empty():
    rng = random.Random(7)
    alphabet = list("กขคงจฉชซญดตถทนบปผพฟมยรลวสหอฮ") + ["ั", "ิ", "ี", "่", "้",
                                                          "ำ", "เ", "ไ", "ๆ", "ฯ"] + \
        list("abcXYZ0129") + [" ", " ", " ", ".", "!", "?", "…", "\n", "  "]
    for _ in range(3000):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 300)))
        strategy = rng.choice(["sentence", "whitespace", "off"])
        max_chars = rng.randint(10, 120)
        first = rng.randint(10, max_chars)
        chunks = split(text, strategy, max_chars, first)
        assert squash("".join(chunks)) == squash(text), (text, strategy, max_chars, first)
        assert all(c.strip() and c == c.strip() for c in chunks)
        pos = 0
        for c in chunks:                                  # each chunk is the next slice of the text
            pos = text.index(c, pos) + len(c)
        if strategy != "off":
            for i, c in enumerate(chunks):
                if len(c) > (first if i == 0 else max_chars):
                    # only a first chunk that is one word no longer than max_chars may be over
                    assert i == 0 and len(c) <= max_chars and not any(x.isspace() for x in c), (c, first)
                if len(c) > 1:
                    end = text.index(c) + len(c)
                    if end < len(text):
                        nxt = text[end]
                        assert nxt.isspace() or not (unicodedata.category(nxt).startswith("M") or nxt == "ำ")


def test_options_are_checked():
    assert Chunking.from_options({}) == Chunking()
    assert Chunking.from_options({"chunk": "whitespace", "max_chars": 50, "first_chars": 20}) == \
        Chunking("whitespace", 50, 20)
    for bad in ({"chunk": "word"}, {"max_chars": 5}, {"first_chars": "10"}, {"max_chars": 50, "first_chars": 60},
                {"max_chars": True}):
        with pytest.raises(ValueError):
            Chunking.from_options(bad)


def test_t1_sample():
    assert split(T1, "off") == [T1]
    for strategy in ("sentence", "whitespace"):
        chunks = split(T1, strategy, 200, 80)
        assert squash("".join(chunks)) == squash(T1)
        assert len(chunks[0]) <= 80
