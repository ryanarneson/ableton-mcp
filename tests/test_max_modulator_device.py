"""A Max for Live device of our own, generated here, that moves any parameter
in the set: one on another track, inside a rack, or a mixer control. Its
target is given as numbers in its own parameters (Live's parameters cannot
hold text), which the server works out from a device path and a name."""
import json
import struct

import pytest

from MCP_Server import max_modulator as mm


def patcher():
    data = mm.build()
    assert data[:12] == b"ampf\x04\x00\x00\x00aaaa" and data[12:24] == b"meta\x04\x00\x00\x00\x00\x00\x00\x00" and data[24:28] == b"ptch"
    length = struct.unpack("<I", data[28:32])[0]
    assert length == len(data) - 32 and data.endswith(b"\n\x00")
    return json.loads(data[32:-1].decode("utf-8"))["patcher"]


def boxes():
    return dict((item["box"]["id"], item["box"]) for item in patcher()["boxes"])


def test_the_file_is_an_audio_effect_live_can_open_and_is_the_same_every_time():
    assert patcher()["project"]["amxdtype"] == struct.unpack(">I", b"aaaa")[0]
    assert mm.build() == mm.build()


def test_every_setting_is_a_parameter_live_can_set():
    named = dict((box["varname"], box["saved_attribute_attributes"]["valueof"]) for box in boxes().values() if box["maxclass"] == "live.numbox")
    assert sorted(named) == sorted(name for name, _ in mm.PARAMETERS.items())
    for name, held in named.items():
        assert held["parameter_longname"] == name and held["parameter_mmin"] < held["parameter_mmax"]
        assert held["parameter_mmin"] <= held["parameter_initial"][0] <= held["parameter_mmax"]
    assert named["Map"]["parameter_initial"] == [0]                       # a new device moves nothing


def test_every_cord_joins_an_outlet_and_an_inlet_that_exist():
    held = boxes()
    for line in patcher()["lines"]:
        (source, outlet), (target, inlet) = line["patchline"]["source"], line["patchline"]["destination"]
        assert outlet < held[source]["numoutlets"] and inlet < held[target]["numinlets"], line


def test_sound_passes_through_untouched():
    held, cords = boxes(), [line["patchline"] for line in patcher()["lines"]]
    into = [i for i, box in held.items() if box.get("text") == "plugin~"][0]
    out = [i for i, box in held.items() if box.get("text") == "plugout~"][0]
    assert {"source": [into, 0], "destination": [out, 0]} in cords and {"source": [into, 1], "destination": [out, 1]} in cords


def test_the_target_is_found_by_code_inside_the_device_and_no_file_beside_it():
    code = [box for box in boxes().values() if box["maxclass"] == "v8.codebox"]
    assert len(code) == 1 and "LiveAPI" in code[0]["code"] and code[0]["filename"] == "none"
    assert patcher()["dependency_cache"] == []


@pytest.mark.parametrize("target, wanted", [
    ({"track_type": "track", "track_index": 3, "device_path": [1], "parameter_index": 5},
     {"Target Scope": 0, "Target Track": 3, "Target Kind": 0, "Target Device": 1, "Target Chain": -1, "Target Chain Device": -1,
      "Target Inner Chain": -1, "Target Inner Device": -1, "Target Parameter": 5}),
    ({"track_type": "return", "track_index": 1, "device_path": [0, 2, 4], "parameter_index": 9},
     {"Target Scope": 1, "Target Track": 1, "Target Device": 0, "Target Chain": 2, "Target Chain Device": 4, "Target Inner Chain": -1}),
    ({"track_type": "track", "track_index": 0, "device_path": [0, 1, 2, 3, 4], "parameter_index": 1},
     {"Target Chain": 1, "Target Chain Device": 2, "Target Inner Chain": 3, "Target Inner Device": 4}),
    ({"track_type": "master", "mixer": "volume"}, {"Target Scope": 2, "Target Track": 0, "Target Kind": 1}),
    ({"track_type": "track", "track_index": 2, "mixer": "pan"}, {"Target Kind": 2}),
    ({"track_type": "track", "track_index": 2, "mixer": "send", "send_index": 1}, {"Target Kind": 3, "Target Parameter": 1}),
])
def test_a_target_becomes_the_devices_numbers(target, wanted):
    fields = mm.target_fields(target)
    assert set(fields) == set(name for name in mm.PARAMETERS if name.startswith("Target "))
    assert dict((key, fields[key]) for key in wanted) == wanted


@pytest.mark.parametrize("target, message", [
    ({"track_type": "track", "track_index": 0, "device_path": [0, 1], "parameter_index": 0}, "device_path"),
    ({"track_type": "track", "track_index": 0, "device_path": [0, 1, 2, 3, 4, 5, 6], "parameter_index": 0}, "two racks deep"),
    ({"track_type": "track", "track_index": 0, "mixer": "width"}, "volume, pan or send"),
    ({"track_type": "track", "track_index": 0, "mixer": "send"}, "send_index"),
    ({"track_type": "bus", "track_index": 0, "mixer": "pan"}, "track_type"),
    ({"track_type": "track", "track_index": 0, "device_path": [0]}, "parameter_index"),
])
def test_a_target_the_device_cannot_reach_is_refused(target, message):
    with pytest.raises(ValueError, match=message):
        mm.target_fields(target)


def test_settings_are_given_in_words_and_checked_against_the_devices_ranges():
    assert mm.setting_fields({"source": "envelope", "shape": "square", "rate": 0.25, "min": 20, "max": 60, "attack": 5, "release": 300, "gain": 6}) == {
        "Source": 1, "Shape": 4, "Rate": 0.25, "Min": 20, "Max": 60, "Attack": 5, "Release": 300, "Gain": 6}
    assert mm.setting_fields({"rate": 2}) == {"Rate": 2}
    assert mm.setting_fields({"min": 80, "max": 20}) == {"Min": 80, "Max": 20}                 # upside down is a way to invert
    for bad, message in (({"shape": "wobbly"}, "sine"), ({"rate": 50}, "0.01 to 20"), ({"depth": 3}, "depth"), ({"source": 1}, "lfo")):
        with pytest.raises(ValueError, match=message):
            mm.setting_fields(bad)


def test_install_puts_the_device_in_the_user_library_and_leaves_an_unchanged_one(tmp_path):
    first = mm.install(str(tmp_path))
    path = tmp_path / "Presets" / "Audio Effects" / "Max Audio Effect" / "MCP Modulator.amxd"
    assert first == {"path": str(path), "status": "installed"} and path.read_bytes() == mm.build()
    assert mm.install(str(tmp_path))["status"] == "unchanged"
    path.write_bytes(b"older")
    assert mm.install(str(tmp_path))["status"] == "updated" and path.read_bytes() == mm.build()
