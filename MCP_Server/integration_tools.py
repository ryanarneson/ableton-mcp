"""Guarded tools: typed parameters, explicit registration, capability-gated.

Each tool maps one-to-one onto a Remote Script command of the same name. The
Remote Script stays the authority on validation; the signatures here exist so
the client sees real parameter names and types instead of one free-form dict.
A parameter left as None is not sent, so the script's own defaults apply.
"""
import asyncio
import json
from typing import Annotated, Any, Literal, Optional, Union

from mcp.server.fastmcp.exceptions import ToolError
from pydantic import Field

TrackType = Literal["track", "return", "master"]
ClipLocation = Literal["session", "arrangement"]
BrowserCategory = Literal[
    "instruments", "sounds", "drums", "audio_effects", "midi_effects",
    "plugins", "packs", "samples", "max_for_live", "user_library"]
StructureAction = Literal[
    "create_track", "create_scene", "duplicate_track", "duplicate_scene",
    "duplicate_clip", "delete_track", "delete_scene", "delete_clip",
    "rename_track", "rename_scene", "rename_clip"]

ArrangementClipAction = Literal["create", "add_notes", "move", "trim", "split", "delete"]

# Shared parameter types. The description travels into each tool's schema.
TrackIndex = Annotated[int, Field(description="Index within the chosen track_type list (0-based).")]
RegularTrackIndex = Annotated[int, Field(description="Index of a regular track (0-based).")]
TrackKind = Annotated[TrackType, Field(description="Which list track_index points into.")]
TargetId = Annotated[str, Field(description=(
    "The track's target_id from a read tool (get_target_identity, get_structure, "
    "get_mixer_state, ...). Proves the track is still the one you read; re-read after a stale-target error."))]
ExpectedTrackName = Annotated[Optional[str], Field(description="Optional extra check: fail if the track's name is not exactly this.")]
DevicePath = Annotated[list[int], Field(description=(
    "Path to the device: alternating device and chain indices, odd length, at most 9. "
    "[0] is the first device on the track; [0, 1, 2] is device 2 inside chain 1 of rack 0."))]
DeviceId = Annotated[str, Field(description="The device's target_id from get_device_chain or get_rack.")]
ExpectedClass = Annotated[Optional[str], Field(description="Optional extra check: fail if the device's class_name is not exactly this.")]

DESCRIPTIONS = {
    "get_transport": "Read transport and runtime-supported song settings. Unsupported properties return null with an explanation. No version assumption.",
    "set_song_settings": "Validated song settings. Every property given is preflighted before any is written. Loop/warp and recording writes are excluded. Give at least one setting.",
    "jump_to_cue": "Seek to an identified locator while stopped. Refuses stale identities; verifies the playhead after a tick.",
    "stop_all_clips": "Request stopping all clips. Returns stop_requested, without claiming quantized stops have completed.",
    "get_tracks_overview": "Compact bounded track summary preserving group-track arm safety. Counts indicate truncation.",
    "check_arrangement_sync": "Read-only bounded beat-grid/gap/overlap check across Arrangement clips. Yields between tracks; in_sync is null if inspection is incomplete. Never moves notes or clips.",
    "search_browser": "Bounded yielding browser search. Returns the truncation reason and unavailable categories; does not load anything. A large library can hit the time limit before finding a match: narrow with category, or browse with get_browser_items_at_path.",
    "get_notes": "Read bounded notes and stable note IDs from an explicitly addressed MIDI clip. Returns the clip's target_id for guarded edits. Give from_time/time_span (beats) or from_pitch/pitch_span to read only the notes that start in that range, which is much smaller on a long clip. Requires extended host API.",
    "get_changes": "What changed in the Live set since you last looked, so you need not re-read everything. Call once without since to get a cursor; later calls with since=<cursor> return the events after it (tempo, playback, tracks added or removed, track name/mute/solo/arm/volume/pan/devices, clips added, removed, renamed or edited) and a new cursor. Events carry indices as they were at the time, and near_command=true when they happened during a write made through these tools or within half a second after it (a hint that the change was yours, not the user's). Repeated moves of one control are merged into its latest value. dropped=true means older events were lost and a full re-read is needed. Reading does not consume events.",
    "modify_notes": "Modify notes in place by note_id, preserving extended metadata. All edits preflight before any is applied; stale IDs and unsupported hosts fail closed. Never replaces clips or envelopes.",
    "get_device_chain": "Read bounded nested devices/parameters/rack chains and identities. Paths alternate device/chain indices; use the returned IDs for writes.",
    "set_device_parameter_value": "Guarded parameter write. Give exactly one of value or display_value. Discovery/conversion never changes parameters; ambiguous display mappings fail.",
    "get_rack": "Read a rack and its bounded nested chains/parameters.",
    "set_rack_chain": "Guarded rack chain controls: mute, solo, volume, panning. Give at least one.",
    "get_simpler": "Read supported Simpler controls. Other device classes are rejected.",
    "edit_simpler": "Guarded Simpler control edit. Give at least one of voices, retrigger, playback_mode. Sample replacement/warp editing is deferred.",
    "get_structure": "Read bounded tracks/scenes with stable target IDs. Read slot/clip identities using get_target_identity.",
    "edit_arrangement_clip": (
        "Edit clips on the Arrangement timeline of one regular track, chosen by action. All times are beats from "
        "the start of the song. Every action needs track_index and the track's target_id; every action except "
        "create also needs clip_index and clip_id (the clip's target_id) from get_arrangement_clips. "
        "create: a new empty, unlooped MIDI clip at start_time lasting length beats, optionally with name and "
        "notes (note start_time counts from the clip's start). add_notes: add notes to an existing MIDI clip. "
        "move: put the clip at start_time. trim: set start_time and/or end_time; what stays keeps its place in the "
        "song, and a start can be moved earlier only to reveal content cut before. split: cut in two at time. "
        "delete: remove the clip (disabled by default in the safety policy). "
        "Nothing is ever placed on top of another clip: if the beats are not free the call fails with "
        "would_overwrite and names what is there. move, a trim of the start and the right half of a split return a "
        "new clip_index and target_id, and indices of later clips on the track can shift, so read the result. "
        "trim and split work on unlooped MIDI clips only; move and delete also work on audio clips."),
    "edit_structure": "Guarded structural edit, chosen by action. Track actions need track_index and target_id; scene actions need scene_index and scene_id; clip actions need the track fields plus clip_index and clip_id. duplicate_clip also needs destination_index and destination_slot_id for an empty slot. create_track and create_scene append only; create_track with kind return adds a return track (track_type return in the result). Deletion is disabled by default in the safety policy. No arbitrary LOM properties.",
    "get_track_routing": "Read current/available audio or MIDI routing names. Unsupported routes are reported explicitly.",
    "set_track_routing": "Guarded routing edit using exact available names from get_track_routing. Change a type and its dependent channel in separate calls with a read in between; unsafe compound requests fail before any write.",
    "get_mixer_state": "Read one track/return/master mixer and its target_id. Pan and dB displays are separate; silence is JSON null plus silence=true.",
    "fire_scene": "Launch a scene, identified by scene_index and scene_id from get_structure. Launch follows Live's quantization, so the result is fire_requested, not proof that clips are playing yet.",
    "undo": "Undo the last step in Live's undo history. That history is shared: the last step may be an edit the user made by hand, not one made through these tools, and Live does not say which. Fails when there is nothing to undo. Re-read anything you rely on afterwards; target IDs of undone objects go stale.",
    "redo": "Redo the step most recently undone in Live's undo history, whoever undid it (these tools or the user). Fails when there is nothing to redo.",
    "delete_device": "Delete one device from a track, return, master or rack chain, identified by device_path and device_id from get_device_chain. Disabled by default in the safety policy. Returns the devices left in that chain with their new paths.",
    "move_device": "Reorder a device within its own chain (track, return, master or one rack chain). destination_index is the index the device should end up at. Returns where Live actually put it (Live keeps MIDI effects before the instrument and audio effects after) and the chain's new order; paths of the other devices change, IDs do not.",
    "set_track_color": "Set a track's colour. Give exactly one of color ('#RRGGBB') or color_index (0..69, Live's palette). Live snaps RGB to its nearest palette colour; the result reports the colour kept.",
    "capture_midi": "Capture MIDI: turn what was just played on armed or input-monitored MIDI tracks into a clip, as Live's Capture MIDI button does. Fails when Live has nothing to capture. Returns the new clips; in an empty set Live also sets the tempo.",
    "batch": (
        "Run up to 32 commands in one call. operations is a list of {command, params}; command is a tool name "
        "and params are that tool's arguments. Every item is checked first (known command, shape, safety policy, "
        "references) and nothing runs if any check fails. Items then run in order: the first failure stops the "
        "batch, earlier items stay applied, later ones are skipped, and each item reports ok, error or skipped "
        "with its own result. A parameter can take a value from an earlier item's result: write "
        "{\"from\": 0, \"field\": \"target_id\"} (dotted paths such as tracks.2.target_id work). All writes of one "
        "batch are a single undo step in Live. Results are the raw command results, not the formatted text some "
        "tools return. Not available in a batch: batch, undo, redo, search_browser, check_arrangement_sync, "
        "load_drum_kit, and the audio recording and analysis tools."),
    "set_track_mixer": "Guarded mixer edit. Give volume (parameter units) or volume_db, not both. Every field is preflighted; failures report rollback status.",
}


# Tools whose name differs from the Remote Script command they send.
BATCH_COMMAND_FOR_TOOL = {
    "set_arrangement_time": "set_current_song_time",
    "duplicate_to_arrangement": "duplicate_session_clip_to_arrangement",
    "get_remote_script_info": "get_script_info",
}
# Tools that are several commands, or that never talk to Live.
NOT_ONE_LIVE_COMMAND = frozenset((
    "load_drum_kit", "record_audio", "analyze_audio", "analyze_audio_file", "preview_midi_transform"))


def _forbid_unknown_arguments(mcp, name: str) -> None:
    """Make a misspelt or outdated argument an error instead of dropping it.

    FastMCP ignores arguments a tool does not declare. For these tools that
    would turn e.g. the old {"params": {"track_index": 3}} shape into a silent
    read of track 0. FastMCP has no public switch for this, so the argument
    model is tightened directly; tests/test_typed_guarded_tools.py fails if a
    FastMCP upgrade stops this from working.
    """
    registered = mcp._tool_manager.get_tool(name)
    model = registered.fn_metadata.arg_model
    model.model_config["extra"] = "forbid"
    model.model_rebuild(force=True)
    registered.parameters["additionalProperties"] = False


def register_tools(mcp, get_connection):
    async def send(command: str, **fields: Any) -> str:
        from .script_handshake import require_capability
        # Ensure initial connection/handshake before checking advertised support.
        connection = get_connection()
        missing = require_capability(command)
        if missing:
            raise ToolError(missing)
        params = {key: value for key, value in fields.items() if value is not None}
        try:
            # Socket IO may wait for several host ticks; keep the event loop free.
            result = await asyncio.to_thread(connection.send_command, command, params)
            return json.dumps(result, allow_nan=False)
        except Exception as error:
            raise ToolError(str(error)) from error

    def tool(function):
        """Register under the function's own name, with its DESCRIPTIONS entry."""
        name = function.__name__
        mcp.tool(name=name, description=DESCRIPTIONS[name])(function)
        _forbid_unknown_arguments(mcp, name)
        return function

    # ── transport and song ───────────────────────────────────────────────────
    @tool
    async def get_transport() -> str:
        return await send("get_transport")

    @tool
    async def set_song_settings(
        tempo: Annotated[Optional[float], Field(description="BPM, 20..999.")] = None,
        signature_numerator: Annotated[Optional[int], Field(description="1..99.")] = None,
        signature_denominator: Annotated[Optional[Literal[1, 2, 4, 8, 16]], Field(description="1, 2, 4, 8 or 16.")] = None,
        metronome: Optional[bool] = None,
        overdub: Optional[bool] = None,
        arrangement_overdub: Optional[bool] = None,
        scale_mode: Optional[bool] = None,
        groove_amount: Annotated[Optional[float], Field(description="0..1.31.")] = None,
        swing_amount: Annotated[Optional[float], Field(description="0..1.")] = None,
        root_note: Annotated[Optional[int], Field(description="0..11, where 0 is C.")] = None,
    ) -> str:
        return await send(
            "set_song_settings", tempo=tempo, signature_numerator=signature_numerator,
            signature_denominator=signature_denominator, metronome=metronome, overdub=overdub,
            arrangement_overdub=arrangement_overdub, scale_mode=scale_mode,
            groove_amount=groove_amount, swing_amount=swing_amount, root_note=root_note)

    @tool
    async def jump_to_cue(
        cue_index: Annotated[int, Field(description="Locator index from get_locators.")],
        cue_id: Annotated[str, Field(description="That locator's identity from get_locators.")],
    ) -> str:
        return await send("jump_to_cue", cue_index=cue_index, cue_id=cue_id)

    @tool
    async def stop_all_clips() -> str:
        return await send("stop_all_clips")

    @tool
    async def fire_scene(
        scene_index: Annotated[int, Field(description="Scene index from get_structure (0-based).")],
        scene_id: Annotated[str, Field(description="That scene's target_id from get_structure.")],
    ) -> str:
        return await send("fire_scene", scene_index=scene_index, scene_id=scene_id)

    @tool
    async def undo() -> str:
        return await send("undo")

    @tool
    async def redo() -> str:
        return await send("redo")

    @tool
    async def capture_midi(
        destination: Annotated[Optional[Literal["auto", "session", "arrangement"]], Field(
            description="Where the captured clip goes (default auto: the view Live is showing).")] = None,
    ) -> str:
        return await send("capture_midi", destination=destination)

    @tool
    async def batch(
        operations: Annotated[list[dict[str, Any]], Field(min_length=1, max_length=32, description=(
            "The commands to run, in order. Each is {\"command\": <tool name>, \"params\": {<its arguments>}}."))],
    ) -> str:
        prepared = []
        for index, item in enumerate(operations):
            command = item.get("command") if isinstance(item, dict) else None
            if command in NOT_ONE_LIVE_COMMAND:
                raise ToolError(f"Item {index}: {command} is not a single Live command and cannot run in a batch; "
                                "nothing was sent.")
            if command == "create_audio_clip" and isinstance(item.get("params"), dict):
                from .server import _check_path_for_live_machine
                path = item["params"].get("path")
                if isinstance(path, str):
                    try:
                        _check_path_for_live_machine(path)
                    except ValueError as error:
                        raise ToolError(f"Item {index}: {error}") from error
            if command in BATCH_COMMAND_FOR_TOOL:
                item = dict(item, command=BATCH_COMMAND_FOR_TOOL[command])
            prepared.append(item)
        return await send("batch", operations=prepared)

    # ── overviews and search ─────────────────────────────────────────────────
    @tool
    async def get_tracks_overview(
        limit: Annotated[Optional[int], Field(description="How many tracks to list, 1..128 (default 128).")] = None,
    ) -> str:
        return await send("get_tracks_overview", limit=limit)

    @tool
    async def check_arrangement_sync(
        bar_beats: Annotated[Optional[float], Field(description="Beats per bar to check against, > 0 and at most 128 (default 4).")] = None,
    ) -> str:
        return await send("check_arrangement_sync", bar_beats=bar_beats)

    @tool
    async def search_browser(
        query: Annotated[str, Field(description="Text to look for in item names, 1..256 characters.")],
        category: Annotated[Optional[BrowserCategory], Field(description="Search only this browser section (default: all).")] = None,
        max_results: Annotated[Optional[int], Field(description="1..100 (default 20).")] = None,
        max_nodes: Annotated[Optional[int], Field(description="Browser items to visit at most, 1..1500 (default 1500).")] = None,
        max_depth: Annotated[Optional[int], Field(description="Folder depth, 0..12 (default 12).")] = None,
        max_ms: Annotated[Optional[float], Field(description="Time budget in milliseconds, 10..5000 (default 2000).")] = None,
    ) -> str:
        return await send("search_browser", query=query, category=category, max_results=max_results,
                          max_nodes=max_nodes, max_depth=max_depth, max_ms=max_ms)

    @tool
    async def get_structure(
        limit: Annotated[Optional[int], Field(description="How many tracks and scenes to list, 1..128 (default 128).")] = None,
    ) -> str:
        return await send("get_structure", limit=limit)

    # ── notes ────────────────────────────────────────────────────────────────
    @tool
    async def get_notes(
        track_index: RegularTrackIndex,
        location: Annotated[ClipLocation, Field(description="Session slot or Arrangement clip.")],
        clip_index: Annotated[int, Field(description="Slot index (session) or index into the track's arrangement clips.")],
        from_time: Annotated[Optional[float], Field(description="Only notes starting at or after this beat (default: the clip's start).")] = None,
        time_span: Annotated[Optional[float], Field(description="Length of the time range in beats, > 0 (default: to the end).")] = None,
        from_pitch: Annotated[Optional[int], Field(description="Lowest MIDI pitch to include, 0..127 (default 0).")] = None,
        pitch_span: Annotated[Optional[int], Field(description="How many pitches upward from from_pitch (default: up to 127).")] = None,
    ) -> str:
        return await send("get_notes", track_index=track_index, location=location, clip_index=clip_index,
                          from_time=from_time, time_span=time_span, from_pitch=from_pitch, pitch_span=pitch_span)

    @tool
    async def get_changes(
        since: Annotated[Optional[int], Field(description="The cursor from your previous get_changes call. Omit on the first call.")] = None,
        limit: Annotated[Optional[int], Field(description="Most events to return, 1..500 (default 200); more=true means call again.")] = None,
    ) -> str:
        return await send("get_changes", since=since, limit=limit)

    @tool
    async def modify_notes(
        track_index: RegularTrackIndex,
        target_id: TargetId,
        location: Annotated[ClipLocation, Field(description="Session slot or Arrangement clip.")],
        clip_index: Annotated[int, Field(description="Slot index (session) or index into the track's arrangement clips.")],
        clip_id: Annotated[str, Field(description="The clip's target_id from get_notes.")],
        notes: Annotated[list[dict[str, Any]], Field(description=(
            "1..10000 edits. Each is {note_id, ...changed fields}: pitch, start_time, duration, "
            "velocity, mute, probability, velocity_deviation, release_velocity."))],
        expected_track_name: ExpectedTrackName = None,
    ) -> str:
        return await send("modify_notes", track_index=track_index, target_id=target_id, location=location,
                          clip_index=clip_index, clip_id=clip_id, notes=notes,
                          expected_track_name=expected_track_name)

    # ── devices ──────────────────────────────────────────────────────────────
    @tool
    async def get_device_chain(track_index: TrackIndex = 0, track_type: TrackKind = "track") -> str:
        return await send("get_device_chain", track_index=track_index, track_type=track_type)

    @tool
    async def set_device_parameter_value(
        track_index: TrackIndex,
        target_id: TargetId,
        device_path: DevicePath,
        device_id: DeviceId,
        parameter_index: Annotated[int, Field(description="Index into the device's parameter list.")],
        parameter_id: Annotated[str, Field(description="The parameter's identity from get_device_chain or get_rack.")],
        value: Annotated[Optional[float], Field(description="Raw value within the parameter's min..max.")] = None,
        display_value: Annotated[Optional[str], Field(description="A value with units as Live shows it, e.g. '1 kHz', '250 ms', '-6 dB'.")] = None,
        track_type: TrackKind = "track",
        expected_track_name: ExpectedTrackName = None,
        expected_class: ExpectedClass = None,
    ) -> str:
        return await send(
            "set_device_parameter_value", track_index=track_index, track_type=track_type,
            target_id=target_id, device_path=device_path, device_id=device_id,
            parameter_index=parameter_index, parameter_id=parameter_id, value=value,
            display_value=display_value, expected_track_name=expected_track_name,
            expected_class=expected_class)

    @tool
    async def get_rack(device_path: DevicePath, track_index: TrackIndex = 0, track_type: TrackKind = "track") -> str:
        return await send("get_rack", track_index=track_index, track_type=track_type, device_path=device_path)

    @tool
    async def set_rack_chain(
        track_index: TrackIndex,
        target_id: TargetId,
        device_path: DevicePath,
        device_id: DeviceId,
        chain_index: Annotated[int, Field(description="Index of the chain within the rack.")],
        chain_id: Annotated[str, Field(description="The chain's identity from get_rack or get_device_chain.")],
        mute: Optional[bool] = None,
        solo: Optional[bool] = None,
        volume: Annotated[Optional[float], Field(description="Chain volume in parameter units (see the chain's min..max).")] = None,
        panning: Annotated[Optional[float], Field(description="Chain pan in parameter units, -1..1.")] = None,
        track_type: TrackKind = "track",
        expected_track_name: ExpectedTrackName = None,
        expected_class: ExpectedClass = None,
    ) -> str:
        return await send(
            "set_rack_chain", track_index=track_index, track_type=track_type, target_id=target_id,
            device_path=device_path, device_id=device_id, chain_index=chain_index, chain_id=chain_id,
            mute=mute, solo=solo, volume=volume, panning=panning,
            expected_track_name=expected_track_name, expected_class=expected_class)

    @tool
    async def get_simpler(device_path: DevicePath, track_index: TrackIndex = 0, track_type: TrackKind = "track") -> str:
        return await send("get_simpler", track_index=track_index, track_type=track_type, device_path=device_path)

    @tool
    async def edit_simpler(
        track_index: TrackIndex,
        target_id: TargetId,
        device_path: DevicePath,
        device_id: DeviceId,
        voices: Annotated[Optional[int], Field(description="1..32.")] = None,
        retrigger: Optional[bool] = None,
        playback_mode: Annotated[Optional[int], Field(description="0 = Classic, 1 = One-Shot, 2 = Slicing.")] = None,
        track_type: TrackKind = "track",
        expected_class: ExpectedClass = None,
    ) -> str:
        return await send(
            "edit_simpler", track_index=track_index, track_type=track_type, target_id=target_id,
            device_path=device_path, device_id=device_id, voices=voices, retrigger=retrigger,
            playback_mode=playback_mode, expected_class=expected_class)

    @tool
    async def delete_device(
        track_index: TrackIndex,
        target_id: TargetId,
        device_path: DevicePath,
        device_id: DeviceId,
        track_type: TrackKind = "track",
        expected_track_name: ExpectedTrackName = None,
        expected_class: ExpectedClass = None,
    ) -> str:
        return await send(
            "delete_device", track_index=track_index, track_type=track_type, target_id=target_id,
            device_path=device_path, device_id=device_id,
            expected_track_name=expected_track_name, expected_class=expected_class)

    @tool
    async def move_device(
        track_index: TrackIndex,
        target_id: TargetId,
        device_path: DevicePath,
        device_id: DeviceId,
        destination_index: Annotated[int, Field(description="Index within the same chain that the device should end up at (0-based).")],
        track_type: TrackKind = "track",
        expected_track_name: ExpectedTrackName = None,
        expected_class: ExpectedClass = None,
    ) -> str:
        return await send(
            "move_device", track_index=track_index, track_type=track_type, target_id=target_id,
            device_path=device_path, device_id=device_id, destination_index=destination_index,
            expected_track_name=expected_track_name, expected_class=expected_class)

    # ── structure ────────────────────────────────────────────────────────────
    @tool
    async def edit_structure(
        action: StructureAction,
        track_index: Annotated[Optional[int], Field(description="Regular track index. Track and clip actions.")] = None,
        target_id: Annotated[Optional[str], Field(description="That track's target_id. Track and clip actions.")] = None,
        scene_index: Annotated[Optional[int], Field(description="Scene actions except create_scene.")] = None,
        scene_id: Annotated[Optional[str], Field(description="That scene's identity from get_structure.")] = None,
        clip_index: Annotated[Optional[int], Field(description="Session slot index. Clip actions.")] = None,
        clip_id: Annotated[Optional[str], Field(description="That clip's target_id from get_target_identity.")] = None,
        destination_index: Annotated[Optional[int], Field(description="duplicate_clip: empty slot on the same track to copy into.")] = None,
        destination_slot_id: Annotated[Optional[str], Field(description="duplicate_clip: that slot's slot_id from get_target_identity.")] = None,
        kind: Annotated[Optional[Literal["midi", "audio", "return"]], Field(description="create_track only (default midi). return creates a return track.")] = None,
        name: Annotated[Optional[str], Field(description="New name, at most 256 characters. Required for rename_*, optional for create_*.")] = None,
        clip_length: Annotated[Optional[float], Field(description="create_track with kind midi: also create a clip of this many beats in the first slot.")] = None,
        expected_track_name: ExpectedTrackName = None,
    ) -> str:
        return await send(
            "edit_structure", action=action, track_index=track_index, target_id=target_id,
            scene_index=scene_index, scene_id=scene_id, clip_index=clip_index, clip_id=clip_id,
            destination_index=destination_index, destination_slot_id=destination_slot_id,
            kind=kind, name=name, clip_length=clip_length, expected_track_name=expected_track_name)

    @tool
    async def edit_arrangement_clip(
        action: ArrangementClipAction,
        track_index: RegularTrackIndex,
        target_id: TargetId,
        clip_index: Annotated[Optional[int], Field(description="Index into the track's arrangement clips. All actions except create.")] = None,
        clip_id: Annotated[Optional[str], Field(description="That clip's target_id from get_arrangement_clips. All actions except create.")] = None,
        start_time: Annotated[Optional[float], Field(description="Song beat. create and move: where the clip starts. trim: its new start.")] = None,
        end_time: Annotated[Optional[float], Field(description="trim: the song beat where the clip should end.")] = None,
        length: Annotated[Optional[float], Field(description="create: length in beats.")] = None,
        time: Annotated[Optional[float], Field(description="split: the song beat to cut at, inside the clip.")] = None,
        name: Annotated[Optional[str], Field(description="create: clip name, at most 256 characters.")] = None,
        notes: Annotated[Optional[list[dict[str, Any]]], Field(description=(
            "create and add_notes: notes as for add_notes_to_clip. Each needs pitch; start_time (beats from the "
            "clip's start), duration, velocity, mute, probability, velocity_deviation, release_velocity are optional."))] = None,
        expected_track_name: ExpectedTrackName = None,
    ) -> str:
        return await send(
            "edit_arrangement_clip", action=action, track_index=track_index, target_id=target_id,
            clip_index=clip_index, clip_id=clip_id, start_time=start_time, end_time=end_time, length=length,
            time=time, name=name, notes=notes, expected_track_name=expected_track_name)

    # ── routing and mixer ────────────────────────────────────────────────────
    @tool
    async def get_track_routing(track_index: TrackIndex = 0, track_type: TrackKind = "track") -> str:
        return await send("get_track_routing", track_index=track_index, track_type=track_type)

    @tool
    async def set_track_routing(
        track_index: TrackIndex,
        target_id: TargetId,
        input_type: Annotated[Optional[str], Field(description="Exact name from the available input types.")] = None,
        input_channel: Annotated[Optional[str], Field(description="Exact name from the available input channels.")] = None,
        output_type: Annotated[Optional[str], Field(description="Exact name from the available output types.")] = None,
        output_channel: Annotated[Optional[str], Field(description="Exact name from the available output channels.")] = None,
        track_type: TrackKind = "track",
        expected_track_name: ExpectedTrackName = None,
    ) -> str:
        return await send(
            "set_track_routing", track_index=track_index, track_type=track_type, target_id=target_id,
            input_type=input_type, input_channel=input_channel, output_type=output_type,
            output_channel=output_channel, expected_track_name=expected_track_name)

    @tool
    async def set_track_color(
        track_index: TrackIndex,
        target_id: TargetId,
        color: Annotated[Optional[str], Field(description="'#RRGGBB'. Live keeps the nearest palette colour.")] = None,
        color_index: Annotated[Optional[int], Field(description="Index into Live's colour palette, 0..69.")] = None,
        track_type: TrackKind = "track",
        expected_track_name: ExpectedTrackName = None,
    ) -> str:
        return await send(
            "set_track_color", track_index=track_index, track_type=track_type, target_id=target_id,
            color=color, color_index=color_index, expected_track_name=expected_track_name)

    @tool
    async def get_mixer_state(track_index: TrackIndex = 0, track_type: TrackKind = "track") -> str:
        return await send("get_mixer_state", track_index=track_index, track_type=track_type)

    @tool
    async def set_track_mixer(
        track_index: TrackIndex,
        target_id: TargetId,
        volume: Annotated[Optional[float], Field(description="Fader in parameter units (0..1; 0.85 is 0 dB).")] = None,
        volume_db: Annotated[Optional[Union[float, Literal["silence"]]], Field(description="Fader in dB, or 'silence' for -inf.")] = None,
        panning: Annotated[Optional[float], Field(description="-1 (left) .. 1 (right).")] = None,
        sends: Annotated[Optional[dict[str, float]], Field(description="Send levels keyed by send index as a string, e.g. {'0': 0.5}.")] = None,
        mute: Optional[bool] = None,
        solo: Optional[bool] = None,
        arm: Optional[bool] = None,
        exclusive_solo: Annotated[Optional[bool], Field(description="With solo=true: unsolo every other track.")] = None,
        track_type: TrackKind = "track",
        expected_track_name: ExpectedTrackName = None,
    ) -> str:
        return await send(
            "set_track_mixer", track_index=track_index, track_type=track_type, target_id=target_id,
            volume=volume, volume_db=volume_db, panning=panning, sends=sends, mute=mute, solo=solo,
            arm=arm, exclusive_solo=exclusive_solo, expected_track_name=expected_track_name)
