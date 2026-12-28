"""Creating return tracks through edit_structure, and set_track_color."""
import json
import types

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from tests.fake_live_set import (  # noqa: F401  (live, policy and script_info are fixtures)
    TOOLS, Device, DeviceHolder, Scene, Track, call, device_ids, live, policy, run, script_info)
from tests.test_clip_notes import fake_conn  # noqa: F401  (fixture)
from tests.test_clip_notes import _script_capabilities_available  # noqa: F401  (autouse fixture)
from tests.test_remote_script_bridge import _load_script_module


# ── return tracks ─────────────────────────────────────────────────────────────

def test_create_return_track_reports_the_new_return(live):
    rs, inst, song = live
    result = run(inst, "edit_structure", action="create_track", kind="return", name="Delay")
    assert [track.name for track in song.return_tracks] == ["A-Reverb", "Delay"]
    assert result["track_type"] == "return" and result["track_index"] == 1 and result["name"] == "Delay"
    assert result["target_id"] == inst._identity_for(song.return_tracks[1])
    assert len(song.tracks) == 2


def test_create_return_track_cannot_take_a_clip(live):
    rs, inst, song = live
    with pytest.raises(RuntimeError, match="MIDI track"):
        run(inst, "edit_structure", action="create_track", kind="return", clip_length=4)
    assert len(song.return_tracks) == 1


def test_failed_return_track_setup_removes_only_the_new_return(live):
    rs, inst, song = live
    existing = song.return_tracks[0]

    class Unnameable(Track):
        name = property(lambda self: "B-Return", lambda self, value: (_ for _ in ()).throw(RuntimeError("no rename")))

        def __init__(self):
            self.devices = []

    song.create_return_track = lambda: song.return_tracks.append(Unnameable())
    with pytest.raises(RuntimeError, match="no rename"):
        run(inst, "edit_structure", action="create_track", kind="return", name="Delay")
    assert song.return_tracks == [existing]


# ── track colour ──────────────────────────────────────────────────────────────

def test_colour_by_palette_index(live):
    rs, inst, song = live
    track = song.tracks[1]
    result = run(inst, "set_track_color", track_index=1, target_id=inst._identity_for(track), color_index=2)
    assert track.color == 0x0000FF
    assert result["color"] == "#0000ff" and result["color_index"] == 2


def test_colour_by_rgb_reports_the_palette_colour_live_kept(live):
    rs, inst, song = live
    track = song.tracks[0]
    result = run(inst, "set_track_color", track_index=0, target_id=inst._identity_for(track), color="#10F020")
    assert track.color == 0x00FF00
    assert result["color"] == "#00ff00" and result["color_index"] == 1
    assert result["requested_color"] == "#10f020" and result["snapped_to_palette"] is True


def test_exact_palette_rgb_is_not_reported_as_snapped(live):
    rs, inst, song = live
    track = song.tracks[0]
    result = run(inst, "set_track_color", track_index=0, target_id=inst._identity_for(track), color="#0000FF")
    assert result["snapped_to_palette"] is False


def test_colour_on_a_return_track(live):
    rs, inst, song = live
    track = song.return_tracks[0]
    run(inst, "set_track_color", track_index=0, track_type="return",
        target_id=inst._identity_for(track), color_index=1)
    assert track.color == 0x00FF00 and song.tracks[0].color == 0xFF0000


@pytest.mark.parametrize("fields", [
    {}, {"color": "#00FF00", "color_index": 1}, {"color": "green"}, {"color": "#00FF0"},
    {"color": 65280}, {"color_index": 70}, {"color_index": -1}, {"color_index": 1.0}, {"colour": "#00FF00"},
])
def test_bad_colour_requests_write_nothing(live, fields):
    rs, inst, song = live
    track = song.tracks[0]
    with pytest.raises(RuntimeError):
        run(inst, "set_track_color", track_index=0, target_id=inst._identity_for(track), **fields)
    assert track.color == 0xFF0000


def test_colour_needs_the_track_id(live):
    rs, inst, song = live
    with pytest.raises(RuntimeError, match="identity_required"):
        run(inst, "set_track_color", track_index=0, color_index=1)
    assert song.tracks[0].color == 0xFF0000


# ── MCP tools ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", ['set_track_color'])
def test_tools_are_registered_and_known_to_the_script(name):
    assert name in TOOLS
    assert name in _load_script_module().SCRIPT_CAPABILITIES


@pytest.mark.parametrize("name, arguments, sent", [
    ("set_track_color", {"track_index": 1, "target_id": "t", "color": "#FF8800"},
     {"track_index": 1, "track_type": "track", "target_id": "t", "color": "#FF8800"}),
    ("set_track_color", {"track_index": 1, "target_id": "t", "color_index": 0},
     {"track_index": 1, "track_type": "track", "target_id": "t", "color_index": 0}),
    ("edit_structure", {"action": "create_track", "kind": "return"}, {"action": "create_track", "kind": "return"}),
])
def test_tools_send_exactly_what_was_given(fake_conn, name, arguments, sent):
    conn = fake_conn(response={"ok": True})
    assert json.loads(call(name, **arguments)) == {"ok": True}
    assert conn.sent == [(name, sent)]
