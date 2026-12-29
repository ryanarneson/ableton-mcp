"""A Max for Live modulator of our own: an LFO or an envelope follower that
moves any one parameter of the set, also on another track, in a rack or in a
mixer.

The device file is generated here (an unfrozen .amxd is a short header and the
patcher as JSON) and holds its code in the patcher, so nothing lies beside it.
Live's parameters cannot hold text, so the target is given as numbers: which
track, which device along a path through at most two racks, which parameter.
The device turns them into a Live path when Map is switched on, and again each
time the set is loaded; a target that has moved to another place since must be
given again.

Tried in Live 12.4.1 (its bundled Max 9).
"""
import json
import os
import struct

DEVICE_NAME = "MCP Modulator"
FILE_NAME = DEVICE_NAME + ".amxd"
FOLDER = ("Presets", "Audio Effects", "Max Audio Effect")
BROWSER_PATH = "user_library/" + "/".join(FOLDER)

SHAPES = ("sine", "triangle", "saw_up", "saw_down", "square")
SOURCES = ("lfo", "envelope")
MIXER = {"volume": 1, "pan": 2, "send": 3}
SCOPES = {"track": 0, "return": 1, "master": 2}

# name: (key in the device's code, whole numbers only, low, high, initial, Live's unit style)
PARAMETERS = {
    "Map": ("map", True, 0, 1, 0, 0),
    "Target Scope": ("scope", True, 0, 2, 0, 0),
    "Target Track": ("track", True, 0, 999, 0, 0),
    "Target Kind": ("kind", True, 0, 3, 0, 0),
    "Target Device": ("a", True, -1, 999, -1, 0),
    "Target Chain": ("b", True, -1, 999, -1, 0),
    "Target Chain Device": ("c", True, -1, 999, -1, 0),
    "Target Inner Chain": ("d", True, -1, 999, -1, 0),
    "Target Inner Device": ("e", True, -1, 999, -1, 0),
    "Target Parameter": ("param", True, 0, 999, 0, 0),
    "Source": ("source", True, 0, 1, 0, 0),
    "Shape": ("shape", True, 0, 4, 0, 0),
    "Rate": ("rate", False, 0.01, 20.0, 1.0, 3),
    "Min": ("min", False, 0.0, 100.0, 0.0, 5),
    "Max": ("max", False, 0.0, 100.0, 100.0, 5),
    "Attack": ("attack", False, 0.1, 1000.0, 10.0, 2),
    "Release": ("release", False, 1.0, 5000.0, 200.0, 2),
    "Gain": ("gain", False, -24.0, 36.0, 0.0, 4),
}

_CODE = r'''
inlets = 1; outlets = 1;
var s = {scope: 0, track: 0, kind: 0, a: -1, b: -1, c: -1, d: -1, e: -1, param: 0, map: 0, min: 0, max: 100,
         rate: 1, shape: 0, source: 0, attack: 10, release: 200, gain: 0};
var TARGET = ["scope", "track", "kind", "a", "b", "c", "d", "e", "param", "map"];
var ready = false;
function init() { ready = true; signal(); target(); }
function p(key, value) {
    s[key] = value;
    if (TARGET.indexOf(key) >= 0) { if (ready) target(); } else signal();
}
function signal() {
    outlet(0, "rate", s.rate); outlet(0, "shape", s.shape + 1); outlet(0, "source", s.source + 1);
    outlet(0, "span", (s.max - s.min) / 100); outlet(0, "low", s.min / 100);
    outlet(0, "up", s.attack); outlet(0, "down", s.release); outlet(0, "gain", Math.pow(10, s.gain / 20));
}
function path() {
    var root = s.scope == 2 ? "live_set master_track" : (s.scope == 1 ? "live_set return_tracks " : "live_set tracks ") + s.track;
    if (s.kind == 1) return root + " mixer_device volume";
    if (s.kind == 2) return root + " mixer_device panning";
    if (s.kind == 3) return root + " mixer_device sends " + s.param;
    var where = root + " devices " + s.a;
    if (s.b >= 0 && s.c >= 0) where += " chains " + s.b + " devices " + s.c;
    if (s.b >= 0 && s.c >= 0 && s.d >= 0 && s.e >= 0) where += " chains " + s.d + " devices " + s.e;
    return where + " parameters " + s.param;
}
function target() {
    if (!s.map) { outlet(0, "id", 0); return; }
    var api = new LiveAPI(path());
    var id = Number(api.id);
    outlet(0, "id", id);
    if (!id) post("ableton-mcp modulator: nothing at " + path() + "\n");
}
'''

_SIGNAL = ["signal"]


class _Patch(object):
    def __init__(self):
        self.boxes, self.lines = [], []

    def box(self, ident, maxclass, inlets, outlets, x, y, **more):
        box = {"id": ident, "maxclass": maxclass, "numinlets": inlets, "numoutlets": outlets, "patching_rect": [float(x), float(y), 110.0, 20.0]}
        if outlets and "outlettype" not in more:
            box["outlettype"] = [""] * outlets
        box.update(more)
        self.boxes.append({"box": box})
        return ident

    def obj(self, ident, text, inlets, outlets, x, y, types=None, **more):
        if types:
            more["outlettype"] = types
        return self.box(ident, "newobj", inlets, outlets, x, y, text=text, **more)

    def wire(self, *cords):
        for source, outlet, target, inlet in cords:
            self.lines.append({"patchline": {"source": [source, outlet], "destination": [target, inlet]}})


def _patcher():
    p = _Patch()
    # Sound goes through untouched; the envelope follower listens to it.
    p.obj("obj-1", "plugin~", 2, 2, 20, 20, _SIGNAL * 2)
    p.obj("obj-2", "plugout~", 2, 2, 20, 700, _SIGNAL * 2)
    p.wire(("obj-1", 0, "obj-2", 0), ("obj-1", 1, "obj-2", 1))
    # The code may ask Live for the target only once the device says it is loaded.
    p.obj("obj-3", "live.thisdevice", 1, 3, 200, 20, ["bang", "int", "int"])
    p.obj("obj-4", "t init", 1, 1, 200, 50, ["init"])
    p.box("obj-10", "v8.codebox", 1, 1, 200, 120, code=_CODE.strip().replace("\n", "\r\n"), filename="none", fontface=0, fontname="Menlo",
          fontsize=12.0, saved_object_attributes={"parameter_enable": 0})
    p.obj("obj-11", "route id rate shape source span low up down gain", 1, 10, 200, 340)
    p.obj("obj-12", "prepend id", 1, 1, 200, 370)
    p.obj("obj-13", "live.remote~ @normalized 1", 2, 1, 200, 700, saved_object_attributes={"_persistence": 0, "normalized": 1, "smoothing": 1.0})
    p.wire(("obj-3", 0, "obj-4", 0), ("obj-4", 0, "obj-10", 0), ("obj-10", 0, "obj-11", 0), ("obj-11", 0, "obj-12", 0), ("obj-12", 0, "obj-13", 1))
    # The LFO: one ramp, five shapes made from it, each running 0 to 1.
    p.obj("obj-14", "phasor~ 1.", 2, 1, 320, 400, _SIGNAL)
    p.obj("obj-15", "cycle~ 0", 2, 1, 320, 440, _SIGNAL)
    p.obj("obj-16", "*~ 0.5", 2, 1, 320, 470, _SIGNAL)
    p.obj("obj-17", "+~ 0.5", 2, 1, 320, 500, _SIGNAL)
    p.obj("obj-18", "triangle~ 0.5", 2, 1, 440, 440, _SIGNAL)
    p.obj("obj-19", "*~ 0.5", 2, 1, 440, 470, _SIGNAL)
    p.obj("obj-21", "+~ 0.5", 2, 1, 440, 500, _SIGNAL)
    p.obj("obj-22", "!-~ 1.", 2, 1, 560, 440, _SIGNAL)
    p.obj("obj-23", "<~ 0.5", 2, 1, 680, 440, _SIGNAL)
    p.obj("obj-20", "selector~ 5 1", 6, 1, 320, 540, _SIGNAL)
    p.wire(("obj-11", 1, "obj-14", 0), ("obj-11", 2, "obj-20", 0),
           ("obj-14", 0, "obj-15", 1), ("obj-15", 0, "obj-16", 0), ("obj-16", 0, "obj-17", 0), ("obj-17", 0, "obj-20", 1),
           ("obj-14", 0, "obj-18", 0), ("obj-18", 0, "obj-19", 0), ("obj-19", 0, "obj-21", 0), ("obj-21", 0, "obj-20", 2),
           ("obj-14", 0, "obj-20", 3), ("obj-14", 0, "obj-22", 0), ("obj-22", 0, "obj-20", 4),
           ("obj-14", 0, "obj-23", 0), ("obj-23", 0, "obj-20", 5))
    # The envelope follower: the track's own sound, rectified, with a gain, an attack and a release.
    p.obj("obj-39", "+~", 2, 1, 20, 400, _SIGNAL)
    p.obj("obj-38", "abs~", 1, 1, 20, 430, _SIGNAL)
    p.obj("obj-40", "*~ 1.", 2, 1, 20, 460, _SIGNAL)
    p.obj("obj-42", "mstosamps~", 1, 2, 100, 400, ["signal", ""])
    p.obj("obj-43", "mstosamps~", 1, 2, 180, 400, ["signal", ""])
    p.obj("obj-41", "slide~ 480 9600", 3, 1, 20, 490, _SIGNAL)
    p.obj("obj-44", "clip~ 0. 1.", 3, 1, 20, 520, _SIGNAL)
    p.wire(("obj-1", 0, "obj-39", 0), ("obj-1", 1, "obj-39", 1), ("obj-39", 0, "obj-38", 0), ("obj-38", 0, "obj-40", 0),
           ("obj-11", 8, "obj-40", 1), ("obj-40", 0, "obj-41", 0), ("obj-11", 6, "obj-42", 0), ("obj-11", 7, "obj-43", 0),
           ("obj-42", 1, "obj-41", 1), ("obj-43", 1, "obj-41", 2), ("obj-41", 0, "obj-44", 0))
    # Whichever source is chosen, fitted between Min and Max, goes to the parameter as a share of its range.
    p.obj("obj-30", "selector~ 2 1", 3, 1, 200, 580, _SIGNAL)
    p.obj("obj-31", "*~ 1.", 2, 1, 200, 620, _SIGNAL)
    p.obj("obj-32", "+~ 0.", 2, 1, 200, 650, _SIGNAL)
    p.wire(("obj-11", 3, "obj-30", 0), ("obj-20", 0, "obj-30", 1), ("obj-44", 0, "obj-30", 2), ("obj-11", 4, "obj-31", 1),
           ("obj-11", 5, "obj-32", 1), ("obj-30", 0, "obj-31", 0), ("obj-31", 0, "obj-32", 0), ("obj-32", 0, "obj-13", 0))
    p.box("obj-90", "live.comment", 1, 0, 800, 0, presentation=1, presentation_rect=[4.0, 2.0, 240.0, 18.0],
          text="ableton-mcp Modulator (set by the MCP)", textjustification=0)
    listed = {}
    for number, (name, (key, whole, low, high, initial, unit)) in enumerate(PARAMETERS.items()):
        column, row = divmod(number, 8)
        x, y = 4.0 + column * 124.0, 22.0 + row * 18.0
        p.box("obj-%d" % (300 + number), "live.comment", 1, 0, 800, 30 + number * 30, presentation=1, presentation_rect=[x, y, 78.0, 18.0],
              text=name.replace("Target ", ""), textjustification=0)
        ident = p.box("obj-%d" % (100 + number), "live.numbox", 1, 2, 900, 30 + number * 30, outlettype=["", "float"], parameter_enable=1,
                      presentation=1, presentation_rect=[x + 76.0, y + 1.0, 44.0, 15.0], varname=name,
                      saved_attribute_attributes={"valueof": {
                          "parameter_initial": [initial], "parameter_initial_enable": 1, "parameter_longname": name, "parameter_shortname": name,
                          "parameter_mmin": float(low), "parameter_mmax": float(high), "parameter_modmode": 0,
                          "parameter_type": 1 if whole else 0, "parameter_unitstyle": unit}})
        sender = p.obj("obj-%d" % (200 + number), "prepend p %s" % key, 1, 1, 960, 30 + number * 30)
        p.wire((ident, 0, sender, 0), (sender, 0, "obj-10", 0))
        listed[ident] = [name, name, 0]
    listed["parameterbanks"] = {"0": {"index": 0, "name": "", "parameters": ["-"] * 8}}
    listed["inherited_shortname"] = 1
    return {
        "fileversion": 1, "appversion": {"major": 9, "minor": 0, "revision": 5, "architecture": "x64", "modernui": 1}, "classnamespace": "box",
        "rect": [100.0, 100.0, 1100.0, 800.0], "openrect": [0.0, 0.0, 0.0, 169.0], "bglocked": 0, "openinpresentation": 1,
        "default_fontsize": 10.0, "default_fontface": 0, "default_fontname": "Arial Bold", "gridonopen": 1, "gridsize": [8.0, 8.0],
        "gridsnaponopen": 1, "objectsnaponopen": 1, "statusbarvisible": 2, "toolbarvisible": 1, "lefttoolbarpinned": 0, "toptoolbarpinned": 0,
        "righttoolbarpinned": 0, "bottomtoolbarpinned": 0, "toolbars_unpinned_last_save": 0, "tallnewobj": 0, "boxanimatetime": 500,
        "enablehscroll": 1, "enablevscroll": 1, "devicewidth": 0.0, "description": "", "digest": "", "tags": "", "style": "",
        "subpatcher_template": "", "boxes": p.boxes, "lines": p.lines, "parameters": listed, "dependency_cache": [], "latency": 0,
        "project": {"version": 1, "creationdate": 3590052493, "modificationdate": 3590052493, "viewrect": [0.0, 0.0, 300.0, 500.0],
                    "autoorganize": 1, "hideprojectwindow": 1, "showdependencies": 1, "autolocalize": 0, "contents": {"patchers": {}},
                    "layout": {}, "searchpath": {}, "detailsvisible": 0, "amxdtype": struct.unpack(">I", b"aaaa")[0], "readonly": 0,
                    "devpathtype": 0, "devpath": ".", "sortmode": 0, "viewmode": 0},
        "autosave": 0}


def build():
    """The device file's bytes."""
    text = json.dumps({"patcher": _patcher()}, indent="\t").encode("utf-8") + b"\n\x00"
    return (b"ampf" + struct.pack("<I", 4) + b"aaaa" + b"meta" + struct.pack("<I", 4) + struct.pack("<I", 0)
            + b"ptch" + struct.pack("<I", len(text)) + text)


def install(user_library):
    """Write the device into a User Library, where Live's browser lists it. An unchanged file is left."""
    folder = os.path.join(user_library, *FOLDER)
    path, data = os.path.join(folder, FILE_NAME), build()
    status = "installed"
    if os.path.exists(path):
        with open(path, "rb") as handle:
            if handle.read() == data:
                return {"path": path, "status": "unchanged"}
        status = "updated"
    os.makedirs(folder, exist_ok=True)
    with open(path + ".part", "wb") as handle:
        handle.write(data)
    os.replace(path + ".part", path)
    return {"path": path, "status": status}


def _index(value, label):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 999:
        raise ValueError("%s must be a whole number from 0 to 999" % label)
    return value


def target_fields(target):
    """The device's Target numbers for {track_type, track_index, device_path, parameter_index}, or for a mixer
    control {track_type, track_index, mixer: volume | pan | send, send_index}."""
    if not isinstance(target, dict) or target.get("track_type") not in SCOPES:
        raise ValueError("A target's track_type must be track, return or master")
    fields = dict((name, held[4]) for name, held in PARAMETERS.items() if name.startswith("Target "))
    fields["Target Scope"] = SCOPES[target["track_type"]]
    fields["Target Track"] = 0 if target["track_type"] == "master" else _index(target.get("track_index"), "track_index")
    if "mixer" in target:
        if target["mixer"] not in MIXER:
            raise ValueError("mixer must be volume, pan or send")
        fields["Target Kind"] = MIXER[target["mixer"]]
        if target["mixer"] == "send":
            if "send_index" not in target:
                raise ValueError("A send needs send_index: 0 for send A")
            fields["Target Parameter"] = _index(target["send_index"], "send_index")
        return fields
    path = target.get("device_path")
    if not isinstance(path, list) or len(path) % 2 != 1:
        raise ValueError("device_path must be [device], [device, chain, device] or [device, chain, device, chain, device]")
    if len(path) > 5:
        raise ValueError("The device reaches a parameter at most two racks deep")
    if "parameter_index" not in target:
        raise ValueError("A device's parameter needs parameter_index")
    names = ("Target Device", "Target Chain", "Target Chain Device", "Target Inner Chain", "Target Inner Device")
    for name, value in zip(names, path):
        fields[name] = _index(value, "device_path")
    fields["Target Parameter"] = _index(target["parameter_index"], "parameter_index")
    return fields


def setting_fields(settings):
    """The device's parameter values for {source, shape, rate, min, max, attack, release, gain}, each optional."""
    words = {"source": ("Source", SOURCES), "shape": ("Shape", SHAPES)}
    numbers = {"rate": "Rate", "min": "Min", "max": "Max", "attack": "Attack", "release": "Release", "gain": "Gain"}
    fields = {}
    for key, value in settings.items():
        if key in words:
            name, choices = words[key]
            if value not in choices:
                raise ValueError("%s must be one of: %s" % (key, ", ".join(choices)))
            fields[name] = choices.index(value)
        elif key in numbers:
            _, _, low, high, _, _ = PARAMETERS[numbers[key]]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
                raise ValueError("%s must be a number from %g to %g" % (key, low, high))
            fields[numbers[key]] = value
        else:
            raise ValueError("%s is not a setting of the modulator; it has: %s" % (key, ", ".join(sorted(list(words) + list(numbers)))))
    return fields


def _target_device(send, address, path):
    """The device at a path on a track, with its parameters, as Live lists it."""
    if not isinstance(path, list) or len(path) not in (1, 3, 5):
        raise ValueError("device_path must be [device], [device, chain, device] or [device, chain, device, chain, device]")
    try:
        if len(path) == 1:
            listed = send("get_device_chain", dict(address)).get("devices", [])
            return [device for device in listed if device["device_path"] == path][0]
        rack = send("get_rack", dict(address, device_path=path[:-2]))
        return rack["chains"][path[-2]]["devices"][path[-1]]
    except (IndexError, KeyError):
        raise ValueError("There is no device at %r on that track" % (path,))


def modulate(send, track_index, target, settings=None, name=DEVICE_NAME, map=True, track_type="track", sleep=None):
    """Put the modulator named `name` on a track (loading it if it is not there) and point it at `target`:
    {track_index, track_type?, device_path, parameter: its name} or {track_index, track_type?, mixer, send_index?}.
    `send(command, params)` talks to Live. Returns what was done."""
    import time
    sleep = time.sleep if sleep is None else sleep
    fields = setting_fields(settings or {})
    target = dict(target)
    target.setdefault("track_type", "track")
    there = {"track_type": target["track_type"]}
    if target["track_type"] != "master":
        there["track_index"] = target.get("track_index")
    address = {"track_index": track_index, "track_type": track_type}
    watched = None
    if "mixer" not in target:
        if not isinstance(target.get("parameter"), str):
            raise ValueError("A device target needs parameter: the parameter's name")
        found = _target_device(send, there, target.get("device_path"))
        named = [parameter for parameter in found.get("parameters", []) if parameter["name"] == target["parameter"]]
        if len(named) != 1:
            raise ValueError("%s has %s parameter %r; it has: %s" % (found.get("name"), "no" if not named else "more than one", target["parameter"],
                                                                     ", ".join(p["name"] for p in found.get("parameters", [])[1:])))
        watched = (found["device_path"], named[0]["parameter_index"])
        target = {"track_type": target["track_type"], "track_index": target.get("track_index"), "device_path": found["device_path"],
                  "parameter_index": named[0]["parameter_index"]}
    fields.update(target_fields(target))

    def mine():
        chain = send("get_device_chain", dict(address))
        return chain, [device for device in chain.get("devices", []) if device.get("name") == name and device.get("class_name", "").startswith("MxDevice")]
    chain, devices = mine()
    loaded = False
    if not devices:
        listed = send("get_browser_items_at_path", {"path": BROWSER_PATH}).get("items", [])
        uri = [item["uri"] for item in listed if item.get("name") in (DEVICE_NAME, FILE_NAME)]     # Live lists it without the .amxd
        if not uri:
            raise RuntimeError("Live's browser does not list %s in the User Library. On the machine Live runs on, run "
                               "ableton-mcp-install-script, which puts it there; a browser that was open may need a moment" % FILE_NAME)
        before = set(device["target_id"] for device in chain.get("devices", []))
        send("load_browser_item", dict(address, item_uri=uri[0]))
        fresh = [device for device in send("get_device_chain", dict(address)).get("devices", []) if device["target_id"] not in before]
        if len(fresh) != 1:
            raise RuntimeError("The modulator was sent to Live but %d new devices appeared on the track" % len(fresh))
        if fresh[0].get("name") != name:
            send("edit_device", dict(address, target_id=chain.get("target_id"), action="rename", name=name,
                                     device_path=fresh[0]["device_path"], device_id=fresh[0]["target_id"]))
        chain, devices = mine()
        loaded = True
    if len(devices) != 1:
        raise RuntimeError("There are %d devices named %r on that track; give each modulator its own name" % (len(devices), name))
    device = devices[0]
    if watched is not None and there.get("track_index") == track_index and target["track_type"] == track_type and watched[0] == device["device_path"]:
        raise ValueError("A modulator cannot be pointed at itself")
    held = dict((parameter["name"], parameter) for parameter in device.get("parameters", []))
    missing = [key for key in PARAMETERS if key not in held]
    if missing:
        raise RuntimeError("The device named %r is not this version's modulator (no %s); run ableton-mcp-install-script and load it again"
                           % (name, ", ".join(missing[:3])))

    def put(key, value):
        if held[key]["value"] != value:
            send("set_device_parameter_value", dict(address, target_id=chain.get("target_id"), device_path=device["device_path"],
                                                    device_id=device["target_id"], parameter_index=held[key]["parameter_index"],
                                                    parameter_id=held[key].get("parameter_id"), value=value))
            held[key]["value"] = value
    put("Map", 0)                                   # a half-set target would take hold of the wrong parameter
    for key, value in fields.items():
        put(key, value)
    verified = None
    if map:
        put("Map", 1)
        if watched is not None:
            verified = False
            for _ in range(10):
                now = _target_device(send, there, watched[0])
                if not [p for p in now["parameters"] if p["parameter_index"] == watched[1]][0].get("is_enabled", True):
                    verified = True
                    break
                sleep(0.2)
            if not verified:
                put("Map", 0)
                raise RuntimeError("Live did not take the parameter under the modulator's control within 2 seconds; Map is off again. "
                                   "Max's window (right-click the device title, Open Max Window) says why")
    return {"track_index": track_index, "track_type": track_type, "device": name, "device_path": device["device_path"], "loaded": loaded,
            "mapped": bool(map), "verified": verified, "target": target,
            "settings": dict((key, held[key]["value"]) for key in PARAMETERS if not key.startswith("Target ") and key != "Map")}
