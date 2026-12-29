"""capture_audio records a stretch of the set onto an audio track and measures
the file Live wrote, where the file can be read."""
import json

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from MCP_Server import capture


class Live:
    def __init__(self, playing=False, tempo=60.0, file_path="/tmp/take.wav"):
        self.playing, self.tempo, self.file_path, self.sent, self.fail, self.recording = playing, tempo, file_path, [], None, False

    def __call__(self, command, params=None):
        params = dict(params or {})
        self.sent.append((command, params))
        if command == self.fail:
            raise RuntimeError("Live refused " + command)
        if command == "get_transport":
            return {"is_playing": self.playing, "tempo": self.tempo, "current_song_time": 8.0}
        if command == "record_arrangement" and params["action"] == "start":
            self.recording = True
            return {"recording": True, "track_index": params["track_index"], "from_beat": params["start"]}
        if command == "record_arrangement":
            self.recording = False
            return {"track_index": 3, "clip_index": 0, "start_time": 750.0, "end_time": 780.0, "file_path": self.file_path, "from_beat": 750.0}
        if command == "get_clip_properties":
            return {"start_marker": 2.0, "end_marker": 32.0, "warping": True, "file_path": self.file_path}
        return {}

    def sleep(self, seconds):
        assert self.recording
        self.slept = seconds


TRACK = {"track_index": 3, "target_id": "abc"}


def test_it_records_for_the_time_given_and_says_where_the_sound_is_in_the_file():
    live = Live()
    result = capture.record(live, TRACK, start=750.0, seconds=30.0, sleep=live.sleep)
    assert [command for command, _ in live.sent] == ["get_transport", "record_arrangement", "record_arrangement", "get_clip_properties"]
    assert live.sent[1][1] == {"action": "start", "track_index": 3, "target_id": "abc", "start": 750.0, "length": 30.5}
    assert live.slept == 30.0 and not live.recording
    assert result["file_path"] == "/tmp/take.wav" and result["from_beat"] == 750.0
    assert (result["file_start_s"], result["file_end_s"]) == (2.0, 32.0)      # Live keeps a lead-in before the first beat


def test_the_stretch_is_counted_in_beats_at_the_sets_tempo():
    live = Live(tempo=120.0)
    result = capture.record(live, TRACK, start=64.0, seconds=30.0, sleep=live.sleep)
    assert live.sent[1][1]["length"] == 61.0
    assert (result["file_start_s"], result["file_end_s"]) == (1.0, 16.0)      # markers are beats: 2 and 32 at 120 BPM


def test_recording_is_stopped_even_when_the_wait_is_cut_short():
    live = Live()
    def interrupted(seconds):
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        capture.record(live, TRACK, start=0.0, seconds=30.0, sleep=interrupted)
    assert live.sent[-1] == ("record_arrangement", {"action": "stop"}) and not live.recording


def test_it_refuses_while_live_plays_and_for_times_that_make_no_sense():
    with pytest.raises(capture.Refused, match="Stop playback first"):
        capture.record(Live(playing=True), TRACK, start=0.0, seconds=5.0)
    for seconds in (0, -1, 3601, float("nan"), True):
        with pytest.raises(capture.Refused, match="seconds"):
            capture.record(Live(), TRACK, start=0.0, seconds=seconds)
    with pytest.raises(capture.Refused, match="start"):
        capture.record(Live(), TRACK, start=-4.0, seconds=5.0)


def test_a_start_that_live_refuses_stops_nothing():
    live = Live()
    live.fail = "record_arrangement"
    with pytest.raises(RuntimeError, match="Live refused"):
        capture.record(live, TRACK, start=0.0, seconds=5.0, sleep=live.sleep)
    assert [command for command, _ in live.sent] == ["get_transport", "record_arrangement"]


# ── the tool ─────────────────────────────────────────────────────────────────

np = pytest.importorskip("numpy")
sf = pytest.importorskip("soundfile")
pytest.importorskip("scipy.signal")

from tests.fake_live_set import TOOLS, call  # noqa: F401,E402
from tests.test_clip_notes import _script_capabilities_available  # noqa: F401,E402  (autouse fixture)
from tests.test_whole_file_loudness import sine, stereo, write  # noqa: E402


@pytest.fixture
def tool(monkeypatch):
    from MCP_Server import server
    def connect(live):
        monkeypatch.setattr(server, "get_ableton_connection", lambda: type("Connection", (), {"send_command": staticmethod(live)})())
        monkeypatch.setattr(capture.time, "sleep", lambda seconds: None)
        return live
    return connect


def test_the_tool_measures_the_part_of_the_file_that_was_asked_for(tmp_path, tool):
    data = np.concatenate([sine(-6.0, 2.0), sine(-20.0, 30.0)])              # two seconds of lead-in, then the stretch
    live = tool(Live(file_path=write(tmp_path, stereo(data), name="take.wav")))
    result = json.loads(call("capture_audio", track_index=3, target_id="abc", start=750.0, seconds=30.0))
    assert result["recorded"]["file_path"].endswith("take.wav")
    assert result["measured"]["loudness"]["integrated_lufs"] == pytest.approx(-20.0, abs=0.2)
    assert result["measured"]["duration_s"] == pytest.approx(30.0, abs=0.01)


def test_the_tool_can_hold_the_recording_against_expectations(tmp_path, tool):
    live = tool(Live(file_path=write(tmp_path, stereo(np.concatenate([sine(-6.0, 2.0), sine(-20.0, 30.0)])), name="take.wav")))
    result = json.loads(call("capture_audio", track_index=3, target_id="abc", start=750.0, seconds=30.0, expect={"lufs": -14}))
    assert result["passed"] is False and [c["check"] for c in result["checks"] if not c["ok"]] == ["lufs"]


def test_a_file_live_still_holds_is_reported_with_what_to_do(tmp_path, tool):
    live = tool(Live(file_path=str(tmp_path / "held by live.wav")))
    result = json.loads(call("capture_audio", track_index=3, target_id="abc", start=750.0, seconds=30.0))
    assert result["measured"] is None and "save the set" in result["not_measured"]
    assert "start_s=2" in result["not_measured"] and "end_s=32" in result["not_measured"]


def test_a_clock_time_is_turned_into_beats(tmp_path, tool):
    live = tool(Live(file_path=str(tmp_path / "x.wav")))
    call("capture_audio", track_index=3, target_id="abc", start="12:30", seconds=5.0)
    assert [params["start"] for command, params in live.sent if command == "record_arrangement" and params["action"] == "start"] == [750.0]


def test_wrong_expectations_are_refused_before_anything_is_recorded(tool):
    live = tool(Live())
    with pytest.raises(ToolError, match="not a known check"):
        call("capture_audio", track_index=3, target_id="abc", start=0, seconds=5.0, expect={"loud": 1})
    assert live.sent == []
