"""Replies report what Live kept, not what was sent (upstream #134, #137, #138)."""
import types

import pytest

import MCP_Server.server as server
from tests.test_clip_notes import call, fake_conn  # noqa: F401  (fixture)
from tests.test_clip_notes import _script_capabilities_available  # noqa: F401  (autouse fixture)
from tests.test_note_specs import FakeClip, FakeSlot, fake_live, make_script, rs  # noqa: F401


# ── #138: notes ──────────────────────────────────────────────────────────────

ISSUE_138_NOTES = [
    {"pitch": 49, "start_time": 3.5, "duration": 2},
    {"pitch": 51, "start_time": 6.0, "duration": 1},   # starts after the 4-beat clip ends
    {"pitch": 53, "start_time": 0, "duration": 1, "probability": 0.5},
]


def test_add_reports_notes_past_the_clip_end(rs, fake_live):
    result = make_script(rs, FakeClip())._add_notes_to_clip(0, 0, ISSUE_138_NOTES)
    assert result["clip_note_count"] == 3
    assert result["clip_end"] == 4.0
    assert result["notes_outside_clip"] == [{"pitch": 51, "start_time": 6.0}]


def test_readers_return_notes_past_the_clip_end(rs, fake_live):
    """Live keeps such notes, so a window of clip.length must not hide them."""
    script = make_script(rs, FakeClip())
    script._add_notes_to_clip(0, 0, ISSUE_138_NOTES)
    read = script._get_clip_notes(0, 0)
    assert read["note_count"] == 3
    assert 6.0 in [note["start_time"] for note in read["notes"]]


def test_add_counts_what_the_clip_holds_when_notes_replace_each_other(rs, fake_live):
    script = make_script(rs, FakeClip())
    script._add_notes_to_clip(0, 0, ISSUE_138_NOTES)
    again = script._add_notes_to_clip(0, 0, ISSUE_138_NOTES)
    assert (again["note_count"], again["clip_note_count_before"], again["clip_note_count"]) == (3, 3, 3)


@pytest.mark.parametrize("looping, expected", [(True, 2.0), (False, 8.0)])
def test_clip_end_follows_loop_or_end_marker(rs, fake_live, looping, expected):
    clip = FakeClip()
    clip.looping, clip.loop_end, clip.end_marker = looping, 2.0, 8.0
    result = make_script(rs, clip)._add_notes_to_clip(0, 0, [{"pitch": 60, "start_time": 3.0}])
    assert result["clip_end"] == expected
    assert bool(result["notes_outside_clip"]) is looping


def test_count_is_null_when_the_clip_cannot_be_read(rs, fake_live):
    clip = FakeClip()
    clip.get_all_notes_extended = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    result = make_script(rs, clip)._add_notes_to_clip(0, 0, [{"pitch": 60}])
    assert result["clip_note_count"] is None


def _note_reply(**fields):
    reply = {"note_count": 3, "clip_note_count_before": 0, "clip_note_count": 3,
             "clip_end": 4.0, "notes_outside_clip": [], "api_used": "add_new_notes",
             "midi_clip_type": None}
    reply.update(fields)
    return reply


def test_server_reports_clip_total_on_a_clean_add(fake_conn):
    fake_conn(response=_note_reply())
    out = call(server.add_notes_to_clip, None, 0, 0, ISSUE_138_NOTES)
    assert "Added 3 note(s)" in out and "now holds 3" in out and "Warning" not in out


def test_server_warns_when_fewer_notes_landed_than_sent(fake_conn):
    fake_conn(response=_note_reply(clip_note_count_before=3, clip_note_count=4))
    out = call(server.add_notes_to_clip, None, 0, 0, ISSUE_138_NOTES)
    assert "Added" not in out
    assert "went from 3 to 4" in out and "2 of them" in out


def test_server_warns_about_notes_past_the_clip_end(fake_conn):
    fake_conn(response=_note_reply(notes_outside_clip=[{"pitch": 51, "start_time": 6.0}]))
    out = call(server.add_notes_to_clip, None, 0, 0, ISSUE_138_NOTES)
    assert "1 note(s) start at or after the clip end (beat 4.0)" in out
    assert "pitch 51 at beat 6.0" in out


# ── #134: playhead ───────────────────────────────────────────────────────────

def test_playhead_reply_is_what_live_reports_not_what_was_asked(fake_conn):
    fake_conn(response={"time": 164.05})
    out = call(server.set_arrangement_time, None, 73.34)
    assert "Playhead is at beat 164.05" in out
    assert "Warning: requested beat 73.34" in out


def test_playhead_reply_has_no_warning_when_it_landed(fake_conn):
    fake_conn(response={"time": 8.0})
    assert call(server.set_arrangement_time, None, 8.0) == "Playhead is at beat 8.0"


def test_playhead_reply_does_not_echo_the_request_when_live_is_silent(fake_conn):
    fake_conn(response={})
    out = call(server.set_arrangement_time, None, 8.0)
    assert "did not report" in out and "Playhead is at" not in out


# ── #137: audio clip warp ────────────────────────────────────────────────────

class FakeAudioClip(object):
    """A 41.25 s file: 66 beats at 96 BPM, which Live auto-warps to 64."""
    name = "loop"
    is_audio_clip = True
    sample_rate = 48000.0
    sample_length = 41.25 * 48000

    def __init__(self, auto_warp=True, warp_settable=True):
        self._warping = auto_warp
        self._settable = warp_settable

    @property
    def warping(self):
        return self._warping

    @warping.setter
    def warping(self, value):
        if not self._settable:
            raise RuntimeError("cannot change warping")
        self._warping = value

    @property
    def length(self):
        return 64.0 if self._warping else 66.0

    warp_mode = 0


class FakeAudioSlot(object):
    def __init__(self, clip):
        self._clip, self.clip, self.has_clip = clip, None, False

    def create_audio_clip(self, path):
        self.clip, self.has_clip = self._clip, True


def audio_script(rs, clip):
    track = types.SimpleNamespace(clip_slots=[FakeAudioSlot(clip)], has_midi_input=False, has_audio_input=True)
    inst = rs.AbletonMCP.__new__(rs.AbletonMCP)
    inst._song = types.SimpleNamespace(tracks=[track], tempo=96.0)
    return inst


def finish(rs, result):
    if isinstance(result, rs.DeferredOperation):
        result = result.poll()
        assert result is not rs._WAIT_FOR_TICK
    return result


def test_audio_clip_reply_reports_warp_state_and_file_length(rs):
    result = audio_script(rs, FakeAudioClip())._create_audio_clip(0, 0, "/abs/loop.wav")
    assert result["warping"] is True and result["length"] == 64.0
    assert result["file_seconds"] == pytest.approx(41.25)
    assert result["file_beats_at_tempo"] == pytest.approx(66.0)


def test_warping_false_turns_auto_warp_off_and_keeps_the_auto_result(rs):
    clip = FakeAudioClip()
    result = finish(rs, audio_script(rs, clip)._create_audio_clip(0, 0, "/abs/loop.wav", False))
    assert clip.warping is False and result["warping"] is False
    assert (result["auto_warping"], result["auto_warped_length"]) == (True, 64.0)


def test_refused_warp_change_is_reported_not_raised(rs):
    result = finish(rs, audio_script(rs, FakeAudioClip(warp_settable=False))._create_audio_clip(0, 0, "/abs/loop.wav", False))
    assert result["warping"] is True and "cannot change warping" in result["warping_error"]


def test_warping_must_be_a_boolean(rs):
    with pytest.raises(ValueError):
        audio_script(rs, FakeAudioClip())._create_audio_clip(0, 0, "/abs/loop.wav", "no")


def _audio_reply(**fields):
    reply = {"name": "loop", "length": 64.0, "is_audio_clip": True, "warping": True, "warp_mode": 0,
             "tempo": 96.0, "file_seconds": 41.25, "file_beats_at_tempo": 66.0}
    reply.update(fields)
    return reply


def test_server_warns_when_auto_warp_changed_the_length(fake_conn):
    conn = fake_conn(response=_audio_reply())
    out = call(server.create_audio_clip, None, 0, 0, "/abs/loop.wav")
    assert "warping" not in conn.sent[0][1]
    assert "warping on" in out and "from 66.0000 to 64.0000 beats" in out and "3.0% fast" in out


def test_server_stays_quiet_when_the_length_is_unchanged(fake_conn):
    fake_conn(response=_audio_reply(length=66.0))
    assert "Warning" not in call(server.create_audio_clip, None, 0, 0, "/abs/loop.wav")


def test_server_forwards_warping_false_and_reports_it_off(fake_conn):
    conn = fake_conn(response=_audio_reply(warping=False, length=66.0, warping_requested=False))
    out = call(server.create_audio_clip, None, 0, 0, "/abs/loop.wav", False)
    assert conn.sent[0][1]["warping"] is False
    assert "warping off" in out and "41.250 s" in out and "Warning" not in out


def test_server_warns_when_live_did_not_apply_the_requested_warp_state(fake_conn):
    fake_conn(response=_audio_reply(warping_error="cannot change warping"))
    out = call(server.create_audio_clip, None, 0, 0, "/abs/loop.wav", False)
    assert "asked for warping off but Live reports on (cannot change warping)" in out


def test_server_says_so_when_an_old_script_ignores_warping(fake_conn):
    fake_conn(response={"name": "loop", "length": 64.0, "is_audio_clip": True})
    out = call(server.create_audio_clip, None, 0, 0, "/abs/loop.wav", False)
    assert "warp state not reported" in out and "warping argument was ignored" in out
