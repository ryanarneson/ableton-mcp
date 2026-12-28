"""capture_midi: reports the clips Live created, fails when there is nothing."""
import json
import types

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from tests.fake_live_set import (  # noqa: F401  (live, policy and script_info are fixtures)
    TOOLS, Device, DeviceHolder, Scene, Track, call, device_ids, live, policy, run, script_info)
from tests.test_clip_notes import fake_conn  # noqa: F401  (fixture)
from tests.test_clip_notes import _script_capabilities_available  # noqa: F401  (autouse fixture)
from tests.test_remote_script_bridge import _load_script_module


# ── capture_midi ──────────────────────────────────────────────────────────────

def test_capture_to_session_reports_the_new_clip(live):
    rs, inst, song = live
    result = run(inst, "capture_midi", destination="session")
    assert song.calls == [("capture_midi", 1)]
    assert result["new_session_clips"] == [
        {"track_index": 0, "clip_index": 1, "name": "Captured",
         "target_id": inst._identity_for(song.tracks[0].clip_slots[1].clip)}]
    assert result["new_arrangement_clips"] == []


def test_capture_to_arrangement_reports_which_track_gained_a_clip(live):
    rs, inst, song = live
    result = run(inst, "capture_midi", destination="arrangement")
    assert song.calls == [("capture_midi", 2)]
    assert result["new_arrangement_clips"] == [{"track_index": 1, "count": 1}]
    assert result["new_session_clips"] == []


def test_capture_defaults_to_lives_own_choice_of_destination(live):
    rs, inst, song = live
    run(inst, "capture_midi")
    assert song.calls == [("capture_midi", 0)]


def test_nothing_to_capture_is_an_error(live):
    rs, inst, song = live
    song.can_capture_midi = False
    with pytest.raises(RuntimeError, match="Nothing to capture"):
        run(inst, "capture_midi")
    assert song.calls == []


def test_capture_that_produced_no_clip_is_an_error(live):
    rs, inst, song = live
    song.capture_midi = lambda destination: None
    with pytest.raises(rs.CommandFailure, match="completion_timeout|not observed"):
        run(inst, "capture_midi")


def test_capture_rejects_an_unknown_destination(live):
    rs, inst, song = live
    with pytest.raises(RuntimeError):
        run(inst, "capture_midi", destination="clip")
    assert song.calls == []


def test_capture_obeys_the_structure_switch(live, policy):
    rs, inst, song = live
    policy({"allow": {"structure": False}})
    with pytest.raises(RuntimeError, match="refuses structure"):
        run(inst, "capture_midi")
    assert song.calls == []


# ── MCP tools ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", ['capture_midi'])
def test_tools_are_registered_and_known_to_the_script(name):
    assert name in TOOLS
    assert name in _load_script_module().SCRIPT_CAPABILITIES


@pytest.mark.parametrize("name, arguments, sent", [
    ("capture_midi", {}, {}),
    ("capture_midi", {"destination": "arrangement"}, {"destination": "arrangement"}),
])
def test_tools_send_exactly_what_was_given(fake_conn, name, arguments, sent):
    conn = fake_conn(response={"ok": True})
    assert json.loads(call(name, **arguments)) == {"ok": True}
    assert conn.sent == [(name, sent)]


@pytest.mark.parametrize("name, arguments", [
    ("capture_midi", {"destination": "clip"}),
])
def test_bad_arguments_never_reach_live(fake_conn, name, arguments):
    conn = fake_conn(response={})
    with pytest.raises(ToolError):
        call(name, **arguments)
    assert conn.sent == []
