"""Write a patch for the Vital synthesiser from a description in the units a
person reads.

A Vital preset (.vital) is a JSON file: a few names and a `settings` object
of about nine hundred numbers, each on Vital's own scale (an envelope time is
the fourth root of its seconds, a filter cutoff is a MIDI note number, an
oscillator level is the square root of its amplitude). This module takes a
preset saved from Vital as the base, changes the settings a patch names, and
writes a new preset; everything the patch does not name stays as the base
has it. The base is never changed.

The scales are Vital's as its source code gives them (it is open source) and
agree with the defaults found in presets Vital saved. Stdlib only; no Live.
"""
import argparse
import json
import math
import os
import re
import sys
import tempfile

FILTER_MODELS = ("analog", "dirty", "ladder", "digital", "diode", "formant", "comb", "phase")
FILTER_STYLES = ("12dB", "24dB")                  # the first two styles of most models; others by number
FILTER_BLENDS = ("lowpass", "bandpass", "highpass")
LFO_SYNC = ("seconds", "tempo", "tempo_dotted", "tempo_triplets", "keytrack")
LFO_MIN_HZ, LFO_MAX_HZ = 2.0 ** -7, 2.0 ** 9
SOURCES = tuple(["lfo_%d" % n for n in range(1, 9)] + ["env_%d" % n for n in range(1, 7)] + ["macro_control_%d" % n for n in range(1, 5)] +
                ["random_%d" % n for n in range(1, 5)] + ["mod_wheel", "pitch_wheel", "velocity", "note", "aftertouch", "lift", "slide",
                                                         "stereo", "random", "note_in_octave"])
_SINE = {"name": "Sin", "num_points": 3, "points": [0.0, 1.0, 0.5, 0.0, 1.0, 1.0], "powers": [0.0, 0.0, 0.0], "smooth": True}
_TRIANGLE = {"name": "Triangle", "num_points": 3, "points": [0.0, 1.0, 0.5, 0.0, 1.0, 1.0], "powers": [0.0, 0.0, 0.0], "smooth": False}


class _Field:
    """One thing a patch can say: the setting it goes to and the two conversions."""
    def __init__(self, key, low, high, what, to_file=None, from_file=None, kind="number"):
        self.key, self.low, self.high, self.what, self.kind = key, low, high, what, kind
        self.to_file, self.from_file = to_file or (lambda value: value), from_file or (lambda value: value)


def _fraction(key, low=0.0, high=1.0):
    return _Field(key, low, high, "a number from %g to %g, or per cent such as '70%%'" % (low, high), kind="fraction")


def _choice(key, names, most):
    return _Field(key, 0, most, "one of %s, or a number from 0 to %d" % (", ".join(names), most), kind=("choice", names))


def _switch(key):
    return _Field(key, 0, 1, "true or false", kind="switch")


def _whole(key, low, high):
    return _Field(key, low, high, "a whole number from %d to %d" % (low, high), kind="whole")


def _note_from_hz(hz):
    return 69.0 + 12.0 * math.log2(hz / 440.0)


def _hz_from_note(note):
    return 440.0 * 2.0 ** ((note - 69.0) / 12.0)


def _fields(section):
    """The fields of one section of a patch, by the name used in the patch."""
    kind, _, number = section.partition("_")
    p = section + "_"
    if kind == "osc":
        return {"on": _switch(p + "on"),
                "level": _Field(p + "level", 0.0, 1.0, "the level Vital shows, from 0 to 1, or per cent", math.sqrt, lambda v: v * v, kind="fraction"),
                "level_db": _Field(p + "level", -80.0, 0.0, "a level in dB, 0 or below",
                                   lambda db: math.sqrt(10.0 ** (db / 20.0)), lambda v: 20.0 * math.log10(v * v) if v > 0 else None),
                "transpose": _whole(p + "transpose", -48, 48),
                "tune_cents": _Field(p + "tune", -100.0, 100.0, "cents from -100 to 100", lambda c: c / 100.0, lambda v: v * 100.0),
                "pan": _Field(p + "pan", -1.0, 1.0, "a number from -1 (left) to 1 (right)"),
                "unison_voices": _whole(p + "unison_voices", 1, 16),
                "unison_detune": _Field(p + "unison_detune", 0.0, 100.0, "the detune Vital shows, from 0 to 100", math.sqrt, lambda v: v * v),
                "stereo_spread": _fraction(p + "stereo_spread"),
                "phase_deg": _Field(p + "phase", 0.0, 360.0, "degrees from 0 to 360", lambda d: d / 360.0, lambda v: v * 360.0),
                "random_phase": _fraction(p + "random_phase"),
                "wave_frame": _Field(p + "wave_frame", 0.0, 256.0, "a frame of the wavetable, from 0 to 256")}
    if kind == "filter":
        return {"on": _switch(p + "on"), "model": _choice(p + "model", FILTER_MODELS, 7), "style": _choice(p + "style", FILTER_STYLES, 5),
                "blend": _choice(p + "blend", FILTER_BLENDS, 2),
                "cutoff_hz": _Field(p + "cutoff", _hz_from_note(8.0), _hz_from_note(136.0), "a frequency from 13 Hz to 21 kHz", _note_from_hz, _hz_from_note),
                "cutoff": _Field(p + "cutoff", 0.0, 1.0, "how far the cutoff knob is turned, from 0 to 1 or per cent",
                                 lambda f: 8.0 + 128.0 * f, lambda v: (v - 8.0) / 128.0, kind="fraction"),
                "resonance": _fraction(p + "resonance"), "drive_db": _Field(p + "drive", 0.0, 20.0, "dB from 0 to 20"),
                "mix": _fraction(p + "mix"), "keytrack": _fraction(p + "keytrack", -1.0, 1.0)}
    if kind == "env":
        def time(name, most, root):
            return _Field(p + name, 0.0, most, "seconds from 0 to %g" % most, lambda s: s ** (1.0 / root), lambda v: v ** root)
        return {"attack_s": time("attack", 32.0, 4), "decay_s": time("decay", 32.0, 4), "release_s": time("release", 32.0, 4),
                "delay_s": time("delay", 2.0, 2), "hold_s": time("hold", 2.0, 2), "sustain": _fraction(p + "sustain")}
    if kind == "lfo":
        return {"rate_hz": _Field(p + "frequency", LFO_MIN_HZ, LFO_MAX_HZ, "a rate in Hz", math.log2, lambda v: 2.0 ** v),
                "sync": _choice(p + "sync", LFO_SYNC, 4)}
    return {"polyphony": _whole("polyphony", 1, 32),
            "glide_s": _Field("portamento_time", 0.0, 16.0, "seconds from 0 to 16",
                              lambda s: -10.0 if s <= 2.0 ** -10 else math.log2(s), lambda v: 0.0 if v <= -10.0 else 2.0 ** v),
            "glide_always": _switch("portamento_force"), "legato": _switch("legato"),
            "volume_db": _Field("volume", -80.0, 6.0, "dB from -80 to 6", lambda db: (db + 80.0) ** 2, lambda v: math.sqrt(v) - 80.0),
            "transpose": _whole("voice_transpose", -48, 48),
            "tune_cents": _Field("voice_tune", -100.0, 100.0, "cents from -100 to 100", lambda c: c / 100.0, lambda v: v * 100.0),
            "pitch_bend_range": _whole("pitch_bend_range", 0, 48)}


SECTIONS = tuple(["osc_%d" % n for n in (1, 2, 3)] + ["filter_1", "filter_2"] + ["env_%d" % n for n in range(1, 7)] +
                 ["lfo_%d" % n for n in range(1, 9)] + ["voice"])
_EXTRA = {"osc": ("wavetable",), "lfo": ("shape",)}


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _value(section, name, field, given):
    """What a patch says for one field, as the number Vital's file holds."""
    wrong = ValueError("%s %s must be %s (got %r)" % (section, name, field.what, given))
    kind = field.kind
    if kind == "switch":
        if not isinstance(given, bool):
            raise wrong
        return 1.0 if given else 0.0
    if isinstance(kind, tuple):
        if isinstance(given, str):
            lowered = [item.lower() for item in kind[1]]
            if given.lower() not in lowered:
                raise wrong
            return float(lowered.index(given.lower()))
        if not _is_number(given) or given != int(given) or not field.low <= given <= field.high:
            raise wrong
        return float(given)
    if kind == "fraction" and isinstance(given, str):
        match = re.match(r"^\s*(-?\d+(?:\.\d+)?)\s*%\s*$", given)
        if not match:
            raise wrong
        given = float(match.group(1)) / 100.0
    if not _is_number(given) or not field.low - 1e-9 <= given <= field.high + 1e-9:
        raise wrong
    if kind == "whole" and given != int(given):
        raise wrong
    return float(field.to_file(min(max(float(given), field.low), field.high)))


def _load(path, what="base"):
    if not isinstance(path, str) or not os.path.isabs(path):
        raise ValueError("the %s must be an absolute path (got %r)" % (what, path))
    if not os.path.isfile(path):
        raise ValueError("the %s was not found: %s" % (what, path))
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (ValueError, OSError) as error:
        raise ValueError("%s is not a Vital preset: %s" % (path, error))
    if not isinstance(data, dict) or not isinstance(data.get("settings"), dict):
        raise ValueError("%s is not a Vital preset: it has no settings" % path)
    return data


def _load_table(section, path):
    wrong = "%s wavetable must be the absolute path of a .vitaltable file saved from Vital" % section
    if not isinstance(path, str) or not os.path.isabs(path) or not os.path.isfile(path):
        raise ValueError("%s (got %r)" % (wrong, path))
    try:
        with open(path, encoding="utf-8") as handle:
            table = json.load(handle)
    except (ValueError, OSError) as error:
        raise ValueError("%s: %s" % (wrong, error))
    if not isinstance(table, dict) or not isinstance(table.get("groups"), list):
        raise ValueError("%s: %s holds no wavetable" % (wrong, path))
    return table


def _lfo_rate_error(section, hz):
    return ValueError(
        "%s rate_hz %g is slower than Vital goes: its slowest LFO is %.4f Hz (one cycle in 128 seconds). For slower movement, "
        "write the wave as automation with an lfo lane in the session spec." % (section, hz, LFO_MIN_HZ))


def compile_patch(patch):
    """A patch as plain changes to Vital's own settings, checked as far as it
    can be without the preset it will go onto:
    {"settings": {name: number}, "modulations": [...], "lfo_shapes": {"1": "sine"}, "wavetables": {"2": path}}.
    Small enough to send to another machine, where apply_changes puts it onto a preset."""
    if not isinstance(patch, dict):
        raise ValueError("a patch must be an object of sections such as osc_1, filter_1, env_1, lfo_1, voice and modulations")
    known = SECTIONS + ("modulations", "settings", "name", "comments")
    for section in patch:
        if section not in known:
            raise ValueError("%s is not a part of a patch; the parts are %s" % (section, ", ".join(known)))
    if not any(section in patch for section in SECTIONS + ("modulations", "settings")):
        raise ValueError("the patch changes nothing: it names no oscillator, filter, envelope, LFO, voice, modulation or setting")
    wanted, tables, shapes = {}, {}, {}
    for section in SECTIONS:
        if section not in patch:
            continue
        said = patch[section]
        fields = _fields(section)
        extra = _EXTRA.get(section.partition("_")[0], ())
        if not isinstance(said, dict) or not said:
            raise ValueError("%s must be an object with at least one of: %s" % (section, ", ".join(list(fields) + list(extra))))
        for pair in (("level", "level_db"), ("cutoff", "cutoff_hz")):
            if pair[0] in said and pair[1] in said and pair[0] in fields:
                raise ValueError("%s: give %s or %s, not both" % (section, pair[0], pair[1]))
        for name, given in said.items():
            if name == "wavetable" and "wavetable" in extra:
                if not isinstance(given, str) or not given.strip():
                    raise ValueError("%s wavetable must be the absolute path of a .vitaltable file saved from Vital" % section)
                tables[section[-1]] = given
                continue
            if name == "shape" and "shape" in extra:
                if given not in ("sine", "triangle"):
                    raise ValueError("%s shape must be 'sine' or 'triangle'" % section)
                shapes[section[-1]] = given
                continue
            if name not in fields:
                raise ValueError("%s has no %s; it has %s" % (section, name, ", ".join(list(fields) + list(extra))))
            if name == "rate_hz" and _is_number(given) and 0 < given < LFO_MIN_HZ:
                raise _lfo_rate_error(section, given)
            wanted[fields[name].key] = _value(section, name, fields[name], given)
        if "rate_hz" in said and "sync" not in said:
            wanted[section + "_sync"] = 0.0             # a rate in Hz means the LFO runs free, not with the tempo
    if "settings" in patch:
        if not isinstance(patch["settings"], dict) or not patch["settings"]:
            raise ValueError("settings must be an object of Vital's own setting names and numbers")
        for key, given in patch["settings"].items():
            if not isinstance(key, str) or not _is_number(given):
                raise ValueError("settings: %s must be a number (got %r)" % (key, given))
            wanted[key] = float(given)
    modulations = []
    if "modulations" in patch:
        if not isinstance(patch["modulations"], list) or not patch["modulations"]:
            raise ValueError("modulations must be a list of {source, destination, amount}")
        for entry in patch["modulations"]:
            if not isinstance(entry, dict) or set(entry) - {"source", "destination", "amount", "bipolar"}:
                raise ValueError("a modulation is {source, destination, amount} and optionally bipolar")
            source, destination, amount = entry.get("source"), entry.get("destination"), entry.get("amount")
            if source not in SOURCES:
                raise ValueError("%r is not a modulation source; the sources are %s" % (source, ", ".join(SOURCES)))
            if not isinstance(destination, str) or not destination or destination.startswith("modulation_"):
                raise ValueError("%r is not a setting that can be modulated; name it as Vital does, such as filter_1_cutoff" % (destination,))
            if not _is_number(amount) or not -1.0 <= amount <= 1.0:
                raise ValueError("a modulation's amount must be a number from -1 to 1: the part of the destination's whole range it moves")
            if "bipolar" in entry and not isinstance(entry["bipolar"], bool):
                raise ValueError("a modulation's bipolar must be true or false")
            modulations.append({key: entry[key] for key in ("source", "destination", "amount", "bipolar") if key in entry})
    for key in ("name", "comments"):
        if key in patch and not isinstance(patch[key], str):
            raise ValueError("%s must be text" % key)
    return {"settings": wanted, "modulations": modulations, "lfo_shapes": shapes, "wavetables": tables}


def apply_changes(preset, changes, tables=None):
    """Put compiled changes onto a loaded preset. `tables` holds loaded
    wavetables by oscillator number. Returns (changed setting names,
    modulation slots used). Everything is checked before anything is changed."""
    settings = preset["settings"]
    wanted = dict(changes.get("settings") or {})
    for key in wanted:
        if not _is_number(settings.get(key)):
            raise ValueError("%s is not a number setting of the base preset" % key)
    table = settings.get("modulations")
    used = []
    if changes.get("modulations"):
        if not isinstance(table, list):
            raise ValueError("the base preset has no modulation table")
        table = [dict(row) if isinstance(row, dict) else {"source": "", "destination": ""} for row in table]
        for entry in changes["modulations"]:
            source, destination = entry["source"], entry["destination"]
            if not _is_number(settings.get(destination)):
                raise ValueError("%r is not a setting of the base preset that can be modulated; name it as Vital does, such as filter_1_cutoff" % (destination,))
            slot = next((i for i, row in enumerate(table) if row.get("source") == source and row.get("destination") == destination), None)
            if slot is None:
                slot = next((i for i, row in enumerate(table) if not row.get("source") and not row.get("destination")), None)
                if slot is None:
                    raise ValueError("the base preset has no free modulation slot left")
                table[slot] = {"source": source, "destination": destination}
                wanted["modulation_%d_bipolar" % (slot + 1)] = 0.0
                wanted["modulation_%d_bypass" % (slot + 1)] = 0.0
            wanted["modulation_%d_amount" % (slot + 1)] = float(entry["amount"])
            if "bipolar" in entry:
                wanted["modulation_%d_bipolar" % (slot + 1)] = 1.0 if entry["bipolar"] else 0.0
            used.append({"slot": slot + 1, "source": source, "destination": destination})
    shapes = changes.get("lfo_shapes") or {}
    for number in shapes:
        if not isinstance(settings.get("lfos"), list) or int(number) > len(settings["lfos"]):
            raise ValueError("the base preset has no LFO shape %s" % number)
    for number in (tables or {}):
        if not isinstance(settings.get("wavetables"), list) or int(number) > len(settings["wavetables"]):
            raise ValueError("the base preset has no wavetable %s" % number)
    changed = sorted(key for key, value in wanted.items() if settings.get(key) != value)
    settings.update(wanted)
    if used:
        settings["modulations"] = table
    for number, shape in shapes.items():
        settings["lfos"][int(number) - 1] = dict(_SINE if shape == "sine" else _TRIANGLE)
    for number, loaded in (tables or {}).items():
        settings["wavetables"][int(number) - 1] = loaded
    return changed, used


def apply(preset, patch):
    """Change a loaded preset as the patch says. Returns (changed setting names, modulation slots used)."""
    changes = compile_patch(patch)
    tables = {number: _load_table("osc_%s" % number, path) for number, path in changes["wavetables"].items()}
    changed, used = apply_changes(preset, changes, tables)
    if "comments" in patch:
        preset["comments"] = patch["comments"]
    return changed, used


def _target(target, base, replace):
    if not isinstance(target, str) or not os.path.isabs(target):
        raise ValueError("the file to write must be an absolute path (got %r)" % (target,))
    if not target.lower().endswith(".vital"):
        raise ValueError("the file to write must end in .vital (got %r)" % os.path.basename(target))
    if not os.path.isdir(os.path.dirname(target)):
        raise ValueError("the folder to write into does not exist: %s" % os.path.dirname(target))
    if os.path.exists(base) and os.path.realpath(base) == os.path.realpath(target):
        raise ValueError("the file to write is the base itself; a base is never changed")
    if os.path.exists(target) and not replace:
        raise ValueError("%s already exists; give replace to write over it" % target)
    return target


def write(base, target, patch, replace=False):
    """Write a new preset: the base with the patch's changes. Returns what changed."""
    preset = _load(base)
    target = _target(target, base, replace)
    changed, slots = apply(preset, patch)
    preset["preset_name"] = patch.get("name") or os.path.splitext(os.path.basename(target))[0]
    handle, temporary = tempfile.mkstemp(suffix=".vital", dir=os.path.dirname(target))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(preset, out, separators=(",", ":"))
        os.replace(temporary, target)
    except Exception:
        if os.path.exists(temporary):
            os.remove(temporary)
        raise
    return {"path": target, "file_name": os.path.basename(target), "name": preset["preset_name"], "base": base,
            "changed": len(changed), "changed_settings": changed, "modulations": slots}


def _shown(value, places=4):
    return None if value is None else round(float(value), places)


def describe(preset):
    """A loaded preset in the units a patch is written in."""
    settings = preset["settings"]
    seen = {"name": preset.get("preset_name", ""), "author": preset.get("author", ""), "synth_version": preset.get("synth_version")}
    tables = settings.get("wavetables") if isinstance(settings.get("wavetables"), list) else []
    shapes = settings.get("lfos") if isinstance(settings.get("lfos"), list) else []
    for section in SECTIONS:
        part = {}
        for name, field in _fields(section).items():
            raw = settings.get(field.key)
            if not _is_number(raw):
                continue
            if field.kind == "switch":
                part[name] = bool(raw)
            elif isinstance(field.kind, tuple):
                part[name] = field.kind[1][int(raw)] if 0 <= int(raw) < len(field.kind[1]) else int(raw)
            elif field.kind == "whole":
                part[name] = int(round(raw))
            else:
                part[name] = _shown(field.from_file(raw))
        index = int(section[-1]) - 1 if section != "voice" else None
        if section.startswith("osc") and index < len(tables) and isinstance(tables[index], dict):
            part["wavetable"] = tables[index].get("name")
        if section.startswith("lfo") and index < len(shapes) and isinstance(shapes[index], dict):
            shape = shapes[index]
            plain = shape.get("num_points") == 3 and shape.get("points") == _SINE["points"]
            part["shape"] = "sine" if plain and shape.get("smooth") else "triangle" if plain else "custom"
        if part:
            seen[section] = part
    seen["modulations"] = []
    for slot, row in enumerate(settings.get("modulations") or [], 1):
        if isinstance(row, dict) and row.get("source") and row.get("destination"):
            seen["modulations"].append({"slot": slot, "source": row["source"], "destination": row["destination"],
                                        "amount": settings.get("modulation_%d_amount" % slot),
                                        "bipolar": bool(settings.get("modulation_%d_bipolar" % slot))})
    return seen


def read(path):
    """A preset file in the units a patch is written in."""
    return describe(_load(path, "preset"))


def describe_text(seen):
    """A preset as lines a person can read."""
    lines = ["%s (Vital %s%s)" % (seen["name"] or "unnamed", seen["synth_version"], ", by %s" % seen["author"] if seen["author"] else "")]
    for section in SECTIONS:
        part = seen.get(section)
        if not part or part.get("on") is False:
            if part:
                lines.append("  %-9s off" % section)
            continue
        words = []
        for name, value in part.items():
            if name == "on" or value is None:
                continue
            words.append("%s %s" % (name, ("%g" % value) if isinstance(value, float) else value))
        lines.append("  %-9s %s" % (section, ", ".join(words)))
    for row in seen["modulations"]:
        lines.append("  %s -> %s, amount %g%s" % (row["source"], row["destination"], row["amount"] or 0.0, ", both ways" if row["bipolar"] else ""))
    return "\n".join(lines)


def main(argv=None):
    """ableton-mcp-vital: show a Vital preset, or write one from a patch description."""
    parser = argparse.ArgumentParser(prog="ableton-mcp-vital", description="Read and write presets of the Vital synthesiser. Live is not needed.")
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    show = actions.add_parser("show", help="a preset in the units a patch is written in")
    show.add_argument("preset")
    show.add_argument("--json", action="store_true")
    make = actions.add_parser("write", help="write a new preset: a base preset with a patch's changes")
    make.add_argument("patch", help="a JSON file describing the patch")
    make.add_argument("target", metavar="new", help="the .vital file to write")
    make.add_argument("--base", required=True, help="a preset saved from Vital to start from; it is not changed")
    make.add_argument("--replace", action="store_true", help="write over the new file if it exists")
    make.add_argument("--json", action="store_true")
    options = parser.parse_args(argv)
    try:
        if options.action == "show":
            result = read(os.path.abspath(options.preset))
            text = describe_text(result)
        else:
            try:
                with open(options.patch, encoding="utf-8") as handle:
                    patch = json.load(handle)
            except (OSError, ValueError) as error:
                raise ValueError("could not read the patch %s: %s" % (options.patch, error))
            result = write(os.path.abspath(options.base), os.path.abspath(options.target), patch, replace=options.replace)
            text = "%s: %d setting%s changed, %d modulation%s; written to %s" % (
                result["name"], result["changed"], "" if result["changed"] == 1 else "s", len(result["modulations"]),
                "" if len(result["modulations"]) == 1 else "s", result["path"])
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2) if options.json else text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
