"""Engine registry (design D14). A new engine is a new module and one line here."""
from ..config import EngineConfig


def load_stt(cfg: EngineConfig):
    if cfg.engine == "fake":
        from .fake import FakeStt
        return FakeStt(cfg)
    if cfg.engine == "poopeyasr":
        from .stt_poopeyasr import PoopeyStt
        return PoopeyStt(cfg)
    raise ValueError(f"unknown stt engine {cfg.engine!r}")


def load_tts(cfg: EngineConfig):
    if cfg.engine == "fake":
        from .fake import FakeTts
        return FakeTts(cfg)
    if cfg.engine == "wayu":
        from .tts_wayu import WayuTts
        return WayuTts(cfg)
    raise ValueError(f"unknown tts engine {cfg.engine!r}")
