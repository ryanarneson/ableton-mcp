# Integration safety and compatibility

The Remote Script enforces safety for direct TCP callers as well as MCP tools.
It reads `ABLETON_MCP_SAFETY_CONFIG`, or `~/.config/ableton-mcp/safety.json`, on each command. There is no tool that changes this policy.

Configuration accepts only `read_only` (a JSON boolean), `allow` and `saved_set_allow` (objects mapping delete/playback/mixer/routing/structure/edit/undo to JSON booleans), and `deny_commands`/`allow_commands` (lists of known command names). Unknown fields, strings instead of booleans, and strings instead of lists are errors. A malformed configuration or missing explicitly configured file refuses every mutation. Read commands remain available for diagnosis. Denials and disabled categories always win; an allow_commands entry never overrides false.

Without a configuration file, deletion is disabled, other categories are enabled, and deletion in saved or unknown sets is disabled. Enabling deletion requires `allow.delete: true`; saved-set deletion additionally requires `saved_set_allow.delete: true`. Existing public signatures are retained; destructive commands now honor this policy.

`delete_device` is a delete. `fire_scene` is playback. `undo` and `redo` have their own category, `undo`: Live's undo history is shared with the user, so an undo can revert a manual edit as readily as one made through these tools, and Live does not report which step it took back. Set `allow.undo: false` to rule that out. `move_device`, `capture_midi` and creating a return track are structure; `set_track_color` is an edit.

`batch` runs up to 32 commands in one call. Before the first one runs, every item is checked: a known command, exactly `command` and `params`, references that point to an earlier item, and the safety policy for that item's own category. One refusal means nothing runs, so a batch cannot be used to get a delete past a policy that forbids it, and a read-only policy still allows a batch of reads. What cannot be checked ahead (stale IDs, values Live rejects) is found when the item runs: the batch stops there, earlier items stay applied, later ones are reported as skipped. The writes of one batch are one step in Live's undo history, so a single undo takes back a batch that stopped part way. `batch`, `undo`, `redo`, `search_browser` and `check_arrangement_sync` cannot be batch items.

`get_changes` reads the script's record of what changed in the set (the last 500 events) from a cursor, without consuming it. `near_command` marks events that happened during a write command or within half a second after it, which is when Live reports a command's own edits. It is a hint about who made the change, not proof: an edit made by hand in that same half second is marked too. `dropped: true` means events were lost and the set should be read again.

New guarded writes use opaque IDs from `get_target_identity` or feature read responses. IDs are local to one script instance, bounded to 4096 retained objects and invalidated on script shutdown. Re-read after an identity mismatch or eviction. Names and indices alone are insufficient for these writes. Live proxy equality is used rather than Python wrapper identity.

Batched setters preflight every field and snapshot before writing, use tolerance for numeric readback, and report rollback failures explicitly. Live does not guarantee transactional property writes; an error with `rollback_complete: false` requires inspecting the set before further edits. Automation replacement, warp/loop writes and render/resampling remain deferred.

Modern MIDI additions validate at most 10000 notes before mutation, accept velocity 0..127, and preserve supported extended values. New notes receive new host IDs; existing note IDs are not reused by additive writes. Legacy writes report unsupported fields. Clip-type support is detected at runtime. Offline compatibility tests are not a claim of verification on any particular Live version.

## Who can connect

The Remote Script listens on 127.0.0.1 unless `~/.config/ableton-mcp/remote.json` (or `ABLETON_MCP_REMOTE_CONFIG`) exists on the Live machine. That file must hold exactly `listen` (an IPv4 address), `allow_clients` (a non-empty list of IPv4 addresses) and `secret` (at least 4 characters; `ableton-mcp-remote enable` generates a 4-digit PIN so it can be typed on the other machine). A file that is missing a field, has an extra one or cannot be parsed leaves Live on 127.0.0.1 and admits no remote client. The listen address is read when the script loads; the allowlist and secret are read on each connection.

A connection from another machine is closed without a reply unless its address is on the allowlist. An allowed client then gets ten seconds to send `hello`, receive a nonce, and answer with `authenticate`: an HMAC-SHA256 over that nonce and one of its own, keyed with the secret. Live replies with its own HMAC, which the MCP server checks before sending anything else. Any other command before that is answered with `auth_required` and the connection is closed; a wrong proof is answered after a one-second delay and the connection is closed. Connections from 127.0.0.1 skip this, as before.

There is no lockout: a wrong proof costs one second, so a program on an allowlisted machine could try all 10,000 PINs in under three hours, and anyone who records one handshake can find a short secret offline. The allowlist is what keeps other machines out; choose a long `secret` if that is not enough.

This authenticates the two ends when they connect. It does not encrypt or sign the commands that follow, so someone able to alter traffic between the machines could still inject commands. The safety policy above applies to remote clients exactly as to local ones.
