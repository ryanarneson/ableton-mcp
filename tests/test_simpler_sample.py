"""edit_simpler sample_path: give a Simpler a different sample file."""
import os
import types

import pytest

from tests.fake_live_set import Device, Track, device_ids, live, policy, run  # noqa: F401  (fixtures)

HERE = os.path.abspath(__file__)        # any absolute path that exists


class Simpler(Device):
    def __init__(self):
        Device.__init__(self, "Simpler")
        self.class_name = "OriginalSimpler"
        self.voices, self.retrigger, self.playback_mode = 4, False, 0
        self.sample = types.SimpleNamespace(length=100, sample_rate=44100, file_path="C:\\old.wav")
        self.refuse = False

    def replace_sample(self, path):
        if self.refuse:
            raise RuntimeError("Could not load sample")
        self.sample = types.SimpleNamespace(length=200, sample_rate=48000, file_path=path)


@pytest.fixture
def simpler(live):
    rs, inst, song = live
    device = Simpler()
    track = Track("Texture", [device])
    song.tracks.append(track)
    fields = dict(device_ids(inst, track, [0]), track_index=song.tracks.index(track))
    return inst, device, fields


def test_reading_a_simpler_names_its_sample_file(simpler):
    inst, device, fields = simpler
    assert run(inst, "get_simpler", **fields)["sample"]["file_path"] == "C:\\old.wav"


def test_the_sample_is_replaced_and_reported(simpler):
    inst, device, fields = simpler
    result = run(inst, "edit_simpler", sample_path=HERE, **fields)
    assert device.sample.file_path == HERE
    assert result["sample"] == {"length": 200, "sample_rate": 48000, "file_path": HERE}


def test_a_relative_path_is_refused(simpler):
    inst, device, fields = simpler
    with pytest.raises(RuntimeError, match="absolute"):
        run(inst, "edit_simpler", sample_path="drone.wav", **fields)
    assert device.sample.file_path == "C:\\old.wav"


def test_a_missing_file_is_refused_before_live_is_asked(simpler):
    inst, device, fields = simpler
    with pytest.raises(RuntimeError, match="No such file"):
        run(inst, "edit_simpler", sample_path=HERE + ".missing", **fields)
    assert device.sample.file_path == "C:\\old.wav"


def test_a_sample_live_cannot_load_is_reported(simpler):
    inst, device, fields = simpler
    device.refuse = True
    with pytest.raises(RuntimeError, match="Could not load sample"):
        run(inst, "edit_simpler", sample_path=HERE, **fields)


def test_the_sample_and_other_controls_can_change_together(simpler):
    inst, device, fields = simpler
    run(inst, "edit_simpler", sample_path=HERE, voices=8, **fields)
    assert device.sample.file_path == HERE and device.voices == 8
