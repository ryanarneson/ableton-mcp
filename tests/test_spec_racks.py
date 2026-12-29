"""A rack the user saved once becomes, in a session spec, a rack with its macros
mapped and its macro variations stored: the builder writes the preset file,
loads it, and finds each variation's macro positions through Live."""
import copy

import pytest

from MCP_Server import session_builder as sb
from tests.fake_built_set import FakeSet

SOURCE = "Presets/Instruments/Instrument Rack/Tension source.adg"
MACROS = [{"index": 0, "name": "Chain", "targets": [{"path": [], "parameter": "ChainSelector", "min": 0, "max": 3}]},
          {"index": 2, "name": "Level", "targets": [{"path": [0, "mixer"], "parameter": "Volume", "min": 0.25, "max": 1}]}]
RACK = {"rack": SOURCE, "name": "DRN_Tension", "macros": MACROS,
        "variations": [{"name": "T1", "macros": {"Chain": 0, "Level": "-6 dB"}}, {"name": "T7", "macros": {"Chain": 127}}]}


def spec(rack=None, kind="midi"):
    return {"name": "Racks", "tracks": [{"name": "Drone", "kind": kind, "devices": [copy.deepcopy(RACK if rack is None else rack)]}]}


@pytest.fixture
def live():
    fake = FakeSet()
    fake.rack_files[SOURCE] = {"kind": "Instrument", "macros": [], "variations": []}
    fake.macro_spans["Level"] = (-12.0, 0.0, "dB")
    return fake


def build(live, data=None):
    return sb.build(sb.parse_spec(data or spec()), live, sleep=lambda seconds: None)


def rack_on(live):
    return [device for device in live.named("Drone")["devices"] if device["class_name"].endswith("GroupDevice")]


def test_the_rack_is_built_loaded_and_given_its_named_variations(live):
    report = build(live)
    assert report["complete"], report
    (rack,) = rack_on(live)
    assert rack["name"] == "DRN_Tension" and [p["name"] for p in rack["parameters"][1:4]] == ["Chain", "Macro 2", "Level"]
    assert rack["variation_names"] == ["T1", "T7"]
    assert rack["variations"] == [{"Chain": 0, "Level": 63.5}, {"Chain": 127}]            # -6 dB is halfway up the Level macro
    assert live.rack_files[SOURCE] == {"kind": "Instrument", "macros": [], "variations": []}   # the saved rack is left alone


def test_a_second_build_writes_nothing(live):
    build(live)
    live.sent.clear()
    assert build(live)["applied"] == [] and live.writes() == []


def test_the_new_file_is_waited_for_in_the_browser(live):
    live.browser_lag = 3
    assert build(live)["complete"] and len(rack_on(live)) == 1


def test_a_file_the_browser_never_lists_stops_the_build(live):
    live.browser_lag = 10 ** 6
    report = build(live)
    assert not report["complete"] and "browser" in report["failed"]["message"] and rack_on(live) == []


def test_variations_given_as_macro_positions_need_one_load(live):
    data = spec(dict(RACK, variations=[{"name": "A", "macros": {"Chain": 0, "Level": 64}}]))
    assert build(live, data)["complete"]
    assert len(live.commands("load_browser_item")) == 1 and rack_on(live)[0]["variation_names"] == ["A"]


def test_an_effect_rack_keeps_one_copy_and_stores_its_variations_in_live(live):
    """Loading an effect rack again would add a second one, so its variations are
    stored through Live (unnamed there) and named in the preset file."""
    live.rack_files[SOURCE]["kind"] = "AudioEffect"
    report = build(live, spec(kind="audio"))
    assert report["complete"], report
    (rack,) = rack_on(live)
    assert rack["variations"] == [{"Chain": 0, "Macro 2": 0.0, "Level": 63.5, **{"Macro %d" % n: 0.0 for n in (4, 5, 6, 7, 8)}},
                                  {"Chain": 127, "Macro 2": 0.0, "Level": 63.5, **{"Macro %d" % n: 0.0 for n in (4, 5, 6, 7, 8)}}]
    built = live.rack_files["Presets/Instruments/Instrument Rack/DRN_Tension.adg"]
    assert [v["name"] for v in built["variations"]] == ["T1", "T7"]
    assert any("DRN_Tension" in note and "name" in note for note in report["skipped"])


def test_a_rack_without_variations_is_just_mapped_and_loaded(live):
    assert build(live, spec({"rack": SOURCE, "name": "Plain", "macros": MACROS}))["complete"]
    assert rack_on(live)[0]["variations"] == [] and len(live.commands("rack_preset")) == 2   # the check that it is there, then the write


def test_a_missing_saved_rack_stops_the_build_before_any_write(live):
    del live.rack_files[SOURCE]
    with pytest.raises(sb.Refused, match="Tension source"):
        build(live)
    assert live.writes() == []


def test_an_audit_reports_a_rack_with_the_wrong_number_of_variations(live):
    build(live)
    rack_on(live)[0]["variations"].pop()
    report = sb.audit(sb.parse_spec(spec()), live)
    assert not report["complete"] and "variations" in str(report["differences"])


def test_an_audit_of_an_empty_set_reads_only(live):
    report = sb.audit(sb.parse_spec(spec()), live)
    assert not report["complete"] and live.writes() == []


@pytest.mark.parametrize("change, where", [
    ({"name": None}, "devices[0]"),                                                   # found by its name, so it needs one
    ({"name": "Tension source"}, "devices[0].name"),                                  # would be written over the saved rack
    ({"name": "a/b"}, "devices[0].name"),
    ({"rack": "C:/x.adg"}, "devices[0].rack"),
    ({"rack": "Presets/x.txt"}, "devices[0].rack"),
    ({"macros": []}, "devices[0].macros"),
    ({"macros": [{"index": 0, "targets": []}]}, "devices[0].macros[0]"),             # a macro needs a name here
    ({"macros": MACROS + [dict(MACROS[0], index=5)]}, "devices[0].macros[2].name"),   # two macros of one name
    ({"variations": [{"name": "A", "macros": {"Depth": 1}}]}, "devices[0].variations[0].macros.Depth"),
    ({"variations": [{"name": "A", "macros": {}}]}, "devices[0].variations[0].macros"),
    ({"variations": [{"name": "A", "macros": {"Chain": 200}}]}, "devices[0].variations[0].macros.Chain"),
    ({"variations": [{"name": "A", "macros": {"Chain": 1}}, {"name": "A", "macros": {"Chain": 2}}]}, "devices[0].variations[1].name"),
    ({"device": "Utility"}, "devices[0]"),
    ({"sidechain": {"from": "Drone"}}, "devices[0]"),
])
def test_a_bad_rack_is_refused_with_the_place_named(change, where):
    rack = dict(copy.deepcopy(RACK), **change)
    if change.get("name", "") is None:
        del rack["name"]
    with pytest.raises(sb.SpecError) as error:
        sb.parse_spec(spec(rack))
    assert where in str(error.value)


# ── chains ───────────────────────────────────────────────────────────────────

PIECE = "Presets/Instruments/Instrument Rack/Vital pad.adg"
CHAINS = [{"chain": 0, "name": "G4", "zone": 0}, {"chain": 0, "preset": PIECE, "name": "Pad", "zone": 1}, {"chain": 0, "empty": True, "name": "Off", "zone": 2}]


def test_the_chains_of_a_rack_are_built_from_saved_ones(live):
    live.rack_files[PIECE] = {"kind": "Instrument", "macros": [], "variations": []}
    assert build(live, spec(dict(RACK, chains=CHAINS)))["complete"]
    assert live.rack_files["Presets/Instruments/Instrument Rack/DRN_Tension.adg"]["chains"] == CHAINS


def test_a_missing_piece_stops_the_build_before_any_write(live):
    with pytest.raises(sb.Refused, match="Vital pad"):
        build(live, spec(dict(RACK, chains=CHAINS)))
    assert live.writes() == []


@pytest.mark.parametrize("chains, where", [
    ([], "devices[0].chains"),
    ([{"name": "A"}], "devices[0].chains[0].chain"),
    ([{"chain": 0, "zone": [5, 2]}], "devices[0].chains[0].zone"),
    ([{"chain": 0, "preset": "C:/x.adg"}], "devices[0].chains[0].preset"),
    ([{"chain": 0, "empty": "yes"}], "devices[0].chains[0].empty"),
    ([{"chain": 0, "devices": []}], "devices[0].chains[0].devices"),
])
def test_bad_chains_are_refused_with_the_place_named(chains, where):
    with pytest.raises(sb.SpecError) as error:
        sb.parse_spec(spec(dict(RACK, chains=chains)))
    assert where in str(error.value)


def test_a_rack_takes_the_place_of_another_instrument_rack_on_the_track(live):
    """Seen in Live 12.4.1: the new rack is the same device as far as identity goes, so it is known by its name."""
    live.rack_files["Presets/Instruments/Instrument Rack/Old.adg"] = {"kind": "Instrument", "macros": [], "variations": []}
    track = live.add_track("Drone")
    live._do_load_browser_item({"track_index": 0, "item_uri": "rack:Presets/Instruments/Instrument Rack/Old.adg"})
    report = build(live)
    assert report["complete"], report
    assert [device["name"] for device in rack_on(live)] == ["DRN_Tension"]


def test_a_rack_live_does_not_load_is_reported_with_the_likely_cause(live):
    live.fail_on["load_browser_item"] = "Host completion was not observed; outcome unknown; do not automatically retry"
    report = build(live)
    assert not report["complete"] and "browser" in report["failed"]["message"] and "restart" in report["failed"]["message"].lower()


# ── a Vital patch in the rack ────────────────────────────────────────────────

VITAL = [{"device": [0, 0], "vital": {"osc_1": {"level": "100%"}, "voice": {"polyphony": 1}}}]


def test_a_vital_patch_is_written_into_the_rack_as_vitals_own_settings(live):
    assert build(live, spec(dict(RACK, plugins=VITAL)))["complete"]
    written = [params for _, params in live.commands("rack_preset") if params["action"] == "write"]
    assert written[0]["plugins"] == [{"device": [0, 0], "vital": {
        "settings": {"osc_1_level": 1.0, "polyphony": 1.0}, "modulations": [], "lfo_shapes": {}, "wavetables": {}}}]


def test_a_rack_that_only_carries_a_patch_needs_no_macros(live):
    rack = {"rack": SOURCE, "name": "DRN_CoreA", "plugins": VITAL}
    assert build(live, spec(rack))["complete"] and rack_on(live)[0]["name"] == "DRN_CoreA"
    written = [params for _, params in live.commands("rack_preset") if params["action"] == "write"]
    assert "macros" not in written[0] and written[0]["plugins"][0]["device"] == [0, 0]
    live.sent.clear()
    assert build(live, spec(rack))["applied"] == [] and live.writes() == []


@pytest.mark.parametrize("plugins, where", [
    ([{"device": [0, 0], "vital": {"osc_1": {"level": 3}}}], "devices[0].plugins[0].vital"),
    ([{"device": [0, 0], "vital": {"lfo_1": {"rate_hz": 0.003}}}], "devices[0].plugins[0].vital"),
    ([{"device": "first", "vital": {"voice": {"polyphony": 1}}}], "devices[0].plugins[0].device"),
    ([{"device": [0, 0]}], "devices[0].plugins[0]"),
    ([{"device": [0, 0], "vital": {"voice": {"polyphony": 1}}}] * 2, "devices[0].plugins[1].device"),
    ([{"device": [0, 0], "vital": {"osc_1": {"wavetable": "C:/x.vitaltable"}}}], "devices[0].plugins[0].vital"),
    ([], "devices[0].plugins"),
])
def test_a_bad_patch_is_refused_with_the_place_named(plugins, where):
    with pytest.raises(sb.SpecError) as error:
        sb.parse_spec(spec(dict(copy.deepcopy(RACK), plugins=plugins)))
    assert where in str(error.value)


def test_a_rack_needs_macros_or_a_patch():
    with pytest.raises(sb.SpecError) as error:
        sb.parse_spec(spec({"rack": SOURCE, "name": "Bare"}))
    assert "devices[0]" in str(error.value) and "macros" in str(error.value)
