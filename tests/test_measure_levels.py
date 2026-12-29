"""measure_levels plays a stretch of the set, reports the highest level each
track reached, and leaves Live stopped with the playhead where it was."""
import json
import types

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from MCP_Server import level_meter, server
from tests.fake_live_set import TOOLS, call  # noqa: F401
from tests.test_clip_notes import _script_capabilities_available  # noqa: F401  (autouse fixture)


class Live:
    def __init__(self, playing=False, playhead=8.0):
        self.playing, self.playhead, self.sent, self.watching, self.fail = playing, playhead, [], False, None
        self.slept = []

    def __call__(self, command, params=None):
        params = params or {}
        self.sent.append((command, params))
        if command == self.fail:
            raise RuntimeError("Safety policy refuses playback")
        if command == "get_transport":
            return {"is_playing": self.playing, "current_song_time": self.playhead, "tempo": 60.0}
        if command == "set_current_song_time":
            self.playhead = params["time"]
        elif command == "start_playback":
            self.playing = True
        elif command == "stop_playback":
            self.playing = False
        elif command == "watch_meters":
            if params["action"] == "start":
                self.watching = True
                return {"watching": 2, "floor_db": -70.0}
            self.watching = False
            return {"seconds": 4.1, "floor_db": -70.0, "ceiling_db": 6.0, "tracks": [
                {"name": "Drone", "track_type": "track", "track_index": 0, "target_id": "a", "left_db": -12.0, "right_db": -12.5,
                 "peak_db": -12.0, "below_floor": False},
                {"name": "Silent", "track_type": "track", "track_index": 1, "target_id": "b", "left_db": None, "right_db": None,
                 "peak_db": None, "below_floor": True}]}
        return {}

    def sleep(self, seconds):
        assert self.playing and self.watching       # the wait happens while Live plays and the meters are watched
        self.playhead += seconds
        self.slept.append(seconds)

    def names(self):
        return [command if command != "watch_meters" else "watch_meters:" + params["action"] for command, params in self.sent]


def test_it_plays_from_the_start_point_and_puts_everything_back():
    live = Live()
    report = level_meter.measure(live, seconds=4, start=100.0, sleep=live.sleep)
    assert live.names() == ["get_transport", "set_current_song_time", "watch_meters:start", "start_playback",
                            "stop_playback", "watch_meters:stop", "set_current_song_time"]
    assert live.sent[1][1] == {"time": 100.0} and live.slept == [4]
    assert not live.playing and live.playhead == 8.0
    assert report["from_beat"] == 100.0 and report["seconds"] == 4.1
    assert [(t["name"], t["peak_db"]) for t in report["tracks"]] == [("Drone", -12.0), ("Silent", None)]


def test_without_a_start_point_it_plays_from_the_playhead():
    live = Live(playhead=32.0)
    report = level_meter.measure(live, seconds=2, sleep=live.sleep)
    assert live.names()[1] == "watch_meters:start" and report["from_beat"] == 32.0 and live.playhead == 32.0


def test_only_the_named_tracks_are_watched():
    live = Live()
    level_meter.measure(live, seconds=2, tracks=[{"track_index": 3}], sleep=live.sleep)
    assert live.sent[1][1] == {"action": "start", "tracks": [{"track_index": 3}]}


def test_it_refuses_while_live_is_playing_and_touches_nothing():
    live = Live(playing=True)
    with pytest.raises(level_meter.Refused, match="Stop playback"):
        level_meter.measure(live, seconds=2, sleep=live.sleep)
    assert live.names() == ["get_transport"]


@pytest.mark.parametrize("seconds", [0, -1, 301, "4", True, float("nan")])
def test_the_length_must_be_sensible(seconds):
    live = Live()
    with pytest.raises(level_meter.Refused, match="seconds"):
        level_meter.measure(live, seconds=seconds, sleep=live.sleep)
    assert live.sent == []


def test_when_playback_is_refused_the_watch_is_stopped_and_the_playhead_restored():
    live = Live()
    live.fail = "start_playback"
    with pytest.raises(RuntimeError, match="refuses playback"):
        level_meter.measure(live, seconds=2, start=100.0, sleep=live.sleep)
    assert not live.watching and live.playhead == 8.0 and live.slept == []


def test_an_interrupted_wait_still_stops_live():
    live = Live()
    def interrupted(seconds):
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        level_meter.measure(live, seconds=2, start=100.0, sleep=interrupted)
    assert not live.playing and not live.watching and live.playhead == 8.0


# ── the tools ────────────────────────────────────────────────────────────────

@pytest.fixture
def live(monkeypatch):
    fake = Live()
    monkeypatch.setattr(server, "get_ableton_connection", lambda: types.SimpleNamespace(send_command=fake))
    monkeypatch.setattr(level_meter.time, "sleep", fake.sleep)
    return fake


def test_the_measure_levels_tool_returns_the_report(live):
    report = json.loads(call("measure_levels", seconds=3, start=100.0))
    assert report["tracks"][0]["peak_db"] == -12.0 and live.slept == [3] and live.playhead == 8.0


def test_the_tool_says_why_when_it_refuses(live):
    live.playing = True
    with pytest.raises(ToolError, match="Stop playback"):
        call("measure_levels", seconds=3)


def test_the_watch_meters_tool_passes_its_fields_through(live):
    call("watch_meters", action="start", tracks=[{"track_index": 1, "track_type": "return"}])
    assert live.sent[-1] == ("watch_meters", {"action": "start", "tracks": [{"track_index": 1, "track_type": "return"}]})
    call("watch_meters", action="read", reset=True)
    assert live.sent[-1] == ("watch_meters", {"action": "read", "reset": True})


def test_playback_starts_from_the_playhead_not_from_lives_start_marker():
    """Live's plain start plays from its own start marker, which a playhead move does not shift."""
    live = Live()
    level_meter.measure(live, seconds=4, start=100.0, sleep=live.sleep)
    assert dict(live.sent)["start_playback"] == {"from_playhead": True}
