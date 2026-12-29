"""Freeze Track and Bounce Track in Place are commands of Live's Edit menu
with no call in its scripting interface. They act on the selected track, so
the track is selected first, in the Session view: in the Arrangement the same
commands act on the time selection, which can span every track."""
import pytest

from MCP_Server import live_keys

MAIN = "Threshold* - Ableton Live 12 Suite"


class Rig:
    """Live as the script and the desktop driver see it together."""
    def __init__(self):
        self.tracks = [{"name": "Drone", "id": "a1", "frozen": False, "can": True, "devices": ["Pigments", "EQ Eight"]},
                       {"name": "Sub", "id": "b2", "frozen": False, "can": True, "devices": ["Operator"]},
                       {"name": "Empty", "id": "c3", "frozen": False, "can": True, "devices": []},
                       {"name": "Drums", "id": "d4", "frozen": False, "can": False, "devices": []}]
        self.selected, self.view, self.playing = 1, "arrangement", False
        self.windows, self.sent, self.commands = [MAIN], [], []
        self.busy_looks, self.says, self.ignores = 0, None, False

    # the desktop driver
    def look(self):
        if len(self.windows) > 1 and self.windows[-1] in ("Freeze...", "Bounce..."):
            self.busy_looks -= 1
            if self.busy_looks <= 0:
                self.windows = [MAIN]
        return {"windows": list(self.windows)}

    def menu(self, top, *labels):
        assert self.windows == [MAIN] and self.view == "session", "the command must be chosen from the Session view"
        label = next(label for label in labels if label in ("Freeze Track", "Bounce Track in Place"))    # what this menu has
        self.sent.append("%s > %s" % (top, label))
        track = self.tracks[self.selected]
        if self.says:
            self.windows.append(live_keys.MESSAGE_BOX)
        elif self.ignores:
            pass
        elif label == "Freeze Track":
            track["frozen"] = not track["frozen"]
            if self.busy_looks:
                self.windows.append("Freeze...")
        elif label == "Bounce Track in Place":
            track.update(frozen=False, devices=[], id=track["id"] + "-bounced")
            if self.busy_looks:
                self.windows.append("Bounce...")
        return self.look()

    # the script
    def __call__(self, command, params=None):
        params = dict(params or {})
        self.commands.append((command, params))
        if len(self.windows) > 1:
            raise RuntimeError("Timeout waiting for Ableton response")       # Live answers nothing while a window is up
        if command == "get_transport":
            return {"is_playing": self.playing, "tempo": 60.0}
        if command == "get_device_chain":
            return {"devices": [{"name": name} for name in self.tracks[params["track_index"]]["devices"]]}
        assert command == "select_track", command
        result = {}
        if "track_index" in params:
            if params.get("target_id") not in (None, self.tracks[params["track_index"]]["id"]):
                raise RuntimeError("Target identity does not match")
            result["was"] = {"track_type": "track", "track_index": self.selected, "name": self.tracks[self.selected]["name"]}
            self.selected = params["track_index"]
        if "view" in params:
            result.update(view_was=self.view, view=params["view"])
            self.view = params["view"]
        track = self.tracks[self.selected]
        result.update(track_type="track", track_index=self.selected, name=track["name"], target_id=track["id"],
                      is_frozen=track["frozen"], can_be_frozen=track["can"])
        return result


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        self.now += 1.0
        return self.now


def freeze(rig, track_index=0, action="freeze", **more):
    return live_keys.freeze(rig, rig, {"track_index": track_index, "target_id": rig.tracks[track_index]["id"]}, action,
                            sleep=lambda seconds: None, clock=Clock(), **more)


def test_a_track_is_frozen_from_the_session_view_and_the_selection_and_view_are_put_back():
    rig = Rig()
    result = freeze(rig)
    assert rig.sent == ["Edit > Freeze Track"] and rig.tracks[0]["frozen"]
    assert result == {"track": "Drone", "track_index": 0, "action": "freeze", "is_frozen": True, "target_id": "a1"}
    assert (rig.selected, rig.view) == (1, "arrangement")


def test_a_track_that_is_already_frozen_is_left_alone():
    rig = Rig()
    rig.tracks[0]["frozen"] = True
    assert freeze(rig)["unchanged"] is True and rig.sent == [] and (rig.selected, rig.view) == (1, "arrangement")


def test_unfreezing_is_the_same_command_on_a_frozen_track():
    rig = Rig()
    rig.tracks[0]["frozen"] = True
    assert freeze(rig, action="unfreeze")["is_frozen"] is False and rig.sent == ["Edit > Freeze Track"]
    assert freeze(rig, action="unfreeze")["unchanged"] is True


def test_flatten_bounces_the_track_in_place_and_gives_its_new_identity():
    rig = Rig()
    result = freeze(rig, action="flatten")
    assert rig.sent == ["Edit > Bounce Track in Place"] and rig.tracks[0]["devices"] == []
    assert result == {"track": "Drone", "track_index": 0, "action": "flatten", "is_frozen": False, "target_id": "a1-bounced",
                      "devices_removed": ["Pigments", "EQ Eight"]}


def test_a_long_render_is_waited_for_while_live_shows_its_progress_and_answers_nothing():
    rig = Rig()
    rig.busy_looks = 40
    assert freeze(rig)["is_frozen"] is True and (rig.selected, rig.view) == (1, "arrangement")


def test_a_render_that_outlasts_the_time_allowed_is_said():
    rig = Rig()
    rig.busy_looks = 10 ** 6
    with pytest.raises(live_keys.Refused, match="still at it after 30 s"):
        freeze(rig, timeout_s=30)


def test_a_message_from_live_stops_it_and_is_left_for_the_user():
    # Seen: 'Track "Pre-Master Fader" cannot be bounced because its monitoring state is set to In.'
    rig = Rig()
    rig.says = True
    with pytest.raises(live_keys.Refused, match="a message.*answer it in Live"):
        freeze(rig, action="flatten")
    assert rig.windows[-1] == live_keys.MESSAGE_BOX


def test_a_command_live_ignores_is_said():
    rig = Rig()
    rig.ignores = True
    with pytest.raises(live_keys.Refused, match="did not freeze"):
        freeze(rig, timeout_s=5)
    assert (rig.selected, rig.view) == (1, "arrangement")


@pytest.mark.parametrize("change, track, action, said", [
    (lambda rig: None, 3, "freeze", "cannot freeze 'Drums'"),
    (lambda rig: None, 2, "flatten", "nothing to bounce"),
    (lambda rig: setattr(rig, "playing", True), 0, "freeze", "Stop playback"),
    (lambda rig: rig.windows.append("Preferences"), 0, "freeze", "Preferences"),
    (lambda rig: None, 0, "thaw", "freeze, unfreeze or flatten"),
])
def test_what_cannot_be_done_is_refused_before_anything_is_chosen(change, track, action, said):
    rig = Rig()
    change(rig)
    with pytest.raises(live_keys.Refused, match=said):
        freeze(rig, track_index=track, action=action)
    assert rig.sent == [] and (rig.selected, rig.view) == (1, "arrangement")


# ── the tool ─────────────────────────────────────────────────────────────────

import asyncio  # noqa: E402
import json  # noqa: E402
import types  # noqa: E402

from mcp.server.fastmcp.exceptions import ToolError  # noqa: E402

from MCP_Server import server  # noqa: E402
from tests.test_clip_notes import _script_capabilities_available  # noqa: F401,E402  (autouse fixture)


@pytest.fixture
def wired(monkeypatch):
    rig = Rig()
    monkeypatch.setattr(server, "get_ableton_connection", lambda: types.SimpleNamespace(send_command=rig))
    monkeypatch.setattr(live_keys, "desktop", lambda: rig)
    monkeypatch.setattr(live_keys.time, "sleep", lambda seconds: None)
    return rig


def tool(name, **arguments):
    content = asyncio.run(server.mcp.call_tool(name, arguments))
    return json.loads((content[0] if isinstance(content, tuple) else content)[0].text)


def test_the_freeze_tool_is_off_until_driving_live_is_switched_on(wired, monkeypatch):
    monkeypatch.delenv("ABLETON_MCP_KEYS", raising=False)
    with pytest.raises(ToolError, match="ABLETON_MCP_KEYS"):
        tool("freeze_track", track_index=0, action="freeze")
    assert wired.sent == []


def test_the_freeze_tool_freezes_and_flattens(wired, monkeypatch):
    monkeypatch.setenv("ABLETON_MCP_KEYS", "on")
    assert tool("freeze_track", track_index=0, action="freeze", target_id="a1")["is_frozen"] is True
    flat = tool("freeze_track", track_index=0, action="flatten")
    assert flat["devices_removed"] == ["Pigments", "EQ Eight"] and flat["target_id"] == "a1-bounced"
    with pytest.raises(ToolError, match="identity"):
        tool("freeze_track", track_index=1, action="freeze", target_id="a1")
