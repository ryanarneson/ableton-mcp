"""A spec can say how loud the master should be. Loudness cannot be read from
a meter: a stretch is recorded onto an audio track of the set, the file is
measured, and on request the master's gain device is turned by the difference
and the stretch recorded again."""
import copy

import pytest

from MCP_Server import session_builder as sb
from tests.fake_built_set import FakeSet

SPEC = {
    "name": "Loud", "tempo": 60,
    "tracks": [{"name": "Drone", "kind": "audio"}, {"name": "Print", "kind": "audio", "input": "Resampling", "monitoring": "off"}],
    "master": {"devices": [{"device": "Utility", "name": "Level"}],
               "loudness": {"lufs": -20, "from": "1:00", "seconds": 30, "capture": "Print", "parameter": "Gain"}},
}


def spec(**loudness):
    data = copy.deepcopy(SPEC)
    data["master"]["loudness"].update(loudness)
    for key in [key for key, value in loudness.items() if value is None]:
        del data["master"]["loudness"][key]
    return data


@pytest.fixture
def live():
    fake = FakeSet()
    assert sb.build(sb.parse_spec(SPEC), fake)["complete"]
    fake.master_lufs, fake.master_peak = -26.0, -9.0          # what the set gives with the master's gain at 0 dB
    fake.sent.clear()
    return fake


def loudness(live, data=None, apply=False):
    return sb.loudness(sb.parse_spec(SPEC if data is None else data), live, apply=apply, sleep=lambda seconds: None,
                       measure=lambda path: live.takes[path])


def gain(live):
    return [d for d in live.master["devices"] if d["name"] == "Level"][0]["parameters"][1]["value"]


def test_measuring_reports_the_loudness_against_the_target_and_changes_nothing(live):
    report = loudness(live)
    assert report["loudness"] == {"target_lufs": [-20.5, -19.5], "found_lufs": -26.0, "off_by_lu": -6.0, "true_peak_dbtp": -9.0, "status": "off"}
    assert not report["complete"] and report["applied"] == [] and gain(live) == 0.0
    assert report["window"] == {"from_beat": 60.0, "seconds": 30.0}
    assert live.commands("set_device_parameter_value") == [] and not live.playing


def test_the_stretch_is_recorded_on_the_capture_track_and_the_take_is_not_kept(live):
    loudness(live)
    start, stop = [params for _, params in live.commands("record_arrangement")]
    assert start["action"] == "start" and start["track_index"] == 1 and start["start"] == 60.0 and start["length"] == 30.5
    assert stop == {"action": "stop", "keep": False}
    assert live.named("Print")["clips"] == []


def test_setting_turns_the_master_gain_by_the_difference_and_records_again(live):
    report = loudness(live, apply=True)
    assert gain(live) == pytest.approx(6.0)
    assert report["loudness"]["status"] == "set" and report["loudness"]["found_lufs"] == pytest.approx(-20.0)
    assert report["loudness"]["was_lufs"] == -26.0 and report["loudness"]["change_db"] == 6.0 and report["complete"]
    assert report["applied"] == [{"where": "master", "what": "Level Gain turned by +6.0 dB; the loudness went from -26.0 to -20.0 LUFS"}]
    assert len([p for _, p in live.commands("record_arrangement") if p["action"] == "start"]) == 2


def test_a_master_already_in_range_is_left_alone(live):
    live.master_lufs = -20.3
    report = loudness(live, apply=True)
    assert report["loudness"]["status"] == "ok" and report["complete"] and gain(live) == 0.0 and report["applied"] == []


def test_a_range_is_aimed_at_its_middle(live):
    report = loudness(live, spec(lufs=[-22, -20]), apply=True)
    assert report["loudness"]["target_lufs"] == [-22.0, -20.0] and gain(live) == pytest.approx(5.0)
    assert report["loudness"]["status"] == "set"


def test_a_true_peak_over_the_limit_is_reported_and_is_not_ok(live):
    live.master_peak = -4.0
    report = loudness(live, spec(true_peak_max_dbtp=-1), apply=True)
    row = report["loudness"]
    assert row["found_lufs"] == pytest.approx(-20.0) and row["true_peak_dbtp"] == pytest.approx(2.0)
    assert row["status"] == "peak" and "true peak" in row["reason"] and not report["complete"]


def test_a_limiter_holding_the_level_is_said(live):
    live.master_follows = 0.3            # only part of the gain reaches the output
    row = loudness(live, apply=True)["loudness"]
    assert row["status"] == "off" and "did not follow" in row["reason"]


def test_a_set_that_does_not_sound_the_same_twice_is_said_not_blamed_on_a_limiter(live):
    live.master_drift = [0.0, 0.9]       # the second pass comes out 0.9 LU louder than the first, gain aside
    row = loudness(live, apply=True)["loudness"]
    assert row["found_lufs"] == pytest.approx(-19.1) and row["status"] == "off"
    assert "differs between passes" in row["reason"] and "holding" not in row["reason"]


def test_a_silent_stretch_is_reported(live):
    live.master_lufs = None
    row = loudness(live, apply=True)["loudness"]
    assert row["status"] == "silent" and row["found_lufs"] is None and gain(live) == 0.0


@pytest.mark.parametrize("change, said", [
    (lambda live: setattr(live, "playing", True), "Stop playback"),
    (lambda live: live.tracks.pop(1), "Print"),
    (lambda live: live.master["devices"].clear(), "Level"),
])
def test_it_refuses_before_recording_when_it_cannot_work(live, change, said):
    change(live)
    with pytest.raises(sb.Refused, match=said):
        loudness(live, apply=True)
    assert live.commands("record_arrangement") == []


def test_a_spec_without_a_loudness_target_is_refused(live):
    data = copy.deepcopy(SPEC)
    del data["master"]["loudness"]
    with pytest.raises(sb.Refused, match="loudness"):
        loudness(live, data)


@pytest.mark.parametrize("change, where", [
    ({"lufs": 3}, "master.loudness.lufs"), ({"lufs": [-20, -22]}, "master.loudness.lufs"), ({"lufs": None}, "master.loudness"),
    ({"seconds": 0}, "master.loudness.seconds"), ({"seconds": 4000}, "master.loudness.seconds"), ({"from": "x"}, "master.loudness.from"),
    ({"capture": "Nowhere"}, "master.loudness.capture"), ({"capture": None}, "master.loudness"), ({"tolerance": 0}, "master.loudness.tolerance"),
    ({"true_peak_max_dbtp": 5}, "master.loudness.true_peak_max_dbtp"), ({"loud": 1}, "master.loudness"),
])
def test_a_bad_target_is_refused_with_the_place_named(change, where):
    with pytest.raises(sb.SpecError) as error:
        sb.parse_spec(spec(**change))
    assert where in str(error.value)


def test_the_report_reads_as_lines(live):
    text = sb.describe_loudness(loudness(live, apply=True))
    assert "Loud: loudness matches" in text and "did   master: Level Gain turned by +6.0 dB" in text and "-20.0 LUFS" in text
    text = sb.describe_loudness(loudness(FakeSetWith(live, -30.0)))
    assert "does NOT match" in text and "too quiet" in text


def FakeSetWith(live, lufs):
    live.master_lufs = lufs
    for device in live.master["devices"]:
        device["parameters"][1]["value"] = 0.0
    return live


def test_an_audit_says_loudness_was_not_checked(live):
    assert any("loudness" in line for line in sb.audit(sb.parse_spec(SPEC), live)["skipped"])


# ── the command line and the tool ────────────────────────────────────────────

import asyncio
import json

from mcp.server.fastmcp.exceptions import ToolError

from MCP_Server import capture, server


class Connection:
    def __init__(self, live):
        self.live = live

    def send_command(self, command, params=None):
        return self.live(command, params or {})


@pytest.fixture
def wired(live, monkeypatch, tmp_path):
    from MCP_Server import script_handshake
    monkeypatch.setattr(server, "get_ableton_connection", lambda: Connection(live))
    monkeypatch.setattr(script_handshake, "require_capability", lambda command: None)
    monkeypatch.setattr(capture.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(sb, "_measure_take", lambda path: live.takes[path])
    path = tmp_path / "loud.json"
    path.write_text(json.dumps(SPEC))
    return live, str(path)


def call(name, **arguments):
    content = asyncio.run(server.mcp.call_tool(name, arguments))
    return (content[0] if isinstance(content, tuple) else content)[0].text


def test_the_loudness_action_measures_and_exits_1_when_it_differs(wired, capsys):
    live, path = wired
    assert sb.main(["loudness", path]) == 1
    assert "6.0 LU too quiet" in capsys.readouterr().out and gain(live) == 0.0


def test_the_loudness_action_with_set_turns_the_master_gain_and_exits_0(wired, capsys):
    live, path = wired
    assert sb.main(["loudness", path, "--set"]) == 0
    assert "loudness matches" in capsys.readouterr().out and gain(live) == pytest.approx(6.0)


def test_the_stage_loudness_tool_measures_by_default_and_sets_on_request(wired):
    live, path = wired
    assert not json.loads(call("stage_loudness", spec_path=path))["complete"] and gain(live) == 0.0
    assert json.loads(call("stage_loudness", spec=SPEC, apply=True))["complete"] and gain(live) == pytest.approx(6.0)


def test_the_tool_says_why_when_it_refuses(wired):
    live, path = wired
    live.playing = True
    with pytest.raises(ToolError, match="Stop playback"):
        call("stage_loudness", spec_path=path, apply=True)
