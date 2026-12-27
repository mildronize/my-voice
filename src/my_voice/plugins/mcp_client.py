"""Calls a plugin's MCP tools over stdio. One process per call: calls are rare and a
plugin that hangs or dies cannot poison the next one."""
import json
import os
from dataclasses import dataclass, field

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from ..env import child_env
from .manifest import Manifest

TIMEOUT = 30.0


class PluginError(Exception):
    pass


@dataclass(frozen=True)
class Runner:
    command: list[str]
    env: dict[str, str] = field(default_factory=dict)
    profile_used: str | None = None
    tools: dict | None = None


@dataclass(frozen=True)
class Context:
    system_prompt: str = ""
    boost: list[str] = field(default_factory=list)


class Plugin:
    def __init__(self, manifest: Manifest, timeout: float = TIMEOUT):
        self.manifest, self.timeout = manifest, timeout

    async def _call(self, tool: str, arguments: dict) -> dict:
        m = self.manifest
        params = StdioServerParameters(command=m.command[0], args=m.command[1:],
                                       env=child_env(os.environ, m.env))
        try:
            with anyio.fail_after(self.timeout):
                async with stdio_client(params) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        result = await session.call_tool(tool, arguments)
        except Exception as e:
            while isinstance(e, BaseExceptionGroup):
                e = e.exceptions[0]
            raise PluginError(f"{m.name} plugin {tool} failed: {type(e).__name__}: {e}") from None
        text = "".join(getattr(c, "text", "") for c in result.content)
        if result.is_error:
            raise PluginError(text or f"{m.name} plugin {tool} failed")
        try:
            data = json.loads(text)
            assert isinstance(data, dict)
        except (ValueError, AssertionError):
            raise PluginError(f"{m.name} plugin {tool} returned no JSON object") from None
        return data

    async def resolve_runner(self, provider: str, profile: str | None, target: str, owner: str) -> Runner:
        args = {"provider": provider, "target": target, "owner": owner}
        if profile:
            args["profile"] = profile
        d = await self._call("resolve_runner", args)
        command = d.get("command")
        if not isinstance(command, list) or not command or not all(isinstance(a, str) for a in command):
            raise PluginError("resolve_runner returned no command")
        return Runner(command=command, env={str(k): str(v) for k, v in (d.get("env") or {}).items()},
                      profile_used=d.get("profile_used"), tools=d.get("tools") or None)

    async def deliver(self, target: str, text: str, owner: str, session_id: str, ref: str) -> bool:
        """True when the target holds the message for later. An older plugin does not say."""
        d = await self._call("deliver", {"target": target, "text": text, "owner": owner,
                                         "session_id": session_id, "ref": ref})
        return d.get("held") is True

    async def context(self, target: str) -> Context:
        d = await self._call("context", {"target": target})
        return Context(system_prompt=str(d.get("system_prompt") or ""),
                       boost=[w for w in d.get("boost") or [] if isinstance(w, str)])
