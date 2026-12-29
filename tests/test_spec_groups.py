"""Groups in a session spec. Live has no call that makes a group or moves a
track, so the builder copies a group the set already has (the seed group, kept
in the template), names the copy, and creates each track at an index inside
it, which is how a track comes to be in a group."""
import copy

import pytest

from MCP_Server import session_builder as sb
from tests.fake_built_set import FakeSet

SPEC = {
    "name": "Groups", "seed_group": "Seed",
    "tracks": [
        {"name": "Lead", "kind": "midi"},
        {"name": "Drones", "kind": "group", "volume_db": -3, "devices": [{"device": "Utility", "name": "Level"}]},
        {"name": "Drone A", "kind": "audio", "group": "Drones"},
        {"name": "Drone B", "kind": "midi", "group": "Drones"},
        {"name": "Texture", "kind": "group"},
        {"name": "Air", "kind": "audio", "group": "Texture"},
    ],
}


def spec(**changes):
    data = copy.deepcopy(SPEC)
    data.update(changes)
    return data


@pytest.fixture
def live():
    fake = FakeSet()
    fake.add_track("Keys")
    fake.add_group("Seed", "Seed track")
    fake.add_track("Bus", "audio")
    return fake


def build(live, data=None):
    return sb.build(sb.parse_spec(SPEC if data is None else data), live, sleep=lambda seconds: None)


def layout(live):
    """Each track with the name of the group it is in."""
    names = dict((track["id"], track["name"]) for track in live.tracks)
    return [(track["name"], names.get(track["group"])) for track in live.tracks]


def test_each_group_is_a_copy_of_the_seed_and_its_tracks_are_made_inside_it(live):
    report = build(live)
    assert report["complete"], report
    assert layout(live) == [
        ("Keys", None), ("Seed", None), ("Seed track", "Seed"),
        ("Drones", None), ("Drone A", "Drones"), ("Drone B", "Drones"), ("Seed track", "Drones"),
        ("Texture", None), ("Air", "Texture"), ("Seed track", "Texture"),
        ("Bus", None), ("Lead", None)]
    assert [track["kind"] for track in live.tracks if track["name"] in ("Drones", "Drone A", "Drone B")] == ["group", "audio", "midi"]


def test_the_report_says_what_was_done_and_which_seed_tracks_are_left_in_the_groups(live):
    report = build(live)
    done = [(item["where"], item["what"]) for item in report["applied"]]
    assert ("track 'Drones'", "made as a copy of the group 'Seed'") in done and ("track 'Drone A'", "created in the group 'Drones'") in done
    assert report["left_in_groups"] == [{"group": "Drones", "tracks": ["Seed track"]}, {"group": "Texture", "tracks": ["Seed track"]}]
    assert "in the group 'Drones' but not in the spec (came with the seed; delete by hand): Seed track" in sb.describe(report)


def test_a_group_track_takes_settings_and_devices_like_any_track(live):
    build(live)
    drones = live.named("Drones")
    assert drones["volume"] == pytest.approx(0.82) and [device["name"] for device in drones["devices"]] == ["Level"]


def test_building_again_writes_nothing(live):
    build(live)
    live.sent.clear()
    report = build(live)
    assert report["complete"] and report["applied"] == []
    assert live.writes() == []


def test_a_group_that_is_already_there_is_used_as_it_is(live):
    live.add_group("Drones", "Old drone")
    build(live)
    assert [name for name, group in layout(live) if group == "Drones"] == ["Drone A", "Drone B", "Old drone"]
    assert len([track for track in live.tracks if track["name"] == "Drones"]) == 1


def test_only_the_missing_tracks_of_a_group_are_made(live):
    build(live)
    data = spec()
    data["tracks"].append({"name": "Drone C", "kind": "audio", "group": "Drones"})
    data["tracks"].append({"name": "Hiss", "kind": "audio", "group": "Texture"})
    report = build(live, data)
    assert report["complete"], report
    assert [name for name, group in layout(live) if group == "Drones"] == ["Drone A", "Drone B", "Drone C", "Seed track"]
    assert [name for name, group in layout(live) if group == "Texture"] == ["Air", "Hiss", "Seed track"]


def test_an_audit_says_what_a_build_would_do_and_writes_nothing(live):
    report = sb.audit(sb.parse_spec(SPEC), live)
    found = dict((diff["where"], diff) for diff in report["differences"] if diff["field"] == "exists")
    assert found["track 'Drones'"]["fixable"] and found["track 'Drone A'"]["fixable"]
    assert live.writes() == []


@pytest.mark.parametrize("change, said", [
    (lambda live, data: data.pop("seed_group"), "seed_group"),
    (lambda live, data: data.update(seed_group="Nowhere"), "no group named 'Nowhere'"),
    (lambda live, data: data.update(seed_group="Bus"), "'Bus' is not a group"),
])
def test_without_a_usable_seed_no_group_is_made_and_its_tracks_are_not_made_elsewhere(live, change, said):
    data = spec()
    change(live, data)
    report = build(live, data)
    assert not report["complete"]
    reasons = dict((diff["where"], diff.get("reason", "")) for diff in report["differences"])
    assert said in reasons["track 'Drones'"] and "Drones" in reasons["track 'Drone A'"]
    assert [name for name, _ in layout(live)] == ["Keys", "Seed", "Seed track", "Bus", "Lead"]


def test_two_groups_with_the_seeds_name_cannot_be_told_apart(live):
    live.add_group("Seed", "Other")
    with pytest.raises(sb.Refused, match="named 'Seed'"):
        build(live)


def test_a_track_that_sits_outside_its_group_is_reported_because_live_cannot_move_it(live):
    live.add_track("Drone A", "audio")
    report = build(live)
    found = [diff for diff in report["differences"] if diff["where"] == "track 'Drone A'"]
    assert [(diff["field"], diff["wanted"], diff["found"], diff["fixable"]) for diff in found] == [("group", "Drones", None, False)]
    assert "cannot move a track" in found[0]["reason"]


def test_a_track_the_spec_wants_outside_a_group_but_is_in_one_is_reported(live):
    build(live)
    data = spec()
    del data["tracks"][3]["group"]                      # Drone B is now wanted outside
    report = build(live, data)
    found = [diff for diff in report["differences"] if diff["where"] == "track 'Drone B'"]
    assert [(diff["field"], diff["wanted"], diff["found"]) for diff in found] == [("group", None, "Drones")]


def test_a_name_held_by_an_ordinary_track_cannot_become_a_group(live):
    live.add_track("Drones", "audio")
    report = build(live)
    found = [diff for diff in report["differences"] if diff["where"] == "track 'Drones'"]
    assert found[0]["field"] == "kind" and not found[0]["fixable"]
    assert "Drone A" not in [name for name, _ in layout(live)]


def test_a_script_that_does_not_report_groups_is_refused(live):
    live.reports_groups = False
    with pytest.raises(sb.Refused, match="older"):
        build(live)


def test_a_spec_without_groups_does_not_ask_for_them(live):
    live.reports_groups = False
    assert build(live, {"name": "Plain", "tracks": [{"name": "Lead", "kind": "midi"}]})["complete"]


@pytest.mark.parametrize("change, where", [
    (lambda tracks: tracks[2].update(group="Nowhere"), "tracks[2].group"),
    (lambda tracks: tracks[2].update(group="Lead"), "tracks[2].group"),
    (lambda tracks: tracks[4].update(group="Drones"), "tracks[4].group"),
    (lambda tracks: tracks[1].update(input="Resampling"), "tracks[1]"),
    (lambda tracks: tracks[1].update(monitoring="in"), "tracks[1]"),
    (lambda tracks: tracks[1].update(clips=[]), "tracks[1]"),
    (lambda tracks: tracks[2].update(group=3), "tracks[2].group"),
])
def test_a_bad_group_in_the_spec_is_refused_with_the_place_named(change, where):
    data = spec()
    change(data["tracks"])
    with pytest.raises(sb.SpecError) as error:
        sb.parse_spec(data)
    assert where in str(error.value)


def test_the_seed_must_be_a_name():
    with pytest.raises(sb.SpecError) as error:
        sb.parse_spec(spec(seed_group=4))
    assert "seed_group" in str(error.value)
