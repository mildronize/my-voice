"""A consumer plugin over MCP stdio, for tests. Records every call it receives."""
import json
import os
import sys
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

HERE = Path(__file__).resolve().parent
STATE = Path(os.environ["FAKE_PLUGIN_DIR"])
server = MCPServer("fake-plugin")


def log(tool, **args):
    with open(STATE / "plugin.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"tool": tool, "args": args, "env": sorted(os.environ)}) + "\n")


@server.tool()
def resolve_runner(provider: str, target: str, owner: str, profile: str | None = None) -> str:
    log("resolve_runner", provider=provider, profile=profile, target=target, owner=owner)
    return json.dumps({
        "command": [sys.executable, str(HERE / "fake_claude.py")],
        "env": {"FAKE_CLAUDE_LOG": str(STATE / "claude.jsonl"), "RUNNER_MARK": "1"},
        "profile_used": "fake-default" if profile in (None, "missing") else profile,
        "tools": {"mcp_config": {"mcpServers": {}}, "allowed_tools": ["Bash(ship peek:*)", "mcp__x__y"],
                  "disallowed_tools": ["Write"]},
    })


@server.tool()
def deliver(target: str, text: str, owner: str, session_id: str, ref: str) -> str:
    log("deliver", target=target, text=text, owner=owner, session_id=session_id, ref=ref)
    if (STATE / "deliver-fails").exists():
        raise ToolError("crew is not running")
    answer = {"ref": ref}
    if (STATE / "deliver-held").exists():   # the JSON value this plugin puts in `held`
        answer["held"] = json.loads((STATE / "deliver-held").read_text())
    return json.dumps(answer)


@server.tool()
def context(target: str) -> str:
    log("context", target=target)
    if (STATE / "fail-context").exists():
        raise ValueError("no context today")
    return json.dumps({"system_prompt": "PLUGIN-FRAGMENT for " + target, "boost": ["เรเว่น"]})


server.run()
