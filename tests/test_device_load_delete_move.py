"""Devices: loading onto master and return tracks, delete_device, move_device."""
import json
import types

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from tests.fake_live_set import (  # noqa: F401  (live, policy and script_info are fixtures)
    TOOLS, Device, DeviceHolder, Scene, Track, call, device_ids, live, policy, run, script_info)
from tests.test_clip_notes import fake_conn  # noqa: F401  (fixture)
from tests.test_clip_notes import _script_capabilities_available  # noqa: F401  (autouse fixture)
from tests.test_remote_script_bridge import _load_script_module


# ── loading on master and return tracks ───────────────────────────────────────

@pytest.fixture
def browser(live):
    """A browser whose one item loads a device onto the selected track."""
    rs, inst, song = live
    item = types.SimpleNamespace(name="Reverb", is_loadable=True)
    app = types.SimpleNamespace(browser=types.SimpleNamespace(
        load_item=lambda loaded: song.view.selected_track.devices.append(Device("Reverb"))))
    inst.application = lambda: app
    inst._find_browser_item_by_uri = lambda root, uri: item
    return app.browser


@pytest.mark.parametrize("track_type, target", [
    ("return", lambda song: song.return_tracks[0]),
    ("master", lambda song: song.master_track),
])
def test_load_reaches_master_and_return_tracks(live, browser, track_type, target):
    rs, inst, song = live
    result = run(inst, "load_browser_item", track_index=0, track_type=track_type, item_uri="query:fx")
    assert [device.name for device in target(song).devices] == ["Reverb"]
    assert song.tracks[0].devices == []
    assert result["new_devices"] == ["Reverb"] and result["track_type"] == track_type
    assert song.view.selected_track is song.tracks[0]      # the user's selection is put back


def test_load_checks_the_id_against_the_return_track_not_the_regular_one(live, browser):
    rs, inst, song = live
    with pytest.raises(RuntimeError, match="stale_target"):
        run(inst, "load_browser_item", track_index=0, track_type="return", item_uri="query:fx",
            target_id=inst._identity_for(song.tracks[0]))
    assert song.return_tracks[0].devices == []
    run(inst, "load_browser_item", track_index=0, track_type="return", item_uri="query:fx",
        target_id=inst._identity_for(song.return_tracks[0]))
    assert len(song.return_tracks[0].devices) == 1


def test_load_that_lands_on_a_new_track_is_reported_not_called_a_success(live, browser):
    """Live answers an instrument dropped on a return by making a new MIDI track."""
    rs, inst, song = live
    browser.load_item = lambda loaded: song.tracks.append(Track("3-Operator", [Device("Operator")]))
    with pytest.raises(rs.CommandFailure, match="3-Operator") as failure:
        run(inst, "load_browser_item", track_index=0, track_type="return", item_uri="query:synth")
    assert failure.value.code == "loaded_elsewhere"
    assert song.view.selected_track is song.tracks[0]


def test_script_advertises_loading_on_any_track(live):
    rs, inst, song = live
    assert inst._get_script_info()["load_track_types"] == ["track", "return", "master"]


# ── delete_device ─────────────────────────────────────────────────────────────

def test_delete_device_is_off_by_default(live):
    rs, inst, song = live
    track = song.tracks[0]
    track.devices = [Device("EQ"), Device("Comp")]
    with pytest.raises(RuntimeError, match="refuses delete"):
        run(inst, "delete_device", track_index=0, **device_ids(inst, track, [1]))
    assert [device.name for device in track.devices] == ["EQ", "Comp"]


def test_delete_device_removes_the_identified_device(live, policy):
    rs, inst, song = live
    policy({"allow": {"delete": True}, "saved_set_allow": {"delete": True}})
    track = song.tracks[0]
    track.devices = [Device("EQ"), Device("Comp"), Device("Limiter")]
    result = run(inst, "delete_device", track_index=0, **device_ids(inst, track, [1]))
    assert [device.name for device in track.devices] == ["EQ", "Limiter"]
    assert result["deleted"] is True
    assert [device["name"] for device in result["devices"]] == ["EQ", "Limiter"]


def test_delete_device_refuses_a_path_that_now_points_at_another_device(live, policy):
    rs, inst, song = live
    policy({"allow": {"delete": True}, "saved_set_allow": {"delete": True}})
    track = song.tracks[0]
    track.devices = [Device("EQ"), Device("Comp")]
    ids = device_ids(inst, track, [1])
    track.devices.insert(0, Device("Tuner"))
    with pytest.raises(RuntimeError, match="stale_target"):
        run(inst, "delete_device", track_index=0, **ids)
    assert len(track.devices) == 3


def test_delete_device_inside_a_rack_chain(live, policy):
    rs, inst, song = live
    policy({"allow": {"delete": True}, "saved_set_allow": {"delete": True}})
    chain = DeviceHolder("Chain", [Device("Saturator"), Device("Utility")])
    track = song.return_tracks[0]
    track.devices = [Device("Rack", chains=[chain])]
    run(inst, "delete_device", track_index=0, track_type="return", **device_ids(inst, track, [0, 0, 1]))
    assert [device.name for device in chain.devices] == ["Saturator"]
    assert len(track.devices) == 1


def test_delete_device_that_live_did_not_perform_is_an_error(live, policy):
    rs, inst, song = live
    policy({"allow": {"delete": True}, "saved_set_allow": {"delete": True}})
    track = song.tracks[0]
    track.devices = [Device("EQ")]
    track.delete_device = lambda index: None
    with pytest.raises(rs.CommandFailure, match="not observed"):
        run(inst, "delete_device", track_index=0, **device_ids(inst, track, [0]))


# ── move_device ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("source, destination, order", [
    (0, 2, ["B", "C", "A"]),
    (2, 0, ["C", "A", "B"]),
    (0, 1, ["B", "A", "C"]),
    (1, 1, ["A", "B", "C"]),
])
def test_move_device_lands_on_the_requested_index(live, source, destination, order):
    rs, inst, song = live
    track = song.tracks[0]
    track.devices = [Device("A"), Device("B"), Device("C")]
    moved = track.devices[source]
    result = run(inst, "move_device", track_index=0, destination_index=destination,
                 **device_ids(inst, track, [source]))
    assert [device.name for device in track.devices] == order
    assert result["device_path"] == [destination]
    assert result["target_id"] == inst._identity_for(moved)
    assert [device["name"] for device in result["devices"]] == order


def test_move_device_reports_where_live_actually_put_it(live):
    rs, inst, song = live
    track = song.tracks[0]
    track.devices = [Device("Instrument"), Device("Arp"), Device("EQ")]
    song.move_device = lambda device, target, position: 1      # Live keeps a MIDI effect before the instrument
    result = run(inst, "move_device", track_index=0, destination_index=2, **device_ids(inst, track, [1]))
    assert result["device_path"] == [1]
    assert result["requested_index"] == 2 and result["moved_to_requested_index"] is False


def test_move_device_within_a_rack_chain(live):
    rs, inst, song = live
    chain = DeviceHolder("Chain", [Device("Saturator"), Device("Utility")])
    track = song.tracks[0]
    track.devices = [Device("Rack", chains=[chain])]
    result = run(inst, "move_device", track_index=0, destination_index=0, **device_ids(inst, track, [0, 0, 1]))
    assert [device.name for device in chain.devices] == ["Utility", "Saturator"]
    assert result["device_path"] == [0, 0, 0]


@pytest.mark.parametrize("change", [{"destination_index": 3}, {"destination_index": -1},
                                    {"destination_index": True}, {"device_id": "stale"}])
def test_move_device_rejects_bad_requests_before_moving(live, change):
    rs, inst, song = live
    track = song.tracks[0]
    track.devices = [Device("A"), Device("B"), Device("C")]
    params = dict(device_ids(inst, track, [0]), destination_index=1)
    params.update(change)
    with pytest.raises(RuntimeError):
        run(inst, "move_device", track_index=0, **params)
    assert [device.name for device in track.devices] == ["A", "B", "C"]


# ── MCP tools ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", ['delete_device', 'move_device'])
def test_tools_are_registered_and_known_to_the_script(name):
    assert name in TOOLS
    assert name in _load_script_module().SCRIPT_CAPABILITIES


@pytest.mark.parametrize("name, arguments, sent", [
    ("delete_device", {"track_index": 0, "target_id": "t", "device_path": [1], "device_id": "d", "track_type": "master"},
     {"track_index": 0, "track_type": "master", "target_id": "t", "device_path": [1], "device_id": "d"}),
    ("move_device", {"track_index": 2, "target_id": "t", "device_path": [0, 1, 2], "device_id": "d", "destination_index": 0},
     {"track_index": 2, "track_type": "track", "target_id": "t", "device_path": [0, 1, 2], "device_id": "d", "destination_index": 0}),
])
def test_tools_send_exactly_what_was_given(fake_conn, name, arguments, sent):
    conn = fake_conn(response={"ok": True})
    assert json.loads(call(name, **arguments)) == {"ok": True}
    assert conn.sent == [(name, sent)]


@pytest.mark.parametrize("name, arguments", [
    ("move_device", {"track_index": 0, "target_id": "t", "device_path": [0], "device_id": "d"}),
    ("delete_device", {"track_index": 0, "target_id": "t", "device_path": [0]}),
])
def test_bad_arguments_never_reach_live(fake_conn, name, arguments):
    conn = fake_conn(response={})
    with pytest.raises(ToolError):
        call(name, **arguments)
    assert conn.sent == []


def test_load_tool_sends_no_track_type_for_a_regular_track(fake_conn, script_info):
    script_info()
    conn = fake_conn(response={"loaded": True, "new_devices": ["Reverb"]})
    call("load_instrument_or_effect", track_index=2, uri="query:fx")
    assert conn.sent == [("load_browser_item", {"track_index": 2, "item_uri": "query:fx"})]


def test_load_tool_targets_the_master_track(fake_conn, script_info):
    script_info(load_track_types=["track", "return", "master"])
    conn = fake_conn(response={"loaded": True, "new_devices": ["Limiter"]})
    out = call("load_instrument_or_effect", track_index=0, uri="query:fx", track_type="master")
    assert conn.sent == [("load_browser_item", {"track_index": 0, "item_uri": "query:fx", "track_type": "master"})]
    assert "master" in out and "Limiter" in out


def test_load_tool_sends_nothing_to_a_script_that_would_load_on_a_regular_track(fake_conn, script_info):
    """An older script ignores track_type and would load onto regular track 0."""
    script_info()
    conn = fake_conn(response={"loaded": True})
    out = call("load_instrument_or_effect", track_index=0, uri="query:fx", track_type="return")
    assert conn.sent == []
    assert "nothing was sent" in out


def test_load_tool_rejects_an_unknown_track_type(fake_conn, script_info):
    script_info(load_track_types=["track", "return", "master"])
    conn = fake_conn(response={"loaded": True})
    with pytest.raises(ToolError):
        call("load_instrument_or_effect", track_index=0, uri="query:fx", track_type="group")
    assert conn.sent == []
