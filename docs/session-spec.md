# Session specs

A session spec is a JSON file that says what a Live set should contain: tracks, return tracks, devices and their settings, sends, colours, locators and automation. Two tools and one command work from it.

- `audit_session` compares the open set with the spec and changes nothing.
- `build_session` writes what differs, then checks the result.
- `ableton-mcp-session check|audit|build spec.json` does the same from a terminal. `check` only checks the file and needs no Live. Add `--target NAME` for a Live on another machine and `--json` for the raw report. The exit code is 0 when the set matches, 1 when it does not, 2 when the spec is wrong or the build was refused.

`examples/session-spec-example.json` is a small complete spec.

## How a build behaves

- **Things are found by name.** A track, return or device that already has the name in the spec is kept, and only settings that differ are written. Building twice writes nothing the second time. A build that stopped part way is continued by running it again.
- **Nothing is deleted.** Tracks the spec does not name are left alone and listed in the report as `not_in_spec`. Extra devices on a track are ignored.
- **It refuses before writing** when Live is playing, when a name the spec uses belongs to two tracks in Live, when a send or automation names something that is in neither the spec nor Live, or when a plugin that has to be loaded is not installed. A spec with mistakes is refused with every mistake listed.
- **Order of work:** tempo, tracks and returns, devices, settings, locators, automation. Each step goes to Live in batches, and each batch is one undo step. After each step the set is read again.
- **If Live refuses something** the build stops there. The report's `failed` says where and why; `applied` lists what was done before it.

New tracks are added after the existing ones, in the order of the spec. Tracks cannot be moved or grouped through Live's API, so order and groups are not part of a spec.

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

`note` is allowed in any object and is ignored. Any other unknown field is an error.

**Times** are beats as a number, or a clock string: `"1:30"`, `"1:30.5"`, `"1:02:30"`. Clock strings are converted at the spec's tempo (or the set's, if the spec has none) and are wrong if the tempo changes along the way.

**Values** of parameters, sends and automation points are either a number in the parameter's own units, or text as Live shows it: `"-6 dB"`, `"350 Hz"`, `"1.5 kHz"`, `"40 %"`, `"-inf dB"`. Text is compared with what Live displays, so `"-6 dB"` matches a display of `-6.0 dB`.

## Tracks

| Field | Value |
|---|---|
| `name` | required, unique in the spec |
| `kind` | required: `midi` or `audio`. A bus is an audio track that other tracks send their output to |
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

Return tracks take `name`, `color_index`, `volume_db`, `panning`, `mute` and `devices`. `master` takes `volume_db`, `panning` and `devices`.

A track of the wrong kind that already has the name is reported and left as it is: Live cannot change a track's kind.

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

A missing device is inserted at the end of the chain and named. A device that is present but in the wrong order is reported, not moved. Devices inside racks are not set one by one; a whole rack is built as described under Racks.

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
| `macros` | the mappings, as the `rack_preset` tool takes them, each with a `name`. Read the saved rack with `rack_preset` (action `read`) for the paths, parameter names and file units to use |
| `chains` | optional: the built rack's chains in order, each taken from a saved chain: `{"chain": index, "preset": another saved rack (left out: this one), "name", "zone": n or [low, high], "empty": true}`. Left out, the rack keeps the chains it was saved with. Macro `path`s count the new chains |
| `variations` | macro variations in order: `{"name", "macros": {macro name: value}}`. Text is a value as the macro shows it in Live (`"-4.0 dB"`); a number is the macro's own position, 0 to 127. A macro left out is not stored in that variation |
| `parameters` | macro positions to set after loading, by macro name, as for any device |

Notes:

- A third-party plugin's parameter can only be mapped if it was Configured in Live before the rack was saved. Save a preset with the disk icon and Enter; saving the set does not update it.
- A text value is found by loading the rack, setting the macro and reading its position back, then writing the file again with the variations. An instrument rack is then loaded over itself, so the rack on the track has the variations with their names. An effect rack is not loaded twice (that would add a second one): its variations are stored through Live, which cannot name them, and the names are in the preset file only. The report says so.
- A rack that is already on the track is not rebuilt. If it holds another number of variations than the spec, that is reported; delete the rack and build again.
- The mappings and variation values of a rack already on the track are not compared with the spec.
- A rack holding large plugins can take most of a minute to load.

## Automation

```json
{"track": "Drone Bus", "parameter": "volume",
 "points": [{"time": "0:00", "value": "-inf dB", "curve": "sqrt"}, {"time": "0:30", "value": "-6 dB"}]}
```

`parameter` is `"volume"`, `"panning"`, `{"send": "return name"}` or `{"device": "device name", "parameter": "parameter name"}`. A point's `curve` shapes the stretch to the next point: `linear` (default), `hold`, `sqrt`, `squared` or `log`.

Things to know, all found on Live 12.4.1:

- Only regular tracks can be automated. Return and master tracks cannot.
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
