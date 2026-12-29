"""Groups, as the script sees them. Live has no call that makes a group or moves
a track, but (found on Live 12.4.1) a track created at an index inside a group
joins it, and duplicating a group track copies it with its tracks. So the
structure listing says which tracks are groups and who is in them, a track can
be created at an index, and a group can be duplicated."""
import pytest

from tests.fake_live_set import Track, live, policy, run  # noqa: F401  (fixtures)
from tests.test_clip_notes import _script_capabilities_available, fake_conn  # noqa: F401  (fixtures)


class GroupedSong:
    """What Live does with groups, on top of the plain fake song."""

    @staticmethod
    def dress(song):
        seed, inner, pad = Track("Seed"), Track("Seed track"), Track("Pad")
        seed.is_foldable, seed.has_midi_input, seed.has_audio_input = True, False, False
        for track in song.tracks + [seed, inner, pad]:
            track.group_track = None
            track.is_foldable = getattr(track, "is_foldable", False)
        inner.group_track = seed
        song.tracks = song.tracks + [seed, inner, pad]              # Bass, Keys, Seed[ Seed track ], Pad

        def create(kind):
            def make(index):
                new = Track("%d-%s" % (len(song.tracks) + 1, kind.capitalize()))
                new.has_midi_input, new.is_foldable = kind == "midi", False
                at = len(song.tracks) if index == -1 else index
                # Created where a group's track stood, the new track is in that group; after its last track it is not.
                new.group_track = song.tracks[at].group_track if at < len(song.tracks) else None
                song.tracks = song.tracks[:at] + [new] + song.tracks[at:]
            return make
        song.create_midi_track, song.create_audio_track = create("midi"), create("audio")

        def duplicate(index):
            source = song.tracks[index]
            members = [t for t in song.tracks if t.group_track is source]
            copy = Track(source.name)
            copy.is_foldable, copy.group_track = source.is_foldable, source.group_track
            copy.has_midi_input, copy.has_audio_input = source.has_midi_input, getattr(source, "has_audio_input", True)
            copies = [copy]
            for member in members:
                twin = Track(member.name)
                twin.is_foldable, twin.group_track, twin.has_midi_input = False, copy, member.has_midi_input
                copies.append(twin)
            end = index + 1 + len(members)
            song.tracks = song.tracks[:end] + copies + song.tracks[end:]
        song.duplicate_track = duplicate

        def delete(index):
            song.tracks = song.tracks[:index] + song.tracks[index + 1:]
        song.delete_track = delete
        return song


@pytest.fixture
def grouped(live):
    rs, inst, song = live
    return rs, inst, GroupedSong.dress(song)


def rows(inst):
    return [(t["name"], t["kind"], t["group_index"]) for t in run(inst, "get_structure")["tracks"]]


def test_structure_says_which_tracks_are_groups_and_who_is_in_them(grouped):
    rs, inst, song = grouped
    assert rows(inst) == [("Bass", "midi", None), ("Keys", "midi", None), ("Seed", "group", None),
                          ("Seed track", "midi", 2), ("Pad", "midi", None)]


def test_a_set_whose_tracks_know_nothing_of_groups_lists_none(live):
    rs, inst, song = live
    assert [(t["kind"], t["group_index"]) for t in run(inst, "get_structure")["tracks"]] == [("midi", None), ("midi", None)]


def test_a_track_created_at_the_index_of_a_groups_track_joins_the_group(grouped):
    rs, inst, song = grouped
    made = run(inst, "edit_structure", action="create_track", kind="audio", name="Drone", index=3)
    assert (made["track_index"], made["group_index"], made["name"]) == (3, 2, "Drone")
    assert rows(inst)[2:5] == [("Seed", "group", None), ("Drone", "audio", 2), ("Seed track", "midi", 2)]


def test_a_track_created_without_an_index_goes_to_the_end_outside_any_group(grouped):
    rs, inst, song = grouped
    made = run(inst, "edit_structure", action="create_track", kind="midi", name="Lead")
    assert (made["track_index"], made["group_index"]) == (5, None)


@pytest.mark.parametrize("index", [-1, 6, 1.5, "3", True])
def test_a_bad_index_creates_nothing(grouped, index):
    rs, inst, song = grouped
    with pytest.raises(Exception, match="index"):
        run(inst, "edit_structure", action="create_track", kind="midi", name="Lead", index=index)
    assert len(song.tracks) == 5


def test_a_return_takes_no_index(grouped):
    rs, inst, song = grouped
    with pytest.raises(Exception, match="index"):
        run(inst, "edit_structure", action="create_track", kind="return", index=0)
    assert len(song.return_tracks) == 1


def test_duplicating_a_group_gives_the_new_group_and_says_how_many_tracks_came_with_it(grouped):
    rs, inst, song = grouped
    token = run(inst, "get_structure")["tracks"][2]["target_id"]
    made = run(inst, "edit_structure", action="duplicate_track", track_index=2, target_id=token, name="Drones")
    assert (made["track_index"], made["name"], made["kind"], made["tracks_inside"]) == (4, "Drones", "group", 1)
    assert rows(inst) == [("Bass", "midi", None), ("Keys", "midi", None), ("Seed", "group", None), ("Seed track", "midi", 2),
                          ("Drones", "group", None), ("Seed track", "midi", 4), ("Pad", "midi", None)]


def test_duplicating_an_ordinary_track_still_gives_that_one_track(grouped):
    rs, inst, song = grouped
    token = run(inst, "get_structure")["tracks"][4]["target_id"]
    made = run(inst, "edit_structure", action="duplicate_track", track_index=4, target_id=token)
    assert (made["track_index"], made["name"]) == (5, "Pad") and "tracks_inside" not in made


def test_the_tool_passes_the_index_through(fake_conn):
    import asyncio
    from MCP_Server import server
    conn = fake_conn(response={"ok": True})
    asyncio.run(server.mcp.call_tool("edit_structure", {"action": "create_track", "kind": "audio", "name": "Drone", "index": 3}))
    assert conn.sent == [("edit_structure", {"action": "create_track", "kind": "audio", "name": "Drone", "index": 3})]
