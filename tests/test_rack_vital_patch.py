"""A Vital patch is written into a saved rack. Live keeps a plugin's own state
in the rack file, and Vital's state is its preset (JSON) inside the wrapper
its plugin format puts round it, so the patch can be loaded with the rack and
nobody has to open Vital. Layout seen in a set saved by Live 12.4.1."""
import binascii
import gzip
import json
import os
import struct

import pytest

from MCP_Server import vital_patch
from tests.fake_live_set import policy  # noqa: F401  (fixture)
from tests.test_rack_preset_macros import T, document, indent, plugin, rack
from tests.test_remote_script_bridge import _load_script_module, make_instance
from tests.test_vital_patches import base_settings

TAIL = b"\x00" * 17 + b"JUCEPrivateData"


def vital_state(preset, code=b"Vita"):
    chunk = json.dumps(preset, separators=(",", ":")).encode("utf-8") + TAIL
    body = b"FBCh" + struct.pack(">I", 2) + code + struct.pack(">II", 66821, 0) + b"\x00" * 128 + struct.pack(">I", len(chunk)) + chunk
    return b"VstW" + struct.pack(">III", 8, 1, 0) + b"CcnK" + struct.pack(">I", len(body)) + body


def preset():
    return {"author": "me", "preset_name": "Init", "settings": base_settings(), "synth_version": "1.5.5"}


def with_state(lines, state):
    """A plugin as the fixture builds it, holding this state as Live writes it: 80 hex characters a line."""
    start = lines.index(T + "<ProcessorState>")
    text = binascii.hexlify(state).decode("ascii").upper()
    return lines[:start + 1] + [T + T + text[i:i + 80] for i in range(0, len(text), 80)] + lines[start + 2:]


def rack_text(state=None, line_end="\n"):
    synth = with_state(plugin(0, [(1181, -1)]), vital_state(preset()) if state is None else state)
    other = plugin(1, [(7, -1)])
    return document(rack("Instrument", [("Core", [synth, other])], name="Vital source")).replace("\n", line_end)


def state_in(rs, text, path):
    described = [d for d in rs.describe_rack_preset(text)["devices"] if d["path"] == path]
    lines = text.split("\n")
    start = next(i for i, line in enumerate(lines) if "<ProcessorState>" in line and (path == [0, 0] or i > len(lines) // 2))
    end = next(i for i in range(start, len(lines)) if "</ProcessorState>" in lines[i])
    assert described
    return binascii.unhexlify("".join(line.strip() for line in lines[start + 1:end]))


def settings_in(state):
    chunk = state[176:]
    return json.loads(chunk[:chunk.index(b"\x00")])["settings"]


@pytest.fixture
def rs():
    return _load_script_module()


def changes(patch):
    return vital_patch.compile_patch(patch)


def test_the_patch_is_written_into_vitals_state_in_the_rack(rs):
    patch = {"osc_1": {"transpose": -12, "level": "100%"}, "lfo_1": {"rate_hz": 0.01, "shape": "sine"},
             "modulations": [{"source": "lfo_1", "destination": "filter_1_cutoff", "amount": 0.15, "bipolar": True}]}
    text, report = rs.patch_rack_plugins(rack_text(), [{"device": [0, 0], "vital": changes(patch)}])
    state = state_in(rs, text, [0, 0])
    settings = settings_in(state)
    assert settings["osc_1_transpose"] == -12.0 and settings["osc_1_level"] == 1.0 and settings["lfo_1_sync"] == 0.0
    assert settings["lfos"][0]["smooth"] is True
    assert settings["modulations"][1] == {"source": "lfo_1", "destination": "filter_1_cutoff"} and settings["modulation_2_amount"] == 0.15
    assert report == [{"device": [0, 0], "plugin": "Vital", "changed": 6,
                       "modulations": [{"slot": 2, "source": "lfo_1", "destination": "filter_1_cutoff"}]}]


def test_the_wrapper_round_the_state_is_kept_and_its_lengths_put_right(rs):
    before = vital_state(preset())
    text, _ = rs.patch_rack_plugins(rack_text(), [{"device": [0, 0], "vital": changes({"osc_1": {"transpose": -24}})}])
    state = state_in(rs, text, [0, 0])
    assert state[:16] == before[:16] and state[24:172] == before[24:172] and state.endswith(TAIL)
    assert struct.unpack(">I", state[20:24])[0] == len(state) - 24 and struct.unpack(">I", state[172:176])[0] == len(state) - 176
    assert len(state) != len(before)


def test_nothing_else_in_the_file_changes(rs):
    source = rack_text(line_end="\r\n")
    text, _ = rs.patch_rack_plugins(source, [{"device": [0, 0], "vital": changes({"osc_1": {"transpose": -12}})}])
    old, new = source.split("\n"), text.split("\n")
    start = old.index(T * 5 + T + "<ProcessorState>\r")
    end = old.index(T * 5 + T + "</ProcessorState>\r")
    new_end = new.index(T * 5 + T + "</ProcessorState>\r")
    assert new[:start + 1] == old[:start + 1] and new[new_end:] == old[end:]
    hex_lines = new[start + 1:new_end]
    assert all(line.startswith(T * 7) and line.endswith("\r") and line.strip() == line.strip().upper() for line in hex_lines)
    assert all(len(line.strip()) == 80 for line in hex_lines[:-1]) and 0 < len(hex_lines[-1].strip()) <= 80
    assert rs.describe_rack_preset(text) == rs.describe_rack_preset(source)


@pytest.mark.parametrize("plugins,said", [
    ([{"device": [0, 5], "vital": {"settings": {"osc_1_transpose": 1.0}}}], "no plugin at"),
    ([{"device": [0, 1], "vital": {"settings": {"osc_1_transpose": 1.0}}}], "not Vital"),
    ([{"device": [0, 0], "vital": {"settings": {"no_such": 1.0}}}], "no_such"),
    ([{"device": [0, 0], "vital": {"settings": {"osc_1_transpose": "low"}}}], "number"),
    ([{"device": [0, 0], "vital": {"modulations": [{"source": "lfo_1", "destination": "nowhere", "amount": 0.5}]}}], "nowhere"),
    ([{"device": [0, 0], "vital": {"wavetables": {"1": "C:/x.vitaltable"}}}], "wavetable"),
    ([{"device": [0, 0], "vital": {}}], "nothing"),
    ([{"device": [0, 0], "vital": {"settings": {"osc_1_transpose": 1.0}}, "extra": 1}], "Unknown"),
    ([{"device": [0, 0]}], "vital"), ([], "at least one"), ("x", "list"),
    ([{"device": [0, 0], "vital": {"settings": {"osc_1_transpose": 1.0}}}] * 2, "twice"),
])
def test_what_cannot_be_written_is_refused(rs, plugins, said):
    with pytest.raises(ValueError, match=said):
        rs.patch_rack_plugins(rack_text(), plugins)


def test_a_state_that_is_not_laid_out_as_expected_is_refused_not_guessed_at(rs):
    good = vital_state(preset())
    for state in (good[:100], good[:172] + struct.pack(">I", 5) + good[176:], b"VstW" + good[4:176] + b"not json" + TAIL):
        with pytest.raises(ValueError, match="laid out|not Vital"):
            rs.patch_rack_plugins(rack_text(state), [{"device": [0, 0], "vital": {"settings": {"osc_1_transpose": 1.0}}}])


def test_the_command_writes_the_patched_rack_beside_its_source(rs, tmp_path, policy):
    inst = make_instance(rs)
    library = tmp_path / "User Library"
    folder = library / "Presets" / "Instruments" / "Instrument Rack"
    folder.mkdir(parents=True)
    with gzip.open(str(folder / "Vital source.adg"), "wb") as handle:
        handle.write(rack_text().encode("utf-8"))
    inst._user_library = lambda: str(library)
    result = inst._cmd_rack_preset({"action": "write", "source": "Presets/Instruments/Instrument Rack/Vital source.adg", "name": "DRN_CoreA",
                                    "plugins": [{"device": [0, 0], "vital": changes({"voice": {"polyphony": 1}})}]})
    assert result["plugins"] == [{"device": [0, 0], "plugin": "Vital", "changed": 1, "modulations": []}]
    written = gzip.open(str(folder / "DRN_CoreA.adg"), "rb").read().decode("utf-8")
    assert settings_in(state_in(rs, written, [0, 0]))["polyphony"] == 1.0
    assert gzip.open(str(folder / "Vital source.adg"), "rb").read().decode("utf-8") == rack_text()


# ── the tool ─────────────────────────────────────────────────────────────────

@pytest.fixture
def sent(monkeypatch):
    from MCP_Server import server
    from tests.test_clip_notes import _script_capabilities_available  # noqa: F401
    seen = []
    class Connection:
        def send_command(self, command, params=None):
            seen.append((command, params))
            return {"path": "Presets/x.adg", "plugins": []}
    monkeypatch.setattr(server, "get_ableton_connection", lambda: Connection())
    monkeypatch.setattr("MCP_Server.script_handshake.require_capability", lambda *names: None)
    return seen


def call(tool, **arguments):                         # the tool has a field called name
    import asyncio
    from MCP_Server import server
    return asyncio.run(server.mcp.call_tool(tool, arguments))


def test_the_tool_turns_a_patch_into_vitals_own_settings_before_sending_it(sent):
    call("rack_preset", action="write", source="Presets/x.adg", name="DRN_CoreA",
         plugins=[{"device": [0, 0], "vital": {"osc_1": {"level": "100%"}, "lfo_1": {"rate_hz": 0.5, "shape": "sine"}}}])
    command, params = sent[-1]
    assert command == "rack_preset" and params["plugins"] == [{"device": [0, 0], "vital": {
        "settings": {"osc_1_level": 1.0, "lfo_1_frequency": -1.0, "lfo_1_sync": 0.0}, "modulations": [], "lfo_shapes": {"1": "sine"}, "wavetables": {}}}]


def test_the_tool_refuses_a_bad_patch_before_anything_is_sent(sent):
    from mcp.server.fastmcp.exceptions import ToolError
    for plugins, said in (([{"device": [0, 0], "vital": {"osc_1": {"level": 3}}}], "level"),
                          ([{"device": [0, 0], "vital": {"lfo_1": {"rate_hz": 0.003}}}], "automation"),
                          ([{"device": [0, 0], "serum": {}}], "vital")):
        with pytest.raises(ToolError, match=said):
            call("rack_preset", action="write", source="Presets/x.adg", name="n", plugins=plugins)
    assert sent == []
