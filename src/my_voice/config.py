"""my-voice.toml. Everything is read and checked once, at startup."""
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .auth import read_secret
from .chunking import Chunking
from .plugins.manifest import Manifest, load_manifest


@dataclass(frozen=True)
class Listener:
    host: str = "127.0.0.1"
    port: int = 8765
    tls_cert: str | None = None
    tls_key: str | None = None


@dataclass(frozen=True)
class EngineConfig:
    engine: str
    model: str
    device: str = "cpu"
    options: dict = field(default_factory=dict)
    default_voice: str | None = None


@dataclass(frozen=True)
class Retention:
    sent_days: float = 7
    unsent_days: float = 2


@dataclass(frozen=True)
class Consumer:
    name: str
    api_key: str = field(repr=False)
    manifest: Manifest | None = None


@dataclass(frozen=True)
class Config:
    listen: list[Listener]
    cors_origins: list[str]
    data_dir: Path
    stt: EngineConfig
    tts: EngineConfig
    retention: Retention
    consumers: dict[str, Consumer]
    claude_model: str | None = None
    tts_chunking: Chunking = Chunking()
    tts_pause_ms: int = 0
    tts_join_silence_ms: int = 220


def _whole(name: str, low: int, high: int):
    def check(value) -> int:
        if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
            raise ValueError(f"{name} must be a whole number from {low} to {high}")
        return value
    return check


# Silence the widget keeps between two chunks of one spoken text.
pause_ms = _whole("pause_ms", 0, 5000)
# Silence the voice itself already leaves at each join (end of one chunk + start of the next),
# taken off the pause. 220: wayu f_elderly_low measured 197-248 ms per join.
join_silence_ms = _whole("join_silence_ms", 0, 2000)


def _engine(data: dict, section: str) -> EngineConfig:
    d = data.get(section)
    if not d or "engine" not in d or "model" not in d:
        raise ValueError(f"[{section}] needs engine and model")
    model = d["model"]
    if model.startswith("~"):
        model = str(Path(model).expanduser())
    return EngineConfig(engine=d["engine"], model=model, device=d.get("device", "cpu"),
                        options=d.get("options", {}), default_voice=d.get("default_voice"))


def _option(options: dict, name: str, default, check):
    try:
        return check(options.get(name, default))
    except ValueError as e:
        raise ValueError(f"[tts] options.{e}") from None


def load_config(path: str | Path) -> Config:
    data = tomllib.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    server = data.get("server", {})
    consumers: dict[str, Consumer] = {}
    for c in data.get("consumers", []):
        name = c["name"]
        if name in consumers:
            raise ValueError(f"consumer {name!r} is listed twice")
        key = read_secret(c["api_key_file"])
        if any(key == other.api_key for other in consumers.values()):
            raise ValueError(f"consumer {name!r} shares its API key with another consumer")
        manifest = load_manifest(c["manifest"], name) if c.get("manifest") else None
        consumers[name] = Consumer(name=name, api_key=key, manifest=manifest)
    retention = Retention(**data.get("retention", {}))
    if retention.sent_days <= 0 or retention.unsent_days <= 0:
        raise ValueError("[retention] days must be positive")
    origins = server.get("cors_origins", [])
    if "*" in origins:
        raise ValueError("[server] cors_origins must list real origins, not '*'")
    tts = _engine(data, "tts")
    return Config(
        listen=[Listener(**x) for x in server.get("listen", [{}])],
        cors_origins=[o.rstrip("/") for o in origins],
        data_dir=Path(server.get("data_dir", "~/.local/share/my-voice")).expanduser(),
        stt=_engine(data, "stt"), tts=tts, retention=retention, consumers=consumers,
        claude_model=data.get("driver", {}).get("claude-code", {}).get("model"),
        tts_chunking=Chunking.from_options(tts.options),
        tts_pause_ms=_option(tts.options, "pause_ms", 0, pause_ms),
        tts_join_silence_ms=_option(tts.options, "join_silence_ms", 220, join_silence_ms),
    )
