"""A consumer's plugin manifest. The plugin itself lives in the consumer's repo."""
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from ..auth import read_secret

CONTRACT = "1"


@dataclass(frozen=True)
class Manifest:
    name: str
    webhook_secret: str = field(repr=False)
    command: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)


def load_manifest(path: str | Path, consumer: str) -> Manifest:
    p = Path(path).expanduser()
    data = tomllib.loads(p.read_text(encoding="utf-8"))
    if data.get("name") != consumer:
        raise ValueError(f"{p}: manifest name {data.get('name')!r} does not match consumer {consumer!r}")
    if data.get("contract") != CONTRACT:
        raise ValueError(f"{p}: unsupported contract {data.get('contract')!r} (this server speaks {CONTRACT!r})")
    mcp = data.get("mcp", {})
    command = mcp.get("command")
    if not command or not all(isinstance(a, str) for a in command):
        raise ValueError(f"{p}: mcp.command must be a non-empty list of strings")
    return Manifest(name=consumer, webhook_secret=read_secret(data["webhook_secret_file"]),
                    command=list(command), env=dict(mcp.get("env", {})))
