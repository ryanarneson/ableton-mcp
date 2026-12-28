"""get_changes: what happened in the set since the caller last looked, fed by
the listeners the Remote Script already keeps for manual edits."""
import json

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from tests.fake_live_set import TOOLS, call, live, policy, run  # noqa: F401  (live and policy are fixtures)
from tests.test_clip_notes import fake_conn  # noqa: F401  (fixture)
from tests.test_clip_notes import _script_capabilities_available  # noqa: F401  (autouse fixture)
from tests.test_remote_script_bridge import _load_script_module


@pytest.fixture
def script(live):
    rs, inst, song = live
    inst._passive_events = []
    inst._passive_lock = __import__("threading").Lock()
    inst._passive_max = 500
    return inst


def changes(inst, **params):
    return run(inst, "get_changes", **params)


def kinds(result):
    return [event["type"] for event in result["events"]]


def test_the_first_call_is_a_baseline_with_no_events(script):
    script._enqueue_passive("tempo_changed", {"tempo": 100.0})
    result = changes(script)
    assert result["events"] == [] and result["cursor"] == 1
    assert result["baseline"] is True


def test_a_later_call_returns_only_what_happened_after_the_cursor(script):
    script._enqueue_passive("tempo_changed", {"tempo": 100.0})
    cursor = changes(script)["cursor"]
    script._enqueue_passive("mute_changed", {"mute": True}, track_index=2)
    script._enqueue_passive("clip_slot_changed", {"has_clip": True}, track_index=1, clip_index=3)
    result = changes(script, since=cursor)
    assert kinds(result) == ["mute_changed", "clip_slot_changed"]
    assert result["events"][0]["track_index"] == 2 and result["events"][0]["detail"] == {"mute": True}
    assert result["events"][1]["clip_index"] == 3
    assert result["cursor"] == cursor + 2 and result["dropped"] is False


def test_reading_changes_does_not_consume_them(script):
    cursor = changes(script)["cursor"]
    script._enqueue_passive("tempo_changed", {"tempo": 100.0})
    assert kinds(changes(script, since=cursor)) == kinds(changes(script, since=cursor)) == ["tempo_changed"]


def test_nothing_new_returns_the_same_cursor(script):
    script._enqueue_passive("tempo_changed", {"tempo": 100.0})
    cursor = changes(script)["cursor"]
    result = changes(script, since=cursor)
    assert result["events"] == [] and result["cursor"] == cursor


def test_a_dragged_control_is_one_event_with_its_latest_value(script):
    """A fader move fires dozens of callbacks; the reader wants where it ended up."""
    cursor = changes(script)["cursor"]
    for value in (0.1, 0.2, 0.3):
        script._enqueue_passive("volume_changed", {"volume": value}, track_index=0)
    script._enqueue_passive("volume_changed", {"volume": 0.9}, track_index=1)
    script._enqueue_passive("volume_changed", {"volume": 0.4}, track_index=0)
    result = changes(script, since=cursor)
    assert [(e["track_index"], e["detail"]["volume"]) for e in result["events"]] == [(0, 0.3), (1, 0.9), (0, 0.4)]


def test_a_reader_who_already_saw_a_value_still_gets_the_newer_one(script):
    script._enqueue_passive("volume_changed", {"volume": 0.1}, track_index=0)
    cursor = changes(script)["cursor"]
    script._enqueue_passive("volume_changed", {"volume": 0.2}, track_index=0)
    result = changes(script, since=cursor)
    assert [e["detail"]["volume"] for e in result["events"]] == [0.2]
    assert result["cursor"] > cursor


def test_events_lost_to_the_queue_limit_are_reported_as_dropped(script):
    script._passive_max = 5
    cursor = changes(script)["cursor"]
    for index in range(8):
        script._enqueue_passive("name_changed", {"name": "n%d" % index}, track_index=index)
    result = changes(script, since=cursor)
    assert result["dropped"] is True and len(result["events"]) == 5
    assert result["events"][-1]["detail"] == {"name": "n7"}


def test_limit_returns_the_oldest_first_and_a_cursor_to_continue_from(script):
    cursor = changes(script)["cursor"]
    for index in range(5):
        script._enqueue_passive("name_changed", {"name": "n%d" % index}, track_index=index)
    first = changes(script, since=cursor, limit=2)
    assert [e["track_index"] for e in first["events"]] == [0, 1] and first["more"] is True
    rest = changes(script, since=first["cursor"])
    assert [e["track_index"] for e in rest["events"]] == [2, 3, 4] and rest["more"] is False


def test_changes_made_by_a_command_are_marked_as_such(script, live):
    """So the caller can tell its own edits from the user's."""
    rs, inst, song = live
    cursor = changes(script)["cursor"]
    script._enqueue_passive("mute_changed", {"mute": True}, track_index=0)          # the user
    scene = song.scenes[0]
    scene.fire = lambda: script._enqueue_passive("playback_changed", {"is_playing": True})
    run(inst, "fire_scene", scene_index=0, scene_id=inst._identity_for(scene))     # a command
    result = changes(script, since=cursor)
    assert [(e["type"], e["near_command"]) for e in result["events"]] == [
        ("mute_changed", False), ("playback_changed", True)]


def test_a_change_that_lands_while_a_command_waits_for_its_next_tick_is_also_marked(script, live):
    rs, inst, song = live
    cursor = changes(script)["cursor"]
    track = song.tracks[0]
    operation = inst._execute_command({"type": "set_track_color", "params": {
        "track_index": 0, "target_id": inst._identity_for(track), "color_index": 2}})
    request = rs._CommandRequest({"type": "set_track_color"}, rs._command_clock() + 10)
    original = operation.step
    operation.step = lambda: (script._enqueue_passive("color_changed", {}, track_index=0), original())[1]
    inst._advance_operation(request, operation)
    assert [e["near_command"] for e in changes(script, since=cursor)["events"]] == [True]


def test_a_change_live_reports_just_after_a_write_returns_is_marked(script, live, monkeypatch):
    """Seen on Live 12: the notification for a command's own edit arrives after the command has returned."""
    rs, inst, song = live
    now = [100.0]
    monkeypatch.setattr(rs, "_command_clock", lambda: now[0])
    cursor = changes(script)["cursor"]
    scene = song.scenes[0]
    run(inst, "fire_scene", scene_index=0, scene_id=inst._identity_for(scene))
    now[0] += 0.2
    script._enqueue_passive("playback_changed", {"is_playing": True})
    now[0] += 5.0
    script._enqueue_passive("mute_changed", {"mute": True}, track_index=0)          # the user, later
    assert [e["near_command"] for e in changes(script, since=cursor)["events"]] == [True, False]


def test_a_change_just_after_a_read_is_not_marked(script, live, monkeypatch):
    rs, inst, song = live
    now = [100.0]
    monkeypatch.setattr(rs, "_command_clock", lambda: now[0])
    cursor = changes(script)["cursor"]
    run(inst, "get_structure")
    now[0] += 0.1
    script._enqueue_passive("mute_changed", {"mute": True}, track_index=0)
    assert [e["near_command"] for e in changes(script, since=cursor)["events"]] == [False]


@pytest.mark.parametrize("params", [{"since": -1}, {"since": 1.5}, {"since": "3"}, {"since": True},
                                    {"limit": 0}, {"limit": 501}, {"since": 99999}, {"cursor": 1}])
def test_bad_requests_are_refused(script, params):
    with pytest.raises(RuntimeError):
        changes(script, **params)


def test_the_old_draining_read_still_works_and_does_not_break_cursors(script):
    cursor = changes(script)["cursor"]
    script._enqueue_passive("tempo_changed", {"tempo": 100.0})
    assert script._drain_passive_events()["count"] == 1
    script._enqueue_passive("mute_changed", {"mute": True}, track_index=0)
    result = changes(script, since=cursor)
    assert kinds(result) == ["mute_changed"] and result["dropped"] is True


def test_changes_are_readable_under_a_read_only_policy(script, policy):
    policy({"read_only": True})
    assert changes(script)["events"] == []


# ── MCP tool ─────────────────────────────────────────────────────────────────

def test_the_tool_is_registered_and_known_to_the_script():
    assert "get_changes" in TOOLS and "get_changes" in _load_script_module().SCRIPT_CAPABILITIES


def test_the_tool_sends_the_cursor_only_when_given(fake_conn):
    conn = fake_conn(response={"events": [], "cursor": 4})
    assert json.loads(call("get_changes")) == {"events": [], "cursor": 4}
    call("get_changes", since=4, limit=50)
    assert conn.sent == [("get_changes", {}), ("get_changes", {"since": 4, "limit": 50})]


def test_the_tool_refuses_a_cursor_that_is_not_a_number(fake_conn):
    conn = fake_conn(response={})
    with pytest.raises(ToolError):
        call("get_changes", since="latest")
    assert conn.sent == []
