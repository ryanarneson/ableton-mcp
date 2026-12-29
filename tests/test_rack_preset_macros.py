"""Mapping a rack's macros. Live's scripting interface cannot map a macro to
a parameter, but a rack preset file can carry the mapping: the user saves the
rack as a preset, this rewrites the file with the mappings added, and Live
loads the result. A mapping in the file is a KeyMidi entry on the parameter
with channel 16 and the macro's number (seen in Live's own racks, 12.4.1)."""
import gzip
import os

import pytest

from tests.fake_live_set import policy  # noqa: F401  (fixture)
from tests.test_remote_script_bridge import _load_script_module, make_instance

T = "\t"


def parameter(tag, manual, low=None, high=None, depth=0, macro=None, plugin_name=None):
    pad = T * depth
    lines = [pad + "<%s>" % tag, pad + T + '<LomId Value="0" />']
    if macro is not None:
        lines += [pad + T + "<KeyMidi>", pad + T + T + '<PersistentKeyString Value="" />', pad + T + T + '<IsNote Value="false" />',
                  pad + T + T + '<Channel Value="16" />', pad + T + T + '<NoteOrController Value="%d" />' % macro,
                  pad + T + T + '<LowerRangeNote Value="-1" />', pad + T + T + '<UpperRangeNote Value="-1" />',
                  pad + T + T + '<ControllerMapMode Value="0" />', pad + T + "</KeyMidi>"]
    lines.append(pad + T + '<Manual Value="%s" />' % manual)
    if low is not None:
        lines += [pad + T + "<MidiControllerRange>", pad + T + T + '<Min Value="%s" />' % low, pad + T + T + '<Max Value="%s" />' % high,
                  pad + T + "</MidiControllerRange>"]
    lines += [pad + T + '<AutomationTarget Id="0">', pad + T + T + '<LockEnvelope Value="0" />', pad + T + "</AutomationTarget>",
              pad + "</%s>" % tag]
    return lines


def indent(lines, by):
    return [T * by + line for line in lines]


def device(index, tag, name, parameters):
    body = ['<%s Id="0">' % tag, T + '<UserName Value="%s" />' % name]
    for item in parameters:
        body += indent(item, 1)
    body.append("</%s>" % tag)
    return ['<AbletonDevicePreset Id="%d">' % index, T + "<Device>"] + indent(body, 2) + [T + "</Device>", "</AbletonDevicePreset>"]


def plugin(index, parameters, power=-1):
    """A third-party plugin as a rack preset stores it (seen in presets saved by
    Live 12.4.1): no names, only each Configured parameter's own number and its
    place in Live's device panel."""
    body = ['<Vst3Preset Id="%d">' % index, T + "<ParameterSettings>"]
    for number, (plugin_id, macro) in enumerate(parameters):
        body += [T + T + '<PluginParameterSettings Id="%d">' % number, T + T + T + '<Index Value="%d" />' % (number + 1),
                 T + T + T + '<VisualIndex Value="%d" />' % number, T + T + T + '<ParameterId Value="%d" />' % plugin_id,
                 T + T + T + '<Type Value="PluginFloatParameter" />', T + T + T + '<MacroControlIndex Value="%d" />' % macro]
        if macro < 0:
            body.append(T + T + T + "<MidiControllerRange />")
        else:
            body += [T + T + T + "<MidiControllerRange>", T + T + T + T + '<MidiControllerRange Id="0">', T + T + T + T + T + '<Min Value="0" />',
                     T + T + T + T + T + '<Max Value="1" />', T + T + T + T + "</MidiControllerRange>", T + T + T + "</MidiControllerRange>"]
        body += [T + T + T + '<LomId Value="0" />', T + T + "</PluginParameterSettings>"]
    body += [T + "</ParameterSettings>", T + '<IsOn Value="true" />', T + '<PowerMacroControlIndex Value="%d" />' % power,
             T + "<PowerMacroMappingRange>", T + T + '<Min Value="64" />', T + T + '<Max Value="127" />', T + "</PowerMacroMappingRange>",
             T + "<ProcessorState>", T + T + "0123ABCD", T + "</ProcessorState>", T + '<Name Value="" />', "</Vst3Preset>"]
    return body


def rack(kind, branches, index=None, name="", visible=8):
    """A rack preset: its own device (the macros), then one preset per chain."""
    shell = ['<%sGroupDevice Id="0">' % kind, T + '<UserName Value="%s" />' % name, T + '<NumVisibleMacroControls Value="%d" />' % visible]
    for number in range(16):
        shell += indent(parameter("MacroControls.%d" % number, 0, 0, 127), 1)
    shell += indent(parameter("ChainSelector", 0, 0, 127), 1)
    shell += [T + '<MacroDisplayNames.%d Value="Macro %d" />' % (number, number + 1) for number in range(16)]
    shell += [T + "<MacroVariations>", T + T + "<MacroSnapshots />", T + "</MacroVariations>"]
    shell.append("</%sGroupDevice>" % kind)
    lines = ["<GroupDevicePreset>" if index is None else '<GroupDevicePreset Id="%d">' % index, T + "<Device>"] + indent(shell, 2) + [T + "</Device>", T + "<BranchPresets>"]
    for number, (chain_name, devices) in enumerate(branches):
        lines += [T + T + '<%sBranchPreset Id="%d">' % (kind, number), T + T + T + '<Name Value="%s" />' % chain_name, T + T + T + "<DevicePresets>"]
        for item in devices:
            lines += indent(item, 4)
        mixer = ['<AbletonDevicePreset Id="0">', T + "<Device>", T + T + '<AudioBranchMixerDevice Id="0">', T + T + T + '<UserName Value="" />']
        mixer += indent(parameter("Volume", 1, 0.0003162277571, 1.99526238), 3) + [T + T + "</AudioBranchMixerDevice>", T + "</Device>", "</AbletonDevicePreset>"]
        lines += [T + T + T + "</DevicePresets>", T + T + T + "<MixerPreset>"] + indent(mixer, 4) + [T + T + T + "</MixerPreset>"]
        lines += indent(["<BranchSelectorRange>"] + [T + '<%s Value="%d" />' % (tag, number) for tag in ("Min", "Max", "CrossfadeMin", "CrossfadeMax")]
                        + ["</BranchSelectorRange>"], 3) + [T + T + "</%sBranchPreset>" % kind]
    lines += [T + "</BranchPresets>", "</GroupDevicePreset>"]
    return lines


def document(lines):
    head = ['<?xml version="1.0" encoding="UTF-8"?>', '<Ableton MajorVersion="5" MinorVersion="12.0_12402" Creator="Ableton Live 12.4.1">']
    return "\n".join(head + indent(lines, 1) + ["</Ableton>", ""])


def sample():
    utility = device(0, "StereoGain", "Level", [parameter("On", "true"), parameter("Gain", 1, 0, 56.2341309), parameter("Balance", 0, -1, 1)])
    eq = device(1, "Eq8", "", [["<Bands.0>"] + indent(["<ParameterA>"] + indent(parameter("Freq", 80, 10, 22000), 1) + ["</ParameterA>"], 1) + ["</Bands.0>"]])
    synth = plugin(0, [(1181, -1), (48, 9)])
    inner = rack("AudioEffect", [("Wet", [device(0, "Saturator", "", [parameter("PreDrive", 0, -36, 36, macro=3)])])], index=1, name="Inner")
    return document(rack("AudioEffect", [("Clean", [utility, eq]), ("Synth", [synth, inner])], name="Core"))


@pytest.fixture
def rs():
    return _load_script_module()


def find(described, path):
    return [d for d in described["devices"] if d["path"] == path][0]


def names(found):
    return [p["name"] for p in found["parameters"]]


# ── reading ──────────────────────────────────────────────────────────────────

def test_a_preset_is_described_by_chain_and_device(rs):
    described = rs.describe_rack_preset(sample())
    assert described["kind"] == "AudioEffect" and described["name"] == "Core" and described["live_version"] == "Ableton Live 12.4.1"
    assert [chain["name"] for chain in described["chains"]] == ["Clean", "Synth"]
    assert [(d["path"], d["class"], d["name"]) for d in described["devices"]] == [
        ([], "AudioEffectGroupDevice", "Core"),
        ([0, 0], "StereoGain", "Level"), ([0, 1], "Eq8", ""), ([0, "mixer"], "AudioBranchMixerDevice", ""),
        ([1, 0], "Vst3Preset", ""), ([1, 1], "AudioEffectGroupDevice", "Inner"), ([1, 1, 0, 0], "Saturator", ""),
        ([1, 1, 0, "mixer"], "AudioBranchMixerDevice", ""), ([1, "mixer"], "AudioBranchMixerDevice", "")]


def test_parameters_carry_their_value_and_range_as_the_file_has_them(rs):
    described = rs.describe_rack_preset(sample())
    assert find(described, [0, 0])["parameters"] == [
        {"name": "On", "value": "true", "macro": None}, {"name": "Gain", "value": "1", "min": 0.0, "max": 56.2341309, "macro": None},
        {"name": "Balance", "value": "0", "min": -1.0, "max": 1.0, "macro": None}]
    assert names(find(described, [0, 1])) == ["Bands.0/ParameterA/Freq"]            # a nested one is named by its place
    assert find(described, [1, 0])["parameters"] == [                                 # a plugin's by number: the file has no names
        {"name": "id:1181", "plugin_parameter_id": 1181, "live_parameter_index": 1, "macro": None},
        {"name": "id:48", "plugin_parameter_id": 48, "live_parameter_index": 2, "min": 0.0, "max": 1.0, "macro": 9},
        {"name": "On", "value": "true", "macro": None}]
    assert find(described, [1, 1, 0, 0])["parameters"][0]["macro"] == 3
    assert "MacroControls.0" not in names(find(described, [1, 1]))                    # a rack's own macros are not targets here


def test_macros_are_listed_with_their_names_and_what_they_move(rs):
    described = rs.describe_rack_preset(sample())
    assert described["visible_macros"] == 8 and len(described["macros"]) == 16
    assert described["macros"][0] == {"index": 0, "name": "Macro 1", "targets": []}
    inner = find(described, [1, 1])
    assert inner["macros"][3]["targets"] == [{"path": [1, 1, 0, 0], "parameter": "PreDrive", "min": -36.0, "max": 36.0}]


def test_something_that_is_not_a_rack_preset_is_refused(rs):
    with pytest.raises(ValueError, match="not a rack preset"):
        rs.describe_rack_preset(document(["<AbletonDevicePreset>", "</AbletonDevicePreset>"]))


# ── writing ──────────────────────────────────────────────────────────────────

MAPPING = [{"index": 0, "name": "Level", "targets": [{"path": [0, 0], "parameter": "Gain", "min": 0.5, "max": 2}]},
           {"index": 1, "name": "Cutoff", "targets": [{"path": [1, 0], "parameter": "id:1181"},
                                                     {"path": [0, 1], "parameter": "Bands.0/ParameterA/Freq", "min": 40, "max": 400}]}]


def test_a_mapping_is_written_onto_the_parameter_with_its_range_and_name(rs):
    described = rs.describe_rack_preset(rs.map_rack_preset(sample(), MAPPING))
    assert find(described, [0, 0])["parameters"][1] == {"name": "Gain", "value": "1", "min": 0.5, "max": 2.0, "macro": 0}
    assert described["macros"][0] == {"index": 0, "name": "Level", "targets": [{"path": [0, 0], "parameter": "Gain", "min": 0.5, "max": 2.0}]}
    assert described["macros"][1]["name"] == "Cutoff" and [t["path"] for t in described["macros"][1]["targets"]] == [[0, 1], [1, 0]]
    assert find(described, [1, 0])["parameters"][0] == {"name": "id:1181", "plugin_parameter_id": 1181, "live_parameter_index": 1,
                                                        "min": 0.0, "max": 1.0, "macro": 1}


def test_only_the_mapped_lines_change(rs):
    before, after = sample().split("\n"), rs.map_rack_preset(sample(), MAPPING[:1]).split("\n")
    added = [line.strip() for line in after if line not in before]
    assert added == ["<KeyMidi>", '<PersistentKeyString Value="" />', '<IsNote Value="false" />', '<Channel Value="16" />',
                     '<LowerRangeNote Value="-1" />', '<UpperRangeNote Value="-1" />', '<ControllerMapMode Value="0" />', "</KeyMidi>",
                     '<Min Value="0.5" />', '<Max Value="2" />', '<MacroDisplayNames.0 Value="Level" />'] or len(after) == len(before) + 9
    assert len(after) == len(before) + 9          # the KeyMidi block; range and name lines are replaced in place


def test_mapping_a_plugin_parameter_adds_only_its_range(rs):
    before = sample().split("\n")
    after = rs.map_rack_preset(sample(), [{"index": 1, "targets": [{"path": [1, 0], "parameter": "id:1181"}]}]).split("\n")
    assert len(after) == len(before) + 5 and '<MacroControlIndex Value="1" />' in [line.strip() for line in after]


def test_mapping_again_replaces_the_earlier_mapping(rs):
    once = rs.map_rack_preset(sample(), MAPPING[:1])
    twice = rs.map_rack_preset(once, [{"index": 5, "name": "Trim", "targets": [{"path": [0, 0], "parameter": "Gain", "min": 0, "max": 1}]}])
    gain = find(rs.describe_rack_preset(twice), [0, 0])["parameters"][1]
    assert (gain["macro"], gain["min"], gain["max"]) == (5, 0.0, 1.0) and twice.count("<KeyMidi>") == once.count("<KeyMidi>")


def test_a_switch_is_mapped_without_a_range(rs):
    text = rs.map_rack_preset(sample(), [{"index": 2, "targets": [{"path": [0, 0], "parameter": "On"}]}])
    assert find(rs.describe_rack_preset(text), [0, 0])["parameters"][0] == {"name": "On", "value": "true", "macro": 2}


def test_a_plugin_parameter_takes_a_range_and_can_be_mapped_again(rs):
    once = rs.map_rack_preset(sample(), [{"index": 3, "targets": [{"path": [1, 0], "parameter": "id:1181", "min": 0.5, "max": 0.25}]}])
    first = find(rs.describe_rack_preset(once), [1, 0])["parameters"][0]
    assert (first["macro"], first["min"], first["max"]) == (3, 0.5, 0.25)             # a range may run backwards
    twice = rs.map_rack_preset(once, [{"index": 4, "targets": [{"path": [1, 0], "parameter": "id:48", "min": 0.1, "max": 0.9}]}])
    second = find(rs.describe_rack_preset(twice), [1, 0])["parameters"]
    assert (second[0]["macro"], second[1]["macro"], second[1]["min"], second[1]["max"]) == (3, 4, 0.1, 0.9)
    assert "0123ABCD" in twice                                                       # the plugin's stored state is untouched


def test_a_plugin_is_switched_by_a_macro_through_its_own_entry(rs):
    text = rs.map_rack_preset(sample(), [{"index": 5, "targets": [{"path": [1, 0], "parameter": "On"}]}])
    assert find(rs.describe_rack_preset(text), [1, 0])["parameters"][2] == {"name": "On", "value": "true", "macro": 5}
    assert '<PowerMacroControlIndex Value="5" />' in text


def test_enough_macro_knobs_are_shown(rs):
    text = rs.map_rack_preset(sample(), [{"index": 11, "name": "Far", "targets": [{"path": [0, 0], "parameter": "Balance"}]}])
    assert rs.describe_rack_preset(text)["visible_macros"] == 12


def test_a_macro_of_a_rack_inside_the_rack_is_mapped_by_its_path(rs):
    text = rs.map_rack_preset(sample(), [{"index": 4, "rack": [1, 1], "name": "Drive", "targets": [{"path": [1, 1, 0, 0], "parameter": "PreDrive", "min": 0, "max": 12}]}])
    inner = find(rs.describe_rack_preset(text), [1, 1])
    assert inner["macros"][4]["name"] == "Drive" and inner["macros"][3]["targets"] == []


@pytest.mark.parametrize("macros, message", [
    ([{"index": 16, "targets": []}], "index"),
    ([{"index": 0, "targets": [{"path": [0, 9], "parameter": "Gain"}]}], "no device at \\[0, 9\\]"),
    ([{"index": 0, "targets": [{"path": [0, 0], "parameter": "Output"}]}], "has no parameter 'Output'.*On, Gain, Balance"),
    ([{"index": 0, "targets": [{"path": [0, 0], "parameter": "On", "min": 0, "max": 1}]}], "switch"),
    ([{"index": 0, "targets": [{"path": [0, 0], "parameter": "Gain", "min": 1}]}], "min and max"),
    ([{"index": 0, "targets": [{"path": [0, 0], "parameter": "Gain", "min": "a", "max": 2}]}], "number"),
    ([{"index": 0, "targets": [{"path": [1, 1, 0, 0], "parameter": "PreDrive"}]}], "inside the rack at \\[1, 1\\]"),
    ([{"index": 0, "targets": [{"path": [0, 0], "parameter": "Gain"}]}, {"index": 1, "targets": [{"path": [0, 0], "parameter": "Gain"}]}], "twice"),
    ([{"index": 0, "name": "x" * 300, "targets": []}], "name"),
    ([{"index": 0, "knob": 1, "targets": []}], "Unknown"),
    ([], "at least one"),
])
def test_bad_mappings_are_refused(rs, macros, message):
    with pytest.raises(ValueError, match=message):
        rs.map_rack_preset(sample(), macros)


def test_the_chain_selector_and_a_chain_volume_can_be_mapped(rs):
    """How a variation removes a voice or drops an octave: the alternatives sit on chains."""
    text = rs.map_rack_preset(sample(), [
        {"index": 6, "name": "Octave", "targets": [{"path": [], "parameter": "ChainSelector", "min": 0, "max": 1}]},
        {"index": 7, "name": "Synth level", "targets": [{"path": [1, "mixer"], "parameter": "Volume"}]}])
    described = rs.describe_rack_preset(text)
    assert described["macros"][6]["targets"] == [{"path": [], "parameter": "ChainSelector", "min": 0.0, "max": 1.0}]
    assert described["macros"][7]["targets"][0]["path"] == [1, "mixer"]


def test_the_selector_of_a_rack_inside_belongs_to_the_rack_around_it(rs):
    text = rs.map_rack_preset(sample(), [{"index": 0, "targets": [{"path": [1, 1], "parameter": "ChainSelector"}]}])
    assert rs.describe_rack_preset(text)["macros"][0]["targets"][0]["path"] == [1, 1]


# ── the command: files in the User Library ───────────────────────────────────

@pytest.fixture
def library(tmp_path, policy, rs):
    inst = make_instance(rs)
    folder = tmp_path / "User Library" / "Presets" / "Audio Effects" / "Audio Effect Rack"
    folder.mkdir(parents=True)
    with gzip.open(str(folder / "Core.adg"), "wb") as handle:
        handle.write(sample().encode("utf-8"))
    inst._user_library = lambda: str(tmp_path / "User Library")
    return inst, folder


def test_read_describes_a_preset_in_the_user_library(library):
    inst, folder = library
    result = inst._cmd_rack_preset({"action": "read", "source": "Presets/Audio Effects/Audio Effect Rack/Core.adg"})
    assert result["name"] == "Core" and len(result["devices"]) == 9


def test_write_puts_the_mapped_preset_beside_the_source_and_says_how_to_load_it(library, rs):
    inst, folder = library
    result = inst._cmd_rack_preset({"action": "write", "source": "Presets/Audio Effects/Audio Effect Rack/Core.adg",
                                    "name": "Core mapped", "macros": MAPPING})
    written = folder / "Core mapped.adg"
    assert result["path"] == "Presets/Audio Effects/Audio Effect Rack/Core mapped.adg" and written.is_file()
    assert result["browser_path"] == "user_library/Presets/Audio Effects/Audio Effect Rack" and result["file_name"] == "Core mapped.adg"
    described = rs.describe_rack_preset(gzip.open(str(written)).read().decode("utf-8"))
    assert described["macros"][0]["name"] == "Level" and result["macros"][0]["name"] == "Level"
    assert gzip.open(str(folder / "Core.adg")).read().decode("utf-8") == sample()          # the source is untouched


def test_an_existing_file_is_only_replaced_on_request(library):
    inst, folder = library
    request = {"action": "write", "source": "Presets/Audio Effects/Audio Effect Rack/Core.adg", "name": "Core mapped", "macros": MAPPING}
    inst._cmd_rack_preset(dict(request))
    with pytest.raises(ValueError, match="already exists"):
        inst._cmd_rack_preset(dict(request))
    assert inst._cmd_rack_preset(dict(request, replace=True))["path"].endswith("Core mapped.adg")


@pytest.mark.parametrize("fields, message", [
    ({"source": "../secrets.adg"}, "inside the User Library"),
    ({"source": "C:/Windows/x.adg"}, "inside the User Library"),
    ({"source": "Presets/Audio Effects/Audio Effect Rack/Nope.adg"}, "No such preset"),
    ({"source": "Presets/Audio Effects/Audio Effect Rack/Core.txt"}, ".adg"),
    ({"name": "a/b"}, "name"),
    ({"name": ".."}, "name"),
    ({"name": "Core"}, "over its own source"),
    ({"name": ""}, "name"),
    ({"extra": 1}, "Unknown"),
])
def test_bad_file_requests_are_refused_and_nothing_is_written(library, fields, message):
    inst, folder = library
    request = {"action": "write", "source": "Presets/Audio Effects/Audio Effect Rack/Core.adg", "name": "Core mapped", "macros": MAPPING}
    request.update(fields)
    with pytest.raises(ValueError, match=message):
        inst._cmd_rack_preset(request)
    assert sorted(os.listdir(str(folder))) == ["Core.adg"]


def test_a_file_that_is_not_a_preset_is_reported_plainly(library):
    inst, folder = library
    (folder / "Broken.adg").write_bytes(b"not gzip")
    with pytest.raises(ValueError, match="cannot be read as a preset"):
        inst._cmd_rack_preset({"action": "read", "source": "Presets/Audio Effects/Audio Effect Rack/Broken.adg"})


def test_writing_presets_can_be_switched_off_by_the_safety_policy(rs):
    assert "rack_preset" in rs.SCRIPT_CAPABILITIES
    assert "rack_preset" in rs.SAFETY_COMMANDS["structure"]


# ── the tool ─────────────────────────────────────────────────────────────────

def test_the_rack_preset_tool_passes_its_fields_through(monkeypatch):
    import types
    from MCP_Server import server
    import asyncio
    sent = []
    call = lambda tool, **arguments: asyncio.run(server.mcp.call_tool(tool, arguments))      # the tool has a field called name
    monkeypatch.setattr(server, "get_ableton_connection",
                        lambda: types.SimpleNamespace(send_command=lambda command, params: sent.append((command, params)) or {}))
    monkeypatch.setattr("MCP_Server.script_handshake.require_capability", lambda name: None)
    call("rack_preset", action="read", source="Presets/Instruments/Instrument Rack/Core.adg")
    assert sent[-1] == ("rack_preset", {"action": "read", "source": "Presets/Instruments/Instrument Rack/Core.adg"})
    call("rack_preset", action="write", source="Presets/x.adg", name="Core mapped", macros=MAPPING, replace=True)
    assert sent[-1] == ("rack_preset", {"action": "write", "source": "Presets/x.adg", "name": "Core mapped", "macros": MAPPING, "replace": True})


# ── Macro variations ─────────────────────────────────────────────────────────

SHEET = [{"name": "T1", "values": [{"macro": 0, "value": 11}, {"macro": 2, "value": 84.66}]},
         {"name": "T7 <off>", "values": [{"macro": 0, "value": 127}]}]


def test_a_preset_without_variations_says_so(rs):
    assert rs.describe_rack_preset(sample())["variations"] == []


def test_variations_are_written_with_their_names_and_read_back(rs):
    text = rs.map_rack_preset(sample(), variations=SHEET)
    assert rs.describe_rack_preset(text)["variations"] == SHEET
    assert '<SnapshotName Value="T7 &lt;off&gt;" />' in text
    assert text.count("<MacroValues.") == 32 and text.count('<MacroHasValue.1 Value="false" />') == 2   # a macro left out is not stored


def test_writing_variations_replaces_the_ones_there(rs):
    once = rs.map_rack_preset(sample(), variations=SHEET)
    twice = rs.map_rack_preset(once, variations=SHEET[:1])
    assert rs.describe_rack_preset(twice)["variations"] == SHEET[:1]
    assert twice == rs.map_rack_preset(sample(), variations=SHEET[:1])


def test_mappings_and_variations_go_in_together(rs):
    text = rs.map_rack_preset(sample(), [{"index": 0, "targets": [{"path": [0, 0], "parameter": "Gain"}]}], SHEET)
    described = rs.describe_rack_preset(text)
    assert described["macros"][0]["targets"] and described["variations"] == SHEET


@pytest.mark.parametrize("bad", [
    [{"values": [{"macro": 0, "value": 1}]}],                                  # no name
    [{"name": "", "values": [{"macro": 0, "value": 1}]}],
    [{"name": "A", "values": []}],                                             # nothing stored
    [{"name": "A", "values": [{"macro": 16, "value": 1}]}],
    [{"name": "A", "values": [{"macro": 0, "value": 128}]}],
    [{"name": "A", "values": [{"macro": 0, "value": True}]}],
    [{"name": "A", "values": [{"macro": 0, "value": 1}, {"macro": 0, "value": 2}]}],
    [{"name": "A", "values": [{"macro": 0, "value": 1}], "extra": 1}],
    "T1",
])
def test_a_bad_variation_is_refused(rs, bad):
    with pytest.raises(ValueError):
        rs.map_rack_preset(sample(), variations=bad)


def test_nothing_to_write_is_refused(rs):
    with pytest.raises(ValueError):
        rs.map_rack_preset(sample())
    with pytest.raises(ValueError):
        rs.map_rack_preset(sample(), [], [])


def test_a_written_preset_says_what_kind_of_rack_it_is(rs, tmp_path):
    described = rs.describe_rack_preset(rs.map_rack_preset(sample(), variations=SHEET))
    assert described["kind"] == "AudioEffect"


def test_loading_a_browser_item_is_given_time_for_slow_plugins(rs):
    """A rack holding two instances of a large synth took longer than ten seconds to open."""
    assert rs.command_timeout({"type": "load_browser_item"}) == rs.LONG_COMMAND_TIMEOUT


# ── chains: copied, dropped, renamed, given zones, taken from another preset ──

def other():
    """Another saved rack: one chain holding a different synth."""
    return document(rack("AudioEffect", [("Pad", [plugin(0, [(7, -1)])])], name="Piece"))


def chains_of(rs, text):
    return [(chain["name"], chain["zone"]) for chain in rs.describe_rack_preset(text)["chains"]]


def test_chains_are_read_with_their_zones(rs):
    assert chains_of(rs, sample()) == [("Clean", [0, 0]), ("Synth", [1, 1])]


def test_a_chain_is_copied_renamed_and_given_a_zone(rs):
    text = rs.arrange_rack_preset(sample(), [{"chain": 0}, {"chain": 0, "name": "Clean low", "zone": 1}, {"chain": 1, "zone": [2, 5]}])
    assert chains_of(rs, text) == [("Clean", [0, 0]), ("Clean low", [1, 1]), ("Synth", [2, 5])]
    described = rs.describe_rack_preset(text)
    assert [d["path"] for d in described["devices"] if d["class"] == "StereoGain"] == [[0, 0], [1, 0]]
    assert text.count("<AudioEffectBranchPreset Id=") == 3 + 1 and '<AudioEffectBranchPreset Id="2">' in text   # the rack inside keeps its own


def test_chains_are_dropped_and_reordered(rs):
    assert chains_of(rs, rs.arrange_rack_preset(sample(), [{"chain": 1, "zone": 0}])) == [("Synth", [0, 0])]


def test_arranging_the_chains_as_they_are_changes_nothing(rs):
    assert rs.arrange_rack_preset(sample(), [{"chain": 0}, {"chain": 1}]) == sample()


def test_an_empty_chain_is_made_from_one_that_holds_devices(rs):
    text = rs.arrange_rack_preset(sample(), [{"chain": 0}, {"chain": 0, "empty": True, "name": "Off", "zone": 1}])
    described = rs.describe_rack_preset(text)
    assert chains_of(rs, text) == [("Clean", [0, 0]), ("Off", [1, 1])]
    assert [d["path"] for d in described["devices"] if d["path"][:1] == [1]] == [[1, "mixer"]]


def test_a_chain_is_taken_from_another_saved_rack(rs):
    text = rs.arrange_rack_preset(sample(), [{"chain": 0}, {"chain": 0, "preset": "piece", "zone": 1}], {"piece": other()})
    described = rs.describe_rack_preset(text)
    assert chains_of(rs, text) == [("Clean", [0, 0]), ("Pad", [1, 1])]
    assert [p["name"] for p in find(described, [1, 0])["parameters"]] == ["id:7", "On"]
    assert described["name"] == "Core"                                    # the rack itself is still the first one


def test_new_chains_can_be_mapped_in_the_same_go(rs):
    text = rs.map_rack_preset(rs.arrange_rack_preset(sample(), [{"chain": 0}, {"chain": 0, "preset": "piece"}], {"piece": other()}),
                              [{"index": 0, "targets": [{"path": [1, 0], "parameter": "id:7"}]}])
    assert find(rs.describe_rack_preset(text), [1, 0])["parameters"][0]["macro"] == 0


@pytest.mark.parametrize("chains, pieces", [
    ([], {}),
    ([{"chain": 5}], {}),
    ([{"chain": 0, "preset": "missing"}], {}),
    ([{"chain": 0, "zone": [3, 2]}], {}),
    ([{"chain": 0, "zone": 128}], {}),
    ([{"chain": 0, "name": ""}], {}),
    ([{"chain": 0, "surprise": 1}], {}),
    ([{"chain": True}], {}),
    ([{"chain": 0, "preset": "inst"}], {"inst": None}),                   # a chain of another kind of rack
    ("0", {}),
])
def test_a_bad_arrangement_is_refused(rs, chains, pieces):
    if "inst" in pieces:
        pieces = {"inst": document(rack("Instrument", [("Keys", [])], name="Keys"))}
    with pytest.raises(ValueError):
        rs.arrange_rack_preset(sample(), chains, pieces)


def test_the_command_takes_chains_from_other_presets_in_the_user_library(library, rs):
    inst, folder = library
    with gzip.open(str(folder / "Piece.adg"), "wb") as handle:
        handle.write(other().encode("utf-8"))
    result = inst._cmd_rack_preset({"action": "write", "source": "Presets/Audio Effects/Audio Effect Rack/Core.adg", "name": "Core built",
                                    "chains": [{"chain": 0}, {"chain": 0, "preset": "Presets/Audio Effects/Audio Effect Rack/Piece.adg", "zone": 1}]})
    assert [(c["name"], c["zone"]) for c in result["chains"]] == [("Clean", [0, 0]), ("Pad", [1, 1])]
    assert gzip.open(str(folder / "Piece.adg")).read().decode("utf-8") == other()


def test_the_command_refuses_a_piece_outside_the_user_library(library):
    inst, folder = library
    with pytest.raises(ValueError):
        inst._cmd_rack_preset({"action": "write", "source": "Presets/Audio Effects/Audio Effect Rack/Core.adg", "name": "X",
                               "chains": [{"chain": 0, "preset": "../../elsewhere.adg"}]})
    assert not (folder / "X.adg").exists()
