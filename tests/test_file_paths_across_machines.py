"""File-path tools say whose disk they mean: the Live machine's or the MCP
server's. A path that cannot be right for that machine is refused unsent."""
import asyncio
import json

import pytest
from mcp.server.fastmcp.exceptions import ToolError

import MCP_Server.server as server
from MCP_Server.targets import Target
from tests.fake_live_set import TOOLS, call, script_info  # noqa: F401  (script_info is a fixture)
from tests.test_clip_notes import fake_conn  # noqa: F401  (fixture)
from tests.test_clip_notes import _script_capabilities_available  # noqa: F401  (autouse fixture)

CLIP_REPLY = {"name": "a", "length": 4.0, "is_warped": False}


def import_clip(path):
    return call("create_audio_clip", track_index=0, clip_index=0, path=path)


# ── create_audio_clip: the path is read by Live ──────────────────────────────

@pytest.mark.parametrize("platform, path", [
    ("win32", "C:\\Users\\me\\Music\\loop.wav"),
    ("win32", "d:/samples/loop.wav"),
    ("win32", "\\\\nas\\samples\\loop.wav"),
    ("darwin", "/Users/me/Music/loop.wav"),
])
def test_a_path_in_the_live_machines_own_form_is_sent_unchanged(fake_conn, script_info, platform, path):
    script_info(platform=platform)
    conn = fake_conn(response=CLIP_REPLY)
    import_clip(path)
    assert conn.sent == [("create_audio_clip", {"track_index": 0, "clip_index": 0, "path": path})]


@pytest.mark.parametrize("platform, path, hint", [
    ("win32", "/Users/me/Music/loop.wav", "Windows"),
    ("win32", "loop.wav", "Windows"),
    ("win32", "C:loop.wav", "Windows"),
    ("darwin", "C:\\Users\\me\\loop.wav", "macOS"),
    ("darwin", "Music/loop.wav", "macOS"),
    ("darwin", "~/Music/loop.wav", "macOS"),
])
def test_a_path_that_cannot_exist_on_the_live_machine_is_not_sent(fake_conn, script_info, platform, path, hint):
    script_info(platform=platform)
    conn = fake_conn(response=CLIP_REPLY)
    out = import_clip(path)
    assert conn.sent == []
    assert "machine running Live" in out and hint in out


def test_a_wsl_path_to_a_windows_live_is_refused_with_the_windows_form(fake_conn, script_info):
    script_info(platform="win32")
    conn = fake_conn(response=CLIP_REPLY)
    out = import_clip("/mnt/c/Users/me/Music/loop.wav")
    assert conn.sent == []
    assert "C:\\Users\\me\\Music\\loop.wav" in out


def test_a_script_that_does_not_report_its_platform_gets_the_path_as_given(fake_conn, script_info):
    script_info()
    conn = fake_conn(response=CLIP_REPLY)
    import_clip("loop.wav")
    assert conn.sent[0][1]["path"] == "loop.wav"


def test_the_import_tool_says_whose_disk_it_reads():
    assert "machine running Live" in TOOLS["create_audio_clip"].description


# ── recording and analysis: the MCP server's own machine ─────────────────────

@pytest.fixture
def target(monkeypatch):
    def choose(host):
        monkeypatch.setattr(server, "load_target", lambda: Target("t", host, 9877))
    return choose


def test_recording_is_refused_when_live_plays_on_another_machine(target, monkeypatch):
    target("10.0.0.20")
    recorded = []
    monkeypatch.setattr(server.audio, "record", lambda seconds, device: recorded.append(seconds) or "/tmp/x.wav")
    out = call("record_audio", seconds=2)
    assert recorded == []
    assert "another machine" in out


def test_recording_still_runs_when_live_is_local(target, monkeypatch):
    target("localhost")
    monkeypatch.setattr(server.audio, "record", lambda seconds, device: "/tmp/take.wav")
    assert "/tmp/take.wav" in call("record_audio", seconds=2)


def test_file_analysis_refuses_a_relative_path(monkeypatch):
    import MCP_Server.ears as ears
    seen = []
    monkeypatch.setattr(ears, "analyze", lambda path, **options: seen.append(path) or {})
    with pytest.raises(ToolError, match="machine running the MCP server"):
        call("analyze_audio_file", path="mix.wav")
    assert seen == []


def test_file_analysis_reads_an_absolute_path_on_the_servers_machine(monkeypatch, tmp_path):
    import MCP_Server.ears as ears
    seen = []
    monkeypatch.setattr(ears, "analyze", lambda path, **options: seen.append(path) or {"ok": True})
    wav = str(tmp_path / "mix.wav")
    assert json.loads(call("analyze_audio_file", path=wav)) == {"ok": True}
    assert seen == [wav]
    assert "machine running the MCP server" in TOOLS["analyze_audio_file"].description
