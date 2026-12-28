"""write_automation and get_automation: breakpoint automation for a mixer or
device parameter, in a Session clip or on the Arrangement timeline.

The fakes behave as Live 12.4.1 was seen to:
- only a Session clip can be given an envelope (an Arrangement clip refuses);
- copying a Session clip into the Arrangement writes its envelopes onto the
  track for the beats the clip covers, replacing that parameter's automation
  there and leaving other parameters alone, and it overwrites clips underneath;
- deleting the clip afterwards leaves the automation in place;
- an envelope takes at most two events at one time, and is linear in between.
So Arrangement automation is written with a temporary carrier clip, and clips
that were in the way are put back."""
import json
import types

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from tests.fake_live_set import Device, Track, call, live, policy, run, script_info  # noqa: F401  (fixtures)
from tests.test_clip_notes import fake_conn  # noqa: F401  (fixture)
from tests.test_clip_notes import _script_capabilities_available  # noqa: F401  (autouse fixture)
from tests.test_remote_script_bridge import _load_script_module


class Parameter:
    is_enabled, is_quantized = True, False

    def __init__(self, name, value, low=0.0, high=1.0):
        self.name, self.value, self.min, self.max = name, value, low, high
        self.automation_state = 0

    def str_for_value(self, value):
        if self.name != "Track Volume":
            return "%g" % value
        return "-inf dB" if value <= 0 else "%.4f dB" % (value * 100 - 85)      # as Live's faders read at the bottom


def value_at(events, time, default):
    if not events:
        return default
    if time <= events[0][0]:
        return events[0][1]
    for (t0, v0), (t1, v1) in zip(events, events[1:]):
        if t0 <= time <= t1 and t1 > t0:
            return v0 + (v1 - v0) * (time - t0) / (t1 - t0)
    return events[-1][1]


class Envelope:
    def __init__(self):
        self.events = []

    def create_event(self, event):
        if sum(1 for time, _ in self.events if time == event.time) >= 2:
            raise RuntimeError("Creating more than two events at the same point in time is not allowed.")
        self.events.append((event.time, event.value))
        self.events.sort(key=lambda item: item[0])      # stable: same-time events keep their order

    def delete_events_in_range(self, start, end):
        self.events = [item for item in self.events if not start <= item[0] <= end]

    def events_in_range(self, start, end):
        return [types.SimpleNamespace(time=t, value=v) for t, v in self.events if start <= t <= end]

    def value_at_time(self, time):
        return value_at(self.events, time, 0.0)


class Clip:
    is_midi_clip, is_audio_clip = True, False

    def __init__(self, length, name="", in_session=True, start=0.0):
        self.name, self.looping, self.warping = name, False, False
        self.loop_start, self.loop_end, self.end_marker = 0.0, length, length
        self._start, self._session = start, in_session
        self.envelopes = {}

    start_time = property(lambda self: self._start)
    end_time = property(lambda self: self._start + self.length)
    length = property(lambda self: self.loop_end - self.loop_start)
    has_envelopes = property(lambda self: bool(self.envelopes))

    def automation_envelope(self, parameter):
        return self.envelopes.get(parameter) if self._session else None

    def create_automation_envelope(self, parameter):
        if not self._session:
            raise RuntimeError("Not a session clip or parameter belongs to another track.")
        return self.envelopes.setdefault(parameter, Envelope())

    def clear_envelope(self, parameter):
        self.envelopes.pop(parameter, None)


class AudioClip(Clip):
    is_midi_clip, is_audio_clip = False, True


class Slot:
    def __init__(self, track):
        self.has_clip, self.clip, self._track = False, None, track

    def create_clip(self, length):
        if not self._track.has_midi_input:
            raise RuntimeError("MIDI clips need a MIDI track")
        self.clip, self.has_clip = Clip(length), True

    def create_audio_clip(self, path):
        if self._track.has_midi_input:
            raise RuntimeError("Audio clips need an audio track")
        self._track.audio_files.append(path)
        self.clip, self.has_clip = AudioClip(0.16), True
        return self.clip

    def delete_clip(self):
        self.clip, self.has_clip = None, False


class AutomatedTrack(Track):
    has_midi_input = True

    def __init__(self, name, clips=()):
        Track.__init__(self, name)
        self.clip_slots = [Slot(self), Slot(self)]
        self._clips = list(clips)
        self.automation = {}            # parameter -> [(song beat, value)]
        self.audio_files = []
        self.copies = []                # (source name, start) of every copy into the arrangement
        self.song = None
        self.mixer_device = types.SimpleNamespace(
            volume=Parameter("Track Volume", 0.85), panning=Parameter("Track Panning", 0.0, -1.0, 1.0),
            sends=[Parameter("A-Reverb", 0.0)])
        cutoff = Parameter("Frequency", 0.5)
        filt = Device("Auto Filter")
        filt.parameters = [Parameter("Device On", 1.0), cutoff]
        self.devices = [filt]

    arrangement_clips = property(lambda self: sorted(self._clips, key=lambda clip: clip.start_time),
                                 lambda self, value: None)

    def duplicate_clip_to_arrangement(self, clip, start):
        end = start + clip.length
        # Live overwrites what the new clip covers.
        self._clips = [other for other in self._clips if not (other.start_time < end - 1e-9 and start < other.end_time - 1e-9)]
        copy = type(clip)(clip.length, clip.name, in_session=False, start=start)
        self._clips.append(copy)
        self.copies.append((clip.name, start))
        for parameter, envelope in clip.envelopes.items():
            before = value_at(self.automation.get(parameter, []), start, parameter.value)
            after = value_at(self.automation.get(parameter, []), end, parameter.value)
            kept = [item for item in self.automation.get(parameter, []) if not start <= item[0] <= end]
            inside = [(start + t, v) for t, v in envelope.events if t <= clip.length]
            self.automation[parameter] = sorted(kept + [(start, before)] + inside + [(end, after)], key=lambda item: item[0])
            parameter.automation_state = 1
        if self.song is not None:
            self.song.current_song_time = start         # seen on Live 12.4: the playhead follows the copy
        return copy

    def delete_clip(self, clip):
        self._clips.remove(clip)


class TimelineSong(types.SimpleNamespace):
    """The playhead; moving it makes every automated parameter take its value there."""
    def __setattr__(self, name, value):
        object.__setattr__(self, name, value)
        if name == "current_song_time":
            for track in self.__dict__.get("tracks", ()):
                for parameter, events in getattr(track, "automation", {}).items():
                    parameter.value = value_at(events, value, parameter.value)


@pytest.fixture
def lead(live):
    """A MIDI track 'Lead' with a Session clip of 8 beats and Arrangement clips A 8..12 and B 16..20."""
    rs, inst, song = live
    track = AutomatedTrack("Lead", [Clip(4.0, "A", in_session=False, start=8.0), Clip(4.0, "B", in_session=False, start=16.0)])
    track.clip_slots[0].clip, track.clip_slots[0].has_clip = Clip(8.0, "Session"), True
    timeline = TimelineSong(**song.__dict__)
    timeline.tracks = list(song.tracks) + [track]
    timeline.is_playing, timeline.current_song_time, timeline.file_path = False, 60.0, ""
    inst._song = timeline
    track.song = timeline
    return inst, track


def automate(inst, track, **params):
    fields = {"track_index": inst._song.tracks.index(track), "target_id": inst._identity_for(track)}
    fields.update(params)
    return run(inst, "write_automation", **fields)


def read(inst, track, **params):
    return run(inst, "get_automation", track_index=inst._song.tracks.index(track), **params)


def points(*pairs):
    return [{"time": time, "value": value} for time, value in pairs]


def layout(track):
    return [(clip.name, clip.start_time, clip.end_time) for clip in track.arrangement_clips]


# ── Session clips ────────────────────────────────────────────────────────────

def test_session_clip_gets_breakpoints_for_the_track_volume(lead):
    inst, track = lead
    clip = track.clip_slots[0].clip
    result = automate(inst, track, location="session", clip_index=0, mixer_parameter="volume",
                      points=points((0.0, 0.2), (4.0, 0.8), (8.0, 0.5)))
    assert clip.envelopes[track.mixer_device.volume].events == [(0.0, 0.2), (4.0, 0.8), (8.0, 0.5)]
    assert result["points_written"] == 3 and result["parameter"]["name"] == "Track Volume"
    assert (result["first_time"], result["last_time"]) == (0.0, 8.0)


def test_a_device_parameter_is_chosen_by_device_path_and_parameter_index(lead):
    inst, track = lead
    cutoff = track.devices[0].parameters[1]
    automate(inst, track, location="session", clip_index=0, device_path=[0], parameter_index=1,
             points=points((0.0, 0.1), (8.0, 0.9)))
    assert track.clip_slots[0].clip.envelopes[cutoff].events == [(0.0, 0.1), (8.0, 0.9)]


def test_a_send_is_chosen_by_send_index(lead):
    inst, track = lead
    automate(inst, track, location="session", clip_index=0, mixer_parameter="send", send_index=0,
             points=points((0.0, 0.0), (8.0, 1.0)))
    assert track.clip_slots[0].clip.envelopes[track.mixer_device.sends[0]].events == [(0.0, 0.0), (8.0, 1.0)]


def test_writing_again_replaces_only_the_beats_it_covers(lead):
    inst, track = lead
    automate(inst, track, location="session", clip_index=0, mixer_parameter="volume",
             points=points((0.0, 0.2), (2.0, 0.4), (6.0, 0.6), (8.0, 0.8)))
    automate(inst, track, location="session", clip_index=0, mixer_parameter="volume",
             points=points((1.0, 0.5), (3.0, 0.5)))
    assert track.clip_slots[0].clip.envelopes[track.mixer_device.volume].events == [
        (0.0, 0.2), (1.0, 0.5), (3.0, 0.5), (6.0, 0.6), (8.0, 0.8)]


def test_a_jump_is_two_points_at_the_same_time(lead):
    inst, track = lead
    automate(inst, track, location="session", clip_index=0, mixer_parameter="volume",
             points=points((0.0, 0.2), (4.0, 0.2), (4.0, 0.8), (8.0, 0.8)))
    assert track.clip_slots[0].clip.envelopes[track.mixer_device.volume].events == [
        (0.0, 0.2), (4.0, 0.2), (4.0, 0.8), (8.0, 0.8)]


def test_a_value_can_be_given_as_displayed(lead):
    inst, track = lead
    automate(inst, track, location="session", clip_index=0, mixer_parameter="volume",
             points=[{"time": 0.0, "display_value": "-35 dB"}, {"time": 8.0, "display_value": "0 dB"}])
    (t0, v0), (t1, v1) = track.clip_slots[0].clip.envelopes[track.mixer_device.volume].events
    assert v0 == pytest.approx(0.5, abs=1e-3) and v1 == pytest.approx(0.85, abs=1e-3)


@pytest.mark.parametrize("curve, middle", [("sqrt", 0.5 ** 0.5), ("squared", 0.25), ("linear", 0.5)])
def test_a_curve_is_approximated_by_extra_points(lead, curve, middle):
    inst, track = lead
    result = automate(inst, track, location="session", clip_index=0, mixer_parameter="volume", curve_points=8,
                      points=[{"time": 0.0, "value": 0.0, "curve": curve}, {"time": 8.0, "value": 1.0}])
    events = track.clip_slots[0].clip.envelopes[track.mixer_device.volume].events
    assert events[0] == (0.0, 0.0) and events[-1] == (8.0, 1.0)
    assert len(events) == (2 if curve == "linear" else 9) == result["points_written"]
    assert value_at(events, 4.0, None) == pytest.approx(middle, abs=1e-6)


def test_hold_keeps_the_value_until_the_next_point(lead):
    inst, track = lead
    automate(inst, track, location="session", clip_index=0, mixer_parameter="volume",
             points=[{"time": 0.0, "value": 0.2, "curve": "hold"}, {"time": 4.0, "value": 0.8}])
    assert track.clip_slots[0].clip.envelopes[track.mixer_device.volume].events == [(0.0, 0.2), (4.0, 0.2), (4.0, 0.8)]


def test_clear_removes_the_envelope_and_counts_as_deletion(lead, policy):
    inst, track = lead
    automate(inst, track, location="session", clip_index=0, mixer_parameter="volume", points=points((0.0, 0.2), (8.0, 0.8)))
    with pytest.raises(RuntimeError, match="safety_refused"):
        automate(inst, track, action="clear", location="session", clip_index=0, mixer_parameter="volume")
    policy({"allow": {"delete": True}})
    result = automate(inst, track, action="clear", location="session", clip_index=0, mixer_parameter="volume")
    assert track.clip_slots[0].clip.envelopes == {} and result["cleared"] is True


@pytest.mark.parametrize("bad, message", [
    (points((0.0, 0.2), (4.0, 1.5)), "parameter"),                                  # above the maximum
    (points((4.0, 0.2), (0.0, 0.5)), "time order"),
    (points((0.0, 0.1), (0.0, 0.2), (0.0, 0.3)), "two points"),
    ([{"time": 0.0}], "value or display_value"),
    ([{"time": 0.0, "value": 0.1, "curve": "wiggly"}, {"time": 1.0, "value": 0.2}], "curve"),
    (points((0.0, 0.2), (9.0, 0.5)), "inside the clip"),
    ([], "points"),
])
def test_bad_points_are_refused_before_anything_is_written(lead, bad, message):
    inst, track = lead
    with pytest.raises(RuntimeError, match=message):
        automate(inst, track, location="session", clip_index=0, mixer_parameter="volume", points=bad)
    assert track.clip_slots[0].clip.envelopes == {}


def test_the_parameter_must_be_named_exactly_one_way(lead):
    inst, track = lead
    with pytest.raises(RuntimeError, match="exactly one"):
        automate(inst, track, location="session", clip_index=0, points=points((0.0, 0.2)))
    with pytest.raises(RuntimeError, match="exactly one"):
        automate(inst, track, location="session", clip_index=0, mixer_parameter="volume", parameter_index=1,
                 points=points((0.0, 0.2)))


def test_the_track_identity_is_required(lead):
    inst, track = lead
    with pytest.raises(RuntimeError, match="identity_required"):
        run(inst, "write_automation", track_index=inst._song.tracks.index(track), location="session", clip_index=0,
            mixer_parameter="volume", points=points((0.0, 0.2)))


# ── Arrangement ──────────────────────────────────────────────────────────────

def test_arrangement_automation_is_written_at_song_beats(lead):
    inst, track = lead
    result = automate(inst, track, location="arrangement", mixer_parameter="volume",
                      points=points((24.0, 0.2), (32.0, 0.8)))
    volume = track.mixer_device.volume
    assert value_at(track.automation[volume], 28.0, None) == pytest.approx(0.5)
    assert volume.automation_state == 1 and result["automated"] is True
    assert (result["first_time"], result["last_time"], result["points_written"]) == (24.0, 32.0, 2)


def test_the_carrier_clip_leaves_no_trace(lead):
    inst, track = lead
    before = layout(track)
    automate(inst, track, location="arrangement", mixer_parameter="volume", points=points((24.0, 0.2), (32.0, 0.8)))
    assert layout(track) == before
    assert [slot.has_clip for slot in track.clip_slots] == [True, False]
    assert inst._song.current_song_time == 60.0


def test_clips_under_the_automation_are_put_back_whole(lead):
    inst, track = lead
    result = automate(inst, track, location="arrangement", mixer_parameter="volume",
                      points=points((10.0, 0.2), (18.0, 0.8)))       # cuts into both A and B
    assert layout(track) == [("A", 8.0, 12.0), ("B", 16.0, 20.0)]
    assert result["clips_put_back"] == 2
    assert value_at(track.automation[track.mixer_device.volume], 14.0, None) == pytest.approx(0.5)


def test_other_parameters_keep_their_automation(lead):
    inst, track = lead
    automate(inst, track, location="arrangement", mixer_parameter="panning", points=points((24.0, -1.0), (32.0, 1.0)))
    automate(inst, track, location="arrangement", mixer_parameter="volume", points=points((24.0, 0.2), (32.0, 0.8)))
    assert value_at(track.automation[track.mixer_device.panning], 28.0, None) == pytest.approx(0.0)


def test_an_audio_track_uses_a_silent_file_as_carrier(lead):
    inst, track = lead
    track.has_midi_input = False
    track._clips = []
    automate(inst, track, location="arrangement", mixer_parameter="volume", points=points((0.0, 0.2), (2000.0, 0.8)))
    assert len(track.audio_files) == 1 and track.audio_files[0].endswith("silence.wav")
    with open(track.audio_files[0], "rb") as handle:
        assert handle.read(4) == b"RIFF"
    assert value_at(track.automation[track.mixer_device.volume], 1000.0, None) == pytest.approx(0.5)
    assert layout(track) == [] and not track.clip_slots[1].has_clip


def test_it_needs_an_empty_session_slot_on_the_track(lead):
    inst, track = lead
    track.clip_slots[1].clip, track.clip_slots[1].has_clip = Clip(4.0, "Other"), True
    with pytest.raises(RuntimeError, match="no_free_slot"):
        automate(inst, track, location="arrangement", mixer_parameter="volume", points=points((24.0, 0.2), (32.0, 0.8)))
    assert track.automation == {} and track.copies == []


def test_arrangement_automation_needs_a_span_of_time(lead):
    inst, track = lead
    with pytest.raises(RuntimeError, match="two points"):
        automate(inst, track, location="arrangement", mixer_parameter="volume", points=points((24.0, 0.2)))


def test_return_and_master_tracks_are_refused_with_the_reason(lead):
    inst, track = lead
    with pytest.raises(RuntimeError, match="regular track"):
        run(inst, "write_automation", track_type="return", track_index=0,
            target_id=inst._identity_for(inst._song.return_tracks[0]), location="arrangement",
            mixer_parameter="volume", points=points((0.0, 0.2), (8.0, 0.8)))


# ── reading ──────────────────────────────────────────────────────────────────

def test_a_session_envelope_is_read_back_as_points(lead):
    inst, track = lead
    automate(inst, track, location="session", clip_index=0, mixer_parameter="volume",
             points=points((0.0, 0.2), (4.0, 0.8), (8.0, 0.5)))
    result = read(inst, track, location="session", clip_index=0, mixer_parameter="volume")
    assert result["has_envelope"] is True
    assert [(p["time"], p["value"]) for p in result["points"]] == [(0.0, 0.2), (4.0, 0.8), (8.0, 0.5)]
    empty = read(inst, track, location="session", clip_index=0, mixer_parameter="panning")
    assert empty["has_envelope"] is False and empty["points"] == []


def test_a_session_envelope_can_be_sampled_at_chosen_times(lead):
    inst, track = lead
    automate(inst, track, location="session", clip_index=0, mixer_parameter="volume", points=points((0.0, 0.2), (8.0, 1.0)))
    result = read(inst, track, location="session", clip_index=0, mixer_parameter="volume", times=[2.0, 6.0])
    assert [(p["time"], round(p["value"], 6)) for p in result["points"]] == [(2.0, 0.4), (6.0, 0.8)]


def test_the_arrangement_is_sampled_by_moving_the_playhead_and_putting_it_back(lead):
    inst, track = lead
    automate(inst, track, location="arrangement", mixer_parameter="volume", points=points((24.0, 0.2), (32.0, 0.8)))
    result = read(inst, track, location="arrangement", mixer_parameter="volume", times=[25.0, 28.0, 31.0])
    assert [(p["time"], round(p["value"], 6)) for p in result["points"]] == [(25.0, 0.275), (28.0, 0.5), (31.0, 0.725)]
    assert result["automated"] is True and inst._song.current_song_time == 60.0


def test_the_arrangement_is_not_sampled_while_playing(lead):
    inst, track = lead
    inst._song.is_playing = True
    with pytest.raises(RuntimeError, match="playing"):
        read(inst, track, location="arrangement", mixer_parameter="volume", times=[24.0])
    assert inst._song.current_song_time == 60.0


# ── the tools ────────────────────────────────────────────────────────────────

@pytest.fixture
def answers(fake_conn):
    """A connection that answers each command with its own prepared result."""
    def install(**by_command):
        conn = fake_conn()
        def send_command(command, params=None):
            conn.sent.append((command, params or {}))
            return by_command.get(command, {})
        conn.send_command = send_command
        return conn
    return install


def test_clock_times_are_turned_into_beats_at_the_song_tempo(answers):
    conn = answers(get_transport={"tempo": 60.0})
    call("write_automation", track_index=3, target_id="t", location="arrangement", mixer_parameter="volume",
         points=[{"time": "0:30", "value": 0.2}, {"time": "1:02:03.5", "value": 0.8}, {"time": 4000, "value": 0.5}])
    command, params = conn.sent[-1]
    assert command == "write_automation"
    assert [p["time"] for p in params["points"]] == [30.0, 3723.5, 4000.0]


def test_beats_need_no_tempo_lookup(fake_conn):
    conn = fake_conn(response={"ok": True})
    call("write_automation", track_index=3, target_id="t", location="session", clip_index=0, mixer_parameter="volume",
         points=[{"time": 0, "value": 0.2}])
    assert [command for command, _ in conn.sent] == ["write_automation"]


def test_a_bad_clock_time_is_refused_before_anything_is_sent(answers):
    conn = answers(get_transport={"tempo": 60.0})
    with pytest.raises(ToolError, match="1:75"):
        call("write_automation", track_index=3, target_id="t", location="arrangement", mixer_parameter="volume",
             points=[{"time": "1:75", "value": 0.2}, {"time": "2:00", "value": 0.2}])
    assert "write_automation" not in [command for command, _ in conn.sent]


def test_reading_accepts_clock_times_too(answers):
    conn = answers(get_transport={"tempo": 120.0})
    call("get_automation", track_index=3, location="arrangement", mixer_parameter="volume", times=["0:30", 8])
    assert conn.sent[-1] == ("get_automation", {
        "track_index": 3, "location": "arrangement", "mixer_parameter": "volume", "times": [60.0, 8.0]})
