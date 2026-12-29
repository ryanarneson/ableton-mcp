# ableton_mcp_server.py
from mcp.server.fastmcp import FastMCP, Context
from mcp.server.fastmcp.exceptions import ToolError
import socket
import asyncio
from . import audio
import json
import logging
import os
import re
import threading
from dataclasses import dataclass, field
from contextlib import asynccontextmanager
from typing import AsyncIterator, Dict, Any, List, Literal, Union


import hashlib
import hmac
import secrets

from .targets import TargetError, load_target

# Configure logging
logging.basicConfig(level=logging.INFO, 
                    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger("AbletonMCPServer")

class AbletonCommandError(Exception):
    """A valid command error response; the socket remains usable."""

    def __init__(self, message, error=None):
        super().__init__(message)
        self.error = error or {}


class AbletonAuthError(Exception):
    """The remote Live and this server could not prove the shared secret to each other.

    reason: "rejected" (Live refused the secret), "outdated" (its Remote Script
    has no authentication), or "unverified" (anything else).
    """

    def __init__(self, message, reason="unverified"):
        super().__init__(message)
        self.reason = reason


def _auth_mac(secret: str, role: str, nonce: str, client_nonce: str) -> str:
    message = f"ableton-mcp|{role}|{nonce}|{client_nonce}"
    return hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


@dataclass
class AbletonConnection:
    host: str
    port: int
    sock: socket.socket = None
    # Shared secret of a Live on another machine (targets.json); None for local.
    secret: str = field(default=None, repr=False)

    # One socket, several threads: tool calls run on the MCP worker while the
    # passive poller drains events on its own thread. Serialise so their
    # sendall/recv pairs cannot interleave.
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def connect(self) -> bool:
        """Connect to the Ableton Remote Script socket server"""
        if self.sock:
            return True

        try:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.sock.settimeout(5.0)
            self.sock.connect((self.host, self.port))
            self.sock.settimeout(None)
            logger.info(f"Connected to Ableton at {self.host}:{self.port}")
        except Exception as e:
            logger.error(f"Failed to connect to Ableton at {self.host}:{self.port}: {str(e)}")
            self.disconnect()
            return False
        if self.secret:
            try:
                self._authenticate()
            except AbletonAuthError:
                self.disconnect()
                raise
            except Exception as e:
                self.disconnect()
                raise AbletonAuthError(f"Authentication with Live at {self.host} did not complete: {e}") from e
        return True

    def _exchange(self, command_type: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """One request and its reply, before the connection is in normal use."""
        self.sock.settimeout(15.0)
        self.sock.sendall(json.dumps({"type": command_type, "params": params}).encode("utf-8"))
        return json.loads(self.receive_full_response(self.sock).decode("utf-8"))

    def _authenticate(self):
        """Prove the secret to Live and make Live prove it back.

        The secret itself is never sent: each side sends an HMAC over two
        fresh nonces. Commands after this are not encrypted or signed.
        """
        where = f"Live at {self.host}:{self.port}"
        hello = self._exchange("hello", {})
        if hello.get("status") != "success":
            raise AbletonAuthError(
                f"{where} runs a Remote Script without remote authentication ({hello.get('message')}). "
                "Run `ableton-mcp-install-script` on that machine and restart Live.", "outdated")
        offer = hello.get("result") or {}
        nonce = offer.get("nonce")
        if offer.get("auth") != "hmac-sha256" or not isinstance(nonce, str) or not nonce:
            raise AbletonAuthError(
                f"{where} did not ask for the secret configured for this target, so it cannot be verified "
                "and nothing was sent. If Live is reached on this machine or through a tunnel, remove the "
                "secret from the target.")
        client_nonce = secrets.token_hex(32)
        reply = self._exchange("authenticate", {
            "client_nonce": client_nonce, "mac": _auth_mac(self.secret, "client", nonce, client_nonce)})
        if reply.get("status") != "success":
            raise AbletonAuthError(
                f"{where} rejected the secret for this target. It must match the secret in remote.json "
                "on the Live machine.", "rejected")
        proof = (reply.get("result") or {}).get("mac")
        if not isinstance(proof, str) or not hmac.compare_digest(
                _auth_mac(self.secret, "server", nonce, client_nonce), proof):
            raise AbletonAuthError(f"{where} did not prove it holds the secret, so no command was sent to it.")
        self.sock.settimeout(None)
        logger.info(f"Authenticated with {where}")
    
    def disconnect(self):
        """Disconnect from the Ableton Remote Script"""
        with self._lock:
            if self.sock:
                try:
                    self.sock.close()
                except Exception as e:
                    logger.error(f"Error disconnecting from Ableton: {str(e)}")
                finally:
                    self.sock = None

    def receive_full_response(self, sock, buffer_size=8192):
        """Receive one JSON response using the command's socket timeout."""
        data = bytearray()
        while True:
            chunk = sock.recv(buffer_size)
            if not chunk:
                raise ConnectionError("Connection closed before receiving a complete response")
            data.extend(chunk)

            try:
                decoded = data.decode("utf-8")
            except UnicodeDecodeError as e:
                # A TCP chunk may end between the bytes of a UTF-8 character.
                # Invalid bytes elsewhere are an error, not an incomplete frame.
                if e.reason == "unexpected end of data" and e.end == len(data):
                    continue
                raise

            try:
                json.loads(decoded)
            except json.JSONDecodeError:
                continue
            logger.info("Received complete response (%d bytes)", len(data))
            return bytes(data)

    def send_command(self, command_type: str, params: Dict[str, Any] = None) -> Dict[str, Any]:
        """Send a command to Ableton and return the response.

        Serialised on ``self._lock``: the request and its response are one
        indivisible exchange on a shared socket. Holding the lock across the
        whole round-trip (including reconnect) is what keeps a concurrent
        caller from reading someone else's reply.
        """
        with self._lock:
            return self._send_command_locked(command_type, params)

    def _send_command_locked(self, command_type: str, params: Dict[str, Any] = None) -> Dict[str, Any]:
        if not self.sock and not self.connect():
            raise ConnectionError("Not connected to Ableton")

        command = {
            "type": command_type,
            "params": params or {}
        }
        
        # Check if this is a state-modifying command
        is_modifying_command = command_type in [
            "create_midi_track", "create_audio_track", "set_track_name",
            "create_clip", "create_audio_clip", "add_notes_to_clip", "set_clip_name",
            "delete_clip",
            "clear_notes_from_clip",
            "set_tempo", "fire_clip", "stop_clip", "set_device_parameter",
            "start_playback", "stop_playback", "load_instrument_or_effect",
            # Arrangement view commands
            "switch_to_arrangement_view", "set_current_song_time",
            "duplicate_session_clip_to_arrangement",
            "create_locator"
        ]

        # Commands whose work on Live's main thread can take noticeably longer
        # than the default modifying-command budget (e.g. importing/decoding a
        # large audio file). Give them a wider socket timeout so we don't time
        # out before the Remote Script's own queue does.
        long_running_commands = {"create_audio_clip": 65.0, "batch": 65.0, "load_browser_item": 65.0, "record_arrangement": 65.0}
        
        try:
            logger.info(f"Sending command: {command_type} with params: {params}")
            
            # Send the command
            self.sock.sendall(json.dumps(command).encode('utf-8'))
            logger.info(f"Command sent, waiting for response...")
            
            # Set timeout based on command type
            if command_type in long_running_commands:
                timeout = long_running_commands[command_type]
            else:
                timeout = 15.0 if is_modifying_command else 10.0
            self.sock.settimeout(timeout)

            # Receive the response
            response_data = self.receive_full_response(self.sock)
            logger.info(f"Received {len(response_data)} bytes of data")

            # Parse the response
            response = json.loads(response_data.decode('utf-8'))
            logger.info(f"Response parsed, status: {response.get('status', 'unknown')}")

            if response.get("status") == "error":
                logger.error(f"Ableton error: {response.get('message')}")
                raise AbletonCommandError(response.get("message", "Unknown error from Ableton"), response.get("error"))
            
            return response.get("result", {})
        except AbletonCommandError:
            raise
        except socket.timeout:
            logger.error("Socket timeout while waiting for response from Ableton")
            self.disconnect()
            raise Exception("Timeout waiting for Ableton response")
        except (ConnectionError, BrokenPipeError, ConnectionResetError) as e:
            logger.error(f"Socket connection error: {str(e)}")
            self.disconnect()
            raise Exception(f"Connection to Ableton lost: {str(e)}")
        except json.JSONDecodeError as e:
            logger.error(f"Invalid JSON response from Ableton: {str(e)}")
            if 'response_data' in locals() and response_data:
                logger.error(f"Raw response (first 200 bytes): {response_data[:200]}")
            self.disconnect()
            raise Exception(f"Invalid response from Ableton: {str(e)}")
        except Exception as e:
            logger.error(f"Error communicating with Ableton: {str(e)}")
            self.disconnect()
            raise Exception(f"Communication error with Ableton: {str(e)}")

@asynccontextmanager
async def server_lifespan(server: FastMCP) -> AsyncIterator[Dict[str, Any]]:
    """Manage server startup and shutdown lifecycle"""
    try:
        logger.info("AbletonMCP server starting up")

        script_info = None
        try:
            get_ableton_connection()
            logger.info("Successfully connected to Ableton on startup")
            from .script_handshake import get_cached_script_info

            # get_ableton_connection() handshakes on every new connection.
            script_info = get_cached_script_info()
        except Exception as e:
            logger.warning(f"Could not connect to Ableton on startup: {str(e)}")
            logger.warning("Make sure the Ableton Remote Script is running")

        yield {"script_info": script_info}
    finally:
        global _ableton_connection
        if _ableton_connection:
            logger.info("Disconnecting from Ableton on shutdown")
            _ableton_connection.disconnect()
            _ableton_connection = None
        logger.info("AbletonMCP server shut down")

# Create the MCP server with lifespan support
mcp = FastMCP(
    "AbletonMCP",
    lifespan=server_lifespan
)

# Global connection for resources
_ableton_connection = None

def get_ableton_connection():
    """Get or create a persistent Ableton connection"""
    global _ableton_connection

    if _ableton_connection is not None and _ableton_connection.sock is not None:
        try:
            # Check if the socket is still alive by peeking for data
            # MSG_PEEK + MSG_DONTWAIT will raise BlockingIOError if alive but no data,
            # or return b'' if the remote end has closed the connection.
            _ableton_connection.sock.setblocking(False)
            try:
                data = _ableton_connection.sock.recv(1, socket.MSG_PEEK)
                if data == b'':
                    raise ConnectionError("Remote end closed")
            except BlockingIOError:
                pass  # Socket is alive, just no data waiting — this is normal
            finally:
                _ableton_connection.sock.setblocking(True)
            return _ableton_connection
        except Exception as e:
            logger.warning(f"Existing connection is no longer valid: {str(e)}")
            try:
                _ableton_connection.disconnect()
            except:
                pass
            _ableton_connection = None
    elif _ableton_connection is not None:
        # Dropped after an earlier failure. Start over so the new connection
        # gets a fresh handshake instead of reconnecting lazily inside
        # send_command with a stale capability cache.
        _ableton_connection = None

    # Connection doesn't exist or is invalid, create a new one
    if _ableton_connection is None:
        target = load_target()      # a TargetError reaches the caller as it is
        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            try:
                logger.info(f"Connecting to Ableton at {target.host}:{target.port} (attempt {attempt}/{max_attempts})...")
                _ableton_connection = AbletonConnection(host=target.host, port=target.port, secret=target.secret)
                if _ableton_connection.connect():
                    logger.info("Created new persistent connection to Ableton")
                    # Every new connection may be to a different Live or script
                    # (Live started after the server, or restarted with an
                    # updated script), so the capability cache is refreshed here
                    # rather than only at server startup. handshake() records
                    # its own failures and never raises.
                    from .script_handshake import handshake
                    handshake(_ableton_connection.send_command)
                    return _ableton_connection
                else:
                    _ableton_connection = None
            except AbletonAuthError:
                # Retrying cannot help, and each failure costs a delay on Live's side.
                _ableton_connection = None
                raise
            except Exception as e:
                logger.error(f"Connection attempt {attempt} failed: {str(e)}")
                if _ableton_connection:
                    _ableton_connection.disconnect()
                    _ableton_connection = None

            if attempt < max_attempts:
                import time
                time.sleep(1.0)
        
        # If we get here, all connection attempts failed
        if _ableton_connection is None:
            logger.error("Failed to connect to Ableton after multiple attempts")
            raise Exception("Could not connect to Ableton. Make sure the Remote Script is running.")
    
    return _ableton_connection


def _identity_fields(target_id=None, clip_id=None) -> dict:
    """Optional identity checks for the index-addressed write tools.

    An older Remote Script would ignore these fields and write anyway, which
    is the opposite of what the caller asked for, so that is an error here.
    """
    fields = {}
    if target_id is not None:
        fields["target_id"] = target_id
    if clip_id is not None:
        fields["clip_id"] = clip_id
    if fields:
        from .remote_script_install import EXPECTED_REMOTE_SCRIPT_VERSION
        from .script_handshake import get_cached_script_info
        info = get_cached_script_info() or {}
        if not info.get("write_identity_check"):
            raise RuntimeError(
                "The loaded Remote Script "
                f"(version {info.get('script_version')!r}, expected {EXPECTED_REMOTE_SCRIPT_VERSION}) "
                "cannot check target_id/clip_id on this command, so nothing was sent. "
                "Run `ableton-mcp-install-script` and restart Ableton Live, or call again without the IDs.")
    return fields


# Core Tool endpoints

@mcp.tool()
def get_locators(ctx: Context) -> str:
    """List timeline locators with stable identities."""
    return json.dumps(get_ableton_connection().send_command("get_locators", {}))


@mcp.tool()
def get_target_identity(ctx: Context, track_index: int = 0, track_type: str = "track", clip_index: int = None) -> str:
    """Read opaque target IDs before guarded edits; re-read after a stale-target error."""
    params = {"track_index": track_index, "track_type": track_type}
    if clip_index is not None:
        params["clip_index"] = clip_index
    return json.dumps(get_ableton_connection().send_command("get_target_identity", params))


@mcp.tool()
def get_session_info(ctx: Context) -> str:
    """Get detailed information about the current Ableton session

    Parameters:
    """
    try:
        ableton = get_ableton_connection()
        result = ableton.send_command("get_session_info")
        return json.dumps(result, separators=(",", ":"))
    except Exception as e:
        logger.error(f"Error getting session info from Ableton: {str(e)}")
        return f"Error getting session info: {str(e)}"


@mcp.tool()
def get_remote_script_info(ctx: Context) -> str:
    """
    Report Ableton Remote Script version and capabilities (handshake).

    Use this to verify the Live-side bridge matches this MCP server package.
    """
    try:
        from .remote_script_install import EXPECTED_REMOTE_SCRIPT_VERSION
        from .script_handshake import get_cached_script_info, handshake

        ableton = get_ableton_connection()
        info = handshake(ableton.send_command)
        cached = dict(get_cached_script_info() or info)
        cached["expected_version"] = EXPECTED_REMOTE_SCRIPT_VERSION
        return json.dumps(cached, separators=(",", ":"))
    except Exception as e:
        logger.error(f"Error getting remote script info: {str(e)}")
        return f"Error getting remote script info: {str(e)}"

@mcp.tool()
def get_track_info(ctx: Context, track_index: int) -> str:
    """
    Get detailed information about a specific track in Ableton.

    Each clip slot's clip includes midi_clip_type (Live 13+): 0 = normal MIDI
    clip (piano roll), 1 = Step Sequencer clip, null = not a MIDI clip or a
    Live version without the attribute. Check it before writing notes:
    add_notes_to_clip and clear_notes_from_clip refuse any clip whose
    midi_clip_type is not 0/null. If the type exists but cannot be read,
    midi_clip_type is null and midi_clip_type_error explains why; writes to
    such a clip are refused too.

    Parameters:
    - track_index: The index of the track to get information about
    """
    try:
        ableton = get_ableton_connection()
        result = ableton.send_command("get_track_info", {"track_index": track_index})
        return json.dumps(result, separators=(",", ":"))
    except Exception as e:
        logger.error(f"Error getting track info from Ableton: {str(e)}")
        return f"Error getting track info: {str(e)}"



@mcp.tool()
def get_clip_notes(
    ctx: Context,
    track_index: int,
    clip_index: int,
) -> str:
    """
    Read all MIDI notes from a Session-view clip.

    Returns pitch, start_time, duration, velocity, mute, plus probability,
    velocity_deviation, release_velocity and note_id when Live provides them.
    The note dicts can be passed straight back to add_notes_to_clip.

    Also returns midi_clip_type (Live 13+; null on older Live) and
    notes_may_not_match_ui. When notes_may_not_match_ui is true (e.g. a Live 13
    Step Sequencer clip) the returned notes are NOT what the user sees or hears:
    the API cannot read the clip's steps, and any notes listed were stored
    invisibly. Do not reason about the clip's musical content from them.
    It is also true, with midi_clip_type_error set, when the clip type could
    not be determined.

    Parameters:
    - track_index: Track that owns the clip
    - clip_index: Session clip slot index
    """
    try:
        from .script_handshake import require_capability

        missing = require_capability("get_clip_notes")
        if missing:
            return missing
        ableton = get_ableton_connection()
        result = ableton.send_command(
            "get_clip_notes",
            {"track_index": track_index, "clip_index": clip_index},
        )
        return json.dumps(result, separators=(",", ":"))
    except Exception as e:
        logger.error(f"Error getting clip notes: {str(e)}")
        return f"Error getting clip notes: {str(e)}"



@mcp.tool()
def get_device_parameters(
    ctx: Context,
    track_index: int,
    device_index: int,
) -> str:
    """
    Read all parameters for a device on a track (name, value, min, max).

    Parameters:
    - track_index: Track that owns the device
    - device_index: Index into the track's device chain
    """
    try:
        ableton = get_ableton_connection()
        result = ableton.send_command(
            "get_device_parameters",
            {"track_index": track_index, "device_index": device_index},
        )
        return json.dumps(result, separators=(",", ":"))
    except Exception as e:
        logger.error(f"Error getting device parameters: {str(e)}")
        return f"Error getting device parameters: {str(e)}"


@mcp.tool()
def get_session_snapshot(
    ctx: Context,
    include_notes: bool = True,
    include_params: bool = True,
    track_indices: List[int] = None,
    sections: List[Literal["session", "tracks", "scenes", "return_tracks", "master_track", "cue_points"]] = None,
) -> str:
    """
    Capture a project state snapshot: everything, or only the part you need.

    A full snapshot of a real set is very large. Narrow it whenever you can:
    track_indices for the tracks you are working on, sections for the parts
    you want, and include_notes / include_params set to false unless you need
    them.

    Parameters:
    - include_notes: Include MIDI note arrays in clips (default True)
    - include_params: Include device parameter values (default True)
    - track_indices: Only these regular tracks (default: all). Each keeps its
      real index in the result.
    - sections: Only these top-level parts (default: all): session, tracks,
      scenes, return_tracks, master_track, cue_points.
    """
    try:
        from .script_handshake import require_capability

        missing = require_capability("get_session_snapshot")
        if missing:
            return missing
        ableton = get_ableton_connection()
        params = {"include_notes": include_notes, "include_params": include_params}
        if track_indices is not None or sections is not None:
            from .script_handshake import get_cached_script_info
            info = get_cached_script_info() or {}
            if not info.get("snapshot_scope"):
                # An older script would ignore the scope and return the whole set.
                raise RuntimeError(
                    f"The loaded Remote Script (version {info.get('script_version')!r}) cannot narrow a "
                    "snapshot, so nothing was sent. Run `ableton-mcp-install-script` and restart Ableton Live.")
            if track_indices is not None:
                params["track_indices"] = track_indices
            if sections is not None:
                params["sections"] = sections
        result = ableton.send_command("get_session_snapshot", params)
        return json.dumps(result, separators=(",", ":"))
    except Exception as e:
        logger.error(f"Error getting session snapshot: {str(e)}")
        return f"Error getting session snapshot: {str(e)}"


@mcp.tool()
def create_clip(ctx: Context, track_index: int, clip_index: int, length: float = 4.0, target_id: str = None) -> str:
    """
    Create a new MIDI clip in the specified track and clip slot.

    Parameters:
    - track_index: The index of the track to create the clip in
    - clip_index: The index of the clip slot to create the clip in
    - length: The length of the clip in beats (default: 4.0)
    - target_id: Optional. The track's target_id from get_target_identity. When
      given, Live refuses the write unless the track at track_index is still
      that track (tracks shift when one is added, deleted or moved).
    """
    try:
        ableton = get_ableton_connection()
        ableton.send_command("create_clip", dict({
            "track_index": track_index,
            "clip_index": clip_index,
            "length": length
        }, **_identity_fields(target_id)))
        return f"Created new clip at track {track_index}, slot {clip_index} with length {length} beats"
    except Exception as e:
        logger.error(f"Error creating clip: {str(e)}")
        return f"Error creating clip: {str(e)}"

def _format_audio_clip_result(result, track_index: int, clip_index: int, requested_warping) -> str:
    result = result if isinstance(result, dict) else {}
    length = result.get("length")
    warped = result.get("warping")
    text = (f"Created audio clip '{result.get('name', 'clip')}' at track {track_index}, "
            f"slot {clip_index}")
    if warped is None:
        # Older Remote Script: only the length is known.
        text += f" (length {'?' if length is None else length} beats; warp state not reported)"
        if requested_warping is not None:
            text += (". Warning: the warping argument was ignored; update the "
                     "Remote Script and restart Live")
        return text

    seconds = result.get("file_seconds")
    file_beats = result.get("file_beats_at_tempo")
    tempo = result.get("tempo")
    text += f" (warping {'on' if warped else 'off'}"
    if warped and length is not None:
        text += f", length {length:.4f} beats"
    if seconds is not None and file_beats is not None:
        text += f"; the file is {seconds:.3f} s = {file_beats:.4f} beats at {tempo:g} BPM"
    text += ")"

    if requested_warping is not None and warped != requested_warping:
        text += (f". Warning: asked for warping {'on' if requested_warping else 'off'} "
                 f"but Live reports {'on' if warped else 'off'}")
        if result.get("warping_error"):
            text += f" ({result['warping_error']})"
    if warped and requested_warping is None and length is not None and file_beats:
        drift = (length - file_beats) / file_beats * 100.0
        if abs(length - file_beats) > 0.01:
            text += (f". Warning: auto-warp changed the length from {file_beats:.4f} to "
                     f"{length:.4f} beats, so the clip plays {abs(drift):.1f}% "
                     f"{'slow' if drift > 0 else 'fast'} against the set. Use "
                     "warping=false on a fresh slot to keep the file's own timing")
    return text


def _check_path_for_live_machine(path: str) -> None:
    """Refuse a path that cannot be right on the machine Live runs on.

    Live reads the file itself, from its own disk, which is another machine in
    remote mode and another filesystem view when the server runs in WSL. The
    Remote Script reports its platform; without that (an older script) the
    path is passed on unchecked.
    """
    from .script_handshake import get_cached_script_info
    platform = (get_cached_script_info() or {}).get("platform")
    if platform == "win32":
        if re.match(r"^[A-Za-z]:[\\/]", path) or path.startswith("\\\\"):
            return
        hint = ""
        wsl = re.match(r"^/mnt/([A-Za-z])/(.+)$", path)
        if wsl:
            hint = f" This looks like a WSL path; Live would know it as {wsl.group(1).upper()}:\\" + wsl.group(2).replace("/", "\\") + "."
        raise ValueError(
            f"path is read by the machine running Live, which is Windows, so it must be an absolute "
            f"Windows path such as C:\\Users\\me\\loop.wav (got {path!r}); nothing was sent.{hint}")
    if platform in ("darwin", "linux"):
        if path.startswith("/"):
            return
        system = "macOS" if platform == "darwin" else "Linux"
        raise ValueError(
            f"path is read by the machine running Live, which is {system}, so it must be an absolute "
            f"path starting with / (got {path!r}); nothing was sent.")


@mcp.tool()
def create_audio_clip(ctx: Context, track_index: int, clip_index: int, path: str, warping: bool = None, target_id: str = None) -> str:
    """
    Create a new audio clip in an audio track's clip slot by importing a file.

    Requires Ableton Live 12.0.5 or newer — the underlying
    ClipSlot.create_audio_clip Live API was introduced in 12.0.5 and is not
    available in earlier 12.0.x releases.

    Parameters:
    - track_index: The index of the audio track to create the clip in
    - clip_index: The index of the clip slot to create the clip in
    - path: Absolute path to a supported audio file (e.g. a .wav), on the
      machine running Live and in that machine's own form (C:\\... when Live
      is on Windows, /... on macOS). Live opens the file itself, so a path on
      the MCP server's machine, a WSL path or a relative path does not work
      and is refused. The target track must be an audio track and the clip
      slot must be empty.
    - warping: Leave unset to keep Live's own choice. Live may auto-warp an
      imported file and round its length to a whole number of bars, which
      makes it drift against the set. Pass false to keep the file's own
      timing, or true to force warping on.
    - target_id: Optional. The track's target_id from get_target_identity. When
      given, Live refuses the write unless the track at track_index is still
      that track (tracks shift when one is added, deleted or moved).

    The reply reports whether the clip is warped, its length, and the file's
    own length, and warns when auto-warp changed the length.
    """
    try:
        ableton = get_ableton_connection()
        _check_path_for_live_machine(path)
        params = {"track_index": track_index, "clip_index": clip_index, "path": path}
        if warping is not None:
            params["warping"] = warping
        params.update(_identity_fields(target_id))
        result = ableton.send_command("create_audio_clip", params)
        return _format_audio_clip_result(result, track_index, clip_index, warping)
    except Exception as e:
        logger.error(f"Error creating audio clip: {str(e)}")
        return f"Error creating audio clip: {str(e)}"

@mcp.tool()
def add_notes_to_clip(
    ctx: Context,
    track_index: int,
    clip_index: int,
    notes: List[Dict[str, Union[int, float, bool]]],
    target_id: str = None,
    clip_id: str = None,
) -> str:
    """
    Add MIDI notes to a Session clip. Writes are additive; use
    clear_notes_from_clip first to replace the clip's contents.

    Note fields (only pitch is required; defaults in brackets):
    - pitch: integer 0..127
    - start_time: beats from clip start [0.0]
    - duration: beats, > 0 [0.25]
    - velocity: 0..127 [100]
    - mute: boolean [false]
    - probability: 0.0..1.0 [1.0]
    - velocity_deviation: -127..127 [0.0]
    - release_velocity: 0..127 [64]
    Other keys (e.g. note_id from get_clip_notes) are ignored. Out-of-range
    values fail the whole call; nothing is clamped and nothing is written.

    Fails with an error (and leaves the clip unchanged) when the clip is a
    Live 13 Step Sequencer clip (midi_clip_type != 0), or when its type cannot
    be determined: Live accepts such notes but never shows or plays them. The user must convert the clip to MIDI
    first. get_track_info shows each clip's midi_clip_type.

    The result reports api_used: "add_new_notes" (all fields stored) or
    "set_notes" (old Live; probability/velocity_deviation/release_velocity
    are dropped and listed as ignored).

    Parameters:
    - track_index: The index of the track containing the clip
    - clip_index: The index of the clip slot containing the clip
    - notes: List of note dictionaries as described above
    - target_id: Optional. The track's target_id from get_target_identity. When
      given, Live refuses the write unless the track at track_index is still
      that track (tracks shift when one is added, deleted or moved).
    - clip_id: Optional. The clip's target_id from get_target_identity (or
      get_notes). When given, Live refuses the write unless the clip at
      clip_index is still that clip.
    """
    try:
        ableton = get_ableton_connection()
        result = ableton.send_command("add_notes_to_clip", dict({
            "track_index": track_index,
            "clip_index": clip_index,
            "notes": notes
        }, **_identity_fields(target_id, clip_id)))
    except Exception as e:
        logger.error(f"Error adding notes to clip: {str(e)}")
        raise ToolError(f"Error adding notes to clip: {str(e)}") from e
    return _format_add_notes_result(result, notes, track_index, clip_index)


def _format_add_notes_result(result, notes, track_index: int, clip_index: int) -> str:
    result = result if isinstance(result, dict) else {}
    count = result.get("note_count", len(notes))
    api_used = result.get("api_used", "unknown")
    midi_clip_type = result.get("midi_clip_type")
    before = result.get("clip_note_count_before")
    after = result.get("clip_note_count")
    where = f"clip at track {track_index}, slot {clip_index}"
    details = (f"(api_used={api_used}, midi_clip_type="
               f"{'null' if midi_clip_type is None else midi_clip_type})")
    if before is None or after is None:
        # Older Remote Script or unreadable clip: only the sent count is known.
        text = (f"Sent {count} note(s) to {where} {details}. Live did not report "
                "how many the clip holds; check with get_clip_notes")
    elif after - before == count:
        text = f"Added {count} note(s) to {where}; the clip now holds {after} {details}"
    else:
        text = (f"Sent {count} note(s) to {where}, but the clip went from {before} to "
                f"{after} note(s) {details}. Warning: {count - (after - before)} of them "
                "did not add to the count (a new note replaces an existing note of "
                "the same pitch that it overlaps)")
    outside = result.get("notes_outside_clip") or []
    if outside:
        listed = ", ".join(f"pitch {n.get('pitch')} at beat {n.get('start_time')}" for n in outside[:10])
        text += (f". Warning: {len(outside)} note(s) start at or after the clip end "
                 f"(beat {result.get('clip_end')}) and will not play until the clip is "
                 f"lengthened: {listed}{' ...' if len(outside) > 10 else ''}")
    ignored = result.get("ignored_fields")
    if ignored:
        text += (
            ". Warning: this Live version only supports the legacy set_notes API; "
            f"these fields were not stored: {', '.join(ignored)}"
        )
    return text


@mcp.tool()
def clear_notes_from_clip(
    ctx: Context,
    track_index: int,
    clip_index: int,
    target_id: str = None,
    clip_id: str = None,
) -> str:
    """
    Remove all MIDI notes from a Session clip.

    Writes are additive (add_notes_to_clip only appends), so to truly *modify*
    a clip you clear it first, then add the new notes. Use this with
    get_clip_notes and add_notes_to_clip for a real read -> modify -> write
    loop: read the notes, edit the list, clear_notes_from_clip, then
    add_notes_to_clip the edited notes.

    Fails with an error (and leaves the clip unchanged) for a Live 13 Step
    Sequencer clip (midi_clip_type != 0) or a clip whose type cannot be read.

    Parameters:
    - track_index: The index of the track containing the clip
    - clip_index: The index of the clip slot containing the clip
    - target_id: Optional. The track's target_id from get_target_identity. When
      given, Live refuses the write unless the track at track_index is still
      that track (tracks shift when one is added, deleted or moved).
    - clip_id: Optional. The clip's target_id from get_target_identity (or
      get_notes). When given, Live refuses the write unless the clip at
      clip_index is still that clip.
    """
    try:
        from .script_handshake import require_capability

        missing = require_capability("clear_notes_from_clip")
        if missing:
            return missing
        ableton = get_ableton_connection()
        result = ableton.send_command("clear_notes_from_clip", dict({
            "track_index": track_index,
            "clip_index": clip_index
        }, **_identity_fields(target_id, clip_id)))
        return "Cleared {n} note(s) from clip '{name}' (track {t}, slot {c})".format(
            n=result.get("cleared_count", "?"),
            name=result.get("clip_name", "clip"),
            t=track_index,
            c=clip_index,
        )
    except Exception as e:
        logger.error(f"Error clearing notes from clip: {str(e)}")
        raise ToolError(f"Error clearing notes from clip: {str(e)}") from e


@mcp.tool()
def set_arrangement_clip_name(ctx: Context, track_index: int, clip_index: int, name: str, target_id: str = None, clip_id: str = None) -> str:
    """
    Set the name of a clip placed in the Arrangement timeline.

    Parameters:
    - track_index: The index of the track containing the clip
    - clip_index: The index of the clip within track.arrangement_clips, in the
      same order returned by get_arrangement_clips (i.e. ordered by start_time)
    - name: The new name for the clip
    - target_id: Optional. The track's target_id from get_target_identity. When
      given, Live refuses the write unless the track at track_index is still
      that track (tracks shift when one is added, deleted or moved).
    - clip_id: Optional. The clip's target_id from get_arrangement_clips. When
      given, Live refuses the write unless the clip at clip_index is still
      that clip (arrangement indices shift when clips are added or moved).
    """
    try:
        ableton = get_ableton_connection()
        result = ableton.send_command("set_arrangement_clip_name", dict({
            "track_index": track_index,
            "clip_index": clip_index,
            "name": name
        }, **_identity_fields(target_id, clip_id)))
        return f"Renamed arrangement clip at track {track_index}, index {clip_index} to '{result.get('name', name)}'"
    except Exception as e:
        logger.error(f"Error setting arrangement clip name: {str(e)}")
        return f"Error setting arrangement clip name: {str(e)}"

@mcp.tool()
def load_instrument_or_effect(
    ctx: Context, track_index: int, uri: str, target_id: str = None,
    track_type: Literal["track", "return", "master"] = "track",
) -> str:
    """
    Load an instrument or effect onto a track, return track or the master track using its URI.

    Parameters:
    - track_index: The index of the track within the track_type list (0 for master)
    - track_type: "track" (default), "return" or "master". Returns and the
      master take audio effects only; Live answers an instrument by creating a
      new MIDI track, which is reported as an error (undo removes it).
    - uri: The URI of the instrument or effect to load (e.g., 'query:Synths#Instrument%20Rack:Bass:FileId_5116')
    - target_id: Optional. The track's target_id from get_target_identity. When
      given, Live refuses the write unless the track at track_index is still
      that track (tracks shift when one is added, deleted or moved).
    """
    try:
        ableton = get_ableton_connection()
        params = dict({"track_index": track_index, "item_uri": uri}, **_identity_fields(target_id))
        where = f"track {track_index}"
        if track_type != "track":
            from .script_handshake import get_cached_script_info
            info = get_cached_script_info() or {}
            if track_type not in (info.get("load_track_types") or ()):
                # An older script ignores track_type and loads onto a regular track.
                raise RuntimeError(
                    f"The loaded Remote Script (version {info.get('script_version')!r}) cannot load onto "
                    f"a {track_type} track, so nothing was sent. Run `ableton-mcp-install-script` and restart Ableton Live.")
            params["track_type"] = track_type
            where = "the master track" if track_type == "master" else f"return track {track_index}"
        result = ableton.send_command("load_browser_item", params)

        # Check if the instrument was loaded successfully
        if result.get("loaded", False):
            new_devices = result.get("new_devices", [])
            if new_devices:
                return f"Loaded instrument with URI '{uri}' on {where}. New devices: {', '.join(new_devices)}"
            else:
                devices = result.get("devices_after", [])
                return f"Loaded instrument with URI '{uri}' on {where}. Devices on track: {', '.join(devices)}"
        else:
            return f"Failed to load instrument with URI '{uri}'"
    except Exception as e:
        logger.error(f"Error loading instrument by URI: {str(e)}")
        return f"Error loading instrument by URI: {str(e)}"

@mcp.tool()
def fire_clip(ctx: Context, track_index: int, clip_index: int) -> str:
    """
    Start playing a clip.

    Parameters:
    - track_index: The index of the track containing the clip
    - clip_index: The index of the clip slot containing the clip
    """
    try:
        ableton = get_ableton_connection()
        result = ableton.send_command("fire_clip", {
            "track_index": track_index,
            "clip_index": clip_index
        })
        return f"Started playing clip at track {track_index}, slot {clip_index}"
    except Exception as e:
        logger.error(f"Error firing clip: {str(e)}")
        return f"Error firing clip: {str(e)}"

@mcp.tool()
def stop_clip(ctx: Context, track_index: int, clip_index: int) -> str:
    """
    Stop playing a clip.

    Parameters:
    - track_index: The index of the track containing the clip
    - clip_index: The index of the clip slot containing the clip
    """
    try:
        ableton = get_ableton_connection()
        result = ableton.send_command("stop_clip", {
            "track_index": track_index,
            "clip_index": clip_index
        })
        return f"Stopped clip at track {track_index}, slot {clip_index}"
    except Exception as e:
        logger.error(f"Error stopping clip: {str(e)}")
        return f"Error stopping clip: {str(e)}"


@mcp.tool()
def start_playback(ctx: Context) -> str:
    """Start playing the Ableton session.

    Parameters:
    """
    try:
        ableton = get_ableton_connection()
        result = ableton.send_command("start_playback")
        return "Started playback"
    except Exception as e:
        logger.error(f"Error starting playback: {str(e)}")
        return f"Error starting playback: {str(e)}"

@mcp.tool()
def stop_playback(ctx: Context) -> str:
    """Stop playing the Ableton session.

    Parameters:
    """
    try:
        ableton = get_ableton_connection()
        result = ableton.send_command("stop_playback")
        return "Stopped playback"
    except Exception as e:
        logger.error(f"Error stopping playback: {str(e)}")
        return f"Error stopping playback: {str(e)}"

@mcp.tool()
def get_browser_tree(ctx: Context, category_type: str = "all") -> str:
    """
    Get a hierarchical tree of browser categories from Ableton.

    Parameters:
    - category_type: Type of categories to get ('all', 'instruments', 'sounds', 'drums', 'audio_effects', 'midi_effects')
    """
    try:
        ableton = get_ableton_connection()
        result = ableton.send_command("get_browser_tree", {
            "category_type": category_type
        })
        
        # Check if we got any categories
        if "available_categories" in result and len(result.get("categories", [])) == 0:
            available_cats = result.get("available_categories", [])
            return (f"No categories found for '{category_type}'. "
                   f"Available browser categories: {', '.join(available_cats)}")
        
        # Format the tree in a more readable way
        total_folders = result.get("total_folders", 0)
        formatted_output = f"Browser tree for '{category_type}' (showing {total_folders} folders):\n\n"
        
        def format_tree(item, indent=0):
            output = ""
            if item:
                prefix = "  " * indent
                name = item.get("name", "Unknown")
                path = item.get("path", "")
                has_more = item.get("has_more", False)
                
                # Add this item
                output += f"{prefix}• {name}"
                if path:
                    output += f" (path: {path})"
                if has_more:
                    output += " [...]"
                output += "\n"
                
                # Add children
                for child in item.get("children", []):
                    output += format_tree(child, indent + 1)
            return output
        
        # Format each category
        for category in result.get("categories", []):
            formatted_output += format_tree(category)
            formatted_output += "\n"
        
        return formatted_output
    except Exception as e:
        error_msg = str(e)
        if "Browser is not available" in error_msg:
            logger.error(f"Browser is not available in Ableton: {error_msg}")
            return f"Error: The Ableton browser is not available. Make sure Ableton Live is fully loaded and try again."
        elif "Could not access Live application" in error_msg:
            logger.error(f"Could not access Live application: {error_msg}")
            return f"Error: Could not access the Ableton Live application. Make sure Ableton Live is running and the Remote Script is loaded."
        else:
            logger.error(f"Error getting browser tree: {error_msg}")
            return f"Error getting browser tree: {error_msg}"

@mcp.tool()
def get_browser_items_at_path(ctx: Context, path: str) -> str:
    """
    Get browser items at a specific path in Ableton's browser.

    Parameters:
    - path: Path in the format "category/folder/subfolder"
            where category is one of the available browser categories in Ableton
    """
    try:
        ableton = get_ableton_connection()
        result = ableton.send_command("get_browser_items_at_path", {
            "path": path
        })
        
        # Check if there was an error with available categories
        if "error" in result and "available_categories" in result:
            error = result.get("error", "")
            available_cats = result.get("available_categories", [])
            return (f"Error: {error}\n"
                   f"Available browser categories: {', '.join(available_cats)}")
        
        return json.dumps(result, separators=(",", ":"))
    except Exception as e:
        error_msg = str(e)
        if "Browser is not available" in error_msg:
            logger.error(f"Browser is not available in Ableton: {error_msg}")
            return f"Error: The Ableton browser is not available. Make sure Ableton Live is fully loaded and try again."
        elif "Could not access Live application" in error_msg:
            logger.error(f"Could not access Live application: {error_msg}")
            return f"Error: Could not access the Ableton Live application. Make sure Ableton Live is running and the Remote Script is loaded."
        elif "Unknown or unavailable category" in error_msg:
            logger.error(f"Invalid browser category: {error_msg}")
            return f"Error: {error_msg}. Please check the available categories using get_browser_tree."
        elif "Path part" in error_msg and "not found" in error_msg:
            logger.error(f"Path not found: {error_msg}")
            return f"Error: {error_msg}. Please check the path and try again."
        else:
            logger.error(f"Error getting browser items at path: {error_msg}")
            return f"Error getting browser items at path: {error_msg}"

@mcp.tool()
def load_drum_kit(ctx: Context, track_index: int, rack_uri: str, kit_path: str, target_id: str = None) -> str:
    """
    Load a drum rack and then load a specific drum kit into it.

    Parameters:
    - track_index: The index of the track to load on
    - rack_uri: The URI of the drum rack to load (e.g., 'Drums/Drum Rack')
    - kit_path: Path to the drum kit inside the browser (e.g., 'drums/acoustic/kit1')
    - target_id: Optional. The track's target_id from get_target_identity. When
      given, Live refuses the write unless the track at track_index is still
      that track (tracks shift when one is added, deleted or moved).
    """
    try:
        ableton = get_ableton_connection()
        identity = _identity_fields(target_id)
        
        # Step 1: Load the drum rack
        result = ableton.send_command("load_browser_item", dict({
            "track_index": track_index,
            "item_uri": rack_uri
        }, **identity))
        
        if not result.get("loaded", False):
            return f"Failed to load drum rack with URI '{rack_uri}'"
        
        # Step 2: Get the drum kit items at the specified path
        kit_result = ableton.send_command("get_browser_items_at_path", {
            "path": kit_path
        })
        
        if "error" in kit_result:
            return f"Loaded drum rack but failed to find drum kit: {kit_result.get('error')}"
        
        # Step 3: Find a loadable drum kit
        kit_items = kit_result.get("items", [])
        loadable_kits = [item for item in kit_items if item.get("is_loadable", False)]
        
        if not loadable_kits:
            return f"Loaded drum rack but no loadable drum kits found at '{kit_path}'"
        
        # Step 4: Load the first loadable kit
        kit_uri = loadable_kits[0].get("uri")
        ableton.send_command("load_browser_item", dict({
            "track_index": track_index,
            "item_uri": kit_uri
        }, **identity))
        
        return f"Loaded drum rack and kit '{loadable_kits[0].get('name')}' on track {track_index}"
    except Exception as e:
        logger.error(f"Error loading drum kit: {str(e)}")
        return f"Error loading drum kit: {str(e)}"

# ── Arrangement view tools ────────────────────────────────────────────────────

@mcp.tool()
def switch_to_arrangement_view(ctx: Context) -> str:
    """Switch Ableton's main window to the Arrangement view.

    Parameters:
    """
    try:
        ableton = get_ableton_connection()
        ableton.send_command("switch_to_arrangement_view")
        return "Switched to Arrangement view"
    except Exception as e:
        logger.error(f"Error switching to arrangement view: {str(e)}")
        return f"Error switching to arrangement view: {str(e)}"


def _format_playhead_result(result, requested: float) -> str:
    actual = result.get("time") if isinstance(result, dict) else None
    if actual is None:
        return (f"Requested playhead at beat {requested}; Live did not report "
                "where it landed. Check get_session_info before relying on it.")
    text = f"Playhead is at beat {actual}"
    if abs(actual - requested) > 1e-6:
        text += f". Warning: requested beat {requested}, Live reports {actual}"
    return text


@mcp.tool()
def set_arrangement_time(ctx: Context, time: float) -> str:
    """
    Move the arrangement playhead to a specific position.

    Parameters:
    - time: Position in beats from the start of the arrangement (e.g. 8.0 = bar 3 in 4/4)
    """
    try:
        ableton = get_ableton_connection()
        result = ableton.send_command("set_current_song_time", {"time": time})
        return _format_playhead_result(result, time)
    except Exception as e:
        logger.error(f"Error setting arrangement time: {str(e)}")
        return f"Error setting arrangement time: {str(e)}"


@mcp.tool()
def get_arrangement_clips(ctx: Context, track_index: int) -> str:
    """
    List all clips placed in the Arrangement timeline for a track.

    Returns the track's target_id and, for each clip, its clip_index,
    target_id, name, start_time, end_time, length, looping and type: what
    edit_arrangement_clip needs to address it.

    Parameters:
    - track_index: The index of the track to inspect
    """
    try:
        ableton = get_ableton_connection()
        result = ableton.send_command("get_arrangement_clips", {"track_index": track_index})
        return json.dumps(result, separators=(",", ":"))
    except Exception as e:
        logger.error(f"Error getting arrangement clips: {str(e)}")
        return f"Error getting arrangement clips: {str(e)}"


@mcp.tool()
def duplicate_to_arrangement(
    ctx: Context,
    track_index: int,
    clip_index: int,
    destination_time: float,
    target_id: str = None,
    clip_id: str = None,
) -> str:
    """
    Copy a Session-view clip into the Arrangement timeline.

    Uses Live's track.duplicate_clip_to_arrangement() API (Live 11 / 12).
    The clip is placed at destination_time beats from the start of the
    arrangement on the same track it lives in.

    Fails with would_overwrite, changing nothing, when the beats the copy
    would cover are not free on that track. The answer names the new
    arrangement clip's clip_index and target_id for edit_arrangement_clip.

    Typical workflow:
      1. create_clip / add_notes_to_clip to build a Session clip
      2. Call duplicate_to_arrangement once per bar/section you need
      3. Call switch_to_arrangement_view to confirm the result in Live

    Parameters:
    - track_index:       Index of the track that owns the Session clip
    - clip_index:        Index of the clip slot in that track (Session view)
    - destination_time:  Beat position in the arrangement to place the clip
                         (e.g. 0.0 = start, 8.0 = bar 3 in 4/4)
    - target_id: Optional. The track's target_id from get_target_identity. When
      given, Live refuses the write unless the track at track_index is still
      that track (tracks shift when one is added, deleted or moved).
    - clip_id: Optional. The clip's target_id from get_target_identity (or
      get_notes). When given, Live refuses the write unless the clip at
      clip_index is still that clip.
    """
    try:
        ableton = get_ableton_connection()
        result = ableton.send_command(
            "duplicate_session_clip_to_arrangement",
            dict({
                "track_index": track_index,
                "clip_index": clip_index,
                "destination_time": destination_time
            }, **_identity_fields(target_id, clip_id))
        )
        clip_name = result.get("clip_name", "clip")
        track_name = result.get("track_name", f"track {track_index}")
        made = ""
        if result.get("target_id") is not None:
            made = (f" (arrangement clip_index {result.get('clip_index')}, target_id {result['target_id']}, "
                    f"beats {result.get('start_time')} to {result.get('end_time')})")
        return (
            f"Duplicated '{clip_name}' from Session slot {clip_index} "
            f"on '{track_name}' to arrangement at beat {destination_time}{made}"
        )
    except Exception as e:
        logger.error(f"Error duplicating clip to arrangement: {str(e)}")
        return f"Error duplicating clip to arrangement: {str(e)}"


@mcp.tool()
def create_locator(
    ctx: Context,
    name: str,
    time: float,
) -> str:
    """
    Create a named locator (cue point) in the Arrangement at a beat position.

    If a locator already exists at that beat (within ~1e-3 tolerance) it is
    renamed instead of toggled off. Time is in beats from the start of the
    arrangement (e.g. 0.0 = start, 16.0 = bar 5 in 4/4).

    Parameters:
    - name: The locator label (e.g. "Chorus", "Verse 1", "Drop")
    - time: Beat position where the locator should sit
    """
    try:
        from .script_handshake import require_capability

        missing = require_capability("create_locator")
        if missing:
            return missing
        ableton = get_ableton_connection()
        result = ableton.send_command(
            "create_locator",
            {"name": name, "time": time}
        )
        return (
            f"Locator '{result.get('name', name)}' set at beat "
            f"{result.get('time', time)}"
        )
    except Exception as e:
        logger.error(f"Error creating locator: {str(e)}")
        return f"Error creating locator: {str(e)}"


from .integration_tools import register_tools as _register_integration_tools
# Looked up at call time, so the connection can be replaced (tests do).
_register_integration_tools(mcp, lambda: get_ableton_connection())


@mcp.tool()
async def record_audio(ctx: Context, seconds: float = 4.0, device: str = audio.DEFAULT_DEVICE) -> str:
    """
    Record what Live is playing to a WAV file, so it can be analyzed with analyze_audio.

    This only records; it does not start playback. Start playback first (start_playback
    or fire_clip), and solo a track first if you want to hear just that track.
    Capture begins about 0.5 s after the call, so start playback a little before the
    part you want. Recording happens in real time, so keep it short (2-8 seconds is
    usually enough). It runs in a worker thread, so other tools stay responsive.

    Requires macOS, ffmpeg and a loopback device (BlackHole 2ch) that receives Live's
    output through a Multi-Output Device. See the "Hearing your session" section of
    the README.

    The recording is made by, and saved on, the machine running the MCP server.
    When Live runs on another machine its output is not audible here, so this
    tool refuses.

    Parameters:
    - seconds: How long to record (max 30)
    - device: Name of the loopback input to record from (default "BlackHole 2ch")
    """
    try:
        target = load_target()
        if target.is_remote:
            raise RuntimeError(
                f"Live runs on another machine ({target.host}); this tool records the audio of the machine "
                "running the MCP server, which cannot hear it. Nothing was recorded.")
        recording = asyncio.create_task(asyncio.to_thread(audio.record, seconds, device))
        try:
            path = await asyncio.shield(recording)
        except asyncio.CancelledError:
            def cleanup_finished(task):
                if not task.cancelled() and task.exception() is None:
                    audio.cleanup_recording(task.result())
            recording.add_done_callback(cleanup_finished)
            raise
        return f"Recorded {seconds:g}s from '{device}' to {path}"
    except Exception as e:
        logger.error(f"Error recording audio: {str(e)}")
        return f"Error recording audio: {str(e)}"


@mcp.tool()
async def analyze_audio(ctx: Context, path: str) -> str:
    """
    Analyze a WAV file recorded with record_audio.

    Returns peak and RMS level (dBFS), crest factor, clipped sample count, stereo
    balance and correlation (1 = mono, near 0 = wide, negative = phase problems),
    and the share of energy in low (<250 Hz), mid (250 Hz-4 kHz) and high (>4 kHz)
    bands. Use it to check levels, compare before/after a change, or spot a muddy
    or harsh mix.

    Parameters:
    - path: The WAV path returned by record_audio (only files in the temp directory
      are read, up to 120 seconds long)
    """
    try:
        return json.dumps(await asyncio.to_thread(audio.analyze, path), separators=(",", ":"), allow_nan=False)
    except Exception as e:
        logger.error(f"Error analyzing audio: {str(e)}")
        return f"Error analyzing audio: {str(e)}"
    finally:
        audio.cleanup_recording(path)


@mcp.tool()
async def analyze_audio_file(ctx: Context, path: str, start_s: float = None, end_s: float = None, bpm: float = None) -> str:
    """Offline file analysis: loudness, spectrum, stereo, estimated rhythm and tonality.

    Requires optional analysis extras. Bounds: 128 MiB file, 120 seconds,
    6 million decoded samples, 8 channels and 8..192 kHz. Does not render,
    overwrite, install dependencies, or access Live. Interpret musical results
    as heuristic estimates. Input file is never deleted.

    path is an absolute path on the machine running the MCP server, which is
    not the Live machine when Live is driven remotely. Relative paths are refused.
    """
    if not os.path.isabs(path):
        raise ToolError(
            f"path must be an absolute path on the machine running the MCP server (got {path!r})")
    try:
        from .ears import analyze
    except ImportError as error:
        raise ToolError('Install ableton-mcp[analysis] to use offline audio analysis') from error
    try:
        result = await asyncio.to_thread(analyze, path, start_s=start_s, end_s=end_s, bpm=bpm)
        return json.dumps(result, allow_nan=False)
    except Exception as error:
        raise ToolError(str(error)) from error


@mcp.tool()
async def preview_midi_transform(ctx: Context, notes: List[Dict[str, Any]], ops: Dict[str, Any], clip_length: float) -> str:
    """Return a pure MIDI transformation preview without reading or writing Live.

    At most 10000 notes. Supported ops: transpose, scale, quantize, swing,
    offset, role_offsets, velocity, articulation and seeded humanize.
    Preserves extended note metadata and IDs; returns new dictionaries.
    Transformed timing wraps to the clip, pitch/velocity clamp to MIDI range.
    """
    from .midi_preview import transform_notes, describe_ops
    try:
        result = await asyncio.to_thread(transform_notes, notes, ops, clip_length)
        return json.dumps({"preview_only": True, "notes": result, "description": describe_ops(ops)}, allow_nan=False)
    except Exception as error:
        raise ToolError(str(error)) from error


# Main execution
def main():
    """Run the MCP server"""
    mcp.run()

if __name__ == "__main__":
    main()