"""Build a Live session from a spec, check it against the spec, or only audit it.

A spec is a JSON object describing tracks, returns, devices, settings, sends,
locators and automation (docs/session-spec.md). build() reads the open set,
writes only what differs, and reads again to confirm. Things are found by
name, so running a build twice writes nothing the second time, and a build
that stopped part way is continued by running it again. Nothing is ever
deleted, and tracks the spec does not name are left alone.

Everything goes through one callable, send(command, params), which is the
Remote Script connection. Reads and writes travel in batches because a single
command costs Live a few hundred milliseconds.
"""
import argparse
import json
import math
import re
import time
import sys

BATCH = 32
METER_FLOOR_DB, METER_CEILING_DB = -70.0, 6.0          # what Live's meters can show
LEVEL_TOLERANCE_DB = 0.5
LEVELS_NOT_CHECKED = "levels (they are read from the meters while Live plays: run the levels action)"
LOUDNESS_NOT_CHECKED = "loudness (a stretch has to be recorded and measured: run the loudness action)"
LOUDNESS_TOLERANCE_LU = 0.5
EXPORTS_NOT_CHECKED = "exports (they are files on disk: run the exports action on the folder they are in)"
AUTOMATION_BATCH = 8
AUTOMATION_SAMPLES = 8
PHASES = ("song", "groups", "structure", "devices", "settings", "clips", "locators", "automation", "modulators")
CURVES = ("linear", "hold", "sqrt", "squared", "log")
LFO_SHAPES = ("sine", "triangle")
LFO_POINTS_PER_CYCLE, LFO_FEWEST_PER_CYCLE, LFO_MAX_POINTS = 16, 8, 512     # 512 is what one automation write takes
MONITORING = ("in", "auto", "off")
KINDS = ("midi", "audio")


class SpecError(ValueError):
    """The spec is wrong. problems lists every fault found, each with its place."""
    def __init__(self, problems):
        self.problems = list(problems)
        ValueError.__init__(self, "The session spec has %d problem(s): %s" % (len(self.problems), "; ".join(self.problems)))


class Refused(RuntimeError):
    """The spec is fine but cannot be applied to this set. Nothing was written."""
    def __init__(self, problems):
        self.problems = list(problems)
        RuntimeError.__init__(self, "Nothing was written. " + "; ".join(self.problems))


class _From:
    """A value taken from the result of an earlier command of the same fix."""
    def __init__(self, back, field):
        self.back, self.field = back, field


class _StepFailed(Exception):
    def __init__(self, where, message):
        Exception.__init__(self, message)
        self.where, self.message = where, message


# ── times and display text ───────────────────────────────────────────────────

def clock_seconds(text):
    """'m:ss', 'm:ss.f' or 'h:mm:ss' as seconds."""
    parts = text.strip().split(":")
    if not 2 <= len(parts) <= 3 or any(not part for part in parts):
        raise ValueError("'%s' is not a time; use beats as a number or a clock string such as '12:30'" % text)
    try:
        whole, seconds = [int(part) for part in parts[:-1]], float(parts[-1])
    except ValueError:
        raise ValueError("'%s' is not a time; use beats as a number or a clock string such as '12:30'" % text)
    if any(value < 0 for value in whole) or not 0 <= seconds < 60 or (len(whole) == 2 and whole[1] >= 60):
        raise ValueError("'%s' is not a time; minutes and seconds run from 0 to 59" % text)
    return seconds + 60 * whole[-1] + (3600 * whole[0] if len(whole) == 2 else 0)


def beats(time, tempo):
    """A spec time as beats: a number is beats already, a string is a clock time at this tempo."""
    if isinstance(time, bool) or not isinstance(time, (int, float, str)):
        raise ValueError("a time is beats as a number or a clock string such as '12:30'")
    if isinstance(time, str):
        return clock_seconds(time) * tempo / 60.0
    if not math.isfinite(time) or time < 0:
        raise ValueError("a time in beats is a number from 0 up")
    return float(time)


_NOTE = re.compile(r"([A-Ga-g])([#b]?)(-?\d)")
_SEMITONES = {"c": 0, "d": 2, "e": 4, "f": 5, "g": 7, "a": 9, "b": 11}


def note_number(name):
    """'F#1' as a MIDI note number, counting middle C as C4 (60). Live's own
    piano roll calls that note C3, so a name here reads one octave higher
    than the same key does in Live."""
    match = _NOTE.fullmatch(name) if isinstance(name, str) else None
    number = None if match is None else (12 * (int(match.group(3)) + 1) + _SEMITONES[match.group(1).lower()]
                                         + {"#": 1, "b": -1, "": 0}[match.group(2)])
    if number is None or not 0 <= number <= 127:
        raise ValueError("'%s' is not a note name such as F#1 or Bb3 (middle C is C4)" % (name,))
    return number


_DISPLAY = re.compile(r"\s*(-?inf|[-+]?(?:\d+(?:\.\d+)?|\.\d+))\s*([A-Za-z%°]*)\s*")
_SCALES = {"khz": (1000.0, "hz"), "ms": (0.001, "s")}


def _display_number(text):
    if not isinstance(text, str):
        return None
    ratio = re.fullmatch(r"\s*(inf|(?:\d+(?:\.\d+)?|\.\d+))\s*:\s*1\s*", text, re.I)           # a compressor's "4.00 : 1"
    if ratio:
        return float(ratio.group(1)), "ratio"
    match = _DISPLAY.fullmatch(text)
    if not match:
        return None
    scale, unit = _SCALES.get(match.group(2).lower(), (1.0, match.group(2).lower()))
    return float(match.group(1)) * scale, unit


def same_display(wanted, found):
    """Whether two display texts say the same thing: '-6 dB' and '-6.0 dB' do."""
    if not isinstance(found, str):
        return False
    a, b = _display_number(wanted), _display_number(found)
    if a and b:
        if a[1] != b[1]:
            return False
        if math.isinf(a[0]) or math.isinf(b[0]):
            return a[0] == b[0]
        return abs(a[0] - b[0]) <= max(0.051, 0.011 * abs(a[0]))
    return wanted.strip().lower() == found.strip().lower()


def _close(a, b, span=1.0):
    return isinstance(b, (int, float)) and not isinstance(b, bool) and abs(float(a) - float(b)) <= 1e-3 * max(1.0, span)


# ── the spec ─────────────────────────────────────────────────────────────────

class _Check:
    """Collects every fault in a spec, each with the place it was found."""
    def __init__(self):
        self.problems = []

    def bad(self, where, message):
        self.problems.append("%s: %s" % (where, message))

    def keys(self, value, where, allowed, required=()):
        if not isinstance(value, dict):
            self.bad(where, "must be an object")
            return False
        for key in value:
            if key not in allowed and key != "note":
                self.bad("%s.%s" % (where, key) if where else key, "is not a known field")
        for key in required:
            if key not in value:
                self.bad("%s.%s" % (where, key) if where else key, "is required")
        return True

    def text(self, value, where):
        if not isinstance(value, str) or not value.strip() or len(value) > 256:
            self.bad(where, "must be a non-empty string")
            return False
        return True

    def number(self, value, where, low=None, high=None):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            self.bad(where, "must be a number")
            return False
        if (low is not None and value < low) or (high is not None and value > high):
            self.bad(where, "must be between %s and %s" % (low, high))
            return False
        return True

    def level(self, value, where):
        """A number in parameter units, or text as Live shows it."""
        if isinstance(value, str):
            return self.text(value, where)
        return self.number(value, where)

    def time(self, value, where, tempo):
        try:
            return beats(value, tempo)
        except ValueError as error:
            self.bad(where, str(error))
            return None

    def items(self, value, where):
        if not isinstance(value, list):
            self.bad(where, "must be a list")
            return []
        return list(enumerate(value))


_FILE_NAME = re.compile(r'[^\\/:*?"<>|\x00-\x1f]{1,120}')


def _saved_rack(path):
    return bool(re.fullmatch(r"Presets/.+\.adg", path)) and ".." not in path.split("/") and ":" not in path and "\\" not in path


def _check_rack(check, device, where):
    """A rack built from one the user saved: {rack, name, macros, variations, parameters}."""
    if not check.keys(device, where, ("rack", "name", "macros", "variations", "parameters", "chains", "plugins", "modulators"), ("rack", "name")):
        return
    if "macros" not in device and "plugins" not in device and "modulators" not in device:
        check.bad(where, "needs macros, plugins or modulators: a rack is built to map its macros, to carry a plugin's patch "
                         "or to point an LFO inside it")
    if "modulators" in device and isinstance(device["modulators"], list) and not device["modulators"]:
        check.bad(where + ".modulators", "must list at least one modulator")
    is_path = lambda path: isinstance(path, list) and path and all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in path)
    moved = []
    for number, item in check.items(device.get("modulators", []), where + ".modulators"):
        place = "%s.modulators[%d]" % (where, number)
        if not check.keys(item, place, ("path", "target", "mode", "min", "max"), ("path", "target")):
            continue
        if not is_path(item["path"]):
            check.bad(place + ".path", "must be the LFO's place in the rack as [chain, device]")
        elif item["path"] in moved:
            check.bad(place + ".path", "names an LFO twice; one LFO moves one parameter here")
        moved.append(item["path"])
        target = item["target"]
        if not isinstance(target, dict) or set(target) != {"path", "parameter"} or not is_path(target["path"]) \
                or not isinstance(target["parameter"], str):
            check.bad(place + ".target", "must be {path, parameter}: the device's place as [chain, device] and the parameter's name "
                                         "as rack_preset read lists it")
        if item.get("mode", "modulate") not in ("modulate", "remote"):
            check.bad(place + ".mode", "must be modulate or remote")
        if ("min" in item) != ("max" in item):
            check.bad(place, "needs both min and max, or neither")
        elif "min" in item:
            if not all(isinstance(item[key], (int, float)) and not isinstance(item[key], bool) and 0 <= item[key] <= 100 for key in ("min", "max")):
                check.bad(place, "min and max must be numbers from 0 to 100 (percent of the parameter's range)")
            elif not item["min"] < item["max"]:
                check.bad(place + ".min", "must be below max")
    paths = []
    for number, item in check.items(device.get("plugins", []), where + ".plugins"):
        place = "%s.plugins[%d]" % (where, number)
        if not check.keys(item, place, ("device", "vital"), ("device", "vital")):
            continue
        path = item.get("device")
        if not isinstance(path, list) or not path or not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in path):
            check.bad(place + ".device", "must be the plugin's place in the rack as [chain, device]")
        elif path in paths:
            check.bad(place + ".device", "names a plugin that another entry already patches")
        paths.append(path)
        try:
            from . import vital_patch
            if vital_patch.compile_patch(item.get("vital"))["wavetables"]:
                check.bad(place + ".vital", "cannot set a wavetable inside a rack; choose it in the rack you save as the source")
        except ValueError as error:
            check.bad(place + ".vital", str(error))
    if "plugins" in device and isinstance(device["plugins"], list) and not device["plugins"]:
        check.bad(where + ".plugins", "must list at least one plugin")
    for number, chain in check.items(device.get("chains", []), where + ".chains"):
        place = "%s.chains[%d]" % (where, number)
        if not check.keys(chain, place, ("chain", "preset", "name", "zone", "empty"), ("chain",)):
            continue
        if "chain" in chain:
            check.number(chain["chain"], place + ".chain", 0, 127)
        if "preset" in chain and check.text(chain["preset"], place + ".preset") and not _saved_rack(chain["preset"]):
            check.bad(place + ".preset", "must be a saved rack in Live's User Library, as Presets/.../name.adg")
        if "name" in chain:
            check.text(chain["name"], place + ".name")
        zone = chain.get("zone")
        if "zone" in chain and not (isinstance(zone, int) and not isinstance(zone, bool) and 0 <= zone <= 127) and not (
                isinstance(zone, list) and len(zone) == 2 and all(isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= 127 for n in zone)
                and zone[0] <= zone[1]):
            check.bad(place + ".zone", "must be a chain selector value 0 to 127, or [low, high]")
        if not isinstance(chain.get("empty", False), bool):
            check.bad(place + ".empty", "must be true or false")
    if "chains" in device and isinstance(device["chains"], list) and not device["chains"]:
        check.bad(where + ".chains", "must list at least one chain")
    source = device.get("rack")
    if "rack" in device and check.text(source, where + ".rack"):
        if not _saved_rack(source):
            check.bad(where + ".rack", "must be a saved rack in Live's User Library, as Presets/.../name.adg")
    name = device.get("name")
    if "name" in device and check.text(name, where + ".name"):
        if not _FILE_NAME.fullmatch(name) or name.strip(" .") != name:
            check.bad(where + ".name", "is also the new preset's file name, so it must be a plain file name")
        elif isinstance(source, str) and source.rsplit("/", 1)[-1][:-4].lower() == name.lower():
            check.bad(where + ".name", "is the saved rack's own name; the built rack needs another, so the saved one is kept")
    names, indexes = {}, set()
    listed = check.items(device.get("macros", []), where + ".macros")
    if "macros" in device and isinstance(device["macros"], list) and not listed:
        check.bad(where + ".macros", "must list at least one macro")
    for number, macro in listed:
        place = "%s.macros[%d]" % (where, number)
        if not check.keys(macro, place, ("index", "name", "targets"), ("index", "name", "targets")):
            continue
        index = macro.get("index")
        if "index" in macro and (isinstance(index, bool) or not isinstance(index, int) or not 0 <= index <= 15 or index in indexes):
            check.bad(place + ".index", "must be a macro number 0 to 15, used once")
        indexes.add(index if isinstance(index, int) else None)
        if "name" in macro and check.text(macro["name"], place + ".name"):
            if macro["name"] in names:
                check.bad(place + ".name", "is the name of another macro of this rack")
            names[macro["name"]] = index
        if "targets" in macro and not isinstance(macro["targets"], list):
            check.bad(place + ".targets", "must be a list")
    seen = set()
    for number, variation in check.items(device.get("variations", []), where + ".variations"):
        place = "%s.variations[%d]" % (where, number)
        if not check.keys(variation, place, ("name", "macros"), ("name", "macros")):
            continue
        if "name" in variation and check.text(variation["name"], place + ".name"):
            if variation["name"] in seen:
                check.bad(place + ".name", "is the name of another variation of this rack")
            seen.add(variation["name"])
        values = variation.get("macros")
        if "macros" not in variation:
            continue
        if not isinstance(values, dict) or not values:
            check.bad(place + ".macros", "must be an object of macro name: value, with at least one")
            continue
        for key, value in values.items():
            if key not in names:
                check.bad("%s.macros.%s" % (place, key), "is not a macro of this rack; it has: %s" % ", ".join(names))
            elif isinstance(value, str):
                check.text(value, "%s.macros.%s" % (place, key))
            else:
                check.number(value, "%s.macros.%s" % (place, key), 0, 127)
    if not isinstance(device.get("parameters", {}), dict):
        check.bad(where + ".parameters", "must be an object of name: value")
    else:
        for key, value in device.get("parameters", {}).items():
            check.level(value, "%s.parameters.%s" % (where, key))


def _check_preset(check, device, where):
    """A Max for Live device loaded from a preset the user saved, with audio files in its slots: {preset, name, files, parameters}."""
    if not check.keys(device, where, ("preset", "name", "files", "parameters"), ("preset", "name", "files")):
        return
    source = device.get("preset")
    if check.text(source, where + ".preset") and not (re.fullmatch(r"Presets/.+\.adv", source) and ".." not in source.split("/")
                                                      and ":" not in source and "\\" not in source):
        check.bad(where + ".preset", "must be a device preset saved in Live's User Library, as Presets/.../name.adv")
    name = device.get("name")
    if check.text(name, where + ".name") and (not _FILE_NAME.fullmatch(name) or name.strip(" .") != name):
        check.bad(where + ".name", "is also the new preset's file name: 1 to 120 characters, none of \\ / : * ? \" < > |")
    files = device.get("files")
    if not isinstance(files, dict) or not files:
        check.bad(where + ".files", "must give at least one slot its file: {\"Drop A\": \"C:\\\\...\\\\IR.wav\"}")
    else:
        for slot, path in files.items():
            if not isinstance(path, str) or not path.strip():
                check.bad("%s.files.%s" % (where, slot), "must be a path: inside the User Library (Samples/...) or a full path on the Live machine")
    if not isinstance(device.get("parameters", {}), dict):
        check.bad(where + ".parameters", "must be an object of name: value")
    else:
        for key, value in device.get("parameters", {}).items():
            check.level(value, "%s.parameters.%s" % (where, key))


def _check_device(check, device, where):
    if isinstance(device, dict) and "rack" in device and "device" not in device and "plugin" not in device:
        return _check_rack(check, device, where)
    if isinstance(device, dict) and "preset" in device and "device" not in device and "plugin" not in device:
        return _check_preset(check, device, where)
    if not check.keys(device, where, ("device", "plugin", "name", "parameters", "properties", "sidechain")):
        return
    if ("device" in device) == ("plugin" in device):
        check.bad(where, "needs exactly one of device (one of Live's own, by name), plugin (a third-party plugin, by name) "
                  "or rack (a rack saved in the User Library), or preset (a saved device preset given its audio files)")
    for key in ("device", "plugin", "name"):
        if key in device:
            check.text(device[key], "%s.%s" % (where, key))
    if "plugin" in device and "name" in device:
        check.bad(where + ".name", "cannot be given to a plugin: Live keeps a plugin device's own name. Leave it out; "
                  "the plugin is found by its plugin name")
    for key, value in (device.get("parameters") or {}).items() if isinstance(device.get("parameters", {}), dict) else ():
        check.level(value, "%s.parameters.%s" % (where, key))
    for key in ("parameters", "properties"):
        if not isinstance(device.get(key, {}), dict):
            check.bad("%s.%s" % (where, key), "must be an object of name: value")
    for key, value in (device.get("properties") or {}).items() if isinstance(device.get("properties", {}), dict) else ():
        if not isinstance(value, (bool, int, float, str)):
            check.bad("%s.properties.%s" % (where, key), "must be true, false, a number or the name of an option")
    if "sidechain" in device:
        side, place = device["sidechain"], where + ".sidechain"
        if check.keys(side, place, ("from", "channel", "on"), ("from",)):
            for key in ("from", "channel"):
                if key in side:
                    check.text(side[key], "%s.%s" % (place, key))
            if not isinstance(side.get("on", True), bool):
                check.bad(place + ".on", "must be true or false")


def _check_clips(check, track, where, tempo):
    """Arrangement MIDI clips: {name, start, end, notes: [{pitch, start, length, velocity}]}."""
    if track.get("kind") != "midi":
        check.bad(where, "only a midi track takes clips")
    spans = []
    for number, clip in check.items(track["clips"], where):
        place = "%s[%d]" % (where, number)
        if not check.keys(clip, place, ("name", "start", "end", "notes"), ("name", "start", "end", "notes")):
            continue
        if "name" in clip:
            check.text(clip["name"], place + ".name")
        start = check.time(clip["start"], place + ".start", tempo) if "start" in clip else None
        end = check.time(clip["end"], place + ".end", tempo) if "end" in clip else None
        if None in (start, end):
            continue
        if end <= start:
            check.bad(place + ".end", "must be later than the start")
            continue
        for other_start, other_end, other in spans:
            if start < other_end and other_start < end:
                check.bad(place, "overlaps clip '%s' of the same track" % other)
        spans.append((start, end, clip.get("name")))
        notes = check.items(clip.get("notes", []), place + ".notes")
        if isinstance(clip.get("notes"), list) and not notes:
            check.bad(place + ".notes", "must list at least one note")
        for index, note in notes:
            spot = "%s.notes[%d]" % (place, index)
            if not check.keys(note, spot, ("pitch", "start", "length", "velocity"), ("pitch",)):
                continue
            pitch = note.get("pitch")
            try:
                if isinstance(pitch, str):
                    note_number(pitch)
                elif "pitch" in note and (isinstance(pitch, bool) or not isinstance(pitch, int) or not 0 <= pitch <= 127):
                    raise ValueError
            except ValueError:
                check.bad(spot + ".pitch", "must be a MIDI note number 0 to 127 or a note name such as F#1 (middle C is C4)")
            begin = check.time(note["start"], spot + ".start", tempo) if "start" in note else 0.0
            if begin is not None and begin >= end - start:
                check.bad(spot + ".start", "must be inside the clip")
                begin = None
            if "length" in note:
                length = check.time(note["length"], spot + ".length", tempo)
                if length is not None and length <= 0:
                    check.bad(spot + ".length", "must be above 0")
                elif None not in (length, begin) and begin + length > end - start + 1e-6:
                    check.bad(spot + ".length", "runs past the end of the clip")
            if "velocity" in note:
                check.number(note["velocity"], spot + ".velocity", 1, 127)


def _clips_wanted(track, tempo):
    """A track's clips in beats, with every note written out in full."""
    wanted = []
    for clip in track.get("clips", []):
        start, end = beats(clip["start"], tempo), beats(clip["end"], tempo)
        notes = []
        for note in clip["notes"]:
            begin = beats(note["start"], tempo) if "start" in note else 0.0
            notes.append({"pitch": note_number(note["pitch"]) if isinstance(note["pitch"], str) else note["pitch"], "start_time": begin,
                          "duration": beats(note["length"], tempo) if "length" in note else end - start - begin,
                          "velocity": note.get("velocity", 100)})
        wanted.append({"name": clip["name"], "start": start, "end": end, "notes": notes})
    return wanted


def _check_loudness(check, target, where, tempo, audio_tracks):
    """How loud the master should be, and where to record to find out."""
    if not check.keys(target, where, ("lufs", "tolerance", "true_peak_max_dbtp", "from", "seconds", "capture", "device", "parameter"),
                      ("lufs", "from", "seconds", "capture")):
        return
    wanted = target.get("lufs")
    plain = lambda value: isinstance(value, (int, float)) and not isinstance(value, bool) and -70 <= value <= 0
    if "lufs" in target and not plain(wanted) and not (isinstance(wanted, list) and len(wanted) == 2 and all(plain(v) for v in wanted)
                                                       and wanted[0] < wanted[1]):
        check.bad(where + ".lufs", "must be a loudness from -70 to 0 LUFS, or [low, high]")
    if "tolerance" in target and check.number(target["tolerance"], where + ".tolerance") and not 0 < target["tolerance"] <= 6:
        check.bad(where + ".tolerance", "must be above 0 and at most 6 (LU)")
    if "true_peak_max_dbtp" in target:
        check.number(target["true_peak_max_dbtp"], where + ".true_peak_max_dbtp", -60, 0)
    if "from" in target:
        check.time(target["from"], where + ".from", tempo)
    if "seconds" in target and check.number(target["seconds"], where + ".seconds") and not 0 < target["seconds"] <= 3600:
        check.bad(where + ".seconds", "must be above 0 and at most 3600")
    if "capture" in target and check.text(target["capture"], where + ".capture") and target["capture"] not in audio_tracks:
        check.bad(where + ".capture", "must name an audio track of this spec: the stretch is recorded onto it (give that track "
                  "\"input\": \"Resampling\" and \"monitoring\": \"off\")")
    for key in ("device", "parameter"):
        if key in target:
            check.text(target[key], "%s.%s" % (where, key))


def _check_track(check, track, where, section, tempo=120.0):
    allowed = {"tracks": ("name", "kind", "color_index", "volume_db", "panning", "mute", "output", "input", "monitoring", "sends", "devices", "level", "clips", "group"),
               "returns": ("name", "color_index", "volume_db", "panning", "mute", "devices", "level"),
               "master": ("volume_db", "panning", "devices", "loudness")}[section]
    required = {"tracks": ("name", "kind"), "returns": ("name",), "master": ()}[section]
    if not check.keys(track, where, allowed, required):
        return
    if "name" in track:
        check.text(track["name"], where + ".name")
    if "kind" in track and track["kind"] not in KINDS + ("group",):
        check.bad(where + ".kind", "must be midi, audio or group")
    if track.get("kind") == "group":
        for key in ("input", "monitoring", "clips"):
            if key in track:
                check.bad(where, "a group track has no %s" % key)
    if "color_index" in track and (isinstance(track["color_index"], bool) or not isinstance(track["color_index"], int)
                                   or not 0 <= track["color_index"] <= 69):
        check.bad(where + ".color_index", "must be a whole number from 0 to 69 (Live's palette)")
    if "volume_db" in track and track["volume_db"] != "-inf":
        if isinstance(track["volume_db"], str):
            check.bad(where + ".volume_db", "must be a number of dB, or \"-inf\" for silence")
        else:
            check.number(track["volume_db"], where + ".volume_db")
    if "panning" in track:
        check.number(track["panning"], where + ".panning", -1, 1)
    if "mute" in track and not isinstance(track["mute"], bool):
        check.bad(where + ".mute", "must be true or false")
    for key in ("output", "input"):
        if key in track:
            check.text(track[key], "%s.%s" % (where, key))
    if "monitoring" in track and track["monitoring"] not in MONITORING:
        check.bad(where + ".monitoring", "must be in, auto or off")
    if "sends" in track:
        if not isinstance(track["sends"], dict):
            check.bad(where + ".sends", "must be an object of return name: level")
        else:
            for name, value in track["sends"].items():
                place = "%s.sends.%s" % (where, name)
                if isinstance(value, str):
                    if _display_number(value) is None or _display_number(value)[1] != "db":
                        check.bad(place, "must be a level such as \"-12 dB\" or \"-inf dB\", or a number from 0 to 1")
                else:
                    check.number(value, place, 0, 1)
    for index, device in check.items(track.get("devices", []), where + ".devices"):
        _check_device(check, device, "%s.devices[%d]" % (where, index))
    if "clips" in track:
        _check_clips(check, track, where + ".clips", tempo)
    if "level" in track and section != "master":
        place = where + ".level"
        if check.keys(track["level"], place, ("peak_db", "device", "parameter"), ("peak_db",)):
            if "peak_db" in track["level"]:
                check.number(track["level"]["peak_db"], place + ".peak_db", METER_FLOOR_DB, METER_CEILING_DB)
            for key in ("device", "parameter"):
                if key in track["level"]:
                    check.text(track["level"][key], "%s.%s" % (place, key))


def _check_parameter(check, parameter, where):
    if parameter in ("volume", "panning"):
        return
    if isinstance(parameter, dict) and set(parameter) == {"send"} and isinstance(parameter["send"], str):
        return
    if (isinstance(parameter, dict) and set(parameter) == {"device", "parameter"}
            and all(isinstance(parameter[key], str) and parameter[key] for key in parameter)):
        return
    check.bad(where, "must be \"volume\", \"panning\", {\"send\": return name} or {\"device\": name, \"parameter\": name}")


def _lfo_cycles(lfo, tempo):
    seconds = (beats(lfo["to"], tempo) - beats(lfo["from"], tempo)) * 60.0 / tempo
    return seconds * (lfo["rate_hz"] + lfo.get("to_rate_hz", lfo["rate_hz"])) / 2.0


def lfo_points(lfo, tempo):
    """Automation points for a slow LFO: {from, to, rate_hz, low, high} and
    optionally shape, phase, to_rate_hz and depth_lfo. The wave starts at the
    middle going up; phase (in cycles) moves that. Points are evenly spaced
    and joined by straight lines."""
    start, end = beats(lfo["from"], tempo), beats(lfo["to"], tempo)
    seconds = (end - start) * 60.0 / tempo
    rate, last_rate = float(lfo["rate_hz"]), float(lfo.get("to_rate_hz", lfo["rate_hz"]))
    steps = max(2, min(LFO_MAX_POINTS - 1, int(math.ceil(_lfo_cycles(lfo, tempo) * LFO_POINTS_PER_CYCLE - 1e-9))))
    middle, swing = (lfo["high"] + lfo["low"]) / 2.0, (lfo["high"] - lfo["low"]) / 2.0
    depth = lfo.get("depth_lfo")
    points = []
    for step in range(steps + 1):
        at = seconds * step / steps
        cycle = (lfo.get("phase", 0.0) + rate * at + (last_rate - rate) * at * at / (2.0 * seconds)) % 1.0
        if lfo.get("shape", "sine") == "sine":
            wave = math.sin(2.0 * math.pi * cycle)
        else:
            wave = 4.0 * cycle if cycle < 0.25 else 2.0 - 4.0 * cycle if cycle < 0.75 else 4.0 * cycle - 4.0
        if depth:
            wave *= 1.0 - depth["amount"] * (1.0 - math.sin(2.0 * math.pi * depth["rate_hz"] * at)) / 2.0
        points.append({"time": start + (end - start) * step / steps, "value": middle + swing * wave, "curve": "linear"})
    return points


def _check_lfo(check, lfo, where, tempo):
    if not check.keys(lfo, where, ("from", "to", "rate_hz", "to_rate_hz", "low", "high", "shape", "phase", "depth_lfo"),
                      ("from", "to", "rate_hz", "low", "high")):
        return
    start = check.time(lfo["from"], where + ".from", tempo) if "from" in lfo else None
    end = check.time(lfo["to"], where + ".to", tempo) if "to" in lfo else None
    good = None not in (start, end)
    if good and end <= start:
        check.bad(where + ".to", "must be later than from")
        good = False
    for key in ("rate_hz", "to_rate_hz"):
        if key in lfo and not check.number(lfo[key], "%s.%s" % (where, key), 0.0001, 20):
            good = False
    for key in ("low", "high"):
        if key in lfo and not check.number(lfo[key], "%s.%s" % (where, key)):
            good = False
    if all(isinstance(lfo.get(key), (int, float)) and not isinstance(lfo.get(key), bool) for key in ("low", "high")) and lfo["high"] <= lfo["low"]:
        check.bad(where + ".high", "must be above low")
    if lfo.get("shape", "sine") not in LFO_SHAPES:
        check.bad(where + ".shape", "must be sine or triangle")
    if "phase" in lfo:
        check.number(lfo["phase"], where + ".phase", 0, 1)
    if "depth_lfo" in lfo and check.keys(lfo["depth_lfo"], where + ".depth_lfo", ("rate_hz", "amount"), ("rate_hz", "amount")):
        if "rate_hz" in lfo["depth_lfo"]:
            check.number(lfo["depth_lfo"]["rate_hz"], where + ".depth_lfo.rate_hz", 0.0001, 20)
        if "amount" in lfo["depth_lfo"]:
            check.number(lfo["depth_lfo"]["amount"], where + ".depth_lfo.amount", 0, 1)
    if good and "rate_hz" in lfo:
        cycles = _lfo_cycles(lfo, tempo)
        if cycles * LFO_FEWEST_PER_CYCLE > LFO_MAX_POINTS - 1:
            check.bad(where, "is too fast to write as automation: %.0f cycles, and at most %d fit. Shorten the stretch, "
                      "or use the instrument's own LFO for a rate like this" % (cycles, (LFO_MAX_POINTS - 1) // LFO_FEWEST_PER_CYCLE))


def _check_lane(check, lane, where, tempo, not_regular):
    if not check.keys(lane, where, ("track", "parameter", "points", "lfo"), ("track", "parameter")):
        return
    if ("points" in lane) == ("lfo" in lane):
        check.bad(where, "needs exactly one of points and lfo")
    if "lfo" in lane:
        _check_lfo(check, lane["lfo"], where + ".lfo", tempo)
    if "track" in lane and check.text(lane["track"], where + ".track") and lane["track"] in not_regular:
        check.bad(where + ".track", "is a return track; Live can only automate regular tracks through this route")
    if "parameter" in lane:
        _check_parameter(check, lane["parameter"], where + ".parameter")
    times = []
    for index, point in check.items(lane.get("points", []), where + ".points"):
        place = "%s.points[%d]" % (where, index)
        if not check.keys(point, place, ("time", "value", "curve"), ("time", "value")):
            continue
        if "time" in point:
            times.append(check.time(point["time"], place + ".time", tempo))
        if "value" in point:
            check.level(point["value"], place + ".value")
        if point.get("curve", "linear") not in CURVES:
            check.bad(place + ".curve", "must be one of " + ", ".join(CURVES))
    if isinstance(lane.get("points"), list):
        known = [time for time in times if time is not None]
        if len(set(known)) < 2:
            check.bad(where + ".points", "needs points at two different times or more")
        elif any(a > b for a, b in zip(known, known[1:])):
            check.bad(where + ".points", "must be in time order")


def _check_state_table(check, table, tempo, not_regular):
    where = "state_table"
    if not check.keys(table, where, ("states", "rows", "end", "locators"), ("states", "rows", "end")):
        return
    end = check.time(table["end"], where + ".end", tempo) if "end" in table else None
    if not isinstance(table.get("locators", False), bool):
        check.bad(where + ".locators", "must be true or false")
    starts, fades = [], []
    states = check.items(table.get("states", []), where + ".states")
    if isinstance(table.get("states"), list) and len(states) < 2:
        check.bad(where + ".states", "needs two states or more")
    for index, state in states:
        place = "%s.states[%d]" % (where, index)
        if not check.keys(state, place, ("name", "time", "fade"), ("name", "time")):
            starts.append(None), fades.append(0.0)
            continue
        if "name" in state:
            check.text(state["name"], place + ".name")
        start = check.time(state["time"], place + ".time", tempo) if "time" in state else None
        fade = check.time(state["fade"], place + ".fade", tempo) if "fade" in state else 0.0
        if start is not None and starts and starts[-1] is not None and start <= starts[-1]:
            check.bad(place + ".time", "must be later than the state before it")
        starts.append(start), fades.append(fade or 0.0)
    for index in range(len(starts) - 1):
        if None not in (starts[index], starts[index + 1]) and fades[index] and starts[index] + fades[index] > starts[index + 1]:
            check.bad("%s.states[%d].fade" % (where, index), "runs past the start of the next state")
    if end is not None and starts and starts[-1] is not None and end <= starts[-1] + fades[-1]:
        check.bad(where + ".end", "must be later than the last state and its fade")
    for index, row in check.items(table.get("rows", []), where + ".rows"):
        place = "%s.rows[%d]" % (where, index)
        if not check.keys(row, place, ("track", "parameter", "values", "curve"), ("track", "parameter", "values")):
            continue
        if "track" in row and check.text(row["track"], place + ".track") and row["track"] in not_regular:
            check.bad(place + ".track", "is a return track; Live can only automate regular tracks through this route")
        if "parameter" in row:
            _check_parameter(check, row["parameter"], place + ".parameter")
        if row.get("curve", "linear") not in CURVES:
            check.bad(place + ".curve", "must be one of " + ", ".join(CURVES))
        values = row.get("values")
        if not isinstance(values, list) or len(values) != len(states):
            check.bad(place + ".values", "needs one value per state (%d)" % len(states))
        elif values[0] is None:
            check.bad(place + ".values", "needs a value for the first state; null means 'as in the state before'")
        else:
            for position, value in enumerate(values):
                if value is not None:
                    check.level(value, "%s.values[%d]" % (place, position))


def parse_spec(data):
    """Check a spec and return it with every optional part filled in. Raises SpecError."""
    check = _Check()
    if not check.keys(data, "", ("name", "tempo", "tracks", "returns", "master", "locators", "automation", "state_table", "manual", "measure", "exports", "seed_group", "set_file", "modulators")):
        raise SpecError(check.problems)
    if "seed_group" in data:
        check.text(data["seed_group"], "seed_group")
    tempo = data.get("tempo")
    if tempo is not None and not check.number(tempo, "tempo", 20, 999):
        tempo = None
    nominal = float(tempo or 120.0)
    if "name" in data:
        check.text(data["name"], "name")
    names = {}
    for section in ("returns", "tracks"):
        seen = set()
        for index, track in check.items(data.get(section, []), section):
            where = "%s[%d]" % (section, index)
            _check_track(check, track, where, section, nominal)
            name = track.get("name") if isinstance(track, dict) else None
            if isinstance(name, str):
                if name in seen:
                    check.bad(where + ".name", "'%s' is used twice; things are found by name, so names must differ" % name)
                seen.add(name)
        names[section] = seen
    listed = [track for track in data.get("tracks", []) if isinstance(track, dict)] if isinstance(data.get("tracks", []), list) else []
    groups = set(track.get("name") for track in listed if track.get("kind") == "group")
    for index, track in enumerate(data.get("tracks", []) if isinstance(data.get("tracks", []), list) else []):
        if isinstance(track, dict) and "group" in track and check.text(track["group"], "tracks[%d].group" % index):
            if track["group"] not in groups:
                check.bad("tracks[%d].group" % index, "must name a track of this spec whose kind is group")
            elif track.get("kind") == "group":
                check.bad("tracks[%d].group" % index, "a group inside a group is not built")
    if "master" in data:
        _check_track(check, data["master"], "master", "master")
        if isinstance(data["master"], dict) and "loudness" in data["master"]:
            audio = set(track.get("name") for track in data.get("tracks", []) if isinstance(track, dict) and track.get("kind") == "audio")
            _check_loudness(check, data["master"]["loudness"], "master.loudness", nominal, audio)
    not_regular = names["returns"] - names["tracks"]
    for index, locator in check.items(data.get("locators", []), "locators"):
        where = "locators[%d]" % index
        if check.keys(locator, where, ("time", "name"), ("time", "name")):
            if "time" in locator:
                check.time(locator["time"], where + ".time", nominal)
            if "name" in locator:
                check.text(locator["name"], where + ".name")
    for index, lane in check.items(data.get("automation", []), "automation"):
        _check_lane(check, lane, "automation[%d]" % index, nominal, not_regular)
    if data.get("state_table") is not None:
        _check_state_table(check, data["state_table"], nominal, not_regular)
    for index, step in check.items(data.get("manual", []), "manual"):
        check.text(step, "manual[%d]" % index)
    targets = [track for section in ("returns", "tracks") for track in data.get(section, []) if isinstance(track, dict) and "level" in track]
    window = data.get("measure")
    if window is not None and check.keys(window, "measure", ("from", "seconds", "tolerance_db"), ("from", "seconds")):
        if "from" in window:
            check.time(window["from"], "measure.from", nominal)
        if "seconds" in window and check.number(window["seconds"], "measure.seconds") and not 0 < window["seconds"] <= 300:
            check.bad("measure.seconds", "must be above 0 and at most 300")
        if "tolerance_db" in window and check.number(window["tolerance_db"], "measure.tolerance_db") and not 0 < window["tolerance_db"] <= 12:
            check.bad("measure.tolerance_db", "must be above 0 and at most 12")
    elif window is None and targets:
        check.bad("measure", "is required when a track has a level target: {\"from\": time, \"seconds\": how long to play}")
    files = set()
    for index, export in check.items(data.get("exports", []), "exports"):
        where = "exports[%d]" % index
        if not check.keys(export, where, ("name", "file", "expect", "from", "to"), ("name", "file", "expect")):
            continue
        if ("from" in export) != ("to" in export):
            check.bad(where, "from and to go together: the stretch of the Arrangement the file is exported from")
        elif "from" in export:
            good = [check.time(export[key], "%s.%s" % (where, key), nominal) for key in ("from", "to")]
            if all(good) and beats(export["to"], nominal) <= beats(export["from"], nominal):
                check.bad(where + ".to", "must be after from")
        if "name" in export:
            check.text(export["name"], where + ".name")
        if "file" in export and check.text(export["file"], where + ".file"):
            if not _FILE_NAME.fullmatch(export["file"]):
                check.bad(where + ".file", "must be a plain file name, without a folder")
            elif export["file"].lower() in files:
                check.bad(where + ".file", "is the file of another export")
            files.add(export["file"].lower())
        if "expect" in export:
            from . import export_checks
            try:
                export_checks.expectations(export["expect"])
            except ValueError as error:
                check.bad(where + ".expect", str(error))
    if "set_file" in data:
        # What only the set file can hold; applied to a copy of a saved set by the patch action (MCP_Server/set_file.py).
        section = data["set_file"]
        kinds = ("automation", "sends", "follow_actions", "fades")
        if not isinstance(section, dict) or not section or set(section) - set(kinds):
            check.bad("set_file", "must hold one or more of: " + ", ".join(kinds))
        else:
            for kind, entries in section.items():
                if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
                    check.bad("set_file." + kind, "must be a list of objects")
    modulators = _check_modulators(check, data)
    if check.problems:
        raise SpecError(check.problems)
    return {"name": data.get("name"), "tempo": None if tempo is None else float(tempo), "exports": list(data.get("exports", [])),
            "set_file": data.get("set_file"), "modulators": modulators,
            "tracks": list(data.get("tracks", [])), "returns": list(data.get("returns", [])), "master": data.get("master"),
            "locators": list(data.get("locators", [])), "automation": list(data.get("automation", [])),
            "state_table": data.get("state_table"), "manual": list(data.get("manual", [])), "measure": data.get("measure"),
            "seed_group": data.get("seed_group")}


def load_spec(path):
    """Read and check a spec file. Raises SpecError for a missing file or bad JSON too."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except OSError as error:
        raise SpecError(["cannot read %s: %s" % (path, error.strerror or error)])
    except ValueError as error:
        raise SpecError(["%s is not valid JSON: %s" % (path, error)])
    return parse_spec(data)


def lanes_from_state_table(table, tempo):
    """One automation lane per row. A state starts at its time; the move into it
    takes its fade (none: a step). null keeps the value of the state before.
    The last state is held to the table's end: Live drops a parameter back to
    its earlier value where the written automation stops."""
    starts = [beats(state["time"], tempo) for state in table["states"]]
    fades = [beats(state["fade"], tempo) if "fade" in state else 0.0 for state in table["states"]]
    lanes = []
    for row in table["rows"]:
        curve, current = row.get("curve", "linear"), row["values"][0]
        points = [{"time": starts[0], "value": current, "curve": "hold"}]
        for start, fade, value in list(zip(starts, fades, row["values"]))[1:]:
            if value is None or value == current:
                continue
            if fade:
                points.append({"time": start, "value": current, "curve": curve})
                points.append({"time": start + fade, "value": value, "curve": "hold"})
            else:
                points.append({"time": start, "value": value, "curve": "hold"})
            current = value
        points.append({"time": beats(table["end"], tempo), "value": current, "curve": "hold"})
        lanes.append({"track": row["track"], "parameter": row["parameter"], "points": points})
    return lanes


def _all_lanes(spec, tempo):
    lanes = [{"track": lane["track"], "parameter": lane["parameter"],
              "points": lfo_points(lane["lfo"], tempo) if "lfo" in lane else
              [{"time": beats(point["time"], tempo), "value": point["value"], "curve": point.get("curve", "linear")}
               for point in lane["points"]]} for lane in spec["automation"]]
    if spec["state_table"]:
        lanes += lanes_from_state_table(spec["state_table"], tempo)
    return lanes


def _all_locators(spec, tempo):
    found = [(beats(locator["time"], tempo), locator["name"]) for locator in spec["locators"]]
    table = spec["state_table"]
    if table and table.get("locators"):
        found += [(beats(state["time"], tempo), state["name"]) for state in table["states"]]
    return found


# ── the MCP's own modulators ─────────────────────────────────────────────────

_MODULATOR_SETTINGS = ("source", "shape", "rate", "min", "max", "attack", "release", "gain")


def _check_modulators(check, data):
    """[{on, name, target, settings}] from the spec's modulators: each is the MCP's Max for Live modulator on the
    track `on`, moving one parameter named by track, device and parameter (or a mixer control or a send)."""
    from . import max_modulator
    tracks = [track.get("name") for track in data.get("tracks", []) if isinstance(track, dict)]
    returns = [name for track in data.get("returns", []) if isinstance(track, dict) and isinstance(track.get("name"), str)
               for name in _answers_to("return", track["name"]) + ["%s-%s" % (letter, track["name"]) for letter in "ABCDEFGHIJKL"]]
    found, seen = [], set()
    for number, item in check.items(data.get("modulators", []), "modulators"):
        where = "modulators[%d]" % number
        if not check.keys(item, where, ("on", "name", "target") + _MODULATOR_SETTINGS, ("on", "target")):
            continue
        name = item.get("name", max_modulator.DEVICE_NAME)
        if not check.text(item["on"], where + ".on") or not check.text(name, where + ".name"):
            continue
        if item["on"] not in tracks:
            check.bad(where + ".on", "names no track of this spec")
        if (item["on"], name) in seen:
            check.bad(where + ".name", "has the same name as another modulator on that track; give each its own")
        seen.add((item["on"], name))
        target = item["target"]
        if check.keys(target, where + ".target", ("track", "return", "master", "device", "device_path", "parameter", "mixer", "send")):
            if len([key for key in ("track", "return", "master") if key in target]) != 1 or target.get("master", True) is not True:
                check.bad(where + ".target", "needs exactly one of track, return or master (master: true)")
            kinds = [key for key in ("parameter", "mixer", "send") if key in target]
            if "device" in target or "device_path" in target or "parameter" in target:
                if ("device" in target) == ("device_path" in target) or kinds != ["parameter"]:
                    check.bad(where + ".target", "a device's parameter is given as device (its name) or device_path, and parameter (its name)")
                path = target.get("device_path", [0])
                if not isinstance(path, list) or len(path) not in (1, 3, 5) or not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in path):
                    check.bad(where + ".target.device_path", "must be [device], [device, chain, device] or [device, chain, device, chain, device]")
            elif kinds == ["mixer"]:
                if target["mixer"] not in ("volume", "pan"):
                    check.bad(where + ".target.mixer", "must be volume or pan (a send is given as send: the return's name)")
            elif kinds == ["send"]:
                if target["send"] not in returns:
                    check.bad(where + ".target.send", "names no return of this spec")
            else:
                check.bad(where + ".target", "needs what to move: device and parameter, mixer (volume or pan), or send (a return's name)")
        settings = dict((key, item[key]) for key in _MODULATOR_SETTINGS if key in item)
        try:
            max_modulator.setting_fields(settings)
        except ValueError as error:
            check.bad(where, str(error))
        found.append({"on": item["on"], "name": name, "target": target, "settings": settings})
    return found


def _modulator_target(item, state, live):
    """(the target as max_modulator.modulate takes it, its numbers, a few words for it), from what Live holds now.
    Raises ValueError when what the spec names is not there."""
    from . import max_modulator
    target = item["target"]
    if "master" in target:
        there, words = {"track_type": "master", "track_index": 0}, "the master"
    elif "return" in target:
        index = _return_index(state, target["return"])
        if index is None:
            raise ValueError("there is no return '%s' in Live" % target["return"])
        there, words = {"track_type": "return", "track_index": index}, "return '%s'" % target["return"]
    else:
        rows = state["rows"]["track"].get(target["track"], [])
        if len(rows) != 1:
            raise ValueError("there %s named '%s' in Live" % ("is no track" if not rows else "are %d tracks" % len(rows), target["track"]))
        there, words = {"track_type": "track", "track_index": rows[0]["track_index"]}, "track '%s'" % target["track"]
    if "mixer" in target:
        asked = dict(there, mixer=target["mixer"])
        return asked, max_modulator.target_fields(asked), "%s %s" % (words, target["mixer"])
    if "send" in target:
        index = _return_index(state, target["send"])
        if index is None:
            raise ValueError("there is no return '%s' in Live" % target["send"])
        asked = dict(there, mixer="send", send_index=index)
        return asked, max_modulator.target_fields(asked), "%s send to '%s'" % (words, target["send"])
    path = target.get("device_path")
    if path is None:
        listed = live.send("get_device_chain", dict(there)).get("devices", [])
        named = [device for device in listed if device.get("name") == target["device"]]
        if len(named) != 1:
            raise ValueError("there %s '%s' on %s" % ("is no device" if not named else "are %d devices named" % len(named), target["device"], words))
        path = named[0]["device_path"]
    device = max_modulator._target_device(live.send, there, path)
    held = [parameter for parameter in device.get("parameters", []) if parameter["name"] == target["parameter"]]
    if len(held) != 1:
        raise ValueError("%s on %s has no parameter '%s'; it has: %s" % (device.get("name"), words, target["parameter"],
                                                                        ", ".join(p["name"] for p in device.get("parameters", [])[1:])))
    numbers = max_modulator.target_fields(dict(there, device_path=path, parameter_index=held[0]["parameter_index"]))
    return dict(there, device_path=path, parameter=target["parameter"]), numbers, "%s / %s / %s" % (words, device.get("name"), target["parameter"])


def modulator_differences(spec, state, live):
    """Where a modulator of the spec is missing, points elsewhere or is set otherwise. Reads only."""
    from . import max_modulator
    for item in spec["modulators"]:
        where = "modulator '%s' on track '%s'" % (item["name"], item["on"])
        rows = state["rows"]["track"].get(item["on"], [])
        if len(rows) != 1:
            yield _Diff("modulators", where, "exists", True, False, reason="track '%s' is not in Live (or more than once)" % item["on"])
            continue
        try:
            asked, numbers, words = _modulator_target(item, state, live)
        except ValueError as error:
            yield _Diff("modulators", where, "target", "in Live", "missing", reason=str(error))
            continue
        wanted = dict(numbers, Map=1, **max_modulator.setting_fields(item["settings"]))
        chain = live.send("get_device_chain", _address(rows[0])).get("devices", [])
        mine = [device for device in chain if device.get("name") == item["name"] and str(device.get("class_name", "")).startswith("MxDevice")]
        fix = ("modulate", {"track_index": rows[0]["track_index"], "target": asked, "settings": dict(item["settings"]), "name": item["name"]})
        if not mine:
            yield _Diff("modulators", where, "points at", words, "not on the track", fix, "loaded and pointed at " + words)
            continue
        held = dict((parameter["name"], parameter["value"]) for parameter in mine[0].get("parameters", []))
        off = dict((key, held.get(key)) for key, value in wanted.items()
                   if held.get(key) is None or abs(float(held[key]) - float(value)) > 1e-4 * max(1.0, abs(float(value))))
        if off:
            yield _Diff("modulators", where, "points at", words, "set otherwise: " + ", ".join("%s %s" % (key, "%g" % value if value is not None else "missing")
                                                                                             for key, value in sorted(off.items())),
                        fix, "pointed at " + words)


# ── talking to Live ──────────────────────────────────────────────────────────

class _Live:
    def __init__(self, send):
        self.send = send

    def batch(self, operations, size=BATCH):
        """Run commands in batches. Yields (index, result, error) in order; a
        command after a failed one is sent again in the next batch."""
        position = 0
        while position < len(operations):
            chunk = operations[position:position + size]
            answer = self.send("batch", {"operations": [{"command": command, "params": params} for command, params in chunk]})
            moved = 0
            for item in answer["results"]:
                if item["status"] == "skipped":
                    break
                moved += 1
                if item["status"] == "ok":
                    yield position + item["index"], item["result"], None
                else:
                    yield position + item["index"], None, str(item["error"]["message"])
            if not moved:
                raise RuntimeError("Live answered a batch without running it")
            position += moved

    def read(self, operations, size=BATCH):
        """Results in order; a read that failed gives its error as a string under 'error'."""
        results = [None] * len(operations)
        for index, result, error in self.batch(operations, size):
            results[index] = {"error": error} if error is not None else result
        return results


def _answers_to(section, name):
    """The names a track is found by. Live shows a return as 'A-Hall' when it
    was named 'Hall', so a return answers to both."""
    match = re.fullmatch(r"[A-L]-(.+)", name) if section == "return" else None
    return [name, match.group(1)] if match else [name]


def _return_index(state, name):
    return next((index for index, row in enumerate(state["returns"]) if name in _answers_to("return", row["name"])), None)


def _address(row):
    return {"track_index": row["track_index"], "track_type": row["track_type"]}


def _wanted_tracks(spec):
    """(section, spec track, label) for every track the spec describes."""
    found = [("return", track, "return '%s'" % track["name"]) for track in spec["returns"]]
    found += [("track", track, "track '%s'" % track["name"]) for track in spec["tracks"]]
    if spec["master"] is not None:
        found.append(("master", dict(spec["master"], name=None), "master"))
    return found


def _device_names(device):
    kind = device.get("device", device.get("plugin", device.get("name")))
    return device.get("name", kind), kind


def _match_devices(wanted, chain):
    """Which chain position holds each wanted device (None: not there). By its
    name first, then by the name a freshly inserted one has."""
    taken, matches = set(), [None] * len(wanted)
    def take(index, fits):
        for position, found in enumerate(chain):
            if position not in taken and fits(found):
                matches[index] = position
                taken.add(position)
                return
    for use_default in (False, True):
        for index, device in enumerate(wanted):
            if matches[index] is None:
                name = _device_names(device)[1 if use_default else 0]
                take(index, lambda found: found.get("name") == name)
    # A plugin's device may not carry the name its browser entry has, and
    # Live will not rename it: what is left is matched by being a plugin.
    for index, device in enumerate(wanted):
        if matches[index] is None and "plugin" in device:
            take(index, lambda found: "PluginDevice" in str(found.get("class_name", "")))
    return matches


def read_state(spec, live):
    """Everything in the open set that the spec talks about."""
    transport, structure, locators = live.read([("get_transport", {}), ("get_structure", {"limit": 128}), ("get_locators", {})])
    for answer in (transport, structure, locators):
        if "error" in answer:
            raise RuntimeError(answer["error"])
    if "returns" not in structure:
        raise Refused(["the Remote Script in Live is older than this server; install the current one and restart Live"])
    state = {"tempo": float(transport["tempo"]), "playing": bool(transport["is_playing"]),
             "tracks": structure["tracks"], "returns": structure["returns"], "truncated": bool(structure.get("truncated")),
             "locators": [(float(cue["time"]), cue.get("name", "")) for cue in locators.get("locators", [])], "detail": {}}
    rows = {"track": {}, "return": {}}
    for section, listed in (("track", structure["tracks"]), ("return", structure["returns"])):
        for row in listed:
            for name in _answers_to(section, row["name"]):
                rows[section].setdefault(name, []).append(row)
    state["rows"] = rows
    wanted = [("return", track["name"]) for track in spec["returns"]] + [("track", track["name"]) for track in spec["tracks"]]
    wanted += [("track", lane["track"]) for lane in spec["automation"]]
    wanted += [("track", row["track"]) for row in (spec["state_table"] or {}).get("rows", [])]
    present = []
    for key in dict.fromkeys(wanted):
        if len(rows[key[0]].get(key[1], [])) == 1:
            present.append((key, rows[key[0]][key[1]][0]))
    if spec["master"] is not None:
        present.append((("master", None), {"track_index": 0, "track_type": "master", "name": None}))
    reads = []
    for key, row in present:
        reads += [("get_mixer_state", _address(row)), ("get_device_chain", _address(row))]
        if key[0] == "track":
            reads.append(("get_track_routing", _address(row)))
    answers = iter(live.read(reads))
    for key, row in present:
        detail = {"row": row, "mixer": next(answers), "chain": next(answers), "routing": next(answers) if key[0] == "track" else None}
        if key[0] == "master" and "target_id" in detail["mixer"]:
            row["target_id"] = detail["mixer"]["target_id"]
        state["detail"][key] = detail
    extra = []
    for section, track, _ in _wanted_tracks(spec):
        detail = state["detail"].get((section, track["name"]))
        if detail is None or "error" in detail["chain"]:
            continue
        chain = detail["chain"].get("devices", [])
        detail["matches"] = _match_devices(track.get("devices", []), chain)
        detail["properties"], detail["sidechain"] = {}, {}
        for index, device in enumerate(track.get("devices", [])):
            position = detail["matches"][index]
            if position is None:
                continue
            where = dict(_address(detail["row"]), device_path=chain[position]["device_path"])
            if device.get("properties") or device.get("variations"):
                extra.append((detail["properties"], index, ("get_device_properties", where)))
            if "rack" in device:
                extra.append((detail.setdefault("built", {}), index, ("rack_preset", {"action": "read", "source": _built_preset(device)})))
            if device.get("sidechain"):
                extra.append((detail["sidechain"], index, ("get_device_routing", where)))
    for (holder, index, _), answer in zip(extra, live.read([read for _, _, read in extra])):
        holder[index] = answer
    _read_clips(spec, state, live)
    return state


def _read_clips(spec, state, live):
    """The Arrangement clips of each track the spec gives clips, and the notes
    of those that stand where the spec puts one."""
    tempo = spec["tempo"] or state["tempo"]
    holders = [(state["detail"][("track", track["name"])], _clips_wanted(track, tempo))
               for track in spec["tracks"] if track.get("clips") and ("track", track["name"]) in state["detail"]]
    listed = live.read([("get_arrangement_clips", {"track_index": detail["row"]["track_index"]}) for detail, _ in holders])
    reads = []
    for (detail, wanted), answer in zip(holders, listed):
        detail["clips"], detail["notes"] = answer, {}
        for clip in answer.get("clips", []):
            if clip.get("is_midi_clip") and any(abs(clip["start_time"] - want["start"]) < 0.01 and clip.get("name") == want["name"] for want in wanted):
                reads.append((detail, clip["clip_index"], ("get_notes", {
                    "track_index": detail["row"]["track_index"], "location": "arrangement", "clip_index": clip["clip_index"],
                    "clip_id": clip.get("target_id")})))
    for (detail, index, _), answer in zip(reads, live.read([read for _, _, read in reads])):
        detail["notes"][index] = answer


def _clip_differences(track, where, detail, tempo):
    listed = detail.get("clips") or {}
    # Arrangement clips live on regular tracks only; the clip command takes no track_type.
    target = {"track_index": detail["row"]["track_index"], "target_id": detail["row"].get("target_id")}
    for want in _clips_wanted(track, tempo):
        label = "%s / clip '%s'" % (where, want["name"])
        if "error" in listed:
            yield _Diff("clips", label, "exists", True, None, reason=listed["error"])
            continue
        clips = listed.get("clips", [])
        here = [clip for clip in clips if abs(clip["start_time"] - want["start"]) < 0.01 and clip.get("name") == want["name"]]
        if not here:
            blocking = [clip for clip in clips if clip["start_time"] < want["end"] - 1e-6 and want["start"] < clip["end_time"] - 1e-6]
            if blocking:
                yield _Diff("clips", label, "exists", True, False, reason="clip '%s' (beat %g to %g) is in the way, and nothing is "
                            "written over a clip; move or delete it in Live" % (blocking[0].get("name"), blocking[0]["start_time"], blocking[0]["end_time"]))
            else:
                yield _Diff("clips", label, "exists", True, False, ("edit_arrangement_clip", dict(
                    target, action="create", start_time=want["start"], length=want["end"] - want["start"], name=want["name"],
                    notes=want["notes"])), "created from beat %g to %g with %d note(s)" % (want["start"], want["end"], len(want["notes"])))
            continue
        clip = here[0]
        if abs(clip["end_time"] - want["end"]) >= 0.01:
            yield _Diff("clips", label, "end", want["end"], clip["end_time"],
                        reason="the clip is there with another length; change it in Live, or delete the clip and build again")
        held = detail["notes"].get(clip["clip_index"]) or {}
        if "error" in held:
            yield _Diff("clips", label, "notes", "readable", None, reason=held["error"])
            continue
        def key(note):
            return (int(note["pitch"]), round(float(note["start_time"]), 3), round(float(note["duration"]), 3), int(round(note["velocity"])))
        found, wanted = sorted(key(note) for note in held.get("notes", [])), sorted(key(note) for note in want["notes"])
        if found != wanted:
            yield _Diff("clips", label, "notes", "%d note(s) as the spec lists them" % len(wanted), "%d note(s) that differ" % len(found),
                        reason="notes are not removed from here; change them in Live, or delete the clip and build again")


def _uses_groups(spec):
    return any(track["kind"] == "group" or track.get("group") for track in spec["tracks"])


def _group_of(state, row):
    """The name of the group a track of the set is in, or None."""
    inside = row.get("group_index")
    return None if inside is None else state["tracks"][inside]["name"]


def _seed_group(spec, state):
    """The row of the group that new groups are copied from, or the reason there is none."""
    name = spec.get("seed_group")
    if not name:
        return ("Live cannot make a group; give the spec a seed_group, the name of a group in the set (kept in the template, "
                "holding one track) that each new group is copied from")
    found = state["rows"]["track"].get(name, [])
    if not found:
        return "there is no group named '%s' in the set to copy; make one by hand (select a track, Ctrl+G) and build again" % name
    if found[0].get("kind") != "group":
        return "'%s' is not a group, so it cannot be copied into one" % name
    return found[0]


def _problems(spec, state):
    """Reasons this spec cannot be applied to this set, found without writing."""
    problems = []
    if state["truncated"]:
        problems.append("the set has more than 128 tracks or returns, which is more than can be checked")
    rows = state["rows"]
    used = [("track", track["name"]) for track in spec["tracks"]] + [("return", track["name"]) for track in spec["returns"]]
    if _uses_groups(spec):
        if not all("group_index" in row for row in state["tracks"]):
            problems.append("the spec has groups, and the Remote Script in Live is older than this server and does not report them; "
                            "install the current one and restart Live")
        if spec.get("seed_group"):
            used.append(("track", spec["seed_group"]))
    for track in spec["tracks"]:
        used += [("track", device["sidechain"]["from"]) for device in track.get("devices", []) if device.get("sidechain")]
        if "output" in track:
            used.append(("track", track["output"]))
    for section, name in dict.fromkeys(used):
        if len(rows[section].get(name, [])) > 1:
            problems.append("Live has %d %ss named '%s'; rename them so the name means one thing"
                            % (len(rows[section][name]), section, name))
    returns = set(rows["return"]) | set(track["name"] for track in spec["returns"])
    tracks = set(rows["track"]) | set(track["name"] for track in spec["tracks"])
    for track in spec["tracks"]:
        for name in track.get("sends", {}):
            if name not in returns:
                problems.append("track '%s' sends to '%s', but there is no return of that name in the spec or in Live"
                                % (track["name"], name))
    lanes = list(spec["automation"]) + list((spec["state_table"] or {}).get("rows", []))
    for lane in lanes:
        if lane["track"] not in tracks:
            problems.append("automation names track '%s', which is not in the spec or in Live" % lane["track"])
        elif len(rows["track"].get(lane["track"], [])) > 1:
            problems.append("Live has %d tracks named '%s'; automation cannot tell them apart"
                            % (len(rows["track"][lane["track"]]), lane["track"]))
        parameter = lane["parameter"]
        if isinstance(parameter, dict) and "send" in parameter and parameter["send"] not in returns:
            problems.append("automation names a send to '%s', but there is no return of that name" % parameter["send"])
    return list(dict.fromkeys(problems))


# ── differences ──────────────────────────────────────────────────────────────

class _Diff:
    def __init__(self, phase, where, field, wanted, found, fix=None, what=None, reason=None):
        self.phase, self.where, self.field, self.wanted, self.found = phase, where, field, wanted, found
        self.fix, self.reason = fix, reason
        self.what = what or "%s set to %s" % (field, wanted)

    def public(self):
        out = {"where": self.where, "field": self.field, "wanted": self.wanted, "found": self.found, "fixable": self.fix is not None}
        if self.reason:
            out["reason"] = self.reason
        return out


def _automated_by_spec(spec, state):
    """The parameters the spec automates, as (track, ...) keys."""
    keys = set()
    for lane in list(spec["automation"]) + list((spec["state_table"] or {}).get("rows", [])):
        parameter = lane["parameter"]
        if isinstance(parameter, str):
            keys.add((lane["track"], parameter))
        elif "send" in parameter:
            keys.add((lane["track"], "send", _return_index(state, parameter["send"])))
        else:
            keys.add((lane["track"], "device", parameter["device"], parameter["parameter"]))
    return keys


def _unless_automated(diff, record, in_spec):
    """A fixed value written to an automated parameter switches its automation
    off. So where Live has automation, the fixed value is left alone: silently
    when the spec automates it too (the lane is checked instead), and as a
    difference that cannot be fixed from here when the spec does not."""
    if not (record or {}).get("automation"):
        return [diff]
    if in_spec:
        return []
    diff.fix, diff.reason = None, "the parameter is automated in Live, and a fixed value would switch that automation off"
    return [diff]


def _db_text(record):
    if record.get("display"):
        return record["display"]
    return "-inf dB" if record.get("silence") else "%g dB" % round(record.get("db") or 0.0, 1)


def _track_settings(section, track, where, detail, state, automated):
    row, mixer, routing = detail["row"], detail["mixer"], detail["routing"] or {}
    target = dict(_address(row), target_id=row.get("target_id"))
    if "error" in mixer:
        yield _Diff("settings", where, "mixer", "readable", None, reason=mixer["error"])
        mixer = {}
    def write(command, **fields):
        return (command, dict(target, **fields))
    if "color_index" in track and row.get("color_index") != track["color_index"]:
        yield _Diff("settings", where, "color_index", track["color_index"], row.get("color_index"),
                    write("set_track_color", color_index=track["color_index"]))
    if "volume_db" in track and mixer:
        wanted, volume = track["volume_db"], mixer["volume"]
        same = volume.get("silence") if wanted == "-inf" else (not volume.get("silence") and volume.get("db") is not None
                                                             and abs(volume["db"] - wanted) <= 0.1)
        if not same:
            diff = _Diff("settings", where, "volume", "-inf dB" if wanted == "-inf" else "%g dB" % wanted, _db_text(volume),
                         write("set_track_mixer", volume_db=wanted))
            for kept in _unless_automated(diff, volume, (track["name"], "volume") in automated):
                yield kept
    if "panning" in track and mixer and not _close(track["panning"], mixer["panning"].get("value")):
        diff = _Diff("settings", where, "panning", track["panning"], mixer["panning"].get("value"),
                     write("set_track_mixer", panning=track["panning"]))
        for kept in _unless_automated(diff, mixer["panning"], (track["name"], "panning") in automated):
            yield kept
    if "mute" in track and mixer and mixer.get("mute") is not None and bool(mixer["mute"]) != track["mute"]:
        yield _Diff("settings", where, "mute", track["mute"], bool(mixer["mute"]), write("set_track_mixer", mute=track["mute"]))
    for name, wanted in track.get("sends", {}).items():
        field = "send to '%s'" % name
        position = _return_index(state, name)
        sends = mixer.get("sends", [])
        if position is None or position >= len(sends):
            if mixer:
                yield _Diff("settings", where, field, wanted, None, reason="there is no return of that name yet")
            continue
        send = sends[position]
        if isinstance(wanted, str):
            level = _display_number(wanted)[0]
            same = send.get("silence") if math.isinf(level) else (send.get("db") is not None and abs(send["db"] - level) <= 0.1)
            found = _db_text(send)
        else:
            same, found = _close(wanted, send.get("value")), send.get("value")
        if not same:
            diff = _Diff("settings", where, field, wanted, found, write("set_track_mixer", sends={str(position): wanted}))
            for kept in _unless_automated(diff, send, (track["name"], "send", position) in automated):
                yield kept
    for key, field in (("output", "output_type"), ("input", "input_type"), ("monitoring", "monitoring")):
        if key in track and routing.get(field) != track[key]:
            if "error" in routing:
                yield _Diff("settings", where, key, track[key], None, reason=routing["error"])
            else:
                yield _Diff("settings", where, key, track[key], routing.get(field), write("set_track_routing", **{field: track[key]}))


def _device_settings(device, label, found, properties, sidechain, target, automated):
    name = _device_names(device)[0]
    target = dict(target, device_path=found["device_path"], device_id=found["target_id"])
    if found.get("name") != name and "plugin" not in device:
        yield _Diff("settings", label, "name", name, found.get("name"), ("edit_device", dict(target, action="rename", name=name)),
                    "renamed to '%s'" % name)
    parameters = found.get("parameters", [])
    for key, wanted in device.get("parameters", {}).items():
        named = [p for p in parameters if p["name"] == key] or [p for p in parameters if p["name"].lower() == key.lower()]
        if len(named) != 1:
            reason = ("the device has more than one parameter of that name" if named else
                      "the device has no parameter of that name; it has: %s" % ", ".join(p["name"] for p in parameters[:48]))
            yield _Diff("settings", label, key, wanted, None, reason=reason)
            continue
        parameter = named[0]
        if isinstance(wanted, str):
            same, current, value = same_display(wanted, parameter.get("display")), parameter.get("display"), {"display_value": wanted}
        else:
            same = _close(wanted, parameter.get("value"), parameter.get("max", 1.0) - parameter.get("min", 0.0))
            current, value = parameter.get("value"), {"value": wanted}
        if not same:
            diff = _Diff("settings", label, key, wanted, current, ("set_device_parameter_value", dict(
                target, parameter_index=parameter["parameter_index"], parameter_id=parameter.get("parameter_id"), **value)))
            for kept in _unless_automated(diff, parameter, (name, parameter["name"]) in automated):
                yield kept
    if device.get("variations"):
        counts = [item["value"] for item in (properties or {}).get("properties", []) if item["name"] == "variation_count"]
        if counts != [len(device["variations"])]:
            yield _Diff("settings", label, "variations", len(device["variations"]), counts[0] if counts else None,
                        reason=(properties or {}).get("error") or "the rack in Live holds another number of macro variations; "
                        "delete the rack and build again, or store them by hand")
    if device.get("properties"):
        listed = {item["name"]: item for item in (properties or {}).get("properties", [])}
        for key, wanted in device["properties"].items():
            item = listed.get(key)
            if item is None:
                yield _Diff("settings", label, key, wanted, None, reason=(properties or {}).get("error") or (
                    "the device has no setting of that name; it has: %s" % ", ".join(sorted(listed)[:48])))
            elif isinstance(wanted, str) and "options" in item:
                if item.get("option") != wanted:
                    yield _Diff("settings", label, key, wanted, item.get("option"),
                                ("set_device_property", dict(target, property=key, option=wanted)))
            elif item.get("value") != wanted or isinstance(item.get("value"), bool) != isinstance(wanted, bool):
                yield _Diff("settings", label, key, wanted, item.get("value"),
                            ("set_device_property", dict(target, property=key, value=wanted)))
    if device.get("sidechain"):
        side, current = device["sidechain"], sidechain or {}
        if "error" in current or not current:
            yield _Diff("settings", label, "sidechain source", side["from"], None,
                        reason=current.get("error") or "the device has no sidechain input")
            return
        if current.get("input_type") != side["from"]:
            fields = {"input_type": side["from"]}
            if "channel" in side:
                fields["input_channel"] = side["channel"]
            yield _Diff("settings", label, "sidechain source", side["from"], current.get("input_type"),
                        ("set_device_routing", dict(target, **fields)))
        elif "channel" in side and current.get("input_channel") != side["channel"]:
            yield _Diff("settings", label, "sidechain channel", side["channel"], current.get("input_channel"),
                        ("set_device_routing", dict(target, input_channel=side["channel"])))
        if current.get("sidechain_on") is not None and bool(current["sidechain_on"]) != side.get("on", True):
            yield _Diff("settings", label, "sidechain on", side.get("on", True), bool(current["sidechain_on"]),
                        ("set_device_routing", dict(target, sidechain_on=side.get("on", True))))


def differences(spec, state):
    """Every way the set differs from the spec, automation aside, each with the
    command that would fix it where there is one."""
    tempo, automated = spec["tempo"] or state["tempo"], _automated_by_spec(spec, state)
    if spec["tempo"] is not None and abs(state["tempo"] - spec["tempo"]) > 1e-3:
        yield _Diff("song", "song", "tempo", spec["tempo"], state["tempo"], ("set_song_settings", {"tempo": spec["tempo"]}))
    new_groups, inserted = [], []
    seed = _seed_group(spec, state) if _uses_groups(spec) else None
    for section, track, where in _wanted_tracks(spec):
        detail = state["detail"].get((section, track["name"]))
        if detail is None and section == "track" and track["kind"] == "group":
            if isinstance(seed, str):
                yield _Diff("groups", where, "exists", True, False, reason=seed)
            else:
                # Live puts a copy right after its source, so the copies are made last first to come out in the spec's order.
                new_groups.append(_Diff("groups", where, "exists", True, False, ("edit_structure", {
                    "action": "duplicate_track", "track_index": seed["track_index"], "target_id": seed.get("target_id"),
                    "name": track["name"]}), "made as a copy of the group '%s'" % seed["name"]))
            continue
        if detail is None and section == "track" and track.get("group"):
            group = state["rows"]["track"].get(track["group"], [])
            if not group:
                # Made in a later pass of the build, once its group is there.
                yield _Diff("structure", where, "exists", True, False, None if isinstance(seed, str) else ("after_its_group", {}),
                            "created in the group '%s'" % track["group"],
                            reason="its group '%s' is not in the set and cannot be made" % track["group"] if isinstance(seed, str) else None)
                continue
            if group[0].get("kind") != "group":
                yield _Diff("structure", where, "exists", True, False,
                            reason="'%s' is not a group in the set, so nothing can be made inside it" % track["group"])
                continue
            # A track created where a track of a group stands joins the group, so each goes in front of
            # the group's last track. Every track made earlier in this pass at or before that place moves it by one.
            last = max([row["track_index"] for row in state["tracks"] if row.get("group_index") == group[0]["track_index"]]
                       or [group[0]["track_index"]])
            at = last + sum(1 for earlier in inserted if earlier <= last)
            inserted.append(last)
            yield _Diff("structure", where, "exists", True, False,
                        ("edit_structure", {"action": "create_track", "kind": track["kind"], "name": track["name"], "index": at}),
                        "created in the group '%s'" % track["group"])
            continue
        if detail is None:
            kind = "return" if section == "return" else track["kind"]
            yield _Diff("structure", where, "exists", True, False,
                        ("edit_structure", {"action": "create_track", "kind": kind, "name": track["name"]}), "created")
            continue
        row = detail["row"]
        if section == "track" and row.get("kind") not in (None, track["kind"]):
            yield _Diff("structure", where, "kind", track["kind"], row.get("kind"),
                        reason="Live cannot change a track's kind; rename the existing track and build again")
        if section == "track" and "group_index" in row and _group_of(state, row) != track.get("group"):
            yield _Diff("structure", where, "group", track.get("group"), _group_of(state, row),
                        reason="Live cannot move a track into or out of a group; drag it there by hand, or rename it and build again")
        mine = automated if section == "track" else ()
        for diff in _track_settings(section, track, where, detail, state, mine):
            yield diff
        if "error" in detail["chain"]:
            if track.get("devices"):
                yield _Diff("devices", where, "devices", "readable", None, reason=detail["chain"]["error"])
            continue
        chain, target = detail["chain"].get("devices", []), dict(_address(row), target_id=row.get("target_id"))
        placed = []
        for index, device in enumerate(track.get("devices", [])):
            name, kind = _device_names(device)
            label, position = "%s / device '%s'" % (where, name), detail["matches"][index]
            if position is None:
                if "rack" in device:
                    yield _Diff("devices", label, "exists", True, False, ("load_rack", dict(target, rack=device)),
                                "built from the saved rack and loaded")
                elif "preset" in device:
                    yield _Diff("devices", label, "exists", True, False, ("load_preset", dict(target, preset=device)),
                                "written from the saved preset and loaded")
                elif "plugin" in device:
                    yield _Diff("devices", label, "exists", True, False, ("load_plugin", dict(target, plugin=kind, name=name)), "loaded")
                else:
                    # Named at once: a default preset of the user's can give a
                    # new device a name it would not be found by next time.
                    yield _Diff("devices", label, "exists", True, False, [
                        ("edit_device", dict(target, action="insert", device_name=kind)),
                        ("edit_device", dict(target, action="rename", name=name, device_path=_From(1, "device_path"),
                                             device_id=_From(1, "target_id")))], "inserted")
                continue
            placed.append(position)
            if "rack" in device:
                # Live cannot be asked what a macro is mapped to. The preset the builder wrote says what it was built from.
                stamp = (detail.get("built", {}).get(index) or {}).get("stamp")
                if stamp and stamp != _rack_stamp(device):
                    if chain[position].get("class_name") == "InstrumentGroupDevice":
                        yield _Diff("devices", label, "definition", "as the spec gives it", "as an earlier spec gave it",
                                    ("load_rack", dict(target, rack=device, replaces={"device_path": chain[position]["device_path"],
                                                                         "target_id": chain[position].get("target_id")})),
                                    "rebuilt from the saved rack and loaded in its place")
                        continue                    # its settings are read again once it is rebuilt
                    yield _Diff("devices", label, "definition", "as the spec gives it", "as an earlier spec gave it",
                                reason="the spec's rack has changed since this one was built, and loading it again would put a "
                                       "second rack on the track: delete the rack in Live and build again")
                held = [parameter.get("name") for parameter in chain[position].get("parameters", [])]
                for macro in device.get("macros", []):
                    if macro["name"] not in held:
                        yield _Diff("settings", label, "macro", macro["name"], None,
                                    reason="the rack on the track has no macro of that name: it was changed in Live or built from "
                                           "another definition. Delete the rack and build again")
            on_device = set(key[2:] for key in mine if len(key) == 4 and key[:2] == (track["name"], "device"))
            for diff in _device_settings(device, label, chain[position], detail["properties"].get(index),
                                         detail["sidechain"].get(index), target, on_device):
                yield diff
        if section == "track" and track.get("clips"):
            for diff in _clip_differences(track, where, detail, tempo):
                yield diff
        if placed != sorted(placed):
            yield _Diff("devices", where, "device order", [_device_names(d)[0] for d in track.get("devices", [])],
                        [found.get("name") for found in chain], reason="the devices are there but in another order; move them by hand")
    for time, name in _all_locators(spec, tempo):
        near = [other for when, other in state["locators"] if abs(when - time) < 0.01]
        where = "locator '%s'" % name
        if not near:
            yield _Diff("locators", where, "exists", True, False, ("create_locator", {"name": name, "time": time}),
                        "created at beat %g" % time)
        elif name not in near:
            yield _Diff("locators", where, "name", name, near[0], ("create_locator", {"name": name, "time": time}), "renamed")
    for diff in reversed(new_groups):
        yield diff


def _lane_label(lane):
    parameter = lane["parameter"]
    if isinstance(parameter, str):
        text = parameter
    elif "send" in parameter:
        text = "send to '%s'" % parameter["send"]
    else:
        text = "device '%s' %s" % (parameter["device"], parameter["parameter"])
    return "automation of track '%s' %s" % (lane["track"], text)


def _lane_samples(points):
    """(time, value) pairs where the written automation has one certain value.
    Never at the last point: Live's automation stops just short of it, and the
    parameter reads there as it did before anything was written."""
    samples, last = [], len(points) - 1
    for index, point in enumerate(points[:-1]):
        before = points[index - 1] if index else None
        jump = before is not None and (before["time"] == point["time"]
                                       or (before["curve"] == "hold" and before["value"] != point["value"]))
        if not jump and points[index + 1]["time"] != point["time"]:
            samples.append((point["time"], point["value"]))
        if point["curve"] == "hold" and points[index + 1]["time"] - point["time"] > 0.5:
            samples.append(((point["time"] + points[index + 1]["time"]) / 2.0, point["value"]))
    if len(samples) > AUTOMATION_SAMPLES:
        step = (len(samples) - 1) / float(AUTOMATION_SAMPLES - 1)
        samples = [samples[int(round(i * step))] for i in range(AUTOMATION_SAMPLES)]
    return samples


def automation_differences(spec, state, live):
    """Lanes whose automation in Live does not read as the spec says. Reading
    moves the playhead (Live puts it back), so this needs playback stopped."""
    tempo = spec["tempo"] or state["tempo"]
    jobs, out = [], []
    for lane in _all_lanes(spec, tempo):
        label, detail = _lane_label(lane), state["detail"].get(("track", lane["track"]))
        if detail is None:
            continue                                   # the missing track is already reported
        row, parameter = detail["row"], lane["parameter"]
        target, span = dict(_address(row)), 1.0
        if isinstance(parameter, str):
            target["mixer_parameter"] = parameter
        elif "send" in parameter:
            position = _return_index(state, parameter["send"])
            if position is None:
                out.append(_Diff("automation", label, "values", "written", None, reason="there is no return of that name yet"))
                continue
            target.update(mixer_parameter="send", send_index=position)
        else:
            chain = [] if "error" in detail["chain"] else detail["chain"].get("devices", [])
            device = next((found for found in chain if found.get("name") == parameter["device"]), None)
            named = [p for p in (device or {}).get("parameters", []) if p["name"] == parameter["parameter"]]
            if len(named) != 1:
                out.append(_Diff("automation", label, "values", "written", None,
                                 reason="the track has no device of that name" if device is None
                                 else "the device has no single parameter of that name"))
                continue
            target.update(device_path=device["device_path"], device_id=device["target_id"], parameter_index=named[0]["parameter_index"])
            span = named[0].get("max", 1.0) - named[0].get("min", 0.0)
        points = [dict({"time": point["time"], "curve": point["curve"]},
                       **({"display_value": point["value"]} if isinstance(point["value"], str) else {"value": point["value"]}))
                  for point in lane["points"]]
        jobs.append((label, lane, target, span, points, _lane_samples(lane["points"]), row))
    reads = [("get_automation", dict(target, location="arrangement", times=[time for time, _ in samples]))
             for _, _, target, _, _, samples, _ in jobs]
    for (label, lane, target, span, points, samples, row), answer in zip(jobs, live.read(reads, AUTOMATION_BATCH)):
        wrong = answer.get("error")
        if wrong is None:
            for (time, wanted), found in zip(samples, answer.get("points", [])):
                same = same_display(wanted, found.get("display")) if isinstance(wanted, str) else _close(wanted, found.get("value"), span)
                if not same:
                    wrong = "at beat %g it reads %s, not %s" % (time, found.get("display") or found.get("value"), wanted)
                    break
        if wrong is not None:
            wanted = "%d points from beat %g to %g" % (len(points), points[0]["time"], points[-1]["time"])
            write = ("write_automation", dict(target, target_id=row.get("target_id"), action="write", location="arrangement", points=points))
            out.append(_Diff("automation", label, "values", wanted, wrong, write, "written (%d points)" % len(points)))
    return out


# ── audit and build ──────────────────────────────────────────────────────────

def _report(spec, state, found, applied=(), failed=None, skipped=()):
    named = set(track["name"] for track in spec["tracks"])
    left = []
    for track in spec["tracks"]:
        rows = state["rows"]["track"].get(track["name"], []) if track["kind"] == "group" else []
        if len(rows) == 1 and rows[0].get("kind") == "group":
            extra = [row["name"] for row in state["tracks"] if row.get("group_index") == rows[0]["track_index"] and row["name"] not in named]
            if extra:
                left.append({"group": track["name"], "tracks": extra})
    return {"spec": spec["name"], "complete": failed is None and not found, "left_in_groups": left,
            "differences": [diff.public() for diff in found], "applied": list(applied), "failed": failed,
            "skipped": list(skipped), "manual": list(spec["manual"]),
            "not_in_spec": [row["name"] for row in state["tracks"] if row["name"] not in named]}


def audit(spec, send):
    """Compare the open set with the spec. Reads only."""
    live = _Live(send)
    state = read_state(spec, live)
    problems = _problems(spec, state)
    if problems:
        raise Refused(problems)
    found, skipped = list(differences(spec, state)), []
    if _all_lanes(spec, spec["tempo"] or state["tempo"]):
        if state["playing"]:
            skipped.append("automation (Live is playing; it can only be read while stopped)")
        else:
            found += automation_differences(spec, state, live)
    found += modulator_differences(spec, state, live)
    if _level_targets(spec):
        skipped.append(LEVELS_NOT_CHECKED)
    if (spec["master"] or {}).get("loudness"):
        skipped.append(LOUDNESS_NOT_CHECKED)
    if spec["exports"]:
        skipped.append(EXPORTS_NOT_CHECKED)
    return _report(spec, state, found, skipped=skipped)


def _find_plugins(spec, state, live):
    """uri for each plugin that still has to be loaded; problems for those not installed."""
    needed = [diff.fix[1]["plugin"] for diff in differences(spec, state)
              if isinstance(diff.fix, tuple) and diff.fix[0] == "load_plugin"]
    for section, track, _ in _wanted_tracks(spec):
        if state["detail"].get((section, track["name"])) is None:
            needed += [device["plugin"] for device in track.get("devices", []) if "plugin" in device]
    needed, uris, problems = list(dict.fromkeys(needed)), {}, []
    for start in range(0, len(needed), 64):
        answer = live.send("find_plugins", {"names": needed[start:start + 64]})
        for plugin in answer["plugins"]:
            if plugin["found"]:
                uris[plugin["name"]] = plugin["matches"][0]["uri"]
            elif not answer.get("complete", True):
                problems.append("Live's plugin list could not be read to the end, and plugin '%s' was not in the part that was"
                                % plugin["name"])
            else:
                similar = plugin.get("similar") or []
                problems.append("plugin '%s' is not installed%s" % (
                    plugin["name"], " (installed with a similar name: %s)" % ", ".join(similar) if similar else ""))
    return uris, problems


def _load_plugin(live, fix, uris):
    """Load a plugin onto a track and confirm that one new device appeared."""
    address = {"track_index": fix["track_index"], "track_type": fix["track_type"]}
    before = live.send("get_device_chain", dict(address))
    live.send("load_browser_item", dict(address, item_uri=uris[fix["plugin"]]))
    after = live.send("get_device_chain", dict(address))
    known = set(device["target_id"] for device in before.get("devices", []))
    fresh = [device for device in after.get("devices", []) if device["target_id"] not in known]
    if len(fresh) != 1:
        raise RuntimeError("the plugin was sent to Live but %d new devices appeared on the track" % len(fresh))


def _rack_stamp(rack):
    """A mark of the definition a rack's preset is written from, kept in the preset's info text: a later run
    knows by it whether the spec's rack has changed since, which Live itself cannot be asked."""
    import hashlib
    parts = dict((key, rack[key]) for key in ("rack", "macros", "variations", "chains", "plugins", "modulators") if rack.get(key))
    return "ableton-mcp " + hashlib.sha1(json.dumps(parts, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def _built_preset(rack):
    """Where the builder writes a spec rack's preset: beside its source, under the rack's name."""
    return rack["rack"].rsplit("/", 1)[0] + "/" + rack["name"] + ".adg"


def _load_one(live, address, uri):
    """Load a browser item onto a track and return the one new device."""
    before = live.send("get_device_chain", dict(address))
    try:
        live.send("load_browser_item", dict(address, item_uri=uri))
    except Exception as error:
        raise RuntimeError("%s. If the rack is not on the track, Live's browser may hold an out-of-date entry for this file name "
                           "(seen after a preset was renamed in the browser): restart Live, or give the rack another name" % error)
    after = live.send("get_device_chain", dict(address))
    known = dict((device["target_id"], device.get("name")) for device in before.get("devices", []))
    fresh = [device for device in after.get("devices", []) if device["target_id"] not in known]
    if not fresh:
        # An instrument rack that took the place of another answers to the same identity: it is known by its new name.
        fresh = [device for device in after.get("devices", []) if known.get(device["target_id"]) != device.get("name")]
    if len(fresh) != 1:
        raise RuntimeError("the rack was sent to Live but %d new devices appeared on the track" % len(fresh))
    return fresh[0]


def _load_again(live, address, uri, device, variations):
    """Load an instrument rack over itself, so the copy on the track is the one
    from the finished file. Live puts it in the same place, and it answers to
    the same identity, so it is known by the variations it now holds."""
    count = len(live.send("get_device_chain", dict(address)).get("devices", []))
    live.send("load_browser_item", dict(address, item_uri=uri))
    if len(live.send("get_device_chain", dict(address)).get("devices", [])) != count:
        raise RuntimeError("the rack was loaded a second time beside the first; delete one of the two")
    listed = live.send("get_device_properties", dict(address, device_path=device["device_path"])).get("properties", [])
    held = [item["value"] for item in listed if item["name"] == "variation_count"]
    if held != [variations]:
        raise RuntimeError("the rack was loaded again from its finished file but holds %s variations, not %d"
                           % (held[0] if held else "no", variations))


def _load_preset(live, fix, sleep):
    """Write a copy of the saved device preset with its files in their slots, wait for the browser to list it, load it."""
    device, address = fix["preset"], {"track_index": fix["track_index"], "track_type": fix["track_type"]}
    written = live.send("device_preset", {"action": "write", "source": device["preset"], "name": device["name"],
                                          "files": dict(device["files"]), "replace": True})
    uri = None
    for _ in range(20):
        listed = live.send("get_browser_items_at_path", {"path": written["browser_path"]}).get("items", [])
        uri = next((item["uri"] for item in listed if item.get("name") == written["file_name"]), None)
        if uri is not None:
            break
        sleep(1.5)
    if uri is None:
        raise RuntimeError("Live's browser did not list %s within 30 seconds of it being written" % written["path"])
    _load_one(live, address, uri)


def _load_rack(live, fix, sleep, notes):
    """Write the rack's preset with its macros, load it, and give it its
    variations. A variation stated as Live shows it (\"-6 dB\") is turned into
    a macro position by setting the loaded macro and reading it back."""
    rack, address = fix["rack"], {"track_index": fix["track_index"], "track_type": fix["track_type"]}
    index_of = dict((macro["name"], macro["index"]) for macro in rack.get("macros", []))
    variations = rack.get("variations", [])
    direct = all(not isinstance(value, str) for variation in variations for value in variation["macros"].values())
    def write(found=None):
        fields = {"action": "write", "source": rack["rack"], "name": rack["name"], "replace": True, "stamp": _rack_stamp(rack)}
        if rack.get("macros"):
            fields["macros"] = rack["macros"]
        if rack.get("plugins"):
            from . import vital_patch
            fields["plugins"] = [{"device": item["device"], "vital": vital_patch.compile_patch(item["vital"])} for item in rack["plugins"]]
        if rack.get("chains"):
            fields["chains"] = rack["chains"]
        if rack.get("modulators"):
            fields["modulators"] = rack["modulators"]
        if found:
            fields["variations"] = [{"name": variation["name"], "values": [{"macro": index_of[key], "value": value}
                                                                             for key, value in values.items()]}
                                    for variation, values in zip(variations, found)]
        return live.send("rack_preset", fields)
    written = write([variation["macros"] for variation in variations] if direct else None)
    uri = None
    for _ in range(20):
        listed = live.send("get_browser_items_at_path", {"path": written["browser_path"]}).get("items", [])
        uri = next((item["uri"] for item in listed if item.get("name") == written["file_name"]), None)
        if uri is not None:
            break
        sleep(1.5)
    if uri is None:
        raise RuntimeError("Live's browser did not list %s within 30 seconds of it being written" % written["path"])
    if fix.get("replaces"):
        # The rack on the track is an older build of this one. A rack loaded over one that looks the same gives
        # Live's side nothing to observe, so the old one is renamed first: the new one is then known by its name,
        # and if the load fails the rack left on the track is plainly the old one and is replaced on the next run.
        live.send("edit_device", dict(address, target_id=fix["target_id"], action="rename", name=rack["name"] + " (being replaced)",
                                      device_path=fix["replaces"]["device_path"], device_id=fix["replaces"]["target_id"]))
    device = _load_one(live, address, uri)
    if not variations or direct:
        return
    target = dict(address, target_id=fix["target_id"], device_path=device["device_path"], device_id=device["target_id"])
    macros = dict((parameter["name"], parameter) for parameter in device["parameters"])
    def move(name, value):
        if name not in macros:
            raise RuntimeError("the loaded rack has no macro called '%s'" % name)
        return live.send("set_device_parameter_value", dict(
            target, parameter_index=macros[name]["parameter_index"], parameter_id=macros[name].get("parameter_id"),
            **({"display_value": value} if isinstance(value, str) else {"value": value})))["value"]
    reloads = written.get("kind") == "Instrument"       # a new instrument takes the place of the one on the track
    found = []
    for variation in variations:
        found.append(dict((name, move(name, value)) for name, value in variation["macros"].items()))
        if not reloads:
            live.send("edit_rack", dict(target, action="store_variation"))
    write(found)
    if reloads:
        _load_again(live, address, uri, device, len(variations))
        return
    for name in set(name for values in found for name in values):
        move(name, macros[name]["value"])
    notes.append("the names of the variations of rack '%s' (Live cannot name a variation in a loaded rack; the preset file "
                 "has them, and the loaded rack has the variations in the same order)" % rack["name"])


def _apply(live, diffs, applied, uris, size, sleep=None, notes=None):
    """Run the fixes in order. Raises _StepFailed at the first one Live refuses."""
    waiting = []
    def send(group):
        """One batch. The commands of one fix stay together, and a _From
        becomes a reference to an earlier command of that batch."""
        commands, owners = [], []
        for diff in group:
            for command, params in (diff.fix if isinstance(diff.fix, list) else [diff.fix]):
                here = len(commands)
                commands.append((command, dict((key, {"from": here - value.back, "field": value.field}
                                                if isinstance(value, _From) else value) for key, value in params.items())))
                owners.append(diff)
        try:
            for index, _, error in live.batch(commands, len(commands)):
                if error is not None:
                    raise _StepFailed(owners[index].where, error)
                if index + 1 == len(owners) or owners[index + 1] is not owners[index]:
                    applied.append({"where": owners[index].where, "what": owners[index].what})
        except _StepFailed:
            raise
        except Exception as error:
            raise _StepFailed("a batch of %d writes starting at %s" % (len(commands), group[0].where), str(error))

    def flush():
        group, count = [], 0
        try:
            for diff in waiting:
                length = len(diff.fix) if isinstance(diff.fix, list) else 1
                if group and count + length > size:
                    send(group)
                    group, count = [], 0
                group.append(diff)
                count += length
            if group:
                send(group)
        finally:
            del waiting[:]
    for diff in diffs:
        if isinstance(diff.fix, list) or diff.fix[0] not in ("load_plugin", "load_rack", "load_preset", "modulate"):
            waiting.append(diff)
            continue
        flush()
        try:
            if diff.fix[0] == "load_rack":
                _load_rack(live, diff.fix[1], sleep or time.sleep, notes if notes is not None else [])
            elif diff.fix[0] == "load_preset":
                _load_preset(live, diff.fix[1], sleep or time.sleep)
            elif diff.fix[0] == "modulate":
                from . import max_modulator
                max_modulator.modulate(live.send, sleep=sleep or time.sleep, **diff.fix[1])
            else:
                _load_plugin(live, diff.fix[1], uris)
        except Exception as error:
            raise _StepFailed(diff.where, str(error))
        applied.append({"where": diff.where, "what": diff.what})
    flush()


def _missing_racks(spec, state, live):
    """A problem for each saved rack that a rack still to be loaded is built from and that cannot be read."""
    racks = [diff.fix[1]["rack"] for diff in differences(spec, state) if isinstance(diff.fix, tuple) and diff.fix[0] == "load_rack"]
    for section, track, _ in _wanted_tracks(spec):
        if state["detail"].get((section, track["name"])) is None:
            racks += [device for device in track.get("devices", []) if "rack" in device]
    sources = [path for rack in racks for path in [rack["rack"]] + [chain["preset"] for chain in rack.get("chains", []) if "preset" in chain]]
    sources = list(dict.fromkeys(sources))
    answers = live.read([("rack_preset", {"action": "read", "source": source}) for source in sources]) if sources else []
    problems = ["saved rack '%s' cannot be used: %s" % (source, answer["error"]) for source, answer in zip(sources, answers) if "error" in answer]
    presets = [diff.fix[1]["preset"] for diff in differences(spec, state) if isinstance(diff.fix, tuple) and diff.fix[0] == "load_preset"]
    for section, track, _ in _wanted_tracks(spec):
        if state["detail"].get((section, track["name"])) is None:
            presets += [device for device in track.get("devices", []) if "preset" in device]
    answers = live.read([("device_preset", {"action": "read", "source": device["preset"]}) for device in presets]) if presets else []
    for device, answer in zip(presets, answers):
        if "error" in answer:
            problems.append("saved preset '%s' cannot be used: %s" % (device["preset"], answer["error"]))
            continue
        slots = [entry["slot"] for entry in answer.get("files", [])]
        problems += ["saved preset '%s' has no slot named '%s'; it has: %s" % (device["preset"], slot, ", ".join(slots) or "none")
                     for slot in device["files"] if slot not in slots]
    return problems


def build(spec, send, sleep=None):
    """Make the open set match the spec, then check it. Returns the report;
    raises Refused (nothing written) when the spec cannot be applied here."""
    live = _Live(send)
    state = read_state(spec, live)
    problems = _problems(spec, state)
    if state["playing"]:
        problems.append("Stop playback first: locators and automation cannot be written while Live plays")
    uris = {}
    if not problems:
        uris, problems = _find_plugins(spec, state, live)
    if not problems:
        problems = _missing_racks(spec, state, live)
    if problems:
        raise Refused(problems)
    applied, failed, notes = [], None, []
    for phase in PHASES:
        if phase == "modulators":
            todo = [diff for diff in modulator_differences(spec, state, live) if diff.fix]
        elif phase == "automation":
            todo = [diff for diff in automation_differences(spec, state, live) if diff.fix]
        else:
            todo = [diff for diff in differences(spec, state) if diff.phase == phase and diff.fix]
        if not todo:
            continue
        try:
            _apply(live, todo, applied, uris, AUTOMATION_BATCH if phase == "automation" else BATCH, sleep, notes)
        except _StepFailed as error:
            failed = {"where": error.where, "message": error.message, "phase": phase}
        state = read_state(spec, live)
        if failed:
            break
    found, skipped = list(differences(spec, state)), list(notes)
    if _all_lanes(spec, spec["tempo"] or state["tempo"]):
        if failed:
            skipped.append("automation (the build stopped before it)")
        else:
            found += automation_differences(spec, state, live)
    if spec["modulators"]:
        if failed and failed["phase"] != "modulators":
            skipped.append("modulators (the build stopped before them)")
        else:
            found += modulator_differences(spec, state, live)
    if _level_targets(spec):
        skipped.append(LEVELS_NOT_CHECKED)
    if (spec["master"] or {}).get("loudness"):
        skipped.append(LOUDNESS_NOT_CHECKED)
    if spec["exports"]:
        skipped.append(EXPORTS_NOT_CHECKED)
    return _report(spec, state, found, applied, failed, skipped)


# ── levels ───────────────────────────────────────────────────────────────────

def _level_targets(spec):
    return [(section, track, label) for section, track, label in _wanted_tracks(spec) if section != "master" and track.get("level")]


def _gain_to_turn(detail, level):
    """(device, parameter, its value in dB) of a track's gain device, or the reason it cannot be turned."""
    name, parameter_name = level.get("device", "Level"), level.get("parameter", "Output")
    chain = detail["chain"].get("devices", []) if "error" not in detail["chain"] else []
    devices = [device for device in chain if device.get("name") == name]
    if len(devices) != 1:
        return "the track has %s device named '%s' to turn" % ("no" if not devices else "more than one", name)
    parameters = [p for p in devices[0].get("parameters", []) if p.get("name") == parameter_name]
    if not parameters:
        return "'%s' has no parameter named '%s'; it has: %s" % (name, parameter_name, ", ".join(p["name"] for p in devices[0].get("parameters", [])))
    parameter = parameters[0]
    if parameter.get("automation"):
        return "'%s' %s is automated in Live, and a fixed value would switch that automation off" % (name, parameter_name)
    now = _display_number(parameter.get("display"))
    if now is None or now[1] != "db":
        return "'%s' %s reads %r, which is not a level in dB" % (name, parameter_name, parameter.get("display"))
    return devices[0], parameter, now[0]


def _turn_gain(live, detail, level, change):
    """Turn a track's gain device by `change` dB. Returns the reason it could not be done, or None."""
    found = _gain_to_turn(detail, level)
    if isinstance(found, str):
        return found
    devices, parameter, now = [found[0]], found[1], (found[2], "db")
    try:
        live.send("set_device_parameter_value", dict(
            _address(detail["row"]), target_id=detail["row"].get("target_id"), device_path=devices[0]["device_path"],
            device_id=devices[0]["target_id"], parameter_index=parameter["parameter_index"],
            parameter_id=parameter["parameter_id"], display_value="%.2f dB" % (now[0] + change)))
    except Exception as error:
        return "the gain would have to turn by %+.1f dB to %.1f dB: %s" % (change, now[0] + change, error)
    return None


def levels(spec, send, apply=False, sleep=None):
    """Measure the tracks that have a level target; with apply, turn each one's
    gain device by the difference and measure again. Plays the set to do it."""
    from . import level_meter
    targets = _level_targets(spec)
    if not targets:
        raise Refused(["the spec has no level targets: give a track \"level\": {\"peak_db\": n} and the spec a \"measure\" window"])
    live = _Live(send)
    state = read_state(spec, live)
    problems = _problems(spec, state)
    if state["playing"]:
        problems.append("Stop playback first: measuring starts and stops Live itself")
    if problems:
        raise Refused(problems)
    window = spec["measure"]
    tolerance = float(window.get("tolerance_db", LEVEL_TOLERANCE_DB))
    start, seconds = beats(window["from"], spec["tempo"] or state["tempo"]), float(window["seconds"])
    rows, present = [], []
    for section, track, label in targets:
        row = {"where": label, "target_db": float(track["level"]["peak_db"]), "found_db": None, "off_by_db": None, "status": "missing"}
        detail = state["detail"].get((section, track["name"]))
        if detail is None:
            row["reason"] = "the track is not in the set yet; build first"
        else:
            present.append((row, detail, track["level"]))
        rows.append(row)

    def measure(items):
        if not items:
            return
        try:
            report = level_meter.measure(send, seconds, start, [_address(detail["row"]) for _, detail, _ in items], sleep)
        except level_meter.Refused as error:
            raise Refused([str(error)])
        heard = {(t["track_type"], t["track_index"]): t.get("peak_db") for t in report["tracks"]}
        for row, detail, _ in items:
            found = heard.get((detail["row"]["track_type"], detail["row"]["track_index"]))
            row["found_db"] = found
            if found is None:
                row["status"], row["off_by_db"] = "silent", None
                row["reason"] = "nothing sounded on it above %g dBFS while it played" % METER_FLOOR_DB
            else:
                row["off_by_db"] = round(found - row["target_db"], 2)
                row["status"] = "ok" if abs(row["off_by_db"]) <= tolerance else "off"
                row.pop("reason", None)

    measure(present)
    applied = []
    if apply:
        turned = []
        for item in present:
            row, detail, level = item
            if row["status"] != "off":
                continue
            change = round(row["target_db"] - row["found_db"], 2)
            reason = _turn_gain(live, detail, level, change)
            if reason:
                row["status"], row["reason"] = "stuck", reason
            else:
                turned.append((item, row["found_db"], change))
        measure([item for item, _, _ in turned])
        for (row, detail, level), was, change in turned:
            row["was_db"], row["change_db"] = was, change
            name = "%s %s" % (level.get("device", "Level"), level.get("parameter", "Output"))
            if row["status"] == "ok":
                row["status"] = "set"
            elif row["status"] == "off":
                row["reason"] = ("the level did not follow the gain (turned %+.1f dB, moved %+.1f dB): something after "
                                 "'%s' is holding it" % (change, row["found_db"] - was, level.get("device", "Level")))
            if row["found_db"] is not None:
                applied.append({"where": row["where"], "what": "%s turned by %+.1f dB; the peak went from %.1f to %.1f dBFS"
                                % (name, change, was, row["found_db"])})
    return {"spec": spec["name"], "complete": all(row["status"] in ("ok", "set") for row in rows),
            "window": {"from_beat": start, "seconds": seconds, "tolerance_db": tolerance}, "levels": rows, "applied": applied}


def describe_levels(report):
    """A levels report as lines a person can read."""
    tolerance = report["window"]["tolerance_db"]
    lines = ["%s: levels %s (played %g s from beat %g)" % (report["spec"] or "session", "match" if report["complete"] else "do NOT match yet",
                                                          report["window"]["seconds"], report["window"]["from_beat"])]
    lines += ["  did   %s: %s" % (item["where"], item["what"]) for item in report["applied"]]
    for row in report["levels"]:
        if row["found_db"] is None:
            lines.append("  %s %s: wanted %.1f dBFS; %s" % ("STUCK" if row["status"] != "missing" else "diff ", row["where"], row["target_db"], row.get("reason", "")))
            continue
        off = row["off_by_db"]
        verdict = "within %g dB" % tolerance if row["status"] in ("ok", "set") else "%.1f dB too %s" % (abs(off), "loud" if off > 0 else "quiet")
        lines.append("  %s %s: peak is %.1f dBFS, wanted %.1f (%s)%s" % (
            "ok   " if row["status"] in ("ok", "set") else "STUCK" if row["status"] == "stuck" else "diff ", row["where"],
            row["found_db"], row["target_db"], verdict, "; " + row["reason"] if row.get("reason") else ""))
    return "\n".join(lines)


# ── the master's loudness ────────────────────────────────────────────────────

def _measure_take(path):
    """Loudness of a file Live wrote, read from this machine."""
    try:
        from .ears import whole_file
    except ImportError:
        raise Refused(["measuring loudness needs the analysis extras: install ableton-mcp[analysis]"])
    from .integration_tools import server_path
    try:
        return whole_file.measure_file(server_path(path or ""))
    except ValueError as error:
        raise Refused(["the stretch was recorded but its file could not be read from this machine (%s). If Live runs on another "
                       "machine the file is there: measure it with ableton-mcp-audio on that machine" % error])


def loudness(spec, send, apply=False, sleep=None, measure=None):
    """Record the master's loudness window onto the capture track and measure
    it; with apply, turn the master's gain device by the difference and
    record again. Plays the set to do it."""
    from . import capture
    target = (spec["master"] or {}).get("loudness")
    if not target:
        raise Refused(["the spec has no loudness target: give the master \"loudness\": {\"lufs\", \"from\", \"seconds\", \"capture\"}"])
    measure = measure or _measure_take
    live = _Live(send)
    state = read_state(spec, live)
    problems = _problems(spec, state)
    if state["playing"]:
        problems.append("Stop playback first: recording starts and stops Live itself")
    onto, master = state["detail"].get(("track", target["capture"])), state["detail"].get(("master", None))
    if onto is None:
        problems.append("the capture track '%s' is not in the set yet; build first" % target["capture"])
    if apply and master is not None and isinstance(_gain_to_turn(master, target), str):
        problems.append("master: " + _gain_to_turn(master, target))
    if problems:
        raise Refused(problems)
    wanted = target["lufs"]
    tolerance = float(target.get("tolerance", LOUDNESS_TOLERANCE_LU))
    low, high = (float(wanted[0]), float(wanted[1])) if isinstance(wanted, list) else (wanted - tolerance, wanted + tolerance)
    middle = (low + high) / 2.0
    start, seconds = beats(target["from"], spec["tempo"] or state["tempo"]), float(target["seconds"])
    row = {"target_lufs": [low, high], "found_lufs": None, "off_by_lu": None, "true_peak_dbtp": None, "status": "off"}

    def take():
        try:
            made = capture.record(lambda command, params: send(command, params),
                                  {"track_index": onto["row"]["track_index"], "target_id": onto["row"].get("target_id")},
                                  start, seconds, sleep, keep=False)
        except capture.Refused as error:
            raise Refused([str(error)])
        loud = measure(made.get("file_path"))["loudness"]
        row["found_lufs"], row["true_peak_dbtp"] = loud.get("integrated_lufs"), loud.get("true_peak_dbtp")
        row.pop("reason", None)
        if row["found_lufs"] is None:
            row["status"], row["off_by_lu"] = "silent", None
            row["reason"] = "nothing sounded while it recorded: is the capture track's input set to Resampling?"
        else:
            row["off_by_lu"] = round(row["found_lufs"] - middle, 2)
            row["status"] = "ok" if low <= row["found_lufs"] <= high else "off"

    take()
    applied = []
    if apply and row["status"] == "off":
        was, change = row["found_lufs"], round(middle - row["found_lufs"], 2)
        reason = _turn_gain(live, master, target, change)
        if reason:
            row["status"], row["reason"] = "stuck", reason
        else:
            take()
            row["was_lufs"], row["change_db"] = was, change
            name = "%s %s" % (target.get("device", "Level"), target.get("parameter", "Output"))
            if row["status"] == "ok":
                row["status"] = "set"
            elif row["status"] == "off":
                moved = row["found_lufs"] - was
                if abs(moved - change) <= max(1.0, 0.25 * abs(change)):
                    # It followed the gain and still missed: the material itself is not the same on each pass.
                    row["reason"] = ("the gain was followed (turned %+.1f dB, moved %+.1f LU) but the stretch differs between passes "
                                     "by about %.1f LU: record a longer stretch, give a wider range, or run it again"
                                     % (change, moved, abs(moved - change)))
                else:
                    row["reason"] = ("the loudness did not follow the gain (turned %+.1f dB, moved %+.1f LU): something after '%s', "
                                     "a limiter or compressor, is holding it" % (change, moved, target.get("device", "Level")))
            if row["found_lufs"] is not None:
                applied.append({"where": "master", "what": "%s turned by %+.1f dB; the loudness went from %.1f to %.1f LUFS"
                                % (name, change, was, row["found_lufs"])})
    limit = target.get("true_peak_max_dbtp")
    if limit is not None and row["status"] in ("ok", "set") and row["true_peak_dbtp"] is not None and row["true_peak_dbtp"] > limit:
        row["status"] = "peak"
        row["reason"] = "the true peak is %+.1f dBTP, over the %+.1f allowed: at this loudness the master needs a limiter" % (row["true_peak_dbtp"], limit)
    return {"spec": spec["name"], "complete": row["status"] in ("ok", "set"), "window": {"from_beat": start, "seconds": seconds},
            "loudness": row, "applied": applied}


def describe_loudness(report):
    """A loudness report as lines a person can read."""
    row = report["loudness"]
    lines = ["%s: loudness %s (recorded %g s from beat %g)" % (report["spec"] or "session", "matches" if report["complete"] else "does NOT match yet",
                                                              report["window"]["seconds"], report["window"]["from_beat"])]
    lines += ["  did   %s: %s" % (item["where"], item["what"]) for item in report["applied"]]
    wanted = "%.1f to %.1f LUFS" % tuple(row["target_lufs"])
    if row["found_lufs"] is None:
        lines.append("  STUCK master: wanted %s; %s" % (wanted, row.get("reason", "")))
        return "\n".join(lines)
    off = row["off_by_lu"]
    verdict = "in range" if row["status"] in ("ok", "set", "peak") else "%.1f LU too %s" % (abs(off), "loud" if off > 0 else "quiet")
    peak = "" if row["true_peak_dbtp"] is None else ", true peak %.1f dBTP" % row["true_peak_dbtp"]
    lines.append("  %s master: %.1f LUFS, wanted %s (%s)%s%s" % (
        "ok   " if row["status"] in ("ok", "set") else "STUCK" if row["status"] == "stuck" else "diff ", row["found_lufs"], wanted, verdict, peak,
        "; " + row["reason"] if row.get("reason") else ""))
    return "\n".join(lines)


# ── exports ──────────────────────────────────────────────────────────────────

def exports(spec, folder):
    """Measure each exported file the spec lists, in `folder`, against what
    the spec asks of it. Reads files only; Live is not needed."""
    import os
    from . import export_checks
    if not spec["exports"]:
        raise Refused(["the spec has no exports: list them as \"exports\": [{\"name\", \"file\", \"expect\": {...}}]"])
    if not os.path.isdir(folder):
        raise Refused(["%s is not a folder" % folder])
    try:
        from .ears import whole_file
    except ImportError:
        raise Refused(["measuring audio files needs the analysis extras: install ableton-mcp[analysis]"])
    rows = []
    for export in spec["exports"]:
        row = {"name": export["name"], "file": export["file"], "status": "missing", "checks": []}
        path = os.path.join(os.path.abspath(folder), export["file"])
        if os.path.isfile(path):
            try:
                result = export_checks.judge(whole_file.measure_file(path), export_checks.expectations(export["expect"]))
            except ValueError as error:
                row.update(status="unreadable", reason=str(error))
            else:
                loud = result["measured"]["loudness"]
                row.update(status="ok" if result["passed"] else "failed", checks=result["checks"], duration_s=result["measured"]["duration_s"],
                           integrated_lufs=loud["integrated_lufs"], true_peak_dbtp=loud["true_peak_dbtp"],
                           sample_peak_dbfs=loud["sample_peak_dbfs"], loudness_range_lu=loud["loudness_range_lu"])
        rows.append(row)
    return {"spec": spec["name"], "complete": all(row["status"] == "ok" for row in rows), "folder": folder, "exports": rows}


def export_files(spec, send, folder, desktop, sleep=None, exists=None, size=None, folder_exists=None, clock=None, separator=None):
    """Export each file of the spec that has a stretch (from, to) and is not in
    `folder` yet, by driving Live's export dialog. `separator` is the Live
    machine's ("\\" or "/"; this machine's kind unless given). The dialog's own
    settings are used as they are. Stops at the first export Live does not
    carry out. Checking the files is the exports action."""
    import os
    from . import live_keys
    if separator is None:
        separator = "/" if isinstance(desktop, live_keys.MacDesktop) else "\\"
    mounted = re.match(r"^/mnt/([a-z])/(.*)$", folder or "")
    if separator == "/":
        if not re.match(r"^/[^/]", folder or ""):
            raise Refused(["the folder must be a full path on the Mac (/Users/...); got %r" % folder])
    else:
        if mounted:
            folder = "%s:\\%s" % (mounted.group(1).upper(), mounted.group(2).replace("/", "\\"))
        if not re.match(r"^[A-Za-z]:\\", folder or ""):
            raise Refused(["the folder must be one Live's machine can be told, as a full Windows path (C:\\...) or under /mnt/c; got %r" % folder])
    folder = folder.rstrip(separator)
    if not any("from" in export for export in spec["exports"]):
        raise Refused(["no export of the spec has a from and to, so there is nothing to export; give each file its stretch"])
    kinds = dict(sleep=sleep or time.sleep, exists=exists, size=size, folder_exists=folder_exists, clock=clock or time.monotonic)
    check = exists or (lambda found: os.path.exists(live_keys._local(found)))
    tempo = spec["tempo"] or float(send("get_transport", {})["tempo"])
    rows, stopped = [], False
    for export in spec["exports"]:
        row = {"name": export["name"], "file": export["file"]}
        path = folder + separator + export["file"]
        if "from" not in export:
            row["status"] = "no stretch"
        elif check(path):
            row["status"] = "present"
        elif stopped:
            row["status"] = "not tried"
        else:
            start = beats(export["from"], tempo)
            length = beats(export["to"], tempo) - start
            row.update(from_beat=start, to_beat=start + length)
            try:
                live_keys.export(desktop, send, path, start, length, **kinds)
                row["status"] = "exported"
            except live_keys.Refused as error:
                row.update(status="stopped", reason=str(error))
                stopped = True
        rows.append(row)
    return {"spec": spec["name"], "folder": folder, "exports": rows,
            "complete": all(row["status"] in ("exported", "present") for row in rows)}


def describe_export_files(report):
    """An export run as lines a person can read."""
    lines = ["%s: %s (into %s)" % (report["spec"] or "session", "every file is there" if report["complete"] else "NOT every file is there yet",
                                    report["folder"])]
    for row in report["exports"]:
        label = "%s (%s)" % (row["name"], row["file"])
        if row["status"] == "exported":
            lines.append("  exported %s: beats %g to %g" % (label, row["from_beat"], row["to_beat"]))
        elif row["status"] == "present":
            lines.append("  there    %s" % label)
        elif row["status"] == "no stretch":
            lines.append("  by hand  %s: the spec gives it no from and to" % label)
        elif row["status"] == "stopped":
            lines.append("  STOPPED  %s: %s" % (label, row["reason"]))
        else:
            lines.append("  waiting  %s: not tried after the stop above" % label)
    return "\n".join(lines)


def describe_exports(report):
    """An exports report as lines a person can read."""
    lines = ["%s: exports %s (in %s)" % (report["spec"] or "session", "pass" if report["complete"] else "do NOT pass yet", report["folder"])]
    for row in report["exports"]:
        label = "%s (%s)" % (row["name"], row["file"])
        if row["status"] == "missing":
            lines.append("  diff  %s: not exported yet" % label)
        elif row["status"] == "unreadable":
            lines.append("  STUCK %s: %s" % (label, row["reason"]))
        else:
            figures = "%s LUFS, true peak %s dBTP, %g s" % (row["integrated_lufs"], row["true_peak_dbtp"], row["duration_s"])
            if row["status"] == "ok":
                lines.append("  ok    %s: %s" % (label, figures))
            for check in row["checks"]:
                if not check["ok"]:
                    lines.append("  diff  %s: %s is %s, wanted %s" % (label, check["check"], check["found"], check["wanted"]))
    return "\n".join(lines)


# ── command line ─────────────────────────────────────────────────────────────

def describe(report):
    """A report as lines a person can read."""
    lines = ["%s: %s" % (report["spec"] or "session", "matches the spec" if report["complete"] else "does NOT match the spec yet")]
    lines += ["  did   %s: %s" % (item["where"], item["what"]) for item in report["applied"]]
    if report["failed"]:
        lines.append("  FAILED at %s: %s" % (report["failed"]["where"], report["failed"]["message"]))
    for diff in report["differences"]:
        lines.append("  %s %s: %s is %s, wanted %s%s" % ("diff " if diff["fixable"] else "STUCK", diff["where"], diff["field"],
                                                       json.dumps(diff["found"]), json.dumps(diff["wanted"]),
                                                       " (%s)" % diff["reason"] if diff.get("reason") else ""))
    lines += ["  not checked: %s" % item for item in report["skipped"]]
    lines += ["  by hand: %s" % item for item in report["manual"]]
    for item in report.get("left_in_groups", []):
        lines.append("  in the group '%s' but not in the spec (came with the seed; delete by hand): %s" % (item["group"], ", ".join(item["tracks"])))
    if report["not_in_spec"]:
        lines.append("  tracks in Live that the spec does not name (left alone): %s" % ", ".join(report["not_in_spec"]))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build the open Live set from a session spec, or audit it against one.")
    parser.add_argument("action", choices=("audit", "build", "check", "levels", "loudness", "exports", "export", "patch"),
                        help="audit: compare, change nothing. build: write what differs. check: only check the spec file. "
                             "levels: play the spec's measure window and compare each track's peak with its target. "
                             "loudness: record the master's loudness window and compare it with the target. "
                             "export: make the files of the spec that have a from and to, by driving Live's export dialog (Windows). "
                             "exports: measure the exported files the spec lists (no Live needed).")
    parser.add_argument("spec", help="path to the spec (JSON)")
    parser.add_argument("--target", help="a named Live from targets.json (default: ABLETON_TARGET or this machine)")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument("--set", action="store_true", help="with levels: turn each track's gain device to reach its target; "
                        "with loudness: turn the master's gain device")
    parser.add_argument("--from", dest="source", help="with patch: the saved set (.als) to read; it is not changed")
    parser.add_argument("--to", dest="target", help="with patch: the new set (.als) to write")
    parser.add_argument("--folder", help="with exports and export: the folder the exported files are in or go to (default: the spec's own folder)")
    options = parser.parse_args(argv)
    if options.set and options.action not in ("levels", "loudness"):
        parser.error("--set goes with the levels and loudness actions")
    if options.folder and options.action not in ("exports", "export"):
        parser.error("--folder goes with the exports and export actions")
    try:
        spec = load_spec(options.spec)
        if options.action == "check":
            print("The spec is well formed.")
            return 0
        if options.action == "patch":
            from . import set_file
            if not options.source or not options.target:
                print("patch needs --from and --to: the saved set to read and the new set to write")
                return 2
            if not spec.get("set_file"):
                print("The spec has no set_file section, so there is nothing to patch.")
                return 2
            try:
                done = set_file.patch_file(options.source, options.target, spec["set_file"])
            except ValueError as error:
                print("Not written: %s" % error)
                return 2
            print(json.dumps(done, indent=2) if options.json else "\n".join(
                ["%s: wrote %s" % (spec["name"], done["written"])] + ["  " + line for line in done["changes"]]
                + ["Open it in Live (File > Open Live Set). The set it was made from is unchanged."]))
            return 0
        import os
        if options.action == "exports":
            report = exports(spec, options.folder or os.path.dirname(os.path.abspath(options.spec)))
            print(json.dumps(report, indent=2) if options.json else describe_exports(report))
            return 0 if report["complete"] else 1
        if options.target:
            os.environ["ABLETON_TARGET"] = options.target
        from . import server
        connection = server.get_ableton_connection()
        if options.action == "export":
            from . import live_keys
            try:
                report = export_files(spec, connection.send_command, options.folder or os.path.dirname(os.path.abspath(options.spec)),
                                      live_keys.desktop())
            except live_keys.Refused as error:
                raise Refused([str(error)])
            print(json.dumps(report, indent=2) if options.json else describe_export_files(report))
            return 0 if report["complete"] else 1
        if options.action == "levels":
            report = levels(spec, connection.send_command, apply=options.set)
        elif options.action == "loudness":
            report = loudness(spec, connection.send_command, apply=options.set)
        else:
            report = (build if options.action == "build" else audit)(spec, connection.send_command)
    except SpecError as error:
        print("\n".join(["The spec has problems:"] + ["  " + problem for problem in error.problems]), file=sys.stderr)
        return 2
    except Refused as error:
        print("\n".join(["Nothing was written:"] + ["  " + problem for problem in error.problems]), file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2) if options.json else {"levels": describe_levels, "loudness": describe_loudness}.get(options.action, describe)(report))
    return 0 if report["complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
