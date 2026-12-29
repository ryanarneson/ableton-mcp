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
