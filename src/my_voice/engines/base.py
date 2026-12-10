"""The two engine interfaces. Audio in is 16 kHz mono float32; calls are blocking and are
serialised by the caller."""
from dataclasses import dataclass
from typing import Protocol

import numpy as np

SAMPLE_RATE_IN = 16000


def set_threads(options: dict):
    """`options.threads` limits torch's CPU threads (process-wide, so for both engines). On a
    shared or small host fewer threads than cores is much faster than torch's default."""
    if "threads" in options:
        import torch

        torch.set_num_threads(int(options["threads"]))


@dataclass(frozen=True)
class Voice:
    id: str
    label: str
    language: str
    gender: str | None = None


class SttStream(Protocol):
    def feed(self, chunk: np.ndarray) -> str:
        """Returns the transcript so far."""

    def finish(self) -> str: ...


class SttEngine(Protocol):
    id: str
    model: str
    capabilities: dict

    def stream(self, boost: list[str]) -> SttStream: ...

    def transcribe(self, pcm16k: np.ndarray, boost: list[str]) -> str: ...


class TtsEngine(Protocol):
    id: str
    model: str
    capabilities: dict
    sample_rate: int
    default_voice: str

    def voices(self) -> list[Voice]: ...

    def synth(self, text: str, voice: str, speed: float) -> np.ndarray:
        """float32 samples at sample_rate."""
