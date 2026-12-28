"""Reads that return only what was asked for: a time or pitch range of a
clip's notes, and chosen tracks or sections of the session snapshot."""
import json
import types

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from tests.fake_live_set import TOOLS, call, script_info  # noqa: F401  (script_info is a fixture)
from tests.test_clip_notes import fake_conn  # noqa: F401  (fixture)
from tests.test_clip_notes import _script_capabilities_available  # noqa: F401  (autouse fixture)
from tests.test_remote_script_bridge import _load_script_module, make_instance, meter_song, meter_track


# ── notes in a range ─────────────────────────────────────────────────────────

def note(note_id, pitch, start):
    return types.SimpleNamespace(note_id=note_id, pitch=pitch, start_time=start, duration=0.5,
                                 velocity=100.0, mute=False)


class Clip:
    is_midi_clip = True
    name = "Riff"

    def __init__(self):
        self.notes = [note(1, 36, 0.0), note(2, 60, 1.0), note(3, 64, 4.0), note(4, 72, 9.5)]
        self.asked = []

    def get_all_notes_extended(self):
        self.asked.append("all")
        return list(self.notes)

    def get_notes_extended(self, from_pitch, pitch_span, from_time, time_span):
        self.asked.append((from_pitch, pitch_span, from_time, time_span))
        return [n for n in self.notes if from_pitch <= n.pitch < from_pitch + pitch_span
                and from_time <= n.start_time < from_time + time_span]


@pytest.fixture
def notes():
    rs = _load_script_module()
    inst = make_instance(rs)
    clip = Clip()
    track = types.SimpleNamespace(name="T", clip_slots=[types.SimpleNamespace(has_clip=True, clip=clip)])
    inst._song = types.SimpleNamespace(tracks=[track])
    read = lambda **scope: inst._cmd_get_notes(dict({"track_index": 0, "location": "session", "clip_index": 0}, **scope))
    return clip, read


def ids(result):
    return [n["note_id"] for n in result["notes"]]


def test_without_a_range_every_note_comes_back(notes):
    clip, read = notes
    result = read()
    assert ids(result) == [1, 2, 3, 4] and result["count"] == 4
    assert "scope" not in result


def test_a_time_range_returns_only_notes_that_start_inside_it(notes):
    clip, read = notes
    result = read(from_time=1.0, time_span=4.0)
    assert ids(result) == [2, 3] and result["count"] == 2
    assert result["scope"] == {"from_time": 1.0, "time_span": 4.0, "from_pitch": 0, "pitch_span": 128}


def test_a_pitch_range_returns_only_those_pitches(notes):
    clip, read = notes
    assert ids(read(from_pitch=60, pitch_span=5)) == [2, 3]


def test_time_and_pitch_ranges_combine(notes):
    clip, read = notes
    assert ids(read(from_time=0.0, time_span=2.0, from_pitch=48, pitch_span=24)) == [2]


def test_an_open_ended_time_range_runs_to_the_end_of_the_clip(notes):
    clip, read = notes
    assert ids(read(from_time=4.0)) == [3, 4]


def test_a_ranged_read_asks_live_for_the_range_instead_of_filtering_everything(notes):
    clip, read = notes
    read(from_time=1.0, time_span=4.0)
    assert clip.asked == [(0, 128, 1.0, 4.0)]


@pytest.mark.parametrize("scope", [
    {"time_span": 0}, {"time_span": -1.0}, {"from_time": float("nan")}, {"from_time": "1"},
    {"from_pitch": 128}, {"from_pitch": -1}, {"from_pitch": 60.5}, {"pitch_span": 0},
    {"from_pitch": 100, "pitch_span": 29}, {"from_time": True},
])
def test_a_bad_range_is_refused(notes, scope):
    clip, read = notes
    with pytest.raises(ValueError):
        read(**scope)
    assert clip.asked == []


def test_the_notes_tool_sends_a_range_only_when_one_is_given(fake_conn):
    conn = fake_conn(response={"notes": []})
    call("get_notes", track_index=0, location="session", clip_index=0)
    call("get_notes", track_index=0, location="session", clip_index=0, from_time=8.0, time_span=4.0)
    assert conn.sent[0][1] == {"track_index": 0, "location": "session", "clip_index": 0}
    assert conn.sent[1][1] == {"track_index": 0, "location": "session", "clip_index": 0, "from_time": 8.0, "time_span": 4.0}


# ── part of the snapshot ─────────────────────────────────────────────────────

@pytest.fixture
def snapshot():
    rs = _load_script_module()
    inst = make_instance(rs)
    song = meter_song(meter_track(output_meter_left=0.1, output_meter_right=0.1, output_meter_level=0.1))
    song.tracks = [meter_track(output_meter_left=0.1, output_meter_right=0.1, output_meter_level=0.1) for _ in range(3)]
    for index, track in enumerate(song.tracks):
        track.name = "Track %d" % index
    inst._song = song
    return lambda **params: inst._execute_command_body({"type": "get_session_snapshot", "params": params})


def test_an_unscoped_snapshot_is_complete(snapshot):
    result = snapshot()["result"]
    assert {"session", "tracks", "scenes", "return_tracks", "master_track", "cue_points"} <= set(result)
    assert [track["index"] for track in result["tracks"]] == [0, 1, 2]
    assert "scope" not in result


def test_chosen_tracks_keep_their_real_indices(snapshot):
    result = snapshot(track_indices=[2, 0])["result"]
    assert [(track["index"], track["name"]) for track in result["tracks"]] == [(0, "Track 0"), (2, "Track 2")]
    assert result["scope"]["track_indices"] == [0, 2]


def test_chosen_sections_leave_the_others_out(snapshot):
    result = snapshot(sections=["session", "scenes"])["result"]
    assert "session" in result and "scenes" in result
    assert not {"tracks", "return_tracks", "master_track", "cue_points"} & set(result)
    assert result["scope"]["sections"] == ["scenes", "session"]


def test_choosing_tracks_implies_the_tracks_section(snapshot):
    result = snapshot(sections=["tracks"], track_indices=[1])["result"]
    assert [track["index"] for track in result["tracks"]] == [1]
    assert "session" not in result


@pytest.mark.parametrize("params", [
    {"track_indices": [3]}, {"track_indices": [-1]}, {"track_indices": "0"}, {"track_indices": [0, 0]},
    {"track_indices": []}, {"track_indices": [True]}, {"sections": ["devices"]}, {"sections": []},
    {"sections": "tracks"}, {"sections": ["scenes"], "track_indices": [0]},
])
def test_a_bad_scope_is_an_error_not_a_full_snapshot(snapshot, params):
    assert snapshot(**params)["status"] == "error"


def test_the_snapshot_tool_sends_the_scope(fake_conn, script_info):
    script_info(snapshot_scope=True)
    conn = fake_conn(response={"schema": "x"})
    call("get_session_snapshot", include_notes=False, track_indices=[1], sections=["tracks"])
    assert conn.sent == [("get_session_snapshot", {
        "include_notes": False, "include_params": True, "track_indices": [1], "sections": ["tracks"]})]


def test_a_script_that_would_ignore_the_scope_is_not_asked(fake_conn, script_info):
    """An older script would return the whole set, which is what the caller wanted to avoid."""
    script_info()
    conn = fake_conn(response={"schema": "x"})
    out = call("get_session_snapshot", track_indices=[1])
    assert conn.sent == [] and "ableton-mcp-install-script" in out


def test_the_script_says_it_can_scope_a_snapshot():
    rs = _load_script_module()
    assert make_instance(rs)._get_script_info()["snapshot_scope"] is True


def test_an_unknown_section_is_refused_by_the_tool(fake_conn, script_info):
    script_info(snapshot_scope=True)
    conn = fake_conn(response={})
    with pytest.raises(ToolError):
        call("get_session_snapshot", sections=["devices"])
    assert conn.sent == []


# ── fewer bytes for the same answer ──────────────────────────────────────────

@pytest.mark.parametrize("tool, arguments", [
    ("get_session_snapshot", {}), ("get_session_info", {}), ("get_track_info", {"track_index": 0}),
    ("get_clip_notes", {"track_index": 0, "clip_index": 0}), ("get_arrangement_clips", {"track_index": 0}),
    ("get_browser_items_at_path", {"path": "drums"}),
])
def test_json_answers_are_not_padded_with_indentation(fake_conn, script_info, tool, arguments):
    script_info(snapshot_scope=True)
    payload = {"tracks": [{"index": 0, "name": "Bass", "items": [1, 2, 3]}], "notes": [], "clips": [], "items": []}
    fake_conn(response=payload)
    out = call(tool, **arguments)
    start = out.index("{")
    assert json.loads(out[start:]) is not None
    assert "\n " not in out[start:]
