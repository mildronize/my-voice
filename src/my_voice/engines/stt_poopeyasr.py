"""paxa-poopeyasr (Thai + English streaming ASR). Model weights: CC BY-SA, gated."""
from ..config import EngineConfig
from .base import set_threads


class _Stream:
    def __init__(self, live):
        self.live, self.text = live, ""

    def feed(self, chunk):
        self.text = self.live.feed(chunk)["text"]
        return self.text

    def finish(self):
        return self.live.finish()["text"]


class PoopeyStt:
    id = "poopeyasr"
    capabilities = {"streaming": True, "boost": True, "languages": ["th", "en"], "sample_rate": 16000}

    def __init__(self, cfg: EngineConfig):
        import poopeyasr

        set_threads(cfg.options)

        self.model = cfg.model
        self._asr = poopeyasr.load(cfg.model, weights=cfg.options.get("weights", "fp32"), device=cfg.device)

    def stream(self, boost):
        return _Stream(self._asr.stream(boost=boost or None))

    def transcribe(self, pcm16k, boost):
        return self._asr.transcribe(pcm16k, boost=boost or None)["text"]
