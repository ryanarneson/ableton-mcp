# AbletonMCP/init.py
from __future__ import absolute_import, print_function, unicode_literals

from _Framework.ControlSurface import ControlSurface
import os
import uuid
import re
import math
import select
import socket
import json
import threading
import time
import traceback
import sys
import binascii
import hashlib
import hmac

# Change queue import for Python 2
try:
    import Queue as queue  # Python 2
except ImportError:
    import queue  # Python 3

# Constants for socket communication
DEFAULT_PORT = 9877
# Loopback unless the user opts in. This socket takes commands that import
# absolute paths, load browser items and drive the transport, so anything that
# can use the port controls the DAW.
#
# Running Live and the MCP server on different machines is the one reason to
# widen it. That takes a remote.json on this machine (see load_remote_config):
# a listen address, an allowlist of client IPs and a shared secret that every
# non-local connection must prove it holds. An environment variable alone no
# longer opens the port.
HOST = "127.0.0.1"
REMOTE_AUTH = "hmac-sha256"
# Short enough to read off one screen and type on another: a 4-digit PIN.
MIN_SECRET_LENGTH = 4
AUTH_TIMEOUT = 10.0          # seconds an unauthenticated remote peer may idle
AUTH_FAILURE_DELAY = 1.0     # seconds before a failed proof is answered

# A command that never completes must not grow the buffer without bound.
# Generous enough for a large add_notes_to_clip payload.
MAX_REQUEST_BYTES = 16 * 1024 * 1024

EXPECTED_COMMAND_ERRORS = (ValueError, IndexError)

# Bumped whenever the TCP command surface changes; the MCP server compares
# this to EXPECTED_REMOTE_SCRIPT_VERSION.
SCRIPT_VERSION = "1.19.0"
PROTOCOL_VERSION = 1

SCRIPT_CAPABILITIES = [
    "get_locators",
    "get_target_identity",
    "get_script_info",
    "get_session_info",
    "get_track_info",
    "create_midi_track",
    "create_audio_track",
    "set_track_name",
    "create_clip",
    "create_audio_clip",
    "add_notes_to_clip",
    "clear_notes_from_clip",
    "set_clip_name",
    "set_arrangement_clip_name",
    "set_tempo",
    "fire_clip",
    "stop_clip",
    "delete_clip",
    "start_playback",
    "stop_playback",
    "load_instrument_or_effect",
    "load_browser_item",
    "switch_to_arrangement_view",
    "set_current_song_time",
    "duplicate_session_clip_to_arrangement",
    "map_rack_magnitude",
    "inspect_rack",
    "create_locator",
    "get_browser_item",
    "get_browser_categories",
    "get_browser_items",
    "get_browser_tree",
    "get_browser_items_at_path",
    "get_arrangement_clips",
    "get_clip_notes",
    "get_device_parameters",
    "get_session_snapshot",
    "drain_passive_events",
    "set_device_parameter",
]

# Index-addressed writes that accept optional target_id (the track) and, where
# a clip already exists, clip_id. The value says where clip_index points.
WRITE_IDENTITY_COMMANDS = {
    "create_clip": None,
    "create_audio_clip": None,
    "load_browser_item": None,
    "load_instrument_or_effect": None,
    "add_notes_to_clip": "session",
    "clear_notes_from_clip": "session",
    "duplicate_session_clip_to_arrangement": "session",
    "set_arrangement_clip_name": "arrangement",
}

MONITORING_STATES = ("in", "auto", "off")
ROUTING_FIELDS = (("input_type", "input_routing_type"), ("input_channel", "input_routing_channel"),
                  ("output_type", "output_routing_type"), ("output_channel", "output_routing_channel"))

INTEGRATION_COMMANDS = {
    "get_transport": ("_cmd_get_transport", False),
    "set_song_settings": ("_cmd_set_song_settings", True),
    "set_arrangement_loop": ("_cmd_set_arrangement_loop", True),
    "select_track": ("_cmd_select_track", True),
    "jump_to_cue": ("_cmd_jump_to_cue", True),
    "stop_all_clips": ("_cmd_stop_all_clips", True),

    "get_tracks_overview": ("_cmd_get_tracks_overview", False),
    "check_arrangement_sync": ("_cmd_check_arrangement_sync", False),
    "search_browser": ("_cmd_search_browser", False),
    "get_notes": ("_cmd_get_notes", False),
    "modify_notes": ("_cmd_modify_notes", True),
    "get_device_chain": ("_cmd_get_device_chain", False),
    "set_device_parameter_value": ("_cmd_set_device_parameter_value", True),
    "get_rack": ("_cmd_get_rack", False),
    "set_rack_chain": ("_cmd_set_rack_chain", True),
    "get_simpler": ("_cmd_get_simpler", False),
    "edit_simpler": ("_cmd_edit_simpler", True),

    "get_structure": ("_cmd_get_structure", False),
    "edit_structure": ("_cmd_edit_structure", True),
    "get_track_routing": ("_cmd_get_track_routing", False),
    "set_track_routing": ("_cmd_set_track_routing", True),
    "get_mixer_state": ("_cmd_get_mixer_state", False),
    "set_track_mixer": ("_cmd_set_track_mixer", True),

    "fire_scene": ("_cmd_fire_scene", True),
    "undo": ("_cmd_undo", True),
    "redo": ("_cmd_redo", True),
    "delete_device": ("_cmd_delete_device", True),
    "move_device": ("_cmd_move_device", True),
    "set_track_color": ("_cmd_set_track_color", True),
    "capture_midi": ("_cmd_capture_midi", True),

    # Not mutating in itself: each item is checked against the policy, and the
    # batch opens an undo step only when one of its items writes.
    "batch": ("_cmd_batch", False),
    "get_changes": ("_cmd_get_changes", False),
    "watch_meters": ("_cmd_watch_meters", False),
    "edit_arrangement_clip": ("_cmd_edit_arrangement_clip", True),
    "reload_script": ("_cmd_reload_script", False),

    "edit_device": ("_cmd_edit_device", True),
    "edit_rack": ("_cmd_edit_rack", True),
    "rack_preset": ("_cmd_rack_preset", False),
    "device_preset": ("_cmd_device_preset", False),
    "get_device_properties": ("_cmd_get_device_properties", False),
    "set_device_property": ("_cmd_set_device_property", True),
    "get_device_routing": ("_cmd_get_device_routing", False),
    "set_device_routing": ("_cmd_set_device_routing", True),
    "get_clip_properties": ("_cmd_get_clip_properties", False),
    "set_clip_properties": ("_cmd_set_clip_properties", True),
    "find_plugins": ("_cmd_find_plugins", False),
    "write_automation": ("_cmd_write_automation", True),
    "get_automation": ("_cmd_get_automation", False),
    "record_arrangement": ("_cmd_record_arrangement", True),
}
ARRANGEMENT_CLIP_ACTIONS = ("create", "create_audio", "add_notes", "move", "trim", "split", "delete")
ARRANGEMENT_EPSILON = 1e-6
MIN_ARRANGEMENT_CLIP_LENGTH = 1.0 / 128
CHANGE_ECHO_WINDOW = 0.5
SNAPSHOT_SECTIONS = ("session", "tracks", "scenes", "return_tracks", "master_track", "cue_points")
BATCH_MAX_OPERATIONS = 32
BATCH_ITEMS_PER_TICK = 8
# undo/redo act on Live's history rather than on the batch; the two searches
# run in the background across many ticks.
BATCH_EXCLUDED = frozenset(("batch", "undo", "redo", "search_browser", "check_arrangement_sync", "reload_script"))
TRACK_TYPES = ("track", "return", "master")
DEVICE_SELECTOR_FIELDS = frozenset(("track_index", "track_type", "target_id", "expected_track_name",
                                    "device_path", "device_index", "device_id", "expected_class"))
CAPTURE_DESTINATIONS = {"auto": 0, "session": 1, "arrangement": 2}
EDIT_DEVICE_ACTIONS = ("insert", "duplicate", "rename")
CLIP_AUDIO_ONLY_FIELDS = ("warping", "warp_mode", "gain", "pitch_coarse", "pitch_fine")
CLIP_SESSION_ONLY_FIELDS = ("looping", "loop_start", "loop_end", "start_marker", "end_marker")
CLIP_PROPERTY_FIELDS = ("name", "color_index", "muted") + CLIP_SESSION_ONLY_FIELDS + CLIP_AUDIO_ONLY_FIELDS
CLIP_SELECTOR_FIELDS = frozenset(("track_index", "track_type", "target_id", "expected_track_name", "location",
                                  "clip_index", "clip_id"))
EDIT_RACK_ACTIONS = ("insert_chain", "add_macro", "remove_macro", "store_variation", "recall_variation",
                     "delete_variation", "set_chain_selector")
# What every device has; anything else that holds a plain value is a setting
# of that device class (Roar's routing mode, Hybrid Reverb's impulse response).
DEVICE_GENERIC_ATTRIBUTES = frozenset((
    "name", "class_name", "class_display_name", "parameters", "type", "view", "canonical_parent", "is_active",
    "can_have_chains", "can_have_drum_pads", "chains", "return_chains", "drum_pads", "visible_drum_pads",
    "has_drum_pads", "can_show_chains", "is_showing_chains", "latency_in_ms", "latency_in_samples",
    "can_compare_ab", "is_using_compare_preset_b"))
SCRIPT_CAPABILITIES += sorted(INTEGRATION_COMMANDS)

# Queue bounds limit the work accepted and executed during one Live callback.
MAX_PENDING_COMMANDS = 64
MAX_COMMANDS_PER_TICK = 8
COMMAND_TIMEOUT = 10.0
LONG_COMMAND_TIMEOUT = 60.0
_command_clock = getattr(time, "monotonic", time.time)


def command_timeout(command):
    kind = command.get("type") if isinstance(command, dict) else None
    return LONG_COMMAND_TIMEOUT if kind in ("create_audio_clip", "batch", "load_browser_item", "record_arrangement") else COMMAND_TIMEOUT


# Focused mutation primitives informed by PR #119; no generic setter command.
MAX_TARGET_IDENTITIES = 4096
MAX_MUTATION_FIELDS = 128


class CommandFailure(ValueError):
    def __init__(self, code, message, details=None):
        ValueError.__init__(self, message)
        self.code = code
        self.details = details or {}


def finite_number(value, label, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(label + " must be a number")
    try:
        result = float(value)
    except OverflowError:
        raise ValueError(label + " must be finite")
    if math.isnan(result) or math.isinf(result):
        raise ValueError(label + " must be finite")
    if minimum is not None and result < minimum or maximum is not None and result > maximum:
        raise ValueError(label + " is outside the supported range")
    return result


def strict_index(value, label, count=None):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(label + " must be a nonnegative integer")
    if count is not None and value >= count:
        raise IndexError(label + " out of range")
    return value


def same_live_object(left, right):
    if left is right:
        return True
    try:
        return bool(left == right)
    except Exception:
        return False


def values_equal(left, right):
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        a, b = finite_number(left, "readback"), finite_number(right, "expected")
        return abs(a - b) <= max(1e-6, 1e-5 * max(abs(a), abs(b)))
    return same_live_object(left, right)


# Live's meter value runs straight with level: 0 is -70 dBFS (or quieter),
# 1 is +6 dBFS. Measured on Live 12.4.1 with a 1 kHz tone at ten levels.
METER_FLOOR_DB = -70.0
METER_SPAN_DB = 76.0
METER_WATCH_ACTIONS = ("start", "read", "stop")
METER_WATCH_MAX_TRACKS = 256
AUTOMATION_CURVES = ("linear", "hold", "sqrt", "squared", "log")
AUTOMATION_MAX_POINTS = 512
AUTOMATION_MAX_EVENTS = 4096
AUTOMATION_STATES = ("none", "playing", "overridden")
AUTOMATION_FIELDS = frozenset((
    "track_index", "track_type", "target_id", "expected_track_name", "location", "clip_index", "clip_id",
    "mixer_parameter", "send_index", "device_path", "device_index", "device_id", "expected_class",
    "parameter_index", "parameter_id"))


def _curve_shape(curve, x):
    if curve == "sqrt":
        return math.sqrt(x)
    if curve == "squared":
        return x * x
    if curve == "log":
        return math.log10(1.0 + 9.0 * x)
    return x


def expand_automation_points(points, curve_points=16):
    """Turn checked (time, value, curve) points into the (time, value) events to write.

    Live draws a straight line between two events and ignores curve handles
    sent through its API (seen on 12.4.1), so a curved segment becomes
    curve_points straight pieces and a held one becomes a second event at the
    next point's time.
    """
    events = []
    for position, (time_, value, curve) in enumerate(points):
        events.append((time_, value))
        if position + 1 == len(points):
            break
        next_time, next_value = points[position + 1][:2]
        if next_time <= time_ or curve == "linear":
            continue
        if curve == "hold":
            events.append((next_time, value))
        elif value != next_value:
            for piece in range(1, curve_points):
                x = piece / float(curve_points)
                events.append((time_ + (next_time - time_) * x, value + (next_value - value) * _curve_shape(curve, x)))
    events = [event for position, event in enumerate(events) if position == 0 or event != events[position - 1]]
    if len(events) > AUTOMATION_MAX_EVENTS:
        raise ValueError("Too many automation events; use fewer points or fewer curve_points")
    for position in range(2, len(events)):
        if events[position][0] == events[position - 2][0]:
            raise ValueError("At most two points can share a time (the value before a jump and the value after it)")
    return events


def preflight_changes(changes):
    if not isinstance(changes, (list, tuple)) or len(changes) > MAX_MUTATION_FIELDS:
        raise ValueError("Mutation has too many fields")
    snapshots = []
    seen = set()
    for owner, attr, value in changes:
        key = (id(owner), attr)
        if key in seen:
            raise ValueError("Duplicate mutation field")
        seen.add(key)
        old = getattr(owner, attr)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            finite_number(value, attr)
        snapshots.append((owner, attr, old, value))
    return snapshots


def apply_changes(changes):
    """Synchronous verified setter for properties with immediate host readback."""
    snapshots = preflight_changes(changes)
    attempted = []
    try:
        for owner, attr, old, value in snapshots:
            attempted.append((owner, attr, old))
            setattr(owner, attr, value)
            if not values_equal(getattr(owner, attr), value):
                raise ValueError("Readback mismatch for " + attr)
    except Exception as error:
        failures = []
        for owner, attr, old in reversed(attempted):
            try:
                setattr(owner, attr, old)
                if not values_equal(getattr(owner, attr), old):
                    raise ValueError("restore readback mismatch")
            except Exception as restore_error:
                failures.append({"field": attr, "message": str(restore_error)})
        raise CommandFailure("mutation_failed", str(error), {
            "rollback_complete": not failures, "rollback_failures": failures,
            "attempted_fields": len(attempted)})
    return {"changed_fields": len(snapshots), "verified": True}


# Safety categories adapted from PR #155; strict validation and host enforcement.
SAFETY_CATEGORIES = ("delete", "playback", "mixer", "routing", "structure", "edit", "undo")
SAFETY_COMMANDS = {
    "delete": set(("delete_track", "delete_clip", "clear_notes_from_clip", "delete_device", "delete_scene", "remove_notes", "delete_arrangement_clip", "clear_drum_pad")),
    "playback": set(("start_playback", "stop_playback", "fire_clip", "stop_clip", "fire_scene", "stop_all_clips", "jump_to_cue")),
    "mixer": set(("set_track_mixer", "set_rack_chain")),
    "routing": set(("set_track_routing", "set_track_monitoring", "set_device_routing")),
    "structure": set(("create_midi_track", "create_audio_track", "create_clip", "create_audio_clip", "duplicate_track", "create_return_track", "create_scene", "device_preset", "duplicate_scene", "move_device", "load_browser_item", "load_instrument_or_effect", "map_rack_magnitude", "duplicate_session_clip_to_arrangement", "capture_midi", "insert_device", "insert_rack_chain", "copy_drum_pad", "rack_preset", "record_arrangement")),
    "undo": set(("undo", "redo")),
}


def validate_safety_config(raw):
    if not isinstance(raw, dict):
        raise ValueError("Safety configuration must be an object")
    allowed = set(("read_only", "allow", "saved_set_allow", "deny_commands", "allow_commands"))
    if set(raw) - allowed:
        raise ValueError("Unknown safety configuration fields")
    cfg = {"read_only": False, "allow": dict((c, c != "delete") for c in SAFETY_CATEGORIES),
           "saved_set_allow": {"delete": False}, "deny_commands": [], "allow_commands": []}
    if "read_only" in raw:
        if type(raw["read_only"]) is not bool:
            raise ValueError("read_only must be a JSON boolean")
        cfg["read_only"] = raw["read_only"]
    for key in ("allow", "saved_set_allow"):
        if key not in raw:
            continue
        value = raw[key]
        if not isinstance(value, dict) or set(value) - set(SAFETY_CATEGORIES):
            raise ValueError(key + " must be an object with known categories")
        if any(type(on) is not bool for on in value.values()):
            raise ValueError(key + " values must be JSON booleans")
        cfg[key].update(value)
    for key in ("deny_commands", "allow_commands"):
        if key in raw:
            value = raw[key]
            if not isinstance(value, list) or any(not isinstance(c, str) or c not in SCRIPT_CAPABILITIES for c in value):
                raise ValueError(key + " must be a list of known command names")
            cfg[key] = list(value)
    return cfg


def load_safety_config():
    explicit = os.environ.get("ABLETON_MCP_SAFETY_CONFIG")
    path = explicit or os.path.join(os.path.expanduser("~"), ".config", "ableton-mcp", "safety.json")
    if not explicit and not os.path.exists(path):
        return validate_safety_config({})
    with open(path, "r") as source:
        text = source.read(65537)
    if len(text) > 65536:
        raise ValueError("Safety configuration exceeds 64 KiB")
    return validate_safety_config(json.loads(text))


def _is_ipv4(value):
    if not isinstance(value, str):
        return False
    parts = value.split(".")
    return len(parts) == 4 and all(p.isdigit() and len(p) <= 3 and int(p) <= 255 for p in parts)


def is_loopback(address):
    return _is_ipv4(address) and address.startswith("127.")


def validate_remote_config(raw):
    """remote.json: every field is required, nothing else is accepted."""
    fields = ("listen", "allow_clients", "secret")
    if not isinstance(raw, dict) or set(raw) != set(fields):
        raise ValueError("Remote configuration must be an object with exactly: " + ", ".join(fields))
    if not _is_ipv4(raw["listen"]):
        raise ValueError("listen must be an IPv4 address such as 0.0.0.0")
    clients = raw["allow_clients"]
    if not isinstance(clients, list) or not clients or len(clients) > 64 or not all(_is_ipv4(c) for c in clients):
        raise ValueError("allow_clients must be a non-empty list of IPv4 addresses")
    secret = raw["secret"]
    if not isinstance(secret, str) or not MIN_SECRET_LENGTH <= len(secret) <= 1024:
        raise ValueError("secret must be a string of at least %d characters" % MIN_SECRET_LENGTH)
    return {"listen": raw["listen"], "allow_clients": list(clients), "secret": secret}


def load_remote_config():
    """None when remote mode is off (no file). Raises when the file is unusable."""
    explicit = os.environ.get("ABLETON_MCP_REMOTE_CONFIG")
    path = explicit or os.path.join(os.path.expanduser("~"), ".config", "ableton-mcp", "remote.json")
    if not explicit and not os.path.exists(path):
        return None
    with open(path, "r") as source:
        text = source.read(65537)
    if len(text) > 65536:
        raise ValueError("Remote configuration exceeds 64 KiB")
    return validate_remote_config(json.loads(text))


def bind_address():
    """(address to listen on, problem or None). Any doubt means loopback."""
    try:
        config = load_remote_config()
    except Exception as error:
        return HOST, "remote.json is unusable, so only this machine can connect: " + str(error)
    return (config["listen"] if config else HOST), None


def auth_mac(secret, role, nonce, client_nonce):
    message = "ableton-mcp|%s|%s|%s" % (role, nonce, client_nonce)
    return hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


class ConnectionGate(object):
    """Decides, per connection, what a peer may send.

    A local peer is trusted as before. Any other peer must be on the allowlist
    and then prove it holds the secret: it asks for a nonce (hello) and answers
    with an HMAC over that nonce and one of its own (authenticate). The secret
    never crosses the network, and a recorded exchange cannot be replayed.
    The commands that follow are neither encrypted nor signed.
    """
    def __init__(self, peer):
        self.peer = peer
        self.local = is_loopback(peer)
        self.admitted = self.authenticated = self.local
        self._secret = self._nonce = None
        if not self.local:
            try:
                config = load_remote_config()
            except Exception:
                config = None
            if config and peer in config["allow_clients"]:
                self.admitted = True
                self._secret = config["secret"]

    @staticmethod
    def _refuse(code, message):
        return {"status": "error", "message": message, "error": {"code": code, "details": {}}}, True

    def handle(self, command):
        """None: pass the command on. Otherwise (reply, close the connection)."""
        kind = command.get("type") if isinstance(command, dict) else None
        if self.authenticated:
            if kind == "hello":
                return {"status": "success", "result": {
                    "auth": "none" if self.local else REMOTE_AUTH, "authenticated": True}}, False
            return None
        if not self.admitted:
            return self._refuse("auth_required", "This client is not allowed to connect")
        if kind == "hello":
            self._nonce = binascii.hexlify(os.urandom(32)).decode("ascii")
            return {"status": "success", "result": {
                "auth": REMOTE_AUTH, "authenticated": False, "nonce": self._nonce}}, False
        if kind == "authenticate":
            params = command.get("params")
            nonce, self._nonce = self._nonce, None      # one attempt per nonce
            client_nonce = params.get("client_nonce") if isinstance(params, dict) else None
            proof = params.get("mac") if isinstance(params, dict) else None
            if (nonce is None or not isinstance(client_nonce, str) or not isinstance(proof, str)
                    or not re.match(r"^[0-9a-f]{32,128}$", client_nonce)
                    or not hmac.compare_digest(auth_mac(self._secret, "client", nonce, client_nonce).encode("ascii"),
                                               proof.encode("utf-8"))):
                return self._refuse("auth_failed", "Authentication failed")
            self.authenticated = True
            return {"status": "success", "result": {
                "authenticated": True, "mac": auth_mac(self._secret, "server", nonce, client_nonce)}}, False
        return self._refuse(
            "auth_required",
            "Authentication required: this Live accepts remote clients only with the shared secret "
            "(set it for this target in targets.json on the client machine)")


class _EnvelopeEventStandIn(object):
    """Used only where the Live module is absent (tests)."""
    def __init__(self, time_, value):
        self.time, self.value = time_, value


_WAIT_FOR_TICK = object()


# ── Rack preset files ─────────────────────────────────────────────────────────
# Live's scripting interface cannot map a macro to a parameter, but a rack
# preset file (.adg: gzipped XML, one element to a line) can carry the mapping.
# In Live's own racks a mapped parameter has a KeyMidi entry with channel 16
# and the macro's number, and its MidiControllerRange is the mapped range
# (seen in Live 12.4.1). The file is edited line by line, so that everything
# not touched stays exactly as Live wrote it.

RACK_PRESET_MACROS = 16
RACK_PRESET_MAX_BYTES = 64 * 1024 * 1024
_PRESET_LINE = re.compile(r'^(\s*)<(/?)([\w.]+)((?:\s+[\w.:]+="[^"]*")*)\s*(/?)>\s*$')
_PRESET_ATTRIBUTE = re.compile(r'([\w.:]+)="([^"]*)"')
_XML_ESCAPES = (("&", "&amp;"), ("<", "&lt;"), (">", "&gt;"), ('"', "&quot;"))


def _xml_text(value):
    for plain, escaped in _XML_ESCAPES:
        value = value.replace(plain, escaped)
    return value


def _xml_plain(value):
    for plain, escaped in reversed(_XML_ESCAPES):
        value = value.replace(escaped, plain)
    return value


class _PresetNode(object):
    def __init__(self, tag, attributes, start, parent):
        self.tag, self.attributes, self.start, self.end, self.parent, self.children = tag, attributes, start, start, parent, []

    def child(self, tag):
        for node in self.children:
            if node.tag == tag:
                return node
        return None

    def value(self, tag, default=None):
        node = self.child(tag)
        return default if node is None else _xml_plain(node.attributes.get("Value", default if default is not None else ""))


def _preset_tree(lines):
    """The elements of a preset as a tree that remembers each one's lines.
    Lines that are not an element on their own (a plugin's stored state) are skipped."""
    root = _PresetNode("", {}, -1, None)
    current = root
    for number, line in enumerate(lines):
        match = _PRESET_LINE.match(line)
        if not match:
            continue
        closing, tag, attributes, empty = match.group(2), match.group(3), match.group(4), match.group(5)
        if closing:
            if current.tag != tag:
                raise ValueError("This file is not laid out as Live writes presets (line %d)" % (number + 1))
            current.end = number
            current = current.parent
            continue
        node = _PresetNode(tag, dict(_PRESET_ATTRIBUTE.findall(attributes)), number, current)
        current.children.append(node)
        if not empty:
            current = node
    if current is not root:
        raise ValueError("This file is not laid out as Live writes presets (an element is left open)")
    return root


def _preset_number(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


class _PresetRack(object):
    """One rack in a preset file: where its macros are and which devices it holds."""
    def __init__(self, node, path):
        device = node.child("Device")
        shell = device.children[0] if device is not None and device.children else None
        if shell is None or not shell.tag.endswith("GroupDevice"):
            raise ValueError("This file is not a rack preset")
        self.node, self.shell, self.path = node, shell, list(path)
        self.kind = shell.tag[:-len("GroupDevice")]
        self.chains, self.devices, self.racks = [], [], [self]
        if not path:
            self.devices.append({"path": [], "node": shell, "rack": self, "owner": self})      # its own selector and switch
        for chain_index, branch in enumerate((node.child("BranchPresets") or _PresetNode("", {}, 0, None)).children):
            zone = branch.child("BranchSelectorRange")
            self.chains.append({"index": chain_index, "name": _xml_plain(branch.value("Name", "")),
                                "zone": None if zone is None else [int(_preset_number(zone.value("Min")) or 0),
                                                                   int(_preset_number(zone.value("Max")) or 0)]})
            for device_index, preset in enumerate((branch.child("DevicePresets") or _PresetNode("", {}, 0, None)).children):
                place = self.path + [chain_index, device_index]
                if preset.tag == "GroupDevicePreset":
                    inner = _PresetRack(preset, place)
                    self.devices.append({"path": place, "node": inner.shell, "rack": inner, "owner": self})
                    for entry in inner.devices:
                        self.devices.append(entry)
                    self.racks += inner.racks
                else:
                    holder = preset.child("Device")
                    if holder is not None and holder.children:
                        self.devices.append({"path": place, "node": holder.children[0], "rack": None, "owner": self})
                    elif preset.child("PowerMacroControlIndex") is not None:
                        # A third-party plugin: stored whole, with its Configured parameters in a list of their own.
                        self.devices.append({"path": place, "node": preset, "rack": None, "owner": self})
            mixer = (branch.child("MixerPreset") or _PresetNode("", {}, 0, None)).children
            holder = mixer[0].child("Device") if mixer else None
            if holder is not None and holder.children:
                self.devices.append({"path": self.path + [chain_index, "mixer"], "node": holder.children[0], "rack": None, "owner": self})


def _preset_parameters(device):
    """(name, node) for each parameter of a device: an element holding a Manual
    value. A plugin's are named by the plugin; others by their place in the device."""
    found = []
    if device.child("PowerMacroControlIndex") is not None:
        # A plugin's entries carry no names, only the plugin's own number for each.
        for entry in (device.child("ParameterSettings") or _PresetNode("", {}, 0, None)).children:
            found.append(("id:" + entry.value("ParameterId", ""), entry))
        found.append(("On", device))
        return found
    def walk(node, trail):
        for child in node.children:
            if child.tag.startswith("MacroControls."):
                continue
            if child.child("Manual") is not None and child.child("LomId") is not None:
                found.append(("/".join(trail + [child.tag]), child))
            else:
                walk(child, trail + [child.tag])
    walk(device, [])
    return found


def _preset_mapping(parameter):
    """The macro a parameter is mapped to, or None."""
    if parameter.tag == "PluginParameterSettings" or parameter.child("PowerMacroControlIndex") is not None:
        number = _preset_number(parameter.value("MacroControlIndex" if parameter.tag == "PluginParameterSettings" else "PowerMacroControlIndex"))
        return None if number is None or number < 0 else int(number)
    key = parameter.child("KeyMidi")
    if key is None or key.value("Channel") != "16" or key.value("IsNote") == "true":
        return None
    number = _preset_number(key.value("NoteOrController"))
    return None if number is None else int(number)


def _preset_range(parameter):
    """The element holding a parameter's Min and Max, or None for a switch or an unmapped plugin parameter."""
    if parameter.child("PowerMacroControlIndex") is not None:
        return None
    span = parameter.child("MidiControllerRange")
    if span is not None and parameter.tag == "PluginParameterSettings":
        span = span.child("MidiControllerRange")
    return span


def _preset_parameter_record(name, node):
    if node.tag == "PluginParameterSettings":
        item = {"name": name, "plugin_parameter_id": int(_preset_number(node.value("ParameterId")) or 0),
                "live_parameter_index": int(_preset_number(node.value("Index")) or 0)}
    elif node.child("PowerMacroControlIndex") is not None:
        item = {"name": name, "value": node.value("IsOn", "")}
    else:
        item = {"name": name, "value": node.value("Manual", "")}
    span = _preset_range(node)
    if span is not None:
        item["min"], item["max"] = _preset_number(span.value("Min")), _preset_number(span.value("Max"))
    item["macro"] = _preset_mapping(node)
    return item


def _preset_device_name(node):
    return node.value("UserName", "") or node.value("Name", "")


# ── A rack preset's stamp ─────────────────────────────────────────────────────
# A line of text the writer leaves in the rack's own info text (its Annotation), to say what the preset was built
# from. Live shows it as the device's info text and otherwise ignores it.

_RACK_ANNOTATION = re.compile(r'(<Annotation Value=")([^"]*)(" />)')
_RACK_STAMP = re.compile(r"^[A-Za-z0-9 ._:-]{1,120}$")


def rack_preset_stamp(text):
    found = _RACK_ANNOTATION.search(text)
    return _xml_value(found.group(2)) if found else ""


def stamp_rack_preset(text, stamp):
    """The preset with `stamp` as the info text of its outermost rack."""
    if not isinstance(stamp, str) or not _RACK_STAMP.match(stamp):
        raise ValueError("stamp must be 1 to 120 letters, digits, spaces or . _ : -")
    if _RACK_ANNOTATION.search(text):
        return _RACK_ANNOTATION.sub(lambda found: found.group(1) + stamp + found.group(3), text, count=1)
    name = re.search(r'([ \t]*)<UserName Value="[^"]*" />(\r?\n)', text)
    if not name:
        raise ValueError("That preset has no place for a stamp")
    return text[:name.end()] + name.group(1) + '<Annotation Value="%s" />' % stamp + name.group(2) + text[name.end():]


# ── Live's LFO inside a rack preset ───────────────────────────────────────────
# As Live 12.4.1 saves it: the parameter the LFO moves carries a number (its LomId, 0 on every other parameter)
# and the LFO's references name that number. Which reference is filled says whether the LFO takes the
# parameter over (Remote) or adds to it (Mod); the range is kept in two pairs of stored parameters.

_LFO_TARGET_REFS = ("obj-7.1::obj-16::obj-5", "obj-7.1::obj-16::obj-130")
_LFO_MODE_REFS = {"modulate": "obj-7.1::obj-10", "remote": "obj-7.1::obj-5"}
_LFO_RANGE = {"min": ("TargetMin[11]", "TargetMin[7]"), "max": ("TargetMax[11]", "TargetMax[7]")}
_LFO_MODE = "mode[11]"
_VALUE = re.compile(r'Value="([^"]*)"')


def _preset_descendants(node, tag):
    for child in node.children:
        if child.tag == tag:
            yield child
        for found in _preset_descendants(child, tag):
            yield found


class _PresetLfo(object):
    """The lines of one LFO device that say what it moves."""

    def __init__(self, lines, entry):
        self.lines, self.path, node = lines, list(entry["path"]), entry["node"]
        slot = node.child("PatchSlot")
        files = [found.attributes.get("Value", "") for found in _preset_descendants(slot, "RelativePath")] if slot is not None else []
        self.is_lfo = node.tag.startswith("MxDevice") and any(name.endswith("/LFO.amxd") for name in files)
        self.refs, self.stored = {}, {}
        if not self.is_lfo:
            return
        for ref in _preset_descendants(node, "MxDIdRef"):
            if ref.child("LomId") is not None:
                self.refs[ref.value("Name", "")] = ref.child("LomId").start
        holder = node.child("ParameterList")
        for child in (_preset_descendants(holder, "Remoteable") if holder is not None else []):
            self.stored[child.parent.value("Name", "")] = child.start
        wanted = list(_LFO_TARGET_REFS) + list(_LFO_MODE_REFS.values())
        needed = [_LFO_MODE] + [name for names in _LFO_RANGE.values() for name in names]
        if any(name not in self.refs for name in wanted) or any(name not in self.stored for name in needed):
            raise ValueError("The LFO at %r is not saved as this Live's LFO is: save the rack once with the LFO mapped to "
                             "any parameter inside the rack, then use that file as the source" % (self.path,))

    def get(self, line):
        return _VALUE.search(self.lines[line]).group(1)

    def put(self, line, value):
        self.lines[line] = _VALUE.sub('Value="%s"' % value, self.lines[line], count=1)

    def number(self):
        return int(_preset_number(self.get(self.refs[_LFO_TARGET_REFS[0]])) or 0)

    def mode(self):
        return "remote" if int(_preset_number(self.get(self.stored[_LFO_MODE])) or 0) == 0 else "modulate"


def _preset_lfos(text):
    lines = text.split("\n")
    top = _preset_tree(lines).child("Ableton")
    holder = top.child("GroupDevicePreset") if top is not None else None
    if holder is None:
        raise ValueError("This file is not a rack preset")
    rack = _PresetRack(holder, [])
    return lines, rack, [_PresetLfo(lines, entry) for entry in rack.devices]


def describe_rack_modulators(text):
    """What each of Live's LFOs in a rack preset moves: [{path, device, mode, min, max, target: {path, parameter} or None}]."""
    lines, rack, held = _preset_lfos(text)
    found = []
    for lfo in held:
        if not lfo.is_lfo:
            continue
        number, target = lfo.number(), None
        for entry in rack.devices if number else []:
            for label, node in _preset_parameters(entry["node"]):
                mark = node.child("LomId")
                if mark is not None and _preset_number(lfo.get(mark.start)) == number:
                    target = {"path": list(entry["path"]), "parameter": label}
        found.append({"path": lfo.path, "device": "LFO", "mode": lfo.mode(), "target": target,
                      "min": float(lfo.get(lfo.stored[_LFO_RANGE["min"][0]])), "max": float(lfo.get(lfo.stored[_LFO_RANGE["max"][0]]))})
    return found


def modulate_rack_preset(text, modulators):
    """The preset with each given LFO pointed at a parameter of the same preset. A modulator is {path: the LFO's
    place, target: {path, parameter}, mode?: "modulate" or "remote", min?, max?: 0 to 100 percent of the
    parameter's range}; what is left out stays as the file has it."""
    if not isinstance(modulators, list) or not modulators or len(modulators) > 32:
        raise ValueError("modulators must be a list of 1 to 32 modulators")
    lines, rack, held = _preset_lfos(text)
    by_path = dict((tuple(lfo.path), lfo) for lfo in held)
    entries = dict((tuple(entry["path"]), entry) for entry in rack.devices)
    references = set(line for lfo in held for line in lfo.refs.values())
    marks = [n for n, line in enumerate(lines) if line.strip().startswith("<LomId ") and n not in references]
    taken, done = set(), set()
    for item in modulators:
        if not isinstance(item, dict) or set(item) - {"path", "target", "mode", "min", "max"}:
            raise ValueError("Unknown modulator field; a modulator is {path, target, mode, min, max}")
        lfo = by_path.get(tuple(item["path"]) if isinstance(item.get("path"), list) else None)
        if lfo is None:
            raise ValueError("There is no device at %r in this preset" % (item.get("path"),))
        if not lfo.is_lfo:
            raise ValueError("The device at %r is not Live's LFO" % (lfo.path,))
        if tuple(lfo.path) in done:
            raise ValueError("The LFO at %r is given twice; it moves one parameter here" % (lfo.path,))
        done.add(tuple(lfo.path))
        target = item.get("target")
        if not isinstance(target, dict) or set(target) != {"path", "parameter"} or not isinstance(target["path"], list):
            raise ValueError("A modulator's target is {path, parameter}")
        entry = entries.get(tuple(target["path"]))
        if entry is None:
            raise ValueError("There is no device at %r in this preset" % (target["path"],))
        if entry["path"] == lfo.path:
            raise ValueError("The LFO at %r cannot be pointed at itself here" % (lfo.path,))
        parameters = _preset_parameters(entry["node"])
        nodes = [node for label, node in parameters if label == target["parameter"]]
        if len(nodes) != 1 or nodes[0].child("LomId") is None:
            raise ValueError("The device at %r has no parameter %r an LFO can move; it has: %s" % (
                entry["path"], target["parameter"], ", ".join(label for label, node in parameters if node.child("LomId") is not None)))
        mark = nodes[0].child("LomId").start
        if mark in taken:
            raise ValueError("Parameter %r of the device at %r is given to an LFO twice" % (target["parameter"], entry["path"]))
        mode = item.get("mode", lfo.mode())
        if mode not in _LFO_MODE_REFS:
            raise ValueError("mode must be modulate or remote")
        if ("min" in item) != ("max" in item):
            raise ValueError("Give both min and max, or neither")
        if "min" in item:
            for key in ("min", "max"):
                value = item[key]
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 100:
                    raise ValueError("%s must be a number from 0 to 100 (percent of the parameter's range)" % key)
            if not item["min"] < item["max"]:
                raise ValueError("min must be below max")
        number = lfo.number()
        if number:
            for line in marks:                      # what it moved before gives the number up
                if int(_preset_number(lfo.get(line)) or 0) == number and line not in taken:
                    lfo.put(line, 0)
        else:
            number = max([10] + [int(_preset_number(lfo.get(line)) or 0) + 1 for line in marks + sorted(references)])
        held_by = int(_preset_number(lfo.get(mark)) or 0)
        if held_by and held_by != number:
            raise ValueError("Parameter %r of the device at %r is already moved by another device in this preset"
                             % (target["parameter"], entry["path"]))
        lfo.put(mark, number)
        taken.add(mark)
        for name in _LFO_TARGET_REFS:
            lfo.put(lfo.refs[name], number)
        for key, name in _LFO_MODE_REFS.items():
            lfo.put(lfo.refs[name], number if key == mode else 0)
        lfo.put(lfo.stored[_LFO_MODE], 0 if mode == "remote" else 1)
        for key in ("min", "max") if "min" in item else ():
            for name in _LFO_RANGE[key]:
                lfo.put(lfo.stored[name], "%g" % item[key])
    return "\n".join(lines)


# ── Files in a Max for Live device's preset ─────────────────────────────────

DEVICE_PRESET_KINDS = {"MxDeviceAudioEffect": "audio_effect", "MxDeviceInstrument": "instrument", "MxDeviceMidiEffect": "midi_effect"}
DEVICE_FILE_TYPES = (".wav", ".aif", ".aiff", ".flac")
_FILE_DROP = re.compile(r'([ \t]*)<MxD(Full|Empty)FileDrop Id="(\d+)">(\r?\n)\s*<Name Value="([^"]*)" />.*?</MxD\2FileDrop>', re.S)


def file_reference_crc(data):
    """Live's OriginalCrc of a file: CRC-16, polynomial 0x8005, from zero, unreflected, over its first 16 KiB.
    (Found by matching two presets Live 12.4.1 saved.)"""
    crc = 0
    for byte in bytearray(data[:16384]):
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x8005) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def _xml_text(value):
    return value.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")


def _xml_value(value):
    return value.replace("&quot;", '"').replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def describe_device_preset(text):
    """What a Max for Live device's preset is and which file each of its slots holds."""
    root = re.search(r"<Ableton[^>]*>\s*<(\w+)>", text)
    if not root or root.group(1) not in DEVICE_PRESET_KINDS:
        raise ValueError("That preset is not a Max for Live device's (%s)" % (root.group(1) if root else "no device in it"))
    device = re.search(r'<RelativePath Value="[^"]*?([^"/]+)\.amxd" />', text)
    files = []
    for drop in _FILE_DROP.finditer(text):
        name = _xml_value(drop.group(5))
        if name.startswith("Persistence"):               # the device's own bookkeeping, not a place for a file
            continue
        held = re.search(r'<RelativePath Value="([^"]*)" />', drop.group(0)) if drop.group(2) == "Full" else None
        files.append({"slot": name, "file": _xml_value(held.group(1)) if held else None})
    return {"kind": DEVICE_PRESET_KINDS[root.group(1)], "device": _xml_value(device.group(1)) if device else None, "files": files}


def set_preset_files(text, files):
    """The preset with these slots holding these files: {slot: {relative, path, size, crc}}, written as Live writes
    a file of the User Library. Returns (text, description). Everything else is kept as it is."""
    described = describe_device_preset(text)
    slots = [entry["slot"] for entry in described["files"]]
    for slot in files:
        if slot not in slots:
            raise ValueError("The preset has no slot named '%s'; it has: %s" % (slot, ", ".join(slots) or "none"))
    def filled(drop):
        name = _xml_value(drop.group(5))
        if name not in files:
            return drop.group(0)
        pad, end, new = drop.group(1), drop.group(4), files[name]
        inner = [("", '<MxDFullFileDrop Id="%s">' % drop.group(3)), ("\t", '<Name Value="%s" />' % drop.group(5)),
                 ("\t", "<FileRef>"), ("\t\t", "<FileRef>"),
                 ("\t\t\t", '<RelativePathType Value="6" />'), ("\t\t\t", '<RelativePath Value="%s" />' % _xml_text(new["relative"])),
                 ("\t\t\t", '<Path Value="%s" />' % _xml_text(new["path"])), ("\t\t\t", '<Type Value="1" />'),
                 ("\t\t\t", '<LivePackName Value="" />'), ("\t\t\t", '<LivePackId Value="" />'),
                 ("\t\t\t", '<OriginalFileSize Value="%d" />' % new["size"]), ("\t\t\t", '<OriginalCrc Value="%d" />' % new["crc"]),
                 ("\t\t\t", '<SourceHint Value="" />'), ("\t\t", "</FileRef>"), ("\t\t", '<LastModDate Value="0" />'),
                 ("\t\t", "<SourceContext />"), ("\t\t", '<SampleUsageHint Value="0" />'), ("\t", "</FileRef>"),
                 ("", "</MxDFullFileDrop>")]
        return end.join(pad + more + line for more, line in inner)
    changed = _FILE_DROP.sub(filled, text)
    return changed, describe_device_preset(changed)


def describe_rack_preset(text):
    """What a rack preset file holds: chains, devices and their parameters as
    the file has them, and what each macro moves."""
    lines = text.split("\n")
    root = _preset_tree(lines)
    top = root.child("Ableton")
    holder = top.child("GroupDevicePreset") if top is not None else None
    if holder is None:
        raise ValueError("This file is not a rack preset")
    rack = _PresetRack(holder, [])
    def macros_of(one):
        macros = [{"index": index, "name": one.shell.value("MacroDisplayNames.%d" % index, "Macro %d" % (index + 1)), "targets": []}
                  for index in range(RACK_PRESET_MACROS)]
        for entry in rack.devices:
            if entry["owner"] is not one:
                continue
            for name, node in _preset_parameters(entry["node"]):
                macro = _preset_mapping(node)
                if macro is not None and 0 <= macro < RACK_PRESET_MACROS:
                    target = {"path": entry["path"], "parameter": name}
                    span = _preset_range(node)
                    if span is not None:
                        target["min"], target["max"] = _preset_number(span.value("Min")), _preset_number(span.value("Max"))
                    macros[macro]["targets"].append(target)
        return macros
    devices = []
    for entry in rack.devices:
        record = {"path": entry["path"], "class": entry["node"].tag, "name": _preset_device_name(entry["node"]), "parameters": []}
        for name, node in _preset_parameters(entry["node"]):
            record["parameters"].append(_preset_parameter_record(name, node))
        if entry["rack"] is not None and entry["path"]:
            record["macros"] = macros_of(entry["rack"])
            record["visible_macros"] = int(_preset_number(entry["rack"].shell.value("NumVisibleMacroControls", "8")) or 8)
        devices.append(record)
    return {"kind": rack.kind, "name": rack.shell.value("UserName", ""), "live_version": top.attributes.get("Creator", ""),
            "chains": rack.chains, "devices": devices, "macros": macros_of(rack), "variations": _preset_variations(rack),
            "visible_macros": int(_preset_number(rack.shell.value("NumVisibleMacroControls", "8")) or 8)}


def arrange_rack_preset(text, chains, pieces=None):
    """The preset with its chains replaced by the given list. Each is {chain:
    index of the chain to take, preset?: key in pieces of another rack preset to
    take it from, name?, zone?: n or [low, high] on the chain selector, empty?:
    true drops its devices}. A chain may be taken more than once."""
    if not isinstance(chains, list) or not chains:
        raise ValueError("chains must list at least one chain")
    pieces = pieces or {}
    def opened(document):
        doc_lines = document.split("\n")
        top = _preset_tree(doc_lines).child("Ableton")
        holder = top.child("GroupDevicePreset") if top is not None else None
        if holder is None:
            raise ValueError("This file is not a rack preset")
        rack = _PresetRack(holder, [])
        return doc_lines, holder.child("BranchPresets"), rack.kind
    lines, own, kind = opened(text)
    if own is None:
        raise ValueError("This preset has no place for chains")
    tabs = lambda line: len(line) - len(line.lstrip("\t"))
    end = "\r" if lines[own.start].endswith("\r") else ""
    depth = tabs(lines[own.start]) + 1
    sources, out = {None: (lines, own, kind)}, []
    for place, chain in enumerate(chains):
        if not isinstance(chain, dict) or set(chain) - {"chain", "preset", "name", "zone", "empty"}:
            raise ValueError("A chain is {chain, preset, name, zone, empty}")
        key = chain.get("preset")
        if key is not None and key not in sources:
            if key not in pieces:
                raise ValueError("There is no preset %r to take a chain from" % (key,))
            sources[key] = opened(pieces[key])
        source, holder, source_kind = sources[key]
        if source_kind != kind:
            raise ValueError("A chain of an %s rack cannot go into an %s rack" % (source_kind, kind))
        index, found = chain.get("chain"), (holder.children if holder is not None else [])
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(found):
            raise ValueError("chain must be 0 to %d for that preset" % (len(found) - 1))
        branch = found[index]
        block, edits = source[branch.start:branch.end + 1], []
        pad = lambda node: source[node.start][:tabs(source[node.start])]
        block[0] = re.sub(r'Id="\d+"', 'Id="%d"' % place, block[0], count=1)
        if "name" in chain:
            name, node = chain["name"], branch.child("Name")
            if not isinstance(name, str) or not name.strip() or len(name) > 64 or node is None:
                raise ValueError("A chain's name must be 1 to 64 characters")
            edits.append((node.start, node.end, [pad(node) + '<Name Value="%s" />' % _xml_text(name) + end]))
        if "zone" in chain:
            zone = chain["zone"]
            zone = [zone, zone] if not isinstance(zone, list) else zone
            if (len(zone) != 2 or any(isinstance(n, bool) or not isinstance(n, int) or not 0 <= n <= 127 for n in zone) or zone[0] > zone[1]):
                raise ValueError("A chain's zone is a selector value 0 to 127, or [low, high]")
            span = branch.child("BranchSelectorRange")
            if span is None or any(span.child(tag) is None for tag in ("Min", "Max", "CrossfadeMin", "CrossfadeMax")):
                raise ValueError("That chain has no selector zone to set")
            for tag, value in (("Min", zone[0]), ("Max", zone[1]), ("CrossfadeMin", zone[0]), ("CrossfadeMax", zone[1])):
                node = span.child(tag)
                edits.append((node.start, node.end, [pad(node) + '<%s Value="%d" />' % (tag, value) + end]))
        if "empty" in chain:
            if not isinstance(chain["empty"], bool):
                raise ValueError("empty must be true or false")
            node = branch.child("DevicePresets")
            if chain["empty"] and node is not None:
                edits.append((node.start, node.end, [pad(node) + "<DevicePresets />" + end]))
        for first, last, new in sorted(edits, key=lambda item: -item[0]):
            block[first - branch.start:last - branch.start + 1] = new
        shift = depth - tabs(block[0])
        if shift:
            block = [("\t" * shift + line) if shift > 0 else line[min(-shift, tabs(line)):] for line in block]
        out += block
    pad = lines[own.start][:tabs(lines[own.start])]
    lines[own.start:own.end + 1] = [pad + "<BranchPresets>" + end] + out + [pad + "</BranchPresets>" + end]
    return "\n".join(lines)


def _preset_variations(rack):
    """The rack's own macro variations: each a name and the macro values (0 to 127) it holds."""
    holder = rack.shell.child("MacroVariations")
    snapshots = holder.child("MacroSnapshots") if holder is not None else None
    found = []
    for snapshot in (snapshots.children if snapshots is not None else []):
        values = [{"macro": index, "value": _preset_number(snapshot.value("MacroValues.%d" % index))}
                  for index in range(RACK_PRESET_MACROS) if snapshot.value("MacroHasValue.%d" % index) == "true"]
        found.append({"name": _xml_plain(snapshot.value("SnapshotName", "")), "values": values})
    return found


# ── a plugin's own state inside a rack preset ────────────────────────────────
# Live keeps a third-party plugin's state in the preset as hex, 80 characters
# a line. Vital's state is its preset, JSON, inside the wrapper JUCE puts
# round a VST3 state: "VstW", a header, then a VST2-style bank chunk ("CcnK",
# its size, "FBCh", the plugin's four-letter code "Vita", 128 spare bytes, the
# size of what follows), the JSON, and a closing block that is kept as it is.
# Seen in files saved by Live 12.4.1 with Vital 1.5.5.

_VITAL_SINE = {"name": "Sin", "num_points": 3, "points": [0.0, 1.0, 0.5, 0.0, 1.0, 1.0], "powers": [0.0, 0.0, 0.0], "smooth": True}
_VITAL_TRIANGLE = {"name": "Triangle", "num_points": 3, "points": [0.0, 1.0, 0.5, 0.0, 1.0, 1.0], "powers": [0.0, 0.0, 0.0], "smooth": False}


def _plain_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and not math.isnan(value) and not math.isinf(value)


def vital_state_parts(state):
    """(bytes before the JSON's size, the preset, bytes after the JSON) of Vital's state, or ValueError."""
    import struct
    wrong = ValueError("This plugin's stored state is not laid out as Vital's is; nothing was written")
    if state[:4] != b"VstW":
        raise ValueError("That plugin is not Vital; only Vital's own state can be written")
    if len(state) < 180:
        raise wrong
    start = 8 + struct.unpack(">I", state[4:8])[0]
    if state[start:start + 4] != b"CcnK" or state[start + 8:start + 12] != b"FBCh":
        raise wrong
    if state[start + 16:start + 20] != b"Vita":
        raise ValueError("That plugin is not Vital; only Vital's own state can be written")
    size_at = start + 156
    chunk = state[size_at + 4:]
    if struct.unpack(">I", state[start + 4:start + 8])[0] != len(state) - start - 8 or struct.unpack(">I", state[size_at:size_at + 4])[0] != len(chunk):
        raise wrong
    end = chunk.find(b"\x00")
    if end < 0:
        raise wrong
    try:
        preset = json.loads(chunk[:end].decode("utf-8"))
    except ValueError:
        raise wrong
    if not isinstance(preset, dict) or not isinstance(preset.get("settings"), dict):
        raise wrong
    return state[:size_at], preset, chunk[end:]


def vital_state_built(head, preset, tail):
    import struct
    start = 8 + struct.unpack(">I", head[4:8])[0]
    chunk = json.dumps(preset, separators=(",", ":")).encode("utf-8") + tail
    body = head[start + 8:] + struct.pack(">I", len(chunk)) + chunk
    return head[:start + 4] + struct.pack(">I", len(body)) + body


def apply_vital_changes(preset, changes):
    """Changes as MCP_Server.vital_patch.compile_patch makes them, put onto a
    Vital preset. Everything is checked before anything is changed. Returns
    (number of settings changed, modulation slots used)."""
    if not isinstance(changes, dict) or set(changes) - {"settings", "modulations", "lfo_shapes", "wavetables"}:
        raise ValueError("Unknown field in a Vital patch; it holds settings, modulations and lfo_shapes")
    if changes.get("wavetables"):
        raise ValueError("A wavetable cannot be written into a rack from here; choose it in the rack you save as the source")
    settings = preset["settings"]
    wanted = dict(changes.get("settings") or {})
    shapes = dict(changes.get("lfo_shapes") or {})
    said = changes.get("modulations") or []
    if not wanted and not shapes and not said:
        raise ValueError("The Vital patch changes nothing")
    for key, value in wanted.items():
        if not _plain_number(value):
            raise ValueError("Vital setting %s must be a number" % key)
        if not _plain_number(settings.get(key)):
            raise ValueError("%s is not a number setting of the Vital in this rack" % key)
    table, used = settings.get("modulations"), []
    if said:
        if not isinstance(said, list) or not isinstance(table, list):
            raise ValueError("modulations must be a list, and the Vital in this rack must have a modulation table")
        table = [dict(row) if isinstance(row, dict) else {"source": "", "destination": ""} for row in table]
        for entry in said:
            if not isinstance(entry, dict) or set(entry) - {"source", "destination", "amount", "bipolar"}:
                raise ValueError("A modulation is {source, destination, amount} and optionally bipolar")
            source, destination, amount = entry.get("source"), entry.get("destination"), entry.get("amount")
            if not isinstance(source, str) or not source or not isinstance(destination, str) or not _plain_number(settings.get(destination)):
                raise ValueError("%r is not a setting of the Vital in this rack that can be modulated" % (destination,))
            if not _plain_number(amount) or not -1.0 <= amount <= 1.0 or not isinstance(entry.get("bipolar", False), bool):
                raise ValueError("A modulation's amount must be a number from -1 to 1, and bipolar true or false")
            slot = next((i for i, row in enumerate(table) if row.get("source") == source and row.get("destination") == destination), None)
            if slot is None:
                slot = next((i for i, row in enumerate(table) if not row.get("source") and not row.get("destination")), None)
                if slot is None:
                    raise ValueError("The Vital in this rack has no free modulation slot left")
                table[slot] = {"source": source, "destination": destination}
                wanted["modulation_%d_bipolar" % (slot + 1)] = 0.0
                wanted["modulation_%d_bypass" % (slot + 1)] = 0.0
            wanted["modulation_%d_amount" % (slot + 1)] = float(amount)
            if "bipolar" in entry:
                wanted["modulation_%d_bipolar" % (slot + 1)] = 1.0 if entry["bipolar"] else 0.0
            used.append({"slot": slot + 1, "source": source, "destination": destination})
    for number, shape in shapes.items():
        if shape not in ("sine", "triangle") or not str(number).isdigit() or not isinstance(settings.get("lfos"), list) \
                or not 1 <= int(number) <= len(settings["lfos"]):
            raise ValueError("lfo_shapes names an LFO of the Vital in this rack and 'sine' or 'triangle'")
    changed = len([key for key, value in wanted.items() if settings.get(key) != float(value)])
    for key, value in wanted.items():
        settings[key] = float(value)
    if used:
        settings["modulations"] = table
    for number, shape in shapes.items():
        settings["lfos"][int(number) - 1] = dict(_VITAL_SINE if shape == "sine" else _VITAL_TRIANGLE)
    return changed, used


def patch_rack_plugins(text, plugins):
    """The preset with a plugin's own state rewritten. plugins is a list of
    {"device": path as describe_rack_preset gives it, "vital": changes}.
    Returns (the new text, what was done to each)."""
    import binascii
    if not isinstance(plugins, list):
        raise ValueError("plugins must be a list")
    if not plugins:
        raise ValueError("Give at least one plugin to write")
    lines = text.split("\n")
    top = _preset_tree(lines).child("Ableton")
    holder = top.child("GroupDevicePreset") if top is not None else None
    if holder is None:
        raise ValueError("This file is not a rack preset")
    by_path = dict((tuple(entry["path"]), entry) for entry in _PresetRack(holder, []).devices)
    edits, report, seen = [], [], set()
    for item in plugins:
        if not isinstance(item, dict) or set(item) - {"device", "vital"}:
            raise ValueError("Unknown plugin field; a plugin is {device, vital}")
        path = item.get("device")
        if not isinstance(path, list) or not isinstance(item.get("vital"), dict):
            raise ValueError("A plugin needs device, its path in the rack, and vital, the changes to make")
        if tuple(path) in seen:
            raise ValueError("The plugin at %r is named twice" % (path,))
        seen.add(tuple(path))
        entry = by_path.get(tuple(path))
        state = entry["node"].child("ProcessorState") if entry is not None else None
        if state is None:
            raise ValueError("There is no plugin at %r in this rack; read the preset for the paths" % (path,))
        try:
            raw = binascii.unhexlify("".join(line.strip() for line in lines[state.start + 1:state.end]).encode("ascii"))
        except (ValueError, TypeError, UnicodeError):
            raise ValueError("This plugin's stored state is not laid out as Vital's is; nothing was written")
        head, preset, tail = vital_state_parts(raw)
        changed, used = apply_vital_changes(preset, item["vital"])
        hexed = binascii.hexlify(vital_state_built(head, preset, tail)).decode("ascii").upper()
        opening = lines[state.start]
        pad = opening[:len(opening) - len(opening.lstrip())] + "\t"
        ending = "\r" if opening.endswith("\r") else ""
        edits.append((state.start + 1, state.end, [pad + hexed[i:i + 80] + ending for i in range(0, len(hexed), 80)]))
        report.append({"device": list(path), "plugin": "Vital", "changed": changed, "modulations": used})
    for start, end, new in sorted(edits, reverse=True):
        lines[start:end] = new
    return "\n".join(lines), report


def map_rack_preset(text, macros=None, variations=None):
    """The preset with the given macro mappings and macro variations written in.
    Each macro is {index, name?, rack?: path of a rack inside, targets: [{path,
    parameter, min?, max?}]}; min and max are in the file's own units, as
    describe_rack_preset shows them. variations, when given, become the rack's
    whole list: each is {name, values: [{macro, value 0-127}]}."""
    macros = [] if macros is None else macros
    if not isinstance(macros, list) or (variations is not None and not isinstance(variations, list)):
        raise ValueError("macros and variations must be lists")
    if not macros and not variations:
        raise ValueError("Give at least one macro or one variation to write")
    lines = text.split("\n")
    top = _preset_tree(lines).child("Ableton")
    holder = top.child("GroupDevicePreset") if top is not None else None
    if holder is None:
        raise ValueError("This file is not a rack preset")
    rack = _PresetRack(holder, [])
    by_path = dict((tuple(entry["path"]), entry) for entry in rack.devices)
    edits, used = [], set()          # (line, how many lines to drop, the lines to put there)
    def number(value, label):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or math.isnan(value) or math.isinf(value):
            raise ValueError(label + " must be a number")
        return ("%r" % float(value))[:-2] if float(value) == int(value) and abs(value) < 1e15 else repr(float(value))
    for macro in macros:
        if not isinstance(macro, dict) or set(macro) - {"index", "name", "rack", "targets"}:
            raise ValueError("Unknown macro field; a macro is {index, name, rack, targets}")
        index = macro.get("index")
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < RACK_PRESET_MACROS:
            raise ValueError("A macro's index must be 0 to %d" % (RACK_PRESET_MACROS - 1))
        where = macro.get("rack", [])
        if not isinstance(where, list):
            raise ValueError("rack must be the path of a rack inside the preset")
        owners = [one for one in rack.racks if one.path == where]
        if not owners:
            raise ValueError("There is no rack at %r in this preset" % (where,))
        owner = owners[0]
        name = macro.get("name")
        if name is not None:
            if not isinstance(name, str) or not name.strip() or len(name) > 64:
                raise ValueError("A macro's name must be 1 to 64 characters")
            label = owner.shell.child("MacroDisplayNames.%d" % index)
            if label is None:
                raise ValueError("This preset has no name slot for macro %d" % index)
            pad = lines[label.start][:len(lines[label.start]) - len(lines[label.start].lstrip())]
            edits.append((label.start, 1, [pad + '<MacroDisplayNames.%d Value="%s" />' % (index, _xml_text(name))]))
        visible = owner.shell.child("NumVisibleMacroControls")
        needed = index + 1 + (index + 1) % 2                    # Live shows macros in pairs
        if visible is not None and int(_preset_number(visible.attributes.get("Value")) or 0) < needed:
            visible.attributes["Value"] = str(needed)
            pad = lines[visible.start][:len(lines[visible.start]) - len(lines[visible.start].lstrip())]
            edits.append((visible.start, 1, [pad + '<NumVisibleMacroControls Value="%d" />' % needed]))
        targets = macro.get("targets")
        if not isinstance(targets, list):
            raise ValueError("A macro's targets must be a list")
        for target in targets:
            if not isinstance(target, dict) or set(target) - {"path", "parameter", "min", "max"}:
                raise ValueError("Unknown target field; a target is {path, parameter, min, max}")
            entry = by_path.get(tuple(target.get("path")) if isinstance(target.get("path"), list) else None)
            if entry is None:
                raise ValueError("There is no device at %r in this preset" % (target.get("path"),))
            if entry["owner"] is not owner:
                raise ValueError("The device at %r is inside the rack at %r: only that rack's macros can move it; give the "
                                 "macro that rack's path as rack" % (entry["path"], entry["owner"].path))
            parameters = _preset_parameters(entry["node"])
            nodes = [node for label, node in parameters if label == target.get("parameter")]
            if len(nodes) != 1:
                raise ValueError("The device at %r %s parameter %r; it has: %s" % (
                    entry["path"], "has no" if not nodes else "has more than one", target.get("parameter"),
                    ", ".join(label for label, _ in parameters)))
            node = nodes[0]
            if node.start in used:
                raise ValueError("Parameter %r of the device at %r is mapped twice" % (target["parameter"], entry["path"]))
            used.add(node.start)
            if ("min" in target) != ("max" in target):
                raise ValueError("Give both min and max, or neither for the whole range")
            indent_of = lambda line: lines[line][:len(lines[line]) - len(lines[line].lstrip())]
            if node.child("PowerMacroControlIndex") is not None or node.tag == "PluginParameterSettings":
                plugin_switch = node.tag != "PluginParameterSettings"
                if plugin_switch and "min" in target:
                    raise ValueError("Parameter %r is a switch: it takes no range" % target["parameter"])
                slot = node.child("PowerMacroControlIndex" if plugin_switch else "MacroControlIndex")
                edits.append((slot.start, 1, [indent_of(slot.start) + '<%s Value="%d" />' % (slot.tag, index)]))
                if not plugin_switch:
                    # A plugin parameter runs 0 to 1; unmapped it has no range at all.
                    outer, inner = node.child("MidiControllerRange"), _preset_range(node)
                    low = number(target["min"], "min") if "min" in target else (inner.value("Min", "0") if inner is not None else "0")
                    high = number(target["max"], "max") if "max" in target else (inner.value("Max", "1") if inner is not None else "1")
                    pad = indent_of(outer.start)
                    edits.append((outer.start, outer.end - outer.start + 1, [
                        pad + "<MidiControllerRange>", pad + '\t<MidiControllerRange Id="0">', pad + '\t\t<Min Value="%s" />' % low,
                        pad + '\t\t<Max Value="%s" />' % high, pad + "\t</MidiControllerRange>", pad + "</MidiControllerRange>"]))
                continue
            span = node.child("MidiControllerRange")
            if "min" in target:
                if span is None:
                    raise ValueError("Parameter %r is a switch: it takes no range" % target["parameter"])
                low, high = number(target["min"], "min"), number(target["max"], "max")
                pad = lines[span.start] [:len(lines[span.start]) - len(lines[span.start].lstrip())] + "\t"
                edits.append((span.child("Min").start, 1, [pad + '<Min Value="%s" />' % low]))
                edits.append((span.child("Max").start, 1, [pad + '<Max Value="%s" />' % high]))
            anchor = node.child("LomId")
            pad = lines[anchor.start][:len(lines[anchor.start]) - len(lines[anchor.start].lstrip())]
            block = [pad + "<KeyMidi>", pad + '\t<PersistentKeyString Value="" />', pad + '\t<IsNote Value="false" />',
                     pad + '\t<Channel Value="16" />', pad + '\t<NoteOrController Value="%d" />' % index,
                     pad + '\t<LowerRangeNote Value="-1" />', pad + '\t<UpperRangeNote Value="-1" />',
                     pad + '\t<ControllerMapMode Value="0" />', pad + "</KeyMidi>"]
            old = node.child("KeyMidi")
            if old is not None:
                edits.append((old.start, old.end - old.start + 1, block))
            else:
                edits.append((anchor.start + 1, 0, block))
    if variations:
        holder = rack.shell.child("MacroVariations")
        snapshots = holder.child("MacroSnapshots") if holder is not None else None
        if snapshots is None:
            raise ValueError("This preset has no place for macro variations")
        pad = lines[snapshots.start][:len(lines[snapshots.start]) - len(lines[snapshots.start].lstrip())]
        block = [pad + "<MacroSnapshots>"]
        for place, variation in enumerate(variations):
            if not isinstance(variation, dict) or set(variation) != {"name", "values"}:
                raise ValueError("A variation is {name, values: [{macro, value}]}")
            name, values = variation["name"], variation["values"]
            if not isinstance(name, str) or not name.strip() or len(name) > 64:
                raise ValueError("A variation's name must be 1 to 64 characters")
            if not isinstance(values, list) or not values:
                raise ValueError("A variation must hold at least one macro value")
            held = {}
            for item in values:
                if not isinstance(item, dict) or set(item) != {"macro", "value"}:
                    raise ValueError("A variation's value is {macro, value}")
                index = item["macro"]
                if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < RACK_PRESET_MACROS or index in held:
                    raise ValueError("A variation names each macro once, by index 0 to %d" % (RACK_PRESET_MACROS - 1))
                held[index] = number(item["value"], "value")
                if not 0 <= item["value"] <= 127:
                    raise ValueError("A macro value must be 0 to 127")
            block += [pad + '\t<MacroSnapshot Id="%d">' % place, pad + '\t\t<AutogeneratedNameIndex Value="0" />',
                      pad + '\t\t<SnapshotName Value="%s" />' % _xml_text(name)]
            block += [pad + '\t\t<MacroValues.%d Value="%s" />' % (index, held.get(index, "-1")) for index in range(RACK_PRESET_MACROS)]
            block += [pad + '\t\t<MacroHasValue.%d Value="%s" />' % (index, "true" if index in held else "false") for index in range(RACK_PRESET_MACROS)]
            block.append(pad + "\t</MacroSnapshot>")
        block.append(pad + "</MacroSnapshots>")
        edits.append((snapshots.start, snapshots.end - snapshots.start + 1, block))
    for start, drop, new in sorted(edits, key=lambda edit: -edit[0]):
        lines[start:start + drop] = new
    return "\n".join(lines)


class DeferredOperation(object):
    """Owned by one request; advanced only from the bounded display callback."""
    def __init__(self, step, cleanup=None, max_ticks=50):
        self.step = step
        self.cleanup = cleanup
        self.max_ticks = max_ticks
        self.ticks = 0
        self.end_undo = None
        self.closed = False

    def poll(self):
        self.ticks += 1
        if self.ticks > self.max_ticks:
            raise CommandFailure("completion_timeout", "Host completion was not observed; outcome unknown; do not automatically retry")
        return self.step()

    def close(self, failed=False):
        if self.closed:
            return
        self.closed = True
        try:
            if self.cleanup:
                self.cleanup(failed)
        finally:
            if self.end_undo:
                self.end_undo()


class _CommandRequest(object):
    def __init__(self, command, deadline, client=None):
        self.client = client
        self.command = command
        self.deadline = deadline
        self.completed = threading.Event()
        self._lock = threading.Lock()
        self._state = "pending"
        self.response = None

    def begin(self):
        with self._lock:
            if self._state != "pending":
                return False
            if _command_clock() >= self.deadline:
                self._cancel("Timeout waiting for operation to complete")
                return False
            self._state = "running"
            return True

    def complete(self, response):
        with self._lock:
            if self._state == "running":
                self._state = "complete"
                self.response = response
                self.completed.set()

    def _cancel(self, message):
        if self._state in ("complete", "cancelled"):
            return
        if self._state == "running":
            message += "; operation started, outcome unknown; do not automatically retry"
        else:
            message += "; command not executed"
        self._state = "cancelled"
        self.response = {"status": "error", "message": message}
        self.completed.set()

    def cancel(self, message):
        with self._lock:
            self._cancel(message)


# ── Note validation (pure; no Live dependency so it can be unit-tested) ──────

# Defaults for fields a note dict may omit. release_velocity 64 is the MIDI
# standard "no release velocity" value and what Live itself writes.
NOTE_DEFAULTS = {
    "start_time": 0.0,
    "duration": 0.25,
    "velocity": 100.0,
    "mute": False,
    "probability": 1.0,
    "velocity_deviation": 0.0,
    "release_velocity": 64.0,
}

# Fields that only the modern add_new_notes API can store; the legacy
# set_notes tuple carries pitch/start/duration/velocity/mute only.
EXTENDED_NOTE_FIELDS = ("probability", "velocity_deviation", "release_velocity")


def _is_number(value):
    # bool is an int subclass; True as a velocity is a caller bug, not 1.
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_finite(value):
    """False for NaN, +/-inf, and ints too large to convert to float."""
    try:
        value = float(value)
    except OverflowError:
        return False
    return value == value and value not in (float("inf"), float("-inf"))


def _short_repr(value, limit=40):
    """repr() for error messages that cannot itself fail or flood the log.

    Python 3.11+ refuses to repr ints with more than ~4300 digits.
    """
    try:
        text = repr(value)
    except Exception:
        return "<%s too large to display>" % type(value).__name__
    return text if len(text) <= limit else text[:limit] + "..."


def normalize_note_specs(notes):
    """Validate note dicts and fill defaults.

    Returns a list of dicts with exactly the keys pitch, start_time, duration,
    velocity, mute, probability, velocity_deviation, release_velocity.
    Unknown keys (e.g. note_id from get_clip_notes) are ignored.

    Raises ValueError naming the first offending note and field. Out-of-range
    values are rejected, never clamped: a silently corrected note is exactly
    the kind of agent/UI mismatch this is meant to prevent.
    """
    if not isinstance(notes, (list, tuple)):
        raise ValueError("notes must be a list of note objects")

    def fail(i, msg):
        raise ValueError("Invalid note at index %d: %s" % (i, msg))

    def number(i, note, key, lo=None, hi=None, lo_open=False):
        value = note.get(key, NOTE_DEFAULTS.get(key))
        if not _is_number(value):
            fail(i, "%s must be a number, got %s" % (key, _short_repr(value)))
        if not _is_finite(value):
            fail(i, "%s must be a finite number, got %s" % (key, _short_repr(value)))
        value = float(value)
        if lo is not None and (value <= lo if lo_open else value < lo):
            fail(i, "%s must be %s %s, got %s"
                 % (key, ">" if lo_open else ">=", lo, _short_repr(note.get(key))))
        if hi is not None and value > hi:
            fail(i, "%s must be <= %s, got %s" % (key, hi, _short_repr(note.get(key))))
        return value

    if len(notes) > 10000:
        raise ValueError("At most 10000 notes may be written per command")
    result = []
    for i, note in enumerate(notes):
        if not isinstance(note, dict):
            fail(i, "expected an object, got %s" % _short_repr(note))
        if "pitch" not in note:
            fail(i, "pitch is required")
        pitch = note["pitch"]
        # Ints need no conversion (a huge one simply fails the range check).
        # Floats are checked for finiteness before int(): int() raises its own
        # ValueError/OverflowError on NaN/inf, losing the index and field name.
        if not _is_number(pitch) or (
                isinstance(pitch, float)
                and (not _is_finite(pitch) or pitch != int(pitch))):
            fail(i, "pitch must be an integer, got %s" % _short_repr(pitch))
        pitch = int(pitch)
        if pitch < 0 or pitch > 127:
            fail(i, "pitch must be in 0..127, got %s" % _short_repr(pitch))

        mute = note.get("mute", NOTE_DEFAULTS["mute"])
        if isinstance(mute, bool):
            pass
        elif _is_number(mute) and mute in (0, 1):
            mute = bool(mute)
        else:
            fail(i, "mute must be a boolean, got %s" % _short_repr(mute))

        result.append({
            "pitch": pitch,
            "start_time": number(i, note, "start_time"),
            "duration": number(i, note, "duration", lo=0.0, lo_open=True),
            "velocity": number(i, note, "velocity", lo=0, hi=127),
            "mute": mute,
            "probability": number(i, note, "probability", lo=0, hi=1),
            "velocity_deviation": number(i, note, "velocity_deviation", lo=-127, hi=127),
            "release_velocity": number(i, note, "release_velocity", lo=0, hi=127),
        })
    return result


def extended_fields_in(notes):
    """Extended field names the caller set explicitly on any note."""
    present = set()
    for note in notes:
        if isinstance(note, dict):
            for key in EXTENDED_NOTE_FIELDS:
                if key in note:
                    present.add(key)
    return sorted(present)


def step_sequencer_error(midi_clip_type):
    kind = ("a Step Sequencer clip" if midi_clip_type == 1
            else "not a standard MIDI clip")
    return ("Clip is %s (midi_clip_type=%s); notes written via the Live API "
            "are stored invisibly (not shown or played). Convert the clip to "
            "MIDI first." % (kind, midi_clip_type))


def create_instance(c_instance):
    """Create and return the AbletonMCP script instance"""
    return AbletonMCP(c_instance)

class AbletonMCP(ControlSurface):
    """AbletonMCP Remote Script for Ableton Live"""
    
    def __init__(self, c_instance):
        """Initialize the control surface"""
        ControlSurface.__init__(self, c_instance)
        self.log_message(
            "AbletonMCP Remote Script initializing... (script v%s)"
            % SCRIPT_VERSION
        )
        
        # Socket server for communication
        self.server = None
        self.client_threads = []
        self.server_thread = None
        self.running = False
        
        # Cache the song reference for easier access
        self._song = self.song()

        # Passive human-UI event queue (drained by MCP → Supabase)
        self._passive_events = []
        self._passive_lock = threading.Lock()
        self._passive_max = 500
        self._passive_track_count = None
        self._passive_track_bindings = []  # (track, [(add_name, callback), ...]) for cleanup
        self._song_passive_callbacks = []
        
        self._initialize_command_dispatch()

        # Start the socket server
        self.start_server()

        # Register LOM listeners for passive capture (after song is ready)
        try:
            self._setup_passive_listeners()
        except Exception as e:
            self.log_message("Passive listener setup failed: " + str(e))
            self.log_message(traceback.format_exc())
        
        self.log_message("AbletonMCP initialized")
        
        # Show a message in Ableton
        self.show_message("AbletonMCP: Listening for commands on port " + str(DEFAULT_PORT))
    
    def disconnect(self):
        """Called when Ableton closes or the control surface is removed"""
        self.log_message("AbletonMCP disconnecting...")
        self.running = False
        self._shutdown_commands()

        try:
            self._teardown_passive_listeners()
        except Exception as e:
            self.log_message("Passive listener teardown error: " + str(e))
        try:
            self._stop_meter_watch()
        except Exception as e:
            self.log_message("Meter watch teardown error: " + str(e))
        
        # Stop the server
        if self.server:
            try:
                self.server.close()
            except:
                pass
        
        # Wait for the server thread to exit
        if self.server_thread and self.server_thread.is_alive():
            self.server_thread.join(1.0)
            
        # Clean up any client threads
        for client_thread in self.client_threads[:]:
            if client_thread.is_alive():
                # We don't join them as they might be stuck
                self.log_message("Client thread still alive during disconnect")
        
        ControlSurface.disconnect(self)
        self.log_message("AbletonMCP disconnected")
    
    def start_server(self):
        """Start the socket server in a separate thread"""
        try:
            self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            host, problem = bind_address()
            if problem:
                self.log_message(problem)
                self.show_message("AbletonMCP: " + problem)
            self.server.bind((host, DEFAULT_PORT))
            self.server.listen(5)  # Allow up to 5 pending connections
            
            self.running = True
            self.server_thread = threading.Thread(target=self._server_thread)
            self.server_thread.daemon = True
            self.server_thread.start()
            
            self.log_message("Server started on %s port %d" % (host, DEFAULT_PORT))
        except Exception as e:
            self.log_message("Error starting server: " + str(e))
            self.show_message("AbletonMCP: Error starting server - " + str(e))
    
    def _server_thread(self):
        """Server thread implementation - handles client connections"""
        try:
            self.log_message("Server thread started")
            # Set a timeout to allow regular checking of running flag
            self.server.settimeout(1.0)
            
            while self.running:
                try:
                    # Accept connections with timeout
                    client, address = self.server.accept()
                    self.log_message("Connection accepted from " + str(address))
                    
                    with self._command_lock:
                        if self._command_stopped:
                            client.close()
                            break
                        self._clients.add(client)

                    # Handle client in a separate thread
                    client_thread = threading.Thread(
                        target=self._handle_client,
                        args=(client, address[0])
                    )
                    client_thread.daemon = True
                    client_thread.start()
                    
                    # Keep track of client threads
                    self.client_threads.append(client_thread)
                    
                    # Clean up finished client threads
                    self.client_threads = [t for t in self.client_threads if t.is_alive()]
                    
                except socket.timeout:
                    # No connection yet, just continue
                    continue
                except Exception as e:
                    if self.running:  # Only log if still running
                        self.log_message("Server accept error: " + str(e))
                    time.sleep(0.5)
            
            self.log_message("Server thread stopped")
        except Exception as e:
            self.log_message("Server thread error: " + str(e))
    
    def _handle_client(self, client, peer=HOST):
        """Handle communication with a connected client"""
        self.log_message("Client handler started")
        gate = ConnectionGate(peer)
        # A remote peer gets a short leash until it has proved itself.
        client.settimeout(None if gate.authenticated else AUTH_TIMEOUT)
        # Accumulate raw bytes, never per-chunk text. A multi-byte UTF-8
        # character (an accented clip name, an emoji) can straddle two recv()
        # boundaries; decoding each chunk on its own raises there, and the old
        # code answered that with an error frame pushed into a stream the
        # client was still reading a real response from — desynchronising the
        # connection for good.
        buffer = b''

        try:
            if not gate.admitted:
                self.log_message("Refused connection from " + str(peer) + ": not on the remote allowlist")
            while self.running and gate.admitted:
                try:
                    # Receive data
                    data = client.recv(8192)

                    if not data:
                        # Client disconnected
                        self.log_message("Client disconnected")
                        break

                    buffer += data

                    if len(buffer) > MAX_REQUEST_BYTES:
                        buffer = b''
                        raise ValueError(
                            "Request exceeded %d bytes without a complete JSON command"
                            % MAX_REQUEST_BYTES)

                    try:
                        # Only a fully received command decodes and parses.
                        # Either error means "not all here yet", so wait.
                        command = json.loads(buffer.decode('utf-8'))
                    except (ValueError, UnicodeDecodeError):
                        continue

                    buffer = b''  # Clear buffer after successful parse

                    gated = gate.handle(command)
                    if gated is not None:
                        reply, close = gated
                        if close:
                            self.log_message("Refused %s: %s" % (peer, reply.get("message")))
                            time.sleep(AUTH_FAILURE_DELAY)
                        client.sendall(json.dumps(reply).encode('utf-8'))
                        if close:
                            break
                        if gate.authenticated:
                            client.settimeout(None)
                        continue

                    self.log_message("Received command: " + str(command.get("type", "unknown") if isinstance(command, dict) else "invalid"))

                    # Process the command and get response
                    response = self._process_command(command, client=client)

                    # Send the response with explicit encoding
                    client.sendall(json.dumps(response).encode('utf-8'))

                except Exception as e:
                    self.log_message("Error handling client data: " + str(e))
                    self.log_message(traceback.format_exc())

                    # Every error that reaches here leaves the request/response
                    # stream in an unknown state, so report it and close rather
                    # than carry on out of step with the client.
                    error_response = {
                        "status": "error",
                        "message": str(e)
                    }
                    try:
                        client.sendall(json.dumps(error_response).encode('utf-8'))
                    except Exception:
                        pass
                    break
        except Exception as e:
            self.log_message("Error in client handler: " + str(e))
        finally:
            with self._command_lock:
                self._clients.discard(client)
            try:
                client.close()
            except:
                pass
            self.log_message("Client handler stopped")
    
    def _initialize_command_dispatch(self):
        """Called during Live's main-thread control-surface construction."""
        self._command_thread = threading.current_thread().ident
        self._command_queue = queue.Queue(maxsize=MAX_PENDING_COMMANDS)
        self._command_lock = threading.Lock()
        self._command_requests = set()
        self._command_stopped = False
        self._active_deferred = None
        self._background_deferred = []
        self._clients = set()

    def update_display(self):
        """Live calls this on its main thread; socket workers only enqueue."""
        ControlSurface.update_display(self)
        self._drain_commands()

    def _advance_operation(self, request, operation):
        if request.completed.is_set() or self._command_stopped or self._client_disconnected(request.client) or _command_clock() >= request.deadline:
            request.cancel("Deferred operation cancelled")
            try:
                operation.close(failed=True)
            except Exception as error:
                self._log_command_error("Deferred cancellation cleanup failed", error)
            return True
        writing = bool(getattr(operation, "exclusive", False))
        self._writing = getattr(self, "_writing", 0) + writing
        try:
            result = operation.poll()
            if result is _WAIT_FOR_TICK:
                return False
            operation.close()
            request.complete({"status": "success", "result": result})
        except Exception as error:
            response = self._command_error_response(request.command.get("type"), error)
            try:
                operation.close(failed=True)
            except Exception as cleanup_error:
                response["error"]["details"]["cleanup_error"] = str(cleanup_error)
                response["error"]["details"]["rollback_complete"] = False
            request.complete(response)
        finally:
            self._writing -= writing
            if writing:
                self._write_ended = _command_clock()
        return True

    def _drain_commands(self):
        if threading.current_thread().ident != self._command_thread:
            raise RuntimeError("Command queue must be drained on Live's main thread")
        # Read-only background jobs yield to normal requests and rotate fairly.
        for _ in range(min(4, len(self._background_deferred))):
            pair = self._background_deferred.pop(0)
            if not self._advance_operation(*pair): self._background_deferred.append(pair)
        if self._active_deferred is not None:
            if self._advance_operation(*self._active_deferred): self._active_deferred = None
            return
        for _ in range(MAX_COMMANDS_PER_TICK):
            try:
                request = self._command_queue.get_nowait()
            except queue.Empty:
                break
            if self._client_disconnected(request.client):
                request.cancel("Client disconnected")
            elif request.begin():
                result = self._execute_command(request.command)
                if isinstance(result, DeferredOperation):
                    if result.exclusive:
                        self._active_deferred = (request, result)
                        break
                    self._background_deferred.append((request, result))
                else:
                    request.complete(result)


    def _shutdown_commands(self):
        with self._command_lock:
            self._command_stopped = True
            self._target_identities = []
            for request in self._command_requests:
                request.cancel("Remote Script disconnected")
            clients = list(self._clients)
        active = self._active_deferred
        self._active_deferred = None
        if active is not None:
            try:
                active[1].close(failed=True)
            except Exception as error:
                self._log_command_error("Shutdown cleanup failed", error)
        background = self._background_deferred
        self._background_deferred = []
        for request, operation in background:
            try: operation.close(failed=True)
            except Exception as error: self._log_command_error("Background cleanup failed", error)
        # Wake workers blocked in recv(), without joining them on Live's thread.
        for client in clients:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except (OSError, AttributeError):
                pass
            try:
                client.close()
            except OSError:
                pass

    def _client_disconnected(self, client):
        if client is None:
            return False
        try:
            readable, _, _ = select.select([client], [], [], 0)
            return bool(readable) and not client.recv(1, socket.MSG_PEEK)
        except (OSError, ValueError):
            return True

    def _process_command(self, command, client=None):
        """Wait on a bounded main-thread handoff, never execute on a worker."""
        if threading.current_thread().ident == self._command_thread:
            return {"status": "error", "message": "Command handoff requires a socket worker"}
        if not isinstance(command, dict):
            return {"status": "error", "message": "Command must be an object"}
        request = _CommandRequest(command, _command_clock() + command_timeout(command), client)
        with self._command_lock:
            if self._command_stopped:
                return {"status": "error", "message": "Remote Script disconnected"}
            if len(self._command_requests) >= MAX_PENDING_COMMANDS:
                return {"status": "error", "message": "Main-thread command queue is full; command not executed"}
            try:
                self._command_queue.put_nowait(request)
            except queue.Full:
                return {"status": "error", "message": "Main-thread command queue is full; command not executed"}
            self._command_requests.add(request)
        try:
            while not request.completed.is_set():
                if self._client_disconnected(client):
                    request.cancel("Client disconnected")
                    break
                remaining = request.deadline - _command_clock()
                if remaining <= 0:
                    request.cancel("Timeout waiting for operation to complete")
                    break
                request.completed.wait(min(0.05, remaining))
            return request.response
        finally:
            with self._command_lock:
                self._command_requests.discard(request)

    def _log_command_error(self, context, error):
        self.log_message("{0}: {1}".format(context, error))
        if not isinstance(error, EXPECTED_COMMAND_ERRORS):
            self.log_message(traceback.format_exc())

    def _check_safety(self, command_type, category=None):
        mutating = self._is_mutating_command(command_type) or category is not None
        try:
            cfg = load_safety_config()
        except Exception as error:
            if mutating:
                raise CommandFailure("safety_refused", "Invalid safety configuration: " + str(error))
            return
        if command_type in cfg["deny_commands"]:
            raise CommandFailure("safety_refused", "Command is denied by safety configuration")
        if not mutating:
            return
        category = category or next((c for c, names in SAFETY_COMMANDS.items() if command_type in names), "edit")
        if cfg["read_only"] or not cfg["allow"][category]:
            raise CommandFailure("safety_refused", "Safety policy refuses " + category)
        if cfg["saved_set_allow"].get(category) is False:
            # Unknown saved state is treated as saved, never as permission.
            path = getattr(self._song, "file_path", None)
            if path is None or path != "":
                raise CommandFailure("safety_refused", "Safety policy refuses this operation in saved or unknown sets")


    def _command_error_response(self, command_type, error):
        self._log_command_error("Error processing " + str(command_type), error)
        code = getattr(error, "code", "invalid_request" if isinstance(error, (ValueError, IndexError)) else "execution_failed")
        return {"status": "error", "message": str(error), "error": {
            "code": code, "command": command_type, "details": getattr(error, "details", {})}}

    def _is_mutating_command(self, command_type):
        if isinstance(command_type, str) and command_type in INTEGRATION_COMMANDS:
            return INTEGRATION_COMMANDS[command_type][1]
        return command_type in SCRIPT_CAPABILITIES and not (
            command_type.startswith("get_") or command_type in ("inspect_rack", "drain_passive_events"))

    def _command_mutates(self, command):
        """Like _is_mutating_command, but a batch mutates when any item does."""
        command_type = command.get("type") if isinstance(command, dict) else None
        if command_type != "batch":
            return self._is_mutating_command(command_type)
        params = command.get("params")
        operations = params.get("operations") if isinstance(params, dict) else None
        return isinstance(operations, list) and any(
            isinstance(item, dict) and self._is_mutating_command(item.get("command")) for item in operations)

    def _execute_command(self, command):
        command_type = command.get("type") if isinstance(command, dict) else None
        begin = end = None
        mutating = self._command_mutates(command)
        if mutating and command_type not in ("undo", "redo"):
            song = getattr(self, "_song", None)
            begin = getattr(song, "begin_undo_step", None)
            end = getattr(song, "end_undo_step", None)
        opened = False
        deferred = False
        self._writing = getattr(self, "_writing", 0) + bool(mutating)
        try:
            self._check_safety(command_type)
            if callable(begin) and callable(end):
                begin()
                opened = True
            response = self._execute_command_body(command)
            operation = response.get("result") if response.get("status") == "success" else None
            if isinstance(operation, DeferredOperation):
                operation.exclusive = mutating
                operation.end_undo = end if opened else None
                deferred = True
                return operation
            return response
        except Exception as error:
            return self._command_error_response(command_type, error)
        finally:
            self._writing -= bool(mutating)
            if mutating:
                self._write_ended = _command_clock()
            if opened and not deferred:
                try:
                    end()
                except Exception as error:
                    return self._command_error_response(command_type, error)



    def _execute_command_body(self, command):
        """Process a command from the client and return a response"""
        if not isinstance(command, dict) or not isinstance(command.get("type"), str) or not isinstance(command.get("params", {}), dict):
            return {"status": "error", "message": "Command requires a string type and object params"}
        command_type = command.get("type", "")
        params = command.get("params", {})
        
        # Initialize response
        response = {
            "status": "success",
            "result": {}
        }
        
        try:
            if command_type in WRITE_IDENTITY_COMMANDS:
                self._check_write_identity(params, WRITE_IDENTITY_COMMANDS[command_type])
            # Route the command to the appropriate handler
            if command_type in INTEGRATION_COMMANDS:
                response["result"] = getattr(self, INTEGRATION_COMMANDS[command_type][0])(params)
            elif command_type == "get_locators":
                response["result"] = self._get_locators(params)
            elif command_type == "get_target_identity":
                response["result"] = self._get_target_identity(params)
            elif command_type == "get_script_info":
                response["result"] = self._get_script_info()
            elif command_type == "get_session_info":
                response["result"] = self._get_session_info()
            elif command_type == "get_track_info":
                track_index = params.get("track_index", 0)
                response["result"] = self._get_track_info(track_index)
            elif command_type == "create_midi_track":
                index = params.get("index", -1)
                response["result"] = self._create_midi_track(index)
            elif command_type == "create_audio_track":
                index = params.get("index", -1)
                response["result"] = self._create_audio_track(index)
            elif command_type == "set_track_name":
                track_index = params.get("track_index", 0)
                name = params.get("name", "")
                response["result"] = self._set_track_name(track_index, name)
            elif command_type == "create_clip":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                length = params.get("length", 4.0)
                response["result"] = self._create_clip(track_index, clip_index, length)
            elif command_type == "create_audio_clip":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                path = params.get("path", "")
                response["result"] = self._create_audio_clip(
                    track_index, clip_index, path, params.get("warping"))
            elif command_type == "add_notes_to_clip":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                notes = params.get("notes", [])
                response["result"] = self._add_notes_to_clip(track_index, clip_index, notes)
            elif command_type == "clear_notes_from_clip":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                response["result"] = self._clear_notes_from_clip(track_index, clip_index)
            elif command_type == "set_clip_name":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                name = params.get("name", "")
                response["result"] = self._set_clip_name(track_index, clip_index, name)
            elif command_type == "set_arrangement_clip_name":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                name = params.get("name", "")
                response["result"] = self._set_arrangement_clip_name(track_index, clip_index, name)
            elif command_type == "set_tempo":
                tempo = params.get("tempo", 120.0)
                response["result"] = self._set_tempo(tempo)
            elif command_type == "fire_clip":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                response["result"] = self._fire_clip(track_index, clip_index)
            elif command_type == "stop_clip":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                response["result"] = self._stop_clip(track_index, clip_index)
            elif command_type == "delete_clip":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                response["result"] = self._delete_clip(track_index, clip_index)
            elif command_type == "start_playback":
                response["result"] = self._start_playback(True) if params.get("from_playhead") else self._start_playback()
            elif command_type == "stop_playback":
                response["result"] = self._stop_playback()
            elif command_type == "load_instrument_or_effect":
                track_index = params.get("track_index", 0)
                uri = params.get("uri", "")
                response["result"] = self._load_instrument_or_effect(track_index, uri, params.get("track_type", "track"))
            elif command_type == "load_browser_item":
                track_index = params.get("track_index", 0)
                item_uri = params.get("item_uri", "")
                response["result"] = self._load_browser_item(track_index, item_uri, params.get("track_type", "track"))
            # ── Arrangement view commands ──────────────────────────────
            elif command_type == "switch_to_arrangement_view":
                response["result"] = self._switch_to_arrangement_view()
            elif command_type == "set_current_song_time":
                time_val = params.get("time", 0.0)
                response["result"] = self._set_current_song_time(time_val)
            elif command_type == "duplicate_session_clip_to_arrangement":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                destination_time = params.get("destination_time", 0.0)
                response["result"] = self._duplicate_session_clip_to_arrangement(
                    track_index, clip_index, destination_time)
            elif command_type == "map_rack_magnitude":
                track_index = params.get("track_index", 0)
                device_index = params.get("device_index", 0)
                macro_name = params.get("macro_name", "Magnitude")
                response["result"] = self._map_rack_magnitude(
                    track_index, device_index, macro_name)
            elif command_type == "inspect_rack":
                track_index = params.get("track_index", 0)
                device_index = params.get("device_index", 0)
                response["result"] = self._inspect_rack(track_index, device_index)
            elif command_type == "create_locator":
                name = params.get("name", "")
                time_val = params.get("time", 0.0)
                response["result"] = self._create_locator(name, time_val)

            elif command_type == "get_browser_item":
                uri = params.get("uri", None)
                path = params.get("path", None)
                response["result"] = self._get_browser_item(uri, path)
            elif command_type == "get_browser_categories":
                category_type = params.get("category_type", "all")
                response["result"] = self._get_browser_categories(category_type)
            elif command_type == "get_browser_items":
                path = params.get("path", "")
                item_type = params.get("item_type", "all")
                response["result"] = self._get_browser_items(path, item_type)
            # Add the new browser commands
            elif command_type == "get_browser_tree":
                category_type = params.get("category_type", "all")
                response["result"] = self.get_browser_tree(category_type)
            elif command_type == "get_browser_items_at_path":
                path = params.get("path", "")
                response["result"] = self.get_browser_items_at_path(path)
            # Read-only arrangement command
            elif command_type == "get_arrangement_clips":
                track_index = params.get("track_index", 0)
                response["result"] = self._get_arrangement_clips(track_index)
            # Dataset / state-snapshot reads
            elif command_type == "get_clip_notes":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                response["result"] = self._get_clip_notes(track_index, clip_index)
            elif command_type == "get_device_parameters":
                track_index = params.get("track_index", 0)
                device_index = params.get("device_index", 0)
                response["result"] = self._get_device_parameters(track_index, device_index)
            elif command_type == "get_session_snapshot":
                include_notes = params.get("include_notes", True)
                include_params = params.get("include_params", True)
                response["result"] = self._get_session_snapshot(
                    include_notes=include_notes,
                    include_params=include_params,
                    track_indices=params.get("track_indices"),
                    sections=params.get("sections"),
                )
            elif command_type == "drain_passive_events":
                response["result"] = self._drain_passive_events()
            elif command_type == "set_device_parameter":
                response["result"] = self._set_device_parameter(
                    params.get("track_index", 0),
                    params.get("device_index", 0),
                    params.get("parameter_index", 0),
                    params.get("value", 0.0),
                )
            else:
                response["status"] = "error"
                response["message"] = "Unknown command: " + command_type
        except Exception as e:
            return self._command_error_response(command_type, e)

        return response

    # Command implementations

    def _get_script_info(self):
        """Handshake payload for MCP server version / capability checks."""
        return {
            "name": "AbletonMCP",
            "script_version": SCRIPT_VERSION,
            "protocol_version": PROTOCOL_VERSION,
            "port": DEFAULT_PORT,
            "capabilities": list(SCRIPT_CAPABILITIES),
            "snapshot_schema": "ableton_mcp_snapshot_v2",
            "passive_listeners": True,
            "write_identity_check": True,
            "load_track_types": list(TRACK_TYPES),
            "platform": sys.platform,
            "remote_auth": REMOTE_AUTH,
            "snapshot_scope": True,
        }
    
    def _safe_song_property(self, attr, cast, default):
        """Read self._song.<attr> with cast, returning default on common failures.
        Catches only narrow exceptions so genuine bugs still surface."""
        try:
            return cast(getattr(self._song, attr))
        except (AttributeError, TypeError, ValueError, RuntimeError, OverflowError):
            return default

    def _get_session_info(self):
        """Get information about the current session"""
        try:
            result = {
                "tempo": self._song.tempo,
                "signature_numerator": self._song.signature_numerator,
                "signature_denominator": self._song.signature_denominator,
                "track_count": len(self._song.tracks),
                "return_track_count": len(self._song.return_tracks),
                "master_track": {
                    "name": "Master",
                    "volume": self._song.master_track.mixer_device.volume.value,
                    "panning": self._song.master_track.mixer_device.panning.value
                },
                # Read via _safe_song_property so an attribute missing on a
                # given Live version falls back to its default.
                "is_playing":        self._safe_song_property("is_playing",        bool,  False),
                "current_song_time": self._safe_song_property("current_song_time", float, 0.0),
                "song_length":       self._safe_song_property("song_length",       float, 0.0),
                "loop":              self._safe_song_property("loop",              bool,  False),
                "loop_start":        self._safe_song_property("loop_start",        float, 0.0),
                "loop_length":       self._safe_song_property("loop_length",       float, 0.0),
            }
            result.update({
                "root_note": self._safe_song_property("root_note", int, None),
                "scale_name": self._safe_song_property("scale_name", str, None),
                "name": self._safe_song_property("name", str, "Untitled"),
            })
            result["master_track"].update(self._output_meters(self._song.master_track))
            return result
        except Exception as e:
            self.log_message("Error getting session info: " + str(e))
            raise
    
    def _get_track_info(self, track_index):
        """Get information about a track"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            track = self._song.tracks[track_index]
            
            # Get clip slots
            clip_slots = []
            for slot_index, slot in enumerate(track.clip_slots):
                clip_info = None
                if slot.has_clip:
                    clip = slot.clip
                    clip_info = {
                        "name": clip.name,
                        "length": clip.length,
                        "is_playing": clip.is_playing,
                        "is_recording": clip.is_recording
                    }
                
                if clip_info is not None:
                    clip_info.update(self._clip_type_info(clip))

                clip_slots.append({
                    "index": slot_index,
                    "has_clip": slot.has_clip,
                    "clip": clip_info
                })
            
            # Get devices
            devices = []
            for device_index, device in enumerate(track.devices):
                devices.append({
                    "index": device_index,
                    "name": device.name,
                    "class_name": device.class_name,
                    "type": self._get_device_type(device)
                })
            
            result = {
                "index": track_index,
                "name": track.name,
                "is_audio_track": track.has_audio_input,
                "is_midi_track": track.has_midi_input,
                "mute": track.mute,
                "solo": track.solo,
                "arm": self._safe_arm(track),
                "volume": track.mixer_device.volume.value,
                "panning": track.mixer_device.panning.value,
                "clip_slots": clip_slots,
                "devices": devices
            }
            result.update(self._output_meters(track))
            return result
        except Exception as e:
            self.log_message("Error getting track info: " + str(e))
            raise
    
    def _output_meters(self, track):
        """Read Live Track output meters; unsupported/invalid values are null."""
        result = {}
        for name in ("output_meter_left", "output_meter_right", "output_meter_level"):
            try:
                value = float(getattr(track, name))
                if math.isnan(value) or math.isinf(value) or not 0.0 <= value <= 1.0:
                    value = None
            except (AttributeError, RuntimeError, TypeError, ValueError, OverflowError):
                value = None
            result[name] = value
        return result

    def _cmd_get_transport(self, params):
        song = self._song
        result = {"supported_settings": []}
        keys = ("tempo", "signature_numerator", "signature_denominator", "metronome", "overdub", "arrangement_overdub", "groove_amount", "swing_amount", "root_note", "scale_mode")
        for key in keys + ("is_playing", "current_song_time", "loop", "loop_start", "loop_length"):
            try:
                value = getattr(song, key)
                if isinstance(value, (int, float)) and not isinstance(value, bool): finite_number(value, key)
                result[key] = value
                if key in keys: result["supported_settings"].append(key)
            except (AttributeError, RuntimeError, ValueError) as error:
                result[key] = None
                result.setdefault("unavailable", {})[key] = str(error)
        return result

    def _cmd_set_song_settings(self, params):
        bools = {"metronome", "overdub", "arrangement_overdub", "scale_mode"}
        numbers = {"tempo": (20,999), "groove_amount": (0,1.31), "swing_amount": (0,1)}
        integers = {"signature_numerator", "signature_denominator", "root_note"}
        if not params or set(params) - bools - set(numbers) - integers:
            raise ValueError("Unknown or empty song settings; loop/warp and recording writes are not supported here")
        changes = []
        for key, value in params.items():
            try: getattr(self._song, key)
            except (AttributeError, RuntimeError): raise ValueError(key + " is unsupported on this host")
            if key in bools:
                if type(value) is not bool: raise ValueError(key + " must be boolean")
            elif key in numbers:
                value = finite_number(value, key, *numbers[key])
            else:
                value = strict_index(value, key)
                if key == "signature_numerator" and not 1 <= value <= 99: raise ValueError("Numerator must be 1..99")
                if key == "signature_denominator" and value not in (1,2,4,8,16): raise ValueError("Denominator must be 1,2,4,8 or 16")
                if key == "root_note" and value > 11: raise ValueError("root_note must be 0..11")
            changes.append((self._song, key, value))
        return self._transaction(changes, lambda: self._cmd_get_transport({}))

    def _cmd_set_arrangement_loop(self, params):
        """Move the Arrangement's loop brace, and say where it was so it can be put back."""
        if not params or set(params) - {"start", "length", "on"}:
            raise ValueError("Give start, length or on (and nothing else)")
        song = self._song
        if "on" in params and type(params["on"]) is not bool:
            raise ValueError("on must be true or false")
        start = finite_number(params["start"], "start", 0, 1e9) if "start" in params else None
        length = finite_number(params["length"], "length", MIN_ARRANGEMENT_CLIP_LENGTH, 1e9) if "length" in params else None
        if getattr(song, "is_playing", False):
            raise ValueError("Stop playback first: the loop is not moved while Live is playing")
        was = {"loop": bool(song.loop), "loop_start": float(song.loop_start), "loop_length": float(song.loop_length)}
        changes = []
        if start is not None: changes.append((song, "loop_start", start))
        if length is not None: changes.append((song, "loop_length", length))
        if "on" in params: changes.append((song, "loop", params["on"]))
        return self._transaction(changes, lambda: {"loop": bool(song.loop), "loop_start": float(song.loop_start),
                                                   "loop_length": float(song.loop_length), "was": was})

    def _cmd_select_track(self, params):
        """Select a track, as Live's own commands (Freeze Track, Bounce Track in Place) act on the selected one.
        Says which was selected before. With no track given: only reports the selected track."""
        if set(params) - {"track_index", "track_type", "target_id", "expected_track_name", "view"}:
            raise ValueError("Unknown selection field")
        names = {"session": "Session", "arrangement": "Arranger"}
        if "view" in params and params["view"] not in names:
            raise ValueError("view must be session or arrangement")
        view = self._song.view
        def place(track):
            for kind in ("track", "return", "master"):
                for index, found in enumerate(self._track_list(kind)):
                    if same_live_object(found, track):
                        return {"track_type": kind, "track_index": index, "name": str(found.name)}
            return None
        before = place(view.selected_track)
        if "track_index" not in params and "track_type" not in params:
            if before is None:
                raise ValueError("No track is selected")
            track, result = view.selected_track, dict(before)
        else:
            track, kind, index = self._resolve_track(params, False)
            view.selected_track = track
            if not same_live_object(view.selected_track, track):
                raise CommandFailure("not_applied", "Live did not select the track")
            result = {"track_type": kind, "track_index": index, "name": str(track.name), "was": before}
        if "view" in params:
            window = self.application().view
            result["view_was"] = "session" if window.is_view_visible("Session") else "arrangement"
            window.show_view(names[params["view"]])
            window.focus_view(names[params["view"]])
            result["view"] = params["view"]
        result.update(target_id=self._identity_for(track), is_frozen=bool(getattr(track, "is_frozen", False)),
                      can_be_frozen=bool(getattr(track, "can_be_frozen", False)))
        return result

    def _cmd_jump_to_cue(self, params):
        cues = self._song.cue_points
        index = strict_index(params.get("cue_index"), "cue_index", len(cues))
        cue = cues[index]
        self._check_identity(cue, params.get("cue_id"), True)
        return self._set_current_song_time(cue.time)

    def _cmd_stop_all_clips(self, params):
        self._song.stop_all_clips()
        return {"stop_requested": True}

    def _set_current_song_time(self, time_val):
        value = finite_number(time_val, "time", 0, 1e9)
        if self._song.is_playing: raise ValueError("Stop playback before a verified playhead seek")
        return self._transaction([(self._song, "current_song_time", value)],
                                 lambda: {"time": float(self._song.current_song_time)})

    def _set_tempo(self, tempo):
        value = finite_number(tempo, "tempo", 20, 999)
        return self._transaction([(self._song, "tempo", value)], lambda: {"tempo": float(self._song.tempo)})

    def _start_playback(self, from_playhead=False):
        # start_playing() starts at Live's start marker, which a playhead move while stopped does not shift
        song, marker = self._song, None
        if from_playhead and hasattr(song, "start_time"):
            marker = float(song.start_time)
            song.start_time = float(song.current_song_time)
            song.start_playing()
        elif from_playhead: song.continue_playing()
        else: song.start_playing()
        def put_back(failed=None):
            if marker is not None: song.start_time = marker
        def step():
            if not song.is_playing: return _WAIT_FOR_TICK
            put_back()
            return {"is_playing": True} if marker is None else {"is_playing": True, "start_marker": marker}
        return DeferredOperation(step, put_back, max_ticks=20)

    def _stop_playback(self):
        self._song.stop_playing()
        return DeferredOperation(lambda: {"is_playing": False} if not self._song.is_playing else _WAIT_FOR_TICK, max_ticks=20)


    def _cmd_get_tracks_overview(self, params):
        limit = strict_index(params.get("limit", 128), "limit")
        if not 1 <= limit <= 128: raise ValueError("limit must be 1..128")
        tracks = self._song.tracks
        result = []
        for i, track in enumerate(tracks[:limit]):
            slots = track.clip_slots
            result.append(self._target_record(track, track_index=i,
                type="audio" if track.has_audio_input else "midi" if track.has_midi_input else "other",
                clips=sum(1 for slot in slots[:128] if slot.has_clip), clips_truncated=len(slots)>128,
                devices=len(track.devices), mute=bool(track.mute), solo=bool(track.solo), arm=self._safe_arm(track)))
        return {"tempo": float(self._song.tempo), "track_count": len(tracks), "tracks": result, "truncated": len(tracks)>limit}

    def _cmd_check_arrangement_sync(self, params):
        bar = finite_number(params.get("bar_beats", 4.0), "bar_beats", .001, 128)
        tracks = self._song.tracks
        state = {"bar_beats": bar, "tracks_with_clips": 0, "total_clips": 0, "off_grid": 0, "overlaps": 0, "gaps": 0,
                 "problems": [], "truncated": len(tracks)>128, "unavailable_tracks": []}
        iterator = iter(enumerate(tracks[:128]))
        deadline = _command_clock() + 5.0
        def finish():
            state["in_sync"] = None if state["truncated"] or state["unavailable_tracks"] else state["off_grid"] == 0 and state["overlaps"] == 0
            return state
        def step():
            if _command_clock() >= deadline:
                state["truncated"] = True; return finish()
            try: index, track = next(iterator)
            except StopIteration: return finish()
            try: collection = track.arrangement_clips
            except (AttributeError, RuntimeError):
                state["unavailable_tracks"].append(index); return _WAIT_FOR_TICK
            remaining = 1024 - state["total_clips"]
            if remaining <= 0:
                state["truncated"] = True; return finish()
            limit = min(128, remaining)
            if len(collection)>limit: state["truncated"] = True
            clips = sorted(collection[:limit], key=lambda clip: clip.start_time)
            if clips: state["tracks_with_clips"] += 1
            previous_end = None
            for clip in clips:
                start = finite_number(clip.start_time, "clip start")
                end = finite_number(clip.end_time, "clip end", start)
                state["total_clips"] += 1
                if abs(start/bar - round(start/bar)) > 1e-4:
                    state["off_grid"] += 1
                    if len(state["problems"])<20: state["problems"].append({"track_index":index,"clip":str(clip.name)[:256],"issue":"off_grid","start":start})
                if previous_end is not None:
                    delta=start-previous_end
                    if delta>1e-4: state["gaps"]+=1
                    elif delta < -1e-4:
                        state["overlaps"]+=1
                        if len(state["problems"])<20: state["problems"].append({"track_index":index,"clip":str(clip.name)[:256],"issue":"overlap","start":start})
                previous_end = end if previous_end is None else max(previous_end,end)
            return _WAIT_FOR_TICK
        return DeferredOperation(step, max_ticks=130)


    def _cmd_search_browser(self, params):
        query = params.get("query")
        if not isinstance(query, str) or not query.strip() or len(query) > 256: raise ValueError("query must be 1..256 characters")
        max_results = strict_index(params.get("max_results", 20), "max_results")
        max_nodes = strict_index(params.get("max_nodes", 1500), "max_nodes")
        max_depth = strict_index(params.get("max_depth", 12), "max_depth")
        max_ms = finite_number(params.get("max_ms", 2000), "max_ms", 10, 5000)
        if not 1 <= max_results <= 100 or not 1 <= max_nodes <= 1500 or max_depth > 12: raise ValueError("Browser search limit out of range")
        categories = ("instruments", "sounds", "drums", "audio_effects", "midi_effects", "plugins", "packs", "samples", "max_for_live", "user_library")
        category = params.get("category")
        if category is not None and category not in categories: raise ValueError("Unknown browser category")
        browser = self.application().browser
        roots, unavailable = [], []
        for name in ((category,) if category else categories):
            try: roots.append((getattr(browser, name), name, 0))
            except (AttributeError, RuntimeError): unavailable.append(name)
        stack = [iter(roots)]
        state = {"visited": 0, "results": [], "truncated": False, "reason": None}
        deadline = _command_clock() + max_ms / 1000.0
        def result(reason=None):
            return {"results": state["results"], "visited": state["visited"], "truncated": state["truncated"] or reason is not None,
                    "reason": reason or state["reason"], "unavailable_categories": unavailable}
        def step():
            tick_deadline = _command_clock() + .005
            for _ in range(32):
                if _command_clock() >= deadline: return result("time_limit")
                if _command_clock() >= tick_deadline: return _WAIT_FOR_TICK
                if state["visited"] >= max_nodes: return result("node_limit")
                if len(state["results"]) >= max_results: return result("result_limit")
                if not stack: return result()
                try: item, path, depth = next(stack[-1])
                except StopIteration:
                    stack.pop(); continue
                state["visited"] += 1
                try:
                    name = str(item.name)
                    if query.lower() in name.lower():
                        state["results"].append({"name": name[:256], "path": path[:1024], "uri": str(getattr(item, "uri", ""))[:2048], "is_loadable": bool(getattr(item, "is_loadable", False))})
                    if depth >= max_depth:
                        state["truncated"] = True; state["reason"] = "depth_limit"
                    else:
                        # Capture parent path/depth now; do not close over mutable loop variables.
                        def children(source, parent_path, parent_depth):
                            for child in source:
                                yield child, parent_path + "/" + str(child.name)[:256], parent_depth + 1
                        stack.append(iter(children(getattr(item, "children", ()), path, depth)))
                except (AttributeError, RuntimeError):
                    state["truncated"] = True; state["reason"] = "unavailable_node"
            return _WAIT_FOR_TICK
        return DeferredOperation(step, max_ticks=100)


    def _cmd_find_plugins(self, params):
        if set(params) - {"names"}: raise ValueError("Unknown find_plugins field")
        names = params.get("names")
        if (not isinstance(names, list) or not 1 <= len(names) <= 64
                or any(not isinstance(name, str) or not name.strip() or len(name) > 128 for name in names)):
            raise ValueError("names must be a list of 1 to 64 plugin names")
        def key(text):
            text = re.sub(r"\.(vst3|vst|dll|component|clap|aupreset)$", "", text.strip().lower())
            return re.sub(r"[\s_\-]+", "", text)
        wanted = [key(name) for name in names]
        matches = [[] for _ in names]
        similar = [[] for _ in names]
        try:
            root = self.application().browser.plugins
        except (AttributeError, RuntimeError):
            raise ValueError("The plugin browser is unavailable on this host")
        def children(source, parent_path):
            for child in source:
                yield child, parent_path + "/" + str(child.name)[:256]
        stack = [children(getattr(root, "children", ()), "plugins")]
        state = {"visited": 0}
        deadline = _command_clock() + 8.0
        def result(reason=None):
            absent = [name for name, found in zip(names, matches) if not found]
            out = {"plugins": [dict({"name": name, "found": bool(found), "matches": found},
                                    **({} if found else {"similar": near}))
                               for name, found, near in zip(names, matches, similar)],
                   "complete": reason is None, "reason": reason, "visited": state["visited"],
                   # Not finding a name proves it is absent only if the whole list was read.
                   "missing": absent if reason is None else []}
            if reason is not None:
                out["not_found_so_far"] = absent
            return out
        def step():
            tick_deadline = _command_clock() + .005
            for _ in range(64):
                if _command_clock() >= deadline: return result("time_limit")
                if _command_clock() >= tick_deadline: return _WAIT_FOR_TICK
                if state["visited"] >= 5000: return result("node_limit")
                if not stack: return result()
                try: item, path = next(stack[-1])
                except StopIteration:
                    stack.pop(); continue
                state["visited"] += 1
                try:
                    if getattr(item, "is_loadable", False):
                        found = key(str(item.name))
                        for position, name in enumerate(wanted):
                            if name == found and len(matches[position]) < 8:
                                matches[position].append({"name": str(item.name)[:256], "path": path[:1024],
                                                          "uri": str(getattr(item, "uri", ""))[:2048]})
                            elif (min(len(name), len(found)) >= 3 and (name in found or found in name)
                                    and len(similar[position]) < 5 and str(item.name)[:256] not in similar[position]):
                                # A hint only: the caller decides whether it is the same plugin.
                                similar[position].append(str(item.name)[:256])
                    elif len(stack) < 8:
                        stack.append(children(getattr(item, "children", ()), path))
                except (AttributeError, RuntimeError):
                    pass
            return _WAIT_FOR_TICK
        return DeferredOperation(step, max_ticks=2000)

    def _addressed_clip(self, params, writing=False):
        track, kind, index = self._resolve_track(params, writing)
        if kind != "track": raise ValueError("Clips require a regular track")
        location = params.get("location")
        if location not in ("session", "arrangement"):
            raise ValueError("An explicit location (session or arrangement) is required")
        clip_index = strict_index(params.get("clip_index"), "clip_index")
        if location == "session":
            slots = track.clip_slots
            slot = slots[strict_index(clip_index, "clip_index", len(slots))]
            if not slot.has_clip: raise ValueError("Session slot is empty")
            clip = slot.clip
        else:
            try: clips = track.arrangement_clips
            except (AttributeError, RuntimeError): raise ValueError("Arrangement addressing is unsupported on this host")
            clip = clips[strict_index(clip_index, "clip_index", len(clips))]
        self._check_identity(clip, params.get("clip_id"), writing)
        if not getattr(clip, "is_midi_clip", False): raise ValueError("Clip is not MIDI")
        self._checked_midi_clip_type_for_write(clip)
        return clip

    def _bounded_native_notes(self, clip):
        method = getattr(clip, "get_all_notes_extended", None)
        if not callable(method): raise ValueError("Stable note IDs are unsupported on this host")
        notes = method()
        if len(notes) > 10000: raise ValueError("Clip exceeds 10000-note limit")
        return notes

    def _native_note_dict(self, note):
        result = {"note_id": int(note.note_id)}
        for field in ("pitch", "start_time", "duration", "velocity", "mute", "probability", "velocity_deviation", "release_velocity"):
            if hasattr(note, field): result[field] = getattr(note, field)
        return result

    def _note_scope(self, params):
        """None for a whole-clip read; else the validated pitch and time range."""
        if not any(key in params for key in ("from_time", "time_span", "from_pitch", "pitch_span")):
            return None
        from_pitch = params.get("from_pitch", 0)
        if isinstance(from_pitch, bool) or not isinstance(from_pitch, int) or not 0 <= from_pitch <= 127:
            raise ValueError("from_pitch must be an integer 0..127")
        pitch_span = params.get("pitch_span", 128 - from_pitch)
        if isinstance(pitch_span, bool) or not isinstance(pitch_span, int) or not 1 <= pitch_span <= 128 - from_pitch:
            raise ValueError("pitch_span must be an integer of at least 1 that stays within pitch 127")
        scope = {"from_pitch": from_pitch, "pitch_span": pitch_span, "from_time": None, "time_span": None}
        if "from_time" in params:
            scope["from_time"] = finite_number(params["from_time"], "from_time", -1e6, 1e6)
        if "time_span" in params:
            scope["time_span"] = finite_number(params["time_span"], "time_span", 0, 2e6)
            if scope["time_span"] <= 0:
                raise ValueError("time_span must be greater than 0")
        return scope

    def _cmd_get_notes(self, params):
        scope = self._note_scope(params)
        clip = self._addressed_clip(params)
        if scope is None:
            notes = self._bounded_native_notes(clip)
        else:
            method = getattr(clip, "get_notes_extended", None)
            if not callable(method): raise ValueError("Ranged note reads are unsupported on this host")
            start = -1e6 if scope["from_time"] is None else scope["from_time"]
            span = 2e6 if scope["time_span"] is None else scope["time_span"]
            notes = method(scope["from_pitch"], scope["pitch_span"], start, span)
            if len(notes) > 10000: raise ValueError("Range exceeds 10000-note limit")
        record = self._target_record(clip, location=params["location"], clip_index=params["clip_index"],
                                     notes=[self._native_note_dict(n) for n in notes], count=len(notes))
        if scope is not None:
            record["scope"] = scope
        return record

    def _cmd_modify_notes(self, params):
        edits = params.get("notes")
        if not isinstance(edits, list) or not 1 <= len(edits) <= 10000:
            raise ValueError("notes must contain 1..10000 ID-addressed edits")
        clip = self._addressed_clip(params, True)
        apply = getattr(clip, "apply_note_modifications", None)
        if not callable(apply): raise ValueError("ID-preserving note modifications are unsupported")
        native = self._bounded_native_notes(clip)
        by_id = {int(note.note_id): note for note in native}
        if len(by_id) != len(native): raise ValueError("Host returned duplicate note IDs")
        before, requested, seen = {}, {}, set()
        fields = set(NOTE_DEFAULTS) | {"pitch"}
        for edit in edits:
            if not isinstance(edit, dict): raise ValueError("Each note edit must be an object")
            nid = strict_index(edit.get("note_id"), "note_id")
            if nid in seen or nid not in by_id: raise ValueError("Duplicate or stale note_id")
            seen.add(nid)
            if set(edit) - fields - {"note_id"}: raise ValueError("Unknown note field")
            note = by_id[nid]
            original = self._native_note_dict(note)
            merged = dict(original); merged.update(edit)
            normalized = normalize_note_specs([merged])[0]
            updates = {key: normalized[key] for key in edit if key != "note_id"}
            if not updates: raise ValueError("Note edit has no changed fields")
            if any(not hasattr(note, key) for key in updates): raise ValueError("Requested note field is unsupported")
            before[nid] = {key: original[key] for key in updates}
            requested[nid] = updates
        def write_values(vector, values):
            mapping = {int(n.note_id): n for n in vector}
            if any(nid not in mapping for nid in values): raise ValueError("Note ID disappeared before restore")
            for nid, updates in values.items():
                for key, value in updates.items(): setattr(mapping[nid], key, value)
            apply(vector)
        state = {"error": None, "restoring": False}
        try: write_values(native, requested)
        except Exception as error: state["error"] = error
        def verify(values):
            current = {int(n.note_id): n for n in self._bounded_native_notes(clip)}
            for nid, updates in values.items():
                if nid not in current: raise ValueError("Note ID disappeared")
                for key, value in updates.items():
                    if not values_equal(getattr(current[nid], key), value): raise ValueError("Note readback mismatch")
        def cleanup(failed):
            if failed and not state["restoring"]:
                write_values(self._bounded_native_notes(clip), before)
        def step():
            if state["restoring"]:
                try:
                    verify(before)
                except Exception as error:
                    raise CommandFailure("note_mutation_failed", str(state["error"]), {"rollback_complete": False, "rollback_error": str(error)})
                raise CommandFailure("note_mutation_failed", str(state["error"]), {"rollback_complete": True})
            try:
                if state["error"]: raise state["error"]
                verify(requested)
                return {"modified_ids": sorted(requested), "location": params["location"], "clip_id": self._identity_for(clip)}
            except Exception as error:
                state["error"] = error; state["restoring"] = True
                try: write_values(self._bounded_native_notes(clip), before)
                except Exception as restore_error:
                    raise CommandFailure("note_mutation_failed", str(error), {"rollback_complete": False, "rollback_error": str(restore_error)})
                return _WAIT_FOR_TICK
        return DeferredOperation(step, cleanup, max_ticks=4)


    def _resolve_device(self, params, writing=False):
        track, kind, index = self._resolve_track(params, writing)
        path = params.get("device_path", [params.get("device_index", 0)])
        if not isinstance(path, list) or not path or len(path) > 9 or len(path) % 2 == 0:
            raise ValueError("device_path must be an odd-length list of device/chain indices, at most 9")
        parent = track
        device = None
        for offset, value in enumerate(path):
            if offset % 2 == 0:
                devices = parent.devices
                device = devices[strict_index(value, "device_index", len(devices))]
            else:
                if not getattr(device, "can_have_chains", False): raise ValueError("Device has no chains")
                chains = device.chains
                parent = chains[strict_index(value, "chain_index", len(chains))]
        self._check_identity(device, params.get("device_id"), writing)
        expected = params.get("expected_class")
        if expected is not None and device.class_name != expected:
            raise CommandFailure("stale_target", "Device class changed")
        return track, device, path

    def _device_record(self, device, path, budget, depth=0):
        if budget[0] <= 0: return {"truncated": True}
        budget[0] -= 1
        result = self._target_record(device, device_path=path, class_name=str(device.class_name))
        parameters = device.parameters
        result["parameters"] = [dict(self._parameter_report(p), parameter_index=i, name=str(p.name),
            parameter_id=self._identity_for(p), is_enabled=bool(getattr(p, "is_enabled", True))) for i, p in enumerate(parameters[:128])]
        result["parameters_truncated"] = len(parameters) > 128
        result["can_have_chains"] = bool(getattr(device, "can_have_chains", False))
        if result["can_have_chains"]:
            chains = device.chains
            result["chains"] = []
            if depth < 4:
                for ci, chain in enumerate(chains[:32]):
                    if budget[0] <= 0: break
                    children = []
                    for di, child in enumerate(chain.devices[:128]):
                        if budget[0] <= 0: break
                        children.append(self._device_record(child, path + [ci, di], budget, depth + 1))
                    result["chains"].append(self._target_record(chain, chain_index=ci, devices=children))
            result["chains_truncated"] = len(chains) > len(result["chains"]) or budget[0] <= 0
        return result

    def _cmd_get_device_chain(self, params):
        track, kind, index = self._resolve_track(params)
        budget = [128]
        devices = []
        for i, device in enumerate(track.devices[:128]):
            if budget[0] <= 0: break
            devices.append(self._device_record(device, [i], budget))
        return self._target_record(track, track_index=index, track_type=kind, devices=devices,
                                   truncated=budget[0] <= 0 or len(track.devices) > len(devices))

    def _parse_display(self, text):
        if not isinstance(text, str): raise ValueError("Display value must include explicit units")
        ratio = re.fullmatch(r"\s*(inf|(?:\d+(?:\.\d+)?|\.\d+))\s*:\s*1\s*", text, re.I)   # a compressor's "4.00 : 1", "inf : 1" at the top
        if ratio: return float(ratio.group(1)), "ratio"
        match = re.fullmatch(r"\s*([-+]?(?:\d+(?:\.\d+)?|\.\d+))\s*(Hz|kHz|ms|s|dB|%|)\s*", text, re.I)
        if not match: raise ValueError("Unsupported or ambiguous display unit")
        number = finite_number(float(match.group(1)), "display")
        unit = match.group(2).lower()
        scale, canonical = {"khz": (1000, "hz"), "ms": (.001, "s")}.get(unit, (1, unit))
        return number * scale, canonical

    def _value_for_display(self, param, wanted):
        if getattr(param, "is_quantized", False):
            items = list(param.value_items)
            matches = [i for i, item in enumerate(items) if str(item) == wanted]
            if len(matches) != 1: raise ValueError("Quantized display value is missing or ambiguous")
            return finite_number(param.min + matches[0], "parameter", param.min, param.max)
        target, unit = self._parse_display(wanted)
        def read(value):
            number, found_unit = self._parse_display(str(param.str_for_value(value)))
            if found_unit != unit: raise ValueError("Display units do not match")
            return number
        low, high = float(param.min), float(param.max)
        samples = [read(low + (high - low) * i / 32.0) for i in range(33)]
        increasing = samples[-1] > samples[0]
        if samples[-1] == samples[0] or any((b < a if increasing else b > a) for a, b in zip(samples, samples[1:])):
            raise ValueError("Nonmonotonic or ambiguous display mapping")
        if not min(samples) <= target <= max(samples): raise ValueError("Display value outside supported range")
        # A display is rounded ("55 %"), so a run of values shares one reading.
        # Find both ends of the run and take its middle: the end itself sits
        # where the reading flips and may read as the neighbour.
        def edge(inclusive):
            lo, hi = low, high
            for _ in range(48):
                middle = (lo + hi) / 2
                reading = read(middle)
                if ((reading <= target) if inclusive == increasing else (reading < target)) == increasing: lo = middle
                else: hi = middle
            return (lo + hi) / 2
        first, last = sorted((edge(False), edge(True)))
        value = (first + last) / 2
        # Some knobs are stepped without saying so (Glue Compressor's Ratio):
        # Live snaps them to whole numbers, so where the run holds one, take it.
        whole = round(value)
        if first - 1e-6 <= whole <= last + 1e-6:
            value = min(max(float(whole), float(param.min)), float(param.max))
        if abs(read(value) - target) > max(1e-6, abs(target) * .001):
            raise ValueError("Display value cannot be resolved without ambiguity")
        return value

    def _cmd_set_device_parameter_value(self, params):
        if set(params) - {"track_index", "track_type", "target_id", "expected_track_name", "device_path", "device_index", "device_id", "expected_class", "parameter_index", "parameter_id", "value", "display_value"}:
            raise ValueError("Unknown device edit field")
        track, device, path = self._resolve_device(params, True)
        parameters = device.parameters
        index = strict_index(params.get("parameter_index"), "parameter_index", len(parameters))
        parameter = parameters[index]
        self._check_identity(parameter, params.get("parameter_id"), True)
        if not getattr(parameter, "is_enabled", True): raise ValueError("Parameter is disabled")
        if ("value" in params) == ("display_value" in params): raise ValueError("Give exactly one of value or display_value")
        value = (finite_number(params["value"], "parameter", parameter.min, parameter.max) if "value" in params
                 else self._automation_display_value(parameter, params["display_value"]))
        if getattr(parameter, "is_quantized", False) and value != int(value): raise ValueError("Quantized value must be an integer")
        return self._transaction([(parameter, "value", value)], lambda: self._parameter_report(parameter))

    def _cmd_get_rack(self, params):
        _, rack, path = self._resolve_device(params)
        if not getattr(rack, "can_have_chains", False): raise ValueError("Selected device is not a rack")
        return self._device_record(rack, path, [128])

    def _cmd_set_rack_chain(self, params):
        if set(params) - {"track_index", "track_type", "target_id", "expected_track_name", "device_path", "device_index", "device_id", "expected_class", "chain_index", "chain_id", "mute", "solo", "volume", "panning"}:
            raise ValueError("Unknown device edit field")
        _, rack, path = self._resolve_device(params, True)
        if not getattr(rack, "can_have_chains", False): raise ValueError("Selected device is not a rack")
        index = strict_index(params.get("chain_index"), "chain_index", len(rack.chains))
        chain = rack.chains[index]
        self._check_identity(chain, params.get("chain_id"), True)
        changes = []
        for key in ("mute", "solo"):
            if key in params:
                if type(params[key]) is not bool: raise ValueError(key + " must be boolean")
                changes.append((chain, key, params[key]))
        for key in ("volume", "panning"):
            if key in params:
                p = getattr(chain.mixer_device, key)
                changes.append((p, "value", finite_number(params[key], key, p.min, p.max)))
        if not changes: raise ValueError("No rack chain change requested")
        return self._transaction(changes, lambda: self._target_record(chain, chain_index=index))

    def _cmd_get_simpler(self, params):
        _, dev, path = self._resolve_device(params)
        if getattr(dev, "class_name", "") != "OriginalSimpler": raise ValueError("Selected device is not Simpler")
        out = self._target_record(dev, device_path=path)
        for key in ("voices", "retrigger", "playback_mode"):
            try: out[key] = getattr(dev, key)
            except (AttributeError, RuntimeError): out[key] = None
        sample = getattr(dev, "sample", None)
        out["sample"] = None if sample is None else {"length": int(sample.length), "sample_rate": int(sample.sample_rate)}
        if sample is not None:
            try: out["sample"]["file_path"] = str(sample.file_path)
            except (AttributeError, RuntimeError): out["sample"]["file_path"] = None
        return out

    def _cmd_edit_simpler(self, params):
        _, dev, path = self._resolve_device(params, True)
        if getattr(dev, "class_name", "") != "OriginalSimpler": raise ValueError("Selected device is not Simpler")
        selector_keys = {"track_index", "track_type", "target_id", "device_path", "device_index", "device_id", "expected_class"}
        selector_keys = selector_keys | {"expected_track_name"}
        if set(params) - selector_keys - {"voices", "retrigger", "playback_mode", "sample_path"}: raise ValueError("Unsupported Simpler edit; warp editing is deferred")
        sample_path = self._existing_file(params["sample_path"], "sample_path") if "sample_path" in params else None
        if sample_path is not None and not callable(getattr(dev, "replace_sample", None)):
            raise ValueError("Replacing a Simpler sample is unsupported on this host")
        changes = []
        for key, low, high in (("voices", 1, 32), ("playback_mode", 0, 2)):
            if key in params:
                value = strict_index(params[key], key)
                if not low <= value <= high: raise ValueError(key + " out of range")
                getattr(dev, key)
                changes.append((dev, key, value))
        if "retrigger" in params:
            if type(params["retrigger"]) is not bool: raise ValueError("retrigger must be boolean")
            changes.append((dev, "retrigger", params["retrigger"]))
        if not changes and sample_path is None: raise ValueError("No Simpler change requested")
        read = dict((key, value) for key, value in params.items() if key in selector_keys)
        if sample_path is not None:
            preflight_changes(changes)
            dev.replace_sample(sample_path)
            if not changes:
                return DeferredOperation(lambda: self._cmd_get_simpler(read))
        return self._transaction(changes, lambda: self._cmd_get_simpler(read))


    def _cmd_fire_scene(self, params):
        if set(params) - {"scene_index", "scene_id"}:
            raise ValueError("Unknown fire_scene field")
        scene, index = self._resolve_scene(params)
        scene.fire()
        # Launch is quantized, so this is a request and not proof of playback.
        return self._target_record(scene, scene_index=index, fire_requested=True)

    def _history_step(self, verb, params):
        if params:
            raise ValueError(verb + " takes no fields")
        song = self._song
        if not getattr(song, "can_" + verb):
            raise ValueError("Nothing to " + verb)
        getattr(song, verb)()
        return DeferredOperation(lambda: {
            verb + "_requested": True, "can_undo": bool(song.can_undo), "can_redo": bool(song.can_redo)})

    def _cmd_undo(self, params):
        return self._history_step("undo", params)

    def _cmd_redo(self, params):
        return self._history_step("redo", params)

    def _device_holder(self, track, path):
        """The track or rack chain that directly owns the device at path."""
        holder = track
        for offset in range(0, len(path) - 1, 2):
            holder = holder.devices[path[offset]].chains[path[offset + 1]]
        return holder

    def _sibling_devices(self, holder, path):
        return [self._target_record(d, device_path=path[:-1] + [i], class_name=str(d.class_name))
                for i, d in enumerate(list(holder.devices)[:128])]

    def _cmd_delete_device(self, params):
        if set(params) - DEVICE_SELECTOR_FIELDS:
            raise ValueError("Unknown device edit field")
        track, device, path = self._resolve_device(params, True)
        holder = self._device_holder(track, path)
        holder.delete_device(path[-1])
        def deleted():
            if any(same_live_object(device, current) for current in holder.devices):
                raise CommandFailure("delete_unverified", "Device deletion not observed; do not automatically retry")
            return {"deleted": True, "devices": self._sibling_devices(holder, path)}
        return DeferredOperation(deleted)

    def _cmd_move_device(self, params):
        if set(params) - DEVICE_SELECTOR_FIELDS - {"destination_index"}:
            raise ValueError("Unknown device edit field")
        track, device, path = self._resolve_device(params, True)
        holder = self._device_holder(track, path)
        wanted = strict_index(params.get("destination_index"), "destination_index", len(holder.devices))
        current = path[-1]
        if wanted != current:
            # Live inserts before the given position, counted with the device
            # still in its old place, so a move towards the end is one further.
            self._song.move_device(device, holder, wanted if wanted < current else wanted + 1)
        def report():
            found = [i for i, d in enumerate(holder.devices) if same_live_object(d, device)]
            if len(found) != 1:
                raise CommandFailure("move_unverified", "Moved device not found in its chain; read the chain before retrying")
            return self._target_record(
                device, device_path=path[:-1] + [found[0]], requested_index=wanted,
                moved_to_requested_index=found[0] == wanted, devices=self._sibling_devices(holder, path))
        return DeferredOperation(report)

    def _color_record(self, track, kind, index):
        return self._target_record(track, track_type=kind, track_index=index,
                                   color="#%06x" % int(track.color), color_index=int(track.color_index))

    def _cmd_set_track_color(self, params):
        if set(params) - {"track_index", "track_type", "target_id", "expected_track_name", "color", "color_index"}:
            raise ValueError("Unknown colour field")
        track, kind, index = self._resolve_track(params, True)
        if ("color" in params) == ("color_index" in params):
            raise ValueError("Give exactly one of color or color_index")
        try:
            self._color_record(track, kind, index)
        except (AttributeError, RuntimeError, TypeError):
            raise ValueError("This track has no colour on this host")
        if "color_index" in params:
            value = params["color_index"]
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 69:
                raise ValueError("color_index must be an integer 0..69")
            return self._transaction([(track, "color_index", value)], lambda: self._color_record(track, kind, index))
        text = params["color"]
        if not isinstance(text, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", text):
            raise ValueError("color must be a '#RRGGBB' string")
        requested = text.lower()
        track.color = int(requested[1:], 16)
        def report():
            # Live keeps the nearest colour of its palette, not the RGB sent.
            record = self._color_record(track, kind, index)
            record.update(requested_color=requested, snapped_to_palette=record["color"] != requested)
            return record
        return DeferredOperation(report)

    def _cmd_capture_midi(self, params):
        if set(params) - {"destination"}:
            raise ValueError("Unknown capture_midi field")
        destination = params.get("destination", "auto")
        if not isinstance(destination, str) or destination not in CAPTURE_DESTINATIONS:
            raise ValueError("destination must be auto, session or arrangement")
        song = self._song
        if not getattr(song, "can_capture_midi", False):
            raise ValueError("Nothing to capture: Live has no recently played MIDI from an armed or monitored track")
        def arrangement_count(track):
            try:
                return len(track.arrangement_clips)
            except (AttributeError, RuntimeError):
                return 0
        tracks = list(song.tracks)[:128]
        before = [([slot.clip if slot.has_clip else None for slot in list(track.clip_slots)[:256]],
                   arrangement_count(track)) for track in tracks]
        song.capture_midi(CAPTURE_DESTINATIONS[destination])
        def step():
            session, arrangement = [], []
            for track_index, (track, (clips, count)) in enumerate(zip(tracks, before)):
                for clip_index, (slot, old) in enumerate(zip(track.clip_slots, clips)):
                    if slot.has_clip and (old is None or not same_live_object(slot.clip, old)):
                        session.append(self._target_record(slot.clip, track_index=track_index, clip_index=clip_index))
                added = arrangement_count(track) - count
                if added > 0:
                    arrangement.append({"track_index": track_index, "count": added})
            if not session and not arrangement:
                return _WAIT_FOR_TICK
            result = {"captured": True, "destination": destination,
                      "new_session_clips": session, "new_arrangement_clips": arrangement}
            try:
                # Capturing into an empty set also sets the tempo.
                result["tempo"] = finite_number(song.tempo, "tempo")
            except (AttributeError, RuntimeError, ValueError):
                result["tempo"] = None
            return result
        return DeferredOperation(step, max_ticks=20)

    def _safety_category(self, command, params):
        """The policy category when it depends on the parameters; else None."""
        if command == "write_automation":
            return "delete" if params.get("action") == "clear" else None
        if command == "edit_device":
            return "structure" if params.get("action") in ("insert", "duplicate") else "edit"
        if command == "edit_rack":
            action = params.get("action")
            return ("delete" if action == "delete_variation" else
                    "structure" if action in ("insert_chain", "add_macro", "store_variation") else "edit")
        action = params.get("action") if command in ("edit_structure", "edit_arrangement_clip") else None
        if not isinstance(action, str):
            return None
        if command == "edit_arrangement_clip":
            return "delete" if action == "delete" else "structure" if action in ("create", "create_audio") else "edit"
        return ("delete" if action.startswith("delete_") else
                "structure" if action.startswith(("create_", "duplicate_")) else "edit")

    # ── Arrangement clips ────────────────────────────────────────────────────
    # Seen on Live 12.4: start_time and end_time are read-only; an unlooped
    # clip's length follows loop_start/loop_end; a clip placed over another
    # overwrites it. So a clip is moved by copying it and deleting the
    # original, by way of free space past the end of the track, and nothing
    # here ever places a clip on top of another one.

    def _arrangement_clips(self, track):
        try:
            return list(track.arrangement_clips)
        except (AttributeError, RuntimeError):
            raise ValueError("Arrangement clips are unsupported on this host")

    def _arrangement_record(self, track, track_index, clip, **extra):
        index = next((i for i, current in enumerate(self._arrangement_clips(track))
                      if same_live_object(current, clip)), None)
        if index is None:
            raise CommandFailure("stale_target", "The clip is no longer on the track; read the arrangement clips again")
        start, end = float(clip.start_time), float(clip.end_time)
        return self._target_record(clip, track_index=track_index, clip_index=index, start_time=start, end_time=end,
                                   length=end - start, looping=bool(getattr(clip, "looping", False)),
                                   is_midi_clip=bool(getattr(clip, "is_midi_clip", False)), **extra)

    def _arrangement_require_free(self, track, start, end, ignore=()):
        blockers = [clip for clip in self._arrangement_clips(track)
                    if not any(same_live_object(clip, own) for own in ignore)
                    and clip.start_time < end - ARRANGEMENT_EPSILON and start < clip.end_time - ARRANGEMENT_EPSILON]
        if blockers:
            raise CommandFailure(
                "would_overwrite",
                "Beats %g to %g are not free on this track; Live would overwrite what is there. Move, trim or delete first: %s"
                % (start, end, ", ".join("'%s' %g-%g" % (c.name, c.start_time, c.end_time) for c in blockers[:8])),
                {"clips": [{"name": str(c.name), "start_time": float(c.start_time), "end_time": float(c.end_time)}
                           for c in blockers[:32]]})

    def _arrangement_copy(self, track, clip, start):
        return self._create_owned(lambda: self._arrangement_clips(track),
                                  lambda: track.duplicate_clip_to_arrangement(clip, float(start)), track.delete_clip)

    def _arrangement_parking(self, track, beyond):
        """A beat past everything on the track, where a temporary copy overwrites nothing."""
        last = max([float(clip.end_time) for clip in self._arrangement_clips(track)] + [float(beyond)])
        return float(math.ceil(last / 4.0) * 4 + 16)

    def _arrangement_rebuild(self, track, clip, start, loop_start, loop_end):
        """Replace clip by a copy at start that plays loop_start..loop_end of its content."""
        parked = self._arrangement_copy(track, clip, self._arrangement_parking(track, start + loop_end - loop_start))
        try:
            self._set_loop_points(parked, loop_start, loop_end)
        except Exception as error:
            track.delete_clip(parked)
            raise CommandFailure("mutation_failed", str(error), {"rollback_complete": True})
        home = float(clip.start_time)
        track.delete_clip(clip)
        try:
            placed = self._arrangement_copy(track, parked, start)
        except Exception as error:
            # The original is gone; the parked copy is all that is left of it.
            raise CommandFailure(
                "mutation_failed", "Could not place the clip at beat %g: %s. It was at beat %g and is now parked at beat %g; undo to put it back."
                % (start, error, home, parked.start_time), {"rollback_complete": False, "parked_at": float(parked.start_time)})
        track.delete_clip(parked)
        return placed

    def _set_loop_points(self, clip, loop_start, loop_end):
        # Never let the start pass the end on the way.
        if loop_end > clip.loop_start:
            clip.loop_end = float(loop_end)
            clip.loop_start = float(loop_start)
        else:
            clip.loop_start = float(loop_start)
            clip.loop_end = float(loop_end)

    def _add_note_specs(self, clip, specs):
        try:
            import Live
            specs = tuple(Live.Clip.MidiNoteSpecification(**spec) for spec in specs)
        except ImportError:
            specs = tuple(specs)
        clip.add_new_notes(specs)

    def _cmd_edit_arrangement_clip(self, params):
        # Seen on Live 12.4: copying a clip into the arrangement takes the
        # playhead with it. Put it back, unless the song is playing.
        song = self._song
        if getattr(song, "is_playing", False):
            return self._edit_arrangement_clip(params)
        home = self._playhead_home()
        result = self._keeping_playhead(lambda: self._edit_arrangement_clip(params))
        # Seen on Live 12.4.1: creating a clip moves the playhead to the
        # clip's start a moment after the call returns, undoing the line
        # above. So the answer waits two ticks and puts it back again.
        state = {"ticks": 0}
        def settle():
            if not getattr(song, "is_playing", False) and abs(float(song.current_song_time) - home) > 1e-3:
                moved_to = float(song.current_song_time)
                song.current_song_time = home
                self._playhead_return = (home, moved_to, _command_clock())
        def step():
            state["ticks"] += 1
            settle()
            return result if state["ticks"] >= 2 else _WAIT_FOR_TICK
        return DeferredOperation(step, lambda failed: settle(), max_ticks=4)

    def _playhead_home(self):
        """Where the playhead is to be put back to. A write to it shows a tick
        later, so right after a command that put it back it still reads that
        command's last position; the place it is returning to is the answer."""
        now = float(self._song.current_song_time)
        returning = getattr(self, "_playhead_return", None)
        if (returning is not None and abs(now - returning[1]) < 1e-3
                and _command_clock() - returning[2] <= CHANGE_ECHO_WINDOW):
            return returning[0]
        return now

    def _keeping_playhead(self, work):
        song = self._song
        playhead = None if getattr(song, "is_playing", False) else getattr(song, "current_song_time", None)
        returning = getattr(self, "_playhead_return", None)
        if (playhead is not None and returning is not None and abs(playhead - returning[1]) < 1e-3
                and _command_clock() - returning[2] <= CHANGE_ECHO_WINDOW):
            playhead = returning[0]
        try:
            return work()
        finally:
            if playhead is not None and not getattr(song, "is_playing", False):
                moved_to = float(song.current_song_time)
                song.current_song_time = float(playhead)
                self._playhead_return = (float(playhead), moved_to, _command_clock())

    def _edit_arrangement_clip(self, params):
        action = params.get("action")
        if action not in ARRANGEMENT_CLIP_ACTIONS:
            raise ValueError("action must be one of: " + ", ".join(ARRANGEMENT_CLIP_ACTIONS))
        allowed = {"create": {"start_time", "length", "name", "notes"}, "add_notes": {"notes"},
                   "create_audio": {"start_time", "file_path", "name"},
                   "move": {"start_time"}, "trim": {"start_time", "end_time"}, "split": {"time"}, "delete": set()}[action]
        if action not in ("create", "create_audio"):
            allowed = allowed | {"clip_index", "clip_id"}
        unknown = set(params) - allowed - {"action", "track_index", "target_id", "expected_track_name"}
        if unknown:
            raise ValueError("%s does not take: %s" % (action, ", ".join(sorted(unknown))))
        self._check_safety("edit_arrangement_clip", category=self._safety_category("edit_arrangement_clip", params))
        track, kind, track_index = self._resolve_track(params, True)
        if kind != "track":
            raise ValueError("Arrangement clips require a regular track")
        record = lambda clip, **extra: self._arrangement_record(track, track_index, clip, **extra)
        invalid = lambda message: CommandFailure("invalid_range", message)
        specs = normalize_note_specs(params["notes"]) if "notes" in params else None

        if action == "create_audio":
            start = finite_number(params.get("start_time"), "start_time", 0, 1e7)
            path = self._existing_file(params.get("file_path"), "file_path")
            name = params.get("name")
            if name is not None and (not isinstance(name, str) or len(name) > 256):
                raise ValueError("name must be a string of at most 256 characters")
            if getattr(track, "has_midi_input", False) or not callable(getattr(track, "create_audio_clip", None)):
                raise ValueError("Placing an audio file on the timeline needs an audio track")
            # The file's length in beats is known only once Live has made the
            # clip, so it is first made past the end of the track, where it
            # covers nothing, and copied into place if there is room.
            trial = self._create_owned(lambda: self._arrangement_clips(track),
                                       lambda: track.create_audio_clip(path, self._arrangement_parking(track, start)),
                                       track.delete_clip)
            try:
                self._arrangement_require_free(track, start, start + float(trial.length), ignore=(trial,))
                clip = self._arrangement_copy(track, trial, start)
            finally:
                track.delete_clip(trial)
            if name is not None:
                clip.name = name
            return record(clip)

        if action == "create":
            start = finite_number(params.get("start_time"), "start_time", 0, 1e7)
            length = finite_number(params.get("length"), "length", MIN_ARRANGEMENT_CLIP_LENGTH, 1e6)
            name = params.get("name")
            if name is not None and (not isinstance(name, str) or len(name) > 256):
                raise ValueError("name must be a string of at most 256 characters")
            if not getattr(track, "has_midi_input", False):
                raise ValueError("Creating an arrangement clip needs a MIDI track")
            self._arrangement_require_free(track, start, start + length)
            clip = self._create_owned(lambda: self._arrangement_clips(track),
                                      lambda: track.create_midi_clip(start, length), track.delete_clip)
            try:
                # Live makes it looped; unlooped, its length can be trimmed later.
                clip.looping = False
                if name is not None:
                    clip.name = name
                if specs:
                    self._add_note_specs(clip, specs)
                if abs(clip.start_time - start) > 1e-3 or abs(clip.end_time - start - length) > 1e-3:
                    raise RuntimeError("Live placed the clip at %g-%g" % (clip.start_time, clip.end_time))
            except Exception as error:
                try:
                    track.delete_clip(clip)
                except Exception as cleanup_error:
                    raise CommandFailure("create_failed", str(error), {"rollback_complete": False, "cleanup_error": str(cleanup_error)})
                raise CommandFailure("create_failed", str(error), {"rollback_complete": True})
            return record(clip, note_count=len(specs or ()))

        clips = self._arrangement_clips(track)
        clip = clips[strict_index(params.get("clip_index"), "clip_index", len(clips))]
        self._check_identity(clip, params.get("clip_id"), True)
        start, end = float(clip.start_time), float(clip.end_time)

        if action == "delete":
            track.delete_clip(clip)
            if any(same_live_object(clip, current) for current in self._arrangement_clips(track)):
                raise CommandFailure("delete_unverified", "Clip deletion not observed; do not automatically retry")
            return {"deleted": True}

        if action == "move":
            target = finite_number(params.get("start_time"), "start_time", 0, 1e7)
            if abs(target - start) < ARRANGEMENT_EPSILON:
                raise invalid("The clip already starts at beat %g" % start)
            self._arrangement_require_free(track, target, target + end - start, ignore=[clip])
            return record(self._arrangement_rebuild(track, clip, target, float(clip.loop_start), float(clip.loop_end))
                          if not getattr(clip, "looping", False) else self._arrangement_move_as_is(track, clip, target))

        if not getattr(clip, "is_midi_clip", False):
            raise ValueError("%s works on MIDI clips only" % action)

        if action == "add_notes":
            if not specs:
                raise ValueError("notes must be a non-empty list")
            self._checked_midi_clip_type_for_write(clip)
            self._add_note_specs(clip, specs)
            return record(clip, note_count=len(specs), clip_note_count=self._clip_note_count(clip))

        if getattr(clip, "looping", False):
            raise CommandFailure("looped_clip", "This clip is looped, so its length does not follow its loop points and it "
                                 "cannot be trimmed or split here; turn its Loop switch off in Live first")
        loop_start, loop_end = float(clip.loop_start), float(clip.loop_end)

        if action == "split":
            time_ = finite_number(params.get("time"), "time", 0, 1e7)
            if not start + ARRANGEMENT_EPSILON < time_ < end - ARRANGEMENT_EPSILON:
                raise invalid("time must fall inside the clip, after beat %g and before beat %g" % (start, end))
            cut = loop_start + time_ - start
            parked = self._arrangement_copy(track, clip, self._arrangement_parking(track, end))
            try:
                self._set_loop_points(parked, cut, loop_end)
                clip.loop_end = cut
                right = self._arrangement_copy(track, parked, time_)
            except Exception as error:
                details = {"rollback_complete": True}
                try:
                    clip.loop_end = loop_end
                    track.delete_clip(parked)
                except Exception as cleanup_error:
                    details = {"rollback_complete": False, "cleanup_error": str(cleanup_error)}
                raise CommandFailure("mutation_failed", str(error), details)
            track.delete_clip(parked)
            return {"clips": [record(clip), record(right)]}

        # trim
        if "start_time" not in params and "end_time" not in params:
            raise invalid("Give start_time, end_time or both")
        new_start = finite_number(params["start_time"], "start_time", 0, 1e7) if "start_time" in params else start
        new_end = finite_number(params["end_time"], "end_time", 0, 1e7) if "end_time" in params else end
        if abs(new_start - start) < ARRANGEMENT_EPSILON and abs(new_end - end) < ARRANGEMENT_EPSILON:
            raise invalid("The clip already runs from beat %g to beat %g" % (start, end))
        if new_end - new_start < MIN_ARRANGEMENT_CLIP_LENGTH:
            raise invalid("The trimmed clip must end after it starts")
        new_loop_start = loop_start + new_start - start
        if new_loop_start < -ARRANGEMENT_EPSILON:
            raise invalid("The clip has no content before beat %g to reveal" % (start - loop_start))
        new_loop_end = new_loop_start + new_end - new_start
        self._arrangement_require_free(track, new_start, new_end, ignore=[clip])
        if abs(new_start - start) < ARRANGEMENT_EPSILON:
            clip.loop_end = new_loop_end
            if abs(clip.end_time - new_end) > 1e-3:
                kept = float(clip.end_time)
                clip.loop_end = loop_end
                raise CommandFailure("mutation_failed", "Live kept the clip's end at beat %g" % kept, {"rollback_complete": True})
            return record(clip)
        return record(self._arrangement_rebuild(track, clip, new_start, max(0.0, new_loop_start), new_loop_end))

    def _arrangement_move_as_is(self, track, clip, start):
        """Move a looped clip: its loop points stay as they are."""
        parked = self._arrangement_copy(track, clip, self._arrangement_parking(track, start + clip.end_time - clip.start_time))
        home = float(clip.start_time)
        track.delete_clip(clip)
        try:
            placed = self._arrangement_copy(track, parked, start)
        except Exception as error:
            raise CommandFailure(
                "mutation_failed", "Could not place the clip at beat %g: %s. It was at beat %g and is now parked at beat %g; undo to put it back."
                % (start, error, home, parked.start_time), {"rollback_complete": False, "parked_at": float(parked.start_time)})
        track.delete_clip(parked)
        return placed

    def _check_batch_references(self, value, index):
        """A parameter written {"from": n, "field": "a.b"} takes its value from item n's result."""
        if isinstance(value, list):
            for entry in value:
                self._check_batch_references(entry, index)
        elif isinstance(value, dict):
            if set(value) == {"from", "field"}:
                source, field = value["from"], value["field"]
                if isinstance(source, bool) or not isinstance(source, int) or not 0 <= source < index:
                    raise ValueError("Batch item %d: a reference must name an earlier item" % index)
                if not isinstance(field, str) or not field:
                    raise ValueError("Batch item %d: a reference needs a field such as target_id" % index)
            else:
                for entry in value.values():
                    self._check_batch_references(entry, index)

    def _resolve_batch_references(self, value, results):
        if isinstance(value, list):
            return [self._resolve_batch_references(entry, results) for entry in value]
        if not isinstance(value, dict):
            return value
        if set(value) != {"from", "field"}:
            return dict((key, self._resolve_batch_references(entry, results)) for key, entry in value.items())
        found = results[value["from"]]["result"]
        for part in value["field"].split("."):
            if isinstance(found, dict) and part in found:
                found = found[part]
            elif isinstance(found, list) and part.isdigit() and int(part) < len(found):
                found = found[int(part)]
            else:
                raise CommandFailure("reference_not_found", "The result of item %d has no %s" % (value["from"], value["field"]))
        return found

    def _cmd_batch(self, params):
        if set(params) - {"operations"}:
            raise ValueError("Unknown batch field")
        operations = params.get("operations")
        if not isinstance(operations, list) or not 1 <= len(operations) <= BATCH_MAX_OPERATIONS:
            raise ValueError("operations must be a list of 1..%d items" % BATCH_MAX_OPERATIONS)
        # Everything that can be checked without running a command is checked
        # for every item before the first one runs.
        for index, item in enumerate(operations):
            if (not isinstance(item, dict) or set(item) != {"command", "params"}
                    or not isinstance(item["command"], str) or not isinstance(item["params"], dict)):
                raise ValueError("Batch item %d must be an object with exactly command and params" % index)
            command = item["command"]
            if command in BATCH_EXCLUDED:
                raise ValueError("Batch item %d: %s cannot run inside a batch" % (index, command))
            if command not in SCRIPT_CAPABILITIES:
                raise ValueError("Batch item %d: unknown command %s" % (index, command))
            self._check_batch_references(item["params"], index)
            try:
                self._check_safety(command, category=self._safety_category(command, item["params"]))
            except CommandFailure as refusal:
                raise CommandFailure(refusal.code, "Batch item %d (%s): %s; nothing was run" % (index, command, refusal))
        results = []
        state = {"pending": None}

        def fail(index, code, message, details=None):
            results.append({"index": index, "command": operations[index]["command"], "status": "error",
                            "error": {"code": code, "message": message, "details": details or {}}})
            for later in range(index + 1, len(operations)):
                results.append({"index": later, "command": operations[later]["command"], "status": "skipped"})

        def fail_with(index, error):
            report = self._command_error_response(operations[index]["command"], error)
            fail(index, report["error"]["code"], report["message"], report["error"]["details"])

        def summary():
            completed = sum(1 for item in results if item["status"] == "ok")
            return {"ok": completed == len(operations), "completed": completed,
                    "failed_index": next((item["index"] for item in results if item["status"] == "error"), None),
                    "results": results}

        def step():
            for _ in range(BATCH_ITEMS_PER_TICK):
                index = len(results)
                pending = state["pending"]
                if pending is not None:
                    try:
                        value = pending.poll()
                    except Exception as error:
                        state["pending"] = None
                        fail_with(index, error)
                        try:
                            pending.close(failed=True)
                        except Exception as cleanup_error:
                            results[index]["error"]["details"].update(
                                cleanup_error=str(cleanup_error), rollback_complete=False)
                        return summary()
                    if value is _WAIT_FOR_TICK:
                        return _WAIT_FOR_TICK
                    state["pending"] = None
                    pending.close()
                    results.append({"index": index, "command": operations[index]["command"], "status": "ok", "result": value})
                    continue
                if index >= len(operations):
                    return summary()
                command = operations[index]["command"]
                try:
                    resolved = self._resolve_batch_references(operations[index]["params"], results)
                except Exception as error:
                    fail_with(index, error)
                    return summary()
                response = self._execute_command_body({"type": command, "params": resolved})
                if response.get("status") != "success":
                    error = response.get("error") or {}
                    fail(index, error.get("code", "execution_failed"), response.get("message", ""), error.get("details"))
                    return summary()
                value = response["result"]
                if isinstance(value, DeferredOperation):
                    # Its first look at Live belongs to a later tick, as when run alone.
                    state["pending"] = value
                    return _WAIT_FOR_TICK
                results.append({"index": index, "command": command, "status": "ok", "result": value})
            return summary() if len(results) >= len(operations) and state["pending"] is None else _WAIT_FOR_TICK

        def cleanup(failed):
            pending, state["pending"] = state["pending"], None
            if pending is not None:
                pending.close(failed=True)

        return DeferredOperation(step, cleanup, max_ticks=64 * len(operations) + 8)

    def _cmd_get_structure(self, params):
        limit = strict_index(params.get("limit", 128), "limit")
        if not 1 <= limit <= 128:
            raise ValueError("limit must be 1..128")
        tracks, scenes = list(self._song.tracks), list(self._song.scenes)
        returns = list(getattr(self._song, "return_tracks", ()))
        def colour(track):
            try: return int(track.color_index)
            except (AttributeError, RuntimeError, TypeError, ValueError): return None
        def kind(track):
            return "midi" if getattr(track, "has_midi_input", False) else "audio"
        return {"tracks": [self._target_record(t, track_index=i, track_type="track", color_index=colour(t), **self._group_fields(t, tracks))
                           for i, t in enumerate(tracks[:limit])],
                "returns": [self._target_record(t, track_index=i, track_type="return", kind="return", color_index=colour(t)) for i, t in enumerate(returns[:limit])],
                "scenes": [self._target_record(s, scene_index=i) for i, s in enumerate(scenes[:limit])],
                "truncated": len(tracks) > limit or len(scenes) > limit or len(returns) > limit}

    def _group_fields(self, track, tracks=None):
        """kind (group, midi or audio) and, for a track inside a group, the index of its group track."""
        tracks = list(self._song.tracks) if tracks is None else tracks
        try:
            group = track.group_track
        except (AttributeError, RuntimeError):
            group = None
        inside = None if group is None else next((i for i, other in enumerate(tracks) if same_live_object(other, group)), None)
        if getattr(track, "is_foldable", False):
            return {"kind": "group", "group_index": inside}
        return {"kind": "midi" if getattr(track, "has_midi_input", False) else "audio", "group_index": inside}

    def _resolve_scene(self, params):
        scenes = self._song.scenes
        index = strict_index(params.get("scene_index"), "scene_index", len(scenes))
        scene = scenes[index]
        self._check_identity(scene, params.get("scene_id"), True)
        return scene, index

    def _owned_track_cleanup(self, track, kind="track"):
        matches = [i for i, current in enumerate(self._track_list(kind)) if same_live_object(current, track)]
        if len(matches) == 1:
            (self._song.delete_return_track if kind == "return" else self._song.delete_track)(matches[0])
        elif matches:
            raise CommandFailure("cleanup_failed", "Owned track identity is ambiguous")

    def _create_owned(self, collection, create, remove):
        before = list(collection())
        try:
            create()
        except Exception as error:
            fresh = [obj for obj in collection() if not any(same_live_object(obj, old) for old in before)]
            details = {"rollback_requested": False, "rollback_complete": not fresh}
            if len(fresh) == 1:
                try:
                    remove(fresh[0])
                    details["rollback_requested"] = True
                    details["rollback_complete"] = not any(same_live_object(fresh[0], obj) for obj in collection())
                except Exception as cleanup_error:
                    details["cleanup_error"] = str(cleanup_error)
            raise CommandFailure("create_failed", str(error), details)
        fresh = [obj for obj in collection() if not any(same_live_object(obj, old) for old in before)]
        if len(fresh) != 1:
            raise CommandFailure("ownership_unknown", "Cannot identify created object; inspect the set before retrying")
        return fresh[0]

    def _cmd_edit_structure(self, params):
        action = params.get("action")
        actions = {"create_track", "create_scene", "duplicate_track", "duplicate_scene", "duplicate_clip", "delete_track", "delete_scene", "delete_clip", "rename_track", "rename_scene", "rename_clip"}
        if action not in actions:
            raise ValueError("Unsupported structural action")
        if set(params) - {"action", "track_index", "track_type", "target_id", "expected_track_name", "scene_index", "scene_id", "clip_index", "clip_id", "destination_index", "destination_slot_id", "kind", "name", "clip_length", "index"}:
            raise ValueError("Unknown structural field")
        if "index" in params and action != "create_track":
            raise ValueError("index goes with create_track")
        self._check_safety("edit_structure", category=self._safety_category("edit_structure", params))
        name = params.get("name")
        if name is not None and (not isinstance(name, str) or len(name) > 256):
            raise ValueError("name must be a string of at most 256 characters")
        if action.startswith("rename_") and name is None:
            raise ValueError("name is required")
        if action == "create_track":
            kind = params.get("kind", "midi")
            if kind not in ("midi", "audio", "return"):
                raise ValueError("kind must be midi, audio or return")
            listed = "return" if kind == "return" else "track"
            at = -1
            if "index" in params:
                # A track created where a track of a group stands joins that group; Live has no other way in.
                if kind == "return":
                    raise ValueError("index is for midi and audio tracks; a return goes to the end")
                at = strict_index(params["index"], "index", len(self._song.tracks))
            cleanup_owned = lambda owned: self._owned_track_cleanup(owned, listed)
            length = finite_number(params["clip_length"], "clip_length", .001, 65536) if "clip_length" in params else None
            if length is not None and (kind != "midi" or not self._song.scenes):
                raise ValueError("Compound clip creation needs a MIDI track and an existing scene")
            if kind == "return":
                track = self._create_owned(lambda: self._song.return_tracks, self._song.create_return_track, cleanup_owned)
            else:
                track = self._create_owned(lambda: self._song.tracks,
                    lambda: getattr(self._song, "create_" + kind + "_track")(at), cleanup_owned)
            try:
                if name is not None: track.name = name
                if length is not None:
                    if track.clip_slots[0].has_clip: raise ValueError("New track slot unexpectedly occupied")
                    track.clip_slots[0].create_clip(length)
            except Exception as error:
                try:
                    cleanup_owned(track)
                except Exception as cleanup_error:
                    raise CommandFailure("compound_create_failed", str(error), {"rollback_complete": False, "cleanup_error": str(cleanup_error)})
                raise CommandFailure("compound_create_failed", str(error), {"rollback_requested": True})
            def report():
                index = next((i for i, current in enumerate(self._track_list(listed)) if same_live_object(current, track)), None)
                if index is None: raise CommandFailure("stale_target", "Created track disappeared")
                if listed == "track":
                    return self._target_record(track, track_index=index, track_type=listed, group_index=self._group_fields(track)["group_index"])
                return self._target_record(track, track_index=index, track_type=listed)
            return DeferredOperation(report, lambda failed: cleanup_owned(track) if failed else None)
        if action in ("create_scene", "duplicate_scene", "delete_scene", "rename_scene"):
            if action != "create_scene": scene, index = self._resolve_scene(params)
            if action == "rename_scene":
                return self._transaction([(scene, "name", name)], lambda: self._target_record(scene, scene_index=index))
            if action == "delete_scene":
                self._song.delete_scene(index)
                def deleted():
                    if any(same_live_object(scene, current) for current in self._song.scenes):
                        raise CommandFailure("delete_unverified", "Scene deletion not observed; do not automatically retry")
                    return {"deleted": True}
                return DeferredOperation(deleted)
            def remove_scene(owned):
                matches = [i for i, scene in enumerate(self._song.scenes) if same_live_object(scene, owned)]
                if len(matches) == 1: self._song.delete_scene(matches[0])
            owned = self._create_owned(lambda: self._song.scenes,
                lambda: self._song.create_scene(-1) if action == "create_scene" else self._song.duplicate_scene(index), remove_scene)
            def cleanup(failed):
                if failed:
                    matches = [i for i, s in enumerate(self._song.scenes) if same_live_object(s, owned)]
                    if len(matches) == 1: self._song.delete_scene(matches[0])
            try:
                if name is not None: owned.name = name
            except Exception:
                cleanup(True)
                raise
            return DeferredOperation(lambda: self._target_record(owned, scene_index=next(i for i, s in enumerate(self._song.scenes) if same_live_object(s, owned))), cleanup)
        track, kind, index = self._resolve_track(params, True)
        if kind != "track": raise ValueError("Structural edits require a regular track")
        if action == "rename_track":
            return self._transaction([(track, "name", name)], lambda: self._target_record(track, track_index=index))
        if action == "delete_track":
            self._song.delete_track(index)
            def deleted():
                if any(same_live_object(track, current) for current in self._song.tracks):
                    raise CommandFailure("delete_unverified", "Track deletion not observed; do not automatically retry")
                return {"deleted": True}
            return DeferredOperation(deleted)
        if action == "duplicate_track":
            if not getattr(track, "is_foldable", False):
                owned = self._create_owned(lambda: self._song.tracks,
                    lambda: self._song.duplicate_track(index), self._owned_track_cleanup)
                inside = None
            else:
                # A group comes with its tracks: the new group is the one new track that is in none of the other new ones.
                before = list(self._song.tracks)
                self._song.duplicate_track(index)
                fresh = [t for t in self._song.tracks if not any(same_live_object(t, old) for old in before)]
                def top(candidate):
                    group = getattr(candidate, "group_track", None)
                    return not any(same_live_object(group, other) for other in fresh) if group is not None else True
                tops = [t for t in fresh if top(t)]
                if len(tops) != 1 or not getattr(tops[0], "is_foldable", False):
                    raise CommandFailure("ownership_unknown", "Cannot identify the duplicated group; inspect the set before retrying")
                owned, inside = tops[0], len(fresh) - 1
            try:
                if name is not None: owned.name = name
            except Exception as error:
                self._owned_track_cleanup(owned)
                raise CommandFailure("compound_create_failed", str(error), {"rollback_requested": True})
            def duplicated():
                at = next(i for i, t in enumerate(self._song.tracks) if same_live_object(t, owned))
                record = self._target_record(owned, track_index=at)
                if inside is not None:
                    record.update(kind="group", tracks_inside=inside)
                return record
            return DeferredOperation(duplicated, lambda failed: self._owned_track_cleanup(owned) if failed else None)
        slots = track.clip_slots
        slot = slots[strict_index(params.get("clip_index"), "clip_index", len(slots))]
        if not slot.has_clip: raise ValueError("Source clip slot is empty")
        clip = slot.clip
        self._check_identity(clip, params.get("clip_id"), True)
        if action == "rename_clip":
            return self._transaction([(clip, "name", name)], lambda: self._target_record(clip))
        if action == "delete_clip":
            slot.delete_clip()
            def deleted():
                if slot.has_clip: raise CommandFailure("delete_unverified", "Clip slot is still occupied")
                return {"deleted": True}
            return DeferredOperation(deleted)
        dest = slots[strict_index(params.get("destination_index"), "destination_index", len(slots))]
        self._check_identity(dest, params.get("destination_slot_id"), True)
        if dest.has_clip: raise ValueError("Destination clip slot is occupied")
        owned = self._create_owned(lambda: [dest.clip] if dest.has_clip else [],
            lambda: slot.duplicate_clip_to(dest),
            lambda obj: dest.delete_clip() if dest.has_clip and same_live_object(dest.clip, obj) else None)
        def cleanup(failed):
            if failed and dest.has_clip and same_live_object(dest.clip, owned): dest.delete_clip()
        return DeferredOperation(lambda: self._target_record(owned), cleanup)


    def _routing_record(self, track, kind, index):
        result = self._target_record(track, track_type=kind, track_index=index)
        for key, attr in ROUTING_FIELDS:
            try:
                options = list(getattr(track, "available_" + attr + "s"))
                if len(options) > 256:
                    raise ValueError("Too many routing choices")
                current = getattr(track, attr)
                result[key] = str(current.display_name)
                result["available_" + key] = [str(option.display_name) for option in options]
            except (AttributeError, RuntimeError, ValueError) as error:
                result[key] = None
                result.setdefault("unavailable", {})[key] = str(error)
        try:
            result["monitoring"] = MONITORING_STATES[int(track.current_monitoring_state)]
        except (AttributeError, RuntimeError, TypeError, ValueError, IndexError):
            result["monitoring"] = None
        return result

    def _cmd_get_track_routing(self, params):
        return self._routing_record(*self._resolve_track(params))

    def _routing_choice(self, wanted, options):
        if not isinstance(wanted, str):
            raise ValueError("Routing choices must be exact display-name strings")
        matches = [choice for choice in options if choice.display_name == wanted]
        if len(matches) != 1:
            raise ValueError("Routing choice is missing or ambiguous; use the current available list")
        return matches[0]

    def _cmd_set_track_routing(self, params):
        fields = dict(ROUTING_FIELDS)
        if set(params) - set(fields) - {"track_index", "track_type", "target_id", "expected_track_name", "monitoring"}:
            raise ValueError("Unknown routing field")
        track, kind, index = self._resolve_track(params, True)
        changes = []
        restore = []
        if "monitoring" in params:
            if params["monitoring"] not in MONITORING_STATES:
                raise ValueError("monitoring must be in, auto or off")
            if not hasattr(track, "current_monitoring_state"):
                raise ValueError("This track has no monitoring switch")
            restore.append((track, "current_monitoring_state", int(track.current_monitoring_state)))
            monitoring = [(track, "current_monitoring_state", MONITORING_STATES.index(params["monitoring"]))]
        else:
            monitoring = []
        for direction in ("input", "output"):
            type_key, channel_key = direction + "_type", direction + "_channel"
            if type_key not in params and channel_key not in params:
                continue
            type_attr, channel_attr = fields[type_key], fields[channel_key]
            old_type, old_channel = getattr(track, type_attr), getattr(track, channel_attr)
            restore.extend([(track, type_attr, old_type), (track, channel_attr, old_channel)])
            new_type = old_type
            if type_key in params:
                options = list(getattr(track, "available_" + type_attr + "s"))
                if len(options) > 256: raise ValueError("Too many routing choices")
                new_type = self._routing_choice(params[type_key], options)
                changes.append((track, type_attr, new_type))
            if channel_key in params:
                if not same_live_object(new_type, old_type):
                    raise ValueError("Change routing type first, then read its channels before selecting a channel")
                options = list(getattr(track, "available_" + channel_attr + "s"))
                if len(options) > 256: raise ValueError("Too many routing choices")
                changes.append((track, channel_attr, self._routing_choice(params[channel_key], options)))
        changes.extend(monitoring)
        if not changes:
            raise ValueError("No routing change requested")
        return self._transaction(changes, lambda: self._routing_record(track, kind, index), restore_changes=restore)


    def _parameter_report(self, param, unit=None):
        value = finite_number(param.value, "parameter value")
        display = str(param.str_for_value(value)) if callable(getattr(param, "str_for_value", None)) else str(param)
        out = {"value": value, "min": float(param.min), "max": float(param.max), "display": display}
        # Only when there is some: a value written to an automated parameter
        # switches its automation off, so a caller needs to know before writing.
        automation = self._automation_state(param)
        if automation not in (None, "none"):
            out["automation"] = automation
        if unit == "dB":
            match = re.fullmatch(r"\s*(-?inf|[-+]?\d+(?:\.\d+)?)\s*dB\s*", display, re.I)
            if match:
                db = float(match.group(1))
                out.update({"db": db if math.isfinite(db) else None, "silence": db == float("-inf")})
        elif unit == "pan":
            match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([LR])\s*", display, re.I)
            if match:
                out["pan_percent"] = float(match.group(1)) * (-1 if match.group(2).upper() == "L" else 1)
        return out

    def _value_for_db(self, param, requested):
        lo, hi = float(param.min), float(param.max)
        if requested in ("-inf", "silence"):
            return lo
        wanted = finite_number(requested, "volume_db")
        def read(value):
            text = str(param.str_for_value(value))
            match = re.fullmatch(r"\s*(-?inf|[-+]?\d+(?:\.\d+)?)\s*dB\s*", text, re.I)
            if not match:
                raise ValueError("Parameter does not expose an unambiguous dB display")
            return float(match.group(1))
        samples = [read(lo + (hi - lo) * i / 16.0) for i in range(17)]
        if any(math.isnan(v) for v in samples) or any(a > b for a, b in zip(samples, samples[1:])):
            raise ValueError("Nonmonotonic dB display mapping")
        if wanted < samples[0] or wanted > samples[-1]:
            raise ValueError("Requested dB is outside parameter range")
        for _ in range(40):
            mid = (lo + hi) / 2.0
            if read(mid) < wanted:
                lo = mid
            else:
                hi = mid
        return hi

    def _mixer_record(self, track, kind, index):
        mixer = track.mixer_device
        out = self._target_record(track, track_type=kind, track_index=index,
            volume=self._parameter_report(mixer.volume, "dB"), panning=self._parameter_report(mixer.panning, "pan"))
        out["sends"] = [dict(self._parameter_report(p, "dB"), send_index=i) for i, p in enumerate(getattr(mixer, "sends", ()))] if kind != "master" else []
        if kind != "master":
            out.update({"mute": bool(track.mute), "solo": bool(track.solo), "arm": self._safe_arm(track)})
        return out

    def _cmd_get_mixer_state(self, params):
        track, kind, index = self._resolve_track(params)
        return self._mixer_record(track, kind, index)

    def _cmd_set_track_mixer(self, params):
        allowed = {"track_index", "track_type", "target_id", "expected_track_name", "volume", "volume_db", "panning", "sends", "mute", "solo", "arm", "exclusive_solo"}
        if set(params) - allowed:
            raise ValueError("Unknown mixer fields")
        track, kind, index = self._resolve_track(params, True)
        mixer = track.mixer_device
        changes = []
        if "volume" in params and "volume_db" in params:
            raise ValueError("Specify volume or volume_db, not both")
        for field in ("volume", "panning"):
            if field in params:
                parameter = getattr(mixer, field)
                value = finite_number(params[field], field, parameter.min, parameter.max)
                changes.append((parameter, "value", value))
        if "volume_db" in params:
            changes.append((mixer.volume, "value", self._value_for_db(mixer.volume, params["volume_db"])))
        sends = params.get("sends", {})
        if not isinstance(sends, dict) or len(sends) > 64:
            raise ValueError("sends must be an object with at most 64 indices")
        for key, value in sends.items():
            if kind == "master":
                raise ValueError("Master track has no sends")
            if not isinstance(key, str) or not key.isdigit():
                raise ValueError("Send keys must be decimal indices")
            send = mixer.sends[strict_index(int(key), "send_index", len(mixer.sends))]
            if isinstance(value, str):
                # A level as the send shows it: "-12 dB", or "-inf dB" for off.
                level = re.fullmatch(r"\s*(-inf|[-+]?(?:\d+(?:\.\d+)?|\.\d+))\s*dB\s*", value, re.I)
                if not level: raise ValueError("A send level is a number in parameter units or a string such as '-12 dB'")
                wanted = level.group(1).lower()
                value = self._value_for_db(send, "-inf" if wanted == "-inf" else float(wanted))
            changes.append((send, "value", finite_number(value, "send", send.min, send.max)))
        for field in ("mute", "solo", "arm"):
            if field in params:
                if type(params[field]) is not bool:
                    raise ValueError(field + " must be boolean")
                if kind == "master" or field == "arm" and (kind != "track" or not track.can_be_armed):
                    raise ValueError(field + " is unsupported on this track")
                changes.append((track, field, params[field]))
        exclusive = params.get("exclusive_solo", False)
        if type(exclusive) is not bool:
            raise ValueError("exclusive_solo must be boolean")
        if exclusive and params.get("solo") is not True:
            raise ValueError("exclusive_solo requires solo=true")
        if exclusive:
            for other in list(self._song.tracks) + list(self._song.return_tracks):
                if not same_live_object(other, track) and other.solo:
                    changes.append((other, "solo", False))
        if not changes:
            raise ValueError("No mixer changes requested")
        return self._transaction(changes, lambda: self._mixer_record(track, kind, index))


    def _transaction(self, changes, report=None, restore_changes=None):
        """Verify async Live property writes after a tick; rollback is also verified later."""
        snapshots = preflight_changes(changes)
        if restore_changes is not None:
            preflight_changes(restore_changes)
        state = {"error": None, "phase": "verify", "attempted": [], "restoring": False}
        def restore():
            failures = []
            restore_entries = restore_changes if restore_changes is not None else [(o, a, old) for o, a, old, value in reversed(state["attempted"])]
            for owner, attr, old in restore_entries:
                try:
                    setattr(owner, attr, old)
                except Exception as error:
                    failures.append({"field": attr, "message": str(error)})
            return failures
        def cleanup(failed):
            if failed and not state["restoring"]:
                failures = restore()
                if failures:
                    raise CommandFailure("rollback_failed", "Restore failed", {"rollback_complete": False, "rollback_failures": failures})
        def step():
            if state["phase"] == "verify":
                try:
                    if state["error"]:
                        raise state["error"]
                    for owner, attr, old, value in snapshots:
                        if not values_equal(getattr(owner, attr), value):
                            raise ValueError("Readback mismatch for " + attr)
                    return report() if report else {"changed_fields": len(snapshots), "verified": True}
                except Exception as error:
                    state["error"] = error
                    state["restoring"] = True
                    state["failures"] = restore()
                    state["phase"] = "rollback"
                    return _WAIT_FOR_TICK
            failures = state["failures"]
            verify_entries = restore_changes if restore_changes is not None else [(o, a, old) for o, a, old, value in state["attempted"]]
            for owner, attr, old in verify_entries:
                try:
                    if not values_equal(getattr(owner, attr), old):
                        raise ValueError("restore readback mismatch")
                except Exception as error:
                    failures.append({"field": attr, "message": str(error)})
            raise CommandFailure("mutation_failed", str(state["error"]), {
                "rollback_complete": not failures, "rollback_failures": failures,
                "attempted_fields": len(state["attempted"])})
        for entry in snapshots:
            owner, attr, old, value = entry
            state["attempted"].append(entry)
            try:
                setattr(owner, attr, value)
            except Exception as error:
                state["error"] = error
                break
        return DeferredOperation(step, cleanup, max_ticks=4)


    def _identity_for(self, obj):
        # Equality matters: Live may return distinct Python wrappers for one LOM object.
        if not hasattr(self, "_target_identities"):
            self._target_identities = []
        for token, known in self._target_identities:
            if same_live_object(known, obj):
                return token
        token = uuid.uuid4().hex
        self._target_identities.append((token, obj))
        if len(self._target_identities) > MAX_TARGET_IDENTITIES:
            self._target_identities.pop(0)
        return token

    def _check_identity(self, obj, token, required=False):
        if token is None and not required:
            return
        if not isinstance(token, str) or not token:
            raise CommandFailure("identity_required", "Read the target identity before this operation")
        known = next((known for key, known in getattr(self, "_target_identities", []) if key == token), None)
        if known is None or not same_live_object(known, obj):
            raise CommandFailure("stale_target", "Target identity changed; read the target again")

    def _track_list(self, kind):
        if not isinstance(kind, str) or kind not in TRACK_TYPES:
            raise ValueError("track_type must be track, return or master")
        return ((self._song.master_track,) if kind == "master" else
                self._song.return_tracks if kind == "return" else self._song.tracks)

    def _resolve_track(self, params, require_identity=False):
        kind = params.get("track_type", "track")
        tracks = self._track_list(kind)
        index = strict_index(params.get("track_index", 0), "track_index", len(tracks))
        track = tracks[index]
        expected = params.get("expected_track_name")
        if expected is not None and track.name != expected:
            raise CommandFailure("stale_target", "Track name changed")
        self._check_identity(track, params.get("target_id"), require_identity)
        return track, kind, index

    def _target_record(self, obj, **fields):
        fields.update({"target_id": self._identity_for(obj), "name": str(getattr(obj, "name", ""))})
        return fields

    def _check_write_identity(self, params, clip_location):
        """Optional identity check for index-addressed writes; no-op when no ID is given.

        Runs before the handler, so a stale index is refused before anything
        is written.
        """
        target_id, clip_id = params.get("target_id"), params.get("clip_id")
        if target_id is None and clip_id is None:
            return
        tracks = self._track_list(params.get("track_type", "track"))
        track = tracks[strict_index(params.get("track_index", 0), "track_index", len(tracks))]
        if target_id is not None:
            self._check_identity(track, target_id, True)
        if clip_id is None:
            return
        if clip_location == "session":
            slots = track.clip_slots
            slot = slots[strict_index(params.get("clip_index", 0), "clip_index", len(slots))]
            if not slot.has_clip:
                raise CommandFailure("stale_target", "Session slot is empty; read the target again")
            clip = slot.clip
        elif clip_location == "arrangement":
            clips = list(track.arrangement_clips)
            clip = clips[strict_index(params.get("clip_index", 0), "clip_index", len(clips))]
        else:
            raise ValueError("clip_id is not accepted by this command")
        self._check_identity(clip, clip_id, True)

    def _get_target_identity(self, params):
        track, kind, index = self._resolve_track(params)
        record = self._target_record(track, track_type=kind, track_index=index)
        if "clip_index" in params:
            slots = getattr(track, "clip_slots", ())
            clip_index = strict_index(params["clip_index"], "clip_index", len(slots))
            slot = slots[clip_index]
            record["slot_id"] = self._identity_for(slot)
            record["clip"] = self._target_record(slot.clip, clip_index=clip_index) if slot.has_clip else None
        return record


    def _safe_arm(self, track):
        """Read track.arm, returning False for tracks that have no arm state.

        Live raises RuntimeError("Master and Return Tracks have no 'Arm'
        state!") for group tracks as well as return and main tracks. A
        `getattr(track, "arm", False)` does not guard this: the attribute
        exists, so getattr's default never applies -- reading it is what
        throws, and the error is a RuntimeError rather than an AttributeError.

        Check can_be_armed first so the common path does not rely on raising,
        and keep a narrow catch for Live versions that do not expose that
        property on every track type.
        """
        try:
            if not getattr(track, "can_be_armed", False):
                return False
            return bool(track.arm)
        except (AttributeError, RuntimeError):
            return False

    def _create_midi_track(self, index):
        """Create a new MIDI track at the specified index"""
        try:
            # Create the track
            self._song.create_midi_track(index)
            
            # Get the new track
            new_track_index = len(self._song.tracks) - 1 if index == -1 else index
            new_track = self._song.tracks[new_track_index]
            
            result = {
                "index": new_track_index,
                "name": new_track.name
            }
            return result
        except Exception as e:
            self.log_message("Error creating MIDI track: " + str(e))
            raise

    def _create_audio_track(self, index):
        """Create a new audio track at the specified index"""
        try:
            # Create the track
            self._song.create_audio_track(index)

            # Get the new track
            new_track_index = len(self._song.tracks) - 1 if index == -1 else index
            new_track = self._song.tracks[new_track_index]

            result = {
                "index": new_track_index,
                "name": new_track.name
            }
            return result
        except Exception as e:
            self.log_message("Error creating audio track: " + str(e))
            raise


    def _set_track_name(self, track_index, name):
        """Set the name of a track"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            # Set the name
            track = self._song.tracks[track_index]
            track.name = name
            
            result = {
                "name": track.name
            }
            return result
        except Exception as e:
            self.log_message("Error setting track name: " + str(e))
            raise
    
    def _create_clip(self, track_index, clip_index, length):
        """Create a new MIDI clip in the specified track and clip slot"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            track = self._song.tracks[track_index]
            
            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")
            
            clip_slot = track.clip_slots[clip_index]
            
            # Check if the clip slot already has a clip
            if clip_slot.has_clip:
                raise Exception("Clip slot already has a clip")
            
            # Create the clip
            clip_slot.create_clip(length)
            
            result = {
                "name": clip_slot.clip.name,
                "length": clip_slot.clip.length
            }
            return result
        except Exception as e:
            self.log_message("Error creating clip: " + str(e))
            raise

    def _audio_clip_report(self, clip):
        """What Live made of an imported file, next to the file's own length."""
        report = {
            "name": clip.name,
            "length": float(clip.length),
            "is_audio_clip": bool(clip.is_audio_clip),
            "warping": self._safe_attr(clip, "warping", bool, None),
            "warp_mode": self._safe_attr(clip, "warp_mode", int, None),
            "tempo": float(self._song.tempo),
            "file_seconds": None,
            "file_beats_at_tempo": None,
        }
        samples = self._safe_attr(clip, "sample_length", float, None)
        rate = self._safe_attr(clip, "sample_rate", float, None)
        if samples is not None and rate:
            report["file_seconds"] = samples / rate
            report["file_beats_at_tempo"] = report["file_seconds"] * report["tempo"] / 60.0
        return report

    def _create_audio_clip(self, track_index, clip_index, path, warping=None):
        """Create an audio clip in the specified audio track clip slot by importing a file.

        warping=None keeps whatever Live's auto-warp decided; True/False sets
        Clip.warping after the import. The reply always reports the result.

        Requires Ableton Live 12.0.5 or newer (the underlying
        ClipSlot.create_audio_clip Live API was introduced in 12.0.5 — it is
        not available in earlier 12.0.x releases).
        """
        try:
            if not path:
                raise ValueError("Audio file path is required")

            if warping is not None and not isinstance(warping, bool):
                raise ValueError("warping must be true, false or omitted")

            if not os.path.isabs(path):
                raise ValueError("Audio file path must be absolute (got: %s)" % path)

            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")

            track = self._song.tracks[track_index]

            if getattr(track, "has_midi_input", False) or not getattr(track, "has_audio_input", True):
                raise ValueError("Track %d is not an audio track" % track_index)

            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")

            clip_slot = track.clip_slots[clip_index]

            if clip_slot.has_clip:
                raise Exception("Clip slot already has a clip")

            if not hasattr(clip_slot, "create_audio_clip"):
                raise Exception(
                    "ClipSlot.create_audio_clip is unavailable in this Ableton Live "
                    "version. Requires Live 12.0.5 or newer."
                )

            clip_slot.create_audio_clip(path)
            clip = clip_slot.clip
            if warping is None:
                return self._audio_clip_report(clip)

            auto_warped_length = float(clip.length)
            auto_warping = self._safe_attr(clip, "warping", bool, None)
            warping_error = None
            try:
                clip.warping = warping
            except Exception as error:
                warping_error = str(error)

            def settled():
                # The clip exists either way, so report it rather than fail:
                # an error here would invite a retry into an occupied slot.
                if warping_error is None and self._safe_attr(clip, "warping", bool, None) != warping:
                    return _WAIT_FOR_TICK
                report = self._audio_clip_report(clip)
                report["warping_requested"] = warping
                report["auto_warping"] = auto_warping
                report["auto_warped_length"] = auto_warped_length
                if warping_error is not None:
                    report["warping_error"] = warping_error
                return report
            return DeferredOperation(settled, max_ticks=20)
        except Exception as e:
            self.log_message("Error creating audio clip: " + str(e))
            raise

    def _add_notes_to_clip(self, track_index, clip_index, notes):
        """Add MIDI notes to a clip"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            track = self._song.tracks[track_index]
            
            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")
            
            clip_slot = track.clip_slots[clip_index]
            
            if not clip_slot.has_clip:
                raise Exception("No clip in slot")
            
            clip = clip_slot.clip

            if not getattr(clip, "is_midi_clip", False):
                raise Exception("Clip is not a MIDI clip")

            # Refuse before touching the clip: notes written into a Step
            # Sequencer clip are accepted and read back but never shown/played.
            midi_clip_type = self._checked_midi_clip_type_for_write(clip)

            # Validate everything first so a bad note leaves the clip untouched.
            specs = normalize_note_specs(notes)

            try:
                import Live
                Spec = Live.Clip.MidiNoteSpecification
            except Exception:
                Spec = None

            count_before = self._clip_note_count(clip)
            ignored_fields = []
            if Spec is not None and hasattr(clip, "add_new_notes"):
                clip.add_new_notes(tuple(Spec(**s) for s in specs))
                api_used = "add_new_notes"
            else:
                # Pre-Live-11 fallback: the tuple format has no slot for the
                # extended fields, so report which ones were dropped.
                clip.set_notes(tuple(
                    (s["pitch"], s["start_time"], s["duration"],
                     s["velocity"], s["mute"]) for s in specs))
                api_used = "set_notes"
                ignored_fields = extended_fields_in(notes)

            clip_end = self._clip_audible_end(clip)
            result = {
                # note_count is what was sent; the clip_note_count_* pair is
                # what Live holds, read from the clip itself.
                "note_count": len(specs),
                "clip_note_count_before": count_before,
                "clip_note_count": self._clip_note_count(clip),
                "clip_end": clip_end,
                "notes_outside_clip": [] if clip_end is None else [
                    {"pitch": s["pitch"], "start_time": s["start_time"]}
                    for s in specs if s["start_time"] >= clip_end][:100],
                "api_used": api_used,
                "midi_clip_type": midi_clip_type,
            }
            if ignored_fields:
                result["ignored_fields"] = ignored_fields
            return result
        except Exception as e:
            self.log_message("Error adding notes to clip: " + str(e))
            raise

    
    def _set_clip_name(self, track_index, clip_index, name):
        """Set the name of a clip"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            track = self._song.tracks[track_index]
            
            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")
            
            clip_slot = track.clip_slots[clip_index]
            
            if not clip_slot.has_clip:
                raise Exception("No clip in slot")
            
            clip = clip_slot.clip
            clip.name = name
            
            result = {
                "name": clip.name
            }
            return result
        except Exception as e:
            self.log_message("Error setting clip name: " + str(e))
            raise

    def _set_arrangement_clip_name(self, track_index, clip_index, name):
        """Set the name of a clip placed in the Arrangement timeline.

        clip_index indexes into track.arrangement_clips, in the same order
        as returned by _get_arrangement_clips (i.e. ordered by start_time).
        """
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")

            track = self._song.tracks[track_index]
            arrangement_clips = list(track.arrangement_clips)

            if clip_index < 0 or clip_index >= len(arrangement_clips):
                raise IndexError("Clip index out of range")

            clip = arrangement_clips[clip_index]
            clip.name = name

            result = {
                "name": clip.name
            }
            return result
        except Exception as e:
            self.log_message("Error setting arrangement clip name: " + str(e))
            raise

    
    def _fire_clip(self, track_index, clip_index):
        """Fire a clip"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            track = self._song.tracks[track_index]
            
            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")
            
            clip_slot = track.clip_slots[clip_index]
            
            if not clip_slot.has_clip:
                raise Exception("No clip in slot")
            
            clip_slot.fire()
            
            result = {
                "fired": True
            }
            return result
        except Exception as e:
            self.log_message("Error firing clip: " + str(e))
            raise
    
    def _stop_clip(self, track_index, clip_index):
        """Stop a clip"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            track = self._song.tracks[track_index]
            
            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")
            
            clip_slot = track.clip_slots[clip_index]
            
            clip_slot.stop()
            
            result = {
                "stopped": True
            }
            return result
        except Exception as e:
            self.log_message("Error stopping clip: " + str(e))
            raise

    def _delete_clip(self, track_index, clip_index):
        """Delete the clip in the given clip slot, freeing the slot for reuse."""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")

            track = self._song.tracks[track_index]

            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")

            clip_slot = track.clip_slots[clip_index]

            if not clip_slot.has_clip:
                return {"deleted": False, "reason": "Clip slot was already empty"}

            clip_slot.delete_clip()

            return {"deleted": True}
        except Exception as e:
            self.log_message("Error deleting clip: " + str(e))
            raise


    
    
    # ── Arrangement view implementations ──────────────────────────────────────

    def _switch_to_arrangement_view(self):
        """Switch Ableton's main window to the Arrangement view"""
        try:
            self.application().view.show_view("Arranger")
            return {"view": "Arranger"}
        except Exception as e:
            self.log_message("Error switching to arrangement view: " + str(e))
            raise


    def _get_arrangement_clips(self, track_index):
        """Return all clips placed in the Arrangement timeline for a track.

        Each clip dict contains:
          name, start_time, end_time, length, color,
          is_midi_clip, is_audio_clip, is_playing
        """
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")

            track = self._song.tracks[track_index]
            clips = []

            # track.arrangement_clips is available in Live 11 / 12
            for clip in track.arrangement_clips:
                clips.append({
                    "name": clip.name,
                    "start_time": clip.start_time,
                    "end_time": clip.end_time,
                    "length": clip.length,
                    "color": clip.color,
                    "is_midi_clip": clip.is_midi_clip,
                    "is_audio_clip": clip.is_audio_clip,
                    "is_playing": clip.is_playing,
                    "target_id": self._identity_for(clip),
                    "clip_index": len(clips),
                    "looping": bool(getattr(clip, "looping", False)),
                })

            return {
                "track_index": track_index,
                "track_name": track.name,
                "target_id": self._identity_for(track),
                "clip_count": len(clips),
                "clips": clips
            }
        except Exception as e:
            self.log_message("Error getting arrangement clips: " + str(e))
            raise

    def _clear_notes_from_clip(self, track_index, clip_index):
        """Remove all MIDI notes from a Session clip.

        Pairs with _add_notes_to_clip to make a real replace (clear, then add),
        which the write-only API otherwise can't do. Counts notes first so the
        result can report how many were removed.
        """
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")

            track = self._song.tracks[track_index]

            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")

            clip_slot = track.clip_slots[clip_index]

            if not clip_slot.has_clip:
                raise Exception("No clip in slot")

            clip = clip_slot.clip

            if not clip.is_midi_clip:
                raise Exception("Clip is not a MIDI clip; no notes to clear")

            self._checked_midi_clip_type_for_write(clip)

            length = clip.length

            # Count existing notes for the report (best-effort; never fatal).
            cleared = 0
            try:
                getter = getattr(clip, "get_notes_extended", None)
                if getter is not None:
                    cleared = len(list(getter(0, 128, 0.0, length)))
                else:
                    cleared = len(list(clip.get_notes(0.0, 0, length, 128)))
            except Exception:
                cleared = 0

            # Remove every note across the full pitch/time range. Prefer the
            # modern API (Live 11+); fall back to the legacy signature. Argument
            # order mirrors the get/remove _extended family:
            #   remove_notes_extended(from_pitch, pitch_span, from_time, time_span)
            # vs the legacy remove_notes(from_time, from_pitch, time_span, pitch_span).
            remover = getattr(clip, "remove_notes_extended", None)
            if remover is not None:
                remover(0, 128, 0.0, length)
            else:
                clip.remove_notes(0.0, 0, length, 128)

            return {
                "track_index": track_index,
                "clip_index": clip_index,
                "clip_name": clip.name,
                "cleared_count": cleared,
            }
        except Exception as e:
            self.log_message("Error clearing notes from clip: " + str(e))
            raise


    def _duplicate_session_clip_to_arrangement(self, track_index, clip_index, destination_time):
        """Copy a Session-view clip into the Arrangement timeline.

        Uses the real Live API:
          track.duplicate_clip_to_arrangement(clip, destination_time)

        Available in Live 11 / 12.  destination_time is in beats from the
        start of the arrangement.
        """
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")

            track = self._song.tracks[track_index]

            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip slot index out of range")

            clip_slot = track.clip_slots[clip_index]

            if not clip_slot.has_clip:
                raise Exception(
                    "No clip in slot " + str(clip_index) +
                    " on track " + str(track_index)
                )

            clip = clip_slot.clip
            result = {
                "success": True,
                "track_index": track_index,
                "track_name": track.name,
                "clip_name": clip.name,
                "destination_time": destination_time
            }
            try:
                self._arrangement_clips(track)
            except ValueError:
                # A host that cannot list arrangement clips: copy as before.
                track.duplicate_clip_to_arrangement(clip, float(destination_time))
                return result
            start = finite_number(destination_time, "destination_time", 0, 1e7)
            # Live overwrites whatever the copy lands on; refuse that instead.
            self._arrangement_require_free(track, start, start + float(clip.length))
            made = self._keeping_playhead(lambda: self._arrangement_copy(track, clip, start))
            result.update(self._arrangement_record(track, track_index, made))
            result["clip_name"] = clip.name
            return result
        except Exception as e:
            self.log_message("Error duplicating clip to arrangement: " + str(e))
            raise

    def _create_locator(self, name, time_val):
        """Move, toggle and discover on separate ticks; never toggle an existing cue."""
        target = finite_number(time_val, "time", 0, 1e9)
        if not isinstance(name, str) or len(name) > 256:
            raise ValueError("Locator name must be a string of at most 256 characters")
        song = self._song
        if song.is_playing:
            raise ValueError("Stop playback before creating a locator")
        original = float(song.current_song_time)
        # A playhead write shows a tick later. Right after another locator the
        # playhead still reads that locator's beat; return to where it was
        # before that one, not to there.
        returning = getattr(self, "_playhead_return", None)
        if (returning is not None and abs(original - returning[1]) < 1e-3
                and _command_clock() - returning[2] <= CHANGE_ECHO_WINDOW):
            original = returning[0]
        existing = [cue for cue in song.cue_points if abs(cue.time - target) < 1e-3]
        if len(existing) > 1:
            raise ValueError("Multiple locators at this time")
        if existing:
            apply_changes([(existing[0], "name", name)])
            return {"success": True, "time": existing[0].time, "name": existing[0].name, "created": False}
        state = {"phase": "position", "cue": None, "toggled": False}
        before = list(song.cue_points)
        # Live refuses a playhead past the end of the song, so a locator out
        # there needs the song made longer first: a temporary clip on any
        # track does it, and the locator then keeps the song that long.
        carrier = {"track": None, "before": []}
        try:
            length = float(song.song_length)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            length = None
        if length is not None and target > length:
            usable = [t for t in song.tracks if not getattr(t, "is_foldable", False) and not getattr(t, "is_frozen", False)]
            usable.sort(key=lambda t: not getattr(t, "has_midi_input", False))
            if not usable:
                raise CommandFailure("no_carrier", "A locator past the end of the song (beat %g; the song ends at %g) needs a "
                                     "MIDI or audio track to hold a temporary clip. Add a track, or place a clip that reaches "
                                     "that beat" % (target, length))
            carrier["track"], carrier["before"] = usable[0], list(usable[0].arrangement_clips)
            if getattr(usable[0], "has_midi_input", False):
                usable[0].create_midi_clip(target, 4.0)
            else:
                usable[0].create_audio_clip(self._silence_file(), target)
            state["phase"] = "extend"
        def remove_carrier():
            track = carrier["track"]
            if track is None:
                return
            carrier["track"] = None
            for clip in list(track.arrangement_clips):
                if abs(clip.start_time - target) < 1e-3 and not any(same_live_object(clip, old) for old in carrier["before"]):
                    track.delete_clip(clip)
        def cleanup(failed):
            # A cue toggle has no object-specific delete API. Only undo our cue
            # while both its identity and the stopped playhead remain owned.
            try:
                if failed and state["toggled"]:
                    matches = [cue for cue in song.cue_points if abs(cue.time - target) < 1e-3]
                    owned = [cue for cue in matches if not any(same_live_object(cue, old) for old in before)]
                    if matches:
                        if (len(matches) != 1 or len(owned) != 1 or song.is_playing or
                                abs(song.current_song_time - target) >= 1e-3):
                            raise CommandFailure("rollback_incomplete", "Created locator could not be safely removed; inspect the set")
                        song.set_or_delete_cue()
            finally:
                try:
                    if not song.is_playing and abs(song.current_song_time - target) < 1e-3:
                        song.current_song_time = original
                        self._playhead_return = (original, target, _command_clock())
                finally:
                    remove_carrier()
        def step():
            if song.is_playing:
                raise CommandFailure("state_changed", "Playback started during locator creation")
            if state["phase"] == "extend":
                if float(song.song_length) < target:
                    return _WAIT_FOR_TICK
                song.current_song_time = target
                state["phase"] = "position"
                return _WAIT_FOR_TICK
            if state["phase"] == "position":
                if abs(song.current_song_time - target) >= 1e-3:
                    return _WAIT_FOR_TICK
                if any(abs(cue.time - target) < 1e-3 for cue in song.cue_points):
                    raise CommandFailure("state_changed", "A locator appeared before creation")
                state["toggled"] = True
                song.set_or_delete_cue()
                state["phase"] = "lookup"
                return _WAIT_FOR_TICK
            matches = [cue for cue in song.cue_points if abs(cue.time - target) < 1e-3 and
                       not any(same_live_object(cue, old) for old in before)]
            if not matches:
                return _WAIT_FOR_TICK
            if len(matches) != 1:
                raise CommandFailure("ambiguous_target", "Cannot identify created locator")
            cue = matches[0]
            apply_changes([(cue, "name", name)])
            return {"success": True, "time": cue.time, "name": cue.name, "created": True}
        try:
            if state["phase"] != "extend":
                song.current_song_time = target
        except Exception:
            cleanup(True)
            raise
        return DeferredOperation(step, cleanup, max_ticks=30)

    def _get_locators(self, params):
        return {"locators": [self._target_record(cue, cue_index=i, time=float(cue.time)) for i, cue in enumerate(self._song.cue_points[:1024])]}



    # ── Browser implementations ───────────────────────────────────────────────

    def _get_browser_item(self, uri, path):
        """Get a browser item by URI or path"""
        try:
            # Access the application's browser instance instead of creating a new one
            app = self.application()
            if not app:
                raise RuntimeError("Could not access Live application")
                
            result = {
                "uri": uri,
                "path": path,
                "found": False
            }
            
            # Try to find by URI first if provided
            if uri:
                item = self._find_browser_item_by_uri(app.browser, uri)
                if item:
                    result["found"] = True
                    result["item"] = {
                        "name": item.name,
                        "is_folder": item.is_folder,
                        "is_device": item.is_device,
                        "is_loadable": item.is_loadable,
                        "uri": item.uri
                    }
                    return result
            
            # If URI not provided or not found, try by path
            if path:
                # Parse the path and navigate to the specified item
                path_parts = path.split("/")
                
                # Determine the root based on the first part
                current_item = None
                if path_parts[0].lower() == "instruments":
                    current_item = app.browser.instruments
                elif path_parts[0].lower() == "sounds":
                    current_item = app.browser.sounds
                elif path_parts[0].lower() == "drums":
                    current_item = app.browser.drums
                elif path_parts[0].lower() == "audio_effects":
                    current_item = app.browser.audio_effects
                elif path_parts[0].lower() == "midi_effects":
                    current_item = app.browser.midi_effects
                else:
                    # Default to instruments if not specified
                    current_item = app.browser.instruments
                    # Don't skip the first part in this case
                    path_parts = ["instruments"] + path_parts
                
                # Navigate through the path
                for i in range(1, len(path_parts)):
                    part = path_parts[i]
                    if not part:  # Skip empty parts
                        continue
                    
                    found = False
                    for child in current_item.children:
                        if child.name.lower() == part.lower():
                            current_item = child
                            found = True
                            break
                    
                    if not found:
                        result["error"] = "Path part '{0}' not found".format(part)
                        return result
                
                # Found the item
                result["found"] = True
                result["item"] = {
                    "name": current_item.name,
                    "is_folder": current_item.is_folder,
                    "is_device": current_item.is_device,
                    "is_loadable": current_item.is_loadable,
                    "uri": current_item.uri
                }
            
            return result
        except Exception as e:
            self._log_command_error("Error getting browser item", e)
            raise   
    
    
    
    def _load_instrument_or_effect(self, track_index, uri, track_type="track"):
        """Load an instrument or effect onto a track by its browser URI.

        The command dispatcher above calls this method, but it was never
        defined — and "load_instrument_or_effect" was missing from the list of
        main-thread commands as well, so the command fell through to the final
        "Unknown command" branch. Loading a device is exactly what
        _load_browser_item does, so delegate to it; the only difference is the
        parameter name the MCP server uses ("uri" vs "item_uri").
        """
        return self._load_browser_item(track_index, uri, track_type)

    def _load_browser_item(self, track_index, item_uri, track_type="track"):
        tracks = self._track_list(track_type)
        track = tracks[strict_index(track_index, "track_index", len(tracks))]
        tracks_before = list(self._song.tracks)
        app = self.application()
        item = self._find_browser_item_by_uri(app.browser, item_uri)
        if item is None or not getattr(item, "is_loadable", False):
            raise ValueError("Browser item is unavailable or not loadable")
        before = list(track.devices)
        if len(before) > 128:
            raise ValueError("Device chain exceeds completion-check bound")
        def fingerprint(devices):
            # Names and the variation count as well as values: a rack that takes
            # the place of another is the same device object, and its macros
            # can sit where the old ones did.
            return [(str(d.name), getattr(d, "variation_count", None),
                     tuple((str(p.name), float(p.value)) for p in list(d.parameters)[:256])) for d in devices]
        old_values = fingerprint(before)
        view = self._song.view
        selected = view.selected_track
        def cleanup(failed):
            if same_live_object(view.selected_track, track):
                view.selected_track = selected
        def step():
            if not any(same_live_object(track, current) for current in self._track_list(track_type)):
                raise CommandFailure("stale_target", "Load target disappeared")
            after = list(track.devices)
            changed = len(after) != len(before) or any(not same_live_object(a, b) for a, b in zip(after, before))
            if not changed and fingerprint(after) == old_values:
                # Live answers an item the target cannot hold (an instrument on a
                # return, say) by making a new track for it.
                stray = [str(t.name) for t in self._song.tracks
                         if not any(same_live_object(t, old) for old in tracks_before)]
                if stray:
                    raise CommandFailure(
                        "loaded_elsewhere",
                        "Live did not load the item on the requested track; it created a new track instead ("
                        + ", ".join(stray) + "). Nothing was removed: undo takes the new track back if no other edit has followed",
                        {"new_tracks": stray})
                return _WAIT_FOR_TICK
            return {"loaded": True, "settled": True, "item_name": item.name,
                    "track_name": track.name, "track_type": track_type, "uri": item_uri,
                    "new_devices": [d.name for d in after if not any(same_live_object(d, old) for old in before)]}
        try:
            view.selected_track = track
            app.browser.load_item(item)
        except Exception:
            cleanup(True)
            raise
        # No change is not proof of completion (including identical preset reload).
        return DeferredOperation(step, cleanup, max_ticks=50)


    
    # Substring markers that point a URI at a likely root. Unmatched URIs fall
    # back to the default search order.
    _URI_ROOT_HINTS = (
        ('plugins',       ('vst:', 'vst3:', 'au:', 'query:plugins', 'plugin#')),
        ('max_for_live',  ('max for live', 'maxforlive', 'm4l', 'query:max')),
        ('user_library',  ('user library', 'userlibrary', 'query:user library', 'query:user-library')),
        ('packs',         ('query:packs', '/packs/')),
        ('samples',       ('query:samples', 'sample:', '/samples/')),
        ('drums',         ('query:drums', '/drums/')),
        ('instruments',   ('query:instruments', '/instruments/')),
        ('sounds',        ('query:sounds', '/sounds/')),
        ('audio_effects', ('query:audio effects', 'audioeffects', '/audio_effects/')),
        ('midi_effects',  ('query:midi effects', 'midieffects', '/midi_effects/')),
    )

    def _order_roots_by_uri(self, roots, uri):
        """Reorder ``roots`` so the URI's likely root is walked first."""
        if not isinstance(uri, (bytes, str)) or not uri:
            return roots
        lowered = uri.lower()
        for attr, markers in self._URI_ROOT_HINTS:
            if any(m in lowered for m in markers):
                head = [(a, r) for (a, r) in roots if a == attr]
                tail = [(a, r) for (a, r) in roots if a != attr]
                return head + tail
        return roots

    def _find_browser_item_by_uri(self, browser_or_item, uri, max_depth=10, current_depth=0):
        """Find a browser item by its URI.

        Top-level lookups are memoised on ``self._uri_cache`` so repeated
        loads of the same URI don't re-walk the entire browser tree.
        """
        if current_depth == 0:
            cache = getattr(self, '_uri_cache', None)
            if cache is None:
                self._uri_cache = cache = {}
            if uri in cache:
                return cache[uri]
            result = self._walk_browser_for_uri(browser_or_item, uri, max_depth, 0)
            if result is not None:
                cache[uri] = result
            return result
        return self._walk_browser_for_uri(browser_or_item, uri, max_depth, current_depth)

    def _walk_browser_for_uri(self, browser_or_item, uri, max_depth, current_depth):
        """Recursive walk used by :py:meth:`_find_browser_item_by_uri`."""
        try:
            # Check if this is the item we're looking for
            if hasattr(browser_or_item, 'uri') and browser_or_item.uri == uri:
                return browser_or_item

            # Stop recursion if we've reached max depth
            if current_depth >= max_depth:
                return None

            # Check if this is a browser with root categories
            if hasattr(browser_or_item, 'instruments'):
                roots = [
                    ('instruments', browser_or_item.instruments),
                    ('sounds', browser_or_item.sounds),
                    ('drums', browser_or_item.drums),
                    ('audio_effects', browser_or_item.audio_effects),
                    ('midi_effects', browser_or_item.midi_effects),
                ]
                for extra_attr in ('plugins', 'max_for_live', 'user_library', 'packs', 'samples'):
                    if hasattr(browser_or_item, extra_attr):
                        try:
                            roots.append((extra_attr, getattr(browser_or_item, extra_attr)))
                        except (AttributeError, RuntimeError) as e:
                            self.log_message("Could not access browser.{0}: {1}".format(extra_attr, str(e)))

                for _attr, category in self._order_roots_by_uri(roots, uri):
                    item = self._find_browser_item_by_uri(category, uri, max_depth, current_depth + 1)
                    if item:
                        return item

                return None

            # Check if this item has children
            if hasattr(browser_or_item, 'children') and browser_or_item.children:
                for child in browser_or_item.children:
                    item = self._find_browser_item_by_uri(child, uri, max_depth, current_depth + 1)
                    if item:
                        return item

            return None
        except Exception as e:
            self.log_message("Error finding browser item by URI: {0}".format(str(e)))
            return None
    
    # Helper methods

    def _find_blend_parameter(self, device):
        """Find Dry/Wet, Mix, or Amount on a device for Magnitude mapping."""
        preferred = ("Dry/Wet", "Dry Wet", "Mix", "Amount")
        by_name = {}
        for param in device.parameters:
            try:
                by_name[param.name] = param
            except Exception:
                continue
        for name in preferred:
            if name in by_name:
                return by_name[name], name
        # Case-insensitive fallback
        lowered = dict((k.lower(), (v, k)) for k, v in by_name.items())
        for name in preferred:
            hit = lowered.get(name.lower())
            if hit:
                return hit[0], hit[1]
        return None, None

    def _inspect_rack(self, track_index, device_index=0):
        """Inspect a rack's nested devices and blend parameters."""
        if track_index < 0 or track_index >= len(self._song.tracks):
            raise IndexError("Track index out of range")
        track = self._song.tracks[track_index]
        if device_index < 0 or device_index >= len(track.devices):
            raise IndexError("Device index out of range")
        rack = track.devices[device_index]
        if not getattr(rack, "can_have_chains", False):
            raise ValueError("Device '{0}' is not a rack".format(rack.name))

        devices_info = []
        for chain_index, chain in enumerate(rack.chains):
            for nested in chain.devices:
                blend, blend_name = self._find_blend_parameter(nested)
                param_names = []
                try:
                    param_names = [p.name for p in nested.parameters]
                except Exception:
                    pass
                devices_info.append({
                    "chain_index": chain_index,
                    "name": nested.name,
                    "class_name": nested.class_name,
                    "blend_param": blend_name,
                    "parameters": param_names,
                })

        return {
            "track_index": track_index,
            "device_index": device_index,
            "rack_name": rack.name,
            "has_macro_map": hasattr(rack, "macro_map"),
            "has_rename_macro": hasattr(rack, "rename_macro"),
            "macros_mapped": list(getattr(rack, "macros_mapped", [])),
            "devices": devices_info,
        }

    def _map_rack_magnitude(self, track_index, device_index=0, macro_name="Magnitude"):
        """Rename Macro 1 and map nested Dry/Wet (or Mix/Amount) params to it."""
        if track_index < 0 or track_index >= len(self._song.tracks):
            raise IndexError("Track index out of range")
        track = self._song.tracks[track_index]
        if device_index < 0 or device_index >= len(track.devices):
            raise IndexError("Device index out of range")
        rack = track.devices[device_index]
        if not getattr(rack, "can_have_chains", False):
            raise ValueError("Device '{0}' is not a rack".format(rack.name))
        if not hasattr(rack, "macro_map"):
            raise RuntimeError(
                "RackDevice.macro_map is unavailable in this Live version")

        # Ensure at least one macro is visible
        try:
            visible = int(getattr(rack, "visible_macro_count", 1) or 1)
            while visible < 1 and hasattr(rack, "add_macro"):
                rack.add_macro()
                visible = int(rack.visible_macro_count)
        except Exception as e:
            self.log_message("Could not adjust visible macros: {0}".format(e))

        if hasattr(rack, "rename_macro"):
            rack.rename_macro(0, macro_name)
        else:
            # Fallback: Macro 1 is usually parameters[1] (0 = Device On)
            try:
                if len(rack.parameters) > 1:
                    rack.parameters[1].name = macro_name
            except Exception:
                pass

        mapped = []
        skipped = []
        for chain_index, chain in enumerate(rack.chains):
            for nested in chain.devices:
                blend, blend_name = self._find_blend_parameter(nested)
                if not blend:
                    skipped.append({
                        "device": nested.name,
                        "reason": "no Dry/Wet, Mix, or Amount parameter",
                    })
                    continue
                try:
                    rack.macro_map(0, blend)
                    mapped.append({
                        "device": nested.name,
                        "parameter": blend_name,
                        "chain_index": chain_index,
                    })
                except Exception as e:
                    skipped.append({
                        "device": nested.name,
                        "parameter": blend_name,
                        "reason": str(e),
                    })

        return {
            "rack_name": rack.name,
            "macro_name": macro_name,
            "macro_index": 0,
            "mapped": mapped,
            "skipped": skipped,
            "macros_mapped": list(getattr(rack, "macros_mapped", [])),
        }
    
    def _get_device_type(self, device):
        """Get the type of a device"""
        try:
            # Simple heuristic - in a real implementation you'd look at the device class
            if device.can_have_drum_pads:
                return "drum_machine"
            elif device.can_have_chains:
                return "rack"
            elif "instrument" in device.class_display_name.lower():
                return "instrument"
            elif "audio_effect" in device.class_name.lower():
                return "audio_effect"
            elif "midi_effect" in device.class_name.lower():
                return "midi_effect"
            else:
                return "unknown"
        except:
            return "unknown"

    # ── Passive human-UI listeners ──────────────────────────────────────────────

    def _enqueue_passive(self, event_type, detail=None, track_index=None, clip_index=None):
        """Append a coarse human-UI event (capped FIFO)."""
        evt = {
            "type": event_type,
            "ts": time.time(),
            "track_index": track_index,
            "clip_index": clip_index,
            "detail": detail if detail is not None else {},
            # A hint, not proof. Live reports a command's own edit shortly
            # after the command returns, so the window is by time; an edit the
            # user makes in that same moment is marked too.
            "near_command": (getattr(self, "_writing", 0) > 0 or
                             _command_clock() - getattr(self, "_write_ended", float("-inf")) <= CHANGE_ECHO_WINDOW),
        }
        with self._passive_lock:
            self._passive_seq = evt["seq"] = getattr(self, "_passive_seq", 0) + 1
            events = self._passive_events
            same = ("type", "track_index", "clip_index", "near_command")
            if events and all(events[-1][key] == evt[key] for key in same):
                # A dragged fader fires on every step; keep where it ended up.
                events[-1] = evt
                return
            events.append(evt)
            if len(events) > self._passive_max:
                self._passive_floor = events[-self._passive_max - 1]["seq"]
                self._passive_events = events[-self._passive_max:]

    def _drain_passive_events(self):
        """Return and clear the passive event queue (called by MCP poller)."""
        with self._passive_lock:
            events = list(self._passive_events)
            self._passive_events = []
            if events:
                self._passive_floor = events[-1]["seq"]
        return {"events": events, "count": len(events)}

    # ── Building device chains ───────────────────────────────────────────────

    def _chain_holder(self, track, chain_path):
        """The track, or the rack chain at chain_path (device, chain, device, chain ...)."""
        if not isinstance(chain_path, list) or len(chain_path) % 2 or len(chain_path) > 8:
            raise ValueError("chain_path must be an even-length list of device/chain indices, at most 8")
        holder = track
        for offset in range(0, len(chain_path), 2):
            devices = holder.devices
            device = devices[strict_index(chain_path[offset], "device_index", len(devices))]
            if not getattr(device, "can_have_chains", False): raise ValueError("Device has no chains")
            chains = device.chains
            holder = chains[strict_index(chain_path[offset + 1], "chain_index", len(chains))]
        return holder

    def _new_device_report(self, holder, parent_path, before):
        """Deferred: find the one device that was not in the holder before."""
        def report():
            fresh = [(i, d) for i, d in enumerate(holder.devices) if not any(same_live_object(d, old) for old in before)]
            if not fresh:
                return _WAIT_FOR_TICK
            if len(fresh) != 1:
                raise CommandFailure("ownership_unknown", "Cannot identify the new device; read the device chain before retrying")
            position, device = fresh[0]
            path = parent_path + [position]
            return self._target_record(device, device_path=path, class_name=str(device.class_name),
                                       devices=self._sibling_devices(holder, path))
        return DeferredOperation(report, max_ticks=10)

    def _cmd_edit_device(self, params):
        action = params.get("action")
        if action not in EDIT_DEVICE_ACTIONS:
            raise ValueError("action must be one of " + ", ".join(EDIT_DEVICE_ACTIONS))
        self._check_safety("edit_device", category=self._safety_category("edit_device", params))
        if action == "insert":
            if set(params) - {"action", "track_index", "track_type", "target_id", "expected_track_name", "chain_path", "device_name", "index"}:
                raise ValueError("Unknown device edit field")
            track, kind, _ = self._resolve_track(params, True)
            chain_path = params.get("chain_path", [])
            holder = self._chain_holder(track, chain_path)
            name = params.get("device_name")
            if not isinstance(name, str) or not 1 <= len(name) <= 128:
                raise ValueError("device_name must be the name of one of Live's own devices, such as 'Utility'")
            if not callable(getattr(holder, "insert_device", None)):
                raise ValueError("Inserting a device by name is unsupported on this host; load it from the browser instead")
            before = list(holder.devices)
            index = -1 if "index" not in params else strict_index(params["index"], "index", len(before) + 1)
            holder.insert_device(name, index)
            return self._new_device_report(holder, list(chain_path), before)
        if set(params) - DEVICE_SELECTOR_FIELDS - {"action", "name"}:
            raise ValueError("Unknown device edit field")
        track, device, path = self._resolve_device(params, True)
        holder = self._device_holder(track, path)
        if action == "duplicate":
            if "name" in params: raise ValueError("duplicate takes no name")
            before = list(holder.devices)
            holder.duplicate_device(path[-1])
            return self._new_device_report(holder, path[:-1], before)
        name = params.get("name")
        if not isinstance(name, str) or len(name) > 256:
            raise ValueError("name must be a string of at most 256 characters")
        return self._transaction([(device, "name", name)], lambda: self._target_record(
            device, device_path=path, class_name=str(device.class_name)))

    def _rack_summary(self, rack, path):
        result = self._target_record(rack, device_path=path, class_name=str(rack.class_name))
        result["chains"] = [self._target_record(chain, chain_index=i) for i, chain in enumerate(list(rack.chains)[:64])]
        for key in ("visible_macro_count", "variation_count", "selected_variation_index"):
            try: result[key] = int(getattr(rack, key))
            except (AttributeError, RuntimeError, TypeError, ValueError): result[key] = None
        try: result["chain_selector"] = float(rack.chain_selector.value)
        except (AttributeError, RuntimeError, TypeError, ValueError): result["chain_selector"] = None
        mapped = list(getattr(rack, "macros_mapped", ()))
        parameters = rack.parameters
        result["macros"] = [
            {"parameter_index": i, "name": str(parameters[i].name), "value": float(parameters[i].value),
             "mapped": bool(mapped[i - 1]) if i - 1 < len(mapped) else None}
            for i in range(1, min(len(parameters), 1 + (result["visible_macro_count"] or 0)))]
        return result

    def _cmd_edit_rack(self, params):
        action = params.get("action")
        if action not in EDIT_RACK_ACTIONS:
            raise ValueError("action must be one of " + ", ".join(EDIT_RACK_ACTIONS))
        if set(params) - DEVICE_SELECTOR_FIELDS - {"action", "index", "name", "variation_index", "value"}:
            raise ValueError("Unknown rack edit field")
        self._check_safety("edit_rack", category=self._safety_category("edit_rack", params))
        track, rack, path = self._resolve_device(params, True)
        if not getattr(rack, "can_have_chains", False): raise ValueError("Selected device is not a rack")
        summary = lambda: self._rack_summary(rack, path)
        if action == "insert_chain":
            name = params.get("name")
            if name is not None and (not isinstance(name, str) or len(name) > 256):
                raise ValueError("name must be a string of at most 256 characters")
            before = list(rack.chains)
            index = -1 if "index" not in params else strict_index(params["index"], "index", len(before) + 1)
            rack.insert_chain(index)
            fresh = [chain for chain in rack.chains if not any(same_live_object(chain, old) for old in before)]
            if len(fresh) != 1:
                raise CommandFailure("ownership_unknown", "Cannot identify the new chain; read the rack before retrying")
            if name is not None:
                fresh[0].name = name
            return DeferredOperation(summary)
        if action in ("add_macro", "remove_macro", "store_variation"):
            getattr(rack, action)()
            return DeferredOperation(summary)
        if action == "set_chain_selector":
            selector = rack.chain_selector
            value = finite_number(params.get("value"), "value", selector.min, selector.max)
            return self._transaction([(selector, "value", value)], summary)
        # Seen on Live 12.4.1: recalling a variation changes only macros that are mapped to something.
        wanted = strict_index(params.get("variation_index"), "variation_index", int(rack.variation_count))
        rack.selected_variation_index = wanted
        state = {"done": False}
        def step():
            if not state["done"]:
                if int(rack.selected_variation_index) != wanted:
                    return _WAIT_FOR_TICK
                getattr(rack, "recall_selected_variation" if action == "recall_variation" else "delete_selected_variation")()
                state["done"] = True
                return _WAIT_FOR_TICK
            return summary()
        return DeferredOperation(step, max_ticks=10)

    def _device_properties(self, device):
        """Plain-valued settings of this device class that are not parameters."""
        found = []
        for name in sorted(dir(device)):
            if (name.startswith("_") or "listener" in name or name in DEVICE_GENERIC_ATTRIBUTES
                    or name.endswith("_list")):
                continue
            try:
                value = getattr(device, name)
            except Exception:
                continue
            if isinstance(value, bool): item = {"name": name, "value": value, "type": "boolean"}
            elif isinstance(value, int): item = {"name": name, "value": int(value), "type": "integer"}
            elif isinstance(value, float) and math.isfinite(value): item = {"name": name, "value": value, "type": "number"}
            elif isinstance(value, str): item = {"name": name, "value": value[:256], "type": "string"}
            else: continue
            try:
                options = getattr(device, (name[:-6] if name.endswith("_index") else name) + "_list", None)
                if options is not None and item["type"] == "integer":
                    item["options"] = [str(option)[:128] for option in list(options)[:256]]
                    item["option"] = item["options"][item["value"]] if 0 <= item["value"] < len(item["options"]) else None
            except Exception:
                pass
            found.append(item)
            if len(found) >= 128:
                break
        return found

    def _properties_record(self, device, path):
        return self._target_record(device, device_path=path, class_name=str(device.class_name),
                                   properties=self._device_properties(device))

    def _cmd_get_device_properties(self, params):
        if set(params) - DEVICE_SELECTOR_FIELDS: raise ValueError("Unknown device field")
        _, device, path = self._resolve_device(params)
        return self._properties_record(device, path)

    def _cmd_set_device_property(self, params):
        if set(params) - DEVICE_SELECTOR_FIELDS - {"property", "value", "option"}:
            raise ValueError("Unknown device edit field")
        _, device, path = self._resolve_device(params, True)
        name = params.get("property")
        known = dict((item["name"], item) for item in self._device_properties(device))
        if not isinstance(name, str) or name not in known:
            raise ValueError("'%s' is not a settable property of this device; read get_device_properties" % (name,))
        item = known[name]
        if ("value" in params) == ("option" in params):
            raise ValueError("Give exactly one of value or option")
        if "option" in params:
            if "options" not in item: raise ValueError("This property has no named choices; give value")
            matches = [i for i, option in enumerate(item["options"]) if option == params["option"]]
            if len(matches) != 1:
                raise ValueError("'%s' is not one of: %s" % (params["option"], ", ".join(item["options"][:64])))
            value = matches[0]
        else:
            value = params["value"]
            if item["type"] == "boolean":
                if type(value) is not bool: raise ValueError(name + " takes true or false")
            elif item["type"] == "integer":
                if isinstance(value, bool) or not isinstance(value, int): raise ValueError(name + " takes an integer")
                if "options" in item and not 0 <= value < len(item["options"]):
                    raise IndexError(name + " out of range: it has %d choices" % len(item["options"]))
            elif item["type"] == "number":
                value = finite_number(value, name)
            elif not isinstance(value, str) or len(value) > 256:
                raise ValueError(name + " takes a string of at most 256 characters")
        return self._transaction([(device, name, value)], lambda: self._properties_record(device, path))

    def _sidechain_switch(self, device):
        return next((p for p in list(device.parameters)[:256] if str(p.name) == "S/C On"), None)

    def _device_routing_record(self, device, path):
        result = self._target_record(device, device_path=path, class_name=str(device.class_name))
        for key in ("type", "channel"):
            options = list(getattr(device, "available_input_routing_%ss" % key))[:256]
            result["input_" + key] = str(getattr(device, "input_routing_" + key).display_name)
            result["available_input_%ss" % key] = [str(option.display_name) for option in options]
        switch = self._sidechain_switch(device)
        result["sidechain_on"] = None if switch is None else bool(switch.value)
        return result

    def _routable_device(self, params, writing):
        _, device, path = self._resolve_device(params, writing)
        if not hasattr(device, "available_input_routing_types"):
            raise ValueError("This device has no audio input of its own to route (no sidechain)")
        return device, path

    def _cmd_get_device_routing(self, params):
        if set(params) - DEVICE_SELECTOR_FIELDS: raise ValueError("Unknown device field")
        return self._device_routing_record(*self._routable_device(params, False))

    def _cmd_set_device_routing(self, params):
        if set(params) - DEVICE_SELECTOR_FIELDS - {"input_type", "input_channel", "sidechain_on"}:
            raise ValueError("Unknown device routing field")
        device, path = self._routable_device(params, True)
        if not {"input_type", "input_channel", "sidechain_on"} & set(params):
            raise ValueError("No routing change requested")
        old_type, old_channel = device.input_routing_type, device.input_routing_channel
        new_type = None
        if "input_type" in params:
            new_type = self._routing_choice(params["input_type"], list(device.available_input_routing_types)[:256])
        elif "input_channel" in params:
            self._routing_choice(params["input_channel"], list(device.available_input_routing_channels)[:256])
        switch = old_switch = None
        if "sidechain_on" in params:
            if type(params["sidechain_on"]) is not bool: raise ValueError("sidechain_on must be boolean")
            switch = self._sidechain_switch(device)
            if switch is None: raise ValueError("This device has no S/C On switch")
            old_switch = switch.value
        def restore():
            try:
                device.input_routing_type = old_type
                device.input_routing_channel = old_channel
                if switch is not None: switch.value = old_switch
                return True
            except Exception:
                return False
        if new_type is not None:
            device.input_routing_type = new_type
        if switch is not None:
            switch.value = switch.max if params["sidechain_on"] else switch.min
        state = {"channel": "input_channel" in params}
        def step():
            if state["channel"]:
                state["channel"] = False
                try:
                    # The channel list belongs to the type, so it is read after the type has changed.
                    device.input_routing_channel = self._routing_choice(
                        params["input_channel"], list(device.available_input_routing_channels)[:256])
                except Exception as error:
                    raise CommandFailure("mutation_failed", str(error), {"rollback_complete": restore()})
                return _WAIT_FOR_TICK
            return self._device_routing_record(device, path)
        return DeferredOperation(step, max_ticks=10)

    def _existing_file(self, path, label):
        if not isinstance(path, str) or not path or len(path) > 1024:
            raise ValueError(label + " must be the path of a file on the machine running Live")
        if not os.path.isabs(path):
            raise ValueError(label + " must be absolute (got: %s)" % path)
        if not os.path.isfile(path):
            raise ValueError("No such file on the machine running Live: %s" % path)
        return path

    # ── Clip properties ──────────────────────────────────────────────────────

    def _any_clip(self, params, writing):
        """A Session or Arrangement clip of any type, with its location and index."""
        track, kind, _ = self._resolve_track(params, writing)
        if kind != "track": raise ValueError("Clips require a regular track")
        location = params.get("location")
        if location not in ("session", "arrangement"):
            raise ValueError("An explicit location (session or arrangement) is required")
        if location == "session":
            slots = track.clip_slots
            index = strict_index(params.get("clip_index"), "clip_index", len(slots))
            if not slots[index].has_clip: raise ValueError("Session slot is empty")
            clip = slots[index].clip
        else:
            clips = self._arrangement_clips(track)
            index = strict_index(params.get("clip_index"), "clip_index", len(clips))
            clip = clips[index]
        self._check_identity(clip, params.get("clip_id"), False)
        self._clip_track = track
        return clip, location, index

    def _clip_properties_record(self, clip, location, index):
        out = self._target_record(clip, location=location, clip_index=index,
                                  is_midi_clip=bool(getattr(clip, "is_midi_clip", False)),
                                  is_audio_clip=bool(getattr(clip, "is_audio_clip", False)))
        def read(key, kind, source=None):
            try:
                out[key] = kind(getattr(clip, source or key))
            except (AttributeError, RuntimeError, TypeError, ValueError):
                out[key] = None
        for key in ("muted", "looping"): read(key, bool)
        for key in ("loop_start", "loop_end", "start_marker", "end_marker", "length"): read(key, float)
        read("color_index", int)
        if location == "arrangement":
            for key in ("start_time", "end_time"): read(key, float)
        if out["is_audio_clip"]:
            read("warping", bool); read("warp_mode", int); read("gain", float); read("pitch_coarse", int)
            read("pitch_fine", float); read("gain_display", str, "gain_display_string"); read("file_path", str)
            read("available_warp_modes", lambda modes: [int(mode) for mode in list(modes)[:16]])
        return out

    def _cmd_get_clip_properties(self, params):
        if set(params) - CLIP_SELECTOR_FIELDS: raise ValueError("Unknown clip field")
        return self._clip_properties_record(*self._any_clip(params, False))

    def _cmd_set_clip_properties(self, params):
        if set(params) - CLIP_SELECTOR_FIELDS - set(CLIP_PROPERTY_FIELDS): raise ValueError("Unknown clip field")
        clip, location, index = self._any_clip(params, True)
        wanted = [key for key in CLIP_PROPERTY_FIELDS if key in params]
        if not wanted: raise ValueError("No clip change requested")
        if not getattr(clip, "is_audio_clip", False):
            for key in CLIP_AUDIO_ONLY_FIELDS:
                if key in params: raise ValueError(key + " applies only to an audio clip")
        if location == "arrangement" and any(key in params for key in CLIP_SESSION_ONLY_FIELDS):
            raise ValueError("On the Arrangement a clip's length follows its loop points, and a longer clip would "
                             "overwrite its neighbour; change its length with edit_arrangement_clip trim instead")
        if location == "arrangement" and "warping" in params:
            raise ValueError("Switching warp changes the length of a clip on the Arrangement, by an amount Live "
                             "decides, and it could run over the next clip; set warp on a Session clip or before placing the file")
        values = {}
        for key in wanted:
            value = params[key]
            if key == "name":
                if not isinstance(value, str) or len(value) > 256: raise ValueError("name must be a string of at most 256 characters")
            elif key in ("muted", "looping", "warping"):
                if type(value) is not bool: raise ValueError(key + " must be true or false")
            elif key == "color_index":
                if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 69:
                    raise ValueError("color_index must be an integer 0..69")
            elif key == "pitch_coarse":
                if isinstance(value, bool) or not isinstance(value, int) or not -48 <= value <= 48:
                    raise ValueError("pitch_coarse must be an integer from -48 to 48 semitones")
            elif key == "warp_mode":
                modes = [int(mode) for mode in list(getattr(clip, "available_warp_modes", range(7)))]
                if isinstance(value, bool) or not isinstance(value, int) or value not in modes:
                    raise ValueError("warp_mode must be one of %s for this clip" % modes)
            elif key == "gain": value = finite_number(value, "gain", 0, 1)
            elif key == "pitch_fine": value = finite_number(value, "pitch_fine", -50, 50)
            else: value = finite_number(value, key)
            values[key] = value
        if (location == "arrangement" and not getattr(clip, "warping", True)
                and ("pitch_coarse" in values or "pitch_fine" in values)):
            # Seen on Live 12.4.1: an unwarped clip plays slower when pitched
            # down, so it gets longer: an octave down doubles it.
            semitones = (values.get("pitch_coarse", clip.pitch_coarse) - clip.pitch_coarse
                         + (values.get("pitch_fine", clip.pitch_fine) - clip.pitch_fine) / 100.0)
            start, length = float(clip.start_time), float(clip.end_time) - float(clip.start_time)
            longer = length * 2.0 ** (-semitones / 12.0)
            if longer > length:
                self._arrangement_require_free(self._clip_track, start, start + longer, ignore=(clip,))
        changes = [(clip, key, values[key]) for key in ("looping", "warping", "warp_mode") if key in values]
        for first, last in (("loop_start", "loop_end"), ("start_marker", "end_marker")):
            if first not in values and last not in values:
                continue
            start, end = values.get(first, float(getattr(clip, first))), values.get(last, float(getattr(clip, last)))
            if start >= end: raise ValueError("%s must be before %s" % (first, last))
            # Never let the start pass the end on the way there.
            order = (last, first) if end > float(getattr(clip, first)) else (first, last)
            changes.extend((clip, key, values[key]) for key in order if key in values)
        changes.extend((clip, key, values[key]) for key in ("name", "color_index", "muted", "gain", "pitch_coarse", "pitch_fine") if key in values)
        return self._transaction(changes, lambda: self._clip_properties_record(clip, location, index))

    # ── Automation ───────────────────────────────────────────────────────────
    # Seen on Live 12.4.1: only a Session clip can be given an envelope; an
    # Arrangement clip refuses. Copying a Session clip into the Arrangement
    # writes its envelopes onto the track for the beats it covers (only for the
    # parameters it has envelopes for), and deleting the copy leaves that
    # automation in place. So Arrangement automation is written with a
    # temporary carrier clip. Return and master tracks have no clips, so there
    # is no way to reach their automation from here.

    def _automation_parameter(self, track, kind, params):
        if ("mixer_parameter" in params) == ("parameter_index" in params):
            raise ValueError("Name the parameter in exactly one way: mixer_parameter, or device_path with parameter_index")
        if "mixer_parameter" in params:
            which = params["mixer_parameter"]
            mixer = track.mixer_device
            if which in ("volume", "panning"):
                if "send_index" in params: raise ValueError("send_index goes with mixer_parameter 'send'")
                return getattr(mixer, which)
            if which != "send":
                raise ValueError("mixer_parameter must be volume, panning or send")
            sends = list(getattr(mixer, "sends", ())) if kind != "master" else []
            return sends[strict_index(params.get("send_index"), "send_index", len(sends))]
        if "send_index" in params: raise ValueError("send_index goes with mixer_parameter 'send'")
        _, device, _ = self._resolve_device(params)
        parameters = device.parameters
        parameter = parameters[strict_index(params.get("parameter_index"), "parameter_index", len(parameters))]
        self._check_identity(parameter, params.get("parameter_id"), False)
        return parameter

    def _automation_parameter_record(self, parameter):
        return dict(self._parameter_report(parameter), name=str(parameter.name),
                    parameter_id=self._identity_for(parameter))

    def _automation_state(self, parameter):
        try:
            state = int(parameter.automation_state)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return None
        return AUTOMATION_STATES[state] if 0 <= state < len(AUTOMATION_STATES) else str(state)

    def _automation_session_clip(self, track, kind, params, writing):
        if kind != "track": raise ValueError("Clips require a regular track")
        slots = track.clip_slots
        slot = slots[strict_index(params.get("clip_index"), "clip_index", len(slots))]
        if not slot.has_clip: raise ValueError("Session slot is empty")
        self._check_identity(slot.clip, params.get("clip_id"), False)
        return slot.clip

    def _automation_events(self, params, parameter):
        raw = params.get("points")
        if not isinstance(raw, list) or not 1 <= len(raw) <= AUTOMATION_MAX_POINTS:
            raise ValueError("points must be a list of 1 to %d points" % AUTOMATION_MAX_POINTS)
        pieces = params.get("curve_points", 16)
        if isinstance(pieces, bool) or not isinstance(pieces, int) or not 2 <= pieces <= 64:
            raise ValueError("curve_points must be an integer from 2 to 64")
        if not getattr(parameter, "is_enabled", True): raise ValueError("Parameter is disabled")
        points = []
        for point in raw:
            if not isinstance(point, dict) or set(point) - {"time", "value", "display_value", "curve"}:
                raise ValueError("Each point is {time, value or display_value, optional curve}")
            if ("value" in point) == ("display_value" in point):
                raise ValueError("Give exactly one of value or display_value in each point")
            time_ = finite_number(point.get("time"), "time", 0)
            value = (finite_number(point["value"], "parameter", parameter.min, parameter.max) if "value" in point
                     else self._automation_display_value(parameter, point["display_value"]))
            if getattr(parameter, "is_quantized", False) and value != int(value):
                raise ValueError("Quantized value must be an integer")
            curve = point.get("curve", "linear")
            if curve not in AUTOMATION_CURVES:
                raise ValueError("Unknown curve; use one of " + ", ".join(AUTOMATION_CURVES))
            if points and time_ < points[-1][0]:
                raise ValueError("Points must be in time order")
            points.append((time_, value, curve))
        return expand_automation_points(points, pieces)

    def _automation_display_value(self, parameter, text):
        # Faders read "-inf dB" at the bottom, which the general display
        # search cannot step over; the dB search can.
        decibels = re.fullmatch(r"\s*(-inf|[-+]?(?:\d+(?:\.\d+)?|\.\d+))\s*dB\s*", text, re.I) if isinstance(text, str) else None
        if decibels and not getattr(parameter, "is_quantized", False):
            wanted = decibels.group(1).lower()
            return self._value_for_db(parameter, "-inf" if wanted == "-inf" else float(wanted))
        return self._value_for_display(parameter, text)

    def _envelope_event(self, time_, value):
        try:
            import Live
            return Live.Envelope.EnvelopeEvent(float(time_), float(value))
        except ImportError:
            return _EnvelopeEventStandIn(float(time_), float(value))

    def _cmd_write_automation(self, params):
        if set(params) - AUTOMATION_FIELDS - {"action", "points", "curve_points"}:
            raise ValueError("Unknown automation field")
        action = params.get("action", "write")
        if action not in ("write", "clear"): raise ValueError("action must be write or clear")
        self._check_safety("write_automation", category=self._safety_category("write_automation", params))
        track, kind, index = self._resolve_track(params, True)
        location = params.get("location")
        if location not in ("session", "arrangement"):
            raise ValueError("An explicit location (session or arrangement) is required")
        if kind != "track":
            raise ValueError("Automation needs a regular track: return and master tracks have no clips to carry it")
        parameter = self._automation_parameter(track, kind, params)
        result = {"parameter": None, "location": location}
        if action == "clear":
            if location != "session":
                raise ValueError("Live offers no call that removes Arrangement automation; write flat points over it or delete it by hand")
            if "points" in params: raise ValueError("clear takes no points")
            clip = self._automation_session_clip(track, kind, params, True)
            clip.clear_envelope(parameter)
            result.update(cleared=True, parameter=self._automation_parameter_record(parameter))
            return result
        if location == "session":
            clip = self._automation_session_clip(track, kind, params, True)
            events = self._automation_events(params, parameter)
            end = max(float(getattr(clip, "loop_end", 0.0)), float(getattr(clip, "end_marker", 0.0)))
            if events[-1][0] > end + ARRANGEMENT_EPSILON:
                raise ValueError("Every point must be inside the clip (0 to %g beats)" % end)
            envelope = clip.automation_envelope(parameter)
            if envelope is None:
                envelope = clip.create_automation_envelope(parameter)
            self._write_envelope(envelope, events, 0.0)
            put_back = None
        else:
            if "clip_index" in params or "clip_id" in params:
                raise ValueError("Arrangement automation is addressed by song beats, not by a clip")
            events = self._automation_events(params, parameter)
            if events[-1][0] - events[0][0] < MIN_ARRANGEMENT_CLIP_LENGTH:
                raise ValueError("Arrangement automation needs at least two points at different times")
            put_back = self._keeping_playhead(lambda: self._write_arrangement_automation(track, parameter, events))
        state = self._automation_state(parameter)
        result.update(parameter=self._automation_parameter_record(parameter), points_written=len(events),
                      first_time=events[0][0], last_time=events[-1][0], automation_state=state)
        if put_back is not None:
            result.update(clips_put_back=put_back, automated=state not in (None, "none"))
        return result

    def _write_envelope(self, envelope, events, origin):
        first, last = events[0][0] - origin, events[-1][0] - origin
        envelope.delete_events_in_range(first - ARRANGEMENT_EPSILON, last + ARRANGEMENT_EPSILON)
        for time_, value in events:
            envelope.create_event(self._envelope_event(time_ - origin, value))

    def _silence_file(self):
        """A tenth of a second of silence: the carrier clip on an audio track."""
        import struct
        import tempfile
        folder = os.path.join(tempfile.gettempdir(), "ableton-mcp")
        path = os.path.join(folder, "silence.wav")
        data = b"\x00\x00" * 4410
        if not os.path.isfile(path) or os.path.getsize(path) != 44 + len(data):
            if not os.path.isdir(folder):
                os.makedirs(folder)
            with open(path, "wb") as handle:
                handle.write(b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt "
                             + struct.pack("<IHHIIHH", 16, 1, 1, 44100, 88200, 2, 16)
                             + b"data" + struct.pack("<I", len(data)) + data)
        return path

    def _arrangement_place(self, track, clip, start):
        """Copy clip to start, on top of whatever is there, and return the copy."""
        length = float(clip.length)
        placed = track.duplicate_clip_to_arrangement(clip, float(start))
        if placed is not None:
            return placed
        for current in self._arrangement_clips(track):
            if abs(current.start_time - start) < ARRANGEMENT_EPSILON and abs(current.end_time - start - length) < 1e-3:
                return current
        raise CommandFailure("ownership_unknown", "Cannot identify the copied clip; inspect the set before retrying")

    def _write_arrangement_automation(self, track, parameter, events):
        start, end = events[0][0], events[-1][0]
        length = end - start
        slot = next((slot for slot in list(track.clip_slots)[:1024] if not slot.has_clip), None)
        if slot is None:
            raise CommandFailure(
                "no_free_slot", "Writing Arrangement automation needs one empty Session slot on the track for a "
                "moment; add a scene (edit_structure create_scene) and try again")
        parked = []
        try:
            if getattr(track, "has_midi_input", False):
                slot.create_clip(float(length))
                carrier = slot.clip
            else:
                slot.create_audio_clip(self._silence_file())
                carrier = slot.clip
                carrier.warping = True
                carrier.looping = False
                carrier.end_marker = float(length)
                carrier.loop_end = float(length)
            if abs(float(carrier.length) - length) > 1e-3:
                raise CommandFailure("mutation_failed", "Could not make a carrier clip of %g beats" % length,
                                     {"rollback_complete": True})
            self._write_envelope(carrier.create_automation_envelope(parameter), events, start)
            in_the_way = [clip for clip in self._arrangement_clips(track)
                          if clip.start_time < end - ARRANGEMENT_EPSILON and start < clip.end_time - ARRANGEMENT_EPSILON]
            for clip in in_the_way:
                home = float(clip.start_time)
                parked.append((self._arrangement_copy(track, clip, self._arrangement_parking(track, end)), home))
            try:
                track.delete_clip(self._arrangement_place(track, carrier, start))
                while parked:
                    copy, home = parked[0]
                    self._arrangement_place(track, copy, home)
                    track.delete_clip(copy)
                    parked.pop(0)
            except CommandFailure:
                raise
            except Exception as error:
                raise CommandFailure(
                    "mutation_failed", "Writing the automation failed part-way: %s. Undo to put everything back.%s"
                    % (error, "".join(" The clip that was at beat %g is parked at beat %g." % (home, copy.start_time)
                                      for copy, home in parked)),
                    {"rollback_complete": False, "parked": [{"home": home, "parked_at": float(copy.start_time)}
                                                            for copy, home in parked]})
            return len(in_the_way)
        finally:
            if slot.has_clip:
                slot.delete_clip()

    def _cmd_get_automation(self, params):
        if set(params) - AUTOMATION_FIELDS - {"times"}:
            raise ValueError("Unknown automation field")
        track, kind, index = self._resolve_track(params)
        parameter = self._automation_parameter(track, kind, params)
        location = params.get("location")
        if location not in ("session", "arrangement"):
            raise ValueError("An explicit location (session or arrangement) is required")
        times = params.get("times")
        limit = 256 if location == "session" else 32
        if times is not None:
            if not isinstance(times, list) or not 1 <= len(times) <= limit:
                raise ValueError("times must be a list of 1 to %d beats" % limit)
            times = [finite_number(value, "time", 0) for value in times]
        record = self._automation_parameter_record(parameter)
        def point(time_, value):
            value = float(value)
            display = str(parameter.str_for_value(value)) if callable(getattr(parameter, "str_for_value", None)) else None
            return {"time": time_, "value": value, "display": display}
        if location == "session":
            clip = self._automation_session_clip(track, kind, params, False)
            envelope = clip.automation_envelope(parameter)
            if envelope is None:
                return {"has_envelope": False, "points": [], "parameter": record}
            truncated = False
            if times is None:
                end = max(float(getattr(clip, "loop_end", 0.0)), float(getattr(clip, "end_marker", 0.0)))
                times = sorted(set(float(event.time) for event in envelope.events_in_range(-1.0, end + 1.0)))
                truncated, times = len(times) > 1024, times[:1024]
            return {"has_envelope": True, "points": [point(t, envelope.value_at_time(t)) for t in times],
                    "truncated": truncated, "parameter": record}
        if times is None:
            raise ValueError("Live cannot list Arrangement automation; give the song beats to sample in times")
        song = self._song
        if getattr(song, "is_playing", False):
            raise ValueError("Stop playback first: reading Arrangement automation moves the playhead while playing is off")
        try:
            length = float(song.song_length)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            length = None
        if length is not None and max(times) > length:
            raise ValueError("Live cannot move the playhead past the end of the song, so it cannot be read there: "
                             "the song ends at beat %g and times goes to %g" % (length, max(times)))
        home = self._playhead_home()
        state = {"next": 0, "points": []}
        song.current_song_time = times[0]
        def step():
            if getattr(song, "is_playing", False):
                raise CommandFailure("execution_failed", "Playback started while sampling; the readings are incomplete")
            wanted = times[state["next"]]
            # A playhead write shows only on the next tick, and so does the value there.
            if abs(float(song.current_song_time) - wanted) > 1e-3:
                return _WAIT_FOR_TICK
            state["points"].append(point(wanted, parameter.value))
            state["next"] += 1
            if state["next"] < len(times):
                song.current_song_time = times[state["next"]]
                return _WAIT_FOR_TICK
            automation = self._automation_state(parameter)
            return {"points": state["points"], "parameter": record, "automation_state": automation,
                    "automated": automation not in (None, "none")}
        def cleanup(failed):
            if not getattr(song, "is_playing", False):
                song.current_song_time = home
                self._playhead_return = (home, times[min(state["next"], len(times) - 1)], _command_clock())
        return DeferredOperation(step, cleanup, max_ticks=3 * len(times) + 4)

    def _cmd_reload_script(self, params):
        """Re-read this file from disk and switch this instance to the new code.

        Takes no code from the caller: it loads what is installed, which a
        restart of Live would load anyway. Listeners and threads that are
        already running keep their old code until then.
        """
        import importlib
        if params:
            raise ValueError("reload_script takes no parameters")
        module = sys.modules.get(type(self).__module__)
        path = getattr(module, "__file__", None)
        if module is None or not path:
            raise CommandFailure("reload_unsupported", "This script was not loaded from a file that can be read again")
        previous = module.SCRIPT_VERSION
        try:
            # Check it parses first, so a broken file cannot half-replace the running code.
            with open(path, "rb") as source:
                compile(source.read(), path, "exec")
        except SyntaxError as error:
            raise CommandFailure("reload_failed", "The installed script does not parse (%s); the running script is unchanged" % error)
        module = importlib.reload(module)
        self.__class__ = getattr(module, type(self).__name__)
        return {"script_version": module.SCRIPT_VERSION, "previous_version": previous,
                "commands": len(module.SCRIPT_CAPABILITIES)}

    # ── Rack preset files ─────────────────────────────────────────────────────

    def _user_library(self):
        """The User Library this script is installed in (…/User Library/Remote Scripts/<name>/)."""
        folder = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        if not os.path.isdir(os.path.join(folder, "Presets")):
            raise ValueError("The User Library was not found: this needs the Remote Script installed in the User Library's "
                             "Remote Scripts folder")
        return folder

    def _preset_file(self, relative, must_exist, kind=".adg"):
        if not isinstance(relative, str) or not relative.lower().endswith(kind):
            raise ValueError("A rack preset is a .adg file" if kind == ".adg" else "A device preset is a .adv file")
        parts = relative.replace("\\", "/").split("/")
        if (os.path.isabs(relative) or ":" in relative or parts[0] != "Presets"
                or any(part in ("", ".", "..") for part in parts)):
            raise ValueError("The preset must be inside the User Library's Presets folder, given as Presets/.../name" + kind)
        library = os.path.realpath(self._user_library())
        path = os.path.realpath(os.path.join(library, *parts))
        if not path.startswith(os.path.join(library, "Presets") + os.sep):
            raise ValueError("The preset must be inside the User Library's Presets folder")
        if must_exist and not os.path.isfile(path):
            raise ValueError("No such preset in the User Library: " + relative)
        return path, parts

    def _library_audio_file(self, given):
        """A file for a device's slot as {relative, path, size, crc, copy_from}. One inside the User Library is used
        where it is; one given by a full path elsewhere is to be copied into Samples/Imported, as Live does on saving."""
        if not isinstance(given, str) or not given.strip():
            raise ValueError("Each file is a path: inside the User Library (Samples/...), or a full path on the Live machine")
        if not given.lower().endswith(DEVICE_FILE_TYPES):
            raise ValueError("%s is not an audio file a device takes (%s)" % (given, ", ".join(DEVICE_FILE_TYPES)))
        library = os.path.realpath(self._user_library())
        copy_from = None
        if os.path.isabs(given) or re.match(r"^[A-Za-z]:[\\/]", given):
            source = os.path.realpath(given)
            if source.startswith(library + os.sep):
                path = source
            else:
                copy_from, path = source, os.path.join(library, "Samples", "Imported", os.path.basename(source))
        else:
            parts = given.replace("\\", "/").split("/")
            path = os.path.realpath(os.path.join(library, *parts))
            if any(part in ("", ".", "..") for part in parts) or not path.startswith(library + os.sep):
                raise ValueError("%s is not inside the User Library" % given)
        if not os.path.isfile(copy_from or path):
            raise ValueError("No such file: " + given)
        handle = open(copy_from or path, "rb")
        try:
            head = handle.read(16384)
        finally:
            handle.close()
        size = os.path.getsize(copy_from or path)
        if size == 0:
            raise ValueError("%s is empty" % given)
        if size > RACK_PRESET_MAX_BYTES * 16:
            raise ValueError("%s is too large for a device's slot here" % given)
        crc = file_reference_crc(head)
        if copy_from is not None and os.path.exists(path):
            there = open(path, "rb")
            try:
                same = os.path.getsize(path) == size and file_reference_crc(there.read(16384)) == crc
            finally:
                there.close()
            if not same:
                raise ValueError("The User Library already holds another file named %s in Samples/Imported; rename yours"
                                 % os.path.basename(path))
            copy_from = None
        return {"relative": os.path.relpath(path, library).replace(os.sep, "/"), "path": path.replace(os.sep, "/"),
                "size": size, "crc": crc, "copy_from": copy_from}

    def _cmd_device_preset(self, params):
        """Read a Max for Live device's preset in the User Library, or write a copy with other files in its slots."""
        import gzip
        import shutil
        action = params.get("action")
        if action not in ("read", "write"):
            raise ValueError("action must be read or write")
        if set(params) - ({"action", "source"} | ({"name", "files", "replace"} if action == "write" else set())):
            raise ValueError("Unknown device preset field")
        source, parts = self._preset_file(params.get("source"), True, ".adv")
        if os.path.getsize(source) > RACK_PRESET_MAX_BYTES:
            raise ValueError("That preset is too large to read here")
        try:
            handle = gzip.open(source, "rb")
            try:
                text = handle.read(RACK_PRESET_MAX_BYTES * 16).decode("utf-8")
            finally:
                handle.close()
        except (IOError, OSError, EOFError, UnicodeDecodeError) as error:
            raise ValueError("%s cannot be read as a preset: %s" % (params.get("source"), error))
        if action == "read":
            return describe_device_preset(text)
        name, files = params.get("name"), params.get("files")
        if (not isinstance(name, str) or not name.strip() or len(name) > 120 or name.strip(" .") != name
                or re.search(r'[\\/:*?"<>|\x00-\x1f]', name)):
            raise ValueError("name must be a plain file name of 1 to 120 characters, without the .adv")
        if not isinstance(params.get("replace", False), bool):
            raise ValueError("replace must be true or false")
        if not isinstance(files, dict) or not files:
            raise ValueError("files must name at least one slot: {slot: file}")
        relative = "/".join(parts[:-1] + [name + ".adv"])
        target, _ = self._preset_file(relative, False, ".adv")
        if os.path.normcase(target) == os.path.normcase(source):
            raise ValueError("The new preset would be written over its own source; give it another name")
        slots = [entry["slot"] for entry in describe_device_preset(text)["files"]]
        for slot in files:
            if slot not in slots:
                raise ValueError("The preset has no slot named '%s'; it has: %s" % (slot, ", ".join(slots) or "none"))
        found = dict((slot, self._library_audio_file(given)) for slot, given in files.items())
        changed, described = set_preset_files(text, found)
        if os.path.exists(target) and not params.get("replace", False):
            raise ValueError("%s already exists; pass replace to write over it" % relative)
        self._check_safety("device_preset", category="structure")
        for entry in found.values():
            if entry["copy_from"]:
                folder = os.path.dirname(entry["path"])
                if not os.path.isdir(folder):
                    os.makedirs(folder)
                shutil.copyfile(entry["copy_from"], entry["path"] + ".part")
                os.rename(entry["path"] + ".part", entry["path"])
        partial = target + ".part"
        handle = gzip.open(partial, "wb")
        try:
            handle.write(changed.encode("utf-8"))
        finally:
            handle.close()
        if os.path.exists(target):
            os.remove(target)
        os.rename(partial, target)
        return dict(described, path=relative, file_name=name + ".adv", browser_path="user_library/" + "/".join(parts[:-1]))

    def _cmd_rack_preset(self, params):
        """Read a rack preset in the User Library, or write a copy with macro mappings."""
        import gzip
        action = params.get("action")
        if action not in ("read", "write"):
            raise ValueError("action must be read or write")
        if set(params) - ({"action", "source"} | ({"name", "macros", "variations", "chains", "replace", "plugins", "stamp", "modulators"} if action == "write" else set())):
            raise ValueError("Unknown rack preset field")
        if action == "write":
            name = params.get("name")
            if (not isinstance(name, str) or not name.strip() or len(name) > 120 or name.strip(" .") != name
                    or re.search(r'[\\/:*?"<>|\x00-\x1f]', name)):
                raise ValueError("name must be a plain file name of 1 to 120 characters, without the .adg")
            if not isinstance(params.get("replace", False), bool):
                raise ValueError("replace must be true or false")
        def text_of(relative):
            path, parts = self._preset_file(relative, True)
            if os.path.getsize(path) > RACK_PRESET_MAX_BYTES:
                raise ValueError("That preset is too large to read here")
            try:
                handle = gzip.open(path, "rb")
                try:
                    return path, parts, handle.read(RACK_PRESET_MAX_BYTES * 16).decode("utf-8")
                finally:
                    handle.close()
            except (IOError, OSError, EOFError, UnicodeDecodeError) as error:
                raise ValueError("%s cannot be read as a preset: %s" % (relative, error))
        source, parts, text = text_of(params.get("source"))
        if action == "read":
            return dict(describe_rack_preset(text), stamp=rack_preset_stamp(text), modulators=describe_rack_modulators(text))
        relative = "/".join(parts[:-1] + [name + ".adg"])
        target, _ = self._preset_file(relative, False)
        if os.path.normcase(target) == os.path.normcase(source):
            raise ValueError("The new preset would be written over its own source; give it another name")
        chains, mapped = params.get("chains"), text
        if chains is not None:
            if not isinstance(chains, list) or len(chains) > 128:
                raise ValueError("chains must be a list of at most 128 chains")
            pieces = {}
            for chain in chains:
                if isinstance(chain, dict) and chain.get("preset") is not None and not isinstance(chain["preset"], dict):
                    if chain["preset"] not in pieces:
                        if len(pieces) >= 16:
                            raise ValueError("Chains can be taken from at most 16 other presets at once")
                        pieces[chain["preset"]] = text_of(chain["preset"])[2]
            mapped = arrange_rack_preset(text, chains, pieces)
        plugins, patched = params.get("plugins"), []
        if plugins is not None:
            mapped, patched = patch_rack_plugins(mapped, plugins)
        modulators = params.get("modulators")
        if (chains is None and plugins is None and modulators is None) or params.get("macros") or params.get("variations"):
            mapped = map_rack_preset(mapped, params.get("macros"), params.get("variations"))
        if modulators is not None:
            mapped = modulate_rack_preset(mapped, modulators)      # after the chains are arranged: its paths count the new ones
        if "stamp" in params:
            mapped = stamp_rack_preset(mapped, params["stamp"])
        described = describe_rack_preset(mapped)              # it must still read as a preset
        if os.path.exists(target) and not params.get("replace", False):
            raise ValueError("%s already exists; pass replace to write over it" % relative)
        self._check_safety("rack_preset", category="structure")
        partial = target + ".part"
        handle = gzip.open(partial, "wb")
        try:
            handle.write(mapped.encode("utf-8"))
        finally:
            handle.close()
        if os.path.exists(target):
            os.remove(target)
        os.rename(partial, target)
        return {"path": relative, "file_name": name + ".adg", "browser_path": "user_library/" + "/".join(parts[:-1]), "kind": described["kind"],
                "macros": [macro for macro in described["macros"] if macro["targets"]], "visible_macros": described["visible_macros"],
                "variations": described["variations"], "chains": described["chains"], "plugins": patched,
                "modulators": describe_rack_modulators(mapped)}

    # ── Meters ────────────────────────────────────────────────────────────────

    def _stop_meter_watch(self):
        watch, self._meter_watch = getattr(self, "_meter_watch", None), None
        for entry in (watch or {}).get("entries", ()):
            for side, listener in entry["listeners"].items():
                try:
                    if getattr(entry["track"], "output_meter_%s_has_listener" % side)(listener):
                        getattr(entry["track"], "remove_output_meter_%s_listener" % side)(listener)
                except Exception:
                    pass                      # the track is gone; so is its listener

    # ── recording the Arrangement ────────────────────────────────────────────
    # Live has no export call. An audio track records whatever its input is,
    # and with Resampling as its input that is the main output. Recording runs
    # between two commands; what it changed on the way is put back by stop.

    def _end_recording(self):
        """Put back what start changed. Safe to call twice."""
        state, self._recording = getattr(self, "_recording", None), None
        if not state:
            return None
        song = self._song
        for change in (lambda: setattr(song, "record_mode", False),
                       lambda: setattr(state["track"], "arm", state["arm"]),
                       lambda: setattr(song, "start_time", state["marker"])):
            try:
                change()
            except Exception:
                pass
        return state

    def _cmd_record_arrangement(self, params):
        if set(params) - {"action", "track_index", "track_type", "target_id", "expected_track_name", "start", "length", "keep"}:
            raise ValueError("Unknown recording field")
        if not isinstance(params.get("keep", True), bool):
            raise ValueError("keep must be true or false")
        action, song = params.get("action"), self._song
        if action not in ("start", "stop"):
            raise ValueError("action must be start or stop")
        if action == "start":
            if getattr(self, "_recording", None):
                raise ValueError("A recording is already running; stop it first")
            track, kind, index = self._resolve_track(params, True)
            if kind != "track" or not getattr(track, "has_audio_input", False) or not getattr(track, "can_be_armed", False):
                raise ValueError("Recording needs a regular audio track that can be armed")
            if getattr(song, "is_playing", False):
                raise ValueError("Stop playback first: recording starts and stops Live itself")
            length = finite_number(params.get("length"), "length", MIN_ARRANGEMENT_CLIP_LENGTH, 1e6)
            start = finite_number(params.get("start"), "start", 0, 1e9)
            armed = [str(other.name) for other in song.tracks
                     if not same_live_object(other, track) and getattr(other, "can_be_armed", False) and other.arm]
            if armed:
                raise ValueError("Other tracks are armed and would record too; disarm them first: "
                                 + ", ".join("'%s'" % name for name in armed[:16]))
            self._arrangement_require_free(track, start, start + length)
            if getattr(song, "loop", False):
                loop_start = float(song.loop_start)
                if loop_start < start + length and start < loop_start + float(song.loop_length):
                    raise ValueError("The Arrangement loop is on and covers part of the stretch, so playback would jump back; "
                                     "switch the loop off or record elsewhere")
            self._recording = {"track": track, "arm": bool(track.arm), "marker": float(song.start_time), "from": start,
                               "home": self._playhead_home(), "known": list(self._arrangement_clips(track))}
            try:
                track.arm = True
                song.start_time = start
                song.record_mode = True
                if not song.is_playing:
                    song.start_playing()
            except Exception:
                self._end_recording()
                raise
            waited = {"ticks": 0}
            def give_up(failed=True):
                if failed:
                    try:
                        song.stop_playing()
                    except Exception:
                        pass
                    self._end_recording()
            def started():
                if song.is_playing and song.record_mode:
                    return self._target_record(track, recording=True, track_index=index, from_beat=start)
                if getattr(song, "is_counting_in", False):
                    return _WAIT_FOR_TICK              # Live's Count-In setting: playback begins when the bar is over
                waited["ticks"] += 1
                if waited["ticks"] < 20:
                    return _WAIT_FOR_TICK
                seen = "is_playing=%s, record_mode=%s, armed=%s" % (bool(song.is_playing), bool(song.record_mode), bool(track.arm))
                give_up()
                raise CommandFailure("execution_failed", "Live did not start recording (%s); everything was put back" % seen)
            return DeferredOperation(started, give_up, max_ticks=900)
        state = getattr(self, "_recording", None)
        if not state:
            raise ValueError("No recording is running; start one first")
        keep = params.get("keep", True)
        track = state["track"]
        song.stop_playing()
        waited = {"ticks": 0}
        def path_of(clip):
            try:
                return str(clip.file_path)
            except (AttributeError, RuntimeError):
                return None
        def result():
            take = waited["take"]
            index = next((i for i, current in enumerate(song.tracks) if same_live_object(current, track)), None)
            fresh = [clip for clip in self._arrangement_clips(track)
                     if not any(same_live_object(clip, known) for known in state["known"])]
            if index is None or not fresh:
                raise CommandFailure("stale_target", "The recording was made but its clip is no longer on the track")
            clip = min(fresh, key=lambda found: abs(float(found.start_time) - take["start"]))
            path = path_of(clip)
            extra = {"cropped": bool(take["cropped"] and path and path != take["path"]), "kept": keep}
            if extra["cropped"]:
                extra["recorded_file_path"] = take["path"]
            record = self._arrangement_record(track, index, clip, file_path=path, from_beat=state["from"], new_clips=take["count"], **extra)
            if not keep:
                # The take is this command's own, made a moment ago; its files stay on disk.
                track.delete_clip(clip)
            return record
        def stopped():
            if "take" in waited:                       # cropped: Live puts a new clip in its place a tick later
                waited["settle"] += 1
                return _WAIT_FOR_TICK if waited["settle"] < 3 else result()
            if song.is_playing:
                return _WAIT_FOR_TICK
            waited["ticks"] += 1
            if waited["ticks"] < 3:                    # the new clip shows a tick or two after the stop
                return _WAIT_FOR_TICK
            self._end_recording()
            moved_to = float(song.current_song_time)
            song.current_song_time = state["home"]
            self._playhead_return = (state["home"], moved_to, _command_clock())
            index = next((i for i, current in enumerate(song.tracks) if same_live_object(current, track)), None)
            if index is None:
                raise CommandFailure("stale_target", "The track that was recording is no longer in the set")
            fresh = [clip for clip in self._arrangement_clips(track)
                     if not any(same_live_object(clip, known) for known in state["known"])]
            if not fresh:
                raise CommandFailure("execution_failed", "Recording stopped but no new clip is on the track: Live did not record "
                                     "(is the track's input set, and was Arrangement record still on?)")
            clip = max(fresh, key=lambda found: float(found.end_time) - float(found.start_time))
            waited["take"] = {"path": path_of(clip), "start": float(clip.start_time), "count": len(fresh), "cropped": False}
            waited["settle"] = 0
            # Live on Windows keeps a new recording's file locked until Live closes (a save does not free it).
            # Cropping the clip makes Live write its stretch to a file of its own, which is free at once.
            if callable(getattr(clip, "crop", None)):
                try:
                    clip.crop()
                    waited["take"]["cropped"] = True
                    return _WAIT_FOR_TICK
                except Exception:
                    pass
            return result()
        return DeferredOperation(stopped, lambda failed: self._end_recording() if failed else None, max_ticks=60)

    def _cmd_watch_meters(self, params):
        """Keep the highest meter reading of each watched track, from start until read or stop."""
        if set(params) - {"action", "tracks", "reset"}:
            raise ValueError("Unknown meter watch field")
        action = params.get("action")
        if action not in METER_WATCH_ACTIONS:
            raise ValueError("action must be one of: " + ", ".join(METER_WATCH_ACTIONS))
        if action == "start":
            wanted = params.get("tracks")
            if wanted is None:
                chosen = [(kind, index, track) for kind in ("track", "return", "master")
                          for index, track in enumerate(self._track_list(kind)) if getattr(track, "has_audio_output", False)]
            else:
                if not isinstance(wanted, list) or not wanted or len(wanted) > METER_WATCH_MAX_TRACKS:
                    raise ValueError("tracks must be a list of 1 to %d tracks" % METER_WATCH_MAX_TRACKS)
                chosen = []
                for item in wanted:
                    if not isinstance(item, dict) or set(item) - {"track_index", "track_type"}:
                        raise ValueError("Each of tracks is {track_index, track_type}")
                    track, kind, index = self._resolve_track(item)
                    if not getattr(track, "has_audio_output", False):
                        raise ValueError("Track %r has no audio output to meter" % track.name)
                    chosen.append((kind, index, track))
            self._stop_meter_watch()
            entries = []
            for kind, index, track in chosen[:METER_WATCH_MAX_TRACKS]:
                entry = {"track": track, "kind": kind, "left": 0.0, "right": 0.0, "listeners": {}}
                for side in ("left", "right"):
                    def heard(entry=entry, side=side):
                        try:
                            value = float(getattr(entry["track"], "output_meter_" + side))
                        except Exception:
                            return
                        if value > entry[side]:        # also false for NaN
                            entry[side] = value
                    getattr(track, "add_output_meter_%s_listener" % side)(heard)
                    entry["listeners"][side] = heard
                entries.append(entry)
            self._meter_watch = {"entries": entries, "started": _command_clock()}
            return {"watching": len(entries), "floor_db": METER_FLOOR_DB}
        watch = getattr(self, "_meter_watch", None)
        if not watch:
            raise ValueError("No meter watch is running; start one first")
        if not isinstance(params.get("reset", False), bool):
            raise ValueError("reset must be true or false")
        def level(value):
            return None if value <= 0.0 else round(METER_FLOOR_DB + METER_SPAN_DB * min(value, 1.0), 2)
        rows = []
        for entry in watch["entries"]:
            found = [index for index, track in enumerate(self._track_list(entry["kind"])) if same_live_object(track, entry["track"])]
            if not found:
                continue                       # deleted while watched
            left, right = level(entry["left"]), level(entry["right"])
            heard = [value for value in (left, right) if value is not None]
            rows.append(self._target_record(entry["track"], track_type=entry["kind"], track_index=found[0], left_db=left,
                                            right_db=right, peak_db=max(heard) if heard else None, below_floor=not heard))
        result = {"seconds": round(_command_clock() - watch["started"], 3), "floor_db": METER_FLOOR_DB,
                  "ceiling_db": METER_FLOOR_DB + METER_SPAN_DB, "tracks": rows}
        if action == "stop":
            self._stop_meter_watch()
        elif params.get("reset"):
            for entry in watch["entries"]:
                entry["left"] = entry["right"] = 0.0
            watch["started"] = _command_clock()
        return result

    def _cmd_get_changes(self, params):
        """Events after the caller's cursor, without removing them."""
        if set(params) - {"since", "limit"}:
            raise ValueError("Unknown get_changes field")
        limit = params.get("limit", 200)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("limit must be an integer 1..500")
        with self._passive_lock:
            newest = getattr(self, "_passive_seq", 0)
            floor = getattr(self, "_passive_floor", 0)
            events = list(self._passive_events)
        if "since" not in params:
            return {"baseline": True, "events": [], "cursor": newest, "dropped": False, "more": False}
        since = params["since"]
        if isinstance(since, bool) or not isinstance(since, int) or since < 0:
            raise ValueError("since must be a cursor returned by get_changes")
        if since > newest:
            raise CommandFailure("stale_cursor", "That cursor is from another Live session; call get_changes without since to start again")
        fresh = [event for event in events if event["seq"] > since]
        page = fresh[:limit]
        return {"baseline": False, "events": page, "cursor": page[-1]["seq"] if page else max(since, floor),
                "dropped": since < floor, "more": len(fresh) > len(page)}

    def _safe_add_listener(self, obj, add_name, callback):
        try:
            if obj is not None and hasattr(obj, add_name):
                getattr(obj, add_name)(callback)
                return True
        except Exception as e:
            self.log_message("add listener %s failed: %s" % (add_name, str(e)))
        return False

    def _safe_remove_listener(self, obj, remove_name, callback):
        try:
            if obj is not None and hasattr(obj, remove_name):
                getattr(obj, remove_name)(callback)
        except Exception:
            pass

    def _setup_passive_listeners(self):
        """Register high-signal LOM listeners for Mode C / assisted human edits."""
        song = self._song

        def on_tempo():
            try:
                self._enqueue_passive("tempo_changed", {"tempo": float(song.tempo)})
            except Exception:
                self._enqueue_passive("tempo_changed")

        def on_sig_num():
            try:
                self._enqueue_passive(
                    "time_signature_changed",
                    {
                        "signature_numerator": int(song.signature_numerator),
                        "signature_denominator": int(song.signature_denominator),
                    },
                )
            except Exception:
                self._enqueue_passive("time_signature_changed")

        def on_sig_den():
            on_sig_num()

        def on_is_playing():
            try:
                self._enqueue_passive(
                    "playback_changed",
                    {"is_playing": bool(song.is_playing)},
                )
            except Exception:
                self._enqueue_passive("playback_changed")

        def on_tracks():
            count = len(song.tracks)
            previous = getattr(self, "_passive_track_count", None)
            self._passive_track_count = count
            detail = {"track_count": count}
            if previous is not None:
                detail["previous_count"] = previous
                detail["removed"] = count < previous
                detail["added"] = count > previous
            self._enqueue_passive("tracks_changed", detail)
            try:
                self._rebind_track_listeners()
            except Exception as e:
                self.log_message("rebind track listeners failed: " + str(e))

        self._safe_add_listener(song, "add_tempo_listener", on_tempo)
        self._safe_add_listener(song, "add_signature_numerator_listener", on_sig_num)
        self._safe_add_listener(song, "add_signature_denominator_listener", on_sig_den)
        self._safe_add_listener(song, "add_is_playing_listener", on_is_playing)
        self._safe_add_listener(song, "add_tracks_listener", on_tracks)

        self._song_passive_callbacks = [
            ("tempo_listener", on_tempo),
            ("signature_numerator_listener", on_sig_num),
            ("signature_denominator_listener", on_sig_den),
            ("is_playing_listener", on_is_playing),
            ("tracks_listener", on_tracks),
        ]

        self._rebind_track_listeners()
        self.log_message("Passive LOM listeners registered")

    def _teardown_passive_listeners(self):
        song = getattr(self, "_song", None)
        for suffix, cb in getattr(self, "_song_passive_callbacks", []):
            self._safe_remove_listener(song, "remove_" + suffix, cb)
        self._clear_track_listeners()

    def _clear_track_listeners(self):
        for track, bindings in getattr(self, "_passive_track_bindings", []):
            for add_name, callback in bindings:
                remove_name = "remove_" + add_name[len("add_"):]
                target = getattr(callback, "_passive_target", None)
                if target is not None:
                    self._safe_remove_listener(target, remove_name, callback)
                else:
                    self._safe_remove_listener(track, remove_name, callback)
        self._passive_track_bindings = []

    def _rebind_track_listeners(self):
        self._clear_track_listeners()
        song = self._song
        for track_index, track in enumerate(song.tracks):
            bindings = []

            def make_track_cb(kind, t_index):
                def _cb():
                    detail = {}
                    try:
                        t = song.tracks[t_index]
                        if kind == "name_changed":
                            detail["name"] = t.name
                        elif kind == "mute_changed":
                            detail["mute"] = bool(t.mute)
                        elif kind == "solo_changed":
                            detail["solo"] = bool(t.solo)
                        elif kind == "arm_changed":
                            detail["arm"] = self._safe_arm(t)
                        elif kind == "devices_changed":
                            detail["device_count"] = len(t.devices)
                        elif kind == "volume_changed":
                            detail["volume"] = float(t.mixer_device.volume.value)
                        elif kind == "panning_changed":
                            detail["panning"] = float(t.mixer_device.panning.value)
                    except Exception:
                        pass
                    self._enqueue_passive(kind, detail, track_index=t_index)
                return _cb

            pairs = [
                ("add_name_listener", "name_changed"),
                ("add_mute_listener", "mute_changed"),
                ("add_solo_listener", "solo_changed"),
                ("add_arm_listener", "arm_changed"),
                ("add_devices_listener", "devices_changed"),
            ]
            for add_name, kind in pairs:
                cb = make_track_cb(kind, track_index)
                if self._safe_add_listener(track, add_name, cb):
                    bindings.append((add_name, cb))

            try:
                mixer = track.mixer_device
                vol_cb = make_track_cb("volume_changed", track_index)
                vol_cb._passive_target = mixer.volume
                if self._safe_add_listener(mixer.volume, "add_value_listener", vol_cb):
                    bindings.append(("add_value_listener", vol_cb))
                pan_cb = make_track_cb("panning_changed", track_index)
                pan_cb._passive_target = mixer.panning
                if self._safe_add_listener(mixer.panning, "add_value_listener", pan_cb):
                    bindings.append(("add_value_listener", pan_cb))
            except Exception as e:
                self.log_message("mixer listeners failed on track %d: %s" % (track_index, str(e)))

            try:
                for clip_index, slot in enumerate(track.clip_slots):
                    def make_slot_cb(t_index, c_index):
                        def _cb():
                            has = False
                            try:
                                has = bool(song.tracks[t_index].clip_slots[c_index].has_clip)
                            except Exception:
                                pass
                            self._enqueue_passive(
                                "clip_slot_changed",
                                {"has_clip": has},
                                track_index=t_index,
                                clip_index=c_index,
                            )
                            try:
                                self._bind_clip_listeners(t_index, c_index)
                            except Exception:
                                pass
                        return _cb

                    slot_cb = make_slot_cb(track_index, clip_index)
                    slot_cb._passive_target = slot
                    if self._safe_add_listener(slot, "add_has_clip_listener", slot_cb):
                        bindings.append(("add_has_clip_listener", slot_cb))
                    if slot.has_clip:
                        self._bind_clip_listeners(track_index, clip_index, bindings)
            except Exception as e:
                self.log_message("clip slot listeners failed on track %d: %s" % (track_index, str(e)))

            self._passive_track_bindings.append((track, bindings))

    def _bind_clip_listeners(self, track_index, clip_index, bindings=None):
        try:
            track = self._song.tracks[track_index]
            slot = track.clip_slots[clip_index]
            if not slot.has_clip:
                return
            clip = slot.clip

            def on_name():
                name = ""
                try:
                    name = clip.name
                except Exception:
                    pass
                self._enqueue_passive(
                    "clip_name_changed",
                    {"name": name},
                    track_index=track_index,
                    clip_index=clip_index,
                )

            def on_notes():
                self._enqueue_passive(
                    "clip_notes_changed",
                    {},
                    track_index=track_index,
                    clip_index=clip_index,
                )

            def on_playing():
                playing = False
                try:
                    playing = bool(clip.is_playing)
                except Exception:
                    pass
                self._enqueue_passive(
                    "clip_playing_changed",
                    {"is_playing": playing},
                    track_index=track_index,
                    clip_index=clip_index,
                )

            for add_name, cb in [
                ("add_name_listener", on_name),
                ("add_notes_listener", on_notes),
                ("add_playing_status_listener", on_playing),
            ]:
                cb._passive_target = clip
                if self._safe_add_listener(clip, add_name, cb):
                    if bindings is not None:
                        bindings.append((add_name, cb))
        except Exception as e:
            self.log_message(
                "bind clip listeners %d/%d failed: %s"
                % (track_index, clip_index, str(e))
            )

    # ── Dataset / state snapshot helpers ──────────────────────────────────────

    def _safe_attr(self, obj, attr, cast=None, default=None):
        try:
            val = getattr(obj, attr)
            if callable(val):
                return default
            if cast is not None:
                return cast(val)
            return val
        except Exception:
            return default

    def _midi_clip_type(self, clip):
        """Live 13's Clip.midi_clip_type (0 = piano roll, 1 = Step Sequencer).

        None only when the clip is not a MIDI clip or the property does not
        exist (AttributeError: Live <= 12), so older Live behaves as before.

        Fails closed otherwise: if the property exists but cannot be read, or
        holds something that is not an integer, this raises rather than
        returning None. None means "normal MIDI clip" to the write guard, and
        Live silently accepts invisible notes in Step Sequencer clips, so an
        unreadable type must never be mistaken for a safe one.
        """
        if not getattr(clip, "is_midi_clip", False):
            return None
        try:
            value = clip.midi_clip_type
        except AttributeError:
            return None
        except Exception as e:
            raise Exception("Could not read midi_clip_type: %s" % e)
        if isinstance(value, bool):
            raise Exception("Unexpected midi_clip_type value: %s" % _short_repr(value))
        try:
            as_int = int(value)
        except Exception:
            raise Exception("Unexpected midi_clip_type value: %s" % _short_repr(value))
        # Only a float can be non-integral; an int-like enum (as Boost.Python
        # exposes Live enums) must pass even if it does not compare equal.
        if isinstance(value, float) and as_int != value:
            raise Exception("Unexpected midi_clip_type value: %s" % _short_repr(value))
        return as_int

    def _checked_midi_clip_type_for_write(self, clip):
        """Return the clip type, refusing anything but a plain MIDI clip."""
        try:
            midi_clip_type = self._midi_clip_type(clip)
        except Exception as e:
            raise Exception(
                "Refusing to modify notes: cannot determine whether this is a "
                "Step Sequencer clip (%s). Notes written to a Step Sequencer "
                "clip are stored invisibly." % e)
        if midi_clip_type:
            raise Exception(step_sequencer_error(midi_clip_type))
        return midi_clip_type

    def _is_non_standard_midi_clip(self, clip):
        """True for any MIDI clip that is not a plain piano-roll clip.

        Checked as != 0 rather than == 1: other values may exist and none of
        them is known to show API-written notes. Raises when the type cannot
        be determined (see _midi_clip_type).
        """
        return bool(self._midi_clip_type(clip))

    def _clip_type_info(self, clip):
        """Fields that tell a reader whether the returned notes are trustworthy.

        Readers must not fail a whole track or snapshot over one clip, so an
        unreadable type is reported instead of raised, and it counts as
        "may not match the UI".
        """
        try:
            midi_clip_type = self._midi_clip_type(clip)
        except Exception as e:
            return {
                "midi_clip_type": None,
                "midi_clip_type_error": str(e),
                "notes_may_not_match_ui": True,
            }
        return {
            "midi_clip_type": midi_clip_type,
            "notes_may_not_match_ui": bool(midi_clip_type),
        }


    def _raw_extended_notes(self, clip):
        """Every note the clip holds, including ones past its end.

        Live keeps notes written beyond the clip end; a window of clip.length
        hides them, so readers and the write check would disagree.
        """
        whole = getattr(clip, "get_all_notes_extended", None)
        if callable(whole):
            return whole()
        return clip.get_notes_extended(0, 128, 0.0, float(clip.length) + 1.0)

    def _clip_note_count(self, clip):
        """Number of notes Live holds in the clip, or None if it cannot be read."""
        try:
            if hasattr(clip, "get_notes_extended") or hasattr(clip, "get_all_notes_extended"):
                return len(self._raw_extended_notes(clip))
            if hasattr(clip, "get_notes"):
                return len(clip.get_notes(0.0, 0, float(clip.length) + 1.0, 128))
        except Exception as e:
            self.log_message("Note count read failed: " + str(e))
        return None

    def _clip_audible_end(self, clip):
        """Beat after which a note cannot sound: loop end, or end marker when not looping."""
        attr = "loop_end" if self._safe_attr(clip, "looping", bool, False) else "end_marker"
        end = self._safe_attr(clip, attr, float, None)
        return end if end is not None else self._safe_attr(clip, "length", float, None)

    def _notes_from_clip(self, clip):
        """Extract MIDI notes from a clip (incl. MPE/expression when available)."""
        notes = []
        if not clip or not getattr(clip, "is_midi_clip", False):
            return notes

        if hasattr(clip, "get_notes_extended") or hasattr(clip, "get_all_notes_extended"):
            try:
                raw = self._raw_extended_notes(clip)
                for n in raw:
                    entry = {
                        "pitch": int(getattr(n, "pitch", 0)),
                        "start_time": float(getattr(n, "start_time", 0.0)),
                        "duration": float(getattr(n, "duration", 0.0)),
                        "velocity": float(getattr(n, "velocity", 0)),
                        "mute": bool(getattr(n, "mute", False)),
                    }
                    for opt, caster in [
                        ("probability", float),
                        ("velocity_deviation", float),
                        ("release_velocity", float),
                        ("note_id", int),
                    ]:
                        if hasattr(n, opt):
                            try:
                                entry[opt] = caster(getattr(n, opt))
                            except Exception:
                                pass
                    for opt in ("pitch_bend_range", "pressure", "timbre", "slide"):
                        if hasattr(n, opt):
                            try:
                                entry[opt] = float(getattr(n, opt))
                            except Exception:
                                pass
                    notes.append(entry)
                return notes
            except Exception as e:
                self.log_message("get_notes_extended failed, falling back: " + str(e))

        if hasattr(clip, "get_notes"):
            try:
                raw = clip.get_notes(0.0, 0, float(clip.length) + 1.0, 128)
                for n in raw:
                    notes.append({
                        "pitch": int(n[0]),
                        "start_time": float(n[1]),
                        "duration": float(n[2]),
                        "velocity": float(n[3]),
                        "mute": bool(n[4]) if len(n) > 4 else False,
                    })
            except Exception as e:
                self.log_message("get_notes failed: " + str(e))
        return notes

    def _warp_markers_from_clip(self, clip):
        markers = []
        try:
            raw = getattr(clip, "warp_markers", None)
            if not raw:
                return markers
            for m in raw:
                markers.append({
                    "beat_time": float(getattr(m, "beat_time", getattr(m, "time", 0.0))),
                    "sample_time": float(
                        getattr(m, "sample_time", getattr(m, "time", 0.0))
                    ),
                })
        except Exception as e:
            self.log_message("warp_markers read failed: " + str(e))
        return markers

    def _automated_params_for_device(self, device):
        automated = []
        try:
            for param in device.parameters:
                is_auto = False
                try:
                    if hasattr(param, "automation_state"):
                        is_auto = int(param.automation_state) != 0
                    elif hasattr(param, "is_automated"):
                        is_auto = bool(param.is_automated)
                except Exception:
                    continue
                if is_auto:
                    automated.append(param.name)
        except Exception:
            pass
        return automated

    # Racks nest, and a pathological project could nest deeply. Cap the walk so
    # a snapshot can never blow the stack or the payload size.
    _MAX_CHAIN_DEPTH = 4

    def _serialize_device(self, device, device_index, include_params=True, depth=0):
        info = {
            "index": device_index,
            "name": device.name,
            "class_name": device.class_name,
            "type": self._get_device_type(device),
        }
        automated = self._automated_params_for_device(device)
        if automated:
            info["automated_parameters"] = automated
            info["automation_enabled"] = True
        else:
            info["automation_enabled"] = False

        if include_params:
            params = []
            try:
                for p_index, param in enumerate(device.parameters):
                    try:
                        entry = {
                            "index": p_index,
                            "name": param.name,
                            "value": float(param.value),
                            "min": float(param.min),
                            "max": float(param.max),
                            "is_enabled": bool(getattr(param, "is_enabled", True)),
                            "is_quantized": bool(getattr(param, "is_quantized", False)),
                        }
                        if hasattr(param, "value_string"):
                            entry["value_string"] = str(param.value_string)
                        if hasattr(param, "automation_state"):
                            try:
                                entry["automation_state"] = int(param.automation_state)
                            except Exception:
                                pass
                        params.append(entry)
                    except Exception:
                        continue
            except Exception as e:
                self.log_message("Error reading device parameters: " + str(e))
            info["parameters"] = params

        # Devices inside a rack carry the actual sound design — a drum rack's
        # nested Operator, an instrument rack's filter. Without this walk a rack
        # contributes only its 8 macros and the timbral state is invisible.
        if getattr(device, "can_have_chains", False):
            if depth >= self._MAX_CHAIN_DEPTH:
                info["chains_truncated"] = True
            else:
                info["chains"] = self._serialize_chains(
                    device, include_params=include_params, depth=depth
                )
        return info

    def _serialize_chains(self, rack, include_params=True, depth=0):
        chains = []
        try:
            chain_lists = [("chains", getattr(rack, "chains", []))]
            returns = getattr(rack, "return_chains", None)
            if returns:
                chain_lists.append(("return_chains", returns))

            for kind, chain_list in chain_lists:
                for chain_index, chain in enumerate(chain_list):
                    entry = {
                        "index": chain_index,
                        "kind": kind,
                        "chain_name": self._safe_attr(chain, "name", str, ""),
                        "mute": bool(self._safe_attr(chain, "mute", bool, False)),
                        "solo": bool(self._safe_attr(chain, "solo", bool, False)),
                    }
                    try:
                        mixer = chain.mixer_device
                        entry["volume"] = float(mixer.volume.value)
                        entry["panning"] = float(mixer.panning.value)
                    except Exception:
                        pass

                    # Drum racks expose the pad's note, which is what ties a
                    # nested device back to the kick/snare/hat it voices.
                    note = self._safe_attr(chain, "out_note", int, None)
                    if note is not None:
                        entry["out_note"] = note

                    nested = []
                    try:
                        for d_i, dev in enumerate(chain.devices):
                            nested.append(
                                self._serialize_device(
                                    dev,
                                    d_i,
                                    include_params=include_params,
                                    depth=depth + 1,
                                )
                            )
                    except Exception as e:
                        self.log_message("Error reading chain devices: " + str(e))
                    entry["devices"] = nested
                    chains.append(entry)
        except Exception as e:
            self.log_message("Error serializing rack chains: " + str(e))
        return chains

    def _serialize_clip_common(self, clip):
        info = {
            "looping": bool(self._safe_attr(clip, "looping", bool, False)),
            "loop_start": self._safe_attr(clip, "loop_start", float, None),
            "loop_end": self._safe_attr(clip, "loop_end", float, None),
            "warping": bool(self._safe_attr(clip, "warping", bool, False)),
            "warp_mode": self._safe_attr(clip, "warp_mode", int, None),
            "gain": self._safe_attr(clip, "gain", float, None),
            "pitch_coarse": self._safe_attr(clip, "pitch_coarse", int, None),
            "pitch_fine": self._safe_attr(clip, "pitch_fine", int, None),
            "launch_mode": self._safe_attr(clip, "launch_mode", int, None),
        }
        for attr in ("file_path", "file_path_relative"):
            path = self._safe_attr(clip, attr, str, None)
            if path:
                info["file_path"] = path
                break
        markers = self._warp_markers_from_clip(clip)
        if markers:
            info["warp_markers"] = markers
            info["warp_marker_count"] = len(markers)
        return dict((k, v) for k, v in info.items() if v is not None)

    def _serialize_session_clip(self, clip, include_notes=True):
        info = {
            "name": clip.name,
            "length": float(clip.length),
            "is_playing": bool(clip.is_playing),
            "is_recording": bool(getattr(clip, "is_recording", False)),
            "is_midi_clip": bool(getattr(clip, "is_midi_clip", False)),
            "is_audio_clip": bool(getattr(clip, "is_audio_clip", False)),
            "color": int(getattr(clip, "color", 0)),
        }
        info.update(self._serialize_clip_common(clip))
        if info["is_midi_clip"]:
            info.update(self._clip_type_info(clip))
        if include_notes and info["is_midi_clip"]:
            info["notes"] = self._notes_from_clip(clip)
            info["note_count"] = len(info["notes"])
        return info


    def _serialize_arrangement_clip(self, clip, include_notes=True):
        info = {
            "name": clip.name,
            "start_time": float(clip.start_time),
            "end_time": float(clip.end_time),
            "length": float(clip.length),
            "color": int(getattr(clip, "color", 0)),
            "is_midi_clip": bool(getattr(clip, "is_midi_clip", False)),
            "is_audio_clip": bool(getattr(clip, "is_audio_clip", False)),
            "is_playing": bool(getattr(clip, "is_playing", False)),
        }
        info.update(self._serialize_clip_common(clip))
        if info["is_midi_clip"]:
            info.update(self._clip_type_info(clip))
        if include_notes and info["is_midi_clip"]:
            info["notes"] = self._notes_from_clip(clip)
            info["note_count"] = len(info["notes"])
        return info


    def _serialize_sends(self, track):
        sends = []
        try:
            for i, send in enumerate(track.mixer_device.sends):
                sends.append({
                    "index": i,
                    "value": float(send.value),
                    "name": str(getattr(send, "name", "Send %d" % i)),
                })
        except Exception:
            pass
        return sends

    def _serialize_scenes(self):
        scenes = []
        try:
            for i, scene in enumerate(self._song.scenes):
                scenes.append({
                    "index": i,
                    "name": str(scene.name),
                    "tempo": self._safe_attr(scene, "tempo", float, None),
                    "is_triggered": bool(self._safe_attr(scene, "is_triggered", bool, False)),
                })
        except Exception as e:
            self.log_message("scenes serialize failed: " + str(e))
        return scenes

    def _serialize_cue_points(self):
        cues = []
        try:
            for cue in self._song.cue_points:
                cues.append({
                    "name": str(getattr(cue, "name", "")),
                    "time": float(getattr(cue, "time", 0.0)),
                })
        except Exception as e:
            self.log_message("cue_points serialize failed: " + str(e))
        return cues

    def _serialize_return_tracks(self, include_params=True):
        returns = []
        try:
            for i, track in enumerate(self._song.return_tracks):
                devices = []
                for d_i, device in enumerate(track.devices):
                    devices.append(
                        self._serialize_device(device, d_i, include_params=include_params)
                    )
                returns.append({
                    "index": i,
                    "name": track.name,
                    "mute": bool(track.mute),
                    "solo": bool(track.solo),
                    "volume": float(track.mixer_device.volume.value),
                    "panning": float(track.mixer_device.panning.value),
                    "devices": devices,
                })
                returns[-1].update(self._output_meters(track))
        except Exception as e:
            self.log_message("return_tracks serialize failed: " + str(e))
        return returns

    def _serialize_master_track(self, include_params=True):
        """Master chain — the bus compressor/limiter that shapes the final sound."""
        try:
            track = self._song.master_track
            devices = []
            for d_i, device in enumerate(track.devices):
                devices.append(
                    self._serialize_device(device, d_i, include_params=include_params)
                )
            result = {
                "volume": float(track.mixer_device.volume.value),
                "panning": float(track.mixer_device.panning.value),
                "devices": devices,
            }
            result.update(self._output_meters(track))
            return result
        except Exception as e:
            self.log_message("master_track serialize failed: " + str(e))
            return None

    def _get_clip_notes(self, track_index, clip_index):
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            track = self._song.tracks[track_index]
            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")
            slot = track.clip_slots[clip_index]
            if not slot.has_clip:
                raise Exception("No clip in slot")
            clip = slot.clip
            if not getattr(clip, "is_midi_clip", False):
                raise Exception("Clip is not a MIDI clip")
            notes = self._notes_from_clip(clip)
            result = {
                "track_index": track_index,
                "clip_index": clip_index,
                "clip_name": clip.name,
                "length": float(clip.length),
                "note_count": len(notes),
                "notes": notes,
            }
            result.update(self._clip_type_info(clip))
            return result
        except Exception as e:
            self.log_message("Error getting clip notes: " + str(e))
            raise


    def _get_device_parameters(self, track_index, device_index):
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            track = self._song.tracks[track_index]
            if device_index < 0 or device_index >= len(track.devices):
                raise IndexError("Device index out of range")
            device = track.devices[device_index]
            return {
                "track_index": track_index,
                "device": self._serialize_device(device, device_index, include_params=True),
            }
        except Exception as e:
            self.log_message("Error getting device parameters: " + str(e))
            raise

    def _snapshot_scope(self, track_indices, sections):
        """(tracks to include or None for all, sections to include, echo or None)."""
        echo = {}
        chosen = set(SNAPSHOT_SECTIONS)
        if sections is not None:
            if (not isinstance(sections, list) or not sections
                    or any(not isinstance(s, str) or s not in SNAPSHOT_SECTIONS for s in sections)):
                raise ValueError("sections must be a non-empty list from: " + ", ".join(SNAPSHOT_SECTIONS))
            chosen = set(sections)
            echo["sections"] = sorted(chosen)
        wanted = None
        if track_indices is not None:
            count = len(self._song.tracks)
            if not isinstance(track_indices, list) or not track_indices or len(set(
                    strict_index(index, "track_indices", count) for index in track_indices)) != len(track_indices):
                raise ValueError("track_indices must be a non-empty list of distinct track indices")
            if "tracks" not in chosen:
                raise ValueError("track_indices needs the tracks section")
            wanted = set(track_indices)
            echo["track_indices"] = sorted(wanted)
        return wanted, chosen, echo or None

    def _get_session_snapshot(self, include_notes=True, include_params=True, track_indices=None, sections=None):
        """Project state dump: all of it, or only the chosen tracks and sections."""
        wanted, chosen, echo = self._snapshot_scope(track_indices, sections)
        try:
            session = self._get_session_info() if "session" in chosen else None
            tracks = []
            for track_index, track in enumerate(self._song.tracks if "tracks" in chosen else ()):
                if wanted is not None and track_index not in wanted:
                    continue
                clip_slots = []
                for slot_index, slot in enumerate(track.clip_slots):
                    clip_info = None
                    if slot.has_clip:
                        clip_info = self._serialize_session_clip(
                            slot.clip, include_notes=include_notes
                        )
                    clip_slots.append({
                        "index": slot_index,
                        "has_clip": bool(slot.has_clip),
                        "clip": clip_info,
                    })

                devices = []
                for device_index, device in enumerate(track.devices):
                    devices.append(
                        self._serialize_device(
                            device, device_index, include_params=include_params
                        )
                    )

                arrangement_clips = []
                try:
                    for clip in track.arrangement_clips:
                        arrangement_clips.append(
                            self._serialize_arrangement_clip(
                                clip, include_notes=include_notes
                            )
                        )
                except Exception as e:
                    self.log_message(
                        "arrangement_clips unavailable on track %d: %s"
                        % (track_index, str(e))
                    )

                tracks.append({
                    "index": track_index,
                    "name": track.name,
                    "is_audio_track": bool(track.has_audio_input),
                    "is_midi_track": bool(track.has_midi_input),
                    "mute": bool(track.mute),
                    "solo": bool(track.solo),
                    "arm": self._safe_arm(track),
                    "volume": float(track.mixer_device.volume.value),
                    "panning": float(track.mixer_device.panning.value),
                    "sends": self._serialize_sends(track),
                    "clip_slots": clip_slots,
                    "devices": devices,
                    "arrangement_clips": arrangement_clips,
                })
                tracks[-1].update(self._output_meters(track))

            result = {"schema": "ableton_mcp_snapshot_v2"}
            builders = (
                ("session", lambda: session),
                ("tracks", lambda: tracks),
                ("scenes", self._serialize_scenes),
                ("return_tracks", lambda: self._serialize_return_tracks(include_params=include_params)),
                ("master_track", lambda: self._serialize_master_track(include_params=include_params)),
                ("cue_points", self._serialize_cue_points),
            )
            for name, build in builders:
                if name in chosen:
                    result[name] = build()
            result["include_notes"] = bool(include_notes)
            result["include_params"] = bool(include_params)
            if echo:
                result["scope"] = echo
            return result
        except Exception as e:
            self.log_message("Error getting session snapshot: " + str(e))
            raise

    def _set_device_parameter(self, track_index, device_index, parameter_index, value):
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            track = self._song.tracks[track_index]
            if device_index < 0 or device_index >= len(track.devices):
                raise IndexError("Device index out of range")
            device = track.devices[device_index]
            if parameter_index < 0 or parameter_index >= len(device.parameters):
                raise IndexError("Parameter index out of range")
            param = device.parameters[parameter_index]
            value = float(value)
            if not float(param.min) <= value <= float(param.max):
                raise ValueError("Value is outside the range of parameter '{0}'".format(param.name))
            old = float(param.value)
            param.value = value
            return {
                "track_index": track_index,
                "device_index": device_index,
                "parameter_index": parameter_index,
                "name": param.name,
                "old_value": old,
                "value": float(param.value),
                "min": float(param.min),
                "max": float(param.max),
            }
        except Exception as e:
            self.log_message("Error setting device parameter: " + str(e))
            raise

    def get_browser_tree(self, category_type="all"):
        """
        Get a simplified tree of browser categories.
        
        Args:
            category_type: Type of categories to get ('all', 'instruments', 'sounds', etc.)
            
        Returns:
            Dictionary with the browser tree structure
        """
        try:
            # Access the application's browser instance instead of creating a new one
            app = self.application()
            if not app:
                raise RuntimeError("Could not access Live application")
                
            # Check if browser is available
            if not hasattr(app, 'browser') or app.browser is None:
                raise RuntimeError("Browser is not available in the Live application")
            
            # Log available browser attributes to help diagnose issues
            browser_attrs = [attr for attr in dir(app.browser) if not attr.startswith('_')]
            self.log_message("Available browser attributes: {0}".format(browser_attrs))
            
            result = {
                "type": category_type,
                "categories": [],
                "available_categories": browser_attrs
            }
            
            # The full browser is far too large to serialise, so descend one
            # level and mark anything deeper with has_more. The MCP server
            # renders that as "[...]" and get_browser_items_at_path walks on
            # from there.
            max_depth = 1
            max_children = 64
            folder_count = [0]

            def process_item(item, depth=0):
                if not item:
                    return None

                children = getattr(item, 'children', None) or []
                is_folder = bool(children)
                if is_folder:
                    folder_count[0] += 1

                node = {
                    "name": item.name if hasattr(item, 'name') else "Unknown",
                    "is_folder": is_folder,
                    "is_device": hasattr(item, 'is_device') and item.is_device,
                    "is_loadable": hasattr(item, 'is_loadable') and item.is_loadable,
                    "uri": item.uri if hasattr(item, 'uri') else None,
                    "children": []
                }

                if is_folder and depth >= max_depth:
                    node["has_more"] = True
                    return node

                for child in children[:max_children]:
                    try:
                        processed = process_item(child, depth + 1)
                    except Exception as e:
                        self.log_message("Error processing browser child: {0}".format(str(e)))
                        continue
                    if processed:
                        node["children"].append(processed)
                if len(children) > max_children:
                    node["has_more"] = True

                return node

            # Process based on category type and available attributes
            if (category_type == "all" or category_type == "instruments") and hasattr(app.browser, 'instruments'):
                try:
                    instruments = process_item(app.browser.instruments)
                    if instruments:
                        instruments["name"] = "Instruments"  # Ensure consistent naming
                        result["categories"].append(instruments)
                except Exception as e:
                    self.log_message("Error processing instruments: {0}".format(str(e)))
            
            if (category_type == "all" or category_type == "sounds") and hasattr(app.browser, 'sounds'):
                try:
                    sounds = process_item(app.browser.sounds)
                    if sounds:
                        sounds["name"] = "Sounds"  # Ensure consistent naming
                        result["categories"].append(sounds)
                except Exception as e:
                    self.log_message("Error processing sounds: {0}".format(str(e)))
            
            if (category_type == "all" or category_type == "drums") and hasattr(app.browser, 'drums'):
                try:
                    drums = process_item(app.browser.drums)
                    if drums:
                        drums["name"] = "Drums"  # Ensure consistent naming
                        result["categories"].append(drums)
                except Exception as e:
                    self.log_message("Error processing drums: {0}".format(str(e)))
            
            if (category_type == "all" or category_type == "audio_effects") and hasattr(app.browser, 'audio_effects'):
                try:
                    audio_effects = process_item(app.browser.audio_effects)
                    if audio_effects:
                        audio_effects["name"] = "Audio Effects"  # Ensure consistent naming
                        result["categories"].append(audio_effects)
                except Exception as e:
                    self.log_message("Error processing audio_effects: {0}".format(str(e)))
            
            if (category_type == "all" or category_type == "midi_effects") and hasattr(app.browser, 'midi_effects'):
                try:
                    midi_effects = process_item(app.browser.midi_effects)
                    if midi_effects:
                        midi_effects["name"] = "MIDI Effects"
                        result["categories"].append(midi_effects)
                except Exception as e:
                    self.log_message("Error processing midi_effects: {0}".format(str(e)))
            
            # Try to process other potentially available categories
            for attr in browser_attrs:
                if attr not in ['instruments', 'sounds', 'drums', 'audio_effects', 'midi_effects'] and \
                   (category_type == "all" or category_type == attr):
                    try:
                        item = getattr(app.browser, attr)
                        if hasattr(item, 'children') or hasattr(item, 'name'):
                            category = process_item(item)
                            if category:
                                category["name"] = attr.capitalize()
                                result["categories"].append(category)
                    except Exception as e:
                        self.log_message("Error processing {0}: {1}".format(attr, str(e)))
            
            # The MCP server reports this back to the caller; without it the
            # header always claimed zero folders.
            result["total_folders"] = folder_count[0]

            self.log_message("Browser tree generated for {0} with {1} root categories".format(
                category_type, len(result['categories'])))
            return result
            
        except Exception as e:
            self._log_command_error("Error getting browser tree", e)
            raise
    
    def get_browser_items_at_path(self, path):
        """
        Get browser items at a specific path.
        
        Args:
            path: Path in the format "category/folder/subfolder"
                 where category is one of: instruments, sounds, drums, audio_effects, midi_effects
                 or any other available browser category
                 
        Returns:
            Dictionary with items at the specified path
        """
        try:
            # Access the application's browser instance instead of creating a new one
            app = self.application()
            if not app:
                raise RuntimeError("Could not access Live application")
                
            # Check if browser is available
            if not hasattr(app, 'browser') or app.browser is None:
                raise RuntimeError("Browser is not available in the Live application")
            
            # Log available browser attributes to help diagnose issues
            browser_attrs = [attr for attr in dir(app.browser) if not attr.startswith('_')]
            self.log_message("Available browser attributes: {0}".format(browser_attrs))
                
            # Parse the path
            path_parts = path.split("/")
            if not path_parts:
                raise ValueError("Invalid path")
            
            # Determine the root category
            root_category = path_parts[0].lower()
            current_item = None
            
            # Check standard categories first
            if root_category == "instruments" and hasattr(app.browser, 'instruments'):
                current_item = app.browser.instruments
            elif root_category == "sounds" and hasattr(app.browser, 'sounds'):
                current_item = app.browser.sounds
            elif root_category == "drums" and hasattr(app.browser, 'drums'):
                current_item = app.browser.drums
            elif root_category == "audio_effects" and hasattr(app.browser, 'audio_effects'):
                current_item = app.browser.audio_effects
            elif root_category == "midi_effects" and hasattr(app.browser, 'midi_effects'):
                current_item = app.browser.midi_effects
            else:
                # Try to find the category in other browser attributes
                found = False
                for attr in browser_attrs:
                    if attr.lower() == root_category:
                        try:
                            current_item = getattr(app.browser, attr)
                            found = True
                            break
                        except Exception as e:
                            self.log_message("Error accessing browser attribute {0}: {1}".format(attr, str(e)))
                
                if not found:
                    # If we still haven't found the category, return available categories
                    return {
                        "path": path,
                        "error": "Unknown or unavailable category: {0}".format(root_category),
                        "available_categories": browser_attrs,
                        "items": []
                    }
            
            # Navigate through the path
            for i in range(1, len(path_parts)):
                part = path_parts[i]
                if not part:  # Skip empty parts
                    continue
                
                if not hasattr(current_item, 'children'):
                    return {
                        "path": path,
                        "error": "Item at '{0}' has no children".format('/'.join(path_parts[:i])),
                        "items": []
                    }
                
                found = False
                for child in current_item.children:
                    if hasattr(child, 'name') and child.name.lower() == part.lower():
                        current_item = child
                        found = True
                        break
                
                if not found:
                    return {
                        "path": path,
                        "error": "Path part '{0}' not found".format(part),
                        "items": []
                    }
            
            # Get items at the current path
            items = []
            if hasattr(current_item, 'children'):
                for child in current_item.children:
                    item_info = {
                        "name": child.name if hasattr(child, 'name') else "Unknown",
                        "is_folder": hasattr(child, 'children') and bool(child.children),
                        "is_device": hasattr(child, 'is_device') and child.is_device,
                        "is_loadable": hasattr(child, 'is_loadable') and child.is_loadable,
                        "uri": child.uri if hasattr(child, 'uri') else None
                    }
                    items.append(item_info)
            
            result = {
                "path": path,
                "name": current_item.name if hasattr(current_item, 'name') else "Unknown",
                "uri": current_item.uri if hasattr(current_item, 'uri') else None,
                "is_folder": hasattr(current_item, 'children') and bool(current_item.children),
                "is_device": hasattr(current_item, 'is_device') and current_item.is_device,
                "is_loadable": hasattr(current_item, 'is_loadable') and current_item.is_loadable,
                "items": items
            }
            
            self.log_message("Retrieved {0} items at path: {1}".format(len(items), path))
            return result
            
        except Exception as e:
            self._log_command_error("Error getting browser items at path", e)
            raise
