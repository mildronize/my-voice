"""The claude driver's process environment and flags, and the plugin loader over real MCP stdio."""
import asyncio
import json
import sys

import pytest
from conftest import FAKES, secret_file

from my_voice.drivers.claude_code import ClaudeProcess, child_env, tool_args
from my_voice.plugins.manifest import load_manifest
from my_voice.plugins.mcp_client import Plugin, PluginError


def test_child_env_strips_typ_and_claude_variables():
    parent = {"TYP_CREW_NAME": "freya", "TYP_AUTH_CLIENT_SECRET": "x", "CLAUDECODE": "1",
              "CLAUDE_CODE_SESSION_ID": "s", "CLAUDE_CODE_MESSAGING_TOKEN": "t",
              "CLAUDE_CONFIG_DIR": "/parent", "HOME": "/h", "PATH": "/bin", "ANTHROPIC_API_KEY": "k"}
    env = child_env(parent, {"CLAUDE_CONFIG_DIR": "/runner", "X": "1"})
    assert env == {"HOME": "/h", "PATH": "/bin", "ANTHROPIC_API_KEY": "k",
                   "CLAUDE_CONFIG_DIR": "/runner", "X": "1"}


def test_the_spawned_process_gets_the_stripped_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("TYP_SHIP_URL", "http://x")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "abc")
    log = tmp_path / "c.jsonl"

    async def run():
        p = ClaudeProcess([sys.executable, str(FAKES / "fake_claude.py")], {"FAKE_CLAUDE_LOG": str(log)},
                          system_prompt="sys", session_id="11111111-1111-1111-1111-111111111111",
                          resume=False, cwd=tmp_path)
        await p.start()
        heard = []
        out = await p.ask(json.dumps({"kind": "user_speech", "text": "hi", "current_draft": ""}), heard.append)
        await p.close()
        return heard, out

    heard, out = asyncio.run(run())
    assert heard == ["รับทราบค่ะ"] and json.loads(out)["draft"] == "hi"
    start = json.loads(log.read_text().splitlines()[0])
    assert not [k for k in start["env"] if k.startswith("TYP_") or k in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID")]
    argv = start["argv"]
    for flag in ("--strict-mcp-config", "--include-partial-messages", "--verbose", "-p"):
        assert flag in argv
    assert argv[argv.index("--setting-sources") + 1] == "" and argv[argv.index("--tools") + 1] == ""


def test_tool_args_only_opens_builtins_the_plugin_names(tmp_path):
    assert tool_args(None, tmp_path) == ["--tools", ""]
    a = tool_args({"allowed_tools": ["mcp__fleet__peek"]}, tmp_path)
    assert a[:2] == ["--tools", ""]
    a = tool_args({"allowed_tools": ["Bash(ship ls:*)", "Bash(ship peek:*)", "Read", "mcp__a__b"],
                   "mcp_config": {"mcpServers": {}}}, tmp_path)
    assert a[:2] == ["--tools", "Bash,Read"]
    path = a[a.index("--mcp-config") + 1]
    assert json.loads(open(path).read()) == {"mcpServers": {}}


def plugin(tmp_path, monkeypatch=None):
    secret = secret_file(tmp_path / "s", "hook")
    m = tmp_path / "p.toml"
    m.write_text(f'name = "typ-fleet"\ncontract = "1"\nwebhook_secret_file = "{secret}"\n'
                 f'[mcp]\ncommand = ["{sys.executable}", "{FAKES / "fake_plugin.py"}"]\n'
                 f'env = {{ FAKE_PLUGIN_DIR = "{tmp_path}" }}\n')
    return Plugin(load_manifest(m, "typ-fleet"))


def test_plugin_tools_over_mcp_stdio(tmp_path, monkeypatch):
    monkeypatch.setenv("TYP_CREW_NAME", "freya")
    p = plugin(tmp_path)
    ctx = asyncio.run(p.context("ship:raven"))
    assert ctx.boost == ["เรเว่น"] and "ship:raven" in ctx.system_prompt
    r = asyncio.run(p.resolve_runner("claude-code", None, "ship:raven", "mild"))
    assert r.profile_used == "fake-default" and r.command[-1].endswith("fake_claude.py")
    (tmp_path / "deliver-fails").write_text("")
    with pytest.raises(PluginError, match="not running"):
        asyncio.run(p.deliver("ship:raven", "t", "mild", "sid", "mv-1"))
    envs = [json.loads(x)["env"] for x in (tmp_path / "plugin.jsonl").read_text().splitlines()]
    assert envs and all("TYP_CREW_NAME" not in e for e in envs)


def test_manifest_is_checked(tmp_path):
    plugin(tmp_path)
    m = tmp_path / "p.toml"
    with pytest.raises(ValueError, match="name"):
        load_manifest(m, "my-board")
    m.write_text(m.read_text().replace('contract = "1"', 'contract = "2"'))
    with pytest.raises(ValueError, match="contract"):
        load_manifest(m, "typ-fleet")


def test_secret_files_must_not_be_group_readable(world):
    from my_voice.config import load_config

    load_config(world.config_path)
    (world.root / "api.key").chmod(0o644)
    with pytest.raises(ValueError, match="0600"):
        load_config(world.config_path)
