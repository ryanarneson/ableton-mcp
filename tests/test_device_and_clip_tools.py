"""The tools for building device chains, clip properties, plugin preflight and
file-based edits pass typed arguments through, and refuse a file path that
cannot be right on the machine running Live before anything is sent."""
import json

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from tests.fake_live_set import TOOLS, call, script_info  # noqa: F401  (fixtures)
from tests.test_clip_notes import fake_conn  # noqa: F401  (fixture)
from tests.test_clip_notes import _script_capabilities_available  # noqa: F401  (autouse fixture)

WSL_PATH = "/mnt/c/Samples/rain.wav"
WINDOWS_PATH = "C:\\Samples\\rain.wav"


def test_edit_device_insert_sends_only_what_was_given(fake_conn):
    conn = fake_conn(response={"ok": True})
    call("edit_device", action="insert", track_index=2, target_id="t", device_name="Utility", chain_path=[0, 1])
    assert conn.sent == [("edit_device", {"action": "insert", "track_index": 2, "target_id": "t",
                                         "device_name": "Utility", "chain_path": [0, 1]})]


def test_edit_rack_and_property_tools_address_a_device(fake_conn):
    conn = fake_conn(response={"ok": True})
    call("edit_rack", action="recall_variation", track_index=1, target_id="t", device_path=[0], device_id="d", variation_index=2)
    call("set_device_property", track_index=1, target_id="t", device_path=[0], device_id="d", property="routing_mode_index", option="Serial")
    call("get_device_properties", track_index=1, device_path=[0])
    assert conn.sent[0] == ("edit_rack", {"action": "recall_variation", "track_index": 1, "target_id": "t",
                                          "device_path": [0], "device_id": "d", "variation_index": 2})
    assert conn.sent[1][1]["option"] == "Serial" and "value" not in conn.sent[1][1]
    assert conn.sent[2] == ("get_device_properties", {"track_index": 1, "device_path": [0]})


def test_a_property_value_can_be_false_or_zero(fake_conn):
    conn = fake_conn(response={"ok": True})
    call("set_device_property", track_index=1, target_id="t", device_path=[0], device_id="d", property="env_listen", value=False)
    call("set_device_property", track_index=1, target_id="t", device_path=[0], device_id="d", property="routing_mode_index", value=0)
    assert conn.sent[0][1]["value"] is False and conn.sent[1][1]["value"] == 0


def test_sidechain_routing_is_one_call(fake_conn):
    conn = fake_conn(response={"ok": True})
    call("set_device_routing", track_index=1, target_id="t", device_path=[2], device_id="d",
         input_type="Kick", input_channel="Post FX", sidechain_on=True)
    assert conn.sent[0][1] == {"track_index": 1, "target_id": "t", "device_path": [2], "device_id": "d",
                               "input_type": "Kick", "input_channel": "Post FX", "sidechain_on": True}


def test_monitoring_travels_with_track_routing(fake_conn):
    conn = fake_conn(response={"ok": True})
    call("set_track_routing", track_index=1, target_id="t", monitoring="in")
    assert conn.sent[0][1]["monitoring"] == "in"
    assert TOOLS["set_track_routing"].inputSchema["properties"]["monitoring"]["anyOf"][0]["enum"] == ["in", "auto", "off"]


def test_clip_properties_are_typed(fake_conn):
    conn = fake_conn(response={"ok": True})
    call("set_clip_properties", track_index=1, target_id="t", location="session", clip_index=0, gain=0.5, looping=False)
    assert conn.sent[0] == ("set_clip_properties", {"track_index": 1, "target_id": "t", "location": "session",
                                                    "clip_index": 0, "gain": 0.5, "looping": False})
    assert "pitch_coarse" in TOOLS["set_clip_properties"].inputSchema["properties"]


def test_find_plugins_sends_the_names(fake_conn):
    conn = fake_conn(response={"missing": []})
    call("find_plugins", names=["Vital", "PaulXStretch"])
    assert conn.sent == [("find_plugins", {"names": ["Vital", "PaulXStretch"]})]


@pytest.mark.parametrize("tool, arguments", [
    ("edit_arrangement_clip", {"action": "create_audio", "track_index": 1, "target_id": "t", "start_time": 0.0, "file_path": WSL_PATH}),
    ("edit_simpler", {"track_index": 1, "target_id": "t", "device_path": [0], "device_id": "d", "sample_path": WSL_PATH}),
])
def test_a_path_live_cannot_read_is_refused_before_sending(fake_conn, script_info, tool, arguments):
    script_info(platform="win32")
    conn = fake_conn(response={"ok": True})
    with pytest.raises(ToolError, match="Live would know it as"):
        call(tool, **arguments)
    assert conn.sent == []
    key = "file_path" if "file_path" in arguments else "sample_path"
    call(tool, **dict(arguments, **{key: WINDOWS_PATH}))
    assert conn.sent[0][1][key] == WINDOWS_PATH


def test_a_batch_checks_those_paths_too(fake_conn, script_info):
    script_info(platform="win32")
    conn = fake_conn(response={"ok": True})
    with pytest.raises(ToolError, match="Item 0"):
        call("batch", operations=[{"command": "edit_simpler", "params": {"sample_path": WSL_PATH}}])
    assert conn.sent == []
