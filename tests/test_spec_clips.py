"""A session spec can state the MIDI clips a track holds in the Arrangement,
with their notes: a drone's one held note is part of the set, not a hand step."""
import pytest

from MCP_Server import session_builder as sb
from tests.fake_built_set import FakeSet


def spec(clips=None, kind="midi", **top):
    clips = [{"name": "Sub", "start": "0:00", "end": "1:00", "notes": [{"pitch": "F#1"}]}] if clips is None else clips
    return dict({"name": "Clips", "tempo": 60, "tracks": [{"name": "Sub", "kind": kind, "clips": clips}]}, **top)


def build(live, data=None):
    return sb.build(sb.parse_spec(data or spec()), live, sleep=lambda seconds: None)


def problems(data):
    with pytest.raises(sb.SpecError) as caught:
        sb.parse_spec(data)
    return " | ".join(caught.value.problems)


def test_a_missing_clip_is_created_with_its_notes():
    live = FakeSet()
    report = build(live)
    assert report["complete"], report
    [clip] = live.named("Sub")["clips"]
    assert (clip["name"], clip["start_time"], clip["end_time"]) == ("Sub", 0.0, 60.0)
    assert clip["notes"] == [{"pitch": 30, "start_time": 0.0, "duration": 60.0, "velocity": 100}]
    assert {"where": "track 'Sub' / clip 'Sub'", "what": "created from beat 0 to 60 with 1 note(s)"} in report["applied"]


def test_a_note_without_times_lasts_the_whole_clip_and_one_with_times_keeps_them():
    live = FakeSet()
    build(live, spec([{"name": "Two", "start": 8, "end": 24, "notes": [
        {"pitch": 42}, {"pitch": "C4", "start": "0:04", "length": 2, "velocity": 64}]}]))
    assert live.named("Sub")["clips"][0]["notes"] == [
        {"pitch": 42, "start_time": 0.0, "duration": 16.0, "velocity": 100},
        {"pitch": 60, "start_time": 4.0, "duration": 2.0, "velocity": 64}]


def test_building_twice_writes_no_clip_the_second_time():
    live = FakeSet()
    build(live)
    del live.sent[:]
    report = build(live)
    assert report["complete"] and live.writes() == []


def test_a_clip_whose_notes_differ_is_reported_and_left_alone():
    live = FakeSet()
    build(live)
    live.named("Sub")["clips"][0]["notes"][0]["pitch"] = 31
    del live.sent[:]
    report = build(live)
    assert not report["complete"] and live.writes() == []
    [diff] = report["differences"]
    assert diff["field"] == "notes" and not diff["fixable"] and "delete the clip" in diff["reason"]


def test_a_clip_that_ends_elsewhere_is_reported():
    live = FakeSet()
    build(live)
    live.named("Sub")["clips"][0]["end_time"] = 30.0
    report = build(live)
    assert [(d["field"], d["wanted"], d["found"], d["fixable"]) for d in report["differences"]][0] == ("end", 60.0, 30.0, False)


def test_another_clip_in_the_way_is_never_written_over():
    live = FakeSet()
    track = live.add_track("Sub")
    track["clips"].append({"id": "x", "name": "Mine", "start_time": 30.0, "end_time": 90.0, "is_midi_clip": True, "notes": []})
    report = build(live)
    [diff] = report["differences"]
    assert not diff["fixable"] and "'Mine'" in diff["reason"] and len(track["clips"]) == 1


def test_an_audit_reads_the_clips_and_writes_nothing():
    live = FakeSet()
    live.tempo = 60.0
    live.add_track("Sub")
    report = sb.audit(sb.parse_spec(spec()), live)
    assert [d["field"] for d in report["differences"]] == ["exists"] and live.writes() == []


def test_the_clip_is_created_after_the_track_and_its_devices():
    live = FakeSet()
    data = spec()
    data["tracks"][0]["devices"] = [{"device": "Utility", "name": "Level"}]
    assert build(live, data)["complete"]
    order = [command for command in live.writes() if command in ("edit_structure", "edit_device", "edit_arrangement_clip")]
    assert order[0] == "edit_structure" and order[-1] == "edit_arrangement_clip"


@pytest.mark.parametrize("clips,said", [
    ([{"name": "A", "start": 0, "end": 0, "notes": [{"pitch": 30}]}], "end: must be later than the start"),
    ([{"name": "A", "start": 0, "end": 8, "notes": []}], "notes: must list at least one note"),
    ([{"name": "A", "start": 0, "end": 8, "notes": [{"pitch": "H2"}]}], "pitch: must be a MIDI note number 0 to 127 or a note name"),
    ([{"name": "A", "start": 0, "end": 8, "notes": [{"pitch": 128}]}], "pitch: must be a MIDI note number"),
    ([{"name": "A", "start": 0, "end": 8, "notes": [{"pitch": 30, "start": 8}]}], "start: must be inside the clip"),
    ([{"name": "A", "start": 0, "end": 8, "notes": [{"pitch": 30, "start": 4, "length": 5}]}], "length: runs past the end of the clip"),
    ([{"name": "A", "start": 0, "end": 8, "notes": [{"pitch": 30, "velocity": 0}]}], "velocity: must be between 1 and 127"),
    ([{"name": "A", "start": 0, "end": 8, "notes": [{"pitch": 30}]},
      {"name": "B", "start": 4, "end": 12, "notes": [{"pitch": 30}]}], "overlaps clip 'A'"),
    ([{"name": "A", "start": 0, "end": 8}], "notes: is required"),
])
def test_a_clip_that_makes_no_sense_is_refused(clips, said):
    assert said in problems(spec(clips))


def test_clips_are_for_midi_tracks():
    assert "clips: only a midi track takes clips" in problems(spec(kind="audio"))


def test_note_names_count_middle_c_as_c4():
    assert [sb.note_number(name) for name in ("C4", "F#1", "Gb1", "A0", "C-1", "G9", "c4")] == [60, 30, 30, 21, 0, 127, 60]
    for wrong in ("H2", "C", "C10", "G#9", "", "4C"):
        with pytest.raises(ValueError):
            sb.note_number(wrong)
