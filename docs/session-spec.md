# Session specs

A session spec is a JSON file that says what a Live set should contain: tracks, return tracks, devices and their settings, sends, colours, MIDI clips, locators and automation, and what its exported files must be. Tools and one command work from it.

- `audit_session` compares the open set with the spec and changes nothing.
- `build_session` writes what differs, then checks the result.
- `ableton-mcp-session check|audit|build spec.json` does the same from a terminal. `check` only checks the file and needs no Live. Add `--target NAME` for a Live on another machine and `--json` for the raw report. The exit code is 0 when the set matches, 1 when it does not, 2 when the spec is wrong or the build was refused.

`examples/session-spec-example.json` is a small complete spec.

## How a build behaves

- **Things are found by name.** A track, return or device that already has the name in the spec is kept, and only settings that differ are written. Building twice writes nothing the second time. A build that stopped part way is continued by running it again.
- **Nothing is deleted.** Tracks the spec does not name are left alone and listed in the report as `not_in_spec`. Extra devices on a track are ignored.
- **It refuses before writing** when Live is playing, when a name the spec uses belongs to two tracks in Live, when a send or automation names something that is in neither the spec nor Live, or when a plugin that has to be loaded is not installed. A spec with mistakes is refused with every mistake listed.
- **Order of work:** tempo, tracks and returns, devices, settings, clips, locators, automation. Each step goes to Live in batches, and each batch is one undo step. After each step the set is read again.
- **If Live refuses something** the build stops there. The report's `failed` says where and why; `applied` lists what was done before it.

New tracks are added after the existing ones, in the order of the spec. Tracks cannot be moved through Live's API, so order is not part of a spec. Groups are, by a detour: see Groups.

## The report

| Field | Meaning |
|---|---|
| `complete` | `true` when nothing differs and nothing failed |
| `differences` | each has `where`, `field`, `wanted`, `found`, `fixable`, and a `reason` when it cannot be fixed from here |
| `applied` | what a build did: `where` and `what` |
| `failed` | where a build stopped, or `null` |
| `skipped` | what could not be checked (automation is read only while Live is stopped) |
| `manual` | the spec's own list of steps for a person |
| `not_in_spec` | tracks in Live that the spec does not name |

## Top level

| Field | Value |
|---|---|
| `name` | a title for the report |
| `tempo` | BPM. Left out, the set's tempo is kept |
| `tracks` | list of tracks |
| `returns` | list of return tracks |
| `master` | settings for the main track |
| `locators` | list of `{"time", "name"}` |
| `automation` | list of automation lanes |
| `state_table` | a table of states turned into automation |
| `manual` | list of strings: steps this tool cannot do, repeated in every report |
| `measure` | the stretch that is played to measure levels: `{"from": time, "seconds": n, "tolerance_db": 0.5}`. Required when a track has a `level` |
| `exports` | the files the session is exported to and what each must be. See Exports |
| `seed_group` | the name of a group in the set that new groups are copied from. Needed when a group of the spec is not in the set yet. See Groups |

`note` is allowed in any object and is ignored. Any other unknown field is an error.

**Times** are beats as a number, or a clock string: `"1:30"`, `"1:30.5"`, `"1:02:30"`. Clock strings are converted at the spec's tempo (or the set's, if the spec has none) and are wrong if the tempo changes along the way.

**Values** of parameters, sends and automation points are either a number in the parameter's own units, or text as Live shows it: `"-6 dB"`, `"350 Hz"`, `"1.5 kHz"`, `"40 %"`, `"-inf dB"`. Text is compared with what Live displays, so `"-6 dB"` matches a display of `-6.0 dB`.

## Tracks

| Field | Value |
|---|---|
| `name` | required, unique in the spec |
| `kind` | required: `midi`, `audio` or `group`. A bus is an audio track that other tracks send their output to |
| `group` | the name of the group track (a track of this spec with kind `group`) this track is in. See Groups |
| `color_index` | 0 to 69, Live's palette |
| `volume_db` | fader level in dB, or `"-inf"` |
| `panning` | -1 (left) to 1 (right) |
| `mute` | `true` or `false` |
| `output` | where the track's audio goes, as Live names it: another track's name, `"Main"`, `"Sends Only"` |
| `input` | the input source, as Live names it |
| `monitoring` | `in`, `auto` or `off` |
| `sends` | `{"return name": level}` |
| `devices` | list of devices, in chain order |
| `level` | the peak the track should reach at its output: `{"peak_db": -12}`. See Levels. Also for returns |
| `clips` | MIDI clips in the Arrangement, with their notes. MIDI tracks only. See Clips |

Return tracks take `name`, `color_index`, `volume_db`, `panning`, `mute` and `devices`. `master` takes `volume_db`, `panning` and `devices`.

A track of the wrong kind that already has the name is reported and left as it is: Live cannot change a track's kind.

### Groups

```json
"seed_group": "Default Group",
"tracks": [
  {"name": "Drones", "kind": "group", "volume_db": -3, "devices": [{"device": "Utility", "name": "Level"}]},
  {"name": "Drone A", "kind": "audio", "group": "Drones"},
  {"name": "Drone B", "kind": "midi", "group": "Drones"}
]
```

Live has no call that makes a group or moves a track. Two things it does do are enough: duplicating a group copies it with its tracks, and a track created at the place of a track inside a group joins that group. So:

- **Keep one seed group in your template**: a group holding one track (select a track, Ctrl+G). `seed_group` is its name. It is never changed.
- A group of the spec that is not in the set is made as a copy of the seed and given its name. A group that is already there is used as it is.
- Each track with `group` is created inside its group, in the spec's order.
- Every copy brings the seed's own track along, and it stays as the last track of the new group. The report lists these ("in the group ... but not in the spec"); delete them by hand, or leave them. Keep the seed's track empty so the copies cost nothing.
- A track that exists but sits outside its group, or inside one it should not be in, is reported and left: drag it by hand, or rename it and build again.
- A group track takes `color_index`, `volume_db`, `panning`, `mute`, `output`, `sends`, `devices` and `level`; it has no `input`, `monitoring` or `clips`. A track made inside a group sends its output to the group, as in Live.
- A group inside a group is not built.
- Without a seed in the set, the groups and their tracks are reported with the reason and nothing is made in their place.

**Return names.** Live puts a letter before a return's name: a return named `Hall` shows as `A-Hall`. A spec can use either form anywhere.

## Devices

| Field | Value |
|---|---|
| `device` | one of Live's own devices, by its name in the browser: `"Utility"`, `"EQ Eight"`, `"Compressor"` |
| `plugin` | a third-party plugin, by its name in Live's plugin browser. Exactly one of `device` and `plugin` |
| `name` | the name the device is given, and found by. Needed when a track has two of the same device. Not for plugins: Live keeps a plugin device's own name, so a plugin is found by its plugin name |
| `parameters` | `{"parameter name": value}`, with names as `get_device_chain` lists them |
| `properties` | `{"setting": value}` for settings that are not parameters, as `get_device_properties` lists them. Text chooses an option by name |
| `sidechain` | `{"from": track name, "channel": "Post FX", "on": true}` |

A device can also be a whole rack built from one you saved (see Racks) or a Max for Live device loaded with its audio file (see Devices that play a file). A missing device is inserted at the end of the chain and named. A device that is present but in the wrong order is reported, not moved. Devices inside racks are not set one by one; a whole rack is built as described under Racks.

Parameter names are Live's, not the labels on the device: Utility's gain is `Output`. A name the device does not have is reported together with the names it does have.

A plugin's parameters are whatever the plugin publishes to Live. Many publish none until they are configured in the plugin's own window, so plugin settings mostly belong in `manual`.

## Racks

Live's API cannot map a macro. A rack is therefore built from one you saved once by hand: its chains and devices as you made them, with no macros mapped. The build writes a new preset beside it with the mappings, loads that, and stores the variations.

```json
{"rack": "Presets/Instruments/Instrument Rack/DRN_Tension source.adg",
 "name": "DRN_Tension",
 "macros": [
   {"index": 0, "name": "Chain", "targets": [{"path": [], "parameter": "ChainSelector", "min": 0, "max": 3}]},
   {"index": 2, "name": "Level", "targets": [{"path": [0, "mixer"], "parameter": "Volume", "min": 0.25, "max": 1},
                                             {"path": [1, "mixer"], "parameter": "Volume", "min": 0.25, "max": 1}]}],
 "variations": [
   {"name": "T1", "macros": {"Chain": "0", "Level": "-4.0 dB"}},
   {"name": "T7", "macros": {"Chain": "3"}}]}
```

### Preparing the saved rack

Done once for each rack layout (its chains and the devices in them), not for each track:

1. Build the rack in Live: the chains, their names and zones, and the devices in each chain with their patches. Map no macros.
2. For each third-party plugin parameter a macro will move: click Configure on the plugin's title bar, move that control in the plugin's window so it appears in Live's device panel, and click Configure again.
3. Save the rack with the disk icon on its title bar and press Enter in the browser. Saving the set does not write the preset.
4. Read it with the `rack_preset` tool (action `read`) to see the paths and parameter names the mappings use. A plugin parameter is listed as `id:<number>` with `live_parameter_index`, its place in the plugin's parameter list in Live.

The same saved rack can be used on any number of tracks and in any number of specs, each with its own `name`, mappings and variations.

### Building chains from saved pieces

With `chains`, a rack's layout need not be saved by hand either. Save each instrument patch once as a one-chain rack (the piece), then state the chains wanted:

```json
"chains": [
  {"chain": 0, "name": "G4", "zone": 0},
  {"chain": 0, "name": "G4 again", "zone": 1},
  {"chain": 0, "preset": "Presets/Instruments/Instrument Rack/Vital pad.adg", "name": "Pad", "zone": 2},
  {"chain": 0, "empty": true, "name": "Off", "zone": 3}]
```

A chain can be taken any number of times, from the rack itself or from another saved rack of the same kind (instrument with instrument, audio effect with audio effect). `empty` takes a chain without its devices, for a silent position. `zone` is the chain's place on the chain selector. A copied chain is identical to the one it came from: what differs between two copies (a transposition, say) has to be a Configured parameter that a macro moves, or be saved as its own piece. Mappings a piece already had come with it.

| Field | Value |
|---|---|
| `rack` | the saved rack, as `Presets/.../name.adg` in Live's User Library. It is never changed |
| `name` | the built preset's file name, and the name the rack has on the track and is found by. Not the saved rack's own name |
| `macros` | the mappings (may be left out when the rack only carries `plugins`), as the `rack_preset` tool takes them, each with a `name`. Read the saved rack with `rack_preset` (action `read`) for the paths, parameter names and file units to use |
| `chains` | optional: the built rack's chains in order, each taken from a saved chain: `{"chain": index, "preset": another saved rack (left out: this one), "name", "zone": n or [low, high], "empty": true}`. Left out, the rack keeps the chains it was saved with. Macro `path`s count the new chains |
| `variations` | macro variations in order: `{"name", "macros": {macro name: value}}`. Text is a value as the macro shows it in Live (`"-4.0 dB"`); a number is the macro's own position, 0 to 127. A macro left out is not stored in that variation |
| `parameters` | macro positions to set after loading, by macro name, as for any device |
| `plugins` | optional: patches for Vital instances in the rack, `[{"device": [chain, device], "vital": {a patch}}]`. See [vital-patches.md](vital-patches.md). A rack needs `macros`, `plugins` or both |

Notes:

- A third-party plugin's parameter can only be mapped if it was Configured in Live before the rack was saved. Save a preset with the disk icon and Enter; saving the set does not update it.
- A text value is found by loading the rack, setting the macro and reading its position back, then writing the file again with the variations. An instrument rack is then loaded over itself, so the rack on the track has the variations with their names. An effect rack is not loaded twice (that would add a second one): its variations are stored through Live, which cannot name them, and the names are in the preset file only. The report says so.
- A rack that is already on the track is not rebuilt. If it holds another number of variations than the spec, that is reported; delete the rack and build again.
- Live cannot be asked what a macro is mapped to, so a rack on the track is compared by what it was built from: every preset the builder writes carries a stamp of the spec's definition (source, macros, variations, chains, plugin patches) in the rack's info text. When the spec's rack changes afterwards, an audit reports its `definition` as differing. A build then rebuilds an **instrument rack** and loads it in the old one's place (the old one is first renamed "... (being replaced)"). An effect rack is reported and left, because loading it again would add a second one: delete it in Live and build again.
- `modulators` points Live's LFO device, inside the rack, at a parameter of the same rack: `[{"path": [chain, device] of the LFO, "target": {"path": [chain, device], "parameter": name}, "mode": "modulate" or "remote", "min": 0-100, "max": 0-100}]`. Parameter names are those `rack_preset` read lists. `remote` takes the parameter over and sweeps it between min and max percent of its range; `modulate` adds to the value you set. Mode and range left out stay as the saved rack has them. Save the source rack once with the LFO mapped to any parameter inside the rack; a target outside the rack cannot be kept by a preset. One mapping per LFO.
- A rack with no stamp (built before stamps, or by hand) is never rebuilt on this ground. A macro the spec names that the rack on the track does not have is reported.
- What you change by hand in a rack on the track is not seen, and a rebuild replaces it.
- A rack holding large plugins can take most of a minute to load.

## Modulators

Live's own LFO reaches only what sits in its own rack (see `modulators` under Racks). For a parameter anywhere else, a spec states the MCP's own Max for Live modulator, an LFO or an envelope follower, by where it sits and what it moves:

```json
"modulators": [
  {"on": "Bass", "name": "Filter LFO",
   "target": {"track": "Pad", "device": "Auto Filter", "parameter": "Frequency"},
   "shape": "triangle", "rate": 0.1, "min": 20, "max": 60},
  {"on": "Kick", "name": "Duck",
   "target": {"return": "Hall", "mixer": "volume"},
   "source": "envelope", "attack": 5, "release": 250, "gain": 6, "min": 100, "max": 40},
  {"on": "Bass", "name": "Throw", "target": {"track": "Pad", "send": "Hall"}, "rate": 0.25}
]
```

- `on` is the track the device sits on, one of the spec's tracks. `name` is the device's name there (`MCP Modulator` when left out); two on one track need two names.
- `target` names one of `track`, `return` or `master: true`, and then one of: `device` (a device's name on that track) with `parameter`; `device_path` with `parameter`, for a device inside a rack, as `[device, chain, device]`; `mixer` (`volume` or `pan`); or `send` (the return's name).
- `source` is `lfo` (the default) or `envelope`, which follows the sound of the track the modulator sits on. `shape` is `sine`, `triangle`, `saw_up`, `saw_down` or `square`; `rate` is in Hz, 0.01 to 20. `min` and `max` are percent of the parameter's range; `max` below `min` turns the movement over. `attack` and `release` are in ms and `gain` in dB, for the envelope follower.
- Modulators are built last, when everything they point at exists. The device finds its target by position, so an audit compares the numbers it holds with where the names are now: after a track or device is moved, the modulator shows as a difference and the next build points it again.
- The modulator takes the parameter over. Live greys it out and it cannot be set or automated meanwhile, so do not also give that parameter a value, an automation lane or a level target in the spec.
- The device file must be in Live's User Library: `ableton-mcp-install-script`, on the machine Live runs on, puts it there. It needs Max for Live.

## What only the set file can hold

Four things have no place in Live's scripting interface, and so cannot be written into the open set: automation on return tracks and the master (they have no clips to carry it), a send's pre/post switch, a clip's Follow Action, and an Arrangement audio clip's fades. All four are plain entries in the set file. The spec lists them under `set_file`, and the `patch` action writes them into a **copy** of a saved set, which you then open:

```
ableton-mcp-session patch spec.json --from "C:\\Music\\Threshold\\Threshold.als" --to "C:\\Music\\Threshold\\Threshold v2.als"
```

```json
"set_file": {
  "automation": [
    {"track": "A-Reverb", "parameter": "volume", "points": [{"time": 0, "value": -24}, {"time": 64, "value": -6}]},
    {"track": "A-Reverb", "parameter": {"send": "B-Delay"}, "points": [{"time": 0, "value": "-inf"}, {"time": 128, "value": -10}]},
    {"track": "master", "parameter": {"device": "Level", "parameter": "Gain"}, "points": [{"time": 0, "value": 0.25}, {"time": 32, "value": 0.7}]}],
  "sends": [{"return": "B-Delay", "pre": true}],
  "follow_actions": [{"track": "Texture", "clip": "Rain", "after": 16, "a": "other", "b": "again", "chance_a": 70, "chance_b": 30}],
  "fades": [{"track": "Field", "clip": "Wind", "in": 2, "out": 8}]
}
```

- The set that is read is never changed, and a file that exists is never written over. Save the open set first (or a copy: `save_set` with `copy`), patch that file, and open the result (`open_set`, or File > Open Live Set).
- `track` is a track's name as Live shows it (`A-Reverb` for a return), or `master`. Regular tracks can be automated this way too.
- `parameter` is `volume`, `panning`, `{"send": return name}` or `{"device": name, "parameter": name}`. `time` is in beats.
- Volume and send values are in dB (`"-inf"` for off, +6 at most for a volume). A switch takes `true` or `false`.
- Any other value is in **the file's own units, under the file's own names**, which are not always what Live shows: Utility's gain is `Gain` and is a factor (0.5 is -6 dB), where Live's device and the `parameters` of a spec say `Output` in dB. The `set_file` tool with action `read` lists every device's parameter names; a value out of range is refused with the range.
- A lane that is already there is replaced. Between two points the line is straight in the file's units, so a long fade in dB bends (halfway from -24 to -6 dB reads -14 dB): give points in between where it matters.
- A device is found by the name you gave it, a plugin by its own name; devices inside racks are not reached (a rack's macros are, by their names).
- `follow_actions`: `after` is in beats; `a` and `b` are `stop`, `again`, `previous`, `next`, `first`, `last`, `any` or `other`, with chances from 0 to 100. Every clip of that name on the track gets it.
- `fades`: for audio clips in the Arrangement, lengths in beats, together no longer than the clip.
- The format is not published. It was read from sets saved by Live 12.4.1, only lines of these kinds are changed and every other byte is kept. Tried in Live: return volume, a return's send and a master device's parameter play back as written, and a pre-fader send and fades load. Follow Actions and the fade lengths have not been checked on screen yet.

## Devices that play a file

Convolution Reverb Pro (its impulse response) and Granulator III (its sample) are Max for Live devices, and Live's scripting interface cannot hand them a file. A preset can: the device's preset file names the file in a slot. So the device is saved once by hand, and the builder writes a copy of that preset with the spec's file in the slot and loads it.

Once per device, in Live:

1. Put the device on any track and drop any audio file of yours onto its display, so the device shows the file's name.
2. Press the disk icon in the device's title bar and name the preset, for example `ConvPro_Source`. Live writes it to `Presets/Audio Effects/Max Audio Effect/` (an instrument: `Presets/Instruments/Max Instrument/`) in the User Library. Every other setting of the device is saved with it and carried into each copy.

```json
{"preset": "Presets/Audio Effects/Max Audio Effect/ConvPro_Source.adv", "name": "IR T1",
 "files": {"Drop A": "G:\\Music\\IR\\IR_T1_Perihelion.wav"},
 "parameters": {"Dry/Wet": "30 %"}}
```

| Field | Value |
|---|---|
| `preset` | the saved preset, as `Presets/.../name.adv` in the User Library. It is never changed |
| `name` | the name of the new preset and of the device on the track, by which it is found on the next build |
| `files` | `{slot: file}`. Convolution Reverb Pro has `Drop A` and `Drop B` (its A and B responses), Granulator III has `SampleDrop`; the `device_preset` tool with action `read` lists a preset's slots. A file is a full path on the Live machine, or a path inside the User Library (`Samples/...`) |
| `parameters` | as for any device, set after loading |

- A file from outside the User Library is copied into its `Samples/Imported` folder, which is what Live itself does when it saves such a preset. The same file is copied once; a different file of the same name is refused, so name files apart.
- The reference is written the way Live 12.4.1 writes it (the path inside the User Library, the file's size, and a checksum of its first 16 KiB). The format is not published; it was read from presets Live saved.
- A preset that does not exist, or a slot it does not have, refuses the build before anything is written.
- A device that is already on the track is not rebuilt, and which file it holds is not compared with the spec: delete the device and build again to change its file.
- A silent file is refused by the tool. Do not hand-edit these presets: a hand-made one with a guessed reference and a silent response took Live down in a trial.

## Clips

A MIDI track can list the clips it holds in the Arrangement:

```json
{"name": "Sub", "kind": "midi",
 "clips": [{"name": "Sub F#1", "start": "0:00", "end": "24:00", "notes": [{"pitch": "F#1"}]}]}
```

| Field | Value |
|---|---|
| `name` | required. A clip is found by its name and its start |
| `start`, `end` | required: where the clip lies in the song, as times |
| `notes` | required, at least one: `{"pitch", "start", "length", "velocity"}` |

A note's `pitch` is a MIDI note number (0 to 127) or a note name. **Note names count middle C as C4** (MIDI 60), so `F#1` is MIDI 30, 46.25 Hz. Live's own piano roll calls middle C "C3" and shows the same key as `F#0`. `start` is a time counted from the start of the clip (left out: the clip's start); `length` is how long the note lasts (left out: to the end of the clip); `velocity` is 1 to 127 (left out: 100). So `{"pitch": "F#1"}` is one note held for the whole clip.

- A clip that is missing is created with its notes.
- A clip that is there but ends elsewhere, or holds other notes, is reported and left alone: notes are not removed from here. Change it in Live, or delete the clip and build again.
- Nothing is written over a clip. If another clip lies where the spec puts one, that is reported with the clip's name.
- Clips of one track may not overlap. Audio clips are not part of a spec.

## Automation

```json
{"track": "Drone Bus", "parameter": "volume",
 "points": [{"time": "0:00", "value": "-inf dB", "curve": "sqrt"}, {"time": "0:30", "value": "-6 dB"}]}
```

`parameter` is `"volume"`, `"panning"`, `{"send": "return name"}` or `{"device": "device name", "parameter": "parameter name"}`. A point's `curve` shapes the stretch to the next point: `linear` (default), `hold`, `sqrt`, `squared` or `log`.

### Slow LFOs

A lane can give an `lfo` instead of `points`. The wave is worked out here and written as automation, for movement too slow for an instrument's own LFO (a drift of a few cents over four minutes, a swell every two):

```json
{"track": "Sub", "parameter": {"device": "SUB_Core", "parameter": "Pitch drift"},
 "lfo": {"from": "0:00", "to": "24:00", "rate_hz": 0.004, "low": 31.75, "high": 95.25}}
```

| Field | Value |
|---|---|
| `from`, `to` | required: the stretch of the song |
| `rate_hz` | required: cycles per second, 0.0001 to 20. 0.004 Hz is one cycle in 4 min 10 s |
| `low`, `high` | required: the two ends of the swing, as numbers in the parameter's own units (a macro: 0 to 127) |
| `shape` | `sine` (default) or `triangle` |
| `phase` | where in its cycle the wave starts, 0 to 1. 0 (default) starts at the middle going up; 0.25 starts at `high`, 0.75 at `low` |
| `to_rate_hz` | the rate at `to`, when it should change steadily along the way |
| `depth_lfo` | `{"rate_hz", "amount"}`: a second, slower wave that takes the swing down by up to `amount` (0 to 1) of itself and back |

- The wave is written as 16 points a cycle joined by straight lines, which follows a sine to within 2 % of the swing. One lane takes at most 512 points, so at most 63 cycles: a faster or longer wave is refused, and belongs in the instrument's own LFO.
- `low` and `high` are numbers, not display text. For a macro, work out the positions from the macro's range: a macro that moves a pitch by ±4 cents over its travel gives ±2 cents between 31.75 and 95.25.
- Like any automation, the wave stops just short of `to`.

Things to know, all found on Live 12.4.1:

- Only regular tracks can be automated in the open set. Return and master tracks are automated by patching the set file: see "What only the set file can hold".
- The track needs one empty Session slot while the automation is written.
- **The automation stops just short of its last point.** From there on the parameter reads as it did before. To keep a value, end the lane with a second point of that value at the time it should be held to. State tables do this for you.
- Automation cannot be removed or listed through Live's API. It is checked by reading the parameter at a few of the spec's times, which moves the playhead and puts it back.
- A track may be named here without being in `tracks`: a spec can hold only automation for a set that already exists.
- A fixed value is never written to a parameter that has automation, because Live would switch the automation off. If the spec automates the parameter, the lane is what gets checked. If it does not, the difference is reported and left.

## State tables

A state table is the shorter way to write automation that moves between a few named states.

```json
"state_table": {
  "states": [{"name": "Dark", "time": "0:00"},
             {"name": "Rise", "time": "1:00", "fade": "0:30"},
             {"name": "Leave", "time": "3:00", "fade": "0:45"}],
  "end": "4:00",
  "locators": true,
  "rows": [
    {"track": "Drone Bus", "parameter": "volume", "values": ["-inf dB", "-6 dB", "-inf dB"], "curve": "sqrt"},
    {"track": "Drone", "parameter": {"send": "Hall"}, "values": ["-12 dB", null, "-3 dB"]}
  ]
}
```

- A state starts at its `time`. The move into it starts then and takes its `fade`; without a fade the value steps.
- Each row has one value per state. `null` means "as in the state before".
- `curve` shapes a row's fades.
- `end` is required: the last state is held until then.
- `"locators": true` also places a locator named after each state.

## Levels

A level target says what peak a track should reach at its output, after its devices and fader, in dBFS:

```json
"measure": {"from": "12:30", "seconds": 30},
"tracks": [
  {"name": "Drone", "kind": "midi",
   "devices": [{"plugin": "Vital"}, {"device": "Utility", "name": "Level"}],
   "level": {"peak_db": -12}}
]
```

Levels are read from Live's meters, and meters only move while Live plays. So they are a step of their own, not part of `audit` or `build` (both say "not checked: levels"):

```
ableton-mcp-session levels spec.json          # play the window, compare each peak with its target
ableton-mcp-session levels spec.json --set    # also turn the gain devices, then play once more to confirm
```

The tool is `stage_levels`, with `apply` for `--set`.

- `measure.from` and `measure.seconds` (at most 300) say what is played. Pick a stretch where every track with a target sounds at the level the target means. The set is heard while it plays.
- A track within `tolerance_db` (0.5 unless given) of its target is `ok`.
- With `--set`, a track that is off has one device turned by the difference: the device named `Level` and its parameter `Output` (a Utility), unless `level` says otherwise with `device` and `parameter`. The window is then played once more and the new peak reported.
- The gain device should be the last thing that changes the level. If something after it holds the level (a limiter, a compressor), the peak does not follow the gain; that is reported as `off` with the reason, and not tried again.
- A track that made no sound is `silent` and left alone. A gain that is automated is left alone too.
- Fader automation moves the peak. Measure where the fader is where the target assumes it to be.
- The meter reads from -70 to +6 dBFS and is Live's peak meter: steady material reads within about 0.1 dB, a very short transient can read low, and it is not a true-peak or loudness figure.

## Master loudness

The master can be given a loudness to reach. Loudness (LUFS) is not something a meter shows: a stretch of the set is recorded inside Live and the file is measured.

```json
"tracks": [{"name": "Print", "kind": "audio", "input": "Resampling", "monitoring": "off"}],
"master": {
  "devices": [{"device": "Utility", "name": "Level"}],
  "loudness": {"lufs": [-20, -16], "true_peak_max_dbtp": -1, "from": "4:00", "seconds": 60, "capture": "Print"}
}
```

```
ableton-mcp-session loudness spec.json          # record the stretch, compare its loudness with the target
ableton-mcp-session loudness spec.json --set    # also turn the master's gain device, then record once more to confirm
```

The tool is `stage_loudness`, with `apply` for `--set`. `audit` and `build` say "not checked: loudness".

| Field | Meaning |
|---|---|
| `lufs` | the integrated loudness wanted: one number (met within `tolerance`, 0.5 LU unless given) or a range `[low, high]`. A range is aimed at its middle |
| `from`, `seconds` | the stretch that is recorded (at most 3600 s). It is heard while it records, and the run takes that long, twice with `--set` |
| `capture` | an audio track of the spec to record onto. Give it `"input": "Resampling"` and `"monitoring": "off"`; it must have no clip in the stretch |
| `true_peak_max_dbtp` | optional. A master that is in range but peaks above this is reported as `peak`: at that loudness it needs a limiter, which is yours to set |
| `device`, `parameter` | the gain to turn: the device named `Level` and its parameter `Output` (a Utility) unless given |

- The take is taken off the capture track again once it is measured, so the same stretch can be recorded as often as needed. Its files stay in the project's `Samples/Recorded` and `Samples/Processed/Crop`; clear them out when you are done.
- Loudness of a short stretch is the loudness of that stretch. For a figure that means the track, record the whole of it, or measure the export (below).
- The gain device should come after anything that reacts to level. If the loudness does not follow the gain (a limiter or compressor after it), that is reported with the reason and not tried again.
- Sound that is not the same on each pass (free-running oscillators, slow LFOs, random modulation) gives a different figure each time: about 1 LU over 6 seconds of a single synth note in the trial. That is reported as such; a longer stretch or a range settles it.
- Live must run on the machine of the MCP server, which reads the recorded file.

## Exports

Live has no call that exports. The spec says what each file must be, and the `exports` action measures the files against that; Live is not needed for it. The files are made by you, or, on Windows, by the `export` action below, which works Live's export dialog for you.

```json
"exports": [
  {"name": "Track", "file": "01 PERIHELION.wav",
   "expect": {"length": "24:00", "lufs": [-22, -20], "true_peak_max_dbtp": -1, "sample_rate": 48000, "bit_depth": 24}},
  {"name": "Transition stem", "file": "T1_OUT_4min.wav",
   "expect": {"length": "4:00", "peak_max_dbfs": -6}}
]
```

```
ableton-mcp-session exports spec.json --folder /path/to/the/exported/files
```

Without `--folder` the files are looked for beside the spec. The tool is `check_exports`. A file that is not there yet is reported as not exported yet; `audit` and `build` say "not checked: exports".

### Making the files (Windows)

Give an export the stretch of the Arrangement it is, with `from` and `to` (times, as anywhere in a spec):

```json
{"name": "Transition stem", "file": "T1_OUT_4min.wav", "from": "20:00", "to": "24:00", "expect": {"length": "4:00"}}
```

```
ableton-mcp-session export spec.json --folder /mnt/c/Music/Out     # or C:\Music\Out
```

The tool is `export_session`; `export_audio` exports one stretch to one file, and `save_set` saves the set. For each export with a stretch whose file is not in the folder yet:

1. the loop brace is put on the stretch (and put back afterwards), the Arrangement is shown;
2. Edit > Select Loop and File > Export Audio/Video are chosen from Live's menu, and the export dialog is confirmed;
3. the file name is put straight into the save dialog (it is not typed) and the dialog's Save button pressed;
4. the action waits until Live's export window is gone and the file is there.

- **The export dialog's own settings are used as they are**: Rendered Track, sample rate, bit depth, Normalize, dither. Live remembers them from the last export, so set them once by hand. The `exports` action then tells you if a file came out at the wrong rate or depth.
- A file that is already there is never written over; delete or move it to export again.
- An export without `from` and `to` is yours to make (a single track's stem, for instance: the rendered track is not chosen for you).
- On Windows all of this is done by messages to Live's own windows: no keystroke is sent, Live can stay in the background, and you can go on working in another program. If Live shows anything unexpected the action stops, names the window and leaves it for you.
- It needs Live with no other window of its own open (close plugin windows and Preferences first), and stopped.
- Windows (also when the server runs in WSL), and the Mac through System Events: there Live is brought to the front, the program running this must be allowed under System Settings > Privacy & Security > Accessibility, and the folder is a Mac path. The Mac driver has not yet been run against Live. The MCP tools are off unless the server runs with `ABLETON_MCP_KEYS=on`; the command line needs no switch.

### What a file must be

Each export has a `name`, a `file` (a plain file name) and `expect`, an object of checks:

| Check | Value |
|---|---|
| `sample_rate`, `bit_depth`, `channels` | whole numbers. A 32-bit float file has `bit_depth` 32 |
| `length` | seconds or a clock string, within `length_tolerance_s` (0.05 unless given) |
| `lufs` | integrated loudness: a figure, within `lufs_tolerance` (0.5 unless given), or `[low, high]` |
| `true_peak_max_dbtp` | the highest true peak allowed (4x oversampled) |
| `peak_max_dbfs` | the highest sample peak allowed |
| `head_silence_max_s` | at most this much silence before the sound starts |
| `tail_silence_min_s`, `tail_silence_max_s` | silence after the sound ends. Silence is below -70 dBFS |
| `file_name` | the file's name, or a pattern such as `T?_OUT_4min.wav` |
| `mono_compatible` | `true`: the low end must not cancel when the channels are summed |

A file with samples at full scale fails whether or not anything else was asked.

The same measuring is there for any file, outside a spec:

```
ableton-mcp-audio measure FILE
ableton-mcp-audio check FILE --expect '{"lufs": [-22, -20], "true_peak_max_dbtp": -1}'
ableton-mcp-audio compare FILE REFERENCE
```

`compare` gives the loudness difference, the gain that would match the two, and how they differ in six frequency bands, loudness range and stereo width once loudness is out of the picture. The tools are `measure_audio_file`, `check_audio_file` and `compare_audio_files`. All of them read a file of any length in pieces; loudness is BS.1770-4.

To measure a stretch of the set without exporting it, `capture_audio` records it onto an audio track of the set (input: Resampling for the main output) and measures the recording. The take is cropped in Live, which gives it a file that can be read at once (Live on Windows keeps the recording itself locked until it closes).
