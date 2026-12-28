"""Reading Arrangement automation moves the playhead. Several reads in a row
must still leave it where it was before the first one, a time past the end of
the song must be refused before the playhead moves, and a parameter that has
automation says so wherever it is reported."""
import types

import pytest

from tests.fake_live_set import policy  # noqa: F401  (fixture)
from tests.test_integrated_mixer import Param
from tests.test_locators_in_a_row import LaggySong, settle
from tests.test_remote_script_bridge import _load_script_module, make_instance


@pytest.fixture
def script(policy):
    rs = _load_script_module()
    inst = make_instance(rs)
    song = LaggySong(60.0)
    volume, panning = Param(.5), Param(0, -1, 1, "C")
    volume.name, panning.name = "Track Volume", "Track Panning"
    track = types.SimpleNamespace(name="Pad", has_midi_input=True, clip_slots=[], arrangement_clips=[], devices=[],
                                  mute=False, solo=False, arm=False, can_be_armed=True,
                                  mixer_device=types.SimpleNamespace(volume=volume, panning=panning, sends=[]))
    song.tracks, song.return_tracks, song.master_track, song.song_length = [track], [], None, 400.0
    inst._song = song
    return rs, inst, song, track


def sample(times):
    return {"command": "get_automation", "params": {"track_index": 0, "location": "arrangement", "mixer_parameter": "volume", "times": times}}


def test_reads_in_a_row_leave_the_playhead_where_it_was_before_the_first(script):
    rs, inst, song, track = script
    operation = inst._execute_command({"type": "batch", "params": {"operations": [sample([100.0, 120.0]), sample([200.0]), sample([300.0, 310.0])]}})
    result = settle(rs, song, operation)
    assert result["ok"] is True and [len(item["result"]["points"]) for item in result["results"]] == [2, 1, 2]
    assert song.current_song_time == 60.0


def test_a_time_past_the_end_of_the_song_is_refused_before_the_playhead_moves(script):
    rs, inst, song, track = script
    with pytest.raises(ValueError, match="song ends at beat 400"):
        inst._cmd_get_automation(sample([100.0, 401.0])["params"])
    song.tick()
    assert song.current_song_time == 60.0


def test_a_parameter_with_automation_says_so(script):
    rs, inst, song, track = script
    volume = track.mixer_device.volume
    assert "automation" not in inst._cmd_get_mixer_state({})["volume"]
    volume.automation_state = 1
    assert inst._cmd_get_mixer_state({})["volume"]["automation"] == "playing"
    volume.automation_state = 2
    assert inst._cmd_get_mixer_state({})["volume"]["automation"] == "overridden"
