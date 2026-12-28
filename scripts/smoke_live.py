#!/usr/bin/env python3
"""Smoke test against a real, running Ableton Live. Run by hand; not part of pytest.

    uv run python scripts/smoke_live.py            # read-only checks
    uv run python scripts/smoke_live.py --write    # also create a scratch track
    uv run python scripts/smoke_live.py --target pc    # the Live on another machine

--write appends one MIDI track named "MCP smoke test", writes three notes into
it, reads them back and sets the track's colour. It then tries to delete the track; deletion is off by
default in the safety policy (docs/integration-safety.md), so the track is
usually left behind for you to delete. Use an empty or throwaway set.

Honours ABLETON_TARGET (targets.json) and ABLETON_HOST / ABLETON_PORT, so it
also covers "Live on the other machine". Exits 0 when every check passes, 1 otherwise.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir))

from MCP_Server import server  # noqa: E402
from MCP_Server.remote_script_install import EXPECTED_REMOTE_SCRIPT_VERSION  # noqa: E402
from MCP_Server.targets import load_target  # noqa: E402

SCRATCH_NAME = "MCP smoke test"
SCRATCH_NOTES = [
    {"pitch": 60, "start_time": 0.0, "duration": 0.5, "velocity": 100},
    {"pitch": 64, "start_time": 1.0, "duration": 0.5, "velocity": 90},
    {"pitch": 67, "start_time": 2.0, "duration": 0.5, "velocity": 80},
]


class Smoke:
    def __init__(self, send):
        self.send = send
        self.failures = 0

    def check(self, label, fn):
        """Run one check. fn returns a short detail string, or raises."""
        try:
            detail = fn()
        except Exception as error:  # report every failure, keep going
            self.failures += 1
            print(f"FAIL  {label}: {error}")
            return None
        print(f"ok    {label}{': ' + detail if detail else ''}")
        return detail

    # ── read-only ────────────────────────────────────────────────────────────
    def read_checks(self):
        def script_version():
            info = self.send("get_script_info")
            version = info.get("script_version")
            if version != EXPECTED_REMOTE_SCRIPT_VERSION:
                raise RuntimeError(
                    f"Live has Remote Script {version}, this checkout expects "
                    f"{EXPECTED_REMOTE_SCRIPT_VERSION}; reinstall it and restart Live")
            return f"{version}, {len(info.get('capabilities') or [])} capabilities"

        def session():
            info = self.send("get_session_info")
            return (f"{info['tempo']} BPM, {info['track_count']} tracks, "
                    f"{info['return_track_count']} returns")

        def overview():
            result = self.send("get_tracks_overview", {"limit": 8})
            return f"{len(result.get('tracks') or [])} tracks listed"

        def transport():
            result = self.send("get_transport", {})
            if not isinstance(result, dict) or not result:
                raise RuntimeError("empty transport response")
            return ""

        def identity():
            record = self.send("get_target_identity", {"track_index": 0, "track_type": "master"})
            if not record.get("target_id"):
                raise RuntimeError("no target_id for the master track")
            return ""

        def batch_of_reads():
            result = self.send("batch", {"operations": [
                {"command": "get_transport", "params": {}},
                {"command": "get_target_identity", "params": {"track_index": 0, "track_type": "master"}}]})
            if not result.get("ok") or result.get("completed") != 2:
                raise RuntimeError(f"batch stopped at item {result.get('failed_index')}: {result.get('results')}")
            return "2 reads in one call"

        def scoped_snapshot():
            result = self.send("get_session_snapshot", {
                "include_notes": False, "include_params": False, "sections": ["scenes"]})
            if "scenes" not in result or "tracks" in result or "session" in result:
                raise RuntimeError(f"asked for scenes only, got {sorted(result)}")
            return f"{len(result['scenes'])} scenes, nothing else"

        def change_cursor():
            result = self.send("get_changes", {})
            self.cursor = result["cursor"]
            return f"cursor {self.cursor}"

        def meter_watch():
            # Nothing plays, so nothing is heard: this checks that the main
            # track's meters can be watched and let go again.
            self.send("watch_meters", {"action": "start", "tracks": [{"track_type": "master"}]})
            result = self.send("watch_meters", {"action": "stop"})
            if len(result["tracks"]) != 1:
                raise RuntimeError(f"watched the main track, got {len(result['tracks'])} tracks back")
            return f"main track watched for {result['seconds']} s, range {result['floor_db']:g} to {result['ceiling_db']:g} dBFS"

        def spec_audit():
            # Read-only: an empty spec compared with the open set. Exercises
            # the batched reads the session builder is made of.
            from MCP_Server import session_builder
            report = session_builder.audit(session_builder.parse_spec({"name": "smoke", "tracks": []}), self.send)
            if not report["complete"]:
                raise RuntimeError(f"an empty spec should match any set: {report['differences']}")
            return f"{len(report['not_in_spec'])} tracks read for an audit"

        self.check("Remote Script version matches", script_version)
        self.check("session info", session)
        self.check("tracks overview", overview)
        self.check("transport", transport)
        self.check("target identity", identity)
        self.check("batch of two reads", batch_of_reads)
        self.check("snapshot narrowed to one section", scoped_snapshot)
        self.check("session spec audit", spec_audit)
        self.check("meter watch", meter_watch)
        self.check("change feed cursor", change_cursor)

    # ── through the MCP tool layer ───────────────────────────────────────────
    def tool_layer_checks(self):
        """The checks above send raw commands; these go through the tools a client calls."""
        import asyncio
        import json

        def call(name, **arguments):
            content = asyncio.run(server.mcp.call_tool(name, arguments))
            blocks = content[0] if isinstance(content, tuple) else content
            return blocks[0].text

        def registered():
            names = {tool.name for tool in asyncio.run(server.mcp.list_tools())}
            missing = {"get_session_info", "get_mixer_state", "edit_structure", "set_track_mixer"} - names
            if missing:
                raise RuntimeError(f"tools not registered: {sorted(missing)}")
            return f"{len(names)} tools"

        def typed_read():
            mixer = json.loads(call("get_mixer_state", track_type="master"))
            if not mixer.get("target_id"):
                raise RuntimeError("no target_id in the master mixer state")
            return ""

        self.check("MCP tools registered", registered)
        self.check("typed tool read (master mixer)", typed_read)

    # ── write ────────────────────────────────────────────────────────────────
    def write_checks(self):
        created = {}

        def create():
            record = self.send("edit_structure", {
                "action": "create_track", "kind": "midi",
                "name": SCRATCH_NAME, "clip_length": 4.0})
            if record.get("name") != SCRATCH_NAME:
                raise RuntimeError(f"track name came back as {record.get('name')!r}")
            created.update(record)
            return f"track index {record['track_index']}"

        def notes_round_trip():
            index = created["track_index"]
            self.send("add_notes_to_clip", {
                "track_index": index, "clip_index": 0, "notes": SCRATCH_NOTES})
            kept = self.send("get_clip_notes", {"track_index": index, "clip_index": 0})["notes"]
            sent = sorted((n["pitch"], n["start_time"]) for n in SCRATCH_NOTES)
            got = sorted((n["pitch"], n["start_time"]) for n in kept)
            if got != sent:
                raise RuntimeError(f"sent {sent}, Live kept {got}")
            return f"{len(kept)} notes read back"

        def ranged_notes():
            # Only the middle scratch note starts in beats [1, 2).
            notes = self.send("get_notes", {
                "track_index": created["track_index"], "location": "session", "clip_index": 0,
                "from_time": 1.0, "time_span": 1.0})["notes"]
            if [n["start_time"] for n in notes] != [1.0]:
                raise RuntimeError(f"asked for beats 1-2, got notes at {[n['start_time'] for n in notes]}")
            return "1 of 3 notes"

        def changes():
            result = self.send("get_changes", {"since": self.cursor})
            events = result.get("events") or []
            if not events:
                raise RuntimeError("the writes above left nothing in the change feed")
            kinds = sorted({event["type"] for event in events})
            return f"{len(events)} events since cursor {self.cursor}: {', '.join(kinds)}"

        def arrangement_clip():
            address = {"track_index": created["track_index"], "target_id": created["target_id"]}
            made = self.send("edit_arrangement_clip", dict(address, action="create", start_time=8.0, length=4.0))
            self.send("edit_arrangement_clip", dict(
                address, action="move", clip_index=made["clip_index"], clip_id=made["target_id"], start_time=16.0))
            clips = self.send("get_arrangement_clips", {"track_index": created["track_index"]})["clips"]
            spans = [(clip["start_time"], clip["end_time"]) for clip in clips]
            if spans != [(16.0, 20.0)]:
                raise RuntimeError(f"created at beats 8-12 and moved to 16, Live has {spans}")
            return "created at beat 8, moved to 16"

        def automation():
            address = {"track_index": created["track_index"], "target_id": created["target_id"]}
            self.send("write_automation", dict(
                address, location="session", clip_index=0, mixer_parameter="panning",
                points=[{"time": 0.0, "value": -1.0}, {"time": 2.0, "value": 1.0}]))
            points = self.send("get_automation", {
                "track_index": created["track_index"], "location": "session", "clip_index": 0,
                "mixer_parameter": "panning", "times": [1.0]})["points"]
            if abs(points[0]["value"]) > 0.01:
                raise RuntimeError(f"a pan ramp from left to right should be centred halfway, Live has {points[0]['value']}")
            return "pan ramp written to the scratch clip, centred halfway"

        def device():
            address = {"track_index": created["track_index"], "target_id": created["target_id"]}
            made = self.send("edit_device", dict(address, action="insert", device_name="Utility"))
            named = self.send("edit_device", dict(
                address, action="rename", name="MCP smoke", device_path=made["device_path"], device_id=made["target_id"]))
            if named.get("name") != "MCP smoke":
                raise RuntimeError(f"renamed the new Utility to 'MCP smoke', Live has {named.get('name')!r}")
            self.send("get_device_properties", {"track_index": created["track_index"], "device_path": made["device_path"]})
            return "Utility inserted and renamed"

        def colour():
            wanted = 13
            record = self.send("set_track_color", {
                "track_index": created["track_index"], "target_id": created["target_id"],
                "color_index": wanted})
            if record.get("color_index") != wanted:
                raise RuntimeError(f"asked for palette colour {wanted}, Live kept {record.get('color_index')}")
            return f"palette {wanted} = {record.get('color')}"

        def cleanup():
            try:
                self.send("edit_structure", {
                    "action": "delete_track",
                    "track_index": created["track_index"],
                    "target_id": created["target_id"]})
            except Exception as error:
                # Refusal is the default policy, not a failure of the fork.
                return (f"NOT deleted ({error}); delete track "
                        f"'{SCRATCH_NAME}' in Live by hand")
            return "scratch track deleted"

        if self.check("create scratch MIDI track with a clip", create) is None:
            return
        self.check("write notes and read them back", notes_round_trip)
        self.check("read only the notes in beats 1-2", ranged_notes)
        self.check("create and move an arrangement clip", arrangement_clip)
        self.check("write clip automation and read it back", automation)
        self.check("insert and rename a device", device)
        self.check("set the scratch track's colour", colour)
        if getattr(self, "cursor", None) is not None:
            self.check("change feed saw the writes", changes)
        self.check("clean up", cleanup)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--write", action="store_true",
                        help="also create a scratch track and round-trip notes")
    parser.add_argument("--target", metavar="NAME",
                        help="check the Live named in targets.json (same as ABLETON_TARGET=NAME)")
    args = parser.parse_args(argv)
    if args.target:
        os.environ["ABLETON_TARGET"] = args.target

    logging.getLogger().setLevel(logging.WARNING)  # the server logs every command at INFO
    try:
        target = load_target()
        print(f"Live at {target.host}:{target.port} (target '{target.name}')")
        connection = server.get_ableton_connection()
    except Exception as error:
        print(f"FAIL  connect: {error}")
        return 1

    smoke = Smoke(connection.send_command)
    smoke.read_checks()
    smoke.tool_layer_checks()
    if args.write:
        smoke.write_checks()
    connection.disconnect()

    print("PASSED" if not smoke.failures else f"FAILED ({smoke.failures} check(s))")
    return 1 if smoke.failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
