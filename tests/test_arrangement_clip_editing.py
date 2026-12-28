"""edit_arrangement_clip: create a MIDI clip at a beat, add notes, move, trim,
split and delete clips on the Arrangement timeline.

The fake track behaves as Live 12.4 was seen to: start_time and end_time are
read-only, an unlooped clip's length follows its loop points, a clip is moved
by copying it and deleting the original, and placing a clip over another one
overwrites what is underneath (which these commands must never do)."""
import json
import os

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from tests.fake_live_set import TOOLS, Track, call, live, policy, run, script_info  # noqa: F401  (fixtures)
from tests.test_clip_notes import fake_conn  # noqa: F401  (fixture)
from tests.test_clip_notes import _script_capabilities_available  # noqa: F401  (autouse fixture)
from tests.test_remote_script_bridge import _load_script_module


class Note:
    def __init__(self, **fields):
        self.__dict__.update(fields)


class Clip:
    is_midi_clip, is_audio_clip, midi_clip_type, is_playing = True, False, 0, False

    def __init__(self, start, length, name="", looping=False, offset=0.0, notes=()):
        self._start, self.name, self.looping = start, name, looping
        self.loop_start, self.loop_end = offset, offset + length
        self._looped_length = length
        self.notes = list(notes)
        self.color = 0

    start_time = property(lambda self: self._start)
    end_time = property(lambda self: self._start + self.length)

    @property
    def length(self):
        return self._looped_length if self.looping else self.loop_end - self.loop_start

    def add_new_notes(self, specs):
        self.notes.extend(specs)

    def get_all_notes_extended(self):
        return list(self.notes)

    def copy_to(self, start):
        copy = type(self)(start, self.length, self.name, self.looping, self.loop_start, self.notes)
        copy._looped_length = self._looped_length
        return copy


class AudioClip(Clip):
    is_midi_clip, is_audio_clip = False, True


class ArrangementTrack(Track):
    has_midi_input = True

    def __init__(self, name, clips=()):
        Track.__init__(self, name)
        self._clips = list(clips)
        self.overwrites = 0
        self.song = None

    arrangement_clips = property(lambda self: sorted(self._clips, key=lambda clip: clip.start_time),
                                 lambda self, value: None)

    def _place(self, clip):
        for other in self._clips:
            if other.start_time < clip.end_time - 1e-9 and clip.start_time < other.end_time - 1e-9:
                self.overwrites += 1
        self._clips.append(clip)
        return clip

    def create_midi_clip(self, start, length):
        if start < 0:
            raise RuntimeError("Start time out of range")
        return self._place(Clip(start, length, looping=True))

    def create_audio_clip(self, path, start):
        if self.has_midi_input:
            raise RuntimeError("Audio clips need an audio track")
        return self._place(AudioClip(start, self.file_beats.get(path, 4.0), os.path.basename(path)))

    file_beats = {}

    def duplicate_clip_to_arrangement(self, clip, start):
        if self.song is not None:
            self.song.current_song_time = start        # seen on Live 12.4: the playhead follows the copy
        return self._place(clip.copy_to(start))

    def delete_clip(self, clip):
        self._clips.remove(clip)


@pytest.fixture
def arrangement(live):
    """A track with clips A at 8..12 and B at 16..20, and an empty audio track."""
    rs, inst, song = live
    track = ArrangementTrack("Lead", [Clip(8.0, 4.0, "A", notes=[Note(pitch=60, start_time=0.0)]), Clip(16.0, 4.0, "B")])
    song.tracks.append(track)
    track.song = song
    song.current_song_time, song.is_playing = 60.0, False
    return inst, track


def edit(inst, track, action, clip=None, **params):
    index = inst._song.tracks.index(track)
    fields = {"action": action, "track_index": index, "target_id": inst._identity_for(track)}
    if clip is not None:
        fields.update(clip_index=track.arrangement_clips.index(clip), clip_id=inst._identity_for(clip))
    fields.update(params)
    return run(inst, "edit_arrangement_clip", **fields)


def layout(track):
    return [(clip.name, clip.start_time, clip.end_time) for clip in track.arrangement_clips]


def named(track, name):
    return next(clip for clip in track.arrangement_clips if clip.name == name)


@pytest.fixture(autouse=True)
def nothing_is_ever_overwritten(arrangement):
    yield
    inst, track = arrangement
    assert track.overwrites == 0, "a clip was placed on top of another clip"


# ── create ───────────────────────────────────────────────────────────────────

def test_create_puts_an_unlooped_midi_clip_at_the_beat(arrangement):
    inst, track = arrangement
    result = edit(inst, track, "create", start_time=24.0, length=8.0, name="Chorus")
    assert layout(track) == [("A", 8.0, 12.0), ("B", 16.0, 20.0), ("Chorus", 24.0, 32.0)]
    clip = named(track, "Chorus")
    assert clip.looping is False          # so its length can be trimmed later
    assert (result["start_time"], result["end_time"], result["length"]) == (24.0, 32.0, 8.0)
    assert result["clip_index"] == 2 and result["name"] == "Chorus"
    assert result["target_id"] == inst._identity_for(clip)


def test_create_can_fill_the_clip_with_notes(arrangement):
    inst, track = arrangement
    result = edit(inst, track, "create", start_time=24.0, length=4.0,
                  notes=[{"pitch": 60, "start_time": 0.0, "duration": 1.0}, {"pitch": 64, "start_time": 1.0}])
    assert len(track.arrangement_clips[2].notes) == 2 and result["note_count"] == 2


def test_create_fits_exactly_between_two_clips(arrangement):
    inst, track = arrangement
    edit(inst, track, "create", start_time=12.0, length=4.0, name="Gap")
    assert layout(track)[1] == ("Gap", 12.0, 16.0)


@pytest.mark.parametrize("start, length", [(10.0, 4.0), (6.0, 4.0), (9.0, 1.0), (4.0, 20.0), (19.999, 1.0)])
def test_create_refuses_to_land_on_an_existing_clip(arrangement, start, length):
    inst, track = arrangement
    with pytest.raises(RuntimeError, match="would_overwrite"):
        edit(inst, track, "create", start_time=start, length=length)
    assert layout(track) == [("A", 8.0, 12.0), ("B", 16.0, 20.0)]


@pytest.mark.parametrize("fields", [
    {"start_time": -1.0, "length": 4.0}, {"start_time": 24.0, "length": 0}, {"start_time": 24.0, "length": 0.001},
    {"start_time": 24.0}, {"length": 4.0}, {"start_time": "24", "length": 4.0},
    {"start_time": 24.0, "length": 4.0, "notes": [{"pitch": 200}]},
    {"start_time": 24.0, "length": 4.0, "name": 7}, {"start_time": 24.0, "length": 4.0, "time": 1.0},
])
def test_create_checks_its_values_before_touching_the_set(arrangement, fields):
    inst, track = arrangement
    with pytest.raises(RuntimeError):
        edit(inst, track, "create", **fields)
    assert layout(track) == [("A", 8.0, 12.0), ("B", 16.0, 20.0)]


def test_create_needs_a_midi_track(arrangement):
    inst, track = arrangement
    track.has_midi_input = False
    with pytest.raises(RuntimeError, match="MIDI track"):
        edit(inst, track, "create", start_time=24.0, length=4.0)


def test_a_clip_whose_notes_are_rejected_is_removed_again(arrangement):
    inst, track = arrangement
    Clip.add_new_notes, original = (lambda self, specs: (_ for _ in ()).throw(RuntimeError("no"))), Clip.add_new_notes
    try:
        with pytest.raises(RuntimeError):
            edit(inst, track, "create", start_time=24.0, length=4.0, notes=[{"pitch": 60}])
    finally:
        Clip.add_new_notes = original
    assert layout(track) == [("A", 8.0, 12.0), ("B", 16.0, 20.0)]


# ── add notes ────────────────────────────────────────────────────────────────

def test_add_notes_writes_into_an_existing_arrangement_clip(arrangement):
    inst, track = arrangement
    clip = named(track, "B")
    result = edit(inst, track, "add_notes", clip, notes=[{"pitch": 48, "start_time": 2.0}])
    assert len(clip.notes) == 1 and result["note_count"] == 1 and result["clip_note_count"] == 1


def test_add_notes_refuses_an_audio_clip(arrangement):
    inst, track = arrangement
    audio = track._place(AudioClip(40.0, 4.0, "Vox"))
    with pytest.raises(RuntimeError, match="MIDI"):
        edit(inst, track, "add_notes", audio, notes=[{"pitch": 48}])


# ── move ─────────────────────────────────────────────────────────────────────

def test_move_takes_the_clip_and_its_notes_to_the_new_beat(arrangement):
    inst, track = arrangement
    result = edit(inst, track, "move", named(track, "A"), start_time=32.0)
    assert layout(track) == [("B", 16.0, 20.0), ("A", 32.0, 36.0)]
    moved = named(track, "A")
    assert len(moved.notes) == 1
    assert result["target_id"] == inst._identity_for(moved) and result["clip_index"] == 1
    assert (result["start_time"], result["end_time"]) == (32.0, 36.0)


@pytest.mark.parametrize("start", [10.0, 6.0, 9.0, 4.5, 12.0])
def test_move_may_overlap_the_clips_own_old_position(arrangement, start):
    inst, track = arrangement
    edit(inst, track, "move", named(track, "A"), start_time=start)
    assert layout(track) == [("A", start, start + 4.0), ("B", 16.0, 20.0)]


@pytest.mark.parametrize("start", [14.0, 16.0, 19.0])
def test_move_refuses_to_land_on_another_clip(arrangement, start):
    inst, track = arrangement
    with pytest.raises(RuntimeError, match="would_overwrite"):
        edit(inst, track, "move", named(track, "A"), start_time=start)
    assert layout(track) == [("A", 8.0, 12.0), ("B", 16.0, 20.0)]


def test_move_works_for_an_audio_clip(arrangement):
    inst, track = arrangement
    audio = track._place(AudioClip(40.0, 4.0, "Vox"))
    edit(inst, track, "move", audio, start_time=48.0)
    assert layout(track)[-1] == ("Vox", 48.0, 52.0)


def test_move_leaves_no_temporary_copy_behind(arrangement):
    inst, track = arrangement
    edit(inst, track, "move", named(track, "A"), start_time=10.0)
    assert len(track.arrangement_clips) == 2


@pytest.mark.parametrize("action, fields", [
    ("move", {"start_time": 32.0}), ("trim", {"start_time": 9.0}), ("split", {"time": 10.0})])
def test_the_playhead_is_put_back_where_it_was(arrangement, action, fields):
    inst, track = arrangement
    edit(inst, track, action, named(track, "A"), **fields)
    assert inst._song.current_song_time == 60.0


def test_the_playhead_is_left_alone_while_the_song_plays(arrangement):
    inst, track = arrangement
    inst._song.is_playing = True
    edit(inst, track, "move", named(track, "A"), start_time=32.0)
    assert inst._song.current_song_time != 60.0


def test_the_playhead_is_put_back_when_the_edit_is_refused_part_way(arrangement):
    inst, track = arrangement
    copies = []
    original = track.duplicate_clip_to_arrangement

    def second_copy_fails(clip, start):
        copies.append(start)
        if len(copies) == 2:
            inst._song.current_song_time = start
            raise RuntimeError("no")
        return original(clip, start)
    track.duplicate_clip_to_arrangement = second_copy_fails
    with pytest.raises(RuntimeError):
        edit(inst, track, "split", named(track, "A"), time=10.0)
    assert inst._song.current_song_time == 60.0
    assert layout(track) == [("A", 8.0, 12.0), ("B", 16.0, 20.0)]


# ── trim ─────────────────────────────────────────────────────────────────────

def test_trim_the_end_shortens_the_clip_in_place(arrangement):
    inst, track = arrangement
    clip = named(track, "A")
    result = edit(inst, track, "trim", clip, end_time=10.0)
    assert layout(track)[0] == ("A", 8.0, 10.0)
    assert named(track, "A") is clip                       # same clip, same identity
    assert result["target_id"] == inst._identity_for(clip) and result["length"] == 2.0


def test_trim_the_end_can_lengthen_into_free_space(arrangement):
    inst, track = arrangement
    edit(inst, track, "trim", named(track, "A"), end_time=16.0)
    assert layout(track)[0] == ("A", 8.0, 16.0)


def test_trim_the_start_keeps_the_rest_of_the_clip_where_it_was(arrangement):
    """The notes after the cut must stay on the same beats of the song."""
    inst, track = arrangement
    result = edit(inst, track, "trim", named(track, "A"), start_time=9.0)
    assert layout(track)[0] == ("A", 9.0, 12.0)
    clip = named(track, "A")
    assert (clip.loop_start, clip.loop_end) == (1.0, 4.0)
    assert result["target_id"] == inst._identity_for(clip)
    assert len(track.arrangement_clips) == 2


def test_trim_both_ends_at_once(arrangement):
    inst, track = arrangement
    edit(inst, track, "trim", named(track, "A"), start_time=9.0, end_time=11.0)
    assert layout(track)[0] == ("A", 9.0, 11.0)
    assert (named(track, "A").loop_start, named(track, "A").loop_end) == (1.0, 3.0)


def test_trim_the_start_earlier_reveals_content_that_was_cut_before(arrangement):
    inst, track = arrangement
    edit(inst, track, "trim", named(track, "A"), start_time=9.0)
    edit(inst, track, "trim", named(track, "A"), start_time=8.0)
    assert layout(track)[0] == ("A", 8.0, 12.0) and named(track, "A").loop_start == 0.0


@pytest.mark.parametrize("fields, code", [
    ({"end_time": 17.0}, "would_overwrite"),          # into clip B
    ({"end_time": 8.0}, "invalid"), ({"end_time": 7.0}, "invalid"),
    ({"start_time": 12.0}, "invalid"), ({"start_time": 9.0, "end_time": 9.0}, "invalid"),
    ({"start_time": 7.0}, "invalid"),                 # no content before the clip's first beat
    ({}, "invalid"), ({"start_time": 8.0, "end_time": 12.0}, "invalid"),   # nothing to change
])
def test_trim_refuses_what_it_cannot_do_cleanly(arrangement, fields, code):
    inst, track = arrangement
    with pytest.raises(RuntimeError, match=code):
        edit(inst, track, "trim", named(track, "A"), **fields)
    assert layout(track) == [("A", 8.0, 12.0), ("B", 16.0, 20.0)]


def test_trim_and_split_refuse_a_looped_clip(arrangement):
    """A looped clip's length does not follow its loop points, so neither can be done through them."""
    inst, track = arrangement
    named(track, "A").looping = True
    for action, fields in (("trim", {"end_time": 10.0}), ("split", {"time": 10.0})):
        with pytest.raises(RuntimeError, match="looped_clip"):
            edit(inst, track, action, named(track, "A"), **fields)
    assert layout(track) == [("A", 8.0, 12.0), ("B", 16.0, 20.0)]


def test_trim_and_split_refuse_an_audio_clip(arrangement):
    inst, track = arrangement
    audio = track._place(AudioClip(40.0, 4.0, "Vox"))
    for action, fields in (("trim", {"end_time": 42.0}), ("split", {"time": 42.0})):
        with pytest.raises(RuntimeError, match="MIDI"):
            edit(inst, track, action, audio, **fields)


# ── split ────────────────────────────────────────────────────────────────────

def test_split_makes_two_clips_that_together_play_what_the_one_did(arrangement):
    inst, track = arrangement
    result = edit(inst, track, "split", named(track, "A"), time=9.5)
    assert layout(track) == [("A", 8.0, 9.5), ("A", 9.5, 12.0), ("B", 16.0, 20.0)]
    left, right = track.arrangement_clips[:2]
    assert (left.loop_start, left.loop_end) == (0.0, 1.5)
    assert (right.loop_start, right.loop_end) == (1.5, 4.0)
    assert [(c["clip_index"], c["start_time"], c["end_time"]) for c in result["clips"]] == [(0, 8.0, 9.5), (1, 9.5, 12.0)]
    assert [c["target_id"] for c in result["clips"]] == [inst._identity_for(left), inst._identity_for(right)]


@pytest.mark.parametrize("time", [8.0, 12.0, 7.0, 13.0])
def test_split_must_fall_inside_the_clip(arrangement, time):
    inst, track = arrangement
    with pytest.raises(RuntimeError, match="invalid"):
        edit(inst, track, "split", named(track, "A"), time=time)
    assert layout(track) == [("A", 8.0, 12.0), ("B", 16.0, 20.0)]


# ── delete ───────────────────────────────────────────────────────────────────

def test_delete_is_refused_by_the_default_policy(arrangement):
    inst, track = arrangement
    with pytest.raises(RuntimeError, match="refuses delete"):
        edit(inst, track, "delete", named(track, "A"))
    assert len(track.arrangement_clips) == 2


def test_delete_removes_only_that_clip_when_allowed(arrangement, policy):
    inst, track = arrangement
    policy({"allow": {"delete": True}, "saved_set_allow": {"delete": True}})
    assert edit(inst, track, "delete", named(track, "A")) == {"deleted": True}
    assert layout(track) == [("B", 16.0, 20.0)]


def test_a_policy_without_structure_refuses_create_but_allows_move(arrangement, policy):
    inst, track = arrangement
    policy({"allow": {"structure": False}})
    with pytest.raises(RuntimeError, match="refuses structure"):
        edit(inst, track, "create", start_time=24.0, length=4.0)
    edit(inst, track, "move", named(track, "A"), start_time=32.0)


# ── copying a session clip in ────────────────────────────────────────────────

@pytest.fixture
def session_clip(arrangement):
    inst, track = arrangement
    slot = track.clip_slots[0]
    slot.clip, slot.has_clip = Clip(0.0, 4.0, "Riff", looping=True), True
    return lambda time: run(inst, "duplicate_session_clip_to_arrangement",
                            track_index=2, clip_index=0, destination_time=time)


def test_a_session_clip_copied_in_reports_the_clip_it_made(arrangement, session_clip):
    inst, track = arrangement
    result = session_clip(24.0)
    made = named(track, "Riff")
    assert layout(track)[-1] == ("Riff", 24.0, 28.0)
    assert (result["clip_index"], result["target_id"]) == (2, inst._identity_for(made))
    assert (result["start_time"], result["end_time"]) == (24.0, 28.0)
    assert result["success"] is True and result["destination_time"] == 24.0     # as before


def test_a_session_clip_is_not_copied_on_top_of_another_clip(arrangement, session_clip):
    inst, track = arrangement
    with pytest.raises(RuntimeError, match="would_overwrite"):
        session_clip(10.0)
    assert layout(track) == [("A", 8.0, 12.0), ("B", 16.0, 20.0)]


def test_copying_a_session_clip_in_puts_the_playhead_back(arrangement, session_clip):
    inst, track = arrangement
    session_clip(24.0)
    assert inst._song.current_song_time == 60.0


def test_the_copy_tool_tells_the_client_how_to_address_the_new_clip(fake_conn):
    fake_conn(response={"clip_name": "Riff", "track_name": "Lead", "clip_index": 2, "target_id": "abc",
                        "start_time": 24.0, "end_time": 28.0})
    out = call("duplicate_to_arrangement", track_index=2, clip_index=0, destination_time=24.0)
    assert "clip_index 2" in out and "abc" in out and "28" in out


def test_the_copy_tool_still_answers_for_a_script_that_reports_no_clip(fake_conn):
    fake_conn(response={"clip_name": "Riff", "track_name": "Lead"})
    assert "Riff" in call("duplicate_to_arrangement", track_index=2, clip_index=0, destination_time=24.0)


# ── addressing ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("action, fields", [
    ("move", {"start_time": 32.0}), ("trim", {"end_time": 10.0}), ("split", {"time": 10.0}),
    ("add_notes", {"notes": [{"pitch": 60}]}),
])
def test_a_stale_or_missing_clip_id_changes_nothing(arrangement, action, fields):
    inst, track = arrangement
    base = {"action": action, "track_index": 2, "target_id": inst._identity_for(track), "clip_index": 0}
    for clip_id in ("stale", None, inst._identity_for(named(track, "B"))):
        with pytest.raises(RuntimeError):
            run(inst, "edit_arrangement_clip", **dict(base, clip_id=clip_id, **fields))
    assert layout(track) == [("A", 8.0, 12.0), ("B", 16.0, 20.0)] and not named(track, "A").notes[1:]


def test_the_track_identity_is_required(arrangement):
    inst, track = arrangement
    with pytest.raises(RuntimeError):
        run(inst, "edit_arrangement_clip", action="create", track_index=2, start_time=24.0, length=4.0)
    assert len(track.arrangement_clips) == 2


@pytest.mark.parametrize("params", [{"action": "resize"}, {}, {"action": "create", "bogus": 1}])
def test_unknown_actions_and_fields_are_refused(arrangement, params):
    inst, track = arrangement
    with pytest.raises(RuntimeError):
        run(inst, "edit_arrangement_clip", track_index=2, target_id=inst._identity_for(track), **params)


def test_works_inside_a_batch_with_a_reference_to_the_new_clip(arrangement):
    inst, track = arrangement
    tid = inst._identity_for(track)
    result = run(inst, "batch", operations=[
        {"command": "edit_arrangement_clip", "params": {"action": "create", "track_index": 2, "target_id": tid,
                                                        "start_time": 24.0, "length": 4.0, "name": "New"}},
        {"command": "edit_arrangement_clip", "params": {
            "action": "move", "track_index": 2, "target_id": tid, "start_time": 40.0,
            "clip_index": {"from": 0, "field": "clip_index"}, "clip_id": {"from": 0, "field": "target_id"}}}])
    assert result["ok"] is True and layout(track)[-1] == ("New", 40.0, 44.0)


# ── MCP tool ─────────────────────────────────────────────────────────────────

def test_the_tool_is_registered_and_known_to_the_script():
    assert "edit_arrangement_clip" in TOOLS
    assert "edit_arrangement_clip" in _load_script_module().SCRIPT_CAPABILITIES
    assert set(TOOLS["edit_arrangement_clip"].inputSchema["required"]) == {"action", "track_index", "target_id"}


def test_the_tool_sends_only_the_fields_given(fake_conn):
    conn = fake_conn(response={"clip_index": 0})
    call("edit_arrangement_clip", action="create", track_index=1, target_id="t", start_time=8.0, length=4.0)
    assert conn.sent == [("edit_arrangement_clip", {
        "action": "create", "track_index": 1, "target_id": "t", "start_time": 8.0, "length": 4.0})]


def test_the_tool_refuses_an_unknown_action(fake_conn):
    conn = fake_conn(response={})
    with pytest.raises(ToolError):
        call("edit_arrangement_clip", action="resize", track_index=1, target_id="t")
    assert conn.sent == []


def test_listing_arrangement_clips_gives_what_an_edit_needs(arrangement):
    inst, track = arrangement
    listed = inst._get_arrangement_clips(2)
    assert listed["target_id"] == inst._identity_for(track)
    first = listed["clips"][0]
    assert (first["clip_index"], first["target_id"], first["looping"]) == (0, inst._identity_for(named(track, "A")), False)


# ── create_audio ─────────────────────────────────────────────────────────────

FILE = os.path.abspath(__file__)        # any absolute path that exists


@pytest.fixture
def texture(arrangement):
    """An audio track with one clip at 8..12."""
    inst, _ = arrangement
    track = ArrangementTrack("Texture", [AudioClip(8.0, 4.0, "Bed")])
    track.has_midi_input, track.song = False, inst._song
    inst._song.tracks.append(track)
    yield inst, track
    assert track.overwrites == 0, "a clip was placed on top of another clip"


def test_create_audio_places_the_file_at_the_beat(texture):
    inst, track = texture
    result = edit(inst, track, "create_audio", file_path=FILE, start_time=16.0, name="Rain")
    assert layout(track) == [("Bed", 8.0, 12.0), ("Rain", 16.0, 20.0)]
    assert (result["start_time"], result["end_time"], result["is_midi_clip"]) == (16.0, 20.0, False)
    assert inst._song.current_song_time == 60.0


def test_create_audio_refuses_a_file_too_long_for_the_gap(texture):
    inst, track = texture
    track.file_beats = {FILE: 16.0}
    with pytest.raises(RuntimeError, match="would_overwrite"):
        edit(inst, track, "create_audio", file_path=FILE, start_time=0.0)
    assert layout(track) == [("Bed", 8.0, 12.0)]      # the trial copy is gone too


@pytest.mark.parametrize("path, message", [("rain.wav", "absolute"), (FILE + ".missing", "No such file")])
def test_create_audio_checks_the_file_first(texture, path, message):
    inst, track = texture
    with pytest.raises(RuntimeError, match=message):
        edit(inst, track, "create_audio", file_path=path, start_time=16.0)
    assert layout(track) == [("Bed", 8.0, 12.0)]


def test_create_audio_needs_an_audio_track(arrangement):
    inst, track = arrangement
    with pytest.raises(RuntimeError, match="audio track"):
        edit(inst, track, "create_audio", file_path=FILE, start_time=40.0)


def test_create_audio_counts_as_structure(texture, policy):
    inst, track = texture
    policy({"allow": {"structure": False}})
    with pytest.raises(RuntimeError, match="safety_refused"):
        edit(inst, track, "create_audio", file_path=FILE, start_time=16.0)


def test_a_playhead_move_that_lands_after_the_edit_is_also_put_back(arrangement):
    """Seen on Live 12.4.1: creating a clip moves the playhead to the clip's
    start a moment after the call returns, so putting it back at once is undone."""
    inst, track = arrangement
    index = inst._song.tracks.index(track)
    response = inst._execute_command({"type": "edit_arrangement_clip", "params": {
        "action": "create", "track_index": index, "target_id": inst._identity_for(track), "start_time": 200.0, "length": 4.0}})
    assert not isinstance(response, dict), "the command has to stay open for a tick to see the late move"
    inst._song.current_song_time = 200.0                  # Live's own move lands now
    result = None
    for _ in range(response.max_ticks + 1):
        result = response.poll()
        if isinstance(result, dict):
            break
    response.close()
    assert result["start_time"] == 200.0 and inst._song.current_song_time == 60.0


def test_an_edit_while_the_song_plays_answers_at_once(arrangement):
    inst, track = arrangement
    inst._song.is_playing = True
    index = inst._song.tracks.index(track)
    response = inst._execute_command({"type": "edit_arrangement_clip", "params": {
        "action": "create", "track_index": index, "target_id": inst._identity_for(track), "start_time": 200.0, "length": 4.0}})
    assert isinstance(response, dict) and response["status"] == "success"
