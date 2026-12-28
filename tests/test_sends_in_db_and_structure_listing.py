"""Two reads and writes the session builder leans on: a send level given in dB,
and get_structure listing return tracks and each track's colour."""
import pytest

from tests.fake_live_set import live, policy, run  # noqa: F401  (fixtures)
from tests.test_clip_notes import _script_capabilities_available, fake_conn  # noqa: F401  (fixtures)
from tests.test_integrated_mixer import setup  # noqa: F401  (fixture)


def settle(operation):
    try:
        return operation.poll()
    finally:
        operation.close()


def test_a_send_takes_a_level_in_db(setup):
    rs, inst, track, token = setup
    settle(inst._cmd_set_track_mixer({"target_id": token, "sends": {"0": "-27 dB"}}))
    assert track.mixer_device.sends[0].value == pytest.approx(0.5, abs=1e-4)      # -60 + 0.5 * 66 = -27


def test_a_send_can_be_silenced_by_name(setup):
    rs, inst, track, token = setup
    settle(inst._cmd_set_track_mixer({"target_id": token, "sends": {"0": "-inf dB"}}))
    assert track.mixer_device.sends[0].value == 0


@pytest.mark.parametrize("level", ["loud", "-27", "20 dB", True])
def test_a_bad_send_level_changes_nothing(setup, level):
    rs, inst, track, token = setup
    with pytest.raises(ValueError):
        inst._cmd_set_track_mixer({"target_id": token, "volume": 0.3, "sends": {"0": level}})
    assert (track.mixer_device.volume.value, track.mixer_device.sends[0].value) == (0.5, 0.2)


def test_structure_lists_returns_and_colours(live):
    rs, inst, song = live
    result = run(inst, "get_structure")
    assert [(t["name"], t["color_index"], t["kind"]) for t in result["tracks"]] == [("Bass", 0, "midi"), ("Keys", 0, "midi")]
    assert result["returns"] == [{"track_index": 0, "track_type": "return", "name": "A-Reverb", "color_index": 0, "kind": "return",
                                  "target_id": inst._identity_for(song.return_tracks[0])}]


def test_structure_tells_an_audio_track_from_a_midi_track(live):
    rs, inst, song = live
    song.tracks[1].has_midi_input = False
    assert [t["kind"] for t in run(inst, "get_structure")["tracks"]] == ["midi", "audio"]


def test_the_mixer_tool_passes_a_send_level_in_db_through(fake_conn):
    from tests.fake_live_set import call
    conn = fake_conn(response={"ok": True})
    call("set_track_mixer", track_index=1, target_id="t", sends={"0": "-12 dB", "1": 0.5})
    assert conn.sent == [("set_track_mixer", {"track_index": 1, "track_type": "track", "target_id": "t",
                                            "sends": {"0": "-12 dB", "1": 0.5}})]
