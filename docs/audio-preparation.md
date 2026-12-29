# Preparing audio files

Work on audio files that needs no Live: long stretches, tape-style pitch-down, impulse responses, true silence, joined files, and two records about a production's files (are they named as agreed; is every borrowed recording licensed). From a terminal it is `ableton-mcp-audio`; the tools are `prepare_audio_file`, `check_file_names` and `licence_log`. Measuring files is described under Exports in [session-spec.md](session-spec.md).

Rules that hold for every action:

- The source file is never changed. A new file is written.
- Nothing is written over an existing file without `--replace` (`replace` in the tool).
- The new file keeps the source's sample rate and channels and is 24-bit; `--bits 16` or `--bits 32` (floating point) changes that. Do long stretches at the rate the source was recorded at (96 kHz) and let Live convert on import.
- A result that comes out above full scale is lowered to -0.1 dBFS and the answer says by how much. `normalise` refuses instead.
- Everything is held in memory: a source or a result is limited to 180 million samples, about half an hour of 48 kHz stereo or a quarter of an hour at 96 kHz. Take a phrase with `--from` and `--to`.
- Needs the analysis extras (`uv sync --all-extras`).

## Stretch

```
ableton-mcp-audio stretch SOURCE NEW --factor 80 --window 3 --lowpass 800
ableton-mcp-audio stretch voice.wav RSP_Name_40x.wav --from 12.5 --to 13.4 --factor 40 --window 2 --semitones -12
```

The Paulstretch method, as PaulXStretch uses: the sound is cut into overlapping windows, each window keeps the strength of its frequencies and loses their timing, and the windows are laid further apart than they were taken. The pitch stays, attacks dissolve, and the sound becomes a field.

| Option | Meaning |
|---|---|
| `--factor` | how many times longer, 1 to 10000 |
| `--window` | seconds of sound in each window, 0.01 to 10. 0.25 unless given; 2 to 3 for a smooth bed. Longer is smoother and blurs more |
| `--semitones` | move the pitch as well, -48 to 48; the length is still `factor` times the source |
| `--wide` | scatter the two sides apart. Without it the stereo image of the source is kept, and a mono-compatible source stays so |
| `--seed` | a whole number. The same seed gives the same file again, sample for sample; another gives another version |
| `--from`, `--to` | take one phrase of the source, in seconds |
| `--highpass`, `--lowpass` | filter the result (24 dB per octave) |

A 4-second phrase stretched 200 times with a 3-second window (13 minutes of 44.1 kHz stereo) took 8 seconds. The level of the source is kept to within about a decibel. There is no onset detection to switch off, and no formant-preserving shift: `--semitones` moves formants with the pitch.

## Pitch-down

```
ableton-mcp-audio pitch SOURCE NEW --semitones -24 --highpass 30
```

The file played slower, as tape: pitch and length change together, and attacks survive as slow, heavy events. -12 doubles the length, -24 quadruples it, -36 multiplies it by eight. Down to -60. `--from` and `--to` take a phrase.

## Impulse responses

```
ableton-mcp-audio ir pop-recording.wav IR_shed_near.wav
ableton-mcp-audio ir T1-master.wav IR_T1.wav --from 1425 --length 4 --fade 1.5
```

Without options the recording is cut from 2 ms before the pop (the first sound within 20 dB of the loudest) to the last 50 ms that still stands 6 dB above the recording's noise floor; the last quarter is faded out and the peak brought to -1 dBFS. `--from` and `--length` cut where they say instead, for a decay taken from a finished track. `--fade` sets the fade, `--peak` the level. At most 60 seconds.

## Silence

```
ableton-mcp-audio silence SOURCE NEW --from 1920 --fade 0.01     # true silence from 32:00 to the end
ableton-mcp-audio silent NEW --seconds 10 --rate 96000 --channels 2
```

`silence` writes a copy in which the stretch is made of zeros; `--fade` fades the sound down into it and up out of it. `silent` writes a file of zeros. `ableton-mcp-audio measure` reports `tail_zero_s`, the length of exact zeros at the end, beside the silence measured against -70 dBFS: a very quiet tail is not a digitally silent one.

## Join, reverse, normalise

```
ableton-mcp-audio join NEW FIRST SECOND [MORE...] --equal
ableton-mcp-audio reverse SOURCE NEW
ableton-mcp-audio normalise SOURCE NEW --peak -1        # or --lufs -20
```

`join` puts files end to end, for a granular device whose file position is automated from one sound to the next. It prints where each part starts in seconds and as a position from 0 to 1; `--equal` follows shorter files by silence so every part is as long as the longest, which puts the join of two files at 0.5. The files must have one sample rate; a mono file is put on every channel. `normalise` applies one gain to the whole file. There is no limiter.

## Names

```
ableton-mcp-audio names FOLDER --allow 'TXR_*' --allow 'IR_T?' --allow 'T?_OUT_4min' --require IR_T1
```

Every audio file in the folder must fit one of the `--allow` patterns, and each `--require` pattern must fit at least one file. `*` is any run of characters, `?` any one character, capitals count. A pattern without an extension is held against the name before the extension. `--below` looks in the folders below too. Exit code 1 when something does not fit.

## Licence log

```
ableton-mcp-audio licence-add FOLDER SRC_Geiger.wav --author NAME --licence 'CC BY 4.0' --source URL
ableton-mcp-audio licences FOLDER
```

The log is `licence-log.csv` in the folder (`--log` names another): one line per file with file, author, licence, source and note. It opens in a spreadsheet and can be edited there. `licences` holds the audio files of the folder, and of the folders below, against it and exits 1 unless every file is on record and none is in the way of a release:

| Licence written as | Read as |
|---|---|
| `own recording` | yours; nothing asked |
| `CC0`, `Public domain` | free |
| `CC BY ...`, `Attribution ...` | the author must be named; listed under "to be credited" |
| `... NC ...`, `NonCommercial` | not for a commercial release: fails |
| `... ND ...`, `NoDerivatives` | may not be altered, and a stretched or lowered recording is altered: fails |
| `Library: NAME` | the library's own terms apply; listed as a reminder |
| anything else | not recognised: fails until you have read the terms and written them as one of the above |

This sorts a list by the licence's name. It is not legal advice, and the licence's own text decides.
