"""A session spec can put a Max for Live device on a track with the audio
file it should play: an impulse response in Convolution Reverb Pro, a grain
source in Granulator III. The builder writes a copy of a preset the user
saved once, with the file in its slot, and loads it."""
import copy

import pytest

from MCP_Server import session_builder as sb
from tests.fake_built_set import FakeSet

SOURCE = "Presets/Audio Effects/Max Audio Effect/ConvPro_Source.adv"
DEVICE = {"preset": SOURCE, "name": "IR T1", "files": {"Drop A": "C:\\Music\\IR\\IR_T1.wav"}, "parameters": {"Dry/Wet": 0.3}}


def spec(device=None):
    return {"name": "Presets", "tracks": [{"name": "Space", "kind": "audio", "devices": [copy.deepcopy(DEVICE if device is None else device)]}]}


@pytest.fixture
def live():
    fake = FakeSet()
    fake.preset_files[SOURCE] = {"kind": "audio_effect", "device": "Convolution Reverb Pro",
                                 "files": [{"slot": "Drop B", "file": None}, {"slot": "Drop A", "file": "Samples/Imported/old.wav"}]}
    return fake


def build(live, data=None):
    return sb.build(sb.parse_spec(data or spec()), live, sleep=lambda seconds: None)


def test_the_preset_is_written_with_its_file_and_loaded_under_its_name(live):
    report = build(live)
    assert report["complete"], report
    wrote = [params for _, params in live.commands("device_preset") if params["action"] == "write"]
    assert wrote == [{"action": "write", "source": SOURCE, "name": "IR T1", "files": {"Drop A": "C:\\Music\\IR\\IR_T1.wav"}, "replace": True}]
    device = live.named("Space")["devices"][0]
    assert device["name"] == "IR T1" and device["class_name"] == "MxDeviceAudioEffect" and device["files"] == {"Drop A": "IR_T1.wav"}
    assert ("track 'Space' / device 'IR T1'", "written from the saved preset and loaded") in [(a["where"], a["what"]) for a in report["applied"]]


def test_its_parameters_are_set_after_loading(live):
    build(live)
    assert [p["value"] for p in live.named("Space")["devices"][0]["parameters"] if p["name"] == "Dry/Wet"] == [0.3]


def test_building_again_writes_nothing(live):
    build(live)
    live.sent.clear()
    assert build(live)["complete"] and live.writes() == []


def test_the_browser_is_given_time_to_list_the_new_file(live):
    live.browser_lag = 3
    assert build(live)["complete"]


@pytest.mark.parametrize("change, said", [
    (lambda live, device: live.preset_files.clear(), "does not exist"),
    (lambda live, device: device.update(files={"Drop Z": "C:\\x.wav"}), "no slot named 'Drop Z'"),
])
def test_a_preset_that_cannot_be_used_is_refused_before_anything_is_written(live, change, said):
    device = copy.deepcopy(DEVICE)
    change(live, device)
    with pytest.raises(sb.Refused, match=said):
        build(live, spec(device))
    assert live.writes() == []


def test_an_audit_reports_the_device_as_missing_and_fixable(live):
    report = sb.audit(sb.parse_spec(spec()), live)
    assert [(d["where"], d["field"], d["fixable"]) for d in report["differences"]] == [("track 'Space'", "exists", True)]


@pytest.mark.parametrize("change, where", [
    ({"preset": "Presets/x.adg"}, "devices[0].preset"), ({"preset": "C:\\x.adv"}, "devices[0].preset"),
    ({"name": None}, "devices[0]"), ({"name": "a/b"}, "devices[0].name"),
    ({"files": {}}, "devices[0].files"), ({"files": {"Drop A": 3}}, "devices[0].files.Drop A"), ({"files": None}, "devices[0]"),
    ({"macros": []}, "devices[0]"), ({"parameters": []}, "devices[0].parameters"),
])
def test_a_bad_preset_device_is_refused_with_the_place_named(change, where):
    device = copy.deepcopy(DEVICE)
    for key, value in change.items():
        if value is None:
            del device[key]
        else:
            device[key] = value
    with pytest.raises(sb.SpecError) as error:
        sb.parse_spec(spec(device))
    assert where in str(error.value)


# ── the tool ─────────────────────────────────────────────────────────────────

def test_the_device_preset_tool_passes_its_fields_through(monkeypatch):
    import asyncio
    import json
    import types
    from MCP_Server import script_handshake, server
    sent = []
    def send(command, params=None):
        sent.append((command, params))
        return {"ok": True}
    monkeypatch.setattr(server, "get_ableton_connection", lambda: types.SimpleNamespace(send_command=send))
    monkeypatch.setattr(script_handshake, "require_capability", lambda command: None)
    def call(**arguments):
        content = asyncio.run(server.mcp.call_tool("device_preset", arguments))
        return json.loads((content[0] if isinstance(content, tuple) else content)[0].text)
    assert call(action="read", source=SOURCE) == {"ok": True}
    call(action="write", source=SOURCE, name="IR T1", files={"Drop A": "Samples/IRs/a.wav"}, replace=True)
    assert sent == [("device_preset", {"action": "read", "source": SOURCE}),
                    ("device_preset", {"action": "write", "source": SOURCE, "name": "IR T1", "files": {"Drop A": "Samples/IRs/a.wav"}, "replace": True})]


def test_the_tool_refuses_a_silent_file_it_can_read(monkeypatch, tmp_path):
    # A silent impulse response gives a silent reverb at best; a hand-made preset holding one took Live down in a trial.
    import asyncio
    import types
    np = pytest.importorskip("numpy")
    sf = pytest.importorskip("soundfile")
    from mcp.server.fastmcp.exceptions import ToolError
    from MCP_Server import script_handshake, server
    sent = []
    monkeypatch.setattr(server, "get_ableton_connection", lambda: types.SimpleNamespace(send_command=lambda c, p=None: sent.append(c) or {}))
    monkeypatch.setattr(script_handshake, "require_capability", lambda command: None)
    path = tmp_path / "silent.wav"
    sf.write(str(path), np.zeros((4800, 2)), 48000, subtype="PCM_24")
    with pytest.raises(ToolError, match="silent"):
        asyncio.run(server.mcp.call_tool("device_preset", {"action": "write", "source": SOURCE, "name": "x", "files": {"Drop A": str(path)}}))
    assert sent == []
