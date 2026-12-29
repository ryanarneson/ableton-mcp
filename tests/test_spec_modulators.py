"""A session spec states the MCP's own modulators: which track each sits on
and what it moves, by track, device and parameter name. A build loads and
points them after everything they point at exists; an audit compares the
numbers the device holds with the ones the names stand for now, so a track
that was moved shows as a difference and the next build points it again."""
import copy

import pytest

from MCP_Server import max_modulator as mm
from MCP_Server import session_builder as sb
from tests.fake_built_set import FakeSet

LFO = {"on": "Bass", "name": "Filter LFO", "target": {"track": "Pad", "device": "Level", "parameter": "Gain"},
       "rate": 0.5, "min": 20, "max": 60, "shape": "triangle"}


def spec(*modulators):
    return {"name": "Mod", "returns": [{"name": "Hall"}],
            "tracks": [{"name": "Pad", "kind": "audio", "devices": [{"device": "Utility", "name": "Level"}]},
                       {"name": "Bass", "kind": "audio"}],
            "modulators": [copy.deepcopy(item) for item in (modulators or (LFO,))]}


@pytest.fixture
def live():
    return FakeSet()


def build(live, data=None):
    return sb.build(sb.parse_spec(data or spec()), live, sleep=lambda seconds: None)


def held(live, track="Bass", name="Filter LFO"):
    device = [d for d in live.named(track)["devices"] if d["name"] == name][0]
    return dict((p["name"], p["value"]) for p in device["parameters"])


def test_a_build_loads_the_modulator_and_points_it(live):
    report = build(live)
    assert report["complete"], report
    values = held(live)
    pad = [t["name"] for t in live.tracks].index("Pad")
    assert (values["Map"], values["Target Track"], values["Target Device"], values["Target Parameter"]) == (1, pad, 0, 1)
    assert (values["Rate"], values["Min"], values["Max"], values["Shape"]) == (0.5, 20, 60, mm.SHAPES.index("triangle"))
    assert any("pointed at" in applied["what"] for applied in report["applied"])


def test_a_second_build_writes_nothing(live):
    build(live)
    live.sent.clear()
    assert build(live)["complete"] and live.writes() == []


def test_an_audit_sees_a_changed_setting_and_a_build_sets_it(live):
    build(live)
    changed = spec(dict(LFO, rate=2))
    report = sb.audit(sb.parse_spec(changed), live)
    assert [(d["where"], d["fixable"]) for d in report["differences"]] == [("modulator 'Filter LFO' on track 'Bass'", True)]
    assert "Rate" in str(report["differences"][0]["found"])
    assert build(live, changed)["complete"] and held(live)["Rate"] == 2
    assert len([d for d in live.named("Bass")["devices"] if d["name"] == "Filter LFO"]) == 1


def test_a_target_that_moved_is_seen_and_pointed_again(live):
    build(live)
    live.tracks.insert(0, live._track("New", "audio"))          # someone added a track above: every index moved
    data = spec()
    data["tracks"].insert(0, {"name": "New", "kind": "audio"})
    report = sb.audit(sb.parse_spec(data), live)
    assert [d["where"] for d in report["differences"]] == ["modulator 'Filter LFO' on track 'Bass'"]
    assert build(live, data)["complete"] and held(live)["Target Track"] == [t["name"] for t in live.tracks].index("Pad")


def test_mixer_controls_and_sends_are_targets_too(live):
    volume = {"on": "Bass", "name": "Swell", "target": {"return": "Hall", "mixer": "volume"}, "rate": 0.1}
    send = {"on": "Bass", "name": "Throw", "target": {"track": "Pad", "send": "Hall"}, "source": "envelope", "attack": 5}
    assert build(live, spec(volume, send))["complete"]
    swell, throw = held(live, name="Swell"), held(live, name="Throw")
    assert (swell["Target Scope"], swell["Target Kind"], swell["Map"]) == (1, 1, 1)
    assert (throw["Target Kind"], throw["Target Parameter"], throw["Source"], throw["Attack"]) == (3, 0, 1, 5)


def test_a_target_that_is_not_in_live_is_reported_and_nothing_is_loaded(live):
    report = build(live, spec(dict(LFO, target={"track": "Pad", "device": "Filter", "parameter": "Frequency"})))
    assert not report["complete"] and "no device 'Filter'" in report["differences"][0]["reason"]
    assert [d["name"] for d in live.named("Bass")["devices"]] == []


def test_a_missing_device_file_stops_the_build_with_how_to_install_it(live):
    live.modulator_installed = False
    report = build(live)
    assert not report["complete"] and "ableton-mcp-install-script" in report["failed"]["message"]


@pytest.mark.parametrize("change, message", [
    ({"on": "Nowhere"}, "names no track of this spec"),
    ({"target": {"track": "Pad", "device": "Level"}}, "parameter"),
    ({"target": {"track": "Pad", "return": "Hall", "mixer": "pan"}}, "exactly one of track, return or master"),
    ({"target": {"track": "Pad", "mixer": "width"}}, "volume or pan"),
    ({"target": {"track": "Pad", "send": "Nope"}}, "names no return of this spec"),
    ({"shape": "wobbly"}, "sine"),
    ({"rate": 99}, "0.01 to 20"),
    ({"depth": 3}, "depth"),
    ({"target": {"track": "Pad", "device_path": [0, 1], "parameter": "Gain"}}, "device_path"),
])
def test_a_modulator_is_checked_before_anything_is_built(change, message):
    with pytest.raises(sb.SpecError, match=message):
        sb.parse_spec(spec(dict(LFO, **change)))


def test_two_modulators_on_a_track_need_two_names():
    with pytest.raises(sb.SpecError, match="same name"):
        sb.parse_spec(spec(LFO, dict(LFO, target={"track": "Pad", "mixer": "pan"})))
