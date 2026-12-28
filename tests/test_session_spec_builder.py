"""A session described in a spec is built in Live, checked against it, and can
be audited without changing anything."""
import copy

import pytest

from MCP_Server import session_builder as sb
from tests.fake_built_set import FakeSet

SPEC = {
    "name": "Example",
    "tempo": 60,
    "returns": [{"name": "Hall", "color_index": 5}],
    "tracks": [
        {"name": "Sub Bus", "kind": "audio", "color_index": 3, "volume_db": -6, "panning": -0.25,
         "devices": [{"device": "Utility", "name": "Trim", "parameters": {"Gain": "-6 dB", "Mute": 0}},
                     {"device": "Roar", "properties": {"routing_mode_index": "Serial", "env_listen": True}}]},
        {"name": "Drone", "kind": "midi", "output": "Sub Bus", "monitoring": "in", "mute": True,
         "sends": {"Hall": "-12 dB"},
         "devices": [{"plugin": "Vital"},
                     {"device": "Compressor", "name": "Duck", "parameters": {"Threshold": "-20 dB"},
                      "sidechain": {"from": "Sub Bus", "channel": "Pre FX"}}]},
    ],
    "locators": [{"time": "0:00", "name": "Intro"}, {"time": "1:30", "name": "Arrival"}],
    "automation": [{"track": "Sub Bus", "parameter": "volume",
                    "points": [{"time": "0:00", "value": "-inf dB", "curve": "sqrt"}, {"time": "0:30", "value": "-6 dB"}]}],
    "manual": ["Map Macro 1 of the Texture rack to Grain Size"],
}


def spec(**changes):
    data = copy.deepcopy(SPEC)
    data.update(changes)
    return data


@pytest.fixture
def live():
    return FakeSet()


def build(live, data=None):
    return sb.build(sb.parse_spec(SPEC if data is None else data), live)


def audit(live, data=None):
    return sb.audit(sb.parse_spec(SPEC if data is None else data), live)


# ── the spec itself ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("change, where", [
    ({"tracks": [{"name": "A", "kind": "midi", "colour": 3}]}, "tracks[0].colour"),
    ({"tracks": [{"name": "A", "kind": "drums"}]}, "tracks[0].kind"),
    ({"tracks": [{"kind": "midi"}]}, "tracks[0].name"),
    ({"tracks": [{"name": "A", "kind": "midi"}, {"name": "A", "kind": "audio"}]}, "tracks[1].name"),
    ({"tracks": [{"name": "A", "kind": "midi", "devices": [{"device": "Utility", "plugin": "Vital"}]}]}, "tracks[0].devices[0]"),
    ({"tracks": [{"name": "A", "kind": "midi", "devices": [{"name": "Trim"}]}]}, "tracks[0].devices[0]"),
    ({"tracks": [{"name": "A", "kind": "midi", "volume_db": "loud"}]}, "tracks[0].volume_db"),
    ({"tracks": [{"name": "A", "kind": "midi", "devices": [{"plugin": "Vital", "name": "Pad"}]}]}, "tracks[0].devices[0].name"),
    ({"tracks": [{"name": "A", "kind": "midi", "monitoring": "on"}]}, "tracks[0].monitoring"),
    ({"tempo": 0}, "tempo"),
    ({"locators": [{"time": "1:75", "name": "X"}]}, "locators[0].time"),
    ({"automation": [{"track": "Hall", "parameter": "volume", "points": [{"time": 0, "value": 0}, {"time": 4, "value": 1}]}]},
     "automation[0].track"),
    ({"automation": [{"track": "Sub Bus", "parameter": "width", "points": [{"time": 0, "value": 0}, {"time": 4, "value": 1}]}]},
     "automation[0].parameter"),
    ({"automation": [{"track": "Sub Bus", "parameter": "volume", "points": [{"time": 0, "value": 0}]}]}, "automation[0].points"),
    ({"surprise": 1}, "surprise"),
])
def test_a_bad_spec_is_refused_with_the_place_named(change, where):
    with pytest.raises(sb.SpecError) as error:
        sb.parse_spec(spec(**change))
    assert where in str(error.value)


def test_every_problem_in_a_spec_is_reported_at_once():
    with pytest.raises(sb.SpecError) as error:
        sb.parse_spec(spec(tempo=-1, surprise=1))
    assert "tempo" in str(error.value) and "surprise" in str(error.value)


def test_a_note_is_allowed_anywhere_and_ignored(live):
    data = spec(note="why this session exists")
    data["tracks"][0]["note"] = "the floor"
    data["tracks"][0]["devices"][0]["note"] = "gain staging"
    assert build(live, data)["complete"]


# ── state tables ─────────────────────────────────────────────────────────────

TABLE = {"states": [{"name": "Dark", "time": "0:00"}, {"name": "Rise", "time": "1:00", "fade": "0:20"},
                    {"name": "Hold", "time": "2:00"}, {"name": "Out", "time": "3:00", "fade": 30}], "end": "4:00",
         "rows": [{"track": "Sub Bus", "parameter": "volume", "values": ["-inf dB", "-6 dB", None, "-inf dB"], "curve": "sqrt"}]}


def test_a_state_table_row_becomes_one_lane_with_fades():
    lane, = sb.lanes_from_state_table(TABLE, tempo=60)
    assert (lane["track"], lane["parameter"]) == ("Sub Bus", "volume")
    assert lane["points"] == [
        {"time": 0.0, "value": "-inf dB", "curve": "hold"},
        {"time": 60.0, "value": "-inf dB", "curve": "sqrt"}, {"time": 80.0, "value": "-6 dB", "curve": "hold"},
        {"time": 180.0, "value": "-6 dB", "curve": "sqrt"}, {"time": 210.0, "value": "-inf dB", "curve": "hold"},
        {"time": 240.0, "value": "-inf dB", "curve": "hold"}]


def test_a_state_without_a_fade_is_a_step():
    table = {"states": [{"name": "A", "time": 0}, {"name": "B", "time": 16}], "end": 32,
             "rows": [{"track": "Sub Bus", "parameter": "panning", "values": [0, 0.5]}]}
    lane, = sb.lanes_from_state_table(table, tempo=120)
    assert lane["points"] == [{"time": 0.0, "value": 0, "curve": "hold"}, {"time": 16.0, "value": 0.5, "curve": "hold"},
                              {"time": 32.0, "value": 0.5, "curve": "hold"}]


def test_clock_times_follow_the_tempo():
    table = {"states": [{"name": "A", "time": "0:00"}, {"name": "B", "time": "1:00"}], "end": "2:00",
             "rows": [{"track": "Sub Bus", "parameter": "panning", "values": [0, 0.5]}]}
    lane, = sb.lanes_from_state_table(table, tempo=96)
    assert lane["points"][1]["time"] == 96.0


def test_a_row_that_never_changes_still_spans_the_table():
    table = {"states": [{"name": "A", "time": 0}, {"name": "B", "time": 16}], "end": 32,
             "rows": [{"track": "Sub Bus", "parameter": "panning", "values": [0.5, None]}]}
    lane, = sb.lanes_from_state_table(table, tempo=120)
    assert lane["points"] == [{"time": 0.0, "value": 0.5, "curve": "hold"}, {"time": 32.0, "value": 0.5, "curve": "hold"}]


@pytest.mark.parametrize("change, where", [
    ({"states": [{"name": "A", "time": 0}]}, "state_table.states"),
    ({"end": None}, "state_table.end"),
    ({"end": "3:10"}, "state_table.end"),
    ({"states": [{"name": "A", "time": 8}, {"name": "B", "time": 4}]}, "state_table.states[1].time"),
    ({"states": [{"name": "A", "time": 0}, {"name": "B", "time": 4, "fade": 8}, {"name": "C", "time": 6}]}, "state_table.states[1].fade"),
    ({"rows": [{"track": "Sub Bus", "parameter": "volume", "values": ["-6 dB"]}]}, "state_table.rows[0].values"),
    ({"rows": [{"track": "Sub Bus", "parameter": "volume", "values": [None, "-6 dB", None, None]}]}, "state_table.rows[0].values"),
])
def test_a_bad_state_table_is_refused(change, where):
    table = dict(copy.deepcopy(TABLE), **change)
    if table["end"] is None:
        del table["end"]            # Live drops automation back after its last point, so the end must be said
    with pytest.raises(sb.SpecError) as error:
        sb.parse_spec(spec(state_table=table))
    assert where in str(error.value)


def test_a_state_table_is_written_as_automation_with_a_locator_per_state(live):
    report = build(live, spec(state_table=dict(copy.deepcopy(TABLE), locators=True), automation=[], locators=[]))
    assert report["complete"]
    assert [point["time"] for point in live.named("Sub Bus")["automation"][("volume", None)]] == [0.0, 60.0, 80.0, 180.0, 210.0, 240.0]
    assert live.locators == [(0.0, "Dark"), (60.0, "Rise"), (120.0, "Hold"), (180.0, "Out")]


# ── building ─────────────────────────────────────────────────────────────────

def test_an_empty_set_is_built_to_the_spec(live):
    report = build(live)
    assert report["complete"] and report["differences"] == [] and report["failed"] is None
    assert live.tempo == 60
    assert [(t["name"], t["kind"]) for t in live.tracks] == [("Sub Bus", "audio"), ("Drone", "midi")]
    assert [(r["name"], r["color_index"]) for r in live.returns] == [("A-Hall", 5)]
    sub, drone = live.tracks
    assert (sub["color_index"], sub["volume"], sub["panning"]) == (3, pytest.approx(0.79), -0.25)
    assert [(d["name"], d["class_name"]) for d in sub["devices"]] == [("Trim", "Utility"), ("Roar", "Roar")]
    assert [p["value"] for p in sub["devices"][0]["parameters"]] == [1.0, -6.0, 0]
    assert sub["devices"][1]["properties"] == {"routing_mode_index": 1, "env_listen": True}
    assert (drone["output"], drone["monitoring"], drone["mute"]) == ("Sub Bus", "in", True)
    assert drone["sends"] == [pytest.approx(0.8)]
    assert [(d["name"], d["class_name"]) for d in drone["devices"]] == [("Vital", "PluginDevice"), ("Duck", "Compressor")]
    duck = drone["devices"][1]
    assert duck["routing"] == {"type": "Sub Bus", "channel": "Pre FX"} and duck["parameters"][2]["value"] == 1.0
    assert live.locators == [(0.0, "Intro"), (90.0, "Arrival")]
    assert sub["automation"][("volume", None)] == [{"time": 0.0, "value": 0.0, "curve": "sqrt"},
                                                   {"time": 30.0, "value": pytest.approx(0.79), "curve": "linear"}]


def test_the_report_says_what_was_done_and_what_is_left_for_the_user(live):
    report = build(live)
    assert {"where": "track 'Sub Bus'", "what": "created"} in report["applied"]
    assert {"where": "track 'Sub Bus' / device 'Trim'", "what": "Gain set to -6 dB"} in report["applied"]
    assert report["manual"] == ["Map Macro 1 of the Texture rack to Grain Size"]


def test_building_twice_writes_nothing_the_second_time(live):
    build(live)
    live.sent.clear()
    report = build(live)
    assert report["complete"] and report["applied"] == [] and live.writes() == []


def test_an_existing_track_is_kept_and_only_what_differs_is_written(live):
    build(live)
    live.named("Sub Bus")["panning"] = 0.5
    live.named("Drone")["devices"][1]["parameters"][1]["value"] = -3.0
    live.sent.clear()
    report = build(live)
    assert report["complete"] and sorted(live.writes()) == ["set_device_parameter_value", "set_track_mixer"]
    assert len(live.tracks) == 2 and live.named("Sub Bus")["panning"] == -0.25


def test_tracks_not_in_the_spec_are_left_alone_and_listed(live):
    other = live.add_track("My sketch", "midi", volume=0.3)
    report = build(live)
    assert report["complete"] and other["volume"] == 0.3 and live.tracks[0] is other
    assert report["not_in_spec"] == ["My sketch"]


def test_writes_go_to_live_in_batches_of_at_most_32(live):
    many = spec(tracks=[{"name": "T%d" % i, "kind": "midi", "color_index": 4} for i in range(40)], automation=[], locators=[])
    assert build(live, many)["complete"] and len(live.tracks) == 40
    singles = [command for command, _ in live.sent if command != "batch"]
    inside = sum(len(operations) for operations in live.batches())
    assert max(len(operations) for operations in live.batches()) <= 32
    assert len(singles) - inside <= 6          # all but a few preflight reads travel in a batch


def test_display_values_that_agree_are_not_written_again(live):
    build(live)
    live.sent.clear()
    data = spec()
    data["tracks"][0]["devices"][0]["parameters"]["Gain"] = "-6.0 dB"
    data["tracks"][1]["sends"]["Hall"] = "-12.0 dB"
    assert build(live, data)["applied"] == []


def test_a_return_is_found_with_or_without_the_letter_live_puts_before_its_name(live):
    build(live)
    assert live.returns[0]["name"] == "A-Hall"
    live.sent.clear()
    data = spec()
    data["tracks"][1]["sends"] = {"A-Hall": "-12 dB"}
    report = build(live, data)
    assert report["complete"] and report["applied"] == [] and len(live.returns) == 1


def test_two_returns_that_answer_to_one_name_are_refused(live):
    live.add_return("Hall")
    live.add_return("Hall")
    with pytest.raises(sb.Refused, match="Hall"):
        build(live)


def test_a_device_that_arrives_under_another_name_is_named_as_the_spec_says(live):
    """A user's default preset can rename a device as it is inserted."""
    live.default_names["Roar"] = "My Roar Default"
    live.default_names["Utility"] = "Channel Trim"
    assert build(live)["complete"]
    assert [d["name"] for d in live.named("Sub Bus")["devices"]] == ["Trim", "Roar"]
    live.sent.clear()
    assert build(live)["applied"] == [] and len(live.named("Sub Bus")["devices"]) == 2


def test_a_fixed_value_is_never_written_to_a_parameter_that_has_automation(live):
    """With the playhead inside an automated stretch the fader reads the
    automated value. Writing the fixed one would switch the automation off."""
    build(live)
    live.named("Sub Bus")["volume"] = 0.2
    live.sent.clear()
    report = build(live)
    assert report["complete"] and live.writes() == []


def test_automation_in_live_that_the_spec_does_not_ask_for_is_reported_not_overridden(live):
    build(live, spec(automation=[]))
    sub = live.named("Sub Bus")
    sub["automation"][("panning", None)] = [{"time": 0.0, "value": 1.0, "curve": "linear"}, {"time": 8.0, "value": 1.0, "curve": "linear"}]
    sub["panning"] = 1.0
    live.sent.clear()
    report = build(live, spec(automation=[]))
    assert live.writes() == [] and not report["complete"]
    assert {"where": "track 'Sub Bus'", "field": "panning", "wanted": -0.25, "found": 1.0, "fixable": False,
            "reason": "the parameter is automated in Live, and a fixed value would switch that automation off"} in report["differences"]


def test_a_plugin_whose_device_has_another_name_is_not_loaded_twice(live):
    """Live does not keep a new name on a plugin device, so it is found by being a plugin."""
    live.plugin_device_names["Vital"] = "Vital Audio Vital"
    assert build(live)["complete"]
    live.sent.clear()
    assert build(live)["applied"] == []
    assert [d["class_name"] for d in live.named("Drone")["devices"]] == ["PluginDevice", "Compressor"]


def test_two_of_one_plugin_on_a_track_are_both_loaded_once(live):
    data = spec()
    data["tracks"][1]["devices"] = [{"plugin": "Vital"}, {"plugin": "Vital"}]
    assert build(live, data)["complete"]
    live.sent.clear()
    assert build(live, data)["applied"] == [] and len(live.named("Drone")["devices"]) == 2


# ── refusals before anything is written ──────────────────────────────────────

def test_a_missing_plugin_stops_the_build_before_any_write(live):
    live.plugins.clear()
    with pytest.raises(sb.Refused) as error:
        build(live)
    assert "Vital" in str(error.value) and live.writes() == []


def test_a_build_is_refused_while_live_is_playing(live):
    live.playing = True
    with pytest.raises(sb.Refused, match="[Ss]top"):
        build(live)
    assert live.writes() == []


def test_two_live_tracks_with_a_name_the_spec_uses_are_refused(live):
    live.add_track("Sub Bus", "audio")
    live.add_track("Sub Bus", "audio")
    with pytest.raises(sb.Refused, match="Sub Bus"):
        build(live)
    assert live.writes() == []


def test_a_send_to_a_return_nobody_has_is_refused(live):
    data = spec()
    data["tracks"][1]["sends"] = {"B-Plate": "-6 dB"}
    with pytest.raises(sb.Refused, match="B-Plate"):
        build(live, data)
    assert live.writes() == []


def test_automation_for_a_track_that_will_not_exist_is_refused(live):
    data = spec(automation=[{"track": "Ghost", "parameter": "volume", "points": [{"time": 0, "value": 0}, {"time": 4, "value": 1}]}])
    with pytest.raises(sb.Refused, match="Ghost"):
        build(live, data)


def test_automation_may_target_a_track_that_is_only_in_live(live):
    live.add_track("Old pad", "midi")
    data = spec(automation=[{"track": "Old pad", "parameter": "panning", "points": [{"time": 0, "value": -1}, {"time": 8, "value": 1}]}])
    assert build(live, data)["complete"]
    assert [p["value"] for p in live.named("Old pad")["automation"][("panning", None)]] == [-1, 1]


# ── what cannot be fixed, and failures part way ──────────────────────────────

def test_a_track_of_the_wrong_kind_is_reported_not_rebuilt(live):
    live.add_track("Drone", "audio")
    report = build(live)
    assert not report["complete"]
    assert {"where": "track 'Drone'", "field": "kind", "wanted": "midi", "found": "audio", "fixable": False,
            "reason": "Live cannot change a track's kind; rename the existing track and build again"} in report["differences"]
    assert len([t for t in live.tracks if t["name"] == "Drone"]) == 1


def test_a_failure_stops_the_build_and_says_where(live):
    live.fail_on["set_device_property"] = "Live said no"
    report = build(live)
    assert not report["complete"]
    assert report["failed"]["where"] == "track 'Sub Bus' / device 'Roar'" and "Live said no" in report["failed"]["message"]
    assert len(live.tracks) == 2 and live.locators == []          # earlier steps stayed, later ones did not run
    assert any(item["where"] == "track 'Sub Bus'" and item["what"] == "created" for item in report["applied"])


def test_running_again_after_a_failure_finishes_the_job(live):
    live.fail_on["set_device_property"] = "Live said no"
    build(live)
    live.fail_on.clear()
    report = build(live)
    assert report["complete"] and len(live.tracks) == 2 and len(live.named("Sub Bus")["devices"]) == 2


def test_a_value_live_does_not_keep_is_reported_as_a_difference(live):
    data = spec()
    data["tracks"][0]["devices"][0]["parameters"] = {"Gain": "-6 dB", "Width": 1}
    report = build(live, data)
    assert not report["complete"]
    assert {"where": "track 'Sub Bus' / device 'Trim'", "field": "Width", "wanted": 1, "found": None, "fixable": False,
            "reason": "the device has no parameter of that name; it has: Device On, Gain, Mute"} in report["differences"]


# ── auditing ─────────────────────────────────────────────────────────────────

def test_an_audit_of_an_empty_set_lists_what_is_missing_and_writes_nothing(live):
    report = audit(live)
    assert not report["complete"] and live.writes() == []
    assert {"where": "track 'Sub Bus'", "field": "exists", "wanted": True, "found": False, "fixable": True} in report["differences"]
    assert {"where": "song", "field": "tempo", "wanted": 60.0, "found": 96.0, "fixable": True} in report["differences"]


def test_an_audit_of_a_built_set_is_clean(live):
    build(live)
    live.sent.clear()
    report = audit(live)
    assert report["complete"] and report["differences"] == [] and live.writes() == []


def test_an_audit_names_each_setting_that_drifted(live):
    build(live)
    live.named("Drone")["output"] = "Main"
    live.named("Drone")["sends"][0] = 0.0
    live.named("Sub Bus")["devices"][1]["properties"]["routing_mode_index"] = 2
    live.named("Sub Bus")["automation"].clear()
    found = {(d["where"], d["field"]): (d["wanted"], d["found"]) for d in audit(live)["differences"]}
    assert found[("track 'Drone'", "output")] == ("Sub Bus", "Main")
    assert found[("track 'Drone'", "send to 'Hall'")] == ("-12 dB", "-inf dB")
    assert found[("track 'Sub Bus' / device 'Roar'", "routing_mode_index")] == ("Serial", "Parallel")
    assert ("automation of track 'Sub Bus' volume", "values") in found


def test_an_audit_works_while_live_plays_but_skips_automation(live):
    build(live)
    live.playing = True
    report = audit(live)
    assert report["complete"] and report["skipped"] == ["automation (Live is playing; it can only be read while stopped)"]


def test_the_example_spec_in_the_repository_is_well_formed():
    import os
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec_ = sb.load_spec(os.path.join(root, "examples", "session-spec-example.json"))
    assert len(sb.lanes_from_state_table(spec_["state_table"], spec_["tempo"])) == 3


@pytest.mark.parametrize("wanted, found, same", [
    ("1.5 : 1", "1.50 : 1", True), ("2:1", "2.00 : 1", True), ("4 : 1", "1.50 : 1", False), ("1.5 : 1", "1.5 dB", False)])
def test_ratios_are_compared_as_numbers(wanted, found, same):
    assert sb.same_display(wanted, found) is same
