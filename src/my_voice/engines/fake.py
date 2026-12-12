"""Engines that need no models. The fake STT "hears" PCM bytes that are UTF-8 text; any
other audio becomes `options.text`."""
import time

import numpy as np

from ..config import EngineConfig
from .base import Voice


class _Stream:
    def __init__(self, default: str):
        self.raw, self.default = bytearray(), default

    def feed(self, chunk):
        self.raw += np.round(chunk * 32768).astype("<i2").tobytes()
        return self._text()

    def finish(self):
        return self._text()

    def _text(self):
        data = bytes(self.raw).rstrip(b"\0")
        try:
            text = data.decode()
        except UnicodeDecodeError:
            return self.default
        return text if text.isprintable() else self.default


class FakeStt:
    id = "fake"
    capabilities = {"streaming": True, "boost": False, "languages": ["th", "en"], "sample_rate": 16000}

    def __init__(self, cfg: EngineConfig):
        self.model, self.default = cfg.model, cfg.options.get("text", "")

    def stream(self, boost):
        return _Stream(self.default)

    def transcribe(self, pcm16k, boost):
        s = self.stream(boost)
        s.feed(pcm16k)
        return s.finish()


class FakeTts:
    id = "fake"
    sample_rate = 24000
    capabilities = {"speed": True, "languages": ["th", "en"], "sample_rate": 24000}

    def __init__(self, cfg: EngineConfig):
        self.model = cfg.model
        self.default_voice = cfg.default_voice or "fake_a"
        self.seconds = float(cfg.options.get("seconds", 0.1))
        self.delay = float(cfg.options.get("delay", 0))   # seconds each synth call takes
        self.texts: list[str] = []                         # what it was asked to say, in order

    def voices(self):
        return [Voice("fake_a", "Fake A", "th", "female"), Voice("fake_b", "Fake B", "th", "male")]

    def synth(self, text, voice, speed):
        self.texts.append(text)
        if self.delay:
            time.sleep(self.delay)
        t = np.arange(int(self.sample_rate * self.seconds / speed)) / self.sample_rate
        return (0.05 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
