"""Several locators created back to back (a batch) must each land on their own
beat and leave the playhead where it was before the first one.

Seen on Live 12.4: a write to the playhead is not visible until the next tick,
so a locator created right after another one read the previous locator's beat
as 'where the playhead was' and left it there."""
import types

import pytest

from tests.fake_live_set import policy  # noqa: F401  (fixture)
from tests.test_remote_script_bridge import _load_script_module, make_instance


class LaggySong:
    """The playhead moves on the tick after it is written, as in Live."""
    is_playing = False
    file_path = ""

    def __init__(self, playhead):
        self._now, self._pending = playhead, None
        self.cue_points = []

    current_song_time = property(lambda self: self._now,
                                 lambda self, value: setattr(self, "_pending", float(value)))

    def tick(self):
        if self._pending is not None:
            self._now, self._pending = self._pending, None

    def set_or_delete_cue(self):
        self.cue_points.append(types.SimpleNamespace(time=self._now, name=""))

    def begin_undo_step(self): pass
    def end_undo_step(self): pass


@pytest.fixture
def script(policy):
    rs = _load_script_module()
    inst = make_instance(rs)
    inst._song = LaggySong(60.0)
    return rs, inst, inst._song


def settle(rs, song, operation):
    for _ in range(200):
        song.tick()
        result = operation.poll()
        if result is not rs._WAIT_FOR_TICK:
            operation.close()
            song.tick()
            return result
    raise AssertionError("never settled")


def locator(time, name):
    return {"command": "create_locator", "params": {"time": time, "name": name}}


def test_a_batch_of_locators_lands_each_on_its_beat_and_restores_the_playhead(script):
    rs, inst, song = script
    operation = inst._execute_command({"type": "batch", "params": {"operations": [
        locator(64.0, "Verse"), locator(72.0, "Chorus"), locator(80.0, "Bridge")]}})
    result = settle(rs, song, operation)
    assert result["ok"] is True
    assert sorted((cue.time, cue.name) for cue in song.cue_points) == [(64.0, "Verse"), (72.0, "Chorus"), (80.0, "Bridge")]
    assert song.current_song_time == 60.0


def test_a_single_locator_still_restores_the_playhead(script):
    rs, inst, song = script
    settle(rs, song, inst._create_locator("Verse", 64.0))
    assert song.current_song_time == 60.0


def test_a_playhead_the_user_moved_in_between_is_respected(script, monkeypatch):
    """The remembered position is only trusted for a moment after a locator was made."""
    rs, inst, song = script
    now = [100.0]
    monkeypatch.setattr(rs, "_command_clock", lambda: now[0])
    settle(rs, song, inst._create_locator("Verse", 64.0))
    now[0] += 30.0
    song._now = 64.0                      # the user parks the playhead on the new locator
    settle(rs, song, inst._create_locator("Chorus", 72.0))
    assert song.current_song_time == 64.0
