"""fire_scene, undo and redo: identity, safety switches, and honest results."""
import json
import types

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from tests.fake_live_set import (  # noqa: F401  (live, policy and script_info are fixtures)
    TOOLS, Device, DeviceHolder, Scene, Track, call, device_ids, live, policy, run, script_info)
from tests.test_clip_notes import fake_conn  # noqa: F401  (fixture)
from tests.test_clip_notes import _script_capabilities_available  # noqa: F401  (autouse fixture)
from tests.test_remote_script_bridge import _load_script_module


# ── fire_scene ────────────────────────────────────────────────────────────────

def test_fire_scene_fires_only_the_identified_scene(live):
    rs, inst, song = live
    intro, drop = song.scenes
    result = run(inst, "fire_scene", scene_index=1, scene_id=inst._identity_for(drop))
    assert (intro.fired, drop.fired) == (0, 1)
    assert result["name"] == "Drop" and result["fire_requested"] is True


def test_fire_scene_refuses_an_index_that_now_points_at_another_scene(live):
    rs, inst, song = live
    drop_id = inst._identity_for(song.scenes[1])
    song.scenes.insert(0, Scene("New"))
    with pytest.raises(RuntimeError, match="stale_target"):
        run(inst, "fire_scene", scene_index=1, scene_id=drop_id)
    assert [scene.fired for scene in song.scenes] == [0, 0, 0]


def test_fire_scene_needs_the_scene_id(live):
    rs, inst, song = live
    with pytest.raises(RuntimeError, match="identity_required"):
        run(inst, "fire_scene", scene_index=0)
    assert song.scenes[0].fired == 0


def test_fire_scene_obeys_the_playback_switch(live, policy):
    rs, inst, song = live
    policy({"allow": {"playback": False}})
    with pytest.raises(RuntimeError, match="refuses playback"):
        run(inst, "fire_scene", scene_index=0, scene_id=inst._identity_for(song.scenes[0]))
    assert song.scenes[0].fired == 0


# ── undo / redo ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("command", ["undo", "redo"])
def test_undo_and_redo_reach_live_once(live, command):
    rs, inst, song = live
    result = run(inst, command)
    assert song.calls == [command]
    assert result["can_undo"] is True and result["can_redo"] is True


@pytest.mark.parametrize("command, flag", [("undo", "can_undo"), ("redo", "can_redo")])
def test_nothing_to_undo_is_an_error_not_a_silent_success(live, command, flag):
    rs, inst, song = live
    setattr(song, flag, False)
    with pytest.raises(RuntimeError, match="Nothing to " + command):
        run(inst, command)
    assert song.calls == []


def test_undo_obeys_the_undo_switch(live, policy):
    rs, inst, song = live
    policy({"allow": {"undo": False}})
    with pytest.raises(RuntimeError, match="refuses undo"):
        run(inst, "undo")
    assert song.calls == []


def test_undo_does_not_open_an_undo_step_of_its_own(live):
    """A step opened around undo would itself become the thing to undo."""
    rs, inst, song = live
    song.begin_undo_step = lambda: song.calls.append("begin")
    song.end_undo_step = lambda: song.calls.append("end")
    run(inst, "undo")
    assert song.calls == ["undo"]


# ── MCP tools ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", ['fire_scene', 'redo', 'undo'])
def test_tools_are_registered_and_known_to_the_script(name):
    assert name in TOOLS
    assert name in _load_script_module().SCRIPT_CAPABILITIES


@pytest.mark.parametrize("name, arguments, sent", [
    ("fire_scene", {"scene_index": 3, "scene_id": "s"}, {"scene_index": 3, "scene_id": "s"}),
    ("undo", {}, {}),
    ("redo", {}, {}),
])
def test_tools_send_exactly_what_was_given(fake_conn, name, arguments, sent):
    conn = fake_conn(response={"ok": True})
    assert json.loads(call(name, **arguments)) == {"ok": True}
    assert conn.sent == [(name, sent)]


@pytest.mark.parametrize("name, arguments", [
    ("fire_scene", {"scene_index": 0}),                                            # scene_id missing
    ("undo", {"steps": 3}),
])
def test_bad_arguments_never_reach_live(fake_conn, name, arguments):
    conn = fake_conn(response={})
    with pytest.raises(ToolError):
        call(name, **arguments)
    assert conn.sent == []


def test_undo_description_warns_that_it_is_not_limited_to_mcp_edits():
    assert "user" in TOOLS["undo"].description.lower()
