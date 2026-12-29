"""Patching a copy of a Live set file.

Some things have no place in Live's scripting interface: automation on return
tracks and the master (no clips to carry it), a send's pre/post switch, a
clip's Follow Action, a clip's fades. A set file (.als) is gzipped XML, one
element to a line, and these are plain entries in it. This module reads a
saved set and writes a patched copy; the source is never changed, and a file
that exists is never written over. Open the copy in Live to use it.

The format is not published. What is written here was read from sets saved by
Live 12.4.1, and only lines of the kinds named above are changed; every other
byte of the file is kept.
"""
import gzip
import math
import os
import re

TRACK_KINDS = {"MidiTrack": "midi", "AudioTrack": "audio", "GroupTrack": "group", "ReturnTrack": "return", "MainTrack": "master",
               "MasterTrack": "master"}
# As Live's menu lists them; the file's default (4) is Next, which fixes the order.
FOLLOW_ACTIONS = {"none": 0, "stop": 1, "again": 2, "previous": 3, "next": 4, "first": 5, "last": 6, "any": 7, "other": 8}
BEFORE_TIME = "-63072000"             # where Live puts the value a lane holds before its first point
MAX_BYTES = 512 * 1024 * 1024


def _indent(line):
    return len(line) - len(line.lstrip("\t"))


def _tag(line):
    found = re.match(r"\t*<([\w.]+)", line)
    return found.group(1) if found else None


def _value(line):
    found = re.search(r'Value="([^"]*)"', line)
    return found.group(1) if found else None


def _unescape(text):
    return text.replace("&quot;", '"').replace("&lt;", "<").replace("&gt;", ">").replace("&apos;", "'").replace("&amp;", "&")


def _end(lines, start):
    """The line that closes the element opened on line `start` (itself, when it closes on its own line)."""
    if lines[start].rstrip().endswith("/>"):
        return start
    closing = "\t" * _indent(lines[start]) + "</" + _tag(lines[start]) + ">"
    for number in range(start + 1, len(lines)):
        if lines[number] == closing:
            return number
    raise ValueError("The set file is not laid out as expected (an element is not closed)")


def _child(lines, start, end, tag, depth=1):
    """The first line inside start..end that opens `tag`, `depth` levels below the element on `start`."""
    want = "\t" * (_indent(lines[start]) + depth) + "<" + tag
    for number in range(start + 1, end):
        if lines[number].startswith(want) and lines[number][len(want):len(want) + 1] in (" ", ">", "/"):
            return number
    return None


def _number(text):
    return "%.9g" % float(text)


class _Set:
    def __init__(self, text):
        if "<Ableton " not in text[:400] or "<LiveSet>" not in text[:2000]:
            raise ValueError("That file cannot be read as a Live set")
        self.line_end = "\r\n" if "\r\n" in text[:400] else "\n"
        self.lines = text.split(self.line_end)
        self.read()

    def text(self):
        return self.line_end.join(self.lines)

    def read(self):
        lines = self.lines
        self.tracks = []
        for number, line in enumerate(lines):
            tag = _tag(line)
            if tag in TRACK_KINDS and ((_indent(line) == 3 and tag != "MainTrack") or (_indent(line) == 2 and tag in ("MainTrack", "MasterTrack"))):
                end = _end(lines, number)
                name = _child(lines, number, end, "Name")
                names = lines[name:_end(lines, name)] if name is not None else []
                effective = next((_value(l) for l in names if "<EffectiveName " in l), "") or ""
                user = next((_value(l) for l in names if "<UserName " in l), "") or ""
                self.tracks.append({"kind": TRACK_KINDS[tag], "name": _unescape(effective or user), "user_name": _unescape(user),
                                    "start": number, "end": end})
        if not self.tracks:
            raise ValueError("That file cannot be read as a Live set (it has no tracks)")
        self.returns = [track for track in self.tracks if track["kind"] == "return"]

    # ── finding things ───────────────────────────────────────────────────────
    def track(self, name):
        if isinstance(name, str) and name.lower() in ("master", "main"):
            return next(track for track in self.tracks if track["kind"] == "master")
        found = [track for track in self.tracks if name in (track["name"], track["user_name"])]
        if not found:
            raise ValueError("The set has no track named %r; it has: %s" % (name, ", ".join(track["name"] for track in self.tracks)))
        if len(found) > 1:
            raise ValueError("The set has %d tracks named %r; give each its own name first" % (len(found), name))
        return found[0]

    def return_index(self, name):
        for index, track in enumerate(self.returns):
            letter = chr(ord("A") + index)
            if name in (track["name"], track["user_name"], letter):
                return index
        return None

    def _parameter(self, start):
        """A parameter element as {line, target, manual, min, max}; None when it has no automation target."""
        lines, end = self.lines, _end(self.lines, start)
        target = _child(lines, start, end, "AutomationTarget")
        if target is None:
            return None
        manual, span = _child(lines, start, end, "Manual"), _child(lines, start, end, "MidiControllerRange")
        low = high = None
        if span is not None:
            low, high = _value(lines[_child(lines, span, _end(lines, span), "Min")]), _value(lines[_child(lines, span, _end(lines, span), "Max")])
        return {"line": start, "target": int(re.search(r'Id="(\d+)"', lines[target]).group(1)),
                "manual": _value(lines[manual]) if manual is not None else None, "min": low, "max": high}

    def mixer(self, track):
        lines = self.lines
        chain = _child(lines, track["start"], track["end"], "DeviceChain")
        mixer = _child(lines, chain, _end(lines, chain), "Mixer")
        end = _end(lines, mixer)
        found = {"volume": self._parameter(_child(lines, mixer, end, "Volume")), "panning": self._parameter(_child(lines, mixer, end, "Pan")),
                 "sends": []}
        sends = _child(lines, mixer, end, "Sends")
        if sends is not None and not lines[sends].rstrip().endswith("/>"):
            for number in range(sends + 1, _end(lines, sends)):
                if _indent(lines[number]) == _indent(lines[sends]) + 1 and _tag(lines[number]) == "TrackSendHolder":
                    found["sends"].append(self._parameter(_child(lines, number, _end(lines, number), "Send")))
        return found

    def devices(self, track):
        """The track's own devices (not those inside its racks), each with the parameters that can be automated."""
        lines = self.lines
        chain = _child(lines, track["start"], track["end"], "DeviceChain")
        inner = _child(lines, chain, _end(lines, chain), "DeviceChain")
        if inner is None:
            return []
        holder = _child(lines, inner, _end(lines, inner), "Devices")
        if holder is None or lines[holder].rstrip().endswith("/>"):
            return []
        found, depth = [], _indent(lines[holder]) + 1
        for number in range(holder + 1, _end(lines, holder)):
            if _indent(lines[number]) != depth or lines[number].lstrip().startswith("</"):
                continue
            end, kind = _end(lines, number), _tag(lines[number])
            user = _child(lines, number, end, "UserName")
            given = _value(lines[user]) if user is not None else ""
            if not given:                                        # a plugin is known by the name it gives itself
                desc = _child(lines, number, end, "PluginDesc")
                if desc is not None:
                    given = next((_value(l) for l in lines[desc:_end(lines, desc)] if re.match(r"\t*<(Name|PlugName) ", l) and _value(l)), "")
            device = {"name": _unescape(given or kind), "kind": kind, "parameters": {}}
            for inside in range(number + 1, end):
                line = lines[inside]
                if "<AutomationTarget " not in line:
                    continue
                parent = next(n for n in range(inside - 1, number, -1) if _indent(lines[n]) == _indent(line) - 1)
                tag = _tag(lines[parent])
                if _indent(lines[parent]) == depth + 1:
                    name = tag
                    macro = re.match(r"MacroControls\.(\d+)$", tag)
                    if macro:
                        shown = next((_value(l) for l in lines[number:end] if "<MacroDisplayNames.%s " % macro.group(1) in l), None)
                        name = _unescape(shown) if shown else tag
                elif tag == "ParameterValue":                    # a plugin's parameter: named by the plugin
                    holder_line = next(n for n in range(parent - 1, number, -1) if _indent(lines[n]) == _indent(lines[parent]) - 1)
                    named = _child(lines, holder_line, _end(lines, holder_line), "ParameterName")
                    name = _unescape(_value(lines[named])) if named is not None else None
                else:
                    name = None                                 # belongs to something nested (a rack's inner device)
                if name and name not in device["parameters"]:
                    device["parameters"][name] = self._parameter(parent)
            found.append(device)
        return found

    def envelopes(self, track):
        """(line of the track's own Envelopes element, [(target id, first line, last line, points)])."""
        lines = self.lines
        holder = _child(lines, track["start"], track["end"], "AutomationEnvelopes")
        if holder is None:
            raise ValueError("Track %r has no place for automation in this file" % track["name"])
        own = _child(lines, holder, _end(lines, holder) + 1, "Envelopes")
        found = []
        if not lines[own].rstrip().endswith("/>"):
            for number in range(own + 1, _end(lines, own)):
                if _indent(lines[number]) == _indent(lines[own]) + 1 and _tag(lines[number]) == "AutomationEnvelope":
                    end = _end(lines, number)
                    block = lines[number:end + 1]
                    target = next(int(_value(l)) for l in block if "<PointeeId " in l)
                    found.append((target, number, end, sum(1 for l in block if "Event Id=" in l and BEFORE_TIME not in l)))
        return own, found

    def clips(self, track):
        lines, found = self.lines, []
        arranged = False
        for number in range(track["start"], track["end"]):
            tag = _tag(lines[number])
            if tag == "ArrangerAutomation":
                arranged = not lines[number].rstrip().endswith("/>")
            elif lines[number].strip() == "</ArrangerAutomation>":
                arranged = False
            elif tag in ("AudioClip", "MidiClip") and "Time=" in lines[number]:
                end = _end(lines, number)
                def inside(name, start=number, end=end):
                    at = _child(lines, start, end, name)
                    return _value(lines[at]) if at is not None else None
                begin = float(inside("CurrentStart") or re.search(r'Time="([^"]+)"', lines[number]).group(1))
                found.append({"name": _unescape(inside("Name") or ""), "kind": "audio" if tag == "AudioClip" else "midi", "start": begin,
                              "length": float(inside("CurrentEnd") or begin) - begin, "arranged": arranged, "line": number, "end": end})
        return found

    def clip(self, track, name):
        found = [clip for clip in self.clips(track) if clip["name"] == name]
        if not found:
            raise ValueError("Track %r has no clip named %r; it has: %s"
                             % (track["name"], name, ", ".join(clip["name"] for clip in self.clips(track)) or "none"))
        return found

    def set_value(self, start, end, tag, value):
        at = _child(self.lines, start, end, tag)
        if at is None:
            raise ValueError("The set file has no %s where one is expected" % tag)
        self.lines[at] = re.sub(r'Value="[^"]*"', 'Value="%s"' % value, self.lines[at], count=1)


def describe(text):
    """What the set holds that this module can change: tracks, their devices and automatable parameters, clips, sends."""
    live = _Set(text)
    out = {"creator": (re.search(r'Creator="([^"]*)"', text[:400]) or [None, None])[1], "tracks": [], "sends_pre": []}
    for track in live.tracks:
        row = {"kind": track["kind"], "name": track["name"],
               "devices": [{"name": d["name"], "kind": d["kind"], "parameters": list(d["parameters"])} for d in live.devices(track)],
               "sends": [r["name"] for r in live.returns][:len(live.mixer(track)["sends"])],
               "automated": [{"target": target, "points": points} for target, _, _, points in live.envelopes(track)[1]],
               "clips": [{"name": c["name"], "kind": c["kind"], "start": c["start"]} for c in live.clips(track)]}
        out["tracks"].append(row)
    for index, line in enumerate(l for l in live.lines if "<SendPreBool " in l):
        if index < len(live.returns):
            out["sends_pre"].append({"return": live.returns[index]["name"], "pre": _value(line) == "true"})
    return out


def _finite(value, what, low=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or (low is not None and value < low):
        raise ValueError("%s must be a number%s" % (what, "" if low is None else ", %g or more" % low))
    return float(value)


def _automate(live, lane):
    if not isinstance(lane, dict) or set(lane) != {"track", "parameter", "points"}:
        raise ValueError("Each automation lane is {track, parameter, points}")
    track = live.track(lane["track"])
    where, parameter, decibels = "%s '%s'" % (track["kind"], track["name"]), lane["parameter"], False
    if parameter in ("volume", "panning"):
        found, decibels, where = live.mixer(track)[parameter], parameter == "volume", where + " " + parameter
    elif isinstance(parameter, dict) and set(parameter) == {"send"}:
        index, sends = live.return_index(parameter["send"]), live.mixer(track)["sends"]
        if index is None or index >= len(sends):
            raise ValueError("%s has no send to %r" % (where, parameter["send"]))
        found, decibels, where = sends[index], True, "%s send to '%s'" % (where, live.returns[index]["name"])
    elif isinstance(parameter, dict) and set(parameter) == {"device", "parameter"}:
        devices = live.devices(track)
        device = next((d for d in devices if d["name"] == parameter["device"]), None)
        if device is None:
            raise ValueError("%s has no device %r; it has: %s" % (where, parameter["device"], ", ".join(d["name"] for d in devices) or "none"))
        found = device["parameters"].get(parameter["parameter"])
        if found is None:
            raise ValueError("Device %r has no parameter %r that can be automated; it has: %s"
                             % (device["name"], parameter["parameter"], ", ".join(device["parameters"])))
        where = "%s device '%s' %s" % (where, device["name"], parameter["parameter"])
    else:
        raise ValueError('parameter must be "volume", "panning", {"send": return name} or {"device": name, "parameter": name}')
    if found is None:
        raise ValueError("%s cannot be automated in this file" % where)
    points = lane["points"]
    if not isinstance(points, list) or not points:
        raise ValueError("%s: give at least one point {time, value}" % where)
    switch = found["manual"] in ("true", "false")
    written, last = [], None
    for point in points:
        if not isinstance(point, dict) or set(point) != {"time", "value"}:
            raise ValueError("%s: each point is {time, value}" % where)
        time = _finite(point["time"], where + ": time", 0.0)
        if last is not None and time < last:
            raise ValueError("%s: the points must be in order of time" % where)
        last, value = time, point["value"]
        if switch:
            if not isinstance(value, bool):
                raise ValueError("%s is a switch: its values are true or false" % where)
            written.append((time, "true" if value else "false"))
            continue
        if decibels:
            if value == "-inf":
                written.append((time, found["min"]))
                continue
            level = _finite(value, where + ": value (in dB)")
            gain = 10.0 ** (level / 20.0)
            if gain > float(found["max"]) * 1.0001:
                raise ValueError("%s goes no higher than %g dB" % (where, round(20.0 * math.log10(float(found["max"])), 1)))
            # The ends are written exactly as the file spells them.
            written.append((time, found["max"] if gain >= float(found["max"]) * 0.9999 else
                            found["min"] if gain <= float(found["min"]) * 1.0001 else _number(gain)))
            continue
        number = _finite(value, where + ": value")
        if found["min"] is not None and not float(found["min"]) <= number <= float(found["max"]):
            raise ValueError("%s takes values between %s and %s, in the file's own units" % (where, _number(found["min"]), _number(found["max"])))
        written.append((time, _number(number)))
    own, existing = live.envelopes(track)
    lines, event = live.lines, "BoolEvent" if switch else "FloatEvent"
    pad = "\t" * (_indent(lines[own]) + 1)
    rows = [(BEFORE_TIME, written[0][1])] + [("%.9g" % time, value) for time, value in written]
    events = [pad + '\t\t\t<%s Id="%d" Time="%s" Value="%s" />' % (event, number, time, value) for number, (time, value) in enumerate(rows)]
    old = next((entry for entry in existing if entry[0] == found["target"]), None)
    if old is not None:
        first = next(n for n in range(old[1], old[2]) if lines[n].strip() == "<Events>")
        last_line = next(n for n in range(first, old[2]) if lines[n].strip() == "</Events>")
        lines[first + 1:last_line] = events
    else:
        number = max([int(re.search(r'Id="(\d+)"', lines[entry[1]]).group(1)) for entry in existing] + [-1]) + 1
        block = [pad + '<AutomationEnvelope Id="%d">' % number, pad + "\t<EnvelopeTarget>", pad + '\t\t<PointeeId Value="%d" />' % found["target"],
                 pad + "\t</EnvelopeTarget>", pad + "\t<Automation>", pad + "\t\t<Events>"] + events + [
                 pad + "\t\t</Events>", pad + "\t\t<AutomationTransformViewState>", pad + '\t\t\t<IsTransformPending Value="false" />',
                 pad + "\t\t\t<TimeAndValueTransforms />", pad + "\t\t</AutomationTransformViewState>", pad + "\t</Automation>",
                 pad + "</AutomationEnvelope>"]
        if lines[own].rstrip().endswith("/>"):
            lines[own:own + 1] = [pad[:-1] + "<Envelopes>"] + block + [pad[:-1] + "</Envelopes>"]
        else:
            close = _end(lines, own)
            lines[close:close] = block
    live.read()
    return "automation on %s: %d point%s, beats %g to %g%s" % (where, len(written), "" if len(written) == 1 else "s", written[0][0],
                                                              written[-1][0], " (replaced the lane that was there)" if old else "")


def _send(live, change):
    if not isinstance(change, dict) or set(change) != {"return", "pre"} or not isinstance(change["pre"], bool):
        raise ValueError("Each of sends is {return: name, pre: true or false}")
    index = live.return_index(change["return"])
    switches = [number for number, line in enumerate(live.lines) if "<SendPreBool " in line]
    if index is None or index >= len(switches):
        raise ValueError("The set has no return named %r; it has: %s" % (change["return"], ", ".join(r["name"] for r in live.returns) or "none"))
    live.lines[switches[index]] = re.sub(r'Value="[^"]*"', 'Value="%s"' % ("true" if change["pre"] else "false"), live.lines[switches[index]])
    return "sends to '%s': %s fader" % (live.returns[index]["name"], "pre" if change["pre"] else "post")


def _follow(live, change):
    allowed = {"track", "clip", "after", "a", "b", "chance_a", "chance_b"}
    if not isinstance(change, dict) or set(change) - allowed or not {"track", "clip", "after", "a"} <= set(change):
        raise ValueError("Each follow action is {track, clip, after (beats), a, b, chance_a, chance_b}")
    for key in ("a", "b"):
        if change.get(key, "none") not in FOLLOW_ACTIONS:
            raise ValueError("a follow action is one of: " + ", ".join(name for name in FOLLOW_ACTIONS if name != "none") + " (or none)")
    after = _finite(change["after"], "after (beats)")
    if after <= 0:
        raise ValueError("after must be a number of beats above 0")
    chances = [change.get("chance_a", 100 if "b" not in change else 50), change.get("chance_b", 0 if "b" not in change else 50)]
    for chance in chances:
        if isinstance(chance, bool) or not isinstance(chance, int) or not 0 <= chance <= 100:
            raise ValueError("a chance is a whole number from 0 to 100")
    track = live.track(change["track"])
    for clip in live.clip(track, change["clip"]):
        block = _child(live.lines, clip["line"], clip["end"], "FollowAction")
        if block is None:
            raise ValueError("Clip %r has no follow action entry in this file" % clip["name"])
        end = _end(live.lines, block)
        for tag, value in (("FollowTime", "%.9g" % after), ("IsLinked", "false"), ("FollowActionA", FOLLOW_ACTIONS[change["a"]]),
                           ("FollowActionB", FOLLOW_ACTIONS[change.get("b", "none")]), ("FollowChanceA", chances[0]),
                           ("FollowChanceB", chances[1]), ("FollowActionEnabled", "true")):
            live.set_value(block, end, tag, value)
    return "follow action on '%s' (track '%s'): after %g beats, %s %d%s" % (
        change["clip"], track["name"], after, change["a"], chances[0], " / %s %d" % (change["b"], chances[1]) if "b" in change else "")


def _fade(live, change):
    if not isinstance(change, dict) or set(change) - {"track", "clip", "in", "out"} or not {"track", "clip"} <= set(change):
        raise ValueError("Each of fades is {track, clip, in (beats), out (beats)}")
    if "in" not in change and "out" not in change:
        raise ValueError("A fade needs in or out, in beats")
    lengths = dict((key, _finite(change[key], "fade " + key, 0.0)) for key in ("in", "out") if key in change)
    track = live.track(change["track"])
    for clip in live.clip(track, change["clip"]):
        if clip["kind"] != "audio" or not clip["arranged"]:
            raise ValueError("Only an audio clip in the Arrangement has fades; %r on track %r is not one" % (clip["name"], track["name"]))
        if sum(lengths.values()) > clip["length"] + 1e-9:
            raise ValueError("The fades of %r are longer than the clip (%g beats)" % (clip["name"], clip["length"]))
        block = _child(live.lines, clip["line"], clip["end"], "Fades")
        if block is None:
            raise ValueError("Clip %r has no fades entry in this file" % clip["name"])
        end = _end(live.lines, block)
        for key, length, default in (("in", "FadeInLength", "IsDefaultFadeIn"), ("out", "FadeOutLength", "IsDefaultFadeOut")):
            if key in lengths:
                live.set_value(block, end, length, "%.9g" % lengths[key])
                live.set_value(block, end, default, "false")
    return "fades on '%s' (track '%s'): %s" % (change["clip"], track["name"],
                                              ", ".join("%s %g beats" % (key, lengths[key]) for key in ("in", "out") if key in lengths))


_KINDS = (("automation", _automate), ("sends", _send), ("follow_actions", _follow), ("fades", _fade))


def patch(text, changes):
    """The set's text with `changes` applied, and a line for each: {automation, sends, follow_actions, fades}.
    All of it or none: anything that cannot be written raises ValueError."""
    if not isinstance(changes, dict) or not changes:
        raise ValueError("There is nothing to change: give automation, sends, follow_actions or fades")
    if set(changes) - set(name for name, _ in _KINDS):
        raise ValueError("A patch holds automation, sends, follow_actions, fades and nothing else")
    live, done = _Set(text), []
    for name, apply in _KINDS:
        entries = changes.get(name, [])
        if not isinstance(entries, list):
            raise ValueError("%s must be a list" % name)
        for entry in entries:
            done.append(apply(live, entry))
    return live.text(), done


def read_file(path):
    try:
        if os.path.getsize(path) > MAX_BYTES:
            raise ValueError("%s is too large to read here" % path)
        with gzip.open(path, "rb") as handle:
            return handle.read(MAX_BYTES).decode("utf-8")
    except (OSError, EOFError, UnicodeDecodeError) as error:
        raise ValueError("%s cannot be read as a Live set: %s" % (path, error))


def patch_file(source, target, changes):
    """Write `target`, a copy of the set `source` with `changes` applied. The source is not changed."""
    if os.path.abspath(source) == os.path.abspath(target):
        raise ValueError("The patched set would be written over its own source; give it another name")
    if not str(target).lower().endswith(".als"):
        raise ValueError("The new set's name must end in .als")
    if os.path.exists(target):
        raise ValueError("%s is already there; a set is never written over" % target)
    text, done = patch(read_file(source), changes)
    partial = target + ".part"
    with gzip.open(partial, "wb") as handle:
        handle.write(text.encode("utf-8"))
    os.rename(partial, target)
    return {"written": target, "changes": done}
