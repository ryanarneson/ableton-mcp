"""Putting our modulator on a track and pointing it: the server finds or loads
the device, works out the target's numbers from a device path and a parameter
name, switches Map off while the numbers change (a half-set target would grab
the wrong parameter), and checks that Live handed the parameter over."""
import pytest

from MCP_Server import max_modulator as mm


def parameters(names, start=0):
    return [{"name": name, "parameter_index": start + n, "parameter_id": "p-%s" % name, "value": 0.0, "is_enabled": True}
            for n, name in enumerate(names)]


class Set(object):
    """Two tracks: a pad with a filter and a rack holding a Utility, and a bass. The modulator behaves as the real one."""

    def __init__(self, installed=True, obeys=True):
        self.installed, self.obeys, self.sent = installed, obeys, []
        utility = {"device_path": [1, 0, 0], "name": "Utility", "class_name": "StereoGain", "target_id": "d-util",
                   "parameters": parameters(["Device On", "Gain", "Balance"])}
        self.tracks = [
            {"name": "Pad", "target_id": "t-pad", "devices": [
                {"device_path": [0], "name": "Auto Filter", "class_name": "AutoFilter", "target_id": "d-filter",
                 "parameters": parameters(["Device On", "Frequency", "Resonance"])},
                {"device_path": [1], "name": "Strip", "class_name": "AudioEffectGroupDevice", "target_id": "d-rack",
                 "parameters": parameters(["Device On"]), "chains": [{"chain_index": 0, "devices": [utility]}]}]},
            {"name": "Bass", "target_id": "t-bass", "devices": []}]

    def modulators(self, track=1):
        return [device for device in self.tracks[track]["devices"] if device["class_name"] == "MxDeviceAudioEffect"]

    def value(self, device, name):
        return [p["value"] for p in device["parameters"] if p["name"] == name][0]

    def send(self, command, params):
        self.sent.append((command, dict(params)))
        track = self.tracks[params["track_index"]] if "track_index" in params else None
        if command == "get_device_chain":
            return {"track_index": params["track_index"], "target_id": track["target_id"], "devices": track["devices"]}
        if command == "get_rack":
            return [device for device in track["devices"] if device["device_path"] == params["device_path"]][0]
        if command == "get_browser_items_at_path":
            assert params["path"] == mm.BROWSER_PATH
            # Seen in Live 12.4.1: a Max device is listed without its .amxd, a preset beside it with its .adv.
            return {"items": [{"name": mm.DEVICE_NAME + ".adv", "uri": "uri:preset"},
                              {"name": mm.DEVICE_NAME, "uri": "uri:modulator"}] if self.installed else []}
        if command == "load_browser_item":
            assert params["item_uri"] == "uri:modulator"
            place = len(track["devices"])
            track["devices"].append({"device_path": [place], "name": mm.DEVICE_NAME, "class_name": "MxDeviceAudioEffect", "target_id": "d-mod-%d" % place,
                                     "parameters": [dict(p, value=mm.PARAMETERS[p["name"]][4])
                                                    for p in parameters(sorted(mm.PARAMETERS), start=1)]})
            return {"loaded": True}
        if command == "edit_device":
            assert params["action"] == "rename"
            [device for device in track["devices"] if device["target_id"] == params["device_id"]][0]["name"] = params["name"]
            return {}
        if command == "set_device_parameter_value":
            assert params["target_id"] == track["target_id"]
            device = [d for d in track["devices"] if d["target_id"] == params["device_id"]][0]
            held = [p for p in device["parameters"] if p["parameter_id"] == params["parameter_id"]][0]
            held["value"] = params["value"]
            if held["name"] == "Map":
                self.point(device, params["value"])
            return {}
        raise AssertionError(command)

    def point(self, device, on):
        number = lambda name: int(self.value(device, name))
        if number("Target Kind") or not self.obeys:
            return
        found = self.tracks[number("Target Track")]["devices"][number("Target Device")]
        if number("Target Chain") >= 0:
            found = found["chains"][number("Target Chain")]["devices"][number("Target Chain Device")]
        found["parameters"][number("Target Parameter")]["is_enabled"] = not on


FILTER = {"track_index": 0, "device_path": [0], "parameter": "Frequency"}


def test_the_device_is_loaded_pointed_and_switched_on():
    live = Set()
    result = mm.modulate(live.send, 1, FILTER, {"rate": 0.5, "min": 20, "max": 60}, sleep=lambda s: None)
    device = live.modulators()[0]
    assert [live.value(device, name) for name in ("Map", "Target Track", "Target Device", "Target Parameter", "Rate", "Min", "Max")] == [1, 0, 0, 1, 0.5, 20, 60]
    assert live.tracks[0]["devices"][0]["parameters"][1]["is_enabled"] is False
    assert result["mapped"] is True and result["verified"] is True and result["loaded"] is True and result["device_path"] == [0]


def test_map_is_off_while_the_target_numbers_change():
    live = Set()
    mm.modulate(live.send, 1, FILTER, sleep=lambda s: None)
    live.sent[:] = []
    mm.modulate(live.send, 1, {"track_index": 0, "device_path": [1, 0, 0], "parameter": "Balance"}, sleep=lambda s: None)
    names = dict((p["parameter_id"], p["name"]) for p in live.modulators()[0]["parameters"])
    writes = [(names[params["parameter_id"]], params["value"]) for command, params in live.sent if command == "set_device_parameter_value"]
    assert writes[0] == ("Map", 0) and writes[-1] == ("Map", 1) and len(live.modulators()) == 1
    assert live.tracks[0]["devices"][0]["parameters"][1]["is_enabled"] is True            # the filter is let go
    assert live.tracks[0]["devices"][1]["chains"][0]["devices"][0]["parameters"][2]["is_enabled"] is False


def test_a_second_modulator_on_the_track_goes_by_its_own_name():
    live = Set()
    mm.modulate(live.send, 1, FILTER, sleep=lambda s: None)
    mm.modulate(live.send, 1, {"track_index": 0, "device_path": [1, 0, 0], "parameter": "Gain"}, name="Duck", sleep=lambda s: None)
    assert [device["name"] for device in live.modulators()] == [mm.DEVICE_NAME, "Duck"]


def test_a_mixer_control_is_pointed_at_without_a_check_live_cannot_give():
    live = Set()
    result = mm.modulate(live.send, 1, {"track_index": 0, "mixer": "volume"}, sleep=lambda s: None)
    assert live.value(live.modulators()[0], "Target Kind") == 1 and result["mapped"] is True and result["verified"] is None


def test_map_false_lets_the_parameter_go():
    live = Set()
    mm.modulate(live.send, 1, FILTER, sleep=lambda s: None)
    result = mm.modulate(live.send, 1, FILTER, map=False, sleep=lambda s: None)
    assert result["mapped"] is False and live.tracks[0]["devices"][0]["parameters"][1]["is_enabled"] is True


def test_a_parameter_live_did_not_hand_over_is_an_error_and_map_is_switched_off_again():
    live = Set(obeys=False)
    with pytest.raises(RuntimeError, match="did not take"):
        mm.modulate(live.send, 1, FILTER, sleep=lambda s: None)
    assert live.value(live.modulators()[0], "Map") == 0


def test_a_missing_device_file_says_how_to_install_it():
    with pytest.raises(RuntimeError, match="ableton-mcp-install-script"):
        mm.modulate(Set(installed=False).send, 1, FILTER, sleep=lambda s: None)


def test_an_unknown_parameter_name_lists_the_ones_there_are_before_anything_is_loaded():
    live = Set()
    with pytest.raises(ValueError, match="Frequency, Resonance"):
        mm.modulate(live.send, 1, dict(FILTER, parameter="Cutoff"), sleep=lambda s: None)
    assert live.modulators() == []


def test_a_modulator_cannot_be_its_own_target():
    live = Set()
    mm.modulate(live.send, 1, FILTER, sleep=lambda s: None)
    with pytest.raises(ValueError, match="itself"):
        mm.modulate(live.send, 1, {"track_index": 1, "device_path": [0], "parameter": "Rate"}, sleep=lambda s: None)


# ── the tool and the installer ───────────────────────────────────────────────

import asyncio  # noqa: E402
import json  # noqa: E402
import types  # noqa: E402


def call(monkeypatch, live, **arguments):
    from MCP_Server import server
    monkeypatch.setattr(server, "get_ableton_connection", lambda: types.SimpleNamespace(send_command=live.send))
    monkeypatch.setattr("MCP_Server.script_handshake.require_capability", lambda name: None)
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    content = asyncio.run(server.mcp.call_tool("modulate", arguments))
    blocks = content[0] if isinstance(content, tuple) else content
    return json.loads(blocks[0].text)


def test_the_tool_points_a_modulator_and_reports_it(monkeypatch):
    live = Set()
    result = call(monkeypatch, live, track_index=1, target={"track_index": 0, "device_path": [0], "parameter": "Frequency"},
                  settings={"rate": 0.25, "shape": "triangle"})
    assert result["mapped"] and result["verified"] and live.value(live.modulators()[0], "Shape") == 1


def test_the_tool_says_what_is_wrong_and_that_nothing_moved(monkeypatch):
    from mcp.server.fastmcp.exceptions import ToolError
    with pytest.raises(ToolError, match="Frequency, Resonance"):
        call(monkeypatch, Set(), track_index=1, target={"track_index": 0, "device_path": [0], "parameter": "Cutoff"})


def test_the_installer_puts_the_device_beside_the_scripts_it_installed(tmp_path):
    from MCP_Server import remote_script_install as installer
    library = tmp_path / "User Library"
    (library / "Remote Scripts" / "AbletonMCP").mkdir(parents=True)
    results = [{"path": str(library / "Remote Scripts" / "AbletonMCP" / "__init__.py"), "status": "updated", "detail": ""},
               {"path": None, "status": "error", "detail": "nothing found"}]
    done = installer.install_modulator(results)
    assert [item["status"] for item in done] == ["installed"]
    assert (library / "Presets" / "Audio Effects" / "Max Audio Effect" / mm.FILE_NAME).read_bytes() == mm.build()
