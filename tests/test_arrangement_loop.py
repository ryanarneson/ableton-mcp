"""The Arrangement's loop brace can be set. It is what marks a stretch of the
song for Live itself: Select Loop followed by Export renders exactly it."""
import types

import pytest

from tests.test_remote_script_bridge import _load_script_module, make_instance


@pytest.fixture
def setup():
    rs = _load_script_module()
    inst = make_instance(rs)
    inst._song = types.SimpleNamespace(tempo=120.0, is_playing=False, current_song_time=0.0, loop=False, loop_start=4.0, loop_length=16.0)
    return rs, inst


def settle(operation):
    try:
        return operation.poll()
    finally:
        operation.close()


def test_the_brace_is_set_and_what_it_was_is_given_back(setup):
    rs, inst = setup
    result = settle(inst._cmd_set_arrangement_loop({"start": 24.0, "length": 96.0, "on": True}))
    assert (inst._song.loop_start, inst._song.loop_length, inst._song.loop) == (24.0, 96.0, True)
    assert result == {"loop": True, "loop_start": 24.0, "loop_length": 96.0,
                      "was": {"loop": False, "loop_start": 4.0, "loop_length": 16.0}}


def test_only_what_is_given_changes(setup):
    rs, inst = setup
    settle(inst._cmd_set_arrangement_loop({"length": 8.0}))
    assert (inst._song.loop_start, inst._song.loop_length, inst._song.loop) == (4.0, 8.0, False)


@pytest.mark.parametrize("params", [{}, {"start": -1}, {"length": 0}, {"start": float("nan")}, {"on": "yes"}, {"start": 4, "end": 8},
                                    {"start": True}])
def test_a_bad_request_changes_nothing(setup, params):
    rs, inst = setup
    with pytest.raises(ValueError):
        inst._cmd_set_arrangement_loop(params)
    assert (inst._song.loop_start, inst._song.loop_length, inst._song.loop) == (4.0, 16.0, False)


def test_it_is_not_moved_while_live_plays(setup):
    rs, inst = setup
    inst._song.is_playing = True
    with pytest.raises(ValueError, match="playing"):
        inst._cmd_set_arrangement_loop({"start": 8.0})


def test_it_is_a_command_clients_can_send(setup):
    rs, inst = setup
    assert rs.INTEGRATION_COMMANDS["set_arrangement_loop"] == ("_cmd_set_arrangement_loop", True)
