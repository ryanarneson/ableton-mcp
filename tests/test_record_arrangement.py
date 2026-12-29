"""Recording a stretch of the Arrangement onto an audio track, so what Live
plays becomes a file that can be measured. Live has no export call; an audio
track whose input is Resampling records the main output."""
import pytest

from tests.fake_live_set import policy  # noqa: F401  (fixture)
from tests.test_remote_script_bridge import _load_script_module, make_instance


class Clip:
    def __init__(self, name, start, end, path=None):
        self.name, self.start_time, self.end_time, self.file_path = name, float(start), float(end), path
        self.is_midi_clip, self.is_audio_clip, self.looping = False, True, False


class Track:
    def __init__(self, name, audio=True, armable=True):
        self.name, self.has_audio_input, self.can_be_armed, self.arm = name, audio, armable, False
        self.arrangement_clips = []

    def delete_clip(self, clip):
        self.arrangement_clips.remove(clip)


class Song:
    def __init__(self):
        self.tracks = [Track("Drone", audio=False), Track("MCP capture"), Track("Bus", armable=False)]
        self.return_tracks, self.master_track = [], Track("Main", armable=False)
        self.is_playing, self.record_mode, self.loop, self.loop_start, self.loop_length = False, False, False, 0.0, 16.0
        self.current_song_time, self.start_time, self.calls = 64.0, 0.0, []
        self.is_counting_in, self.count_in_ticks = False, 0

    def start_playing(self):
        self.calls.append(("start_playing", self.start_time, self.record_mode, [t.name for t in self.tracks if t.arm]))
        if self.count_in_ticks and self.record_mode:
            self.is_counting_in = True                   # Live's Count-In setting: playback begins when the bar is over
        else:
            self.is_playing = True

    def stop_playing(self):
        self.calls.append(("stop_playing",))
        if self.is_playing and self.record_mode:
            for track in self.tracks:
                if track.arm:
                    track.arrangement_clips.append(getattr(self, "take", Clip)(
                        track.name + " take", self.start_time, self.start_time + 30.0, "C:\\Set\\Samples\\Recorded\\0001 MCP capture.wav"))
                    track.arrangement_clips[-1].track = track
        self.is_playing = False
        self.current_song_time = self.start_time + 30.0


@pytest.fixture
def rig(policy):
    rs = _load_script_module()
    inst = make_instance(rs)
    inst._song = Song()
    return rs, inst, inst._song


def start(inst, **fields):
    return inst._cmd_record_arrangement(dict({"action": "start", "track_index": 1, "target_id": inst._identity_for(inst._song.tracks[1]),
                                              "start": 750.0, "length": 30.0}, **fields))


def finish(operation):
    for _ in range(40):
        result = operation.step()
        if isinstance(result, dict):
            return result
    raise AssertionError("the operation never finished")


def test_starting_arms_the_track_and_records_from_the_beat_given(rig):
    rs, inst, song = rig
    result = finish(start(inst))
    assert song.calls == [("start_playing", 750.0, True, ["MCP capture"])]
    assert result["recording"] is True and result["from_beat"] == 750.0 and result["track_index"] == 1


def test_a_count_in_is_waited_out_however_long_it_is(rig):
    rs, inst, song = rig
    song.count_in_ticks = 150
    operation = start(inst)
    for _ in range(150):
        assert operation.step() is rs._WAIT_FOR_TICK
    song.is_counting_in, song.is_playing = False, True
    assert operation.step()["recording"] is True
    assert operation.max_ticks >= 600                    # four bars at 20 BPM is 48 seconds
    assert rs.command_timeout({"type": "record_arrangement"}) == rs.LONG_COMMAND_TIMEOUT


def test_stopping_gives_the_recorded_file_and_puts_everything_back(rig):
    rs, inst, song = rig
    finish(start(inst))
    result = finish(inst._cmd_record_arrangement({"action": "stop"}))
    assert not song.is_playing and song.record_mode is False and song.tracks[1].arm is False and song.start_time == 0.0
    assert song.current_song_time == 64.0                 # the playhead is back where it was
    assert result["file_path"] == "C:\\Set\\Samples\\Recorded\\0001 MCP capture.wav"
    assert (result["start_time"], result["end_time"], result["from_beat"]) == (750.0, 780.0, 750.0)
    assert result["clip_index"] == 0 and result["track_index"] == 1


class CroppedByLive(Clip):
    """Live's crop writes the clip's stretch to a new file and puts a new clip in the old one's place."""
    def crop(self):
        new = Clip(self.name, self.start_time, self.end_time, "C:\\Set\\Samples\\Processed\\Crop\\MCP capture.wav")
        self.track.arrangement_clips[self.track.arrangement_clips.index(self)] = new


class CropFails(Clip):
    def crop(self):
        raise RuntimeError("Live would not crop")


def test_the_take_is_cropped_so_its_file_can_be_read_at_once(rig):
    # Live on Windows holds a new recording's file locked until Live closes; a cropped clip has a file of its own that is free.
    rs, inst, song = rig
    song.take = CroppedByLive
    finish(start(inst))
    result = finish(inst._cmd_record_arrangement({"action": "stop"}))
    assert result["file_path"] == "C:\\Set\\Samples\\Processed\\Crop\\MCP capture.wav" and result["cropped"] is True
    assert result["recorded_file_path"] == "C:\\Set\\Samples\\Recorded\\0001 MCP capture.wav"
    assert (result["start_time"], result["end_time"], result["clip_index"]) == (750.0, 780.0, 0)
    assert len(song.tracks[1].arrangement_clips) == 1


def test_a_take_that_is_not_to_be_kept_is_taken_off_the_track_and_its_file_stays(rig):
    rs, inst, song = rig
    song.take = CroppedByLive
    earlier = Clip("earlier", 100.0, 110.0, "C:\\x.wav")
    song.tracks[1].arrangement_clips.append(earlier)
    finish(start(inst))
    result = finish(inst._cmd_record_arrangement({"action": "stop", "keep": False}))
    assert result["kept"] is False and result["file_path"].endswith("Crop\\MCP capture.wav")
    assert song.tracks[1].arrangement_clips == [earlier]              # only its own take went
    finish(start(inst))                                               # so the same stretch is free again
    with pytest.raises(ValueError, match="keep"):
        inst._cmd_record_arrangement({"action": "stop", "keep": "no"})


def test_a_kept_take_says_so(rig):
    rs, inst, song = rig
    finish(start(inst))
    assert finish(inst._cmd_record_arrangement({"action": "stop"}))["kept"] is True


@pytest.mark.parametrize("take", [Clip, CropFails])
def test_a_take_live_cannot_crop_is_returned_as_recorded(rig, take):
    rs, inst, song = rig
    song.take = take
    finish(start(inst))
    result = finish(inst._cmd_record_arrangement({"action": "stop"}))
    assert result["file_path"] == "C:\\Set\\Samples\\Recorded\\0001 MCP capture.wav" and result["cropped"] is False
    assert "recorded_file_path" not in result


def test_a_track_that_was_armed_before_stays_armed(rig):
    rs, inst, song = rig
    song.tracks[1].arm = True
    finish(start(inst))
    finish(inst._cmd_record_arrangement({"action": "stop"}))
    assert song.tracks[1].arm is True


def test_other_armed_tracks_would_record_too_so_it_refuses(rig):
    rs, inst, song = rig
    song.tracks[0].can_be_armed, song.tracks[0].arm = True, True
    with pytest.raises(Exception, match="armed.*'Drone'"):
        start(inst)
    assert song.calls == [] and song.tracks[1].arm is False and song.record_mode is False


def test_it_never_records_over_a_clip(rig):
    rs, inst, song = rig
    song.tracks[1].arrangement_clips.append(Clip("Earlier take", 760.0, 800.0))
    with pytest.raises(rs.CommandFailure, match="not free"):
        start(inst)
    assert song.calls == []


def test_the_arrangement_loop_would_bend_the_stretch_so_it_refuses(rig):
    rs, inst, song = rig
    song.loop, song.loop_start, song.loop_length = True, 760.0, 16.0
    with pytest.raises(ValueError, match="loop"):
        start(inst)
    song.loop_start = 8.0                                # a loop elsewhere is no trouble
    finish(start(inst))


@pytest.mark.parametrize("change,said", [
    (lambda song: setattr(song, "is_playing", True), "Stop playback first"),
    (lambda song: setattr(song.tracks[1], "has_audio_input", False), "audio track"),
    (lambda song: setattr(song.tracks[1], "can_be_armed", False), "audio track"),
])
def test_what_cannot_be_recorded_is_refused(rig, change, said):
    rs, inst, song = rig
    change(song)
    with pytest.raises(ValueError, match=said):
        start(inst)


def test_length_and_action_are_checked(rig):
    rs, inst, song = rig
    with pytest.raises(ValueError, match="length"):
        start(inst, length=0)
    with pytest.raises(ValueError, match="start"):
        start(inst, start=-1)
    with pytest.raises(ValueError, match="action must be start or stop"):
        inst._cmd_record_arrangement({"action": "pause"})
    with pytest.raises(ValueError, match="No recording is running"):
        inst._cmd_record_arrangement({"action": "stop"})


def test_a_second_recording_cannot_start_over_the_first(rig):
    rs, inst, song = rig
    finish(start(inst))
    with pytest.raises(ValueError, match="already running"):
        start(inst)


def test_a_recording_that_never_starts_is_undone_and_says_what_live_was_doing(rig):
    rs, inst, song = rig
    song.start_playing = lambda: None
    operation = start(inst)
    assert operation.step() is rs._WAIT_FOR_TICK
    with pytest.raises(rs.CommandFailure, match="did not start recording.*is_playing=False.*record_mode=True"):
        for _ in range(40):
            operation.step()
    assert song.tracks[1].arm is False and song.record_mode is False and song.start_time == 0.0
    song.start_playing = lambda: setattr(song, "is_playing", True)
    finish(start(inst))                                  # and another can be started


def test_no_new_clip_after_stopping_is_reported(rig):
    rs, inst, song = rig
    finish(start(inst))
    song.record_mode = False                             # Live dropped out of record: nothing gets written
    with pytest.raises(rs.CommandFailure, match="no new clip"):
        finish(inst._cmd_record_arrangement({"action": "stop"}))
    assert song.tracks[1].arm is False


def test_the_policy_can_refuse_recording(rig, policy):
    rs, inst, song = rig
    policy({"deny_commands": ["record_arrangement"]})
    result = inst._execute_command({"type": "record_arrangement", "params": {
        "action": "start", "track_index": 1, "target_id": inst._identity_for(song.tracks[1]), "start": 750.0, "length": 30.0}})
    assert result["error"]["code"] == "safety_refused" and song.calls == []


def test_recording_counts_as_a_change_to_the_sets_structure(rig, policy):
    rs, inst, song = rig
    policy({"allow": {"structure": False}})
    result = inst._execute_command({"type": "record_arrangement", "params": {
        "action": "start", "track_index": 1, "target_id": inst._identity_for(song.tracks[1]), "start": 750.0, "length": 30.0}})
    assert result["error"]["code"] == "safety_refused" and song.calls == []
