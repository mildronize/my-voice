"""One persistent `claude -p` stream-json process per session (contract section 7)."""
import asyncio
import hashlib
import json
import os
import re
from collections.abc import Callable
from pathlib import Path

from ..env import child_env

TURN_TIMEOUT = 120.0
SAY_RE = re.compile(r'"say"\s*:\s*"((?:[^"\\]|\\.)*)"')


class DriverError(Exception):
    pass


class DriverExited(DriverError):
    """The process ended without answering, as it does when it cannot resume a conversation."""


def tool_args(tools: dict | None, state_dir: Path) -> list[str]:
    """Flags for the plugin's tool grant. Built-in tools stay off unless `allowed_tools` names them."""
    tools = tools or {}
    allowed = [str(t) for t in tools.get("allowed_tools") or []]
    builtins = dict.fromkeys(t.split("(")[0].strip() for t in allowed if not t.startswith("mcp__"))
    args = ["--tools", ",".join(builtins)]
    if tools.get("mcp_config"):
        body = json.dumps(tools["mcp_config"], sort_keys=True)
        path = state_dir / f"mcp-{hashlib.sha256(body.encode()).hexdigest()[:16]}.json"
        fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(body)
        args += ["--mcp-config", str(path)]
    if allowed:
        args += ["--allowedTools", ",".join(allowed)]
    denied = [str(t) for t in tools.get("disallowed_tools") or []]
    if denied:
        args += ["--disallowedTools", ",".join(denied)]
    return args


class ClaudeProcess:
    def __init__(self, command: list[str], env: dict[str, str], *, system_prompt: str, session_id: str,
                 resume: bool, cwd: Path, tools: dict | None = None, model: str | None = None,
                 timeout: float = TURN_TIMEOUT):
        cwd.mkdir(parents=True, exist_ok=True)
        self.argv = [*command, "-p", "--input-format", "stream-json", "--output-format", "stream-json",
                     "--include-partial-messages", "--verbose", "--strict-mcp-config",
                     "--setting-sources", "", "--system-prompt", system_prompt, *tool_args(tools, cwd)]
        if model and "--model" not in command:
            self.argv += ["--model", model]
        self.argv += ["--resume" if resume else "--session-id", session_id]
        self.env, self.cwd, self.timeout = env, cwd, timeout
        self.resumed, self.turns, self.proc, self._stderr = resume, 0, None, b""

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def start(self):
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *self.argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, cwd=self.cwd, env=child_env(os.environ, self.env),
                limit=16 * 1024 * 1024)
        except OSError as e:
            raise DriverError(f"cannot start claude: {e.strerror}") from None
        self._drain = asyncio.create_task(self._read_stderr())

    async def _read_stderr(self):
        while chunk := await self.proc.stderr.read(4096):
            self._stderr = (self._stderr + chunk)[-2000:]

    async def ask(self, content: str, on_say: Callable[[str], None] | None = None) -> str:
        """One turn. Calls on_say as soon as the "say" field is complete; returns the whole reply."""
        try:
            return await asyncio.wait_for(self._ask(content, on_say), self.timeout)
        except TimeoutError:
            await self.close()
            raise DriverError("claude did not answer in time") from None
        except (ConnectionError, ValueError) as e:
            await self.close()
            raise DriverError(f"claude stream failed: {type(e).__name__}") from None
        except asyncio.CancelledError:
            await self.close()
            raise

    async def _ask(self, content, on_say):
        line = {"type": "user", "message": {"role": "user", "content": content}}
        self.proc.stdin.write(json.dumps(line).encode() + b"\n")
        await self.proc.stdin.drain()
        buf, said = "", False
        while raw := await self.proc.stdout.readline():
            d = json.loads(raw)
            if d.get("type") == "stream_event":
                ev = d.get("event", {})
                if ev.get("type") == "message_start":
                    buf = ""
                elif ev.get("type") == "content_block_delta" and ev["delta"].get("type") == "text_delta":
                    buf += ev["delta"]["text"]
                    if not said and on_say and (m := SAY_RE.search(buf)):
                        said = True
                        try:
                            on_say(json.loads(f'"{m.group(1)}"'))
                        except ValueError:
                            said = False
            elif d.get("type") == "result":
                if d.get("is_error") or d.get("subtype") != "success":
                    raise DriverError(f"claude returned an error: {str(d.get('result') or d.get('subtype'))[:300]}")
                self.turns += 1
                return str(d.get("result", ""))
        await self.proc.wait()
        await self._drain
        raise DriverExited(f"claude exited ({self.proc.returncode}): "
                          f"{self._stderr.decode(errors='replace').strip()[-300:]}")

    async def close(self):
        if not self.alive:
            return
        self.proc.stdin.close()
        try:
            await asyncio.wait_for(self.proc.wait(), 3)
        except TimeoutError:
            self.proc.kill()
            await self.proc.wait()
