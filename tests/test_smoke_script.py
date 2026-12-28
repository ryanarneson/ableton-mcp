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
            return {"is_playing": False}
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
        if command == "set_track_color":
            kept = params["color_index"] if self.kept_color is None else self.kept_color
            return {"color_index": kept, "color": "#ff0000"}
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
    assert all(command.startswith("get_") for command, _ in live.sent)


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
