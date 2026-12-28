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

## Phase 5 — Clips, automation, devices
- Writable clip properties: loop points, start/end markers, warp on/off and mode, gain, pitch.
- Clip and arrangement automation envelopes.
- Load a device into a single Drum Rack pad; sidechain routing; macro variations.
- Third-party plugin parameters: document what Live exposes and fail clearly on the rest.

## Phase 6 — Hearing and export
- Listening loop that works on both Mac and PC with no manual routing each time. Today's capture is macOS-only, so prefer a Max for Live tap device (included in Suite, same on both) or resample-track capture.
- Export via real-time resample capture (Live has no export API).
- Audio-to-MIDI conversion.

## Not planned
- Live 10 / Python 2.7 support.
- Publishing: personal use only. No PyPI release, no upstream PRs; the server runs from this local checkout.
- Linux support.

## Decisions
- Live 12 Suite; personal use only; telemetry and dataset recording removed first.
- Both layouts supported: Claude and Live on the same machine, and Claude on one machine driving Live on the other.
- Phase order stands for now (correctness before features); revisit after Phase 2.