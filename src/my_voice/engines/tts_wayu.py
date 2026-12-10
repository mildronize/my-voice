"""wayu-paxa-tts-edge (Thai TTS, fixed voices). Model weights: CC BY-NC."""
import numpy as np

from ..config import EngineConfig
from .base import Voice, set_threads


class WayuTts:
    id = "wayu"

    def __init__(self, cfg: EngineConfig):
        from wayu_tts import ThaiTTS

        set_threads(cfg.options)

        self.model = cfg.model
        self._tts = ThaiTTS.from_pretrained(cfg.model, device=cfg.device)
        self.sample_rate = self._tts.sample_rate
        self.capabilities = {"speed": True, "languages": ["th", "en"], "sample_rate": self.sample_rate}
        names = self._tts.voices
        self.default_voice = cfg.default_voice or names[0]
        if self.default_voice not in names:
            raise ValueError(f"[tts] default_voice {self.default_voice!r} is not one of {names}")
        self._tts("สวัสดีค่ะ", voice=self.default_voice)  # warm-up: loads the G2P data

    def voices(self):
        gender = {"f": "female", "m": "male"}
        return [Voice(n, n.partition("_")[2].replace("_", " ") or n, "th", gender.get(n[:1]))
                for n in self._tts.voices]

    def synth(self, text, voice, speed):
        return np.asarray(self._tts(text, voice=voice, speed=speed), dtype=np.float32)
