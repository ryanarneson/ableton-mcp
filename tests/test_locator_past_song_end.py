"""Live will not move the playhead past the end of the song, so a locator
out there (a section marker in a set with nothing recorded yet) is made by
lengthening the song with a temporary clip, which is removed afterwards."""
import types

import pytest

from tests.fake_live_set import policy  # noqa: F401  (fixture)
from tests.test_locators_in_a_row import LaggySong, settle
from tests.test_remote_script_bridge import _load_script_module, make_instance


class Track:
    def __init__(self, song, name, midi=True, foldable=False):
        self.song, self.name, self.has_midi_input, self.is_foldable = song, name, midi, foldable
        self.is_frozen, self.arrangement_clips, self.made = False, [], []

    def _add(self, start, length):
        clip = types.SimpleNamespace(start_time=start, end_time=start + length)
        self.arrangement_clips.append(clip)
        self.made.append((start, length))
        return clip

    def create_midi_clip(self, start, length):
        assert self.has_midi_input and not self.is_foldable
        return self._add(start, length)

    def create_audio_clip(self, path, start):
        assert not self.has_midi_input and not self.is_foldable
        return self._add(start, 0.2)

    def delete_clip(self, clip):
        self.arrangement_clips.remove(clip)


class ShortSong(LaggySong):
    """A song that, like Live, refuses a playhead past its length."""
    def __init__(self, playhead, tracks):
        LaggySong.__init__(self, playhead)
        self.tracks = [Track(self, *track) for track in tracks]

    @property
    def song_length(self):
        ends = [clip.end_time for track in self.tracks for clip in track.arrangement_clips] + [cue.time for cue in self.cue_points]
        return max(ends + [0.0]) + 32.0

    def _move(self, value):
        if value > self.song_length:
            raise RuntimeError("Cannot set the Songtime behind the Songlength")
        self._pending = float(value)

    current_song_time = property(lambda self: self._now, _move)


def make(tracks):
    rs = _load_script_module()
    inst = make_instance(rs)
    inst._song = ShortSong(8.0, tracks)
    return rs, inst, inst._song


def test_a_locator_past_the_end_is_made_and_the_temporary_clip_is_gone(policy):
    rs, inst, song = make([("Group", False, True), ("Keys", True)])
    result = settle(rs, song, inst._create_locator("Arrival", 800.0))
    assert result["created"] and [(cue.time, cue.name) for cue in song.cue_points] == [(800.0, "Arrival")]
    keys = song.tracks[1]
    assert keys.made == [(800.0, 4.0)] and keys.arrangement_clips == []
    assert song.current_song_time == 8.0


def test_an_audio_track_carries_it_when_there_is_no_midi_track(policy):
    rs, inst, song = make([("Vox", False)])
    assert settle(rs, song, inst._create_locator("Arrival", 800.0))["created"]
    assert len(song.tracks[0].made) == 1 and song.tracks[0].arrangement_clips == []


def test_a_locator_inside_the_song_needs_no_clip(policy):
    rs, inst, song = make([("Keys", True)])
    assert settle(rs, song, inst._create_locator("Verse", 16.0))["created"]
    assert song.tracks[0].made == []


def test_without_any_track_to_carry_it_the_error_says_what_to_do(policy):
    rs, inst, song = make([("Group", False, True)])
    with pytest.raises(rs.CommandFailure, match="past the end of the song"):
        inst._create_locator("Arrival", 800.0)
    assert song.cue_points == [] and song.current_song_time == 8.0


def test_the_temporary_clip_is_removed_when_the_locator_fails(policy):
    rs, inst, song = make([("Keys", True)])
    song.set_or_delete_cue = lambda: (_ for _ in ()).throw(RuntimeError("Live said no"))
    operation = inst._create_locator("Arrival", 800.0)
    with pytest.raises(Exception, match="Live said no"):
        try:
            for _ in range(50):
                song.tick()
                operation.poll()
        except Exception:
            operation.close(True)             # as the command dispatcher does
            raise
    assert song.tracks[0].made == [(800.0, 4.0)] and song.tracks[0].arrangement_clips == []


def test_a_cue_sheet_starting_at_beat_zero_leaves_the_playhead_where_it_was(policy):
    """The run a session build makes: beat 0 first, then in and past the song, one straight after another."""
    rs, inst, song = make([("Keys", True)])
    for name, beat in [("Emergence", 0.0), ("Minor", 24.0), ("Cold", 600.0), ("Minor again", 24.0), ("Ends", 1440.0)]:
        operation = inst._create_locator(name, beat)
        if not isinstance(operation, dict):
            settle(rs, song, operation)
    for _ in range(3):
        song.tick()
    assert song.current_song_time == 8.0 and len(song.cue_points) == 4
