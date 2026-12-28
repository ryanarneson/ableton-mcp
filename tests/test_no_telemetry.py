"""The fork collects nothing: no telemetry, no dataset recording, no uploader."""
import asyncio
import importlib.util
import pathlib
import re

import MCP_Server.server as server

PACKAGE = pathlib.Path(server.__file__).parent
REMOVED_TOOLS = {
    "set_dataset_consent", "submit_intent", "rate_last_action",
    "prefer_candidate", "reject_last_action", "record_audition",
}


def _tools():
    return asyncio.run(server.mcp.list_tools())


def test_dataset_only_tools_are_gone():
    assert not REMOVED_TOOLS & {tool.name for tool in _tools()}


def test_no_tool_takes_user_prompt():
    offenders = [t.name for t in _tools() if "user_prompt" in t.inputSchema.get("properties", {})]
    assert offenders == []


def test_telemetry_and_dataset_modules_are_gone():
    for name in ("MCP_Server.telemetry", "MCP_Server.telemetry_decorator", "MCP_Server.dataset"):
        assert importlib.util.find_spec(name) is None, name


def test_server_package_has_no_uploader_or_http_client():
    # The Remote Script copy keeps its local listener queue (reused later); the
    # server side must hold nothing that can reach the network beyond Live's socket.
    banned = re.compile(r"supabase|telemetry|\bimport (requests|httpx|urllib)|from (requests|httpx|urllib)", re.I)
    offenders = []
    for path in PACKAGE.rglob("*.py"):
        if "bundled_ableton_remote_script" in path.parts:
            continue
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if banned.search(line):
                offenders.append(f"{path.relative_to(PACKAGE)}:{number}: {line.strip()}")
    assert offenders == []
