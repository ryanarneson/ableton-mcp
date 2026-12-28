"""batch: several commands in one call, checked together before any runs, one
result per item, stopping at the first failure, with one undo step in Live."""
import json

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from tests.fake_live_set import (  # noqa: F401  (live, policy and script_info are fixtures)
    TOOLS, Device, Track, call, live, policy, run, script_info)
from tests.test_clip_notes import fake_conn  # noqa: F401  (fixture)
from tests.test_clip_notes import _script_capabilities_available  # noqa: F401  (autouse fixture)
from tests.test_remote_script_bridge import _load_script_module


def op(command, **params):
    return {"command": command, "params": params}


def ref(index, field):
    return {"from": index, "field": field}


def colour(inst, song, index, color_index):
    return op("set_track_color", track_index=index, target_id=inst._identity_for(song.tracks[index]),
              color_index=color_index)


def batch(inst, *operations):
    return run(inst, "batch", operations=list(operations))


@pytest.fixture
def steps(live):
    """Count the undo steps Live is asked to open and close."""
    rs, inst, song = live
    counts = {"begin": 0, "end": 0}
    song.begin_undo_step = lambda: counts.__setitem__("begin", counts["begin"] + 1)
    song.end_undo_step = lambda: counts.__setitem__("end", counts["end"] + 1)
    return counts


# ── running ──────────────────────────────────────────────────────────────────

def test_items_run_in_order_and_each_reports_its_own_result(live):
    rs, inst, song = live
    result = batch(inst, colour(inst, song, 0, 2), op("get_structure"), colour(inst, song, 1, 1))
    assert (song.tracks[0].color_index, song.tracks[1].color_index) == (2, 1)
    assert result["ok"] is True and result["completed"] == 3 and result["failed_index"] is None
    assert [(item["index"], item["command"], item["status"]) for item in result["results"]] == [
        (0, "set_track_color", "ok"), (1, "get_structure", "ok"), (2, "set_track_color", "ok")]
    assert result["results"][0]["result"]["color_index"] == 2
    assert [track["name"] for track in result["results"][1]["result"]["tracks"]] == ["Bass", "Keys"]


def test_an_item_can_use_the_result_of_an_earlier_item(live):
    rs, inst, song = live
    song.create_midi_track = lambda index: song.tracks.append(Track("3-MIDI"))
    result = batch(
        inst,
        op("edit_structure", action="create_track", name="Lead"),
        op("set_track_color", track_index=ref(0, "track_index"), target_id=ref(0, "target_id"), color_index=2))
    assert result["ok"] is True
    assert song.tracks[2].name == "Lead" and song.tracks[2].color_index == 2
    assert song.tracks[0].color_index == 0


def test_a_reference_can_reach_into_lists_and_nested_results(live):
    rs, inst, song = live
    result = batch(
        inst, op("get_structure"),
        op("set_track_color", track_index=1, target_id=ref(0, "tracks.1.target_id"), color_index=2))
    assert result["ok"] is True and song.tracks[1].color_index == 2


# ── failure ──────────────────────────────────────────────────────────────────

def test_a_failing_item_stops_the_batch_and_keeps_what_came_before(live):
    rs, inst, song = live
    stale = op("set_track_color", track_index=1, target_id="stale", color_index=2)
    result = batch(inst, colour(inst, song, 0, 2), stale, colour(inst, song, 1, 1))
    assert song.tracks[0].color_index == 2          # kept
    assert song.tracks[1].color_index == 0          # neither the failed nor the skipped write
    assert result["ok"] is False and result["completed"] == 1 and result["failed_index"] == 1
    assert [item["status"] for item in result["results"]] == ["ok", "error", "skipped"]
    assert result["results"][1]["error"]["code"] == "stale_target"
    assert "result" not in result["results"][2]


def test_a_failure_that_shows_up_a_tick_later_also_stops_the_batch(live):
    """Property writes are verified on the next tick; that is where they fail."""
    rs, inst, song = live

    class Stubborn(Track):
        color_index = property(lambda self: 0, lambda self, value: None)     # Live ignores the write

    song.tracks[0] = Stubborn("Bass")
    result = batch(inst, colour(inst, song, 0, 2), colour(inst, song, 1, 1))
    assert [item["status"] for item in result["results"]] == ["error", "skipped"]
    assert result["results"][0]["error"]["code"] == "mutation_failed"


def test_a_reference_to_something_the_earlier_result_lacks_fails_that_item(live):
    rs, inst, song = live
    result = batch(inst, op("get_structure"),
                   op("set_track_color", track_index=0, target_id=ref(0, "tracks.9.target_id"), color_index=2),
                   colour(inst, song, 1, 1))
    assert [item["status"] for item in result["results"]] == ["ok", "error", "skipped"]
    assert "tracks.9.target_id" in result["results"][1]["error"]["message"]
    assert song.tracks[0].color_index == 0 and song.tracks[1].color_index == 0


# ── checked together before anything runs ────────────────────────────────────

BAD_ITEMS = [
    op("no_such_command"),
    op("batch", operations=[]),                               # no nesting
    op("undo"), op("redo"),                                   # they act on Live's history, not on the batch
    op("search_browser", query="x"),                          # runs in the background over many ticks
    {"command": "get_structure"},                             # params missing
    {"command": "get_structure", "params": []},
    {"command": "get_structure", "params": {}, "note": "x"},
    {"params": {}}, "get_structure", None,
    op("set_track_color", track_index=ref(2, "track_index")),  # refers to itself
    op("set_track_color", track_index=ref(5, "track_index")),  # refers forward
    op("set_track_color", track_index=ref(-1, "track_index")),
    op("set_track_color", track_index={"from": 0, "field": 7}),
    op("set_track_color", track_index={"from": True, "field": "track_index"}),
]


@pytest.mark.parametrize("bad", BAD_ITEMS)
def test_one_unusable_item_means_nothing_runs(live, bad):
    rs, inst, song = live
    with pytest.raises(RuntimeError):
        batch(inst, colour(inst, song, 0, 2), op("get_structure"), bad)
    assert song.tracks[0].color_index == 0


def test_an_item_the_safety_policy_refuses_means_nothing_runs(live):
    rs, inst, song = live
    track = song.tracks[0]
    track.devices = [Device("EQ")]
    delete = op("delete_device", track_index=0, target_id=inst._identity_for(track), device_path=[0],
                device_id=inst._identity_for(track.devices[0]))
    with pytest.raises(RuntimeError, match="item 1.*refuses delete"):
        batch(inst, colour(inst, song, 0, 2), delete)
    assert song.tracks[0].color_index == 0 and len(track.devices) == 1


def test_a_structural_delete_is_refused_up_front_too(live):
    rs, inst, song = live
    delete = op("edit_structure", action="delete_track", track_index=1, target_id=inst._identity_for(song.tracks[1]))
    with pytest.raises(RuntimeError, match="item 1.*refuses delete"):
        batch(inst, colour(inst, song, 0, 2), delete)
    assert song.tracks[0].color_index == 0 and len(song.tracks) == 2


@pytest.mark.parametrize("operations", [[], "get_structure", None, [op("get_structure")] * 33])
def test_the_list_itself_is_checked(live, operations):
    rs, inst, song = live
    with pytest.raises(RuntimeError):
        run(inst, "batch", operations=operations)


def test_unknown_batch_fields_are_refused(live):
    rs, inst, song = live
    with pytest.raises(RuntimeError):
        run(inst, "batch", operations=[op("get_structure")], stop_on_error=False)


# ── undo and policy ──────────────────────────────────────────────────────────

def test_a_batch_of_writes_is_one_undo_step(live, steps):
    rs, inst, song = live
    batch(inst, colour(inst, song, 0, 2), colour(inst, song, 1, 1), op("fire_scene", scene_index=0,
          scene_id=inst._identity_for(song.scenes[0])))
    assert steps == {"begin": 1, "end": 1}


def test_a_batch_that_fails_part_way_still_closes_its_undo_step(live, steps):
    rs, inst, song = live
    batch(inst, colour(inst, song, 0, 2), op("set_track_color", track_index=1, target_id="stale", color_index=2))
    assert steps == {"begin": 1, "end": 1}


def test_a_batch_of_reads_opens_no_undo_step(live, steps):
    rs, inst, song = live
    batch(inst, op("get_structure"), op("get_transport"))
    assert steps == {"begin": 0, "end": 0}


def test_a_read_only_policy_allows_a_batch_of_reads_and_refuses_any_write(live, policy):
    rs, inst, song = live
    policy({"read_only": True})
    assert batch(inst, op("get_structure"), op("get_transport"))["ok"] is True
    with pytest.raises(RuntimeError, match="item 1"):
        batch(inst, op("get_structure"), colour(inst, song, 0, 2))
    assert song.tracks[0].color_index == 0


def test_a_cancelled_batch_cleans_up_the_item_it_was_waiting_on(live):
    rs, inst, song = live
    cleaned = []
    inst._cmd_fire_scene = lambda params: rs.DeferredOperation(
        lambda: rs._WAIT_FOR_TICK, lambda failed: cleaned.append(failed))
    operation = inst._execute_command({"type": "batch", "params": {"operations": [op("fire_scene")]}})
    assert operation.poll() is rs._WAIT_FOR_TICK
    operation.close(failed=True)
    assert cleaned == [True]


# ── MCP tool ─────────────────────────────────────────────────────────────────

def test_the_tool_is_registered_and_known_to_the_script():
    assert "batch" in TOOLS and "batch" in _load_script_module().SCRIPT_CAPABILITIES
    assert "operations" in TOOLS["batch"].inputSchema["required"]


def test_the_tool_sends_the_operations_as_given(fake_conn, script_info):
    script_info()
    conn = fake_conn(response={"ok": True, "results": []})
    operations = [op("get_structure"), op("set_track_color", track_index=ref(0, "tracks.0.track_index"), color_index=3)]
    assert json.loads(call("batch", operations=operations)) == {"ok": True, "results": []}
    assert conn.sent == [("batch", {"operations": operations})]


@pytest.mark.parametrize("tool, command", [
    ("set_arrangement_time", "set_current_song_time"),
    ("duplicate_to_arrangement", "duplicate_session_clip_to_arrangement"),
    ("get_remote_script_info", "get_script_info"),
])
def test_tool_names_that_differ_from_script_commands_are_translated(fake_conn, script_info, tool, command):
    script_info()
    conn = fake_conn(response={"ok": True})
    call("batch", operations=[op(tool, time=4.0)])
    assert conn.sent[0][1]["operations"] == [op(command, time=4.0)]


@pytest.mark.parametrize("tool", ["load_drum_kit", "record_audio", "analyze_audio_file", "preview_midi_transform"])
def test_tools_that_are_not_single_live_commands_are_refused_by_name(fake_conn, script_info, tool):
    script_info()
    conn = fake_conn(response={"ok": True})
    with pytest.raises(ToolError, match=tool):
        call("batch", operations=[op("get_structure"), op(tool)])
    assert conn.sent == []


def test_an_audio_import_in_a_batch_gets_the_same_path_check(fake_conn, script_info):
    script_info(platform="win32")
    conn = fake_conn(response={"ok": True})
    with pytest.raises(ToolError, match="machine running Live"):
        call("batch", operations=[op("create_audio_clip", track_index=0, clip_index=0, path="/mnt/c/a.wav")])
    assert conn.sent == []


def test_a_batch_is_given_time_to_finish():
    from MCP_Server.server import AbletonConnection
    from tests.test_connection import ResponseSocket, response_bytes

    sock = ResponseSocket([response_bytes({"ok": True})])
    AbletonConnection("localhost", 9877, sock=sock).send_command("batch", {"operations": []})
    assert sock.timeout == 65.0


def test_the_script_gives_a_batch_the_long_deadline(live, monkeypatch):
    rs, inst, song = live
    assert rs.command_timeout({"type": "batch"}) == rs.LONG_COMMAND_TIMEOUT
    assert rs.command_timeout({"type": "get_structure"}) == rs.COMMAND_TIMEOUT
