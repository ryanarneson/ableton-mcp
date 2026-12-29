# Mac test of script 1.19.0 and the Mac driver

These are instructions for an agent working **on the Mac itself**, in this repository, on the branch `mac-driver-fix`.

Everything in script 1.19.0 was built and tried on Windows. Nothing below marked "never run" has been run on a Mac. The job is to run each check, write down exactly what happened, and fix what is broken in the Mac-only code.

## Rules

- Work only in a scratch set. Make a new set, save it once by hand under a short name such as `mac-test`, and use it for everything. Never open or change the user's real sets.
- Name anything you create in Live `MCP ... (delete me)`. Deletion is switched off in the safety policy, so tell the user at the end what is left to delete.
- Do not write to Live while it is playing. Check first; stop playback by asking the user.
- Never type text into Live or its dialogs by keystrokes. The driver sets dialog fields by their value and uses keys only for shortcuts and Enter/Escape. Keep it that way.
- If Live shows a message box or a dialog you did not expect, do not dismiss it blind. Read it (`look`, below), tell the user, and let them decide.
- Screenshots, if you take any, only of Live's own window.
- Commit fixes locally on `mac-driver-fix` as you go. Push and open pull requests only when the user asks, and only on the fork `ryanarneson/ableton-mcp`, never on the upstream repository.
- Write a failing test before each fix. Tests are named after the behaviour they check. Run the whole suite before you call anything fixed.

## Before you start

```
git fetch
git checkout mac-driver-fix
git pull
uv sync --all-extras
uv run --all-extras --with pytest pytest -q
```

The suite must pass (about 1990 tests, 2 skipped). If it does not pass on the Mac, that is the first finding: report the failures by name before doing anything else.

The first time a command below drives Live, macOS asks for permission. The program that runs the command (Terminal, or the app the agent runs in) must be allowed under System Settings > Privacy & Security > **Accessibility**, and under **Automation > System Events**. A refusal that mentions this is not a bug.

## Part 1: the usual check

1. Install the script and the Max device:
   ```
   uv run ableton-mcp-install-script --reload
   ```
   It should report the Remote Script and, new in 1.19.0, a line ending `(Max for Live modulator)` naming `MCP Modulator.amxd` in the User Library.
2. Ask the user to restart Live and open the scratch set.
3. Run the smoke test:
   ```
   uv run python scripts/smoke_live.py --write
   ```
   It must end `PASSED` and report version 1.19.0 and 96 tools. It leaves a track `MCP smoke test`.

## Part 2: the Mac driver (`MCP_Server/live_keys.py`, class `MacDesktop`)

The driver works Live's menus and dialogs through `osascript` and System Events. Its four AppleScripts are in `_MAC_WINDOWS` and `_MAC_SCRIPTS`.

What is already known from this Mac:

- Live's window title is the bare set name (`rka-test`), with no ` - Ableton Live` after it and no mark for unsaved changes.
- Unsaved changes show as the attribute `AXEdited` of the window's close button; the set's file is the window's `AXDocument`. The script turns this into `name* - Ableton Live`, the form the shared code reads.
- Inside `tell process`, a variable named after a property (`title`, `name`, `value` ...) sets that property instead. A test keeps such names out.

Each command prints a result or `refused: ...` with the reason.

| # | Check | Command | Expect | State |
|---|-------|---------|--------|-------|
| 1 | Read the windows | `uv run python -m MCP_Server.live_keys look` | `Live shows:` then `mac-test - Ableton Live`; with unsaved changes `mac-test* - Ableton Live` | works |
| 2 | Save | move a fader, then `uv run python -m MCP_Server.live_keys save` | `{"saved": true, "set": "mac-test"}`, and `look` shows no star | works |
| 3 | Freeze | `uv run python -m MCP_Server.live_keys freeze 1` | JSON with `"is_frozen": true` | never run |
| 4 | Unfreeze | `uv run python -m MCP_Server.live_keys unfreeze 1` | JSON with `"is_frozen": false` | never run |
| 5 | Save a Copy | `uv run python -m MCP_Server.live_keys copy /tmp/mcp-copy.als` | JSON with `"saved": true` and `"file"` under `/tmp/mcp-copy Project/`; the scratch set stays open | never run |
| 6 | Flatten | `uv run python -m MCP_Server.live_keys flatten 1` | JSON naming the track; a MIDI track becomes a new audio track | never run |
| 7 | Export | see below | a new `.wav` | never run |
| 8 | Open a set | see below | the other set opens | never run |

For 3, 4 and 6 the number is the track's position counted from 1. Use a scratch MIDI track with a stock instrument and a short clip in the Arrangement. Flatten is not undone by the driver; use a track you made for it.

Check 7, export of 8 beats from beat 0 (the folder must exist, the file must not):

```
uv run python -c "
from MCP_Server import live_keys as k
from MCP_Server.server import get_ableton_connection
c = get_ableton_connection()
print(k.export(k.desktop(), lambda cmd, p=None: c.send_command(cmd, p or {}), '/tmp/mcp-export.wav', 0, 8))"
```

Check 8, opening a set. Save the scratch set first (the driver refuses while there are unsaved changes), open the copy from check 5, then open the scratch set again the same way:

```
uv run python -c "
from MCP_Server import live_keys as k
print(k.open_set(k.desktop(), '/tmp/mcp-copy Project/mcp-copy.als'))"
```

Things to watch for, because they were worked out on Windows only:

- **Menu labels.** The driver looks for `Save Live Set`, `Save Live Set As...`, `Save a Copy...`, `Open Live Set...`, `Export Audio/Video...`, `Select Loop`, `Freeze Track`, `Unfreeze Track`, `Bounce Track in Place`, under `File` and `Edit`. A label ending `...` is also tried with the single character `…`. If a label differs on the Mac, the refusal names it.
- **Dialog titles.** The shared code waits for windows whose titles contain the constants `EXPORT_DIALOG`, `SAVE_DIALOG` and `PROGRESS`, and the names in `RENDERING` (`Freeze`, `Bounce`). On the Mac a save panel may be a sheet with no title of its own, and Live's own dialogs may be named differently. `look` while a dialog is open shows what System Events reports.
- **The save panel.** The script presses Cmd+Shift+G, sets the Go to Folder field, presses Return, sets the name field and clicks `Save`. If the panel's layout differs (a combo box instead of a text field, another button name), it refuses and leaves the panel open: cancel it by hand.
- **Freeze from the Session view.** With the Arrangement in focus, Freeze and Bounce act on the time selection across tracks. The driver switches to the Session view first through the script's `select_track`. Confirm only the one track was frozen.
- **Message boxes.** On Windows they are untitled windows. If Live shows one on the Mac, note how `look` reports it.

`uv run python -m MCP_Server.live_keys probe` prints what the front window and its buttons say about the file and the edited state. Extend it if you need to see more.

## Part 3: new features, checked through the script

These go through the Remote Script and should behave as on Windows; they are listed because they have not been seen on a Mac.

- **The Max modulator.** With two scratch audio tracks at positions 0 and 1 (counted from 0 here) and a stock `Utility` first on track 0:
  ```
  uv run python -c "
  from MCP_Server import max_modulator as m
  from MCP_Server.server import get_ableton_connection
  c = get_ableton_connection()
  print(m.modulate(c.send_command, 1, {'track_index': 0, 'device_path': [0], 'parameter': 'Balance'}, {'rate': 2, 'min': 25, 'max': 75}))"
  ```
  Expect `"loaded": true, "mapped": true, "verified": true`, and Balance on track 0 greyed out and moving. If it says the browser does not list the device, wait a few seconds and try again; if it never does, check the file from Part 1 exists. If Live shows the device but nothing moves, open Max's window (right-click the device's title bar > Open Max Window) and report what it says.
- **Rack presets.** `rack_preset` with `stamp` and `modulators`, and `device_preset`, write files inside the User Library's `Presets` folder. They need hand-saved source presets, which exist on the PC only. Skip unless the user has saved sources on the Mac.
- **Set-file patching** (`MCP_Server/set_file.py`) never talks to Live and is covered by the offline suite. One real check is worthwhile: patch the copy from check 5 and open the result.
  ```
  uv run python -c "
  from MCP_Server import set_file as s
  print(s.patch_file('/tmp/mcp-copy Project/mcp-copy.als', '/tmp/mcp-copy Project/mcp-patched.als',
        {'automation': [{'track': 'master', 'parameter': 'volume', 'points': [{'time': 0, 'value': -12}, {'time': 8, 'value': -6}]}]}))"
  ```
  `docs/session-spec.md` ("What only the set file can hold") has the full format. The patched set must open in Live without a complaint.

## What to report

For every numbered check: the command, the exact output, and pass or fail. For a failure, also what Live showed on screen. Then:

- each fix made, with its commit;
- anything not run, and why;
- what is left in Live and on disk to delete: the scratch tracks, `/tmp/mcp-copy Project`, `/tmp/mcp-export.wav`, the smoke test track.

Add the findings to this file under a heading `## Results`, with the date, and commit it.

## Results

2026-12-29, macOS 26.6.2, Live 12 Suite, script 1.19.0, branch `mac-driver-fix`. The scratch set was `rka-test` (the user chose it), in `/Users/rarneson/Threshold_T4_v01 Project`.

### Before you start

`uv run --all-extras --with pytest pytest -q`: **failed** on the Mac, `1 failed, 1988 passed, 2 skipped`. The failure was `tests/test_source_file_records.py::test_a_file_named_otherwise_is_listed`: it made `TXR_Cold.wav` and `txr_cold.wav` in one folder, which are one file on a Mac's disk. The code was right; the test now uses `txr_warm.wav`. After the fixes below the suite is `1992 passed, 2 skipped`.

### Part 1

- `uv run ableton-mcp-install-script --reload`: pass. `unchanged: .../Remote Scripts/AbletonMCP/__init__.py (script_version=1.19.0)` and `unchanged: .../Presets/Audio Effects/Max Audio Effect/MCP Modulator.amxd (Max for Live modulator)`.
- Live was restarted by the user with `rka-test` open.
- `uv run python scripts/smoke_live.py --write`: pass. Every line `ok`, `Remote Script version matches: 1.19.0, 88 capabilities`, `MCP tools registered: 96 tools`, ends `PASSED`. Clean-up: `NOT deleted (Safety policy refuses delete)`.

### Part 2

| # | Command | Output | Result |
|---|---------|--------|--------|
| 1 | `live_keys look` | `rka-test* - Ableton Live` with unsaved changes, `rka-test - Ableton Live` without | pass |
| 2 | `live_keys save` | `{"saved": true, "set": "rka-test"}`; `look` then shows no star | pass |
| 3 | `live_keys freeze 30` | `{"track": "MCP freeze (delete me)", "track_index": 29, "action": "freeze", "is_frozen": true, "target_id": "306f..."}` | pass |
| 4 | `live_keys unfreeze 30` | the same with `"action": "unfreeze", "is_frozen": false` | pass |
| 5 | `live_keys copy /tmp/mcp-copy.als` | first `refused: the Save a Copy dialog did not open; nothing more was done`, the panel left open; after the fix `{"saved": true, "set": "rka-test", "file": "/tmp/mcp-copy Project/mcp-copy.als", "copy": true}`, `rka-test` still open | pass after a fix |
| 6 | `live_keys flatten 31` | `{"track": "MCP flatten (delete me)", "track_index": 30, "action": "flatten", "is_frozen": false, "target_id": "222a...", "devices_removed": ["Operator", "Production Channel Strip"]}`; the track is now an audio track with no devices, in the same place | pass |
| 7 | the export of 8 beats to `/tmp/mcp-export.wav` | `Refused: Live is still exporting after 80 s, or the file did not appear at /tmp/mcp-export.wav`. Live had exported: it wrote `/tmp/mcp-export.wav.aif` (882054 bytes), because the export dialog's File Type on this Mac is AIFF | the driver works; **no WAV until File Type is set to WAV by hand**, not run again |
| 8 | `open_set` on the copy, then on `rka-test.als` | `{'opened': True, 'set': 'mcp-copy', 'file': '/tmp/mcp-copy Project/mcp-copy.als', 'was': 'rka-test'}`, and back: `{'opened': True, 'set': 'rka-test', 'file': '/Users/rarneson/Threshold_T4_v01 Project/rka-test.als', 'was': 'mcp-patched'}` | pass |

What was seen of the things to watch for:

- **Menu labels.** All nine were found as the driver spells them (or with `…`); no refusal named a label.
- **Dialog titles.** The export dialog was found by `Export Audio/Video`. A file panel is a window of its own (subrole `AXDialog`), not a sheet, titled just `Save` (identifier `save-panel`; the open panel `open-panel`). What it is for stands in a static text with the identifier `_messageTextField`, e.g. `Save a Copy:`. `look` now reports it as `Save (Save a Copy:)`, which the shared code's waits match for Save a Copy, the export's `Save Audio File As` and `Open Document`. Freeze and bounce finished before a progress window was seen by `look`.
- **The save panel.** Cmd+Shift+G opens a sheet (`GoToWindow`) with one text field (`PathTextField`); setting its value and pressing Return goes there. The name field (`saveAsNameTextField`) and the buttons (`OKButton`, `CancelButton`) are inside a split group of the panel, not directly in it, so the old script could not have found them. An open panel has no name field: the script puts the whole path into Go to Folder and clicks the default button.
- **Freeze from the Session view.** After check 3 only `MCP freeze (delete me)` was frozen among the 15 tracks that could be read. The 16 tracks inside folded groups (indexes 11 to 26) could not be read (`select_track` answers `The given Track is invisible`), so they were not checked.
- **Message boxes.** Live showed none.

### Part 3

- **The Max modulator**: pass. Two audio tracks were added at the end (indexes 31 and 32, so the set's own tracks kept their places), `Utility` on 31 at device path `[1]` (the default track here starts with a `Production Channel Strip`). `modulate(c.send_command, 32, {'track_index': 31, 'device_path': [1], 'parameter': 'Balance'}, {'rate': 2, 'min': 25, 'max': 75})` answered `"loaded": true, "mapped": true, "verified": true` at the first try. Balance read six times: -0.421, 0.493, -0.353, 0.083, 0.211, -0.464, with `is_enabled` false.
- **Rack presets**: not run, no hand-saved source presets on the Mac.
- **Set-file patching**: pass. `patch_file` answered `{'written': '/tmp/mcp-copy Project/mcp-patched.als', 'changes': ["automation on master 'Main' volume: 2 points, beats 0 to 8"]}`. `open_set` opened it with no dialog, and the master volume read -12.0 dB at beat 0, -8.998 dB at beat 4, -6.0 dB at beat 8.

### Fixes

- `1ccf7fd` test: the capitals check used two names that are one file on a Mac's disk.
- `8ef49e8` fix: on the Mac a file panel is titled 'Save', says what it is for in its message, and keeps its fields in a split group.
- `2d5c2fb` fix: an export that Live wrote as another file type is said at once, with the file it wrote (shared code; the test is offline only, the refusal was not run against Live).

### Not run

- Check 7 with File Type on WAV. Set it once by hand in File > Export Audio/Video and run the check again; delete `/tmp/mcp-export.wav.aif` or use another name.
- Rack and device presets (no sources on the Mac).
- Opening Max's window: the modulator worked, so there was nothing to read there.

### Left to delete

- In `rka-test`: tracks 28 and 29 `MCP smoke test` (the first was there before this run), 30 `MCP freeze (delete me)`, 31 `MCP flatten (delete me)`, 32 `MCP mod target (delete me)`, 33 `MCP mod host (delete me)` (numbers as Live counts, from 1). The last two were added after the last save; the set has unsaved changes.
- In `/Users/rarneson/Threshold_T4_v01 Project`: `Samples/Processed/Freeze/Freeze MCP freeze (delete me) ...wav` and `Samples/Processed/Bounce/Bounce MCP flatten (delete me) ...wav`, with their `.asd` files, and the backups Live made in `Backup/`.
- On disk: `/tmp/mcp-copy Project` (holds `mcp-copy.als` and `mcp-patched.als`), `/tmp/mcp-export.wav.aif` and `/tmp/mcp-export.wav.aif.asd`. There is no `/tmp/mcp-export.wav`.
