import sys
from pathlib import Path

from fastmcp import Client

from agentic_trader_mcp.server import NATIVE_TOOLS, build_server

FAKE = str(Path(__file__).with_name("fake_server.py"))


def specs(**over):
    base = {"fake": {"enabled": True, "command": sys.executable, "args": [FAKE], "env": {}}}
    base["fake"].update(over)
    return base


async def test_native_tools_listed_without_subservers():
    async with Client(build_server({}, maintenance=False)) as c:
        names = {t.name for t in await c.list_tools()}
    assert {f.__name__ for f in NATIVE_TOOLS} <= names
    assert "health_check" in names


async def test_subserver_mounted_and_write_tools_hidden(monkeypatch):
    monkeypatch.setattr("agentic_trader_mcp.config.BLOCKED_TOOLS", {"fake": {"create_post"}})
    async with Client(build_server(specs(), maintenance=False)) as c:
        names = {t.name for t in await c.list_tools()}
        assert "fake_search_reddit" in names
        assert "fake_create_post" not in names
        res = await c.call_tool("fake_search_reddit", {"query": "NVDA", "subreddit": "stocks"})
        assert "r/stocks" in res.content[0].text


async def test_blocked_tool_cannot_be_called(monkeypatch):
    monkeypatch.setattr("agentic_trader_mcp.config.BLOCKED_TOOLS", {"fake": {"create_post"}})
    async with Client(build_server(specs(), maintenance=False)) as c:
        try:
            await c.call_tool("fake_create_post", {"subreddit": "x", "title": "y"})
        except Exception:
            return
    raise AssertionError("blocked tool was callable")


async def test_missing_command_does_not_break_server():
    async with Client(build_server(specs(command="definitely-not-installed-xyz"), maintenance=False)) as c:
        health = await c.call_tool("health_check", {})
    data = health.data
    assert "not installed" in data["bundled_servers"]["fake"]["status"]


async def test_disabled_subserver():
    async with Client(build_server(specs(enabled=False), maintenance=False)) as c:
        names = {t.name for t in await c.list_tools()}
    assert not any(n.startswith("fake_") for n in names)


async def test_allowlist_limits_tools(monkeypatch):
    monkeypatch.setattr("agentic_trader_mcp.config.BLOCKED_TOOLS", {"fake": {"create_post"}})
    monkeypatch.setattr("agentic_trader_mcp.config.ALLOWED_TOOLS", {"fake": {"search_reddit", "create_post"}})
    async with Client(build_server(specs(), maintenance=False)) as c:
        names = {t.name for t in await c.list_tools()}
    assert "fake_search_reddit" in names
    assert "fake_create_post" not in names  # blocklist still wins over the allowlist


def test_openbb_config_points_into_project(tmp_path, monkeypatch):
    import tomllib
    from agentic_trader_mcp import config
    monkeypatch.setattr(config, "OPENBB_DATA_DIR", tmp_path / "OpenBBUserData")
    monkeypatch.setattr(config, "OPENBB_CONFIG_FILE", tmp_path / "openbb.toml")
    prefs = tomllib.loads(config.write_openbb_config().read_text())["user"]["preferences"]
    assert prefs["data_directory"] == str(tmp_path / "OpenBBUserData")
    assert prefs["cache_directory"] == str(tmp_path / "OpenBBUserData" / "cache")
    assert config.SUBSERVERS["openbb"]["env"]["OPENBB_CONFIG"].endswith("openbb.toml")
