import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

FAKES = Path(__file__).parent / "fakes"
API_KEY = "test-api-key-1234567890"
OTHER_KEY = "other-api-key-1234567890"
SECRET = "test-secret"
ORIGIN = "https://console.example"


def secret_file(path: Path, value: str) -> Path:
    path.write_text(value + "\n")
    path.chmod(0o600)
    return path


class World:
    """A real config file on disk, loaded by the production loader, with fake engines/claude/plugin."""

    def __init__(self, root: Path, tts_options: str = ""):
        self.root = root
        self.plugin_dir = root / "plugin"
        self.plugin_dir.mkdir()
        api = secret_file(root / "api.key", API_KEY)
        other = secret_file(root / "other.key", OTHER_KEY)
        webhook = secret_file(root / "hook.secret", SECRET)
        manifest = root / "plugin.toml"
        manifest.write_text(
            f'name = "typ-fleet"\ncontract = "1"\nwebhook_secret_file = "{webhook}"\n'
            f'[mcp]\ncommand = ["{sys.executable}", "{FAKES / "fake_plugin.py"}"]\n'
            f'env = {{ FAKE_PLUGIN_DIR = "{self.plugin_dir}" }}\n')
        self.config_path = root / "my-voice.toml"
        self.config_path.write_text(
            f'[server]\ncors_origins = ["{ORIGIN}"]\ndata_dir = "{root / "data"}"\n'
            '[stt]\nengine = "fake"\nmodel = "fake-stt"\n'
            '[tts]\nengine = "fake"\nmodel = "fake-tts"\ndefault_voice = "fake_a"\n'
            f'{tts_options}\n'
            f'[[consumers]]\nname = "typ-fleet"\napi_key_file = "{api}"\nmanifest = "{manifest}"\n'
            f'[[consumers]]\nname = "plain"\napi_key_file = "{other}"\n')

    def calls(self, tool=None):
        p = self.plugin_dir / "plugin.jsonl"
        rows = [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []
        return [r for r in rows if tool is None or r["tool"] == tool]

    def claude(self, kind=None):
        p = self.plugin_dir / "claude.jsonl"
        rows = [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []
        return [r for r in rows if kind is None or r["kind"] == kind]


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


@pytest.fixture
def app(world):
    from my_voice.app import create_app
    from my_voice.config import load_config
    return create_app(load_config(world.config_path))


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def new_session(client, mode="converse", key=API_KEY, owner="mild", target="ship:raven", **extra):
    r = client.post("/v1/sessions", headers=bearer(key),
                    json={"owner": owner, "target": target, "mode": mode, **extra})
    assert r.status_code == 200, r.text
    d = r.json()
    return d["session"]["id"], d["token"], d


def audio(text: str) -> bytes:
    """PCM the fake STT engine reads back as `text`."""
    b = text.encode()
    return b + b"\0" * (len(b) % 2)


class Voice:
    """One connected widget."""

    def __init__(self, ws):
        self.ws = ws
        self.seen = []

    def until(self, kind, **match):
        while True:
            m = self.ws.receive_json()
            self.seen.append(m)
            if m["type"] == kind and all(m.get(k) == v for k, v in match.items()):
                return m

    def say_utterance(self, text):
        """Speak and collect every message of that turn (state is last)."""
        self.ws.send_json({"type": "utterance_start"})
        self.ws.send_bytes(audio(text))
        self.ws.send_json({"type": "utterance_end"})
        got = []
        self.until("user_final")
        got.append(self.seen[-1])
        while True:
            m = self.ws.receive_json()
            self.seen.append(m)
            got.append(m)
            if m["type"] == "state":
                return got


def of(messages, kind):
    return [m for m in messages if m["type"] == kind]


@pytest.fixture
def connect(client):
    from contextlib import contextmanager

    @contextmanager
    def _connect(sid, token, origin=ORIGIN):
        headers = {"origin": origin} if origin else {}
        with client.websocket_connect(f"/v1/sessions/{sid}/stream", headers=headers) as ws:
            ws.send_json({"type": "auth", "token": token})
            v = Voice(ws)
            v.ready = v.until("ready")
            v.until("state")
            yield v

    return _connect
