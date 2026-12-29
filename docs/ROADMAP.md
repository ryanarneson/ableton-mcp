# Roadmap

Baseline: fork of ahujasid/ableton-mcp at v1.5.0 (Remote Script 1.9.0). Target: Live 12 Suite, on a Mac and on a separate Windows PC.

## Phase 0 — Remove telemetry (first)
- Run the existing offline test suite once to get a green baseline before touching anything.
- Delete anonymous telemetry: `telemetry.py`, `telemetry_decorator.py`, and its wrapper on every tool.
- Delete dataset recording too: the `MCP_Server/dataset/` package, the consent prompt, and the `supabase` dependency. It uploads to the upstream author's backend, so it goes with the telemetry.
- Remove the tools that exist only for the dataset: `set_dataset_consent`, `submit_intent`, `rate_last_action`, `prefer_candidate`, `reject_last_action`, `record_audition`.
- Remove the `user_prompt` parameter from every tool (it exists only to feed the dataset).
- Keep the Remote Script's listeners for manual edits but stop draining them to an uploader; Phase 3 reuses them.
- Update README and TERMS.md, drop the telemetry tests, confirm the server makes no outbound network calls.

## Phase 0b — Fork setup
- Add `upstream` remote (ahujasid) so we can keep pulling their fixes; work on feature branches.
- Point the MCP client at this checkout instead of `uvx ableton-mcp`, and reinstall the Remote Script from it, so the fork runs and not the PyPI build.
- Add a real-Live smoke script (run by hand against Live 12 Suite) since all current tests use fakes.
- PC setup: clone the fork there, same client config and Remote Script install; write the steps down once in the README.
- Run the offline tests and the smoke script on both machines; each phase is done only when it passes on both.
- Keep new code free of macOS-only paths and tools (file paths, ffmpeg device names, shell calls).

## Phase 1 — Trustworthy results
- Every write returns what Live actually kept, not what was sent (dropped notes, stale device lists, stale playhead).
- Check which of upstream issues #134, #137, #138 still reproduce on 1.5.0 and fix those.
- Give the 21 guarded tools real typed parameters instead of one free-form `params` dict.
- Route the old index-based tools through the identity-checked path, or mark them deprecated.

## Phase 2 — Quick wins
- `fire_scene`, `undo` / `redo` (safety categories already exist for both).
- Load devices on master and return tracks.
- `delete_device` and device reordering, behind the delete safety switch.
- Create return tracks, set track colour, capture MIDI.

## Phase 2b — Remote mode (Claude on one machine, Live on the other)
- Local mode stays the default: the Remote Script listens on localhost only.
- Opt-in LAN mode: a config file on the Live machine sets the listen address, an allowlist of client IPs, and a shared secret every connection must present. The protocol has no authentication today.
- Server side: one setting for the target host, port and secret, so switching between "Live here" and "Live on the PC" is a config change.
- Make file-path tools safe in remote mode: audio import and file analysis take paths on different machines, so each tool states whose disk it means and refuses ambiguous paths.
- Audio capture runs where Live runs, not where Claude runs; factor that into the Phase 6 design. Until then `record_audio` refuses when the target is remote.
- Test all four combinations that matter: Mac local, PC local, Mac→PC, PC→Mac.

## Phase 3 — Token and speed
- One batch tool: a list of operations, preflighted together, per-item results.
- Scoped reads: note ranges, field selection on the session snapshot.
- "What changed since my last read" call, fed by the listeners the script already has for manual edits.

## Phase 4 — Arrangement editing
- Create a MIDI clip at a beat position; move, trim, split and delete arrangement clips.
- Bulk locators, plus a fix for the locator-lands-at-old-playhead race.
- Needs a spike first on Live 12 Suite to confirm which of these the API allows.

## Phase 5 — Automation, racks, devices, clips (script 1.13.0)
Re-scoped on 2026-12-28 against the production guides this fork is for (two album build guides and three mixing and mastering cheat sheets). Built and checked on Live 12.4.1.
- Done: `write_automation` and `get_automation`. Session clip envelopes directly; Arrangement automation through a carrier clip, because Live exposes no timeline automation and Arrangement clips refuse envelopes. Times in beats or clock strings, values in parameter units or as displayed, curves (hold, sqrt, squared, log) approximated by points.
- Done: sidechain routing (`get_device_routing`, `set_device_routing`).
- Done: rack building (`edit_rack`: chains, macros, variations, chain selector) and `edit_device` (insert a native device by name on a track or in a chain, duplicate, rename).
- Done: device settings that are not parameters (`get_device_properties`, `set_device_property`): Roar routing mode, Shifter and Spectral Resonator modes, EQ Eight mode, Hybrid Reverb impulse response, and whatever else a device class exposes.
- Done: Simpler sample replacement (`edit_simpler sample_path`).
- Done: clip properties (`get_clip_properties`, `set_clip_properties`), audio files placed on the timeline (`edit_arrangement_clip create_audio`), track monitoring (`set_track_routing monitoring`).
- Done: `find_plugins`, the preflight for third-party plugins.
- Found, and moved to Phase 5c: return and master tracks cannot be automated (no clips to carry it); timeline automation cannot be listed or removed, only sampled and written over; macros cannot be mapped to parameters and variations cannot be named; a variation recall changes only mapped macros; curve handles sent through the API are ignored.
- Spiked, not built: groups from a seed group. On Live 12.4.1 a track created at an index inside a group joins the group; one created at the index just after its last track does not; duplicating a group track copies it with its tracks; deleting a group track deletes its tracks; the last track of a group cannot be deleted. There is still no call to make a group from nothing or to move a track.
- Not done: Wavetable, Drift and Meld settings were not tried live, though `get_device_properties` will list whatever they expose; a written list of what each third-party plugin exposes.
- Dropped: loading a device into a single Drum Rack pad (the guides use no Drum Racks).

## Phase 5b — Session builder (script 1.14.0)
Built and checked on Live 12.4.1. The spec format is in `docs/session-spec.md`.
- Done: a spec file (JSON) describing tracks, buses, returns, devices, parameters, non-parameter settings, sidechains, sends, colours, routing, monitoring, locators and automation. `build_session` writes only what differs, in batches, then reads the set again and reports what still differs. Found by name, so it can be run again after a failure and writes nothing when the set already matches. Never deletes.
- Done: a state table (states with times and fades, rows of values) turned into automation lanes, with a locator per state on request.
- Done: `audit_session`, the same comparison without any write, and `ableton-mcp-session check|audit|build` for a terminal.
- Done on the way, because a real build needed them: sends in dB; `get_structure` lists returns, track kind and colour; locators past the end of the song; dB values on parameters that bottom out at -inf; display values that are rounded ("100 %"); the playhead is put back correctly after several automation reads; parameters report that they are automated.
- Found: timeline automation written through the carrier clip stops just short of its last point, and the parameter then reads as before. State tables therefore require an `end`. A fixed value written to an automated parameter switches the automation off, so the builder never does that. A user's default preset can rename a device as it is inserted, so a device is named in the same batch that inserts it.
- Not done: groups (the guides route to buses and use none; the seed-group route stays in Phase 5c), devices inside rack chains, moving a device that is in the wrong order, and a spec written from one of the production guides (to be done from the cleaned-up guides).

## Guide trial — Threshold Track 1 built from a spec (2026-12-28, script 1.14.1)
The template and Track 1 session of the Threshold guide (V8.2) were written as a spec and built into an empty set on Live 12.4.1: tempo, six returns, five buses with their sidechain compressors, ten routed element tracks, the monitoring master chain, eleven cue-sheet locators and three volume fades. Fixed on the way: compressor ratios as shown ("1.5 : 1", "inf : 1"); stepped knobs Live does not flag as stepped (Glue Compressor's Ratio); plugin devices cannot be renamed, so they are found by plugin name and by being a plugin.
What the guide asks for that a spec cannot do yet, in the order the guide leans on it:
- Levels and sidechain thresholds are given as meter readings (peak dBFS at the track output, dB of gain reduction), not as fader or parameter values. Needs Phase 6.
- Devices inside rack chains (the Sub Bus character path, the Drone Bus three-path split) and macro mapping with Macro Variations T1 to T7. Needs Phase 5c.
- Max for Live devices cannot be inserted by name (Granulator III, Envelope Follower); they need a browser path, and their mappings need 5c.
- Third-party plugin patches live in the plugin's own window.
- MIDI clips with per-note probability and scale mode; audio imports; the Spine session's album-length automation of device parameters from the Rack Sheets.

Added since: a MIDI track's Arrangement clips and their notes (`clips`; a missing clip is created, one that differs is reported and left, nothing is written over a clip), and slow LFOs as automation (`lfo` on a lane: rate, low, high, stretch, with shape, phase, a changing rate and a depth LFO). The guide's rates below about 0.05 Hz are too slow for most instrument LFOs; a lane takes 512 points, so at most 63 cycles. Not yet: per-note probability, audio clips, LFO ends given as display text.

## Phase 5c — Beyond the scripting API
For what the API cannot do. Each route needs a spike before it is promised.
Done first (script 1.16.0, 78 tools): macro mapping by preset file, chosen over generating racks from nothing because Vital, Pigments and Pro-R 2 expose no parameters to Live until they are Configured by hand.
- A rack preset (.adg) is gzipped XML with one element to a line. A mapped parameter carries a `KeyMidi` entry with channel 16 and the macro's number, and its `MidiControllerRange` is the mapped range. Confirmed on Live 12.4.1 by writing a file and moving the macro: Utility gain, EQ Eight frequency and a chain's volume all followed over the range written.
- The user saves the rack once; `rack_preset` reads the file and writes a mapped copy beside it. Live's browser lists a new file in the User Library within about 8 seconds, and it loads like any preset.
- Parameter names and units in the file are not the API's (Utility: `Gain` as a factor in the file, `Output` in dB in the API), and the file holds parameters the API does not list. So targets are named as the file names them.
- A third-party plugin is stored differently (`Vst3Preset`): its Configured parameters are a list of `PluginParameterSettings` with the plugin's own parameter number, a position, `MacroControlIndex` and a 0 to 1 range, and no names. A parameter that was not Configured before saving is not in the file. Saving a preset over an existing name needs Enter in the browser; a set save does not update it.
- Tried on a real guide rack (DRN_Tension: Pigments on two chains, an empty third): chain selector, Pigments fine tune on both chains and both chain volumes mapped to three macros, loaded, and Macro Variations T1 to T7 stored and recalled through the API. A freshly loaded plugin showed a doubtful display text for its mapped parameter (the raw value with the unit), so plugin mappings want a check by ear.
- `rack_preset` also reads and writes the rack's macro variations with their names (`MacroSnapshots`: a name, sixteen macro values 0 to 127, sixteen has-value flags), which Live's API cannot name. Values are the macro's own, not the mapped parameter's units.
- Racks in a session spec (`rack`, `name`, `macros`, `variations`): the build writes the mapped preset, waits for Live's browser to list it, loads it, finds each variation's macro positions from values stated as Live shows them, writes the variations with their names and loads an instrument rack over itself. Built in Live from the DRN_Tension rack; a second build wrote nothing. Found on the way: loading a rack with two large plugins outlasts the ten-second command limit (now sixty for `load_browser_item`), and a rack loaded over itself answers to the same identity.
- Chains (`chains` on `rack_preset` and on a spec's rack): the new rack's chain list is built from saved chains, copied, dropped, renamed, given selector zones, emptied, or taken from another saved rack of the same kind. Tried in Live: a five-chain instrument rack from a two-chain source, with one chain copied, one taken from a rack saved by Live 12.1.5 holding two other plugins, and an empty one; a macro mapped across all three copies of the plugin moved all three.
- The file also holds the macro variations (`MacroVariations`), not yet written.
Found while building a second rack (script 1.16.2): an instrument rack loaded onto a track that already holds one takes its place and keeps the same identity, so a load is now judged by the device's name, variation count and parameter values as well as by new devices. Live's browser keeps a stale entry for a preset renamed in the browser, and a load through that entry does nothing until Live restarts; the builder's error now says so.

**Done (script 1.19.0):** a rack already on a track is compared with the spec by a stamp of its definition that `rack_preset` writes into the preset's info text (`Annotation`): a changed definition is reported, an instrument rack is rebuilt in place, an effect rack is left for the user. This also covers a changed Vital patch. Found: a rack loaded over one that looks the same gives the script nothing to observe ("outcome unknown"), so the old one is renamed first. Still to do for racks: setting a mapped macro so the parameter keeps its saved value; building the rack's chains and devices without a hand-saved source.
- Groups. **Done (script 1.18.0):** a spec track can be of kind `group` and others can name it as their `group`; the builder copies the spec's `seed_group` for each missing group and creates each track at the index of the group's last track. `get_structure` gives each track's kind and `group_index`, `edit_structure` creates at an `index` and duplicates a group with its tracks (the old command refused that after Live had already made the copies). Built in Live: two new groups and five tracks in three groups, in the spec's order; a second build wrote nothing. Left: the seed's own track stays as the last track of every copy (deletion is off; listed in the report), a set with no group at all still needs Ctrl+G once, and groups inside groups are not built.
- Automation the API cannot reach: return and master tracks; removing or listing timeline automation. By set-file patching, or for returns by automating a macro on a regular track that a Max device forwards. **Done by set-file patching (95 tools):** `MCP_Server/set_file.py`, the `set_file` tool, a spec's `set_file` section and `ableton-mcp-session patch` write a patched copy of a saved set; `open_set` opens it. Found: a track's own lanes are `AutomationEnvelopes > Envelopes > AutomationEnvelope` with the parameter's `AutomationTarget` id as `PointeeId` and `FloatEvent`/`BoolEvent` entries (time in beats, the first at -63072000 holding the value before the lane starts); volume and sends are stored as a gain factor (0.0003162 to 1.995), device parameters in the device's own units under the file's tag names. In Live the patched copy played a return's volume, its send and a master device's parameter as written. Still not possible: listing or removing timeline automation in the open set.
- Preset writer: generate rack presets (.adg) with macro mappings, and modulators already mapped to targets inside the same rack; load them through the browser. Unofficial format, tied to the Live version.
  **Done for Live's LFO (script 1.19.0):** `rack_preset` and a spec's rack take `modulators`: each points an LFO in the saved rack at a parameter of the same rack, with Remote or Mod mode and a range. The source must be saved once with the LFO mapped to something inside the rack. Found in Live 12.4.1: the target parameter carries a number (`LomId`) that the LFO's `MxDIdRef` entries name (`obj-7.1::obj-16::obj-5` and `::obj-130` always, `obj-7.1::obj-10` in Mod mode, `obj-7.1::obj-5` in Remote mode); the range must be written to both `TargetMin/Max[11]` and `[7]` or it is ignored; `mode[11]` is 0 for Remote. A target outside the rack is not kept by the preset. Only the LFO's first mapping is handled; Shaper and Envelope Follower are not.
- Our own Max for Live modulator (LFO and envelope follower) whose target is set by the MCP, for mappings across tracks.
  **Done (96 tools):** `MCP_Server/max_modulator.py` generates "MCP Modulator.amxd" (an unfrozen device is a 32-byte header and the patcher as JSON; the code sits in a `v8.codebox`, so there is no file beside it) and the `modulate` tool loads and points it. Tried in Live 12.4.1 on Windows: a parameter in a rack on another track, a send, a track volume; the target is found again when the set is reopened. Found: Live's parameters cannot hold text, so the target is given as numbers and found by position (it must be pointed again after tracks or devices are reordered); the browser lists a Max device without its `.amxd`; `live.remote~ @normalized 1` takes 0 to 1 for any parameter. A session spec states them in a top-level `modulators` list, built as the last phase and audited by the numbers the device holds (tried in Live on the PC: two modulators built, a second build wrote nothing). The modulator passed on the Mac too (`docs/mac-test.md`). Not done: the envelope follower was only tried on a silent track; a released parameter stays at the last value.
- Set-file patching for the master template only: Follow Actions, pre/post sends, real clip fades. **Written, same patcher:** `sends` (the `SendsPre` list, one switch per return), `follow_actions` (a clip's `FollowAction` entry; 4 is Next in the file, the rest follow Live's menu order) and `fades` (`Fades` lengths in beats on Arrangement audio clips). The set loads with them; what Follow Actions and fade lengths look like on screen has not been checked.
- Menu and key driving on the Live machine, kept to a short list: save, Save As, freeze, flatten, export. Separate code for Windows and Mac. **Done on Windows (script 1.18.0, 91 tools): save and export** (`MCP_Server/live_keys.py`; `save_set`, `export_audio`, `export_session`, `ableton-mcp-session export`). Found on Live 12.4.1: the export dialog takes its range from the Arrangement's time selection, and Select Loop (Ctrl+Shift+L, with the Arrangement shown) makes the loop brace that selection, so `set_arrangement_loop` plus three chords exports an exact stretch; the dialog is a window titled "Export Audio/Video", the file dialog a standard one titled "Save Audio File As:" whose name box is an Edit with id 1001 inside a ComboBox; the export window ("Export Audio...") closes when the file is done. A file name typed by keys was cut off part way in a trial when another window took the front, and the rest of it went wherever the focus was; the name is therefore set by a message to the dialog and never typed. Ctrl+S saves and the title loses its star. **Done (script 1.19.0, 93 tools): Save As, Save a Copy, freeze, unfreeze and flatten (`save_set` with a path, `freeze_track`), and the Windows driver sends no keystrokes any more.** Found: Live's menu bar on Windows is a standard menu, so a command is chosen by posting its id (looked up by its label each time) to the main window, with Live in the background; the labels and check marks read from outside are not kept up to date (Freeze Track reads the same on a frozen track, and the same command unfreezes it). Live's own dialogs take Enter and Escape as posted key messages. Live 12.4.1 has Freeze Track and Bounce Track in Place (freeze and flatten in one; a MIDI track comes back as a new audio track with clips named "(Bounce)" and a tail clip, an audio track keeps its identity and loses its devices); there is no separate Flatten. With the Arrangement in focus these act on the time selection, not the selected track: after Select Loop a bounce meant for one track was applied to all and stopped at the first that monitors its input, so the command is chosen from the Session view. A box Live puts up has no title; while it is up the main window is disabled and the Remote Script answers nothing. A long render shows a window titled "Freeze...", during which the script is also silent; 40 minutes of one Granulator voice froze in 160 s. Live saves a set outside a project folder into a new "<name> Project" folder. `select_track` selects a track, switches view, and gives `is_frozen` and `can_be_frozen` (false for a track monitoring its input). Save As proper was taken as far as its dialog in Live (Save a Copy, the same dialog, was run in full). A Mac driver (System Events through osascript) is written and tested offline only. Left: the Mac driver's first run, choosing the rendered track.
- Sample into Granulator III and impulse response into Convolution Reverb Pro. **Done (script 1.19.0, 92 tools):** `device_preset` and a spec device `{preset, name, files}` write a copy of a preset the user saved once, with the file in its slot, and load it. Found: such a preset (`.adv`, gzipped XML) keeps its files in `FileDropList` as `MxDFullFileDrop` entries named `Drop A`, `Drop B` (Convolution Reverb Pro) and `SampleDrop` (Granulator III); Live copies a dropped file into the User Library's `Samples/Imported` and names it relative to the User Library (`RelativePathType` 6) with its size and `OriginalCrc`, which is CRC-16 (polynomial 0x8005, from zero, unreflected) of the file's first 16 KiB. A hand-made preset with a guessed reference and a silent response crashed Live; ones written this way load. Not done: comparing the file a device on a track holds with the spec.
- Third-party plugin internals. **Done for Vital (script 1.18.0, 87 tools; see [vital-patches.md](vital-patches.md)):** a patch in readable units is written as a `.vital` preset, or into the Vital held in a saved rack. Found: Live stores a VST3's state in the preset as hex; Vital's is its preset JSON inside JUCE's wrapper ("VstW", then a "CcnK"/"FBCh" bank chunk coded "Vita", two length fields, a closing block), which rebuilds byte for byte. Vital's slowest LFO is 0.0078 Hz. Pigments, Tranquility and Pro-R 2 keep their state in closed formats and stay as saved.
- Equivalents instead of the real thing: fades and crossfades as volume automation; a reversed clip as a reversed file.
- Hard stops: project sample rate and buffer size (Live preferences); plugins that expose neither parameters nor a writable preset format; installing or licensing plugins.

## Phase 6 — Hearing, measuring, export
Done first, because the guide trial showed levels matter most (script 1.15.0, 77 tools):
- Live's track meters read as dBFS. The meter value runs straight with level: dB = 76 x value - 70, so 0 is -70 dBFS or quieter and 1 is +6. Measured on Live 12.4.1 with a 1 kHz tone at ten levels from 0 to -60 dBFS; every reading was within 0.05 dB. `output_meter_level` lags and is not used.
- `watch_meters` keeps each track's highest reading through meter listeners (the script has no clock of its own between commands). `measure_levels` plays a stretch and reports the peaks. Same on Mac and PC, no audio routing, nothing recorded.
- Live plays from its start marker (`Song.start_time`), not from the playhead: writing `current_song_time` while stopped changes the position shown but not where playback begins, and `continue_playing` resumes from the last stop. Until script 1.16.3 a measurement "from 12:30" therefore played from the marker. `start_playback` with `from_playhead` now moves the marker to the playhead, starts, and puts the marker back.
- A spec can give a track a peak to reach; `stage_levels` / `ableton-mcp-session levels --set` turns its gain device by the difference and confirms.
- Found on the way: creating an Arrangement clip moves the playhead to the clip's start a moment after the call returns, so putting it back at once was undone. `edit_arrangement_clip` now waits two ticks and puts it back again.
- Not possible this way: gain reduction of a compressor (the API does not expose it), true peak, loudness. Those need audio, which is the rest of this phase.

Second part (script 1.17.0, 83 tools):
- Whole-file measurement with no length limit (`measure_audio_file`, `ableton-mcp-audio measure`): the file is read in pieces, so a 24-minute track costs no more memory than a short one. Integrated, short-term and momentary LUFS (BS.1770-4), loudness range, true peak and where it is, format, silence at head and tail, clipped samples, stereo correlation and width, energy in six bands. The figures agree with the two-minute analyser on short signals; an 18-minute 44.1 kHz file took 28 seconds.
- Export checks: `check_audio_file` holds a file against a list of expectations; a session spec lists its `exports` with what each must be, checked by `check_exports` / `ableton-mcp-session exports`. The user still presses Export.
- Reference comparison at matched loudness (`compare_audio_files`): loudness difference, the gain that matches, and the difference per band, in loudness range and in width.
- Recording inside Live, the same on Mac and PC with no outside routing (`capture_audio`, script command `record_arrangement`): an audio track whose input is Resampling records the main output. Found on Live 12.4.1: setting `record_mode` and calling `start_playing` records from the start marker; with a Count-In set in Live, `is_playing` stays false and `is_counting_in` is true until the bar is over, so the script waits that out; the file holds the stretch and nothing else (the new clip's `start_marker` is its place in the bar, not an offset into the file); other armed tracks would record too, so the command refuses while any is armed. **On Windows Live holds a new recording open, denying all other readers, after recording has stopped and the track is disarmed**, so the file cannot be measured at once. A save (Ctrl+S, sent to Live's window) does not release it; closing Live does. **Cropping the clip does** (`Clip.crop()`): Live writes the clip's stretch to a new file in `Samples/Processed/Crop`, lets go of both files, and puts a new clip in the old one's place a tick later. `record_arrangement` crops every take (script 1.18.0), and `capture_audio` measured a take at once on Windows. Not tried on the Mac, where files are not locked this way but the file's header may not be final.
- Clips and slow LFOs in session specs are listed under Phase 5b.

Third part (script 1.18.0, 88 tools):
- A recorded take is cropped by the script, which is what makes its file readable while Live is open on Windows (see above); `capture_audio` measured a take at once in Live.
- The master's loudness as a spec target (`master.loudness`; `stage_loudness` / `ableton-mcp-session loudness --set`): the stretch is recorded onto a Resampling track, measured, the master's gain device turned by the difference and the stretch recorded again. The take is removed from the track each time (`record_arrangement` stop with `keep: false`). In Live: -6.8 LUFS measured, Level turned by -9.2 dB, -16.7 and -15.5 LUFS on the next two passes; a single Vital note differs by about 1 LU between 6-second passes, which the report now says instead of blaming a limiter.

Still to do:
- Setting the export range for the user: done in Phase 5c (`export_audio`, `export_session` mark the stretch and export it through Live's menus).
- Audio-to-MIDI conversion: no guide asks for it; dropped unless that changes.

## Phase 7 — Offline audio preparation (done, 86 tools)
No Live needed; plain file tools. See [audio-preparation.md](audio-preparation.md). `ableton-mcp-audio` gained the actions; the tools are `prepare_audio_file`, `check_file_names` and `licence_log`.
- Stretch by the Paulstretch method (window, factor, pitch, phrase, filters, a seed so a render can be made again exactly), tape pitch-down, normalise to a peak or a loudness, reverse.
- Impulse responses: cut at the pop and at the noise floor, or where told for a decay harvested from a finished track; tail faded, peak set.
- True silence: a stretch of a file zeroed, or a file of zeros; measuring now tells an exactly-zero tail from a very quiet one.
- Joined files for the two-sample granular technique, with the position of each join.
- Naming checks by pattern; a licence log (CSV) and a check that every recording in a folder is on record and free to release.
- Tried on a real file: 4 seconds stretched 200 times with a 3-second window in 8 seconds.

Not built: formant-preserving pitch shift and spectral gating (the guides name iZotope RX and Max for Live for those); a limiter; files longer than about half an hour at 48 kHz stereo, since everything is held in memory.

## Not planned
- Live 10 / Python 2.7 support.
- Publishing: personal use only. No PyPI release, no upstream PRs; the server runs from this local checkout.
- Linux support.

## Decisions
- Live 12 Suite; personal use only; telemetry and dataset recording removed first.
- Both layouts supported: Claude and Live on the same machine, and Claude on one machine driving Live on the other.
- Phase order stands for now (correctness before features); revisit after Phase 2.
- 2026-12-28: the end goal is to carry out most of the setup in the user's production guides (album build guides and mixing and mastering cheat sheets). Phases 5 to 7 were re-scoped and 5b and 5c added from a gap review against those documents.