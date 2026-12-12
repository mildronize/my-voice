"""Cut text for speech into chunks, so the first chunk can play while the rest is synthesized.

Pure text work, no engine imports. Every chunk is a slice of the stripped input, so joining the
chunks gives back all of the text's non-space characters in order, and no chunk is empty."""
import re
import unicodedata
from dataclasses import dataclass

STRATEGIES = ("sentence", "whitespace", "off")

# After . ! ? or … followed by space, or at a line break. Thai ฯ (abbreviation, as in กรุงเทพฯ)
# and ๆ (repeat the word before) end words, not sentences, so they are not breaks. A period
# needs a space after it, so "3.5" and "v1.2" stay whole.
_SENTENCE_BREAK = re.compile(r"(?<=[.!?…])\s+|\s*\n\s*")
_WORD = re.compile(r"\S+")


@dataclass(frozen=True)
class Chunking:
    strategy: str = "sentence"
    max_chars: int = 200
    first_chars: int = 80

    @classmethod
    def from_options(cls, options: dict) -> "Chunking":
        """From `[tts] options`; raises ValueError on a bad value."""
        c = cls(strategy=options.get("chunk", cls.strategy), max_chars=options.get("max_chars", cls.max_chars),
                first_chars=options.get("first_chars", cls.first_chars))
        if c.strategy not in STRATEGIES:
            raise ValueError(f"[tts] options.chunk must be one of {STRATEGIES}, not {c.strategy!r}")
        for name in ("max_chars", "first_chars"):
            value = getattr(c, name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 10:
                raise ValueError(f"[tts] options.{name} must be a whole number of at least 10")
        if c.first_chars > c.max_chars:
            raise ValueError("[tts] options.first_chars must not be more than max_chars")
        return c

    def split(self, text: str) -> list[str]:
        return split(text, self.strategy, self.max_chars, self.first_chars)


def split(text: str, strategy: str = "sentence", max_chars: int = 200, first_chars: int | None = None) -> list[str]:
    """Chunks of `text`. The first is at most `first_chars` long and the rest at most `max_chars`,
    except that a first piece that does not fit `first_chars` but fits `max_chars` is kept whole
    rather than cut. Only a run with no space longer than `max_chars` is cut inside, and never
    between a Thai letter and the vowel or tone marks that sit on it."""
    text = text.strip()
    if not text:
        return []
    if strategy == "off":
        return [text]
    first = min(first_chars or max_chars, max_chars)
    if strategy == "whitespace":
        groups = [_words(text, 0, len(text))]
    elif strategy == "sentence":
        groups = [_words(text, a, b) for a, b in _sentences(text)]
    else:
        raise ValueError(f"unknown chunk strategy {strategy!r}")
    spans: list[tuple[int, int]] = []
    for group in groups:
        whole = (group[0][0], group[-1][1])
        limit = first if not spans else max_chars
        if strategy == "sentence":
            # the whole sentence joins the chunk before it, or starts one, if it fits
            if spans and whole[1] - spans[-1][0] <= (first if len(spans) == 1 else max_chars):
                spans[-1] = (spans[-1][0], whole[1])
                continue
            if whole[1] - whole[0] <= limit:
                spans.append(whole)
                continue
        spans += _pack(group, limit, max_chars, text)
    return [text[a:b] for a, b in spans]


def _sentences(text: str) -> list[tuple[int, int]]:
    out, start = [], 0
    for m in _SENTENCE_BREAK.finditer(text):
        if m.start() > start:
            out.append((start, m.start()))
        start = m.end()
    if start < len(text):
        out.append((start, len(text)))
    return out


def _words(text: str, a: int, b: int) -> list[tuple[int, int]]:
    return [(m.start() + a, m.end() + a) for m in _WORD.finditer(text[a:b])]


def _pack(words, first: int, rest: int, text: str) -> list[tuple[int, int]]:
    """Greedy: add words to the chunk while it stays within its limit."""
    spans: list[tuple[int, int]] = []
    cur: tuple[int, int] | None = None
    for w in words:
        limit = first if not spans else rest
        if cur is not None and w[1] - cur[0] <= limit:
            cur = (cur[0], w[1])
            continue
        if cur is not None:
            spans.append(cur)
            limit = rest
        size = w[1] - w[0]
        if size <= limit or (not spans and size <= rest):
            cur = w
            continue
        pieces = _cut(text, w[0], w[1], limit, rest)
        spans += pieces[:-1]
        cur = pieces[-1]
    if cur is not None:
        spans.append(cur)
    return spans


def _joins_previous(ch: str) -> bool:
    """A character that belongs to the letter before it: combining marks (Thai ั ิ-ฺ ็-๎ and
    any other Mn/Mc/Me) and Thai sara am ำ, which Unicode also keeps with its letter."""
    return unicodedata.category(ch).startswith("M") or ch == "\u0e33"


def _leads(ch: str) -> bool:
    """Thai vowels written before the consonant they follow in speech: เ แ โ ใ ไ."""
    return "\u0e40" <= ch <= "\u0e44"


def _cut(text: str, a: int, b: int, first: int, rest: int) -> list[tuple[int, int]]:
    """A run with no space, cut at letter boundaries into a piece of at most `first`, then
    pieces of at most `rest`."""
    out = []
    while b - a > (limit := rest if out else first):
        i = a + limit
        while i > a + 1 and (_joins_previous(text[i]) or _leads(text[i - 1])):
            i -= 1
        if i == a + 1 and (_joins_previous(text[i]) or _leads(text[i - 1])):
            # nowhere to cut within the limit (a letter with a very long tail of marks): go past it
            i = a + limit
            while i < b and _joins_previous(text[i]):
                i += 1
        out.append((a, i))
        a = i
    out.append((a, b))
    return out
