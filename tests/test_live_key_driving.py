"""Live has no call that saves or exports. Both are in its menus, and the driver
chooses a menu command, answers a dialog and names a file by addressing Live's
own windows, never by typing. Every step looks at what Live shows before the
next one and stops, leaving things as they are, when that is not what the
step expects."""
import pytest

from MCP_Server import live_keys


class Desktop:
    """Live's windows as the driver sees them, and what Live does when addressed."""
    def __init__(self, title="Threshold* - Ableton Live 12 Suite"):
        self.windows = [title]              # the front one is last
        self.reachable = True               # can Live's menus be reached at all
        self.sent, self.files, self.saved_as = [], {}, []
        self.opens_export, self.opens_save, self.asks_overwrite, self.render_looks = True, True, False, 2
        self.saves, self.project_folders, self.file_type = True, set(), ""

    def look(self):
        if len(self.windows) > 1 and self.windows[-1] == "Export Audio...":
            self.render_looks -= 1
            if self.render_looks <= 0:
                self.windows = self.windows[:1]
        return {"windows": list(self.windows)}

    def menu(self, top, label):
        """Choose a command from Live's menu bar."""
        if not self.reachable:
            raise live_keys.Refused("Live's menus could not be reached; nothing was chosen")
        assert len(self.windows) == 1, "%s was chosen while Live showed %r" % (label, self.windows[-1])
        self.sent.append("%s > %s" % (top, label))
        if label == "Save Live Set" and self.saves:
            self.windows[0] = self.windows[0].replace("* - ", " - ")
        elif label == "Export Audio/Video..." and self.opens_export:
            self.windows.append("Export Audio/Video")
        elif label == "Save Live Set As..." and self.opens_save:
            self.windows.append("Save Live Set As:")
        elif label == "Save a Copy..." and self.opens_save:
            self.windows.append("Save a Copy:")
        elif label == "Open Live Set..." and self.opens_save:
            self.windows.append("Open Document:")
        return self.look()

    def press(self, key, expect):
        """Enter or Escape, to the window of Live's whose title holds `expect`."""
        top = self.windows[-1]
        assert expect in top, "%s was sent to %r, expecting %r" % (key, top, expect)
        self.sent.append(key)
        if key == "enter" and top == "Export Audio/Video" and self.opens_save:
            self.windows.append("Save Audio File As:")
        elif key == "escape" and len(self.windows) > 1:
            self.windows.pop()
        return self.look()

    def save_as(self, path, expect):
        """Put the file name into the save dialog and press its Save button."""
        top = self.windows[-1]
        assert expect in top, "the file name was given to %r, expecting %r" % (top, expect)
        self.saved_as.append(path)
        if self.asks_overwrite:
            self.windows.append("Confirm Save As")
        elif "Open" in top:
            self.windows = [path.rsplit("\\", 1)[1][:-4] + " - Ableton Live 12 Suite"]
        elif "Audio" in top:
            self.files[path + self.file_type] = 1000     # the export dialog's File Type decides the ending
            self.windows = [self.windows[0], "Export Audio..."]
        else:
            # Live puts a set saved outside a project into a new "<name> Project" folder.
            folder, name = path.rsplit("\\", 1)
            landed = path if folder in self.project_folders else "%s\\%s Project\\%s" % (folder, name[:-4], name)
            self.files[landed] = 2000
            self.windows = [self.windows[0] if "Copy" in top else name[:-4] + " - Ableton Live 12 Suite"]
        return self.look()


class Live:
    def __init__(self, playing=False):
        self.loop = {"loop": False, "loop_start": 8.0, "loop_length": 16.0}
        self.playing, self.sent = playing, []

    def __call__(self, command, params=None):
        params = dict(params or {})
        self.sent.append((command, params))
        if command == "get_transport":
            return dict(self.loop, is_playing=self.playing, tempo=120.0)
        if command == "set_arrangement_loop":
            was = dict(self.loop)
            for key, name in (("start", "loop_start"), ("length", "loop_length"), ("on", "loop")):
                if key in params:
                    self.loop[name] = params[key]
            return dict(self.loop, was=was)
        if command == "switch_to_arrangement_view":
            return {"view": "Arranger"}
        if command == "select_track":
            return {"track_index": 3, "track_type": "track", "name": "Drone"}
        raise AssertionError(command)


PATH = "C:\\Out\\T1_OUT.wav"


class Clock:
    """A clock on which every look at it takes a second."""
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        self.now += 1.0
        return self.now


@pytest.fixture
def rig():
    return Desktop(), Live()


def export(desktop, live, path=PATH, start=24.0, length=96.0, **more):
    return live_keys.export(desktop, live, path, start, length, sleep=lambda seconds: None,
                            exists=lambda found: found in desktop.files, size=lambda found: desktop.files[found],
                            folder_exists=lambda folder: folder == "C:\\Out", clock=Clock(), **more)


# ── save ─────────────────────────────────────────────────────────────────────

def test_saving_chooses_save_and_sees_the_star_go():
    desktop = Desktop()
    result = live_keys.save(desktop, sleep=lambda seconds: None)
    assert desktop.sent == ["File > Save Live Set"] and result == {"saved": True, "set": "Threshold"}


def test_a_set_with_nothing_to_save_is_left_alone():
    desktop = Desktop("Threshold - Ableton Live 12 Suite")
    assert live_keys.save(desktop, sleep=lambda seconds: None) == {"saved": True, "set": "Threshold", "unchanged": True}
    assert desktop.sent == []


def test_a_set_that_was_never_saved_is_refused_because_save_would_open_a_dialog():
    desktop = Desktop("Untitled* - Ableton Live 12 Suite")
    with pytest.raises(live_keys.Refused, match="never been saved.*path"):
        live_keys.save(desktop, sleep=lambda seconds: None)
    assert desktop.sent == []


@pytest.mark.parametrize("windows, said", [
    (["Threshold* - Ableton Live 12 Suite", "Preferences"], "Preferences"),
    (["Threshold* - Ableton Live 12 Suite", live_keys.MESSAGE_BOX], "a message"),
    ([], "not running"),
])
def test_nothing_is_chosen_when_live_is_not_showing_its_main_window_alone(windows, said):
    desktop = Desktop()
    desktop.windows = windows
    with pytest.raises(live_keys.Refused, match=said):
        live_keys.save(desktop, sleep=lambda seconds: None)
    assert desktop.sent == []


def test_a_save_that_does_not_take_is_said():
    desktop = Desktop()
    desktop.saves = False                           # Live ignores the command
    with pytest.raises(live_keys.Refused, match="still shows unsaved"):
        live_keys.save(desktop, sleep=lambda seconds: None)


# ── export ───────────────────────────────────────────────────────────────────

def test_an_export_marks_the_stretch_with_the_loop_and_drives_the_dialogs(rig):
    desktop, live = rig
    result = export(desktop, live)
    assert desktop.sent == ["Edit > Select Loop", "File > Export Audio/Video...", "enter"] and desktop.saved_as == [PATH]
    assert result == {"exported": True, "file": PATH, "bytes": 1000, "from_beat": 24.0, "length_beats": 96.0}
    assert ("set_arrangement_loop", {"start": 24.0, "length": 96.0}) in live.sent
    assert [command for command, _ in live.sent].index("switch_to_arrangement_view") < len(live.sent)


def test_the_loop_brace_is_put_back_afterwards(rig):
    desktop, live = rig
    export(desktop, live)
    assert live.loop == {"loop": False, "loop_start": 8.0, "loop_length": 16.0}


@pytest.mark.parametrize("path, said", [
    ("T1.wav", "full path"), ("C:\\Out\\T1.mp3", ".wav"), ("C:\\Nowhere\\T1.wav", "folder"),
])
def test_the_file_must_be_a_new_wav_in_a_folder_that_exists(rig, path, said):
    desktop, live = rig
    with pytest.raises(live_keys.Refused, match=said):
        export(desktop, live, path=path)
    assert desktop.sent == [] and live.sent == []


def test_a_file_that_is_already_there_is_not_written_over(rig):
    desktop, live = rig
    desktop.files[PATH] = 5
    with pytest.raises(live_keys.Refused, match="already"):
        export(desktop, live)
    assert desktop.sent == []


def test_it_refuses_while_live_plays(rig):
    desktop, live = rig
    live.playing = True
    with pytest.raises(live_keys.Refused, match="Stop playback"):
        export(desktop, live)
    assert desktop.sent == []


@pytest.mark.parametrize("length", [0, -4, float("nan")])
def test_a_bad_stretch_is_refused(rig, length):
    desktop, live = rig
    with pytest.raises(live_keys.Refused, match="length"):
        export(desktop, live, length=length)
    assert desktop.sent == [] and live.sent == []


def test_when_the_export_dialog_does_not_open_nothing_more_is_pressed_and_the_loop_goes_back(rig):
    desktop, live = rig
    desktop.opens_export = False
    with pytest.raises(live_keys.Refused, match="export dialog did not open"):
        export(desktop, live)
    assert desktop.sent == ["Edit > Select Loop", "File > Export Audio/Video..."] and live.loop["loop_start"] == 8.0


def test_when_the_save_dialog_does_not_open_the_export_dialog_is_closed_again(rig):
    desktop, live = rig
    desktop.opens_save = False
    with pytest.raises(live_keys.Refused, match="save dialog did not open"):
        export(desktop, live)
    assert desktop.sent[-2:] == ["enter", "escape"] and desktop.windows == ["Threshold* - Ableton Live 12 Suite"]


def test_a_dialog_nobody_expected_is_left_for_the_user_and_named(rig):
    desktop, live = rig
    desktop.asks_overwrite = True
    with pytest.raises(live_keys.Refused, match="Confirm Save As"):
        export(desktop, live)
    assert desktop.sent[-1] == "enter" and "Confirm Save As" in desktop.windows        # nothing done after it showed


def test_an_export_that_never_finishes_is_said(rig):
    desktop, live = rig
    desktop.render_looks = 10 ** 9
    with pytest.raises(live_keys.Refused, match="still exporting"):
        export(desktop, live, timeout_s=3)


def test_an_export_live_wrote_as_another_file_type_is_said_at_once_with_the_file_it_wrote(rig):
    """Seen on a Mac: with the export dialog's File Type on AIFF, Live wrote the name with .aif after it and the driver waited out its time."""
    desktop, live = rig
    desktop.file_type = ".aif"
    clock = Clock()
    with pytest.raises(live_keys.Refused, match=r"T1_OUT\.wav\.aif.*File Type"):
        live_keys.export(desktop, live, PATH, 24.0, 96.0, sleep=lambda seconds: None, exists=lambda found: found in desktop.files,
                         folder_exists=lambda folder: True, clock=clock,
                         written=lambda path: [found for found in desktop.files if found.startswith(path + ".")])
    assert clock.now < 30


def test_when_live_cannot_be_reached_nothing_is_chosen_and_the_loop_goes_back(rig):
    desktop, live = rig
    desktop.reachable = False
    with pytest.raises(live_keys.Refused, match="could not be reached"):
        export(desktop, live)
    assert desktop.sent == [] and live.loop["loop_start"] == 8.0


def test_the_wait_for_an_export_is_measured_on_the_clock_not_in_looks(rig):
    desktop, live = rig
    desktop.render_looks = 30                       # thirty looks, a second each on this clock
    with pytest.raises(live_keys.Refused, match="still exporting after 20 s"):
        export(desktop, live, timeout_s=20)
    desktop2, live2 = Desktop(), Live()
    desktop2.render_looks = 30
    assert export(desktop2, live2, timeout_s=60)["exported"]


def test_a_machine_without_a_driver_says_so():
    with pytest.raises(live_keys.Refused, match="Windows and the Mac"):
        live_keys.desktop(find=lambda program: None)


def test_the_driver_is_chosen_by_what_the_machine_has():
    assert isinstance(live_keys.desktop(find=lambda program: "/x/" + program if program == "powershell.exe" else None), live_keys.WindowsDesktop)
    assert isinstance(live_keys.desktop(find=lambda program: "/usr/bin/osascript" if program == "osascript" else None), live_keys.MacDesktop)


# ── save as, save a copy ─────────────────────────────────────────────────────

SET = "C:\\Music\\Threshold\\Threshold v2.als"


def save_as(desktop, path=SET, **more):
    return live_keys.save_as(desktop, path, sleep=lambda seconds: None, exists=lambda found: found in desktop.files,
                             folder_exists=lambda folder: folder == "C:\\Music\\Threshold",
                             is_project=lambda folder: folder in desktop.project_folders, **more)


def test_save_as_names_the_file_in_the_dialog_and_sees_the_set_take_the_name():
    desktop = Desktop()
    desktop.project_folders.add("C:\\Music\\Threshold")
    result = save_as(desktop)
    assert desktop.sent == ["File > Save Live Set As..."] and desktop.saved_as == [SET]
    assert result == {"saved": True, "set": "Threshold v2", "file": SET, "copy": False}


def test_outside_a_project_live_makes_a_project_folder_and_the_result_says_where_the_set_went():
    desktop = Desktop()
    assert save_as(desktop)["file"] == "C:\\Music\\Threshold\\Threshold v2 Project\\Threshold v2.als"


def test_a_copy_leaves_the_open_set_as_it_is():
    desktop = Desktop()
    desktop.project_folders.add("C:\\Music\\Threshold")
    result = save_as(desktop, copy=True)
    assert desktop.sent == ["File > Save a Copy..."] and desktop.windows == ["Threshold* - Ableton Live 12 Suite"]
    assert result == {"saved": True, "set": "Threshold", "file": SET, "copy": True}


def test_a_set_that_was_never_saved_can_be_saved_under_a_name():
    desktop = Desktop("Untitled* - Ableton Live 12 Suite")
    assert save_as(desktop)["set"] == "Threshold v2"


@pytest.mark.parametrize("path, said", [
    ("Threshold v2.als", "full path"), ("C:\\Music\\Threshold\\v2.wav", ".als"), ("C:\\Nowhere\\v2.als", "folder"),
])
def test_a_set_must_be_a_new_als_in_a_folder_that_exists(path, said):
    desktop = Desktop()
    with pytest.raises(live_keys.Refused, match=said):
        save_as(desktop, path=path)
    assert desktop.sent == []


@pytest.mark.parametrize("there", [SET, "C:\\Music\\Threshold\\Threshold v2 Project\\Threshold v2.als"])
def test_a_set_that_is_already_there_is_not_written_over(there):
    desktop = Desktop()
    desktop.files[there] = 5
    with pytest.raises(live_keys.Refused, match="already"):
        save_as(desktop)
    assert desktop.sent == []


def test_when_the_set_dialog_does_not_open_nothing_more_is_done():
    desktop = Desktop()
    desktop.opens_save = False
    with pytest.raises(live_keys.Refused, match="dialog did not open"):
        save_as(desktop)
    assert desktop.saved_as == []


def test_a_question_from_live_about_the_set_is_left_for_the_user():
    desktop = Desktop()
    desktop.asks_overwrite = True
    with pytest.raises(live_keys.Refused, match="Confirm Save As"):
        save_as(desktop)


# ── opening a set ────────────────────────────────────────────────────────────

def open_set(desktop, path=SET):
    return live_keys.open_set(desktop, path, sleep=lambda seconds: None, exists=lambda found: found in desktop.files)


def test_a_set_is_opened_by_naming_it_in_lives_open_dialog():
    desktop = Desktop("Threshold - Ableton Live 12 Suite")
    desktop.files[SET] = 5
    assert open_set(desktop) == {"opened": True, "set": "Threshold v2", "file": SET, "was": "Threshold"}
    assert desktop.sent == ["File > Open Live Set..."] and desktop.saved_as == [SET]


def test_a_set_with_unsaved_changes_is_not_left_behind():
    desktop = Desktop()
    desktop.files[SET] = 5
    with pytest.raises(live_keys.Refused, match="unsaved changes"):
        open_set(desktop)
    assert desktop.sent == []


def test_a_set_that_is_not_there_is_not_opened():
    desktop = Desktop("Threshold - Ableton Live 12 Suite")
    with pytest.raises(live_keys.Refused, match="no such set"):
        open_set(desktop)
    with pytest.raises(live_keys.Refused, match=".als"):
        open_set(desktop, "C:\\Music\\x.wav")
    assert desktop.sent == []
