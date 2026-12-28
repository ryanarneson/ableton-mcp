"""Optional identity checks on the index-addressed write tools."""
import asyncio
import types

import pytest
from mcp.server.fastmcp.exceptions import ToolError

import MCP_Server.server as server
from MCP_Server import script_handshake
from tests.test_clip_notes import call, fake_conn  # noqa: F401  (fixture)
from tests.test_clip_notes import _script_capabilities_available  # noqa: F401  (autouse fixture)
from tests.test_note_specs import FakeClip, FakeSlot, fake_live, rs  # noqa: F401

REMOVED = {"set_tempo", "set_track_name", "set_clip_name", "create_midi_track",
           "create_audio_track", "set_device_parameter", "delete_clip"}
TOOLS = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}


def test_tools_with_a_guarded_equivalent_are_gone():
    assert not REMOVED & set(TOOLS)
    # ...and what replaces them is there.
    assert {"set_song_settings", "edit_structure", "set_device_parameter_value"} <= set(TOOLS)


@pytest.mark.parametrize("name, clip_level", [
    ("create_clip", False), ("create_audio_clip", False),
    ("load_instrument_or_effect", False), ("load_drum_kit", False),
    ("add_notes_to_clip", True), ("clear_notes_from_clip", True),
    ("duplicate_to_arrangement", True), ("set_arrangement_clip_name", True),
])
def test_index_writes_take_optional_ids(name, clip_level):
    schema = TOOLS[name].inputSchema
    assert "target_id" in schema["properties"] and "target_id" not in schema.get("required", [])
    assert ("clip_id" in schema["properties"]) is clip_level


# ── server ───────────────────────────────────────────────────────────────────

@pytest.fixture
def script_checks_ids(monkeypatch):
    monkeypatch.setattr(script_handshake, "_script_info", {"script_version": "x", "write_identity_check": True})


def test_ids_are_not_sent_unless_given(fake_conn):
    conn = fake_conn(response={})
    call(server.create_clip, None, 1, 2, 8.0)
    assert conn.sent == [("create_clip", {"track_index": 1, "clip_index": 2, "length": 8.0})]


def test_ids_are_forwarded(fake_conn, script_checks_ids):
    conn = fake_conn(response={})
    call(server.add_notes_to_clip, None, 1, 2, [{"pitch": 60}], "track-id", "clip-id")
    call(server.clear_notes_from_clip, None, 1, 2, target_id="track-id")
    call(server.duplicate_to_arrangement, None, 1, 2, 16.0, clip_id="clip-id")
    assert conn.sent[0][1]["target_id"] == "track-id" and conn.sent[0][1]["clip_id"] == "clip-id"
    assert conn.sent[1][1] == {"track_index": 1, "clip_index": 2, "target_id": "track-id"}
    assert conn.sent[2] == ("duplicate_session_clip_to_arrangement",
                            {"track_index": 1, "clip_index": 2, "destination_time": 16.0, "clip_id": "clip-id"})


def test_drum_kit_checks_the_track_on_both_loads(fake_conn, script_checks_ids):
    conn = fake_conn(response={"loaded": True, "items": [{"is_loadable": True, "uri": "kit", "name": "Kit"}]})
    call(server.load_drum_kit, None, 3, "rack", "drums/kit", "track-id")
    loads = [params for command, params in conn.sent if command == "load_browser_item"]
    assert [load["target_id"] for load in loads] == ["track-id", "track-id"]


@pytest.mark.parametrize("info", [None, {"script_version": "1.9.1", "capabilities": []}])
def test_an_old_script_that_would_ignore_the_id_gets_nothing_sent(fake_conn, monkeypatch, info):
    monkeypatch.setattr(script_handshake, "_script_info", info)
    conn = fake_conn(response={})
    out = call(server.create_clip, None, 0, 0, 4.0, "track-id")
    assert "nothing was sent" in out and conn.sent == []
    with pytest.raises(ToolError, match="nothing was sent"):
        call(server.add_notes_to_clip, None, 0, 0, [{"pitch": 60}], "track-id")
    assert conn.sent == []


# ── Remote Script ────────────────────────────────────────────────────────────

def script_with_tracks(rs, *tracks):
    inst = rs.AbletonMCP.__new__(rs.AbletonMCP)
    inst._song = types.SimpleNamespace(tracks=list(tracks))
    inst.log_message = lambda *a, **k: None
    return inst


def midi_track(name, clip=None, arrangement=()):
    return types.SimpleNamespace(name=name, clip_slots=[FakeSlot(clip)], arrangement_clips=list(arrangement))


def run(inst, command, **params):
    return inst._execute_command_body({"type": command, "params": params})


def test_script_advertises_the_check(rs):
    assert script_with_tracks(rs)._get_script_info()["write_identity_check"] is True


def test_write_goes_through_when_the_track_is_still_the_same(rs, fake_live):
    clip = FakeClip()
    inst = script_with_tracks(rs, midi_track("Bass", clip))
    track_id = inst._identity_for(inst._song.tracks[0])
    reply = run(inst, "add_notes_to_clip", track_index=0, clip_index=0, notes=[{"pitch": 60}],
                target_id=track_id, clip_id=inst._identity_for(clip))
    assert reply["status"] == "success" and len(clip.notes) == 1


def test_write_is_refused_when_a_new_track_shifted_the_index(rs, fake_live):
    bass_clip, intruder_clip = FakeClip(), FakeClip()
    bass = midi_track("Bass", bass_clip)
    inst = script_with_tracks(rs, bass)
    track_id = inst._identity_for(bass)
    inst._song.tracks.insert(0, midi_track("New track", intruder_clip))   # Bass is now index 1

    reply = run(inst, "add_notes_to_clip", track_index=0, clip_index=0, notes=[{"pitch": 60}], target_id=track_id)
    assert reply["status"] == "error" and "read the target again" in reply["message"]
    assert intruder_clip.notes == [] and bass_clip.notes == []


def test_clip_id_catches_a_different_clip_in_the_same_slot(rs, fake_live):
    old, new = FakeClip(), FakeClip()
    track = midi_track("Bass", old)
    inst = script_with_tracks(rs, track)
    clip_id = inst._identity_for(old)
    track.clip_slots[0] = FakeSlot(new)
    reply = run(inst, "clear_notes_from_clip", track_index=0, clip_index=0, clip_id=clip_id)
    assert reply["status"] == "error" and "read the target again" in reply["message"]


def test_clip_id_on_an_emptied_slot_is_stale(rs, fake_live):
    clip = FakeClip()
    track = midi_track("Bass", clip)
    inst = script_with_tracks(rs, track)
    clip_id = inst._identity_for(clip)
    track.clip_slots[0] = FakeSlot(None)
    reply = run(inst, "add_notes_to_clip", track_index=0, clip_index=0, notes=[{"pitch": 60}], clip_id=clip_id)
    assert reply["status"] == "error" and "empty" in reply["message"]


def test_arrangement_clips_carry_ids_that_the_rename_checks(rs):
    def arrangement_clip(name, start):
        return types.SimpleNamespace(name=name, start_time=start, end_time=start + 4, length=4.0, color=0,
                                     is_midi_clip=True, is_audio_clip=False, is_playing=False)
    verse, chorus = arrangement_clip("Verse", 0.0), arrangement_clip("Chorus", 4.0)
    track = midi_track("Bass", arrangement=[verse, chorus])
    inst = script_with_tracks(rs, track)
    listed = inst._get_arrangement_clips(0)["clips"]
    chorus_id = listed[1]["target_id"]

    assert run(inst, "set_arrangement_clip_name", track_index=0, clip_index=1, name="Hook", clip_id=chorus_id)["status"] == "success"
    assert chorus.name == "Hook"

    track.arrangement_clips.insert(0, arrangement_clip("Intro", -4.0))   # Chorus is now index 2
    reply = run(inst, "set_arrangement_clip_name", track_index=0, clip_index=1, name="Oops", clip_id=chorus_id)
    assert reply["status"] == "error" and verse.name == "Verse"


def test_unknown_id_is_refused(rs, fake_live):
    inst = script_with_tracks(rs, midi_track("Bass", FakeClip()))
    reply = run(inst, "create_clip", track_index=0, clip_index=0, length=4.0, target_id="made-up")
    assert reply["status"] == "error"


def test_clip_id_is_rejected_where_no_clip_exists_yet(rs, fake_live):
    inst = script_with_tracks(rs, midi_track("Bass"))
    reply = run(inst, "create_clip", track_index=0, clip_index=0, length=4.0, clip_id="anything")
    assert reply["status"] == "error" and "not accepted" in reply["message"]
