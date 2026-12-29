# Vital patches

A patch for the Vital synthesiser can be written from a description in the units a person reads, two ways:

- as a preset file (`.vital`) that is then chosen in Vital's own browser: `ableton-mcp-vital` in a terminal, the `vital_patch` tool;
- into a rack saved in Live, so the patch loads with the rack and nobody opens Vital: `plugins` on `rack_preset` and on a rack in a session spec.

Both start from something saved by hand once. Vital's preset is a JSON file of about nine hundred numbers on Vital's own scales; the description names the ones to change and everything else stays as the base has it. The base is never changed.

```
ableton-mcp-vital show PRESET.vital
ableton-mcp-vital write PATCH.json NEW.vital --base Init.vital
```

For a clean base, choose Initialize Preset in Vital and save it (`Init`). Vital's presets are in `Documents/Vital`, a folder to each author.

## A patch

```json
{"osc_1": {"level": "100%", "random_phase": "0%"},
 "osc_2": {"on": true, "level": "30%", "tune_cents": 5, "unison_voices": 4, "unison_detune": 8, "stereo_spread": "70%"},
 "filter_1": {"on": true, "model": "analog", "style": "24dB", "blend": "lowpass", "cutoff": "65%", "resonance": "10%"},
 "env_1": {"attack_s": 0.6, "decay_s": 2, "sustain": "80%", "release_s": 10},
 "lfo_1": {"rate_hz": 0.0078125, "shape": "sine"},
 "voice": {"polyphony": 1, "glide_s": 0.8, "legato": true},
 "modulations": [{"source": "lfo_1", "destination": "filter_1_cutoff", "amount": 0.15, "bipolar": true}]}
```

| Part | Fields |
|---|---|
| `osc_1` to `osc_3` | `on`; `level` as Vital shows it (0 to 1, or per cent) or `level_db`; `transpose` (semitones); `tune_cents` (-100 to 100); `pan` (-1 to 1); `unison_voices` (1 to 16); `unison_detune` as Vital shows it (0 to 100); `stereo_spread`; `phase_deg`; `random_phase`; `wave_frame` (0 to 256); `wavetable` (the path of a `.vitaltable` file; not inside a rack) |
| `filter_1`, `filter_2` | `on`; `model` (analog, dirty, ladder, digital, diode, formant, comb, phase); `style` (`12dB`, `24dB`, or a number 0 to 5 for a model's other styles); `blend` (lowpass, bandpass, highpass, or 0 to 2); `cutoff_hz` or `cutoff` (how far the knob is turned); `resonance`; `drive_db`; `mix`; `keytrack` |
| `env_1` to `env_6` | `attack_s`, `decay_s`, `release_s` (to 32 s); `delay_s`, `hold_s` (to 2 s); `sustain`. `env_1` is the amplitude envelope |
| `lfo_1` to `lfo_8` | `rate_hz`; `shape` (sine, triangle); `sync` (seconds, tempo, ...). A rate in Hz sets the LFO to run free |
| `voice` | `polyphony`; `glide_s`; `glide_always`; `legato`; `volume_db`; `transpose`; `tune_cents`; `pitch_bend_range` |
| `modulations` | `{source, destination, amount, bipolar}` with Vital's own names: sources `lfo_1`, `env_2`, `macro_control_1`, `random_1`, `velocity`, `mod_wheel`, ...; a destination is the setting's name (`filter_1_cutoff`, `osc_1_level`, `osc_2_tune`). `amount` is the part of the destination's whole range, -1 to 1. A pair already in the base has its amount changed; a new one takes the first free slot |
| `settings` | anything else, by Vital's own setting name and on Vital's own scale (`"chorus_on": 1`). `show --json` on a preset lists what there is |

- **Vital's slowest LFO is 0.0078 Hz**, one cycle in 128 seconds. A slower rate is refused; write slower movement as automation with an `lfo` lane in the session spec.
- A field out of range is refused, not clipped, and nothing is written.
- Wavetables: Vital's factory tables are inside the program, not in files. Choose the table in the base, or point `wavetable` at a `.vitaltable` file.

The scales are Vital's own, from its source code. Checked on Vital 1.6.4: the guide's first drone written this way showed the values asked for on Vital's panel, and an oscillator level written into a rack read back through Live as written.

## Into a rack

Save a rack holding Vital as a preset in Live, as for macro mapping ([session-spec.md](session-spec.md), Racks). Then:

```json
{"rack": "Presets/Instruments/Instrument Rack/Vital source.adg", "name": "DRN_CoreA",
 "plugins": [{"device": [0, 0], "vital": {"osc_1": {"level": "100%"}, "voice": {"polyphony": 1}}}]}
```

`device` is the plugin's place in the rack, `[chain, device]`, as `rack_preset` with action `read` lists it. A rack in a spec needs `macros`, `plugins` or both. With `chains`, one saved Vital can be copied into several chains and each copy given its own patch.

How it works: Live keeps a plugin's own state in the rack file. Vital's state is its preset, the same JSON, inside the wrapper its plugin format puts round it; the Remote Script rewrites the JSON, puts the wrapper's two length fields right and leaves the rest of the file as it was. A state that is not laid out as expected is refused. Only Vital's state can be written: other plugins keep theirs in formats that are not open.

Limits:

- Once a rack is on a track the builder knows it by its name. **A patch changed in the spec afterwards is not noticed**: Live shows none of Vital's settings unless they were Configured. Give the rack another name, or delete it from the track, and build again.
- The format is Vital's and Live's, undocumented by both; it was read from files saved by Live 12.4.1 with Vital 1.5.5 and 1.6.4 (VST3).
