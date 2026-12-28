"""get_clip_properties and set_clip_properties: loop points, markers, warp,
gain and pitch of a Session or Arrangement clip.

On the Arrangement a clip's length follows its loop points (seen on Live
12.4), and a longer clip would overwrite its neighbour, so there the loop and
marker fields are refused: edit_arrangement_clip trim does that job safely."""
import pytest

from tests.fake_live_set import Track, live, policy, run  # noqa: F401  (fixtures)


class Clip:
    is_midi_clip, is_audio_clip = True, False

    def __init__(self, name, length=8.0):
        self.name, self.muted, self.looping, self.color_index = name, False, True, 3
        self._loop = [0.0, length]
        self._markers = [0.0, length]
        self.order = []

    length = property(lambda self: self._loop[1] - self._loop[0])

    def _ranged(pair, slot, label):
        def read(self):
            return getattr(self, pair)[slot]
        def write(self, value):
            values = list(getattr(self, pair))
            values[slot] = value
            if values[0] >= values[1]:
                raise RuntimeError(label + " would cross")       # as Live refuses a start past the end
            setattr(self, pair, values)
            self.order.append(label)
        return property(read, write)

    loop_start, loop_end = _ranged("_loop", 0, "loop_start"), _ranged("_loop", 1, "loop_end")
    start_marker, end_marker = _ranged("_markers", 0, "start_marker"), _ranged("_markers", 1, "end_marker")


class AudioClip(Clip):
    is_midi_clip, is_audio_clip = False, True

    def __init__(self, name, length=8.0):
        Clip.__init__(self, name, length)
        self.warping, self.warp_mode, self.available_warp_modes = True, 0, [0, 1, 2, 3, 4, 6]
        self.gain, self.gain_display_string = 0.4, "0.0 dB"
        self.pitch_coarse, self.pitch_fine = 0, 0.0
        self.file_path = "C:\\Samples\\drone.wav"


@pytest.fixture
def clips(live):
    """Track 'Drone' with a MIDI clip in slot 0, an audio clip in slot 1, and an audio clip on the timeline."""
    rs, inst, song = live
    track = Track("Drone")
    for slot, clip in zip(track.clip_slots, (Clip("Notes"), AudioClip("Texture"))):
        slot.clip, slot.has_clip = clip, True
    placed = AudioClip("Placed")
    placed.start_time, placed.end_time = 16.0, 24.0
    track.arrangement_clips = [placed]
    song.tracks.append(track)
    return inst, track


def where(inst, track, location, clip_index, identity=True):
    fields = {"track_index": inst._song.tracks.index(track), "location": location, "clip_index": clip_index}
    if identity:
        fields["target_id"] = inst._identity_for(track)
    return fields


def test_reading_a_midi_clip_gives_its_loop_and_markers(clips):
    inst, track = clips
    result = run(inst, "get_clip_properties", **where(inst, track, "session", 0, identity=False))
    assert result["name"] == "Notes" and result["is_midi_clip"] is True
    assert (result["looping"], result["loop_start"], result["loop_end"], result["length"]) == (True, 0.0, 8.0, 8.0)
    assert (result["start_marker"], result["end_marker"], result["muted"], result["color_index"]) == (0.0, 8.0, False, 3)
    assert "warping" not in result and result["target_id"] == inst._identity_for(track.clip_slots[0].clip)


def test_reading_an_audio_clip_adds_warp_gain_pitch_and_file(clips):
    inst, track = clips
    result = run(inst, "get_clip_properties", **where(inst, track, "session", 1, identity=False))
    assert (result["warping"], result["warp_mode"], result["available_warp_modes"]) == (True, 0, [0, 1, 2, 3, 4, 6])
    assert (result["gain"], result["gain_display"], result["pitch_coarse"], result["pitch_fine"]) == (0.4, "0.0 dB", 0, 0.0)
    assert result["file_path"] == "C:\\Samples\\drone.wav"


def test_several_properties_are_set_in_one_call(clips):
    inst, track = clips
    clip = track.clip_slots[1].clip
    result = run(inst, "set_clip_properties", name="Deep", muted=True, looping=False, warp_mode=4, gain=0.2,
                 pitch_coarse=-12, pitch_fine=-25.0, color_index=9, **where(inst, track, "session", 1))
    assert (clip.name, clip.muted, clip.looping, clip.warp_mode, clip.gain) == ("Deep", True, False, 4, 0.2)
    assert (clip.pitch_coarse, clip.pitch_fine, clip.color_index) == (-12, -25.0, 9)
    assert result["name"] == "Deep" and result["pitch_coarse"] == -12


def test_a_loop_moved_later_sets_its_end_first(clips):
    inst, track = clips
    clip = track.clip_slots[0].clip
    run(inst, "set_clip_properties", loop_start=16.0, loop_end=32.0, **where(inst, track, "session", 0))
    assert (clip.loop_start, clip.loop_end) == (16.0, 32.0) and clip.order == ["loop_end", "loop_start"]


def test_a_loop_moved_earlier_sets_its_start_first(clips):
    inst, track = clips
    clip = track.clip_slots[0].clip
    clip._loop = [16.0, 32.0]
    run(inst, "set_clip_properties", loop_start=0.0, loop_end=8.0, **where(inst, track, "session", 0))
    assert (clip.loop_start, clip.loop_end) == (0.0, 8.0) and clip.order == ["loop_start", "loop_end"]


def test_markers_follow_the_same_rule(clips):
    inst, track = clips
    clip = track.clip_slots[0].clip
    run(inst, "set_clip_properties", start_marker=12.0, end_marker=20.0, **where(inst, track, "session", 0))
    assert (clip.start_marker, clip.end_marker) == (12.0, 20.0)


@pytest.mark.parametrize("fields, message", [
    ({"loop_start": 8.0}, "before"),                      # would meet the end at 8
    ({"loop_start": 4.0, "loop_end": 2.0}, "before"),
    ({"gain": 1.5}, "gain"),
    ({"pitch_coarse": 49}, "pitch_coarse"),
    ({"pitch_fine": 51.0}, "pitch_fine"),
    ({"warp_mode": 5}, "warp_mode"),
    ({"muted": 1}, "true or false"),
    ({"color_index": 70}, "color_index"),
    ({}, "No clip change"),
    ({"length": 4.0}, "Unknown"),
])
def test_bad_values_are_refused_before_anything_changes(clips, fields, message):
    inst, track = clips
    clip = track.clip_slots[1].clip
    with pytest.raises(RuntimeError, match=message):
        run(inst, "set_clip_properties", **dict(where(inst, track, "session", 1), **fields))
    assert (clip.loop_start, clip.loop_end, clip.gain, clip.warp_mode, clip.muted) == (0.0, 8.0, 0.4, 0, False)


def test_audio_only_properties_are_refused_on_a_midi_clip(clips):
    inst, track = clips
    with pytest.raises(RuntimeError, match="audio clip"):
        run(inst, "set_clip_properties", gain=0.5, **where(inst, track, "session", 0))


def test_an_arrangement_clip_takes_gain_and_pitch_but_not_loop_points(clips):
    inst, track = clips
    placed = track.arrangement_clips[0]
    run(inst, "set_clip_properties", gain=0.1, pitch_coarse=-24, name="Low", **where(inst, track, "arrangement", 0))
    assert (placed.gain, placed.pitch_coarse, placed.name) == (0.1, -24, "Low")
    with pytest.raises(RuntimeError, match="edit_arrangement_clip"):
        run(inst, "set_clip_properties", loop_end=16.0, **where(inst, track, "arrangement", 0))
    assert placed.loop_end == 8.0


def test_writing_needs_the_track_identity_and_honours_the_clip_identity(clips):
    inst, track = clips
    with pytest.raises(RuntimeError, match="identity_required"):
        run(inst, "set_clip_properties", name="x", **where(inst, track, "session", 0, identity=False))
    with pytest.raises(RuntimeError, match="stale_target"):
        run(inst, "set_clip_properties", name="x", clip_id="0" * 32, **where(inst, track, "session", 0))
    assert track.clip_slots[0].clip.name == "Notes"


def test_an_empty_slot_is_reported(clips):
    inst, track = clips
    track.clip_slots[0].clip, track.clip_slots[0].has_clip = None, False
    with pytest.raises(RuntimeError, match="empty"):
        run(inst, "get_clip_properties", **where(inst, track, "session", 0, identity=False))


# ── an unwarped clip on the Arrangement changes length when transposed ───────
# Seen on Live 12.4.1: an unwarped audio clip pitched down an octave became
# twice as long. On the timeline that could run over the next clip.

@pytest.fixture
def unwarped(clips):
    inst, track = clips
    placed = track.arrangement_clips[0]             # 16..24
    placed.warping = False
    neighbour = AudioClip("Next")
    neighbour.start_time, neighbour.end_time = 28.0, 36.0
    track.arrangement_clips = [placed, neighbour]
    return inst, track, placed


def test_pitching_an_unwarped_arrangement_clip_down_is_refused_when_it_would_reach_the_next_clip(unwarped):
    inst, track, placed = unwarped
    with pytest.raises(RuntimeError, match="would_overwrite"):
        run(inst, "set_clip_properties", pitch_coarse=-12, **where(inst, track, "arrangement", 0))      # 8 beats -> 16
    assert placed.pitch_coarse == 0


def test_it_is_allowed_when_the_longer_clip_still_fits(unwarped):
    inst, track, placed = unwarped
    run(inst, "set_clip_properties", pitch_coarse=-5, **where(inst, track, "arrangement", 0))       # 8 -> 10.7 beats
    assert placed.pitch_coarse == -5


def test_pitching_up_or_a_warped_clip_needs_no_room(unwarped):
    inst, track, placed = unwarped
    run(inst, "set_clip_properties", pitch_coarse=12, **where(inst, track, "arrangement", 0))
    placed.warping = True
    run(inst, "set_clip_properties", pitch_coarse=-24, **where(inst, track, "arrangement", 0))
    assert placed.pitch_coarse == -24


def test_warp_cannot_be_switched_on_the_arrangement(unwarped):
    inst, track, placed = unwarped
    with pytest.raises(RuntimeError, match="length"):
        run(inst, "set_clip_properties", warping=True, **where(inst, track, "arrangement", 0))
    assert placed.warping is False
