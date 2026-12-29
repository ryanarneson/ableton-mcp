"""A spec's exports can say which stretch of the Arrangement each file is.
The export action then makes the files that are not there yet, by driving
Live's export dialog, and leaves the checking of them to the exports action."""
import copy

import pytest

from MCP_Server import live_keys, session_builder as sb
from tests.test_live_key_driving import Clock, Desktop, Live

SPEC = {
    "name": "Out", "tempo": 120,
    "tracks": [{"name": "Drone", "kind": "audio"}],
    "exports": [
        {"name": "First four minutes", "file": "T1_OUT_4min.wav", "from": "0:00", "to": "4:00", "expect": {"sample_rate": 48000}},
        {"name": "Whole track", "file": "T1.wav", "from": 0, "to": 2880, "expect": {"sample_rate": 48000}},
        {"name": "Made elsewhere", "file": "T1_stem.wav", "expect": {"sample_rate": 48000}},
    ],
}


def spec(**changes):
    data = copy.deepcopy(SPEC)
    for key, value in changes.items():
        data["exports"][0][key] = value
        if value is None:
            del data["exports"][0][key]
    return data


@pytest.fixture
def rig():
    return Desktop(), Live()


def run(rig, data=None, folder="C:\\Out", present=()):
    desktop, live = rig
    desktop.files.update(dict((folder + "\\" + name, 5) for name in present))
    return sb.export_files(sb.parse_spec(SPEC if data is None else data), live, folder, desktop, sleep=lambda seconds: None,
                           exists=lambda found: found in desktop.files, size=lambda found: desktop.files[found],
                           folder_exists=lambda found: found == "C:\\Out", clock=Clock())


def test_on_a_mac_the_folder_is_a_path_of_its_own_kind(rig):
    desktop, live = rig
    report = sb.export_files(sb.parse_spec(SPEC), live, "/Users/me/Music/Out/", desktop, sleep=lambda seconds: None,
                             exists=lambda found: found in desktop.files, size=lambda found: desktop.files[found],
                             folder_exists=lambda found: found == "/Users/me/Music/Out", clock=Clock(), separator="/")
    assert report["exports"][1]["status"] == "exported" and "/Users/me/Music/Out/T1.wav" in desktop.files


def test_each_file_with_a_stretch_is_exported_from_that_stretch(rig):
    desktop, live = rig
    report = run(rig)
    assert [(row["file"], row["status"]) for row in report["exports"]] == [
        ("T1_OUT_4min.wav", "exported"), ("T1.wav", "exported"), ("T1_stem.wav", "no stretch")]
    loops = [params for command, params in live.sent if command == "set_arrangement_loop"]
    assert loops[0] == {"start": 0.0, "length": 480.0} and loops[2] == {"start": 0.0, "length": 2880.0}     # 4:00 at 120 BPM
    assert sorted(desktop.files) == ["C:\\Out\\T1.wav", "C:\\Out\\T1_OUT_4min.wav"]
    assert report["complete"] is False                   # one file is still for the user to make


def test_a_file_that_is_already_there_is_not_exported_again(rig):
    desktop, live = rig
    report = run(rig, present=["T1.wav"])
    assert [(row["file"], row["status"]) for row in report["exports"]][:2] == [("T1_OUT_4min.wav", "exported"), ("T1.wav", "present")]
    assert len([chosen for chosen in desktop.sent if chosen == "File > Export Audio/Video..."]) == 1


def test_a_spec_whose_files_all_have_stretches_is_complete(rig):
    data = copy.deepcopy(SPEC)
    del data["exports"][2]
    assert run(rig, data)["complete"] is True


def test_it_stops_at_the_first_export_live_does_not_carry_out(rig):
    desktop, live = rig
    desktop.opens_export = False
    report = run(rig)
    assert [(row["file"], row["status"]) for row in report["exports"]] == [
        ("T1_OUT_4min.wav", "stopped"), ("T1.wav", "not tried"), ("T1_stem.wav", "no stretch")]
    assert "export dialog did not open" in report["exports"][0]["reason"] and not report["complete"]


def test_a_folder_given_as_wsl_sees_it_is_typed_as_windows_names_it(rig):
    desktop, live = rig
    report = sb.export_files(sb.parse_spec(SPEC), live, "/mnt/c/Out", desktop, sleep=lambda seconds: None,
                             exists=lambda found: found in desktop.files, size=lambda found: desktop.files[found],
                             folder_exists=lambda found: found == "C:\\Out", clock=Clock())
    assert report["folder"] == "C:\\Out" and "C:\\Out\\T1.wav" in desktop.files


@pytest.mark.parametrize("folder", ["out", "/home/me/out", ""])
def test_a_folder_live_cannot_be_told_is_refused(rig, folder):
    desktop, live = rig
    with pytest.raises(sb.Refused, match="folder"):
        run(rig, folder=folder)
    assert desktop.sent == []


def test_a_spec_with_no_stretch_at_all_is_refused(rig):
    data = copy.deepcopy(SPEC)
    data["exports"] = [data["exports"][2]]
    with pytest.raises(sb.Refused, match="from"):
        run(rig, data)


@pytest.mark.parametrize("change, where", [
    ({"to": None}, "exports[0]"), ({"from": None}, "exports[0]"), ({"from": "4:00", "to": "4:00"}, "exports[0].to"),
    ({"from": "x"}, "exports[0].from"), ({"to": -1}, "exports[0].to"),
])
def test_a_bad_stretch_in_the_spec_is_refused_with_the_place_named(change, where):
    with pytest.raises(sb.SpecError) as error:
        sb.parse_spec(spec(**change))
    assert where in str(error.value)


def test_the_report_reads_as_lines(rig):
    text = sb.describe_export_files(run(rig, present=["T1.wav"]))
    assert "exported First four minutes (T1_OUT_4min.wav): beats 0 to 480" in text
    assert "there    Whole track (T1.wav)" in text and "by hand  Made elsewhere (T1_stem.wav): the spec gives it no from and to" in text


# ── the command line and the tools ───────────────────────────────────────────

import asyncio
import json
import types

from mcp.server.fastmcp.exceptions import ToolError

from MCP_Server import server
from tests.test_clip_notes import _script_capabilities_available  # noqa: F401,E402  (autouse fixture)


@pytest.fixture
def wired(rig, monkeypatch, tmp_path):
    desktop, live = rig
    monkeypatch.setattr(server, "get_ableton_connection", lambda: types.SimpleNamespace(send_command=live))
    monkeypatch.setattr(live_keys, "desktop", lambda: desktop)
    monkeypatch.setattr(live_keys.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(live_keys.os.path, "isdir", lambda found: True)
    monkeypatch.setattr(live_keys.os.path, "exists", lambda found: found in desktop.files)
    monkeypatch.setattr(live_keys.os.path, "getsize", lambda found: desktop.files[found])
    monkeypatch.setattr(live_keys, "_local", lambda found: found)
    path = tmp_path / "out.json"
    path.write_text(json.dumps(SPEC))
    return desktop, live, str(path)


def tool(name, **arguments):
    content = asyncio.run(server.mcp.call_tool(name, arguments))
    return json.loads((content[0] if isinstance(content, tuple) else content)[0].text)


def test_the_export_action_exports_and_exits_1_while_a_file_is_still_missing(wired, capsys):
    desktop, live, path = wired
    assert sb.main(["export", path, "--folder", "C:\\Out"]) == 1
    assert "exported Whole track (T1.wav)" in capsys.readouterr().out and "C:\\Out\\T1.wav" in desktop.files


def test_the_tools_are_off_until_key_driving_is_switched_on(wired, monkeypatch):
    desktop, live, path = wired
    monkeypatch.delenv("ABLETON_MCP_KEYS", raising=False)
    for name, arguments in (("save_set", {}), ("export_audio", {"path": "C:\\Out\\a.wav", "start": 0, "length": 8}),
                            ("export_session", {"spec_path": path, "folder": "C:\\Out"})):
        with pytest.raises(ToolError, match="ABLETON_MCP_KEYS"):
            tool(name, **arguments)
    assert desktop.sent == []


def test_the_tools_save_and_export_once_switched_on(wired, monkeypatch):
    desktop, live, path = wired
    monkeypatch.setenv("ABLETON_MCP_KEYS", "on")
    assert tool("save_set") == {"saved": True, "set": "Threshold"}
    made = tool("export_audio", path="C:\\Out\\a.wav", start=8, length=16)
    assert made["exported"] and made["file"] == "C:\\Out\\a.wav" and (made["from_beat"], made["length_beats"]) == (8.0, 16.0)
    report = tool("export_session", spec_path=path, folder="C:\\Out")
    assert [row["status"] for row in report["exports"]] == ["exported", "exported", "no stretch"]


def test_save_set_with_a_path_saves_under_that_name_or_a_copy(wired, monkeypatch):
    desktop, live, path = wired
    monkeypatch.setenv("ABLETON_MCP_KEYS", "on")
    desktop.project_folders.add("C:\\Sets")
    copy = tool("save_set", path="C:\\Sets\\Threshold v2.als", copy=True)
    assert copy["copy"] is True and copy["set"] == "Threshold" and desktop.sent == ["File > Save a Copy..."]
    named = tool("save_set", path="C:\\Sets\\Threshold v3.als")
    assert named["set"] == "Threshold v3" and named["file"] == "C:\\Sets\\Threshold v3.als"
    with pytest.raises(ToolError, match="path"):
        tool("save_set", copy=True)


def test_an_export_puts_the_selected_track_back(wired, monkeypatch):
    desktop, live, path = wired
    monkeypatch.setenv("ABLETON_MCP_KEYS", "on")
    tool("export_audio", path="C:\\Out\\a.wav", start=8, length=16)
    selections = [params for command, params in live.sent if command == "select_track"]
    assert selections == [{}, {"track_index": 3, "track_type": "track"}]


def test_a_refusal_reaches_the_caller_in_words(wired, monkeypatch):
    desktop, live, path = wired
    monkeypatch.setenv("ABLETON_MCP_KEYS", "on")
    desktop.windows.append("Preferences")
    with pytest.raises(ToolError, match="Preferences"):
        tool("save_set")
