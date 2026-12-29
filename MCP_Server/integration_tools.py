"""Guarded tools: typed parameters, explicit registration, capability-gated.

Each tool maps one-to-one onto a Remote Script command of the same name. The
Remote Script stays the authority on validation; the signatures here exist so
the client sees real parameter names and types instead of one free-form dict.
A parameter left as None is not sent, so the script's own defaults apply.
"""
import asyncio
import json
import os
import re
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

ArrangementClipAction = Literal["create", "create_audio", "add_notes", "move", "trim", "split", "delete"]
DeviceAction = Literal["insert", "duplicate", "rename"]
RackAction = Literal["insert_chain", "add_macro", "remove_macro", "store_variation", "recall_variation",
                     "delete_variation", "set_chain_selector"]
Monitoring = Literal["in", "auto", "off"]
MixerParameter = Literal["volume", "panning", "send"]
BeatsOrClock = Union[float, str]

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

# Tools that are carried out by this server through many script commands,
# rather than being one script command of the same name.
SERVER_SIDE_TOOLS = frozenset(("audit_session", "build_session", "measure_levels", "stage_levels", "stage_loudness",
                              "save_set", "export_audio", "export_session", "freeze_track", "set_file", "open_set", "modulate",
                              "measure_audio_file", "check_audio_file", "compare_audio_files", "check_exports", "capture_audio",
                              "prepare_audio_file", "check_file_names", "licence_log", "vital_patch"))

KEYS_NOTE = ("This drives Live's own menus and dialogs on the Live machine, which the MCP server must run on: on Windows by "
             "window messages (no keystrokes, Live may stay in the background), on the Mac through System Events (Live comes "
             "to the front; the driver there is new and not yet proven). No text is ever typed. Off unless the MCP server "
             "runs with ABLETON_MCP_KEYS=on.")

# prepare_audio_file: the function in ears.prepare, what it reads, and the fields that go with it (the first ones are needed).
PREPARE_ACTIONS = {
    "stretch": ("stretch", "source", ("factor",), ("window_s", "semitones", "width", "seed", "start_s", "end_s", "highpass_hz", "lowpass_hz")),
    "pitch_down": ("pitch_down", "source", ("semitones",), ("start_s", "end_s", "highpass_hz")),
    "reverse": ("reverse", "source", (), ()),
    "normalise": ("normalise", "source", (), ("peak_dbfs", "lufs")),
    "impulse_response": ("impulse_response", "source", (), ("start_s", "length_s", "fade_s", "peak_dbfs")),
    "silence": ("silence", "source", (), ("start_s", "end_s", "fade_s")),
    "silent_file": ("silent_file", None, ("seconds",), ("sample_rate", "channels")),
    "join": ("join", "sources", (), ("equal_parts",)),
}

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
    "watch_meters": (
        "Keep the highest meter reading of each track while you play the set yourself. action start begins a "
        "watch (all tracks, returns and the master that have audio, or only those in tracks); read returns each "
        "track's peak since the start as left_db, right_db and peak_db in dBFS, at the track's output after its "
        "devices and fader; reset=true with read starts the count again; stop reads and ends the watch. Meters "
        "only move while Live plays. The range is -70 to +6 dBFS: a track that stayed quieter has peak_db null "
        "and below_floor true. This is Live's peak meter, not a true-peak or loudness measurement. To play a "
        "stretch and measure it in one call, use measure_levels."),
    "measure_levels": (
        "Play the Arrangement for a number of seconds and report the highest level each track reached. Starts "
        "playback from beat start (or the playhead), waits, stops, and puts the playhead back; refuses while Live "
        "is already playing. The sound goes to the speakers as usual. Each track reports left_db, right_db and "
        "peak_db in dBFS at its output, after its devices and fader, from -70 to +6; quieter is peak_db null. "
        "Give tracks to measure only some. The call takes as long as seconds (at most 300). Needs playback to "
        "be allowed by the safety policy."),
    "modify_notes": "Modify notes in place by note_id, preserving extended metadata. All edits preflight before any is applied; stale IDs and unsupported hosts fail closed. Never replaces clips or envelopes.",
    "get_device_chain": "Read bounded nested devices/parameters/rack chains and identities. Paths alternate device/chain indices; use the returned IDs for writes.",
    "set_device_parameter_value": "Guarded parameter write. Give exactly one of value or display_value. Discovery/conversion never changes parameters; ambiguous display mappings fail.",
    "get_rack": "Read a rack and its bounded nested chains/parameters.",
    "set_rack_chain": "Guarded rack chain controls: mute, solo, volume, panning. Give at least one.",
    "get_simpler": "Read supported Simpler controls. Other device classes are rejected.",
    "edit_simpler": "Guarded Simpler edit. Give at least one of voices, retrigger, playback_mode, sample_path. sample_path replaces the sample with a file on the machine running Live (absolute path in that machine's own form). Warp editing is deferred.",
    "edit_device": (
        "Add, copy or rename a device, chosen by action. insert: add one of Live's own devices by its name "
        "(device_name such as 'Utility', 'Compressor', 'Audio Effect Rack', 'Hybrid Reverb') to the track, or to "
        "the rack chain at chain_path, at index (default: the end); plugins and presets are loaded from the "
        "browser instead (load_instrument_or_effect). duplicate: put a copy right after the device at "
        "device_path. rename: give that device a name. The result has the device's new device_path and "
        "target_id and the devices now beside it."),
    "edit_rack": (
        "Change a rack, chosen by action. insert_chain: add an empty chain at index (default: the end), "
        "optionally named; fill it with edit_device insert and chain_path. add_macro and remove_macro change how "
        "many macro knobs show (Live adds and removes them two at a time). store_variation saves the current macro values as a new macro variation; "
        "recall_variation and delete_variation take variation_index (deleting is disabled by default in the "
        "safety policy). Recalling changes only macros that are mapped to something, and variations have no "
        "names in Live's API. set_chain_selector sets the chain selector to value (0..127). Macro knobs are "
        "ordinary parameters: set them with set_device_parameter_value. Mapping a macro to a parameter is not "
        "possible through Live's API. The result lists chains, macros and variation counts."),
    "device_preset": (
        "Give a Max for Live device the audio file it plays (an impulse response for Convolution Reverb Pro, a grain "
        "source for Granulator III), which Live's scripting interface cannot do, by way of a preset file. The device "
        "must first be saved as a preset in Live with any file of yours in the slot (the disk icon on the device), "
        "which puts a .adv file in the User Library; source is that file as Presets/.../name.adv. action read gives "
        "the device and its slots (Drop A and Drop B for Convolution Reverb Pro, SampleDrop for Granulator III) with "
        "the file each holds. action write makes a copy named name beside the source with files: {slot: path}; a path "
        "is inside the User Library (Samples/...) or a full path on the Live machine, and a file from elsewhere is "
        "copied into the User Library's Samples/Imported, as Live does when it saves such a preset. The source is "
        "never changed. Load the result from the returned browser_path with load_browser_item, or name it in a "
        "session spec. A silent file is refused."),
    "rack_preset": (
        "Give a rack macro mappings, which Live's scripting interface cannot do, by way of a preset file. The "
        "rack must first be saved as a preset in Live (the disk icon on the rack), which puts a .adg file in "
        "the User Library. source is that file as Presets/.../name.adg. action read lists what the file holds: "
        "chains, each device with its path ([chain, device]; [] is the rack itself, [chain, 'mixer'] a chain's "
        "volume and pan; a rack inside has a longer path) and its parameters with value, min and max, and what "
        "each macro already moves. Parameter names and units are the file's, not the ones get_device_chain "
        "shows (a Utility's gain is 'Gain' as a plain factor, not 'Output' in dB), so read before you write. "
        "A third-party plugin lists only the parameters that were Configured in Live before the rack was saved, "
        "and the file has no names for them: each is 'id:<the plugin's own number>' with live_parameter_index, "
        "its place in the parameter list get_device_chain shows for that plugin in Live, which is how to tell "
        "which is which; they run 0 to 1, and 'On' is the plugin's switch. action write makes a "
        "copy called name beside the source with macros mapped: each is {index 0-15, name, targets: [{path, "
        "parameter, min, max}]}; min and max are in the file's units and left out mean the range the file "
        "has; a switch takes no range; 'ChainSelector' on the rack's own path selects chains. A macro of a rack "
        "inside takes rack: that rack's path. variations writes the rack's named macro variations, replacing "
        "any there: each is {name, values: [{macro, value}]} with value the macro's own 0 to 127, not the "
        "mapped parameter's units (to find the macro value for a unit, load the rack and set the macro by "
        "display_value). chains gives the new rack's whole chain list, built from saved chains: each is {chain: the "
        "index of the chain to take, preset: another rack preset in the User Library to take it from (left out: "
        "the source), name, zone: its place on the chain selector as n or [low, high], empty: true to drop its "
        "devices}. A chain can be taken any number of times, which is how one saved synth patch becomes several "
        "chains and how a chain holding another plugin is put in; both racks must be of one kind (instrument "
        "with instrument). chains is applied first, so macro paths count the new chains. plugins writes a patch into "
        "a Vital instance held in the rack, so the patch loads with the rack: each is {device: its path, vital: a "
        "patch as vital_patch describes it (wavetables excepted: choose those in the rack you save)}; only Vital's "
        "state can be written. The source is never changed and an existing file is replaced "
        "only with replace. The result gives browser_path and file_name: Live's browser shows the new file a "
        "few seconds later; load it with load_instrument_or_effect, then move each macro to its ends with "
        "set_device_parameter_value and read the display to confirm the mapping. A mapped parameter follows "
        "its macro from the moment the rack loads. The file format is Live's own and unofficial: checked "
        "with Live 12.4."),
    "get_device_properties": (
        "Read the settings of a device that are not automatable parameters, with their types and, for choices, "
        "the list of options: for example Roar's routing_mode_index, Shifter's pitch_mode_index, Spectral "
        "Resonator's modes, EQ Eight's global_mode, Hybrid Reverb's impulse response (ir_category_index, "
        "ir_file_index), a rack's selected_variation_index, a plugin's selected_preset_index. What exists "
        "depends on the device class and the Live version; many devices have none."),
    "set_device_property": (
        "Set one setting listed by get_device_properties. Give value (true/false, an integer or a number, "
        "matching the property's type) or, for a choice, option with one of its option names. Read back and "
        "restored if Live does not keep it. Some settings change others: choosing a Hybrid Reverb category "
        "changes its file list."),
    "get_device_routing": (
        "Read a device's own audio input, which is how a compressor, gate or other device with a sidechain is "
        "fed: the current source and tap point, the available ones, and whether the sidechain is switched on. "
        "Devices without such an input are refused."),
    "set_device_routing": (
        "Feed a device's sidechain. input_type is the source (a track name, exactly as listed by "
        "get_device_routing), input_channel the tap point on it (such as 'Post FX'), sidechain_on switches the "
        "device's S/C On. Give any of the three; type and channel can be set together. Two tracks with the "
        "same name cannot be told apart: rename one first."),
    "get_clip_properties": (
        "Read a Session or Arrangement clip's properties: name, colour, mute, loop on/off, loop points, start "
        "and end markers, length, and for audio clips warp on/off and mode, gain, transposition and file path."),
    "set_clip_properties": (
        "Set properties of a clip. Any clip: name, color_index, muted. Session clips: looping, loop_start, "
        "loop_end, start_marker, end_marker (beats inside the clip). Audio clips: warping, warp_mode, gain "
        "(0..1 in Live's own scale; read gain_display), pitch_coarse (semitones), pitch_fine (cents). All given "
        "values are checked first, written together, read back and restored on failure. On the Arrangement, "
        "loop points and markers are refused because a longer clip would overwrite its neighbour: use "
        "edit_arrangement_clip trim. For the same reason warp cannot be switched there, and an unwarped clip "
        "(which gets longer when pitched down: an octave doubles it) is pitched down only if the longer clip "
        "still fits before the next one."),
    "audit_session": (
        "Compare the open Live set with a session spec and change nothing. A spec is a JSON object naming the "
        "tracks, returns, devices, settings, sends, locators and automation a session should have "
        "(docs/session-spec.md). Give exactly one of spec_path (a file on the machine running this server) or "
        "spec (the object itself). Returns complete (true when nothing differs), differences (where, field, "
        "wanted, found, fixable, and a reason when it cannot be fixed from here), skipped (what could not be "
        "checked: automation is only read while Live is stopped), manual (steps the spec lists for a person) and "
        "not_in_spec (tracks in Live the spec does not name). Reading automation moves the playhead and puts it "
        "back. A spec with a mistake is refused with every mistake listed, before Live is contacted."),
    "capture_audio": (
        "Record a stretch of the set to an audio file and measure it. Live has no export call, so this records onto an "
        "audio track of the set: give that track (track_index and target_id). With its input set to Resampling the "
        "recording is the main output; with another input it is that track or bus. start is the beat or clock time "
        "('12:30') to record from, seconds how long (at most 3600). The set is heard while it records and the call "
        "takes that long, plus Live's count-in if one is set. It refuses while Live plays, while another track is armed, "
        "when the stretch on that track is not free, and when the Arrangement loop covers it; afterwards the playhead, "
        "arm state and start marker are back as they were. The new clip stays on the track. Returns recorded (the clip and "
        "its file_path) and measured, the figures of measure_audio_file for that file, with passed and checks when expect is given (as "
        "for check_audio_file). The file is read from the machine running the MCP server: when it cannot be read there "
        "measured is null and not_measured says why. The take is cropped in Live so that its file is one Live has let go of "
        "(on Windows Live keeps the recording itself locked until Live closes): file_path is the cropped file, in the "
        "project's Samples/Processed/Crop, and recorded_file_path the recording."),
    "prepare_audio_file": (
        "Make a new audio file from existing ones, without Live. The source is never changed and nothing is written over a "
        "file unless replace is true; the new file keeps the source's sample rate and channels and is 24-bit unless "
        "bit_depth says otherwise. Actions: stretch (factor times longer at the same pitch, attacks dissolved, as "
        "PaulXStretch does: window_s is the sound in each window, 0.25 by default and 2 to 3 for a smooth bed; semitones "
        "moves the pitch too; width 'wide' scatters the two sides apart; another seed gives another version; start_s and "
        "end_s take one phrase; highpass_hz and lowpass_hz filter the result). pitch_down (lowered as tape lowers it, so "
        "longer: -12 semitones doubles the length; attacks survive). reverse. normalise (to peak_dbfs, -1 unless given, "
        "or to lufs). impulse_response (cut from just before the pop to where the tail meets the noise floor, tail faded, "
        "peak at peak_dbfs; or cut at start_s for length_s, for a decay taken from a finished track). silence (a copy with "
        "the stretch from start_s to end_s made of zeros, fade_s fading into and out of it). silent_file (seconds of "
        "zeros; no source). join (sources end to end; the answer gives where each part starts in seconds and as a "
        "position from 0 to 1; equal_parts pads every part to the longest). A field that does not belong to the action is "
        "refused. Files are on the machine running the MCP server; a source or result is limited to about half an hour "
        "of 48 kHz stereo. Returns the new file's path, format, length and peak."),
    "vital_patch": (
        "Read or write a preset file (.vital) of the Vital synthesiser, in the units a person reads. read returns the "
        "preset at path: each oscillator, filter, envelope and LFO, the voice settings and the modulations. write makes a "
        "new preset at path from base (a preset saved from Vital, never changed) and patch, an object with any of: "
        "osc_1..3 {on, level (0 to 1 or '30%') or level_db, transpose, tune_cents, pan, unison_voices, unison_detune, "
        "stereo_spread, phase_deg, random_phase, wave_frame, wavetable (path of a .vitaltable)}; filter_1..2 {on, model, "
        "style '12dB'|'24dB', blend lowpass|bandpass|highpass, cutoff_hz or cutoff (knob position), resonance, drive_db, "
        "mix, keytrack}; env_1..6 {attack_s, decay_s, sustain, release_s, delay_s, hold_s}; lfo_1..8 {rate_hz, shape "
        "sine|triangle, sync}; voice {polyphony, glide_s, glide_always, legato, volume_db, transpose, tune_cents, "
        "pitch_bend_range}; modulations [{source, destination, amount, bipolar}] with Vital's own names (lfo_1, env_2, "
        "macro_control_1; filter_1_cutoff, osc_1_level) and amount as the part of the destination's range, -1 to 1; "
        "settings {name: number} for anything else, on Vital's own scale. What the patch does not name stays as the base "
        "has it. Vital's slowest LFO is 0.0078 Hz. Nothing is written over a file unless replace is true. Files are on "
        "the machine running the MCP server; Live is not involved, and the preset is then chosen in Vital's own browser."),
    "check_file_names": (
        "Hold the audio files of a folder against a naming convention. allow lists the patterns a name may have (* any "
        "run of characters, ? any one character; capitals count; without an extension the pattern is held against the "
        "name before the extension). require lists patterns at least one file must have. Returns passed, unexpected "
        "(files fitting no pattern) and missing (required patterns no file fits). Reads names only, on the machine "
        "running the MCP server."),
    "licence_log": (
        "Keep and check the record of who made each third-party recording and under which licence: a CSV file, "
        "licence-log.csv in the folder unless log names another. add puts a file on record (file, author, licence, and "
        "optionally source and note); a file already there is replaced. list returns the entries. check holds the audio "
        "files in the folder and the folders below against the log: passed is true when every file is on record and "
        "none is non-commercial, no-derivatives (a stretched or lowered recording is a derivative) or under terms that "
        "are not recognised; credits lists the entries whose licence asks for the author to be named. What a licence "
        "asks is read from its name ('CC BY 4.0', 'CC0', 'own recording', 'Library: NAME') and is a guide for sorting, "
        "not legal advice."),
    "measure_audio_file": (
        "Measure a whole audio file of any length (an exported track or stem): integrated, short-term and momentary "
        "loudness (LUFS, BS.1770-4), loudness range, true peak (4x oversampled) and where it is, sample peak, RMS, "
        "format (sample rate, bit depth, channels), length, silence at the head and tail, clipped samples, stereo "
        "correlation and width, and the share of energy in six bands. start_s and end_s measure only that stretch. "
        "The file is read from the machine running "
        "the MCP server, by absolute path (a Windows path is read through /mnt when the server runs in WSL); Live "
        "is not involved and the file is never changed. Needs the analysis extras. For rhythm, key and a detailed "
        "spectrum of up to two minutes use analyze_audio_file."),
    "check_audio_file": (
        "Measure an audio file as measure_audio_file does and hold it against expect, an object of checks: "
        "sample_rate, bit_depth, channels, length (seconds or '4:00', with length_tolerance_s), lufs (a figure with "
        "lufs_tolerance, 0.5 unless given, or [low, high]), true_peak_max_dbtp, peak_max_dbfs, head_silence_max_s, "
        "tail_silence_min_s, tail_silence_max_s, file_name (a name or a pattern such as 'T?_OUT_4min.wav') and "
        "mono_compatible (true). Clipped samples fail a file whatever was asked. Returns passed, each check with "
        "wanted, found and ok, and the measurements. The file is read from the machine running the MCP server."),
    "compare_audio_files": (
        "Compare an audio file with a reference, both of any length: the loudness difference in LU, the gain that "
        "would match the file to the reference and the true peak it would then have, and, with loudness out of the "
        "picture, the difference per frequency band, in loudness range and in stereo width (file minus reference). "
        "summary names the differences worth acting on. Both files are read from the machine running the MCP server."),
    "check_exports": (
        "Measure the exported files a session spec lists under exports ({name, file, expect}; docs/session-spec.md) "
        "in one folder, each against its own expectations as in check_audio_file. Give exactly one of spec_path or "
        "spec, and the folder as an absolute path on the machine running the MCP server. A file that is not there "
        "yet is reported as missing. Live is not involved."),
    "stage_levels": (
        "Compare the peak each track reaches with the level target its session spec gives it (a track's level: "
        "{peak_db} and the spec's measure window; docs/session-spec.md). Give exactly one of spec_path or spec. "
        "It plays the measure window, so the set is heard and the call takes that long; it refuses while Live "
        "is playing and puts the playhead back. With apply=true each track that is off by more than the "
        "tolerance has its gain device (a Utility named Level unless the spec says otherwise) turned by the "
        "difference, and the window is played once more to confirm. Reports per track: target_db, found_db, "
        "off_by_db and status ok, set, off, silent (nothing sounded), stuck (with the reason) or missing. "
        "A level that does not follow its gain is reported, not chased. audit_session and build_session do not "
        "measure levels."),
    "save_set": (
        "Save the open Live set (Live has no call that saves). " + KEYS_NOTE + " With no path: File > Save, refused for a set "
        "that has never been saved. With path (a full path on the Live machine ending in .als, never an existing file): "
        "Save As, after which the open set is the new one; with copy=true: Save a Copy, which leaves the open set as it "
        "is. Live puts a set saved outside a project folder into a new '<name> Project' folder there; file in the result "
        "says where it went. Refuses any moment when Live shows a window besides its main one. Returns saved and the "
        "set's name; unchanged when there was nothing to save."),
    "open_set": (
        "Open a Live set from its file (File > Open Live Set). " + KEYS_NOTE + " path is the full path of the .als on the "
        "Live machine. Refused while the open set has unsaved changes, because Live would ask what to do with them: "
        "save it first (save_set). Returns the set now open and the one that was. The Remote Script answers for the "
        "newly opened set from then on; track indexes and identity tokens of the old set no longer hold."),
    "modulate": (
        "Point the MCP's own Max for Live modulator (an LFO or an envelope follower) at one parameter anywhere in the "
        "set: a device on another track, a device inside a rack (up to two racks deep), or a track's volume, pan or "
        "send. track_index is the track the modulator sits on; it is loaded there from the User Library if no device "
        "of that name is on it. target is {track_index, track_type, device_path, parameter: the parameter's name} or "
        "{track_index, track_type, mixer: volume | pan | send, send_index}. settings may hold source (lfo, envelope), "
        "shape (sine, triangle, saw_up, saw_down, square), rate in Hz (0.01 to 20), min and max in percent of the "
        "parameter's range (max below min inverts), and for the envelope follower, which listens to the modulator's "
        "own track, attack and release in ms and gain in dB. The modulator takes the parameter over: Live greys it "
        "out and it cannot be set or automated meanwhile; map false lets it go, where it stays at the last value. "
        "The device finds its target by position, so it must be pointed again after tracks or devices are reordered. "
        "The device file is put in the User Library by ableton-mcp-install-script on the Live machine."
    ),
    "set_file": (
        "Read a saved Live set file, or write a patched copy of it, for the things Live's scripting interface has no "
        "place for: automation on return tracks and the master, a send's pre/post switch, a clip's Follow Action, an "
        "Arrangement audio clip's fades. Works on files only and never talks to Live: source is a saved .als the "
        "server can read and is never changed; with action patch a new file target is written (never over a file) "
        "and must then be opened in Live (open_set, or by hand). So the usual order is save_set with copy, set_file "
        "patch, open_set. action read lists tracks (returns and master included) with their devices, the "
        "parameters of each that can be automated under the names the file uses (Utility's gain is Gain), clips and "
        "pre/post sends. changes is {automation: [{track, parameter, points: [{time (beats), value}]}], sends: "
        "[{return, pre}], follow_actions: [{track, clip, after (beats), a, b, chance_a, chance_b}], fades: [{track, "
        "clip, in, out (beats)}]}. track is a name, or master. parameter is volume, panning, {send: return name} or "
        "{device, parameter}. Volume and send values are dB (-inf for off); a switch takes true or false; any other "
        "value is in the file's own units, which read lists the limits of in its refusals (Utility's Gain is a "
        "factor: 0.5 is -6 dB). A lane already there is replaced. Lines between points are straight in the file's "
        "units, so a long dB fade bends: give points in between. Follow actions: stop, again, previous, next, "
        "first, last, any, other. The format is unpublished and was read from sets saved by Live 12.4.1."),
    "freeze_track": (
        "Freeze, unfreeze or flatten a track (Live has no call for it). " + KEYS_NOTE + " action freeze and unfreeze choose "
        "Edit > Freeze Track; flatten chooses Edit > Bounce Track in Place (Live 12.2 and later), which renders the track "
        "to audio and removes its devices: a MIDI track becomes an audio track with a new target_id, returned. Undo in "
        "Live takes a flatten back. The track is selected in the Session view for the command (in the Arrangement Live "
        "applies it to the time selection, which can span every track) and selection and view are put back. Refuses "
        "while Live plays, a track Live cannot freeze (a group, a return, the master, a track monitoring its input), and "
        "a flatten of a track with no devices. The call lasts as long as the render (a 40-minute track took under three "
        "minutes); timeout_s is how long to wait, 900 unless given. If Live answers with a message box it is left for "
        "the user to read and the track stays selected."),
    "export_audio": (
        "Export a stretch of the Arrangement to a new WAV file, by driving Live's export dialog (Live has no call "
        "that exports). " + KEYS_NOTE + " Give path as a full path on the Live machine (C:\\...\\name.wav; never an existing "
        "file), start and length in beats. The stretch is marked with the loop brace, which is put back; the dialog's own "
        "settings (rendered track, sample rate, bit depth, normalise) are used as they were last left, so set them once by "
        "hand and check the result with check_audio_file. Refuses while Live plays. The call lasts as long as the export. "
        "If a window nobody expected shows, nothing more is pressed and it is named."),
    "export_session": (
        "Export every file of a session spec that has a stretch (exports[].from and to) and is not in the folder yet, each "
        "as export_audio does. " + KEYS_NOTE + " Give exactly one of spec_path or spec, and the folder as a full Windows path "
        "or under /mnt/c. Stops at the first export Live does not carry out. Reports per file: exported, present, "
        "no stretch (yours to make), stopped (with the reason) or not tried. Check the files with check_exports."),
    "stage_loudness": (
        "Compare how loud the master is with the loudness target its session spec gives it (master.loudness: "
        "{lufs, from, seconds, capture}; docs/session-spec.md). Give exactly one of spec_path or spec. Loudness "
        "cannot be read from a meter: the stretch is recorded onto the spec's capture track (an audio track with "
        "input Resampling), the file is measured and the take is taken off the track again (its file stays in the "
        "project). The set is heard and the call takes as long as the stretch; it refuses while Live is playing. "
        "With apply=true a master outside the range has its gain device (a Utility named Level unless the spec "
        "says otherwise) turned by the difference and the stretch is recorded once more to confirm. Reports "
        "target_lufs [low, high], found_lufs, off_by_lu, true_peak_dbtp and status ok, set, off, silent, "
        "stuck or peak (in range but over true_peak_max_dbtp). Loudness that does not follow the gain, as "
        "behind a limiter, is reported, not chased. Live must run on the machine of this server, which reads the file."),
    "build_session": (
        "Make the open Live set match a session spec (docs/session-spec.md), then check it. Give exactly one of "
        "spec_path or spec, as for audit_session; run audit_session first to see what would change. Things are "
        "found by name: a track, return or device that is already there is kept and only settings that differ "
        "are written, so building twice writes nothing the second time and a build that stopped part way is "
        "continued by calling this again. Nothing is deleted and tracks the spec does not name are left alone. "
        "Before the first write it checks that playback is stopped, that names are not ambiguous and that every "
        "third-party plugin to be loaded is installed; otherwise it refuses and writes nothing. Writes go in "
        "batches (one undo step each) in this order: tempo, tracks and returns, devices, settings, locators, "
        "automation. Returns the audit_session report plus applied (what was done) and failed (where Live "
        "refused a step, if it did; later steps were not run). Timeline automation needs one empty Session slot "
        "on each automated track. A large spec can take a minute or more."),
    "find_plugins": (
        "Check which third-party plugins are installed on the machine running Live, before building anything "
        "that needs them. Give up to 64 names; each is reported found or not, with where it sits in the "
        "browser and the uri to load it. A name matches only a plugin of the same name (case, spaces, hyphens "
        "and file extension aside), not one that merely contains it. missing is filled only when the whole "
        "plugin list was read (complete=true). A name that is not found comes with similar: installed plugins "
        "whose name contains it or is contained in it, as a hint only (asking for 'FabFilter Pro-R' when "
        "'FabFilter Pro-R 2' is installed). This cannot install or license a plugin."),
    "get_structure": "Read bounded tracks, return tracks and scenes with stable target IDs; each track has its kind (midi or audio) and color_index. Read slot/clip identities using get_target_identity.",
    "edit_arrangement_clip": (
        "Edit clips on the Arrangement timeline of one regular track, chosen by action. All times are beats from "
        "the start of the song. Every action needs track_index and the track's target_id; every action except "
        "create and create_audio also needs clip_index and clip_id (the clip's target_id) from get_arrangement_clips. "
        "create: a new empty, unlooped MIDI clip at start_time lasting length beats, optionally with name and "
        "notes (note start_time counts from the clip's start). create_audio: place the audio file at file_path "
        "(absolute, on the machine running Live) on an audio track at start_time, optionally with name; its "
        "length is whatever Live makes of the file. add_notes: add notes to an existing MIDI clip. "
        "move: put the clip at start_time. trim: set start_time and/or end_time; what stays keeps its place in the "
        "song, and a start can be moved earlier only to reveal content cut before. split: cut in two at time. "
        "delete: remove the clip (disabled by default in the safety policy). "
        "Nothing is ever placed on top of another clip: if the beats are not free the call fails with "
        "would_overwrite and names what is there. move, a trim of the start and the right half of a split return a "
        "new clip_index and target_id, and indices of later clips on the track can shift, so read the result. "
        "trim and split work on unlooped MIDI clips only; move and delete also work on audio clips."),
    "edit_structure": "Guarded structural edit, chosen by action. Track actions need track_index and target_id; scene actions need scene_index and scene_id; clip actions need the track fields plus clip_index and clip_id. duplicate_clip also needs destination_index and destination_slot_id for an empty slot. create_track and create_scene append, unless create_track is given index: the new midi or audio track goes where the track at that index stands, and if that track is inside a group the new one joins the group (Live has no other way into a group; the index just after a group's last track is outside it). get_structure gives each track's kind (midi, audio or group) and group_index. duplicate_track on a group copies it with its tracks (tracks_inside in the result) and takes a name for the copy. create_track with kind return adds a return track (track_type return in the result). Deletion is disabled by default in the safety policy. No arbitrary LOM properties.",
    "get_track_routing": "Read current/available audio or MIDI routing names. Unsupported routes are reported explicitly.",
    "set_track_routing": "Guarded routing edit using exact available names from get_track_routing. monitoring sets the track's monitor switch to in, auto or off. Change a type and its dependent channel in separate calls with a read in between; unsafe compound requests fail before any write.",
    "get_mixer_state": "Read one track/return/master mixer and its target_id. Pan and dB displays are separate; silence is JSON null plus silence=true. A parameter with timeline automation carries automation: playing or overridden; its value is the automated one at the playhead.",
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
    "write_automation": (
        "Write breakpoint automation for one parameter of a regular track: a mixer control (mixer_parameter volume, "
        "panning or send with send_index) or a device parameter (device_path with parameter_index, as in "
        "get_device_chain). location session writes the envelope of the Session clip in clip_index, with times in "
        "beats from the clip's start. location arrangement writes onto the timeline at song positions. A time is "
        "beats (a number) or a clock string 'm:ss', 'm:ss.5' or 'h:mm:ss', converted at the current tempo. Each "
        "point is {time, value} in parameter units, or {time, display_value} as the control shows it ('-6 dB', "
        "'440 Hz'). Live draws straight lines between points; a point's optional curve (hold, sqrt, squared, log) "
        "shapes the stretch to the next point using curve_points straight pieces, and two points at one time make "
        "a jump. Writing replaces that parameter's automation between the first and last point and leaves the "
        "rest. On the Arrangement the automation stops just short of the last point: from there on the "
        "parameter reads as it did before, so to keep a value, end with a second point of that value at the "
        "time it should be held to. Arrangement writes need one empty Session slot on the track for a moment, put back any clips they "
        "cross, and return the playhead. Return and master tracks cannot be automated this way (they have no "
        "clips). action clear removes a Session clip's envelope and counts as deletion; Arrangement automation "
        "cannot be removed, only written over."),
    "get_automation": (
        "Read automation for one parameter (named as in write_automation). location session returns the "
        "envelope's points of the Session clip in clip_index, or its values at times. location arrangement needs "
        "times (up to 32): Live cannot list timeline automation, so each time is read by moving the playhead "
        "there while stopped and putting it back. Live will not move the playhead past the end of the song, so a "
        "time out there is refused. Times are beats or clock strings. automated says whether the parameter has "
        "timeline automation at all."),
    "set_track_mixer": (
        "Guarded mixer edit. Give volume (parameter units) or volume_db, not both. A send level is parameter units "
        "or text such as '-12 dB'. Every field is preflighted; failures report rollback status. A value written to "
        "a parameter that has automation switches that automation off in Live: get_mixer_state marks such a "
        "parameter with automation."),
}


# Tools whose name differs from the Remote Script command they send.
BATCH_COMMAND_FOR_TOOL = {
    "set_arrangement_time": "set_current_song_time",
    "duplicate_to_arrangement": "duplicate_session_clip_to_arrangement",
    "get_remote_script_info": "get_script_info",
}
# Commands that name a file Live itself opens, and the field that holds it.
FILE_PATH_FIELDS = {"create_audio_clip": "path", "edit_arrangement_clip": "file_path", "edit_simpler": "sample_path"}


def live_path(path: Any) -> Any:
    """Refuse a path that cannot be right on the machine running Live (a WSL path, say)."""
    if isinstance(path, str):
        from .server import _check_path_for_live_machine
        try:
            _check_path_for_live_machine(path)
        except ValueError as error:
            raise ToolError(str(error)) from error
    return path


def server_path(path: str, mounted=os.path.isdir) -> str:
    """A path as this server can open it. Live on Windows names a file
    C:\\..., and a server running in WSL reaches the same file under /mnt/c."""
    drive = re.match(r"^([A-Za-z]):[\\/](.*)$", path) if isinstance(path, str) else None
    if drive and os.name == "posix" and mounted("/mnt/" + drive.group(1).lower()):
        return "/mnt/%s/%s" % (drive.group(1).lower(), drive.group(2).replace("\\", "/"))
    return path


def _absolute(path: str, name: str = "path") -> str:
    path = server_path(path)
    if not isinstance(path, str) or not os.path.isabs(path):
        raise ToolError(f"{name} must be an absolute path on the machine running the MCP server (got {path!r})")
    return path


# Tools that are several commands, or that never talk to Live.
NOT_ONE_LIVE_COMMAND = frozenset((
    "load_drum_kit", "record_audio", "analyze_audio", "analyze_audio_file", "preview_midi_transform"))


def beats_from_clock(text: str, tempo: float) -> float:
    """'m:ss', 'm:ss.fff' or 'h:mm:ss' as beats at tempo (which must not change along the way)."""
    parts = text.strip().split(":")
    try:
        if not 2 <= len(parts) <= 3 or any(not part for part in parts):
            raise ValueError
        whole = [int(part) for part in parts[:-1]]
        seconds = float(parts[-1])
        if any(value < 0 for value in whole) or not 0 <= seconds < 60 or (len(whole) == 2 and whole[1] >= 60):
            raise ValueError
    except ValueError:
        raise ToolError(f"'{text}' is not a time: use beats as a number, or a clock string such as "
                        "'12:30', '12:30.5' or '1:02:30'; nothing was sent.") from None
    total = seconds + 60 * whole[-1] + (3600 * whole[0] if len(whole) == 2 else 0)
    return total * tempo / 60.0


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
            if command in FILE_PATH_FIELDS and isinstance(item.get("params"), dict):
                try:
                    live_path(item["params"].get(FILE_PATH_FIELDS[command]))
                except ToolError as error:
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

    MeterTracks = Annotated[Optional[list[dict[str, Any]]], Field(
        description="Tracks to measure, each {\"track_index\": n, \"track_type\": \"track\"|\"return\"|\"master\"}. Omit for every track with audio.")]

    @tool
    async def watch_meters(
        action: Annotated[Literal["start", "read", "stop"], Field(description="start a watch, read the peaks so far, or stop (which also reads).")],
        tracks: MeterTracks = None,
        reset: Annotated[Optional[bool], Field(description="With read: start the count again after reading.")] = None,
    ) -> str:
        return await send("watch_meters", action=action, tracks=tracks, reset=reset)

    @tool
    async def measure_levels(
        seconds: Annotated[float, Field(description="How long to play, in seconds: above 0, at most 300.")],
        start: Annotated[Optional[float], Field(description="Beat to play from. Omit to play from the playhead.")] = None,
        tracks: MeterTracks = None,
    ) -> str:
        from . import level_meter
        from .script_handshake import require_capability
        connection = get_connection()
        missing = require_capability("watch_meters")
        if missing:
            raise ToolError(missing)
        try:
            report = await asyncio.to_thread(level_meter.measure, connection.send_command, seconds, start, tracks)
            return json.dumps(report, allow_nan=False)
        except level_meter.Refused as error:
            raise ToolError(str(error) + ". Nothing in Live was touched.") from None
        except Exception as error:
            raise ToolError(str(error)) from error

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
        sample_path: Annotated[Optional[str], Field(description="Absolute path of the new sample on the machine running Live.")] = None,
        track_type: TrackKind = "track",
        expected_class: ExpectedClass = None,
    ) -> str:
        return await send(
            "edit_simpler", track_index=track_index, track_type=track_type, target_id=target_id,
            device_path=device_path, device_id=device_id, voices=voices, retrigger=retrigger,
            playback_mode=playback_mode, sample_path=live_path(sample_path), expected_class=expected_class)

    # ── building device chains ───────────────────────────────────────────────
    @tool
    async def edit_device(
        action: DeviceAction,
        track_index: TrackIndex,
        target_id: TargetId,
        device_name: Annotated[Optional[str], Field(description="insert: the name of one of Live's own devices, e.g. 'Utility'.")] = None,
        chain_path: Annotated[Optional[list[int]], Field(description=(
            "insert: the rack chain to insert into, as alternating device and chain indices ([0, 1] is chain 1 "
            "of rack 0). Leave out to insert on the track itself."))] = None,
        index: Annotated[Optional[int], Field(description="insert: position among the devices there (default: the end).")] = None,
        device_path: Annotated[Optional[list[int]], Field(description="duplicate and rename: path to the device, as in get_device_chain.")] = None,
        device_id: Annotated[Optional[str], Field(description="duplicate and rename: that device's target_id.")] = None,
        name: Annotated[Optional[str], Field(description="rename: the new name, at most 256 characters.")] = None,
        track_type: TrackKind = "track",
        expected_track_name: ExpectedTrackName = None,
        expected_class: ExpectedClass = None,
    ) -> str:
        return await send(
            "edit_device", action=action, track_index=track_index,
            track_type=None if track_type == "track" else track_type, target_id=target_id, device_name=device_name,
            chain_path=chain_path, index=index, device_path=device_path, device_id=device_id, name=name,
            expected_track_name=expected_track_name, expected_class=expected_class)

    @tool
    async def edit_rack(
        action: RackAction,
        track_index: TrackIndex,
        target_id: TargetId,
        device_path: DevicePath,
        device_id: DeviceId,
        index: Annotated[Optional[int], Field(description="insert_chain: position among the chains (default: the end).")] = None,
        name: Annotated[Optional[str], Field(description="insert_chain: the new chain's name.")] = None,
        variation_index: Annotated[Optional[int], Field(description="recall_variation and delete_variation: which variation (0-based).")] = None,
        value: Annotated[Optional[float], Field(description="set_chain_selector: 0..127.")] = None,
        track_type: TrackKind = "track",
        expected_track_name: ExpectedTrackName = None,
        expected_class: ExpectedClass = None,
    ) -> str:
        return await send(
            "edit_rack", action=action, track_index=track_index,
            track_type=None if track_type == "track" else track_type, target_id=target_id, device_path=device_path,
            device_id=device_id, index=index, name=name, variation_index=variation_index, value=value,
            expected_track_name=expected_track_name, expected_class=expected_class)

    @tool
    async def get_device_properties(device_path: DevicePath, track_index: TrackIndex = 0, track_type: TrackKind = "track") -> str:
        return await send("get_device_properties", track_index=track_index,
                          track_type=None if track_type == "track" else track_type, device_path=device_path)

    @tool
    async def set_device_property(
        track_index: TrackIndex,
        target_id: TargetId,
        device_path: DevicePath,
        device_id: DeviceId,
        property: Annotated[str, Field(description="A property name from get_device_properties.")],
        value: Annotated[Optional[Union[bool, int, float, str]], Field(description="The new value, of the property's type. Not with option.")] = None,
        option: Annotated[Optional[str], Field(description="For a choice: one of its option names. Not with value.")] = None,
        track_type: TrackKind = "track",
        expected_track_name: ExpectedTrackName = None,
        expected_class: ExpectedClass = None,
    ) -> str:
        return await send(
            "set_device_property", track_index=track_index, track_type=None if track_type == "track" else track_type,
            target_id=target_id, device_path=device_path, device_id=device_id, property=property, value=value,
            option=option, expected_track_name=expected_track_name, expected_class=expected_class)

    @tool
    async def get_device_routing(device_path: DevicePath, track_index: TrackIndex = 0, track_type: TrackKind = "track") -> str:
        return await send("get_device_routing", track_index=track_index,
                          track_type=None if track_type == "track" else track_type, device_path=device_path)

    @tool
    async def set_device_routing(
        track_index: TrackIndex,
        target_id: TargetId,
        device_path: DevicePath,
        device_id: DeviceId,
        input_type: Annotated[Optional[str], Field(description="The source, exactly as in available_input_types.")] = None,
        input_channel: Annotated[Optional[str], Field(description="The tap point, exactly as in that source's available_input_channels.")] = None,
        sidechain_on: Annotated[Optional[bool], Field(description="Switch the device's S/C On.")] = None,
        track_type: TrackKind = "track",
        expected_track_name: ExpectedTrackName = None,
        expected_class: ExpectedClass = None,
    ) -> str:
        return await send(
            "set_device_routing", track_index=track_index, track_type=None if track_type == "track" else track_type,
            target_id=target_id, device_path=device_path, device_id=device_id, input_type=input_type,
            input_channel=input_channel, sidechain_on=sidechain_on, expected_track_name=expected_track_name,
            expected_class=expected_class)

    @tool
    async def find_plugins(
        names: Annotated[list[str], Field(min_length=1, max_length=64, description="Plugin names as they show in Live's browser, e.g. 'Vital'.")],
    ) -> str:
        return await send("find_plugins", names=names)

    # ── session specs ────────────────────────────────────────────────────────
    async def run_session(action, spec_path, spec, needs=("batch", "get_structure", "write_automation", "edit_device", "find_plugins")) -> str:
        from . import session_builder
        if (spec_path is None) == (spec is None):
            raise ToolError("Give exactly one of spec_path or spec; nothing was sent.")
        try:
            parsed = session_builder.load_spec(spec_path) if spec is None else session_builder.parse_spec(spec)
        except session_builder.SpecError as error:
            raise ToolError(str(error) + ". Nothing was sent to Live.") from None
        from .script_handshake import require_capability
        connection = get_connection()
        for needed in needs:
            missing = require_capability(needed)
            if missing:
                raise ToolError(missing)
        try:
            report = await asyncio.to_thread(action, parsed, connection.send_command)
            return json.dumps(report, allow_nan=False)
        except session_builder.Refused as error:
            raise ToolError(str(error)) from None
        except Exception as error:
            raise ToolError(str(error)) from error

    SpecPath = Annotated[Optional[str], Field(description="Path of a spec file (JSON) on the machine running this server. Not with spec.")]
    SpecObject = Annotated[Optional[dict[str, Any]], Field(description="The spec itself, as an object. Not with spec_path.")]

    @tool
    async def audit_session(spec_path: SpecPath = None, spec: SpecObject = None) -> str:
        from . import session_builder
        return await run_session(session_builder.audit, spec_path, spec)

    @tool
    async def build_session(spec_path: SpecPath = None, spec: SpecObject = None) -> str:
        from . import session_builder
        return await run_session(session_builder.build, spec_path, spec)

    @tool
    async def stage_levels(
        spec_path: SpecPath = None, spec: SpecObject = None,
        apply: Annotated[Optional[bool], Field(description="true turns the gain devices to reach the targets; omitted or false only measures.")] = None,
    ) -> str:
        from . import session_builder
        return await run_session(lambda parsed, send_command: session_builder.levels(parsed, send_command, apply=bool(apply)),
                                 spec_path, spec, needs=("batch", "get_structure", "watch_meters"))

    @tool
    async def stage_loudness(
        spec_path: SpecPath = None, spec: SpecObject = None,
        apply: Annotated[Optional[bool], Field(description="true turns the master's gain device to reach the target; omitted or false only measures.")] = None,
    ) -> str:
        from . import session_builder
        return await run_session(lambda parsed, send_command: session_builder.loudness(parsed, send_command, apply=bool(apply)),
                                 spec_path, spec, needs=("batch", "get_structure", "record_arrangement"))

    # ── keys on the Live machine ─────────────────────────────────────────────
    async def with_keys(work) -> str:
        from . import live_keys
        if os.environ.get("ABLETON_MCP_KEYS", "").strip().lower() not in ("on", "1", "true", "yes"):
            raise ToolError("This drives Live's menus and dialogs on the Live machine's desktop, which is off by default. To allow "
                            "it, run the MCP server with ABLETON_MCP_KEYS=on. Nothing was done.")
        try:
            return json.dumps(await asyncio.to_thread(work, live_keys, live_keys.desktop()), allow_nan=False)
        except live_keys.Refused as error:
            raise ToolError(str(error)) from None

    @tool
    async def save_set(
        path: Annotated[Optional[str], Field(description="Save As: the new set as a full path on the Live machine ending in .als. Omit to save in place.")] = None,
        copy: Annotated[Optional[bool], Field(description="With path: true saves a copy and leaves the open set as it is.")] = None,
    ) -> str:
        if path is None and copy:
            raise ToolError("copy needs a path to save the copy under. Nothing was done.")
        if path is None:
            return await with_keys(lambda live_keys, desktop: live_keys.save(desktop))
        return await with_keys(lambda live_keys, desktop: live_keys.save_as(desktop, path, copy=bool(copy)))

    @tool
    async def open_set(
        path: Annotated[str, Field(description="The set to open, as a full path on the Live machine ending in .als.")],
    ) -> str:
        return await with_keys(lambda live_keys, desktop: live_keys.open_set(desktop, path))

    @tool
    async def modulate(
        track_index: Annotated[int, Field(description="The track the modulator sits on (or is loaded onto), by its index among the regular tracks.")],
        target: Annotated[dict[str, Any], Field(description="{track_index, track_type, device_path, parameter} or {track_index, track_type, mixer, send_index}.")],
        settings: Annotated[Optional[dict[str, Any]], Field(description="Any of source, shape, rate, min, max, attack, release, gain.")] = None,
        name: Annotated[Optional[str], Field(description="The modulator's device name on the track, to tell several apart. 'MCP Modulator' unless given.")] = None,
        map: Annotated[Optional[bool], Field(description="false lets the parameter go. true unless given.")] = None,
    ) -> str:
        from . import max_modulator
        from .script_handshake import require_capability
        for needed in ("get_rack", "edit_device"):
            missing = require_capability(needed)
            if missing:
                raise ToolError(missing)
        connection = get_connection()
        def work():
            return max_modulator.modulate(connection.send_command, track_index, target, settings, name=name or max_modulator.DEVICE_NAME,
                                          map=True if map is None else map)
        try:
            return json.dumps(await asyncio.to_thread(work), allow_nan=False)
        except (ValueError, RuntimeError) as error:
            raise ToolError(str(error)) from None

    @tool
    async def set_file(
        action: Annotated[Literal["read", "patch"], Field(description="read lists what the set file holds; patch writes a changed copy.")],
        source: Annotated[str, Field(description="A saved Live set (.als) this server can read. It is never changed.")],
        target: Annotated[Optional[str], Field(description="With patch: the new .als to write. Never an existing file.")] = None,
        changes: Annotated[Optional[dict[str, Any]], Field(description="With patch: {automation, sends, follow_actions, fades}, as the tool's description lays out.")] = None,
    ) -> str:
        from . import set_file as files
        def work():
            if action == "read":
                return files.describe(files.read_file(server_path(source)))
            if target is None or changes is None:
                raise ValueError("patch needs target and changes")
            return files.patch_file(server_path(source), server_path(target), changes)
        try:
            return json.dumps(await asyncio.to_thread(work), allow_nan=False)
        except ValueError as error:
            raise ToolError(str(error) + ". Nothing was written.") from None

    @tool
    async def freeze_track(
        track_index: Annotated[int, Field(description="The track, by its index among the regular tracks.")],
        action: Annotated[Literal["freeze", "unfreeze", "flatten"], Field(description="flatten renders the track to audio in place and removes its devices.")],
        target_id: Annotated[Optional[str], Field(description="The track's identity token; when given, another track at that index is refused.")] = None,
        timeout_s: Annotated[Optional[float], Field(description="How long to wait for the render, in seconds. 900 unless given.")] = None,
    ) -> str:
        from .script_handshake import require_capability
        missing = require_capability("select_track")
        if missing:
            raise ToolError(missing)
        connection = get_connection()
        track = {"track_index": track_index}
        if target_id is not None:
            track["target_id"] = target_id
        def work(live_keys, desktop):
            try:
                return live_keys.freeze(desktop, connection.send_command, track, action, timeout_s=900.0 if timeout_s is None else float(timeout_s))
            except live_keys.Refused:
                raise
            except Exception as error:
                raise live_keys.Refused(str(error))
        return await with_keys(work)

    @tool
    async def export_audio(
        path: Annotated[str, Field(description="The new file, as a full path on the Live machine ending in .wav, e.g. C:\\Music\\Out\\T1.wav.")],
        start: Annotated[float, Field(description="Song beat the export starts at.")],
        length: Annotated[float, Field(description="How many beats to export.")],
    ) -> str:
        from .script_handshake import require_capability
        missing = require_capability("set_arrangement_loop")
        if missing:
            raise ToolError(missing)
        connection = get_connection()
        return await with_keys(lambda live_keys, desktop: live_keys.export(desktop, connection.send_command, path, start, length))

    @tool
    async def export_session(
        spec_path: SpecPath = None, spec: SpecObject = None,
        folder: Annotated[Optional[str], Field(description="Where the files go: a full Windows path, or one under /mnt/c.")] = None,
    ) -> str:
        from . import session_builder
        from .script_handshake import require_capability
        if (spec_path is None) == (spec is None) or not folder:
            raise ToolError("Give exactly one of spec_path or spec, and the folder; nothing was sent.")
        try:
            parsed = session_builder.load_spec(spec_path) if spec is None else session_builder.parse_spec(spec)
        except session_builder.SpecError as error:
            raise ToolError(str(error) + ". Nothing was sent to Live.") from None
        missing = require_capability("set_arrangement_loop")
        if missing:
            raise ToolError(missing)
        connection = get_connection()
        def work(live_keys, desktop):
            try:
                return session_builder.export_files(parsed, connection.send_command, folder, desktop)
            except session_builder.Refused as error:
                raise live_keys.Refused(str(error))
        return await with_keys(work)

    # ── audio files ──────────────────────────────────────────────────────────
    async def with_ears(work) -> str:
        try:
            from .ears import whole_file
        except ImportError as error:
            raise ToolError("Install ableton-mcp[analysis] to measure audio files") from error
        try:
            return json.dumps(await asyncio.to_thread(work, whole_file), allow_nan=False)
        except ValueError as error:
            raise ToolError(str(error)) from None

    AudioPath = Annotated[str, Field(description="Absolute path of the audio file on the machine running the MCP server.")]

    @tool
    async def measure_audio_file(
        path: AudioPath,
        start_s: Annotated[Optional[float], Field(description="Measure from this many seconds into the file. Omit for the start.")] = None,
        end_s: Annotated[Optional[float], Field(description="Measure up to this many seconds into the file. Omit for the end.")] = None,
    ) -> str:
        path = _absolute(path)
        return await with_ears(lambda whole_file: whole_file.measure_file(path, start_s=start_s, end_s=end_s))

    @tool
    async def capture_audio(
        track_index: RegularTrackIndex,
        target_id: TargetId,
        start: Annotated[BeatsOrClock, Field(description="Where to record from: a beat, or a clock time such as '12:30'.")],
        seconds: Annotated[float, Field(description="How long to record, in seconds: above 0, at most 3600.")],
        expect: Annotated[Optional[dict[str, Any]], Field(description="Checks to hold the recording against, as for check_audio_file.")] = None,
    ) -> str:
        from . import capture, export_checks
        from .script_handshake import require_capability
        want = None
        if expect is not None:
            try:
                want = export_checks.expectations(expect)
            except ValueError as error:
                raise ToolError(str(error) + ". Nothing was recorded.") from None
        connection = get_connection()
        missing = require_capability("record_arrangement")
        if missing:
            raise ToolError(missing)
        try:
            [beat] = await in_beats([start])
            recorded = await asyncio.to_thread(capture.record, connection.send_command,
                                               {"track_index": track_index, "target_id": target_id}, beat, seconds)
        except capture.Refused as error:
            raise ToolError(str(error) + ". Nothing in Live was touched.") from None
        except ToolError:
            raise
        except Exception as error:
            raise ToolError(str(error)) from error
        result = {"recorded": recorded, "measured": None}
        path = server_path(recorded.get("file_path") or "")
        try:
            from .ears import whole_file
            if not os.path.isabs(path):
                raise ValueError("Live gave no file path for the recording")
            result["measured"] = await asyncio.to_thread(whole_file.measure_file, path)
        except ImportError:
            result["not_measured"] = "Measuring needs the analysis extras: install ableton-mcp[analysis]."
        except ValueError as error:
            result["not_measured"] = (
                "The recording was made but its file could not be read from the machine running the MCP server (%s). On Windows "
                "Live keeps a new recording locked until Live closes when it could not crop the take: measure_audio_file with path=%r will work then. "
                "If Live runs on another machine, the file is on that machine." % (error, recorded.get("file_path")))
        if want is not None and result["measured"] is not None:
            judged = export_checks.judge(result["measured"], want)
            result.update(passed=judged["passed"], checks=judged["checks"])
        return json.dumps(result, allow_nan=False)

    @tool
    async def check_audio_file(
        path: AudioPath,
        expect: Annotated[dict[str, Any], Field(description="The checks, e.g. {\"lufs\": [-22, -20], \"true_peak_max_dbtp\": -1, \"bit_depth\": 24}.")],
    ) -> str:
        from . import export_checks
        path = _absolute(path)
        try:
            export_checks.expectations(expect)
        except ValueError as error:
            raise ToolError(str(error) + ". Nothing was read.") from None
        return await with_ears(lambda whole_file: whole_file.check_file(path, expect))

    @tool
    async def compare_audio_files(
        path: AudioPath,
        reference: Annotated[str, Field(description="Absolute path of the reference file on the machine running the MCP server.")],
    ) -> str:
        path, reference = _absolute(path), _absolute(reference, "reference")
        return await with_ears(lambda whole_file: whole_file.compare_files(path, reference))

    @tool
    async def prepare_audio_file(
        action: Annotated[Literal["stretch", "pitch_down", "reverse", "normalise", "impulse_response", "silence", "silent_file", "join"],
                          Field(description="What to make.")],
        target: Annotated[str, Field(description="Absolute path of the file to write (.wav, .flac, .aif or .aiff).")],
        source: Annotated[Optional[str], Field(description="Absolute path of the file to read. Not for silent_file and join.")] = None,
        sources: Annotated[Optional[list[str]], Field(description="join: absolute paths of the files, in order.")] = None,
        factor: Annotated[Optional[float], Field(description="stretch: how many times longer, 1 to 10000.")] = None,
        window_s: Annotated[Optional[float], Field(description="stretch: seconds of sound in each window, 0.01 to 10.")] = None,
        semitones: Annotated[Optional[float], Field(description="pitch_down: below 0, down to -60. stretch: -48 to 48.")] = None,
        width: Annotated[Optional[Literal["keep", "wide"]], Field(description="stretch: keep the stereo image or scatter it.")] = None,
        seed: Annotated[Optional[int], Field(description="stretch: a whole number; the same one gives the same file.")] = None,
        start_s: Annotated[Optional[float], Field(description="Seconds into the source where the action starts.")] = None,
        end_s: Annotated[Optional[float], Field(description="Seconds into the source where the action ends.")] = None,
        length_s: Annotated[Optional[float], Field(description="impulse_response: how long to cut, at most 60.")] = None,
        fade_s: Annotated[Optional[float], Field(description="impulse_response: fade at the end. silence: fade into and out of it.")] = None,
        highpass_hz: Annotated[Optional[float], Field(description="stretch, pitch_down: high-pass the result here.")] = None,
        lowpass_hz: Annotated[Optional[float], Field(description="stretch: low-pass the result here.")] = None,
        peak_dbfs: Annotated[Optional[float], Field(description="normalise, impulse_response: the peak to bring the file to.")] = None,
        lufs: Annotated[Optional[float], Field(description="normalise: the loudness to bring the file to, instead of a peak.")] = None,
        seconds: Annotated[Optional[float], Field(description="silent_file: its length, at most 3600.")] = None,
        sample_rate: Annotated[Optional[int], Field(description="silent_file: 48000 unless given.")] = None,
        channels: Annotated[Optional[int], Field(description="silent_file: 2 unless given.")] = None,
        equal_parts: Annotated[Optional[bool], Field(description="join: pad every part to the length of the longest.")] = None,
        bit_depth: Annotated[Literal[16, 24, 32], Field(description="24 unless given; 32 is floating point.")] = 24,
        replace: Annotated[bool, Field(description="Write over the target if it exists.")] = False,
    ) -> str:
        function, reads, needed, optional = PREPARE_ACTIONS[action]
        fields = {"factor": factor, "window_s": window_s, "semitones": semitones, "width": width, "seed": seed, "start_s": start_s,
                  "end_s": end_s, "length_s": length_s, "fade_s": fade_s, "highpass_hz": highpass_hz, "lowpass_hz": lowpass_hz,
                  "peak_dbfs": peak_dbfs, "lufs": lufs, "seconds": seconds, "sample_rate": sample_rate, "channels": channels,
                  "equal_parts": equal_parts}
        for name, value in dict(fields, source=source, sources=sources).items():
            if value is not None and name not in needed + optional and name != reads:
                raise ToolError(f"{name} does not go with {action}. Nothing was written.")
        for name in needed + ((reads,) if reads else ()):
            if dict(fields, source=source, sources=sources)[name] is None:
                raise ToolError(f"{action} needs {name}. Nothing was written.")
        target = _absolute(target, "target")
        first = [] if reads is None else [_absolute(source, "source")] if reads == "source" else \
            [[_absolute(path, "sources") for path in sources]]
        given = {name: fields[name] for name in needed + optional if fields[name] is not None}
        try:
            from .ears import prepare
        except ImportError as error:
            raise ToolError("Install ableton-mcp[analysis] to prepare audio files") from error
        try:
            report = await asyncio.to_thread(lambda: getattr(prepare, function)(*first, target, bit_depth=bit_depth, replace=replace, **given))
        except ValueError as error:
            raise ToolError(str(error)) from None
        return json.dumps(report, allow_nan=False)

    @tool
    async def vital_patch(
        action: Annotated[Literal["read", "write"], Field(description="read a preset, or write a new one.")],
        path: Annotated[str, Field(description="Absolute path of the .vital file to read, or to write.")],
        base: Annotated[Optional[str], Field(description="write: absolute path of a preset saved from Vital to start from.")] = None,
        patch: Annotated[Optional[dict[str, Any]], Field(description="write: what to change, e.g. {\"osc_1\": {\"level\": \"100%\"}, \"voice\": {\"polyphony\": 1}}.")] = None,
        replace: Annotated[bool, Field(description="write: write over the file if it exists.")] = False,
    ) -> str:
        from . import vital_patch as vital
        path = _absolute(path)
        try:
            if action == "read":
                for name, value in (("base", base), ("patch", patch), ("replace", replace or None)):
                    if value is not None:
                        raise ToolError(f"{name} does not go with read.")
                return json.dumps(vital.read(path), allow_nan=False)
            for name, value in (("base", base), ("patch", patch)):
                if value is None:
                    raise ToolError(f"write needs {name}. Nothing was written.")
            return json.dumps(vital.write(_absolute(base, "base"), path, patch, replace=replace), allow_nan=False)
        except ValueError as error:
            raise ToolError(str(error)) from None

    @tool
    async def check_file_names(
        folder: Annotated[str, Field(description="Absolute path of the folder, on the machine running the MCP server.")],
        allow: Annotated[list[str], Field(description="Patterns a file's name may have, e.g. ['TXR_*', 'IR_T?', 'T?_OUT_4min'].")],
        require: Annotated[Optional[list[str]], Field(description="Patterns at least one file must have.")] = None,
        recursive: Annotated[bool, Field(description="Also look in the folders below.")] = False,
    ) -> str:
        from . import source_files
        try:
            return json.dumps(source_files.check_names(_absolute(folder, "folder"), allow, require, recursive))
        except ValueError as error:
            raise ToolError(str(error)) from None

    @tool
    async def licence_log(
        action: Annotated[Literal["add", "check", "list"], Field(description="add an entry, check the folder against the log, or list the entries.")],
        folder: Annotated[str, Field(description="Absolute path of the folder holding the recordings, on the machine running the MCP server.")],
        file: Annotated[Optional[str], Field(description="add: the recording's file name.")] = None,
        author: Annotated[Optional[str], Field(description="add: who made it.")] = None,
        licence: Annotated[Optional[str], Field(description="add: e.g. 'CC BY 4.0', 'CC0', 'own recording', 'Library: NAME'.")] = None,
        source: Annotated[Optional[str], Field(description="add: where it came from, e.g. its web address.")] = None,
        note: Annotated[Optional[str], Field(description="add: anything else worth keeping.")] = None,
        log: Annotated[Optional[str], Field(description="Absolute path of the log, if it is not licence-log.csv in the folder.")] = None,
    ) -> str:
        from . import source_files
        entry = {"file": file, "author": author, "licence": licence, "source": source, "note": note}
        folder = _absolute(folder, "folder")
        log = _absolute(log, "log") if log is not None else os.path.join(folder, source_files.LOG_NAME)
        try:
            if action == "add":
                for name in ("file", "author", "licence"):
                    if entry[name] is None:
                        raise ToolError(f"add needs {name}. Nothing was written.")
                return json.dumps(source_files.add_licence(log, file, author, licence, source or "", note or ""))
            for name, value in entry.items():
                if value is not None:
                    raise ToolError(f"{name} does not go with {action}.")
            if action == "list":
                return json.dumps({"log": log, "entries": source_files.read_licences(log)})
            return json.dumps(source_files.check_licences(folder, log))
        except ValueError as error:
            raise ToolError(str(error)) from None

    @tool
    async def check_exports(
        folder: Annotated[str, Field(description="Absolute path of the folder holding the exported files, on the machine running the MCP server.")],
        spec_path: SpecPath = None, spec: SpecObject = None,
    ) -> str:
        from . import session_builder
        folder = _absolute(folder, "folder")
        if (spec_path is None) == (spec is None):
            raise ToolError("Give exactly one of spec_path or spec.")
        try:
            parsed = session_builder.load_spec(spec_path) if spec is None else session_builder.parse_spec(spec)
            return json.dumps(await asyncio.to_thread(session_builder.exports, parsed, folder), allow_nan=False)
        except (session_builder.SpecError, session_builder.Refused) as error:
            raise ToolError(str(error)) from None

    @tool
    async def device_preset(
        action: Annotated[Literal["read", "write"], Field(description="read lists the device's file slots; write makes a copy with other files in them.")],
        source: Annotated[str, Field(description="The saved device preset in Live's User Library, as Presets/.../name.adv.")],
        name: Annotated[Optional[str], Field(description="With write: the new preset's file name, without .adv. It is written beside the source.")] = None,
        files: Annotated[Optional[dict[str, str]], Field(
            description="With write: {slot: file}. A file is a path inside the User Library (Samples/...) or a full path on the Live machine.")] = None,
        replace: Annotated[Optional[bool], Field(description="With write: true replaces a preset of that name.")] = None,
    ) -> str:
        for path in (files or {}).values() if isinstance(files, dict) else ():
            local = server_path(path) if isinstance(path, str) else ""
            if os.path.isabs(local) and os.path.isfile(local):
                try:
                    import numpy
                    import soundfile
                    with soundfile.SoundFile(local) as handle:
                        silent = all(not numpy.any(block) for block in handle.blocks(blocksize=65536))
                except Exception:
                    silent = False                       # not readable here: the script on the Live machine decides
                if silent:
                    raise ToolError(f"{path} is silent, which no device can use as its sound. Nothing was written.")
        return await send("device_preset", action=action, source=source, name=name, files=files, replace=replace)

    @tool
    async def rack_preset(
        action: Annotated[Literal["read", "write"], Field(description="read lists what a rack preset holds; write makes a copy with macro mappings.")],
        source: Annotated[str, Field(description="The saved rack preset in Live's User Library, as Presets/.../name.adg.")],
        name: Annotated[Optional[str], Field(description="With write: the new preset's file name, without .adg. It is written beside the source.")] = None,
        macros: Annotated[Optional[list[dict[str, Any]]], Field(
            description="With write: [{\"index\": 0-15, \"name\": text, \"targets\": [{\"path\": [chain, device], \"parameter\": name as read lists it, \"min\": n, \"max\": n}]}].")] = None,
        replace: Annotated[Optional[bool], Field(description="With write: true replaces a file of that name.")] = None,
        variations: Annotated[Optional[list[dict[str, Any]]], Field(
            description="With write: the rack's whole list of macro variations, [{\"name\": text, \"values\": [{\"macro\": 0-15, \"value\": 0-127}]}].")] = None,
        chains: Annotated[Optional[list[dict[str, Any]]], Field(
            description="With write: the new rack's chains in order, [{\"chain\": index to take, \"preset\": another saved rack to take it from, "
                        "\"name\": text, \"zone\": n or [low, high], \"empty\": true}]. Macro paths then count these chains.")] = None,
        plugins: Annotated[Optional[list[dict[str, Any]]], Field(
            description="With write: patches for Vital instances in the rack, [{\"device\": [chain, device], \"vital\": a patch as vital_patch takes it}].")] = None,
        modulators: Annotated[Optional[list[dict[str, Any]]], Field(
            description="With write: what each of Live's LFO devices in the rack moves, [{\"path\": [chain, device] of the LFO, \"target\": "
                        "{\"path\": [chain, device], \"parameter\": name as read lists it}, \"mode\": \"modulate\" or \"remote\", "
                        "\"min\": 0-100, \"max\": 0-100}]. The source must be saved with the LFO mapped to something in the rack.")] = None,
    ) -> str:
        if plugins is not None:
            from . import vital_patch as vital
            compiled = []
            for item in plugins:
                if not isinstance(item, dict) or set(item) != {"device", "vital"}:
                    raise ToolError("Each of plugins is {device: [chain, device], vital: {a patch}}. Nothing was written.")
                try:
                    compiled.append({"device": item["device"], "vital": vital.compile_patch(item["vital"])})
                except ValueError as error:
                    raise ToolError(str(error) + ". Nothing was written.") from None
            plugins = compiled
        return await send("rack_preset", action=action, source=source, name=name, macros=macros, replace=replace, variations=variations,
                          chains=chains, plugins=plugins, modulators=modulators)

    # ── clip properties ──────────────────────────────────────────────────────
    @tool
    async def get_clip_properties(
        track_index: RegularTrackIndex,
        location: ClipLocation,
        clip_index: Annotated[int, Field(description="Session slot index, or index into the track's arrangement clips.")],
    ) -> str:
        return await send("get_clip_properties", track_index=track_index, location=location, clip_index=clip_index)

    @tool
    async def set_clip_properties(
        track_index: RegularTrackIndex,
        target_id: TargetId,
        location: ClipLocation,
        clip_index: Annotated[int, Field(description="Session slot index, or index into the track's arrangement clips.")],
        clip_id: Annotated[Optional[str], Field(description="Optional check: the clip's target_id.")] = None,
        name: Optional[str] = None,
        color_index: Annotated[Optional[int], Field(description="Index into Live's colour palette, 0..69.")] = None,
        muted: Optional[bool] = None,
        looping: Annotated[Optional[bool], Field(description="Session clips only.")] = None,
        loop_start: Annotated[Optional[float], Field(description="Beats inside the clip. Session clips only.")] = None,
        loop_end: Annotated[Optional[float], Field(description="Beats inside the clip. Session clips only.")] = None,
        start_marker: Annotated[Optional[float], Field(description="Beats inside the clip. Session clips only.")] = None,
        end_marker: Annotated[Optional[float], Field(description="Beats inside the clip. Session clips only.")] = None,
        warping: Annotated[Optional[bool], Field(description="Audio clips only.")] = None,
        warp_mode: Annotated[Optional[int], Field(description=(
            "Audio clips only: 0 Beats, 1 Tones, 2 Texture, 3 Re-Pitch, 4 Complex, 6 Complex Pro "
            "(one of the clip's available_warp_modes)."))] = None,
        gain: Annotated[Optional[float], Field(description="Audio clips only: 0..1 in Live's own scale.")] = None,
        pitch_coarse: Annotated[Optional[int], Field(description="Audio clips only: semitones, -48..48.")] = None,
        pitch_fine: Annotated[Optional[float], Field(description="Audio clips only: cents, -50..50.")] = None,
        expected_track_name: ExpectedTrackName = None,
    ) -> str:
        return await send(
            "set_clip_properties", track_index=track_index, target_id=target_id, location=location,
            clip_index=clip_index, clip_id=clip_id, name=name, color_index=color_index, muted=muted,
            looping=looping, loop_start=loop_start, loop_end=loop_end, start_marker=start_marker,
            end_marker=end_marker, warping=warping, warp_mode=warp_mode, gain=gain, pitch_coarse=pitch_coarse,
            pitch_fine=pitch_fine, expected_track_name=expected_track_name)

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
        index: Annotated[Optional[int], Field(description="create_track, midi or audio: the index to create at; omitted, the track goes to the end. At the index of a track inside a group, the new track joins that group.")] = None,
        expected_track_name: ExpectedTrackName = None,
    ) -> str:
        return await send(
            "edit_structure", index=index, action=action, track_index=track_index, target_id=target_id,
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
        name: Annotated[Optional[str], Field(description="create and create_audio: clip name, at most 256 characters.")] = None,
        file_path: Annotated[Optional[str], Field(description="create_audio: absolute path of the audio file on the machine running Live.")] = None,
        notes: Annotated[Optional[list[dict[str, Any]]], Field(description=(
            "create and add_notes: notes as for add_notes_to_clip. Each needs pitch; start_time (beats from the "
            "clip's start), duration, velocity, mute, probability, velocity_deviation, release_velocity are optional."))] = None,
        expected_track_name: ExpectedTrackName = None,
    ) -> str:
        return await send(
            "edit_arrangement_clip", action=action, track_index=track_index, target_id=target_id,
            clip_index=clip_index, clip_id=clip_id, start_time=start_time, end_time=end_time, length=length,
            time=time, name=name, file_path=live_path(file_path), notes=notes, expected_track_name=expected_track_name)

    # ── automation ───────────────────────────────────────────────────────────
    async def in_beats(times: list[Any]) -> list[Any]:
        """Replace clock strings by beats; anything else is left for the script to check."""
        if not any(isinstance(value, str) for value in times):
            return [float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else value
                    for value in times]
        tempo = json.loads(await send("get_transport")).get("tempo")
        if not isinstance(tempo, (int, float)) or tempo <= 0:
            raise ToolError("Could not read the tempo needed to convert clock times; nothing was written.")
        return [beats_from_clock(value, tempo) if isinstance(value, str)
                else float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else value
                for value in times]

    @tool
    async def write_automation(
        track_index: RegularTrackIndex,
        target_id: TargetId,
        location: ClipLocation,
        points: Annotated[Optional[list[dict[str, Any]]], Field(description=(
            "1 to 512 points in time order: {\"time\": beats or clock string, \"value\": parameter units} or "
            "{\"time\": ..., \"display_value\": \"-6 dB\"}, with optional \"curve\": linear (default), hold, sqrt, "
            "squared or log for the stretch to the next point. The arrangement needs at least two times."))] = None,
        mixer_parameter: Annotated[Optional[MixerParameter], Field(description="A mixer control of the track. Not with parameter_index.")] = None,
        send_index: Annotated[Optional[int], Field(description="Which send, with mixer_parameter 'send'.")] = None,
        device_path: Annotated[Optional[list[int]], Field(description="Device holding the parameter, as in get_device_chain. With parameter_index.")] = None,
        device_id: Annotated[Optional[str], Field(description="Optional check: that device's target_id.")] = None,
        parameter_index: Annotated[Optional[int], Field(description="Index into the device's parameters.")] = None,
        parameter_id: Annotated[Optional[str], Field(description="Optional check: that parameter's parameter_id.")] = None,
        clip_index: Annotated[Optional[int], Field(description="location session: the Session slot holding the clip.")] = None,
        clip_id: Annotated[Optional[str], Field(description="Optional check: that clip's target_id.")] = None,
        curve_points: Annotated[Optional[int], Field(description="Straight pieces per curved stretch, 2..64 (default 16).")] = None,
        action: Annotated[Optional[Literal["write", "clear"]], Field(description="clear removes the Session clip's envelope for the parameter (default write).")] = None,
        expected_track_name: ExpectedTrackName = None,
    ) -> str:
        if points is not None:
            times = await in_beats([point.get("time") if isinstance(point, dict) else None for point in points])
            points = [dict(point, time=time) if isinstance(point, dict) else point for point, time in zip(points, times)]
        return await send(
            "write_automation", track_index=track_index, target_id=target_id, location=location, points=points,
            mixer_parameter=mixer_parameter, send_index=send_index, device_path=device_path, device_id=device_id,
            parameter_index=parameter_index, parameter_id=parameter_id, clip_index=clip_index, clip_id=clip_id,
            curve_points=curve_points, action=action, expected_track_name=expected_track_name)

    @tool
    async def get_automation(
        track_index: TrackIndex,
        location: ClipLocation,
        mixer_parameter: Annotated[Optional[MixerParameter], Field(description="A mixer control of the track. Not with parameter_index.")] = None,
        send_index: Annotated[Optional[int], Field(description="Which send, with mixer_parameter 'send'.")] = None,
        device_path: Annotated[Optional[list[int]], Field(description="Device holding the parameter, as in get_device_chain. With parameter_index.")] = None,
        parameter_index: Annotated[Optional[int], Field(description="Index into the device's parameters.")] = None,
        clip_index: Annotated[Optional[int], Field(description="location session: the Session slot holding the clip.")] = None,
        times: Annotated[Optional[list[BeatsOrClock]], Field(description=(
            "Beats or clock strings to read at. Required for the arrangement (at most 32); optional for a "
            "Session clip (at most 256; default: the envelope's own points)."))] = None,
        track_type: TrackKind = "track",
    ) -> str:
        if times is not None:
            times = await in_beats(list(times))
        return await send(
            "get_automation", track_index=track_index, track_type=None if track_type == "track" else track_type,
            location=location, mixer_parameter=mixer_parameter, send_index=send_index, device_path=device_path,
            parameter_index=parameter_index, clip_index=clip_index, times=times)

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
        monitoring: Annotated[Optional[Monitoring], Field(description="The track's monitor switch.")] = None,
        track_type: TrackKind = "track",
        expected_track_name: ExpectedTrackName = None,
    ) -> str:
        return await send(
            "set_track_routing", track_index=track_index, track_type=track_type, target_id=target_id,
            input_type=input_type, input_channel=input_channel, output_type=output_type,
            output_channel=output_channel, monitoring=monitoring, expected_track_name=expected_track_name)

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
        sends: Annotated[Optional[dict[str, Union[float, str]]], Field(description=(
            "Send levels keyed by send index as a string: parameter units, e.g. {'0': 0.5}, or a level as the send "
            "shows it, e.g. {'0': '-12 dB'} or {'0': '-inf dB'}."))] = None,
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
