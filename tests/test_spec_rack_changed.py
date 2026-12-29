"""A rack that is already on its track is not rebuilt, and Live cannot be asked
what a rack's macros are mapped to. So each preset the builder writes carries
a stamp of the definition it was written from, and a later run compares the
spec with that stamp: a rack whose definition changed since it was built is
reported, and an instrument rack (which Live replaces in place) is rebuilt."""
import copy

import pytest

from MCP_Server import session_builder as sb
from tests.fake_built_set import FakeSet
from tests.test_spec_racks import MACROS, RACK, SOURCE, spec


@pytest.fixture
def live():
    fake = FakeSet()
    fake.rack_files[SOURCE] = {"kind": "Instrument", "macros": [], "variations": []}
    fake.rack_files[SOURCE.replace("Instruments/Instrument Rack", "Audio Effects/Audio Effect Rack")] = {"kind": "AudioEffect", "macros": [], "variations": []}
    fake.macro_spans["Level"] = (-12.0, 0.0, "dB")
    return fake


def build(live, data):
    return sb.build(sb.parse_spec(data), live, sleep=lambda seconds: None)


def changed():
    rack = copy.deepcopy(RACK)
    rack["macros"][1]["targets"][0]["min"] = 0.5                     # a mapping's range: nothing Live can be asked about
    return rack


def test_the_written_preset_carries_a_stamp_of_its_definition(live):
    build(live, spec())
    stamps = [params.get("stamp") for _, params in live.commands("rack_preset") if params["action"] == "write"]
    assert stamps and all(stamp and stamp.startswith("ableton-mcp ") for stamp in stamps) and len(set(stamps)) == 1


def test_an_unchanged_rack_is_left_alone(live):
    build(live, spec())
    live.sent.clear()
    report = build(live, spec())
    assert report["complete"] and live.writes() == []


def test_a_changed_definition_is_seen_by_an_audit(live):
    build(live, spec())
    report = sb.audit(sb.parse_spec(spec(changed())), live)
    assert [(d["where"], d["field"], d["fixable"]) for d in report["differences"]] == [("track 'Drone' / device 'DRN_Tension'", "definition", True)]


def test_a_changed_instrument_rack_is_rebuilt_in_place(live):
    build(live, spec())
    live.sent.clear()
    report = build(live, spec(changed()))
    assert report["complete"], report
    racks = [device for device in live.named("Drone")["devices"] if device["class_name"].endswith("GroupDevice")]
    assert len(racks) == 1 and len(racks[0]["variations"]) == 2
    assert any("rebuilt" in applied["what"] for applied in report["applied"])
    # Seen in Live: a rack loaded over one that looks the same gives nothing to observe. The old one is renamed first,
    # so the new one is known by its name, and a load that fails leaves a rack that is plainly the old one.
    renamed = [params["name"] for _, params in live.commands("edit_device") if params.get("action") == "rename"]
    assert renamed == ["DRN_Tension (being replaced)"]
    live.sent.clear()
    assert build(live, spec(changed()))["complete"] and live.writes() == []


def test_a_changed_effect_rack_is_reported_and_left_because_a_second_one_would_be_added(live):
    rack = dict(copy.deepcopy(RACK), rack=SOURCE.replace("Instruments/Instrument Rack", "Audio Effects/Audio Effect Rack"), name="FX")
    del rack["variations"]
    build(live, spec(rack, kind="audio"))
    live.sent.clear()
    again = copy.deepcopy(rack)
    again["macros"][1]["targets"][0]["min"] = 0.5
    report = build(live, spec(again, kind="audio"))
    assert not report["complete"] and live.writes() == []
    assert "delete the rack" in report["differences"][0]["reason"]


def test_a_rack_built_before_stamps_or_by_hand_is_not_touched(live):
    build(live, spec())
    for made in live.rack_files.values():
        made.pop("stamp", None)
    live.sent.clear()
    assert build(live, spec(changed()))["complete"] and live.writes() == []


def test_a_rack_missing_a_macro_the_spec_names_is_reported(live):
    build(live, spec())
    rack = [device for device in live.named("Drone")["devices"] if device["class_name"].endswith("GroupDevice")][0]
    rack["parameters"][3]["name"] = "Macro 3"                         # someone renamed it in Live
    for made in live.rack_files.values():
        made.pop("stamp", None)
    report = sb.audit(sb.parse_spec(spec()), live)
    assert [(d["field"], d["wanted"]) for d in report["differences"]] == [("macro", "Level")]


# ── the stamp in the preset file ─────────────────────────────────────────────

import gzip  # noqa: E402

from tests.fake_live_set import policy  # noqa: F401,E402  (fixture)
from tests.test_rack_preset_macros import library, rs  # noqa: F401,E402  (fixtures)

CORE = "Presets/Audio Effects/Audio Effect Rack/Core.adg"
MAP = [{"index": 0, "name": "Level", "targets": [{"path": [0, 0], "parameter": "Gain", "min": 0, "max": 1}]}]


def test_the_stamp_is_kept_in_the_racks_info_text_and_read_back(library):
    inst, folder = library
    assert inst._cmd_rack_preset({"action": "read", "source": CORE})["stamp"] == ""
    inst._cmd_rack_preset({"action": "write", "source": CORE, "name": "Built", "macros": MAP, "stamp": "ableton-mcp 0123456789abcdef"})
    assert inst._cmd_rack_preset({"action": "read", "source": CORE.replace("Core", "Built")})["stamp"] == "ableton-mcp 0123456789abcdef"
    assert inst._cmd_rack_preset({"action": "read", "source": CORE})["stamp"] == ""           # the source is untouched
    with gzip.open(str(folder / "Built.adg"), "rb") as handle:
        assert handle.read().decode("utf-8").count("ableton-mcp 0123456789abcdef") == 1


@pytest.mark.parametrize("stamp", ['a"b', "x" * 200, 7, ""])
def test_a_stamp_that_is_not_plain_text_is_refused(library, stamp):
    inst, folder = library
    with pytest.raises(ValueError, match="stamp"):
        inst._cmd_rack_preset({"action": "write", "source": CORE, "name": "Built", "macros": MAP, "stamp": stamp})
