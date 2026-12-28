"""Offline checks of scripts/smoke_live.py's own logic, against a fake Live."""
import importlib.util
import pathlib

from MCP_Server.remote_script_install import EXPECTED_REMOTE_SCRIPT_VERSION

_SPEC = importlib.util.spec_from_file_location(
    "smoke_live", pathlib.Path(__file__).parent.parent / "scripts" / "smoke_live.py")
smoke_live = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(smoke_live)


class FakeLive:
    def __init__(self, version=EXPECTED_REMOTE_SCRIPT_VERSION, drop_notes=0, allow_delete=False, kept_color=None):
        self.version, self.drop_notes, self.allow_delete = version, drop_notes, allow_delete
        self.kept_color = kept_color
        self.notes, self.sent = [], []
        self.batch_fails = self.silent = self.ignores_scope = self.clips_stay_put = False
        self.flat_automation = self.keeps_old_name = self.old_structure = False
        self.arrangement = None

    def __call__(self, command, params=None):
        params = params or {}
        self.sent.append((command, params))
        if command == "get_script_info":
            return {"script_version": self.version, "capabilities": ["a"]}
        if command == "get_session_info":
            return {"tempo": 120.0, "track_count": 2, "return_track_count": 1}
        if command == "get_tracks_overview":
            return {"tracks": [{}, {}]}
        if command == "get_transport":
            return {"is_playing": False, "tempo": 120.0}
        if command == "get_structure":
            tracks = [{"name": "Bass", "track_index": 0, "track_type": "track", "target_id": "a", "kind": "midi", "color_index": 1}]
            return {"tracks": tracks, "scenes": []} if self.old_structure else {"tracks": tracks, "returns": [], "scenes": []}
        if command == "watch_meters":
            if params["action"] == "start":
                return {"watching": 1, "floor_db": -70.0}
            rows = [] if getattr(self, "deaf", False) else [{"name": "Main", "track_type": "master", "peak_db": None, "below_floor": True}]
            return {"seconds": 0.1, "floor_db": -70.0, "ceiling_db": 6.0, "tracks": rows}
        if command == "get_locators":
            return {"locators": []}
        if command == "get_target_identity":
            return {"target_id": "t1"}
        if command == "edit_structure" and params["action"] == "create_track":
            return {"track_index": 2, "target_id": "t9", "name": params["name"]}
        if command == "edit_structure" and params["action"] == "delete_track":
            if not self.allow_delete:
                raise RuntimeError("Safety policy refuses delete")
            return {"deleted": True}
        if command == "add_notes_to_clip":
            self.notes = params["notes"][self.drop_notes:]
            return {}
        if command == "get_clip_notes":
            return {"notes": self.notes}
        if command == "batch":
            if self.batch_fails:
                return {"ok": False, "completed": 0, "failed_index": 0, "results": []}
            return {"ok": True, "completed": len(params["operations"]), "failed_index": None,
                    "results": [{"index": index, "status": "ok", "result": self(item["command"], item["params"])}
                                for index, item in enumerate(params["operations"])]}
        if command == "get_changes":
            if "since" not in params:
                return {"baseline": True, "events": [], "cursor": 7, "dropped": False}
            events = [] if self.silent else [{"type": "tracks_changed", "near_command": True}]
            return {"baseline": False, "events": events, "cursor": 9, "dropped": False}
        if command == "get_session_snapshot":
            result = {"schema": "x", "scenes": [], "tracks": [], "session": {}}
            return {key: value for key, value in result.items()
                    if key == "schema" or key in params.get("sections", result) or self.ignores_scope}
        if command == "get_notes":
            start, span = params["from_time"], params["time_span"]
            return {"notes": [n for n in self.notes if self.ignores_scope or start <= n["start_time"] < start + span]}
        if command == "edit_arrangement_clip":
            if params["action"] == "create":
                self.arrangement = {"clip_index": 0, "target_id": "c1", "start_time": params["start_time"],
                                    "end_time": params["start_time"] + params["length"]}
            elif params["action"] == "move" and not self.clips_stay_put:
                length = self.arrangement["end_time"] - self.arrangement["start_time"]
                self.arrangement = {"clip_index": 0, "target_id": "c2", "start_time": params["start_time"],
                                    "end_time": params["start_time"] + length}
            return dict(self.arrangement)
        if command == "get_arrangement_clips":
            return {"clips": [dict(self.arrangement)]}
        if command == "set_track_color":
            kept = params["color_index"] if self.kept_color is None else self.kept_color
            return {"color_index": kept, "color": "#ff0000"}
        if command == "write_automation":
            self.ramp = [(point["time"], point["value"]) for point in params["points"]]
            return {"points_written": len(self.ramp)}
        if command == "get_automation":
            (t0, v0), (t1, v1) = self.ramp
            return {"points": [{"time": t, "value": v0 if self.flat_automation else v0 + (v1 - v0) * (t - t0) / (t1 - t0)}
                               for t in params["times"]]}
        if command == "edit_device":
            name = params.get("device_name") if params["action"] == "insert" or self.keeps_old_name else params["name"]
            return {"device_path": [0], "target_id": "d1", "name": name}
        if command == "get_device_properties":
            return {"properties": []}
        raise AssertionError(command)


def _run(live, write):
    smoke = smoke_live.Smoke(live)
    smoke.read_checks()
    if write:
        smoke.write_checks()
    return smoke


def test_read_only_run_sends_no_writes():
    live = FakeLive()
    assert _run(live, write=False).failures == 0
    for command, params in live.sent:
        commands = [item["command"] for item in params["operations"]] if command == "batch" else [command]
        assert all(name.startswith("get_") or name == "watch_meters" for name in commands)       # watching meters changes nothing


def test_the_meter_watch_is_started_and_let_go():
    live = FakeLive()
    assert _run(live, write=False).failures == 0
    assert [params["action"] for command, params in live.sent if command == "watch_meters"] == ["start", "stop"]


def test_a_meter_watch_that_reports_no_track_fails_the_run():
    live = FakeLive()
    live.deaf = True
    assert _run(live, write=False).failures == 1


def test_a_failing_batch_fails_the_run():
    live = FakeLive()
    live.batch_fails = True
    assert _run(live, write=False).failures == 2          # the batch check, and the spec audit that reads in batches


def test_a_script_too_old_for_the_session_builder_fails_the_run():
    live = FakeLive()
    live.old_structure = True
    assert _run(live, write=False).failures == 1


def test_a_snapshot_that_ignores_its_scope_fails_the_run():
    live = FakeLive()
    live.ignores_scope = True
    assert _run(live, write=False).failures == 1


def test_a_ranged_note_read_that_returns_every_note_fails_the_run():
    live = FakeLive()
    _run(live, write=False)
    live.ignores_scope = True
    smoke = smoke_live.Smoke(live)
    smoke.write_checks()
    assert smoke.failures == 1


def test_writes_that_leave_no_trace_in_the_change_feed_fail_the_run():
    live = FakeLive()
    live.silent = True
    assert _run(live, write=True).failures == 1


def test_write_run_creates_and_moves_an_arrangement_clip_on_the_scratch_track():
    live = FakeLive()
    assert _run(live, write=True).failures == 0
    edits = [params for command, params in live.sent if command == "edit_arrangement_clip"]
    assert [e["action"] for e in edits] == ["create", "move"]
    assert all((e["track_index"], e["target_id"]) == (2, "t9") for e in edits)
    assert (edits[1]["clip_index"], edits[1]["clip_id"]) == (0, "c1")


def test_an_arrangement_clip_that_did_not_move_fails_the_run():
    live = FakeLive()
    live.clips_stay_put = True
    assert _run(live, write=True).failures == 1


def test_the_change_feed_is_read_from_the_cursor_taken_before_the_writes():
    live = FakeLive()
    assert _run(live, write=True).failures == 0
    assert ("get_changes", {"since": 7}) in live.sent


def test_version_mismatch_fails():
    assert _run(FakeLive(version="1.0.0"), write=False).failures == 1


def test_write_run_passes_and_refused_delete_is_not_a_failure(capsys):
    assert _run(FakeLive(), write=True).failures == 0
    assert "NOT deleted" in capsys.readouterr().out


def test_dropped_note_fails_the_round_trip():
    assert _run(FakeLive(drop_notes=1), write=True).failures == 1


def test_delete_targets_the_created_track():
    live = FakeLive(allow_delete=True)
    assert _run(live, write=True).failures == 0
    assert live.sent[-1] == ("edit_structure", {"action": "delete_track", "track_index": 2, "target_id": "t9"})


def test_write_run_colours_the_scratch_track_it_created():
    live = FakeLive()
    assert _run(live, write=True).failures == 0
    [colour] = [params for command, params in live.sent if command == "set_track_color"]
    assert (colour["track_index"], colour["target_id"]) == (2, "t9")


def test_colour_that_live_did_not_keep_fails():
    live = FakeLive(kept_color=0)
    assert _run(live, write=True).failures == 1


def test_target_option_chooses_the_live_to_check(monkeypatch):
    """Safer than an environment variable: a misspelt option is an error."""
    seen = {}

    def no_live():
        import os
        seen["target"] = os.environ.get("ABLETON_TARGET")
        raise RuntimeError("stop here")

    monkeypatch.setenv("ABLETON_TARGET", "")     # so the script's own change is undone afterwards
    monkeypatch.setattr(smoke_live.server, "get_ableton_connection", no_live)
    monkeypatch.setattr(smoke_live, "load_target", lambda: type("T", (), {"host": "h", "port": 1, "name": "pc"})())
    assert smoke_live.main(["--target", "pc"]) == 1
    assert seen["target"] == "pc"


def test_automation_that_does_not_read_back_fails_the_run():
    live = FakeLive()
    live.flat_automation = True
    assert _run(live, write=True).failures == 1


def test_a_device_that_was_not_renamed_fails_the_run():
    live = FakeLive()
    live.keeps_old_name = True
    assert _run(live, write=True).failures == 1


def test_write_run_automates_and_builds_on_the_scratch_track_only():
    live = FakeLive()
    _run(live, write=True)
    touched = [(command, params) for command, params in live.sent if command in ("write_automation", "edit_device")]
    assert len(touched) == 3
    assert all((params["track_index"], params["target_id"]) == (2, "t9") for _, params in touched)
