"""Live's own LFO device, inside a rack the user saved once with it mapped to
something, is pointed at another parameter of the same rack by rewriting the
preset: the target carries a number, the LFO's references name that number,
and the range and the Remote/Mod switch are stored parameters of the LFO.
The layout is as Live 12.4.1 saves it."""
import pytest

from tests.test_rack_preset_macros import T, device, document, indent, parameter, rack, rs  # noqa: F401  (rs is a fixture)

REFS = ["obj-7.1::obj-16::obj-5", "obj-7.1::obj-16::obj-130", "obj-7.1::obj-10", "obj-7.1::obj-5"]


def lfo(index, refs=(10, 10, 10, 0), low=0, high=100, mode=1, patch="LFO"):
    def stored(number, name, value):
        return ['<MxDRemoteableIntParameter Id="%d">' % number, T + '<Index Value="%d" />' % number, T + '<Name Value="%s" />' % name,
                T + '<IsStored Value="true" />', T + '<Remoteable Value="%s" />' % value, "</MxDRemoteableIntParameter>"]
    held = []
    for number, (name, value) in enumerate([("TargetMax[11]", high), ("TargetMax[7]", high), ("TargetMin[11]", low), ("TargetMin[7]", low),
                                            ("mode[11]", mode), ("mode[1]", 1), ("TargetMin[1]", 0)]):
        held += stored(number, name, value)
    listed = []
    for number, (name, value) in enumerate(zip(REFS, refs)):
        listed += ['<MxDIdRef Id="%d">' % (number + 4), T + '<Name Value="%s" />' % name, T + '<LomId Value="%d" />' % value,
                   T + '<Property Value="%s" />' % ("id" if number == 0 else ""), "</MxDIdRef>"]
    body = (["<PatchSlot>", T + "<Value>", T + T + '<MxPatchRef Id="0">', T + T + T + "<FileRef>",
             T + T + T + T + '<RelativePath Value="Devices/Audio Effects/%s/Ableton Folder Info/%s.amxd" />' % (patch, patch),
             T + T + T + "</FileRef>", T + T + "</MxPatchRef>", T + "</Value>", "</PatchSlot>",
             "<ParameterList>", T + "<ParameterList>"] + indent(held, 2) + [T + "</ParameterList>", "</ParameterList>",
            "<IdRefList>", T + "<IdRefList>"] + indent(listed, 2) + [T + "</IdRefList>", "</IdRefList>"])
    return device(index, "MxDeviceAudioEffect", "", [parameter("On", "true"), body])


def utility(index, gain_number=10):
    lines = device(index, "StereoGain", "", [parameter("Balance", 0, -1, 1), parameter("Gain", 1, 0, 56.2341309)])
    at = [n for n, line in enumerate(lines) if "<Gain>" in line][0]
    lines[at + 1] = lines[at + 1].replace('Value="0"', 'Value="%d"' % gain_number)
    return lines


def saved(**how):
    return document(rack("AudioEffect", [("LFO", [lfo(0, **how), utility(1)])], name="Source"))


def block(text, tag):
    lines = text.split("\n")
    start = [n for n, line in enumerate(lines) if line.strip() == "<%s>" % tag][0]
    return "\n".join(lines[start:start + 3])


def stored(text, name):
    lines = text.split("\n")
    at = [n for n, line in enumerate(lines) if 'Name Value="%s"' % name in line][0]
    return [line.split('"')[1] for line in lines[at:at + 4] if "<Remoteable " in line or "<LomId " in line][0]


TO_BALANCE = {"path": [0, 0], "target": {"path": [0, 1], "parameter": "Balance"}}


def test_the_target_takes_the_number_and_the_old_target_gives_it_up(rs):
    text = rs.modulate_rack_preset(saved(), [TO_BALANCE])
    assert 'LomId Value="10"' in block(text, "Balance") and 'LomId Value="0"' in block(text, "Gain")


def test_in_mod_mode_the_modulation_reference_names_the_target_and_the_remote_one_is_empty(rs):
    text = rs.modulate_rack_preset(saved(), [dict(TO_BALANCE, mode="modulate")])
    assert [stored(text, name) for name in REFS] == ["10", "10", "10", "0"] and stored(text, "mode[11]") == "1"


def test_in_remote_mode_it_is_the_other_way_round(rs):
    text = rs.modulate_rack_preset(saved(), [dict(TO_BALANCE, mode="remote")])
    assert [stored(text, name) for name in REFS] == ["10", "10", "0", "10"] and stored(text, "mode[11]") == "0"


def test_the_range_is_written_to_both_places_live_keeps_it(rs):
    text = rs.modulate_rack_preset(saved(), [dict(TO_BALANCE, min=20, max=80)])
    assert [stored(text, name) for name in ("TargetMin[11]", "TargetMin[7]", "TargetMax[11]", "TargetMax[7]")] == ["20", "20", "80", "80"]
    assert stored(text, "TargetMin[1]") == "0"


def test_without_a_mode_or_range_the_saved_ones_stay(rs):
    text = rs.modulate_rack_preset(saved(low=5, high=60, mode=0, refs=(10, 10, 0, 10)), [TO_BALANCE])
    assert stored(text, "mode[11]") == "0" and stored(text, "TargetMin[7]") == "5" and stored(text, "TargetMax[11]") == "60"
    assert [stored(text, name) for name in REFS] == ["10", "10", "0", "10"]


def test_an_lfo_saved_unmapped_gets_a_fresh_number(rs):
    source = document(rack("AudioEffect", [("LFO", [lfo(0, refs=(0, 0, 0, 0)), utility(1, gain_number=0)])], name="Source"))
    text = rs.modulate_rack_preset(source, [TO_BALANCE])
    number = stored(text, REFS[0])
    assert int(number) > 0 and 'LomId Value="%s"' % number in block(text, "Balance")


def test_the_result_is_described_with_what_the_lfo_moves(rs):
    text = rs.modulate_rack_preset(saved(), [dict(TO_BALANCE, mode="remote", min=20, max=80)])
    assert rs.describe_rack_modulators(text) == [{"path": [0, 0], "device": "LFO", "mode": "remote", "min": 20.0, "max": 80.0,
                                                  "target": {"path": [0, 1], "parameter": "Balance"}}]
    assert rs.describe_rack_modulators(saved())[0]["target"] == {"path": [0, 1], "parameter": "Gain"}


@pytest.mark.parametrize("change, message", [
    ({"path": [0, 1]}, "not Live's LFO"),
    ({"path": [3, 0]}, "no device"),
    ({"target": {"path": [0, 1], "parameter": "Width"}}, "has no parameter"),
    ({"target": {"path": [0, 0], "parameter": "On"}}, "itself"),
    ({"mode": "sideways"}, "mode"),
    ({"min": 80, "max": 20}, "min"),
    ({"min": -1, "max": 20}, "0 to 100"),
    ({"slot": 2}, "Unknown"),
])
def test_what_cannot_be_mapped_is_refused(rs, change, message):
    with pytest.raises(ValueError, match=message):
        rs.modulate_rack_preset(saved(), [dict(TO_BALANCE, **change)])


def test_another_max_device_is_not_taken_for_the_lfo(rs):
    source = document(rack("AudioEffect", [("X", [lfo(0, patch="Shaper"), utility(1)])], name="Source"))
    with pytest.raises(ValueError, match="not Live's LFO"):
        rs.modulate_rack_preset(source, [TO_BALANCE])


def test_two_lfos_cannot_take_one_parameter(rs):
    source = document(rack("AudioEffect", [("LFO", [lfo(0), lfo(1, refs=(0, 0, 0, 0)), utility(2)])], name="Source"))
    with pytest.raises(ValueError, match="twice"):
        rs.modulate_rack_preset(source, [{"path": [0, 0], "target": {"path": [0, 2], "parameter": "Balance"}},
                                         {"path": [0, 1], "target": {"path": [0, 2], "parameter": "Balance"}}])


# ── through the command, the tool and a session spec ─────────────────────────

import asyncio  # noqa: E402
import copy  # noqa: E402
import gzip  # noqa: E402
import types  # noqa: E402

from MCP_Server import session_builder as sb  # noqa: E402
from tests.fake_built_set import FakeSet  # noqa: E402
from tests.fake_live_set import policy  # noqa: F401,E402  (fixture)
from tests.test_rack_preset_macros import library  # noqa: F401,E402  (fixture)

FOLDER = "Presets/Audio Effects/Audio Effect Rack/"
MOVE = {"path": [0, 0], "target": {"path": [0, 1], "parameter": "Balance"}, "mode": "remote", "min": 20, "max": 80}


def test_the_command_writes_a_preset_with_only_a_modulator_changed_and_reads_it_back(library):
    inst, folder = library
    with gzip.open(str(folder / "LFO source.adg"), "wb") as handle:
        handle.write(saved().encode("utf-8"))
    assert inst._cmd_rack_preset({"action": "read", "source": FOLDER + "LFO source.adg"})["modulators"][0]["target"]["parameter"] == "Gain"
    result = inst._cmd_rack_preset({"action": "write", "source": FOLDER + "LFO source.adg", "name": "Wobble", "modulators": [MOVE]})
    assert result["modulators"] == [{"path": [0, 0], "device": "LFO", "mode": "remote", "min": 20.0, "max": 80.0,
                                     "target": {"path": [0, 1], "parameter": "Balance"}}]
    assert inst._cmd_rack_preset({"action": "read", "source": FOLDER + "Wobble.adg"})["modulators"] == result["modulators"]


def test_the_tool_passes_modulators_through(monkeypatch):
    from MCP_Server import server
    sent = []
    monkeypatch.setattr(server, "get_ableton_connection",
                        lambda: types.SimpleNamespace(send_command=lambda command, params: sent.append((command, params)) or {}))
    monkeypatch.setattr("MCP_Server.script_handshake.require_capability", lambda name: None)
    asyncio.run(server.mcp.call_tool("rack_preset", dict(action="write", source="Presets/x.adg", name="Wobble", modulators=[MOVE])))
    assert sent[-1] == ("rack_preset", {"action": "write", "source": "Presets/x.adg", "name": "Wobble", "modulators": [MOVE]})


SOURCE = FOLDER + "LFO source.adg"


def spec(modulators):
    return {"name": "Wobble", "tracks": [{"name": "Pad", "kind": "audio", "devices": [
        {"rack": SOURCE, "name": "Wobble", "modulators": copy.deepcopy(modulators)}]}]}


def test_a_spec_rack_can_be_built_just_to_point_its_lfo():
    live = FakeSet()
    live.rack_files[SOURCE] = {"kind": "AudioEffect", "macros": [], "variations": []}
    assert sb.build(sb.parse_spec(spec([MOVE])), live, sleep=lambda seconds: None)["complete"]
    written = [params for _, params in live.commands("rack_preset") if params["action"] == "write"]
    assert written[0]["modulators"] == [MOVE]
    live.sent.clear()
    report = sb.audit(sb.parse_spec(spec([dict(MOVE, max=60)])), live)          # a changed range is a changed definition
    assert [d["field"] for d in report["differences"]] == ["definition"]


@pytest.mark.parametrize("bad, message", [
    ([], "at least one"),
    ([dict(MOVE, mode="sideways")], "modulate or remote"),
    ([dict(MOVE, path="first")], "place in the rack"),
    ([dict(MOVE, target={"path": [0, 1]})], "path, parameter"),
    ([dict(MOVE, min=50, max=50)], "below max"),
    ([dict(MOVE, max=120)], "0 to 100"),
    ([dict(MOVE, depth=3)], "depth"),
    ([MOVE, MOVE], "twice"),
])
def test_a_spec_modulator_is_checked_before_anything_is_built(bad, message):
    with pytest.raises(sb.SpecError, match=message):
        sb.parse_spec(spec(bad))
