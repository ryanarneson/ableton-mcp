"""A spec can say what peak each track should reach at its output. Levels are
read from Live's meters while it plays, so they are a separate step from an
ordinary build: measure, and on request turn each track's gain device until
the meter reads the target."""
import copy

import pytest

from MCP_Server import session_builder as sb
from tests.fake_built_set import FakeSet

SPEC = {
    "name": "Levels",
    "tempo": 60,
    "returns": [{"name": "Hall", "devices": [{"device": "Utility", "name": "Level"}], "level": {"peak_db": -20, "parameter": "Gain"}}],
    "tracks": [
        {"name": "Drone", "kind": "audio", "devices": [{"device": "Utility", "name": "Level"}], "level": {"peak_db": -12, "parameter": "Gain"}},
        {"name": "Breath", "kind": "audio", "devices": [{"device": "Utility", "name": "Trim"}],
         "level": {"peak_db": -22, "device": "Trim", "parameter": "Gain"}},
        {"name": "Bed", "kind": "audio"},
    ],
    "measure": {"from": "1:00", "seconds": 20},
}


def spec(**changes):
    data = copy.deepcopy(SPEC)
    data.update(changes)
    return data


@pytest.fixture
def live():
    fake = FakeSet()
    assert sb.build(sb.parse_spec(SPEC), fake)["complete"]
    fake.sources.update({"Drone": -6.0, "Breath": -22.2, "Hall": -30.0})
    fake.sent.clear()
    return fake


def levels(live, data=None, apply=False):
    return sb.levels(sb.parse_spec(SPEC if data is None else data), live, apply=apply, sleep=lambda seconds: None)


def rows(report):
    return {row["where"]: row for row in report["levels"]}


def gain(live, track, device="Level"):
    return [d for d in live.named(track)["devices"] if d["name"] == device][0]["parameters"][1]["value"]


def test_measuring_reports_each_target_against_what_was_read_and_writes_nothing(live):
    report = levels(live)
    found = rows(report)
    assert found["track 'Drone'"] == {"where": "track 'Drone'", "target_db": -12.0, "found_db": -6.0, "off_by_db": 6.0, "status": "off"}
    assert found["track 'Breath'"]["status"] == "ok" and found["return 'Hall'"]["off_by_db"] == -10.0
    assert "track 'Bed'" not in found and not report["complete"] and report["applied"] == []
    assert report["window"] == {"from_beat": 60.0, "seconds": 20.0, "tolerance_db": 0.5}
    assert live.commands("set_device_parameter_value") == [] and not live.playing and live.playhead == 8.0


def test_only_the_tracks_with_a_target_are_measured_from_the_stated_point(live):
    levels(live)
    start = [params for command, params in live.sent if command == "watch_meters" and params["action"] == "start"][0]
    assert [(t.get("track_type", "track"), t["track_index"]) for t in start["tracks"]] == [("return", 0), ("track", 0), ("track", 1)]
    assert ("set_current_song_time", {"time": 60.0}) in live.sent


def test_setting_turns_the_gain_by_the_difference_and_measures_again(live):
    report = levels(live, apply=True)
    assert gain(live, "Drone") == pytest.approx(-6.0) and gain(live, "A-Hall") == pytest.approx(10.0) and gain(live, "Breath", "Trim") == 0.0
    drone = rows(report)["track 'Drone'"]
    assert (drone["status"], drone["found_db"], drone["was_db"], drone["change_db"]) == ("set", -12.0, -6.0, -6.0)
    assert report["complete"]
    assert {"where": "track 'Drone'", "what": "Level Gain turned by -6.0 dB; the peak went from -6.0 to -12.0 dBFS"} in report["applied"]
    assert len(live.commands("start_playback")) == 2          # once to measure, once to confirm


def test_a_second_run_changes_nothing_and_plays_once(live):
    levels(live, apply=True)
    live.sent.clear()
    report = levels(live, apply=True)
    assert report["complete"] and report["applied"] == [] and len(live.commands("start_playback")) == 1


def test_a_silent_track_is_reported_and_left_alone(live):
    del live.sources["Drone"]
    report = levels(live, apply=True)
    drone = rows(report)["track 'Drone'"]
    assert drone["status"] == "silent" and drone["found_db"] is None and "nothing sounded" in drone["reason"]
    assert gain(live, "Drone") == 0.0 and not report["complete"]


def test_gain_that_does_not_reach_the_meter_is_reported_after_one_try(live):
    """Something after the gain device (a limiter, a compressor) holds the level."""
    live.gain_effect["Drone"] = 0.5
    report = levels(live, apply=True)
    drone = rows(report)["track 'Drone'"]
    assert drone["status"] == "off" and drone["found_db"] == -9.0 and "did not follow" in drone["reason"]
    assert not report["complete"] and len(live.commands("start_playback")) == 2


def test_a_change_past_the_end_of_the_control_is_not_attempted(live):
    live.sources["Drone"] = -60.0
    report = levels(live, apply=True)
    drone = rows(report)["track 'Drone'"]
    assert drone["status"] == "stuck" and "+48.0 dB" in drone["reason"] and gain(live, "Drone") == 0.0


def test_a_missing_gain_device_is_named(live):
    data = spec()
    data["tracks"][0]["level"]["device"] = "Output Trim"
    report = levels(live, data, apply=True)
    drone = rows(report)["track 'Drone'"]
    assert drone["status"] == "stuck" and "no device named 'Output Trim'" in drone["reason"]


def test_an_automated_gain_is_left_alone(live):
    live.named("Drone")["automation"][("device", 0, 1)] = [{"time": 0, "value": 0.0}, {"time": 8, "value": -6.0}]
    report = levels(live, apply=True)
    drone = rows(report)["track 'Drone'"]
    assert drone["status"] == "stuck" and "automated" in drone["reason"]


def test_a_track_that_is_not_in_live_yet_is_reported(live):
    data = spec()
    data["tracks"].append({"name": "Later", "kind": "audio", "level": {"peak_db": -18}})
    assert rows(levels(live, data))["track 'Later'"]["status"] == "missing"


def test_it_refuses_while_live_plays(live):
    live.playing = True
    with pytest.raises(sb.Refused, match="Stop playback"):
        levels(live, apply=True)
    assert live.writes() == []


def test_a_spec_without_targets_is_refused(live):
    with pytest.raises(sb.Refused, match="no level targets"):
        levels(live, {"name": "None", "tracks": [{"name": "Bed", "kind": "audio"}]})


@pytest.mark.parametrize("change, place", [
    (lambda d: d["tracks"][0].update(level={"peak_db": 9}), "tracks[0].level.peak_db"),
    (lambda d: d["tracks"][0].update(level={"peak_db": -80}), "tracks[0].level.peak_db"),
    (lambda d: d["tracks"][0].update(level={}), "tracks[0].level"),
    (lambda d: d["tracks"][0].update(level={"peak_db": -12, "knob": "x"}), "tracks[0].level"),
    (lambda d: d.pop("measure"), "measure"),
    (lambda d: d.update(measure={"from": "1:00"}), "measure"),
    (lambda d: d.update(measure={"from": "1:00", "seconds": 0}), "measure.seconds"),
    (lambda d: d.update(measure={"from": "1:00", "seconds": 20, "tolerance_db": 0}), "measure.tolerance_db"),
    (lambda d: d.update(master={"level": {"peak_db": -6}}), "master"),
])
def test_a_bad_level_spec_is_refused_with_the_place_named(change, place):
    data = spec()
    change(data)
    with pytest.raises(sb.SpecError) as error:
        sb.parse_spec(data)
    assert any(problem.startswith(place) for problem in error.value.problems), error.value.problems


def test_an_ordinary_audit_and_build_say_levels_were_not_checked(live):
    assert any("levels" in item for item in sb.audit(sb.parse_spec(SPEC), live)["skipped"])
    assert any("levels" in item for item in sb.build(sb.parse_spec(SPEC), live)["skipped"])
    assert live.commands("start_playback") == []


def test_the_report_reads_plainly(live):
    text = sb.describe_levels(levels(live))
    assert "track 'Drone': peak is -6.0 dBFS, wanted -12.0 (6.0 dB too loud)" in text
    assert "track 'Breath': peak is -22.2 dBFS, wanted -22.0 (within 0.5 dB)" in text


# ── the command line and the tool ────────────────────────────────────────────

import json
import types

from mcp.server.fastmcp.exceptions import ToolError

from MCP_Server import level_meter, server
from tests.fake_live_set import TOOLS, call  # noqa: F401,E402
from tests.test_clip_notes import _script_capabilities_available  # noqa: F401,E402  (autouse fixture)


@pytest.fixture
def wired(live, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "get_ableton_connection", lambda: types.SimpleNamespace(send_command=live))
    monkeypatch.setattr(level_meter.time, "sleep", lambda seconds: None)
    path = tmp_path / "levels.json"
    path.write_text(json.dumps(SPEC))
    return live, str(path)


def test_the_levels_action_measures_and_exits_1_when_they_differ(wired, capsys):
    live, path = wired
    assert sb.main(["levels", path]) == 1
    assert "6.0 dB too loud" in capsys.readouterr().out and live.commands("set_device_parameter_value") == []


def test_the_levels_action_with_set_turns_the_gains_and_exits_0(wired, capsys):
    live, path = wired
    assert sb.main(["levels", path, "--set"]) == 0
    assert "levels match" in capsys.readouterr().out and gain(live, "Drone") == pytest.approx(-6.0)


def test_set_is_only_for_the_levels_action(wired, capsys):
    live, path = wired
    with pytest.raises(SystemExit):
        sb.main(["audit", path, "--set"])
    assert live.sent == []


def test_the_stage_levels_tool_measures_by_default_and_sets_on_request(wired):
    live, path = wired
    report = json.loads(call("stage_levels", spec_path=path))
    assert not report["complete"] and gain(live, "Drone") == 0.0
    report = json.loads(call("stage_levels", spec=SPEC, apply=True))
    assert report["complete"] and gain(live, "Drone") == pytest.approx(-6.0)


def test_the_tool_says_why_when_it_refuses(wired):
    live, path = wired
    live.playing = True
    with pytest.raises(ToolError, match="Stop playback"):
        call("stage_levels", spec_path=path, apply=True)
