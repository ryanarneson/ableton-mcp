"""A fake Live set and helpers shared by the tests of scene, device, track and
capture commands. Not collected by pytest (no test_ prefix)."""
import asyncio
import json
import types

import pytest

import MCP_Server.server as server
from MCP_Server import script_handshake
from tests.test_remote_script_bridge import _load_script_module, make_instance

TOOLS = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}


def call(name, **arguments):
    """Call an MCP tool the way a client does and return its text."""
    content = asyncio.run(server.mcp.call_tool(name, arguments))
    blocks = content[0] if isinstance(content, tuple) else content
    return blocks[0].text


PALETTE = [0xFF0000, 0x00FF00, 0x0000FF]


class Scene:
    def __init__(self, name):
        self.name, self.fired = name, 0

    def fire(self):
        self.fired += 1


class Device:
    can_have_chains = False

    def __init__(self, name, chains=None):
        self.name, self.class_name, self.parameters = name, name, []
        if chains is not None:
            self.can_have_chains, self.chains = True, chains


class DeviceHolder:
    """A track or a rack chain: both own devices and can delete one."""
    def __init__(self, name, devices=()):
        self.name, self.devices = name, list(devices)

    def delete_device(self, index):
        del self.devices[index]


class Slot:
    def __init__(self):
        self.has_clip, self.clip = False, None


class Track(DeviceHolder):
    def __init__(self, name, devices=()):
        DeviceHolder.__init__(self, name, devices)
        self.has_midi_input = True
        self._color = PALETTE[0]
        self.clip_slots = [Slot(), Slot()]
        self.arrangement_clips = []

    @property
    def color(self):
        return self._color

    @color.setter
    def color(self, rgb):
        # Live snaps any RGB value to the nearest colour of its palette.
        self._color = min(PALETTE, key=lambda known: sum(
            abs((known >> shift & 255) - (rgb >> shift & 255)) for shift in (16, 8, 0)))

    @property
    def color_index(self):
        return PALETTE.index(self._color)

    @color_index.setter
    def color_index(self, index):
        self._color = PALETTE[index]


class Song:
    file_path = ""
    can_undo = can_redo = True
    can_capture_midi = True

    def __init__(self):
        self.tracks = [Track("Bass"), Track("Keys")]
        self.return_tracks = [Track("A-Reverb")]
        self.master_track = Track("Master")
        self.scenes = [Scene("Intro"), Scene("Drop")]
        self.view = types.SimpleNamespace(selected_track=self.tracks[0])
        self.calls = []

    def undo(self):
        self.calls.append("undo")

    def redo(self):
        self.calls.append("redo")

    def move_device(self, device, target, position):
        # Insert-before semantics: the position counts the device's old place.
        old = target.devices.index(device)
        target.devices.insert(position, device)
        del target.devices[old + 1 if position <= old else old]
        return target.devices.index(device)

    def create_return_track(self):
        self.return_tracks.append(Track("B-Return"))

    def delete_return_track(self, index):
        del self.return_tracks[index]

    def capture_midi(self, destination):
        self.calls.append(("capture_midi", destination))
        if destination == 2:
            self.tracks[1].arrangement_clips.append(types.SimpleNamespace(name="Captured"))
        else:
            slot = self.tracks[0].clip_slots[1]
            slot.clip, slot.has_clip = types.SimpleNamespace(name="Captured"), True


@pytest.fixture
def policy(monkeypatch, tmp_path):
    """Write a safety policy; the default is an empty one (deletion off)."""
    def write(config):
        path = tmp_path / "safety.json"
        path.write_text(json.dumps(config))
        monkeypatch.setenv("ABLETON_MCP_SAFETY_CONFIG", str(path))
    write({})
    return write


@pytest.fixture
def live(policy):
    rs = _load_script_module()
    inst = make_instance(rs)
    inst._song = Song()
    return rs, inst, inst._song


def run(inst, command, **params):
    """Send a command the way a client does, and settle a deferred result."""
    response = inst._execute_command({"type": command, "params": params})
    if isinstance(response, dict):
        if response["status"] != "success":
            raise RuntimeError("%s: %s" % (response["error"]["code"], response["message"]))
        return response["result"]
    try:
        for _ in range(response.max_ticks + 1):
            result = response.poll()
            if not isinstance(result, dict):
                continue
            response.close()
            return result
    except Exception:
        response.close(failed=True)
        raise
    raise AssertionError("deferred operation never settled")


def device_ids(inst, track, path):
    holder, device = track, None
    for offset, index in enumerate(path):
        if offset % 2 == 0:
            device = holder.devices[index]
        else:
            holder = device.chains[index]
    return {"target_id": inst._identity_for(track), "device_path": path,
            "device_id": inst._identity_for(device)}


@pytest.fixture
def script_info(monkeypatch):
    """Set what the handshake says the loaded Remote Script supports."""
    def install(**info):
        monkeypatch.setattr(script_handshake, "_script_info", dict({"script_version": "x"}, **info))
    return install
