"""A small Live set that answers the commands the session builder sends, the
way the Remote Script does. Not collected by pytest (no test_ prefix).

Levels are kept simple so tests can do the sums: a fader at value v reads
v * 100 - 85 dB (0.85 is 0 dB), a send reads v * 60 - 60 dB, and a device
parameter marked dB holds its dB figure directly."""
import copy
import re

NATIVE_DEVICES = {
    "Utility": {"parameters": [("Device On", 1.0, 0, 1, None), ("Gain", 0.0, -35, 35, "dB"), ("Mute", 0.0, 0, 1, None)]},
    "Compressor": {"parameters": [("Device On", 1.0, 0, 1, None), ("Threshold", 0.0, -70, 6, "dB"), ("S/C On", 0.0, 0, 1, None)],
                   "routing": True},
    "Roar": {"parameters": [("Device On", 1.0, 0, 1, None)],
             "properties": {"routing_mode_index": 0, "env_listen": False},
             "options": {"routing_mode_index": ["Single", "Serial", "Parallel"]}},
    "Simpler": {"parameters": [("Device On", 1.0, 0, 1, None)]},
}
PLUGIN_PARAMETERS = [("Device On", 1.0, 0, 1, None), ("Macro 1", 0.0, 0, 1, None)]


def _number(text, unit):
    match = re.fullmatch(r"\s*(-inf|[-+]?\d*\.?\d+)\s*%s\s*" % unit, text, re.I)
    if not match:
        raise RuntimeError("Unsupported or ambiguous display unit")
    return float(match.group(1))


class FakeSet:
    def __init__(self):
        self.tempo, self.playing, self.playhead = 96.0, False, 8.0
        self.tracks, self.returns, self.locators = [], [], []
        self.master = self._track("Main", "master")
        self.plugins = {"Vital": "query:Plugins#Vital"}
        self.default_names = {}        # a user's default preset can give a new device another name
        self.sources = {}              # track name -> the peak in dBFS its sound has before any gain device
        self.gain_effect = {}          # track name -> how much of a gain change reaches the meter (1 = all of it)
        self.watched, self.measured_while_playing = None, False
        self.plugin_device_names = {}  # a plugin's device can be called something other than its browser entry
        self.sent, self.fail_on, self._next = [], {}, 0
        # Rack presets in the User Library: relative path -> {kind, macros, variations}.
        self.rack_files = {}
        self.preset_files = {}         # device presets (.adv): relative path -> {kind, device, files: [{slot, file}]}
        self.macro_spans = {}          # macro name -> (low, high, unit): what its display reads at 0 and at 127
        self.browser_lag = 0           # how many times the browser is read before a new file is listed

    # ── building blocks ──────────────────────────────────────────────────────
    def _id(self):
        self._next += 1
        return "id%d" % self._next

    def _track(self, name, kind):
        return {"id": self._id() if hasattr(self, "_next") else "id0", "name": name, "kind": kind, "color_index": 0,
                "volume": 0.85, "panning": 0.0, "mute": False, "sends": [0.0] * len(getattr(self, "returns", [])),
                "input": "Ext. In", "output": "Main", "monitoring": "auto", "devices": [], "automation": {}, "clips": [], "group": None}

    def _device(self, name, class_name, parameters, extra=None):
        extra = extra or {}
        return {"id": self._id(), "name": name, "class_name": class_name,
                "parameters": [{"id": self._id(), "name": n, "value": v, "min": lo, "max": hi, "unit": unit}
                               for n, v, lo, hi, unit in parameters],
                "properties": dict(extra.get("properties", {})), "options": copy.deepcopy(extra.get("options", {})),
                "routing": {"type": "No Input", "channel": ""} if extra.get("routing") else None}

    def add_track(self, name, kind="midi", **fields):
        track = self._track(name, kind)
        track.update(fields)
        self.tracks.append(track)
        return track

    def add_group(self, name, inner):
        """A group track holding one MIDI track, as a template's seed group does."""
        group = self.add_track(name, "group")
        self.add_track(inner, "midi", group=group["id"])
        return group

    def add_return(self, name):
        track = self._track("%s-%s" % ("ABCDEFGHIJKL"[len(self.returns)], name), "return")      # Live adds the letter
        self.returns.append(track)
        for other in self.tracks:
            other["sends"].append(0.0)
        return track

    def add_device(self, track, kind, name=None):
        device = self._device(name or kind, kind, NATIVE_DEVICES[kind]["parameters"], NATIVE_DEVICES[kind])
        track["devices"].append(device)
        return device

    def named(self, name):
        return next(track for track in self.tracks + self.returns if track["name"] == name)

    def commands(self, *names):
        return [(command, params) for command, params in self.sent if not names or command in names]

    def writes(self):
        return [command for command, params in self.sent if command != "batch" and not command.startswith(("get_", "find_"))
                and not (command in ("rack_preset", "device_preset") and params.get("action") == "read")]

    # ── answering ────────────────────────────────────────────────────────────
    def _list(self, params):
        kind = params.get("track_type", "track")
        return [self.master] if kind == "master" else self.returns if kind == "return" else self.tracks

    def _at(self, params, writing=False):
        track = self._list(params)[params.get("track_index", 0)]
        if writing and params.get("target_id") != track["id"]:
            raise RuntimeError("Target identity changed; read the target again")
        return track

    def _device_at(self, params, writing=False):
        track = self._at(params, writing)
        device = track["devices"][params["device_path"][0]]
        if writing and params.get("device_id") != device["id"]:
            raise RuntimeError("Target identity changed; read the target again")
        return track, device

    @staticmethod
    def _display(parameter):
        return "%.1f dB" % parameter["value"] if parameter["unit"] == "dB" else "%g" % parameter["value"]

    def _mixer(self, track, kind, index):
        value = track["volume"]
        out = {"name": track["name"], "target_id": track["id"], "track_type": kind, "track_index": index,
               "volume": dict({"value": value, "db": None if value == 0 else round(value * 100 - 85, 3), "silence": value == 0,
                               "display": "-inf dB" if value == 0 else "%.1f dB" % (value * 100 - 85)},
                              **self._mark(track, ("volume", None))),
               "panning": dict({"value": track["panning"]}, **self._mark(track, ("panning", None))), "sends": []}
        if kind != "master":
            out["mute"] = track["mute"]
            out["sends"] = [dict({"send_index": i, "value": v, "db": None if v == 0 else round(v * 60 - 60, 3), "silence": v == 0},
                                 **self._mark(track, ("send", i))) for i, v in enumerate(track["sends"])]
        return out

    @staticmethod
    def _mark(track, key):
        return {"automation": "playing"} if key in track["automation"] else {}

    @staticmethod
    def _fixed(track, key):
        assert key not in track["automation"], "a fixed value was written to an automated parameter %r: Live would switch its automation off" % (key,)

    def _device_record(self, device, index, track=None):
        return {"name": device["name"], "class_name": device["class_name"], "target_id": device["id"], "device_path": [index],
                "parameters": [dict({"parameter_index": i, "name": p["name"], "value": p["value"], "min": p["min"], "max": p["max"],
                                     "display": self._display(p), "parameter_id": p["id"],
                                     "is_enabled": not self._modulated(track, index, i)},
                                    **(self._mark(track, ("device", index, i)) if track else {}))
                               for i, p in enumerate(device["parameters"])]}

    def _modulated(self, track, device_index, parameter_index):
        """Whether one of our modulators, switched on, points at this parameter, as the real device would take it over."""
        for kind, tracks in enumerate((self.tracks, self.returns, [self.master])):
            if track is None or not any(found is track for found in tracks):
                continue
            place = [found is track for found in tracks].index(True)
            for host in self.tracks + self.returns:
                for device in host["devices"]:
                    held = dict((p["name"], p["value"]) for p in device["parameters"])
                    if device["class_name"] == "MxDeviceAudioEffect" and held.get("Map") == 1 and held.get("Target Kind") == 0 \
                            and (held["Target Scope"], held["Target Track"], held["Target Device"], held["Target Chain"],
                                 held["Target Parameter"]) == (kind, place, device_index, -1, parameter_index):
                        return True
        return False

    def _routing(self, device):
        switch = next((p for p in device["parameters"] if p["name"] == "S/C On"), None)
        names = [t["name"] for t in self.tracks] + ["No Input"]
        return {"input_type": device["routing"]["type"], "input_channel": device["routing"]["channel"],
                "available_input_types": names, "available_input_channels": ["Post FX", "Pre FX"],
                "sidechain_on": None if switch is None else bool(switch["value"])}

    def _properties(self, device, index):
        items = []
        if "variations" in device:
            items.append({"name": "variation_count", "value": len(device["variations"]), "type": "integer"})
        for name, value in sorted(device["properties"].items()):
            item = {"name": name, "value": value, "type": "boolean" if isinstance(value, bool) else "integer"}
            if name in device["options"]:
                item.update(options=device["options"][name], option=device["options"][name][value])
            items.append(item)
        return {"device_path": [index], "properties": items}

    def __call__(self, command, params=None):
        params = dict(params or {})
        self.sent.append((command, params))
        if command == "batch":
            return self._batch(params["operations"])
        return self._run(command, params)

    def _run(self, command, params):
        if command in self.fail_on:
            raise RuntimeError(self.fail_on[command])
        return getattr(self, "_do_" + command)(params)

    def _batch(self, operations):
        assert 1 <= len(operations) <= 32, "a batch holds 1 to 32 commands"
        results = []
        for index, item in enumerate(operations):
            assert set(item) == {"command", "params"}
            params = {}
            for key, value in item["params"].items():
                if isinstance(value, dict) and set(value) == {"from", "field"}:
                    assert 0 <= value["from"] < index, "a reference names an earlier item of the same batch"
                    value = results[value["from"]]["result"][value["field"]]
                params[key] = value
            self.sent.append((item["command"], params))
            try:
                results.append({"index": index, "command": item["command"], "status": "ok",
                                "result": self._run(item["command"], dict(params))})
            except Exception as error:
                results.append({"index": index, "command": item["command"], "status": "error",
                                "error": {"code": "command_failed", "message": str(error), "details": {}}})
                results += [{"index": later, "command": operations[later]["command"], "status": "skipped"}
                            for later in range(index + 1, len(operations))]
                break
        done = sum(1 for item in results if item["status"] == "ok")
        return {"ok": done == len(operations), "completed": done, "results": results,
                "failed_index": next((item["index"] for item in results if item["status"] == "error"), None)}

    def batches(self):
        return [params["operations"] for command, params in self.sent if command == "batch"]

    def _do_get_session_info(self, params):
        return {"tempo": self.tempo, "track_count": len(self.tracks), "return_track_count": len(self.returns)}

    def _do_record_arrangement(self, params):
        """The master's loudness is what the set gives (master_lufs) plus whatever its Level device adds."""
        takes = self.__dict__.setdefault("takes", {})
        if params["action"] == "start":
            self.recording, self.playing = (self._at(params, True), params["start"], params["length"]), True
            return {"recording": True, "track_index": params["track_index"], "from_beat": params["start"]}
        track, start, length = self.recording
        self.playing = False
        gain = sum(device["parameters"][1]["value"] for device in self.master["devices"] if device["name"] == "Level")
        gain *= getattr(self, "master_follows", 1.0)
        lufs, peak = getattr(self, "master_lufs", -20.0), getattr(self, "master_peak", -6.0)
        drift = getattr(self, "master_drift", [])
        if lufs is not None and len(takes) < len(drift):
            lufs += drift[len(takes)]
        path = "C:\\Set\\Samples\\Processed\\Crop\\take %d.wav" % (len(takes) + 1)
        takes[path] = {"duration_s": length, "loudness": {"integrated_lufs": None if lufs is None else lufs + gain,
                                                          "true_peak_dbtp": None if lufs is None else peak + gain}}
        keep = params.get("keep", True)
        if keep:
            track["clips"].append({"id": self._id(), "name": "take", "start_time": start, "end_time": start + length, "notes": []})
        return {"track_index": self.tracks.index(track), "clip_index": 0, "file_path": path, "cropped": True, "kept": keep,
                "start_time": start, "end_time": start + length}

    def _do_get_transport(self, params):
        return {"tempo": self.tempo, "is_playing": self.playing, "current_song_time": self.playhead}

    def _do_set_current_song_time(self, params):
        self.playhead = float(params["time"])
        return {"current_song_time": self.playhead}

    def _do_start_playback(self, params):
        self.playing = True
        return {"is_playing": True}

    def _do_stop_playback(self, params):
        self.measured_while_playing = self.playing
        self.playing = False
        return {"is_playing": False}

    def peak(self, track):
        """What the track's meter shows while playing: its sound plus its gain devices."""
        source = self.sources.get(track["name"].split("-", 1)[-1] if track["kind"] == "return" else track["name"])
        if source is None:
            return None
        gain = sum(p["value"] for d in track["devices"] for p in d["parameters"] if p["unit"] == "dB" and p["name"] in ("Gain", "Output"))
        level = source + gain * self.gain_effect.get(track["name"], 1.0)
        return None if level < -70 else round(min(level, 6.0), 2)

    def _do_watch_meters(self, params):
        if params["action"] == "start":
            self.watched = [self._at(item) for item in params["tracks"]] if "tracks" in params else self.tracks + self.returns
            self.heard = {}
            return {"watching": len(self.watched), "floor_db": -70.0}
        assert self.watched is not None, "No meter watch is running"
        rows = []
        for track in self.watched:
            kind = "return" if track in self.returns else "track"
            level = self.peak(track) if self.measured_while_playing else None
            rows.append({"name": track["name"], "target_id": track["id"], "track_type": kind,
                         "track_index": (self.returns if kind == "return" else self.tracks).index(track),
                         "left_db": level, "right_db": level, "peak_db": level, "below_floor": level is None})
        self.watched = None
        return {"seconds": 1.0, "floor_db": -70.0, "ceiling_db": 6.0, "tracks": rows}

    def _do_set_song_settings(self, params):
        self.tempo = params["tempo"]
        return {"tempo": self.tempo}

    def _do_get_structure(self, params):
        def rows(tracks, kind):
            return [{"name": t["name"], "target_id": t["id"], "track_index": i, "track_type": kind,
                     "kind": t["kind"], "color_index": t["color_index"]} for i, t in enumerate(tracks)]
        listed = rows(self.tracks, "track")
        if getattr(self, "reports_groups", True):
            ids = [track["id"] for track in self.tracks]
            for row, track in zip(listed, self.tracks):
                row["group_index"] = None if track["group"] is None else ids.index(track["group"])
        return {"tracks": listed, "returns": rows(self.returns, "return"), "scenes": [], "truncated": False}

    def _do_edit_structure(self, params):
        if params["action"] == "duplicate_track":
            # As Live does: a group is copied with its tracks, and the copies go after the last of them.
            source = self._at(params, True)
            index = self.tracks.index(source)
            members = [track for track in self.tracks if track["group"] == source["id"]]
            twin = copy.deepcopy(source)
            twin.update(id=self._id(), name=params.get("name", source["name"]))
            copies = [twin]
            for member in members:
                inner = copy.deepcopy(member)
                inner.update(id=self._id(), group=twin["id"])
                copies.append(inner)
            end = index + 1 + len(members)
            self.tracks[end:end] = copies
            return {"track_index": end, "target_id": twin["id"], "name": twin["name"], "kind": "group", "tracks_inside": len(members)}
        assert params["action"] == "create_track"
        if "index" in params:
            # A track created where a track of a group stands joins that group.
            at = params["index"]
            assert 0 <= at < len(self.tracks)
            track = self._track(params["name"], params["kind"])
            track["group"] = self.tracks[at]["group"]
            self.tracks.insert(at, track)
            return {"track_index": at, "track_type": "track", "target_id": track["id"], "name": track["name"],
                    "group_index": None if track["group"] is None else [t["id"] for t in self.tracks].index(track["group"])}
        if params["kind"] == "return":
            track = self.add_return(params["name"])
            return {"track_index": len(self.returns) - 1, "track_type": "return", "target_id": track["id"], "name": track["name"]}
        track = self.add_track(params["name"], params["kind"])
        return {"track_index": len(self.tracks) - 1, "track_type": "track", "target_id": track["id"], "name": track["name"]}

    def _do_get_mixer_state(self, params):
        return self._mixer(self._at(params), params.get("track_type", "track"), params.get("track_index", 0))

    def _do_set_track_mixer(self, params):
        track = self._at(params, True)
        for key in ("volume", "volume_db", "panning"):
            if key in params: self._fixed(track, (key[:6] if key != "panning" else key, None))
        for key in params.get("sends", {}):
            self._fixed(track, ("send", int(key)))
        if "volume" in params: track["volume"] = params["volume"]
        if "volume_db" in params:
            track["volume"] = 0.0 if params["volume_db"] == "silence" else (params["volume_db"] + 85) / 100.0
        for key in ("panning", "mute"):
            if key in params: track[key] = params[key]
        for key, value in params.get("sends", {}).items():
            if isinstance(value, str):
                level = _number(value, "dB")
                value = 0.0 if level == float("-inf") else (level + 60) / 60.0
            track["sends"][int(key)] = value
        return self._do_get_mixer_state(params)

    def _do_set_track_color(self, params):
        self._at(params, True)["color_index"] = params["color_index"]
        return {"color_index": params["color_index"]}

    def _do_get_track_routing(self, params):
        track = self._at(params)
        return {"input_type": track["input"], "output_type": track["output"], "monitoring": track["monitoring"],
                "available_output_type": ["Main", "Sends Only"] + [t["name"] for t in self.tracks if t is not track]}

    def _do_set_track_routing(self, params):
        track = self._at(params, True)
        if "output_type" in params:
            if params["output_type"] not in self._do_get_track_routing(params)["available_output_type"]:
                raise RuntimeError("Routing choice is missing or ambiguous; use the current available list")
            track["output"] = params["output_type"]
        if "input_type" in params: track["input"] = params["input_type"]
        if "monitoring" in params: track["monitoring"] = params["monitoring"]
        return self._do_get_track_routing(params)

    def _do_get_device_chain(self, params):
        track = self._at(params)
        return {"name": track["name"], "target_id": track["id"],
                "devices": [self._device_record(d, i, track) for i, d in enumerate(track["devices"])]}

    def _do_edit_device(self, params):
        if params["action"] == "insert":
            track = self._at(params, True)
            if params["device_name"] not in NATIVE_DEVICES:
                raise RuntimeError("Device %s not found." % params["device_name"])
            device = self.add_device(track, params["device_name"],
                                     self.default_names.get(params["device_name"], params["device_name"]))
            return self._device_record(device, len(track["devices"]) - 1)
        track, device = self._device_at(params, True)
        if device["class_name"] == "PluginDevice":
            raise RuntimeError("Readback mismatch for name")       # Live keeps a plugin device's own name
        device["name"] = params["name"]
        return self._device_record(device, params["device_path"][0])

    def _do_find_plugins(self, params):
        found = [{"name": name, "found": name in self.plugins,
                  "matches": [{"name": name, "path": "plugins/VST3/" + name, "uri": self.plugins[name]}] if name in self.plugins else []}
                 for name in params["names"]]
        return {"plugins": found, "missing": [p["name"] for p in found if not p["found"]], "complete": True}

    def _do_rack_preset(self, params):
        if params["source"] not in self.rack_files:
            raise RuntimeError("%s does not exist in the User Library" % params["source"])
        source = self.rack_files[params["source"]]
        if params["action"] == "read":
            return copy.deepcopy(source)
        folder = params["source"].rsplit("/", 1)[0]
        path = "%s/%s.adg" % (folder, params["name"])
        if path in self.rack_files and not params.get("replace"):
            raise RuntimeError("%s already exists; pass replace to write over it" % path)
        for variation in params.get("variations") or []:
            assert all(isinstance(item["value"], (int, float)) and 0 <= item["value"] <= 127 for item in variation["values"])
        for chain in params.get("chains") or []:
            if chain.get("preset") is not None and chain["preset"] not in self.rack_files:
                raise RuntimeError("%s does not exist in the User Library" % chain["preset"])
        made = {"kind": source["kind"], "macros": copy.deepcopy(params.get("macros") or source["macros"]),
                "chains": copy.deepcopy(params.get("chains") or source.get("chains", [])),
                "variations": copy.deepcopy(params.get("variations") or source["variations"])}
        if params.get("stamp"):
            made["stamp"] = params["stamp"]
        if params.get("modulators"):
            made["modulators"] = copy.deepcopy(params["modulators"])
        if path not in self.rack_files:
            self._unlisted = self.browser_lag
        self.rack_files[path] = made
        return dict(copy.deepcopy(made), path=path, file_name=params["name"] + ".adg", browser_path="user_library/" + folder)

    def _do_device_preset(self, params):
        if params["source"] not in self.preset_files:
            raise RuntimeError("%s does not exist in the User Library" % params["source"])
        source = self.preset_files[params["source"]]
        if params["action"] == "read":
            return copy.deepcopy(source)
        folder = params["source"].rsplit("/", 1)[0]
        path = "%s/%s.adv" % (folder, params["name"])
        if path in self.preset_files and not params.get("replace"):
            raise RuntimeError("%s already exists; pass replace to write over it" % path)
        slots = [entry["slot"] for entry in source["files"]]
        for slot in params["files"]:
            if slot not in slots:
                raise RuntimeError("The preset has no slot named '%s'; it has: %s" % (slot, ", ".join(slots)))
        made = copy.deepcopy(source)
        for entry in made["files"]:
            if entry["slot"] in params["files"]:
                entry["file"] = "Samples/Imported/" + re.split(r"[\\/]", params["files"][entry["slot"]])[-1]
        if path not in self.preset_files:
            self._unlisted = self.browser_lag
        self.preset_files[path] = made
        return dict(copy.deepcopy(made), path=path, file_name=params["name"] + ".adv", browser_path="user_library/" + folder)

    def _do_get_browser_items_at_path(self, params):
        folder = params["path"][len("user_library/"):]
        if getattr(self, "_unlisted", 0) > 0:
            self._unlisted -= 1
            return {"items": []}
        presets = [{"name": path.rsplit("/", 1)[1], "uri": "preset:" + path, "is_loadable": True}
                   for path in self.preset_files if path.rsplit("/", 1)[0] == folder]
        from MCP_Server import max_modulator
        if "user_library/" + folder == max_modulator.BROWSER_PATH and getattr(self, "modulator_installed", True):
            presets.append({"name": max_modulator.DEVICE_NAME, "uri": "modulator:", "is_loadable": True})   # listed without its .amxd
        return {"items": presets + [{"name": path.rsplit("/", 1)[1], "uri": "rack:" + path, "is_loadable": True}
                          for path in self.rack_files if path.rsplit("/", 1)[0] == folder]}

    def _do_edit_rack(self, params):
        track, device = self._device_at(params, True)
        assert params["action"] == "store_variation"
        device["variations"].append(dict((p["name"], p["value"]) for p in device["parameters"][1:]))
        device["variation_names"].append(None)                  # Live's API cannot name one
        return {"variation_count": len(device["variations"])}

    def _do_load_browser_item(self, params):
        track = self._list(params)[params["track_index"]]
        if params["item_uri"] == "modulator:":
            from MCP_Server import max_modulator
            device = self._device(max_modulator.DEVICE_NAME, "MxDeviceAudioEffect", [("Device On", 1.0, 0, 1, None)] + [
                (name, initial, low, high, None) for name, (_, _, low, high, initial, _) in sorted(max_modulator.PARAMETERS.items())])
            track["devices"].append(device)
            return {"loaded": True, "new_devices": [device["name"]]}
        if params["item_uri"].startswith("preset:"):
            path = params["item_uri"][7:]
            made = self.preset_files[path]
            device = self._device(path.rsplit("/", 1)[1][:-4], "MxDeviceInstrument" if made["kind"] == "instrument" else "MxDeviceAudioEffect",
                                  [("Device On", 1.0, 0, 1, None), ("Dry/Wet", 0.5, 0, 1, None)])
            device["files"] = dict((entry["slot"], entry["file"].rsplit("/", 1)[1]) for entry in made["files"] if entry["file"])
            track["devices"].append(device)
            return {"loaded": True, "new_devices": [device["name"]]}
        if params["item_uri"].startswith("rack:"):
            path = params["item_uri"][5:]
            made = self.rack_files[path]
            names = dict((macro["index"], macro.get("name", "Macro %d" % (macro["index"] + 1))) for macro in made["macros"])
            device = self._device(path.rsplit("/", 1)[1][:-4], made["kind"] + "GroupDevice",
                                  [("Device On", 1.0, 0, 1, None)] + [(names.get(i, "Macro %d" % (i + 1)), 0.0, 0, 127, None) for i in range(8)])
            device["variation_names"] = [variation["name"] for variation in made["variations"]]
            device["variations"] = [dict((names[item["macro"]], item["value"]) for item in variation["values"]) for variation in made["variations"]]
            old = [index for index, found in enumerate(track["devices"]) if found["class_name"] == "InstrumentGroupDevice"]
            if made["kind"] == "Instrument" and old:
                device["id"] = track["devices"][old[0]]["id"]   # seen in Live 12.4.1: the rack that takes its place answers to the same identity
                track["devices"][old[0]] = device               # a new instrument takes the place of the one there
            else:
                track["devices"].append(device)
            return {"loaded": True, "new_devices": [device["name"]]}
        name = next(name for name, uri in self.plugins.items() if uri == params["item_uri"])
        track["devices"].append(self._device(self.plugin_device_names.get(name, name), "PluginDevice", PLUGIN_PARAMETERS))
        return {"loaded": True, "new_devices": [name]}

    def _do_set_device_parameter_value(self, params):
        track, device = self._device_at(params, True)
        self._fixed(track, ("device", params["device_path"][0], params["parameter_index"]))
        parameter = device["parameters"][params["parameter_index"]]
        if "display_value" in params and parameter["name"] in self.macro_spans and "variations" in device:
            low, high, unit = self.macro_spans[parameter["name"]]
            value = 127.0 * (_number(params["display_value"], unit) - low) / (high - low)
        else:
            value = params["value"] if "value" in params else _number(params["display_value"], parameter["unit"] or "")
        if not parameter["min"] <= value <= parameter["max"]:
            raise RuntimeError("parameter is outside the supported range")
        parameter["value"] = value
        return {"value": value, "display": self._display(parameter)}

    def _do_get_device_properties(self, params):
        track, device = self._device_at(params)
        return self._properties(device, params["device_path"][0])

    def _do_set_device_property(self, params):
        track, device = self._device_at(params, True)
        name = params["property"]
        if name not in device["properties"]:
            raise RuntimeError("'%s' is not a settable property of this device; read get_device_properties" % name)
        device["properties"][name] = device["options"][name].index(params["option"]) if "option" in params else params["value"]
        return self._properties(device, params["device_path"][0])

    def _do_get_device_routing(self, params):
        track, device = self._device_at(params)
        if device["routing"] is None:
            raise RuntimeError("This device has no audio input of its own to route (no sidechain)")
        return self._routing(device)

    def _do_set_device_routing(self, params):
        track, device = self._device_at(params, True)
        if "input_type" in params:
            if params["input_type"] not in self._routing(device)["available_input_types"]:
                raise RuntimeError("Routing choice is missing or ambiguous; use the current available list")
            device["routing"].update(type=params["input_type"], channel="Post FX")
        if "input_channel" in params: device["routing"]["channel"] = params["input_channel"]
        if "sidechain_on" in params:
            next(p for p in device["parameters"] if p["name"] == "S/C On")["value"] = 1.0 if params["sidechain_on"] else 0.0
        return self._routing(device)

    def _automated(self, track, params):
        """(key, to_value, to_display) for the parameter an automation call names."""
        if "mixer_parameter" in params:
            which = params["mixer_parameter"]
            if which == "panning":
                return (which, None), None, lambda v: "%g" % v
            scale, floor = (100.0, 85.0) if which == "volume" else (60.0, 60.0)
            def to_value(text):
                level = _number(text, "dB")
                return 0.0 if level == float("-inf") else (level + floor) / scale
            return (which, params.get("send_index")), to_value, lambda v: "-inf dB" if v == 0 else "%.1f dB" % (v * scale - floor)
        parameter = track["devices"][params["device_path"][0]]["parameters"][params["parameter_index"]]
        unit = parameter["unit"] or ""
        return (("device", params["device_path"][0], params["parameter_index"]), lambda text: _number(text, unit),
                lambda v: ("%.1f %s" % (v, unit)).strip())

    def _do_write_automation(self, params):
        if params.get("track_type", "track") != "track":
            raise RuntimeError("Automation needs a regular track: return and master tracks have no clips to carry it")
        track = self._at(params, True)
        assert params["action"] == "write" and params["location"] == "arrangement"
        key, to_value, _ = self._automated(track, params)
        points = []
        for point in params["points"]:
            value = point["value"] if "value" in point else to_value(point["display_value"])
            points.append({"time": point["time"], "value": value, "curve": point.get("curve", "linear")})
        track["automation"][key] = points
        return {"points_written": len(points)}

    def _do_get_automation(self, params):
        if self.playing:
            raise RuntimeError("Stop playback first")
        track = self._at(params)
        key, _, to_display = self._automated(track, params)
        points = track["automation"].get(key)
        def at(time):
            if not points:
                return 0.5
            if time < points[0]["time"]:
                return 0.5
            for a, b in zip(points, points[1:]):
                if a["time"] <= time < b["time"]:
                    if a["curve"] == "hold":
                        return a["value"]
                    return a["value"] + (b["value"] - a["value"]) * (time - a["time"]) / (b["time"] - a["time"])
            return 0.5                 # as in Live: from the last point on, the value is what it was before
        return {"points": [{"time": t, "value": at(t), "display": to_display(at(t))} for t in params["times"]]}

    # ── Arrangement clips ────────────────────────────────────────────────────
    @staticmethod
    def _clip_record(clip, index):
        return {"name": clip["name"], "start_time": clip["start_time"], "end_time": clip["end_time"],
                "length": clip["end_time"] - clip["start_time"], "is_midi_clip": clip["is_midi_clip"],
                "is_audio_clip": not clip["is_midi_clip"], "target_id": clip["id"], "clip_index": index}

    def _do_get_arrangement_clips(self, params):
        track = self.tracks[params["track_index"]]
        clips = sorted(track["clips"], key=lambda clip: clip["start_time"])
        return {"track_index": params["track_index"], "track_name": track["name"], "target_id": track["id"],
                "clip_count": len(clips), "clips": [self._clip_record(clip, index) for index, clip in enumerate(clips)]}

    def _do_edit_arrangement_clip(self, params):
        # As the script: Arrangement clips are on regular tracks only, so the command takes no track_type.
        unknown = set(params) - {"action", "track_index", "target_id", "expected_track_name", "start_time", "length", "name", "notes"}
        if unknown:
            raise RuntimeError("create does not take: %s" % ", ".join(sorted(unknown)))
        track = self._at(params, True)
        assert params["action"] == "create" and track["kind"] == "midi"
        start, end = float(params["start_time"]), float(params["start_time"]) + float(params["length"])
        if any(clip["start_time"] < end and start < clip["end_time"] for clip in track["clips"]):
            raise RuntimeError("Another clip is in the way")
        notes = [{"pitch": note["pitch"], "start_time": float(note.get("start_time", 0.0)), "duration": float(note.get("duration", 0.25)),
                  "velocity": note.get("velocity", 100)} for note in params.get("notes", [])]
        track["clips"].append({"id": self._id(), "name": params.get("name", ""), "start_time": start, "end_time": end,
                               "is_midi_clip": True, "notes": notes})
        return self._clip_record(track["clips"][-1], len(track["clips"]) - 1)

    def _do_get_notes(self, params):
        assert params["location"] == "arrangement"
        track = self.tracks[params["track_index"]]
        clip = sorted(track["clips"], key=lambda clip: clip["start_time"])[params["clip_index"]]
        if params.get("clip_id") not in (None, clip["id"]):
            raise RuntimeError("Target identity changed; read the target again")
        notes = [dict(note, note_id=number, mute=False, probability=1.0) for number, note in enumerate(clip["notes"])]
        return {"location": "arrangement", "clip_index": params["clip_index"], "target_id": clip["id"], "notes": notes, "count": len(notes)}

    def _do_get_locators(self, params):
        return {"locators": [{"cue_index": i, "name": name, "time": time} for i, (time, name) in enumerate(self.locators)]}

    def _do_create_locator(self, params):
        self.locators.append((params["time"], params["name"]))
        self.locators.sort()
        return {"name": params["name"], "time": params["time"]}
