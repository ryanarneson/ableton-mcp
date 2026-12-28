"""Watching track meters: the highest level each track reached while watched,
in dBFS. Live's meter value runs straight with level: 0 is -70 dBFS (and
anything quieter), 1 is +6 dBFS (measured on Live 12.4.1 with a test tone)."""
import pytest

from tests.fake_live_set import policy  # noqa: F401  (fixture)
from tests.test_remote_script_bridge import _load_script_module, make_instance


def meter(db):
    return (db + 70.0) / 76.0


class Track:
    def __init__(self, name, audio=True):
        self.name, self.has_audio_output = name, audio
        self.left = self.right = 0.0
        self.listeners = {"left": [], "right": []}

    output_meter_left = property(lambda self: self.left)
    output_meter_right = property(lambda self: self.right)

    def add_output_meter_left_listener(self, fn): self.listeners["left"].append(fn)
    def add_output_meter_right_listener(self, fn): self.listeners["right"].append(fn)
    def remove_output_meter_left_listener(self, fn): self.listeners["left"].remove(fn)
    def remove_output_meter_right_listener(self, fn): self.listeners["right"].remove(fn)
    def output_meter_left_has_listener(self, fn): return fn in self.listeners["left"]
    def output_meter_right_has_listener(self, fn): return fn in self.listeners["right"]

    def shows(self, left_db, right_db=None):
        self.left = meter(left_db)
        self.right = meter(left_db if right_db is None else right_db)
        for side in ("left", "right"):
            for fn in list(self.listeners[side]):
                fn()

    @property
    def watched(self):
        return bool(self.listeners["left"] or self.listeners["right"])


class Song:
    def __init__(self):
        self.tracks = [Track("Drone"), Track("Keys (no instrument)", audio=False), Track("Texture")]
        self.return_tracks = [Track("A-Void")]
        self.master_track = Track("Main")


@pytest.fixture
def rig(policy):
    rs = _load_script_module()
    inst = make_instance(rs)
    inst._song = Song()
    clock = [100.0]
    rs._command_clock = lambda: clock[0]
    return rs, inst, inst._song, clock


def by_name(result):
    return {row["name"]: row for row in result["tracks"]}


def test_the_highest_level_while_watched_is_reported_in_dbfs(rig):
    rs, inst, song, clock = rig
    assert inst._cmd_watch_meters({"action": "start"})["watching"] == 4      # the track with no audio is left out
    for level in (-30.0, -12.0, -18.0):
        song.tracks[0].shows(level)
    song.tracks[2].shows(-24.0, -20.0)
    clock[0] += 12.5
    result = inst._cmd_watch_meters({"action": "read"})
    rows = by_name(result)
    assert result["seconds"] == pytest.approx(12.5)
    assert rows["Drone"]["peak_db"] == pytest.approx(-12.0, abs=0.01)
    assert (rows["Texture"]["left_db"], rows["Texture"]["right_db"], rows["Texture"]["peak_db"]) == pytest.approx((-24.0, -20.0, -20.0), abs=0.01)
    assert rows["Drone"]["track_type"] == "track" and rows["Drone"]["track_index"] == 0 and rows["Drone"]["target_id"]
    assert rows["A-Void"]["track_type"] == "return" and rows["Main"]["track_type"] == "master"
    assert "Keys (no instrument)" not in rows


def test_a_level_from_before_the_watch_does_not_count(rig):
    rs, inst, song, clock = rig
    song.tracks[0].shows(-3.0)
    inst._cmd_watch_meters({"action": "start"})
    song.tracks[0].shows(-40.0)
    assert by_name(inst._cmd_watch_meters({"action": "read"}))["Drone"]["peak_db"] == pytest.approx(-40.0, abs=0.01)


def test_a_track_that_stayed_silent_reads_as_below_the_floor(rig):
    rs, inst, song, clock = rig
    inst._cmd_watch_meters({"action": "start"})
    row = by_name(inst._cmd_watch_meters({"action": "read"}))["Drone"]
    assert row["peak_db"] is None and row["below_floor"] is True
    assert inst._cmd_watch_meters({"action": "read"})["floor_db"] == -70.0


def test_only_the_named_tracks_are_watched(rig):
    rs, inst, song, clock = rig
    started = inst._cmd_watch_meters({"action": "start", "tracks": [{"track_index": 2}, {"track_type": "master"}]})
    assert started["watching"] == 2 and not song.tracks[0].watched and song.tracks[2].watched and song.master_track.watched


def test_stop_reports_and_lets_go_of_the_meters(rig):
    rs, inst, song, clock = rig
    inst._cmd_watch_meters({"action": "start"})
    song.tracks[0].shows(-9.0)
    assert by_name(inst._cmd_watch_meters({"action": "stop"}))["Drone"]["peak_db"] == pytest.approx(-9.0, abs=0.01)
    assert not any(t.watched for t in song.tracks + song.return_tracks + [song.master_track])
    with pytest.raises(ValueError, match="No meter watch"):
        inst._cmd_watch_meters({"action": "read"})


def test_starting_again_replaces_the_earlier_watch(rig):
    rs, inst, song, clock = rig
    inst._cmd_watch_meters({"action": "start"})
    song.tracks[0].shows(-6.0)
    inst._cmd_watch_meters({"action": "start"})
    assert len(song.tracks[0].listeners["left"]) == 1
    assert by_name(inst._cmd_watch_meters({"action": "read"}))["Drone"]["peak_db"] is None


def test_reset_starts_the_count_again_without_stopping(rig):
    rs, inst, song, clock = rig
    inst._cmd_watch_meters({"action": "start"})
    song.tracks[0].shows(-6.0)
    clock[0] += 5
    assert by_name(inst._cmd_watch_meters({"action": "read", "reset": True}))["Drone"]["peak_db"] == pytest.approx(-6.0, abs=0.01)
    song.tracks[0].shows(-20.0)
    clock[0] += 2
    result = inst._cmd_watch_meters({"action": "read"})
    assert by_name(result)["Drone"]["peak_db"] == pytest.approx(-20.0, abs=0.01) and result["seconds"] == pytest.approx(2.0)


def test_a_track_deleted_while_watched_is_dropped_not_an_error(rig):
    rs, inst, song, clock = rig
    inst._cmd_watch_meters({"action": "start"})
    gone = song.tracks.pop(0)
    gone.remove_output_meter_left_listener = lambda fn: (_ for _ in ()).throw(RuntimeError("gone"))
    names = by_name(inst._cmd_watch_meters({"action": "stop"}))
    assert "Drone" not in names and "Texture" in names


def test_closing_the_script_lets_go_of_the_meters(rig):
    rs, inst, song, clock = rig
    inst._cmd_watch_meters({"action": "start"})
    inst._stop_meter_watch()
    assert not song.tracks[0].watched


@pytest.mark.parametrize("params, message", [
    ({"action": "peek"}, "action must be"),
    ({"action": "start", "tracks": []}, "tracks"),
    ({"action": "start", "tracks": [{"track_index": 1}]}, "no audio"),
    ({"action": "start", "tracks": [{"track_index": 9}]}, "track_index"),
    ({"action": "start", "loud": True}, "Unknown"),
])
def test_bad_requests_are_refused(rig, params, message):
    rs, inst, song, clock = rig
    with pytest.raises((ValueError, IndexError), match=message):      # a bad index is an IndexError, as elsewhere
        inst._cmd_watch_meters(params)


def test_the_command_is_offered_and_needs_no_permission(rig):
    rs, inst, song, clock = rig
    assert "watch_meters" in rs.SCRIPT_CAPABILITIES
    assert not any("watch_meters" in commands for commands in rs.SAFETY_COMMANDS.values())
