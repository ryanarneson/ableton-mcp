"""Live's own commands (Freeze Track, Bounce Track in Place) act on the
selected track. The script can select a track, says which one was selected so
it can be put back, and says whether the track is frozen."""
import types

import pytest

from tests.test_remote_script_bridge import _load_script_module, make_instance


def track(name, can_be_frozen=True):
    return types.SimpleNamespace(name=name, is_frozen=False, can_be_frozen=can_be_frozen)


@pytest.fixture
def setup():
    rs = _load_script_module()
    inst = make_instance(rs)
    tracks = [track("Drone"), track("Sub"), track("Texture")]
    returns, master = [track("A-Reverb", can_be_frozen=False)], track("Master")
    inst._song = types.SimpleNamespace(tracks=tracks, return_tracks=returns, master_track=master, is_playing=False,
                                       view=types.SimpleNamespace(selected_track=tracks[0]))
    return rs, inst


def test_a_track_is_selected_and_the_one_before_is_named(setup):
    rs, inst = setup
    result = inst._cmd_select_track({"track_index": 2})
    assert inst._song.view.selected_track is inst._song.tracks[2]
    assert result["name"] == "Texture" and result["is_frozen"] is False and result["can_be_frozen"] is True
    assert result["was"] == {"track_type": "track", "track_index": 0, "name": "Drone"}


def test_selecting_nothing_new_reports_the_selected_track(setup):
    rs, inst = setup
    inst._song.tracks[1].is_frozen = True
    inst._song.view.selected_track = inst._song.tracks[1]
    result = inst._cmd_select_track({})
    assert (result["name"], result["track_index"], result["track_type"], result["is_frozen"]) == ("Sub", 1, "track", True)
    assert "was" not in result


def test_a_return_can_be_selected_and_cannot_be_frozen(setup):
    rs, inst = setup
    result = inst._cmd_select_track({"track_index": 0, "track_type": "return"})
    assert inst._song.view.selected_track is inst._song.return_tracks[0] and result["can_be_frozen"] is False


def test_a_track_that_moved_is_refused_by_its_identity(setup):
    rs, inst = setup
    wrong = inst._identity_for(inst._song.tracks[1])
    with pytest.raises(Exception, match="[Ii]dentity|stale|changed|match"):
        inst._cmd_select_track({"track_index": 2, "target_id": wrong})
    assert inst._song.view.selected_track is inst._song.tracks[0]


@pytest.mark.parametrize("params", [{"track_index": 9}, {"track_index": 0, "color": 3}, {"track_type": "scene", "track_index": 0}])
def test_bad_requests_are_refused(setup, params):
    rs, inst = setup
    with pytest.raises(Exception):
        inst._cmd_select_track(params)
    assert inst._song.view.selected_track is inst._song.tracks[0]


def test_it_is_a_command_clients_can_send(setup):
    rs, inst = setup
    assert rs.INTEGRATION_COMMANDS["select_track"] == ("_cmd_select_track", True)


class Views:
    def __init__(self, showing="Arranger"):
        self.showing, self.focused = showing, None
    def is_view_visible(self, name):
        return name == self.showing
    def show_view(self, name):
        self.showing = name
    def focus_view(self, name):
        self.focused = name


def test_the_view_can_be_chosen_with_the_selection_and_the_one_before_is_named(setup):
    # Live's track commands act on the Arrangement's time selection when the Arrangement has one: seen with
    # Bounce Track in Place. The Session view has no such selection.
    rs, inst = setup
    views = Views()
    inst.application = lambda: types.SimpleNamespace(view=views)
    result = inst._cmd_select_track({"track_index": 1, "view": "session"})
    assert (views.showing, views.focused, result["view_was"], result["view"]) == ("Session", "Session", "arrangement", "session")
    back = inst._cmd_select_track({"view": "arrangement"})
    assert (views.showing, back["view_was"], back["name"]) == ("Arranger", "session", "Sub")


def test_an_unknown_view_is_refused(setup):
    rs, inst = setup
    inst.application = lambda: types.SimpleNamespace(view=Views())
    with pytest.raises(ValueError, match="view"):
        inst._cmd_select_track({"track_index": 1, "view": "browser"})
    assert inst._song.view.selected_track is inst._song.tracks[0]
