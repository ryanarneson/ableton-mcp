<div align="center">

# Ableton MCP

**Connect Ableton Live to Claude AI**

Prompt-assisted music production, end-to-end track creation, and Live session and arrangement manipulation — driven by AI.

[![PyPI Version](https://img.shields.io/pypi/v/ableton-mcp?color=blue)](https://pypi.org/project/ableton-mcp/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Discord](https://img.shields.io/badge/Discord-join-5865F2?logo=discord&logoColor=white)](https://discord.gg/JK4hNKGprW)

[**Setup Video**](https://youtu.be/iJWJqyVuPS8) · [**Discord**](https://discord.gg/JK4hNKGprW) · [**Issues**](https://github.com/ahujasid/ableton-mcp/issues)

</div>

---

## Running this fork

This is a personal fork: no telemetry, not published to PyPI. The `uvx ableton-mcp` commands further down this README install the **upstream** build, not this code. Use the steps below instead. They are the same on the Mac and the PC.

**1. Get the code**

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and git, then:

```bash
git clone git@github.com:ryanarneson/ableton-mcp.git
cd ableton-mcp
git remote add upstream https://github.com/ahujasid/ableton-mcp.git
```

**2. Point the MCP client at the checkout**

Replace `/path/to/ableton-mcp` with the absolute path of the clone.

Claude Code:

```bash
claude mcp remove AbletonMCP -s user    # only if the upstream build was registered
claude mcp add -s user AbletonMCP -- uv run --all-extras --directory /path/to/ableton-mcp ableton-mcp
```

Claude Desktop (`claude_desktop_config.json`):

```json
{
    "mcpServers": {
        "AbletonMCP": {
            "command": "uv",
            "args": ["run", "--all-extras", "--directory", "/path/to/ableton-mcp", "ableton-mcp"]
        }
    }
}
```

`--all-extras` installs numpy, scipy and soundfile so the audio analysis tools work; drop it if you don't want them. Restart the client afterwards.

**3. Install the Remote Script from the checkout**

```bash
uv run --directory /path/to/ableton-mcp ableton-mcp-install-script --list-targets   # preview
uv run --directory /path/to/ableton-mcp ableton-mcp-install-script
```

Then restart Live and select **AbletonMCP** under **Settings → Link, Tempo & MIDI → Control Surface** (Input and Output: None). An existing script that differs is backed up to `__init__.py.bak` first.

When updating a script that is already running (version 1.12.0 or later), add `--reload` and Live loads the new file without a restart. Use it to try a change; restart Live once for a clean start before relying on it.

**4. Check it against Live**

With Live running:

```bash
uv run python scripts/smoke_live.py            # read-only checks
uv run python scripts/smoke_live.py --write    # also adds a scratch MIDI track; use a throwaway set
uv run --all-extras --with pytest pytest -q    # offline suite, no Live needed
```

A phase of the [roadmap](docs/ROADMAP.md) is done only when the offline suite and the smoke script pass on both machines.

**PC with Claude in WSL, Live on Windows**

- The server in WSL reaches Live on `localhost:9877` only with mirrored networking: set `networkingMode=mirrored` under `[wsl2]` in `%USERPROFILE%\.wslconfig`, then run `wsl --shutdown`.
- The installer cannot find a Windows User Library from inside WSL, so pass it explicitly. The location is shown in Live under **Settings → Library**, and is often under OneDrive:

```bash
uv run ableton-mcp-install-script --target "/mnt/c/Users/<you>/OneDrive/Documents/Ableton/User Library/Remote Scripts"
```

**Remote mode: Claude on one machine, Live on the other**

By default Live accepts connections from its own machine only, and nothing below is needed. To drive Live from the other machine:

On the machine that runs **Live**:

```bash
uv run ableton-mcp-remote enable --allow <IP of the Claude machine>
```

This writes `~/.config/ableton-mcp/remote.json` (listen address, allowlist of client IPs, a shared secret) and prints the secret: a 4-digit PIN, short because it has to be typed on the other machine. Pass `--secret "<your own>"` for a longer one. Then restart Live and allow inbound TCP 9877 in that machine's firewall. `uv run ableton-mcp-remote disable` and a Live restart return it to local only.

- Live on Windows, command run in WSL: Live reads the Windows home, so add `--config /mnt/c/Users/<you>/.config/ableton-mcp/remote.json`.
- Windows firewall, from an elevated PowerShell: `New-NetFirewallRule -DisplayName "AbletonMCP" -Direction Inbound -Protocol TCP -LocalPort 9877 -RemoteAddress <IP of the Claude machine> -Action Allow`.

On the machine that runs **Claude**:

```bash
uv run ableton-mcp-remote add-target pc --host <IP of the Live machine>    # asks for the secret
```

It checks the secret with Live straight away and saves nothing if Live rejects it. This stores the target in `~/.config/ableton-mcp/targets.json`. Set `ABLETON_TARGET=pc` in the MCP client's `env` to drive that Live; remove it to go back to the local one. `uv run python scripts/smoke_live.py --target pc` checks the link (its first line names the Live it reached), and `uv run ableton-mcp-remote status` shows both files without the secrets.

What the secret does and does not do: a remote client must be on the allowlist and prove it holds the secret before any command is accepted, and Live proves the same back. The secret is never sent, and a recorded exchange cannot be replayed. The allowlist is the main barrier: a 4-digit PIN can be guessed by a program on an allowed machine (wrong guesses are slowed to one a second, not locked out) and worked out by anyone who can capture the traffic between the two machines. The commands that follow are **not encrypted or signed**. So use this on a network you trust; across anything else, keep Live local-only and use an SSH tunnel or VPN.

File paths in remote mode: `create_audio_clip` takes a path on the Live machine, in that machine's form (`C:\...` or `/...`); `analyze_audio_file` takes a path on the Claude machine; `record_audio` refuses, because it records the Claude machine's audio, not Live's.

**Pulling upstream fixes**

```bash
git fetch upstream
git merge upstream/main    # on a feature branch
```

Upstream still carries telemetry and the dataset recorder, so expect conflicts in `MCP_Server/server.py`; `tests/test_no_telemetry.py` fails if any of it comes back.

---

## Quickstart

Three steps: install `uv`, point your MCP client at the server, install the Ableton Remote Script.

**1. Install uv**

```bash
# macOS
brew install uv
```

Otherwise, install from [uv's official website](https://docs.astral.sh/uv/getting-started/installation/).

> **Warning:** Do not proceed before installing uv.

**2. Add the MCP server to your client**

<details open>
<summary><b>Claude Desktop</b> — Settings → Developer → Edit Config</summary>

```json
{
    "mcpServers": {
        "AbletonMCP": {
            "command": "uvx",
            "args": [
                "ableton-mcp"
            ]
        }
    }
}
```
</details>

<details>
<summary><b>Cursor</b> — Settings → MCP</summary>

Paste this as a command:

```
uvx ableton-mcp
```
</details>

> **Warning:** Only run one instance of the MCP server (either on Cursor or Claude Desktop), not both.

**3. Install the Ableton Remote Script**

```bash
uvx --from ableton-mcp ableton-mcp-install-script
uvx --from ableton-mcp ableton-mcp-install-script --list-targets   # preview target folders first
```

**4. Connect**

1. Launch Ableton Live
2. Go to **Settings/Preferences → Link, Tempo & MIDI**
3. In the **Control Surface** dropdown, select **AbletonMCP**
4. Set **Input** and **Output** to **None**

That's it — ask Claude to build something.

---

## Table of Contents

- [Running this fork](#running-this-fork)
- [Quickstart](#quickstart)
- [Features](#features)
- [Components](#components)
- [Installation](#installation)
  - [Prerequisites](#prerequisites)
  - [Claude for Desktop Integration](#claude-for-desktop-integration)
  - [Cursor Integration](#cursor-integration)
  - [Installing the Ableton Remote Script](#installing-the-ableton-remote-script)
- [Usage](#usage)
  - [Starting the Connection](#starting-the-connection)
  - [Using with Claude](#using-with-claude)
  - [Capabilities](#capabilities)
  - [Example Commands](#example-commands)
- [Troubleshooting](#troubleshooting)
- [Technical Details](#technical-details)
- [Limitations & Security Considerations](#limitations--security-considerations)
- [Telemetry](#telemetry)
- [Join the Community](#join-the-community)
- [Contributing](#contributing)
- [Disclaimer](#disclaimer)

---

## Features

| | |
|---|---|
| **Two-way communication** | Connect Claude AI to Ableton Live through a socket-based server |
| **Track manipulation** | Create, modify, and manipulate MIDI and audio tracks |
| **Instrument and effect selection** | Claude can access and load the right instruments, effects and sounds from Ableton's library |
| **Clip creation** | Create and edit MIDI clips with notes |
| **Arrangement view composition** | Build full songs autonomously in Arrangement View, including sections like intro, buildup, drop, breakdown, and outro |
| **Session control** | Start and stop playback, fire clips, and control transport across Session View and Arrangement View |

## Components

The system consists of two main components:

1. **Ableton Remote Script** (`Ableton_Remote_Script/__init__.py`) — a MIDI Remote Script for Ableton Live that creates a socket server to receive and execute commands
2. **MCP Server** (`server.py`) — a Python server that implements the Model Context Protocol and connects to the Ableton Remote Script

---

## Installation

### Prerequisites

- **Ableton Live** 10 or newer
- **Python** 3.8 or newer
- **uv** package manager

If you're on Mac, please install uv as:

```
brew install uv
```

Otherwise, install from [uv's official website](https://docs.astral.sh/uv/getting-started/installation/)

> **Warning:** Do not proceed before installing uv.

### Claude for Desktop Integration

[Follow along with the setup instructions video](https://youtu.be/iJWJqyVuPS8)

Go to **Claude → Settings → Developer → Edit Config → `claude_desktop_config.json`** to include the following:

```json
{
    "mcpServers": {
        "AbletonMCP": {
            "command": "uvx",
            "args": [
                "ableton-mcp"
            ]
        }
    }
}
```

### Cursor Integration

Run ableton-mcp without installing it permanently through uvx. Go to **Cursor Settings → MCP** and paste this as a command:

```
uvx ableton-mcp
```

> **Warning:** Only run one instance of the MCP server (either on Cursor or Claude Desktop), not both.

### Claude Code Integration

In the terminal, run:

```
claude mcp add AbletonMCP uvx ableton-mcp
```

### Installing the Ableton Remote Script

[Follow along with the setup instructions video](https://youtu.be/iJWJqyVuPS8)

Install the Remote Script with:

```bash
uvx --from ableton-mcp ableton-mcp-install-script
uvx --from ableton-mcp ableton-mcp-install-script --list-targets   # preview target folders first
```

> If you installed the package with `pip` or `pipx`, the command is on your PATH directly — just run `ableton-mcp-install-script`.

This copies the matching Remote Script into your Ableton **User Library**'s `Remote Scripts` folder — the location Live (10.1.13+) scans for third-party control surface scripts. The installer reads the User Library location from Live's `Library.cfg`, falling back to the default (`~/Music/Ableton/User Library` on macOS, `Documents\Ableton\User Library` on Windows). If a different version of the script is already there, the existing file is backed up to `__init__.py.bak` before being replaced.

If your User Library lives somewhere non-standard and isn't detected, point the installer at it directly:

```bash
uvx --from ableton-mcp ableton-mcp-install-script --target "/path/to/User Library/Remote Scripts"
```

> The legacy `Preferences/User Remote Scripts` folder (used for instant-mapping configs, not Python control surfaces) is no longer targeted by default; pass `--legacy` if you need it for an old Live version.

Then **restart Ableton** (or re-select the AbletonMCP control surface) so Live loads it. Re-run the command after upgrading the package — the server logs a warning when the loaded script version doesn't match what it expects.

> **Note:** The server does **not** install the script on startup. Writing into Ableton's preferences directory is an explicit action, not a side effect of launching a server.

**First-time Ableton setup:**

1. Run `uvx --from ableton-mcp ableton-mcp-install-script`
2. Launch Ableton Live
3. Go to **Settings/Preferences → Link, Tempo & MIDI**
4. In the **Control Surface** dropdown, select **AbletonMCP**
5. Set **Input** and **Output** to **None**

<details>
<summary><b>Manual fallback locations (User Library → Remote Scripts)</b></summary>

- **macOS:** `~/Music/Ableton/User Library/Remote Scripts/AbletonMCP/`
- **Windows:** `C:\Users\[Username]\Documents\Ableton\User Library\Remote Scripts\AbletonMCP\`

If you've moved your User Library, use its actual location (shown in Live under **Preferences → Library → Location of User Library**), and create the `Remote Scripts` folder inside it if it doesn't exist yet.
</details>

The MCP server and Remote Script share a version handshake (`get_remote_script_info`). If they diverge, newer tools degrade gracefully until Live is restarted.

Remote Script 1.7.2 routes both reads and writes through a bounded queue processed by Live's `update_display` callback on the main thread. It accepts at most 64 pending commands and processes up to eight per callback. Requests normally time out after 10 seconds; audio-file imports have 60 seconds. Commands cancelled or expired while pending are skipped. If an operation already started when its request times out, the error reports an unknown outcome: inspect Live's state before repeating a write. Disconnecting the control surface cancels pending requests and closes client sockets.

`get_track_info`, `get_session_info`'s master track, and regular, return, and master tracks in `get_session_snapshot` include `output_meter_left`, `output_meter_right`, and `output_meter_level`. These are read-only values from the [Live Track API](https://docs.cycling74.com/apiref/lom/track/), in the range 0.0 to 1.0. Left/right values are momentary smoothed peaks for tracks with audio output; `output_meter_level` is the held peak for audio or MIDI output. Missing, unsupported, or invalid values are `null`, so unavailable meters are distinguishable from silence. These values are sampled on request; they do not measure rendered audio samples or provide continuous metering. The existing TCP request/response format and snapshot schema remain compatible.

---

## Usage

### Starting the Connection

1. Ensure the Ableton Remote Script is loaded in Ableton Live
2. Make sure the MCP server is configured in Claude Desktop or Cursor
3. The connection should be established automatically when you interact with Claude

### Using with Claude

Once the config file has been set on Claude, and the remote script is running in Ableton, you will see a hammer icon with tools for the Ableton MCP.

### Capabilities

- Get session and track information
- Create and modify MIDI and audio tracks
- Create full song arrangements from start to finish in Arrangement View
- Create, edit, and trigger clips
- Control playback
- Load instruments and effects from Ableton's browser
- Add notes to MIDI clips
- Change tempo and other session parameters
- Launch scenes, undo and redo, capture MIDI
- Load effects on return tracks and the master, reorder and delete devices
- Create return tracks and set track colours
- Run up to 32 commands in one call with `batch`: all checked before any runs, one result per item, one undo step
- Read less: notes in a time or pitch range, a snapshot of only the tracks or sections you name
- Edit the Arrangement: create a MIDI clip at a beat, add notes, move, trim, split and delete clips, without ever overwriting another clip
- Write automation for mixer and device parameters, in Session clips and on the Arrangement timeline, at beats or clock times (`12:30`), in parameter units or as displayed (`-6 dB`), with straight, held or curved stretches
- Build device chains: insert Live's own devices by name, duplicate and rename devices, add rack chains and macros, store and recall macro variations
- Set device settings that are not parameters (Roar routing mode, Hybrid Reverb impulse response, EQ Eight mode and others) and feed a compressor's sidechain from another track
- Set clip properties (loop points, markers, warp mode, gain, pitch), place an audio file on the timeline, replace a Simpler's sample, set track monitoring
- Check which third-party plugins a build needs are installed before starting (`find_plugins`)
- Build a whole session from a spec file: tracks, buses, returns, devices and settings, sends, colours, locators and automation, written only where the set differs and then checked (`build_session`, `audit_session`, or `ableton-mcp-session` from a terminal; see [docs/session-spec.md](docs/session-spec.md))
- Turn a table of states (levels and parameter values per section, with fade times) into automation
- Map a rack's macros, which Live's API cannot do: save the rack as a preset, and `rack_preset` writes a copy with the macro mappings, names and ranges added, ready to load
- Measure levels on Mac and PC alike, with no audio routing: play a stretch and read each track's peak in dBFS from Live's meters (`measure_levels`, `watch_meters`)
- State a track's MIDI clips and notes in the spec (a drone's one held note), and slow LFOs written as automation: a rate, a low and a high value over a stretch of the song
- Measure an exported file of any length: loudness (LUFS), loudness range, true peak, format, silence, stereo image and band balance; hold it against the spec's expectations for that export; compare it with a reference at matched loudness (`measure_audio_file`, `check_audio_file`, `compare_audio_files`, `check_exports`, or `ableton-mcp-audio` and `ableton-mcp-session exports` from a terminal)
- Record a stretch of the set onto an audio track and measure it, with no audio routing outside Live (`capture_audio`)
- Prepare audio files without Live: extreme stretch in the PaulXStretch manner, tape-style pitch-down, impulse responses, true silence, joined files for granular sources, reverse and normalise (`prepare_audio_file`, or `ableton-mcp-audio` from a terminal; see [docs/audio-preparation.md](docs/audio-preparation.md))
- Write patches for the Vital synthesiser from a description in Hz, seconds, dB and cents: as a preset file, or straight into a saved rack so the patch loads with it (`vital_patch`, `rack_preset`, `ableton-mcp-vital`; see [docs/vital-patches.md](docs/vital-patches.md))
- Hold a folder of files to a naming convention, and keep a licence log of third-party recordings that says what stands in the way of a release (`check_file_names`, `licence_log`)
- Save, Save As, export, freeze and flatten, none of which Live's API offers: `save_set`, `export_audio`, `export_session` (or `ableton-mcp-session export`) and `freeze_track` choose the commands in Live's own menus and answer its dialogs, on Windows by window messages with no keystrokes at all (a Mac driver is written and awaits its first run); a spec's export can name its stretch of the Arrangement
- Give Convolution Reverb Pro its impulse response and Granulator III its sample, which Live's API cannot do: save the device as a preset once, and `device_preset` (or a device in a session spec) writes a copy that holds your file, ready to load
- Modulate any parameter in the set, also across tracks, with the MCP's own Max for Live device: `modulate` loads "MCP Modulator" (an LFO or an envelope follower) and points it at a device parameter, a parameter inside a rack, or a track's volume, pan or send. `ableton-mcp-install-script` puts the device in the User Library. Needs Max for Live (Live Suite). A session spec states them under `modulators`.
- Write what Live's API has no place for, by patching a copy of the saved set file: automation on return tracks and the master, pre/post sends, Follow Actions and clip fades (`set_file`, `open_set`, `ableton-mcp-session patch`)
- Groups in a session spec: a group is made as a copy of a seed group kept in the template, and its tracks are created inside it
- Set the master to a loudness target: a spec gives the master a LUFS figure or range, and `stage_loudness` (or `ableton-mcp-session loudness --set`) records a stretch inside Live, measures it, turns the master's gain device and records again to confirm
- Set levels to a measured target: a spec gives each track a peak to reach, and `stage_levels` (or `ableton-mcp-session levels --set`) turns its gain device until the meter reads it
- `get_changes`: what changed in the set since the last look, including edits made by hand in Live

### Example Commands

Here are some examples of what you can ask Claude to do:

| Prompt | Demo |
|---|---|
| *"Create an 80s synthwave track"* | [Watch](https://youtu.be/VH9g66e42XA) |
| *"Create a Metro Boomin style hip-hop beat"* | |
| *"Create a full arrangement with an intro, buildup, drop, breakdown, and outro"* | |
| *"Create a new MIDI track with a synth bass instrument"* | |
| *"Add reverb to my drums"* | |
| *"Create a 4-bar MIDI clip with a simple melody"* | |
| *"Get information about the current Ableton session"* | |
| *"Load a 808 drum rack into the selected track"* | |
| *"Add a jazz chord progression to the clip in track 1"* | |
| *"Set the tempo to 120 BPM"* | |
| *"Play the clip in track 2"* | |

---

## Troubleshooting

| Problem | Fix |
|---|---|
| **Connection issues** | Make sure the Ableton Remote Script is loaded, and the MCP server is configured on Claude |
| **Timeout errors** | Try simplifying your requests or breaking them into smaller steps |
| **Have you tried turning it off and on again?** | If you're still having connection errors, try restarting both Claude and Ableton Live |

## Technical Details

### Communication Protocol

The system uses a simple JSON-based protocol over TCP sockets:

- **Commands** are sent as JSON objects with a `type` and optional `params`
- **Responses** are JSON objects with a `status` and `result` or `message`

## Limitations & Security Considerations

- Creating complex musical arrangements might need to be broken down into smaller steps
- The tool is designed to work with Ableton's default devices and browser items
- Always save your work before extensive experimentation
- Live listens on its own machine only unless remote mode is set up (see "Remote mode" above). Local clients are not authenticated: any program on the Live machine can send commands

---

## Telemetry

None. This fork removed upstream's anonymous telemetry and dataset recording. The server collects nothing and makes no outbound network calls; its only connection is the socket to Ableton Live (local, or the target you configured in remote mode).

---

## Join the Community

Give feedback, get inspired, and build on top of the MCP: [**Discord**](https://discord.gg/JK4hNKGprW)

## Contributing

Contributions are welcome! Please feel free to submit a Pull Request.

## Disclaimer

This is a third-party integration and not made by Ableton. Made by [Siddharth](https://x.com/sidahuj).

---

<div align="center">

**If Ableton MCP is useful to you, consider starring the repo**

</div>

Session metadata includes `root_note`, `scale_name`, and project `name`. Missing or unsupported key/scale properties return `null`; an unavailable name returns `Untitled`. These properties are detected at runtime.

### Optional audio capture and analysis

Install `ableton-mcp[audio]` for NumPy-based WAV analysis. Core startup does not require scientific libraries. Capture currently supports macOS avfoundation only and requires ffmpeg plus an explicitly configured loopback input such as BlackHole 2ch. Route Live's output to the loopback device using Audio MIDI Setup; capture does not start playback or change routing. Windows/Linux capture is unsupported.

`record_audio` records at most 30 seconds. Analysis accepts temporary 16-bit WAVs up to 120 seconds, 8 channels and 4 million samples, whichever limit is reached first. Recording and analysis run off the event loop. Failed/cancelled captures clean their owned temporary output; successful recordings last until analysis or server shutdown. Existing output paths are never overwritten. Real capture support remains unverified until tested with the user's configured loopback device.

### Offline analysis and MIDI previews

Install `ableton-mcp[analysis]` to enable `analyze_audio_file` and the whole-file tools `measure_audio_file`, `check_audio_file`, `compare_audio_files`, `check_exports`, `capture_audio`'s measuring and `prepare_audio_file` (NumPy, SciPy and soundfile). The whole-file tools have no length limit; the limits below are `analyze_audio_file`'s. It reads an existing file without rendering or changing Live. Limits are 128 MiB per file, 120 seconds per selected segment, 6 million decoded samples and 8 channels. Loudness/spectrum measurements are reported separately from heuristic tempo, tonality and mix advice.

`preview_midi_transform` needs no scientific extras and never accesses Live. It returns transformed copies of at most 10000 supplied notes, preserving extended metadata/IDs. Supported operations are transpose, scale, quantize, swing, offsets, velocity shaping, articulation and deterministic humanization. It does not clear, replace or write a clip.
