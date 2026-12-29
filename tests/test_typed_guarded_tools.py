"""The guarded tools are registered and expose real, typed parameters."""
import asyncio
import json

import pytest
from mcp.server.fastmcp.exceptions import ToolError

import MCP_Server.server as server
from MCP_Server.integration_tools import DESCRIPTIONS
from tests.test_clip_notes import fake_conn  # noqa: F401  (fixture)
from tests.test_clip_notes import _script_capabilities_available  # noqa: F401  (autouse fixture)
from tests.test_remote_script_bridge import _load_script_module

TOOLS = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}


def call(name, **arguments):
    content = asyncio.run(server.mcp.call_tool(name, arguments))
    blocks = content[0] if isinstance(content, tuple) else content
    return blocks[0].text


def test_all_guarded_tools_are_registered():
    """Regression: removing telemetry once dropped the registration call."""
    assert len(DESCRIPTIONS) == 65
    assert set(DESCRIPTIONS) <= set(TOOLS)


def test_registered_tool_set_is_the_expected_size():
    assert len(TOOLS) == 95


@pytest.mark.parametrize("name", sorted(DESCRIPTIONS))
def test_no_guarded_tool_takes_a_free_form_params_dict(name):
    properties = TOOLS[name].inputSchema.get("properties", {})
    assert "params" not in properties
    assert TOOLS[name].description == DESCRIPTIONS[name]


@pytest.mark.parametrize("name", sorted(DESCRIPTIONS))
def test_every_guarded_tool_matches_a_script_command(name):
    from MCP_Server.integration_tools import SERVER_SIDE_TOOLS
    assert (name in _load_script_module().SCRIPT_CAPABILITIES) != (name in SERVER_SIDE_TOOLS)


def test_schema_carries_names_types_enums_and_required_fields():
    schema = TOOLS["set_track_mixer"].inputSchema
    assert set(schema["required"]) == {"track_index", "target_id"}
    assert schema["properties"]["track_type"]["enum"] == ["track", "return", "master"]
    assert "description" in schema["properties"]["volume_db"]
    assert "action" in TOOLS["edit_structure"].inputSchema["required"]
    assert "create_track" in json.dumps(TOOLS["edit_structure"].inputSchema)


def test_unset_parameters_are_not_sent(fake_conn):
    conn = fake_conn(response={"ok": True})
    assert json.loads(call("set_track_mixer", track_index=2, target_id="t", volume_db="silence", mute=True)) == {"ok": True}
    assert conn.sent == [("set_track_mixer", {
        "track_index": 2, "track_type": "track", "target_id": "t", "volume_db": "silence", "mute": True})]


def test_false_and_zero_are_sent(fake_conn):
    conn = fake_conn(response={})
    call("set_track_mixer", track_index=0, target_id="t", mute=False, panning=0.0)
    assert conn.sent[0][1]["mute"] is False and conn.sent[0][1]["panning"] == 0.0


def test_tools_without_parameters_send_an_empty_dict(fake_conn):
    conn = fake_conn(response={})
    call("get_transport")
    assert conn.sent == [("get_transport", {})]


def test_song_settings_send_only_what_was_given(fake_conn):
    conn = fake_conn(response={})
    call("set_song_settings", tempo=120.0, metronome=False)
    assert conn.sent == [("set_song_settings", {"tempo": 120.0, "metronome": False})]


def test_nested_values_pass_through_unchanged(fake_conn):
    conn = fake_conn(response={})
    call("set_device_parameter_value", track_index=1, target_id="t", device_path=[0, 1, 2],
         device_id="d", parameter_index=3, parameter_id="p", display_value="1 kHz")
    assert conn.sent[0][1] == {
        "track_index": 1, "track_type": "track", "target_id": "t", "device_path": [0, 1, 2],
        "device_id": "d", "parameter_index": 3, "parameter_id": "p", "display_value": "1 kHz"}
    edits = [{"note_id": 7, "velocity": 90}]
    call("modify_notes", track_index=0, target_id="t", location="session", clip_index=0, clip_id="c", notes=edits)
    assert conn.sent[1][1]["notes"] == edits


@pytest.mark.parametrize("name, arguments", [
    ("set_track_mixer", {"track_index": 0}),                                       # target_id missing
    ("get_mixer_state", {"track_type": "group"}),                                  # not in the enum
    ("get_notes", {"track_index": 0, "location": "timeline", "clip_index": 0}),    # not in the enum
    ("set_song_settings", {"signature_denominator": 3}),
    ("get_transport", {"params": {}}),                                             # the old shape
])
def test_bad_arguments_are_rejected_before_reaching_live(fake_conn, name, arguments):
    conn = fake_conn(response={})
    with pytest.raises(ToolError):
        call(name, **arguments)
    assert conn.sent == []


def test_an_outdated_argument_shape_cannot_silently_read_the_wrong_track(fake_conn):
    conn = fake_conn(response={})
    with pytest.raises(ToolError):
        call("get_mixer_state", params={"track_index": 3})
    assert conn.sent == []
    assert TOOLS["get_mixer_state"].inputSchema["additionalProperties"] is False


def test_script_errors_become_tool_errors(fake_conn):
    fake_conn(raise_exc=server.AbletonCommandError("Target identity changed; read the target again"))
    with pytest.raises(ToolError, match="Target identity changed"):
        call("get_mixer_state")


# ── handshake on every new connection ────────────────────────────────────────

class _FakeLiveConnection:
    """Stands in for AbletonConnection: connects, and answers get_script_info."""
    version = "0.0.0"

    def __init__(self, host, port, secret=None):
        self.sock = None

    def connect(self):
        return True

    def disconnect(self):
        pass

    def send_command(self, command, params=None):
        assert command == "get_script_info"
        return {"script_version": self.version, "capabilities": ["get_mixer_state"]}


def test_a_new_connection_refreshes_the_capability_cache(monkeypatch, real_get_connection):
    """Live may start after the server, or restart with another script version."""
    from MCP_Server import script_handshake

    monkeypatch.setattr(script_handshake, "_script_info", None)
    monkeypatch.setattr(script_handshake, "_handshake_done", False)
    monkeypatch.setattr(server, "AbletonConnection", _FakeLiveConnection)
    assert script_handshake.script_has_capability("get_mixer_state") is False

    monkeypatch.setattr(_FakeLiveConnection, "version", "9.9.9")
    real_get_connection()
    assert script_handshake.script_has_capability("get_mixer_state") is True
    assert script_handshake.get_cached_script_info()["script_version"] == "9.9.9"

    # sock is None on the fake, so the next call counts as a reconnect.
    monkeypatch.setattr(_FakeLiveConnection, "version", "9.9.10")
    real_get_connection()
    assert script_handshake.get_cached_script_info()["script_version"] == "9.9.10"
