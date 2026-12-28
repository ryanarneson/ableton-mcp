"""Track monitoring (In, Auto, Off) is read with get_track_routing and set with
set_track_routing, next to the input and output it belongs with."""
import types

import pytest

from tests.test_integrated_routing import Choice
from tests.test_remote_script_bridge import _load_script_module, make_instance


@pytest.fixture
def setup():
    rs = _load_script_module()
    inst = make_instance(rs)
    track = types.SimpleNamespace(name="Resample", current_monitoring_state=1)
    for _, attr in rs.ROUTING_FIELDS:
        options = [Choice("A"), Choice("B")]
        setattr(track, attr, options[0])
        setattr(track, "available_" + attr + "s", options)
    inst._song = types.SimpleNamespace(tracks=[track])
    return inst, track, inst._get_target_identity({})["target_id"]


def settle(operation):
    try:
        return operation.poll()
    finally:
        operation.close()


def test_routing_reports_the_monitoring_state_by_name(setup):
    inst, track, token = setup
    assert inst._cmd_get_track_routing({})["monitoring"] == "auto"


@pytest.mark.parametrize("name, state", [("in", 0), ("auto", 1), ("off", 2)])
def test_monitoring_is_set_by_name(setup, name, state):
    inst, track, token = setup
    track.current_monitoring_state = 2 if state != 2 else 0
    result = settle(inst._cmd_set_track_routing({"target_id": token, "monitoring": name}))
    assert track.current_monitoring_state == state and result["monitoring"] == name


def test_monitoring_and_a_route_change_together(setup):
    inst, track, token = setup
    settle(inst._cmd_set_track_routing({"target_id": token, "monitoring": "in", "input_type": "B"}))
    assert track.current_monitoring_state == 0 and track.input_routing_type.display_name == "B"


def test_an_unknown_monitoring_name_changes_nothing(setup):
    inst, track, token = setup
    with pytest.raises(ValueError, match="in, auto or off"):
        inst._cmd_set_track_routing({"target_id": token, "monitoring": "on", "input_type": "B"})
    assert track.current_monitoring_state == 1 and track.input_routing_type.display_name == "A"


def test_a_track_without_monitoring_reports_none_and_refuses_the_write(setup):
    inst, track, token = setup
    del track.current_monitoring_state            # return and master tracks
    assert inst._cmd_get_track_routing({})["monitoring"] is None
    with pytest.raises(ValueError, match="no monitoring switch"):
        inst._cmd_set_track_routing({"target_id": token, "monitoring": "in"})
