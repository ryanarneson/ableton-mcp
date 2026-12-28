"""Building device chains: insert, duplicate and rename devices (edit_device);
rack chains, macros and macro variations (edit_rack); device settings that are
not parameters, such as Roar's routing mode or Hybrid Reverb's impulse response
(get_device_properties, set_device_property); and a device's own audio input,
which is how a compressor's sidechain is fed (get_device_routing,
set_device_routing).

The fakes behave as Live 12.4.1 was seen to: Track and Chain take
insert_device(name, index) and duplicate_device(index); a rack takes
insert_chain(index), add_macro(), store_variation(), and recalls or deletes
the variation chosen by selected_variation_index; choices such as
routing_mode_index come with a routing_mode_list of names."""
import types

import pytest

from tests.fake_live_set import Device, DeviceHolder, Track, device_ids, live, policy, run  # noqa: F401  (fixtures)

NATIVE = ("Utility", "Compressor", "Roar", "Audio Effect Rack", "Hybrid Reverb")


class Holder(DeviceHolder):
    """What a track and a rack chain share."""
    def insert_device(self, name, index=-1):
        if name not in NATIVE:
            raise RuntimeError("Unknown device: " + name)
        device = Rack(name) if name.endswith("Rack") else Device(name)
        self.devices.insert(len(self.devices) if index == -1 else index, device)
        return device

    def duplicate_device(self, index):
        original = self.devices[index]
        copy = Device(original.name)
        copy.class_name = original.class_name
        self.devices.insert(index + 1, copy)


class Chain(Holder):
    pass


class BuildTrack(Holder, Track):
    def __init__(self, name, devices=()):
        Track.__init__(self, name, devices)


class Macro:
    is_enabled, is_quantized = True, False

    def __init__(self, name, value=0.0):
        self.name, self.value, self.min, self.max = name, value, 0.0, 127.0

    def str_for_value(self, value):
        return "%g" % value


class Rack(Device):
    def __init__(self, name):
        Device.__init__(self, name, chains=[])
        self.class_name = "AudioEffectGroupDevice"
        self.parameters = [Macro("Device On", 1.0)] + [Macro("Macro %d" % (i + 1)) for i in range(16)]
        self.visible_macro_count = 8
        self.macros_mapped = [True] * 2 + [False] * 14
        self.variations = []
        self.selected_variation_index = -1
        self.chain_selector = Macro("Chain Selector")

    variation_count = property(lambda self: len(self.variations))

    def insert_chain(self, index=-1):
        chain = Chain("Chain")
        self.chains.insert(len(self.chains) if index == -1 else index, chain)
        return chain

    def add_macro(self):
        if self.visible_macro_count >= 16:
            raise RuntimeError("No more macros")
        self.visible_macro_count += 1

    def remove_macro(self):
        if self.visible_macro_count <= 1:
            raise RuntimeError("No fewer macros")
        self.visible_macro_count -= 1

    def store_variation(self):
        self.variations.append([p.value for p in self.parameters[1:]])

    def recall_selected_variation(self):
        # Seen on Live 12.4.1: only mapped macros take the stored value.
        for parameter, value, mapped in zip(self.parameters[1:], self.variations[self.selected_variation_index], self.macros_mapped):
            if mapped:
                parameter.value = value

    def delete_selected_variation(self):
        del self.variations[self.selected_variation_index]
        self.selected_variation_index = -1


class Choice:
    def __init__(self, name):
        self.display_name = name


@pytest.fixture
def pad(live):
    """A track 'Pad' holding Utility, then a rack with one chain that holds a Compressor."""
    rs, inst, song = live
    rack = Rack("Audio Effect Rack")
    rack.chains.append(Chain("Wet", [Device("Compressor")]))
    track = BuildTrack("Pad", [Device("Utility"), rack])
    song.tracks.append(track)
    return inst, track, rack


def ids(inst, track, path=None):
    fields = {"track_index": inst._song.tracks.index(track), "target_id": inst._identity_for(track)}
    if path is not None:
        fields.update(device_ids(inst, track, path))
    return fields


def names(holder):
    return [device.name for device in holder.devices]


# ── edit_device ──────────────────────────────────────────────────────────────

def test_insert_adds_a_native_device_at_the_end_of_the_track(pad):
    inst, track, rack = pad
    result = run(inst, "edit_device", action="insert", device_name="Roar", **ids(inst, track))
    assert names(track) == ["Utility", "Audio Effect Rack", "Roar"]
    assert result["device_path"] == [2] and result["name"] == "Roar"
    assert result["target_id"] == inst._identity_for(track.devices[2])
    assert [d["name"] for d in result["devices"]] == names(track)


def test_insert_can_choose_the_position(pad):
    inst, track, rack = pad
    result = run(inst, "edit_device", action="insert", device_name="Roar", index=0, **ids(inst, track))
    assert names(track) == ["Roar", "Utility", "Audio Effect Rack"] and result["device_path"] == [0]


def test_insert_into_a_rack_chain_uses_chain_path(pad):
    inst, track, rack = pad
    result = run(inst, "edit_device", action="insert", device_name="Utility", chain_path=[1, 0], **ids(inst, track))
    assert names(rack.chains[0]) == ["Compressor", "Utility"] and result["device_path"] == [1, 0, 1]


def test_insert_of_an_unknown_device_changes_nothing(pad):
    inst, track, rack = pad
    with pytest.raises(RuntimeError, match="Unknown device"):
        run(inst, "edit_device", action="insert", device_name="Serum", **ids(inst, track))
    assert names(track) == ["Utility", "Audio Effect Rack"]


def test_duplicate_puts_a_copy_after_the_device(pad):
    inst, track, rack = pad
    result = run(inst, "edit_device", action="duplicate", **ids(inst, track, [0]))
    assert names(track) == ["Utility", "Utility", "Audio Effect Rack"]
    assert result["device_path"] == [1] and result["target_id"] == inst._identity_for(track.devices[1])


def test_rename_sets_the_device_name(pad):
    inst, track, rack = pad
    result = run(inst, "edit_device", action="rename", name="Trim", **ids(inst, track, [0]))
    assert track.devices[0].name == "Trim" and result["name"] == "Trim"


def test_device_edits_need_the_identity_of_what_they_touch(pad):
    inst, track, rack = pad
    with pytest.raises(RuntimeError, match="identity_required"):
        run(inst, "edit_device", action="rename", name="Trim", track_index=inst._song.tracks.index(track), device_path=[0])
    with pytest.raises(RuntimeError, match="identity_required"):
        run(inst, "edit_device", action="insert", device_name="Roar", track_index=inst._song.tracks.index(track))


def test_inserting_counts_as_structure_for_the_safety_policy(pad, policy):
    inst, track, rack = pad
    policy({"allow": {"structure": False}})
    with pytest.raises(RuntimeError, match="safety_refused"):
        run(inst, "edit_device", action="insert", device_name="Roar", **ids(inst, track))
    run(inst, "edit_device", action="rename", name="Trim", **ids(inst, track, [0]))     # a rename is an edit
    assert names(track) == ["Trim", "Audio Effect Rack"]


# ── edit_rack ────────────────────────────────────────────────────────────────

def test_insert_chain_adds_a_named_chain(pad):
    inst, track, rack = pad
    result = run(inst, "edit_rack", action="insert_chain", name="Dry", **ids(inst, track, [1]))
    assert [chain.name for chain in rack.chains] == ["Wet", "Dry"]
    assert [chain["name"] for chain in result["chains"]] == ["Wet", "Dry"]
    assert result["chains"][1]["target_id"] == inst._identity_for(rack.chains[1])


def test_insert_chain_can_choose_the_position(pad):
    inst, track, rack = pad
    run(inst, "edit_rack", action="insert_chain", name="Dry", index=0, **ids(inst, track, [1]))
    assert [chain.name for chain in rack.chains] == ["Dry", "Wet"]


def test_macros_can_be_added_and_removed(pad):
    inst, track, rack = pad
    assert run(inst, "edit_rack", action="add_macro", **ids(inst, track, [1]))["visible_macro_count"] == 9
    assert run(inst, "edit_rack", action="remove_macro", **ids(inst, track, [1]))["visible_macro_count"] == 8


def test_the_rack_report_lists_macros_and_whether_each_is_mapped(pad):
    inst, track, rack = pad
    rack.parameters[1].value = 64.0
    result = run(inst, "edit_rack", action="add_macro", **ids(inst, track, [1]))
    assert len(result["macros"]) == 9
    assert result["macros"][0] == {"parameter_index": 1, "name": "Macro 1", "value": 64.0, "mapped": True}
    assert result["macros"][2]["mapped"] is False


def test_a_variation_is_stored_recalled_and_deleted(pad, policy):
    inst, track, rack = pad
    rack.parameters[1].value = 20.0
    assert run(inst, "edit_rack", action="store_variation", **ids(inst, track, [1]))["variation_count"] == 1
    rack.parameters[1].value = 110.0
    run(inst, "edit_rack", action="store_variation", **ids(inst, track, [1]))
    result = run(inst, "edit_rack", action="recall_variation", variation_index=0, **ids(inst, track, [1]))
    assert rack.parameters[1].value == 20.0 and result["macros"][0]["value"] == 20.0
    with pytest.raises(RuntimeError, match="safety_refused"):
        run(inst, "edit_rack", action="delete_variation", variation_index=0, **ids(inst, track, [1]))
    policy({"allow": {"delete": True}})
    assert run(inst, "edit_rack", action="delete_variation", variation_index=0, **ids(inst, track, [1]))["variation_count"] == 1
    assert rack.variations[0][0] == 110.0


def test_a_variation_that_does_not_exist_is_refused(pad):
    inst, track, rack = pad
    with pytest.raises(RuntimeError, match="variation_index"):
        run(inst, "edit_rack", action="recall_variation", variation_index=0, **ids(inst, track, [1]))


def test_the_chain_selector_is_set_within_its_range(pad):
    inst, track, rack = pad
    result = run(inst, "edit_rack", action="set_chain_selector", value=64, **ids(inst, track, [1]))
    assert rack.chain_selector.value == 64 and result["chain_selector"] == 64.0
    with pytest.raises(RuntimeError):
        run(inst, "edit_rack", action="set_chain_selector", value=128, **ids(inst, track, [1]))


def test_rack_edits_are_refused_on_a_device_that_is_not_a_rack(pad):
    inst, track, rack = pad
    with pytest.raises(RuntimeError, match="not a rack"):
        run(inst, "edit_rack", action="add_macro", **ids(inst, track, [0]))


# ── device properties ────────────────────────────────────────────────────────

@pytest.fixture
def roar(pad):
    inst, track, rack = pad
    device = Device("Roar")
    device.routing_mode_index, device.routing_mode_list = 0, ["Single", "Serial", "Parallel"]
    device.env_listen = False
    device.pitch_bend_range = 5
    device.blend = 0.5
    device.add_routing_mode_index_listener = lambda callback: None
    track.devices.append(device)
    return inst, track, device


def test_properties_lists_settings_that_are_not_parameters(roar):
    inst, track, device = roar
    result = run(inst, "get_device_properties", track_index=inst._song.tracks.index(track), device_path=[2])
    found = {item["name"]: item for item in result["properties"]}
    assert set(found) == {"routing_mode_index", "env_listen", "pitch_bend_range", "blend"}
    assert found["routing_mode_index"] == {"name": "routing_mode_index", "value": 0, "type": "integer",
                                           "options": ["Single", "Serial", "Parallel"], "option": "Single"}
    assert found["env_listen"] == {"name": "env_listen", "value": False, "type": "boolean"}
    assert found["blend"]["type"] == "number"


def test_a_property_is_set_by_value(roar):
    inst, track, device = roar
    result = run(inst, "set_device_property", property="routing_mode_index", value=2, **ids(inst, track, [2]))
    assert device.routing_mode_index == 2
    assert {item["name"]: item for item in result["properties"]}["routing_mode_index"]["option"] == "Parallel"


def test_a_choice_can_be_set_by_its_name(roar):
    inst, track, device = roar
    run(inst, "set_device_property", property="routing_mode_index", option="Serial", **ids(inst, track, [2]))
    assert device.routing_mode_index == 1


@pytest.mark.parametrize("fields, message", [
    ({"property": "routing_mode_index", "value": 3}, "out of range"),
    ({"property": "routing_mode_index", "option": "Sideways"}, "not one of"),
    ({"property": "routing_mode_index", "value": True}, "integer"),
    ({"property": "env_listen", "value": 1}, "true or false"),
    ({"property": "name", "value": "x"}, "not a settable property"),
    ({"property": "routing_mode_list", "value": 1}, "not a settable property"),
    ({"property": "blend"}, "exactly one"),
    ({"property": "blend", "option": "Loud"}, "no named choices"),
])
def test_bad_property_writes_are_refused(roar, fields, message):
    inst, track, device = roar
    with pytest.raises(RuntimeError, match=message):
        run(inst, "set_device_property", **dict(ids(inst, track, [2]), **fields))
    assert (device.routing_mode_index, device.env_listen, device.blend, device.name) == (0, False, 0.5, "Roar")


# ── a device's own input: sidechain ──────────────────────────────────────────

@pytest.fixture
def compressor(pad):
    inst, track, rack = pad
    device = Device("Compressor")
    none, kick, bass = Choice("No Input"), Choice("Kick"), Choice("Bass")
    channels = {none: [Choice("")], kick: [Choice("Post FX"), Choice("Pre FX")], bass: [Choice("Post FX"), Choice("Pre FX")]}
    device.available_input_routing_types = [kick, bass, none]
    device._type = none

    class Routed(Device):
        input_routing_type = property(lambda self: self._type, lambda self, value: self._set_type(value))
        available_input_routing_channels = property(lambda self: channels[self._type])

        def _set_type(self, value):
            self._type, self.input_routing_channel = value, channels[value][0]

    device.__class__ = Routed
    device.input_routing_channel = channels[none][0]
    device.parameters = [Macro("Device On", 1.0), Macro("S/C On", 0.0)]
    device.parameters[1].max = 1.0
    track.devices.append(device)
    return inst, track, device


def test_device_routing_lists_the_possible_sources(compressor):
    inst, track, device = compressor
    result = run(inst, "get_device_routing", track_index=inst._song.tracks.index(track), device_path=[2])
    assert result["input_type"] == "No Input" and result["available_input_types"] == ["Kick", "Bass", "No Input"]
    assert result["sidechain_on"] is False


def test_sidechain_source_channel_and_switch_are_set_in_one_call(compressor):
    inst, track, device = compressor
    result = run(inst, "set_device_routing", input_type="Kick", input_channel="Pre FX", sidechain_on=True,
                 **ids(inst, track, [2]))
    assert device.input_routing_type.display_name == "Kick" and device.input_routing_channel.display_name == "Pre FX"
    assert device.parameters[1].value == 1.0
    assert (result["input_type"], result["input_channel"], result["sidechain_on"]) == ("Kick", "Pre FX", True)
    assert result["available_input_channels"] == ["Post FX", "Pre FX"]


def test_an_unknown_source_is_refused_and_nothing_changes(compressor):
    inst, track, device = compressor
    with pytest.raises(RuntimeError, match="missing or ambiguous"):
        run(inst, "set_device_routing", input_type="Snare", sidechain_on=True, **ids(inst, track, [2]))
    assert device.input_routing_type.display_name == "No Input" and device.parameters[1].value == 0.0


def test_a_device_without_an_input_says_so(pad):
    inst, track, rack = pad
    with pytest.raises(RuntimeError, match="no audio input of its own"):
        run(inst, "get_device_routing", track_index=inst._song.tracks.index(track), device_path=[0])


def test_device_routing_follows_the_routing_policy(compressor, policy):
    inst, track, device = compressor
    policy({"allow": {"routing": False}})
    with pytest.raises(RuntimeError, match="safety_refused"):
        run(inst, "set_device_routing", input_type="Kick", **ids(inst, track, [2]))
